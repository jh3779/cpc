"""연결된 기관 AWS 계정을 하루 한 번 읽어 만료일을 공용 DB에 적는다. 읽기 역할만 쓰고 클라우드는 바꾸지 않는다.

계정마다 연결 확인 → 감사 기록에 시작 → 읽기 역할 맡기 → 종류별 조회와 저장(`sweep_account`) → 감사 기록에 결과 순서로 한다.
- 시작을 기록하지 못하면 그 계정을 읽지 않는다. 한 계정이 실패해도 다음 계정은 계속 읽는다.
- 저장하기 직전에 `sweep_account`가 연결 버전을 다시 본다. 연결은 바뀔 때마다 버전이 오르므로, 그사이 바뀌었으면 읽은 결과를 버린다.
- 읽지 못한 자원은 지워진 것으로 치지 않고 `leave_out`에 넣어, 다시 읽을 때까지 만료 알림을 보내지 않는다.

기본은 꺼져 있다. 부르는 코드가 없고, 부르는 쪽이 `sts`를 넘겨야만 돈다. `sts`는 `broker_sts.broker_sts_client`로 만든 것만 쓴다.
실제 AWS에서 처음 돌리기 전에 `jh3779`에게 알린다(#316, 2026-12-29).
"""
from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any
from uuid import uuid4

from .audit import AuditLog
from .db import Database, Duplicate, timestamp
from .expiry_sweep import GLOBAL_KINDS, SWEEP_KINDS, Sweep, sweep_account
from .org_aws import AwsSession, assume_org_role
from .org_connection_store import SharedConnectionStore

SESSION_NAME = "cpc-daily-read"           # 기관의 CloudTrail에 남는 이름
AUDIT_FILE = "org_inventory_read.jsonl"   # 이 기록만 두는 파일
READ_KINDS = tuple(kind for kind in SWEEP_KINDS if kind != "db_snapshot")      # 기관 템플릿의 읽기 역할에 DB 스냅샷 목록 권한이 없다

_log = logging.getLogger(__name__)


@dataclass(frozen=True)
class AccountRead:
    location: str
    sweep: Sweep

    @property
    def complete(self) -> bool:
        """모든 종류를 읽어 저장했는가. 아니면 다음 차례에 이 계정을 다시 읽는다."""
        return not (self.sweep.busy or self.sweep.discarded or self.sweep.unchecked)


@dataclass(frozen=True)
class DailyRead:
    """오늘 읽은 결과. 태그는 DB에 없어, 만료 알림을 고를 때 이 값을 `due_alerts`에 넘긴다."""
    accounts: Mapping[str, AccountRead] = field(default_factory=dict)      # 연결 ID → 마지막으로 읽은 결과
    failed: Mapping[str, str] = field(default_factory=dict)                # 읽기 시작하지 못했거나 도중에 멈춘 연결 ID → 오류 클래스 이름
    untouched: frozenset[int] = field(default_factory=frozenset)           # 만료일이 있는데 `accounts`가 보지 않은 계정·위치의 자원
    unreadable: frozenset[int] = field(default_factory=frozenset)          # 연결된 AWS 계정인데 이번에 읽지 못한 자원(`leave_out`에도 있다)

    @property
    def complete(self) -> bool:
        return not self.failed and all(read.complete for read in self.accounts.values())

    @property
    def leave_out(self) -> frozenset[int]:
        return self.untouched.union(*(read.sweep.leave_out for read in self.accounts.values()))

    @property
    def keep_tagged(self) -> frozenset[int]:
        return frozenset().union(*(read.sweep.keep_tagged for read in self.accounts.values()))


class ConnectionNotUsable(Exception):
    """계정 점검을 다시 통과해야 쓸 수 있는 연결이다."""


def default_cloud(session: AwsSession) -> Any:
    from .boto3_cloud import Boto3Cloud
    return Boto3Cloud(session.region, session=session.session)


def read_accounts(database: Database, *, sts: Any, audit: AuditLog, now: Callable[[], datetime], previous: DailyRead | None = None,
                  cloud_factory: Callable[[AwsSession], Any] = default_cloud) -> DailyRead:
    """연결된 계정을 차례로 읽는다. `previous`를 주면 그때 모두 읽은 계정은 건너뛰고, 못 읽은 것이 있던 계정만 처음부터 다시 읽는다.

    `previous`에는 같은 날의 결과만 넘긴다. 다음 날에는 태그가 바뀌었을 수 있어 비워 둔다.
    """
    accounts, failed, at = {}, {}, now()
    for org_ref, connection_id in _connected(database):
        before = previous.accounts.get(connection_id) if previous else None
        if before is not None and before.complete:
            accounts[connection_id] = before
            continue
        try:
            accounts[connection_id] = _read_account(database, org_ref, connection_id, sts, audit, now, cloud_factory)
        except Exception as error:                       # 한 기관의 실패가 다음 기관을 막지 않게 한다. 오류 문구에는 계정 번호가 있을 수 있다
            failed[connection_id] = type(error).__name__
    _record_unread(database, accounts, failed, at)
    return DailyRead(accounts, failed, _untouched(database, accounts), _unreadable(database, accounts, failed))


