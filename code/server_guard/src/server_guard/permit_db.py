"""허가 표를 공용 DB(`permits`·`permit_resources`)에 두는 `PermitStore`. 소유자 리뷰 전 초안(D-131 ⑥).

규칙(상태 전이·만료·같은 자원의 다른 표)은 `permit.py`의 것을 그대로 물려받고 저장만 바꾼다. 서버 여러 대가 같은 DB를 쓰면:
 * 갱신은 읽었던 상태가 그대로일 때만 쓴다. 그사이 바뀌었으면 처음부터 다시 읽고 규칙을 다시 적용한다.
 * 실행을 쥔 허가는 `permit_resources.active_resource_no`(유일)를 채워, 자원 하나에 확정 하나만 남게 DB가 막는다.

저장할 수 없는 것은 예외를 내고, 호출자는 클라우드를 부르지 않는다: 게이트 통과 표가 아닌 것(지금 발급하는 곳이 없다),
`github:<번호>`가 아닌 요청자·승인자(로그인을 끈 `owner` 포함), `resources`에 등록되지 않은 자원. `decision_id`는 아직 비운다.
"""
import json
import re
import sqlite3
from datetime import datetime

from .db import Database, Duplicate
from .discord_delivery_shared import timestamp
from .permit import (
    HOLDING_STATES, Permit, PermitCode, PermitKind, PermitRecord, PermitState, StoreResult, _MapStore,
)

_ATTEMPTS = 8
_MYSQL_DEADLOCK = 1213


class PermitStoreUnavailable(OSError):
    """DB에 연결하거나 저장하지 못했다. 파일판의 저장 실패와 같은 `OSError`라 실행기가 호출 결과를 지키고 정산 실패를 기록한다."""


class PermitStoreBusy(PermitStoreUnavailable):
    """다른 갱신과 계속 겹쳤다. 아무것도 확정하지 않았다."""


def _from_driver(error):
    return isinstance(error, sqlite3.Error) or type(error).__module__.split(".")[0] == "pymysql"


class RestoreNotFrozen(RuntimeError):
    """실행을 막지 않은 채 복원 정리를 불렀다. 아무것도 바꾸지 않았다."""


class _ApprovedBeforeRestore(Exception):
    """복원 시각까지의 승인이다. 이미 허가가 나갔거나 취소됐을 수 있다."""


class _Changed(Exception):
    """읽은 뒤에 누가 먼저 바꿨다."""


def _github_id(who):
    match = re.fullmatch(r"github:([1-9][0-9]*)", who)
    if not match:
        raise ValueError("요청자·승인자는 github:<번호>여야 공용 DB에 저장한다")
    return int(match[1])


