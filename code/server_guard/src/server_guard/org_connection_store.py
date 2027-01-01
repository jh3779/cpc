"""기관 AWS 연결을 공용 DB에 저장한다(`cloud_accounts`, D-131 ①·D-137 ⑥). `org_registration.ConnectionStore`의 약속을 따른다.

- 태그 접두어는 `institutions.tag_prefix`에 한 번만 적는다. 이미 다른 값이 있으면 거부한다.
- 계정 번호가 두 연결에 묶이지 않는 것과 External ID가 겹치지 않는 것은 DB의 고유 제약이 지킨다.
- 「계정이 묶인 적 없는 등록 대기는 기관마다 하나」는 기관 행을 잠근 뒤에 본다. 쓰기는 모두 기관 행을 먼저 잠근다.
- 통과한 점검의 결과와 시각이 다 있고 역할·템플릿·접두어가 지금 규칙에 맞는 행만 쓸 수 있는 연결이다. 나머지는 등록을 기다리는 것으로
  보인다 — 옛 DB에서 옮긴 연결(점검 기록이 없다)도 새 점검을 통과해야 쓴다.
- 서버는 `RecordedConnectionStore`로 쓴다. 누가 바꿨는지를 감사 기록에 남기지 못하면 저장하지 않는다(`org_audit`).
- 끊을 때는 달라진 칸만 쓴다. 지금 규칙으로 읽지 못하는 행의 역할 ARN과 점검 결과도 남고, 다시 열 때 비운다.

`binding`·`hold`는 `org_session.OrgCloud`의 `resolve_plan`·`hold_connection` 자리에 넣는다. 둘 다 같은 표(소속·계획·연결·기관)를 읽는다.
`hold`는 그 행들의 공유 잠금이라, 잡고 있는 동안 연결 해제·재연결·소속 회수는 저장되지 않고 기다린다. 오래 걸리면 기다리던 쪽이 실패한다.
DB 접속이 끊기면 잠금도 풀린다. 그래서 `hold`가 주는 함수로 삭제 직전에 한 번 더 확인한다. 그 확인이 끝나고 삭제를
보내기까지의 틈에 끊기는 것은 막지 못하고, 이미 보낸 삭제 호출은 되돌리지 못한다.
SQLite는 시험과 로컬용이다. 잡고 있는 동안 `Database.transaction()`은 읽기만 해도 끝나지 못해, 허가까지 같은 SQLite에 두면 삭제가 거부된다.
"""
from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager
from datetime import datetime
from typing import Any
from uuid import uuid4

from .audit import FileAuditLog
from .db import Database, Duplicate, Transaction
from .discord_delivery_shared import timestamp
from .org_audit import OrgAudit
from .org_aws import PURPOSES, CloudAccountConflict, OrgAwsError, OrgCloudAccount
from .org_members import ACTIVE, MANAGER
from .org_read_guard import ReadBinding
from .org_registration import Connection, ConnectionNotFound, ConnectionStateError

_SELECT = ("SELECT c.*, i.tag_prefix FROM cloud_accounts c JOIN institutions i ON i.institution_id = c.institution_id "
           "WHERE c.provider = 'aws' AND c.institution_id = ?")          # 같은 표에 다른 클라우드의 연결도 있다
_WAITING = " AND c.account_ref IS NULL AND c.disconnected_at IS NULL"    # 계정이 묶인 적 없는 등록 대기
_BINDING = ("SELECT c.*, i.tag_prefix, m.member_id, m.membership_version, p.plan_id FROM plan_owners p "
            "JOIN cloud_accounts c ON c.cloud_account_id = p.cloud_account_id JOIN institutions i ON i.institution_id = c.institution_id "
            "JOIN members m ON m.institution_id = c.institution_id "
            "WHERE p.plan_id = ? AND m.member_id = ? AND m.status = 'active' AND c.institution_id = ? AND c.provider = 'aws'")

PASSED = "passed"                                                       # `check_result`의 「통과」. 이 모듈은 다른 값을 적지 않는다


