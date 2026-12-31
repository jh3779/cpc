"""기관 연결로만 하는 조회·삭제(`org_session`, D-117 ①·D-137 ⑥). 실제 AWS는 부르지 않는다.

지키는 것:
- 다른 기관의 연결로는 역할을 맡지 않는다: 요청한 사람의 기관·그 기관의 연결·그 연결의 역할이 함께 맞아야 한다. 도중에 바뀌면 결과를 버린다.
- 승인 없는 삭제 0회: 실행기가 확정한 승인을 다시 확인한 뒤에만 삭제 역할을 맡는다. 그 전에 막히면 **삭제 역할 맡기도 삭제 호출도 0회**다.
- 계획·만든 사람 태그가 서비스 기록과 다르면 삭제 역할을 맡지 않는다.
- 삭제 호출 전의 실패는 모두 「아무 일도 없었다」이고, 삭제 호출 뒤의 실패는 그대로 실행기에 넘긴다.
"""
from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from dataclasses import replace
from datetime import datetime, timedelta, timezone

import boto3
import pytest
from botocore.exceptions import ClientError
from conftest import World
from moto import mock_aws
from test_shared_claims import env as claim_env  # noqa: F401 — fixture

from server_guard import shared_claims
from server_guard.audit import AuditLog
from server_guard.executor import execute_delete
from server_guard.model import ResourceSpec
from server_guard.org_access import OrgStore
from server_guard.org_aws import OrgCloudAccount, assume_org_role
from server_guard.org_read_guard import ReadBinding
from server_guard.org_session import READS, OrgCloud
from server_guard.port import METHODS, AccessDenied, AlreadyExists, ClaimingDeletePort, CloudError, CloudTimeout, NotPermitted

ACCT, OTHER_ACCT = "1" * 12, "2" * 12
REGION = "ap-northeast-2"
PLAN, OWNER = "plan-a1", "own_5c1e77aa"
TAGS = {"env": "test", "provision-id": PLAN, "cpc-owner": OWNER}
FAR = datetime(2099, 1, 1, tzinfo=timezone.utc)


def account(org="org_alpha01", acct=ACCT, ext="link-value-alpha-0001"):
    role = f"arn:aws:iam::{acct}:role/cpc-"
    return OrgCloudAccount(org_ref=org, account_id=acct, tag_prefix="cpc-", external_id=ext, read_role_arn=role + "read",
                           delete_role_arn=role + "delete", tag_role_arn=role + "tag", template_version="org-setup-v07")


MINE = ReadBinding("member-1", "org_alpha01", 1, 1, account(), frozenset({REGION}), "org-setup-v07")
THEIRS = replace(MINE, org="org_beta002", account=account("org_beta002", OTHER_ACCT, "link-value-beta-00002"))


class Sts:
    """맡은 역할을 순서대로 남긴다. `on_delete`는 삭제 역할을 맡는 **도중**에 바깥이 바뀌는 상황을 만든다."""

    def __init__(self):
        self.calls, self.expires, self.on_delete = [], FAR, None

    def assume_role(self, **kw):
        self.calls.append(kw)
        name = kw["RoleArn"].rsplit("/", 1)[-1]
        if name.endswith("delete") and self.on_delete is not None:
            self.on_delete()
        acct = kw["RoleArn"].split(":")[4]
        return {"Credentials": {"AccessKeyId": "fake", "SecretAccessKey": "fake", "SessionToken": "fake", "Expiration": self.expires},
                "AssumedRoleUser": {"Arn": f"arn:aws:sts::{acct}:assumed-role/{name}/{kw['RoleSessionName']}"}}

    def roles(self, purpose):
        return [c for c in self.calls if c["RoleArn"].endswith(purpose)]


class RoleCloud:
    """역할 하나로 만든 클라우드. 누가 무엇을 불렀는지 `calls`에 (역할, 이름)으로 남긴다."""

    def __init__(self, inner, role, calls, hooks):
        self._inner, self._role, self._calls, self._hooks = inner, role, calls, hooks

    def __getattr__(self, name):
        target = getattr(self._inner, name)
        if not callable(target):
            return target

        def call(*args, **kwargs):
            self._calls.append((self._role, name))
            if name in self._hooks:
                self._hooks[name]()
            return target(*args, **kwargs)
        return call


