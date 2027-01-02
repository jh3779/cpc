"""백업 선택 스택의 연결(`org_backup`). 실제 템플릿 JSON으로 만든 역할과 moto의 네트워크로 본다. AWS가 같은 모양으로 돌려주는지는 ⬜."""
from __future__ import annotations

import contextlib
import copy
import json

import boto3
import pytest
from botocore.exceptions import ClientError
from moto import mock_aws
from test_org_aws_check import ACCT, BROKER, EXT, PREFIX, FakeIam, FakeSts, _account, _resolve
from test_org_deploy_role import allowed

from server_guard import org_aws
from server_guard.org_aws import OrgAwsError, ServiceIdentityError
from server_guard.org_backup import (CHECK_OWNER, CHECK_PLAN, RUN_ID, TEMPLATES, BackupStackCheck, OrgBackupStack, assume_backup_role,
                                     check_backup_stack)
from server_guard.source_compare import compared_source

SUBNET, GROUP, RUN = "subnet-0a1b2c3d", "sg-0a1b2c3d", "0" * 32
PLAN, OWNER = "plan-web-1", "own_12345678"
CALL = {"session_name": "check-1", "region": "ap-northeast-2"}
POLICY_DIR = TEMPLATES["org-backup-v01"].parent


def _stack(**over):
    return OrgBackupStack(**{"account": _account(), "subnet_id": SUBNET, "security_group_id": GROUP} | over)


def _params(subnet=SUBNET, group=GROUP):
    return {"TagPrefix": PREFIX, "ExternalId": EXT, "BrokerPrincipalArn": BROKER, "AWS::AccountId": ACCT, "CheckerSubnet": subnet, "CheckerSecurityGroup": group}


def _deployed(params):
    """템플릿을 만든 뒤 IAM이 돌려줄 역할과 인라인 정책."""
    template = json.loads(TEMPLATES["org-backup-v01"].read_text(encoding="utf-8"))
    roles, inline = {}, {}
    for rid in ("BackupRole", "CheckRole"):
        props = template["Resources"][rid]["Properties"]
        name, trust, (policy,) = _resolve(props["RoleName"], params), _resolve(props["AssumeRolePolicyDocument"], params), props["Policies"]
        roles[name] = {"RoleName": name, "Arn": f"arn:aws:iam::{ACCT}:role/{name}", "Tags": _resolve(props["Tags"], params),
                       "AssumeRolePolicyDocument": json.loads(trust) if isinstance(trust, str) else trust}
        inline[name] = {policy["PolicyName"]: json.loads(_resolve(policy["PolicyDocument"], params))}
    return roles, inline


class World:
    def __init__(self) -> None:
        self.ec2 = boto3.client("ec2", region_name="ap-northeast-2")
        vpc = self.ec2.create_vpc(CidrBlock="10.255.255.0/28")["Vpc"]["VpcId"]
        self.vpc = vpc
        self.dns(support=False, hostnames=False)
        self.subnet = self.ec2.create_subnet(VpcId=vpc, CidrBlock="10.255.255.0/28")["Subnet"]["SubnetId"]
        self.group = self.ec2.create_security_group(GroupName="checker", Description="x", VpcId=vpc)["GroupId"]
        self.ec2.revoke_security_group_egress(GroupId=self.group, IpPermissions=[{"IpProtocol": "-1", "IpRanges": [{"CidrIp": "0.0.0.0/0"}]}])
        self.ec2.authorize_security_group_egress(GroupId=self.group, IpPermissions=[{"IpProtocol": "-1", "IpRanges": [{"CidrIp": "127.0.0.1/32"}]}])
        self.roles, self.inline = _deployed(_params(self.subnet, self.group))
        self.sts, self.iam_options = FakeSts(), {}

    def dns(self, **values):
        for name, on in values.items():
            self.ec2.modify_vpc_attribute(VpcId=self.vpc, **{f"EnableDns{name.title()}": {"Value": on}})

    def check(self, **over):
        self.iam = FakeIam(self.roles, inline=self.inline, **self.iam_options)
        stack = _stack(**{"subnet_id": self.subnet, "security_group_id": self.group} | over)
        return check_backup_stack(stack, sts=self.sts, broker_principal_arn=BROKER, client=lambda s, name: {"iam": self.iam, "ec2": self.ec2}[name], **CALL)

    def codes(self, **over):
        result = self.check(**over)
        assert not result.ok and {f.code for f in result.findings} <= org_aws.CHECK_CODES
        assert not any(secret in f.detail for f in result.findings for secret in (ACCT, EXT, BROKER))
        return {(f.code, f.purpose) for f in result.findings}


@pytest.fixture
def world():
    with mock_aws():
        yield World()


