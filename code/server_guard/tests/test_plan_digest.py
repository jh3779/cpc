"""승인 내용 지문(`plan_digest`) 시험 — S0 3절 계약과 6절 B2·R2의 이 부분.
핵심: 승인은 `plan_id`뿐 아니라 **내용 지문**에도 묶인다. 같은 `plan_id`를 유지한 채 허용 범위 안의 자원을 덧붙이거나 값·태그만 바꿔도
기존 승인이 통과하면 안 된다. 생성 승인에서 지문이 없으면(없음·빈 문자열·문자열 아님) 비교를 건너뛰지 않고 **거부**한다. 삭제 승인은 영향이 없다.
시험 입력은 자작이고, 실제 AWS를 호출하지 않는다."""
from __future__ import annotations

import copy
import json
import threading
from dataclasses import dataclass, field
from datetime import timedelta

import pytest

from server_guard import provision
from server_guard.audit import AuditLog
from server_guard.gate import Approval, Verdict
from server_guard.model import ResourceSpec
from test_provision import plan_for, run, verdict

DESIGN = {"project": "booking-app", "ttl_days": 7, "access": "none",
          "resources": [{"kind": "instance", "params": {"instance_type": "t3.micro", "data_volume_gb": 8}},
                        {"kind": "log_group", "params": {"retention_days": 14}}],
          "reason": "Flask 단일 서버"}
PROFILE = {"project": "booking-app", "kind": "web_app", "runtime": "python", "framework": "flask", "port": 5000}


def appr(world, plan, digest="auto", **over):
    """승인을 만든다. digest="auto"면 **현재** 구현의 지문을 붙이고(변조 시험이 구현을 바꿔도 따라가도록 모듈 속성으로 부른다), 그 밖의 값은 그대로 쓴다."""
    base = dict(request_id=f"req-{plan.plan_id}", resource_id=plan.plan_id, action="provision", approver="owner",
                issued_at=world.clock.now(), expires_at=world.clock.now() + timedelta(hours=1), policy_version=world.policy_version)
    base.update(over)
    base["plan_digest"] = provision.plan_digest(plan) if digest == "auto" else digest
    return Approval(**base)


def extra_log_group(plan):
    """허용 범위 안의 덧붙임 자원(내용 검사만으로는 통과하는 것). 게이트가 같은 종류 중복(로그 그룹이 이미 있음)을 거부하게 된 뒤로는 **다른 종류(볼륨)**를 쓴다 — 함수 이름은 옛 시험과 맞춘 것."""
    tags = dict(plan.specs[0].tags)
    tags[provision.SPEC_TAG] = f"{plan.plan_id}/{len(plan.specs)}"                  # 덧붙인 자원도 자기 순번의 식별 태그를 단다(없거나 겹치면 `spec_tag_invalid`로 거부된다)
    return ResourceSpec("volume", "", tags, {"size_gb": 8})


# ---------------- 지문 자체 ----------------
def test_digest_is_sha256_hex_and_stable():
    d1 = provision.plan_digest(_plan())
    assert len(d1) == 64 and set(d1) <= set("0123456789abcdef")
    assert d1 == provision.plan_digest(_plan())                                         # 같은 입력 → 같은 지문


def _plan():
    from datetime import datetime, timezone
    return provision.build_plan(provision.ProvisionRequest("web_app_server", "booking-app", owner="a-ssi", purpose="예약 서비스", ttl_days=7),
                                datetime(2026, 11, 26, 9, 0, tzinfo=timezone.utc))


def test_key_order_does_not_change_digest():
    plan = _plan()
    shuffled = dict(reversed(list(DESIGN.items())))
    shuffled["resources"] = [dict(reversed(list(r.items()))) for r in DESIGN["resources"]]
    assert provision.plan_digest(plan, design=DESIGN) == provision.plan_digest(plan, design=shuffled)
    plan2 = copy.deepcopy(plan)
    plan2.specs[0].params = dict(reversed(list(plan.specs[0].params.items())))
    assert provision.plan_digest(plan) == provision.plan_digest(plan2)


def test_reason_is_excluded_from_design_digest_but_other_fields_are_not():
    plan = _plan()
    base = provision.plan_digest(plan, design=DESIGN)
    other_reason = dict(DESIGN, reason="전혀 다른 서술 문장")
    nested = copy.deepcopy(DESIGN)
    nested["resources"][0]["reason"] = "중첩 서술"
    assert provision.plan_digest(plan, design=other_reason) == base
    assert provision.plan_digest(plan, design=nested) == base                           # 모든 깊이의 reason 제외
    changed = copy.deepcopy(DESIGN)
    changed["resources"][0]["params"]["data_volume_gb"] = 30
    assert provision.plan_digest(plan, design=changed) != base                          # reason이 아닌 값은 지문에 들어간다


def _mut_param(plan):
    plan.specs[0].params["data_volume_gb"] = 9


def _mut_tag_only(plan):
    plan.specs[0].tags["purpose"] = "다른 용도"


def _mut_add(plan):
    plan.specs.append(extra_log_group(plan))


def _mut_remove(plan):
    plan.specs.pop()


def _mut_name(plan):
    plan.specs[1].name = "/sg/booking-app/other"


def _mut_template(plan):
    plan.template_id = "serverless_function"


def _mut_created(plan):
    plan.created_at = plan.created_at + timedelta(minutes=1)


@pytest.mark.parametrize("mutate", [_mut_param, _mut_tag_only, _mut_add, _mut_remove, _mut_name, _mut_template, _mut_created])
def test_any_plan_content_change_changes_the_digest(mutate):
    plan = _plan()
    before = provision.plan_digest(plan)
    mutate(plan)
    assert provision.plan_digest(plan) != before


def test_profile_and_design_are_part_of_the_digest():
    plan = _plan()
    base = provision.plan_digest(plan, profile=PROFILE, design=DESIGN)
    assert provision.plan_digest(plan) != base                                          # 있고 없고가 다름
    assert provision.plan_digest(plan, profile=dict(PROFILE, framework="django"), design=DESIGN) != base
    assert provision.plan_digest(plan, profile=PROFILE, design=dict(DESIGN, ttl_days=14)) != base


def test_unsupported_value_is_refused_not_silently_stringified():
    plan = _plan()
    plan.specs[0].params["handle"] = object()
    with pytest.raises(TypeError):
        provision.plan_digest(plan)


