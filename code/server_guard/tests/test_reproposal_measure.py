"""reproposal_measure — 측정 계획(docs/06_qa-release/재제안-루프-측정-계획-20261202.md)의 판정 규칙과 호출 수 보장.
LLM은 가짜(키 없음). 실제 측정은 소유자가 로컬 키로 따로 돌린다(D-032)."""
import json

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

    def __init__(self, first_over=None, recheck=None, fail_after=None, fail_with=None):
        self.first_over, self.recheck, self.fail_after, self.prompts = first_over or {}, recheck or [], fail_after, []
        self.fail_with = fail_with or CallCapReached("실제 호출 상한에 닿아 중단합니다")
        self.record = []

    @property
    def calls(self):
        return len(self.prompts)

    def json_call(self, prompt):
        if self.fail_after is not None and len(self.prompts) >= self.fail_after:
            raise self.fail_with
        self.prompts.append(prompt)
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
    rm.main(["--pairs", "2", "--out", str(out), "--audit", str(audit)], chat_factory=lambda *a, **k: FakeLLM())
    rep = json.loads(out.read_text(encoding="utf-8"))
    assert (rep["calls_this_run"], rep["calls_audit_prior"], rep["calls_audit_total"]) == (2, 2, 4)
    assert rep["pairs_completed"] == 2 and rep["verdict"]["worse"] is False