class SharedConnectionStore:
    def __init__(self, database: Database) -> None:
        self._database = database

    def open_pending(self, new: Connection) -> Connection:
        def add(tx: Transaction) -> tuple[Connection, bool]:
            prefix = self._lock_institution(tx, new.org_ref)
            if prefix is None:
                tx.execute("UPDATE institutions SET tag_prefix = ? WHERE institution_id = ?", (new.tag_prefix, new.org_ref))
            elif prefix != new.tag_prefix:
                raise ConnectionStateError("이 기관의 태그 접두어와 다르다 — 접두어는 정한 뒤 바꾸지 않는다")
            waiting = tx.one(_SELECT + _WAITING, (new.org_ref,))
            if waiting is not None:
                return _connection(waiting), False
            try:
                tx.insert("cloud_accounts", cloud_account_id=new.connection_id, institution_id=new.org_ref, provider="aws", **_columns(new))
            except Duplicate:
                raise CloudAccountConflict("이미 있는 연결 ID거나 다른 연결이 쓰는 External ID다 — 연결마다 새로 발급한다") from None
            return new, True

        return self._change(new, add)

    def get(self, org_ref: str, connection_id: str) -> Connection:
        with self._database.transaction() as tx:
            row = tx.one(_SELECT + " AND c.cloud_account_id = ?", (org_ref, connection_id))
        if row is None:
            raise ConnectionNotFound()
        return _connection(row)

    def connections(self, org_ref: str) -> list[Connection]:
        with self._database.transaction() as tx:
            return [_connection(row) for row in tx.all(_SELECT + " ORDER BY c.cloud_account_id", (org_ref,))]

    def swap(self, new: Connection, *, expected_version: int) -> None:
        def write(tx: Transaction) -> tuple[Connection, bool]:
            self._lock_institution(tx, new.org_ref)
            row = tx.one(_SELECT + " AND c.cloud_account_id = ?", (new.org_ref, new.connection_id))
            if row is None:
                raise ConnectionNotFound()
            if row["connection_version"] != expected_version or new.version != expected_version + 1:
                raise ConnectionStateError("그사이 연결이 바뀌었다 — 다시 시도한다")
            if new.account_id is None and new.disconnected_at is None and tx.all(
                    _SELECT + _WAITING + " AND c.cloud_account_id <> ?", (new.org_ref, new.connection_id)):
                raise ConnectionStateError("이미 등록을 기다리는 새 연결이 있다 — 그 연결로 등록하거나 먼저 끊는다")
            columns = _columns(new)
            if new.disconnected_at is not None:                          # 읽지 못한 칸을 지우지 않게, 읽은 것과 달라진 칸만 쓴다
                seen = _columns(_connection(row))
                columns = {name: value for name, value in columns.items() if value != seen[name]}
            try:
                tx.execute(f"UPDATE cloud_accounts SET {', '.join(f'{name} = ?' for name in columns)} WHERE cloud_account_id = ?",
                           (*columns.values(), new.connection_id))
            except Duplicate:                                            # DB의 문구에는 계정 번호가 들어 있어 잇지 않는다
                raise CloudAccountConflict("이 AWS 계정이나 External ID는 이미 다른 연결에 묶여 있다") from None
            return new, True

        self._change(new, write)

    def check_started(self, current: Connection) -> Callable[[str], None]:
        return lambda _outcome: None

    def _change(self, new: Connection, work: Callable[[Transaction], tuple[Connection, bool]]) -> Connection:
        """`work(tx)`는 (돌려줄 연결, 바꿨는지)를 준다."""
        with self._database.transaction() as tx:
            return work(tx)[0]

    def resolve(self, org_ref: str, account_id: str) -> OrgCloudAccount:
        with self._database.transaction() as tx:
            row = tx.one(_SELECT + " AND c.account_ref = ?", (org_ref, account_id))
        found = None if row is None else _connection(row)
        if found is None or found.state != "usable":
            raise OrgAwsError("이 기관에 연결된 계정이 아니다")
        return found.account

    # ---- 요청 한 건의 소속·연결·계획 ----
    def binding(self, member: str, org_ref: str, account_id: str | None, plan_id: str) -> ReadBinding:
        """지금 그 기관의 활성 회원이고, 계획이 그 기관의 쓸 수 있는 연결에 속할 때만 준다. 처음 묶을 때는 `account_id`를 None으로 둔다."""
        with self._reading() as tx:
            return _binding(tx.one(_BINDING, (plan_id, member, org_ref)), member, org_ref, account_id, plan_id)

    @contextmanager
    def hold(self, expected: ReadBinding, plan_id: str) -> Iterator[Callable[[], None]]:
        """`expected`가 지금도 그대로일 때만 열린다. 열려 있는 동안 소속·계획·연결·기관 행의 변경은 저장되지 않고 기다린다.

        주는 함수는 같은 접속에서 잠금과 대조를 되풀이한다. 접속이 끊겼거나 그사이 연결이 바뀌었으면 예외를 낸다."""
        with self._reading() as tx:
            if not self._database.mysql and tx.one("PRAGMA journal_mode")["journal_mode"] == "wal":
                raise PermissionError("WAL에서는 읽는 동안의 저장을 막지 못한다")
            for_share = " FOR SHARE" if self._database.mysql else ""
            # 쓰는 쪽처럼 기관 행부터 잠근다 — 순서가 다르면 연결 해제와 서로를 기다린다.
            tx.one("SELECT institution_id FROM institutions WHERE institution_id = ?" + for_share, (expected.org,))

            def still_held() -> None:
                row = tx.one(_BINDING + for_share, (plan_id, expected.member, expected.org))
                if _binding(row, expected.member, expected.org, expected.account.account_id, plan_id) != expected:
                    raise PermissionError("inactive binding")
            still_held()
            yield still_held

    @contextmanager
    def _reading(self) -> Iterator[Transaction]:
        if self._database.mysql:
            with self._database.transaction() as tx:
                yield tx
            return
        # SQLite의 `transaction()`은 쓰기 잠금이라 서로를 막는다. 읽기 트랜잭션은 다른 읽기는 두고 저장만 막는다.
        with closing(self._database._connect()) as connection, closing(connection.cursor()) as cursor:
            cursor.execute("BEGIN")
            yield Transaction(cursor, False)

    @staticmethod
    def _lock_institution(tx: Any, org_ref: str) -> str | None:
        row = tx.one("SELECT tag_prefix FROM institutions WHERE institution_id = ?" + tx.for_update, (org_ref,))
        if row is None:
            raise ConnectionNotFound()
        return row["tag_prefix"]


