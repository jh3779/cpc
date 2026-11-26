"""l2_demo의 중단 시 정리(cleanup_test_volume) 시험 — 가짜 EC2 클라이언트만 쓴다(자동 리뷰: 생성 도중 실패하면 새 볼륨이 남는다)."""
from botocore.exceptions import ClientError

from server_guard.l2_demo import cleanup_test_volume


def err(code):
    return ClientError({"Error": {"Code": code, "Message": "x"}}, "Op")


class Ec2:
    def __init__(self, volume=None, describe_error=None, delete_error=None):
        self.volume, self.describe_error, self.delete_error, self.deleted = volume, describe_error, delete_error, []

    def describe_volumes(self, VolumeIds):
        if self.describe_error:
            raise err(self.describe_error)
        return {"Volumes": [self.volume]}

    def delete_volume(self, VolumeId):
        if self.delete_error:
            raise err(self.delete_error)
        self.deleted.append(VolumeId)


def vol(state="available", tags=None):
    t = {"env": "test", "purpose": "restore-check"} if tags is None else tags
    return {"State": state, "Tags": [{"Key": k, "Value": v} for k, v in t.items()]}


def test_a_leftover_test_volume_with_the_expected_tags_is_deleted():
    ec2 = Ec2(volume=vol())
    msg = cleanup_test_volume(ec2, "vol-1", print)
    assert ec2.deleted == ["vol-1"] and "삭제 요청" in msg


def test_a_volume_with_other_tags_is_never_deleted():
    for tags in ({"env": "prod", "purpose": "restore-check"}, {"env": "test"}, {}):
        ec2 = Ec2(volume=vol(tags=tags))
        assert "지우지 않음" in cleanup_test_volume(ec2, "vol-1", print) and ec2.deleted == []


def test_already_gone_or_deleting_is_left_alone():
    assert cleanup_test_volume(Ec2(describe_error="InvalidVolume.NotFound"), "vol-1", print) == "이미 없음"
    ec2 = Ec2(volume=vol(state="deleting"))
    assert cleanup_test_volume(ec2, "vol-1", print) == "이미 삭제 중" and ec2.deleted == []


def test_failures_are_reported_not_hidden():
    assert "확인 불가(UnauthorizedOperation)" in cleanup_test_volume(Ec2(describe_error="UnauthorizedOperation"), "vol-1", print)
    msg = cleanup_test_volume(Ec2(volume=vol(), delete_error="UnauthorizedOperation"), "vol-1", print)
    assert "삭제 실패(UnauthorizedOperation)" in msg and "직접 삭제" in msg