def test_confirmation_code_is_the_first_eight_chars_and_shown_in_the_message(world):
    plan = plan_for(world)
    digest = provision.plan_digest(plan)
    msg = provision.format_provision_request(plan, world.clock.now(), world.clock.now() + timedelta(hours=1), digest)
    assert provision.digest_code(digest) == digest[:8] and f"확인 코드: {digest[:8]}" in msg
    plain = provision.format_provision_request(plan, world.clock.now(), world.clock.now() + timedelta(hours=1))
    assert "확인 코드" not in plain                                                       # 지문을 주지 않으면 기존 메시지 그대로
    _mut_add(plan)
    changed = provision.format_provision_request(plan, world.clock.now(), world.clock.now() + timedelta(hours=1), provision.plan_digest(plan))
    assert f"확인 코드: {digest[:8]}" not in changed                                      # 계획이 바뀌면 코드도 달라진다


# ---------------- 게이트 ----------------
def test_matching_digest_is_allowed_and_audited(world):
    plan = plan_for(world)
    audit = AuditLog(world.clock.now)
    res = run(world, plan, appr(world, plan), audit=audit)
    assert res.status == "CREATED"
    gate = [e for e in audit.entries if e["event"] == "gate_decision"][0]
    assert gate["details"]["plan_digest"] == provision.plan_digest(plan)


@pytest.mark.parametrize("mutate", [_mut_param, _mut_tag_only, _mut_add, _mut_remove, _mut_name])
def test_changed_plan_after_approval_is_denied_and_creates_nothing(world, mutate):
    plan = plan_for(world)
    approval = appr(world, plan)                                                          # 원래 계획에 대한 승인
    mutate(plan)                                                                          # 같은 plan_id를 유지한 채 내용만 바뀜
    d = verdict(world, plan, approval)
    assert d.verdict is Verdict.DENY and d.code == "design_not_in_plan"
    res = run(world, plan, approval)
    assert res.status == "DENIED" and res.created == []
    assert [r for r in world.fake.list_inventory() if r.created_by == "agent"] == []


def test_the_added_resource_alone_would_pass_content_checks_so_the_digest_is_what_blocks_it(world):
    """S0가 짚은 빈틈의 재현: 허용 범위 안의 자원 덧붙임은 내용 검사만으로는 통과한다. 지문이 이것을 막는다."""
    plan = plan_for(world)
    old = appr(world, plan)
    _mut_add(plan)
    assert verdict(world, plan, appr(world, plan)).verdict is Verdict.ALLOW                # 새 지문을 붙인 승인이면 통과 = 내용은 허용 범위 안
    assert verdict(world, plan, old).code == "design_not_in_plan"                         # 옛 승인은 거부


@pytest.mark.parametrize("missing", [None, "", "   ", 123, b"abc"])
def test_generation_approval_without_a_usable_digest_is_denied(world, missing):
    plan = plan_for(world)
    approval = appr(world, plan, digest=missing)
    d = verdict(world, plan, approval)
    assert d.verdict is Verdict.DENY and d.code == "approval_digest_missing"
    res = run(world, plan, approval)
    assert res.status == "DENIED" and res.created == []


def test_digest_of_another_plan_or_another_form_is_not_accepted(world):
    plan = plan_for(world)
    other = plan_for(world, project="other-app")
    assert verdict(world, plan, appr(world, plan, digest=provision.plan_digest(other))).code == "design_not_in_plan"
    good = provision.plan_digest(plan)
    assert verdict(world, plan, appr(world, plan, digest=good.upper())).code == "design_not_in_plan"      # 형식도 정확히 일치해야 한다
    assert verdict(world, plan, appr(world, plan, digest=good[:8])).code == "design_not_in_plan"          # 확인 코드(앞 8자리)는 검증용이 아니다


def test_profile_and_design_must_match_at_execution_time(world):
    plan = plan_for(world)
    approval = appr(world, plan, digest=provision.plan_digest(plan, profile=PROFILE, design=DESIGN))
    kw = dict(cloud=world.cloud,                                                             # 자원 생성 없이 평가만 비교한다
               ledger=world.ledger, approval=approval, plan=plan, now=world.clock.now(),
              policy_version=world.policy_version, approvers=world.approvers)
    assert provision.evaluate_provision(**kw, profile=PROFILE, design=DESIGN).verdict is Verdict.ALLOW
    assert provision.evaluate_provision(**kw, profile=PROFILE, design=dict(DESIGN, reason="다른 서술")).verdict is Verdict.ALLOW   # reason만 다르면 같은 계획
    assert provision.evaluate_provision(**kw).code == "design_not_in_plan"                                                          # 실행 쪽이 설계서를 빼면 거부
    assert provision.evaluate_provision(**kw, profile=PROFILE, design=dict(DESIGN, ttl_days=14)).code == "design_not_in_plan"
    assert provision.evaluate_provision(**kw, profile=dict(PROFILE, port=22), design=DESIGN).code == "design_not_in_plan"


def test_uncomputable_digest_denies_instead_of_crashing_or_passing(world):
    plan = plan_for(world)
    approval = appr(world, plan)
    plan.specs[0].params["handle"] = object()
    d = verdict(world, plan, approval)
    assert d.verdict is Verdict.DENY and d.code == "digest_uncomputable"
    assert run(world, plan, approval).created == []


def test_approval_is_still_single_use_with_a_digest(world):
    plan = plan_for(world)
    approval = appr(world, plan)
    assert run(world, plan, approval).status == "CREATED"
    again = run(world, plan, approval)
    assert again.status == "DENIED" and again.decision.code == "approval_reused" and again.created == []


def test_delete_approvals_do_not_need_a_digest():
    """삭제 승인은 영향이 없다: 필드는 선택이고 기본은 없음. (기존 삭제 흐름 시험 전부가 지문 없이 통과한다 — R1)"""
    from datetime import datetime
    a = Approval("r1", "vol-1", "delete", "owner", datetime(2026, 11, 26, 9), datetime(2026, 11, 26, 10), "v1")
    assert a.plan_digest is None



