"""격리 복원 포트의 AWS 구현(S5, D-149 ④, 설계 5-4). **아직 어디에도 연결하지 않았다.** 실제 AWS에서는 실행하지 않았다 ⬜.

백업으로 임시 볼륨을 만들고, 네트워크와 역할이 없는 임시 서버에 붙여 `restore_checker.py`를 돌린 뒤 콘솔 출력에서 결과를 읽는다.
- 만든 것만 지운다. 생성 요청은 부르기 전에 `CreationJournal`에 남기고, 삭제는 그 기록에 있는 ID만 한다.
- 생성 결과를 모르면 `created_temps`가 None을 돌려준다. 시간이 지났다는 이유로 「만들어지지 않았다」고 하지 않는다.
- 만든 직후에는 조회가 「없음」을 돌려줄 수 있다. 삭제가 받아들여진 기록(우리 기록 또는 CloudTrail)이 있는 자원만 「없음」을 종료로 읽는다. 오래 기다린 것은 근거가 아니다.
"""
from __future__ import annotations

import json
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError

from .boto3_cloud import translate_error
from .boto3_common import THROTTLE_CODES
from .port import CloudError, CloudTimeout, CloudUnavailable, NotFound, NotPermitted, NotSupported
from .restore_checker_io import new_nonce, read_console, user_data
from .restore_journal import CreationJournal

MAX_VOLUME_GIB = 20                                # D-149 ⑤
INSTANCE_TYPE = "t3.micro"
DEVICE = "/dev/sdf"
SETTLED_AFTER = timedelta(minutes=20)              # 이보다 오래된 요청만 「실패 기록만 있음」을 결론으로 쓴다 🟡
_REQUEST_TAG = "cleanup-request-id"
_READY_SECONDS, _GONE_SECONDS, _POLL_SECONDS = 180, 300, 5
_CREATE_CALL = {"volume": "CreateVolume", "instance": "RunInstances"}
_DELETE_CALL = {"volume": "DeleteVolume", "instance": "TerminateInstances"}


@dataclass(frozen=True)
class CheckerNetwork:
    """임시 서버를 둘 곳. 보안 그룹은 들어오는 규칙이 없고, 나가는 규칙은 없거나 자기 자신(127.0.0.1)으로만 가야 한다(부르기 전에 확인한다).
    CloudFormation은 나가는 규칙이 하나도 없는 그룹을 만들지 못한다 — 비우면 「모두 허용」이 남는다."""
    subnet_id: str
    security_group_id: str
    image_id: str


@contextmanager
def _aws_errors() -> Iterator[None]:
    """SDK 오류와 예상 밖 응답을 포트의 오류로 바꾼다. 원문에는 계정 번호가 있을 수 있어 코드만 남긴다."""
    try:
        yield
    except CloudError:
        raise
    except ClientError as exc:
        raise (translate_error(exc) or CloudUnavailable(exc.response.get("Error", {}).get("Code", "unknown"))) from exc
    except BotoCoreError as exc:
        raise (translate_error(exc) or CloudUnavailable(type(exc).__name__)) from exc
    except (KeyError, IndexError, TypeError, ValueError) as exc:
        raise CloudUnavailable(f"unexpected_response:{type(exc).__name__}") from exc


def _surely_refused(exc: Exception) -> bool:
    """요청 자체가 거절돼 아무것도 만들어지지 않았다. 5xx·한도 초과·응답 없음은 만들어졌을 수 있다."""
    if not isinstance(exc, ClientError):
        return False
    status = exc.response.get("ResponseMetadata", {}).get("HTTPStatusCode", 0)
    return 400 <= status < 500 and exc.response.get("Error", {}).get("Code") not in THROTTLE_CODES


def _tag_spec(resource_type: str, tags: dict[str, str]) -> dict[str, Any]:
    return {"ResourceType": resource_type, "Tags": [{"Key": k, "Value": v} for k, v in tags.items()]}


def _goes_nowhere(rule: dict[str, Any]) -> bool:
    """서버 밖으로 나가지 않는 규칙인가. 모르는 대상 종류가 있으면 아니다."""
    targets = {k: v for k, v in rule.items() if k not in ("IpProtocol", "FromPort", "ToPort") and v}
    return targets.keys() == {"IpRanges"} and all(r["CidrIp"] == "127.0.0.1/32" for r in rule["IpRanges"])


