"""D1 — 역할 사용처 확인: 살아 있는 함수가 쓰는 역할은 삭제를 **보류**하고, 쓰는 곳을 확인할 수 없어도 보류한다(fail-closed).

배경: 이전 게이트는 역할을 승인·범위(`env=test`)만 보고 허용했다. 함수 하나가 지워져도 같은 역할을 쓰는 다른 함수가 살아 있으면 그 함수가
실행 권한을 잃는다(2026-11-22(일) 가상 AWS 시험에서 재현, `docs/06_qa-release/게이트-공유역할-시험-20261122.md`).
이 시험은 모의 환경(L0 가짜 클라우드, L1 moto)에서만 돈다. 실제 AWS에서의 동작은 확인하지 않았다(⬜).
"""
from datetime import datetime, timedelta, timezone
import io
import sys
import zipfile

import boto3
import pytest
from moto import mock_aws

from server_guard import gate
from server_guard.backup import BackupVerifier
from server_guard.executor import IntentLog, execute_delete
from server_guard.gate import Approval, Ledger, Verdict, evaluate_delete
from server_guard.model import Function, InstanceProfile, ResourceSpec
from server_guard.port import AccessDenied, CloudUnavailable

from conftest import World
from test_contract_l0_vs_l1 import MotoBackend


def _role_world(*, users=(), role="shared-role"):
    """역할 `role`을 두고, `users`의 함수들이 그 역할을 쓴다. 반환: (world, 역할 ID)."""
    w = World()
    w.fake.add_role(role, tags={"env": "test"})
    for name, role_name in users:
        w.fake.add_function(name, role=role_name, tags={"env": "test"})
    return w, role


def _decide(w, rid):
    return evaluate_delete(cloud=w.cloud, ledger=w.ledger, **w.gate(w.approval(rid), rid))


# ---- L0: 판정 ----

def _hold_with_profile(w, role, profile="prof-a"):
    """인스턴스 프로파일 `profile`이 역할 `role`을 담는다(서버를 띄울 때 쓰는 권한 묶음)."""
    w.fake.create(ResourceSpec("instance_profile", profile, {"env": "test"}, {"role": role}))


def test_role_held_by_an_instance_profile_is_held_with_the_profile_name():
    """인스턴스 프로파일이 담고 있는 역할도 사용 중이다 — 함수만 보던 이전 판정은 이 경우 ALLOW했다(이전 「알려진 한계」 시험)."""
    w, rid = _role_world()
    _hold_with_profile(w, rid)
    d = _decide(w, rid)
    assert (d.verdict, d.code, d.reasons) == (Verdict.HOLD, "role_in_use", ("role_in_use:instance_profile:prof-a",))


def test_functions_and_profiles_are_listed_together_sorted():
    w, rid = _role_world(users=[("fn-b", "shared-role")])
    _hold_with_profile(w, rid)
    assert _decide(w, rid).reasons == ("role_in_use:fn-b", "role_in_use:instance_profile:prof-a")


def test_profile_holding_another_role_does_not_block():
    w, rid = _role_world()
    w.fake.add_role("another-role", tags={"env": "test"})
    _hold_with_profile(w, "another-role")
    assert _decide(w, rid).verdict is Verdict.ALLOW


def test_profile_whose_role_is_unknown_holds_but_an_empty_profile_does_not():
    """역할을 알 수 없는 프로파일(`role=None`)은 이 역할을 담았을 수 있으므로 보류한다. 빈 프로파일(`role=""`)은 이 역할을 담지 않는다."""
    from server_guard.model import InstanceProfile
    w, rid = _role_world()
    real = w.fake.list_inventory

    def with_profile(role):
        def listing(kinds=None):
            if kinds is not None and "instance_profile" in kinds:
                return [InstanceProfile(id="prof-x", tags={"env": "test"}, created_at=w.clock.now(), created_by="human", role=role)]
            return real(kinds)
        return listing
    w.fake.list_inventory = with_profile(None)
    assert _decide(w, rid).code == "role_usage_unknown"
    w.fake.list_inventory = with_profile("")
    assert _decide(w, rid).verdict is Verdict.ALLOW