class SharedPermitStore(_MapStore):
    """클라우드 계정 하나의 위치 하나를 맡는다. 허가의 자원 ID를 그 범위의 `resources` 행으로 잇는다."""

    def __init__(self, database: Database, *, cloud_account_id: str, location: str) -> None:
        self.database, self._scope = database, (cloud_account_id, location)

    def _transact(self, fn, *, write):
        for _ in range(_ATTEMPTS):
            try:
                with self.database.transaction() as tx:
                    before = self._load(tx)
                    records = dict(before)
                    result, changed = fn(records)
                    if changed:
                        self._save(tx, before, records)
                    return result
            except (Duplicate, _Changed):
                continue
            except _ApprovedBeforeRestore:               # 이미 쓴 승인과 같게 거부한다
                return StoreResult(False, PermitCode.PERMIT_ID_CONFLICT)
            except Exception as error:
                if not _from_driver(error):
                    raise
                if error.args[:1] != (_MYSQL_DEADLOCK,):
                    raise PermitStoreUnavailable(f"permit store failed: {type(error).__name__}") from error
        raise PermitStoreBusy("permit store is busy")

    def _load(self, tx):
        rows = tx.all(
            "SELECT p.*, r.resource_id FROM permits p JOIN permit_resources pr ON pr.permit_id = p.permit_id "
            "JOIN resources r ON r.resource_no = pr.resource_no WHERE r.cloud_account_id = ? AND r.location = ?",
            self._scope)
        records = {}
        for row in rows:
            permit = Permit(
                permit_id=row["permit_id"], kind=PermitKind(row["kind"]), resource_ids=(row["resource_id"],),
                action=row["action"], request_id=row["permit_id"],    # 게이트 통과 표는 두 ID가 같다
                requester=None if row["requester_github_id"] is None else f"github:{row['requester_github_id']}",
                approver=f"github:{row['approver_github_id']}", policy_version=row["policy_version"],
                issued_at=datetime.fromisoformat(row["issued_at"]), expires_at=datetime.fromisoformat(row["expires_at"]),
                bound=json.loads(row["bound"]))
            records[permit.permit_id] = PermitRecord(permit, PermitState(row["state"]), bool(row["retry_mark"]))
        return records

    def _save(self, tx, before, records):
        for permit_id, record in records.items():
            old = before.get(permit_id)
            if old is None:
                self._insert(tx, record)
            elif old != record:
                changed = tx.execute(
                    "UPDATE permits SET state = ?, retry_mark = ? WHERE permit_id = ? AND state = ? AND retry_mark = ?",
                    (record.state.value, int(record.retry_marked),
                     permit_id, old.state.value, int(old.retry_marked)))
                if changed != 1:
                    raise _Changed
            else:
                continue
            holding = "resource_no" if record.state in HOLDING_STATES else "NULL"
            tx.execute(f"UPDATE permit_resources SET active_resource_no = {holding} WHERE permit_id = ?", (permit_id,))

    def _insert(self, tx, record):
        permit = record.permit
        if permit.kind is not PermitKind.GATE_PASS or permit.request_id != permit.permit_id:
            raise ValueError("공용 DB에는 게이트 통과 표만 저장한다")
        found = tx.all("SELECT resource_no FROM resources WHERE cloud_account_id = ? AND location = ? AND resource_id = ?",
                       (*self._scope, permit.resource_ids[0]))
        if len(found) != 1:
            raise ValueError("resources에 한 번만 등록된 자원이어야 한다")
        # 잠그고 읽는다: 복원 정리와 겹치면 어느 한쪽이 기다려, 정리 뒤에 옛 승인의 허가가 남지 않는다
        restored = tx.one("SELECT restored_at FROM db_restores ORDER BY restored_at DESC LIMIT 1" + tx.for_update)
        approved_at = permit.bound.get("approved_at")
        if restored is not None and (approved_at is None or datetime.fromisoformat(approved_at)
                                     <= datetime.fromisoformat(restored["restored_at"])):
            raise _ApprovedBeforeRestore
        data = permit.to_dict()
        tx.insert(
            "permits", permit_id=permit.permit_id, kind=permit.kind.value, state=record.state.value, action=permit.action,
            requester_github_id=None if permit.requester is None else _github_id(permit.requester),
            approver_github_id=_github_id(permit.approver), policy_version=permit.policy_version,
            issued_at=data["issued_at"], expires_at=data["expires_at"], bound=json.dumps(data["bound"], sort_keys=True),
            retry_mark=int(record.retry_marked))    # 만료 삭제의 알림·응답 세대 칸은 아직 받지 않는다(D-144 ⑭)
        tx.insert("permit_resources", permit_id=permit.permit_id, resource_no=found[0]["resource_no"])


def void_restored_permits(database: Database, *, now: datetime) -> dict:
    """백업을 복원한 뒤 한 번 실행한다(D-123 ⑩ ㉡, 허가 표 설계 3-5). 복원된 허가는 모두 다시 승인받는다.

    순서: 공용 선점의 `freeze` → 이 함수 → `cutover`(`shared_claims`). 모든 범위가 동결(`ready`=0)된 상태가 아니면 거부한다.
    `만료됨`은 자원을 붙잡지 않는다. 실제로는 결과 불명인 자원은 `cutover`가 외부 원장을 보고 점유해 삭제 호출만 막는다.
    새로 승인받은 허가의 실행 확정과 그 뒤의 서버 중지·스냅샷은 막지 못한다(K-96).

    `발급됨`은 만료 시각 전이라도 `만료됨`으로 닫는다. 백업 뒤에 끝났거나 취소된 허가가 되살아났을 수 있어서다.
    `실행 확정`은 호출이 나갔는지 알 수 없어 `결과 불명`으로 두고 자원을 계속 막는다. 그 밖의 상태는 바꾸지 않는다.
    `now`는 `db_restores`에 남는다. 그때까지의 승인으로는 새 허가를 발급하지 않는다.
    """
    if now.tzinfo is None:
        raise ValueError("시각에는 시간대가 있어야 한다")
    with database.transaction() as tx:
        epochs = tx.all("SELECT ready FROM guard_epoch" + tx.for_update)    # 행을 잡아 두어 그사이 cutover가 열지 못하게 한다
        if not epochs or any(row["ready"] != 0 for row in epochs):
            raise RestoreNotFrozen("모든 범위를 freeze한 뒤, cutover 전에 실행한다")
        tx.insert("db_restores", restored_at=timestamp(now))    # 허가를 닫기 전에 적어, 겹친 발급이 먼저 끝나기를 기다린다
        expired = tx.execute("UPDATE permits SET state = ? WHERE state = ?",
                             (PermitState.EXPIRED.value, PermitState.ISSUED.value))
        unknown = tx.execute("UPDATE permits SET state = ? WHERE state = ?",
                             (PermitState.UNKNOWN.value, PermitState.CONFIRMED.value))
    return {"expired": expired, "unknown": unknown}
