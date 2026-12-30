"""사용 구간 복원과 누적 예상 비용 계산(D-121 ②, D-141). 파일(단가표 제외)·네트워크·클라우드·LLM을 쓰지 않는다.

- `rebuild`: 자원 하나의 생성·시작·중지·삭제 기록에서 서버가 켜져 있던 구간, 디스크·스냅샷을 보유한 구간을 만든다.
- `timelines`: 여러 자원의 기록을 한 번에 복원한다. 서버의 생애마다 함께 생긴 디스크를 짝지어, 그 서버의 삭제만 그 디스크에 적용한다.
- `usage_cost`: 그 구간에 단가표를 곱해 조회 시각까지의 누적액을 서버·공인 IPv4·저장 자원으로 나눠 낸다.

입력 순서와 중복은 결과를 바꾸지 않는다. 근거가 모자라면 0원으로 넘기지 않고 이유와 함께 「미확정」으로 둔다.
기록 수집과 저장, 자원이 어느 팀·과정의 것인지 가리는 일은 부르는 쪽이 한다.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from .pricing import HOURS_PER_MONTH, PRICED_DISK_TYPE, Price, PriceTableError, instance_hourly, load_prices, server_cost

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
DISK_END_UNKNOWN = "disk_end_unknown"         # 서버는 지워졌는데 이 디스크도 함께 지워졌는지 모른다
DISKS_UNKNOWN = "disks_unknown"               # 지워진 서버와 함께 생긴 디스크가 무엇인지 모른다
_SPEC = ("size_gb", "volume_type", "instance_type", "public_ip")   # 생성 기록이 싣는 사양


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
class AttachedVolume:
    """서버와 함께 생긴 디스크."""
    volume_id: str
    deleted_with_server: bool | None          # 서버를 지우면 함께 지워지는가. None은 기록끼리 달라 모름


@dataclass(frozen=True)
class UsageEvent:
    key: ResourceKey
    event_type: str
    occurred_at: datetime
    source: str
    # 생성 기록에 싣는 그때의 사양. 같은 이름으로 다시 만든 자원은 앞 자원과 사양이 다를 수 있다
    size_gb: int | None = None
    volume_type: str | None = None            # 디스크만. `gp3`·`gp2` 등 클라우드가 적은 이름
    instance_type: str | None = None
    public_ip: bool | None = None
    disputed: frozenset[str] = frozenset()    # 합친 기록끼리 값이 달랐던 사양. 다른 값으로 채우지 않는다
    volumes: tuple[AttachedVolume, ...] | None = None     # 서버 생성: 함께 생긴 디스크. 빈 값은 「디스크 없음」, None은 「모름」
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

    사양(`region`을 뺀 나머지)은 **마지막으로 만든 자원**의 것이다. 그 앞에 같은 이름으로 있던 자원의
    구간은 생성 기록에 실린 사양만 쓴다. 생성 기록에 사양이 있으면 그 값이 먼저다. 조회 시각 뒤에 다시 만든 기록이 있으면
    조회 시각까지의 구간에는 이 사양을 쓰지 않는다.
    """
    region: str
    instance_type: str | None = None          # 서버
    public_ip: bool | None = None             # 서버. 켜져 있는 동안만 붙는 자동 할당 주소
    size_gb: int | None = None                # 디스크, 스냅샷(원본 디스크 전체 크기 — 최대 추정)
    volume_type: str | None = None            # 디스크


@dataclass(frozen=True)
class ServerEnd:
    """서버의 한 생애가 삭제로 끝난 일. 함께 생긴 디스크를 끝낼 때 쓴다."""
    at: datetime
    source: str
    made: datetime                            # 그 생애의 생성 시각. 이름을 다시 쓴 디스크 가운데 어느 것인지 가린다
    volumes: tuple[AttachedVolume, ...]


@dataclass(frozen=True)
class DiskEnd:
    """디스크 하나에서 본 `ServerEnd`."""
    at: datetime
    source: str
    made: datetime
    together: bool | None                     # 함께 지워졌는가. None은 모름