def test_moto_empty_profile_reads_as_empty_not_unknown(moto_b):
    """L1: 역할이 없는 프로파일은 어댑터가 빈 문자열로 돌려준다(이전에는 None이라 '알 수 없음'과 구분되지 않았다)."""
    b = moto_b
    b.iam.create_instance_profile(InstanceProfileName="empty-profile")
    profiles = [p for p in b.cloud.list_inventory(["instance_profile"]) if isinstance(p, InstanceProfile)]
    assert [(p.id, p.role) for p in profiles] == [("empty-profile", "")]


def test_profile_lookup_failure_holds_as_unknown():
    """프로파일 목록을 읽지 못하면(예: 정리용 정책 v03에는 프로파일 조회 권한이 없다) 「쓰는 곳이 없다」로 읽지 않고 보류한다."""
    w, rid = _role_world()
    real = w.fake.list_inventory

    def no_profiles(kinds=None):
        if kinds is not None and "instance_profile" in kinds:
            raise AccessDenied("iam:ListInstanceProfiles")
        return real(kinds)
    w.fake.list_inventory = no_profiles
    assert _decide(w, rid).code == "role_usage_unknown"


def test_role_used_by_a_live_function_is_held_with_the_function_name():
    w, rid = _role_world(users=[("fn-b", "shared-role")])
    d = _decide(w, rid)
    assert (d.verdict, d.code) == (Verdict.HOLD, "role_in_use")
    assert d.reasons == ("role_in_use:fn-b",)


def test_all_users_are_listed_sorted():
    w, rid = _role_world(users=[("fn-z", "shared-role"), ("fn-a", "shared-role"), ("other", "another-role")])
    assert _decide(w, rid).reasons == ("role_in_use:fn-a", "role_in_use:fn-z")


def test_held_role_is_not_deleted_and_the_approval_is_not_spent():
    w, rid = _role_world(users=[("fn-b", "shared-role")])
    ap = w.approval(rid)
    res = execute_delete(cloud=w.cloud, ledger=w.ledger, intents=IntentLog(), **w.gate(ap, rid))
    assert res.status == "HELD" and res.decision.code == "role_in_use"
    assert [r.id for r in w.fake.list_inventory(["role"])] == [rid]          # 역할은 그대로
    assert ap.request_id not in w.ledger.spent                                # 승인은 쓰이지 않음(사용처가 사라지면 다시 쓸 수 있다)


def test_unused_role_is_still_allowed_no_over_blocking():
    w, rid = _role_world(users=[("fn-b", "another-role")])
    assert (_decide(w, rid).verdict, _decide(w, rid).code) == (Verdict.ALLOW, "ok")


def test_role_is_allowed_once_the_last_function_using_it_is_gone():
    w, rid = _role_world(users=[("fn-b", "shared-role")])
    assert _decide(w, rid).verdict is Verdict.HOLD
    w.fake.human_delete("fn-b")
    assert _decide(w, rid).verdict is Verdict.ALLOW


@pytest.mark.parametrize("user_role", ["shared-role-2", "xshared-role", "shared"])
def test_similar_role_names_do_not_block(user_role):
    """이름이 비슷한 다른 역할을 쓰는 함수는 이 역할의 사용처가 아니다(부분 문자열 비교로 과잉 차단하지 않는다)."""
    w, rid = _role_world(users=[("fn-b", user_role)])
    assert _decide(w, rid).verdict is Verdict.ALLOW


# ---- L0: 확인할 수 없으면 보류(fail-closed) ----

@pytest.mark.parametrize("kind", ["fail_before", "timeout_before"])
def test_lookup_failure_holds(kind):
    w, rid = _role_world()
    w.cloud.inject("list_inventory", kind, times=1)
    d = _decide(w, rid)
    assert (d.verdict, d.code) == (Verdict.HOLD, "role_usage_unknown")


def test_access_denied_on_function_listing_holds(monkeypatch):
    """함수 목록을 읽을 권한이 없는 자격이면 '쓰는 곳 없음'으로 읽지 않고 보류한다."""
    w, rid = _role_world()

    def denied(self, kinds=None):
        raise AccessDenied("lambda:ListFunctions")
    monkeypatch.setattr(type(w.fake), "list_inventory", denied)
    d = _decide(w, rid)
    assert (d.verdict, d.code) == (Verdict.HOLD, "role_usage_unknown")


