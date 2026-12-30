"""boto3로 과금 사건을 읽는다(D-141). AWS의 응답을 `usage_event_store`의 기록으로 바꾸기만 하고 저장하지 않는다.

- `audit`: CloudTrail에서 서버·디스크·스냅샷의 생성·시작·중지·삭제 호출을 읽는다. 실패한 호출과 상태를 바꾸지 않은 호출은 뺀다.
- `observe`: 지금 있는 자원을 읽는다. 서버의 `LaunchTime`은 마지막으로 켜진 시각이라 **시작**으로만 적는다. 서버의 생성 시각은 여기서 알 수 없다.
- `recycle_bin`: 휴지통에 있는 디스크와 스냅샷을 읽는다. 지운 뒤에도 영구 삭제될 때까지 보통 요금이 나온다. 권한이 따로 필요하다.

끝까지 읽지 못했거나 응답 모양이 다르면 일부만 돌려주지 않고 예외를 낸다. 다른 계정·리전의 응답도 받지 않는다.
CloudTrail 조회 한도(계정·리전마다 초당 2회)는 삭제 전 안전 확인과 함께 쓴다. 그래서 초당 1회보다 느리게 부르고 한도에 걸리면 다시 시도하지 않는다.
"""
from __future__ import annotations

import json
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError

from .aws_session import AwsSession
from .boto3_common import _DENIED
from .port import AccessDenied, CloudUnavailable
from .usage_cost import CLOUD_AUDIT, DELETED, INSTANCE, RESOURCE_READ, SNAPSHOT, STARTED, STOPPED, VOLUME, AttachedVolume, ResourceKey, UsageEvent
from .usage_event_store import Record, changed, created_server, created_snapshot, created_volume, deleted_storage

LOOKUP_GAP_SECONDS = 1.1
_EC2 = "ec2.amazonaws.com"                               # 같은 이름의 호출이 다른 서비스에도 있다(FSx의 `CreateVolume` 등)
_GONE = frozenset({"shutting-down", "terminated"})
_STATES = _GONE | {"pending", "running", "stopping", "stopped"}
# 호출 이름 → (남길 사건, 호출이 실제로 상태를 바꾼 이전 상태)
_SWITCHES = {"StartInstances": (STARTED, frozenset({"stopped"})), "StopInstances": (STOPPED, frozenset({"pending", "running"})),
             "TerminateInstances": (DELETED, _STATES - _GONE)}
# 호출 이름 → (자원 종류, ID 칸, 크기 칸)
_CREATES = {"CreateVolume": (VOLUME, "volumeId", "size"), "CreateSnapshot": (SNAPSHOT, "snapshotId", "volumeSize")}
_DELETES = {"DeleteVolume": (VOLUME, "volumeId"), "DeleteSnapshot": (SNAPSHOT, "snapshotId")}
AUDIT_CALLS = ("RunInstances", *_SWITCHES, *_CREATES, *_DELETES)


@dataclass(frozen=True)
class ServerSeen:
    """지금 읽은 서버. 읽을 수 없는 상태였던 값은 None이다."""
    state: str
    instance_type: str
    public_ip: bool | None                               # 켜져 있을 때만 안다. 꺼진 서버의 「주소 없음」은 모르는 값이다
    volumes: tuple[tuple[datetime, AttachedVolume], ...] | None      # (붙은 시각, 디스크)


@dataclass(frozen=True)
class Observed:
    records: tuple[Record, ...]
    servers: dict[ResourceKey, ServerSeen]
    storage: dict[ResourceKey, UsageEvent]               # 지금 있는 디스크와 스냅샷 → 지금 읽은 사양을 실은 생성 기록


@contextmanager
def _reading(what: str) -> Iterator[None]:
    try:
        yield
    except ClientError as error:
        code = error.response.get("Error", {}).get("Code", "")
        raise (AccessDenied if code in _DENIED else CloudUnavailable)(f"{what}:{code}") from None
    except BotoCoreError as error:
        raise CloudUnavailable(f"{what}:{type(error).__name__}") from None
    except (ValueError, KeyError, TypeError, AttributeError) as error:     # 원문에는 계정 번호가 있을 수 있어 종류만 남긴다
        raise CloudUnavailable(f"{what}_unparseable:{type(error).__name__}") from None


