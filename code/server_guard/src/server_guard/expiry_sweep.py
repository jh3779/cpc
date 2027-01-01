"""클라우드의 만료일을 공용 DB `resources`에 적는다. 만료 알림은 이 값만 보고 계산한다.

- `record_expiry`: 자원을 만들거나 태그를 읽었을 때 만료일을 바로 적는다.
- `sweep_account`: 하루 한 번 클라우드를 읽어 CPC 밖에서 만들거나 바꾼 자원을 찾고, 만료일을 모르는 자원도 등록한다.

아직 서비스에 연결하지 않았다. 보낼 알림은 `expiry_alerts.py`가 고른다.
"""
from __future__ import annotations

import uuid
from collections.abc import Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from enum import StrEnum
from typing import Any

from .db import Database, Duplicate, Transaction
from .detectors import BACKUP_TAG
from .discord_delivery_shared import timestamp
from .discord_responses_shared import end_of_day
from .model import Resource
from .org_connection_store import PASSED
from .resource_inventory import register_inventory
from .resource_registry import register_resource

# 함수와 DB는 기본 전체 조회에 없어 종류를 적어 읽는다. 하나를 못 읽어도 나머지는 본다
SWEEP_KINDS = ("instance", "volume", "snapshot", "log_group", "role", "function", "db_instance", "db_snapshot")
_GLOBAL_KINDS = frozenset({"role"})       # 리전이 없는 자원
_TAGS_UNREAD = frozenset({"log_group", "function"})     # 어댑터가 태그를 읽지 않아(K-52) 비어 있어도 「태그 없음」이 아니다
_LEASE = timedelta(minutes=30)            # 읽던 프로그램이 꺼지면 이 시간 뒤에 다른 실행이 이어받는다


class ExpiryRecord(StrEnum):
    SAME = "same"                         # DB에 적힌 값과 태그가 같다(방금 적은 것 포함)
    DIFFERENT = "different"               # 태그와 DB가 달라도 DB를 그대로 두었다


def _read_tags(tags: Mapping[str, str]) -> tuple[date | None, bool] | None:
    """(만료일, 유지 여부). 알림 대상이 아니거나 날짜를 읽을 수 없으면 None.

    `keep=true`와 만료일이 함께 있으면 만료일을 따른다. 정리 후보를 고르는 `provision_expiry.find_expired`는 그런 자원을 지우지 않게 뺀다.
    """
    if tags.get("env") != "test":
        return None
    try:
        return date.fromisoformat(tags.get("expires") or ""), False
    except ValueError:
        return (None, True) if tags.get("keep") == "true" else None


def _is_backup(kind: str, tags: Mapping[str, str]) -> bool:
    return kind == "snapshot" and BACKUP_TAG in tags     # 복원 검사의 임시 디스크도 같은 태그를 달아 종류까지 본다


def record_expiry(
    database: Database, *, cloud_account_id: str, location: str, resource_type: str, resource_id: str,
    tags: Mapping[str, str], now: datetime,
) -> tuple[int, ExpiryRecord] | None:
    """태그의 만료일을 적고 (자원 번호, 결과)를 돌려준다. 대상이 아닌 태그면 None.

    원본은 태그라, 아무도 연장·유지를 고르지 않은 자원(`response_gen` 0)의 만료일은 AWS에서 바꾼 날짜를 따른다. 고른 적이 있으면 덮어쓰지
    않는다. CPC에서 연장한 값을 옛 태그로 되돌리지 않기 위해서다. `keep` 태그로 적은 「유지」도 고른 것이 아니라서, 만료일 태그가 생기면
    지우고 그 날짜를 적는다. 만료일이 적힌 뒤 만료일 없이 `keep`만 남은 태그는 적지 않는다. CPC가 만든 백업 스냅샷은 대상이 아니다.
    이미 등록된 계획이 있으면 태그의 계획이 달라도 그 계획을 그대로 두고 만료일만 적는다.
    """
    return _record(database, cloud_account_id, location, resource_type, resource_id, tags, now)