# ---- 세션 ----
def test_each_session_is_bound_to_one_plan_and_owner():
    sts = FakeSts()
    assume_backup_role(_stack(), "backup", plan_id=PLAN, owner_ref=OWNER, sts=sts, **CALL)
    assume_backup_role(_stack(), "check", plan_id=PLAN, owner_ref=OWNER, run_id=RUN, sts=sts, **CALL)
    backup, check = sts.calls
    assert [c["RoleArn"].rsplit("/")[-1] for c in sts.calls] == ["cpc-backup", "cpc-check"] and backup["ExternalId"] == EXT
    both = [{"Key": "provision-id", "Value": PLAN}, {"Key": "cpc-owner", "Value": OWNER}]
    assert backup["Tags"] == both and check["Tags"] == [*both, {"Key": "check-run", "Value": RUN}]


@pytest.mark.parametrize("purpose, change", [("delete", {}), ("read", {}), ("check", {"plan_id": "x"}), ("check", {"plan_id": None}), ("check", {"owner_ref": "a@b.example"}),
                                             ("backup", {"owner_ref": None}), ("backup", {"run_id": RUN}), ("check", {"run_id": "compare-1"}), ("check", {"run_id": ""}),
                                             ("check", {"session_name": "a@b"}), ("check", {"duration_seconds": 60})])
def test_a_wrong_request_never_reaches_sts(purpose, change):
    sts = FakeSts()
    with pytest.raises(OrgAwsError):
        assume_backup_role(_stack(), purpose, **{"plan_id": PLAN, "owner_ref": OWNER, "sts": sts, **CALL} | change)
    assert sts.calls == []


def test_the_run_id_is_the_one_the_comparison_accepts():
    """같은 번호가 세션 태그와 차단 태그에 들어가야 역할이 태그를 지울 수 있다."""
    for value in (RUN, "A" * 32, "a" * 31, "a" * 32 + "\n", ""):
        try:
            with compared_source(None, None, _Busy(), None, run_id=value, volume_id="v", backup_id="b", account="a", region="r", now=None):
                accepted = True
        except ValueError:
            accepted = False
        assert accepted is bool(RUN_ID.fullmatch(value)), repr(value)


class _Busy:
    """다른 대조가 잠금을 쥐고 있다 — 번호 검사만 지나고 아무것도 부르지 않는다."""

    def dispatch_lease(self, name):
        return contextlib.nullcontext(False)


@pytest.mark.parametrize("change", [{"subnet_id": "subnet-*"}, {"subnet_id": GROUP}, {"security_group_id": ""}, {"security_group_id": None}, {"template_version": "org-backup-v00"},
                                    {"account": None}])
def test_a_stack_record_with_a_wrong_shape_is_not_made(change):
    with pytest.raises(OrgAwsError):
        _stack(**change)


# ---- 스택 점검 ----
def test_a_stack_made_from_the_template_passes(world):
    result = world.check()
    assert result.ok and result.findings == ()
    (call,) = world.sts.calls
    assert call["RoleArn"].endswith("cpc-check") and [t["Value"] for t in call["Tags"]] == [CHECK_PLAN, CHECK_OWNER]


def test_the_check_role_may_make_every_call_the_check_makes(world):
    world.check()
    (policy,) = world.inline["cpc-check"].values()
    ctx = {"aws:PrincipalTag/provision-id": CHECK_PLAN, "aws:PrincipalTag/cpc-owner": CHECK_OWNER}
    calls = {("iam:" + "".join(w.title() for w in op.split("_")), role) for op, role in world.iam.op_calls} | {("iam:GetRole", r) for r in world.iam.calls}
    assert len(calls) == 8
    assert all(allowed(policy, action, f"arn:aws:iam::{ACCT}:role/{role}", ctx) for action, role in calls)
    assert not any(allowed(policy, action, f"arn:aws:iam::{ACCT}:role/{other}", ctx) for action, _ in calls for other in ("cpc-read", "cpc-delete", "admin"))
    assert all(allowed(policy, a, "*", ctx) for a in ("ec2:DescribeSubnets", "ec2:DescribeSecurityGroups", "ec2:DescribeVpcAttribute"))


