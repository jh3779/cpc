"""A2A 시험의 마지막 정리(sweep) 시험 — `a2a-sdk` 없이도 도는 별도 모듈(`a2a_sweep`)이라 CI가 실제로 검증한다.

자동 리뷰(#50): 정리가 `purpose=restore-check` 태그만 보고 지우면 **다른 실행(같은 시각에 도는 l2_demo의 시험 볼륨 등)이 만든 볼륨까지** 지운다.
정리 대상은 **이번 실행이 기록한 작업 ID(`cleanup-request-id` 태그)와 일치하는 볼륨**뿐이다."""
from __future__ import annotations

import pytest

from server_guard.a2a_sweep import sweep


class ClientError(Exception):
    def __init__(self, code):
        super().__init__(code)
        self.response = {"Error": {"Code": code}}


def vol(vid, state="available", purpose="restore-check", req=None, env="test"):
    tags = {"env": env}
    if purpose is not None:
        tags["purpose"] = purpose
    if req is not None:
        tags["cleanup-request-id"] = req
    return {"VolumeId": vid, "State": state, "Tags": [{"Key": k, "Value": v} for k, v in tags.items()]}


class FakeEc2:
    def __init__(self, volumes):
        self.volumes, self.deleted = list(volumes), []

    def describe_volumes(self, **kw):
        return {"Volumes": list(self.volumes)}

    def delete_volume(self, VolumeId):
        self.deleted.append(VolumeId)
        self.volumes = [v for v in self.volumes if v["VolumeId"] != VolumeId]


NOSLEEP = dict(sleep=lambda s: None)


def test_only_volumes_with_this_runs_request_ids_are_deleted():
    mine = vol("vol-mine", req="restore-run-aaa")
    other_run = vol("vol-other", req="restore-run-zzz")                     # 같은 purpose 태그지만 다른 실행(예: 동시에 도는 l2_demo)의 작업 ID
    untagged_id = vol("vol-noid")                                           # 작업 ID 태그가 없는 restore-check 볼륨
    users = vol("vol-user", purpose="prod", req=None, env="prod")
    ec2 = FakeEc2([mine, other_run, untagged_id, users])
    r = sweep(ec2, request_ids={"restore-run-aaa"}, max_wait=0.0, clock=lambda: 1.0, **NOSLEEP)
    assert ec2.deleted == ["vol-mine"] and r["deleted"] == ["vol-mine"] and r["remaining"] == 0
    assert r["foreign_restore_check_ids"] == ["vol-noid", "vol-other"]       # 건드리지 않고 알린다
    assert r["other_ids"] == ["vol-noid", "vol-other", "vol-user"]


def test_with_no_request_ids_nothing_is_deleted():
    ec2 = FakeEc2([vol("vol-a", req="restore-x"), vol("vol-b")])
    r = sweep(ec2, request_ids=set(), **NOSLEEP)
    assert ec2.deleted == [] and r["remaining"] == 0 and r["foreign_restore_check_ids"] == ["vol-a", "vol-b"]


def test_the_request_ids_argument_is_required_so_a_caller_cannot_sweep_everything_by_default():
    with pytest.raises(TypeError):
        sweep(FakeEc2([vol("vol-a", req="restore-x")]), **NOSLEEP)          # type: ignore[call-arg]


def test_a_creating_volume_of_this_run_is_waited_for_then_deleted():
    ec2 = FakeEc2([vol("vol-a", state="creating", req="restore-run-aaa")])
    n = {"i": 0}

    def sleep(_s):
        n["i"] += 1
        if ec2.volumes:
            ec2.volumes[0]["State"] = "available"
    r = sweep(ec2, request_ids={"restore-run-aaa"}, sleep=sleep, max_wait=100.0)
    assert ec2.deleted == ["vol-a"] and r["remaining"] == 0 and n["i"] == 2           # creating이면 기다리고, 지운 뒤 0개가 되는지 한 번 더 확인한다


def test_access_denied_stops_the_sweep_and_reports_the_code():
    ec2 = FakeEc2([vol("vol-a", req="restore-run-aaa")])

    def deny(**kw):
        raise ClientError("UnauthorizedOperation")
    ec2.delete_volume = deny
    r = sweep(ec2, request_ids={"restore-run-aaa"}, **NOSLEEP)
    assert r["denied"] == "UnauthorizedOperation" and r["remaining_ids"] == ["vol-a"]
