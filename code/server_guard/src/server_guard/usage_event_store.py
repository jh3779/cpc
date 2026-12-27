"""과금 원본 사건을 공용 DB `usage_events`에 저장하고 `usage_cost`가 받는 모양으로 읽는다(D-141). 클라우드를 부르지 않는다.

- 사건은 `created_server`·`created_storage`·`changed`로만 만든다. 생성 사건의 사양은 모두 적어야 하고, 읽지 못한 값은 `None`으로 적는다.
  그래야 「모름」과 「빠뜨림」이 갈린다. `None`은 계산에서 「계산 못 함」이 된다.
- 표는 계정·위치·종류·ID·사건·시각이 같으면 한 행만 받는다. 같은 사건을 다시 받으면 비어 있던 사양을 채우고, 값이 서로 다르면
  `disputed`에 이름을 남긴다. 한 번 달랐던 값은 뒤에 무엇이 와도 모르는 값이다.
- 출처가 달라도 한 행이므로 나머지 출처를 `other_sources`에 남긴다. 잃으면 `usage_cost`가 뒤에 온 기록을 같은 사건으로 합쳐
  빠진 중지 기록을 알아채지 못한다.
- 점검을 통과했고 끊기지 않은 연결의 계정만 저장한다. 이미 저장한 기록은 연결을 끊은 뒤에도 읽는다.

`details`는 JSON 글자다: `v`(형식 번호), 서버 생성은 `instance_type`·`public_ip`·`volumes`, 디스크·스냅샷 생성은 `size_gb`,
디스크·스냅샷 삭제는 휴지통에서 영구 삭제되는 시각을 알 때만 `kept_until`, 필요할 때만 `disputed`·`other_sources`. 부르는 쪽의 책임: 요청한 사람이 그 계정의 기록을 볼 수 있는지는 여기서 확인하지 않는다.
"""

from __future__ import annotations

import json
from collections.abc import Iterable
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from typing import Any
from uuid import uuid4

from .db import Database, Transaction
from .discord_delivery_shared import timestamp
from .org_connection_store import PASSED
from .usage_cost import CREATED, DELETED, INSTANCE, SOURCE_RANK, VOLUME, ResourceKey, UsageEvent, combine

_VERSION = 1
_TIME = "%Y-%m-%dT%H:%M:%S.%fZ"                          # D-141 ①: 소수 여섯 자리까지 늘 적는다
_SERVER_SPEC, _STORAGE_SPEC = ("instance_type", "public_ip"), ("size_gb",)
_VOLUMES, _KEPT = "volumes", "kept_until"
_ROW = ("cloud_account_id = ? AND location = ? AND resource_kind = ? AND resource_id = ? AND event_type = ? AND occurred_at = ?")


class AccountNotConnected(Exception):
    """등록된 연결이 없거나, 점검을 통과하지 않았거나, 끊긴 계정이다. 기록을 저장하지 않는다."""


class UnreadableRecord(Exception):
    """저장된 기록이 약속한 모양이 아니다. 그 기록만 빼고 계산하지 않는다."""


@dataclass(frozen=True, order=True)
class AttachedVolume:
    volume_id: str
    deleted_with_server: bool


@dataclass(frozen=True)
class Record:
    """저장할 사건 하나. 아래 세 함수로 만든다."""
    event: UsageEvent
    volumes: tuple[AttachedVolume, ...] | None = None    # 서버 생성: 함께 생긴 디스크. 빈 값은 「디스크 없음」, None은 「모름」
    other_sources: frozenset[str] = frozenset()


@dataclass(frozen=True)
class StoredUsage:
    events: tuple[UsageEvent, ...]
    deleted_with: dict[ResourceKey, ResourceKey]         # 디스크 → 지울 때 그 디스크도 함께 지워지는 서버(`Resource.deleted_with`)
    created_with: dict[ResourceKey, ResourceKey]         # 디스크 → 함께 생긴 서버
    disks_unknown: frozenset[ResourceKey]                # 함께 생긴 디스크를 모르는 서버


def created_server(key: ResourceKey, at: datetime, source: str, *, instance_type: str | None, public_ip: bool | None,
                   volumes: Iterable[AttachedVolume] | None) -> Record:
    """`public_ip`는 서버가 켜져 있을 때 읽은 값만 준다. 꺼진 서버의 「주소 없음」은 모르는 값(None)이다."""
    if key.kind != INSTANCE:
        raise ValueError("서버가 아닙니다")
    event = UsageEvent(_checked(key), CREATED, at, source, instance_type=instance_type, public_ip=public_ip)
    return _valid(Record(event, None if volumes is None else tuple(sorted(volumes))))


def created_storage(key: ResourceKey, at: datetime, source: str, *, size_gb: int | None) -> Record:
    if key.kind == INSTANCE:
        raise ValueError("디스크나 스냅샷이 아닙니다")
    return _valid(Record(UsageEvent(_checked(key), CREATED, at, source, size_gb=size_gb)))


