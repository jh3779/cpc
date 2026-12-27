"""기관 계정의 과금 사건을 모아 저장한다(D-141). 한 번 부르면 계정·위치 하나를 한 회차 읽는다. 서버에는 아직 연결하지 않았다.

- 연결된 계정만 읽는다. 아니면 클라우드를 부르지 않는다.
- 호출 기록은 겹쳐서 다시 읽는다. 늦게 보이는 기록이 있어 「빠짐없이 읽은 시각」은 조회 시각보다 `AUDIT_DELAY`만큼 앞이다. 이 시각은
  메모리에만 두므로 서비스를 다시 켜면 처음부터 읽고, 그동안의 비용은 「미확정」이다. 호출 기록이나 자원 조회가 하나라도 실패하면 나아가지 않는다.
- 생성 기록에 없는 사양은 지금 읽은 값으로 채운다. 이미 적힌 값과 다르면(사양을 바꿨다) 저장소가 모르는 값으로 바꿔 「계산 못 함」이 된다.
- 꺼졌거나 사라졌는데 호출 기록이 없으면(서버 안에서 끈 경우 등) 처음 본 시각에 끝난 것으로 `cpc_record`를 남긴다. 실제로는 그보다
  먼저 끝났고, D-141 ⑦에 따라 「미확정」이다. 지운 디스크·스냅샷이 다시 나타나면(휴지통에서 되살림) 같은 방식으로 생성을 남긴다. 늦게 온 호출 기록과 겹치지 않게, 그 시각까지 호출 기록을 다 읽은 뒤에 남긴다.
- 휴지통을 읽지 못해도 회차는 끝난다. 대신 지운 디스크·스냅샷이 휴지통에 남았는지 모르는 것으로 남는다. 휴지통의 보관 기간은 하루
  이상이라, 지운 지 하루가 안 됐는데 휴지통에 없으면 보관하지 않은 것이다.

부르는 쪽의 책임: 같은 계정·위치를 동시에 두 번 부르지 않는다. 주기는 임시로 `INTERVAL`이다(K-84).
"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Protocol

from .boto3_usage import AwsUsageReader, Observed, ServerSeen
from .org_aws import AwsSession, assume_org_role
from .org_registration import ConnectionStateError, ConnectionStore
from .port import AccessDenied, CloudError
from .usage_cost import (CPC_RECORD, CREATED, DELETED, INSTANCE, SAME_EVENT_WINDOW, SOURCE_RANK, STOPPED, ResourceKey, Timeline,
                         UsageEvent, rebuild)
from .usage_event_store import Record, StoredUsage, UsageEventStore, changed, created_server, created_storage, deleted_storage

INTERVAL = timedelta(minutes=10)
AUDIT_DELAY = timedelta(minutes=15)
ALLOWED_LAG = AUDIT_DELAY + 1.5 * INTERVAL                # 회차가 한 번도 빠지지 않으면 「빠짐없이 읽은 시각」은 이보다 늦지 않다
_OVERLAP = timedelta(hours=1)
_HISTORY = timedelta(days=90)                             # CloudTrail 이벤트 기록의 보관 기간
_BIN_AT_LEAST = timedelta(days=1)                         # 휴지통의 가장 짧은 보관 기간
_Unrecorded = dict[ResourceKey, tuple[str, datetime]]     # 기록 없이 바뀐 자원 → (사건, 처음 본 시각)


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
        self._unrecorded: dict[tuple[str, str], _Unrecorded] = {}

    def collected_until(self, cloud_account_id: str, region: str) -> datetime | None:
        return self._until.get((cloud_account_id, region))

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
            self._record_unrecorded(scope, seen, self._now(), until)
        self._until[scope] = until
        bin_problem = self._read_recycle_bin(scope, reader, seen, until)
        return Round(until, _why(problems), _why(bin_problem))

    def _read_recycle_bin(self, scope: tuple[str, str], reader: UsageReader, seen: Observed | None, until: datetime | None) -> list[CloudError]:
        try:
            binned = reader.recycle_bin()
        except CloudError as error:
            return [error]
        read_at = self._now()
        self._store.save(binned, collected_at=read_at)
        if seen is not None and until is not None:
            self._store.save(_not_kept(self._store.load(scope[0]), scope, seen, read_at, until), collected_at=read_at)
        return []

    def _record_unrecorded(self, scope: tuple[str, str], seen: Observed, seen_at: datetime, until: datetime | None) -> None:
        """`until`까지의 호출 기록에 없어야 적는다. 그 뒤에 처음 본 것은 기록이 늦는 것인지 없는 것인지 아직 몰라 시각만 기억한다."""
        waiting = self._unrecorded.get(scope, {})
        for storage in (False, True):                     # 서버를 먼저 끝내야 함께 지워진 디스크를 따로 적지 않는다
            found = _unrecorded(self._store.load(scope[0]), scope, seen, seen_at, storage=storage)
            still = {key: waiting[key] if waiting.get(key, ("",))[0] == what else (what, seen_at) for key, what in found.items()}
            due = {key: ending for key, ending in still.items() if until is not None and ending[1] <= until}
            self._store.save([changed(key, what, at, CPC_RECORD) if what != CREATED else
                              created_storage(key, at, CPC_RECORD, size_gb=seen.storage[key]) for key, (what, at) in due.items()],
                             collected_at=seen_at)
            waiting = {k: v for k, v in waiting.items() if (k.kind != INSTANCE) != storage} | {k: v for k, v in still.items() if k not in due}
        self._unrecorded[scope] = waiting


def _why(problems: list[CloudError]) -> str | None:
    return None if not problems else "denied" if any(isinstance(p, AccessDenied) for p in problems) else "unavailable"


def _specifications(kept: StoredUsage, seen: Observed) -> list[Record]:
    """이미 저장된 생성 기록에 지금 읽은 사양을 얹는다. 같은 출처로 적는다 — 자원 조회가 생성을 본 것은 아니다."""
    made: dict[ResourceKey, UsageEvent] = {}
    for event in kept.events:
        if event.event_type == CREATED and event.key in seen.servers:
            made[event.key] = max(made.get(event.key, event), event, key=lambda e: (e.occurred_at, -SOURCE_RANK[e.source]))
    out = []
    for key, event in made.items():
        server = seen.servers[key]
        volumes = None if server.volumes is None else [v for at, v in server.volumes if at <= event.occurred_at + SAME_EVENT_WINDOW]
        out.append(created_server(key, event.occurred_at, event.source, instance_type=server.instance_type,
                                  public_ip=server.public_ip, volumes=volumes))      # 뒤에 붙인 디스크는 함께 생긴 것이 아니다
    return out


def _timelines(kept: StoredUsage, scope: tuple[str, str], as_of: datetime) -> dict[ResourceKey, tuple[Timeline, list[UsageEvent]]]:
    """그 계정·위치의 자원마다 구간과, 그 자원을 끝낼 수 있는 기록(디스크면 함께 지워지는 서버의 삭제도)."""
    grouped: dict[ResourceKey, list[UsageEvent]] = {}
    for event in kept.events:
        if (event.key.account, event.key.location) == scope:
            grouped.setdefault(event.key, []).append(event)
    out = {}
    for key, events in grouped.items():
        parent = [e for e in grouped.get(kept.deleted_with[key], []) if e.event_type == DELETED] if key in kept.deleted_with else []
        out[key] = (rebuild(key.kind, events, as_of=as_of, server_deletions=[(e.occurred_at, e.source) for e in parent]), events + parent)
    return out


def _unrecorded(kept: StoredUsage, scope: tuple[str, str], seen: Observed, seen_at: datetime, *, storage: bool) -> dict[ResourceKey, str]:
    """기록과 지금 상태가 어긋난 자원. 이어지는 줄 알았는데 꺼졌거나 사라졌고, 지운 줄 알았는데 있다."""
    out: dict[ResourceKey, str] = {}
    for key, (line, _) in _timelines(kept, scope, seen_at).items():
        if (key.kind != INSTANCE) != storage:
            continue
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


def _not_kept(kept: StoredUsage, scope: tuple[str, str], seen: Observed, read_at: datetime, until: datetime) -> list[Record]:
    """휴지통에 들어가지 않은 것이 확실한 삭제. 처음 본 시각만 아는 삭제(`cpc_record`)는 언제 지웠는지 몰라 빼고 모르는 채로 둔다."""
    out = []
    for key, (line, events) in _timelines(kept, scope, read_at).items():
        if line.alive or not line.bin_unknown or key in seen.storage:
            continue
        at = line.intervals[-1].end
        source = next((e.source for e in events if e.event_type == DELETED and e.occurred_at == at and e.source != CPC_RECORD), None)
        if at is not None and source is not None and at <= until and read_at - at < _BIN_AT_LEAST:
            out.append(deleted_storage(key, at, source, kept_until=at))
    return out
