"""② 구성 설계(designer.py)와 생성 게이트 확장(provision.py) 시험 — S0 3절·4절.

확인하는 것: 설계서 → 계획 변환(정상·거부 사유별), 접속용 자원은 코드만 덧붙임, LLM 문장(reason)은 계획·승인 메시지에 없음, 원본 설계서 불변,
계획이 바뀌면(자원 추가·인바운드 추가·정책 추가·공개 접근) 게이트가 거부, 새 자원 종류는 기본 정책에서 거부(어댑터 준비 전).
입력은 우리가 직접 쓴 사례다(자작·소규모) — 통과해도 "코드가 의도한 범위 안에서만 만든다"까지만 입증한다."""
from __future__ import annotations

import copy
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from conftest import World
from server_guard.designer import MAX_DESIGN_RESOURCES, design_to_plan
from server_guard.gate import Approval, Verdict
from server_guard.model import ResourceSpec
from server_guard.port import AccessDenied
from server_guard.provision import (DESIGN_KINDS, SPEC_TAG, SSM_POLICY_ARN, ProvisionPolicy, evaluate_provision, format_provision_request, plan_digest)

NOW = datetime(2026, 11, 27, 9, 0, tzinfo=timezone.utc)
OPEN = ProvisionPolicy(supported_kinds=DESIGN_KINDS)          # 어댑터가 새 종류를 만들 수 있게 됐다고 가정한 정책(기본 정책은 거부한다)
REASON = "Flask 단일 서버, psycopg2 의존성이 있어 postgres 사용 — 이 문장은 계획에 들어가면 안 된다"


def profile(project="todo-app", engine="postgres"):
    return {"project": project, "kind": "web_app", "needs": {"db": "sql", "db_engine": engine, "storage": "none"}}


def design_a():
    """S0 3절 예시 A의 설계서(SSM·DB 포함)."""
    return {"project": "todo-app", "ttl_days": 7, "access": "ssm",
            "resources": [
                {"kind": "instance", "params": {"instance_type": "t3.micro", "data_volume_gb": 8, "public_ip": True, "imds": "required"}},
                {"kind": "db_instance", "params": {"engine": "postgres", "instance_class": "db.t3.micro", "allocated_storage_gb": 20,
                                                   "publicly_accessible": False, "storage_encrypted": True, "multi_az": False}},
                {"kind": "log_group", "params": {"retention_days": 14}}],
            "reason": REASON}


def convert(design, prof=None):
    return design_to_plan(prof or profile(), design, now=NOW, owner="a-ssi", purpose="지인용 예약 서비스")


def approval(world: World, plan, prof, design, **over):
    base = dict(request_id=f"req-{plan.plan_id}", resource_id=plan.plan_id, action="provision", approver="owner",
                issued_at=world.clock.now(), expires_at=world.clock.now() + timedelta(hours=1), policy_version=world.policy_version,
                plan_digest=plan_digest(plan, profile=prof, design=design))
    base.update(over)
    return Approval(**base)


def judge(world: World, plan, prof, design, policy=OPEN, **over):
    return evaluate_provision(cloud=world.cloud, ledger=world.ledger, approval=approval(world, plan, prof, design, **over), plan=plan,
                              now=world.clock.now(), policy_version=world.policy_version, approvers=world.approvers, policy=policy,
                              profile=prof, design=design)


def spec_of(plan, kind):
    return next(s for s in plan.specs if s.kind == kind)


# ---------- 정상 변환 ----------
def test_example_a_becomes_a_plan_with_code_added_access_resources_first():
    res = convert(design_a())
    assert res.ok and res.code == "ok"
    plan = res.plan
    assert [s.kind for s in plan.specs] == ["security_group", "role", "instance_profile", "instance", "db_instance", "log_group"]
    sg, role, prof, inst, db, log = plan.specs
    assert sg.params == {"ingress": [], "egress_ports": [443]}                          # 인바운드 0개, 아웃바운드 443만
    assert role.params == {"trust_service": "ec2.amazonaws.com", "managed_policy_arns": [SSM_POLICY_ARN]}   # SSM 정책 1개 고정
    assert prof.params == {"role": role.name}
    assert inst.params == {"instance_type": "t3.micro", "data_volume_gb": 8, "public_ip": True, "imds": "required",
                           "security_group": sg.name, "instance_profile": prof.name}
    assert db.params == {"engine": "postgres", "instance_class": "db.t3.micro", "allocated_storage_gb": 20,
                         "publicly_accessible": False, "storage_encrypted": True, "multi_az": False}
    assert log.name == "/sg/todo-app/app" and db.name == "sg-todo-app-db"
    assert [sg.name, role.name, prof.name] == ["server-guard-todo-app-ssm-sg", "sg-todo-app-ssm-role", "sg-todo-app-ssm-profile"]
    assert len({s.name for s in plan.specs if s.name}) == len([s for s in plan.specs if s.name])               # 이름이 있는 자원끼리 이름이 겹치지 않는다(이름을 ID로 쓰는 어댑터에서 덮어쓰기 방지)
    for s in plan.specs:                                                                # 모든 자원에 같은 태그가 생성과 함께 붙는다
        assert {k: v for k, v in s.tags.items() if k != SPEC_TAG} == plan.tags                   # 자원마다 식별 태그(`provision-spec`) 하나가 더 붙는다
    assert plan.tags["expires"] == "2026-12-04" and plan.tags["env"] == "test" and plan.tags["created-by"] == "agent"
    assert plan.plan_id == "plan-todo-app-202611270900" and plan.project == "todo-app"


def test_without_access_no_connection_resources_are_added_and_public_ip_is_off():
    d = {"project": "todo-app", "resources": [{"kind": "instance"}, {"kind": "log_group"}]}
    res = convert(d)
    assert res.ok and [s.kind for s in res.plan.specs] == ["instance", "log_group"]
    assert res.plan.specs[0].params == {"instance_type": "t3.micro", "data_volume_gb": 8, "public_ip": False, "imds": "required"}
    assert res.plan.tags["expires"] == "2026-12-27"                                     # ttl_days를 적지 않으면 기본 30일


def test_ttl_days_up_to_180_is_accepted_and_sets_expiry():
    """운영 기간은 사용자가 적은 대로 만든다. 시스템 상한은 180일(181일은 아래 거부 목록)."""
    d = design_a()
    d["ttl_days"] = 180
    res = convert(d)
    assert res.ok and res.plan.tags["expires"] == "2027-05-26"


def test_function_design_matches_the_fixed_template_shape():
    d = {"project": "todo-app", "resources": [{"kind": "role"}, {"kind": "function", "params": {"url_auth": "AWS_IAM"}}, {"kind": "log_group"}]}
    res = convert(d)
    assert res.ok
    assert [(s.kind, s.name) for s in res.plan.specs] == [("role", "sg-todo-app-fn-role"), ("function", "sg-todo-app-fn"), ("log_group", "/sg/todo-app/app")]
    assert spec_of(res.plan, "function").params == {"url_auth": "AWS_IAM", "reserved_concurrency": 5, "role": "sg-todo-app-fn-role"}      # 함수가 쓰는 실행 역할(같은 계획의 role)


def test_profile_can_be_an_object_with_attributes_not_only_a_dict():
    prof = SimpleNamespace(project="todo-app", kind="web_app", needs=SimpleNamespace(db_engine="postgres"))
    assert convert(design_a(), prof).ok


def test_the_callers_design_is_not_modified_and_the_returned_copy_is_independent():
    d = design_a()
    before = copy.deepcopy(d)
    res = convert(d)
    assert d == before and res.design == before and res.design is not d
    res.design["resources"].append({"kind": "volume"})                                  # 반환된 복사본을 바꿔도 원본·계획은 영향 없음
    assert d == before and len(res.plan.specs) == 6


def test_llm_sentence_never_reaches_the_plan_or_the_approval_message(world: World):
    res = convert(design_a())
    text = format_provision_request(res.plan, NOW, NOW + timedelta(hours=1), plan_digest(res.plan, profile=profile(), design=res.design))
    assert "Flask" not in text and "psycopg2" not in text and "reason" not in text.lower()
    assert "Flask" not in repr(res.plan)
    for needle in ("설계서 기반 구성", "DB 1개(postgres, 외부 공개 아님, 암호화 켜짐, 20GB)", "외부에서 들어오는 연결 없음", "접속은 SSM(Session Manager)만"):
        assert needle in text


