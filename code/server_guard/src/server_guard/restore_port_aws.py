"""격리 복원 포트의 AWS 구현(S5, D-149 ④, 설계 5-4). **아직 어디에도 연결하지 않았다.** 실제 AWS에서는 실행하지 않았다 ⬜.

백업으로 임시 볼륨을 만들고, 네트워크와 역할이 없는 임시 서버에 붙여 `restore_checker.py`를 돌린 뒤 콘솔 출력에서 결과를 읽는다.
만든 자원의 기록과 정리는 `aws_temps.py`가 한다.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .aws_temps import REQUEST_TAG, AwsTemps, aws_errors, tag_spec
from .port import CloudUnavailable, NotSupported
from .restore_checker_io import new_nonce, read_console, user_data
from .restore_journal import CreationJournal

MAX_VOLUME_GIB = 20                                # D-149 ⑤
INSTANCE_TYPE = "t3.micro"
DEVICE = "/dev/sdf"
_READY_SECONDS = 180


@dataclass(frozen=True)
class CheckerNetwork:
    """임시 서버를 둘 곳. 보안 그룹은 들어오는 규칙이 없고, 나가는 규칙은 없거나 자기 자신(127.0.0.1)으로만 가야 한다(부르기 전에 확인한다).
    CloudFormation은 나가는 규칙이 하나도 없는 그룹을 만들지 못한다 — 비우면 「모두 허용」이 남는다."""
    subnet_id: str
    security_group_id: str
    image_id: str


def _goes_nowhere(rule: dict[str, Any]) -> bool:
    """서버 밖으로 나가지 않는 규칙인가. 모르는 대상 종류가 있으면 아니다."""
    targets = {k: v for k, v in rule.items() if k not in ("IpProtocol", "FromPort", "ToPort") and v}
    return targets.keys() == {"IpRanges"} and all(r["CidrIp"] == "127.0.0.1/32" for r in rule["IpRanges"])


def closed_group(group: dict[str, Any]) -> bool:
    """들어오는 규칙이 없고 서버 밖으로 나가는 규칙도 없는 보안 그룹인가."""
    return not group["IpPermissions"] and all(_goes_nowhere(rule) for rule in group["IpPermissionsEgress"])


class AwsIsolatedRestore(AwsTemps):
    """`content_check.IsolatedRestorePort`."""

    def __init__(self, cloud: Any, network: CheckerNetwork, journal: CreationJournal, **options: Any) -> None:
        super().__init__(cloud, journal, **options)
        self._network = network
        self._nonces: dict[str, str] = {}

    # ---- 만들기 ----
    def restore_volume(self, snapshot_id: str, tags: dict[str, str]) -> str:
        with aws_errors():
            snap = self._ec2.describe_snapshots(SnapshotIds=[snapshot_id])["Snapshots"][0]
            if snap["State"] != "completed" or snap["Encrypted"] or snap["VolumeSize"] > MAX_VOLUME_GIB:
                raise NotSupported("완료된 암호화하지 않은 20GiB 이하 스냅샷만 검사한다")
            zone = self._ec2.describe_subnets(SubnetIds=[self._network.subnet_id])["Subnets"][0]["AvailabilityZone"]
        return self._create("volume", tags, lambda token, named: self._once.create_volume(
            SnapshotId=snapshot_id, AvailabilityZone=zone, VolumeType="gp3", ClientToken=token,
            TagSpecifications=[tag_spec("volume", named)])["VolumeId"])

    def launch_checker(self, volume_id: str, tags: dict[str, str]) -> str:
        with aws_errors():
            group = self._ec2.describe_security_groups(GroupIds=[self._network.security_group_id])["SecurityGroups"][0]
            if not closed_group(group):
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
            TagSpecifications=[tag_spec("instance", named),
                               tag_spec("volume", {k: v for k, v in named.items() if k != REQUEST_TAG})])["Instances"][0]["InstanceId"])
        self._nonces[checker] = nonce
        self._wait(lambda: self._state("instance", checker) == "running", _READY_SECONDS, "checker_not_running")
        with aws_errors():
            self._ec2.attach_volume(VolumeId=volume_id, InstanceId=checker, Device=DEVICE)
        return checker

    # ---- 읽기 ----
    def read_result(self, checker_id: str) -> str | None:
        nonce = self._nonces.get(checker_id)
        if nonce is None:
            raise CloudUnavailable("이 실행이 띄운 서버가 아니다")
        with aws_errors():
            return read_console(self._ec2.get_console_output(InstanceId=checker_id, Latest=True).get("Output") or "", nonce)

    def list_temps(self, request_id: str) -> list[tuple[str, str]]:
        """태그로 찾은 것과, 기록에 있는데 종료를 확인하지 못한 것을 합친다 — 방금 만들어 태그 조회에 아직 안 보이는 자원을 빠뜨리지 않는다."""
        by_tag = [{"Name": f"tag:{REQUEST_TAG}", "Values": [request_id]}]
        found = {("volume", i) for i in self._search("volume", by_tag)} | {("instance", i) for i in self._search("instance", by_tag)}
        known = {(r["kind"], r["resource_id"]) for r in self._journal.rows(request_id) if r["resource_id"]}
        return sorted(found | {t for t in known - found if not self.confirmed_absent(*t)})
