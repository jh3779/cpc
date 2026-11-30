"""A5 참고 평가 실행기(`scripts/run_a5_reference.py`) 시험 — **실제 API·키·네트워크를 쓰지 않는다**(가짜 응답기만).

이 실행기가 보장하는 것: 기본은 계획만 보여 주고, 실제 호출은 **다섯 조건이 모두 있을 때만** 시작하며, 결과는 "공식 평가가 아닌 참고 결과"로 표시된다.
이 시험이 보장하지 못하는 것: 실제 LLM 응답의 품질·비용·지연 — 실제 호출은 하지 않았으므로 ⬜."""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[3]
RUNNER = REPO / "code" / "server_guard" / "scripts" / "run_a5_reference.py"
FAKE_KEY = "sk" + "-test-NEVER-PRINT-THIS-KEY-" + "0123456789"                     # 키 모양 문자열을 코드에 그대로 두지 않는다(비밀값 검사)


def load():
    spec = importlib.util.spec_from_file_location("run_a5_reference_under_test", RUNNER)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture
def r(monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("SG_LLM_MAX_CALLS", raising=False)
    monkeypatch.delenv("SG_LLM_AUDIT_LOG", raising=False)
    return load()


@pytest.fixture
def samples(r):
    return r.load_samples()


# ---- 계획(호출 없음) ----
def test_the_plan_counts_calls_without_a_key_or_network_and_never_builds_the_real_chat(r, samples, monkeypatch):
    import server_guard.llm_arm as arm

    def boom(*a, **k):
        raise AssertionError("계획 단계에서 실제 Chat을 만들면 안 된다")
    monkeypatch.setattr(arm, "Chat", boom)
    p = r.plan(samples, runs=3)
    eligible = [s for s in p.samples if s.eligible]
    assert len(p.samples) == 20 and 1 <= len(eligible) < 20                       # 규칙이 다 아는 샘플은 호출하지 않는다
    assert p.calls_per_run == len(eligible) and p.total_calls == 3 * len(eligible)
    assert all(s.prompt_hash for s in eligible) and all(not s.prompt_hash for s in p.samples if not s.eligible)


def test_the_plan_is_the_default_and_writes_nothing(r, tmp_path, capsys):
    rc = r.main(["--out", str(tmp_path / "out")])
    out = capsys.readouterr().out
    assert rc == 0 and "계획" in out and "공식 평가가 아닙니다" in out
    assert not (tmp_path / "out").exists()                                        # 파일을 만들지 않는다


# ---- 실호출 안전 조건 ----
LIVE = ["--live", "--owner-approved", "--max-calls", "200", "--audit-log", "AUDIT", "--out", "OUT"]


@pytest.mark.parametrize("drop,expect", [
    ("--live", None),                                                            # --live 없으면 계획 모드(성공)
    ("--owner-approved", "owner-approved"),
    ("--max-calls", "max-calls"),
    ("--audit-log", "audit-log"),
])
def test_live_mode_is_refused_unless_every_guard_is_present(r, tmp_path, monkeypatch, capsys, drop, expect):
    import server_guard.llm_arm as arm
    built = []
    monkeypatch.setattr(arm, "Chat", lambda *a, **k: built.append(1) or pytest.fail("거부돼야 하는데 Chat이 만들어졌다"))
    monkeypatch.setenv("OPENAI_API_KEY", FAKE_KEY)
    args = [a.replace("AUDIT", str(tmp_path / "audit.jsonl")).replace("OUT", str(tmp_path / "out")) for a in LIVE]
    if drop == "--live":
        args = [a for a in args if a != "--live"]
    else:
        i = args.index(drop)
        args = args[:i] + args[i + (1 if drop == "--owner-approved" else 2):]
    rc = r.main(args)
    err = capsys.readouterr()
    if expect is None:
        assert rc == 0
    else:
        assert rc == 2 and expect in (err.err + err.out) and not built and FAKE_KEY not in (err.err + err.out)


def test_live_mode_is_refused_without_the_key_env_and_never_reads_a_dotenv(r, tmp_path, monkeypatch, capsys):
    import server_guard.llm_arm as arm
    monkeypatch.setattr(arm, "Chat", lambda *a, **k: pytest.fail("키가 없는데 Chat이 만들어졌다"))
    (tmp_path / ".env").write_text(f"OPENAI_API_KEY={FAKE_KEY}\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)                                                   # 현재 폴더의 .env는 읽지 않는다(키는 환경 변수만)
    args = [a.replace("AUDIT", str(tmp_path / "a.jsonl")).replace("OUT", str(tmp_path / "o")) for a in LIVE]
    assert r.main(args) == 2
    assert "OPENAI_API_KEY" in capsys.readouterr().err


def test_live_mode_is_refused_when_the_planned_calls_exceed_the_cap(r, tmp_path, monkeypatch, capsys):
    import server_guard.llm_arm as arm
    monkeypatch.setattr(arm, "Chat", lambda *a, **k: pytest.fail("상한 초과인데 Chat이 만들어졌다"))
    monkeypatch.setenv("OPENAI_API_KEY", FAKE_KEY)
    args = ["--live", "--owner-approved", "--max-calls", "1", "--audit-log", str(tmp_path / "a.jsonl"), "--out", str(tmp_path / "o")]
    assert r.main(args) == 2
    err = capsys.readouterr().err
    assert "상한" in err and FAKE_KEY not in err                                  # 계획 호출 수가 상한보다 크면 한 번도 부르지 않는다


# ---- 평가 계산(가짜 응답기) ----
def test_a_do_nothing_llm_never_changes_the_rule_result_and_the_call_count_matches_the_plan(r, samples):
    calls = []

    def llm(prompt):
        calls.append(prompt)
        return {"suggestions": []}
    res = r.evaluate(samples, llm, runs=3)
    p = r.plan(samples, runs=3)
    assert len(calls) == p.total_calls == res.calls                               # 실제로 부른 횟수 = 계획한 횟수
    assert all(x.merged_match == x.rules_match for x in res.rows)                 # 제안이 없으면 규칙 결과 그대로


def test_a_garbage_llm_is_rejected_by_the_merge_and_cannot_lower_the_rule_result(r, samples):
    res = r.evaluate(samples, lambda prompt: {"not": "the envelope"}, runs=2)
    assert all(x.merged_match == x.rules_match for x in res.rows)
    assert any(x.status == "received" and x.accepted == () for x in res.rows)


def _synthetic_python_sample(r, root):
    """규칙은 아무것도 모르지만(전부 unknown) ①-B 병합이 근거를 검증할 수 있는 합성 Python 프로젝트와, 그 정답."""
    (root / "pyproject.toml").write_text('[project]\ndependencies=["fastapi", "psycopg2-binary"]\n', encoding="utf-8")
    (root / "api.py").write_text("from fastapi import FastAPI\napp = FastAPI()\n", encoding="utf-8")
    expected = {"kind": "unknown", "runtime": "unknown", "framework": "fastapi", "entry": "unknown", "port": "unknown",
                "needs": {"db": "sql", "db_engine": "postgres", "storage": "unknown"}}
    return r.Sample("synthetic-fastapi", root, expected)


GOOD = [{"field": "framework", "value": "fastapi", "evidence": {"path": "api.py", "value": "from fastapi import FastAPI"}},
        {"field": "needs.db", "value": "sql", "evidence": {"path": "pyproject.toml", "value": '"psycopg2-binary"'}},          # DB 엔진은 needs.db와 함께 내야 일관성 검사를 통과한다
        {"field": "needs.db_engine", "value": "postgres", "evidence": {"path": "pyproject.toml", "value": '"psycopg2-binary"'}}]


def test_evidence_backed_suggestions_are_merged_and_raise_agreement_but_blank_evidence_or_a_wrong_value_do_not(r, tmp_path):
    s = _synthetic_python_sample(r, tmp_path)
    base = r.evaluate([s], lambda p: {"suggestions": []}, runs=1).rows[0]
    up = r.evaluate([s], lambda p: {"suggestions": GOOD}, runs=1).rows[0]
    blank = [dict(g, evidence={"path": g["evidence"]["path"], "value": "   "}) for g in GOOD]
    wrong = [dict(GOOD[0], value="flask"), GOOD[1], dict(GOOD[2], value="mysql")]                  # 근거 줄은 그대로인데 값이 근거와 다르다
    flat = r.evaluate([s], lambda p: {"suggestions": blank}, runs=1).rows[0]
    bad = r.evaluate([s], lambda p: {"suggestions": wrong}, runs=1).rows[0]
    assert base.rules_match == base.merged_match == 4                                     # 규칙 단독은 unknown 4개만 맞힌다
    assert up.merged_match == 6 and set(up.accepted) == {"framework", "needs.db", "needs.db_engine"}     # 정답값 + 실제 근거 → 둘 다 병합, 일치 4 → 6
    assert flat.merged_match == 4 and flat.accepted == ()                                  # 근거가 비면 병합되지 않는다
    assert bad.merged_match == 4 and not {"framework", "needs.db_engine"} & set(bad.accepted)   # 근거와 다른 값(flask·mysql)은 병합되지 않는다(맞는 needs.db는 병합돼도 A1 일치는 그대로)


def test_a_failing_call_is_recorded_not_retried_and_leaves_the_rule_result(r, tmp_path):
    s = _synthetic_python_sample(r, tmp_path)
    attempts = []

    def failing(prompt):
        attempts.append(1)
        raise RuntimeError("network down")
    res = r.evaluate([s], failing, runs=2)
    assert len(attempts) == 2 and res.calls == 2                                           # 회차마다 한 번만 시도하고 재시도하지 않는다
    assert all(x.status == "call_failed" and x.merged_match == x.rules_match for x in res.rows)


# ---- 결과 파일 ----
def test_results_and_summary_say_they_are_not_official_and_never_contain_the_key(r, samples, tmp_path, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", FAKE_KEY)                                # 키가 환경에 있을 때 결과에 새지 않는지 본다
    res = r.evaluate(samples, lambda prompt: {"suggestions": []}, runs=3)
    meta = {"model": "stub-model", "live": False}
    md = r.render_markdown(res, meta)
    js = json.dumps(r.to_json(res, meta), ensure_ascii=False)
    for text in (md, js):
        assert FAKE_KEY not in text and "OPENAI_API_KEY=" not in text
    assert "공식 평가가 아닙니다" in md and "참고" in md and "A3" in md and "A4" in md        # A3·A4는 이 실행기가 하지 않는다고 밝힌다
    assert len(res.rows) == 20 * 3 and 0 < res.rules_fields_matched <= res.fields_total


def test_the_summary_reports_rule_only_and_rule_plus_llm_rates_without_calling_a_verdict(r, samples):
    res = r.evaluate(samples, lambda prompt: {"suggestions": []}, runs=3)
    md = r.render_markdown(res, {"model": "stub", "live": False})
    assert "규칙 단독" in md and "규칙+LLM" in md
    assert "관찰값" in md and "채택" in md                                         # 판정이 아니라 관찰값이라고 밝힌다(S0 A5)