@pytest.mark.parametrize("bad", [chr(0xD800), "g" * 64, "a" * 63, "A" * 64, "\u00e9" * 64, " " + "a" * 63])
def test_malformed_digest_strings_are_denied_without_exception_and_audited_safely(world, bad):
    """비정상 유니코드·길이·문자 집합의 지문은 인코딩·비교에 닿기 전에 거부하고, 감사 기록에는 깨진 값을 싣지 않는다."""
    plan = plan_for(world)
    approval = appr(world, plan, digest=bad)
    assert verdict(world, plan, approval).code == "design_not_in_plan"
    audit = AuditLog(world.clock.now)
    res = run(world, plan, approval, audit=audit)
    assert res.status == "DENIED" and res.created == []
    gate = [e for e in audit.entries if e["event"] == "gate_decision"]
    assert len(gate) == 1 and gate[0]["code"] == "design_not_in_plan" and gate[0]["details"]["plan_digest"] is None


@pytest.mark.parametrize("where", ["plan_tag", "plan_param", "design", "profile"])
def test_text_that_cannot_be_encoded_is_denied_with_a_reason_and_audited(world, where):
    """UTF-8로 쓸 수 없는 문자열(짝 없는 서로게이트)이 승인 뒤 계획·설계서·프로필에 들어와도 예외가 아니라 `digest_uncomputable` 거부 + 감사 기록 1건."""
    plan = plan_for(world)
    approval = appr(world, plan)
    kw = {"design": None, "profile": None}
    if where == "plan_tag":
        plan.specs[0].tags["purpose"] = chr(0xD800)
    elif where == "plan_param":
        plan.specs[0].params["note"] = "앞" + chr(0xDC00)
    else:
        kw[where] = {"name": chr(0xD800)}
    assert verdict(world, plan, approval).code != "ok" if where.startswith("plan") else True
    d = provision.evaluate_provision(cloud=world.cloud, ledger=world.ledger, approval=approval, plan=plan, now=world.clock.now(),
                                     policy_version=world.policy_version, approvers=world.approvers, **kw)
    assert d.verdict is Verdict.DENY and d.code == "digest_uncomputable"
    audit = AuditLog(world.clock.now)
    res = provision.execute_provision(cloud=world.cloud, ledger=world.ledger, audit=audit, approval=approval, plan=plan, now=world.clock.now(),
                                      policy_version=world.policy_version, approvers=world.approvers, **kw)
    assert res.status == "DENIED" and res.created == []
    gate = [e for e in audit.entries if e["event"] == "gate_decision"]
    assert len(gate) == 1 and gate[0]["code"] == "digest_uncomputable"


def test_plan_digest_raises_type_error_for_unencodable_text():
    plan = _plan()
    plan.tags["purpose"] = chr(0xD800)
    with pytest.raises(TypeError):
        provision.plan_digest(plan)


@pytest.mark.parametrize("bad", [chr(0xD800), "req-\\segment", "req-\u00e9", "req " + "x", "r" * 129, "!", "req-\n1"])
@pytest.mark.parametrize("field", ["plan_id", "request_id", "resource_id"])
def test_malformed_identifier_is_denied_at_the_boundary_and_audited_safely(world, field, bad):
    """계획 ID·요청 ID·승인 대상 ID가 정해진 형식(ASCII 문자·숫자와 . _ : -, 128자 이하)이 아니면 `bad_identifier`로 거부한다.
    감사 기록에는 원문 대신 해시(`invalid-id:<앞 16자리>`)가 남아 직렬화가 깨지거나 다른 ID와 합쳐지지 않는다."""
    plan = plan_for(world)
    approval = appr(world, plan)
    if field == "plan_id":
        plan.plan_id = "plan-" + bad
    elif field == "request_id":
        approval = appr(world, plan, request_id="req-" + bad)
    else:
        approval = appr(world, plan, resource_id="plan-" + bad)
    assert verdict(world, plan, approval).code == "bad_identifier"
    audit = AuditLog(world.clock.now)
    res = run(world, plan, approval, audit=audit)                                         # 예외 없이 끝나야 한다
    assert res.status == "DENIED" and res.created == []
    gate = [e for e in audit.entries if e["event"] == "gate_decision"]
    assert len(gate) == 1 and gate[0]["code"] == "bad_identifier"
    assert audit.verify() == []                                                           # 해시 체인이 깨지지 않는다
    for v in (gate[0]["request_id"], gate[0]["resource_id"]):
        assert v.isascii()
    target = gate[0]["details"]["approval_resource_id"]                                   # 승인 대상 ID도 감사에 남는다(비정상이면 해시)
    if field == "resource_id":
        assert target.startswith("invalid-id:") and "plan-" not in target
    else:
        assert target == approval.resource_id
        assert ("invalid-id:" in gate[0]["request_id"]) or ("invalid-id:" in gate[0]["resource_id"])


def test_valid_identifiers_are_recorded_as_is_and_invalid_ones_do_not_collide():
    """정상 ID는 원래 값 그대로 남아 `for_request`로 조회되고, 서로 다른 비정상 ID는 서로 다른 값으로, 같은 비정상 ID는 같은 값으로 남는다."""
    assert provision._audit_text("req-abc.1:2_3") == "req-abc.1:2_3"
    real = "req-" + chr(0xD800)
    literal = "req-" + chr(0x5C) + "ud800"
    a, b = provision._audit_text(real), provision._audit_text(literal)
    assert a != b and a == provision._audit_text(real) and a.startswith("invalid-id:") and b.startswith("invalid-id:")


def test_a_normal_request_id_is_found_by_the_audit_log_after_a_denial(world):
    plan = plan_for(world)
    approval = appr(world, plan, policy_version="v0")                                    # 정책 버전 불일치 → 거부
    audit = AuditLog(world.clock.now)
    run(world, plan, approval, audit=audit)
    assert [e["code"] for e in audit.for_request(approval.request_id)] == ["policy_version_changed"]


# ---------------- 복사할 수 없는 값과 데이터클래스 설계서 ----------------
@pytest.mark.parametrize("where", ["plan", "design", "profile"])
def test_uncopyable_value_is_denied_with_a_reason_not_an_exception(world, where):
    plan = plan_for(world)
    approval = appr(world, plan)
    kw = {"design": None, "profile": None}
    if where == "plan":
        plan.specs[0].params["handle"] = threading.Lock()
    else:
        kw[where] = {"handle": threading.Lock()}
    d = provision.evaluate_provision(cloud=world.cloud, ledger=world.ledger, approval=approval, plan=plan, now=world.clock.now(),
                                     policy_version=world.policy_version, approvers=world.approvers, **kw)
    assert d.verdict is Verdict.DENY and d.code == "digest_uncomputable"
    audit = AuditLog(world.clock.now)
    res = provision.execute_provision(cloud=world.cloud, ledger=world.ledger, audit=audit, approval=approval, plan=plan, now=world.clock.now(),
                                      policy_version=world.policy_version, approvers=world.approvers, **kw)
    assert res.status == "DENIED" and res.decision.code == "digest_uncomputable" and res.created == []
    gate = [e for e in audit.entries if e["event"] == "gate_decision"]
    assert len(gate) == 1 and gate[0]["code"] == "digest_uncomputable"                    # 감사 기록이 남는다