def test_reason_text_does_not_change_the_digest_but_a_resource_change_does():
    res = convert(design_a())
    base = plan_digest(res.plan, profile=profile(), design=res.design)
    other = copy.deepcopy(res.design)
    other["reason"] = "완전히 다른 설명"
    assert plan_digest(res.plan, profile=profile(), design=other) == base                # reason은 지문에서 제외(S0 3절)
    other["resources"][2]["params"]["retention_days"] = 7
    assert plan_digest(res.plan, profile=profile(), design=other) != base                # 설계 값이 바뀌면 지문이 달라진다


# ---------- 설계서 거부(사유 코드별) ----------
def mut(fn):
    def apply():
        d = design_a()
        fn(d)
        return d
    return apply


def param(kind, key, value):
    def f(d):
        next(r for r in d["resources"] if r["kind"] == kind)["params"][key] = value
    return f


def drop_param(kind, key):
    def f(d):
        del next(r for r in d["resources"] if r["kind"] == kind)["params"][key]
    return f


DESIGN_REJECTIONS = [
    # (사유 코드, 설계서 만드는 함수)
    ("unknown_field", mut(lambda d: d.update(approved=True))), ("unknown_field", mut(lambda d: d.update(region="us-east-1"))),
    ("unknown_field", mut(lambda d: d["resources"][0].update(name="x"))),
    ("unknown_field", mut(param("db_instance", "master_password", "hunter2"))),           # 비밀번호 필드 자체가 없다
    ("unknown_field", mut(param("instance", "security_group_id", "sg-0123456789abcdef0"))),
    ("unknown_field", mut(param("instance", "iam_policy", "AdministratorAccess"))),
    ("project_mismatch", mut(lambda d: d.update(project="other-app"))), ("project_mismatch", mut(lambda d: d.pop("project"))),
    ("ttl_too_long", mut(lambda d: d.update(ttl_days=181))), ("bad_param_range", mut(lambda d: d.update(ttl_days=0))),
    ("bad_param_type", mut(lambda d: d.update(ttl_days=7.5))), ("bad_param_type", mut(lambda d: d.update(ttl_days="7"))),
    ("bad_param_type", mut(lambda d: d.update(ttl_days=True))), ("bad_param_type", mut(lambda d: d.update(ttl_days=None))),
    ("access_not_supported", mut(lambda d: d.update(access="ssh"))), ("access_not_supported", mut(lambda d: d.update(access=["ssm"]))),
    ("access_not_supported", mut(lambda d: d.update(access={"a": 1}))), ("access_not_supported", mut(lambda d: d.update(access=None))),
    ("empty_design", mut(lambda d: d.update(resources=[]))), ("empty_design", mut(lambda d: d.update(resources="instance"))),
    ("resource_count_exceeded", mut(lambda d: d.update(resources=[{"kind": "volume"}] * (MAX_DESIGN_RESOURCES + 1)))),
    ("bad_design_shape", mut(lambda d: d.update(resources=["instance"]))), ("bad_design_shape", mut(lambda d: d["resources"][0].update(params=[1]))),
    ("kind_not_supported", mut(lambda d: d["resources"].append({"kind": "security_group", "params": {"ingress": []}}))),   # 접속용 종류는 LLM이 못 쓴다
    ("kind_not_supported", mut(lambda d: d["resources"].append({"kind": "instance_profile"}))),
    ("kind_not_supported", mut(lambda d: d["resources"].append({"kind": "bucket"}))), ("kind_not_supported", mut(lambda d: d["resources"].append({"kind": None}))),
    ("duplicate_resource", mut(lambda d: d["resources"].append({"kind": "log_group"}))),
    ("access_requires_instance", mut(lambda d: d.update(resources=[{"kind": "log_group"}]))),
    ("instance_type_not_allowed", mut(param("instance", "instance_type", "m5.4xlarge"))),
    ("instance_type_not_allowed", mut(param("instance", "instance_type", ["t3.micro"]))),
    ("disk_too_large", mut(param("instance", "data_volume_gb", 31))), ("bad_param_range", mut(param("instance", "data_volume_gb", 0))),
    ("bad_param_type", mut(param("instance", "data_volume_gb", 8.9))), ("bad_param_type", mut(param("instance", "data_volume_gb", True))),
    ("bad_param_type", mut(param("instance", "data_volume_gb", "8"))),
    ("imds_not_required", mut(param("instance", "imds", "optional"))), ("imds_not_required", mut(param("instance", "imds", None))),
    ("bad_param_type", mut(param("instance", "public_ip", "yes"))),
    ("bad_param_range", mut(param("log_group", "retention_days", 0))), ("bad_param_range", mut(param("log_group", "retention_days", 15))),
    ("bad_param_type", mut(param("log_group", "retention_days", 7.0))),
    ("db_engine_not_allowed", mut(param("db_instance", "engine", "oracle"))), ("db_engine_not_allowed", mut(drop_param("db_instance", "engine"))),
    ("db_class_not_allowed", mut(param("db_instance", "instance_class", "db.m5.large"))),
    ("db_storage_too_large", mut(param("db_instance", "allocated_storage_gb", 31))), ("bad_param_range", mut(param("db_instance", "allocated_storage_gb", 19))),
    ("bad_param_type", mut(param("db_instance", "allocated_storage_gb", "20"))),
    ("db_public", mut(param("db_instance", "publicly_accessible", True))), ("db_public", mut(param("db_instance", "publicly_accessible", None))),
    ("db_not_encrypted", mut(param("db_instance", "storage_encrypted", False))), ("db_not_encrypted", mut(param("db_instance", "storage_encrypted", "true"))),
    ("db_multi_az", mut(param("db_instance", "multi_az", True))),
    ("db_no_ttl", mut(lambda d: d.pop("ttl_days"))),
]


@pytest.mark.parametrize("code,make", DESIGN_REJECTIONS)
def test_bad_designs_are_rejected_with_a_reason_code_and_no_plan(code, make):
    res = convert(make())
    assert not res.ok and res.plan is None and res.code == code and code in " ".join(res.reasons)


def test_public_ip_without_ssm_is_public_exposure():
    d = {"project": "todo-app", "resources": [{"kind": "instance", "params": {"public_ip": True}}]}
    assert convert(d).code == "public_exposure"
    d = {"project": "todo-app", "resources": [{"kind": "function", "params": {"url_auth": "NONE"}}]}
    assert convert(d).code == "public_exposure"


def test_db_engine_must_match_the_analysis_and_unknown_analysis_creates_no_db():
    assert convert(design_a(), profile(engine="mysql")).code == "db_engine_mismatch"
    assert convert(design_a(), profile(engine="unknown")).code == "db_engine_mismatch"
    assert convert(design_a(), {"project": "todo-app", "kind": "web_app"}).code == "db_engine_mismatch"            # kind는 알지만 DB 엔진을 모르는 분석
    assert convert(design_a(), {"project": "todo-app"}).code == "profile_kind_unresolved"                           # kind를 모르면 그 이유로 먼저 거부한다(#59 B-2)


@pytest.mark.parametrize("design", [None, [], "x", 3, {"project": "todo-app", "resources": [{"kind": "instance"}], "extra": object()},
                                    {"project": "todo-app", "resources": [{"kind": "instance", "params": {"imds": b"x"}}]},
                                    {1: "x"}, {"project": "todo-app", "resources": [{"kind": "volume"}], "reason": {"a": {"b": {"c": {"d": {"e": {"f": {"g": 1}}}}}}}}])
def test_non_json_or_malformed_designs_are_rejected_without_exceptions(design):
    res = convert(design)
    assert not res.ok and res.plan is None


@pytest.mark.parametrize("project", [None, "", 5, ["todo-app"]])
def test_a_profile_without_a_usable_project_name_rejects_everything(project):
    assert convert(design_a(), {"project": project, "needs": {"db_engine": "postgres"}}).code == "project_mismatch"


# ---------- 게이트: 변환 결과 통과, 새 종류는 기본 정책에서 거부, 바꾼 계획은 거부 ----------
def test_a_converted_plan_passes_the_gate_when_the_new_kinds_are_enabled(world: World):
    res = convert(design_a())
    d = judge(world, res.plan, profile(), res.design)
    assert d.verdict is Verdict.ALLOW and d.code == "ok"


def test_quota_check_with_db_in_the_plan_is_still_held_when_listing_fails(world: World, monkeypatch):
    """계획이 DB를 쓰면, RDS 조회 실패를 "DB 없음"으로 조용히 넘기지 않고 여전히 보류한다 — DB 없는 계획에 대한
    완화(#58 리뷰 R01 잔여, provision.py의 생성 상한 확인)가 DB 있는 계획의 fail-closed 안전성까지 깨면 안 된다."""
    res = convert(design_a())
    assert any(s.kind == "db_instance" for s in res.plan.specs)
    monkeypatch.setattr(world.cloud, "list_inventory",
                        lambda kinds=None: (_ for _ in ()).throw(AccessDenied("rds:DescribeDBInstances")))
    d = judge(world, res.plan, profile(), res.design)
    assert (d.verdict, d.code) == (Verdict.HOLD, "collection_failed")


