"""L1 어댑터의 접속용 자원(보안 그룹·EC2용 역할·인스턴스 프로파일)과 서버에 붙이기 — moto 안에서만(S0 3절·9절 어댑터 속성 계약).

확인하는 것: 만든 자원이 **계획의 값 그대로 다시 읽히는지**(인바운드 0·아웃바운드 443·신뢰 서비스·정책 1개·프로파일 역할·서버에 붙은 이름), 기본 전체 조회에 새 종류가 끼지 않는지,
이름과 실제 ID를 헷갈리지 않는지, 반쯤 만든 것은 남기지 않는지, 방금 만든 프로파일의 전파 지연을 다시 시도하는지.
한계(정직하게): moto는 AWS 관리형 정책 연결을 못 하고(NoSuchEntity) IAM 전파 지연이 없다 — 그 둘은 대역·주입으로만 시험하며 **실제 AWS에서는 확인하지 않았다 ⬜**."""
from __future__ import annotations

from datetime import datetime, timezone

import pytest
from botocore.exceptions import ClientError

from server_guard.model import ResourceSpec
from server_guard.port import NotFound, PartiallyCreated
from server_guard.provision import SSM_POLICY_ARN
from test_provision import moto_world  # noqa: F401  (moto 시험 환경)

TAGS = {"env": "test", "owner": "a", "purpose": "p", "expires": "2099-01-01", "created-by": "agent", "provision-id": "plan-x-1"}
SG, ROLE, PROFILE = "server-guard-todo-ssm-sg-aaaa1111", "sg-todo-ssm-role-aaaa1111", "sg-todo-ssm-profile-aaaa1111"


class IamWithManagedPolicies:
    """moto의 IAM은 AWS 관리형 정책 ARN 연결을 못 한다(`NoSuchEntity`, S0 5절 ✅) — 연결 호출만 기록·재생하고 나머지는 moto로 보낸다."""
    def __init__(self, inner):
        self._inner, self.attached = inner, {}

    def __getattr__(self, name):
        return getattr(self._inner, name)

    def attach_role_policy(self, RoleName, PolicyArn):
        self.attached.setdefault(RoleName, []).append(PolicyArn)

    def list_attached_role_policies(self, RoleName):
        return {"AttachedPolicies": [{"PolicyName": a.rsplit("/", 1)[-1], "PolicyArn": a} for a in self.attached.get(RoleName, [])]}

    def detach_role_policy(self, RoleName, PolicyArn):
        self.attached[RoleName].remove(PolicyArn)


@pytest.fixture
def cloud(moto_world):
    moto_world.iam = IamWithManagedPolicies(moto_world.iam)
    return moto_world


def spec(kind, name, **params):
    return ResourceSpec(kind, name, dict(TAGS), params)


def make_access(cloud):
    sg = cloud.create(spec("security_group", SG, ingress=[], egress_ports=[443]))
    role = cloud.create(spec("role", ROLE, trust_service="ec2.amazonaws.com", managed_policy_arns=[SSM_POLICY_ARN]))
    prof = cloud.create(spec("instance_profile", PROFILE, role=ROLE))
    return sg, role, prof


def test_the_security_group_has_no_inbound_and_only_port_443_outbound(cloud):
    sg = cloud.create(spec("security_group", SG, ingress=[], egress_ports=[443]))
    assert sg.startswith("sg-") and sg != SG                                          # 이름이 아니라 실제 ID를 돌려준다
    got = cloud.get(sg)
    assert got.kind == "security_group" and got.ingress == [] and got.egress_ports == [443]
    assert got.tags["provision-id"] == "plan-x-1" and got.created_by == "agent"       # 태그는 생성과 동시에 붙었다


def test_the_default_allow_all_outbound_rule_is_really_removed(cloud):
    sg = cloud.create(spec("security_group", SG, egress_ports=[443]))
    rules = cloud.ec2.describe_security_groups(GroupIds=[sg])["SecurityGroups"][0]["IpPermissionsEgress"]
    assert [r["IpProtocol"] for r in rules] == ["tcp"] and (rules[0]["FromPort"], rules[0]["ToPort"]) == (443, 443)


def test_a_failure_while_closing_the_security_group_leaves_no_half_made_group(cloud, monkeypatch):
    def boom(**kw):
        raise ClientError({"Error": {"Code": "InvalidParameterValue", "Message": "x"}}, "AuthorizeSecurityGroupEgress")
    monkeypatch.setattr(cloud.ec2, "authorize_security_group_egress", boom)
    with pytest.raises(ClientError):
        cloud.create(spec("security_group", SG, egress_ports=[443]))
    assert cloud.list_inventory(["security_group"]) == []                              # 전체 허용인 채로 남지 않는다


