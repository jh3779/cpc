"""기관 계정의 과금 사건을 모아 저장한다(D-141). 한 번 부르면 계정·위치 하나를 한 회차 읽는다. 서버에는 아직 연결하지 않았다.

- 연결된 계정만 읽는다. 아니면 클라우드를 부르지 않는다.
- 호출 기록은 겹쳐서 다시 읽는다. 늦게 보이는 기록이 있어 「빠짐없이 읽은 시각」은 조회 시각보다 `AUDIT_DELAY`만큼 앞이다. 이 시각은
  메모리에만 두므로 서비스를 다시 켜면 처음부터 읽고, 그동안의 비용은 「미확정」이다. 호출 기록이나 자원 조회가 하나라도 실패하면 나아가지 않는다.
- 생성 기록에 없는 사양은 지금 읽은 값으로 채운다. 이미 적힌 값과 다르면(사양을 바꿨다) 저장소가 모르는 값으로 바꿔 「계산 못 함」이 된다.
- 꺼졌거나 사라졌는데 호출 기록이 없으면(서버 안에서 끈 경우 등) 처음 본 시각에 끝난 것으로 `cpc_record`를 남긴다. 실제로는 그보다
  먼저 끝났고, D-141 ⑦에 따라 「미확정」이다. 늦게 온 호출 기록과 겹치지 않게, 그 시각까지 호출 기록을 다 읽은 뒤에 남긴다. 그동안
  다시 켜졌어도 꺼진 것을 본 시각은 남긴다.
- 서버와 함께 지워졌어야 할 디스크가 서버가 지워진 뒤에도 보이면, 함께 지워지는지 모르는 것으로 고쳐 비용을 이어 간다.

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
from .usage_cost import (CPC_RECORD, CREATED, DELETED, INSTANCE, SAME_EVENT_WINDOW, SOURCE_RANK, STOP_MISSING, STOPPED, VOLUME,
                         ResourceKey, Timeline, UsageEvent, timelines)
from .usage_event_store import Record, UsageEventStore, changed, created_server

INTERVAL = timedelta(minutes=10)
AUDIT_DELAY = timedelta(minutes=15)
_OVERLAP = timedelta(hours=1)
_HISTORY = timedelta(days=90)                             # CloudTrail 이벤트 기록의 보관 기간
_Ending = tuple[ResourceKey, str, datetime]               # 기록 없이 끝난 자원, 사건, 처음 본 시각


class UsageReader(Protocol):
    region: str

    def audit(self, since: datetime, until: datetime) -> list[Record]: ...
    def observe(self) -> Observed: ...


@dataclass(frozen=True)
class Round:
    collected_until: datetime | None                      # 이 시각까지의 기록은 빠짐없이 읽었다. 한 번도 다 읽지 못했으면 None
    problem: str | None                                   # 이번 회차가 끝까지 읽지 못한 이유: `denied`·`unavailable`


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
        self._endings: dict[tuple[str, str], list[_Ending]] = {}

    def collected_until(self, cloud_account_id: str, region: str) -> datetime | None:
        return self._until.get((cloud_account_id, region))

    def collected_from(self, cloud_account_id: str, region: str) -> datetime | None:
        """호출 기록을 읽기 시작한 시각. 그보다 앞에 지워진 자원은 모른다."""
        return self._from.get((cloud_account_id, region))

    def collect(self, cloud_account_id: str, reader: UsageReader) -> Round:
        self._store.require_connected(cloud_account_id)
        scope, asked = (cloud_account_id, reader.region), self._now()
        before = self._until.get(scope)
        problems, seen = [], None
        try:
            self._store.save(reader.audit(asked - _HISTORY if before is None else before - _OVERLAP, asked), collected_at=asked)
        except CloudError as error:
            problems.append(error)
        try:                                              # 호출 기록을 못 읽어도 지금 있는 자원은 남긴다
            seen = reader.observe()
        except CloudError as error:
            problems.append(error)
        until = before if problems else asked - AUDIT_DELAY
        if seen is not None:
            self._store.save(seen.records, collected_at=asked)
            self._store.save(_specifications(self._store.load(cloud_account_id), seen), collected_at=asked)
            seen_at = self._now()
            self._record_endings(scope, seen, seen_at, until)
            self._store.save(_left_behind(self._store.load(cloud_account_id), scope, seen, seen_at), collected_at=seen_at)
        if before is None and until is not None:
            self._from[scope] = asked - _HISTORY
        self._until[scope] = until
        return Round(until, None if not problems else "denied" if any(isinstance(p, AccessDenied) for p in problems) else "unavailable")

    def _record_endings(self, scope: tuple[str, str], seen: Observed, seen_at: datetime, until: datetime | None) -> None:
        """`until`까지의 호출 기록에 없어야 적는다. 그 뒤에 처음 본 것은 기록이 늦는 것인지 없는 것인지 아직 몰라 시각만 기억한다."""
        waiting = self._endings.get(scope, [])
        for storage in (False, True):                     # 서버를 먼저 끝내야 함께 지워진 디스크를 따로 적지 않는다
            lines = {key: line for key, line in _lines(self._store.load(scope[0]), scope, seen_at).items() if (key.kind != INSTANCE) == storage}
            found = _endings(lines, seen)
            still = [e for e in waiting if (e[0].kind != INSTANCE) == storage and _unexplained(e, lines, found, seen)]
            known = {(key, what) for key, what, at in still if not _restarted_after(at, lines[key])}
            still += [(key, what, seen_at) for key, what in found.items() if (key, what) not in known]
            self._store.save([changed(key, what, at, CPC_RECORD) for key, what, at in still if until is not None and at <= until],
                             collected_at=seen_at)       # 적은 것은 다음 회차에 설명된 것이 되어 빠진다
            waiting = [e for e in waiting if (e[0].kind != INSTANCE) != storage] + still
        self._endings[scope] = waiting


def _specifications(kept: Iterable[UsageEvent], seen: Observed) -> list[Record]:
    """이미 저장된 생성 기록에 지금 읽은 사양을 얹는다. 같은 출처로 적는다 — 자원 조회가 생성을 본 것은 아니다."""
    made: dict[ResourceKey, UsageEvent] = {}
    for event in kept:
        if event.event_type == CREATED and event.key in seen.servers:
            made[event.key] = max(made.get(event.key, event), event, key=lambda e: (e.occurred_at, -SOURCE_RANK[e.source]))
    out = []
    for key, event in made.items():
        server = seen.servers[key]
        volumes = None if server.volumes is None else [v for at, v in server.volumes if at <= event.occurred_at + SAME_EVENT_WINDOW]
        out.append(created_server(key, event.occurred_at, event.source, instance_type=server.instance_type,
                                  public_ip=server.public_ip, volumes=volumes))      # 뒤에 붙인 디스크는 함께 생긴 것이 아니다
    return out


def _lines(kept: Iterable[UsageEvent], scope: tuple[str, str], as_of: datetime) -> dict[ResourceKey, Timeline]:
    return timelines((e for e in kept if (e.key.account, e.key.location) == scope), as_of=as_of)


def _endings(lines: dict[ResourceKey, Timeline], seen: Observed) -> dict[ResourceKey, str]:
    """기록으로는 이어지고 있는데 실제로는 꺼졌거나 사라진 자원."""
    out: dict[ResourceKey, str] = {}
    for key, line in lines.items():
        if key in seen.storage:
            continue
        server: ServerSeen | None = seen.servers.get(key)
        if server is None or server.state == "terminated":
            if line.alive:
                out[key] = DELETED
        elif server.state == "stopped" and any(i.end is None for i in line.intervals):
            out[key] = STOPPED
    return out


def _unexplained(ending: _Ending, lines: dict[ResourceKey, Timeline], found: dict[ResourceKey, str], seen: Observed) -> bool:
    """앞 회차에서 본 끝이 아직 호출 기록으로 설명되지 않는가. 중지는 그 뒤에 다시 켜졌거나 지워졌어도 남는다."""
    key, what, at = ending
    if what == DELETED:
        return found.get(key) == DELETED
    server = seen.servers.get(key)
    return any(i.start < at and (server is None or server.state not in ("pending", "running") if i.end is None else
                                 at < i.end and STOP_MISSING in i.reasons) for i in lines[key].intervals)


def _restarted_after(at: datetime, line: Timeline) -> bool:
    return any(i.start > at for i in line.intervals)


def _left_behind(kept: tuple[UsageEvent, ...], scope: tuple[str, str], seen: Observed, seen_at: datetime) -> list[Record]:
    """서버와 함께 지워진 것으로 계산했는데 아직 있는 디스크. 서버를 지우기 직전에 설정을 껐거나 떼어 낸 것이다.

    서버의 생성 기록에 「함께 지워지지 않음」을 얹으면, 앞서 읽은 값과 달라 저장소가 「모름」으로 바꾼다. 지워지는 중에 잠깐
    보이는 디스크를 남은 것으로 보지 않게 `SAME_EVENT_WINDOW`를 둔다.
    """
    out = []
    for key, line in _lines(kept, scope, seen_at).items():
        for end in line.server_ends:
            left = {v.volume_id for v in end.volumes if v.deleted_with_server and seen_at - end.at > SAME_EVENT_WINDOW
                    and replace(key, kind=VOLUME, resource_id=v.volume_id) in seen.storage}
            if left:
                # 앞서 「모름」이 된 디스크도 함께 적는다. 이 값은 저장된 「모름」을 바꾸지 않는다
                volumes = [replace(v, deleted_with_server=False) if v.volume_id in left or v.deleted_with_server is None else v
                           for v in end.volumes]
                out += [created_server(key, e.occurred_at, e.source, instance_type=None, public_ip=None, volumes=volumes)
                        for e in kept if e.key == key and e.event_type == CREATED and e.occurred_at == end.made]
    return out