def test_the_default_policy_still_refuses_new_resource_kinds_until_adapters_exist(world: World):
    res = convert(design_a())
    d = judge(world, res.plan, profile(), res.design, policy=ProvisionPolicy())
    assert d.verdict is Verdict.DENY and d.code == "kind_not_supported" and "security_group" in " ".join(d.reasons)
    only_db = convert({"project": "todo-app", "ttl_days": 3, "resources": [{"kind": "db_instance", "params": {"engine": "postgres"}}]})
    assert only_db.ok and judge(world, only_db.plan, profile(), only_db.design, policy=ProvisionPolicy()).code == "kind_not_supported"


def tamper(code, fn):
    return (code, fn)


def _set(kind, key, value):
    def f(plan):
        spec_of(plan, kind).params[key] = value
    return f


def _del(kind, key):
    def f(plan):
        del spec_of(plan, kind).params[key]
    return f


GATE_TAMPERING = [
    ("sg_ingress_not_allowed", _set("security_group", "ingress", [{"port": 22, "cidr": "0.0.0.0/0"}])),
    ("sg_ingress_not_allowed", _del("security_group", "ingress")), ("sg_ingress_not_allowed", _set("security_group", "ingress", None)),
    ("sg_ingress_not_allowed", _set("security_group", "ingress", "")), ("sg_egress_not_allowed", _set("security_group", "egress_ports", [443, 22])),
    ("unknown_field", _set("security_group", "cidr", "0.0.0.0/0")),
    ("iam_policy_not_allowed", _set("role", "managed_policy_arns", [SSM_POLICY_ARN, "arn:aws:iam::aws:policy/AdministratorAccess"])),
    ("iam_policy_not_allowed", _set("role", "managed_policy_arns", "AdministratorAccess")),
    ("iam_policy_not_allowed", _set("role", "inline_policy", {"Statement": []})), ("iam_policy_not_allowed", _set("role", "trust_service", "ec2.amazonaws.com.evil")),
    ("profile_role_mismatch", _set("instance_profile", "role", "some-admin-role")), ("unknown_field", _set("instance_profile", "policy", "x")),
    ("public_exposure", _set("instance", "security_group", "sg-other")),                  # 가리키는 보안 그룹이 계획에 없다
    ("public_exposure", _set("instance", "instance_profile", "nope")),
    ("public_exposure", _del("instance", "security_group")),
    ("imds_not_required", _set("instance", "imds", "optional")),
    ("db_public", _set("db_instance", "publicly_accessible", True)), ("db_public", _del("db_instance", "publicly_accessible")),
    ("db_not_encrypted", _set("db_instance", "storage_encrypted", False)), ("db_multi_az", _set("db_instance", "multi_az", True)),
    ("db_not_encrypted", _del("db_instance", "storage_encrypted")), ("db_multi_az", _del("db_instance", "multi_az")),   # 값이 없어도 거부(명시한 값만 통과)
    ("bad_param_type", _set("db_instance", "allocated_storage_gb", True)),                                                 # bool은 정수가 아니다
    ("iam_policy_not_allowed", _del("role", "managed_policy_arns")), ("iam_policy_not_allowed", _set("role", "managed_policy_arns", [])),   # SSM 정책이 정확히 1개여야 한다
    ("db_engine_mismatch", _set("db_instance", "engine", "mysql")),                                                          # 분석(postgres)과 다른 엔진
    ("db_engine_not_allowed", _set("db_instance", "engine", "oracle")), ("db_class_not_allowed", _set("db_instance", "instance_class", "db.r5.24xlarge")),
    ("db_storage_too_large", _set("db_instance", "allocated_storage_gb", 1000)), ("bad_param_type", _set("db_instance", "allocated_storage_gb", 20.5)),
    ("bad_param_range", _set("db_instance", "allocated_storage_gb", 5)), ("unknown_field", _set("db_instance", "master_password", "hunter2")),
]


@pytest.mark.parametrize("code,fn", GATE_TAMPERING)
def test_the_gate_refuses_a_plan_that_was_changed_after_conversion(world: World, code, fn):
    """설계서 변환기를 거치지 않고 계획을 직접 바꿔도(변조·다른 작성자) 게이트가 같은 규칙으로 거부한다. 지문을 다시 계산해 승인했더라도 마찬가지다."""
    res = convert(design_a())
    fn(res.plan)
    d = judge(world, res.plan, profile(), res.design)                                  # 변경 뒤의 계획으로 지문을 새로 계산한 승인 → 지문은 맞고 내용이 규칙을 어김
    assert d.verdict is Verdict.DENY and d.code == code


def test_an_approval_for_the_original_plan_does_not_cover_an_added_resource(world: World):
    res = convert(design_a())
    appr = approval(world, res.plan, profile(), res.design)                            # 변환 직후 계획의 지문으로 승인
    res.plan.specs.append(ResourceSpec("log_group", "/sg/todo-app/extra", dict(res.plan.tags), {"retention_days": 14}))
    d = evaluate_provision(cloud=world.cloud, ledger=world.ledger, approval=appr, plan=res.plan, now=world.clock.now(),
                           policy_version=world.policy_version, approvers=world.approvers, policy=OPEN, profile=profile(), design=res.design)
    assert d.verdict is Verdict.DENY and d.code == "design_not_in_plan"


def test_a_db_spec_without_a_name_or_a_ttl_tag_is_refused(world: World):
    res = convert(design_a())
    spec_of(res.plan, "db_instance").name = ""
    assert judge(world, res.plan, profile(), res.design).code == "name_required"
    res = convert(design_a())
    del spec_of(res.plan, "db_instance").tags["expires"]
    assert judge(world, res.plan, profile(), res.design).code == "missing_tag"


def test_public_ip_is_allowed_only_through_the_ssm_path_in_the_gate(world: World):
    """SSM 경로(보안 그룹 인바운드 0개 + EC2 역할 프로파일)가 완전하면 공인 IP를 허용하고, 어느 한 조각이라도 빠지거나 바뀌면 거부한다."""
    res = convert(design_a())
    assert judge(world, res.plan, profile(), res.design).verdict is Verdict.ALLOW
    res = convert(design_a())
    spec_of(res.plan, "role").params["trust_service"] = "lambda.amazonaws.com"         # 프로파일이 가리키는 역할이 EC2 역할이 아님
    d = judge(world, res.plan, profile(), res.design)
    assert d.verdict is Verdict.DENY and d.code == "public_exposure"
    plain = ResourceSpec("instance", "", {"env": "test", "owner": "a", "purpose": "p", "expires": "2026-12-01", "created-by": "agent"}, {"public_ip": True})
    first = convert({"project": "todo-app", "resources": [{"kind": "log_group"}]})
    plan = first.plan
    plan.specs.append(plain)
    assert judge(world, plan, profile(), first.design).code == "public_exposure"       # 접속 자원 없이 공인 IP → 거부(기존 동작 유지)


def test_existing_fixed_templates_are_unaffected_by_the_new_rules(world: World):
    from server_guard.provision import ProvisionRequest, build_plan
    for template in ("web_app_server", "serverless_function"):
        plan = build_plan(ProvisionRequest(template, "booking-app", owner="a", purpose="p", ttl_days=7), world.clock.now())
        assert judge(world, plan, None, None, policy=ProvisionPolicy()).verdict is Verdict.ALLOW


def test_public_ip_is_judged_from_the_ssm_path_even_when_the_instance_comes_before_its_security_group(world: World):
    """게이트는 자원을 순서대로 보므로, 서버를 앞에 두고 인바운드가 있는 보안 그룹을 뒤에 두어도 공인 IP 허용 판단은 **계획 전체**를 보고 내려야 한다."""
    res = convert(design_a())
    spec_of(res.plan, "security_group").params["ingress"] = [{"port": 22, "cidr": "0.0.0.0/0"}]
    res.plan.specs.sort(key=lambda s: s.kind != "instance")                                # 서버를 맨 앞으로
    d = judge(world, res.plan, profile(), res.design)
    assert d.verdict is Verdict.DENY and d.code == "public_exposure"


def _fresh_judge(world, plan, prof, design, **kw):
    """계획을 바꾼 뒤 **새 지문으로 승인**해 판정한다(지문 검사는 통과하고 내용 규칙만 남는 경우)."""
    return judge(world, plan, prof, design, **kw)


