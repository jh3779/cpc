"""기관 계정의 과금 사건을 모아 저장한다(D-141). 한 번 부르면 계정·위치 하나를 한 회차 읽는다. 서버에는 아직 연결하지 않았다.

- 연결된 계정만 읽는다. 아니면 클라우드를 부르지 않는다.
- 호출 기록은 겹쳐서 다시 읽는다. 늦게 보이는 기록이 있어 「빠짐없이 읽은 시각」은 조회 시각보다 `AUDIT_DELAY`만큼 앞이다. 이 시각은
  메모리에만 두므로 서비스를 다시 켜면 처음부터 읽고, 그동안의 비용은 「미확정」이다. 호출 기록이나 자원 조회가 하나라도 실패하면 나아가지 않는다.
- 생성 기록에 없는 사양은 지금 읽은 값으로 채운다. 이미 적힌 값과 다르면(사양을 바꿨다) 저장소가 모르는 값으로 바꿔 「계산 못 함」이 된다.
- 꺼졌거나 사라졌는데 호출 기록이 없으면(서버 안에서 끈 경우 등) 처음 본 시각에 끝난 것으로 `cpc_record`를 남긴다. 실제로는 그보다
  먼저 끝났고, D-141 ⑦에 따라 「미확정」이다. 지운 디스크·스냅샷이 다시 나타나면(휴지통에서 되살림) 같은 방식으로 생성을 남긴다.
  늦게 온 호출 기록과 겹치지 않게, 그 시각까지 호출 기록을 다 읽은 뒤에 남긴다. 그동안 다시 켜졌어도 꺼진 것을 본 시각은 남긴다.
  지운 직후 잠깐 보인 디스크는 목록이 늦은 것일 수 있어, 또 지운 기록이나 휴지통으로 되살린 것이 드러날 때까지 적지 않는다.
- 서버와 함께 지워졌어야 할 디스크가 서버가 지워진 뒤에도 보이면, 함께 지워지는지 모르는 것으로 고쳐 비용을 이어 간다.
- 휴지통을 읽지 못해도 회차는 끝난다. 대신 지운 디스크·스냅샷이 휴지통에 남았는지 모르는 것으로 남는다. 휴지통의 보관 기간은 하루
  이상이라, 지운 지 하루가 안 됐는데 휴지통에도 자원 목록에도 없으면 보관하지 않은 것이다. 그 사이 되살렸다가 또 지웠을 수 있어,
  없는 것을 처음 본 시각까지의 호출 기록을 더는 다시 읽지 않게 됐을 때(`_OVERLAP`이 지난 뒤) 다른 삭제가 없으면 확정한다.

부르는 쪽의 책임: 같은 계정·위치를 동시에 두 번 부르지 않는다. 주기는 임시로 `INTERVAL`이다(K-84).
"""
from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from typing import Any, Protocol

from .boto3_usage import AwsUsageReader, Observed, ServerSeen
from .org_aws import AwsSession, assume_org_role
from .org_registration import ConnectionStateError, ConnectionStore
from .port import AccessDenied, CloudError
from .usage_cost import (CPC_RECORD, CREATED, DELETED, DISK_END_UNKNOWN, INSTANCE, SAME_EVENT_WINDOW, SOURCE_RANK, STOP_MISSING, STOPPED,
                         VOLUME, ResourceKey, Timeline, UsageEvent, timelines)
from .usage_event_store import Record, UsageEventStore, changed, created_server, deleted_storage

INTERVAL = timedelta(minutes=10)
AUDIT_DELAY = timedelta(minutes=15)
ALLOWED_LAG = AUDIT_DELAY + 1.5 * INTERVAL                # 회차가 한 번도 빠지지 않으면 「빠짐없이 읽은 시각」은 이보다 늦지 않다
_OVERLAP = timedelta(hours=1)
_HISTORY = timedelta(days=90)                             # CloudTrail 이벤트 기록의 보관 기간
_BIN_AT_LEAST = timedelta(days=1)                         # 휴지통의 가장 짧은 보관 기간