def changed(key: ResourceKey, event_type: str, at: datetime, source: str) -> Record:
    """시작·중지·삭제. 사양은 생성 사건에만 적는다(D-141 ⑦)."""
    if event_type == CREATED:
        raise ValueError("생성은 사양과 함께 적습니다")
    return Record(UsageEvent(_checked(key), event_type, at, source))


def deleted_storage(key: ResourceKey, at: datetime, source: str, *, kept_until: datetime) -> Record:
    """휴지통에 남았는지 아는 삭제. 보관하지 않았으면 `kept_until`에 지운 시각을 적는다. 모르는 삭제는 `changed`로 만든다."""
    return _valid(Record(UsageEvent(_checked(key), DELETED, at, source, kept_until=kept_until)))


class UsageEventStore:
    def __init__(self, database: Database) -> None:
        self._database = database

    def save(self, records: Iterable[Record], *, collected_at: datetime) -> int:
        """모두 저장하거나 하나도 저장하지 않는다. 새로 넣거나 내용이 달라진 행 수를 돌려준다."""
        if collected_at.utcoffset() is None:
            raise ValueError("collected_at: 시간대가 있는 시각이어야 합니다")
        batch = [_valid(r) for r in records]
        with self._database.transaction() as tx:
            for account in sorted({r.event.key.account for r in batch}):
                _require_connected(tx, account)
            return sum(_put(tx, r, timestamp(collected_at)) for r in batch)

    def require_connected(self, cloud_account_id: str) -> None:
        """기록을 저장할 수 있는 계정이 아니면 `AccountNotConnected`. 클라우드를 부르기 전에 본다."""
        with self._database.transaction() as tx:
            _require_connected(tx, cloud_account_id)

    def load(self, cloud_account_id: str) -> StoredUsage:
        with self._database.transaction() as tx:
            rows = tx.all("SELECT * FROM usage_events WHERE cloud_account_id = ? ORDER BY occurred_at, usage_event_id", (cloud_account_id,))
        events: list[UsageEvent] = []
        deleted_with: dict[ResourceKey, ResourceKey] = {}
        created_with: dict[ResourceKey, ResourceKey] = {}
        disks_unknown: set[ResourceKey] = set()
        for record in map(_decode, rows):
            event = replace(record.event, disputed=record.event.disputed - {_VOLUMES})
            events += (replace(event, source=s) for s in sorted({event.source, *record.other_sources}, key=SOURCE_RANK.__getitem__))
            if event.event_type == CREATED and event.key.kind == INSTANCE and record.volumes is None:
                disks_unknown.add(event.key)
            for volume in record.volumes or ():
                disk = replace(event.key, kind=VOLUME, resource_id=volume.volume_id)
                created_with[disk] = event.key           # 이름을 다시 쓴 디스크면 나중에 만든 서버의 것이다
                if volume.deleted_with_server:
                    deleted_with[disk] = event.key
        return StoredUsage(tuple(events), deleted_with, created_with, frozenset(disks_unknown))


def _require_connected(tx: Transaction, account: str) -> None:
    # 이 행을 잠가 같은 계정의 저장을 한 줄로 세운다. 그래서 아래에서 읽고 나서 써도 그사이에 같은 사건이 끼어들지 않는다
    row = tx.one("SELECT account_ref, check_result, checked_at, disconnected_at FROM cloud_accounts WHERE cloud_account_id = ?"
                 + tx.for_update, (account,))
    if row is None or row["account_ref"] is None or row["check_result"] != PASSED or row["checked_at"] is None \
            or row["disconnected_at"] is not None:
        raise AccountNotConnected("연결된 계정이 아닙니다")


def _put(tx: Transaction, record: Record, collected_at: str) -> bool:
    key = record.event.key
    where = (key.account, key.location, key.kind, key.resource_id, record.event.event_type,
             record.event.occurred_at.strftime(_TIME))
    row = tx.one(f"SELECT * FROM usage_events WHERE {_ROW}", where)
    if row is None:
        tx.insert("usage_events", usage_event_id=uuid4().hex, cloud_account_id=where[0], location=where[1], resource_kind=where[2],
                  resource_id=where[3], event_type=where[4], occurred_at=where[5], collected_at=collected_at,
                  event_source=record.event.source, details=_encode(record))
        return True
    before = _decode(row)
    after = _merged(before, record)
    if after == before:
        return False
    tx.execute("UPDATE usage_events SET event_source = ?, details = ?, collected_at = ? WHERE usage_event_id = ?",
               (after.event.source, _encode(after), collected_at, row["usage_event_id"]))
    return True