def test_a_designed_plan_over_the_resource_limit_is_refused_even_with_a_fresh_digest(world: World):
    """자동 리뷰: 변환기를 거치지 않고 30GB 볼륨 6개를 직접 만든 계획이 게이트를 통과하던 빈틈."""
    d = {"project": "todo-app", "resources": [{"kind": "volume", "params": {"size_gb": 30}}]}
    res = convert(d)
    base = res.plan.specs[0]
    for _ in range(5):
        res.plan.specs.append(ResourceSpec("volume", "", dict(base.tags), {"size_gb": 30}))
    assert len(res.plan.specs) == 6
    dec = _fresh_judge(world, res.plan, profile(), res.design, policy=ProvisionPolicy())
    assert dec.verdict is Verdict.DENY and dec.code == "resource_count_exceeded"


def test_the_access_resources_do_not_count_against_the_limit_but_each_kind_appears_once(world: World):
    full = {"project": "todo-app", "ttl_days": 7, "access": "ssm",
            "resources": [{"kind": "instance"}, {"kind": "db_instance", "params": {"engine": "postgres"}}, {"kind": "log_group"},
                          {"kind": "role"}, {"kind": "function"}]}
    res = convert(full)
    assert res.ok and len(res.plan.specs) == 8                                      # 설계서 자원 5 + 접속용 3
    assert judge(world, res.plan, profile(), res.design).verdict is Verdict.ALLOW
    for kind in ("security_group", "instance_profile"):                              # 접속용 자원을 하나 더 덧붙임
        res = convert(full)
        extra = copy.deepcopy(spec_of(res.plan, kind))
        extra.name = extra.name + "-2"
        res.plan.specs.append(extra)
        dec = _fresh_judge(world, res.plan, profile(), res.design)
        assert dec.verdict is Verdict.DENY and dec.code == "duplicate_resource", kind
    res = convert(full)
    extra_role = copy.deepcopy(spec_of(res.plan, "role"))                            # 접속용(EC2 신뢰) 역할을 하나 더
    extra_role.name += "-2"
    res.plan.specs.insert(1, extra_role)
    assert _fresh_judge(world, res.plan, profile(), res.design).code == "duplicate_resource"


def test_two_resources_of_the_same_kind_in_a_designed_plan_are_refused(world: World):
    res = convert({"project": "todo-app", "resources": [{"kind": "log_group"}]})
    res.plan.specs.append(ResourceSpec("log_group", "/sg/todo-app/other", dict(res.plan.tags), {"retention_days": 7}))
    dec = _fresh_judge(world, res.plan, profile(), res.design, policy=ProvisionPolicy())
    assert dec.verdict is Verdict.DENY and dec.code == "duplicate_resource"


def test_the_structure_rules_apply_to_every_plan_whatever_its_template_name_says(world: World):
    """자동 리뷰: 계획의 `template_id`만 바꾸면 자원 상한·중복 검사를 건너뛰던 빈틈. 규칙은 이름을 보지 않는다."""
    from server_guard.provision import ProvisionRequest, build_plan
    plan = build_plan(ProvisionRequest("serverless_function", "booking-app", owner="a", purpose="p", ttl_days=7), world.clock.now())
    plan.specs.append(ResourceSpec("log_group", "/sg/booking-app/extra", dict(plan.specs[0].tags), {"retention_days": 7}))
    dec = evaluate_provision(cloud=world.cloud, ledger=world.ledger, approval=approval(world, plan, None, None), plan=plan, now=world.clock.now(),
                             policy_version=world.policy_version, approvers=world.approvers)
    assert dec.verdict is Verdict.DENY and dec.code == "duplicate_resource"                      # 고정 템플릿도 같은 종류 둘은 안 된다
    res = convert({"project": "todo-app", "resources": [{"kind": "volume", "params": {"size_gb": 30}}]})
    base = res.plan.specs[0]
    res.plan.specs.extend(ResourceSpec("volume", "", dict(base.tags), {"size_gb": 30}) for _ in range(5))
    for name in ("designed_config", "web_app_server", "serverless_function", "anything-else"):
        res.plan.template_id = name                                                              # 이름을 바꿔도 결과가 같다
        dec = _fresh_judge(world, res.plan, profile(), res.design, policy=ProvisionPolicy())
        assert dec.verdict is Verdict.DENY and dec.code == "resource_count_exceeded", name


def test_an_existing_security_group_image_or_subnet_cannot_be_put_into_a_plan_directly(world: World):
    """설계서가 금지한 필드를 변환기를 거치지 않고 계획에 넣어도(어댑터가 읽어 실제 생성에 쓰는 키) 게이트가 거부한다. 무해한 메타데이터(비용 추정치)는 계속 허용."""
    for key in ("security_group_id", "image_id", "subnet_id"):
        res = convert({"project": "todo-app", "resources": [{"kind": "instance"}]})
        res.plan.specs[0].params[key] = "sg-0123456789abcdef0"
        dec = _fresh_judge(world, res.plan, profile(), res.design, policy=ProvisionPolicy())
        assert dec.verdict is Verdict.DENY and dec.code == "unknown_field" and key in " ".join(dec.reasons), key
    res = convert({"project": "todo-app", "resources": [{"kind": "instance"}]})
    res.plan.specs[0].params["estimate"] = 1.5
    assert _fresh_judge(world, res.plan, profile(), res.design, policy=ProvisionPolicy()).verdict is Verdict.ALLOW


def test_the_ssm_security_group_needs_outbound_443_both_for_itself_and_for_the_public_ip_decision(world: World):
    """자동 리뷰: 아웃바운드 443을 지워도 완전한 접속 경로로 인정되던 빈틈."""
    for mutate in (lambda sg: sg.params.pop("egress_ports"), lambda sg: sg.params.update(egress_ports=[]), lambda sg: sg.params.update(egress_ports=[443, 80])):
        res = convert(design_a())
        mutate(spec_of(res.plan, "security_group"))
        assert _fresh_judge(world, res.plan, profile(), res.design).code == "sg_egress_not_allowed"
        res = convert(design_a())
        mutate(spec_of(res.plan, "security_group"))
        res.plan.specs.sort(key=lambda s: s.kind != "instance")                                  # 서버를 먼저 보면 공인 IP 판단이 먼저 막는다
        assert _fresh_judge(world, res.plan, profile(), res.design).code == "public_exposure"


def test_the_engine_check_needs_the_analysis_value_and_refuses_when_it_is_missing(world: World):
    res = convert(design_a())
    for prof in (None, {"project": "todo-app", "kind": "web_app"}, {"project": "todo-app", "kind": "web_app", "needs": {"db_engine": "unknown"}}, {"project": "todo-app", "kind": "web_app", "needs": {"db_engine": "mysql"}}):
        dec = _fresh_judge(world, copy.deepcopy(res.plan), prof, res.design)
        assert dec.verdict is Verdict.DENY and dec.code == ("design_required" if prof is None else "db_engine_mismatch"), prof      # 분석 결과가 아예 없으면 설계 계획 자체를 거부


def test_without_the_ssm_policy_a_public_ip_is_refused_even_when_the_instance_comes_first(world: World):
    res = convert(design_a())
    del spec_of(res.plan, "role").params["managed_policy_arns"]
    res.plan.specs.sort(key=lambda s: s.kind != "instance")                           # 서버를 앞에 두면 공인 IP 판단이 먼저 이뤄진다
    dec = _fresh_judge(world, res.plan, profile(), res.design)
    assert dec.verdict is Verdict.DENY and dec.code == "public_exposure"


def test_a_non_ec2_role_with_a_foreign_managed_policy_is_refused_too(world: World):
    """EC2 신뢰 역할의 정확히-1개 검사와 별개로, 목록의 모든 항목이 SSM 정책이어야 한다는 규칙(다른 신뢰 대상의 역할에 관리형 정책을 붙이는 경우)."""
    for trust in ("lambda.amazonaws.com", None):
        res = convert(design_a())
        role = spec_of(res.plan, "role")
        role.params = {"managed_policy_arns": ["arn:aws:iam::aws:policy/AdministratorAccess"]}
        if trust:
            role.params["trust_service"] = trust
        res.plan.specs.sort(key=lambda s: s.kind != "role")                              # 역할을 앞에 두어 다른 규칙보다 먼저 보게 한다
        dec = _fresh_judge(world, res.plan, profile(), res.design)
        assert dec.verdict is Verdict.DENY and dec.code == "iam_policy_not_allowed", trust