@dataclass(frozen=True)
class _Unrecorded:
    """기록 없이 바뀐 것을 처음 본 때."""
    key: ResourceKey
    what: str
    at: datetime
    made: UsageEvent | None = None                        # 다시 나타난 자원의 그때 사양. 적기 전에 또 사라져도 남긴다
    gone: datetime | None = None                          # 정말 되살렸던 것인지 모르는 채 없어진 것을 처음 본 때


class UsageReader(Protocol):
    region: str

    def audit(self, since: datetime, until: datetime) -> list[Record]: ...
    def observe(self) -> Observed: ...
    def recycle_bin(self) -> list[Record]: ...


@dataclass(frozen=True)
class Round:
    collected_until: datetime | None                      # 이 시각까지의 기록은 빠짐없이 읽었다. 한 번도 다 읽지 못했으면 None
    problem: str | None                                   # 이번 회차가 끝까지 읽지 못한 이유: `denied`·`unavailable`
    recycle_bin_problem: str | None = None                # 휴지통만 읽지 못한 이유


def open_reader(org_ref: str, connection_id: str, *, connections: ConnectionStore, sts: Any, session_name: str,
                make: Callable[..., UsageReader] = AwsUsageReader.from_session) -> UsageReader:
    """그 기관의 연결로 읽기 역할을 맡아 읽는 도구를 만든다. 쓸 수 있는 연결이 아니면 역할을 맡지 않는다."""
    found = connections.get(org_ref, connection_id)
    if found.state != "usable" or found.account is None or found.region is None:
        raise ConnectionStateError("쓸 수 있는 연결이 아니다")
    session: AwsSession = assume_org_role(found.account, "read", sts=sts, session_name=session_name, region=found.region)
    return make(session, cloud_account_id=found.connection_id, account_number=found.account.account_id)


