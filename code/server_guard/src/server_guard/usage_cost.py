"""사용 구간 복원과 누적 예상 비용 계산(D-121 ②, D-141). 파일(단가표 제외)·네트워크·클라우드·LLM을 쓰지 않는다.

- `rebuild`: 자원 하나의 생성·시작·중지·삭제 기록에서 서버가 켜져 있던 구간, 디스크·스냅샷을 보유한 구간을 만든다.
- `usage_cost`: 그 구간에 단가표를 곱해 조회 시각까지의 누적액을 서버·공인 IPv4·저장 자원으로 나눠 낸다.

입력 순서와 중복은 결과를 바꾸지 않는다. 근거가 모자라면 0원으로 넘기지 않고 이유와 함께 「미확정」으로 둔다.
기록 수집과 저장, 자원이 어느 팀·과정의 것인지 가리는 일은 부르는 쪽이 한다.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from .pricing import HOURS_PER_MONTH, Price, PriceTableError, instance_hourly, load_prices, server_cost

INSTANCE, VOLUME, SNAPSHOT = "instance", "volume", "snapshot"
CREATED, STARTED, STOPPED, DELETED = "created", "started", "stopped", "deleted"
CLOUD_AUDIT, RESOURCE_READ, CPC_RECORD = "cloud_audit", "resource_read", "cpc_record"
_RANK = {CLOUD_AUDIT: 0, RESOURCE_READ: 1, CPC_RECORD: 2}      # 같은 사건이면 앞의 출처가 적은 시각을 쓴다
_TYPES = {INSTANCE: frozenset({CREATED, STARTED, STOPPED, DELETED}), VOLUME: frozenset({CREATED, DELETED}),
          SNAPSHOT: frozenset({CREATED, DELETED})}
_OPPOSITE = {CREATED: {DELETED}, STARTED: {STOPPED, DELETED}, STOPPED: {STARTED}, DELETED: {CREATED, STARTED}}
SAME_EVENT_WINDOW = timedelta(minutes=5)      # 출처가 다른 같은 종류의 기록을 한 사건으로 보는 폭(D-141)
_WITH_SERVER = "deleted_with_server"          # 서버가 지워질 때 함께 지워진 디스크(안에서만 쓰는 사건)

# 미확정 이유
NOT_COLLECTED = "not_collected"               # 그 계정·위치의 기록을 읽지 못했다. 「자원 없음」이 아니다
RECORDS_STALE = "records_stale"               # 마지막 수집 뒤의 변화를 아직 모른다
NO_EVENTS = "no_events"                       # 자원은 있는데 생성·시작 기록이 없다
START_MISSING, CREATE_MISSING = "start_missing", "create_missing"
STOP_MISSING, DELETE_MISSING = "stop_missing", "delete_missing"
WEAK_SOURCE = "weak_source"                   # CPC 기록만 있고 클라우드 자료로 확인하지 못했다


@dataclass(frozen=True, order=True)
class ResourceKey:
    """같은 자원의 기록을 묶는 네 칸(D-141 ①). `location`은 AWS 리전, GCP zone 또는 `global`."""
    account: str
    location: str
    kind: str
    resource_id: str

    def __post_init__(self) -> None:
        if self.kind not in _TYPES:
            raise ValueError("kind")


@dataclass(frozen=True)
class UsageEvent:
    key: ResourceKey
    event_type: str
    occurred_at: datetime
    source: str

    def __post_init__(self) -> None:
        if self.event_type not in _TYPES[self.key.kind]:
            raise ValueError("event_type")
        if self.source not in _RANK:
            raise ValueError("source")
        object.__setattr__(self, "occurred_at", _utc(self.occurred_at, "occurred_at"))


@dataclass(frozen=True)
class Resource:
    """단가를 고르는 데 필요한 사실. 모르는 값은 None으로 두면 「계산 못 함」이 된다."""
    region: str
    instance_type: str | None = None          # 서버
    public_ip: bool | None = None             # 서버. 켜져 있는 동안만 붙는 자동 할당 주소
    size_gb: int | None = None                # 디스크, 스냅샷(원본 디스크 전체 크기 — 최대 추정)
    deleted_with: ResourceKey | None = None   # 디스크. 이 서버를 지우면 함께 지워진다


@dataclass(frozen=True)
class Interval:
    start: datetime
    end: datetime | None                      # None이면 조회 시각에도 이어지고 있다
    reasons: tuple[str, ...] = ()             # 비어 있으면 확정

    @property
    def confirmed(self) -> bool:
        return not self.reasons

    def seconds(self, as_of: datetime) -> int:
        """걸린 시간(초). 1초가 안 되는 끝자리는 올린다."""
        return max(-((self.start - (self.end or as_of)) // timedelta(seconds=1)), 0)


@dataclass(frozen=True)
class Timeline:
    intervals: tuple[Interval, ...]
    missing: tuple[str, ...]                  # 구간으로 만들 수 없는 빈 곳의 이유
    alive: bool                               # 마지막 기록까지 지워지지 않았는가


@dataclass(frozen=True)
class ResourceCost:
    key: ResourceKey
    intervals: tuple[Interval, ...]
    server: Decimal
    public_ipv4: Decimal
    storage: Decimal
    reasons: tuple[str, ...]                  # 사용 시간이 미확정인 이유
    uncosted: tuple[str, ...]                 # 「계산 못 함」의 이유. 금액에서 빠져 있다
    unverified: tuple[str, ...]               # 확인이 끝나지 않은 단가를 쓴 항목

    @property
    def total(self) -> Decimal:
        return self.server + self.public_ipv4 + self.storage

    @property
    def confirmed(self) -> bool:
        return not (self.reasons or self.uncosted or self.unverified)


@dataclass(frozen=True)
class UsageCost:
    as_of: datetime
    resources: tuple[ResourceCost, ...]
    not_collected: tuple[tuple[str, str], ...]   # 기록을 읽지 못했거나 늦은 (계정, 위치)
    confirmed: bool                              # 거짓이면 80%·90% 조치를 보류해야 한다

    @property
    def server(self) -> Decimal:
        return sum((r.server for r in self.resources), Decimal(0))

    @property
    def public_ipv4(self) -> Decimal:
        return sum((r.public_ipv4 for r in self.resources), Decimal(0))

    @property
    def storage(self) -> Decimal:
        return sum((r.storage for r in self.resources), Decimal(0))

    @property
    def subtotal(self) -> Decimal:
        return self.server + self.public_ipv4 + self.storage


def _utc(value: object, label: str) -> datetime:
    if not isinstance(value, datetime) or value.utcoffset() is None:
        raise ValueError(f"{label}: 시간대가 있는 시각이어야 합니다")
    return value.astimezone(timezone.utc)


def _merge(events: Iterable[UsageEvent]) -> list[UsageEvent]:
    """출처가 다른 같은 사건을 하나로 합친다. 앞선 출처의 기록 하나는 다른 출처마다 가장 가까운 기록 하나만 흡수한다."""
    distinct = sorted(set(events), key=lambda e: (_RANK[e.source], e.occurred_at, e.event_type))
    kept: list[UsageEvent] = []
    absorbed: set[tuple[UsageEvent, str]] = set()

    def separated(a: UsageEvent, b: UsageEvent) -> bool:
        low, high = sorted((a.occurred_at, b.occurred_at))
        return any(e.event_type in _OPPOSITE[a.event_type] and low <= e.occurred_at <= high for e in distinct)

    for event in distinct:
        near = [k for k in kept if k.event_type == event.event_type and k.source != event.source
                and (k, event.source) not in absorbed
                and abs(k.occurred_at - event.occurred_at) <= SAME_EVENT_WINDOW and not separated(k, event)]
        if near:
            absorbed.add((min(near, key=lambda k: (abs(k.occurred_at - event.occurred_at), k.occurred_at)), event.source))
        else:
            kept.append(event)
    return kept


def _tie_order(types: set[str], *, alive: bool, running: bool) -> list[str]:
    """시각이 같은 기록을 놓을 순서. 지금 상태에서 이어질 수 있는 쪽을 앞에 둔다."""
    if alive and CREATED in types:                       # 앞 자원을 지우고 같은 이름으로 다시 만들었다
        return [STOPPED, DELETED, _WITH_SERVER, CREATED, STARTED]
    if running:
        return [STOPPED, CREATED, STARTED, DELETED, _WITH_SERVER]
    return [CREATED, STARTED, STOPPED, DELETED, _WITH_SERVER]


def rebuild(kind: str, events: Iterable[UsageEvent], *, as_of: datetime,
            server_deletions: Iterable[tuple[datetime, str]] = ()) -> Timeline:
    """자원 하나의 기록을 발생 시각 순으로 이어 구간을 만든다. `as_of` 뒤의 기록은 아직 없는 것으로 본다.

    `server_deletions`는 함께 지워지는 디스크에만 준다: 그 서버가 지워진 (시각, 출처).
    """
    as_of = _utc(as_of, "as_of")
    entries = [(e.occurred_at, e.event_type, e.source) for e in _merge(events)]
    entries += [(_utc(at, "server_deletions"), _WITH_SERVER, source) for at, source in server_deletions]
    by_time: dict[datetime, list[tuple[str, str]]] = {}
    for at, event_type, source in entries:
        if at <= as_of:
            by_time.setdefault(at, []).append((event_type, source))

    intervals: list[Interval] = []
    missing: set[str] = set()
    alive = gone = seen = False
    open_at: datetime | None = None
    notes: set[str] = set()
    started_once = True                                  # 만든 뒤 켜진 기록을 보았는가(서버만)
    closed_with_server: datetime | None = None

    def open_(at: datetime, source: str, *reasons: str) -> None:
        nonlocal open_at, notes
        open_at, notes = at, {*reasons, *({WEAK_SOURCE} if source == CPC_RECORD else ())}

    def close(at: datetime, source: str, *reasons: str) -> None:
        nonlocal open_at
        if open_at is not None:
            weak = {WEAK_SOURCE} if source == CPC_RECORD else set()
            intervals.append(Interval(open_at, at, tuple(sorted(notes | weak | set(reasons)))))
            open_at = None

    for at in sorted(by_time):
        group = by_time[at]
        order = _tie_order({t for t, _ in group}, alive=alive, running=open_at is not None)
        for event_type, source in sorted(group, key=lambda g: (order.index(g[0]), _RANK[g[1]])):
            if event_type == CREATED:
                if alive:                                # 삭제 기록 없이 또 생겼다. 앞 자원은 이때까지로 본다
                    close(at, source, DELETE_MISSING)
                    missing.add(DELETE_MISSING)
                alive, gone, started_once = True, False, kind != INSTANCE
                if kind != INSTANCE:
                    open_(at, source)
            elif event_type == STARTED:
                if open_at is not None:
                    close(at, source, STOP_MISSING)
                open_(at, source, *((CREATE_MISSING,) if gone else ()))   # 지운 뒤에 만든 기록 없이 켜졌다
                alive, gone, started_once = True, False, True
            elif event_type == STOPPED:
                if open_at is None:
                    missing.add(START_MISSING)
                else:
                    close(at, source)
                alive, started_once = not gone, True
            elif event_type == _WITH_SERVER:
                if alive:
                    close(at, source)
                    alive, gone, closed_with_server = False, True, at
            else:                                        # DELETED
                if alive or open_at is not None:
                    if not started_once:
                        missing.add(START_MISSING)
                    close(at, source)
                elif closed_with_server is None or at - closed_with_server > SAME_EVENT_WINDOW:
                    missing.add(CREATE_MISSING)
                alive, gone = False, True
            seen = True
    if open_at is not None:
        intervals.append(Interval(open_at, None, tuple(sorted(notes))))
    if alive and not started_once:
        missing.add(START_MISSING)
    return Timeline(tuple(intervals), tuple(sorted(missing)), alive or not seen)


def usage_cost(events: Iterable[UsageEvent], resources: Mapping[ResourceKey, Resource], *, as_of: datetime,
               collected_until: Mapping[tuple[str, str], datetime | None], allowed_lag: timedelta = timedelta(0),
               prices: dict[tuple[str, str], Price] | None = None) -> UsageCost:
    """`as_of`까지의 누적 예상 비용.

    `collected_until`은 봐야 할 (계정, 위치)마다 기록을 빠짐없이 읽은 마지막 시각이다. 읽지 못했으면 None을 넣는다.
    비어 있으면 아무것도 확인하지 못한 것이므로 미확정이다. 마지막 수집이 `allowed_lag`보다 늦으면 금액은 내되 미확정이다.
    """
    as_of = _utc(as_of, "as_of")
    if allowed_lag < timedelta(0):
        raise ValueError("allowed_lag")
    until = {scope: None if at is None else _utc(at, "collected_until") for scope, at in collected_until.items()}
    grouped: dict[ResourceKey, list[UsageEvent]] = {key: [] for key in resources}
    for event in events:
        grouped.setdefault(event.key, []).append(event)
    unreadable = False
    if prices is None:
        try:
            prices = load_prices()
        except PriceTableError:
            prices, unreadable = {}, True

    def stale(at: datetime | None) -> bool:
        return at is None or as_of - at > allowed_lag

    def one(key: ResourceKey) -> ResourceCost:
        facts = resources.get(key)
        parent = facts.deleted_with if facts is not None and key.kind == VOLUME else None
        deletions = [(e.occurred_at, e.source) for e in _merge(grouped.get(parent, ())) if e.event_type == DELETED] if parent else []
        line = rebuild(key.kind, grouped[key], as_of=as_of, server_deletions=deletions)
        seen_until = until.get((key.account, key.location))
        intervals = []
        for item in line.intervals:
            why = set(item.reasons)
            if seen_until is None:
                why.add(NOT_COLLECTED)
            elif stale(seen_until) if item.end is None else item.end > seen_until:
                why.add(RECORDS_STALE)
            intervals.append(Interval(item.start, item.end, tuple(sorted(why))))
        reasons = set(line.missing).union(*(i.reasons for i in intervals))
        if not grouped[key]:
            reasons.add(NO_EVENTS)
        if seen_until is None:
            reasons.add(NOT_COLLECTED)
        elif line.alive and stale(seen_until):           # 꺼진 서버도 수집이 늦으면 그 사이 켜졌을 수 있다
            reasons.add(RECORDS_STALE)
        return _cost(key, facts, tuple(intervals), tuple(sorted(reasons)), as_of, prices, unreadable)

    costs = tuple(one(key) for key in sorted(grouped))
    behind = tuple(sorted(scope for scope, at in until.items() if stale(at)))
    return UsageCost(as_of, costs, behind, bool(until) and not behind and all(c.confirmed for c in costs))


def _cost(key: ResourceKey, facts: Resource | None, intervals: tuple[Interval, ...], reasons: tuple[str, ...],
          as_of: datetime, prices: Mapping[tuple[str, str], Price], unreadable: bool) -> ResourceCost:
    server = address = storage = Decimal(0)
    uncosted: set[str] = set()
    unverified: set[str] = set()
    seconds = [i.seconds(as_of) for i in intervals]
    region = facts.region if facts is not None else None

    def price(item: str) -> Decimal | None:
        found = prices.get((region, item)) if region is not None else None
        if found is None:
            return None
        if not found.verified:
            unverified.add(item)
        return found.unit_price

    if unreadable:
        uncosted.add("price_table_unreadable")
    elif facts is None:
        uncosted.add("unknown_resource")
    elif key.location not in (region, "global") and not key.location.startswith(f"{region}-"):
        uncosted.add("region_mismatch")                  # 자원이 있는 곳과 다른 리전의 단가를 쓰지 않는다
    elif key.kind == INSTANCE:
        cloud = next((p.cloud for p in prices.values() if p.region == region), None)
        hourly = instance_hourly(cloud, facts.instance_type, price)
        if hourly is None:
            uncosted.add("no_price")
        else:
            server = sum((server_cost(hourly, s) for s in seconds), Decimal(0))
        if facts.public_ip is None:
            uncosted.add("public_ip_unknown")
        elif facts.public_ip:
            ip = price("public_ipv4")
            if ip is None:
                uncosted.add("no_price")
            else:
                address = ip * sum(seconds) / Decimal(3600)
    else:
        size, monthly = facts.size_gb, price("disk" if key.kind == VOLUME else "snapshot")
        if type(size) is not int or size <= 0:
            uncosted.add("bad_size")
        elif monthly is None:
            uncosted.add("no_price")                     # 스냅샷 단가는 아직 단가표에 없다
        else:
            storage = monthly * size * sum(seconds) / (HOURS_PER_MONTH * 3600)
    return ResourceCost(key, intervals, server, address, storage, reasons, tuple(sorted(uncosted)), tuple(sorted(unverified)))