class RecordedConnectionStore(SharedConnectionStore):
    """담당 기관 회원 한 사람이 쓰는 저장소. 바꿀 때마다 그 사람의 회원 번호를 `org_changed`로 남긴다. `github_id`는 요청한 사람의 GitHub 숫자 ID다.

    기관 행을 잠근 채 담당인지 다시 보므로, 저장하는 순간에 담당이 아니면 `ConnectionNotFound`다. 바뀐 것이 없으면 남기지 않는다.
    기록에는 연결 번호와 판만 넣는다. External ID·계정 번호·역할 ARN은 넣지 않는다(D-141 ④).

    기록한 뒤 저장을 확정하기 전에 프로세스가 죽으면 저장되지 않은 변경의 줄이 남는다. 판은 저장될 때만 1 오르므로 DB와 대조하면 가려진다:
    DB의 판보다 높은 줄(또는 DB에 없는 연결의 줄)은 저장되지 않았고, 같은 연결에 판이 같은 줄이 여럿이면 `cancelled`가 붙지 않은 마지막 줄이 저장된 것이다.

    점검은 `connection_check_started`와 그 결과(`connection_check_passed`·`_failed`·`_error`)를 같은 `request_id`로 남긴다.
    결과가 없는 점검은 끝나기 전에 멈춘 것이고, AWS를 불렀을 수 있다."""

    def __init__(self, database: Database, audit: FileAuditLog, github_id: int) -> None:
        super().__init__(database)
        self._log, self._audit, self._github_id = audit, OrgAudit(database, audit), github_id

    def check_started(self, current: Connection) -> Callable[[str], None]:
        with self._database.transaction() as tx:
            who = self._manager(tx, current.org_ref)
        number, details = uuid4().hex, {**who, "connection_id": current.connection_id, "connection_version": current.version}

        def record(step: str) -> None:
            self._log.append("org_changed", request_id=number, actor="human", code=f"connection_check_{step}", details=details)
        record("started")
        return record

    def _change(self, new: Connection, work: Callable[[Transaction], tuple[Connection, bool]]) -> Connection:
        def recorded(tx: Transaction, _number: str = "") -> tuple[Connection, dict[str, Any] | None]:   # 시도 번호를 함께 주는 `change`(#653)에서도 돈다
            self._lock_institution(tx, new.org_ref)                      # 회원을 바꾸는 쪽도 이 행을 먼저 잠근다
            who = self._manager(tx, new.org_ref)
            result, changed = work(tx)
            return result, {**who, "connection_id": new.connection_id, "connection_version": new.version} if changed else None

        return self._audit.change(_code(new), recorded, lambda _: self._is_saved(new), unknown="연결을 저장했는지 확인하지 못했다")

    def _manager(self, tx: Transaction, org_ref: str) -> dict[str, str]:
        row = tx.one("SELECT member_id, institution_id, role, status FROM members WHERE institution_id = ? AND github_id = ?",
                     (org_ref, self._github_id))
        if row is None or (row["institution_id"], row["role"], row["status"]) != (org_ref, MANAGER, ACTIVE):   # MySQL은 끝의 빈칸을 무시하고 찾는다
            raise ConnectionNotFound()
        return {"actor_id": row["member_id"], "actor_role": row["role"], "institution_id": org_ref}

    def _is_saved(self, new: Connection) -> bool | None:
        with self._database.transaction() as tx:
            self._lock_institution(tx, new.org_ref)                      # 끊긴 접속의 저장이 아직 끝나지 않았으면 여기서 기다린다
            row = tx.one(_SELECT + " AND c.cloud_account_id = ?", (new.org_ref, new.connection_id))
        if row is None or row["connection_version"] < new.version:
            return False
        if row["connection_version"] > new.version:                      # 그사이 또 바뀌었다. 이 변경이 그 앞에 있었는지는 알 수 없다
            return None
        return _columns(_connection(row)) == _columns(new)


