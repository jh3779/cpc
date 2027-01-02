"""마지막 대조의 AWS 호출. EC2는 moto, EBS 직접 API는 정해 둔 응답을 돌려주는 가짜다."""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import boto3
import pytest
from botocore.exceptions import ClientError, ReadTimeoutError
from moto import mock_aws

from server_guard.aws_temps import SETTLED_AFTER, creation_note
from server_guard.executor import DurableIntentLog
from server_guard.port import AccessDenied, CloudError, CloudUnavailable
from server_guard.restore_journal import CreationJournal
from server_guard.audit import AuditLog
from server_guard.source_compare import InMemoryCompareLedger, compared_source, recover_comparisons
from server_guard.source_compare_aws import FENCE_TAG, AwsSourceCompare

PLAN, RUN = "plan-1", "0" * 32


class _Ec2:
    def __init__(self, real) -> None:
        self.real, self.calls, self.lose = real, [], set()

    def get_paginator(self, name):
        return self.real.get_paginator(name)

    def __getattr__(self, name):
        def call(**kw):
            self.calls.append((name, kw))
            out = getattr(self.real, name)(**kw)
            if name in self.lose:
                raise ReadTimeoutError(endpoint_url="x")
            return out
        return call


class _Ebs:
    def __init__(self, pages, attempts=1) -> None:
        self.pages, self.asked = pages, []
        self.meta = SimpleNamespace(config=SimpleNamespace(retries={"total_max_attempts": attempts}))

    def list_changed_blocks(self, **kw):
        self.asked.append(kw)
        page = self.pages[len(self.asked) - 1]
        if isinstance(page, Exception):
            raise page
        return page


class World:
    def __init__(self, path) -> None:
        self.path, self.real = path, boto3.client("ec2", region_name="ap-northeast-2")
        self.volume = self.real.create_volume(AvailabilityZone="ap-northeast-2a", Size=1)["VolumeId"]
        self.backup = self.real.create_snapshot(VolumeId=self.volume)["SnapshotId"]
        self.before = self.snapshots()
        self.now, self.ec2, self.ebs, self.trail = datetime.now(timezone.utc), _Ec2(self.real), _Ebs([{"ChangedBlocks": []}]), []

    def port(self):
        cloud = SimpleNamespace(ec2=self.ec2, _session=SimpleNamespace(client=self.client), _trail=lambda name, since, wanted: [
            {"CloudTrailEvent": json.dumps(b)} for n, b in self.trail if n == name and wanted(b)])
        return AwsSourceCompare(cloud, self.ebs, CreationJournal(self.path / "j.json"), plan_id=PLAN, now=lambda: self.now, sleep=lambda s: None)

    def client(self, name, config):
        assert config.retries["total_max_attempts"] == 1
        return self.ec2

    def intents(self):
        return DurableIntentLog(self.path / "i.json")

    def compared(self):
        return compared_source(self.port(), InMemoryCompareLedger(), self.intents(), AuditLog(lambda: datetime.now(timezone.utc)), run_id=RUN, volume_id=self.volume, backup_id=self.backup,
                               account="acct", region="ap-northeast-2", now=lambda: self.now, sleep=lambda s: None)

    def hold(self):
        with self.compared() as r:
            return r.hold(self.volume, self.backup, self.now)

    def tags(self):
        return {t["Key"]: t["Value"] for t in self.real.describe_volumes(VolumeIds=[self.volume])["Volumes"][0].get("Tags", [])}

    def snapshots(self):
        """이 시험이 새로 만든 스냅샷. moto가 처음부터 갖고 있는 것과 백업은 뺀다."""
        return {s["SnapshotId"] for s in self.real.describe_snapshots()["Snapshots"]} - getattr(self, "before", set())


@pytest.fixture
def world(tmp_path):
    with mock_aws():
        yield World(tmp_path)


