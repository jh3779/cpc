"""계약 시험(접속용 자원) — 보안 그룹·접속용 역할·인스턴스 프로파일·서버에 붙이기를 FakeCloud(L0)와 moto 위의 Boto3Cloud(L1)에
똑같이 돌려, 둘이 같은 모양으로 답하는지 확인한다(D-040 ③ 「접속용 자원 L0·계약 시험」).

배경: 접속용 자원 어댑터(L1)와 그 시험은 #64가 병합했지만(`test_boto3_access_resources.py`, moto 전용) L0(`FakeCloud`)는 이 종류를 만들지 못했다
(`NotSupported`). 그래서 L0만 도는 시험은 이 종류를 아예 만나지 못하고, L0와 L1이 같은 시나리오에서 같은 결과를 내는지도 비교한 적이 없었다.
이 파일은 L1이 **실제로 하는 동작**(probe로 확인)을 기준으로 L0를 맞추고, 둘이 갈라지는 곳은 `known_gap`으로 이름을 붙여 남긴다.

한계(정직하게): 두 쪽 모두 모의 환경이다. moto는 사용 중인 보안 그룹 삭제를 막지 않고, 중복 이름 오류를 어댑터가 옮기지 않는다(아래 known_gap).
**실제 AWS에서는 확인하지 않았다 ⬜.**"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import boto3
import pytest
from botocore.exceptions import ClientError
from moto import mock_aws

from server_guard.boto3_cloud import Boto3Cloud
from server_guard.clock import SimClock
from server_guard.fake_cloud import FakeCloud
from server_guard.model import ResourceSpec
from server_guard.port import AccessDenied, AlreadyExists, NotFound, NotSupported, ResourceInUse
from server_guard.provision import SSM_POLICY_ARN
from test_boto3_access_resources import IamWithManagedPolicies, _deploy, sg_name  # noqa: F401  (moto가 못 하는 관리형 정책 연결 대역·배포 도우미를 그대로 쓴다)

ENV = {"AWS_ACCESS_KEY_ID": "testing", "AWS_SECRET_ACCESS_KEY": "testing", "AWS_SESSION_TOKEN": "testing",
       "AWS_DEFAULT_REGION": "ap-northeast-2", "AWS_CONFIG_FILE": "/nonexistent", "AWS_SHARED_CREDENTIALS_FILE": "/nonexistent"}
TAGS = {"env": "test", "owner": "a", "purpose": "p", "expires": "2099-01-01", "created-by": "agent", "provision-id": "plan-x-1"}
SG, ROLE, PROFILE = "server-guard-todo-ssm-sg-aaaa1111", "sg-todo-ssm-role-aaaa1111", "sg-todo-ssm-profile-aaaa1111"


@pytest.fixture(params=["fake", "moto"])
def cloud(request, monkeypatch):
    if request.param == "fake":
        yield FakeCloud(SimClock())
        return
    for k, v in ENV.items():
        monkeypatch.setenv(k, v)
    with mock_aws():
        c = Boto3Cloud("ap-northeast-2")
        c.iam = IamWithManagedPolicies(c.iam)
        yield c


def spec(kind, name, **params):
    return ResourceSpec(kind, name, dict(TAGS), params)


def is_fake(cloud):
    return isinstance(cloud, FakeCloud)


def make_access(cloud, **sg_params):
    sg = cloud.create(spec("security_group", SG, **({"ingress": [], "egress_ports": [443]} | sg_params)))
    role = cloud.create(spec("role", ROLE, trust_service="ec2.amazonaws.com", managed_policy_arns=[SSM_POLICY_ARN]))
    prof = cloud.create(spec("instance_profile", PROFILE, role=ROLE))
    return sg, role, prof


# ---- 같은 모양으로 읽힌다 ----
def test_the_three_access_kinds_read_back_as_planned(cloud):
    sg, role, prof = make_access(cloud)
    g, r, p = cloud.get(sg), cloud.get(role), cloud.get(prof, kind="instance_profile")
    assert (g.kind, g.ingress, g.egress_ports, g.created_by, g.tags) == ("security_group", [], [443], "agent", TAGS)
    assert (r.kind, r.trust_service, r.managed_policy_arns, r.inline_policies, r.permissions_boundary, r.trust_policy_clean) \
        == ("role", "ec2.amazonaws.com", [SSM_POLICY_ARN], [], None, True)
    assert (p.kind, p.role, p.created_by, p.tags) == ("instance_profile", ROLE, "agent", TAGS)


@pytest.mark.parametrize("asked, expected", [([443, 80], [80, 443]), ([], [])], ids=["two-sorted", "none"])
def test_the_egress_ports_are_exactly_what_was_asked(cloud, asked, expected):
    sg = cloud.create(spec("security_group", SG, egress_ports=asked))
    assert cloud.get(sg).egress_ports == expected and cloud.get(sg).ingress == []


def test_an_inbound_request_is_ignored_the_group_never_opens_inbound(cloud):
    sg = cloud.create(spec("security_group", SG, ingress=[{"port": 22}], egress_ports=[443]))
    assert cloud.get(sg).ingress == []


# ---- 기본 전체 조회에는 끼지 않고, 요청했을 때만 보인다(#114 흐름과 같은 이유) ----
def test_the_default_inventory_hides_the_access_kinds_but_a_request_shows_them(cloud):
    sg, _, prof = make_access(cloud)
    assert not {r.kind for r in cloud.list_inventory()} & {"security_group", "instance_profile"}
    assert [r.id for r in cloud.list_inventory(["security_group"])] == [sg]
    assert [r.id for r in cloud.list_inventory(["instance_profile"])] == [prof]


# ---- 서버에 붙이기 ----
def test_an_instance_takes_the_named_group_and_profile_and_forces_imds_v2(cloud):
    sg, _, _ = make_access(cloud)
    iid = cloud.create(spec("instance", "", instance_type="t3.micro", security_group=SG, instance_profile=PROFILE))
    i = cloud.get(iid)
    assert (i.instance_profile, i.security_group_names, i.security_group_ids, i.imds) == (PROFILE, [SG], [sg], "required")


def test_an_unknown_security_group_name_is_refused_not_guessed(cloud):
    make_access(cloud)
    with pytest.raises(NotFound):
        cloud.create(spec("instance", "", instance_type="t3.micro", security_group="no-such-group"))


# ---- 만들기 규칙 ----
@pytest.mark.parametrize("bad", ["sg-todo-ssm-sg", "SG-todo-ssm-sg", "sg-"])
def test_a_security_group_name_starting_with_sg_is_refused(cloud, bad):
    with pytest.raises(NotSupported):
        cloud.create(spec("security_group", bad, egress_ports=[443]))


def test_a_profile_with_a_missing_role_is_refused_and_leaves_nothing_behind(cloud):
    with pytest.raises(NotFound):
        cloud.create(spec("instance_profile", PROFILE, role="no-such-role"))
    with pytest.raises(NotFound):
        cloud.get(PROFILE, kind="instance_profile")
    assert cloud.list_inventory(["instance_profile"]) == []


def test_a_duplicate_profile_name_is_already_exists(cloud):
    make_access(cloud)
    with pytest.raises(AlreadyExists):
        cloud.create(spec("instance_profile", PROFILE, role=ROLE))


# ---- 지우기 ----
def test_cleanup_removes_each_kind_and_it_is_gone(cloud):
    sg, role, prof = make_access(cloud)
    cloud.delete(prof, kind="instance_profile")                                   # 프로파일 → 역할 → 보안 그룹(의존 순서)
    cloud.delete(role, kind="role")
    cloud.delete(sg)
    for rid, kind in ((prof, "instance_profile"), (role, "role"), (sg, None)):
        with pytest.raises(NotFound):
            cloud.get(rid, kind=kind)
    assert cloud.list_inventory(["security_group", "instance_profile", "role"]) == []


def test_a_role_still_held_by_a_profile_cannot_be_deleted_until_the_profile_is_gone(cloud):
    """정리 순서(프로파일 → 역할)를 잘못 바꾼 코드가 L0에서만 통과하지 않게, 두 쪽 모두 거부한다(자동 리뷰 #125)."""
    _, role, prof = make_access(cloud)
    with pytest.raises(ResourceInUse):
        cloud.delete(role, kind="role")
    assert cloud.get(prof, kind="instance_profile").role == ROLE and cloud.get(role).id == ROLE       # 거부됐으면 둘 다 그대로
    assert cloud.get(role).managed_policy_arns == [SSM_POLICY_ARN]                                    # 정책도 그대로(거부 전에 SSM 정책을 떼면 역할이 망가진다, 자동 리뷰 #125 2차)
    cloud.delete(prof, kind="instance_profile")
    cloud.delete(role, kind="role")
    with pytest.raises(NotFound):
        cloud.get(role)


@pytest.mark.parametrize("cloud", ["moto"], indirect=True)                           # L1(어댑터) 전용 — L0는 이 호출이 없다
def test_l1_role_deletion_stops_without_touching_anything_when_the_profile_lookup_is_not_permitted(cloud, monkeypatch):
    """`iam:ListInstanceProfilesForRole`을 읽을 권한이 없으면 프로파일이 담고 있는지 알 수 없으므로 **정책을 떼기 전에** `AccessDenied`로 멈춘다 —
    모른 채 진행하면 `DeleteConflict` 거부 뒤에도 역할이 SSM 정책을 잃는다(자동 리뷰 #125 3차). 시작용 v03은 이 읽기를 허용하므로 실제로는 드문 경우다."""
    role = cloud.create(spec("role", ROLE, trust_service="ec2.amazonaws.com", managed_policy_arns=[SSM_POLICY_ARN]))
    prof = cloud.create(spec("instance_profile", PROFILE, role=ROLE))

    def denied(**kw):
        raise ClientError({"Error": {"Code": "AccessDenied", "Message": "x"}}, "ListInstanceProfilesForRole")
    monkeypatch.setattr(cloud.iam, "list_instance_profiles_for_role", denied)
    with pytest.raises(AccessDenied):
        cloud.delete(role, kind="role")
    assert cloud.get(role).managed_policy_arns == [SSM_POLICY_ARN]                                   # 정책이 그대로
    assert cloud.get(prof, kind="instance_profile").role == ROLE                                      # 프로파일도 그대로


def test_a_refused_instance_creation_leaves_no_data_volume_behind(cloud):
    """데이터 디스크가 있는 서버 요청이 없는 보안 그룹 이름 때문에 거절돼도 먼저 만든 디스크가 남지 않는다(과금 자원, 자동 리뷰 #125)."""
    make_access(cloud)
    with pytest.raises(NotFound):
        cloud.create(spec("instance", "", instance_type="t3.micro", data_volume_gb=8, security_group="no-such-group", instance_profile=PROFILE))
    assert cloud.list_inventory(["volume", "instance"]) == []


# ---- 같은 설계를 두 쪽에서 끝까지(설계 → 승인 → 생성 → 생성 뒤 재확인) ----
def test_a_design_with_ssm_access_is_created_and_passes_the_recheck_on_both_backends(cloud):
    prep, out = _deploy(cloud, datetime.now(timezone.utc))
    assert out.status == "CREATED", (out.status, out.detail, out.deviations)
    assert [s.kind for s in prep.deployment.plan.specs] == ["security_group", "role", "instance_profile", "instance"]
    sg, role, prof, inst = (cloud.get(i) for i in out.created)
    assert sg.ingress == [] and sg.egress_ports == [443]
    assert role.trust_service == "ec2.amazonaws.com" and role.managed_policy_arns == [SSM_POLICY_ARN]
    assert prof.role == role.id and inst.instance_profile == prof.id and inst.security_group_names == [sg_name(prep)] and inst.imds == "required"


# ---- 알려진 차이(known_gap) — 갈라지는 곳을 숨기지 않는다. 한쪽이 고쳐지면 이 시험이 먼저 알려 준다 ----
def test_known_gap_a_duplicate_security_group_name_is_already_exists_in_l0_but_a_raw_client_error_in_l1(cloud):
    """L0는 다른 종류처럼 `AlreadyExists`다. L1은 `InvalidGroup.Duplicate`를 옮기지 않아 botocore `ClientError`가 그대로 올라온다(프로파일은 `AlreadyExists`로 옮긴다).
    L1 어댑터 쪽 결함 후보다 — 이 PR은 L1 코드를 건드리지 않고 사실만 고정한다."""
    cloud.create(spec("security_group", SG))
    if is_fake(cloud):
        with pytest.raises(AlreadyExists):
            cloud.create(spec("security_group", SG))
    else:
        with pytest.raises(ClientError) as exc:
            cloud.create(spec("security_group", SG))
        assert exc.value.response["Error"]["Code"] == "InvalidGroup.Duplicate"


def test_known_gap_deleting_a_security_group_in_use_is_refused_in_l0_but_silently_allowed_by_moto(cloud):
    """L0는 서버가 쓰는 동안 `ResourceInUse`로 거부한다(어댑터는 AWS의 `DependencyViolation`을 이렇게 옮기도록 짜여 있다 — **실제 AWS 동작은 확인하지 않았다 ⬜**).
    moto는 쓰는 서버가 있어도 그냥 지워 버려 L1(moto)에서는 그 경로를 시험할 수 없다."""
    sg, _, _ = make_access(cloud)
    iid = cloud.create(spec("instance", "", instance_type="t3.micro", security_group=SG, instance_profile=PROFILE))
    if is_fake(cloud):
        with pytest.raises(ResourceInUse):
            cloud.delete(sg)
        cloud.delete(iid)
        cloud.delete(sg)                                                          # 서버가 사라지면 지울 수 있다
    else:
        cloud.delete(sg)                                                          # moto: 막지 않는다
    with pytest.raises(NotFound):
        cloud.get(sg)


def test_known_gap_a_repeated_egress_port_is_deduplicated_in_l0_but_fails_in_l1_without_leaving_a_group(cloud):
    """같은 포트를 두 번 주면 L0는 하나로 합친다. L1은 같은 규칙을 두 번 열려다 `InvalidPermission.Duplicate`(botocore `ClientError`)로 실패하고
    반쯤 만든 보안 그룹은 되돌려 남기지 않는다. 고정 템플릿은 포트를 `[443]` 하나만 주므로 실제 계획에서는 나오지 않는 입력이다."""
    if is_fake(cloud):
        assert cloud.get(cloud.create(spec("security_group", SG, egress_ports=[443, 443]))).egress_ports == [443]
    else:
        with pytest.raises(ClientError) as exc:
            cloud.create(spec("security_group", SG, egress_ports=[443, 443]))
        assert exc.value.response["Error"]["Code"] == "InvalidPermission.Duplicate"
        assert cloud.list_inventory(["security_group"]) == []                      # 되돌려서 남은 것이 없다


# ---- L0만의 규칙(L1은 호출 전에 KeyError 등으로 깨지므로 계약이 아니다) ----
def test_l0_requires_names_and_a_role_for_the_new_kinds():
    fake = FakeCloud(SimClock())
    with pytest.raises(NotSupported):
        fake.create(spec("security_group", ""))
    with pytest.raises(NotSupported):
        fake.create(spec("instance_profile", PROFILE))                             # role 없음
    with pytest.raises(NotSupported):
        fake.create(spec("instance_profile", "", role=ROLE))


def test_l0_refuses_an_unknown_profile_on_an_instance():
    """없는 프로파일을 서버에 붙이지 않는다. L1(moto)에서 같은 입력의 동작은 확인하지 않았다 ⬜."""
    fake = FakeCloud(SimClock())
    with pytest.raises(NotFound):
        fake.create(spec("instance", "", instance_type="t3.micro", instance_profile="no-such-profile"))


def test_l0_an_unknown_profile_refusal_also_leaves_no_data_volume_or_event():
    fake = FakeCloud(SimClock())
    make_access(fake)
    with pytest.raises(NotFound):
        fake.create(spec("instance", "", instance_type="t3.micro", data_volume_gb=8, security_group=SG, instance_profile="no-such-profile"))
    assert fake.list_inventory(["volume", "instance"]) == []
    assert not fake.lookup_events(since=fake.clock.now() - timedelta(days=1), names=["CreateVolume", "RunInstances"])


def test_l0_a_security_group_deleted_by_a_human_frees_its_name_and_is_never_attached_afterwards():
    """콘솔에서 사람이 지운 보안 그룹의 이름표가 남아 있으면 옛 ID를 정상 그룹으로 붙이거나 이름 재사용이 `AlreadyExists`로 막힌다(자동 리뷰 #125)."""
    fake = FakeCloud(SimClock())
    old = fake.create(spec("security_group", SG))
    fake.human_delete(old)
    with pytest.raises(NotFound):
        fake.create(spec("instance", "", instance_type="t3.micro", security_group=SG))      # 옛 ID를 붙이지 않고 없는 이름으로 거부한다
    new = fake.create(spec("security_group", SG))                                          # 같은 이름을 다시 쓸 수 있다
    iid = fake.create(spec("instance", "", instance_type="t3.micro", security_group=SG))
    assert new != old and fake.get(iid).security_group_ids == [new]


def test_l0_security_group_ids_look_like_real_ones_and_names_are_reusable_after_delete():
    fake = FakeCloud(SimClock())
    first = fake.create(spec("security_group", SG))
    assert first.startswith("sg-") and len(first) == len("sg-") + 8
    fake.delete(first)
    second = fake.create(spec("security_group", SG))                                # 지운 뒤에는 같은 이름을 다시 쓸 수 있다
    assert second != first