def test_a_widened_outbound_rule_is_visible_to_the_recheck(cloud):
    sg = cloud.create(spec("security_group", SG, egress_ports=[443]))
    cloud.ec2.authorize_security_group_egress(GroupId=sg, IpPermissions=[{"IpProtocol": "tcp", "FromPort": 22, "ToPort": 22, "IpRanges": [{"CidrIp": "0.0.0.0/0"}]}])
    cloud.ec2.authorize_security_group_ingress(GroupId=sg, IpPermissions=[{"IpProtocol": "tcp", "FromPort": 22, "ToPort": 22, "IpRanges": [{"CidrIp": "0.0.0.0/0"}]}])
    got = cloud.get(sg)
    assert got.egress_ports == [22, 443] and len(got.ingress) == 1                      # 계획(`[443]`·`[]`)과 달라 이탈로 잡힌다


def test_the_access_role_trusts_only_ec2_and_carries_exactly_the_one_policy(cloud):
    cloud.create(spec("role", ROLE, trust_service="ec2.amazonaws.com", managed_policy_arns=[SSM_POLICY_ARN]))
    got = cloud.get(ROLE)
    assert got.kind == "role" and got.trust_service == "ec2.amazonaws.com" and got.managed_policy_arns == [SSM_POLICY_ARN]


def test_a_role_without_params_is_still_the_lambda_role_of_the_fixed_templates(cloud):
    cloud.create(ResourceSpec("role", "sg-fn-role", dict(TAGS)))
    assert cloud.get("sg-fn-role").trust_service == "lambda.amazonaws.com"             # 기존 동작 유지(고정 템플릿)


def test_the_permissions_boundary_is_applied_when_configured(cloud):
    boundary = "arn:aws:iam::123456789012:policy/sg-start-boundary"
    cloud.role_permissions_boundary = boundary
    cloud.create(spec("role", ROLE, trust_service="ec2.amazonaws.com", managed_policy_arns=[]))
    role = cloud.iam._inner.get_role(RoleName=ROLE)["Role"]
    assert role.get("PermissionsBoundary", {}).get("PermissionsBoundaryArn") == boundary


def test_the_instance_profile_holds_exactly_the_role_and_is_not_confused_with_it(cloud):
    _, _, prof = make_access(cloud)
    got = cloud.get(prof)
    assert got.kind == "instance_profile" and got.role == ROLE and got.tags["env"] == "test"
    assert cloud.get(ROLE).kind == "role"                                              # 같은 `sg-…` 이름 모양이어도 역할과 프로파일을 구분한다


def test_an_instance_gets_the_named_profile_and_group_attached_and_imds_v2(cloud):
    sg, _, _ = make_access(cloud)
    iid = cloud.create(spec("instance", "", instance_type="t3.micro", public_ip=True, imds="required", security_group=SG, instance_profile=PROFILE))
    got = cloud.get(iid)
    assert got.instance_profile == PROFILE and got.security_group_names == [SG] and got.imds == "required" and sg in got.security_group_ids


def test_an_unknown_security_group_name_is_refused_not_guessed(cloud):
    cloud.create(spec("security_group", SG, egress_ports=[443]))
    with pytest.raises(NotFound):                                                      # 이름이 없거나 둘이면 어느 것인지 모른다 — 다른 그룹을 붙이지 않는다
        cloud.create(spec("instance", "", instance_type="t3.micro", security_group="sg-nonexistent-name"))


def test_a_stale_profile_propagation_is_retried_up_to_the_limit_then_gives_up(cloud):
    make_access(cloud)
    cloud.iam_wait_seconds = 10.0
    sleeps = []
    cloud._sleep = sleeps.append
    real, calls = cloud.ec2.run_instances, {"n": 0}

    def flaky(**kw):
        calls["n"] += 1
        if calls["n"] <= 2:
            raise ClientError({"Error": {"Code": "InvalidParameterValue", "Message": "Invalid IAM Instance Profile name"}}, "RunInstances")
        return real(**kw)
    cloud.ec2.run_instances = flaky
    iid = cloud.create(spec("instance", "", instance_type="t3.micro", security_group=SG, instance_profile=PROFILE))
    assert iid.startswith("i-") and calls["n"] == 3 and sleeps == [5.0, 5.0]           # 두 번 기다린 뒤 성공

    calls["n"] = -100                                                                   # 계속 실패 → 한도(10초)를 넘기면 그대로 올린다
    sleeps.clear()
    with pytest.raises(ClientError):
        cloud.create(spec("instance", "", instance_type="t3.micro", security_group=SG, instance_profile=PROFILE))
    assert sleeps == [5.0, 5.0]