class Hold:
    """저장소의 읽기 임대 대역. 연결이 바뀌었는지는 보지 않는다 — `OrgCloud`가 스스로 대조하는지 시험하려는 것이다."""

    def __init__(self, org):
        self._org = org

    def __enter__(self):
        self._org.held, self._org.holds = True, self._org.holds + 1
        return self._org.still_held

    def __exit__(self, *_exc):
        self._org.held = False
        if self._org.release_error is not None:
            raise self._org.release_error


class Org:
    """기관 하나의 시험 세계. 저장소·STS·클라우드를 모두 모의로 바꾼다."""

    def __init__(self, tags=None):
        self.w, self.sts, self.calls, self.hooks = World(), Sts(), [], {}
        self.active, self.owner, self.now = MINE, OWNER, None
        self.on_lookup, self.lookups, self.lookups_before_delete = lambda: None, 0, 0
        self.held, self.holds, self.release_error, self.still_held = False, 0, None, lambda: None
        self.hooks["delete"] = lambda: setattr(self, "lookups_before_delete", self.lookups)
        self.rid = self.group(TAGS if tags is None else tags)
        self.cloud = self.connect()

    def group(self, tags, name="app"):
        return self.w.fake.create(ResourceSpec("security_group", name, dict(tags), {}))

    def resolve_plan(self, member, org, account_id, plan_id):
        self.lookups += 1
        self.on_lookup()
        if isinstance(self.active, Exception):
            raise self.active
        asked = (member, org, account_id, plan_id) == (MINE.member, MINE.org, ACCT, PLAN)
        return self.active if asked else None

    def hold_connection(self, binding, plan_id):
        self.held_for = (binding, plan_id)
        return Hold(self)

    def connect(self, binding=MINE, **over):
        kw = dict(plan_id=PLAN, region=REGION, resolve_plan=self.resolve_plan, plan_owner=lambda org, plan: self.owner, sts=self.sts,
                  hold_connection=self.hold_connection,
                  session_name="cpc-cleanup", now=lambda: self.now or self.w.clock.now(),
                  cloud_factory=lambda s: RoleCloud(self.w.fake, s.role_arn.rsplit("-", 1)[-1], self.calls, self.hooks))
        kw.update(over)
        return OrgCloud(binding, **kw)

    def execute(self, approval="default", cloud=None, **over):
        approval = self.w.approval(self.rid) if approval == "default" else approval
        gate = {**self.w.gate(approval, self.rid), **over}
        return execute_delete(cloud=cloud or self.cloud, ledger=self.w.ledger, intents=self.w.intents, dispatch_now=self.w.clock.now, **gate)

    @property
    def deletes(self):
        return [c for c in self.calls if c[1] == "delete"]

    def assert_nothing_deleted(self, assumed=0):
        assert self.deletes == []
        assert len(self.sts.roles("delete")) == assumed
        assert self.rid in self.w.fake._resources


# ---------------------------------------------------------------- 다른 기관 연결 거부

@pytest.mark.parametrize("active", [
    THEIRS,                                                       # 저장소가 다른 기관의 연결을 돌려줬다
    replace(MINE, account=THEIRS.account),                        # 기관은 같은데 계정·역할이 다른 기관의 것
    replace(MINE, account=replace(MINE.account, external_id="link-value-other-0009")),
    replace(MINE, connection_version=2),                          # 끊고 다시 연결했다
    replace(MINE, membership_version=2),                          # 소속이 바뀌었다
    replace(MINE, member="member-2"),
    None,                                                         # 이 기관의 계획이 아니다·연결이 없다
    LookupError(f"{ACCT} link-value-alpha-0001"),                 # 읽지 못했다
])
def test_a_connection_that_is_not_the_requesters_is_refused_before_any_role(active):
    o = Org()
    o.active = active
    with pytest.raises(AccessDenied) as err:
        o.cloud.get(o.rid)
    assert o.sts.calls == [] and o.calls == []
    assert ACCT not in str(err.value) and "link-value" not in str(err.value)
    assert o.execute().status == "HELD"
    assert o.sts.calls == [] and o.calls == []