def test_the_check_session_cannot_change_what_another_plan_owns(world):
    """원본·백업(계획과 소유자 태그), 임시 자원(`check-of-`), 태그 없는 자원에 대해 정책이 허용하는 쓰기를 모두 물어본다."""
    (policy,) = world.inline["cpc-check"].values()
    writes = {a for st in policy["Statement"] if st["Effect"] == "Allow" for a in ([st["Action"]] if isinstance(st["Action"], str) else st["Action"])
              if a.startswith("ec2:") and not a.startswith(("ec2:Describe", "ec2:List"))}
    assert {"ec2:DeleteVolume", "ec2:DeleteTags", "ec2:TerminateInstances", "ec2:RestoreVolumeFromRecycleBin"} <= writes
    owned = {"env": "test", "provision-id": PLAN, "cpc-owner": OWNER, "delete-lock": f"compare-{RUN}"}
    temporary = {"env": "test", "purpose": "restore-check", "provision-id": f"check-of-{PLAN}"}
    resources = (f"arn:aws:ec2:ap-northeast-2:{ACCT}:volume/vol-1", f"arn:aws:ec2:ap-northeast-2:{ACCT}:instance/i-1", "arn:aws:ec2:ap-northeast-2::snapshot/snap-1")

    def reachable(tags, plan, owner):
        ctx = {"aws:PrincipalTag/provision-id": plan, "aws:PrincipalTag/cpc-owner": owner, "aws:PrincipalTag/check-run": RUN, "aws:TagKeys": ["delete-lock"],
               **{f"aws:ResourceTag/{k}": v for k, v in tags.items()}}
        return {a for a in writes for r in resources if allowed(policy, a, r, ctx)}
    for tags in (owned, temporary, {}):
        assert reachable(tags, CHECK_PLAN, CHECK_OWNER) == set()
    assert "ec2:DeleteTags" in reachable(owned, PLAN, OWNER) and "ec2:DeleteVolume" in reachable(temporary, PLAN, OWNER)      # 같은 물음이 그 계획의 세션에는 열린다


@pytest.mark.parametrize("role", ["backup", "check"])
def test_any_change_to_a_role_is_found(world, role):
    name = f"cpc-{role}"
    before, inline = copy.deepcopy(world.roles), copy.deepcopy(world.inline)

    def broken(change):
        world.roles, world.inline = copy.deepcopy(before), copy.deepcopy(inline)
        change()
        return world.codes()

    def statement():
        return world.roles[name]["AssumeRolePolicyDocument"]["Statement"][0]
    assert broken(lambda: statement()["Condition"].pop("StringLike")) == {("trust_mismatch", role)}
    assert broken(lambda: statement().update(Principal={"AWS": "*"})) == {("trust_mismatch", role)}
    assert broken(lambda: world.roles[name].update(Tags=[])) == {("version_tag_missing", role)}
    assert broken(lambda: world.roles[name].update(Tags=[{"Key": "cpc-template-version", "Value": "org-backup-v99"}])) == {("version_mismatch", role)}
    assert broken(lambda: world.roles[name].update(Arn=f"arn:aws:iam::{ACCT}:role/x/{name}")) == {("role_arn_mismatch", role)}
    assert broken(lambda: world.roles[name].pop("AssumeRolePolicyDocument")) == {("role_shape_unexpected", role)}
    assert broken(lambda: next(iter(world.inline[name].values()))["Statement"].pop()) == {("policy_mismatch", role)}
    assert broken(lambda: world.inline[name].update(extra={})) == {("policy_inline_mismatch", role)}
    assert broken(lambda: world.roles.pop(name)) == {("role_missing", role)}
    world.roles, world.inline = before, inline
    world.iam_options = {"attached": {name: [{"PolicyName": "Admin"}]}}
    assert world.codes() == {("policy_attached", role)}
    world.iam_options = {"op_errors": {("list_role_policies", name): ClientError({"Error": {"Code": "AccessDenied", "Message": EXT}}, "op")}}
    assert world.codes() == {("read_denied", role)}


def test_a_policy_written_for_another_network_is_found(world):
    """검사 역할의 정책에는 서브넷과 보안 그룹 ID가 들어 있다. 기록한 네트워크와 다르면 임시 서버를 만들 수 없다."""
    world.inline = _deployed(_params("subnet-0fffffff", world.group))[1]
    assert world.codes() == {("policy_mismatch", "check")}


def test_an_open_or_missing_network_is_found(world):
    world.ec2.authorize_security_group_egress(GroupId=world.group, IpPermissions=[{"IpProtocol": "tcp", "FromPort": 443, "ToPort": 443, "IpRanges": [{"CidrIp": "0.0.0.0/0"}]}])
    assert world.codes() == {("network_open", None)}
    assert ("network_missing", None) in world.codes(subnet_id=SUBNET)


def test_a_subnet_that_gives_public_addresses_or_sits_elsewhere_is_found(world):
    world.ec2.modify_subnet_attribute(SubnetId=world.subnet, MapPublicIpOnLaunch={"Value": True})
    assert world.codes() == {("network_open", None)}
    vpc = world.ec2.create_vpc(CidrBlock="10.9.0.0/28")["Vpc"]["VpcId"]
    other = world.ec2.create_subnet(VpcId=vpc, CidrBlock="10.9.0.0/28")["Subnet"]["SubnetId"]
    world.roles, world.inline = _deployed(_params(other, world.group))
    assert world.codes(subnet_id=other) == {("network_open", None)}