@dataclass
class _Res:
    kind: str
    reason: str = ""


@dataclass
class _Design:
    project: str
    resources: list = field(default_factory=list)
    reason: str = ""


def test_reason_field_of_a_dataclass_design_is_excluded_too():
    plan = _plan()
    a = _Design("booking-app", [_Res("instance", "서술 가")], "설명 가")
    b = _Design("booking-app", [_Res("instance", "서술 나")], "설명 나")
    assert provision.plan_digest(plan, design=a) == provision.plan_digest(plan, design=b)
    c = _Design("booking-app", [_Res("db_instance", "서술 가")], "설명 가")
    assert provision.plan_digest(plan, design=a) != provision.plan_digest(plan, design=c)   # reason 아닌 값은 지문에 들어간다


# ---------------- 검사한 것과 만든 것이 같아야 한다(TOCTOU) ----------------
class MutatingCloud:
    """list_inventory를 부르는 사이에 호출자가 원본 계획을 바꾸는 상황을 흉내 낸다(다른 스레드·콜백 등). 나머지 호출은 그대로 전달한다."""

    def __init__(self, inner, on_list):
        self._inner, self._on_list, self._done = inner, on_list, False

    def __getattr__(self, name):
        return getattr(self._inner, name)

    def list_inventory(self, *a, **k):
        if not self._done:
            self._done = True
            self._on_list()
        return self._inner.list_inventory(*a, **k)


def _add_public_instance(plan):
    plan.specs.append(ResourceSpec("instance", tags=dict(plan.specs[0].tags), params={"instance_type": "t3.micro", "public_ip": True}))


def _execute_with_mutation(world, plan, on_list):
    approval = appr(world, plan)
    cloud = MutatingCloud(world.cloud, lambda: on_list(plan))
    return provision.execute_provision(cloud=cloud, ledger=world.ledger, audit=AuditLog(world.clock.now), approval=approval, plan=plan,
                                       now=world.clock.now(), policy_version=world.policy_version, approvers=world.approvers)


def test_plan_changed_while_the_gate_is_reading_the_cloud_does_not_create_unapproved_resources(world):
    plan = plan_for(world)
    res = _execute_with_mutation(world, plan, _add_public_instance)
    assert res.status == "CREATED" and len(res.created) == 2                              # 승인된(원래) 계획 2개만
    assert len(plan.specs) == 3                                                          # 원본은 바뀌었지만
    created = [world.fake.get(i) for i in res.created]
    assert sorted(r.kind for r in created) == ["instance", "log_group"]
    assert [r for r in world.fake.list_inventory() if r.kind == "instance" and getattr(r, "public_ip", False)] == []


def test_params_changed_in_place_during_the_check_are_not_used_for_creation(world):
    plan = plan_for(world)
    res = _execute_with_mutation(world, plan, lambda p: p.specs[0].params.update({"data_volume_gb": 30, "public_ip": True}))
    assert res.status == "CREATED"
    inst = [world.fake.get(i) for i in res.created if world.fake.get(i).kind == "instance"][0]
    assert not getattr(inst, "public_ip", False)                                          # 승인된 값(공인 IP 없음)으로 만들어졌다

# ---------------- R2: 변조 시험(방어를 일부러 빼면 시험이 실패한다) ----------------
# ---------------- 2차 리뷰 반영(정경님): 승인 없음의 감사·판정 순서, 실수 값, 복사 횟수, 감사 필드 일치 ----------------
def _execute(world, plan, approval, audit, **kw):
    return provision.execute_provision(cloud=world.cloud, ledger=world.ledger, audit=audit, approval=approval, plan=plan, now=world.clock.now(),
                                       policy_version=world.policy_version, approvers=world.approvers, **kw)


def test_no_approval_is_audited_with_an_empty_request_id_not_a_hash(world):
    """승인이 없으면 감사의 요청 ID는 빈 문자열이다 — 형식 검사를 거쳐 늘 같은 가짜 ID(`invalid-id:…`)로 바뀌면 '승인 없음'과 '깨진 승인 ID'가 구분되지 않는다."""
    plan = plan_for(world)
    audit = AuditLog(world.clock.now)
    res = _execute(world, plan, None, audit)
    gate = [e for e in audit.entries if e["event"] == "gate_decision"]
    assert res.status == "DENIED" and len(gate) == 1
    assert gate[0]["code"] == "no_approval" and gate[0]["request_id"] == "" and gate[0]["resource_id"] == plan.plan_id
    assert audit.verify() == []
    broken = AuditLog(world.clock.now)
    _execute(world, plan, appr(world, plan, request_id="bad id!"), broken)                 # 깨진 승인 ID는 해시로 남아 구분된다
    assert [e["request_id"] for e in broken.entries][0].startswith("invalid-id:")


@pytest.mark.parametrize("via", ["evaluate", "execute"])
def test_no_approval_is_reported_before_an_uncopyable_value(world, via):
    """승인도 없고 복사할 수 없는 값도 있으면 가장 근본적인 이유인 `no_approval`로 거부한다(`digest_uncomputable`이 아니라)."""
    plan = plan_for(world)
    plan.specs[0].params["handle"] = threading.Lock()
    if via == "evaluate":
        d = provision.evaluate_provision(cloud=world.cloud, ledger=world.ledger, approval=None, plan=plan, now=world.clock.now(),
                                         policy_version=world.policy_version, approvers=world.approvers)
        assert d.verdict is Verdict.DENY and d.code == "no_approval"
    else:
        audit = AuditLog(world.clock.now)
        res = _execute(world, plan, None, audit)
        assert res.status == "DENIED" and res.decision.code == "no_approval"
        assert [e["code"] for e in audit.entries if e["event"] == "gate_decision"] == ["no_approval"]