def _record(
    database: Any, cloud_account_id: str, location: str, resource_type: str, resource_id: str, tags: Mapping[str, str], now: datetime,
    before: Mapping[tuple[str, str, str], tuple[int, str | None, str | None]] | None = None,
) -> tuple[int, ExpiryRecord] | None:
    """`before`는 클라우드를 읽기 전의 DB다((위치, 종류, ID) → (번호, 만료 시각, 유지 시각)). 주면 그 뒤에 바뀐 값은 덮어쓰지 않는다."""
    found = None if _is_backup(resource_type, tags) else _read_tags(tags)
    if found is None:
        return None
    day, keep = found
    expires_at = None if keep else end_of_day(day)
    plan_id = tags.get("provision-id")
    if plan_id is not None:                              # 태그는 누구나 바꿀 수 있어, 이 계정의 것으로 적힌 계획일 때만 쓴다(D-131 ⑤)
        with database.transaction() as tx:
            plan = tx.one("SELECT plan_id, cloud_account_id FROM plan_owners WHERE plan_id = ?", (plan_id,))
            known = tx.one("SELECT plan_id FROM resources WHERE cloud_account_id = ? AND location = ? "
                           "AND resource_type = ? AND resource_id = ?", (cloud_account_id, location, resource_type, resource_id))
        # MySQL은 끝의 빈칸을 무시하고 찾아 계획 ID도 다시 견준다
        mine = plan is not None and (plan["plan_id"], plan["cloud_account_id"]) == (plan_id, cloud_account_id)
        if not mine or (known is not None and known["plan_id"] is not None):
            plan_id = None
    number = register_resource(
        database, cloud_account_id=cloud_account_id, location=location, resource_type=resource_type,
        resource_id=resource_id, now=now, plan_id=plan_id, expires_at=expires_at, kept_at=now if keep else None)
    with database.transaction() as tx:
        if keep:
            tx.execute("UPDATE resources SET kept_at = ? WHERE resource_no = ? "
                       "AND expires_at IS NULL AND kept_at IS NULL AND response_gen = 0", (timestamp(now), number))
        else:
            row = tx.one("SELECT expires_at, kept_at FROM resources WHERE resource_no = ?" + tx.for_update, (number,))
            now_set = (row["expires_at"], row["kept_at"])
            known = before.get((location, resource_type, resource_id), (number, None, None))[1:] if before is not None else now_set
            if now_set in ((None, None), known):         # 아니면 읽는 동안 `record_expiry`가 더 새 값을 적었다
                tx.execute("UPDATE resources SET expires_at = ?, kept_at = NULL WHERE resource_no = ? AND response_gen = 0",
                           (timestamp(expires_at), number))
        row = tx.one("SELECT expires_at, kept_at FROM resources WHERE resource_no = ?", (number,))
    same = row["kept_at"] is not None if keep else (
        row["expires_at"] is not None and datetime.fromisoformat(row["expires_at"]) == expires_at)
    return number, ExpiryRecord.SAME if same else ExpiryRecord.DIFFERENT


