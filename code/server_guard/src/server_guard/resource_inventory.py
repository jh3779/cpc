"""클라우드에서 읽은 자원 목록을 계획과 함께 공용 DB `resources`에 등록한다(D-144 ①). 클라우드를 부르지 않는다. 아직 부르는 코드는 없다.

만료일을 모르는 자원과 CPC가 만든 백업 스냅샷도 등록해야 비용 계산에서 조용히 빠지지 않는다. 만료·유지 시각은 적지 않는다.
[알려진 한계] 어댑터가 로그 그룹과 함수의 태그를 읽지 않아(K-52) 이 둘은 만들 때 등록하지 않으면 계획을 찾지 못한다.
"""
from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, datetime

from .db import Database, Transaction
from .detectors import BACKUP_TAG
from .model import Resource, Snapshot
from .resource_registry import register_resource


@dataclass(frozen=True)
class Registered:
    without_expiry: tuple[int, ...]                      # 만료일 태그가 없거나 날짜가 아닌 자원의 번호. 「유지」 태그가 있는 자원과 CPC의 백업은 뺀다
    without_plan: tuple[tuple[str, str], ...]            # 계획을 찾지 못한 자원의 (종류, ID). 이 함수가 등록하지 않는다


def register_inventory(database: Database, found: Iterable[Resource], *, cloud_account_id: str, location: str, now: datetime) -> Registered:
    """`found`는 그 계정의 한 위치에서 읽은 자원이다. 리전이 없는 자원(역할)은 `location="global"`로 따로 부른다.

    계획은 이미 등록된 계획 → 계획 태그 → (스냅샷이면) 원본 디스크의 계획 순서로 찾는다. 태그는 누구나 바꿀 수 있어 등록된 계획을 바꾸지
    않는다. 원본 디스크는 이미 지워졌을 수 있으므로 지운 자원의 행도 남아 있어야 한다.
    """
    resources = sorted(found, key=lambda r: isinstance(r, Snapshot))      # 원본 디스크를 먼저 등록한다
    with database.transaction() as tx:
        rows = tx.all("SELECT resource_no, resource_type, resource_id, plan_id FROM resources "
                      "WHERE cloud_account_id = ? AND location = ?", (cloud_account_id, location))
        tagged = _known_plans(tx, {r.tags["provision-id"] for r in resources if r.tags.get("provision-id")}, cloud_account_id)
    numbers = {(row["resource_type"], row["resource_id"]): row["resource_no"] for row in rows}
    plans = {(row["resource_type"], row["resource_id"]): row["plan_id"] for row in rows if row["plan_id"] is not None}
    without_expiry, without_plan = [], []
    for resource in resources:
        key = (resource.kind, resource.id)
        if key not in plans:
            plan = resource.tags.get("provision-id")
            if plan not in tagged:
                plan = plans.get(("volume", resource.volume_id)) if isinstance(resource, Snapshot) else None
            if plan is None:
                without_plan.append(key)
                continue
            numbers[key] = register_resource(database, cloud_account_id=cloud_account_id, location=location, resource_type=resource.kind,
                                             resource_id=resource.id, now=now, plan_id=plan)
            plans[key] = plan
        if _expiry_unknown(resource.tags):
            without_expiry.append(numbers[key])
    return Registered(tuple(without_expiry), tuple(without_plan))


def _known_plans(tx: Transaction, tags: set[str], cloud_account_id: str) -> set[str]:
    """태그 가운데 서비스가 아는 그 계정의 계획. 이전 행은 계정이 비어 있을 수 있다(D-131 ⑤). MySQL은 끝의 빈칸을 무시하고 찾아 다시 견준다."""
    known = set()
    for tag in tags:
        row = tx.one("SELECT plan_id, cloud_account_id FROM plan_owners WHERE plan_id = ?", (tag,))
        if row is not None and row["plan_id"] == tag and row["cloud_account_id"] in (None, cloud_account_id):
            known.add(tag)
    return known


def _expiry_unknown(tags: dict[str, str]) -> bool:
    if tags.get("keep") == "true" or BACKUP_TAG in tags:
        return False
    try:
        date.fromisoformat(tags.get("expires") or "")
    except ValueError:
        return True
    return False


__all__ = ["Registered", "register_inventory"]
