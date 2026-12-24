"""공유 저장소가 필요한 웹 요청 제한과 권한 회수의 로컬 SQLite 구현."""
from contextlib import closing, contextmanager
import math
import secrets
import sqlite3
import time


class RequestLimited(Exception):
    def __init__(self, retry_after):
        super().__init__("request limit")
        self.retry_after = retry_after


class WorkerGuard:
    def __init__(self, path, *, clock=time.time):
        self.path, self.clock = path, clock
        with closing(sqlite3.connect(path)) as db:
            db.executescript("""
            CREATE TABLE IF NOT EXISTS web_slots(
                token TEXT PRIMARY KEY, category TEXT NOT NULL, issued REAL NOT NULL, active INTEGER NOT NULL);
            CREATE INDEX IF NOT EXISTS web_slot_time ON web_slots(category, issued);
            CREATE TABLE IF NOT EXISTS web_epochs(
                member INTEGER PRIMARY KEY, epoch INTEGER NOT NULL);
            """)

    @contextmanager
    def transaction(self):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            yield db

    @contextmanager
    def slot(self, category, budget):
        """유실된 활성 슬롯은 임의의 시간 경과만으로 풀지 않는다."""
        if category not in {"login", "callback", "upload", "github", "approval"}:
            raise ValueError("unknown category")
        token = secrets.token_hex(16)
        with self.transaction() as db:
            now = self.clock()
            cutoff = now - budget.seconds
            db.execute("DELETE FROM web_slots WHERE category=? AND active=0 AND issued<=?", (category, cutoff))
            recent, oldest = db.execute("SELECT count(*),min(issued) FROM web_slots WHERE category=? AND issued>?",
                                        (category, cutoff)).fetchone()
            if recent >= budget.requests:
                raise RequestLimited(max(1, math.ceil(oldest - cutoff)))
            active, = db.execute("SELECT count(*) FROM web_slots WHERE category=? AND active=1", (category,)).fetchone()
            if active >= budget.concurrent:
                raise RequestLimited(1)
            db.execute("INSERT INTO web_slots VALUES (?,?,?,1)", (token, category, now))
        try:
            yield
        finally:
            with self.transaction() as db:
                db.execute("UPDATE web_slots SET active=0 WHERE token=?", (token,))

    def epoch(self, member):
        with self.transaction() as db:
            row = db.execute("SELECT epoch FROM web_epochs WHERE member=?", (member,)).fetchone()
            return row[0] if row else 0

    def revoke(self, member, revoke_user):
        """세션 삭제가 실패해도 진행 중 작업의 이전 세대는 되살리지 않는다."""
        with self.transaction() as db:
            db.execute("INSERT INTO web_epochs VALUES (?,1) ON CONFLICT(member) DO UPDATE SET epoch=epoch+1", (member,))
        revoke_user(member)

    def require_current(self, member, expected, *, issued_at, rotate_after):
        if (type(expected) is not int or self.epoch(member) != expected
                or not 0 <= self.clock() - issued_at < rotate_after):
            raise PermissionError("reauthentication required")
