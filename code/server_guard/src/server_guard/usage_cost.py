"""사용 구간 복원과 누적 예상 비용 계산(D-121 ②, D-141). 파일(단가표 제외)·네트워크·클라우드·LLM을 쓰지 않는다.

- `rebuild`: 자원 하나의 생성·시작·중지·삭제 기록에서 서버가 켜져 있던 구간, 디스크·스냅샷을 보유한 구간을 만든다.
- `usage_cost`: 그 구간에 단가표를 곱해 조회 시각까지의 누적액을 서버·공인 IPv4·저장 자원으로 나눠 낸다.

입력 순서와 중복은 결과를 바꾸지 않는다. 근거가 모자라면 0원으로 넘기지 않고 이유와 함께 「미확정」으로 둔다.
기록 수집과 저장, 자원이 어느 팀·과정의 것인지 가리는 일은 부르는 쪽이 한다.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from .pricing import HOURS_PER_MONTH, Price, PriceTableError, instance_hourly, load_prices, server_cost

INSTANCE, VOLUME, SNAPSHOT = "instance", "volume", "snapshot"
CREATED, STARTED, STOPPED, DELETED = "created", "started", "stopped", "deleted"
CLOUD_AUDIT, RESOURCE_READ, CPC_RECORD = "cloud_audit", "resource_read", "cpc_record"
SOURCE_RANK = {CLOUD_AUDIT: 0, RESOURCE_READ: 1, CPC_RECORD: 2}      # 같은 사건이면 앞의 출처가 적은 시각을 쓴다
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
ORDER_UNKNOWN = "order_unknown"               # 같은 시각의 삭제·재생성과 시작·중지. 어느 자원의 것인지 알 수 없다
_SPEC = ("size_gb", "instance_type", "public_ip")   # 생성 기록이 싣는 사양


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
    # 생성 기록에 싣는 그때의 사양. 같은 이름으로 다시 만든 자원은 앞 자원과 사양이 다를 수 있다
    size_gb: int | None = None
    instance_type: str | None = None
    public_ip: bool | None = None
    disputed: frozenset[str] = frozenset()    # 합친 기록끼리 값이 달랐던 사양. 다른 값으로 채우지 않는다
    kept_until: datetime | None = None        # 지운 디스크·스냅샷이 휴지통에서 영구 삭제되는 시각. 지운 시각과 같으면 보관하지 않았다. None은 모름
    first_seen: datetime | None = None        # 합친 기록 가운데 가장 이른 시각. 합치지 않았으면 None(`occurred_at`과 같다)

    def __post_init__(self) -> None:
        if self.event_type not in _TYPES[self.key.kind]:
            raise ValueError("event_type")
        if self.source not in SOURCE_RANK:
            raise ValueError("source")
        object.__setattr__(self, "occurred_at", _utc(self.occurred_at, "occurred_at"))
        if self.kept_until is not None:
            if self.event_type != DELETED or self.key.kind == INSTANCE:
                raise ValueError("kept_until")
            object.__setattr__(self, "kept_until", _utc(self.kept_until, "kept_until"))


@dataclass(frozen=True)
class Resource:
    """단가를 고르는 데 필요한 사실. 모르는 값은 None으로 두면 「계산 못 함」이 된다.

    사양(`instance_type`·`public_ip`·`size_gb`)은 **마지막으로 만든 자원**의 것이다. 그 앞에 같은 이름으로 있던 자원의
    구간은 생성 기록에 실린 사양만 쓴다. 생성 기록에 사양이 있으면 그 값이 먼저다. 조회 시각 뒤에 다시 만든 기록이 있으면
    조회 시각까지의 구간에는 이 사양을 쓰지 않는다.
    """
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
    life: int = 0                             # 같은 이름으로 몇 번째 만든 자원인가
    size_gb: int | None = None                # 이 자원의 생성 기록에 실린 사양
    instance_type: str | None = None
    public_ip: bool | None = None
    disputed: frozenset[str] = frozenset()    # 출처끼리 값이 달라 모르는 사양
    in_bin: bool = False                      # 지운 뒤 휴지통에 남아 있던 구간. 요금은 지우기 전과 같다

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
    last_life: int = 0                        # 마지막으로 만든 자원의 번호(`Interval.life`)
    # 그 자원의 (가장 이른 생성 기록 시각, CREATED). 삭제 뒤 시작만 보았으면 (그 삭제 시각, DELETED). 둘 다 없으면 None
    last_made: tuple[datetime, str] | None = None
    bin_unknown: bool = False                 # 지운 디스크·스냅샷이 휴지통에 남았는지 모르는 삭제가 있다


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
    recycle_bin: Decimal = Decimal(0)         # `storage` 가운데 휴지통에 있던 동안의 금액
    bin_unknown: bool = False                 # 참이면 휴지통 요금이 빠졌을 수 있다. 휴지통이 있는 클라우드면 부르는 쪽이 「미확정」으로 둔다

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


def combine(a: UsageEvent, b: UsageEvent) -> UsageEvent:
    """한쪽만 아는 사양은 그 값을 쓴다. 한 번이라도 서로 달랐던 사양은 뒤에 어떤 기록이 와도 모르는 값이다."""
    disputed, known = set(a.disputed | b.disputed), {}
    for f in _SPEC:
        x, y = getattr(a, f), getattr(b, f)
        if x is not None and y is not None and x != y:
            disputed.add(f)
        known[f] = None if f in disputed else y if x is None else x
    first = min(e.first_seen or e.occurred_at for e in (a, b))
    kept = max((e.kept_until for e in (a, b) if e.kept_until is not None), default=None)
    return replace(a, disputed=frozenset(disputed), first_seen=first, kept_until=kept, **known)


def _merge(events: Iterable[UsageEvent], as_of: datetime, deletions: Iterable[datetime] = ()) -> list[UsageEvent]:
    """`as_of`까지의 기록에서 출처가 다른 같은 사건을 하나로 합친다.

    앞선 출처의 기록 하나는 다른 출처마다 가장 가까운 기록 하나만 흡수한다. `deletions`는 서버와 함께 지워진 시각이며,
    그 앞뒤의 생성 기록은 합치지 않는다.
    """
    same: dict[tuple[str, datetime, str], UsageEvent] = {}
    for e in events:
        if e.occurred_at <= as_of:                       # 아직 없는 기록이 있는 기록을 흡수하지 않게 먼저 거른다
            slot = (e.event_type, e.occurred_at, e.source)
            same[slot] = combine(same[slot], e) if slot in same else e
    distinct = sorted(same.values(), key=lambda e: (SOURCE_RANK[e.source], e.occurred_at, e.event_type))
    kept: list[UsageEvent] = []
    absorbed: set[tuple[int, str]] = set()
    gone_at = tuple(deletions)

    def separated(a: UsageEvent, b: UsageEvent) -> bool:
        low, high = sorted((a.occurred_at, b.occurred_at))
        if a.event_type == CREATED and any(low <= at <= high for at in gone_at):
            return True
        return any(e.event_type in _OPPOSITE[a.event_type] and low <= e.occurred_at <= high for e in distinct)

    for event in distinct:
        near = [i for i, k in enumerate(kept) if k.event_type == event.event_type and k.source != event.source
                and (i, event.source) not in absorbed
                and abs(k.occurred_at - event.occurred_at) <= SAME_EVENT_WINDOW and not separated(k, event)]
        if near:
            i = min(near, key=lambda i: (abs(kept[i].occurred_at - event.occurred_at), kept[i].occurred_at))
            absorbed.add((i, event.source))
            kept[i] = combine(kept[i], event)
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
    deletions = [(_utc(at, "server_deletions"), source) for at, source in server_deletions]
    entries = [(e.occurred_at, e.event_type, e.source, e) for e in _merge(events, as_of, [at for at, _ in deletions])]
    entries += [(at, _WITH_SERVER, source, None) for at, source in deletions if at <= as_of]
    by_time: dict[datetime, list[tuple[str, str, UsageEvent | None]]] = {}
    for at, event_type, source, event in entries:
        by_time.setdefault(at, []).append((event_type, source, event))

    intervals: list[Interval] = []
    missing: set[str] = set()
    alive = gone = seen = False
    open_at: datetime | None = None
    notes: set[str] = set()
    started_once = True                                  # 만든 뒤 켜진 기록을 보았는가(서버만)
    closed_with_server: datetime | None = None
    life, used = 0, False                                # 지금 자원의 번호와, 그 자원의 기록을 보았는가
    spec: dict[str, object] = {}
    opened: dict[str, object] = {}
    unordered = False                                    # 지금 시각의 시작·중지가 어느 자원의 것인지 모르는가
    last_made: tuple[datetime, str] | None = None
    gone_at: datetime | None = None                      # 마지막 삭제 시각
    ended: tuple[datetime, dict[str, object]] | None = None   # 아직 휴지통 구간을 만들지 않은 삭제(시각, 사양). 디스크·스냅샷만
    kept_until: datetime | None = None
    bin_unknown = False

    def open_(at: datetime, source: str, *reasons: str) -> None:
        nonlocal open_at, notes, opened
        opened = {"life": life, **spec}
        open_at, notes = at, {*reasons, *({WEAK_SOURCE} if source == CPC_RECORD else ()), *({ORDER_UNKNOWN} if unordered else ())}

    def close(at: datetime, source: str, *reasons: str) -> None:
        nonlocal open_at
        if open_at is not None:
            weak = {WEAK_SOURCE} if source == CPC_RECORD else set()
            intervals.append(Interval(open_at, at, tuple(sorted(notes | weak | set(reasons))), **opened))
            open_at = None

    def settle_bin(until: datetime | None = None) -> None:
        """지운 자원이 휴지통에 있던 구간. 다시 나타났으면(되살림) 그때까지다."""
        nonlocal ended, kept_until, bin_unknown
        if ended is not None and kept_until is None:
            bin_unknown = True
        elif ended is not None:
            last = kept_until if until is None else min(kept_until, until)
            if last > ended[0]:
                intervals.append(Interval(ended[0], last if last <= as_of else None, **ended[1], in_bin=True))
        ended = kept_until = None

    for at in sorted(by_time):
        group = by_time[at]
        types = {g[0] for g in group}
        # 앞 자원은 어느 순서로도 이 시각에 끝난다. 달라지는 것은 이 시각에 시작하는 구간이다
        unordered = bool(CREATED in types and types & {DELETED, _WITH_SERVER} and types & {STARTED, STOPPED})
        if unordered:
            missing.add(ORDER_UNKNOWN)
        order = _tie_order(types, alive=alive, running=open_at is not None)
        for event_type, source, event in sorted(group, key=lambda g: (order.index(g[0]), SOURCE_RANK[g[1]])):
            if event_type == CREATED:
                settle_bin(at)
                if alive:                                # 삭제 기록 없이 또 생겼다. 앞 자원은 이때까지로 본다
                    close(at, source, DELETE_MISSING)
                    missing.add(DELETE_MISSING)
                life, spec = life + used, {f: getattr(event, f) for f in (*_SPEC, "disputed")}
                last_made = (event.first_seen or at, CREATED)
                alive, gone, started_once = True, False, kind != INSTANCE
                if kind != INSTANCE:
                    open_(at, source)
            elif event_type == STARTED:
                if open_at is not None:
                    close(at, source, STOP_MISSING)
                if gone:                                 # 만든 기록을 못 본 새 자원이라 사양을 모른다
                    life, spec, last_made = life + 1, {}, (gone_at, DELETED)   # 시작 시각은 뒤에 온 기록과 합쳐지면 바뀐다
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
                    ended = (at, dict(opened)) if open_at is not None else None
                    close(at, source)
                    alive, gone, closed_with_server = False, True, at
            else:                                        # DELETED
                if kind != INSTANCE and open_at is not None:
                    ended = (at, dict(opened))
                kept_until = event.kept_until or kept_until
                if alive or open_at is not None:
                    if not started_once:
                        missing.add(START_MISSING)
                    close(at, source)
                    if source == CPC_RECORD:             # 이미 중지된 서버의 삭제를 CPC 기록만으로 알았다
                        missing.add(WEAK_SOURCE)
                elif closed_with_server is None or at - closed_with_server > SAME_EVENT_WINDOW:
                    missing.add(CREATE_MISSING)
                alive, gone, gone_at = False, True, at
            seen = used = True
    if open_at is not None:
        intervals.append(Interval(open_at, None, tuple(sorted(notes)), **opened))
    settle_bin()
    if alive and not started_once:
        missing.add(START_MISSING)
    return Timeline(tuple(intervals), tuple(sorted(missing)), alive or not seen, life, last_made, bin_unknown)


def usage_cost(events: Iterable[UsageEvent], resources: Mapping[ResourceKey, Resource], *, as_of: datetime,
               collected_until: Mapping[tuple[str, str], datetime | None], allowed_lag: timedelta = timedelta(0),
               prices: dict[tuple[str, str], Price] | None = None, since: datetime | None = None) -> UsageCost:
    """`as_of`까지의 누적 예상 비용. `since`를 주면 그때부터 쓴 것만 센다(그 전의 기록은 상태를 아는 데 계속 쓴다).

    `collected_until`은 봐야 할 (계정, 위치)마다 기록을 빠짐없이 읽은 마지막 시각이다. 읽지 못했으면 None을 넣는다.
    비어 있으면 아무것도 확인하지 못한 것이므로 미확정이다. 마지막 수집이 `allowed_lag`보다 늦으면 금액은 내되 미확정이다.
    """
    as_of = _utc(as_of, "as_of")
    since = None if since is None else _utc(since, "since")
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

        def timeline(until: datetime) -> Timeline:
            gone = [(e.occurred_at, e.source) for e in _merge(grouped.get(parent, ()), until) if e.event_type == DELETED] if parent else []
            return rebuild(key.kind, grouped[key], as_of=until, server_deletions=gone)

        line = timeline(as_of)
        newest = max((e.occurred_at for e in grouped[key]), default=as_of)
        # `facts`는 전체 기록에서 마지막으로 만든 자원의 것이다. 그 자원이 조회 시각까지의 마지막 자원과 다르면 쓰지 않는다.
        # 뒤에 온 기록이 합쳐져도 바뀌지 않는 시각(`last_made`)을 견준다
        made_later = newest > as_of and timeline(newest).last_made != line.last_made
        seen_until = until.get((key.account, key.location))
        intervals = []
        for item in line.intervals:
            if since is not None and item.end is not None and item.end <= since:
                continue
            if since is not None and item.start < since:
                item = replace(item, start=since)
            why = set(item.reasons)
            if seen_until is None:
                why.add(NOT_COLLECTED)
            elif stale(seen_until) if item.end is None else item.end > seen_until:
                why.add(RECORDS_STALE)
            intervals.append(replace(item, reasons=tuple(sorted(why))))
        reasons = set(line.missing).union(*(i.reasons for i in intervals))
        if not grouped[key]:
            reasons.add(NO_EVENTS)
        if seen_until is None:
            reasons.add(NOT_COLLECTED)
        elif line.alive and stale(seen_until):           # 꺼진 서버도 수집이 늦으면 그 사이 켜졌을 수 있다
            reasons.add(RECORDS_STALE)
        return _cost(key, facts, tuple(intervals), line.last_life, tuple(sorted(reasons)), as_of, prices, unreadable, made_later,
                     line.bin_unknown, all_before=bool(line.intervals) and not intervals)

    costs = tuple(one(key) for key in sorted(grouped))
    behind = tuple(sorted(scope for scope, at in until.items() if stale(at)))
    return UsageCost(as_of, costs, behind, bool(until) and not behind and all(c.confirmed for c in costs))


def _cost(key: ResourceKey, facts: Resource | None, intervals: tuple[Interval, ...], last_life: int,
          reasons: tuple[str, ...], as_of: datetime, prices: Mapping[tuple[str, str], Price], unreadable: bool,
          made_later: bool, bin_unknown: bool, *, all_before: bool) -> ResourceCost:
    server = address = storage = in_bin = Decimal(0)
    uncosted: set[str] = set()
    unverified: set[str] = set()
    region = facts.region if facts is not None else None

    def price(item: str) -> Decimal | None:
        found = prices.get((region, item)) if region is not None else None
        if found is None:
            return None
        if not found.verified:
            unverified.add(item)
        return found.unit_price

    def spec(item: Interval, name: str):
        """생성 기록의 사양이 먼저다. 없으면 마지막 자원에만 `Resource`의 값을 쓴다. 출처끼리 다르면 모른다."""
        if name in item.disputed:
            return None
        value = getattr(item, name)
        return value if value is not None or made_later or item.life != last_life else getattr(facts, name)

    # 구간이 없어도 마지막 자원의 모르는 사실은 알린다. 그 자원이 아직 없던 때나 묻는 기간 전에 끝난 자원이면 알릴 것이 없다
    spans = [(i, i.seconds(as_of)) for i in intervals]
    if not spans and not made_later and not all_before:
        spans = [(Interval(as_of, as_of, life=last_life), 0)]
    if unreadable:
        uncosted.add("price_table_unreadable")
    elif facts is None:
        uncosted.add("unknown_resource")
    elif key.location not in (region, "global") and not key.location.startswith(f"{region}-"):
        uncosted.add("region_mismatch")                  # 자원이 있는 곳과 다른 리전의 단가를 쓰지 않는다
    elif key.kind == INSTANCE:
        cloud = next((p.cloud for p in prices.values() if p.region == region), None)
        for item, seconds in spans:
            hourly = instance_hourly(cloud, spec(item, "instance_type"), price)
            if hourly is None:
                uncosted.add("no_price")
            else:
                server += server_cost(hourly, seconds)
            public = spec(item, "public_ip")
            if public is None:
                uncosted.add("public_ip_unknown")
            elif public:
                ip = price("public_ipv4")
                if ip is None:
                    uncosted.add("no_price")
                else:
                    address += ip * seconds / Decimal(3600)
    else:
        monthly = price("disk" if key.kind == VOLUME else "snapshot")
        for item, seconds in spans:
            size = spec(item, "size_gb")
            if type(size) is not int or size <= 0:
                uncosted.add("bad_size")
            elif monthly is None:
                uncosted.add("no_price")                 # 스냅샷 단가는 아직 단가표에 없다
            else:
                amount = monthly * size * seconds / (HOURS_PER_MONTH * 3600)
                storage += amount
                in_bin += amount if item.in_bin else 0
    return ResourceCost(key, intervals, server, address, storage, reasons, tuple(sorted(uncosted)), tuple(sorted(unverified)), in_bin, bin_unknown)


def source_gaps(events: Iterable[UsageEvent], *, within: timedelta = timedelta(hours=1)) -> list[tuple[str, str, timedelta]]:
    """같은 일을 자원 조회와 감사 로그가 적은 시각의 차이(종류, 사건, 차이). `SAME_EVENT_WINDOW`가 실제 기록에 맞는지 재는 데 쓴다(K-85).

    자원 조회의 기록마다 가장 가까운 감사 로그 하나와 견준다. `within`보다 멀면 같은 일이 아니라고 보고 뺀다.
    """
    groups: dict[tuple[ResourceKey, str], dict[str, set[datetime]]] = {}
    for event in events:
        groups.setdefault((event.key, event.event_type), {}).setdefault(event.source, set()).add(event.occurred_at)
    out = []
    for (key, event_type), times in sorted(groups.items()):
        for seen in sorted(times.get(RESOURCE_READ, ())):
            gap = min((abs(seen - audit) for audit in times.get(CLOUD_AUDIT, ())), default=None)
            if gap is not None and gap <= within:
                out.append((key.kind, event_type, gap))
    return out