def _code(new: Connection) -> str:
    if new.disconnected_at is not None:
        return "connection_disconnected"
    if new.account is not None:
        return "connection_registered"
    return "connection_opened" if new.version == 1 else "connection_reopened"


def _columns(connection: Connection) -> dict[str, Any]:
    account = connection.account
    return {"account_ref": connection.account_id, "external_id": connection.external_id, "template_version": connection.template_version,
            **{f"{p}_role_ref": None if account is None else account.role_arn(p) for p in PURPOSES},
            "region": connection.region, "checked_at": None if connection.checked_at is None else timestamp(connection.checked_at),
            "check_result": None if account is None else PASSED, "connection_version": connection.version,
            "disconnected_at": None if connection.disconnected_at is None else timestamp(connection.disconnected_at)}


def _connection(row: dict[str, Any]) -> Connection:
    return Connection(connection_id=row["cloud_account_id"], org_ref=row["institution_id"], tag_prefix=row["tag_prefix"],
                      template_version=row["template_version"], external_id=row["external_id"], version=row["connection_version"],
                      account_id=row["account_ref"], account=_account(row), region=row["region"],
                      checked_at=_time(row["checked_at"]), disconnected_at=_time(row["disconnected_at"]))


def _binding(row: dict[str, Any] | None, member: str, org_ref: str, account_id: str | None, plan_id: str) -> ReadBinding:
    connection = None if row is None else _connection(row)
    if (connection is None or connection.state != "usable" or not connection.region
            or (row["member_id"], connection.org_ref, row["plan_id"]) != (member, org_ref, plan_id)      # MySQL은 끝의 빈칸을 무시하고 찾는다
            or account_id not in (None, connection.account_id)):
        raise PermissionError("no binding")
    return ReadBinding(member, org_ref, row["membership_version"], connection.version, connection.account, frozenset({connection.region}),
                       connection.template_version)


def _account(row: dict[str, Any]) -> OrgCloudAccount | None:
    if row["check_result"] != PASSED or row["checked_at"] is None:
        return None
    try:
        return OrgCloudAccount(org_ref=row["institution_id"], account_id=row["account_ref"], tag_prefix=row["tag_prefix"],
                               external_id=row["external_id"], template_version=row["template_version"],
                               **{f"{p}_role_arn": row[f"{p}_role_ref"] for p in PURPOSES})
    except OrgAwsError:
        return None


def _time(value: str | None) -> datetime | None:
    return None if value is None else datetime.fromisoformat(value)
