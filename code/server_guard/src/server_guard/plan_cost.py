"""계획 하나, 또는 고른 자원들의 누적 예상 비용(D-121 ②). 공용 DB의 사건을 `usage_cost`로 계산한다. 클라우드를 부르지 않는다.

계획의 자원은 `resources` 표에 그 계획으로 등록된 자원과, 등록된 서버와 함께 생긴 디스크다. 그 디스크가 다른 계획에 등록돼 있으면 등록된 계획의
비용으로만 센다. 등록되지 않은 자원(예: 계획 태그가 없는 서버)은 있는지도 알 수 없어 금액과 「미확정」 어디에도 나오지 않는다.
응답의 안내 문구(`plan_cost_api.NOTE`)가 늘 그 사실을 알린다. 등록은 이 모듈이 하지 않는다.

모르는 것은 0원으로 넘기지 않는다. 이유마다 자원 수를 세어 돌려주고, 하나라도 있으면 금액은 「미확정」이다.
부르는 쪽의 책임: 요청한 사람이 그 계획의 주인인지 확인한다.
"""
from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Iterator
from dataclasses import dataclass, replace
from datetime import datetime
from decimal import Decimal
from typing import Any

from .db import Database, Transaction
from .usage_collect import ALLOWED_LAG
from .usage_cost import (CREATE_MISSING, CREATED, DELETE_MISSING, DISK_END_UNKNOWN, DISKS_UNKNOWN, INSTANCE, NO_EVENTS, NOT_COLLECTED,
                         ORDER_UNKNOWN, RECORDS_STALE, SNAPSHOT, START_MISSING, STOP_MISSING, VOLUME, WEAK_SOURCE, Resource, ResourceCost,
                         ResourceKey, UsageEvent, usage_cost)
from .usage_event_store import UsageEventStore

ReadAt = Callable[[str, str], datetime | None]
_FREE = frozenset({"role", "security_group", "instance_profile"})
NO_RESOURCES, NOT_MEASURED = "no_resources", "not_measured"
BIN_UNKNOWN, UNVERIFIED_PRICE = "recycle_bin_unknown", "unverified_price"
REASONS = {                                               # 화면에 보일 문장
    NO_RESOURCES: "이 계획으로 등록된 자원이 없어요.",
    NOT_MEASURED: "아직 비용을 계산하지 않는 종류의 자원이에요.",
    NOT_COLLECTED: "사용 기록을 아직 읽지 못했어요.",
    RECORDS_STALE: "사용 기록을 읽은 지 오래됐어요.",
    NO_EVENTS: "만들거나 켠 기록이 없어요.",
    CREATE_MISSING: "만든 기록이 없어 그 전에 쓴 시간을 몰라요.",
    START_MISSING: "켠 기록이 빠졌어요.",
    STOP_MISSING: "끈 기록이 빠졌어요.",
    DELETE_MISSING: "지운 기록이 빠졌어요.",
    WEAK_SOURCE: "끝난 시각을 클라우드 기록으로 확인하지 못했어요.",
    ORDER_UNKNOWN: "같은 시각의 기록이라 순서를 알 수 없어요.",
    DISKS_UNKNOWN: "서버와 함께 생긴 디스크를 확인하지 못했어요.",
    DISK_END_UNKNOWN: "서버를 지울 때 디스크도 함께 지워졌는지 몰라요.",
    BIN_UNKNOWN: "지운 디스크나 스냅샷이 휴지통에 남았는지 몰라요. 남아 있으면 요금이 더 나와요.",
    UNVERIFIED_PRICE: "확인이 끝나지 않은 단가를 썼어요.",
    "no_price": "맞는 단가가 없어 금액에서 뺐어요.",
    "public_ip_unknown": "공인 IP가 있는지 몰라 주소 비용을 뺐어요.",
    "bad_size": "크기를 몰라 금액에서 뺐어요.",
    "disk_type_unknown": "디스크 종류를 몰라 금액에서 뺐어요.",
    "price_table_unreadable": "단가표를 읽지 못해 금액에서 뺐어요.",
    "region_mismatch": "자원의 위치와 단가의 리전이 달라 금액에서 뺐어요.",
}


