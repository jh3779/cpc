"""마지막 대조가 부르는 AWS 호출(D-149 ⑥). **실제 AWS에서는 실행하지 않았다 ⬜.** 횟수 제한과 판정은 `source_compare.py`가 한다."""
from __future__ import annotations

from typing import Any

from .aws_temps import AwsTemps, aws_errors, creation_note, tag_spec
from .port import AccessDenied, CloudUnavailable, NotFound
from .restore_journal import CreationJournal
from .source_compare import SnapshotFacts

FENCE_TAG = "delete-lock"                           # 학생 정책이 쓰기를 막는 키다. v07부터 이 태그가 있는 볼륨의 붙이기도 막는다
_PAGE_SIZE = 10_000


class AwsSourceCompare(AwsTemps):
    """`ebs`는 자동 재시도를 끈 클라이언트여야 한다(`boto3_ebs.ebs_client`). 재시도는 원장에 없는 유료 호출이 된다."""

    def __init__(self, cloud: Any, ebs: Any, journal: CreationJournal, **options: Any) -> None:
        super().__init__(cloud, journal, **options)
        if ebs.meta.config.retries.get("total_max_attempts") != 1:
            raise ValueError("EBS 클라이언트는 총 시도 1회여야 한다")
        self._ebs = ebs

    def _volume(self, volume_id: str) -> dict[str, Any]:
        with aws_errors():
            return self._ec2.describe_volumes(VolumeIds=[volume_id])["Volumes"][0]

    def source_state(self, volume_id: str) -> str:
        with aws_errors():
            return self._volume(volume_id)["State"]

    def fence(self, volume_id: str) -> str | None:
        with aws_errors():
            return next((t["Value"] for t in self._volume(volume_id).get("Tags") or [] if t["Key"] == FENCE_TAG), None)

    def set_fence(self, volume_id: str, value: str) -> None:
        with aws_errors():
            self._ec2.create_tags(Resources=[volume_id], Tags=[{"Key": FENCE_TAG, "Value": value}])

    def clear_fence(self, volume_id: str, value: str) -> None:
        try:
            try:
                with aws_errors():
                    self._ec2.delete_tags(Resources=[volume_id], Tags=[{"Key": FENCE_TAG, "Value": value}])   # 값을 함께 주면 그 값일 때만 지운다
            except AccessDenied:
                pass                                                 # 검사 역할은 지금 값이 이 실행의 값이 아니면 거부된다. 지울 것이 남았는지는 아래에서 읽어 정한다
            if self.fence(volume_id) == value:
                raise CloudUnavailable("fence_not_cleared")
        except NotFound:
            pass                                                     # 볼륨을 지웠다

    def snapshot_source(self, volume_id: str, tags: dict[str, str]) -> str:
        return self._create("snapshot", tags, lambda token, named: self._once.create_snapshot(
            VolumeId=volume_id, Description=creation_note(token), TagSpecifications=[tag_spec("snapshot", named)])["SnapshotId"])

    def snapshot_facts(self, snapshot_id: str) -> SnapshotFacts:
        with aws_errors():
            s = self._ec2.describe_snapshots(SnapshotIds=[snapshot_id])["Snapshots"][0]
            if s["State"] == "error":
                raise CloudUnavailable("snapshot_error")
            return SnapshotFacts(s["VolumeId"], s["State"] == "completed", s["VolumeSize"])

    def changed_page(self, backup_id: str, latest_id: str, token: str | None) -> tuple[bool, str | None]:
        with aws_errors():
            page = self._ebs.list_changed_blocks(FirstSnapshotId=backup_id, SecondSnapshotId=latest_id, MaxResults=_PAGE_SIZE,
                                                 **({"NextToken": token} if token else {}))
            blocks = page["ChangedBlocks"]                            # 칸이 없으면 「다른 것이 없다」로 읽지 않는다(실제 응답 모양 ⬜)
            if not isinstance(blocks, list):
                raise TypeError("ChangedBlocks")
            return bool(blocks), page.get("NextToken") or None