class AwsUsageReader:
    def __init__(self, ec2: Any, trail: Any, *, cloud_account_id: str, account_number: str, region: str,
                 sleep: Callable[[float], None] = time.sleep) -> None:
        self._ec2, self._trail, self._sleep = ec2, trail, sleep
        self._account, self._number, self.region = cloud_account_id, account_number, region
        self._looked_up = False

    @classmethod
    def from_session(cls, session: AwsSession, *, cloud_account_id: str, account_number: str) -> AwsUsageReader:
        once = Config(retries={"total_max_attempts": 1})
        return cls(session.session.client("ec2", region_name=session.region),
                   session.session.client("cloudtrail", region_name=session.region, config=once),
                   cloud_account_id=cloud_account_id, account_number=account_number, region=session.region)

    def _key(self, kind: str, resource_id: str) -> ResourceKey:
        return ResourceKey(self._account, self.region, kind, resource_id)

    # ---- 호출 기록 ----
    def audit(self, since: datetime, until: datetime) -> list[Record]:
        with _reading("cloudtrail"):
            return [record for name in AUDIT_CALLS for at, body in self._lookup(name, since, until)
                    for record in self._records(name, at, body)]

    def _lookup(self, name: str, since: datetime, until: datetime) -> Iterator[tuple[datetime, dict[str, Any]]]:
        """성공한 EC2 호출만 준다."""
        query: dict[str, Any] = {"LookupAttributes": [{"AttributeKey": "EventName", "AttributeValue": name}],
                                 "StartTime": since, "EndTime": until}
        while True:
            if self._looked_up:
                self._sleep(LOOKUP_GAP_SECONDS)
            self._looked_up = True
            page = self._trail.lookup_events(**query)
            for item in page["Events"]:
                body = json.loads(item["CloudTrailEvent"])
                if body["eventSource"] != _EC2:
                    continue
                if (body["eventName"], body["awsRegion"], body["recipientAccountId"]) != (name, self.region, self._number):
                    raise ValueError("다른 계정·리전의 기록")
                if "errorCode" in body:                  # 실패했거나 권한만 시험한 호출(DryRun)
                    if not isinstance(body["errorCode"], str) or not body["errorCode"]:
                        raise ValueError("errorCode")
                    continue
                yield item["EventTime"], body
            if not page.get("NextToken"):
                return
            query["NextToken"] = page["NextToken"]

    def _records(self, name: str, at: datetime, body: dict[str, Any]) -> list[Record]:
        if name == "RunInstances":                       # 공인 IPv4와 디스크는 이 응답에 없다
            out = []
            for item in _items(body):
                key = self._key(INSTANCE, item["instanceId"])
                out += [created_server(key, at, CLOUD_AUDIT, instance_type=item["instanceType"], public_ip=None, volumes=None),
                        changed(key, STARTED, at, CLOUD_AUDIT)]
            return out
        if name in _SWITCHES:
            event_type, before = _SWITCHES[name]
            return [changed(self._key(INSTANCE, item["instanceId"]), event_type, at, CLOUD_AUDIT)
                    for item in _items(body) if _state(item["previousState"]["name"]) in before]
        if name in _CREATES:
            kind, field, size = _CREATES[name]
            made = body["responseElements"]
            key, size_gb = self._key(kind, made[field]), _size(made.get(size))
            return [created_snapshot(key, at, CLOUD_AUDIT, size_gb=size_gb) if kind == SNAPSHOT else
                    created_volume(key, at, CLOUD_AUDIT, size_gb=size_gb, volume_type=made.get("volumeType") or None)]
        kind, field = _DELETES[name]
        return [changed(self._key(kind, body["requestParameters"][field]), DELETED, at, CLOUD_AUDIT)]

    # ---- 지금 있는 자원 ----
    def observe(self) -> Observed:
        records: list[Record] = []
        servers: dict[ResourceKey, ServerSeen] = {}
        storage: dict[ResourceKey, UsageEvent] = {}
        with _reading("ec2"):
            for page in self._ec2.get_paginator("describe_instances").paginate():
                for reservation in page["Reservations"]:
                    if reservation["OwnerId"] != self._number:
                        raise ValueError("다른 계정의 서버")
                    for item in reservation["Instances"]:
                        key = self._key(INSTANCE, item["InstanceId"])
                        servers[key] = _server(item)
                        records.append(changed(key, STARTED, item["LaunchTime"], RESOURCE_READ))
            for page in self._ec2.get_paginator("describe_volumes").paginate():
                for item in page["Volumes"]:
                    if item["State"] not in ("deleting", "deleted"):
                        key = self._key(VOLUME, item["VolumeId"])
                        records.append(_volume(key, item))
                        storage[key] = records[-1].event
            for page in self._ec2.get_paginator("describe_snapshots").paginate(OwnerIds=["self"]):
                for item in page["Snapshots"]:
                    key = self._key(SNAPSHOT, item["SnapshotId"])
                    records.append(created_snapshot(key, item["StartTime"], RESOURCE_READ, size_gb=item["VolumeSize"]))
                    storage[key] = records[-1].event
        return Observed(tuple(records), servers, storage)

    def recycle_bin(self) -> list[Record]:
        with _reading("recycle_bin"):
            out = []
            for item in self._listed(self._ec2.list_volumes_in_recycle_bin, "Volumes"):
                key = self._key(VOLUME, item["VolumeId"])
                out += [_volume(key, item), _binned(key, item)]
            return out + [_binned(self._key(SNAPSHOT, item["SnapshotId"]), item)
                          for item in self._listed(self._ec2.list_snapshots_in_recycle_bin, "Snapshots")]

    @staticmethod
    def _listed(call: Callable[..., dict[str, Any]], name: str) -> Iterator[dict[str, Any]]:
        page = call()
        yield from page[name]
        while page.get("NextToken"):
            page = call(NextToken=page["NextToken"])
            yield from page[name]