@dataclass(frozen=True)
class Interval:
    start: datetime
    end: datetime | None                      # None이면 조회 시각에도 이어지고 있다
    reasons: tuple[str, ...] = ()             # 비어 있으면 확정
    life: int = 0                             # 같은 이름으로 몇 번째 만든 자원인가
    size_gb: int | None = None                # 이 자원의 생성 기록에 실린 사양
    volume_type: str | None = None
    instance_type: str | None = None
    public_ip: bool | None = None
    disputed: frozenset[str] = frozenset()    # 출처끼리 값이 달라 모르는 사양
    in_bin: bool = False                      # 지운 뒤 휴지통에 남아 있던 구간. 요금은 지우기 전과 같다
    began: datetime | None = None             # 묻는 기간보다 앞서 시작했으면 원래 시작 시각. `start`는 기간의 시작으로 옮겨 둔다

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
    server_ends: tuple[ServerEnd, ...] = ()   # 서버만. 함께 생긴 디스크를 아는 생애의 삭제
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
    return replace(a, disputed=frozenset(disputed), first_seen=first, volumes=_same_volumes(a.volumes, b.volumes), kept_until=kept, **known)


def _same_volumes(a: tuple[AttachedVolume, ...] | None, b: tuple[AttachedVolume, ...] | None) -> tuple[AttachedVolume, ...] | None:
    """한쪽만 알면 그 목록. 둘 다 알면 디스크마다 견주고, 값이 다르거나 한쪽에만 있는 디스크는 모름으로 남긴다."""
    if a is None or b is None:
        return b if a is None else a
    x, y = ({v.volume_id: v.deleted_with_server for v in found} for found in (a, b))
    return tuple(AttachedVolume(i, x.get(i) if x.get(i) == y.get(i) else None) for i in sorted(x | y))


def _next_volumes(before: tuple[AttachedVolume, ...] | None, now: tuple[AttachedVolume, ...] | None) -> tuple[AttachedVolume, ...] | None:
    """삭제 기록 없이 서버가 또 생겼을 때의 목록. 새 목록에만 있는 디스크는 그대로 믿고, 나머지는 `_same_volumes`를 따른다."""
    if before is None or now is None:
        return now if before is None else before
    old = {v.volume_id for v in before}
    return (*(v for v in _same_volumes(before, now) if v.volume_id in old), *(v for v in now if v.volume_id not in old))