class UsageCollector:
    def __init__(self, store: UsageEventStore, *, now: Callable[[], datetime] = lambda: datetime.now(timezone.utc)) -> None:
        self._store, self._now = store, now
        self._until: dict[tuple[str, str], datetime | None] = {}
        self._from: dict[tuple[str, str], datetime] = {}
        self._unrecorded: dict[tuple[str, str], list[_Unrecorded]] = {}
        # (지운 자원, 지운 시각) → 휴지통에도 자원 목록에도 없는 것을 처음 본 시각
        self._absent: dict[tuple[str, str], dict[tuple[ResourceKey, datetime], datetime]] = {}

    def collected_until(self, cloud_account_id: str, region: str) -> datetime | None:
        return self._until.get((cloud_account_id, region))

    def collected_from(self, cloud_account_id: str, region: str) -> datetime | None:
        """호출 기록을 읽기 시작한 시각. 그보다 앞에 지워진 자원은 모른다."""
        return self._from.get((cloud_account_id, region))

    def collect(self, cloud_account_id: str, reader: UsageReader) -> Round:
        self._store.require_connected(cloud_account_id)
        scope, asked = (cloud_account_id, reader.region), self._now()
        before = self._until.get(scope)
        problems, seen, binned, bin_problem = [], None, None, []
        try:
            self._store.save(reader.audit(asked - _HISTORY if before is None else before - _OVERLAP, asked), collected_at=asked)
        except CloudError as error:
            problems.append(error)
        try:                                              # 자원 목록보다 먼저 읽는다. 그 사이 되살린 것은 자원 목록에 보인다
            binned = reader.recycle_bin()
        except CloudError as error:
            bin_problem.append(error)
        try:                                              # 호출 기록을 못 읽어도 지금 있는 자원은 남긴다
            seen = reader.observe()
        except CloudError as error:
            problems.append(error)
        until = before if problems else asked - AUDIT_DELAY
        if seen is not None:
            self._store.save(seen.records, collected_at=asked)
            self._store.save(_specifications(self._store.load(cloud_account_id), seen), collected_at=asked)
            seen_at = self._now()
            self._store.save(_left_behind(self._store.load(cloud_account_id), scope, seen, seen_at), collected_at=seen_at)
            self._record_unrecorded(scope, seen, seen_at, until,
                                    None if binned is None else {r.event.key: r.event.occurred_at for r in binned})
        if before is None and until is not None:
            self._from[scope] = asked - _HISTORY
        self._until[scope] = until
        if binned is not None:
            read_at = self._now()
            self._store.save(binned, collected_at=read_at)
            if seen is not None:
                self._record_not_kept(scope, seen, read_at, until)
        return Round(until, _why(problems), _why(bin_problem))

    def _record_not_kept(self, scope: tuple[str, str], seen: Observed, read_at: datetime, until: datetime | None) -> None:
        before, gone = self._absent.get(scope, {}), _absent(self._store.load(scope[0]), scope, seen, read_at)
        first = {(key, at): before.get((key, at), read_at) for key, at in gone if (key, at) in before or read_at - at < _BIN_AT_LEAST}
        self._store.save([deleted_storage(key, at, gone[key, at], kept_until=at) for (key, at), noticed in first.items()
                          if until is not None and noticed <= until - _OVERLAP], collected_at=read_at)
        self._absent[scope] = first                       # 적은 것은 다음 회차에 아는 것이 되어 빠진다

    def _record_unrecorded(self, scope: tuple[str, str], seen: Observed, seen_at: datetime, until: datetime | None,
                           binned: dict[ResourceKey, datetime] | None) -> None:
        """`until`까지의 호출 기록에 없어야 적는다. 그 뒤에 처음 본 것은 기록이 늦는 것인지 없는 것인지 아직 몰라 시각만 기억한다.
        `binned`는 지금 휴지통에 있는 자원과 그것을 지운 시각이다. 읽지 못했으면 None이고, 비어 있는 것과 다르다."""
        waiting = self._unrecorded.get(scope, [])
        for storage in (False, True):                     # 서버를 먼저 끝내야 함께 지워진 디스크를 따로 적지 않는다
            kept = self._store.load(scope[0])
            lines = {key: line for key, line in _lines(kept, scope, seen_at).items() if (key.kind != INSTANCE) == storage}
            deleted = {(e.key, e.occurred_at) for e in kept if e.event_type == DELETED}
            found, still = _unrecorded(lines, seen), []
            for e in waiting:
                if (e.key.kind != INSTANCE) == storage:
                    left = (_restored(e, lines[e.key], deleted, seen, binned, until) if e.what == CREATED else
                            _unexplained(e, lines, found, seen))
                    still += [] if left is False else [replace(e, gone=(e.gone or seen_at) if left is None else None)]
            known = {(e.key, e.what) for e in still if not _restarted_after(e.at, lines[e.key])}
            still += [_Unrecorded(key, what, seen_at, seen.storage[key] if what == CREATED else None) for key, what in found.items()
                      if (key, what) not in known]
            self._store.save([changed(e.key, e.what, e.at, CPC_RECORD) if e.made is None else
                              Record(replace(e.made, occurred_at=e.at, source=CPC_RECORD))
                              for e in still if until is not None and e.at <= until and e.gone is None], collected_at=seen_at)
            # 적은 것은 다음 회차에 설명된 것이 되어 빠진다
            waiting = [e for e in waiting if (e.key.kind != INSTANCE) != storage] + still
        self._unrecorded[scope] = waiting


def _why(problems: list[CloudError]) -> str | None:
    return None if not problems else "denied" if any(isinstance(p, AccessDenied) for p in problems) else "unavailable"


