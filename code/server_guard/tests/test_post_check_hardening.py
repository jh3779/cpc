"""리뷰 #64(3-3) — 생성 뒤 재확인이 **실제로 읽은 값**을 승인된 구성과 대조하는지: 신뢰 정책 전체·인라인 정책·정책 목록 페이지·권한 경계·필수 태그·인스턴스 유형·공인 IP.
확인할 수 없는 값은 정상으로 보지 않는다(`post_check_unavailable`). moto 안에서만 돈다 — 실제 AWS에서는 확인하지 않았다 ⬜."""
from __future__ import annotations

import json
from datetime import datetime, timezone

import pytest
from botocore.exceptions import ClientError

from server_guard.model import Instance, ResourceSpec
from server_guard.provision import SSM_POLICY_ARN, _post_check
from test_boto3_access_resources import IamWithManagedPolicies, PROFILE, ROLE, SG, TAGS, spec  # noqa: F401
from test_provision import moto_world  # noqa: F401

BOUNDARY = "arn:aws:iam::123456789012:policy/sg-start-boundary"


@pytest.fixture
def cloud(moto_world):
    moto_world.iam = IamWithManagedPolicies(moto_world.iam)
    return moto_world


def make_role(cloud):
    s = spec("role", ROLE, trust_service="ec2.amazonaws.com", managed_policy_arns=[SSM_POLICY_ARN])
    cloud.create(s)
    return s


def trust(*statements):
    return json.dumps({"Version": "2012-10-17", "Statement": list(statements)})


EC2 = {"Effect": "Allow", "Principal": {"Service": "ec2.amazonaws.com"}, "Action": "sts:AssumeRole"}


def test_a_clean_role_passes_the_recheck(cloud):
    s = make_role(cloud)
    assert _post_check(cloud, s, ROLE) == []


def test_an_extra_aws_principal_in_the_trust_policy_is_a_deviation(cloud):
    s = make_role(cloud)
    cloud.iam.update_assume_role_policy(RoleName=ROLE, PolicyDocument=trust(EC2, {"Effect": "Allow", "Principal": {"AWS": "arn:aws:iam::123456789012:root"}, "Action": "sts:AssumeRole"}))
    assert any(d.startswith("trust_policy_clean_mismatch") for d in _post_check(cloud, s, ROLE))


def test_a_trust_policy_condition_or_extra_action_is_a_deviation(cloud):
    s = make_role(cloud)
    cloud.iam.update_assume_role_policy(RoleName=ROLE, PolicyDocument=trust({**EC2, "Action": ["sts:AssumeRole", "sts:TagSession"]}))
    assert any(d.startswith("trust_policy_clean_mismatch") for d in _post_check(cloud, s, ROLE))


def test_an_unexpected_inline_policy_is_a_deviation(cloud):
    s = make_role(cloud)
    cloud.iam.put_role_policy(RoleName=ROLE, PolicyName="extra", PolicyDocument=json.dumps({"Version": "2012-10-17", "Statement": [{"Effect": "Allow", "Action": "s3:*", "Resource": "*"}]}))
    assert any(d.startswith("inline_policies_mismatch") for d in _post_check(cloud, s, ROLE))


def test_a_second_page_of_attached_policies_is_read(cloud):
    s = make_role(cloud)
    inner = cloud.iam

    class Paged:
        def __getattr__(self, n):
            return getattr(inner, n)

        def list_attached_role_policies(self, RoleName, Marker=None):
            if Marker is None:
                return {"AttachedPolicies": [{"PolicyName": "AmazonSSMManagedInstanceCore", "PolicyArn": SSM_POLICY_ARN}], "IsTruncated": True, "Marker": "m2"}
            return {"AttachedPolicies": [{"PolicyName": "AdministratorAccess", "PolicyArn": "arn:aws:iam::aws:policy/AdministratorAccess"}], "IsTruncated": False}
    cloud.iam = Paged()
    assert any(d.startswith("managed_policy_arns_mismatch") for d in _post_check(cloud, s, ROLE))


def test_a_truncated_policy_list_without_a_marker_is_unknown_not_clean(cloud):
    s = make_role(cloud)
    inner = cloud.iam

    class Broken:
        def __getattr__(self, n):
            return getattr(inner, n)

        def list_attached_role_policies(self, RoleName, Marker=None):
            return {"AttachedPolicies": [{"PolicyName": "AmazonSSMManagedInstanceCore", "PolicyArn": SSM_POLICY_ARN}], "IsTruncated": True}
    cloud.iam = Broken()
    out = _post_check(cloud, s, ROLE)
    assert out                                                                         # 정상으로 통과하지 않는다(이탈 또는 확인 불가)