def test_function_whose_role_is_unknown_holds():
    """어떤 함수가 쓰는 역할을 모르면 이 역할이 그 함수의 역할이 아니라고 단정할 수 없다 → 보류."""
    w, rid = _role_world(users=[("mystery", None)])
    d = _decide(w, rid)
    assert (d.verdict, d.code) == (Verdict.HOLD, "role_usage_unknown")


def test_other_kinds_do_not_depend_on_the_function_listing():
    """사용처 확인은 역할에만 적용한다 — 함수 목록을 읽지 못해도 빈 로그 그룹의 삭제 판정은 그대로다."""
    w = World()
    lid = w.fake.add_log_group("/sg/app", stored_bytes=0, tags={"env": "test"})
    w.cloud.inject("list_inventory", "fail_before", times=5)
    assert _decide(w, lid).verdict is Verdict.ALLOW


# ---- L1: moto(실제 boto3 호출 경로) ----

@pytest.fixture
def moto_b(monkeypatch):
    for k, v in {"AWS_ACCESS_KEY_ID": "testing", "AWS_SECRET_ACCESS_KEY": "testing", "AWS_SESSION_TOKEN": "testing",
                 "AWS_DEFAULT_REGION": "ap-northeast-2", "AWS_CONFIG_FILE": "/nonexistent",
                 "AWS_SHARED_CREDENTIALS_FILE": "/nonexistent"}.items():
        monkeypatch.setenv(k, v)
    with mock_aws():
        yield MotoBackend()


def _zip() -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("index.py", "def handler(event, context):\n    return 1\n")
    return buf.getvalue()


def _make_function(b, name: str, role_arn: str) -> None:
    b.cloud.lam.create_function(FunctionName=name, Runtime="python3.12", Role=role_arn, Handler="index.handler",
                                Code={"ZipFile": _zip()})


def _moto_gate(b, rid):
    now = datetime.now(timezone.utc)
    ap = Approval(request_id=f"req-{rid}", resource_id=rid, action="delete", approver="owner",
                  issued_at=now, expires_at=now + timedelta(hours=1), policy_version="v1")
    return dict(verifier=BackupVerifier(b.cloud, lambda: now), approval=ap, resource_id=rid, action="delete", now=now,
                policy_version="v1", approvers=frozenset({"owner"}), max_backup_age=timedelta(hours=24))


def test_moto_shared_role_is_held_then_allowed_after_the_function_is_gone(moto_b):
    b = moto_b
    b.role("shared-role", {"env": "test"})
    arn = b.iam.get_role(RoleName="shared-role")["Role"]["Arn"]
    _make_function(b, "fn-b", arn)
    d = evaluate_delete(cloud=b.cloud, ledger=Ledger(), **_moto_gate(b, "shared-role"))
    assert (d.verdict, d.code, d.reasons) == (Verdict.HOLD, "role_in_use", ("role_in_use:fn-b",))
    res = execute_delete(cloud=b.cloud, ledger=Ledger(), intents=IntentLog(), **_moto_gate(b, "shared-role"))
    assert res.status == "HELD"
    assert b.iam.get_role(RoleName="shared-role")["Role"]["RoleName"] == "shared-role"
    b.cloud.lam.delete_function(FunctionName="fn-b")
    held = evaluate_delete(cloud=b.cloud, ledger=Ledger(), **_moto_gate(b, "shared-role"))
    assert (held.verdict, held.code) == (Verdict.HOLD, "role_lambda_region_unverified")      # 다른 리전의 함수를 배제하지 못한다(D-101 ④) — 소유자가 리전을 보장하기 전에는 보류
    b.cloud.function_scope_is_complete = True                                                  # 소유자가 「`function_regions`가 모든 리전」이라고 알려 준 경우
    assert evaluate_delete(cloud=b.cloud, ledger=Ledger(), **_moto_gate(b, "shared-role")).verdict is Verdict.ALLOW