@dataclass(frozen=True)
class Sweep:
    """하루 한 번 읽은 결과. 못 읽은 것을 「없음」으로 치지 않는다.

    `expires`는 올바르지만 `env`가 `test`가 아닌 자원은 알림 대상이 아니라서 만료일을 적지 않고, `without_expiry`에도 넣지 않는다.
    """
    counts: tuple[tuple[str, int], ...] = ()                # 읽은 종류와 자원 개수
    unchecked: tuple[tuple[str, str], ...] = ()             # 읽지 못한 종류와 오류 클래스 이름. 오류 문구에는 계정 번호가 있을 수 있어 넣지 않는다
    busy: bool = False                    # 같은 계정을 다른 실행이 읽고 있어 시작하지 않았다. `unread` 말고는 모두 비어 있다
    discarded: bool = False               # 읽는 동안 기관 연결이 바뀌었거나 다른 실행이 이어받아 아무것도 적지 않았다. 아래 목록은 `unread` 말고는 비어 있다
    different: tuple[int, ...] = ()       # 태그와 DB의 만료·유지가 다른데 DB를 그대로 둔 자원
    gone: frozenset[int] = field(default_factory=frozenset)     # 읽기 전부터 DB에 있었고 만료일이 있는데 클라우드에 없는 자원
    # 클라우드에 있고 DB에 만료일도 있지만 지금 태그로는 알리지 않는 자원. `env`가 `test`가 아니거나, 사람이 답한 적이 없는데 만료일 태그가
    # 없어졌거나 읽을 수 없거나, CPC의 백업 스냅샷이다. DB의 만료일은 지우지 않아 태그가 돌아오면 다시 알린다
    silent: frozenset[int] = field(default_factory=frozenset)
    # 만료일이 있는데 이번에 읽지 못해 지금 태그를 모르는 자원. 못 읽은 종류의 자원이고, `busy`나 `discarded`면 이 계정·위치의 자원 모두다
    unread: frozenset[int] = field(default_factory=frozenset)
    keep_tagged: frozenset[int] = field(default_factory=frozenset)      # 만료일이 있는데 `keep=true` 태그도 있는 자원. 알림에 태그를 지워 달라고 적는다
    failed: tuple[str, ...] = ()          # 만료일을 적지 못한 자원(`종류:ID`)
    without_team: tuple[int, ...] = ()    # 만료일이 있는데 팀을 몰라 알림을 보낼 수 없는 자원
    without_expiry: tuple[tuple[str, str], ...] = ()        # 만료일 태그를 읽을 수 없는 자원의 (종류, ID)(`Registered`)
    without_plan: tuple[tuple[str, str], ...] = ()          # 계획을 찾지 못한 자원의 (종류, ID)(`Registered`)
    unregistered: tuple[str, ...] = ()    # 자원 등록이 중간에 멈춘 위치. 그 위치의 자원은 위 두 목록에 없다

    @property
    def leave_out(self) -> frozenset[int]:
        """만료 알림을 보내지 않을 자원. `expiry_alerts.due_alerts`에 그대로 넘긴다."""
        return self.gone | self.silent | self.unread


class _Held:
    """이미 연 트랜잭션을 `Database`처럼 넘긴다. 여러 함수의 저장을 한 번에 끝내거나 모두 되돌리기 위해서다."""

    def __init__(self, tx: Transaction) -> None:
        self._tx = tx

    @contextmanager
    def transaction(self):
        yield self._tx


def _expiring(tx: Transaction, cloud_account_id: str, location: str) -> list:
    """이 계정·위치의 자원 가운데 DB에 만료일이 있는 것."""
    return tx.all("SELECT r.resource_no, r.location, r.resource_type, r.resource_id, r.response_gen, p.team_id FROM resources r "
                  "LEFT JOIN plan_owners p ON p.plan_id = r.plan_id "
                  "WHERE r.cloud_account_id = ? AND r.location IN (?, 'global') AND r.expires_at IS NOT NULL "
                  "ORDER BY r.resource_no", (cloud_account_id, location))


def _still_connected(tx: Transaction, cloud_account_id: str, connection_version: int) -> bool:
    # 이 행을 잠가, 저장이 끝날 때까지 연결 해제와 같은 계정의 다른 읽기가 기다리게 한다
    row = tx.one("SELECT account_ref, check_result, checked_at, disconnected_at, connection_version FROM cloud_accounts "
                 "WHERE cloud_account_id = ?" + tx.for_update, (cloud_account_id,))
    return (row is not None and row["account_ref"] is not None and row["check_result"] == PASSED and row["checked_at"] is not None
            and row["disconnected_at"] is None and row["connection_version"] == connection_version)