class AwsIsolatedRestore:
    """`content_check.IsolatedRestorePort`. `cloud`는 검사 역할의 세션으로 만든 `Boto3Cloud`다."""

    def __init__(self, cloud: Any, network: CheckerNetwork, journal: CreationJournal, *, now: Callable[[], datetime] | None = None,
                 sleep: Callable[[float], None] = time.sleep) -> None:
        self._ec2, self._trail = cloud.ec2, cloud._trail
        # 만들기는 자동 재시도 없이 한 번만 보낸다. 재시도는 원장에 예약하지 않은 유료 호출이 된다.
        self._once = cloud._session.client("ec2", config=Config(retries={"total_max_attempts": 1, "mode": "standard"}))
        self._network, self._journal = network, journal
        self._now, self._sleep = now or (lambda: datetime.now(timezone.utc)), sleep
        self._nonces: dict[str, str] = {}

    # ---- 만들기 ----
    def restore_volume(self, snapshot_id: str, tags: dict[str, str]) -> str:
        with _aws_errors():
            snap = self._ec2.describe_snapshots(SnapshotIds=[snapshot_id])["Snapshots"][0]
            if snap["State"] != "completed" or snap["Encrypted"] or snap["VolumeSize"] > MAX_VOLUME_GIB:
                raise NotSupported("완료된 암호화하지 않은 20GiB 이하 스냅샷만 검사한다")
            zone = self._ec2.describe_subnets(SubnetIds=[self._network.subnet_id])["Subnets"][0]["AvailabilityZone"]
        return self._create("volume", tags, lambda token, named: self._once.create_volume(
            SnapshotId=snapshot_id, AvailabilityZone=zone, VolumeType="gp3", ClientToken=token,
            TagSpecifications=[_tag_spec("volume", named)])["VolumeId"])

    def launch_checker(self, volume_id: str, tags: dict[str, str]) -> str:
        with _aws_errors():
            group = self._ec2.describe_security_groups(GroupIds=[self._network.security_group_id])["SecurityGroups"][0]
            if group["IpPermissions"] or not all(_goes_nowhere(rule) for rule in group["IpPermissionsEgress"]):
                raise NotSupported("임시 서버의 보안 그룹이 열려 있다")
        self._wait(lambda: self._state("volume", volume_id) == "available", _READY_SECONDS, "volume_not_ready")
        nonce = new_nonce()
        # 루트 디스크에는 요청 태그를 붙이지 않는다. 서버와 함께 지워지며, 붙이면 기록에 없는 임시 볼륨으로 보인다.
        checker = self._create("instance", tags, lambda token, named: self._once.run_instances(
            ImageId=self._network.image_id, InstanceType=INSTANCE_TYPE, MinCount=1, MaxCount=1, ClientToken=token,
            UserData=user_data(volume_id, nonce),
            MetadataOptions={"HttpTokens": "required", "HttpPutResponseHopLimit": 1},
            CreditSpecification={"CpuCredits": "standard"},
            NetworkInterfaces=[{"DeviceIndex": 0, "SubnetId": self._network.subnet_id, "Groups": [self._network.security_group_id],
                                "AssociatePublicIpAddress": False, "DeleteOnTermination": True}],
            TagSpecifications=[_tag_spec("instance", named),
                               _tag_spec("volume", {k: v for k, v in named.items() if k != _REQUEST_TAG})])["Instances"][0]["InstanceId"])
        self._nonces[checker] = nonce
        self._wait(lambda: self._state("instance", checker) == "running", _READY_SECONDS, "checker_not_running")
        with _aws_errors():
            self._ec2.attach_volume(VolumeId=volume_id, InstanceId=checker, Device=DEVICE)
        return checker

    def _create(self, kind: str, tags: dict[str, str], call: Callable[[str, dict[str, str]], str]) -> str:
        """요청을 남긴 뒤 한 번 부른다. 볼륨에는 토큰으로 찾는 조회가 없어 토큰을 태그로도 붙인다."""
        token = self._journal.request(tags[_REQUEST_TAG], kind, self._now())
        with _aws_errors():
            try:
                resource_id = call(token, {**tags, "creation-token": token})
            except ClientError as exc:
                if _surely_refused(exc):
                    self._journal.update(token, "refused")
                raise
        if type(resource_id) is not str or not resource_id:
            raise CloudTimeout("created_without_id")
        self._journal.update(token, "created", resource_id)
        return resource_id

    # ---- 읽기 ----
    def read_result(self, checker_id: str) -> str | None:
        nonce = self._nonces.get(checker_id)
        if nonce is None:
            raise CloudUnavailable("이 실행이 띄운 서버가 아니다")
        with _aws_errors():
            return read_console(self._ec2.get_console_output(InstanceId=checker_id, Latest=True).get("Output") or "", nonce)

    def list_temps(self, request_id: str) -> list[tuple[str, str]]:
        """태그로 찾은 것과, 기록에 있는데 종료를 확인하지 못한 것을 합친다 — 방금 만들어 태그 조회에 아직 안 보이는 자원을 빠뜨리지 않는다."""
        by_tag = [{"Name": f"tag:{_REQUEST_TAG}", "Values": [request_id]}]
        found = {("volume", i) for i in self._search("volume", by_tag)} | {("instance", i) for i in self._search("instance", by_tag)}
        known = {(r["kind"], r["resource_id"]) for r in self._journal.rows(request_id) if r["resource_id"]}
        return sorted(found | {t for t in known - found if not self.confirmed_absent(*t)})

    def created_temps(self, request_id: str) -> frozenset[tuple[str, str]] | None:
        out = set()
        for row in self._journal.rows(request_id):
            if row["state"] == "requested" and not self._resolve(row):
                return None
            if row["resource_id"]:
                out.add((row["kind"], row["resource_id"]))
        return frozenset(out)

    def nothing_created(self, request_id: str) -> bool:
        rows = self._journal.rows(request_id)
        return bool(rows) and all(r["state"] == "refused" for r in rows)

    def _resolve(self, row: dict[str, Any]) -> bool:
        """응답을 잃은 생성 요청의 결과를 찾아 `row`와 기록을 고친다. 아직 모르면 False."""
        kind, token = row["kind"], row["token"]
        key = "client-token" if kind == "instance" else "tag:creation-token"
        made = self._search(kind, [{"Name": key, "Values": [token]}], ended=True)
        asked = datetime.fromisoformat(row["at"])
        if not made:
            calls = [json.loads(e["CloudTrailEvent"]) for e in self._trail(
                _CREATE_CALL[kind], asked - timedelta(minutes=5), lambda body: (body.get("requestParameters") or {}).get("clientToken") == token)]
            with _aws_errors():
                made = [c["responseElements"]["volumeId"] if kind == "volume" else c["responseElements"]["instancesSet"]["items"][0]["instanceId"]
                        for c in calls if not c.get("errorCode")]
            if not made:
                if not calls or self._now() - asked < SETTLED_AFTER:
                    return False                                          # 기록이 늦게 보일 수 있다
                self._journal.update(token, "refused")
                return True
        if len(set(made)) != 1:
            return False
        self._journal.update(token, "created", made[0])
        row["resource_id"] = made[0]
        return True

    def confirmed_absent(self, kind: str, resource_id: str) -> bool:
        state = self._state(kind, resource_id)
        if state is not None:
            return state == ("terminated" if kind == "instance" else "deleted")
        row = self._row(kind, resource_id)
        return row is not None and (row["state"] == "deleted" or self._delete_recorded(row))

    def _delete_recorded(self, row: dict[str, Any]) -> bool:
        """삭제가 받아들여진 뒤 기록하기 전에 멈췄으면 호출 기록이 근거다. 시간이 지났다는 것은 근거가 아니다."""
        def this_one(body: dict[str, Any]) -> bool:
            if body.get("errorCode"):
                return False                                              # 실패 기록에는 요청 정보가 없을 수 있어 먼저 거른다
            asked = body.get("requestParameters") or {}
            ids = [i["instanceId"] for i in asked["instancesSet"]["items"]] if row["kind"] == "instance" else [asked.get("volumeId")]
            return row["resource_id"] in ids
        with _aws_errors():
            return bool(self._trail(_DELETE_CALL[row["kind"]], datetime.fromisoformat(row["at"]), this_one))

    # ---- 지우기 ----
    def delete_temp(self, kind: str, resource_id: str) -> None:
        """지우고 사라질 때까지 기다린다. 볼륨은 서버가 끝나 떨어진 뒤에만 지울 수 있다."""
        row = self._row(kind, resource_id)
        if row is None:
            raise NotPermitted("이 검사가 만든 자원이 아니다")
        if kind == "volume":
            self._wait(lambda: self._state(kind, resource_id) != "in-use", _GONE_SECONDS, "volume_in_use")
        with _aws_errors():
            if kind == "instance":
                self._ec2.terminate_instances(InstanceIds=[resource_id])
            else:
                self._ec2.delete_volume(VolumeId=resource_id)
        self._journal.update(row["token"], "deleted")
        self._wait(lambda: self.confirmed_absent(kind, resource_id), _GONE_SECONDS, "temp_not_gone")

    # ---- 조회 ----
    def _row(self, kind: str, resource_id: str) -> dict[str, Any] | None:
        return next((r for r in self._journal.rows() if (r["kind"], r["resource_id"]) == (kind, resource_id)), None)

    def _state(self, kind: str, resource_id: str) -> str | None:
        """지금 상태. 조회에 없으면 None(없어졌다는 뜻이 아니다)."""
        try:
            with _aws_errors():
                if kind == "volume":
                    return self._ec2.describe_volumes(VolumeIds=[resource_id])["Volumes"][0]["State"]
                return self._ec2.describe_instances(InstanceIds=[resource_id])["Reservations"][0]["Instances"][0]["State"]["Name"]
        except NotFound:
            return None

    def _search(self, kind: str, filters: list[dict[str, Any]], *, ended: bool = False) -> list[str]:
        """조건에 맞는 자원 ID. 끝난 서버는 `ended`일 때만 넣는다."""
        with _aws_errors():
            if kind == "volume":
                return [v["VolumeId"] for page in self._ec2.get_paginator("describe_volumes").paginate(Filters=filters) for v in page["Volumes"]]
            return [i["InstanceId"] for page in self._ec2.get_paginator("describe_instances").paginate(Filters=filters)
                    for r in page["Reservations"] for i in r["Instances"] if ended or i["State"]["Name"] != "terminated"]

    def _wait(self, done: Callable[[], bool], seconds: int, reason: str) -> None:
        for _ in range(seconds // _POLL_SECONDS):
            if done():
                return
            self._sleep(_POLL_SECONDS)
        if not done():
            raise CloudTimeout(reason)
