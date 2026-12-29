"""클라우드의 만료일을 공용 DB `resources`에 적는다. 만료 알림은 이 값만 보고 계산한다.

- `record_expiry`: 자원을 만들거나 태그를 읽었을 때 만료일을 바로 적는다.
- `sweep_account`: 하루 한 번 클라우드를 읽어 CPC 밖에서 만들거나 바꾼 자원을 찾고, 만료일을 모르는 자원도 등록한다.

아직 서비스에 연결하지 않았다. 알림을 고르고 보내는 코드는 여기에 없다.
"""
from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import date, datetime
from enum import StrEnum
from typing import Any

from .db import Database
from .discord_delivery_shared import timestamp
from .discord_responses_shared import end_of_day
from .model import Resource
from .resource_inventory import register_inventory
from .resource_registry import register_resource

# 함수와 DB는 기본 전체 조회에 없어 종류를 적어 읽는다. 하나를 못 읽어도 나머지는 본다
SWEEP_KINDS = ("instance", "volume", "snapshot", "log_group", "role", "function", "db_instance", "db_snapshot")
_GLOBAL_KINDS = frozenset({"role"})       # 리전이 없는 자원


class ExpiryRecord(StrEnum):
    SAME = "same"                         # DB에 적힌 값과 태그가 같다(방금 적은 것 포함)
    DIFFERENT = "different"               # 태그와 DB가 달라도 DB를 그대로 두었다


def _read_tags(tags: Mapping[str, str]) -> tuple[date | None, bool] | None:
    """(만료일, 유지 여부). 알림 대상이 아니거나 날짜를 읽을 수 없으면 None. 대상 기준은 `provision_expiry.find_expired`와 같다."""
    if tags.get("env") != "test":
        return None
    if tags.get("keep") == "true":
        return None, True
    try:
        return date.fromisoformat(tags.get("expires") or ""), False
    except ValueError:
        return None