@pytest.mark.parametrize("name", ["support", "hostnames"])
def test_a_network_with_dns_turned_on_is_found(world, name):
    """AWS의 기본 DNS로 가는 질의는 보안 그룹이 막지 못한다."""
    world.dns(**{name: True})
    assert world.codes() == {("network_open", None)}


@pytest.mark.parametrize("answer", [{}, {"EnableDnsSupport": {}}, ClientError({"Error": {"Code": "UnauthorizedOperation", "Message": EXT}}, "op")])
def test_dns_settings_that_cannot_be_read_are_not_a_pass(world, answer):
    def unread(**_kw):
        if isinstance(answer, Exception):
            raise answer
        return answer
    world.ec2.describe_vpc_attribute = unread
    assert world.codes() == {("network_unreadable", None)}


def test_an_unreadable_network_is_not_a_pass(world):
    world.ec2 = type("Ec2", (), {"describe_subnets": lambda self, **kw: {}})()
    assert world.codes(subnet_id=world.subnet) == {("network_unreadable", None)}


def test_a_refused_role_and_a_service_failure_are_told_apart(world):
    world.sts = FakeSts(error="AccessDenied")
    result = world.check()
    assert not result.ok and [f.code for f in result.findings] == ["assume_failed"] and world.iam.calls == []
    world.sts = FakeSts(error="ExpiredToken")
    with pytest.raises(ServiceIdentityError):
        world.check()


@pytest.mark.parametrize("broker", ["*", f"arn:aws:iam::{ACCT}:root", None])
def test_a_wide_broker_is_refused_before_any_call(broker):
    sts = FakeSts()
    with pytest.raises(OrgAwsError):
        check_backup_stack(_stack(), sts=sts, broker_principal_arn=broker, **CALL)
    assert sts.calls == []


def test_no_findings_is_not_enough_when_something_was_not_examined():
    everything = ("backup", "check", "network")
    assert BackupStackCheck((), everything).ok
    assert not any(BackupStackCheck((), tuple(c for c in everything if c != skipped)).ok for skipped in everything)


# ---- 브로커 정책 ----
def _broker():
    text = (POLICY_DIR / "IAM정책-서비스브로커-기관백업-v01.json").read_text(encoding="utf-8")
    for blank, value in (("<접두어>", PREFIX), ("<기관 계정>", ACCT), ("<계획 ID>", PLAN)):
        assert blank in text
        text = text.replace(blank, value)
    assert "<" not in text
    return json.loads(text)


def test_the_broker_policy_and_the_trust_accept_what_the_product_sends(world):
    world.check()
    assume_backup_role(_stack(), "backup", plan_id=PLAN, owner_ref=OWNER, sts=world.sts, **CALL)
    assume_backup_role(_stack(), "check", plan_id=PLAN, owner_ref=OWNER, run_id=RUN, sts=world.sts, **CALL)
    for call in world.sts.calls:
        tags = {t["Key"]: t["Value"] for t in call["Tags"]}
        ctx = {**{f"aws:RequestTag/{k}": v for k, v in tags.items()}, "aws:TagKeys": list(tags), "sts:ExternalId": call["ExternalId"]}
        trust = world.roles[call["RoleArn"].rsplit("/")[-1]]["AssumeRolePolicyDocument"]
        assert all(st["Principal"] == {"AWS": BROKER} for st in trust["Statement"])     # `allowed`는 누가 맡는지를 보지 않는다
        for action in ("sts:AssumeRole", "sts:TagSession", "sts:SetSourceIdentity"):
            assert allowed(_broker(), action, call["RoleArn"], ctx), action
            assert allowed({"Statement": [{**st, "Resource": "*"} for st in trust["Statement"]]}, action, "*", ctx), action


def test_the_broker_reaches_only_the_two_roles_and_one_plan():
    good = {"aws:RequestTag/provision-id": PLAN, "aws:RequestTag/cpc-owner": OWNER, "aws:TagKeys": ["provision-id", "cpc-owner"]}
    for purpose in ("read", "delete", "tag", "deploy", "server"):
        assert not any(allowed(_broker(), a, f"arn:aws:iam::{ACCT}:role/cpc-{purpose}", good) for a in ("sts:AssumeRole", "sts:TagSession", "sts:SetSourceIdentity"))
    arn = f"arn:aws:iam::{ACCT}:role/cpc-check"
    for bad in ({**good, "aws:RequestTag/provision-id": "plan-other"}, {k: v for k, v in good.items() if k != "aws:RequestTag/cpc-owner"}, {**good, "aws:TagKeys": [*good["aws:TagKeys"], "env"]}):
        assert not allowed(_broker(), "sts:TagSession", arn, bad)
