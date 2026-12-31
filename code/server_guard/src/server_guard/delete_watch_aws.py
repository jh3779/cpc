"""삭제 뒤 확인이 부르는 AWS 호출(D-149 ⑥). **실제 AWS에서는 실행하지 않았다 ⬜.** 판정은 `delete_watch.py`가 한다."""
from __future__ import annotations

from datetime import datetime
from typing import Any

from .aws_temps import aws_errors
from .delete_watch import Place
from .port import CloudUnavailable, NotFound

_LIVE = {"creating", "available", "in-use"}


class AwsDeleteWatch:
    """`cloud`는 검사 역할의 세션으로 만든 `Boto3Cloud`다. 휴지통 볼륨 조회와 되살리기 권한이 필요하다."""

    def __init__(self, cloud: Any) -> None:
        self._ec2, self.attach_events, self.delete_calls = cloud.ec2, cloud.attach_events, cloud.delete_calls

    def place(self, volume_id: str) -> Place:
        try:
            with aws_errors():
                state = self._ec2.describe_volumes(VolumeIds=[volume_id])["Volumes"][0]["State"]
            return Place("live" if state in _LIVE else "moving")
        except NotFound:
            pass
        leaves = self._leaves_bin_at(volume_id)
        return Place("bin", leaves) if leaves else Place("gone")

    def _leaves_bin_at(self, volume_id: str) -> datetime | None:
        try:
            with aws_errors():
                page = self._ec2.list_volumes_in_recycle_bin(VolumeIds=[volume_id])
                found = next((v["RecycleBinExitTime"] for v in page["Volumes"] if v["VolumeId"] == volume_id), None)
        except NotFound:
            return None
        if found is None and page.get("NextToken"):
            raise CloudUnavailable("recycle_bin_not_read_to_the_end")
        return found

    def restore(self, volume_id: str) -> None:
        with aws_errors():
            if self._ec2.restore_volume_from_recycle_bin(VolumeId=volume_id)["Return"] is not True:
                raise CloudUnavailable("restore_not_accepted")