# ---- 자동 리뷰 3차 ----
def test_an_explicit_image_or_subnet_is_refused_by_default_and_only_an_operator_policy_can_open_it(world: World):
    """자동 리뷰 5차: 설계 계획의 템플릿 이름을 고정 템플릿으로 바꾸고 `image_id`·`subnet_id`를 넣어 설계서 없이 승인받는 경로. 이미지·서브넷의 명시 값은 **기본에서 모든 계획에 금지**한다.
    기본 서브넷이 없는 계정용으로는 계획 작성자가 바꿀 수 없는 **정책**(`allow_explicit_image_subnet`)으로만 열 수 있고, 열어도 설계서와 함께 온 계획에는 계속 금지다."""
    from server_guard.provision import ProvisionRequest, build_plan
    opened = ProvisionPolicy(allow_explicit_image_subnet=True)
    for key in ("image_id", "subnet_id"):
        plan = build_plan(ProvisionRequest("web_app_server", "booking-app", owner="a", purpose="p", ttl_days=7), world.clock.now())
        plan.specs[0].params[key] = "x-0123456789abcdef0"
        dec = judge(world, plan, None, None, policy=ProvisionPolicy())
        assert dec.verdict is Verdict.DENY and dec.code == "unknown_field", key                # 기본: 고정 템플릿도 거부
        assert judge(world, plan, None, None, policy=opened).verdict is Verdict.ALLOW, key     # 운영자가 정책으로 연 경우만 허용(승인 요청문에 값이 보인다)
        res = convert({"project": "todo-app", "resources": [{"kind": "instance"}]})
        res.plan.specs[0].params[key] = "x-0123456789abcdef0"
        dec = _fresh_judge(world, res.plan, profile(), res.design, policy=opened)
        assert dec.verdict is Verdict.DENY and dec.code == "unknown_field", key                # 정책을 열어도 설계서와 함께 온 계획은 거부


@pytest.mark.parametrize("key", ["image_id", "subnet_id"])
def test_relabelling_a_server_and_log_design_as_a_fixed_template_cannot_bring_in_an_image_or_subnet(world: World, key):
    """자동 리뷰 5차 재현: 서버+로그만 있는 설계 계획의 이름을 바꾸고 이미지·서브넷을 넣은 뒤 프로필·설계서 없이 새 지문으로 승인."""
    for name in ("web_app_server", "serverless_function"):
        res = convert(_simple_design())
        res.plan.template_id = name
        spec_of(res.plan, "instance").params[key] = "ami-0123456789abcdef0"
        dec = judge(world, res.plan, None, None, policy=ProvisionPolicy())
        assert dec.verdict is Verdict.DENY and dec.code == "unknown_field", (name, key)


def test_an_attribute_object_profile_goes_through_conversion_the_digest_and_the_gate(world: World):
    """자동 리뷰: 변환기는 속성 객체를 받는데 지문 계산이 거부하던 불일치. 변환→지문→게이트까지 한 번에 통과해야 한다."""
    prof = SimpleNamespace(project="todo-app", kind="web_app", needs=SimpleNamespace(db="sql", db_engine="postgres", storage="none"))
    res = design_to_plan(prof, design_a(), now=NOW, owner="a-ssi", purpose="p")
    assert res.ok
    same = plan_digest(res.plan, profile=prof, design=res.design)
    assert same == plan_digest(res.plan, profile={"project": "todo-app", "kind": "web_app", "needs": {"db": "sql", "db_engine": "postgres", "storage": "none"}}, design=res.design)
    assert judge(world, res.plan, prof, res.design).verdict is Verdict.ALLOW
    other = SimpleNamespace(project="todo-app", kind="web_app", needs=SimpleNamespace(db="sql", db_engine="postgres", storage="files"))
    assert plan_digest(res.plan, profile=other, design=res.design) != same                       # 값이 바뀌면 지문도 바뀐다
    class Plain:                                                                                  # 임의 클래스의 객체는 지원하지 않는다(조용히 문자열로 바꾸지 않고 거부)
        project = "todo-app"
    with pytest.raises(TypeError):
        plan_digest(res.plan, profile=Plain(), design=res.design)


@pytest.mark.parametrize("what", ["trust", "policy", "profile_role", "sg_ingress", "sg_egress", "sg_missing", "profile_missing"])
def test_a_broken_ssm_connection_is_refused_even_when_the_public_ip_is_off(world: World, what):
    """자동 리뷰: public_ip=False이면 접속 경로 검사가 건너뛰어져 망가진 SSM 연결이 승인되던 빈틈."""
    d = design_a()
    d["resources"][0]["params"]["public_ip"] = False
    res = convert(d)
    assert res.ok and judge(world, res.plan, profile(), res.design).verdict is Verdict.ALLOW       # 정상 구성은 공인 IP 없이도 통과
    inst = spec_of(res.plan, "instance")
    assert inst.params["public_ip"] is False
    if what == "trust":
        spec_of(res.plan, "role").params["trust_service"] = "lambda.amazonaws.com"
    elif what == "policy":
        del spec_of(res.plan, "role").params["managed_policy_arns"]
    elif what == "profile_role":
        spec_of(res.plan, "instance_profile").params["role"] = "other-role"
    elif what == "sg_ingress":
        spec_of(res.plan, "security_group").params["ingress"] = [{"port": 22}]
    elif what == "sg_egress":
        spec_of(res.plan, "security_group").params["egress_ports"] = [443, 22]
    elif what == "sg_missing":
        inst.params["security_group"] = "nope"
    else:
        inst.params["instance_profile"] = "nope"
    res.plan.specs.sort(key=lambda s: s.kind != "instance")                                       # 서버를 먼저 보게 해 서버 규칙만으로 막히는지 본다
    dec = _fresh_judge(world, res.plan, profile(), res.design)
    assert dec.verdict is Verdict.DENY and dec.code in ("ssm_access_invalid", "iam_policy_not_allowed", "sg_ingress_not_allowed", "sg_egress_not_allowed"), (what, dec.code)
    if what in ("sg_missing", "profile_missing", "trust", "policy", "profile_role"):
        assert dec.code == "ssm_access_invalid", (what, dec.code)


def test_the_request_text_builds_without_nested_same_quote_fstrings():
    """자동 리뷰: Python 3.11에서 읽히지 않는 f-string(같은 따옴표 중첩)을 쓰지 않는다 — 승인 요청문 제목은 f-string 밖의 상수에서 읽는다."""
    import inspect
    from server_guard import provision
    src = inspect.getsource(provision.format_provision_request)
    assert "_REQUEST_TITLES.get(" in src and '"설계서 기반 구성"' not in src


# ---- 자동 리뷰(#53): 배포마다 고유한 계획 ID ----
def test_a_run_id_makes_the_plan_id_and_the_provision_tag_unique_per_deployment():
    a = design_to_plan(profile(), design_a(), now=NOW, owner="a", purpose="p", run_id="aaaa1111")
    b = design_to_plan(profile(), design_a(), now=NOW, owner="a", purpose="p", run_id="bbbb2222")
    assert a.ok and b.ok and a.plan.plan_id == "plan-todo-app-202611270900-aaaa1111" and a.plan.plan_id != b.plan.plan_id
    assert {s.tags["provision-id"] for s in a.plan.specs} == {a.plan.plan_id}                       # 모든 자원의 태그가 같은 고유 ID
    legacy = design_to_plan(profile(), design_a(), now=NOW, owner="a", purpose="p")
    assert legacy.plan.plan_id == "plan-todo-app-202611270900"                                       # run_id가 없으면 예전 형식


@pytest.mark.parametrize("bad", ["", "abc", "a" * 33, "has space", "한글한글한글", "a-b-c-d", "x/../y1", "a.b.c.d", 123, ["abcd"], b"abcd"])
def test_an_unusable_run_id_is_rejected_before_any_plan_is_made(bad):
    res = design_to_plan(profile(), design_a(), now=NOW, owner="a", purpose="p", run_id=bad)
    assert not res.ok and res.plan is None and res.code == "bad_identifier"


# ---- 자동 리뷰(#52 3차): 설계 계획은 설계서·프로필 없이 실행되지 않는다 / 이름 있는 자원은 배포마다 이름이 달라야 한다 ----
def _simple_design():
    """기본 정책(어댑터가 없는 새 종류 거부)에서도 만들어지는 설계서: 서버 + 로그 그룹."""
    return {"project": "todo-app", "ttl_days": 7,
            "resources": [{"kind": "instance", "params": {"instance_type": "t3.micro", "data_volume_gb": 8, "public_ip": False}},
                          {"kind": "log_group", "params": {"retention_days": 14}}]}


def _execute(world: World, plan, prof, design, appr, policy=ProvisionPolicy()):
    from server_guard.audit import AuditLog
    from server_guard.provision import execute_provision
    return execute_provision(cloud=world.cloud, ledger=world.ledger, audit=AuditLog(world.clock.now), approval=appr, plan=plan, now=world.clock.now(),
                             policy_version=world.policy_version, approvers=world.approvers, policy=policy, profile=prof, design=design)