def _volume(key: ResourceKey, item: dict[str, Any]) -> Record:
    return created_volume(key, item["CreateTime"], RESOURCE_READ, size_gb=item["Size"], volume_type=item["VolumeType"])


def _binned(key: ResourceKey, item: dict[str, Any]) -> Record:
    return deleted_storage(key, item["RecycleBinEnterTime"], RESOURCE_READ, kept_until=item["RecycleBinExitTime"])


def _items(body: dict[str, Any]) -> list[dict[str, Any]]:
    items = body["responseElements"]["instancesSet"]["items"]
    if not isinstance(items, list) or not items:
        raise ValueError("items")
    return items


def _state(name: object) -> str:
    if name not in _STATES:
        raise ValueError("state")
    return str(name)


def _size(value: object) -> int | None:
    """호출 기록의 크기는 숫자나 글자로 온다. 알아볼 수 없으면 모르는 값이고 `observe`가 채운다."""
    if isinstance(value, str) and value.isascii() and value.isdigit():
        value = int(value)
    return value if type(value) is int and value > 0 else None


def _server(item: dict[str, Any]) -> ServerSeen:
    state, volumes = _state(item["State"]["Name"]), None
    if state in ("running", "stopped"):                  # 켜지는 중에는 디스크가 아직 안 붙었을 수 있다
        disks = [mapping["Ebs"] for mapping in item["BlockDeviceMappings"] if "Ebs" in mapping]
        volumes = tuple((d["AttachTime"], AttachedVolume(d["VolumeId"], d["DeleteOnTermination"])) for d in disks)
    return ServerSeen(state, item["InstanceType"], bool(item.get("PublicIpAddress")) if state == "running" else None, volumes)