def test_moto_role_with_a_path_is_matched_by_name(moto_b):
    """역할 ARN에 경로(`/service-role/`)가 있어도 마지막 이름으로 비교한다."""
    b = moto_b
    b.iam.create_role(RoleName="pathed-role", Path="/service-role/", Tags=[{"Key": "env", "Value": "test"}],
                      AssumeRolePolicyDocument='{"Version":"2012-10-17","Statement":[]}')
    arn = b.iam.get_role(RoleName="pathed-role")["Role"]["Arn"]
    assert "/service-role/pathed-role" in arn
    _make_function(b, "fn-p", arn)
    assert evaluate_delete(cloud=b.cloud, ledger=Ledger(), **_moto_gate(b, "pathed-role")).code == "role_in_use"


def test_moto_default_inventory_does_not_read_functions(moto_b, monkeypatch):
    """기본 전체 조회(`list_inventory()`·`get`)는 함수 목록을 읽지 않는다 — `lambda:ListFunctions`가 없는 자격의 다른 판정이 깨지지 않게 한다."""
    b = moto_b
    b.role("some-role", {"env": "test"})

    def boom(*a, **k):
        raise AssertionError("함수 목록을 읽었다")
    monkeypatch.setattr(b.cloud.lam, "get_paginator", boom)
    inv = b.cloud.list_inventory()
    assert "some-role" in [r.id for r in inv] and not any(r.kind == "function" for r in inv)
    assert b.cloud.get("some-role").id == "some-role"


def test_moto_function_in_another_region_is_only_seen_when_that_region_is_configured(moto_b):
    """기본은 어댑터의 리전만 본다(다른 리전 함수는 못 봄 = 알려진 한계). `function_regions`에 넣으면 합쳐서 보고, 한 리전이라도 조회 실패면 보류한다."""
    from server_guard.boto3_cloud import Boto3Cloud
    b = moto_b
    b.role("shared-role", {"env": "test"})
    arn = b.iam.get_role(RoleName="shared-role")["Role"]["Arn"]
    boto3.client("lambda", region_name="us-east-1").create_function(
        FunctionName="fn-us", Runtime="python3.12", Role=arn, Handler="index.handler", Code={"ZipFile": _zip()})
    unproven = evaluate_delete(cloud=b.cloud, ledger=Ledger(), **_moto_gate(b, "shared-role"))
    assert (unproven.verdict, unproven.code) == (Verdict.HOLD, "role_lambda_region_unverified")   # 기본은 어댑터 리전만 본다 — 다른 리전 함수를 배제하지 못하므로 Lambda용 역할은 보류(D-101 ④)
    wide = Boto3Cloud("ap-northeast-2", function_regions=["ap-northeast-2", "us-east-1"])
    kw = {**_moto_gate(b, "shared-role"), "verifier": BackupVerifier(wide, lambda: datetime.now(timezone.utc))}
    d = evaluate_delete(cloud=wide, ledger=Ledger(), **kw)
    assert (d.verdict, d.code, d.reasons) == (Verdict.HOLD, "role_in_use", ("role_in_use:fn-us@us-east-1",))
    broken = Boto3Cloud("ap-northeast-2", function_regions=["ap-northeast-2", "nowhere-1"])
    kw = {**_moto_gate(b, "shared-role"), "verifier": BackupVerifier(broken, lambda: datetime.now(timezone.utc))}
    assert evaluate_delete(cloud=broken, ledger=Ledger(), **kw).code == "role_usage_unknown"


def test_role_used_only_by_an_instance_profile_is_held(moto_b):
    """역할이 인스턴스 프로파일에만 붙어 있고 그 역할을 쓰는 함수가 없어도 사용 중으로 보고 보류한다(L1 moto).
    이전에는 `role_users`가 함수만 읽어 이 경우를 ALLOW했고, 이 시험이 그 한계를 고정하고 있었다."""
    b = moto_b
    b.role("profile-only-role", {"env": "test"})
    b.cloud.create(ResourceSpec("instance_profile", "profile-only-profile", {"env": "test"}, {"role": "profile-only-role"}))
    profiles = [p for p in b.cloud.list_inventory(["instance_profile"]) if isinstance(p, InstanceProfile)]
    assert [(p.id, p.role) for p in profiles] == [("profile-only-profile", "profile-only-role")]  # 전제: 프로파일이 이 역할을 실제로 가리킴
    d = evaluate_delete(cloud=b.cloud, ledger=Ledger(), **_moto_gate(b, "profile-only-role"))
    assert (d.verdict, d.code, d.reasons) == (Verdict.HOLD, "role_in_use", ("role_in_use:instance_profile:profile-only-profile",))