@dataclass(frozen=True)
class PlanCost:
    calculated_at: datetime
    collected_until: datetime | None                      # 이 계획의 자원이 있는 곳 가운데 가장 덜 읽은 곳의 시각. 한 곳이라도 못 읽었으면 None
    server: Decimal
    public_ipv4: Decimal
    storage: Decimal
    recycle_bin: Decimal                                  # `storage`에 들어 있는, 지운 뒤 휴지통에 있던 동안의 금액
    snapshot: Decimal                                     # `storage`에 들어 있는 스냅샷 금액. 원본 디스크 전체 크기로 계산한 최대 추정(D-121 ②)
    unconfirmed: dict[str, int]                           # 이유 → 자원 수. 비어 있으면 확정이다. 자원 하나가 여러 이유에 셀 수 있다
    resources: int

    @property
    def total(self) -> Decimal:
        return self.server + self.public_ipv4 + self.storage


@dataclass(frozen=True)
class Registered:
    """비용을 셀 계획들에 등록된 자원."""
    rows: list[dict[str, Any]]
    owned_disks: frozenset[ResourceKey]                   # 같은 계정에서 어느 계획에든 등록된 디스크. 함께 생긴 서버가 아니라 등록된 계획을 따른다


def registered(tx: Transaction, which: str, params: tuple[str, ...]) -> Registered:
    """`which`(`resources r`에 이어 붙일 JOIN·WHERE)로 고른 자원."""
    rows = tx.all("SELECT r.cloud_account_id, r.location, r.resource_type, r.resource_id, r.expires_at, c.provider FROM resources r "
                  f"JOIN cloud_accounts c ON c.cloud_account_id = r.cloud_account_id {which}", params)
    disks = [disk for account in sorted({r["cloud_account_id"] for r in rows}) for disk in
             tx.all("SELECT cloud_account_id, location, resource_type, resource_id FROM resources "
                    "WHERE cloud_account_id = ? AND resource_type = ? AND plan_id IS NOT NULL", (account, VOLUME))]
    return Registered(rows, frozenset(map(_key, disks)))


def _key(row: dict[str, Any]) -> ResourceKey:
    return ResourceKey(row["cloud_account_id"], row["location"], row["resource_type"], row["resource_id"])


def snapshot_part(costs: list[ResourceCost]) -> Decimal:
    return sum((c.storage for c in costs if c.key.kind == SNAPSHOT), Decimal(0))