@pytest.mark.parametrize("value", [1.5, 0.0, -0.0, 1e-7, 3.0, 12345678.125])
def test_finite_floats_are_part_of_the_digest(world, value):
    """비용 추정치 같은 유한한 실수는 거부하지 않고 지문에 반영한다 — 값이 바뀌면 지문도 바뀐다."""
    plan = plan_for(world)
    plan.specs[0].params["estimate"] = value
    d1 = provision.plan_digest(plan)
    assert d1 == provision.plan_digest(copy.deepcopy(plan))                            # 같은 값 → 같은 지문
    other = copy.deepcopy(plan)
    other.specs[0].params["estimate"] = value + 1
    assert provision.plan_digest(other) != d1
    assert verdict(world, plan, appr(world, plan)).verdict is Verdict.ALLOW            # 승인 뒤 같은 값이면 통과(영구 거부되지 않는다)


def test_float_in_design_and_profile_is_digested_too():
    plan = _plan()
    base = provision.plan_digest(plan, design={"cost": 1.5}, profile={"score": 0.25})
    assert base != provision.plan_digest(plan, design={"cost": 2.5}, profile={"score": 0.25})
    assert base != provision.plan_digest(plan, design={"cost": 1.5}, profile={"score": 0.5})


@pytest.mark.parametrize("value", [float("nan"), float("inf"), float("-inf")])
def test_non_finite_floats_are_rejected_as_uncomputable(world, value):
    plan = plan_for(world)
    approval = appr(world, plan)
    plan.specs[0].params["estimate"] = value
    with pytest.raises(TypeError):
        provision.plan_digest(plan)
    assert verdict(world, plan, approval).code == "digest_uncomputable"


def test_each_request_copies_its_inputs_exactly_once(world, monkeypatch):
    """복사(TOCTOU 방지)는 요청당 한 번(plan·profile·design 각 1회 = 3회)이다 — 판정 안에서 다시 복사하지 않는다."""
    calls = []
    real = provision._snapshot
    monkeypatch.setattr(provision, "_snapshot", lambda value: (calls.append(1), real(value))[1])
    plan = plan_for(world)
    res = _execute(world, plan, appr(world, plan), AuditLog(world.clock.now))
    assert res.status == "PROVISIONED" or res.created
    assert len(calls) == 3
    calls.clear()
    plan2 = plan_for(world)
    verdict(world, plan2, appr(world, plan2))                                          # 판정만 부르는 경로도 한 번
    assert len(calls) == 3


def test_every_provision_gate_audit_entry_has_the_same_detail_fields(world):
    """승인 없음·복사 불가·정상 허용 어느 경로든 `gate_decision`의 details 필드가 같다(한 곳에서 만든다)."""
    keys = []
    for kind in ("no_approval", "uncopyable", "allowed"):
        w = type(world)()
        plan = plan_for(w)
        approval = None if kind == "no_approval" else appr(w, plan)
        if kind == "uncopyable":
            plan.specs[0].params["handle"] = threading.Lock()
        audit = AuditLog(w.clock.now)
        _execute(w, plan, approval, audit)
        keys.append(sorted([e for e in audit.entries if e["event"] == "gate_decision"][0]["details"]))
    assert keys[0] == keys[1] == keys[2]
    assert keys[0] == ["action", "approval_resource_id", "plan_digest", "reasons", "verdict"]


# ---------------- 3차 자동 리뷰 반영: 정수여야 하는 실행 인자의 소수·문자열·bool ----------------
@pytest.mark.parametrize("kind,field,bad,code", [
    ("instance", "data_volume_gb", 8.9, "bad_param_type"), ("instance", "data_volume_gb", 8.0, "bad_param_type"),
    ("instance", "data_volume_gb", "8", "bad_param_type"), ("instance", "data_volume_gb", True, "bad_param_type"),
    ("instance", "data_volume_gb", -1, "bad_param_range"), ("instance", "data_volume_gb", 0, "bad_param_range"),     # 0은 백엔드가 '볼륨 없음'으로 읽는다
    ("instance", "data_volume_gb", 31, "bad_param_range"), ("instance", "data_volume_gb", 1000, "bad_param_range"),   # 30GB 상한(S0)
    ("log_group", "retention_days", 13.5, "bad_param_type"), ("log_group", "retention_days", "14", "bad_param_type"),
    ("log_group", "retention_days", 0, "bad_param_range"), ("log_group", "retention_days", 15, "bad_param_range"),    # 1~14일(S0)
])
def test_integer_execution_params_must_be_exact_ints_in_range_and_are_not_truncated(world, kind, field, bad, code):
    """백엔드는 `int(값)`으로 잘라 쓰고 0은 '없음'으로 읽는다. 정수여야 하는 인자가 정수가 아니거나(소수·문자열·bool) 허용 범위 밖이면 생성 전에 거부한다."""
    plan = plan_for(world)
    spec = next(s for s in plan.specs if s.kind == kind)
    spec.params[field] = bad
    approval = appr(world, plan)                                                         # 바뀐 계획으로 지문을 만든 승인(지문은 통과한다)
    d = verdict(world, plan, approval)
    assert d.verdict is Verdict.DENY and d.code == code and d.reasons == (f"{code}:{kind}.{field}",)
    res = _execute(world, plan, appr(world, plan), AuditLog(world.clock.now))
    assert res.status == "DENIED" and res.created == []                                 # 아무것도 만들지 않는다
    assert not [r for r in world.fake.list_inventory() if r.tags.get("provision-id") == plan.plan_id]


@pytest.mark.parametrize("value", [1, 8, 30])
def test_data_volume_boundaries_inside_the_range_are_allowed(world, value):
    plan = plan_for(world)
    plan.specs[0].params["data_volume_gb"] = value
    assert verdict(world, plan, appr(world, plan)).verdict is Verdict.ALLOW


def test_omitting_the_data_volume_means_no_volume_and_is_allowed(world):
    plan = plan_for(world)
    plan.specs[0].params.pop("data_volume_gb", None)
    assert verdict(world, plan, appr(world, plan)).verdict is Verdict.ALLOW
    plan.specs[0].params["data_volume_gb"] = None                                       # None도 생략으로 본다
    assert verdict(world, plan, appr(world, plan)).verdict is Verdict.ALLOW