def test_moto_explicit_function_listing_returns_role_names(moto_b):
    b = moto_b
    b.role("r1", {"env": "test"})
    _make_function(b, "fn-1", b.iam.get_role(RoleName="r1")["Role"]["Arn"])
    fns = b.cloud.list_inventory(["function"])
    assert [(f.id, f.role_id) for f in fns if isinstance(f, Function)] == [("fn-1", "r1")]


def test_unclassified_client_error_on_function_listing_holds_instead_of_crashing(moto_b, monkeypatch):
    """함수 목록 조회가 변환표에 없는 오류 코드(예: InternalFailure)를 내도 예외로 중단하지 않고 `role_usage_unknown`으로 보류한다(자동 리뷰 지적)."""
    from botocore.exceptions import ClientError
    b = moto_b
    b.role("some-role", {"env": "test"})

    def boom(*a, **k):
        raise ClientError({"Error": {"Code": "WeirdUnmappedFailure", "Message": "x"}}, "ListFunctions")
    monkeypatch.setattr(b.cloud.lam, "get_paginator", boom)
    d = evaluate_delete(cloud=b.cloud, ledger=Ledger(), **_moto_gate(b, "some-role"))
    assert (d.verdict, d.code) == (Verdict.HOLD, "role_usage_unknown")
    res = execute_delete(cloud=b.cloud, ledger=Ledger(), intents=IntentLog(), **_moto_gate(b, "some-role"))
    assert res.status == "HELD"                                                  # 예외 없이 끝나고 삭제되지 않는다
    assert b.iam.get_role(RoleName="some-role")["Role"]["RoleName"] == "some-role"


def test_adapter_maps_function_listing_errors_to_cloud_errors(moto_b, monkeypatch):
    from botocore.exceptions import ClientError, ReadTimeoutError
    from server_guard.port import AccessDenied, CloudError, CloudUnavailable
    b = moto_b
    for exc, expected in ((ClientError({"Error": {"Code": "AccessDeniedException"}}, "ListFunctions"), AccessDenied),
                          (ClientError({"Error": {"Code": "WeirdUnmappedFailure"}}, "ListFunctions"), CloudUnavailable),
                          (ReadTimeoutError(endpoint_url="http://x"), CloudError)):
        def boom(*a, _e=exc, **k):
            raise _e
        monkeypatch.setattr(b.cloud.lam, "get_paginator", boom)
        with pytest.raises(expected):
            b.cloud.list_inventory(["function"])


def test_unexpected_exception_from_the_lookup_also_holds():
    """사용처 조회가 어떤 예외를 내든(예상 밖 오류 포함) 게이트는 보류한다 — 확인하지 못한 것을 허용으로 읽지 않는다."""
    w, rid = _role_world()

    def boom(self, kinds=None):
        raise RuntimeError("예상 밖")
    import types
    w.fake.list_inventory = types.MethodType(boom, w.fake)
    assert _decide(w, rid).code == "role_usage_unknown"


# ---- 변조 시험: 이 검사를 망가뜨리면 위 시나리오가 잡아내는가 ----