def record_expiry(
    database: Database, *, cloud_account_id: str, location: str, resource_type: str, resource_id: str,
    tags: Mapping[str, str], now: datetime,
) -> tuple[int, ExpiryRecord] | None:
    """태그의 만료일을 적고 (자원 번호, 결과)를 돌려준다. 대상이 아닌 태그면 None.

    원본은 태그라, 아무도 연장·유지를 고르지 않은 자원(`response_gen` 0)의 만료일은 AWS에서 바꾼 날짜를 따른다. 고른 적이 있으면 덮어쓰지
    않는다. CPC에서 연장한 값을 옛 태그로 되돌리지 않기 위해서다. 만료일이 적힌 뒤 새로 붙은 `keep` 태그도 적지 않는다.
    이미 등록된 계획이 있으면 태그의 계획이 달라도 그 계획을 그대로 두고 만료일만 적는다.
    """
    found = _read_tags(tags)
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
            tx.execute("UPDATE resources SET expires_at = ? WHERE resource_no = ? AND kept_at IS NULL AND response_gen = 0",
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
    discarded: bool = False               # 읽은 뒤 `confirm`이 거절해 아무것도 적지 않았다. 아래 목록은 모두 비어 있다
    different: tuple[int, ...] = ()       # 태그와 DB의 만료·유지가 다른데 DB를 그대로 둔 자원
    gone: frozenset[int] = field(default_factory=frozenset)     # 읽기 전부터 DB에 있었고 만료일이 있는데 클라우드에 없는 자원
    failed: tuple[str, ...] = ()          # 만료일을 적지 못한 자원(`종류:ID`)
    without_team: tuple[int, ...] = ()    # 만료일이 있는데 팀을 몰라 알림을 보낼 수 없는 자원
    without_expiry: tuple[tuple[str, str], ...] = ()        # 만료일 태그를 읽을 수 없는 자원의 (종류, ID)(`Registered`)
    without_plan: tuple[tuple[str, str], ...] = ()          # 계획을 찾지 못한 자원의 (종류, ID)(`Registered`)
    unregistered: tuple[str, ...] = ()    # 자원 등록이 중간에 멈춘 위치. 그 위치의 자원은 위 두 목록에 없다


def sweep_account(database: Database, cloud: Any, *, cloud_account_id: str, location: str, now: datetime,
                  confirm: Callable[[], bool]) -> Sweep:
    """계정 하나의 한 위치를 읽어 만료일을 적고, 만료일을 모르는 자원까지 계획과 함께 등록한다. 클라우드는 읽기만 한다.

    모든 종류를 읽은 뒤 DB에 적기 직전에 `confirm`을 한 번 부른다. 읽는 동안 기관 연결이 해제되거나 바뀌었으면 False를 돌려줘야 하고,
    그때는 아무것도 적지 않는다.
    """
    counts, unchecked, different, failed, seen = [], [], [], [], set()
    with database.transaction() as tx:                   # 읽는 도중 등록된 자원을 `gone`으로 세지 않으려고 먼저 적어 둔다
        before = {r["resource_no"] for r in tx.all("SELECT resource_no FROM resources WHERE cloud_account_id = ? "
                                                   "AND location IN (?, 'global')", (cloud_account_id, location))}
    read: list[tuple[str, list[Resource]]] = []
    for kind in SWEEP_KINDS:
        try:
            resources = list(cloud.list_inventory([kind]))
        except Exception as error:                       # 어댑터가 바꾸지 않은 SDK 오류(`ExpiredToken` 등)도 이 종류만 못 읽은 것으로 남긴다
            unchecked.append((kind, type(error).__name__))
            continue
        counts.append((kind, len(resources)))
        read.append((kind, resources))
    if not confirm():
        return Sweep(tuple(counts), tuple(unchecked), discarded=True)
    found: dict[str, list[Resource]] = {location: [], "global": []}
    for kind, resources in read:
        where = "global" if kind in _GLOBAL_KINDS else location
        found[where].extend(resources)
        for resource in resources:
            seen.add((where, kind, resource.id))
            try:
                recorded = record_expiry(database, cloud_account_id=cloud_account_id, location=where,
                                         resource_type=kind, resource_id=resource.id, tags=resource.tags, now=now)
            except (ValueError, OverflowError):          # 한 자원의 잘못된 값이 나머지를 막지 않게 한다. 9999-12-31은 다음 날을 계산할 수 없다
                failed.append(f"{kind}:{resource.id}")
                continue
            if recorded is not None and recorded[1] is ExpiryRecord.DIFFERENT:
                different.append(recorded[0])
    without_expiry, without_plan, unregistered = [], [], []
    for where, resources in found.items():
        try:
            registered = register_inventory(database, resources, cloud_account_id=cloud_account_id, location=where, now=now)
        except ValueError:                               # 등록이 멈춰도 만료일 기록과 `gone` 계산은 끝까지 한다
            unregistered.append(where)
            continue
        without_expiry += registered.without_expiry
        without_plan += registered.without_plan
    with database.transaction() as tx:
        rows = tx.all("SELECT r.resource_no, r.location, r.resource_type, r.resource_id, p.team_id FROM resources r "
                      "LEFT JOIN plan_owners p ON p.plan_id = r.plan_id "
                      "WHERE r.cloud_account_id = ? AND r.location IN (?, 'global') AND r.expires_at IS NOT NULL "
                      "ORDER BY r.resource_no", (cloud_account_id, location))
    checked = [r for r in rows if r["resource_type"] in dict(counts)]
    gone = frozenset(r["resource_no"] for r in checked if r["resource_no"] in before
                     and (r["location"], r["resource_type"], r["resource_id"]) not in seen)
    return Sweep(tuple(counts), tuple(unchecked), False, tuple(different), gone, tuple(failed),
                 tuple(r["resource_no"] for r in rows if r["team_id"] is None and r["resource_no"] not in gone),
                 tuple(without_expiry), tuple(without_plan), tuple(unregistered))


__all__ = ["SWEEP_KINDS", "ExpiryRecord", "Sweep", "record_expiry", "sweep_account"]