def _take_turn(database: Database, name: str, now: datetime) -> str | None:
    """이 계정을 읽을 차례를 잡고 표를 돌려준다. 다른 실행이 읽고 있으면 None.

    행은 끝나도 지우지 않는다. 지우면, 이어받으려는 실행이 행을 찾지 못해 아무도 읽지 않는데도 None이 될 수 있다.
    """
    token, until = uuid.uuid4().hex, timestamp(now + _LEASE)
    try:
        with database.transaction() as tx:
            tx.insert("bot_lease", lease_name=name, holder_token=token, lease_expires_at=until)
        return token
    except Duplicate:
        with database.transaction() as tx:
            taken = tx.execute("UPDATE bot_lease SET holder_token = ?, lease_expires_at = ? WHERE lease_name = ? "
                               "AND (lease_expires_at IS NULL OR lease_expires_at <= ?)",
                               (token, until, name, timestamp(now)))
        return token if taken else None


def _end_turn(database: Database, name: str, token: str) -> None:
    with database.transaction() as tx:                   # 다른 실행이 이어받았으면 그 차례를 건드리지 않는다
        tx.execute("UPDATE bot_lease SET holder_token = NULL, lease_expires_at = NULL WHERE lease_name = ? AND holder_token = ?", (name, token))


def sweep_account(database: Database, cloud: Any, *, cloud_account_id: str, location: str, now: datetime,
                  connection_version: int, kinds: tuple[str, ...] = SWEEP_KINDS) -> Sweep:
    """계정 하나의 한 위치를 읽어 만료일을 적고, 만료일을 모르는 자원까지 계획과 함께 등록한다. 클라우드는 읽기만 한다.

    `connection_version`은 부르는 쪽이 `cloud`를 열 때 확인한 연결의 버전이다. 모든 종류를 읽은 뒤 연결을 다시 확인하고, 해제됐거나 버전이
    다르면 아무것도 적지 않는다. 확인과 저장은 한 트랜잭션이다.
    겹쳐 읽으면 먼저 읽은 옛 날짜가 나중에 저장될 수 있어, 한 계정은 한 실행만 읽게 하고 다른 실행은 `busy`로 끝낸다. 30분이 지나면 다른
    실행이 이어받는다. 그때는 앞 실행의 조회가 아직 이어질 수 있지만, 차례를 잃은 실행의 결과는 저장하지 않는다(`discarded`).
    `kinds`에서 뺀 종류는 조회하지 않는다. 그 종류의 자원은 읽지 못한 것(`unread`)으로 남는다.
    """
    turn = f"expiry_sweep:{cloud_account_id}"
    token = _take_turn(database, turn, now)
    if token is None:
        with database.transaction() as tx:
            return Sweep(busy=True, unread=frozenset(r["resource_no"] for r in _expiring(tx, cloud_account_id, location)))
    try:
        return _sweep(database, cloud, cloud_account_id, location, now, connection_version, kinds, turn, token)
    finally:
        _end_turn(database, turn, token)


def _sweep(database: Database, cloud: Any, cloud_account_id: str, location: str, now: datetime, connection_version: int,
           kinds: tuple[str, ...], turn: str, token: str) -> Sweep:
    counts, unchecked = [], []
    with database.transaction() as tx:                   # 읽는 도중 등록되거나 바뀐 자원을 가려내려고 먼저 적어 둔다
        before = {(r["location"], r["resource_type"], r["resource_id"]): (r["resource_no"], r["expires_at"], r["kept_at"])
                  for r in tx.all("SELECT resource_no, location, resource_type, resource_id, expires_at, kept_at FROM resources "
                                  "WHERE cloud_account_id = ? AND location IN (?, 'global')", (cloud_account_id, location))}
    read: list[tuple[str, list[Resource]]] = []
    for kind in kinds:
        try:
            resources = list(cloud.list_inventory([kind]))
        except Exception as error:                       # 어댑터가 바꾸지 않은 SDK 오류(`ExpiredToken` 등)도 이 종류만 못 읽은 것으로 남긴다
            unchecked.append((kind, type(error).__name__))
            continue
        counts.append((kind, len(resources)))
        read.append((kind, resources))
    with database.transaction() as tx:
        mine = tx.one("SELECT lease_name FROM bot_lease WHERE lease_name = ? AND holder_token = ?" + tx.for_update, (turn, token))
        if mine is None or not _still_connected(tx, cloud_account_id, connection_version):
            return Sweep(tuple(counts), tuple(unchecked), discarded=True,
                         unread=frozenset(r["resource_no"] for r in _expiring(tx, cloud_account_id, location)))
        return _write(tx, read, before, counts, unchecked, cloud_account_id, location, now)


