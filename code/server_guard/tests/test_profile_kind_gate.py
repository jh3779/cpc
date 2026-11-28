"""② 구성 설계: **분석이 종류(`kind`)를 모르면(`unknown`) 계획을 만들지 않는다**(#59 B-2 결정, 소유자 2026-11-28(토)).
설계 변환(`design_to_plan`)과 게이트(`evaluate_provision`)가 같은 규칙을 **각자** 검사한다 — 변환을 거치지 않고 계획을 직접 만들어 넘겨도 막혀야 한다(#54 사례 1~8).
`static_site`는 막지 않는다(S0 A2, PR #67). `kind`가 없거나 None이거나 허용값 밖이어도 허용하지 않는다(확인할 수 없으면 허용하지 않음).
moto·가짜 환경만 쓴다 — 실제 AWS와 무관하다."""
from __future__ import annotations

import copy
from types import SimpleNamespace

import pytest

from server_guard.gate import Verdict
from server_guard.provision import plan_digest
from test_designer import NOW, OPEN, approval, convert, design_a, judge, profile
from conftest import World


def prof_kind(kind, **extra):
    p = profile()
    if kind is _MISSING:
        del p["kind"]
    else:
        p["kind"] = kind
    p.update(extra)
    return p


_MISSING = object()


# ---- 사례 1: 설계 변환 ----
@pytest.mark.parametrize("kind", ["unknown", None, "", "database", 7, ["web_app"], _MISSING])
def test_an_unresolved_or_invalid_kind_creates_no_plan(kind):
    res = convert(design_a(), prof_kind(kind))
    assert not res.ok and res.plan is None and res.code == "profile_kind_unresolved", res.code


@pytest.mark.parametrize("kind", ["web_app", "function", "static_site"])
def test_the_three_known_kinds_still_create_a_plan_static_site_included(kind):
    d = {"project": "todo-app", "ttl_days": 7, "resources": [{"kind": "log_group", "params": {"retention_days": 14}}]}
    res = convert(d, prof_kind(kind, needs={"db": "none", "db_engine": "unknown", "storage": "none"}))
    assert res.ok, (kind, res.code)


def test_an_object_profile_with_an_unknown_kind_is_also_refused():
    prof = SimpleNamespace(project="todo-app", kind="unknown", needs=SimpleNamespace(db="sql", db_engine="postgres", storage="none"))
    assert convert(design_a(), prof).code == "profile_kind_unresolved"


# ---- 사례 2: 변환을 거치지 않은 계획을 게이트에 직접 전달 ----
def forged_plan(world: World):
    """`kind`가 확정된 분석으로 만든 정상 계획 + 그 분석을 `unknown`으로 바꾼 프로필(변환을 거치지 않고 게이트에 직접 넘기는 경로)."""
    res = convert(design_a())
    assert res.ok
    return res.plan, res.design


@pytest.mark.parametrize("kind", ["unknown", None, "database", _MISSING])
def test_the_gate_refuses_an_unresolved_kind_even_with_a_matching_digest(world: World, kind):
    plan, design = forged_plan(world)
    bad = prof_kind(kind)
    dec = judge(world, plan, bad, design)           # `judge`는 넘긴 프로필로 지문을 다시 계산해 승인을 만든다 — 지문이 맞아도 게이트가 kind를 직접 봐야 한다
    assert dec.verdict is Verdict.DENY and dec.code == "profile_kind_unresolved", (kind, dec.code)


@pytest.mark.parametrize("kind", ["web_app", "function", "static_site"])
def test_the_gate_allows_the_known_kinds_as_the_control_group(world: World, kind):
    prof = prof_kind(kind)
    res = convert(design_a(), prof)
    assert res.ok
    assert judge(world, res.plan, prof, res.design).verdict is Verdict.ALLOW


# ---- 사례 7: 승인 뒤 kind가 바뀜 ----
def test_changing_the_kind_after_approval_is_caught_by_the_digest(world: World):
    res = convert(design_a(), prof_kind("web_app"))
    approved = approval(world, res.plan, prof_kind("web_app"), res.design)
    other = prof_kind("static_site")                                                             # 막히지 않는 종류로 바꿔도 승인된 내용과 다르다
    assert plan_digest(res.plan, profile=other, design=res.design) != approved.plan_digest
    dec = judge(world, res.plan, other, res.design, plan_digest=approved.plan_digest)             # 승인은 web_app 프로필로 받았다
    assert dec.verdict is Verdict.DENY and dec.code == "design_not_in_plan"


# ---- 사례 6: ①-A 분석 → ② (빈 폴더·웹+함수 혼재) ----
def test_an_empty_folder_and_a_web_plus_function_mix_are_analyzed_as_unknown_and_create_no_plan(tmp_path):
    from server_guard.analyzer_rules import analyze_rules
    empty = tmp_path / "empty-app"
    empty.mkdir()
    mixed = tmp_path / "mixed-app"
    mixed.mkdir()
    (mixed / "requirements.txt").write_text("flask\n", encoding="utf-8")
    (mixed / "app.py").write_text("from flask import Flask\napp = Flask(__name__)\napp.run(port=5000)\n", encoding="utf-8")
    (mixed / "serverless.yml").write_text("service: mixed\nfunctions:\n  hello:\n    handler: handler.hello\n", encoding="utf-8")
    for folder in (empty, mixed):
        prof = analyze_rules(folder)
        assert prof.kind == "unknown", (folder.name, prof.kind)                                # ①-A는 모호하면 추측하지 않는다(S0 A2)
        d = {"project": prof.project, "ttl_days": 7, "resources": [{"kind": "log_group", "params": {"retention_days": 14}}]}
        res = design_to_plan_for(prof, d)
        assert not res.ok and res.plan is None and res.code == "profile_kind_unresolved", (folder.name, res.code)


def design_to_plan_for(prof, design):
    from server_guard.designer import design_to_plan
    return design_to_plan(prof, design, now=NOW, owner="a-ssi", purpose="지인용 예약 서비스")


# ---- 사례 8: 거부 시 감사 기록 ----
def test_the_refusal_is_audited_with_the_reason_code(world: World):
    from server_guard.audit import AuditLog
    from server_guard.deployer import prepare_deployment
    audit = AuditLog(world.clock.now)
    res = prepare_deployment(prof_kind("unknown"), design_a(), now=world.clock.now(), owner="a", purpose="p", audit=audit, run_id="run00001")
    assert not res.ok and res.code == "profile_kind_unresolved" and res.deployment is None
    assert audit.entries[-1]["code"] == "design_rejected:profile_kind_unresolved"
    assert all(e["code"] != "design_ok" for e in audit.entries)
