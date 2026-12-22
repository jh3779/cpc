"""시작 에이전트 분석·설계 평가 — 평가지표 v01 문서의 정답과 기록된 결과를 시험으로 고정한다.

문서: docs/05_execution/시작-에이전트-평가지표-v01-20261202.md
- 결정적 부분(규칙 분석 5개 프로젝트 × 8필드, 설계 검증 V01~V05·X01~X05)은 지금 코드로 다시 돌려 정답과 대조한다.
- LLM 부분(분석 규칙+LLM 15회, 설계 참조 프롬프트 15회)은 다시 호출하지 않고, 저장소에 기록된 원자료(JSONL)에서
  문서의 점수를 다시 계산해 같은지만 확인한다(키·네트워크 불필요).
"""
from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
from types import SimpleNamespace
import sys

import pytest

from server_guard.analyzer_rules import analyze_rules
from server_guard.designer import design_to_plan
from server_guard.provision_plan import MAX_TTL_DAYS

ROOT = Path(__file__).resolve().parents[1]
EVAL = ROOT / "evaluation"
sys.path.insert(0, str(EVAL))
from run_eval import FIELDS, make_design, value  # noqa: E402

KEY = json.loads((EVAL / "fixtures" / "answer_key.json").read_text(encoding="utf-8"))
DESIGN = json.loads((EVAL / "fixtures" / "design_cases.json").read_text(encoding="utf-8"))
ANALYSIS_LLM = ROOT / "results" / "llm-evaluation-20261201T135804Z.jsonl"
DESIGN_LLM = EVAL / "results" / "design-llm-evaluation-20261201T141437Z.jsonl"
DESIGN_LLM_1202 = EVAL / "results" / "design-llm-evaluation-20261202T032941Z.jsonl"
AUDIT = EVAL / "results" / "llm-audit.jsonl"


def _rows(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


# ── 분석: 필드별 분류 정확도·전체 프로파일 정확도(규칙 단독) ──────────────────────────
@pytest.mark.parametrize("project", sorted(KEY["analysis"]))
def test_rule_analysis_matches_answer_key(project):
    profile = analyze_rules(EVAL / "fixtures" / "projects" / project)
    got = {field: value(profile, field) for field in FIELDS}
    assert got == KEY["analysis"][project]


# ── 설계: 설계 검증 판정 정확도(V 정상 5 · X 위반 5) ─────────────────────────────────
@pytest.mark.parametrize("case", sorted(KEY["design_validation"]))
def test_design_validation_matches_answer_key(case):
    profile, design = make_design(case)
    result = design_to_plan(profile, design, now=datetime(2026, 12, 1, tzinfo=timezone.utc),
                            owner="evaluation", purpose="synthetic-evaluation", run_id="eval01")
    assert ("pass" if result.ok else "reject") == KEY["design_validation"][case]


# ── 설계 시험지 자체 일관성: 정답이 루브릭(프로필·사용자 요구 → 기대값)과 맞는지 ──────────
@pytest.mark.parametrize("case", DESIGN["cases"], ids=lambda c: c["id"])
def test_design_case_answer_follows_rubric(case):
    p, req, exp = case["profile"], case["user_requirements"], case["expected"]
    needs_db = p["needs"]["db"] == "sql" and p["needs"]["db_engine"] in ("postgres", "mysql")
    assert exp["compute_kind"] == {"web_app": "instance", "function": "function"}[p["kind"]]
    assert exp["db_presence"] is needs_db
    assert exp["db_engine"] == (p["needs"]["db_engine"] if needs_db else "none")
    assert exp["ttl_days"] == req["ttl_days"] and 1 <= req["ttl_days"] <= MAX_TTL_DAYS
    assert exp["access"] == req["access"] and req["access"] in ("none", "ssm")


# ── 기록된 LLM 결과에서 문서 점수를 다시 계산 ───────────────────────────────────────
def test_analysis_llm_record_reproduces_doc_scores():
    rows = _rows(ANALYSIS_LLM)
    assert len(rows) == 15 and {r["model"] for r in rows} == {"gpt-6-sol"}
    for repeat in (1, 2, 3):
        run = [r for r in rows if r["repeat"] == repeat]
        rule = sum(r["rule_profile"][f] == r["expected"][f] for r in run for f in FIELDS)
        merged = sum(r["merged_profile"][f] == r["expected"][f] for r in run for f in FIELDS)
        exact = sum(all(r["merged_profile"][f] == r["expected"][f] for f in FIELDS) for r in run)
        assert (rule, merged, exact) == (40, 39, 4)
    misses = {(r["project"], f) for r in rows for f in FIELDS if r["merged_profile"][f] != r["expected"][f]}
    assert misses == {("todo-flask", "needs.storage")}
    assert sum(r["total_tokens"] for r in rows) == 7199


def test_design_llm_record_reproduces_doc_scores():
    rows = _rows(DESIGN_LLM)
    assert len(rows) == 15 and {r["model"] for r in rows} == {"gpt-6-sol"}
    analysis_based = sum(r["scores"][f] for r in rows for f in ("compute_kind", "db_presence", "db_engine"))
    direct = sum(r["scores"][f] for r in rows for f in ("ttl_days", "access"))
    assert (analysis_based, direct) == (45, 30)
    rejected = [(r["case_id"], r["repeat"], r["validation_code"]) for r in rows if r["validation_status"] != "pass"]
    assert rejected == [("D04-resize-function", 3, "unknown_field")]
    assert sum(r["total_tokens"] for r in rows) == 7856


# ── 12-02 기록 보완 재측정: 설계 15회와 감사 기록 ─────────────────────────────────────
def test_design_llm_1202_record_reproduces_doc_scores():
    rows = _rows(DESIGN_LLM_1202)
    assert len(rows) == 15 and {r["model"] for r in rows} == {"gpt-6-sol"} and {r["model_actual"] for r in rows} == {"gpt-6-sol"}
    assert sum(sum(r["scores"].values()) for r in rows) == 75
    rejected = [(r["case_id"], r["repeat"], r["validation_code"]) for r in rows if r["validation_status"] != "pass"]
    assert rejected == [("D02-catalog-node", 2, "unknown_field")]
    assert sum(r["total_tokens"] for r in rows) == 7522


def test_audit_log_accounts_for_1202_calls():
    rows = _rows(AUDIT)
    ok = [r for r in rows if r["status"] == "ok"]
    errors = [r for r in rows if r["status"] == "error"]
    assert len(ok) == 27 and len(errors) == 1 and errors[0]["billed"] is False       # 과금 호출 27회(분석 12 + 설계 15), 거절 1회는 과금 없음
    assert {r["model_requested"] for r in rows} == {"gpt-6-sol"} and {r["model_actual"] for r in ok} == {"gpt-6-sol"}
    assert all(r["prompt_sha256"] and r["ts"] for r in rows)
    assert "sk-" not in AUDIT.read_text(encoding="utf-8")                              # 키가 기록에 없다


def test_runner_stops_before_calling_when_cap_is_short(tmp_path):
    from llm_call import open_chat
    audit = tmp_path / "audit.jsonl"
    audit.write_text('{"status":"ok"}\n' * 20, encoding="utf-8")
    args = SimpleNamespace(audit_log=str(audit), max_calls=30, model="gpt-6-sol")
    with pytest.raises(SystemExit, match="호출 전에 중단"):                           # 20 + 15 > 30이면 키를 읽기 전에 멈춘다
        open_chat(args, planned_calls=15)
