"""기관 AWS 연결을 공용 DB에 저장한다(`cloud_accounts`, D-131 ①·D-137 ⑥). `org_registration.ConnectionStore`의 약속을 따른다.

- 태그 접두어는 `institutions.tag_prefix`에 한 번만 적는다. 이미 다른 값이 있으면 거부한다.
- 계정 번호가 두 연결에 묶이지 않는 것과 External ID가 겹치지 않는 것은 DB의 고유 제약이 지킨다.
- 「계정이 묶인 적 없는 등록 대기는 기관마다 하나」는 기관 행을 잠근 뒤에 본다. 쓰기는 모두 기관 행을 먼저 잠근다.
- 통과한 점검의 결과와 시각이 다 있고 역할·템플릿·접두어가 지금 규칙에 맞는 행만 쓸 수 있는 연결이다. 나머지는 등록을 기다리는 것으로
  보인다 — 옛 DB에서 옮긴 연결(점검 기록이 없다)도 새 점검을 통과해야 쓴다.
- 끊을 때는 달라진 칸만 쓴다. 지금 규칙으로 읽지 못하는 행의 역할 ARN과 점검 결과도 남고, 다시 열 때 비운다.

아직 하지 않는 것: 삭제하는 동안 연결 해제를 막는 임대(`org_session.OrgCloud`의 `hold_connection`)는 소속·계획 표까지 함께 봐야 해서 없다.
"""
from __future__ import annotations

from datetime import datetime
from typing import Any

from .db import Database, Duplicate
from .discord_delivery_shared import timestamp
from .org_aws import PURPOSES, CloudAccountConflict, OrgAwsError, OrgCloudAccount
from .org_registration import Connection, ConnectionNotFound, ConnectionStateError

_SELECT = ("SELECT c.*, i.tag_prefix FROM cloud_accounts c JOIN institutions i ON i.institution_id = c.institution_id "
           "WHERE c.provider = 'aws' AND c.institution_id = ?")          # 같은 표에 다른 클라우드의 연결도 있다
_WAITING = " AND c.account_ref IS NULL AND c.disconnected_at IS NULL"    # 계정이 묶인 적 없는 등록 대기

_PASSED = "passed"                                                       # `check_result`의 「통과」. 이 모듈은 다른 값을 적지 않는다


class SharedConnectionStore:
    def __init__(self, database: Database) -> None:
        self._database = database

    def open_pending(self, new: Connection) -> Connection:
        try:
            with self._database.transaction() as tx:
                prefix = self._lock_institution(tx, new.org_ref)
                if prefix is None:
                    tx.execute("UPDATE institutions SET tag_prefix = ? WHERE institution_id = ?", (new.tag_prefix, new.org_ref))
                elif prefix != new.tag_prefix:
                    raise ConnectionStateError("이 기관의 태그 접두어와 다르다 — 접두어는 정한 뒤 바꾸지 않는다")
                waiting = tx.one(_SELECT + _WAITING, (new.org_ref,))
                if waiting is not None:
                    return _connection(waiting)
                tx.insert("cloud_accounts", cloud_account_id=new.connection_id, institution_id=new.org_ref, provider="aws", **_columns(new))
                return new
        except Duplicate:
            raise CloudAccountConflict("이미 있는 연결 ID거나 다른 연결이 쓰는 External ID다 — 연결마다 새로 발급한다") from None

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
        columns = _columns(new)
        try:
            with self._database.transaction() as tx:
                self._lock_institution(tx, new.org_ref)
                row = tx.one(_SELECT + " AND c.cloud_account_id = ?", (new.org_ref, new.connection_id))
                if row is None:
                    raise ConnectionNotFound()
                if row["connection_version"] != expected_version or new.version != expected_version + 1:
                    raise ConnectionStateError("그사이 연결이 바뀌었다 — 다시 시도한다")
                if new.account_id is None and new.disconnected_at is None and tx.all(
                        _SELECT + _WAITING + " AND c.cloud_account_id <> ?", (new.org_ref, new.connection_id)):
                    raise ConnectionStateError("이미 등록을 기다리는 새 연결이 있다 — 그 연결로 등록하거나 먼저 끊는다")
                if new.disconnected_at is not None:                       # 읽지 못한 칸을 지우지 않게, 읽은 것과 달라진 칸만 쓴다
                    seen = _columns(_connection(row))
                    columns = {name: value for name, value in columns.items() if value != seen[name]}
                tx.execute(f"UPDATE cloud_accounts SET {', '.join(f'{name} = ?' for name in columns)} WHERE cloud_account_id = ?",
                           (*columns.values(), new.connection_id))
        except Duplicate:                                                # DB의 문구에는 계정 번호가 들어 있어 잇지 않는다
            raise CloudAccountConflict("이 AWS 계정이나 External ID는 이미 다른 연결에 묶여 있다") from None

    def resolve(self, org_ref: str, account_id: str) -> OrgCloudAccount:
        with self._database.transaction() as tx:
            row = tx.one(_SELECT + " AND c.account_ref = ?", (org_ref, account_id))
        found = None if row is None else _connection(row)
        if found is None or found.state != "usable":
            raise OrgAwsError("이 기관에 연결된 계정이 아니다")
        return found.account

    @staticmethod
    def _lock_institution(tx: Any, org_ref: str) -> str | None:
        row = tx.one("SELECT tag_prefix FROM institutions WHERE institution_id = ?" + tx.for_update, (org_ref,))
        if row is None:
            raise ConnectionNotFound()
        return row["tag_prefix"]


def _columns(connection: Connection) -> dict[str, Any]:
    account = connection.account
    return {"account_ref": connection.account_id, "external_id": connection.external_id, "template_version": connection.template_version,
            **{f"{p}_role_ref": None if account is None else account.role_arn(p) for p in PURPOSES},
            "region": connection.region, "checked_at": None if connection.checked_at is None else timestamp(connection.checked_at),
            "check_result": None if account is None else _PASSED, "connection_version": connection.version,
            "disconnected_at": None if connection.disconnected_at is None else timestamp(connection.disconnected_at)}


def _connection(row: dict[str, Any]) -> Connection:
    return Connection(connection_id=row["cloud_account_id"], org_ref=row["institution_id"], tag_prefix=row["tag_prefix"],
                      template_version=row["template_version"], external_id=row["external_id"], version=row["connection_version"],
                      account_id=row["account_ref"], account=_account(row), region=row["region"],
                      checked_at=_time(row["checked_at"]), disconnected_at=_time(row["disconnected_at"]))


def _account(row: dict[str, Any]) -> OrgCloudAccount | None:
    if row["check_result"] != _PASSED or row["checked_at"] is None:
        return None
    try:
        return OrgCloudAccount(org_ref=row["institution_id"], account_id=row["account_ref"], tag_prefix=row["tag_prefix"],
                               external_id=row["external_id"], template_version=row["template_version"],
                               **{f"{p}_role_arn": row[f"{p}_role_ref"] for p in PURPOSES})
    except OrgAwsError:
        return None


def _time(value: str | None) -> datetime | None:
    return None if value is None else datetime.fromisoformat(value)
