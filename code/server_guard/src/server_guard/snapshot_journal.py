"""NCP 모의 변경 전용 영속 선점. 파일 하나는 동일한 공급자 계정·리전에서 공유한다.

요청 ID 한 건의 상태는 `unconfirmed`(보냈거나 보내는 중 — 결과 모름) → `accepted`(영수증 확인) 또는 `rejected`(공급자가 명시적으로 거절)다.
- 한 볼륨의 `unconfirmed`는 하나뿐이다. 그동안 그 볼륨의 다른 요청은 받지 않는다.
- `unconfirmed`·`accepted`인 요청 ID는 다시 받지 않는다(같은 요청을 두 번 보내지 않는다).
- `rejected`는 아무것도 만들지 않은 확정 결과라서, 같은 볼륨·같은 계획이 같은 요청 ID로 다시 선점할 수 있다. 다시 잡은 실행이 그 선점의 주인이 된다.
- **미확정 요청을 대조하거나 푸는 기능은 없다.** 응답이 없던 요청은 그 볼륨의 새 요청을 계속 막는다(기본 메모리 경로의 목록 대조와 다르다).
  푸는 절차·명령은 정하지 않았다 ⬜ — 이 저널을 실제 경로에 연결하기 전에 정한다.
"""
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
        """요청을 보내기 전에 볼륨을 선점한다. 받지 못하면 보내지 않는다(닫힌 쪽).
        명시적으로 거절된 요청 ID는 같은 볼륨·같은 계획에서만 다시 선점한다 — 다른 볼륨·계획에 묶인 요청 ID와 미확정·접수된 요청 ID는 받지 않는다."""
        if not isinstance(request, str) or not request.strip():
            raise CloudTimeout("snapshot_request_required")
        try:
            with closing(sqlite3.connect(self.path)) as db, db:
                # 조건을 UPDATE 문 안에 둔다 — 여러 실행이 동시에 다시 잡아도 `rejected`인 행을 바꾸는 것은 하나뿐이다.
                reclaimed = db.execute("""UPDATE snapshot_calls SET state='unconfirmed', run=?
                    WHERE request=? AND volume=? AND plan=? AND state='rejected'""",
                    (self.run, request, volume, self.plan)).rowcount
                if not reclaimed:
                    db.execute("INSERT INTO snapshot_calls VALUES (?,?,?,?, 'unconfirmed',NULL)",
                               (request, volume, self.run, self.plan))
        except sqlite3.Error:                              # 같은 요청 ID가 이미 있거나, 그 볼륨에 미확정 요청이 있거나, 저널을 쓰지 못했다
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