def test_two_empty_pages_pass_and_only_our_snapshot_and_tag_disappear(world):
    world.real.create_tags(Resources=[world.volume], Tags=[{"Key": "project", "Value": "p"}])
    world.ebs.pages = [{"ChangedBlocks": [], "NextToken": "t"}, {"ChangedBlocks": []}]
    with world.compared() as r:
        assert r.hold(world.volume, world.backup, world.now) is None
        (latest,) = world.snapshots()
        assert world.tags()[FENCE_TAG] == f"compare-{RUN}"
    assert world.tags() == {"project": "p"} and not world.snapshots() and not world.intents().pending()
    assert [(a["FirstSnapshotId"], a["SecondSnapshotId"], a.get("NextToken")) for a in world.ebs.asked] == [
        (world.backup, latest, None), (world.backup, latest, "t")]
    kw = next(kw for name, kw in world.ec2.calls if name == "create_snapshot")
    named = {t["Key"]: t["Value"] for t in kw["TagSpecifications"][0]["Tags"]}
    assert (named["env"], named["purpose"]) == ("test", "restore-check") and named["provision-id"] == f"check-of-{PLAN}" and kw["Description"] == creation_note(named["creation-token"])


@pytest.mark.parametrize("page, code", [
    ({"ChangedBlocks": [{"BlockIndex": 0}]}, "source_changed"), ({}, "source_compare_unknown"), ({"ChangedBlocks": None}, "source_compare_unknown"),
    (ReadTimeoutError(endpoint_url="x"), "source_compare_unknown"),
    (ClientError({"Error": {"Code": "ThrottlingException", "Message": ""}, "ResponseMetadata": {"HTTPStatusCode": 400}}, "op"), "source_compare_unknown")],
    ids=["changed", "no-key", "null", "timeout", "throttled"])
def test_only_an_explicit_empty_list_means_unchanged(world, page, code):
    world.ebs.pages = [page]
    assert world.hold() == code and not world.snapshots() and FENCE_TAG not in world.tags()


def test_the_volume_deleted_inside_leaves_nothing_open(world):
    with world.compared():
        world.real.delete_volume(VolumeId=world.volume)
    assert not world.snapshots() and not world.intents().pending()


def test_an_existing_lock_value_is_kept(world):
    world.real.create_tags(Resources=[world.volume], Tags=[{"Key": FENCE_TAG, "Value": "true"}])
    assert world.hold() == "source_locked" and world.tags() == {FENCE_TAG: "true"} and not world.snapshots()


def test_a_fence_that_did_not_go_away_is_an_error(world):
    port = world.port()
    port.set_fence(world.volume, "w")
    world.ec2.real = SimpleNamespace(delete_tags=lambda **kw: {}, describe_volumes=world.real.describe_volumes)
    with pytest.raises(CloudUnavailable):
        port.clear_fence(world.volume, "w")


def test_a_snapshot_whose_response_was_lost_is_found_by_tag_and_deleted(world):
    world.ec2.lose.add("create_snapshot")
    assert world.hold() == "source_compare_unknown"
    assert not world.snapshots() and not world.intents().pending()


def test_a_lost_snapshot_not_yet_listed_is_found_in_the_call_history_by_description(world):
    world.ec2.lose.add("create_snapshot")
    real_pages = world.ec2.get_paginator
    world.ec2.get_paginator = lambda name: SimpleNamespace(paginate=lambda Filters: [{"Snapshots": []}])
    assert world.hold() == "source_compare_unknown"
    assert len(world.snapshots()) == 1 and world.intents().pending()                     # 아직 어디에도 안 보인다 → 열어 둔다
    (sid,) = world.snapshots()
    note = next(kw["Description"] for name, kw in world.ec2.calls if name == "create_snapshot")
    world.trail = [("CreateSnapshot", {"requestParameters": {"description": "someone else"}, "responseElements": {"snapshotId": world.backup}}),
                   ("CreateSnapshot", {"requestParameters": {"description": note}, "responseElements": {"snapshotId": sid}})]
    assert recover_comparisons(lambda run, volume: world.port(), world.intents()) == []
    assert not world.snapshots() and not world.intents().pending()
    assert world.real.describe_snapshots(SnapshotIds=[world.backup])["Snapshots"]
    world.ec2.get_paginator = real_pages


def test_time_alone_never_closes_a_lost_creation(world):
    world.ec2.lose.add("create_snapshot")
    world.ec2.get_paginator = lambda name: SimpleNamespace(paginate=lambda Filters: [{"Snapshots": []}])
    world.hold()
    world.now += SETTLED_AFTER + timedelta(days=30)
    assert len(recover_comparisons(lambda run, volume: world.port(), world.intents())) == 1