def test_a_missing_permissions_boundary_is_a_deviation_when_the_adapter_requires_one(cloud):
    s = make_role(cloud)                                                              # 경계 없이 만들어졌다
    cloud.role_permissions_boundary = BOUNDARY                                        # 승인된 구성은 경계가 있어야 한다
    assert any(d.startswith("permissions_boundary_mismatch") for d in _post_check(cloud, s, ROLE))


@pytest.mark.parametrize("op", ["missing", "changed"])
def test_a_required_tag_that_is_missing_or_different_is_a_deviation(cloud, op):
    s = make_role(cloud)
    if op == "missing":
        cloud.iam.untag_role(RoleName=ROLE, TagKeys=["owner"])
        want = "tag_missing:owner"
    else:
        cloud.iam.tag_role(RoleName=ROLE, Tags=[{"Key": "owner", "Value": "someone-else"}])
        want = "tag_mismatch:owner"
    assert any(d.startswith(want) for d in _post_check(cloud, s, ROLE))


def test_an_unreadable_instance_type_is_not_treated_as_normal(cloud, monkeypatch):
    s = ResourceSpec("instance", "srv", dict(TAGS), {"instance_type": "t3.micro"})
    got = Instance(id="i-1", tags=dict(TAGS), created_at=datetime.now(timezone.utc), instance_type="", public_ip=False)
    monkeypatch.setattr(cloud, "get", lambda rid, kind=None: got)
    assert any(d.startswith("post_check_unavailable:instance.instance_type") for d in _post_check(cloud, s, "i-1"))


def test_a_requested_public_ip_that_is_not_attached_is_a_deviation(cloud, monkeypatch):
    s = ResourceSpec("instance", "srv", dict(TAGS), {"instance_type": "t3.micro", "public_ip": True})
    got = Instance(id="i-1", tags=dict(TAGS), created_at=datetime.now(timezone.utc), instance_type="t3.micro", public_ip=False)
    monkeypatch.setattr(cloud, "get", lambda rid, kind=None: got)
    assert any(d.startswith("public_ip_missing") for d in _post_check(cloud, s, "i-1"))


# ---- 어댑터가 태그를 읽지 않는 종류(로그 그룹·함수)는 필수 태그 대조에서 '없음'으로 오판하면 안 된다 ----
def test_a_log_group_created_by_the_adapter_passes_the_recheck_although_the_adapter_does_not_read_its_tags(cloud):
    """웹 화면 모의 실행에서 드러난 결함: L1 어댑터는 로그 그룹 태그를 읽지 않아(`tags={}`) 필수 태그 대조가 `tag_missing`으로 이탈 처리했다."""
    s = ResourceSpec("log_group", "/sg/web-demo-run0001/app", dict(TAGS), {"retention_days": 14})
    rid = cloud.create(s)
    assert cloud.get(rid).tags == {}                                                       # 전제: 어댑터는 로그 그룹 태그를 읽지 않는다
    assert _post_check(cloud, s, rid) == []


def test_a_function_whose_tags_the_adapter_does_not_read_is_not_reported_as_missing_tags(cloud, monkeypatch):
    from server_guard.model import Function
    s = ResourceSpec("function", "sg-demo-fn", dict(TAGS), {})
    monkeypatch.setattr(cloud, "get", lambda rid, kind=None: Function(id="sg-demo-fn", tags={}, created_at=datetime.now(timezone.utc), role_id=None))
    assert _post_check(cloud, s, "sg-demo-fn") == []


def test_kinds_whose_tags_are_read_still_report_missing_tags(cloud):
    """대조 대상을 줄인 것이 읽을 수 있는 종류의 검사까지 약하게 만들지 않는다."""
    s = make_role(cloud)
    cloud.iam.untag_role(RoleName=ROLE, TagKeys=["owner"])
    assert any(d.startswith("tag_missing:owner") for d in _post_check(cloud, s, ROLE))


