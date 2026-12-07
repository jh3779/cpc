"""D-101 ④ IAM 역할 조건 강화(3/4) — 사용처가 없어도, 신뢰 정책의 주체가 EC2 또는 Lambda **서비스 하나뿐**이어야 열린다.
그 밖의 주체(다른 계정·사용자·연합·여러 서비스)나 조건이 붙은 신뢰 정책, 읽지 못한 신뢰 정책은 보류하고,
**확인한 리전 밖의 함수를 배제하지 못하는 Lambda용 역할**도 보류한다(실제 어댑터는 기본으로 자기 리전만 본다 — `function_scope_is_complete`가 거짓).
사용처 확인(함수·프로파일)은 이 조건보다 먼저 돌므로 `role_in_use`·`role_usage_unknown` 판정은 그대로다.
모의(L0)·moto(L1)에서만 돈다. 실제 AWS 동작은 확인하지 않았다(⬜)."""
import json

import pytest

from server_guard.gate import Verdict, evaluate_delete
from server_guard.model import ResourceSpec

from conftest import World
from test_contract_l0_vs_l1 import MotoBackend


def run(w, rid):
    return evaluate_delete(cloud=w.cloud, ledger=w.ledger, **w.gate(w.approval(rid), rid))


def role(w, name="r1", *, service="ec2.amazonaws.com", clean=True):
    w.fake.add_role(name, tags={"env": "test"})
    r = w.fake._resources[name]
    r.trust_service, r.trust_policy_clean = service, clean
    return name


@pytest.mark.parametrize("service", ["ec2.amazonaws.com"])
def test_a_role_trusting_only_ec2_with_no_users_is_allowed(service):
    w = World()
    d = run(w, role(w, service=service))
    assert (d.verdict, d.code) == (Verdict.ALLOW, "ok")


def test_a_lambda_role_is_allowed_only_when_the_adapter_covers_every_region():
    w = World()
    rid = role(w, service="lambda.amazonaws.com")
    assert run(w, rid).verdict is Verdict.ALLOW                       # 모의 환경은 리전이 하나뿐이라 모두 본 것으로 친다
    w.fake.function_scope_is_complete = False
    d = run(w, rid)
    assert (d.verdict, d.code) == (Verdict.HOLD, "role_lambda_region_unverified")


@pytest.mark.parametrize("service", ["states.amazonaws.com", "ecs-tasks.amazonaws.com", "ssm.amazonaws.com", None])
def test_any_other_trusted_principal_is_held(service):
    w = World()
    d = run(w, role(w, service=service, clean=False if service is None else True))
    assert (d.verdict, d.code) == (Verdict.HOLD, "role_trust_principal_not_allowed")


def test_a_trust_policy_with_extra_principals_or_conditions_is_held_even_when_one_service_matches():
    w = World()
    d = run(w, role(w, service="ec2.amazonaws.com", clean=False))
    assert (d.verdict, d.code) == (Verdict.HOLD, "role_trust_principal_not_allowed")


def test_an_unreadable_trust_policy_is_held_as_unknown():
    w = World()
    d = run(w, role(w, service=None, clean=None))
    assert (d.verdict, d.code) == (Verdict.HOLD, "role_trust_unverified")


def test_usage_is_checked_before_trust_so_existing_codes_are_unchanged():
    w = World()
    rid = role(w, service="states.amazonaws.com")
    w.fake.add_function("fn", role=rid, tags={"env": "test"})
    assert run(w, rid).code == "role_in_use"


def test_execute_delete_leaves_a_held_role_alone():
    from server_guard.executor import IntentLog, execute_delete
    w = World()
    rid = role(w, service="states.amazonaws.com")
    res = execute_delete(cloud=w.cloud, ledger=w.ledger, intents=IntentLog(), **w.gate(w.approval(rid), rid))
    assert res.status == "HELD" and res.decision.code == "role_trust_principal_not_allowed"
    assert rid in {r.id for r in w.cloud.list_inventory()}


def test_default_fake_role_models_a_function_role_like_the_adapter_reads_it():
    w = World()
    w.fake.add_role("plain", tags={"env": "test"})
    r = w.fake._resources["plain"]
    assert (r.trust_service, r.trust_policy_clean) == ("lambda.amazonaws.com", True)


# ---- L1(moto): 어댑터가 읽는 신뢰 정책으로 같은 판정 ----

def _doc(*statements):
    return json.dumps({"Version": "2012-10-17", "Statement": list(statements)})


def _stmt(principal, **extra):
    return {"Effect": "Allow", "Principal": principal, "Action": "sts:AssumeRole", **extra}


@pytest.fixture
def moto_b():
    import moto
    with moto.mock_aws():
        yield MotoBackend()


def _moto_decide(b, name):
    from server_guard.gate import Ledger
    from test_role_usage_hold import _moto_gate
    return evaluate_delete(cloud=b.cloud, ledger=Ledger(), **_moto_gate(b, name))


@pytest.mark.parametrize("doc,code", [
    (_doc(_stmt({"Service": "ec2.amazonaws.com"})), "ok"),
    (_doc(_stmt({"Service": "lambda.amazonaws.com"})), "role_lambda_region_unverified"),    # 실제 어댑터는 기본으로 자기 리전만 본다
    (_doc(_stmt({"Service": "ecs-tasks.amazonaws.com"})), "role_trust_principal_not_allowed"),
    (_doc(_stmt({"Service": ["ec2.amazonaws.com", "lambda.amazonaws.com"]})), "role_trust_principal_not_allowed"),
    (_doc(_stmt({"AWS": "arn:aws:iam::123456789012:root"})), "role_trust_principal_not_allowed"),
    (_doc(_stmt({"Federated": "cognito-identity.amazonaws.com"})), "role_trust_principal_not_allowed"),
    (_doc(_stmt({"Service": "ec2.amazonaws.com"}, Condition={"StringEquals": {"aws:SourceAccount": "123456789012"}})), "role_trust_principal_not_allowed"),
    (_doc(_stmt({"Service": "ec2.amazonaws.com"}), _stmt({"AWS": "arn:aws:iam::123456789012:root"})), "role_trust_principal_not_allowed"),
])
def test_moto_trust_policies(moto_b, doc, code):
    moto_b.iam.create_role(RoleName="r", AssumeRolePolicyDocument=doc, Tags=[{"Key": "env", "Value": "test"}])
    d = _moto_decide(moto_b, "r")
    assert d.code == code


def test_a_failed_detail_read_is_held_as_unverified():
    from server_guard.port import AccessDenied
    w = World()
    rid = role(w, service="ec2.amazonaws.com")
    real_get = w.fake.get

    def get(resource_id, kind=None):
        if kind == "role":
            raise AccessDenied("iam:GetRole")
        return real_get(resource_id, kind)
    w.fake.get = get
    d = run(w, rid)
    assert (d.verdict, d.code) == (Verdict.HOLD, "role_trust_unverified")
