"""계획 하나의 누적 예상 비용(D-121 ②). 공용 DB의 사건을 `usage_cost`로 계산한다. 클라우드를 부르지 않는다.

계획의 자원은 `resources` 표에 그 계획으로 등록된 자원과, 등록된 서버와 함께 생긴 디스크다. 그 디스크가 다른 계획에 등록돼 있으면 등록된 계획의
비용으로만 센다. 등록되지 않은 자원(예: 계획 태그가 없는 서버)은 있는지도 알 수 없어 금액과 「미확정」 어디에도 나오지 않는다.
응답의 안내 문구(`plan_cost_api.NOTE`)가 늘 그 사실을 알린다. 등록은 이 모듈이 하지 않는다.

모르는 것은 0원으로 넘기지 않는다. 이유마다 자원 수를 세어 돌려주고, 하나라도 있으면 금액은 「미확정」이다.
부르는 쪽의 책임: 요청한 사람이 그 계획의 주인인지 확인한다.
"""
from __future__ import annotations

from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import datetime
from decimal import Decimal

from .db import Database
from .usage_collect import ALLOWED_LAG
from .usage_cost import (CREATE_MISSING, CREATED, DELETE_MISSING, DISK_END_UNKNOWN, DISKS_UNKNOWN, INSTANCE, NO_EVENTS, NOT_COLLECTED,
                         ORDER_UNKNOWN, RECORDS_STALE, SNAPSHOT, START_MISSING, STOP_MISSING, VOLUME, WEAK_SOURCE, Resource, ResourceCost,
                         ResourceKey, UsageEvent, usage_cost)
from .usage_event_store import UsageEventStore

_ReadAt = Callable[[str, str], datetime | None]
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


class PlanCosts:
    def __init__(self, database: Database, collected_from: _ReadAt, collected_until: _ReadAt, *, now: Callable[[], datetime]) -> None:
        """둘 다 (계정, 위치)를 받아, 사용 기록을 읽기 시작한 시각과 빠짐없이 읽은 시각을 준다(`UsageCollector`의 같은 이름)."""
        self._database, self._store = database, UsageEventStore(database)
        self._collected_from, self._collected_until, self._now = collected_from, collected_until, now

    def of(self, plan_id: str) -> PlanCost:
        with self._database.transaction() as tx:
            rows = tx.all("SELECT r.cloud_account_id, r.location, r.resource_type, r.resource_id, c.provider FROM resources r "
                          "JOIN cloud_accounts c ON c.cloud_account_id = r.cloud_account_id WHERE r.plan_id = ?", (plan_id,))
            # 다른 계획에 등록된 디스크
            others = tx.all("SELECT cloud_account_id, location, resource_id FROM resources WHERE resource_type = ? AND plan_id <> ? "
                            "AND cloud_account_id IN (SELECT cloud_account_id FROM resources WHERE plan_id = ?)", (VOLUME, plan_id, plan_id))
        taken = {ResourceKey(r["cloud_account_id"], r["location"], VOLUME, r["resource_id"]) for r in others}
        now, why = self._now(), Counter()
        why[NOT_MEASURED] = sum(r["resource_type"] not in _FREE | {INSTANCE, VOLUME, SNAPSHOT} for r in rows)
        wanted = {ResourceKey(r["cloud_account_id"], r["location"], r["resource_type"], r["resource_id"]): r["provider"]
                  for r in rows if r["resource_type"] in (INSTANCE, VOLUME, SNAPSHOT)}
        costs: list[ResourceCost] = []
        unseen: set[tuple[ResourceKey, str]] = set()
        scopes: dict[tuple[str, str], datetime | None] = {}
        for account in sorted({key.account for key in wanted}):
            kept = self._store.load(account)
            mine = {k: p for k, p in wanted.items() if k.account == account}
            mine |= {disk: mine[server] for server, disk in _disks(kept) if server in mine and disk not in taken}
            until = {(k.account, k.location): self._collected_until(k.account, k.location) for k in mine}
            costs += self._costs(kept, mine, until, now)
            scopes |= until
            unseen |= _unseen(kept)
        if not rows:
            why[NO_RESOURCES] = 1
        for cost in costs:
            why.update({*cost.reasons, *cost.uncosted, *((UNVERIFIED_PRICE,) if cost.unverified else ()),
                        *((BIN_UNKNOWN,) if cost.bin_unknown else ()),
                        *(reason for reason in (DISKS_UNKNOWN, CREATE_MISSING) if (cost.key, reason) in unseen)})
        return PlanCost(now, None if None in scopes.values() else min(scopes.values(), default=None),
                        *(sum((getattr(c, part) for c in costs), Decimal(0)) for part in ("server", "public_ipv4", "storage", "recycle_bin")),
                        sum((c.storage for c in costs if c.key.kind == SNAPSHOT), Decimal(0)),
                        {reason: n for reason, n in sorted(why.items()) if n}, len(costs) + why[NOT_MEASURED])

    def _costs(self, kept: tuple[UsageEvent, ...], mine: dict[ResourceKey, str], until: dict[tuple[str, str], datetime | None],
               now: datetime) -> list[ResourceCost]:
        parents = {server for server, disk in _disks(kept) if disk in mine}           # 디스크만 등록됐어도 서버와 함께 지워진 것을 알아야 한다
        facts = {k: Resource(k.location if p == "aws" else k.location.rpartition("-")[0]) for k, p in mine.items()}
        events = [e for e in kept if e.key in mine or e.key in parents]
        result = usage_cost(events, facts, as_of=now, collected_from={scope: self._collected_from(*scope) for scope in until},
                            collected_until=until, allowed_lag=ALLOWED_LAG)
        return [c for c in result.resources if c.key in mine]


def _disks(kept: tuple[UsageEvent, ...]) -> list[tuple[ResourceKey, ResourceKey]]:
    """(서버, 그 서버와 함께 생긴 디스크). 생긴 순서대로라, 이름을 다시 쓴 디스크는 나중에 만든 서버가 뒤에 온다."""
    return [(e.key, replace(e.key, kind=VOLUME, resource_id=v.volume_id)) for e in kept for v in e.volumes or ()]


def _unseen(kept: tuple[UsageEvent, ...]) -> set[tuple[ResourceKey, str]]:
    """계산기가 알리지 않는, 서버마다의 빈 곳. 함께 생긴 디스크를 모르거나, 감사 로그가 남는 기간보다 먼저 만들어 만든 기록이 없다."""
    servers = {e.key for e in kept if e.key.kind == INSTANCE}
    made = [e for e in kept if e.key.kind == INSTANCE and e.event_type == CREATED]
    return {(e.key, DISKS_UNKNOWN) for e in made if e.volumes is None} | {(key, CREATE_MISSING) for key in servers - {e.key for e in made}}