def test_other_run_instances_errors_are_not_retried(cloud):
    make_access(cloud)
    cloud._sleep = lambda s: pytest.fail("다른 오류는 기다리지 않는다")
    def denied(**kw):
        raise ClientError({"Error": {"Code": "UnauthorizedOperation", "Message": "no"}}, "RunInstances")
    cloud.ec2.run_instances = denied
    with pytest.raises(Exception):
        cloud.create(spec("instance", "", instance_type="t3.micro", security_group=SG, instance_profile=PROFILE))


def test_the_default_full_inventory_does_not_read_the_access_kinds_but_a_request_does(cloud):
    make_access(cloud)
    kinds = {r.kind for r in cloud.list_inventory()}
    assert "security_group" not in kinds and "instance_profile" not in kinds            # 권한이 없는 자격의 전체 조회를 깨지 않는다
    both = {r.kind for r in cloud.list_inventory(["security_group", "instance_profile"])}
    assert both == {"security_group", "instance_profile"}


def test_cleanup_removes_everything_in_dependency_order_and_leaves_nothing(cloud):
    sg, role, prof = make_access(cloud)
    iid = cloud.create(spec("instance", "", instance_type="t3.micro", security_group=SG, instance_profile=PROFILE))
    cloud.delete(iid)
    cloud.delete(prof)                                                                 # 프로파일(역할을 뺀 뒤) → 역할(정책을 뗀 뒤) → 보안 그룹
    cloud.delete(role)

    left = {r.kind for r in cloud.list_inventory(["instance_profile", "role"])}
    assert left == set()
    with pytest.raises(NotFound):
        cloud.get(role)
    with pytest.raises(NotFound):
        cloud.get(prof)


# ---- 설계 → 승인 → 실제 어댑터(moto)로 생성 → 생성 뒤 재확인까지 한 번에(S0 C1 중 접속 자원) ----
def _deploy(cloud, now):
    from server_guard.audit import AuditLog
    from server_guard.deployer import make_approval, prepare_deployment, run_deployment
    from server_guard.gate import Ledger
    from server_guard.provision import DESIGN_KINDS, ProvisionPolicy
    profile = {"project": "todo-app", "kind": "web_app", "needs": {"db": "none", "db_engine": "unknown", "storage": "none"}}
    design = {"project": "todo-app", "ttl_days": 1, "access": "ssm",
              "resources": [{"kind": "instance", "params": {"instance_type": "t3.micro", "data_volume_gb": 8, "public_ip": True, "imds": "required"}}]}
    prep = prepare_deployment(profile, design, now=now, owner="owner", purpose="ssm-check", run_id="aaaa1111")
    assert prep.ok, prep.code
    appr = make_approval(prep.deployment, request_id="req-1", approver="owner", policy_version="v1", now=now)
    audit = AuditLog(lambda: now)
    out = run_deployment(prep.deployment, cloud=cloud, ledger=Ledger(), audit=audit, approval=appr, now=now, policy_version="v1",
                         approvers=frozenset({"owner"}), policy=ProvisionPolicy(supported_kinds=DESIGN_KINDS))
    return prep, out


def test_a_design_with_ssm_access_is_created_for_real_by_the_adapter_and_passes_the_recheck(cloud):
    now = datetime.now(timezone.utc)
    prep, out = _deploy(cloud, now)
    assert out.status == "CREATED", (out.status, out.detail, out.deviations)
    kinds = [s.kind for s in prep.deployment.plan.specs]
    assert kinds == ["security_group", "role", "instance_profile", "instance"]          # 의존 순서
    sg, role, prof, inst = (cloud.get(i) for i in out.created)
    assert sg.ingress == [] and sg.egress_ports == [443]
    assert role.trust_service == "ec2.amazonaws.com" and role.managed_policy_arns == [SSM_POLICY_ARN]
    assert prof.role == role.id and inst.instance_profile == prof.id and inst.security_group_names == [sg_name(prep)] and inst.imds == "required"


def sg_name(prep):
    return next(s.name for s in prep.deployment.plan.specs if s.kind == "security_group")


