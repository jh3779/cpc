"""NCP 모의 변경 전용 영속 선점. 파일 하나는 동일한 공급자 계정·리전에서 공유한다."""
from contextlib import closing
import sqlite3

from .port import CloudTimeout


class SnapshotJournal:
    def __init__(self, path, *, run: str, plan: str):
        if not all(isinstance(s, str) and s.strip() for s in (run, plan, str(path))) or str(path) == ":memory:":
            raise ValueError("persistent scope required")
        self.path, self.run, self.plan = path, run, plan
        with closing(sqlite3.connect(path)) as db, db:
            db.executescript("""
            CREATE TABLE IF NOT EXISTS snapshot_calls(
                request TEXT PRIMARY KEY, volume TEXT NOT NULL, run TEXT NOT NULL, plan TEXT NOT NULL,
                state TEXT NOT NULL CHECK(state IN ('unconfirmed','accepted','rejected')), receipt TEXT);
            CREATE UNIQUE INDEX IF NOT EXISTS pending_volume ON snapshot_calls(volume) WHERE state='unconfirmed';
            """)

    def reserve(self, volume, request):
        if not isinstance(request, str) or not request.strip():
            raise CloudTimeout("snapshot_request_required")
        try:
            with closing(sqlite3.connect(self.path)) as db, db:
                db.execute("INSERT INTO snapshot_calls VALUES (?,?,?,?, 'unconfirmed',NULL)",
                           (request, volume, self.run, self.plan))
        except sqlite3.Error:
            raise CloudTimeout("previous_create_unknown") from None

    def finish(self, volume, request, *, receipt=None):
        """호출이 명시적으로 거절됐거나 생성 영수증이 확인된 경우에만 점유를 푼다."""
        try:
            with closing(sqlite3.connect(self.path)) as db, db:
                changed = db.execute("""UPDATE snapshot_calls SET state=?, receipt=?
                    WHERE request=? AND volume=? AND run=? AND plan=? AND state='unconfirmed'""",
                    ("accepted" if receipt else "rejected", receipt, request, volume, self.run, self.plan))
                if changed.rowcount != 1:
                    raise CloudTimeout("snapshot_binding_changed")
        except sqlite3.Error:
            raise CloudTimeout("snapshot_receipt_unknown") from None