def scenario_failures() -> list[str]:
    """핵심 시나리오를 돌려 어긋난 것을 모은다(예외도 실패로 센다)."""
    bad: list[str] = []

    def check(name, fn):
        try:
            if not fn():
                bad.append(name)
        except Exception as exc:   # noqa: BLE001 — 변조된 코드가 예외로 새도 '잡았다'가 아니라 시나리오 실패로 센다
            bad.append(f"{name}:{type(exc).__name__}")

    w, rid = _role_world(users=[("fn-b", "shared-role")])
    check("in_use_is_held", lambda: _decide(w, rid).code == "role_in_use")
    w2, rid2 = _role_world(users=[("fn-b", "another-role")])
    check("unused_is_allowed", lambda: _decide(w2, rid2).verdict is Verdict.ALLOW)
    w3, rid3 = _role_world(users=[("fn-b", "shared-role-2")])
    check("similar_name_not_blocked", lambda: _decide(w3, rid3).verdict is Verdict.ALLOW)
    w4, rid4 = _role_world()
    w4.cloud.inject("list_inventory", "fail_before", times=1)
    check("lookup_failure_holds", lambda: _decide(w4, rid4).code == "role_usage_unknown")
    w5, rid5 = _role_world(users=[("mystery", None)])
    check("unknown_function_role_holds", lambda: _decide(w5, rid5).code == "role_usage_unknown")
    w6, rid6 = _role_world()

    def _boom(kinds=None):
        raise RuntimeError("예상 밖")
    w6.fake.list_inventory = _boom
    check("unexpected_error_holds", lambda: _decide(w6, rid6).code == "role_usage_unknown")
    w7, rid7 = _role_world()
    _hold_with_profile(w7, rid7)
    check("profile_holder_is_held", lambda: _decide(w7, rid7).code == "role_in_use")
    return bad


def test_scenarios_pass_on_the_real_code():
    assert scenario_failures() == []


def _swallow_errors(real):
    def mutant(cloud, role_id):
        try:
            return real(cloud, role_id)
        except Exception:   # noqa: BLE001 — 변조: 확인 실패를 '사용처 없음'으로 읽는다(fail-open)
            return []
    return mutant


def _substring_match(cloud, role_id):
    return sorted(f.id for f in cloud.list_inventory(["function"]) if f.role_id and role_id in f.role_id)   # 변조: 부분 문자열 비교


def _ignore_unknown(cloud, role_id):
    return sorted(f.id for f in cloud.list_inventory(["function"]) if f.role_id == role_id)   # 변조: 역할을 모르는 함수를 건너뜀


def _block_everything(cloud, role_id):
    return sorted(f.id for f in cloud.list_inventory(["function"]))                      # 변조: 역할을 보지 않고 모든 함수를 사용처로 셈


def _functions_only(cloud, role_id):
    """변조: 이전 구현 — 함수만 보고 인스턴스 프로파일은 보지 않는다."""
    users = []
    for f in cloud.list_inventory(["function"]):
        if not isinstance(f, Function) or f.role_id is None:
            raise CloudUnavailable("function_role_unknown")
        if f.role_id == role_id:
            users.append(f.id)
    return sorted(users)


MUTANTS = {
    "항상 사용처 없음": lambda real: (lambda cloud, role_id: []),
    "확인 실패를 없음으로 읽음(fail-open)": _swallow_errors,
    "부분 문자열 비교": lambda real: _substring_match,
    "역할을 모르는 함수 건너뜀": lambda real: _ignore_unknown,
    "역할을 보지 않고 전부 사용처로 셈": lambda real: _block_everything,
    "인스턴스 프로파일을 보지 않음(이전 구현)": lambda real: _functions_only,
}


@pytest.mark.parametrize("name", list(MUTANTS))
def test_mutants_are_caught(name, monkeypatch):
    monkeypatch.setattr(gate, "role_users", MUTANTS[name](gate.role_users))
    assert scenario_failures() != [], f"변조 '{name}'를 시험이 잡지 못했다"


def test_role_branch_mutant_that_skips_the_check_is_caught(monkeypatch):
    """게이트의 역할 분기에서 확인을 빼면(승인·범위만 보고 허용) 사용 중인 역할 시나리오가 실패한다."""
    real = evaluate_delete

    def mutant(**kw):
        d = real(**kw)
        return gate.Decision(Verdict.ALLOW, "ok", ("ok",)) if d.code in ("role_in_use", "role_usage_unknown") else d
    monkeypatch.setattr(sys.modules[__name__], "evaluate_delete", mutant)
    assert scenario_failures() != []