def _write(tx: Transaction, read: list[tuple[str, list[Resource]]], before: Mapping[tuple[str, str, str], tuple[int, str | None, str | None]],
           counts: list[tuple[str, int]], unchecked: list[tuple[str, str]], cloud_account_id: str, location: str, now: datetime) -> Sweep:
    different, failed, held = [], [], _Held(tx)
    seen: dict[tuple[str, str, str], Mapping[str, str]] = {}
    found: dict[str, list[Resource]] = {location: [], "global": []}
    for kind, resources in read:
        where = "global" if kind in _GLOBAL_KINDS else location
        found[where].extend(resources)
        for resource in resources:
            seen[where, kind, resource.id] = resource.tags
            try:
                recorded = _record(held, cloud_account_id, where, kind, resource.id, resource.tags, now, before)
            except (ValueError, OverflowError):          # 한 자원의 잘못된 값이 나머지를 막지 않게 한다. 9999-12-31은 다음 날을 계산할 수 없다
                failed.append(f"{kind}:{resource.id}")
                continue
            if recorded is not None and recorded[1] is ExpiryRecord.DIFFERENT:
                different.append(recorded[0])
    without_expiry, without_plan, unregistered = [], [], []
    for where, resources in found.items():
        try:
            registered = register_inventory(held, resources, cloud_account_id=cloud_account_id, location=where, now=now)
        except ValueError:                               # 등록이 멈춰도 만료일 기록과 `gone` 계산은 끝까지 한다
            unregistered.append(where)
            continue
        without_expiry += registered.without_expiry
        without_plan += registered.without_plan
    rows = _expiring(tx, cloud_account_id, location)
    checked = [r for r in rows if r["resource_type"] in dict(counts)]
    gone = frozenset(r["resource_no"] for r in checked
                     if (key := (r["location"], r["resource_type"], r["resource_id"])) in before and key not in seen)
    unread = frozenset(r["resource_no"] for r in rows) - frozenset(r["resource_no"] for r in checked)
    silent, keep_tagged = set(), set()
    for r in rows:
        tags = seen.get((r["location"], r["resource_type"], r["resource_id"]))
        if tags is None or r["resource_type"] in _TAGS_UNREAD:     # 지워졌거나, 이번에 읽지 못했거나, 태그를 모른다
            continue
        day = (_read_tags(tags) or (None, False))[0]
        if _is_backup(r["resource_type"], tags) or tags.get("env") != "test" or (day is None and r["response_gen"] == 0):
            silent.add(r["resource_no"])
        elif tags.get("keep") == "true":
            keep_tagged.add(r["resource_no"])
    return Sweep(tuple(counts), tuple(unchecked), False, False, tuple(different), gone, frozenset(silent), unread,
                 frozenset(keep_tagged), tuple(failed),
                 tuple(r["resource_no"] for r in rows if r["team_id"] is None and r["resource_no"] not in gone | silent),
                 tuple(without_expiry), tuple(without_plan), tuple(unregistered))


__all__ = ["SWEEP_KINDS", "ExpiryRecord", "Sweep", "record_expiry", "sweep_account"]
