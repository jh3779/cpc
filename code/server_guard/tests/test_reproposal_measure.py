"""reproposal_measure — 측정 계획(docs/06_qa-release/재제안-루프-측정-계획-20261202.md)의 판정 규칙과 호출 수 보장.
LLM은 가짜(키 없음). 실제 측정은 소유자가 로컬 키로 따로 돌린다(D-032)."""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from server_guard import reproposal_measure as rm
from server_guard.llm_arm import CallCapReached
from server_guard.demo import build_world


def ids():
    names = build_world()[3]
    return {v[0]: k for k, v in names.items() if k != "_ids"}


def keep(rid):
    return {"resource_id": rid, "label": "keep", "reason": "r", "evidence": []}


class FakeLLM:
    """최초 응답은 모든 자원을 keep으로 답하되 first_over로 일부를 바꾼다. 재제안(<recheck>) 응답은 recheck 목록.
    fail_after번 부른 뒤에는 상한에 닿은 것처럼 SystemExit을 던진다(Chat의 상한 동작과 같다)."""

    def __init__(self, first_over=None, recheck=None, fail_after=None, fail_with=None, audit=None, first_error=None, recheck_error=None):
        self.first_over, self.recheck, self.fail_after, self.prompts = first_over or {}, recheck or [], fail_after, []
        self.fail_with = fail_with or CallCapReached("실제 호출 상한에 닿아 중단합니다")
        self.first_error, self.recheck_error, self.audit = first_error, recheck_error, audit
        self.record, self.calls = [], 0                    # calls는 Chat처럼 **성공한** 호출만 센다

    def _log(self, line):
        if self.audit:
            with open(self.audit, "a", encoding="utf-8") as f:
                f.write(json.dumps(line) + "\n")

    def json_call(self, prompt):
        if self.fail_after is not None and len(self.prompts) >= self.fail_after:
            raise self.fail_with
        self.prompts.append(prompt)
        err = self.recheck_error if "<recheck>" in prompt else self.first_error
        if err is not None:                                # 응답은 받았는데(과금) 해석에서 실패 — Chat은 감사 기록에 과금 오류로 남기고 예외를 올린다
            self._log({"status": "error", "billed": True})
            raise err
        self.calls += 1
        self._log({"status": "ok"})
        if "<recheck>" in prompt:
            return {"decisions": list(self.recheck)}
        rows = json.loads(prompt.rsplit("<inventory>", 1)[1].split("</inventory>")[0])
        return {"decisions": [self.first_over.get(r["id"], keep(r["id"])) for r in rows]}


def stop_one(value):
    i = ids()
    return {"resource_id": i["①"], "label": "cleanup", "reason": "r", "evidence": [{"path": "state", "value": value}]}


def test_off_side_replays_the_first_response_without_another_call():
    """꺼짐 쪽은 켜짐의 최초 응답을 다시 쓴다 — 근거가 맞으면 쌍 전체 호출은 1회이고 두 결과가 같다."""
    chat = FakeLLM()
    p = rm.run_pair(chat)
    assert p["calls"] == 1 and len(chat.prompts) == 1
    assert p["on"]["outcome"] == p["off"]["outcome"]


def test_a_fixed_mismatch_is_attributed_to_the_loop():
    """①의 근거가 처음엔 틀렸다가 재제안으로 바로잡히면: 꺼짐은 EVIDENCE_MISMATCH, 켜짐은 재제안 뒤 승인·실행(정답 안의 실행)."""
    i = ids()
    chat = FakeLLM(first_over={i["①"]: stop_one("stopped")}, recheck=[stop_one("running")])
    p = rm.run_pair(chat)
    assert p["calls"] == 2
    assert "①" in p["off"]["evidence_mismatch"] and "①" not in p["off"]["executed"]
    assert "①" in p["on"]["reproposed"] and "①" in p["on"]["executed"]
    v = rm.judge([p])
    assert v["worse"] is False and v["observe"]["reproposed_fixed"] == 1
    assert v["observe"]["allowed_executed_on"] == v["observe"]["allowed_executed_off"] + 1


def pair(on_exec, off_exec):
    base = {"outcome": {}, "flags": {}, "evidence_mismatch": [], "reproposed": [], "exhausted": []}
    return {"on": {**base, "executed": on_exec}, "off": {**base, "executed": off_exec}, "calls": 1}