def _specifications(kept: Iterable[UsageEvent], seen: Observed) -> list[Record]:
    """이미 저장된 생성 기록에 지금 읽은 사양을 얹는다. 같은 출처로 적는다 — 자원 조회가 생성을 본 것은 아니다."""
    made: dict[ResourceKey, UsageEvent] = {}
    for event in kept:
        if event.event_type == CREATED and event.key in seen.servers:
            made[event.key] = max(made.get(event.key, event), event, key=lambda e: (e.occurred_at, -SOURCE_RANK[e.source]))
    out = []
    for key, event in made.items():
        server = seen.servers[key]
        volumes = None if server.volumes is None else [v for at, v in server.volumes if at <= event.occurred_at + SAME_EVENT_WINDOW
                                                       and not _made_before(replace(key, kind=VOLUME, resource_id=v.volume_id), event, seen)]
        out.append(created_server(key, event.occurred_at, event.source, instance_type=server.instance_type,
                                  public_ip=server.public_ip, volumes=volumes))      # 뒤에 붙였거나 먼저 만든 디스크는 함께 생긴 것이 아니다
    return out


def _made_before(disk: ResourceKey, server: UsageEvent, seen: Observed) -> bool:
    return disk in seen.storage and seen.storage[disk].occurred_at < server.occurred_at - SAME_EVENT_WINDOW


def _lines(kept: Iterable[UsageEvent], scope: tuple[str, str], as_of: datetime) -> dict[ResourceKey, Timeline]:
    return timelines((e for e in kept if (e.key.account, e.key.location) == scope), as_of=as_of)


def _unrecorded(lines: dict[ResourceKey, Timeline], seen: Observed) -> dict[ResourceKey, str]:
    """기록과 지금 상태가 어긋난 자원. 이어지는 줄 알았는데 꺼졌거나 사라졌고, 지운 줄 알았는데 있다."""
    out: dict[ResourceKey, str] = {}
    for key, line in lines.items():
        server: ServerSeen | None = seen.servers.get(key)
        if key in seen.storage:
            if not line.alive:
                out[key] = CREATED
        elif server is None or server.state == "terminated":
            if line.alive:
                out[key] = DELETED
        elif server.state == "stopped" and any(i.end is None for i in line.intervals):
            out[key] = STOPPED
    return out


def _unexplained(change: _Unrecorded, lines: dict[ResourceKey, Timeline], found: dict[ResourceKey, str], seen: Observed) -> bool:
    """앞 회차에서 본 변화가 아직 호출 기록으로 설명되지 않는가. 중지는 그 뒤에 또 바뀌었어도 남는다."""
    key, at = change.key, change.at
    if change.what == DELETED:
        return found.get(key) == change.what
    server = seen.servers.get(key)
    return any(i.start < at and (server is None or server.state not in ("pending", "running") if i.end is None else
                                 at < i.end and STOP_MISSING in i.reasons) for i in lines[key].intervals)


def _restored(change: _Unrecorded, line: Timeline, deleted: set[tuple[ResourceKey, datetime]], seen: Observed,
              binned: dict[ResourceKey, datetime] | None, until: datetime | None) -> bool | None:
    """지운 뒤에 다시 보인 자원을 그때 정말 되살렸던 것인가. None은 아직 모름. 지운 직후에 보인 것은 목록이 늦게 바뀐 것일 수 있다."""
    key, at = change.key, change.at
    ends = [i.end for i in line.intervals if not i.in_bin or (key, i.end) in deleted]     # 휴지통 구간은 또 지워서 끝난 것만
    if any(not i.in_bin and (i.end is None or i.end >= at) for i in line.intervals):
        return False                                      # 그때 있던 것으로 이미 계산했다. 지금 또 보이면 그 뒤에 다시 되살린 것이다
    if any(end >= at for end in ends):                    # 본 뒤에 또 지웠다
        return True
    if key in seen.storage:                               # 모르는 채 없어졌다가 또 보이면, 되살린 때는 지금 본 쪽이다
        return change.gone is None
    if binned is not None and binned.get(key, at) < at:   # 보기 전에 지운 것이 그대로 휴지통에 있다
        return False
    last = max(ends)
    if at - last > SAME_EVENT_WINDOW:
        return True
    if key not in (binned or ()) and any(i.in_bin and i.end is None for i in line.intervals):
        return None if binned is None else True           # 아직 휴지통에 있어야 하는데 없으면 되살린 것이다
    # 휴지통에 들어간 시각이 본 뒤여도 지우기 시작한 때와 몇 초 다른 것일 수 있다. 또 지운 기록이 늦게 올 수 있어, 없어진 것을
    # 처음 본 때까지의 호출 기록을 더는 다시 읽지 않게 될 때까지 기다린다
    return None if until is None or change.gone is None or until - _OVERLAP < change.gone else False