@pytest.mark.parametrize("binding", [
    replace(MINE, account=THEIRS.account), replace(MINE, org="org_beta002"), replace(MINE, regions=frozenset({"us-east-1"})),
    replace(MINE, template="org-setup-v03"), replace(MINE, connection_version=0), None,
])
def test_a_binding_that_does_not_agree_with_itself_opens_nothing(binding):
    o = Org()
    with pytest.raises(PermissionError):
        o.connect(binding)
    assert o.sts.calls == []


@pytest.mark.parametrize("plan_id", ["", "other", None, "plan-", "plan-a1\n"])
def test_a_plan_id_that_cannot_be_a_session_tag_opens_nothing(plan_id):
    o = Org()
    with pytest.raises(PermissionError):
        o.connect(plan_id=plan_id)
    assert o.sts.calls == []


def test_only_the_requesters_role_and_external_id_ever_reach_sts():
    o = Org()
    assert o.execute().status == "EXECUTED"
    assert {c["RoleArn"].split(":")[4] for c in o.sts.calls} == {ACCT}
    assert {c["ExternalId"] for c in o.sts.calls} == {MINE.account.external_id}


def test_a_result_read_while_the_connection_changed_is_dropped():
    o = Org()
    o.hooks["get"] = lambda: setattr(o, "active", replace(MINE, connection_version=2))
    with pytest.raises(AccessDenied):
        o.cloud.get(o.rid)
    assert o.calls == [("read", "get")]


def test_a_connection_replaced_after_approval_deletes_nothing():
    o = Org()
    approval = o.w.approval(o.rid)
    assert o.cloud.get(o.rid).id == o.rid                        # 승인 전 조회는 됐다
    o.active = replace(MINE, connection_version=2)
    assert o.execute(approval).status == "HELD"
    o.assert_nothing_deleted()


def test_an_approval_does_not_outlive_the_connection_it_was_given_for():
    """같은 계정을 끊고 다시 연결하면 자원과 태그는 그대로다. 새 연결로 만든 클라우드가 옛 승인을 쓰지 못해야 한다."""
    o = Org()
    old = o.w.approval(o.rid, policy_version=o.cloud.policy_version("v1"))
    o.active = replace(MINE, connection_version=2, account=replace(MINE.account, external_id="link-value-alpha-0002"))
    again = o.connect(o.active)
    r = o.execute(old, cloud=again, policy_version=again.policy_version("v1"))
    assert (r.status, r.decision.code) == ("DENIED", "policy_version_changed")
    o.assert_nothing_deleted()
    new = o.w.approval(o.rid, policy_version=again.policy_version("v1"))
    assert o.execute(new, cloud=again, policy_version=again.policy_version("v1")).status == "EXECUTED"


def test_the_policy_version_names_one_connection_without_exposing_it():
    o = Org()
    mine = o.cloud.policy_version("v1")
    assert mine == o.connect().policy_version("v1") and mine.startswith("v1+") and len(mine) == len("v1+") + 32
    assert mine != o.cloud.policy_version("v2")
    others = [replace(MINE, connection_version=2), replace(MINE, account=replace(MINE.account, external_id="link-value-alpha-0002")), THEIRS]
    assert len({mine, *(o.connect(b).policy_version("v1") for b in others)}) == 4
    wide = replace(MINE, regions=frozenset({REGION, "us-east-1"}))
    assert o.connect(wide).policy_version("v1") == mine != o.connect(wide, region="us-east-1").policy_version("v1")
    assert o.connect(replace(MINE, member="member-2", membership_version=5)).policy_version("v1") == mine   # 같은 연결이면 사람과 무관하다


