"""D-101 ④ 보안 그룹 삭제 게이트 — 쓰는 네트워크 인터페이스(서버) 0, 다른 그룹의 참조 규칙 0일 때만 열리고, 확인하지 못하면 보류한다.
승인·범위·감사는 다른 종류와 같다(`evaluate_delete`의 앞부분). 종류별 조건만 여기서 본다."""
from datetime import datetime, timedelta, timezone

import pytest
from botocore.exceptions import ClientError, EndpointConnectionError
from moto import mock_aws

from server_guard.executor import execute_delete
from server_guard.gate import Verdict, evaluate_delete
from server_guard.model import ResourceSpec
from server_guard.port import AccessDenied, CloudUnavailable, NotFound

from conftest import World


def run(w, approval, rid):
    return evaluate_delete(cloud=w.cloud, ledger=w.ledger, **w.gate(approval, rid))


def sg(w, name="app", tags=None):
    return w.fake.create(ResourceSpec("security_group", name, {"env": "test"} if tags is None else tags, {}))


def test_unused_security_group_in_scope_is_allowed():
    w = World()
    g = sg(w)
    d = run(w, w.approval(g), g)
    assert (d.verdict, d.code) == (Verdict.ALLOW, "ok")


def test_security_group_used_by_a_server_is_held_with_the_server_named():
    w = World()
    g = sg(w)
    iid = w.fake.add_instance(tags={"env": "test"})
    w.fake._resources[iid].security_group_ids = [g]
    d = run(w, w.approval(g), g)
    assert (d.verdict, d.code, d.reasons) == (Verdict.HOLD, "security_group_in_use", (f"security_group_in_use:server:{iid}",))


def test_security_group_referenced_by_another_groups_rule_is_held():
    w = World()
    g, other = sg(w, "a"), sg(w, "b")
    w.fake.add_sg_rule_reference(other, g)
    d = run(w, w.approval(g), g)
    assert (d.verdict, d.code, d.reasons) == (Verdict.HOLD, "security_group_in_use", (f"security_group_in_use:rule:{other}",))
    assert run(w, w.approval(other), other).verdict is Verdict.ALLOW          # 참조하는 쪽은 지워도 된다(참조당하는 쪽만 막는다)


def test_a_group_that_references_itself_is_not_held_by_its_own_rule():
    w = World()
    g = sg(w)
    w.fake.add_sg_rule_reference(g, g)
    assert run(w, w.approval(g), g).verdict is Verdict.ALLOW


def test_out_of_scope_security_group_is_denied_and_default_checks_still_apply():
    w = World()
    g = sg(w, tags={"env": "keep"})
    assert run(w, w.approval(g), g).code == "out_of_scope"
    assert run(w, None, g).code == "no_approval"


@pytest.mark.parametrize("failure", ["denied", "unavailable", "unexpected", "method_missing"])
def test_usage_that_cannot_be_read_is_held_not_read_as_unused(monkeypatch, failure):
    w = World()
    g = sg(w)

    def broken(group_id):
        raise {"denied": AccessDenied("ec2:DescribeNetworkInterfaces"), "unavailable": CloudUnavailable("x"), "unexpected": RuntimeError("x")}[failure]
    if failure == "method_missing":
        monkeypatch.delattr(type(w.fake), "security_group_users")
    else:
        monkeypatch.setattr(w.fake, "security_group_users", broken)
    d = run(w, w.approval(g), g)
    assert (d.verdict, d.code) == (Verdict.HOLD, "security_group_usage_unknown")


def test_execute_delete_removes_an_unused_group_and_refuses_a_used_one():
    w = World()
    g, used = sg(w, "a"), sg(w, "b")
    iid = w.fake.add_instance(tags={"env": "test"})
    w.fake._resources[iid].security_group_ids = [used]
    r = execute_delete(cloud=w.cloud, ledger=w.ledger, intents=w.intents, **w.gate(w.approval(g), g))
    assert r.status == "EXECUTED" and g not in w.fake._resources
    r2 = execute_delete(cloud=w.cloud, ledger=w.ledger, intents=w.intents, **w.gate(w.approval(used), used))
    assert r2.status == "HELD" and used in w.fake._resources


def test_fake_usage_of_a_missing_group_is_not_found():
    w = World()
    with pytest.raises(NotFound):
        w.fake.security_group_users("sg-0000dead")