def test_an_instance_created_without_its_profile_is_reported_as_a_deviation(cloud, monkeypatch):
    real = cloud._run_instances
    monkeypatch.setattr(cloud, "_run_instances", lambda kw: real({k: v for k, v in kw.items() if k != "IamInstanceProfile"}))
    _, out = _deploy(cloud, datetime.now(timezone.utc))
    assert out.status == "DEVIATION" and any(d.startswith("instance_profile_mismatch") for d in out.deviations), (out.status, out.deviations)


# ---- #47 Moreumi 님 지적: EC2 보안 그룹 이름은 `sg-`로 시작할 수 없다(moto는 검사하지 않아 시험으로는 못 잡는다) ----
def test_a_security_group_name_starting_with_sg_is_refused_before_any_aws_call(cloud, monkeypatch):
    monkeypatch.setattr(cloud.ec2, "create_security_group", lambda **kw: pytest.fail("AWS 호출 전에 막아야 한다"))
    from server_guard.port import NotSupported
    for bad in ("sg-todo-ssm-sg", "SG-todo-ssm-sg", "sg-"):
        with pytest.raises(NotSupported):
            cloud.create(spec("security_group", bad, egress_ports=[443]))


def test_the_designer_never_names_the_security_group_with_the_reserved_prefix_but_keeps_sg_for_iam_names():
    from datetime import datetime as _dt
    from server_guard.designer import design_to_plan
    profile = {"project": "My Shop_2", "kind": "web_app", "needs": {"db": "none", "db_engine": "unknown", "storage": "none"}}
    for run_id in (None, "aaaa1111"):
        res = design_to_plan(profile, {"project": "My Shop_2", "ttl_days": 1, "access": "ssm", "resources": [{"kind": "instance", "params": {"instance_type": "t3.micro"}}]},
                             now=_dt(2026, 11, 27, 9, 0), owner="a", purpose="p", run_id=run_id)
        names = {s.kind: s.name for s in res.plan.specs if s.name}
        assert not names["security_group"].lower().startswith("sg-") and names["role"].startswith("sg-") and names["instance_profile"].startswith("sg-")

# ---- 리뷰 #64(3-4): 첫 생성은 성공했는데 뒤 설정과 되돌리기가 함께 실패하면 '만들어진 자원 ID'를 잃지 않는다 ----
def _ce(code, op):
    return ClientError({"Error": {"Code": code, "Message": "x"}}, op)


def test_a_role_whose_policy_attach_and_rollback_both_fail_is_reported_as_partially_created_with_its_id(cloud, monkeypatch):
    def attach_denied(**kw):
        raise _ce("AccessDenied", "AttachRolePolicy")
    def delete_denied(**kw):
        raise _ce("AccessDenied", "DeleteRole")
    monkeypatch.setattr(cloud.iam, "attach_role_policy", attach_denied)
    monkeypatch.setattr(cloud.iam, "delete_role", delete_denied)
    with pytest.raises(PartiallyCreated) as e:
        cloud.create(spec("role", ROLE, trust_service="ec2.amazonaws.com", managed_policy_arns=[SSM_POLICY_ARN]))
    assert e.value.resource_id == ROLE and e.value.cause == "AccessDenied"
    assert [r.id for r in cloud.list_inventory(["role"])] == [ROLE]                  # 실제로 남아 있다(숨기지 않았다)


def test_a_security_group_whose_egress_setup_and_rollback_both_fail_is_reported_as_partially_created_with_its_id(cloud, monkeypatch):
    def boom(**kw):
        raise _ce("InvalidParameterValue", "AuthorizeSecurityGroupEgress")
    def delete_denied(**kw):
        raise _ce("UnauthorizedOperation", "DeleteSecurityGroup")
    monkeypatch.setattr(cloud.ec2, "authorize_security_group_egress", boom)
    monkeypatch.setattr(cloud.ec2, "delete_security_group", delete_denied)
    with pytest.raises(PartiallyCreated) as e:
        cloud.create(spec("security_group", SG, egress_ports=[443]))
    assert e.value.resource_id.startswith("sg-") and e.value.cause == "InvalidParameterValue"
    assert [r.id for r in cloud.list_inventory(["security_group"])] == [e.value.resource_id]