def test_a_connection_cut_while_the_delete_role_is_issued_deletes_nothing():
    o = Org()
    o.sts.on_delete = lambda: setattr(o, "active", None)
    assert o.execute().status != "EXECUTED"
    o.assert_nothing_deleted(assumed=1)


# ---------------------------------------------------------------- 승인 없는 삭제 0회

def test_delete_without_the_executors_recheck_is_refused():
    o = Org()
    assert isinstance(o.cloud, ClaimingDeletePort)               # 이 약속이라야 실행기가 재확인 함수를 넘긴다
    for call in (lambda: o.cloud.delete(o.rid), lambda: o.cloud.delete(o.rid, "security_group"), lambda: o.cloud.delete(o.rid, recheck=None)):
        with pytest.raises(NotPermitted):
            call()
    assert o.sts.calls == []
    o.assert_nothing_deleted()


@pytest.mark.parametrize("change", [
    "none", "other_resource", "other_action", "stranger", "expired", "old_policy", "spent",
])
def test_no_valid_approval_means_no_delete_role_and_no_delete(change):
    o = Org()
    w, start = o.w, o.w.clock.now()
    approval = {"none": lambda: None,
                "other_resource": lambda: replace(w.approval(o.rid), resource_id="sg-0000other"),
                "other_action": lambda: w.approval(o.rid, action="stop"),
                "stranger": lambda: w.approval(o.rid, approver="someone"),
                "expired": lambda: w.approval(o.rid, issued_at=start - timedelta(hours=2), expires_at=start - timedelta(hours=1)),
                "old_policy": lambda: w.approval(o.rid, policy_version="v0"),
                "spent": lambda: w.approval(o.rid)}[change]()
    if change == "spent":
        w.ledger.spent.add(approval.request_id)
    assert o.execute(approval).status == "DENIED"
    o.assert_nothing_deleted()


def test_the_recheck_runs_before_the_delete_role_and_its_refusal_is_passed_on():
    o = Org()

    class Blocked(NotPermitted):
        pass

    def recheck(final=False):
        raise Blocked("approval_reused")
    with pytest.raises(Blocked):
        o.cloud.delete(o.rid, recheck=recheck)
    o.assert_nothing_deleted()


def test_an_approval_that_expires_while_the_delete_role_is_issued_deletes_nothing():
    o = Org()
    o.sts.on_delete = lambda: o.w.clock.advance(timedelta(hours=2))
    r = o.execute()
    assert (r.status, r.decision.code) == ("DENIED", "approval_expired")
    o.assert_nothing_deleted(assumed=1)


def test_a_resource_kept_while_the_delete_role_is_issued_is_not_deleted():
    o = Org()
    o.sts.on_delete = lambda: o.w.fake._resources[o.rid].tags.update(keep="true")
    r = o.execute()
    assert (r.status, r.decision.code) == ("DENIED", "kept_by_owner")
    o.assert_nothing_deleted(assumed=1)


def test_the_last_check_before_the_delete_is_the_clock_only_one():
    o, order = Org(), []
    o.hooks["delete"] = lambda: order.append("delete")
    o.sts.on_delete = lambda: order.append("role")
    o.cloud.delete(o.rid, recheck=lambda final=False: order.append("final" if final else "recheck"))
    assert order == ["recheck", "role", "recheck", "final", "delete"]


def test_one_approval_deletes_once_with_one_narrow_role():
    o = Org()
    approval = o.w.approval(o.rid)
    assert o.execute(approval).status == "EXECUTED"
    assert o.rid not in o.w.fake._resources and o.deletes == [("delete", "delete")]
    assert {name for role, name in o.calls if role == "delete"} == {"delete"}     # 조회는 모두 읽기 역할
    issued, = o.sts.roles("delete")
    assert {t["Key"]: t["Value"] for t in issued["Tags"]} == {"provision-id": PLAN, "cpc-owner": OWNER}
    assert issued["DurationSeconds"] == 900
    assert all("Tags" not in c for c in o.sts.roles("read"))
    assert o.execute(approval).status == "DENIED"
    assert len(o.deletes) == len(o.sts.roles("delete")) == 1