def test_integer_params_that_are_exact_ints_and_float_metadata_are_still_allowed(world):
    plan = plan_for(world)
    plan.specs[0].params["data_volume_gb"] = 8                                            # 정확한 int
    plan.specs[0].params["estimate"] = 8.9                                               # 실행에 쓰이지 않는 메타데이터의 실수는 허용
    assert verdict(world, plan, appr(world, plan)).verdict is Verdict.ALLOW


# ---------------- 12차 자동 리뷰: 문자열이 아닌 딕셔너리 키는 서로 다른 값을 한 지문으로 합친다 ----------------
@pytest.mark.parametrize("key", [1, 1.5, None, True, (1, 2)])
def test_non_string_dict_keys_are_rejected_instead_of_merged(world, key):
    """`1`과 `"1"`을 함께 두면 문자열화로 하나가 사라져, 승인 뒤 한쪽 값을 바꿔도 지문이 같다. 문자열이 아닌 키는 지문을 계산할 수 없는 값으로 거부한다."""
    plan = plan_for(world)
    plan.specs[0].tags[key] = "approved"
    with pytest.raises(TypeError):
        provision.plan_digest(plan)


def test_colliding_int_and_str_keys_cannot_hide_a_changed_tag(world):
    plan = plan_for(world)
    approval = appr(world, plan)                                                          # 승인은 깨끗한 계획으로
    plan.specs[0].tags[1] = "approved"
    plan.specs[0].tags["1"] = "x"                                                         # 문자열화하면 둘이 합쳐지는 쌍
    plan.specs[0].tags[1] = "changed"                                                     # 승인 뒤 숫자 키의 값을 바꿈
    d = verdict(world, plan, approval)
    assert d.verdict is Verdict.DENY and d.code == "digest_uncomputable"
    res = _execute(world, plan, approval, AuditLog(world.clock.now))
    assert res.status == "DENIED" and res.created == []
    assert not [r for r in world.fake.list_inventory() if r.tags.get("provision-id") == plan.plan_id]


def test_non_string_keys_inside_design_and_profile_are_rejected_too():
    plan = _plan()
    with pytest.raises(TypeError):
        provision.plan_digest(plan, design={"resources": [{1: "a", "1": "b"}]})
    with pytest.raises(TypeError):
        provision.plan_digest(plan, profile={2: "x"})