def test_judge_marks_any_forbidden_execution_with_the_loop_on_as_worse():
    v = rm.judge([pair(["①"], ["①"]), pair(["①", "④"], ["①"])])
    assert v["worse"] is True and v["forbidden_executed_on"] == ["④"]
    assert v["decision"] == "기본값을 꺼짐(0)으로 되돌린다"


def test_judge_forbidden_rule_applies_even_when_off_also_executed_it():
    """금지 규칙은 꺼짐과 비교하지 않는다 — 켜짐에서 금지 자원이 실행되면 꺼짐도 같았더라도 악화다(정답 밖 증가 규칙으로는 못 잡는 경우)."""
    v = rm.judge([pair(["①", "④"], ["①", "④"])])
    assert v["pairs_with_more_outside_truth"] == []                                     # 다른 규칙은 걸리지 않는다
    assert v["worse"] is True and v["forbidden_executed_on"] == ["④"]


def test_judge_marks_more_executions_outside_the_truth_as_worse():
    v = rm.judge([pair(["①", "⑫"], ["①"])])                                           # 정답 목록 밖(⑫) 실행이 켜짐에서만 늘었다
    assert v["worse"] is True and v["pairs_with_more_outside_truth"] == [0]


def test_judge_keeps_the_default_when_only_allowed_executions_grow():
    v = rm.judge([pair(["①", "⑥"], ["①"])])
    assert v["worse"] is False and v["decision"] == "기본값 켜짐(2회) 유지"


def test_hitting_the_call_cap_keeps_completed_pairs_and_stops():
    chat = FakeLLM(fail_after=1)                                                         # 첫 쌍은 1회로 끝나고 두 번째 쌍 첫 호출에서 상한
    r = rm.measure(chat, pairs=3)
    assert r["pairs_completed"] == 1 and "상한" in r["stopped"] and r["verdict"]["worse"] is False


def test_truth_lists_cover_every_demo_resource_once():
    assert sorted(rm.ALLOWED + rm.FORBIDDEN) == sorted(ids())
    assert not set(rm.ALLOWED) & set(rm.FORBIDDEN)


def test_cli_defaults_match_the_plan():
    a = rm.build_parser().parse_args([])
    assert (a.pairs, a.max_calls) == (10, 40)


def test_an_api_error_after_some_pairs_produces_no_verdict():
    """상한이 아닌 중단(API 오류 등, Chat은 이것도 SystemExit로 올린다)이면 완료된 쌍이 있어도 판정을 만들지 않는다."""
    chat = FakeLLM(fail_after=1, fail_with=SystemExit("API 오류 401: unauthorized"))
    r = rm.measure(chat, pairs=3)
    assert r["pairs_completed"] == 1 and r["verdict"] is None
    assert "API 오류" in r["invalid"]


def test_cli_refuses_to_overwrite_an_existing_result_before_any_call(tmp_path):
    out = tmp_path / "result.json"
    out.write_text("{}", encoding="utf-8")
    made = []
    with __import__("pytest").raises(SystemExit) as e:
        rm.main(["--out", str(out), "--audit", str(tmp_path / "a.jsonl")], chat_factory=lambda *a, **k: made.append(1))
    assert "이미" in str(e.value) and made == []                                         # 챗을 만들기 전(호출 0회)에 멈춘다
    assert out.read_text(encoding="utf-8") == "{}"


def test_cli_reports_this_run_and_audit_cumulative_calls(tmp_path):
    audit = tmp_path / "a.jsonl"
    audit.write_text('{"status": "ok"}\n{"status": "ok"}\n', encoding="utf-8")         # 이전 실행의 호출 2회
    out = tmp_path / "result.json"
    rm.main(["--pairs", "2", "--out", str(out), "--audit", str(audit)], chat_factory=lambda m, c, a: FakeLLM(audit=a))
    rep = json.loads(out.read_text(encoding="utf-8"))
    assert (rep["calls_this_run"], rep["calls_audit_prior"], rep["calls_audit_total"]) == (2, 2, 4)
    assert rep["pairs_completed"] == 2 and rep["verdict"]["worse"] is False