def test_a_profile_whose_role_attach_and_rollback_both_fail_is_reported_as_partially_created_with_its_id(cloud, monkeypatch):
    cloud.create(spec("role", ROLE, trust_service="ec2.amazonaws.com", managed_policy_arns=[SSM_POLICY_ARN]))
    def add_denied(**kw):
        raise _ce("AccessDenied", "AddRoleToInstanceProfile")
    def delete_denied(**kw):
        raise _ce("AccessDenied", "DeleteInstanceProfile")
    monkeypatch.setattr(cloud.iam, "add_role_to_instance_profile", add_denied)
    monkeypatch.setattr(cloud.iam, "delete_instance_profile", delete_denied)
    with pytest.raises(PartiallyCreated) as e:
        cloud.create(spec("instance_profile", PROFILE, role=ROLE))
    assert e.value.resource_id == PROFILE
    assert [r.id for r in cloud.list_inventory(["instance_profile"])] == [PROFILE]


def test_when_the_rollback_succeeds_the_original_error_is_raised_and_nothing_is_marked_partial(cloud, monkeypatch):
    """되돌리기가 성공하면(남은 것 없음) 기존처럼 원래 오류만 나간다 — 부분 생성으로 오인하지 않는다."""
    def attach_denied(**kw):
        raise _ce("AccessDenied", "AttachRolePolicy")
    monkeypatch.setattr(cloud.iam, "attach_role_policy", attach_denied)
    from server_guard.port import AccessDenied
    with pytest.raises(AccessDenied):
        cloud.create(spec("role", ROLE, trust_service="ec2.amazonaws.com", managed_policy_arns=[SSM_POLICY_ARN]))
    assert cloud.list_inventory(["role"]) == []



def test_in_real_deploy_mode_the_server_turns_itself_off_and_terminates(moto_world):
    from server_guard.boto3_cloud import Boto3Cloud
    moto_world.iam = IamWithManagedPolicies(moto_world.iam)
    timed = Boto3Cloud(moto_world.region, session=moto_world._session, self_terminate_minutes=50)
    timed.iam = moto_world.iam
    make_access(timed)
    iid = timed.create(spec("instance", "", instance_type="t3.micro", imds="required", security_group=SG, instance_profile=PROFILE))
    beh = timed.ec2.describe_instance_attribute(InstanceId=iid, Attribute="instanceInitiatedShutdownBehavior")
    assert beh["InstanceInitiatedShutdownBehavior"]["Value"] == "terminate"
    import base64
    data = timed.ec2.describe_instance_attribute(InstanceId=iid, Attribute="userData")["UserData"]["Value"]
    assert "shutdown -h +50" in base64.b64decode(data).decode()


def test_without_that_option_a_server_that_turns_off_is_kept(moto_world):
    """기본값이면 운영체제가 꺼져도 서버가 남는다 — 승인 없이 지워지지 않는다(기관 계정에 만들 때 쓸 값)."""
    from server_guard.boto3_cloud import Boto3Cloud
    moto_world.iam = IamWithManagedPolicies(moto_world.iam)
    plain = Boto3Cloud(moto_world.region, session=moto_world._session)
    plain.iam = moto_world.iam
    make_access(plain)
    iid = plain.create(spec("instance", "", instance_type="t3.micro", imds="required", security_group=SG, instance_profile=PROFILE))
    beh = plain.ec2.describe_instance_attribute(InstanceId=iid, Attribute="instanceInitiatedShutdownBehavior")
    assert beh["InstanceInitiatedShutdownBehavior"]["Value"] == "stop"


@pytest.mark.parametrize("minutes", [0, 4, 241, "50", True])
def test_a_wrong_self_terminate_time_is_refused(moto_world, minutes):
    from server_guard.boto3_cloud import Boto3Cloud
    with pytest.raises(ValueError):
        Boto3Cloud(moto_world.region, session=moto_world._session, self_terminate_minutes=minutes)


@pytest.mark.parametrize("timed,expected", [(None, False), (50, True)])
def test_a_self_terminating_server_takes_its_data_disk_with_it(moto_world, timed, expected):
    from server_guard.boto3_cloud import Boto3Cloud
    moto_world.iam = IamWithManagedPolicies(moto_world.iam)
    c = Boto3Cloud(moto_world.region, session=moto_world._session, self_terminate_minutes=timed)
    c.iam = moto_world.iam
    make_access(c)
    iid = c.create(spec("instance", "", instance_type="t3.micro", imds="required", data_volume_gb=8, security_group=SG, instance_profile=PROFILE))
    maps = c.ec2.describe_instances(InstanceIds=[iid])["Reservations"][0]["Instances"][0]["BlockDeviceMappings"]
    data = [m for m in maps if m["DeviceName"] == "/dev/sdf"]
    assert data and data[0]["Ebs"]["DeleteOnTermination"] is expected      # 스스로 꺼지는 서버는 데이터 디스크도 같이 지운다(남아 과금되지 않게)