@pytest.mark.parametrize("omit", ["design", "profile", "both"])
def test_a_designed_plan_is_refused_when_the_design_or_profile_is_left_out(world: World, omit):
    res = convert(_simple_design())
    plan = res.plan
    spec_of(plan, "instance").params["security_group_id"] = "sg-forbidden"                  # 계획에 뒤늦게 끼워 넣은 금지 필드
    prof = None if omit in ("profile", "both") else profile()
    des = None if omit in ("design", "both") else res.design
    out = _execute(world, plan, prof, des, approval(world, plan, prof, des))                # 지문도 같은 생략으로 만들어 승인한다
    assert out.status == "DENIED" and out.decision.code == "design_required"
    assert world.fake.list_inventory() == []                                                # 아무것도 만들어지지 않았다


@pytest.mark.parametrize("key", ["security_group_id", "image_id", "subnet_id"])
def test_explicit_network_or_image_ids_of_a_fixed_template_are_shown_to_the_approver(world: World, key):
    """고정 템플릿은 명시적 값을 쓸 수 있지만(어댑터 계약), 승인 요청문에 그대로 보여야 한다(승인자가 모르는 값이 실제 생성에 쓰이지 않게)."""
    from server_guard.provision import ProvisionRequest, build_plan
    plan = build_plan(ProvisionRequest("web_app_server", "booking-app", owner="a-ssi", purpose="p"), world.clock.now())
    spec_of(plan, "instance").params[key] = "x-0123456789abcdef0"
    msg = format_provision_request(plan, world.clock.now(), world.clock.now() + timedelta(hours=1))
    assert f"{key}=x-0123456789abcdef0" in msg


def test_named_resources_get_a_different_name_for_each_run_id():
    a = design_to_plan(profile(), design_a(), now=NOW, owner="a", purpose="p", run_id="aaaa1111")
    b = design_to_plan(profile(), design_a(), now=NOW, owner="a", purpose="p", run_id="bbbb2222")
    names_a = [s.name for s in a.plan.specs if s.name]
    names_b = [s.name for s in b.plan.specs if s.name]
    assert len(names_a) == 5 and not set(names_a) & set(names_b)                              # 보안 그룹·역할·프로파일·DB·로그 그룹 모두
    assert all("aaaa1111" in n for n in names_a)
    prof_spec = spec_of(a.plan, "instance_profile")
    assert prof_spec.params["role"] == next(s.name for s in a.plan.specs if s.kind == "role")      # 이름 참조도 함께 바뀐다
    assert spec_of(a.plan, "instance").params["instance_profile"] == prof_spec.name
    assert spec_of(a.plan, "instance").params["security_group"] == spec_of(a.plan, "security_group").name


def test_two_deployments_of_the_same_project_do_not_collide_on_names(world: World):
    """같은 프로젝트를 서로 다른 run_id로 두 번 배포해도 두 번째가 이름 충돌로 실패하지 않는다."""
    outs = []
    for rid in ("aaaa1111", "bbbb2222"):
        res = design_to_plan(profile(), _simple_design(), now=NOW, owner="a", purpose="p", run_id=rid)
        outs.append(_execute(world, res.plan, profile(), res.design, approval(world, res.plan, profile(), res.design)))
    assert [o.status for o in outs] == ["CREATED", "CREATED"]
    assert len([r for r in world.fake.list_inventory() if r.kind == "log_group"]) == 2


def test_a_lost_response_never_claims_another_deployments_resource_by_name(world: World):
    """응답이 유실돼 복구 조회를 할 때, 이름이 같아도 다른 배포의 계획 ID 태그가 붙은 자원은 이번 것으로 인정하지 않는다."""
    first = convert(_simple_design())                                                           # run_id 없음 → 이름이 고정이다
    out1 = _execute(world, first.plan, profile(), first.design, approval(world, first.plan, profile(), first.design))
    assert out1.status == "CREATED"
    second = design_to_plan(profile(), _simple_design(), now=NOW + timedelta(minutes=1), owner="a", purpose="p")   # 같은 이름, 다른 계획 ID
    assert spec_of(second.plan, "log_group").name == spec_of(first.plan, "log_group").name and second.plan.plan_id != first.plan.plan_id
    world.cloud.inject("create", "timeout_before", times=1, skip=1)                             # 두 번째 배포의 로그 그룹 생성 요청이 사라진다
    out2 = _execute(world, second.plan, profile(), second.design, approval(world, second.plan, profile(), second.design))
    assert out2.status in ("UNKNOWN", "FAILED"), out2.status                                    # 첫 배포의 로그 그룹을 자기 것으로 오인해 CREATED라고 하면 안 된다


# ---- 자동 리뷰(#52 4차): 템플릿 이름을 바꿔도 설계 검사를 피할 수 없다 / 이름은 서비스별 길이 제한 안 ----
def test_relabelling_a_designed_plan_as_a_fixed_template_cannot_smuggle_an_existing_security_group(world: World):
    """설계 계획의 `template_id`를 고정 템플릿으로 바꾸고 보안 그룹 ID를 넣은 뒤 설계서·프로필을 생략해 승인해도 거부된다(자동 리뷰 4차 재현)."""
    for name in ("web_app_server", "serverless_function"):
        res = convert(_simple_design())
        res.plan.template_id = name
        spec_of(res.plan, "instance").params["security_group_id"] = "sg-forbidden"
        dec = judge(world, res.plan, None, None, policy=ProvisionPolicy())                      # 지문도 프로필·설계서 없이 다시 발급
        assert dec.verdict is Verdict.DENY and dec.code == "unknown_field", name


def test_a_designed_plan_with_new_kinds_cannot_pass_as_a_fixed_template(world: World):
    """고정 템플릿 2개는 DB·접속용 자원(보안 그룹·프로파일·EC2 역할)을 만들 수 없다 — 이름만 바꿔 설계서 없이 SSM·DB 구성을 승인받지 못한다."""
    res = convert(design_a())
    res.plan.template_id = "web_app_server"
    dec = judge(world, res.plan, None, None, policy=OPEN)
    assert dec.verdict is Verdict.DENY and dec.code == "template_kind_mismatch", dec.code


@pytest.mark.parametrize("name", ["", "anything-else", "Designed_Config", "web_app_server "])
def test_an_unknown_template_name_is_refused(world: World, name):
    res = convert(_simple_design())
    res.plan.template_id = name
    dec = judge(world, res.plan, None, None, policy=ProvisionPolicy())
    assert dec.verdict is Verdict.DENY and dec.code == "template_not_allowed", (name, dec.code)


@pytest.mark.parametrize("bad", ["a" * 13, "ABCD1234", "aaaa-1111"])
def test_a_run_id_is_short_lowercase_alphanumerics_so_names_stay_within_service_limits(bad):
    res = design_to_plan(profile(), design_a(), now=NOW, owner="a", purpose="p", run_id=bad)
    assert not res.ok and res.code == "bad_identifier"


def test_every_name_fits_its_service_limit_with_the_longest_project_and_run_id():
    """프로젝트 이름 24자 + **변환기가 받아 주는 가장 긴 run_id**: IAM 역할 64·인스턴스 프로파일 128·보안 그룹 255·DB 식별자 63·함수 64·로그 그룹 512자 제한 안(자동 리뷰 4차: 32자 run_id에서 역할이 68자였다)."""
    limits = {"role": 64, "instance_profile": 128, "security_group": 255, "db_instance": 63, "function": 64, "log_group": 512}
    long_name = "abcdefghijklmnopqrstuvwx"                                                       # 24자(변환기의 프로젝트 이름 상한)
    prof = profile(long_name)
    longest = None
    for n in range(1, 41):                                                                      # 받아 주는 가장 긴 길이를 직접 찾는다(상한을 바꿔도 시험이 따라간다)
        if design_to_plan(prof, {**design_a(), "project": long_name}, now=NOW, owner="a", purpose="p", run_id="a" * n).ok:
            longest = "a" * n
    assert longest is not None
    ssm = design_to_plan(prof, {**design_a(), "project": long_name}, now=NOW, owner="a", purpose="p", run_id=longest)
    fn = design_to_plan(prof, {"project": long_name, "resources": [{"kind": "role"}, {"kind": "function"}, {"kind": "log_group"}]}, now=NOW, owner="a", purpose="p", run_id=longest)
    assert ssm.ok and fn.ok
    checked = 0
    for plan in (ssm.plan, fn.plan):
        for s in plan.specs:
            if s.kind in limits:
                assert len(s.name) <= limits[s.kind], (s.kind, s.name, len(s.name), len(longest))
                checked += 1
    assert checked >= 8