class PlanCosts:
    def __init__(self, database: Database, collected_from: ReadAt, collected_until: ReadAt, *, now: Callable[[], datetime]) -> None:
        """둘 다 (계정, 위치)를 받아, 사용 기록을 읽기 시작한 시각과 빠짐없이 읽은 시각을 준다(`UsageCollector`의 같은 이름)."""
        self._database, self._store = database, UsageEventStore(database)
        self._collected_from, self._collected_until, self._now = collected_from, collected_until, now

    def of(self, plan_id: str) -> PlanCost:
        with self._database.transaction() as tx:
            found = registered(tx, "WHERE r.plan_id = ?", (plan_id,))
        cost = self.measure(found, as_of=self._now())
        return cost if found.rows else replace(cost, unconfirmed={NO_RESOURCES: 1})

    def measure(self, found: Registered, *, as_of: datetime, since: datetime | None = None) -> PlanCost:
        """`found`의 자원과, 그 서버와 함께 생긴 디스크가 `since`(없으면 처음)부터 `as_of`까지 쓴 비용."""
        why: Counter[str] = Counter()
        why[NOT_MEASURED] = sum(r["resource_type"] not in _FREE | {INSTANCE, VOLUME, SNAPSHOT} for r in found.rows)
        costs: list[ResourceCost] = []
        unseen: set[tuple[ResourceKey, str]] = set()
        scopes: dict[tuple[str, str], datetime | None] = {}
        for kept, mine in self._by_account(found):
            until = {(k.account, k.location): self._collected_until(k.account, k.location) for k in mine}
            costs += self._costs(kept, {k: r["provider"] for k, r in mine.items()}, until, as_of, since)
            scopes |= until
            unseen |= _unseen(kept)
        for cost in costs:
            why.update({*cost.reasons, *cost.uncosted, *((UNVERIFIED_PRICE,) if cost.unverified else ()),
                        *((BIN_UNKNOWN,) if cost.bin_unknown else ()),
                        *(reason for reason in (DISKS_UNKNOWN, CREATE_MISSING) if (cost.key, reason) in unseen)})
        return PlanCost(as_of, None if None in scopes.values() else min(scopes.values(), default=None),
                        *(sum((getattr(c, part) for c in costs), Decimal(0)) for part in ("server", "public_ipv4", "storage", "recycle_bin")),
                        snapshot_part(costs),
                        {reason: n for reason, n in sorted(why.items()) if n}, len(costs) + why[NOT_MEASURED])

    def ahead(self, found: Registered, *, now: datetime, since: datetime, end: datetime) -> list[ResourceCost]:
        """지금 상태가 이어질 때 `since`부터 자원마다의 기한까지 더 들 비용. 기한이 없거나 `now`에 이미 지난 자원은 `end`까지로 본다.
        기한이 `now`보다 뒤이고 `since`까지 끝나는 자원은 `since` 뒤에 쓸 것이 없어 뺀다.

        기한이 되면 지운다고 본다. 실제로는 자동으로 지우지 않으므로 사람이 지우지 않으면 더 들고, 그때는 기한이 지난 것으로 센다. 꺼진 서버는 계속 꺼져 있다고 본다.
        """
        costs: list[ResourceCost] = []
        for kept, mine in self._by_account(found):
            ends: dict[datetime, dict[ResourceKey, str]] = {}
            for key, row in mine.items():
                due = None if row["expires_at"] is None else datetime.fromisoformat(row["expires_at"])
                if due is None or due <= now or due >= end:
                    due = end
                if due > since:
                    ends.setdefault(due, {})[key] = row["provider"]
            for due, keys in ends.items():
                costs += self._costs(kept, keys, {}, due, since)
        return costs

    def _by_account(self, found: Registered) -> Iterator[tuple[tuple[UsageEvent, ...], dict[ResourceKey, dict[str, Any]]]]:
        """계정마다 저장된 기록과, 비용을 셀 자원 → 등록된 행(함께 생긴 디스크는 서버의 행)."""
        wanted = {_key(r): r for r in found.rows if r["resource_type"] in (INSTANCE, VOLUME, SNAPSHOT)}
        for account in sorted({key.account for key in wanted}):
            kept = self._store.load(account)
            mine = {k: r for k, r in wanted.items() if k.account == account}
            yield kept, {disk: mine[server] for server, disk in _disks(kept) if server in mine and disk not in found.owned_disks} | mine

    def _costs(self, kept: tuple[UsageEvent, ...], mine: dict[ResourceKey, str], until: dict[tuple[str, str], datetime | None], as_of: datetime,
               since: datetime | None) -> list[ResourceCost]:
        parents = {server for server, disk in _disks(kept) if disk in mine}           # 디스크만 등록됐어도 서버와 함께 지워진 것을 알아야 한다
        facts = {k: Resource(k.location if p == "aws" else k.location.rpartition("-")[0]) for k, p in mine.items()}
        events = [e for e in kept if e.key in mine or e.key in parents]
        result = usage_cost(events, facts, as_of=as_of, collected_from={scope: self._collected_from(*scope) for scope in until},
                            collected_until=until, allowed_lag=ALLOWED_LAG, since=since)
        return [c for c in result.resources if c.key in mine]


def _disks(kept: tuple[UsageEvent, ...]) -> list[tuple[ResourceKey, ResourceKey]]:
    """(서버, 그 서버와 함께 생긴 디스크). 생긴 순서대로라, 이름을 다시 쓴 디스크는 나중에 만든 서버가 뒤에 온다."""
    return [(e.key, replace(e.key, kind=VOLUME, resource_id=v.volume_id)) for e in kept for v in e.volumes or ()]


def _unseen(kept: tuple[UsageEvent, ...]) -> set[tuple[ResourceKey, str]]:
    """계산기가 알리지 않는, 서버마다의 빈 곳. 함께 생긴 디스크를 모르거나, 감사 로그가 남는 기간보다 먼저 만들어 만든 기록이 없다."""
    servers = {e.key for e in kept if e.key.kind == INSTANCE}
    made = [e for e in kept if e.key.kind == INSTANCE and e.event_type == CREATED]
    return {(e.key, DISKS_UNKNOWN) for e in made if e.volumes is None} | {(key, CREATE_MISSING) for key in servers - {e.key for e in made}}