# ---- 자동 리뷰 #71 후속: "읽지 않는다"는 어댑터의 속성이다 — 종류 이름만으로 모든 어댑터의 태그 검사를 끄면 안 된다 ----
def test_an_adapter_that_reads_log_group_tags_is_still_checked_for_missing_tags():
    """L0(가짜 클라우드)는 로그 그룹 태그를 읽어 돌려준다. 그런 어댑터에서는 태그가 빠진 로그 그룹을 이탈로 잡아야 한다(이전에는 종류만 보고 건너뛰었다)."""
    from server_guard.clock import SimClock
    from server_guard.fake_cloud import FakeCloud
    fake = FakeCloud(SimClock(datetime.now(timezone.utc)))
    s = ResourceSpec("log_group", "/sg/web-demo-run0001/app", dict(TAGS), {"retention_days": 14})
    rid = fake.create(s)
    assert getattr(fake, "TAGS_NOT_READ", frozenset()) == frozenset()                    # 전제: 이 어댑터는 모든 종류의 태그를 읽는다
    fake.set_tag(rid, "owner", "someone-else")
    assert any(d.startswith("tag_mismatch:owner") for d in _post_check(fake, s, rid))


def test_an_adapter_that_reads_function_tags_reports_a_function_with_no_tags(cloud, monkeypatch):
    from server_guard.model import Function
    s = ResourceSpec("function", "sg-demo-fn", dict(TAGS), {})
    monkeypatch.setattr(type(cloud), "TAGS_NOT_READ", frozenset(), raising=False)         # 태그를 읽는 어댑터라고 선언하면 '없음'은 '없음'이다
    monkeypatch.setattr(cloud, "get", lambda rid, kind=None: Function(id="sg-demo-fn", tags={}, created_at=datetime.now(timezone.utc), role_id=None))
    assert any(d.startswith("tag_missing:") for d in _post_check(cloud, s, "sg-demo-fn"))


def test_the_boto3_adapter_declares_the_kinds_whose_tags_it_does_not_read():
    from server_guard.boto3_cloud import Boto3Cloud
    assert Boto3Cloud.TAGS_NOT_READ == frozenset({"log_group", "function"})


# ---------- (확인용, 새 코드 아님) #58 R01: DB 쪽은 조회 실패를 자원 부재로 처리하지 않는 기존 동작이 그대로다 ----------
def test_a_db_instance_post_check_still_reports_unavailable_when_rds_is_denied(cloud, monkeypatch):
    """역할·인스턴스 프로파일은 `get(new_id, kind=spec.kind)` 힌트로 RDS 의존을 없앴지만(R01), `kind="db_instance"`는
    당연히 그대로 RDS를 묻는다 — DB 생성의 재확인은 RDS 조회가 막히면 여전히 `post_check_unavailable`로 끝나야 한다
    (조회 실패를 자원 부재로 처리하지 않는다는 원칙은 DB 쪽에서는 그대로 유지된다)."""
    s = ResourceSpec("db_instance", "sg-demo-db", dict(TAGS), {"engine": "postgres"})

    def denied(*a, **k):
        raise ClientError({"Error": {"Code": "AccessDenied", "Message": "x"}}, "DescribeDBInstances")
    monkeypatch.setattr(cloud.rds, "describe_db_instances", denied)
    assert any(d.startswith("post_check_unavailable") for d in _post_check(cloud, s, "sg-demo-db"))


# ---- 실제 AWS 첫 C4 실행(2026-11-30 22:20 KST): 만든 지 0.3초 뒤에 공인 IP를 읽어 `public_ip_missing` — `pending` 상태에는 아직 안 보인다 ----
def _ip_stub(sequence):
    """get()이 돌려줄 인스턴스 상태 순서를 정해 둔 가짜 어댑터. 마지막 값을 반복한다."""
    class Stub:
        calls = 0

        def get(self, rid, kind=None):
            got = sequence[min(self.calls, len(sequence) - 1)]
            self.calls += 1
            if isinstance(got, Exception):
                raise got
            return got
    return Stub()


def _srv(state, ip):
    return Instance(id="i-1", tags=dict(TAGS), created_at=datetime.now(timezone.utc), instance_type="t3.micro", public_ip=ip, state=state)


def test_a_pending_instance_gets_time_to_show_its_public_ip(monkeypatch):
    from server_guard import provision
    sleeps: list[float] = []
    monkeypatch.setattr(provision, "_sleep", lambda s: sleeps.append(s))
    stub = _ip_stub([_srv("pending", False), _srv("pending", False), _srv("running", True)])
    s = ResourceSpec("instance", "srv", dict(TAGS), {"instance_type": "t3.micro", "public_ip": True})
    out = _post_check(stub, s, "i-1")
    assert not any(d.startswith("public_ip_missing") for d in out), out
    assert len(sleeps) == 2 and stub.calls == 3