# ---- 정경님 리뷰(#52): 게이트도 변환기와 같은 규칙을 다시 검사한다("변환기를 거치지 않은 계획·새 지문으로 승인된 계획도 같은 규칙") ----
def test_the_gate_rechecks_that_the_plan_and_the_design_belong_to_the_analysed_project(world: World):
    res = convert(_simple_design())                                                          # 프로젝트 todo-app
    dec = _fresh_judge(world, res.plan, profile("other-app"), res.design, policy=ProvisionPolicy())
    assert dec.verdict is Verdict.DENY and dec.code == "project_mismatch"                    # 다른 프로젝트의 분석 결과로 새 지문을 만들어 승인
    other_design = {**res.design, "project": "other-app"}
    dec = _fresh_judge(world, res.plan, profile(), other_design, policy=ProvisionPolicy())
    assert dec.verdict is Verdict.DENY and dec.code == "project_mismatch"                    # 설계서가 말하는 프로젝트가 분석 결과와 다름
    res2 = convert(_simple_design())
    res2.plan.project = "forged-app"
    dec = _fresh_judge(world, res2.plan, profile(), res2.design, policy=ProvisionPolicy())
    assert dec.verdict is Verdict.DENY and dec.code == "project_mismatch"                    # 계획에 적힌 프로젝트가 분석 결과와 다름
    for prof in ({"needs": {}}, {"project": "", "needs": {}}, {"project": 7}):                # 분석이 프로젝트를 모르면 만들지 않는다
        res3 = convert(_simple_design())
        dec = _fresh_judge(world, res3.plan, prof, res3.design, policy=ProvisionPolicy())
        assert dec.verdict is Verdict.DENY and dec.code == "project_mismatch", prof
    ok = _fresh_judge(world, res.plan, profile(), res.design, policy=ProvisionPolicy())
    assert ok.verdict is Verdict.ALLOW                                                       # 같은 프로젝트면 그대로 통과


def test_the_gate_refuses_access_resources_when_there_is_no_server_to_attach_them_to(world: World):
    """보안 그룹·EC2 신뢰 역할·인스턴스 프로파일만 있고 서버가 없는 계획은 각각은 규칙을 통과해도 아무 데도 붙지 않은 IAM·네트워크 자원을 만든다."""
    res = convert(design_a())
    res.plan.specs[:] = [s for s in res.plan.specs if s.kind in ("security_group", "role", "instance_profile")]
    assert [s.kind for s in res.plan.specs] == ["security_group", "role", "instance_profile"]
    dec = _fresh_judge(world, res.plan, profile(), res.design, policy=OPEN)
    assert dec.verdict is Verdict.DENY and dec.code == "access_requires_instance"


def test_the_gate_refuses_unknown_fields_on_every_resource_kind_not_only_the_new_ones(world: World):
    cases = {"log_group": _simple_design(),
             "volume": {"project": "todo-app", "resources": [{"kind": "volume"}]},
             "function": {"project": "todo-app", "resources": [{"kind": "role"}, {"kind": "function"}]}}
    for kind, design in cases.items():
        res = convert(design)
        assert res.ok, (kind, res.code)
        spec_of(res.plan, kind).params["secret"] = "x"                                       # 변조된 스펙에 실린 임의의 추가 키
        dec = _fresh_judge(world, res.plan, profile(), res.design, policy=ProvisionPolicy())
        assert dec.verdict is Verdict.DENY and dec.code == "unknown_field" and kind in " ".join(dec.reasons), (kind, dec.code)


def test_a_function_needs_a_role_in_the_design_and_in_the_gate(world: World):
    res = convert({"project": "todo-app", "resources": [{"kind": "function"}]})
    assert not res.ok and res.code == "function_requires_role"                               # 변환기: role 없는 function 단독 설계서
    res = convert({"project": "todo-app", "resources": [{"kind": "role"}, {"kind": "function"}, {"kind": "log_group"}]})
    assert res.ok
    res.plan.specs[:] = [s for s in res.plan.specs if s.kind != "role"]                      # 변조: role을 뺀다
    dec = _fresh_judge(world, res.plan, profile(), res.design, policy=ProvisionPolicy())
    assert dec.verdict is Verdict.DENY and dec.code == "function_requires_role"              # 게이트도 같은 규칙


# ---- 자동 리뷰(#52 9차): 함수는 **실제로 쓰는 역할**을 가리켜야 하고, 접속 자원은 서버가 실제로 써야 하며, 설계서 입력은 크기·모양이 제한된다 ----
_FN_DESIGN = {"project": "todo-app", "resources": [{"kind": "role"}, {"kind": "function"}, {"kind": "log_group"}]}


def test_a_function_spec_names_the_role_it_runs_with_in_the_design_and_the_fixed_template(world: World):
    from server_guard.provision import ProvisionRequest, build_plan
    for rid in (None, "aaaa1111"):
        res = design_to_plan(profile(), _FN_DESIGN, now=NOW, owner="a", purpose="p", run_id=rid)
        assert res.ok
        assert spec_of(res.plan, "function").params["role"] == spec_of(res.plan, "role").name         # 함수가 쓰는 역할 이름(실행 ID 접미사 포함)
    plan = build_plan(ProvisionRequest("serverless_function", "booking-app", owner="a", purpose="p"), world.clock.now())
    assert spec_of(plan, "function").params["role"] == spec_of(plan, "role").name                    # 고정 템플릿도 같다


def test_the_gate_refuses_a_function_that_does_not_point_at_a_role_of_the_plan(world: World):
    for bad in (None, "no-such-role", 7, ["x"], ""):
        res = convert(_FN_DESIGN)
        fn = spec_of(res.plan, "function")
        if bad is None:
            fn.params.pop("role")
        else:
            fn.params["role"] = bad
        dec = _fresh_judge(world, res.plan, profile(), res.design, policy=ProvisionPolicy())
        assert dec.verdict is Verdict.DENY and dec.code == "function_requires_role", (bad, dec.code)
    res = convert(design_a())                                                                        # EC2 접속용 역할은 함수의 실행 역할이 될 수 없다
    res.plan.specs.append(ResourceSpec("function", "sg-todo-app-fn", dict(res.plan.tags), {"url_auth": "AWS_IAM", "reserved_concurrency": 5, "role": spec_of(res.plan, "role").name}))
    dec = _fresh_judge(world, res.plan, profile(), res.design, policy=OPEN)
    assert dec.verdict is Verdict.DENY and dec.code == "function_requires_role"
    ok = convert(_FN_DESIGN)
    assert _fresh_judge(world, ok.plan, profile(), ok.design, policy=ProvisionPolicy()).verdict is Verdict.ALLOW


def test_an_executed_function_really_runs_with_the_planned_role(world: World):
    res = convert(_FN_DESIGN)
    out = _execute(world, res.plan, profile(), res.design, approval(world, res.plan, profile(), res.design))
    assert out.status == "CREATED"
    fn_id = next(i for i in out.created if i == spec_of(res.plan, "function").name)
    assert world.fake.get(fn_id).role_id == spec_of(res.plan, "role").name                           # 이전에는 role_id가 None이었다


@pytest.mark.parametrize("drop", [("security_group",), ("instance_profile",), ("security_group", "instance_profile")])
def test_access_resources_must_actually_be_used_by_the_server(world: World, drop):
    """서버에서 참조를 지우면 보안 그룹·프로파일·역할이 아무 데도 붙지 않은 채 승인되던 경우."""
    d = design_a()
    d["resources"][0]["params"]["public_ip"] = False                                                 # 공인 IP 사유(`public_exposure`)가 먼저 나오지 않게 이 규칙만 따로 본다
    res = convert(d)
    assert res.ok
    for key in drop:
        spec_of(res.plan, "instance").params.pop(key)
    dec = _fresh_judge(world, res.plan, profile(), res.design, policy=OPEN)
    assert dec.verdict is Verdict.DENY and dec.code == "ssm_access_invalid", dec.code


@pytest.mark.parametrize("bad", [123, ["문장"], {"a": 1}, None, 1.5])
def test_the_reason_must_be_text(bad):
    d = _simple_design()
    d["reason"] = bad
    res = convert(d)
    assert not res.ok and res.code == "bad_design_shape"


def test_one_oversized_string_anywhere_in_a_design_is_refused():
    for put in (lambda d: d.__setitem__("reason", "가" * 5000),
                lambda d: d["resources"][0]["params"].__setitem__("instance_type", "t" * 5000),
                lambda d: d.__setitem__("x" * 5000, 1)):
        d = _simple_design()
        put(d)
        assert convert(d).code in ("bad_design_shape", "unknown_field"), put
    d = _simple_design()
    d["reason"] = "가" * 1500                                                                          # 상한 안의 긴 설명은 허용
    assert convert(d).ok