# ---- 어댑터(L1, moto): 네트워크 인터페이스와 다른 그룹의 참조 규칙을 모두 읽는다
@pytest.fixture
def moto(monkeypatch):
    from server_guard.boto3_cloud import Boto3Cloud
    for k, v in {"AWS_ACCESS_KEY_ID": "testing", "AWS_SECRET_ACCESS_KEY": "testing", "AWS_SESSION_TOKEN": "testing",
                 "AWS_DEFAULT_REGION": "ap-northeast-2", "AWS_CONFIG_FILE": "/nonexistent", "AWS_SHARED_CREDENTIALS_FILE": "/nonexistent"}.items():
        monkeypatch.setenv(k, v)
    with mock_aws():
        yield Boto3Cloud()


def _vpc_subnet(c):
    vpc = c.ec2.create_vpc(CidrBlock="10.0.0.0/16")["Vpc"]["VpcId"]
    return vpc, c.ec2.create_subnet(VpcId=vpc, CidrBlock="10.0.1.0/24")["Subnet"]["SubnetId"]


def test_boto3_usage_lists_network_interfaces_and_referencing_groups(moto):
    c = moto
    vpc, subnet = _vpc_subnet(c)
    target = c.ec2.create_security_group(GroupName="t", Description="t", VpcId=vpc)["GroupId"]
    ref_in = c.ec2.create_security_group(GroupName="ri", Description="t", VpcId=vpc)["GroupId"]
    ref_out = c.ec2.create_security_group(GroupName="ro", Description="t", VpcId=vpc)["GroupId"]
    unrelated = c.ec2.create_security_group(GroupName="u", Description="t", VpcId=vpc)["GroupId"]
    c.ec2.authorize_security_group_ingress(GroupId=ref_in, IpPermissions=[{"IpProtocol": "tcp", "FromPort": 22, "ToPort": 22, "UserIdGroupPairs": [{"GroupId": target}]}])
    c.ec2.authorize_security_group_egress(GroupId=ref_out, IpPermissions=[{"IpProtocol": "tcp", "FromPort": 443, "ToPort": 443, "UserIdGroupPairs": [{"GroupId": target}]}])
    c.ec2.authorize_security_group_ingress(GroupId=target, IpPermissions=[{"IpProtocol": "tcp", "FromPort": 80, "ToPort": 80, "UserIdGroupPairs": [{"GroupId": target}]}])   # 자기 자신을 가리키는 규칙은 쓰는 곳이 아니다
    eni = c.ec2.create_network_interface(SubnetId=subnet, Groups=[target])["NetworkInterface"]["NetworkInterfaceId"]
    c.ec2.create_network_interface(SubnetId=subnet, Groups=[unrelated])
    assert c.security_group_users(target) == sorted([f"eni:{eni}", f"rule:{ref_in}", f"rule:{ref_out}"])
    assert c.security_group_users(unrelated) != []                               # 자기 ENI는 보인다
    assert c.security_group_users(ref_in) == []


@pytest.mark.parametrize("failure,expected", [("denied", AccessDenied), ("network", CloudUnavailable)])
def test_boto3_usage_read_failures_are_errors_not_empty(moto, monkeypatch, failure, expected):
    def boom(**kw):
        if failure == "denied":
            raise ClientError({"Error": {"Code": "UnauthorizedOperation"}}, "DescribeNetworkInterfaces")
        raise EndpointConnectionError(endpoint_url="https://ec2.example")
    monkeypatch.setattr(moto.ec2, "describe_network_interfaces", boom)
    with pytest.raises(expected):
        moto.security_group_users("sg-0123456789abcdef0")


def test_boto3_usage_stops_if_the_group_lookup_fails_after_the_interface_read(moto, monkeypatch):
    """ENI는 읽었는데 규칙 참조 조회가 실패하면 일부만 돌려주지 않고 예외를 낸다."""
    def boom(**kw):
        raise ClientError({"Error": {"Code": "RequestLimitExceeded"}}, "DescribeSecurityGroups")
    monkeypatch.setattr(moto.ec2, "describe_security_groups", boom)
    with pytest.raises(CloudUnavailable):
        moto.security_group_users("sg-0123456789abcdef0")