def _connected(database: Database) -> list[tuple[str, str]]:
    with database.transaction() as tx:
        return [(row["institution_id"], row["cloud_account_id"]) for row in tx.all(
            "SELECT institution_id, cloud_account_id FROM cloud_accounts WHERE provider = 'aws' AND account_ref IS NOT NULL "
            "AND disconnected_at IS NULL ORDER BY cloud_account_id")]


def _untouched(database: Database, accounts: Mapping[str, AccountRead]) -> frozenset[int]:
    with database.transaction() as tx:
        rows = tx.all("SELECT resource_no, cloud_account_id, location FROM resources WHERE expires_at IS NOT NULL")
    return frozenset(row["resource_no"] for row in rows if (read := accounts.get(row["cloud_account_id"])) is None
                     or row["location"] not in (read.location, "global"))


def _record_unread(database: Database, accounts: Mapping[str, AccountRead], failed: Mapping[str, str], at: datetime) -> None:
    """못 읽은 종류를 처음 못 읽은 때와 함께 `unread_kinds`에 남기고, 읽힌 종류는 지운다. 이미 있는 행의 때는 바꾸지 않는다.
    다른 실행이 읽는 중이거나(`busy`) 결과를 버린(`discarded`) 계정은 건드리지 않는다."""
    unread, read = [], []
    for connection_id, account in accounts.items():
        if account.sweep.busy or account.sweep.discarded:
            continue
        unread += [(connection_id, account.location, kind) for kind, _ in account.sweep.unchecked]
        read += [(connection_id, account.location, kind) for kind, _ in account.sweep.counts]
    if failed:
        with database.transaction() as tx:
            regions = {row["cloud_account_id"]: row["region"] for row in tx.all("SELECT cloud_account_id, region FROM cloud_accounts")}
        unread += [(connection_id, regions[connection_id], kind) for connection_id in failed if regions.get(connection_id)
                   for kind in READ_KINDS]
    for connection_id, location, kind in read:
        with database.transaction() as tx:
            tx.execute("DELETE FROM unread_kinds WHERE cloud_account_id = ? AND location = ? AND resource_kind = ?",
                       (connection_id, "global" if kind in GLOBAL_KINDS else location, kind))
    for connection_id, location, kind in unread:
        try:
            with database.transaction() as tx:
                tx.insert("unread_kinds", cloud_account_id=connection_id, location="global" if kind in GLOBAL_KINDS else location,
                          resource_kind=kind, unread_since=timestamp(at))
        except Duplicate:
            pass


def _unreadable(database: Database, accounts: Mapping[str, AccountRead], failed: Mapping[str, str]) -> frozenset[int]:
    """못 읽은 종류의 자원과, 읽지 못한 계정의 자원. 다른 실행이 읽고 있거나(`busy`) 결과를 버린(`discarded`) 계정은 넣지 않는다.
    곧 다시 읽으면 알 수 있다."""
    found = frozenset().union(*(read.sweep.unread for read in accounts.values() if not (read.sweep.busy or read.sweep.discarded)))
    if not failed:
        return found
    with database.transaction() as tx:
        rows = tx.all("SELECT resource_no, cloud_account_id FROM resources WHERE expires_at IS NOT NULL")
    return found | frozenset(row["resource_no"] for row in rows if row["cloud_account_id"] in failed)


def _read_account(database: Database, org_ref: str, connection_id: str, sts: Any, audit: AuditLog, now: Callable[[], datetime],
                  cloud_factory: Callable[[AwsSession], Any]) -> AccountRead:
    connection = SharedConnectionStore(database).get(org_ref, connection_id)
    if connection.state != "usable":
        raise ConnectionNotUsable
    number = uuid4().hex                                 # 번호가 같은 두 줄이 한 번 읽은 시작과 결과다

    def record(code: str, **result: Any) -> None:
        audit.append("org_inventory_read", request_id=number, code=code, details={
            "institution_id": org_ref, "cloud_account_id": connection_id, "connection_version": connection.version,
            "session_name": SESSION_NAME, **result})

    def finish(code: str, **result: Any) -> None:
        try:
            record(code, **result)
        except Exception as error:                       # 읽은 내용은 이미 저장됐다. 결과 줄이 없는 시작 줄로 드러난다
            _log.warning("기관 계정을 읽은 결과를 감사 기록에 남기지 못했다: %s", type(error).__name__)

    record("started")
    try:
        session = assume_org_role(connection.account, "read", sts=sts, session_name=SESSION_NAME, region=connection.region)
        sweep = sweep_account(database, cloud_factory(session), cloud_account_id=connection_id, location=connection.region, now=now(),
                              connection_version=connection.version, kinds=READ_KINDS)
    except Exception as error:
        finish("failed", error=type(error).__name__)
        raise
    finish("busy" if sweep.busy else "discarded" if sweep.discarded else "partial" if sweep.unchecked else "read",
           counts=dict(sweep.counts), unchecked=dict(sweep.unchecked))
    return AccountRead(connection.region, sweep)


__all__ = ["AUDIT_FILE", "READ_KINDS", "SESSION_NAME", "AccountRead", "ConnectionNotUsable", "DailyRead", "read_accounts"]