def test_every_write_of_the_port_other_than_delete_is_refused():
    o = Org()
    assert READS < set(METHODS) | {"read_protection", "access_events", "stop_events", "attach_events", "recycle_bin_rules",
                                   "security_group_users", "delete_calls"}
    writes = set(METHODS) - READS - {"delete"}
    assert writes >= {"stop", "start", "set_tag", "create", "create_snapshot", "start_restore_check", "set_log_retention",
                      "restore_check_status", "db_restore_check_status"}   # 끝난 복원 검사의 임시 자원을 지우는 조회다
    for name in sorted(writes):
        with pytest.raises(NotPermitted):
            getattr(o.cloud, name)("x", 14)
    with pytest.raises(AttributeError):
        o.cloud.ec2                                               # 안쪽 클라이언트를 꺼내 우회할 수 없다
    assert o.sts.calls == [] and o.calls == []


# ---------------------------------------------------------------- 계획·만든 사람 대조

@pytest.mark.parametrize("tags", [
    {**TAGS, "cpc-owner": "own_other001"}, {**TAGS, "provision-id": "plan-b2"}, {k: v for k, v in TAGS.items() if k != "cpc-owner"},
    {k: v for k, v in TAGS.items() if k != "provision-id"}, {**TAGS, "cpc-owner": OWNER.upper()}, {**TAGS, "cpc-owner": OWNER + " "},
])
def test_a_resource_whose_tags_differ_from_the_service_record_is_not_deleted(tags):
    o = Org(tags)
    assert o.execute().status == "DENIED"
    o.assert_nothing_deleted()


@pytest.mark.parametrize("owner", ["own_other001", "", None, LookupError("x")])
def test_an_owner_the_service_cannot_confirm_deletes_nothing(owner):
    o = Org()

    def plan_owner(org, plan):
        assert (org, plan) == (MINE.org, PLAN)
        if isinstance(owner, Exception):
            raise owner
        return owner
    assert o.execute(cloud=o.connect(plan_owner=plan_owner)).status == "DENIED"
    o.assert_nothing_deleted()


@pytest.mark.parametrize("owner", [None, ""])
def test_an_unknown_owner_does_not_match_a_missing_owner_tag(owner):
    o = Org({**TAGS, "cpc-owner": owner} if owner is not None else {k: v for k, v in TAGS.items() if k != "cpc-owner"})
    assert o.execute(cloud=o.connect(plan_owner=lambda org, plan: owner)).status == "DENIED"
    o.assert_nothing_deleted()


@pytest.mark.parametrize("key", ["cpc-owner", "provision-id"])
def test_a_tag_changed_while_the_delete_role_is_issued_deletes_nothing(key):
    o = Org()
    o.sts.on_delete = lambda: o.w.fake._resources[o.rid].tags.update({key: "changed"})
    assert o.execute().status == "DENIED"
    o.assert_nothing_deleted(assumed=1)


# ---------------------------------------------------------------- 실패의 뜻과 세션 수명

@pytest.mark.parametrize("error", [
    ClientError({"Error": {"Code": "AccessDenied", "Message": f"{ACCT} link-value-alpha-0001"}}, "AssumeRole"),
    ClientError({"Error": {"Code": "ExpiredTokenException", "Message": "x"}}, "AssumeRole"), RuntimeError(ACCT), CloudTimeout("x"),
])
def test_a_failure_before_the_delete_call_leaves_the_approval_usable(error):
    o = Org()
    approval = o.w.approval(o.rid)

    def fail():
        raise error
    o.sts.on_delete = fail
    r = o.execute(approval)
    assert r.status == "DENIED"                                   # 결과 불명(UNKNOWN)이 아니다 — 삭제를 부르지 않았다
    o.assert_nothing_deleted(assumed=1)
    o.sts.on_delete = None
    assert o.execute(approval).status == "EXECUTED"