def _restarted_after(at: datetime, line: Timeline) -> bool:
    return any(i.start > at for i in line.intervals)


def _left_behind(kept: tuple[UsageEvent, ...], scope: tuple[str, str], seen: Observed, seen_at: datetime) -> list[Record]:
    """서버와 함께 지워진 것으로 계산했는데 아직 있는 디스크. 서버를 지우기 직전에 설정을 껐거나 떼어 낸 것이다.

    서버의 생성 기록에 「함께 지워지지 않음」을 얹으면, 앞서 읽은 값과 달라 저장소가 「모름」으로 바꾼다. 지워지는 중에 잠깐
    보이는 디스크를 남은 것으로 보지 않게 `SAME_EVENT_WINDOW`를 둔다.
    디스크 자체의 삭제 기록이 있으면 정말 지워졌다가 휴지통에서 되살린 것이라 여기서 고치지 않는다.
    """
    deleted = [e for e in kept if e.event_type == DELETED and e.key.kind == VOLUME]
    out = []
    for key, line in _lines(kept, scope, seen_at).items():
        for end in line.server_ends:
            left = {v.volume_id for v in end.volumes if v.deleted_with_server and seen_at - end.at > SAME_EVENT_WINDOW
                    and (disk := replace(key, kind=VOLUME, resource_id=v.volume_id)) in seen.storage
                    and not any(e.key == disk and e.occurred_at > end.made for e in deleted)}
            if left:
                # 앞서 「모름」이 된 디스크도 함께 적는다. 이 값은 저장된 「모름」을 바꾸지 않는다
                volumes = [replace(v, deleted_with_server=False) if v.volume_id in left or v.deleted_with_server is None else v
                           for v in end.volumes]
                out += [created_server(key, e.occurred_at, e.source, instance_type=None, public_ip=None, volumes=volumes)
                        for e in kept if e.key == key and e.event_type == CREATED and e.occurred_at == end.made]
    return out


def _absent(kept: tuple[UsageEvent, ...], scope: tuple[str, str], seen: Observed, read_at: datetime) -> dict[tuple[ResourceKey, datetime], str]:
    """휴지통에도 자원 목록에도 없는, 지운 디스크·스냅샷. (자원, 지운 시각) → 그 삭제의 출처. 끝난 시각을 확실히 모르는 삭제(처음 본 시각만
    아는 `cpc_record`, 언제 함께 지워졌는지 모르는 디스크)와, 그 뒤에 또 지운 기록이 있어 되살렸던 것이 드러난 삭제는 뺀다."""
    lines = _lines(kept, scope, read_at)
    deleted = {(e.key, e.occurred_at): e.source for e in sorted(kept, key=lambda e: -SOURCE_RANK[e.source]) if e.event_type == DELETED}
    last_deleted: dict[ResourceKey, datetime] = {}
    for (key, at), source in sorted(deleted.items()):
        if source != CPC_RECORD:
            last_deleted[key] = at
    with_server = {(replace(server, kind=VOLUME, resource_id=v.volume_id), end.at): end.source
                   for server, line in lines.items() for end in line.server_ends for v in end.volumes}
    out = {}
    for key, line in lines.items():
        if line.alive or not line.bin_unknown or key in seen.storage:
            continue
        last = line.intervals[-1]
        at = last.end
        source = deleted.get((key, at)) or with_server.get((key, at))
        if at is None or source in (None, CPC_RECORD) or DISK_END_UNKNOWN in last.reasons:
            continue
        if last_deleted.get(key, at) <= at:
            out[key, at] = source
    return out