@pytest.mark.parametrize("change, gone", [({}, True), ({"errorCode": "Client.UnauthorizedOperation"}, False), ({"requestParameters": {"snapshotId": "snap-other"}}, False)])
def test_a_snapshot_that_left_the_listing_is_gone_only_with_a_delete_record(world, change, gone):
    port = world.port()
    made = port.snapshot_source(world.volume, {"cleanup-request-id": "w"})
    world.real.delete_snapshot(SnapshotId=made)
    world.now += SETTLED_AFTER * 9
    assert not port.confirmed_absent("snapshot", made)
    world.trail = [("DeleteSnapshot", {"requestParameters": {"snapshotId": made}, **change})]
    assert port.confirmed_absent("snapshot", made) is gone


def test_the_snapshot_request_goes_through_the_client_that_never_retries(world):
    port = world.port()
    port._ec2 = SimpleNamespace(create_snapshot=lambda **kw: pytest.fail("재시도하는 클라이언트로 보냈다"))
    assert port.snapshot_source(world.volume, {"cleanup-request-id": "w"})


def test_a_failed_snapshot_is_not_waited_for(world):
    world.ec2.real = SimpleNamespace(describe_snapshots=lambda SnapshotIds: {"Snapshots": [{"State": "error", "VolumeId": "v", "VolumeSize": 1}]})
    with pytest.raises(CloudError):
        world.port().snapshot_facts("snap-1")


def test_a_client_that_retries_is_refused(world):
    world.ebs = _Ebs([], attempts=5)
    with pytest.raises(ValueError):
        world.port()


def _guarded(world):
    """검사 역할처럼, 지금 값이 이 실행의 값일 때만 태그 삭제를 받아 준다(`IAM정책-기관백업-검사-v01.json`)."""
    real = world.ec2.real

    class Guarded:
        def __getattr__(self, name):
            return getattr(real, name)

        def delete_tags(self, Resources, Tags):
            if world.tags().get(FENCE_TAG) != f"compare-{RUN}":
                raise ClientError({"Error": {"Code": "UnauthorizedOperation", "Message": ""}, "ResponseMetadata": {"HTTPStatusCode": 403}}, "DeleteTags")
            return real.delete_tags(Resources=Resources, Tags=Tags)
    world.ec2.real = Guarded()


def test_an_admin_lock_does_not_leave_the_cleanup_open_when_the_role_refuses(world):
    """열린 채 남으면 관리자가 잠금을 푼 뒤에도 이 디스크를 다시 대조할 수 없다."""
    _guarded(world)
    world.real.create_tags(Resources=[world.volume], Tags=[{"Key": FENCE_TAG, "Value": "true"}])
    assert world.hold() == "source_locked" and world.tags() == {FENCE_TAG: "true"} and not world.intents().pending()
    world.real.delete_tags(Resources=[world.volume], Tags=[{"Key": FENCE_TAG}])
    assert world.hold() is None and world.tags() == {}


@pytest.mark.parametrize("volume_left", [True, False])
def test_a_run_that_stopped_before_writing_the_fence_is_closed(world, volume_left):
    _guarded(world)
    world.intents().record(f"compare-{RUN}", "source_compare", world.volume)
    if not volume_left:
        world.tags = dict                                             # 없는 볼륨의 태그는 권한 판정에 쓸 수 없다
        world.real.delete_volume(VolumeId=world.volume)
    assert recover_comparisons(lambda run, volume: world.port(), world.intents()) == [] and not world.intents().pending()


@pytest.mark.parametrize("blind", [False, True], ids=["still-there", "cannot-read"])
def test_a_refusal_is_an_error_while_our_fence_may_remain(world, blind):
    port = world.port()
    port.set_fence(world.volume, f"compare-{RUN}")

    def refuse(**kw):
        raise ClientError({"Error": {"Code": "UnauthorizedOperation", "Message": ""}, "ResponseMetadata": {"HTTPStatusCode": 403}}, "op")
    world.ec2.real = SimpleNamespace(delete_tags=refuse, describe_volumes=refuse if blind else world.real.describe_volumes)
    with pytest.raises(AccessDenied if blind else CloudUnavailable):
        port.clear_fence(world.volume, f"compare-{RUN}")