def test_a_refusal_message_never_carries_the_account_or_the_external_id():
    o = Org()

    def fail():
        raise RuntimeError(f"{ACCT} link-value-alpha-0001")
    o.sts.on_delete = fail
    with pytest.raises(NotPermitted) as err:
        o.cloud.delete(o.rid, recheck=lambda final=False: None)
    assert ACCT not in str(err.value) and "link-value" not in str(err.value) and err.value.__cause__ is None
    assert ACCT not in repr(o.cloud) and "link-value" not in repr(o.cloud)


def test_a_lost_delete_response_stays_unknown():
    o = Org()

    def lost():
        raise CloudTimeout("read_timeout")
    o.hooks["delete"] = lost
    assert o.execute().status == "UNKNOWN"
    assert o.deletes == [("delete", "delete")]


def _with_response(response):
    error = RuntimeError("odd")
    error.response = response
    return error


@pytest.mark.parametrize("error,request_id", [
    (ClientError({"Error": {"Code": "InternalError", "Message": ACCT}, "ResponseMetadata": {"RequestId": "aws-req-1"}}, "DeleteSecurityGroup"), "aws-req-1"),
    (RuntimeError(ACCT), None), (AlreadyExists("x"), None),
    (_with_response(None), None), (_with_response({"ResponseMetadata": None}), None), (_with_response("text"), None), (_with_response({}), None),
    (_with_response({"ResponseMetadata": {"RequestId": 7}}), None),
])
def test_a_delete_error_the_executor_does_not_know_is_recorded_as_unknown(error, request_id):
    o, audit = Org(), AuditLog(World().clock.now)

    def fail():
        raise error
    o.hooks["delete"] = fail
    assert o.execute(audit=audit).status == "UNKNOWN"
    assert [e["event"] for e in audit.entries].count("unknown") == 1
    assert o.w.intents.entry(f"req-{o.rid}").get("provider_request_id") == request_id
    assert ACCT not in str(audit.entries)
    assert len(o.deletes) == 1


def test_a_resource_that_was_already_gone_counts_as_deleted():
    o = Org()
    o.hooks["delete"] = lambda: o.w.fake._resources.pop(o.rid)
    assert o.execute().status == "EXECUTED"                      # 삭제 호출은 「없음」을 돌려줬고 다시 읽어도 없다
    assert len(o.deletes) == 1


@pytest.mark.parametrize("error,kind", [(CloudTimeout("x"), CloudTimeout), (RuntimeError(ACCT), AccessDenied)])
def test_a_read_failure_is_a_cloud_error_the_gate_holds_on(error, kind):
    o = Org()

    def fail():
        raise error
    o.hooks["get"] = fail
    with pytest.raises(kind) as err:
        o.cloud.get(o.rid)
    assert isinstance(err.value, CloudError) and ACCT not in str(err.value)
    assert o.execute().status == "HELD"
    o.assert_nothing_deleted()


def test_the_read_role_is_reused_until_it_expires_and_never_used_after():
    o = Org()
    o.now = FAR - timedelta(hours=1)
    o.cloud.get(o.rid)
    o.cloud.list_inventory(["security_group"])
    assert len(o.sts.calls) == 1
    o.now, o.sts.expires = FAR, FAR + timedelta(hours=1)
    o.cloud.get(o.rid)
    assert len(o.sts.calls) == 2


def test_an_already_expired_delete_role_is_not_used():
    o = Org()
    o.now = FAR + timedelta(hours=1)
    o.sts.expires = FAR + timedelta(hours=2)
    o.cloud.get(o.rid)
    o.sts.on_delete = lambda: setattr(o.sts, "expires", FAR)
    with pytest.raises(NotPermitted):
        o.cloud.delete(o.rid, recheck=lambda final=False: None)
    o.assert_nothing_deleted(assumed=1)


# ---------------------------------------------------------------- 공용 선점·실제 어댑터와 함께