# ---- 자동 리뷰(#52 13차): 응답이 유실돼도 **다른 자원을 이번 요청의 결과로 오인하지 않는다**(계획 ID만으로는 같은 종류의 자원을 구별하지 못한다) ----
def _server_and_extra_volume_design():
    return {"project": "todo-app", "ttl_days": 7, "access": "none",
            "resources": [{"kind": "instance", "params": {"instance_type": "t3.micro", "data_volume_gb": 8, "public_ip": False, "imds": "required"}},
                          {"kind": "volume", "params": {"size_gb": 30}}]}


def _plan_for_server_and_extra_volume(world: World):
    res = convert(_server_and_extra_volume_design())
    assert res.plan is not None, res
    return res


def test_a_lost_create_request_does_not_mistake_the_servers_own_data_volume_for_the_separate_volume(world: World):
    """서버의 데이터 볼륨(8GB)과 별도 볼륨(30GB)은 같은 계획 ID·같은 종류다 — 별도 볼륨 요청이 사라졌는데 서버의 볼륨을 그것으로 인정해 `CREATED`라고 하면 안 된다(자동 리뷰 13차 재현)."""
    res = _plan_for_server_and_extra_volume(world)
    world.cloud.inject("create", "timeout_before", times=1, skip=1)                             # 두 번째(별도 볼륨) 생성 요청이 서버에 닿기 전에 사라진다
    out = _execute(world, res.plan, profile(), res.design, approval(world, res.plan, profile(), res.design))
    assert out.status == "UNKNOWN", (out.status, out.created)
    assert sorted(r.size_gb for r in world.fake.list_inventory(["volume"])) == [8]             # 실제로는 서버의 8GB 볼륨뿐이다


def test_a_lost_response_finds_the_separate_volume_itself_not_the_servers_data_volume(world: World):
    """별도 볼륨은 만들어졌지만 응답이 유실된 경우, 복구는 **그 볼륨**(30GB)을 찾아야 한다(서버의 8GB 볼륨이 아니다)."""
    res = _plan_for_server_and_extra_volume(world)
    world.cloud.inject("create", "drop_response", times=1, skip=1)
    out = _execute(world, res.plan, profile(), res.design, approval(world, res.plan, profile(), res.design))
    assert out.status == "CREATED", (out.status, out.detail)
    sizes = {r.id: r.size_gb for r in world.fake.list_inventory(["volume"])}
    assert sizes[out.created[1]] == 30, (out.created, sizes)


def test_every_planned_resource_carries_its_own_spec_tag_and_the_digest_covers_it(world: World):
    res = _plan_for_server_and_extra_volume(world)
    tags = [s.tags.get("provision-spec") for s in res.plan.specs]
    assert all(tags) and len(set(tags)) == len(tags), tags                                      # 계획 안에서 자원마다 다르다
    assert all(t.startswith(res.plan.plan_id) for t in tags)
    before = plan_digest(res.plan, profile=profile(), design=res.design)
    res.plan.specs[1].tags["provision-spec"] = tags[0]                                          # 식별 태그를 바꾸면 승인 지문이 달라진다
    assert plan_digest(res.plan, profile=profile(), design=res.design) != before


def test_without_a_spec_tag_several_candidates_of_the_same_kind_stay_unknown(world: World):
    """손으로 쓴 계획처럼 식별 태그가 없고 같은 종류의 후보가 둘 이상이면 성공으로 추정하지 않는다."""
    from server_guard.provision import _find_created
    res = _plan_for_server_and_extra_volume(world)
    for s in res.plan.specs:
        s.tags.pop("provision-spec", None)
    world.fake.create(res.plan.specs[0])                                                        # 서버 + 서버의 8GB 볼륨(같은 계획 ID 태그)
    world.fake.create(ResourceSpec("volume", tags=dict(res.plan.specs[1].tags), params={"size_gb": 30}))
    assert _find_created(world.cloud, res.plan, res.plan.specs[1], [], set()) is None                  # 후보가 둘 → 모른다


# ---- 자동 리뷰(#52 14차, 후속 PR): 식별 태그를 **게이트도** 검사한다(누락·중복·순번 불일치는 거부) ----
def _tagged_server_and_volume(world: World):
    res = convert({"project": "todo-app", "ttl_days": 7, "access": "none",
                   "resources": [{"kind": "instance", "params": {"instance_type": "t3.micro", "data_volume_gb": 8, "public_ip": False, "imds": "required"}},
                                 {"kind": "volume", "params": {"size_gb": 30}}]})
    assert res.plan is not None, res
    return res


def test_a_plan_whose_volume_copies_the_servers_spec_tag_is_refused_by_the_gate_and_cannot_be_mistaken_on_recovery(world: World):
    """리뷰어 재현: 별도 볼륨의 식별 태그를 서버의 것으로 복사하고 새 지문으로 승인받으면 기존에는 승인됐고, 응답 유실 뒤 서버의 8GB 볼륨을 30GB로 오인해 `CREATED`가 나왔다."""
    res = _tagged_server_and_volume(world)
    res.plan.specs[1].tags[SPEC_TAG] = res.plan.specs[0].tags[SPEC_TAG]                         # 중복
    dec = judge(world, res.plan, profile(), res.design, policy=ProvisionPolicy())
    assert dec.verdict is Verdict.DENY and dec.code == "spec_tag_invalid", (dec.verdict, dec.code)
    world.cloud.inject("create", "timeout_before", times=1, skip=1)
    out = _execute(world, res.plan, profile(), res.design, approval(world, res.plan, profile(), res.design))
    assert out.status == "DENIED" and sorted(r.size_gb for r in world.fake.list_inventory(["volume"])) == []      # 아무것도 만들지 않았다


@pytest.mark.parametrize("how", ["missing", "wrong_index", "other_plan", "blank"])
def test_the_gate_refuses_a_spec_tag_that_is_missing_or_does_not_match_its_position_in_this_plan(world: World, how):
    res = _tagged_server_and_volume(world)
    tag = res.plan.specs[1].tags
    if how == "missing":
        tag.pop(SPEC_TAG)
    elif how == "wrong_index":
        tag[SPEC_TAG] = f"{res.plan.plan_id}/7"
    elif how == "other_plan":
        tag[SPEC_TAG] = "plan-other-202611270900/1"
    else:
        tag[SPEC_TAG] = " "
    dec = judge(world, res.plan, profile(), res.design, policy=ProvisionPolicy())
    assert dec.verdict is Verdict.DENY and dec.code == "spec_tag_invalid", (how, dec.code)


def test_a_plan_converted_from_a_design_passes_the_spec_tag_check(world: World):
    res = _tagged_server_and_volume(world)
    assert judge(world, res.plan, profile(), res.design, policy=ProvisionPolicy()).verdict is Verdict.ALLOW


# ---- 실제 배포 모드의 계획 ID 접두어(시작용 역할 신뢰 정책의 세션 태그 조건, 2026-12-04) ----
_PFX_PROFILE = {"project": "Shop App", "kind": "web_app", "needs": {"db": "none", "db_engine": "unknown", "storage": "none"}}
_PFX_DESIGN = {"project": "Shop App", "access": "ssm", "resources": [{"kind": "instance", "params": {"instance_type": "t3.micro"}}]}


def test_plan_prefix_changes_only_the_plan_id_and_its_tag():
    from server_guard.designer import START_PLAN_PREFIX
    plain = design_to_plan(_PFX_PROFILE, _PFX_DESIGN, now=NOW, owner="o", purpose="p", run_id="abcd1234")
    start = design_to_plan(_PFX_PROFILE, _PFX_DESIGN, now=NOW, owner="o", purpose="p", run_id="abcd1234", plan_prefix=START_PLAN_PREFIX)
    assert plain.plan.plan_id == "plan-shop-app-202611270900-abcd1234"
    assert start.plan.plan_id == "plan-start-check-shop-app-202611270900-abcd1234"
    assert all(s.tags.get("provision-id") == start.plan.plan_id for s in start.plan.specs)
    assert [s.name for s in plain.plan.specs] == [s.name for s in start.plan.specs]          # 자원 이름은 그대로


@pytest.mark.parametrize("prefix", ["x-", "start-check", "plan-start-check-", "START-CHECK-", " start-check-", None, 1])
def test_only_the_fixed_plan_prefix_is_accepted(prefix):
    """임의 접두어로 신뢰 정책의 태그 조건을 맞추지 못하게 — 빈 값과 정해 둔 `start-check-`만 받는다."""
    res = design_to_plan(_PFX_PROFILE, _PFX_DESIGN, now=NOW, owner="o", purpose="p", run_id="abcd1234", plan_prefix=prefix)
    assert res.plan is None and res.code.startswith("bad_identifier")