def test_a_pending_instance_that_never_shows_an_ip_is_still_a_deviation_after_a_bounded_wait(monkeypatch):
    from server_guard import provision
    sleeps: list[float] = []
    monkeypatch.setattr(provision, "_sleep", lambda s: sleeps.append(s))
    stub = _ip_stub([_srv("pending", False)])
    s = ResourceSpec("instance", "srv", dict(TAGS), {"instance_type": "t3.micro", "public_ip": True})
    out = _post_check(stub, s, "i-1")
    assert any(d.startswith("public_ip_missing") for d in out), out
    assert 1 <= len(sleeps) <= 24 and sum(sleeps) <= 150           # 끝없이 기다리지 않는다


def test_a_running_instance_without_the_requested_ip_is_a_deviation_without_waiting(monkeypatch):
    from server_guard import provision
    sleeps: list[float] = []
    monkeypatch.setattr(provision, "_sleep", lambda s: sleeps.append(s))
    s = ResourceSpec("instance", "srv", dict(TAGS), {"instance_type": "t3.micro", "public_ip": True})
    out = _post_check(_ip_stub([_srv("running", False)]), s, "i-1")
    assert any(d.startswith("public_ip_missing") for d in out) and sleeps == []


def test_an_ip_nobody_asked_for_is_never_waited_for(monkeypatch):
    from server_guard import provision
    sleeps: list[float] = []
    monkeypatch.setattr(provision, "_sleep", lambda s: sleeps.append(s))
    s = ResourceSpec("instance", "srv", dict(TAGS), {"instance_type": "t3.micro"})
    _post_check(_ip_stub([_srv("pending", False)]), s, "i-1")
    assert sleeps == []


def test_an_unrequested_public_ip_that_appears_is_still_a_deviation(monkeypatch):
    from server_guard import provision
    monkeypatch.setattr(provision, "_sleep", lambda s: None)
    s = ResourceSpec("instance", "srv", dict(TAGS), {"instance_type": "t3.micro", "public_ip": False})
    out = _post_check(_ip_stub([_srv("running", True)]), s, "i-1")
    assert any(d.startswith("public_ip_on") for d in out)


def test_a_failed_reread_is_not_reported_as_a_missing_ip_and_is_retried_within_the_wait(monkeypatch):
    """#133 자동 리뷰: 다시 읽다가 일시 오류가 나면 직전(`pending`·IP 없음) 값으로 「IP가 안 붙었다」고 판정하던 결함. 이제는 남은 횟수 안에서 다시 시도하고,
    그 사이 `running`·IP가 보이면 정상이다."""
    from server_guard import provision
    sleeps: list[float] = []
    monkeypatch.setattr(provision, "_sleep", lambda s: sleeps.append(s))
    stub = _ip_stub([_srv("pending", False), RuntimeError("Throttling"), _srv("running", True)])
    s = ResourceSpec("instance", "srv", dict(TAGS), {"instance_type": "t3.micro", "public_ip": True})
    out = _post_check(stub, s, "i-1")
    assert not any(d.startswith(("public_ip_missing", "post_check_unavailable")) for d in out), out
    assert len(sleeps) == 2 and stub.calls == 3


def test_a_reread_that_keeps_failing_is_unavailable_not_a_missing_ip(monkeypatch):
    """끝내 최신 상태를 읽지 못하면 「읽지 못함」(`post_check_unavailable:instance.public_ip`)이다 — 낡은 값으로 `public_ip_missing`이라고 잘못 말하지 않는다. 대기는 유한하다."""
    from server_guard import provision
    sleeps: list[float] = []
    monkeypatch.setattr(provision, "_sleep", lambda s: sleeps.append(s))
    stub = _ip_stub([_srv("pending", False), RuntimeError("Throttling")])
    s = ResourceSpec("instance", "srv", dict(TAGS), {"instance_type": "t3.micro", "public_ip": True})
    out = _post_check(stub, s, "i-1")
    assert any(d.startswith("post_check_unavailable:instance.public_ip") for d in out), out
    assert not any(d.startswith("public_ip_missing") for d in out), out
    assert 1 <= len(sleeps) <= 24 and sum(sleeps) <= 150


def test_a_reread_error_after_a_fresh_pending_read_still_ends_as_missing_only_if_the_last_read_was_fresh(monkeypatch):
    """마지막으로 성공한 읽기가 최신(`pending`·IP 없음이 계속)이고 시간만 다 지났다면 기존처럼 이탈이다 — 오류가 끼었다 해도 마지막 읽기가 성공이면 판정한다."""
    from server_guard import provision
    monkeypatch.setattr(provision, "_sleep", lambda s: None)
    stub = _ip_stub([_srv("pending", False)] * 4 + [RuntimeError("x")] + [_srv("pending", False)] * 20)
    s = ResourceSpec("instance", "srv", dict(TAGS), {"instance_type": "t3.micro", "public_ip": True})
    out = _post_check(stub, s, "i-1")
    assert any(d.startswith("public_ip_missing") for d in out), out