def test_a_freeze_while_the_delete_role_is_issued_stops_the_delete(claim_env):  # noqa: F811
    o, claims = Org(), shared_claims.open_checked(claim_env)
    guarded = shared_claims.guard_entry(o.cloud, claims, f"aws/{REGION}")
    frozen = []
    o.sts.on_delete = lambda: frozen.append(claims.freeze_for_cutover(1, 0))
    assert o.execute(cloud=guarded).status != "EXECUTED"
    assert frozen == [True]
    o.assert_nothing_deleted(assumed=1)


def test_a_freeze_during_the_last_connection_lookup_stops_the_delete(claim_env):  # noqa: F811
    """어느 연결 조회 도중에 동결되든, 동결 뒤에는 삭제를 부르지 않는다."""
    probe = Org()
    lookups = []
    probe.on_lookup = lambda: lookups.append(1)
    assert probe.execute().status == "EXECUTED"
    before_delete = probe.lookups_before_delete
    claims = shared_claims.open_checked(claim_env)
    o, seen, frozen = Org(), [], []

    def lookup():
        seen.append(1)
        if len(seen) == before_delete:
            frozen.append(claims.freeze_for_cutover(1, 0))
    o.on_lookup = lookup
    assert o.execute(cloud=shared_claims.guard_entry(o.cloud, claims, f"aws/{REGION}")).status != "EXECUTED"
    assert frozen == [True] and o.deletes == []


def test_the_connection_is_held_from_the_last_checks_until_the_delete_returns():
    o, seen = Org(), []
    o.hooks["delete"] = lambda: seen.append(("delete", o.held))
    o.still_held = lambda: seen.append(("still held", o.held))
    o.cloud.delete(o.rid, recheck=lambda final=False: seen.append((f"recheck final={final}", o.held)))
    assert seen == [("recheck final=False", False), ("recheck final=False", True), ("still held", True), ("recheck final=True", True), ("delete", True)]
    assert o.holds == 1 and not o.held and o.held_for == (MINE, PLAN)


@pytest.mark.parametrize("error", [PermissionError("inactive binding"), sqlite3.OperationalError("database is locked")])
def test_a_connection_that_cannot_be_held_deletes_nothing(error):
    o = Org()

    @contextmanager
    def refuse(_binding, _plan):
        raise error
        yield
    result = o.execute(cloud=o.connect(hold_connection=refuse))
    assert result.status == "DENIED"
    o.assert_nothing_deleted(assumed=1)
    assert o.execute().status == "EXECUTED"                       # 승인은 쓰이지 않았다


def _lost():
    raise ConnectionResetError("lock connection is gone")


@pytest.mark.parametrize("still_held", [_lost, None])
def test_a_hold_that_was_lost_or_cannot_be_checked_deletes_nothing(still_held):
    o = Org()
    o.still_held = still_held
    assert o.execute().status == "DENIED"
    o.assert_nothing_deleted(assumed=1)
    o.still_held = lambda: None
    assert o.execute().status == "EXECUTED"                       # 승인은 쓰이지 않았다


def test_a_freeze_while_the_hold_is_checked_is_still_seen(claim_env):  # noqa: F811
    """연결을 확인하는 DB 조회도 시간이 걸린다. 그 사이의 동결을 놓치지 않게 공용 선점은 그 뒤에 한 번 더 본다."""
    o, claims = Org(), shared_claims.open_checked(claim_env)
    o.still_held = lambda: claims.freeze_for_cutover(1, 0)
    assert o.execute(cloud=shared_claims.ClaimingCloud(o.cloud, claims, "aws/org")).status != "EXECUTED"
    o.assert_nothing_deleted(assumed=1)


def test_a_refusal_while_the_connection_is_held_lets_go_of_it():
    o = Org()

    def recheck(final=False):
        if final:
            raise NotPermitted("expired")
    with pytest.raises(NotPermitted, match="expired"):
        o.cloud.delete(o.rid, recheck=recheck)
    assert o.holds == 1 and not o.held and o.deletes == []