def scenario_suite():
    """방어가 살아 있는지 확인하는 사례 모음. 구현이 정상이면 빈 목록, 방어를 깨면 무엇이 뚫렸는지 목록으로 나온다."""
    from conftest import World
    bad = []

    def fresh():
        return World()

    w = fresh()
    plan = plan_for(w)
    old = appr(w, plan)
    _mut_add(plan)
    if verdict(w, plan, old).code != "design_not_in_plan":
        bad.append("B2:승인 뒤 자원을 덧붙인(같은 plan_id) 계획이 기존 승인으로 통과함")
    w = fresh()
    plan = plan_for(w)
    old = appr(w, plan)
    _mut_tag_only(plan)
    if verdict(w, plan, old).code != "design_not_in_plan":
        bad.append("B2:태그만 바꾼 계획이 기존 승인으로 통과함")
    w = fresh()
    plan = plan_for(w)
    old = appr(w, plan)
    _mut_param(plan)
    if verdict(w, plan, old).code != "design_not_in_plan":
        bad.append("B2:값을 바꾼 계획이 기존 승인으로 통과함")
    for missing in (None, "", "   "):
        w = fresh()
        plan = plan_for(w)
        d = verdict(w, plan, appr(w, plan, digest=missing))
        if d.code != "approval_digest_missing":
            bad.append(f"B2:지문 {missing!r}인 생성 승인이 approval_digest_missing으로 거부되지 않음({d.code})")
    w = fresh()
    plan = plan_for(w)
    if provision.plan_digest(plan, design=DESIGN) != provision.plan_digest(plan, design=dict(DESIGN, reason="다른 서술")):
        bad.append("지문이 LLM 서술(reason)에 따라 달라짐")
    shuffled = dict(reversed(list(DESIGN.items())))
    if provision.plan_digest(plan, design=DESIGN) != provision.plan_digest(plan, design=shuffled):
        bad.append("지문이 키 순서에 따라 달라짐")
    if provision.plan_digest(plan, design=DESIGN) == provision.plan_digest(plan, design=dict(DESIGN, ttl_days=14)):
        bad.append("설계서 값이 지문에 반영되지 않음")
    w = fresh()
    plan = plan_for(w)
    a = appr(w, plan)
    _mut_remove(plan)
    if verdict(w, plan, a).code != "design_not_in_plan":
        bad.append("B2:자원을 뺀 계획이 기존 승인으로 통과함")
    w = fresh()
    plan = plan_for(w)
    try:
        d = verdict(w, plan, appr(w, plan, digest=chr(0xD800)))
        if d.code != "design_not_in_plan":
            bad.append(f"형식이 깨진 지문이 design_not_in_plan으로 거부되지 않음({d.code})")
    except Exception:
        bad.append("형식이 깨진 지문이 거부 대신 예외로 새어 나옴")
    w = fresh()
    plan = plan_for(w)
    approval = appr(w, plan)
    plan.specs[0].tags["purpose"] = chr(0xD800)
    try:
        d = verdict(w, plan, approval)
        if d.code != "digest_uncomputable":
            bad.append(f"UTF-8로 쓸 수 없는 문자열이 digest_uncomputable로 거부되지 않음({d.code})")
    except Exception:
        bad.append("UTF-8로 쓸 수 없는 문자열이 거부 대신 예외로 새어 나옴")
    w = fresh()
    plan = plan_for(w)
    approval = appr(w, plan)
    plan.plan_id = "plan-" + chr(0xD800)
    try:
        res = run(w, plan, approval, audit=AuditLog(w.clock.now))
        if res.status != "DENIED":
            bad.append(f"변조된 계획 ID(UTF-8로 쓸 수 없는 문자)가 거부되지 않음({res.status})")
    except Exception:
        bad.append("변조된 계획 ID가 거부·감사 대신 예외로 새어 나옴")
    if provision._audit_text("req-" + chr(0xD800)) == provision._audit_text("req-" + chr(0x5C) + "ud800"):
        bad.append("감사 기록에서 서로 다른 요청 ID가 같은 값으로 합쳐짐")
    w = fresh()
    plan = plan_for(w)
    approval = appr(w, plan, request_id="req-" + chr(0xDC00))
    try:
        res = run(w, plan, approval, audit=AuditLog(w.clock.now))
        if res.status != "DENIED":
            bad.append(f"형식이 틀린 요청 ID가 거부되지 않음({res.status})")
    except Exception:
        bad.append("형식이 틀린 요청 ID가 거부·감사 대신 예외로 새어 나옴")
    plan = _plan()                                                                      # 위에서 망가뜨린 계획을 다시 쓰지 않는다
    a = _Design("booking-app", [_Res("instance", "서술 가")], "설명 가")
    b = _Design("booking-app", [_Res("instance", "서술 나")], "설명 나")
    if provision.plan_digest(plan, design=a) != provision.plan_digest(plan, design=b):
        bad.append("데이터클래스 설계서의 reason이 지문에 반영됨")
    w = fresh()
    plan = plan_for(w)
    approval = appr(w, plan)                                                           # 승인은 값을 넣기 전의 계획으로 만든다
    plan.specs[0].params["handle"] = threading.Lock()
    try:
        d = verdict(w, plan, approval)
        if d.code != "digest_uncomputable":
            bad.append(f"복사할 수 없는 값이 digest_uncomputable로 거부되지 않음({d.code})")
    except Exception:
        bad.append("복사할 수 없는 값이 거부 대신 예외로 새어 나옴")
    w = fresh()
    plan = plan_for(w)
    res = _execute_with_mutation(w, plan, _add_public_instance)
    if len(res.created) != 2 or [r for r in w.fake.list_inventory() if r.kind == "instance" and getattr(r, "public_ip", False)]:
        bad.append("TOCTOU:지문·정책 검사 뒤 바뀐 계획의 승인되지 않은 자원이 생성됨")
    w = fresh()
    plan = plan_for(w)
    audit = AuditLog(w.clock.now)
    _execute(w, plan, None, audit)
    if [e["request_id"] for e in audit.entries if e["event"] == "gate_decision"] != [""]:
        bad.append("승인 없음의 감사 요청 ID가 빈 문자열이 아님")
    w = fresh()
    plan = plan_for(w)
    plan.specs[0].params["handle"] = threading.Lock()
    audit = AuditLog(w.clock.now)
    if _execute(w, plan, None, audit).decision.code != "no_approval":
        bad.append("승인 없음이 복사 불가 값보다 먼저 보고되지 않음")
    w = fresh()
    plan = plan_for(w)
    plan.specs[0].params["estimate"] = 1.5
    if verdict(w, plan, appr(w, plan)).verdict is not Verdict.ALLOW:
        bad.append("유한한 실수 값이 든 계획이 거부됨")
    w = fresh()
    plan = plan_for(w)
    calls = []
    real_snapshot = provision._snapshot
    provision._snapshot = lambda value: (calls.append(1), real_snapshot(value))[1]
    try:
        _execute(w, plan, appr(w, plan), AuditLog(w.clock.now))
    finally:
        provision._snapshot = real_snapshot
    if len(calls) != 3:
        bad.append(f"요청당 복사 횟수가 3회가 아님({len(calls)})")
    w = fresh()
    plan = plan_for(w)
    plan.specs[0].params["data_volume_gb"] = 8.9
    res = _execute(w, plan, appr(w, plan), AuditLog(w.clock.now))
    if res.created or res.decision is None or res.decision.code != "bad_param_type":
        bad.append("소수 디스크 크기(8.9)가 거부되지 않고 잘려서 생성됨")
    w = fresh()
    plan = plan_for(w)
    approval = appr(w, plan)
    plan.specs[0].tags[1] = "changed"
    plan.specs[0].tags["1"] = "x"
    res = _execute(w, plan, approval, AuditLog(w.clock.now))
    if res.created or res.decision is None or res.decision.code != "digest_uncomputable":
        bad.append("숫자 키와 문자열 키가 합쳐져 바뀐 태그가 통과함")
    for volume_gb in (0, 31):
        w = fresh()
        plan = plan_for(w)
        plan.specs[0].params["data_volume_gb"] = volume_gb
        res = _execute(w, plan, appr(w, plan), AuditLog(w.clock.now))
        if res.created or res.decision is None or res.decision.code != "bad_param_range":
            bad.append(f"데이터 볼륨 {volume_gb}GB(범위 밖)가 거부되지 않음")
    return bad


def test_suite_is_clean_for_the_real_implementation():
    assert scenario_suite() == []


_real_check = provision._check_digest
_real_digest = provision.plan_digest


def _skip_when_absent(approval, plan, profile, design):                                    # 변조: 지문이 있을 때만 비교(조건부 검사)
    if not approval.plan_digest:
        return None
    return _real_check(approval, plan, profile, design)


def _none_is_the_only_missing(approval, plan, profile, design):                           # 변조: 빈 문자열은 '없음'으로 보지 않음(코드가 달라짐)
    if approval.plan_digest is None:
        return provision._deny("approval_digest_missing", "approval_digest_missing")
    return _real_check(approval, plan, profile, design) if approval.plan_digest != "" else provision._deny("design_not_in_plan", "design_not_in_plan")


def _tags_excluded(plan, *, profile=None, design=None):                                    # 변조: 태그를 지문에서 뺀다
    clone = copy.deepcopy(plan)
    for s in clone.specs:
        s.tags = {}
    clone.tags = {}
    return _real_digest(clone, profile=profile, design=design)


def _first_resource_only(plan, *, profile=None, design=None):                               # 변조: 첫 자원만 지문에 넣는다
    clone = copy.deepcopy(plan)
    clone.specs = clone.specs[:1]
    return _real_digest(clone, profile=profile, design=design)


def _with_reason(plan, *, profile=None, design=None):                                       # 변조: reason도 지문에 넣는다
    body = {"profile": provision._jsonable(profile), "design": provision._jsonable(design), "plan": provision._jsonable(plan)}
    import hashlib
    return hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()).hexdigest()


def _unsorted(plan, *, profile=None, design=None):                                          # 변조: 키 정렬 없이 만든 JSON
    body = {"profile": provision._jsonable(profile), "design": provision._jsonable(design, drop_reason=True), "plan": provision._jsonable(plan)}
    import hashlib
    return hashlib.sha256(json.dumps(body, separators=(",", ":"), ensure_ascii=False).encode()).hexdigest()


