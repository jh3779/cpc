"""기관 연결로 하는 백업과 잠금(`org_session`, D-149 ①). 실제 AWS는 부르지 않는다.

지키는 것:
- 백업 스택이 없거나 점검을 통과하지 못하면 백업 역할을 맡지 않는다.
- 이 계획·만든 사람의 자원에만 쓰고, 두 태그는 서비스 기록에서 붙인다.
- 부르기 전의 실패는 「아무 일도 없었다」, 부른 뒤의 모르는 오류는 「반영됐는지 모름」이다.
"""
from __future__ import annotations

from dataclasses import replace

import pytest
from test_org_backup import _deployed as deployed_roles
from test_org_backup import _params as stack_params
from test_org_deploy_role import allowed
from test_org_session import ACCT, MINE, OWNER, PLAN, TAGS, THEIRS, Org

from server_guard.backup import BackupVerifier
from server_guard.backup_lock import LOCK_DAYS, ensure_locked
from server_guard.executor import ensure_snapshot
from server_guard.model import ResourceSpec
from server_guard.org_aws import CheckFinding, OrgAwsError
from server_guard.org_backup import BackupStackCheck, OrgBackupStack
from server_guard.port import CloudTimeout, NotPermitted

STACK = OrgBackupStack(MINE.account, "subnet-0a1b2c3d", "sg-0a1b2c3d")
PASSED = BackupStackCheck((), ("backup", "check", "network"))
FAILED = BackupStackCheck((CheckFinding("network_open", None, "x"),), ("backup", "check", "network"))


class Backed(Org):
    def __init__(self, tags=None, check=PASSED):
        self.check, self.checks = check, []
        super().__init__()
        self.vid = self.volume(TAGS if tags is None else tags)

    def volume(self, tags):
        return self.w.fake.create(ResourceSpec("volume", "data", dict(tags), {"size_gb": 1}))

    def connect(self, binding=MINE, **over):
        return super().connect(binding, **{"backup": STACK, "check_backup": self.run_check, **over})

    def run_check(self, stack):
        self.checks.append(stack)
        if isinstance(self.check, Exception):
            raise self.check
        return self.check

    def snapshots(self):
        return self.w.fake.list_snapshots(self.vid)

    def assert_nothing_written(self, assumed=0):
        assert [c for c in self.calls if c[0] == "backup"] == [] and len(self.sts.roles("backup")) == assumed
        assert self.snapshots() == []


def test_a_backup_is_made_once_with_the_plans_role_and_tags_and_then_locked():
    o = Backed()
    sid = ensure_snapshot(o.cloud, o.vid, "bk-1", extra_tags={"sg-stop-proof": "x"})
    assert ensure_snapshot(o.cloud, o.vid, "bk-1") == sid
    (snap,) = o.snapshots()
    assert snap.tags == {**TAGS, "cleanup-request-id": "bk-1", "sg-stop-proof": "x"}
    assert ensure_locked(o.cloud, sid, o.w.clock.now()) is None
    assert [c for c in o.calls if c[0] != "read"] == [("backup", "create_snapshot"), ("backup", "lock_snapshot")]
    assert o.checks == [STACK] and o.sts.roles("delete") == []
    for call in o.sts.roles("backup"):
        assert {t["Key"]: t["Value"] for t in call["Tags"]} == {"provision-id": PLAN, "cpc-owner": OWNER} and call["DurationSeconds"] == 900
    assert o.holds == 2 and not o.held


def test_the_backup_role_policy_accepts_exactly_what_is_sent():
    """템플릿의 백업 정책이 이 요청을 받아들이는가. 태그가 하나라도 빠지면 거부된다."""
    o = Backed()
    sid = ensure_snapshot(o.cloud, o.vid, "bk-1")
    tags = o.snapshots()[0].tags
    (policy,) = deployed_roles(stack_params() | {"AWS::AccountId": ACCT})[1]["cpc-backup"].values()
    session = {f"aws:PrincipalTag/{t['Key']}": t["Value"] for t in o.sts.roles("backup")[0]["Tags"]}
    region = "arn:aws:ec2:ap-northeast-2:"

    def accepted(sent):
        request = {**session, **{f"aws:RequestTag/{k}": v for k, v in sent.items()}, "aws:TagKeys": list(sent)}
        return (allowed(policy, "ec2:CreateSnapshot", f"{region}{ACCT}:volume/{o.vid}", {**session, **{f"aws:ResourceTag/{k}": v for k, v in TAGS.items()}})
                and allowed(policy, "ec2:CreateSnapshot", f"{region}:snapshot/*", request)
                and allowed(policy, "ec2:CreateTags", f"{region}:snapshot/*", {**request, "ec2:CreateAction": "CreateSnapshot"}))
    assert accepted(tags)
    assert not any(accepted({k: v for k, v in tags.items() if k != missing}) for missing in TAGS)
    assert allowed(policy, "ec2:LockSnapshot", f"{region}:snapshot/{sid}",
                   {**session, **{f"aws:ResourceTag/{k}": v for k, v in tags.items()}, "ec2:SnapshotLockDuration": str(LOCK_DAYS)})


def test_without_a_stack_nothing_is_backed_up():
    o = Backed()
    cloud = o.connect(backup=None, check_backup=None)
    for call in (lambda: cloud.create_snapshot(o.vid, {}), lambda: cloud.lock_snapshot("snap-1", LOCK_DAYS)):
        with pytest.raises(NotPermitted):
            call()
    assert o.sts.calls == [] and o.checks == []


