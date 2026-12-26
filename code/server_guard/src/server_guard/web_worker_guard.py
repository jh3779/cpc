"""공유 저장소가 필요한 웹 요청 제한과 권한 회수의 로컬 SQLite 구현."""
from contextlib import closing, contextmanager, nullcontext
import asyncio
import fcntl
import hashlib
import os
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
                token TEXT PRIMARY KEY, category TEXT NOT NULL, issued REAL NOT NULL, active INTEGER NOT NULL,
                subject TEXT NOT NULL DEFAULT '');
            CREATE INDEX IF NOT EXISTS web_slot_time ON web_slots(category, issued);
            CREATE TABLE IF NOT EXISTS web_epochs(
                member INTEGER PRIMARY KEY, epoch INTEGER NOT NULL);
            """)
        with self.transaction() as db:                          # `subject`가 없던 때 만든 파일. 여러 프로세스가 함께 시작해도 한 번만 더한다
            if "subject" not in {row[1] for row in db.execute("PRAGMA table_info(web_slots)")}:
                db.execute("ALTER TABLE web_slots ADD COLUMN subject TEXT NOT NULL DEFAULT ''")

    @contextmanager
    def transaction(self):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            yield db

    @contextmanager
    def slot(self, category, budget, subject=""):
        """(분류, 주체)마다 센다. 주체는 서버가 확인한 회원이고, 로그인 전 요청은 빈 문자열 한 칸을 함께 쓴다.
        유실된 활성 슬롯은 임의의 시간 경과만으로 풀지 않는다."""
        if category not in {"login", "callback", "upload", "github", "approval"}:
            raise ValueError("unknown category")
        token = secrets.token_hex(16)
        with self.transaction() as db:
            now = self.clock()
            cutoff = now - budget.seconds
            db.execute("DELETE FROM web_slots WHERE category=? AND active=0 AND issued<=?", (category, cutoff))
            recent, oldest = db.execute("SELECT count(*),min(issued) FROM web_slots WHERE category=? AND subject=? AND issued>?",
                                        (category, subject, cutoff)).fetchone()
            if recent >= budget.requests:
                raise RequestLimited(max(1, math.ceil(oldest - cutoff)))
            active, = db.execute("SELECT count(*) FROM web_slots WHERE category=? AND subject=? AND active=1",
                                 (category, subject)).fetchone()
            if active >= budget.concurrent:
                raise RequestLimited(1)
            db.execute("INSERT INTO web_slots(token,category,issued,active,subject) VALUES (?,?,?,1,?)", (token, category, now, subject))
        try:
            yield
        finally:
            with self.transaction() as db:
                db.execute("UPDATE web_slots SET active=0 WHERE token=?", (token,))

    def epoch(self, member):
        with self.transaction() as db:
            row = db.execute("SELECT epoch FROM web_epochs WHERE member=?", (member,)).fetchone()
            return row[0] if row else 0

    @contextmanager
    def publication(self, member, *, drain=False, deadline=None):
        """동일 호스트의 응답 공개와 회수 완료를 직렬화한다. DB 쓰기 잠금은 전송 중 잡지 않는다.

        `deadline`(time.monotonic)을 준 회수는 그때까지만 기다리고 `TimeoutError`를 낸다.
        """
        if type(member) is not int:
            raise PermissionError()
        key = hashlib.sha256(str(member).encode()).hexdigest()
        path = os.path.realpath(self.path) + ".publish." + key
        fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        try:
            flags = fcntl.LOCK_SH | fcntl.LOCK_NB
            if drain:
                flags = fcntl.LOCK_EX
                try:
                    asyncio.get_running_loop()
                except RuntimeError:
                    pass
                else:
                    # 이벤트 루프를 막지 않는다. 진행 중인 공개가 있으면 동기 호출은 완료를 보고하지 않는다.
                    flags |= fcntl.LOCK_NB
            if drain and deadline is not None:
                while True:
                    try:
                        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                        break
                    except BlockingIOError:
                        if time.monotonic() >= deadline:
                            raise TimeoutError("publication still in flight") from None
                        time.sleep(0.05)
            else:
                fcntl.flock(fd, flags)
            yield
        finally:
            os.close(fd)

    async def revoke_async(self, member, revoke_user):
        """진행 중인 응답 종료를 기다려야 하는 ASGI 호출부용."""
        await asyncio.to_thread(self.revoke, member, revoke_user)

    def revoke(self, member, revoke_user, *, deadline=None):
        """세션 삭제가 실패해도 진행 중 작업의 이전 세대는 되살리지 않는다."""
        with self.transaction() as db:
            db.execute("INSERT INTO web_epochs VALUES (?,1) ON CONFLICT(member) DO UPDATE SET epoch=epoch+1", (member,))
        # 새 요청을 먼저 차단한 뒤 이미 공개 중인 응답까지 끝나야 회수가 완료된다.
        revoke_user(member)
        with self.publication(member, drain=True, deadline=deadline):
            pass

    def require_current(self, member, expected, *, issued_at, rotate_after):
        if (type(expected) is not int or self.epoch(member) != expected
                or not 0 <= self.clock() - issued_at < rotate_after):
            raise PermissionError("reauthentication required")


class GuardedRequests:
    """#436의 분류·정책을 주입하는 비스트리밍 API용 ASGI 경계. 로그인 자체는 기존 서버가 담당한다.

    resolve(scope)는 서버의 인증된 (회원, 발급 당시 회수 세대, 발급 시각)을 돌려준다.
    민감 작업은 호출 직전에 scope["cpc.require_current"]()로 다시 확인한다.
    """
    def __init__(self, app, *, guard, category, policy, resolve, rotate_after, response_limit, diagnostic):
        if any(type(n) is not int or n <= 0 for n in (rotate_after, response_limit)):
            raise ValueError("invalid request policy")
        self.app, self.guard, self.category = app, guard, category
        self.policy, self.resolve, self.diagnostic = policy, resolve, diagnostic
        self.rotate_after, self.response_limit = rotate_after, response_limit

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        group = self.category(scope["path"].rstrip("/"))
        if group is None:
            return await self.app(scope, receive, send)
        trace = secrets.token_hex(16)
        headers = [(b"cache-control", b"no-store"), (b"x-request-id", trace.encode())]
        status, body = 503, bytearray()
        response = None
        complete = False

        async def collect(message):
            nonlocal response, complete
            if message["type"] == "http.response.start" and response is None:
                response = message
            elif message["type"] == "http.response.body" and response is not None and not complete:
                part = message.get("body", b"")
                if len(body) + len(part) > self.response_limit:
                    raise OverflowError("response too large")
                body.extend(part)
                complete = not message.get("more_body", False)
            else:
                raise ValueError("unsupported response")

        started = False

        async def publish():
            nonlocal started
            started = True
            await send({"type": "http.response.start", "status": status, "headers": headers})
            await send({"type": "http.response.body", "body": bytes(body)})
            self.diagnostic(trace, group, status)

        async def deliver():
            headers.extend((k, v) for k, v in response.get("headers", ())
                           if k.lower() not in {b"cache-control", b"x-request-id"})
            await publish()

        try:
            limit = self.policy[group]                              # None: 한도 없이 세션 확인만 하는 묶음
            session = None if group in ("login", "callback") else self.resolve(scope)
            if session is None and group not in ("login", "callback"):
                raise PermissionError()
            subject = "" if session is None else str(session[0])    # 한 회원이 다른 회원의 한도를 다 쓰지 못한다
            with (nullcontext() if limit is None else self.guard.slot(group, limit, subject)):
                if session is not None:
                    member, epoch, issued = session

                    def check():
                        if self.resolve(scope) != session:
                            raise PermissionError()
                        self.guard.require_current(member, epoch, issued_at=issued, rotate_after=self.rotate_after)

                    check()
                    scope = dict(scope, **{"cpc.require_current": check})
                await self.app(scope, receive, collect)
                if not complete:
                    raise ValueError("incomplete response")
                status = response["status"]
                if group in ("login", "callback"):
                    await deliver()
                else:
                    with self.guard.publication(member):
                        check()
                        await deliver()
                return
        except Exception as exc:
            if started:
                raise  # 헤더가 전송됐을 수 있다. 두 번째 응답은 내보내지 않는다.
            headers = [(b"cache-control", b"no-store"), (b"x-request-id", trace.encode())]
            body.clear()
            if isinstance(exc, RequestLimited):
                status = 429
                headers.append((b"retry-after", str(exc.retry_after).encode()))
            else:
                status = 403 if isinstance(exc, PermissionError) else 503
        await publish()