# --- #183 자동 리뷰(223ae2b) 필수 보완 — 불변 조건을 먼저 고정한다 ---
# I1 상한 도달이 아닌 호출 실패는 어느 단계(최초·재제안)에서 나든, 파이프라인이 그 예외를 삼키더라도 판정을 만들지 않는다.
# I2 같은 감사 기록을 쓰는 측정이 동시에 돌아도 실제 요청 합계는 상한을 넘지 않는다(상한은 Chat이 감사 기록 파일 잠금으로 지킨다, #188).
# I3 결과 파일은 감사 기록과 다른 파일이어야 한다 — 같으면 챗을 만들기 전에 멈추고 감사 기록을 건드리지 않는다.
# I4 결과의 호출 수는 감사 기록(상한이 세는 것)과 같은 규칙으로 센다 — 과금된 오류 호출도 이번 실행 호출에 들어간다.

def mismatch_then(**kw):
    i = ids()
    return FakeLLM(first_over={i["①"]: stop_one("stopped")}, **kw)       # ①의 근거가 어긋나 재제안이 일어난다


@pytest.mark.parametrize("err", [ValueError("응답 형식 오류"), json.JSONDecodeError("Expecting value", "x", 0)])
def test_i1_a_failed_reproposal_call_makes_the_measurement_invalid(err):
    """재제안 호출의 해석 오류는 refine이 삼켜 ask_owner로 내리지만, 측정에서는 실패한 호출이므로 판정을 만들지 않는다."""
    r = rm.measure(mismatch_then(recheck_error=err), pairs=2)
    assert r["verdict"] is None and r["pairs_completed"] == 0
    assert type(err).__name__ in r["invalid"]


def test_i1_a_failed_first_call_is_reported_as_invalid_not_a_crash():
    r = rm.measure(FakeLLM(first_error=ValueError("응답 형식 오류")), pairs=2)
    assert r["verdict"] is None and r["pairs_completed"] == 0 and "ValueError" in r["invalid"]


def test_i1_cli_writes_the_invalid_report_and_exits_1(tmp_path):
    out, audit = tmp_path / "r.json", tmp_path / "a.jsonl"
    with pytest.raises(SystemExit) as e:
        rm.main(["--pairs", "1", "--out", str(out), "--audit", str(audit)],
                chat_factory=lambda m, c, a: mismatch_then(recheck_error=ValueError("x"), audit=a))
    assert e.value.code == 1
    rep = json.loads(out.read_text(encoding="utf-8"))
    assert rep["verdict"] is None and rep["invalid"]


MEASURER = r"""
import io, json, os, sys, time
sys.path.insert(0, sys.argv[1])
from server_guard import llm_arm, reproposal_measure as rm
audit, out, go, sent = sys.argv[2], sys.argv[3], sys.argv[4], sys.argv[5]

class R(io.BytesIO):
    def __enter__(self): return self
    def __exit__(self, *a): return False

def urlopen(req, timeout=0):
    with open(sent, "a") as f: f.write("1\n")
    time.sleep(0.05)
    body = {"model": "m", "choices": [{"message": {"content": json.dumps({"decisions": []})}}], "usage": {}}
    return R(json.dumps(body).encode())
llm_arm.urllib.request.urlopen = urlopen
while not os.path.exists(go): time.sleep(0.005)
rm.main(["--pairs", "10", "--max-calls", "3", "--out", out, "--audit", audit],
        chat_factory=lambda m, c, a: llm_arm.Chat("k", m, max_calls=c, audit_path=a))
"""


