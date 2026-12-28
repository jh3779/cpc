"""백업 스냅샷 잠금(D-149 ①). 불변 조건: 잠겨 있다고 확인하지 못한 백업은 「잠김」으로 읽지 않는다."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import boto3
import pytest
from botocore.exceptions import ConnectionClosedError, EndpointConnectionError
from botocore.stub import Stubber

from conftest import World
from server_guard.backup_lock import LOCK_DAYS, MIN_REMAINING, backup_lock_hold, ensure_locked
from server_guard.boto3_cloud import Boto3Cloud
from server_guard.model import SnapshotLock
from server_guard.org_session import READS
from server_guard.port import AccessDenied, CloudError, CloudTimeout, CloudUnavailable, NotFound, NotPermitted
from server_guard.wrappers import FaultInjectingCloud, Policy

NOW = datetime(2026, 12, 29, tzinfo=timezone.utc)
LONG, SHORT = NOW + MIN_REMAINING, NOW + MIN_REMAINING - timedelta(seconds=1)


class _Cloud:
    """정해 준 잠금 상태를 돌려주고 잠금 호출을 적는다. `after`를 주면 잠근 뒤의 상태로 바뀐다."""

    def __init__(self, lock, after=None, error=None):
        self.lock, self.after, self.error, self.locked = lock, after, error, []

    def snapshot_lock(self, sid):
        if isinstance(self.lock, Exception):
            raise self.lock
        return self.lock

    def lock_snapshot(self, sid, days):
        self.locked.append((sid, days))
        if self.after is not None:
            self.lock = self.after
        if self.error is not None:
            raise self.error


@pytest.mark.parametrize("lock, code, may_lock", [
    (SnapshotLock("governance", LONG), None, False),
    (SnapshotLock("compliance", LONG), None, False),
    (None, "backup_not_locked", True),
    (SnapshotLock("expired", NOW), "backup_not_locked", True),
    (SnapshotLock("governance", SHORT), "backup_not_locked", False),             # 기관이 방금 늘렸을 수 있다 — 덮어쓰면 14일로 줄어든다
    (SnapshotLock("compliance", SHORT), "backup_not_locked", False),
    (SnapshotLock("compliance-cooloff", LONG), "backup_not_locked", False),       # 다시 잠그면 더 약한 방식으로 바뀐다
    (SnapshotLock("governance", None), "backup_lock_unknown", False),
    (SnapshotLock("something-new", LONG), "backup_lock_unknown", False),
    (SnapshotLock("governance", LONG.replace(tzinfo=None)), "backup_lock_unknown", False),
    (AccessDenied("x"), "backup_lock_unknown", False),
    (RuntimeError("x"), "backup_lock_unknown", False),
])
def test_only_a_lock_with_enough_time_left_passes(lock, code, may_lock):
    cloud = _Cloud(lock)
    assert backup_lock_hold(cloud, {"vol": "snap"}, NOW) == code and cloud.locked == []
    assert ensure_locked(cloud, "snap", NOW) == code
    assert cloud.locked == ([("snap", LOCK_DAYS)] if may_lock else [])


def test_an_adapter_without_locks_is_unknown():
    assert backup_lock_hold(object(), {"vol": "snap"}, NOW) == "backup_lock_unknown"


def test_every_backup_must_be_locked():
    class Two(_Cloud):
        def snapshot_lock(self, sid):
            return SnapshotLock("governance", LONG) if sid == "good" else None
    assert backup_lock_hold(Two(None), {"a": "good", "b": "bad"}, NOW) == "backup_not_locked"


@pytest.mark.parametrize("error", [None, CloudTimeout("lost"), RuntimeError("x")])
def test_the_result_comes_from_reading_again_not_from_the_call(error):
    """잠금 호출이 성공했다고 해도 다시 읽어 잠겨 있지 않으면 보류하고, 응답만 유실됐으면 잠긴 것으로 본다."""
    assert ensure_locked(_Cloud(None, SnapshotLock("governance", LONG), error), "s", NOW) is None
    assert ensure_locked(_Cloud(None, None, error), "s", NOW) == "backup_not_locked"


def test_a_locked_backup_cannot_be_deleted_until_the_lock_ends(world: World):
    _, vid = world.instance_with_volume()
    sid = world.cloud.create_snapshot(vid, {"env": "test"})
    assert ensure_locked(world.cloud, sid, world.clock.now()) is None                 # 만드는 중에도 잠글 수 있다
    with pytest.raises(NotPermitted):
        world.fake.delete(sid)
    world.clock.advance(timedelta(days=LOCK_DAYS) - MIN_REMAINING + timedelta(seconds=1))
    assert backup_lock_hold(world.cloud, {vid: sid}, world.clock.now()) == "backup_not_locked"
    world.clock.advance(MIN_REMAINING)
    assert world.fake.snapshot_lock(sid).state == "expired"
    world.fake.delete(sid)


def test_the_policy_wrapper_refuses_locking_without_the_right_or_outside_the_scope(world: World, v01_world: World):
    for w, tags in ((v01_world, {"env": "test"}), (world, {"env": "prod"})):
        vid = w.fake.add_volume(tags=tags)
        sid = w.fake.seed_snapshot(vid, age=timedelta(0), tags=tags)
        with pytest.raises(AccessDenied):
            w.cloud.lock_snapshot(sid, 1)


# ---- AWS 어댑터: moto에 잠금이 없어 botocore의 모형으로 요청과 응답을 대조한다 ----

@pytest.fixture
def aws():
    session = boto3.Session("testing", "testing", region_name="ap-southeast-2")
    cloud = Boto3Cloud("ap-southeast-2", session=session)
    with Stubber(cloud.ec2) as stub:
        yield cloud, stub
        stub.assert_no_pending_responses()


SID = "snap-0123456789abcdef0"
ASK = {"SnapshotIds": [SID]}


def test_aws_locks_in_governance_mode_and_reads_the_lock_back(aws):
    cloud, stub = aws
    stub.add_response("describe_locked_snapshots", {"Snapshots": []}, ASK)
    stub.add_response("lock_snapshot", {"SnapshotId": SID, "LockState": "governance"},
                      {"SnapshotId": SID, "LockMode": "governance", "LockDuration": LOCK_DAYS})
    until = NOW + timedelta(days=LOCK_DAYS)
    stub.add_response("describe_locked_snapshots", {"Snapshots": [{"SnapshotId": SID, "LockState": "governance", "LockExpiresOn": until}]}, ASK)
    assert ensure_locked(cloud, SID, NOW) is None


@pytest.mark.parametrize("answer", [
    {"Snapshots": [{"SnapshotId": "snap-other", "LockState": "governance", "LockExpiresOn": LONG}]},
    {"Snapshots": [{"SnapshotId": SID, "LockState": "governance"}, {"SnapshotId": SID, "LockState": "expired"}]},
    {"Snapshots": [{"SnapshotId": SID}]}, {}])
def test_aws_answers_about_something_else_are_not_read_as_unlocked(aws, answer):
    cloud, stub = aws
    stub.add_response("describe_locked_snapshots", answer, ASK)
    with pytest.raises(CloudUnavailable):
        cloud.snapshot_lock(SID)


@pytest.mark.parametrize("code, expected", [("UnauthorizedOperation", AccessDenied), ("RequestLimitExceeded", CloudUnavailable),
                                            ("InvalidSnapshot.NotFound", NotFound)])
def test_aws_errors_become_port_errors(aws, code, expected):
    cloud, stub = aws
    stub.add_client_error("describe_locked_snapshots", code)
    with pytest.raises(expected):
        cloud.snapshot_lock(SID)
    stub.add_client_error("describe_locked_snapshots", code)
    assert backup_lock_hold(cloud, {"v": SID}, NOW) == "backup_lock_unknown"


@pytest.mark.parametrize("error", [EndpointConnectionError, ConnectionClosedError])
def test_a_lost_connection_is_unknown_for_the_read_and_the_write(aws, monkeypatch, error):
    cloud, _ = aws

    def lost(*a, **kw):
        raise error(endpoint_url="x")
    monkeypatch.setattr(cloud.ec2, "describe_locked_snapshots", lost)
    monkeypatch.setattr(cloud.ec2, "lock_snapshot", lost)
    for call in (lambda: cloud.snapshot_lock(SID), lambda: cloud.lock_snapshot(SID, 14)):
        with pytest.raises(CloudError):
            call()


def test_the_org_connection_may_read_a_lock_but_not_set_one():
    """삭제 역할의 연결은 잠금을 확인만 한다. 잠그는 것은 따로 둘 백업 역할의 일이다."""
    assert "snapshot_lock" in READS and "lock_snapshot" not in READS


def test_faults_can_be_injected_into_the_lock(world: World):
    _, vid = world.instance_with_volume()
    sid = world.fake.seed_snapshot(vid, age=timedelta(0), tags={"env": "test"})
    assert isinstance(world.cloud, FaultInjectingCloud) and Policy.sandbox().allow_snapshot
    world.cloud.inject("lock_snapshot", "drop_response")
    assert ensure_locked(world.cloud, sid, world.clock.now()) is None
    assert world.cloud.calls["lock_snapshot"] == 1