@pytest.mark.parametrize("lost, status", [(False, "EXECUTED"), (True, "UNKNOWN")])
def test_failing_to_let_go_of_the_connection_does_not_change_the_result(lost, status):
    """삭제가 끝난 뒤의 실패다. 「아무 일도 없었다」로 옮기면 이미 쓴 승인이 되살아난다."""
    o = Org()
    o.release_error = sqlite3.OperationalError("disk I/O error")
    if lost:
        def lose():
            raise CloudTimeout("lost")
        o.hooks["delete"] = lose
    assert o.execute().status == status
    assert len(o.deletes) == 1


def test_disconnecting_during_the_last_claim_check_waits_for_the_delete(claim_env, tmp_path, monkeypatch):  # noqa: F811
    """실제 연결 저장소와 공용 선점을 함께 쓴다. 마지막 선점 확인 도중의 연결 해제는 삭제가 끝날 때까지 저장되지 않는다."""
    claims = shared_claims.open_checked(claim_env)
    store = OrgStore(tmp_path / "org.db", timeout=0.2)
    store.init()
    store.connect(MINE.org, ACCT, "cpc-", MINE.account.external_id, MINE.template, REGION)
    store.set_member(MINE.org, MINE.member, "member", True)
    store.add_plan(MINE.org, PLAN)
    o, tried = Org(), []
    cloud = o.connect(resolve_plan=store.binding, hold_connection=lambda b, plan: store.lease(b, plan, lambda: True))
    ensure = claims.ensure_current

    def disconnect_first(*args):
        if len(o.sts.roles("delete")) == 1:
            with pytest.raises(sqlite3.OperationalError):
                store.disconnect(MINE.org)
            tried.append(len(o.deletes))
        return ensure(*args)
    monkeypatch.setattr(claims, "ensure_current", disconnect_first)
    assert o.execute(cloud=shared_claims.ClaimingCloud(cloud, claims, "aws/org")).status == "EXECUTED"
    assert tried == [0, 0] and len(o.deletes) == 1
    store.disconnect(MINE.org)                                     # 삭제가 끝나면 끊을 수 있고, 그 뒤로는 읽지도 못한다
    with pytest.raises(AccessDenied):
        cloud.get(o.rid)


def test_the_shared_claim_lets_one_approved_delete_through(claim_env):  # noqa: F811
    o, claims = Org(), shared_claims.open_checked(claim_env)
    assert o.execute(cloud=shared_claims.guard_entry(o.cloud, claims, f"aws/{REGION}")).status == "EXECUTED"
    assert len(o.deletes) == 1 and claims.status()["claims"] == 1 and claims.status()["inflight"] == []


def test_the_default_adapter_deletes_through_the_two_roles(monkeypatch):
    """모의 AWS(moto): 권한 정책은 평가하지 않는다 — 두 역할의 세션이 실제 어댑터에 꽂히는지만 본다."""
    for key in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN"):
        monkeypatch.setenv(key, "testing")
    for key in ("AWS_CONFIG_FILE", "AWS_SHARED_CREDENTIALS_FILE"):
        monkeypatch.setenv(key, "/nonexistent")
    with mock_aws():
        o = Org()
        o.sts = boto3.client("sts", region_name=REGION)
        inside = assume_org_role(MINE.account, "read", sts=o.sts, session_name="seed", region=REGION).session.client("ec2")
        vpc = inside.create_vpc(CidrBlock="10.0.0.0/16")["Vpc"]["VpcId"]
        o.rid = inside.create_security_group(GroupName="app", Description="x", VpcId=vpc, TagSpecifications=[
            {"ResourceType": "security-group", "Tags": [{"Key": k, "Value": v} for k, v in TAGS.items()]}])["GroupId"]
        w, binding = o.w, dict(plan_id=PLAN, region=REGION, resolve_plan=o.resolve_plan, plan_owner=lambda org, plan: OWNER,
                                hold_connection=o.hold_connection)
        cloud = OrgCloud(MINE, sts=o.sts, session_name="cpc-cleanup", **binding)
        assert o.execute(w.approval(o.rid), cloud=cloud).status == "EXECUTED"
        assert o.rid not in {g["GroupId"] for g in inside.describe_security_groups()["SecurityGroups"]}