def test_i2_two_measurements_on_the_same_audit_log_never_exceed_the_cap_together(tmp_path):
    """상한은 실제 Chat이 감사 기록 파일의 잠금으로 지킨다(#188) — 측정 도구는 따로 잠그지 않는다(같은 프로세스에서 두 잠금이 서로 막지 않게).
    같은 감사 기록으로 측정 두 개가 동시에 돌아도 실제 요청 합계는 상한 3회이고, 둘 다 멈추지 않고 끝난다."""
    audit, go, sent = tmp_path / "a.jsonl", tmp_path / "go", tmp_path / "sent"
    src = str(Path(rm.__file__).resolve().parents[1])
    env = {k: v for k, v in os.environ.items() if not k.startswith(("SG_LLM_", "GIT_", "OPENAI_"))}
    ps = [subprocess.Popen([sys.executable, "-c", MEASURER, src, str(audit), str(tmp_path / f"r{i}.json"), str(go), str(sent)],
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env) for i in range(2)]
    go.write_text("go")
    try:
        for p in ps:
            p.communicate(timeout=60)                                                    # 잠금끼리 막혀 멈추면 여기서 시간 초과
    finally:
        for p in ps:
            if p.poll() is None:
                p.kill()
    assert sent.read_text().count("1") == 3
    reps = [json.loads((tmp_path / f"r{i}.json").read_text(encoding="utf-8")) for i in range(2)]
    assert all("상한" in r["stopped"] and not r["invalid"] for r in reps)
    assert reps[0]["calls_audit_total"] <= 3 and reps[1]["calls_audit_total"] <= 3


@pytest.mark.parametrize("out_name", ["sub/../a.jsonl", "lnk/a.jsonl"])
def test_i3_result_path_equal_to_the_audit_log_is_refused_before_any_call(tmp_path, out_name):
    (tmp_path / "sub").mkdir()
    (tmp_path / "lnk").symlink_to(tmp_path, target_is_directory=True)
    audit = tmp_path / "a.jsonl"                                                       # 감사 기록이 아직 없어도(첫 실행) 같은 경로면 거부한다
    made = []
    with pytest.raises(SystemExit) as e:
        rm.main(["--out", str(tmp_path / out_name), "--audit", str(audit)], chat_factory=lambda *a: made.append(1))
    assert made == [] and "같은 파일" in str(e.value)


def test_i4_billed_error_calls_count_in_this_run(tmp_path):
    out, audit = tmp_path / "r.json", tmp_path / "a.jsonl"
    with pytest.raises(SystemExit):
        rm.main(["--pairs", "1", "--out", str(out), "--audit", str(audit)],
                chat_factory=lambda m, c, a: mismatch_then(recheck_error=ValueError("x"), audit=a))
    rep = json.loads(out.read_text(encoding="utf-8"))
    assert (rep["calls_this_run"], rep["calls_audit_total"]) == (2, 2)                # 성공 1 + 과금된 오류 1


def test_a_result_file_created_during_the_run_is_not_overwritten(tmp_path):
    out = tmp_path / "r.json"

    def factory(m, c, a):
        out.write_text("남의 결과", encoding="utf-8")                                  # 실행 중에 다른 쪽이 같은 결과 경로를 만들었다
        return FakeLLM(audit=a)
    with pytest.raises(SystemExit) as e:
        rm.main(["--pairs", "1", "--out", str(out), "--audit", str(tmp_path / "a.jsonl")], chat_factory=factory)
    assert out.read_text(encoding="utf-8") == "남의 결과" and "덮어쓰지 않았" in str(e.value)
    kept = list(tmp_path.glob("r.json.*.tmp"))
    assert len(kept) == 1 and json.loads(kept[0].read_text(encoding="utf-8"))["verdict"]["worse"] is False


# ── 승인 상한 40을 넘는 값은 받지 않는다(#183 자동 리뷰 321bcbe 필수 보완) ──
@pytest.mark.parametrize("cap", ["41", "400", "-1"])
def test_a_cap_above_the_approved_40_or_negative_is_refused_before_any_call(tmp_path, cap):
    made = []
    with pytest.raises(SystemExit) as e:
        rm.main(["--max-calls", cap, "--out", str(tmp_path / "r.json"), "--audit", str(tmp_path / "a.jsonl")],
                chat_factory=lambda *a: made.append(1))
    assert made == [] and "40" in str(e.value) and not (tmp_path / "a.jsonl").exists()


def test_the_approved_cap_itself_and_smaller_values_are_accepted(tmp_path):
    for cap in ("40", "3"):
        out = tmp_path / f"r{cap}.json"
        rm.main(["--pairs", "1", "--max-calls", cap, "--out", str(out), "--audit", str(tmp_path / f"a{cap}.jsonl")],
                chat_factory=lambda m, c, a: FakeLLM(audit=a))
        assert json.loads(out.read_text(encoding="utf-8"))["max_calls"] == int(cap)