def _merged(a: Record, b: Record) -> Record:
    """같은 사건의 두 기록. 사양은 `usage_cost`가 기록을 합칠 때와 같은 규칙을 쓴다."""
    event = combine(a.event, b.event)
    volumes, disputed = (b.volumes if a.volumes is None else a.volumes), event.disputed
    if None not in (a.volumes, b.volumes) and a.volumes != b.volumes:
        disputed |= {_VOLUMES}
    sources = {a.event.source, b.event.source} | a.other_sources | b.other_sources
    first = min(sources, key=SOURCE_RANK.__getitem__)
    return Record(replace(event, source=first, disputed=disputed, first_seen=None),
                  None if _VOLUMES in disputed else volumes, frozenset(sources - {first}))


def _spec_names(event: UsageEvent) -> tuple[str, ...]:
    if event.event_type != CREATED:
        return ()
    return _SERVER_SPEC if event.key.kind == INSTANCE else _STORAGE_SPEC


def _encode(record: Record) -> str | None:
    event = record.event
    body: dict[str, Any] = {name: getattr(event, name) for name in _spec_names(event)}
    if event.event_type == CREATED and event.key.kind == INSTANCE:
        body[_VOLUMES] = None if record.volumes is None else [
            {"id": v.volume_id, "deleted_with_server": v.deleted_with_server} for v in record.volumes]
    if event.kept_until is not None:
        body[_KEPT] = event.kept_until.strftime(_TIME)
    if event.disputed:
        body["disputed"] = sorted(event.disputed)
    if record.other_sources:
        body["other_sources"] = sorted(record.other_sources)
    return json.dumps({"v": _VERSION, **body}, ensure_ascii=False) if body else None


def _decode(row: dict[str, Any]) -> Record:
    try:
        key = ResourceKey(row["cloud_account_id"], row["location"], row["resource_kind"], row["resource_id"])
        at = datetime.strptime(row["occurred_at"], _TIME).replace(tzinfo=timezone.utc)
        event = UsageEvent(key, row["event_type"], at, row["event_source"])
        body = {"v": _VERSION} if row["details"] is None else json.loads(row["details"])
        if body.pop("v") != _VERSION:
            raise ValueError("v")
        disputed, others = (frozenset(body.pop(name, ())) for name in ("disputed", "other_sources"))
        spec = {name: body.pop(name) for name in _spec_names(event)}     # 없으면 KeyError — 「모름」으로 읽지 않는다
        if event.event_type == DELETED and key.kind != INSTANCE and _KEPT in body:
            spec[_KEPT] = datetime.strptime(body.pop(_KEPT), _TIME).replace(tzinfo=timezone.utc)
        volumes = None
        if event.event_type == CREATED and key.kind == INSTANCE:
            items = body.pop(_VOLUMES)
            volumes = None if items is None else tuple(AttachedVolume(i["id"], i["deleted_with_server"]) for i in items)
        if body:
            raise ValueError("모르는 이름")
        return _valid(Record(replace(event, disputed=disputed, **spec), volumes, others))
    except (KeyError, TypeError, ValueError, AttributeError) as error:   # 계정·자원 ID를 오류에 싣지 않는다
        raise UnreadableRecord(f"과금 기록을 읽지 못했습니다({type(error).__name__})") from None


def _checked(key: ResourceKey) -> ResourceKey:
    if not all(isinstance(part, str) and part and part == part.strip() for part in (key.account, key.location, key.resource_id)):
        raise ValueError("계정·위치·자원 ID는 앞뒤 공백이 없는 글자여야 합니다")
    return key


def _valid(record: Record) -> Record:
    event, names = record.event, _spec_names(record.event)
    _checked(event.key)
    size, kind, public = event.size_gb, event.instance_type, event.public_ip
    allowed = {*names, *((_VOLUMES,) if "instance_type" in names else ())}
    given = {n for n in (*_SERVER_SPEC, *_STORAGE_SPEC) if getattr(event, n) is not None} | ({_VOLUMES} if record.volumes is not None else set())
    if (given | event.disputed) - allowed:
        raise ValueError("이 사건에 적을 수 없는 사양입니다")
    if given & event.disputed:
        raise ValueError("출처끼리 달랐던 사양에는 값을 적지 않습니다")
    if event.kept_until is not None and event.kept_until < event.occurred_at:
        raise ValueError("kept_until: 지운 시각보다 앞설 수 없습니다")
    if size is not None and (type(size) is not int or size < 1):
        raise ValueError("size_gb: 1 이상의 정수여야 합니다")
    if kind is not None and (not isinstance(kind, str) or not kind or kind != kind.strip()):
        raise ValueError("instance_type")
    if public is not None and type(public) is not bool:
        raise ValueError("public_ip")
    for volume in record.volumes or ():
        if type(volume.deleted_with_server) is not bool:
            raise ValueError("deleted_with_server")
        _checked(replace(event.key, kind=VOLUME, resource_id=volume.volume_id))
    if len({v.volume_id for v in record.volumes or ()}) != len(record.volumes or ()):
        raise ValueError("같은 디스크가 두 번 있습니다")
    if not record.other_sources <= SOURCE_RANK.keys() - {event.source}:
        raise ValueError("other_sources")
    return record