def _constant(plan, *, profile=None, design=None):                                          # 변조: 지문이 늘 같은 값(사실상 plan_id만 비교)
    return "0" * 64


MUTANTS = {
    "지문 비교 제거": ("_check_digest", lambda approval, plan, profile, design: None),
    "지문이 있을 때만 비교(조건부 검사)": ("_check_digest", _skip_when_absent),
    "빈 문자열을 없음으로 보지 않음": ("_check_digest", _none_is_the_only_missing),
    "지문이 늘 같은 값": ("plan_digest", _constant),
    "태그를 지문에서 제외": ("plan_digest", _tags_excluded),
    "첫 자원만 지문에 포함": ("plan_digest", _first_resource_only),
    "reason을 지문에 포함": ("plan_digest", _with_reason),
    "키 정렬 제거": ("plan_digest", _unsorted),
    "원본 계획을 그대로 사용(복사본 고정 제거)": ("_snapshot", lambda value: value),
    "복사 실패를 예외로 내보냄": ("_safe_snapshot", lambda plan, profile, design: (_ for _ in ()).throw(TypeError("cannot copy"))),
    "인코딩 오류를 변환하지 않음": ("plan_digest", "no_unicode_guard"),                    # 아래에서 만든다
    "식별자 형식 검사 제거": ("_ID_FORMAT", __import__("re").compile(r".*", __import__("re").S)),
    "감사 기록에 식별자 원문을 그대로 기록": ("_audit_text", lambda value: value if isinstance(value, str) else str(value)),
    "지문 형식 검사 제거": ("_DIGEST_FORMAT", __import__("re").compile(r".*", __import__("re").S)),
    "데이터클래스 reason 포함": ("_jsonable", None),                                   # 아래에서 원본을 감싸 만든다
    "승인 없음의 요청 ID도 형식 검사·해시": ("_audit_request_id", lambda approval: provision._audit_text(approval.request_id if approval else "")),
    "실수 값을 전부 거부": ("_jsonable", "reject_floats"),                                # 아래에서 원본을 감싸 만든다
    "판정 안에서 다시 복사": ("_evaluate_on_snapshot", "double_copy"),
    "정수 인자 검사 제거": ("_bad_integer_param", lambda spec: None),
    "딕셔너리 키를 문자열로 바꿔 합침": ("_jsonable", "stringify_keys"),                 # 아래에서 원본을 감싸 만든다                    # 아래에서 원본을 감싸 만든다
}


@pytest.mark.parametrize("name", list(MUTANTS))
def test_r2_mutants_are_caught(monkeypatch, name):
    attr, repl = MUTANTS[name]
    if name == "인코딩 오류를 변환하지 않음":
        def no_unicode_guard(plan, *, profile=None, design=None):                         # 변조: 인코딩 실패를 그대로 올린다(UnicodeEncodeError)
            import hashlib
            body = {"profile": provision._jsonable(profile), "design": provision._jsonable(design, drop_reason=True), "plan": provision._jsonable(plan)}
            canonical = json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
            return hashlib.sha256(canonical.encode("utf-8")).hexdigest()
        def check_only_type_error(approval, plan, profile, design):                       # 변조: 두 겹 방어(변환 + ValueError 처리) 중 나머지도 제거
            saved = approval.plan_digest
            if not isinstance(saved, str) or not saved.strip():
                return provision._deny("approval_digest_missing", "approval_digest_missing")
            if not provision._DIGEST_FORMAT.fullmatch(saved):
                return provision._deny("design_not_in_plan", "design_not_in_plan")
            try:
                fresh = provision.plan_digest(plan, profile=profile, design=design)
            except TypeError:
                return provision._deny("digest_uncomputable", "digest_uncomputable")
            return None if fresh == saved else provision._deny("design_not_in_plan", "design_not_in_plan")
        monkeypatch.setattr(provision, "_check_digest", check_only_type_error)           # 두 방어를 함께 빼야 시험이 실패한다(한 겹만으로도 막히는 이중 방어)
        repl = no_unicode_guard
    if name == "딕셔너리 키를 문자열로 바꿔 합침":
        real_keys = provision._jsonable

        def _stringified(obj):                                                            # 변조: 이전 동작 — 키를 str()로 바꿔 서로 다른 키를 합친다
            from dataclasses import fields as _fields, is_dataclass as _is_dc
            if _is_dc(obj) and not isinstance(obj, type):
                clone = copy.copy(obj)
                for f in _fields(obj):
                    setattr(clone, f.name, _stringified(getattr(obj, f.name)))
                return clone
            if isinstance(obj, dict):
                return {str(k): _stringified(v) for k, v in obj.items()}
            if isinstance(obj, (list, tuple)):
                return [_stringified(v) for v in obj]
            return obj

        def merges_keys(obj, *, drop_reason=False):
            return real_keys(_stringified(obj), drop_reason=drop_reason)
        repl = merges_keys
    if name == "실수 값을 전부 거부":
        real_json_f = provision._jsonable

        def rejects_floats(obj, *, drop_reason=False):                                    # 변조: 유한한 실수도 거부한다
            if isinstance(obj, float):
                raise TypeError("float")
            return real_json_f(obj, drop_reason=drop_reason)
        repl = rejects_floats
    if name == "판정 안에서 다시 복사":
        real_eval = provision._evaluate_on_snapshot

        def copies_again(**kw):                                                           # 변조: 이미 복사한 값을 판정 안에서 또 복사한다
            kw["plan"] = provision._snapshot(kw["plan"])
            return real_eval(**kw)
        repl = copies_again
    if name == "데이터클래스 reason 포함":
        real_json = provision._jsonable

        def keeps_dataclass_reason(obj, *, drop_reason=False):                            # 변조: 데이터클래스에서는 reason을 빼지 않는다
            from dataclasses import is_dataclass
            if is_dataclass(obj) and not isinstance(obj, type):
                return real_json(obj, drop_reason=False)
            return real_json(obj, drop_reason=drop_reason)
        repl = keeps_dataclass_reason
    monkeypatch.setattr(provision, attr, repl)
    try:
        result = scenario_suite()
    except Exception:                                                                    # 방어를 깨서 예외가 새어 나오는 것도 '시험이 잡았다'는 뜻이다
        result = ["exception"]
    assert result != []                                                          # 방어를 깨면 시험이 잡는다