def _merge(events: Iterable[UsageEvent], as_of: datetime, deletions: Iterable[datetime] = ()) -> list[UsageEvent]:
    """`as_of`까지의 기록에서 출처가 다른 같은 사건을 하나로 합친다.

    앞선 출처의 기록 하나는 다른 출처마다 가장 가까운 기록 하나만 흡수한다. CPC가 적은 중지·삭제는 끝난 것을 나중에 본 시각이라,
    그 앞에 클라우드의 같은 기록이 있고 사이에 다시 시작하거나 만든 기록이 없으면 폭을 넘어도 같은 사건이다. `deletions`는 디스크가 서버와 함께 지워진
    시각이며, 그 앞뒤의 생성 기록은 합치지 않는다.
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

    def same_time(k: UsageEvent, event: UsageEvent) -> bool:
        seen_later = event.source == CPC_RECORD and event.event_type in (STOPPED, DELETED) and k.occurred_at <= event.occurred_at \
            and not any(e.event_type in (CREATED, STARTED) and k.occurred_at <= e.occurred_at <= event.occurred_at for e in distinct)
        return seen_later or abs(k.occurred_at - event.occurred_at) <= SAME_EVENT_WINDOW

    for event in distinct:
        near = [i for i, k in enumerate(kept) if k.event_type == event.event_type and k.source != event.source
                and (i, event.source) not in absorbed
                and same_time(k, event) and not separated(k, event)]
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
            server_ends: Iterable[DiskEnd] = ()) -> Timeline:
    """자원 하나의 기록을 발생 시각 순으로 이어 구간을 만든다. `as_of` 뒤의 기록은 아직 없는 것으로 본다.

    `server_ends`는 디스크에만 준다: 그 디스크와 함께 생긴 서버들이 지워진 일. 이 디스크도 함께 지워진 것이 확실하면 서버가 지워진
    시각에 끝내고, 그 뒤 `SAME_EVENT_WINDOW` 안의 디스크 삭제 기록은 같은 일로 본다. 함께 지워졌는지 모르면 구간을 닫지 않고
    「미확정」으로 두되, 디스크 자체의 삭제 기록이 있으면 그 시각에 끝낸다.
    디스크 자체의 삭제 기록이 있은 뒤 같은 출처의 삭제 기록이 또 오면, 5분 안이어도 되살린 뒤 다시 지운 것으로 보고 둘째 삭제까지의
    요금을 넣는다. 서버와 함께 지워진 디스크면 첫 기록만 서버 삭제와 같은 일이다.
    """
    as_of = _utc(as_of, "as_of")
    ends = [e for e in server_ends if e.at <= as_of]
    # 생성 기록은 이 디스크를 정말 끝낸 서버 삭제의 앞뒤에서만 나눈다. 나눈 시각과 끝낸 시각이 같아질 때까지 다시 잇는다
    events, cuts, tried = list(events), {e.at for e in ends}, []
    while True:
        line, closed = _walk(kind, _merge(events, as_of, cuts), ends, as_of)
        if closed == cuts:
            return line
        if closed in tried:                              # 판단이 뒤집히기를 되풀이한다. 그동안 디스크를 끝낸 시각에서만 나누고 미확정으로 둔다
            line, _ = _walk(kind, _merge(events, as_of, cuts.union(*tried[tried.index(closed):])), ends, as_of)
            return replace(line, missing=tuple(sorted({*line.missing, DISK_END_UNKNOWN})))
        tried.append(cuts)
        cuts = closed


def _walk(kind: str, events: list[UsageEvent], ends: list[DiskEnd], as_of: datetime) -> tuple[Timeline, set[datetime]]:
    """합친 기록을 시각 순으로 잇는다. 구간과, 디스크를 끝낸 서버 삭제의 시각을 돌려준다."""
    entries: list[tuple[datetime, str, str, UsageEvent | DiskEnd]] = [
        (e.occurred_at, e.event_type, e.source, e) for e in events]
    entries += [(e.at, _WITH_SERVER, e.source, e) for e in ends]
    by_time: dict[datetime, list[tuple[str, str, UsageEvent | DiskEnd]]] = {}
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
    gone_at: datetime | None = None                      # 그 자원의 기록(삭제·재생성)으로 앞 자원이 끝난 마지막 시각
    server_made: datetime | None = None                  # 지금 서버의 생성 기록 시각. 생성 기록을 못 봤으면 None
    volumes: tuple[AttachedVolume, ...] | None = None    # 지금 서버와 함께 생긴 디스크
    server_ended: list[ServerEnd] = []
    end_unknown = False                                  # 지금 디스크가 이미 서버와 함께 지워졌을 수 있는가
    closed: set[datetime] = set()
    ended: tuple[datetime, dict[str, object]] | None = None   # 아직 휴지통 구간을 만들지 않은 삭제(시각, 사양). 디스크·스냅샷만
    deleted_itself = False                               # `ended`에 디스크 자체의 삭제 기록이 있는가. 서버와 함께 지워진 것만 알면 False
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

    def settle_bin(until: datetime | None = None, *, there: bool = False) -> None:
        """지운 자원이 휴지통에 있던 구간. 다시 나타났으면(되살림) 그때까지다. `there`면 휴지통을 못 봤어도 그때까지 있었던 것이 확실하다."""
        nonlocal ended, kept_until, bin_unknown
        kept_until = until if there else kept_until
        if ended is not None and kept_until is None:
            bin_unknown = True
        elif ended is not None:
            last = kept_until if until is None else min(kept_until, until)
            if last > ended[0]:
                intervals.append(Interval(ended[0], last if last <= as_of else None, **ended[1], in_bin=True))
        ended = kept_until = None

    def taken(end: DiskEnd) -> bool | None:
        """그 서버가 지금 디스크를 데려갔는가. None은 모름. 서버를 만든 뒤에 끝난 앞 디스크가 있고 지금 디스크가 뒤늦게 생겼으면 앞 디스크의 일이다."""
        late, another = last_made[0] > end.made + SAME_EVENT_WINDOW, gone_at is not None and gone_at > end.made
        return False if late and another else True if end.together and not late and not another else None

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
                settle_bin(at, there=source == CPC_RECORD)   # 새로 만든 시각 없이 다시 보인 것만 CPC가 적는다. 같은 자원이다
                if alive:                                # 삭제 기록 없이 또 생겼다. 앞 자원은 이때까지로 본다
                    close(at, source, DELETE_MISSING)
                    missing.add(DELETE_MISSING)
                    gone_at = at
                volumes = _next_volumes(volumes, event.volumes)
                server_made = at if kind == INSTANCE else None
                life, spec = life + used, {f: getattr(event, f) for f in (*_SPEC, "disputed")}
                last_made = (event.first_seen or at, CREATED)
                # 생성 기록끼리 시각이 달라 그 사이에 서버가 지워졌으면, 어느 쪽이 먼저인지 모른다
                end_unknown = any(last_made[0] <= e.at < at and taken(e) is not False for e in ends)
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
                if alive and taken(event):
                    ended, deleted_itself = (at, dict(opened)) if open_at is not None else None, False
                    close(at, source, *((DISK_END_UNKNOWN,) if end_unknown else ()))
                    alive, gone, closed_with_server = False, True, at
                    closed.add(at)
                elif alive and taken(event) is None:     # 같은 시각에 확실한 삭제가 있으면 그것이 끝낸다
                    end_unknown = end_unknown or not any(taken(e) for t, _, e in group if t == _WITH_SERVER)
            else:                                        # DELETED
                if kind != INSTANCE and open_at is not None:
                    ended = (at, dict(opened))
                elif ended is not None and (deleted_itself or at - ended[0] > SAME_EVENT_WINDOW):
                    # 되살린 기록 없이 또 지웠다. 휴지통에 있었든 되살려 썼든 요금은 같으므로 여기까지 잇고, 다시 지운 뒤는 따로 본다.
                    # 휴지통에 남았는지 몰랐거나 남지 않았다고 적어 뒀어도, 또 지울 수 있었으면 그때까지 있었다
                    before = ended[1]
                    settle_bin(at, there=True)
                    missing.add(CREATE_MISSING)
                    ended = (at, before)
                deleted_itself = True
                kept_until = event.kept_until or kept_until
                if alive or open_at is not None:
                    if not started_once:
                        missing.add(START_MISSING)
                    close(at, source)
                    if source == CPC_RECORD:             # 이미 중지된 서버의 삭제를 CPC 기록만으로 알았다
                        missing.add(WEAK_SOURCE)
                    if server_made is not None and volumes is None:
                        missing.add(DISKS_UNKNOWN)
                    elif server_made is not None:
                        server_ended.append(ServerEnd(at, source, server_made, volumes))
                elif closed_with_server is None or at - closed_with_server > SAME_EVENT_WINDOW:
                    missing.add(CREATE_MISSING)
                if not gone:                             # 이미 끝난 자원의 삭제 기록이 늦게 또 온 것이면 앞의 시각을 둔다
                    gone_at = at
                alive, gone, server_made, volumes = False, True, None, None
            seen = used = True
    if open_at is not None:
        notes |= {DISK_END_UNKNOWN} if end_unknown else set()
        intervals.append(Interval(open_at, None, tuple(sorted(notes)), **opened))
    settle_bin()
    if alive and not started_once:
        missing.add(START_MISSING)
    return Timeline(tuple(intervals), tuple(sorted(missing)), alive or not seen, life, last_made, tuple(server_ended), bin_unknown), closed


def timelines(events: Iterable[UsageEvent], *, as_of: datetime) -> dict[ResourceKey, Timeline]:
    """기록이 있는 자원마다의 구간. 디스크에는 함께 생긴 서버들의 삭제를 생애별로 건넨다."""
    grouped: dict[ResourceKey, list[UsageEvent]] = {}
    for event in events:
        grouped.setdefault(event.key, []).append(event)
    lines = {key: rebuild(key.kind, found, as_of=as_of) for key, found in grouped.items() if key.kind == INSTANCE}
    ends: dict[ResourceKey, list[DiskEnd]] = {}
    for key, line in lines.items():
        for end in line.server_ends:
            for volume in end.volumes:
                disk = replace(key, kind=VOLUME, resource_id=volume.volume_id)
                if volume.deleted_with_server is not False:
                    ends.setdefault(disk, []).append(DiskEnd(end.at, end.source, end.made, volume.deleted_with_server))
    return lines | {key: rebuild(key.kind, found, as_of=as_of, server_ends=ends.get(key, ()))
                    for key, found in grouped.items() if key.kind != INSTANCE}


def usage_cost(events: Iterable[UsageEvent], resources: Mapping[ResourceKey, Resource], *, as_of: datetime,
               collected_from: Mapping[tuple[str, str], datetime | None],
               collected_until: Mapping[tuple[str, str], datetime | None], allowed_lag: timedelta = timedelta(0),
               prices: dict[tuple[str, str], Price] | None = None, since: datetime | None = None) -> UsageCost:
    """`as_of`까지의 누적 예상 비용. `since`를 주면 그때부터 쓴 것만 센다(그 전의 기록은 상태를 아는 데 계속 쓴다).

    `collected_until`은 봐야 할 (계정, 위치)마다 기록을 빠짐없이 읽은 마지막 시각이다. 읽지 못했으면 None을 넣는다.
    비어 있으면 아무것도 확인하지 못한 것이므로 미확정이다. 마지막 수집이 `allowed_lag`보다 늦으면 금액은 내되 미확정이다.
    `collected_from`은 그 기록을 읽기 시작한 시각이다. `as_of`가 그보다 앞이면 읽은 적이 없는 때라 읽지 못한 것과 같다. `as_of`가
    뒤여도 읽기 시작하기 전에 지워진 자원은 금액에 없다. `resources`에 넣은 자원이면 기록이 없다고(`no_events`) 알린다.
    """
    as_of = _utc(as_of, "as_of")
    since = None if since is None else _utc(since, "since")
    if allowed_lag < timedelta(0):
        raise ValueError("allowed_lag")
    began = {scope: _utc(at, "collected_from") for scope, at in collected_from.items() if at is not None}
    until = {scope: None if at is None or scope not in began or as_of < began[scope] else _utc(at, "collected_until")
             for scope, at in collected_until.items()}
    events = list(events)
    lines = timelines(events, as_of=as_of)
    newest = max((e.occurred_at for e in events), default=as_of)
    latest = timelines(events, as_of=newest) if newest > as_of else lines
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
        line = lines.get(key) or rebuild(key.kind, (), as_of=as_of)
        # `facts`는 전체 기록에서 마지막으로 만든 자원의 것이다. 그 자원이 조회 시각까지의 마지막 자원과 다르면 쓰지 않는다.
        # 뒤에 온 기록이 합쳐져도 바뀌지 않는 시각(`last_made`)을 견준다
        made_later = key in lines and latest[key].last_made != line.last_made
        seen_until = until.get((key.account, key.location))
        intervals = []
        for item in line.intervals:
            if since is not None and item.end is not None and item.end <= since:
                continue
            if since is not None and item.start < since:
                item = replace(item, start=since, began=item.start)
            why = set(item.reasons)
            if seen_until is None:
                why.add(NOT_COLLECTED)
            elif stale(seen_until) if item.end is None else item.end > seen_until:
                why.add(RECORDS_STALE)
            intervals.append(replace(item, reasons=tuple(sorted(why))))
        reasons = set(line.missing).union(*(i.reasons for i in intervals))
        if key not in lines:
            reasons.add(NO_EVENTS)
        if seen_until is None:
            reasons.add(NOT_COLLECTED)
        elif line.alive and stale(seen_until):           # 꺼진 서버도 수집이 늦으면 그 사이 켜졌을 수 있다
            reasons.add(RECORDS_STALE)
        return _cost(key, facts, tuple(intervals), line.last_life, tuple(sorted(reasons)), as_of, prices, unreadable, made_later,
                     line.bin_unknown, all_before=bool(line.intervals) and not intervals)

    costs = tuple(one(key) for key in sorted(lines.keys() | resources.keys()))
    behind = tuple(sorted(scope for scope, at in until.items() if stale(at)))
    return UsageCost(as_of, costs, behind, bool(until) and not behind and all(c.confirmed for c in costs))


def _seconds(item: Interval, as_of: datetime) -> tuple[int, int]:
    """(기간 전에 이어진 시간, 기간 안의 시간). 처음부터 잰 시간의 차이로 내어, 기간의 경계에서 1초 미만을 두 번 올리지 않는다."""
    whole = replace(item, start=item.began or item.start)
    before = replace(whole, end=min(item.start, as_of)).seconds(as_of)
    return before, whole.seconds(as_of) - before


def _cost(key: ResourceKey, facts: Resource | None, intervals: tuple[Interval, ...], last_life: int,
          reasons: tuple[str, ...], as_of: datetime, prices: Mapping[tuple[str, str], Price], unreadable: bool,
          made_later: bool, bin_unknown: bool, *, all_before: bool) -> ResourceCost:
    server = address = storage = in_bin = Decimal(0)
    uncosted: set[str] = set()
    unverified: set[str] = set()
    region = facts.region if facts is not None else None
    cloud = next((p.cloud for p in prices.values() if p.region == region), None)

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
    spans = [(i, *_seconds(i, as_of)) for i in intervals]
    if not spans and not made_later and not all_before:
        spans = [(Interval(as_of, as_of, life=last_life), 0, 0)]
    if unreadable:
        uncosted.add("price_table_unreadable")
    elif facts is None:
        uncosted.add("unknown_resource")
    elif key.location not in (region, "global") and not key.location.startswith(f"{region}-"):
        uncosted.add("region_mismatch")                  # 자원이 있는 곳과 다른 리전의 단가를 쓰지 않는다
    elif key.kind == INSTANCE:
        for item, before, seconds in spans:
            hourly = instance_hourly(cloud, spec(item, "instance_type"), price)
            if hourly is None:
                uncosted.add("no_price")
            else:
                server += server_cost(hourly, before + seconds) - server_cost(hourly, before)   # 최소 60초를 기간마다 다시 받지 않는다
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
        for item, _, seconds in spans:
            size, disk_type = spec(item, "size_gb"), spec(item, "volume_type")
            sized, typed = type(size) is int and size > 0, key.kind == SNAPSHOT or disk_type is not None
            if not sized:
                uncosted.add("bad_size")
            if not typed:
                uncosted.add("disk_type_unknown")
            if not (sized and typed):
                continue
            # 단가를 받아 둔 종류가 아닌 디스크와 GCP 스냅샷은 아직 단가가 없다. 다른 종류의 단가를 대신 쓰지 않는다
            monthly = price("snapshot") if key.kind == SNAPSHOT else price("disk") if disk_type == PRICED_DISK_TYPE.get(cloud) else None
            if monthly is None:
                uncosted.add("no_price")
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