@pytest.mark.parametrize("over", [{"backup": None}, {"check_backup": None}, {"backup": replace(STACK, account=THEIRS.account)}])
def test_a_stack_that_is_not_this_connections_opens_nothing(over):
    with pytest.raises(PermissionError):
        Backed().connect(**over)


@pytest.mark.parametrize("check", [FAILED, BackupStackCheck((), ("backup",)), OrgAwsError(ACCT), RuntimeError(ACCT)])
def test_a_stack_that_did_not_pass_is_not_used_and_is_checked_again(check):
    o = Backed(check=check)
    with pytest.raises(NotPermitted) as err:
        ensure_snapshot(o.cloud, o.vid, "bk-1")
    assert ACCT not in str(err.value)
    o.assert_nothing_written()
    o.check = PASSED
    assert ensure_snapshot(o.cloud, o.vid, "bk-1") and len(o.checks) == 2


@pytest.mark.parametrize("tags", [{**TAGS, "cpc-owner": "own_other001"}, {**TAGS, "provision-id": "plan-b2"}, {"env": "test"}])
def test_another_plans_disk_is_not_backed_up_or_locked(tags):
    o = Backed(tags)
    with pytest.raises(NotPermitted):
        o.cloud.create_snapshot(o.vid, {"env": "test"})
    o.assert_nothing_written()
    sid = o.w.fake.create_snapshot(o.vid, tags)
    with pytest.raises(NotPermitted):
        o.cloud.lock_snapshot(sid, LOCK_DAYS)
    assert o.sts.roles("backup") == [] and o.w.fake.snapshot_lock(sid) is None


@pytest.mark.parametrize("key, value", [("provision-id", "plan-b2"), ("cpc-owner", "own_other001"), ("cpc-owner", "")])
def test_the_caller_cannot_name_another_plan_or_owner(key, value):
    o = Backed()
    with pytest.raises(NotPermitted):
        o.cloud.create_snapshot(o.vid, {"env": "test", key: value})
    o.assert_nothing_written()


def test_only_a_disk_is_backed_up_and_only_a_snapshot_is_locked():
    o = Backed()
    for call in (lambda: o.cloud.create_snapshot(o.rid, {}), lambda: o.cloud.lock_snapshot(o.vid, LOCK_DAYS)):
        with pytest.raises(NotPermitted):
            call()
    o.assert_nothing_written()


@pytest.mark.parametrize("owner", [None, "", "a@b.example"])
def test_an_owner_the_service_cannot_confirm_backs_up_nothing(owner):
    o = Backed({k: v for k, v in TAGS.items() if k != "cpc-owner"})
    o.owner = owner
    with pytest.raises(NotPermitted):
        o.cloud.create_snapshot(o.vid, {"env": "test"})
    o.assert_nothing_written()


def test_a_connection_replaced_or_lost_before_the_call_backs_up_nothing():
    o = Backed()
    o.cloud._cloud_factory = _then(o.cloud._cloud_factory, lambda s: s.role_arn.endswith("backup") and setattr(o, "active", replace(MINE, connection_version=2)))
    with pytest.raises(NotPermitted):
        o.cloud.create_snapshot(o.vid, {"env": "test"})
    o.assert_nothing_written(assumed=1)
    o = Backed()

    def lost():
        raise PermissionError("gone")
    o.still_held = lost
    with pytest.raises(NotPermitted):
        o.cloud.create_snapshot(o.vid, {"env": "test"})
    o.assert_nothing_written(assumed=1)
    assert not o.held


def _then(factory, after):
    def make(session):
        cloud = factory(session)
        after(session)
        return cloud
    return make


def test_the_call_is_made_while_the_connection_is_held():
    o, seen = Backed(), []
    o.hooks["create_snapshot"] = lambda: seen.append(o.held)
    o.cloud.create_snapshot(o.vid, {"env": "test"})
    assert seen == [True]


def test_a_lost_answer_is_unknown_and_does_not_make_a_second_backup():
    o = Backed()
    make = o.w.fake.create_snapshot

    def lost(*args):
        make(*args)
        raise ConnectionResetError(ACCT)
    o.w.fake.create_snapshot = lost
    with pytest.raises(CloudTimeout) as err:
        o.cloud.create_snapshot(o.vid, {"env": "test"})
    assert ACCT not in str(err.value)
    o = Backed()
    make = o.w.fake.create_snapshot
    o.w.fake.create_snapshot = lost
    assert ensure_snapshot(o.cloud, o.vid, "bk-1") == o.snapshots()[0].id and len(o.snapshots()) == 1


def test_a_temporary_comparison_snapshot_is_never_taken_for_the_backup():
    """마지막 대조는 같은 볼륨에서 스냅샷을 한 번 더 뜬다. 더 새것이지만 곧 지워진다."""
    o = Backed()
    sid = ensure_snapshot(o.cloud, o.vid, "bk-1")
    o.w.clock.advance(o.w.fake.snapshot_delay)
    temporary = o.w.fake.create_snapshot(o.vid, {"env": "test", "purpose": "restore-check", "provision-id": f"check-of-{PLAN}"})
    o.w.clock.advance(o.w.fake.snapshot_delay)
    verifier = BackupVerifier(o.w.fake, o.w.clock.now)
    assert verifier.status(o.vid).snapshot_id == sid
    assert verifier.request(o.vid, snapshot_id=temporary) is None