def _slow_world(monkeypatch, per_call: float):
    """가짜 시계: `_sleep`과 `get()`이 시계를 진행시킨다 — 조회 한 번이 `per_call`초 걸리는 상황."""
    from server_guard import provision
    clock = [0.0]
    monkeypatch.setattr(provision, "_monotonic", lambda: clock[0])
    monkeypatch.setattr(provision, "_sleep", lambda s: clock.__setitem__(0, clock[0] + s))

    class Slow:
        calls = 0
        started: list[float] = []

        def __init__(self, outcome):
            self.outcome = outcome

        def get(self, rid, kind=None):
            Slow.calls += 1
            if Slow.calls > 1:                                             # 첫 조회는 재확인 시작 전의 읽기라 시간이 안 걸린다고 본다
                Slow.started.append(clock[0])                              # 이 조회가 **시작된** 시각(상한 안에서만 시작해야 한다)
                clock[0] += per_call
            if isinstance(self.outcome, Exception) and Slow.calls > 1:
                raise self.outcome
            return _srv("pending", False)
    return clock, Slow


def test_the_wait_is_bounded_by_elapsed_time_including_slow_lookups(monkeypatch):
    """#133 리뷰: 5초 × 12회만 세면 조회가 20초씩 걸릴 때 5분 가까이 걸려 정리 시작이 늦어진다. 이제는 실제 경과 60초를 넘기면 더 읽지 않는다."""
    clock, Slow = _slow_world(monkeypatch, per_call=20.0)
    stub = Slow(None)
    s = ResourceSpec("instance", "srv", dict(TAGS), {"instance_type": "t3.micro", "public_ip": True})
    out = _post_check(stub, s, "i-1")
    assert any(d.startswith("public_ip_missing") for d in out), out         # 마지막으로 읽은 값이 최신(pending·IP 없음)이라 이탈
    assert Slow.calls <= 5, Slow.calls                                        # 12번 읽지 않았다
    assert all(t < 60 for t in Slow.started), Slow.started                    # 새 조회는 60초 안에서만 시작했다(#133 4차 리뷰)
    assert clock[0] <= 60 + 20, clock[0]                                      # 진행 중이던 조회 한 번만 상한을 넘길 수 있다(어댑터 제한을 따른다)


def test_a_slow_lookup_that_fails_at_the_deadline_is_unavailable_not_missing(monkeypatch):
    clock, Slow = _slow_world(monkeypatch, per_call=25.0)
    stub = Slow(RuntimeError("timeout"))
    s = ResourceSpec("instance", "srv", dict(TAGS), {"instance_type": "t3.micro", "public_ip": True})
    out = _post_check(stub, s, "i-1")
    assert any(d.startswith("post_check_unavailable:instance.public_ip") for d in out), out
    assert not any(d.startswith("public_ip_missing") for d in out), out
    assert all(t < 60 for t in Slow.started), Slow.started
    assert clock[0] <= 60 + 25, clock[0]


def test_the_last_wait_is_cut_to_the_remaining_time_and_no_lookup_starts_after_the_deadline(monkeypatch):
    """#133 4차 리뷰: 종료 시각 1초 전에도 5초를 다 기다린 뒤 새 조회를 시작하던 문제. 대기는 남은 시간까지만이고, 대기로 시간이 차면 새 조회를 시작하지 않는다."""
    clock, Slow = _slow_world(monkeypatch, per_call=0.0)
    waits: list[float] = []
    from server_guard import provision
    real_sleep = provision._sleep
    monkeypatch.setattr(provision, "_sleep", lambda s: (waits.append(s), real_sleep(s)))
    Slow.started.clear()
    Slow.calls = 0
    clock[0] = 0.0
    s = ResourceSpec("instance", "srv", dict(TAGS), {"instance_type": "t3.micro", "public_ip": True})
    _post_check(Slow(None), s, "i-1")
    assert waits and max(waits) <= 5.0 and sum(waits) <= 60.0 + 1e-9, (waits, sum(waits))
    assert all(t < 60 for t in Slow.started), Slow.started
    assert clock[0] <= 60.0 + 1e-9, clock[0]
