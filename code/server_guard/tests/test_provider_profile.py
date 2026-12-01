"""AWS 종속도 줄이기 1단계(D-072) — 판정 규칙의 클라우드 전제는 클라우드별 묶음(`ProviderProfile`)에 있고, 게이트·탐지기는 묶음만 본다.

다른 클라우드 묶음을 끼우면 게이트 코드를 고치지 않고도 「역할을 쓰는 곳」 판단이 바뀌어야 하고, 기본(AWS)의 동작은 그대로여야 한다."""
from __future__ import annotations

from pathlib import Path

from server_guard.detectors import find_leftovers
from server_guard.port import CloudUnavailable
from server_guard.provider_profile import AWS, ProviderProfile

from conftest import World

SRC = Path(__file__).resolve().parents[1] / "src" / "server_guard"


def _role_world():
    w = World()
    w.fake.add_role("svc", tags={"env": "test"})
    return w


def _judge(w, profile):
    from server_guard.gate import evaluate_delete
    return evaluate_delete(cloud=w.cloud, verifier=w.verifier, ledger=w.ledger, approval=w.approval("svc"), resource_id="svc",
                           action="delete", now=w.clock.now(), policy_version=w.policy_version, approvers=w.approvers,
                           max_backup_age=w.max_backup_age, profile=profile)


def test_another_providers_identity_rule_is_used_without_touching_the_gate():
    used = ProviderProfile("other", identity_users=lambda cloud, rid: ["workload:api"])
    d = _judge(_role_world(), used)
    assert (d.verdict.value, d.code, d.reasons) == ("HOLD", "role_in_use", ("role_in_use:workload:api",))
    unused = ProviderProfile("other", identity_users=lambda cloud, rid: [])
    assert _judge(_role_world(), unused).verdict.value == "ALLOW"


def test_a_provider_that_cannot_tell_who_uses_the_identity_is_held():
    def unknown(cloud, rid):
        raise CloudUnavailable("usage lookup failed")
    d = _judge(_role_world(), ProviderProfile("other", identity_users=unknown))
    assert (d.verdict.value, d.code) == ("HOLD", "role_usage_unknown")


def test_the_default_aws_profile_keeps_the_previous_behaviour():
    w = _role_world()
    w.fake.add_function("fn-live", role="svc")
    assert _judge(w, AWS).code == "role_in_use"
    assert _judge(_role_world(), AWS).verdict.value == "ALLOW"


def test_leftover_log_prefixes_come_from_the_profile():
    w = World()
    w.fake.add_log_group("/aws/lambda/gone", tags={"env": "test"})
    w.fake.add_log_group("/other/functions/gone", tags={"env": "test"})
    default = {f.resource_id for f in find_leftovers(w.cloud, w.clock.now(), set())}
    other = {f.resource_id for f in find_leftovers(w.cloud, w.clock.now(), set(), log_prefixes=("/other/functions/",))}
    assert "/aws/lambda/gone" in default and "/other/functions/gone" not in default
    assert "/other/functions/gone" in other and "/aws/lambda/gone" not in other


def test_aws_specific_rules_live_only_in_the_profile():
    """게이트·탐지기 소스에 AWS 고유 규칙(함수·인스턴스 프로파일 사용처, `/aws/lambda/` 접두어)이 다시 들어오지 않게 한다."""
    gate_src = (SRC / "gate.py").read_text(encoding="utf-8")
    det_src = (SRC / "detectors.py").read_text(encoding="utf-8")
    assert 'list_inventory(["function"])' not in gate_src and 'list_inventory(["instance_profile"])' not in gate_src
    assert '"/aws/lambda/"' not in det_src
