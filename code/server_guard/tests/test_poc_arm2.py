"""2안 실행기와 도구 목록(#417 PoC). 서버는 가짜이고 네트워크로 보내지 않는다."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from server_guard import poc_field_rules
from server_guard.poc_agent_tools import analysis_tools, file_tools
from server_guard.poc_arm2 import ENV_DB_DUTY, INSTRUCTIONS, STACK_DUTY, run_arm2
from server_guard.poc_fields import FIELD_NAMES, evidence, field
from server_guard.poc_role_prompts import ROLE_FIELDS, ROLE_INSTRUCTIONS
from server_guard.poc_runner import ENV_FIELDS, STACK_FIELDS, run_arm0, write_record
from test_agent_loop import ask
from test_agent_run import Budget, answer, codes, said
from test_llm_budget import http_error, server  # noqa: F401
from test_llm_responses import reply

CASE = Path(__file__).parent / "data" / "poc" / "cases" / "01"
ALL = [(name, {}) for name in ("analyze_stack", "analyze_entry_port", "analyze_env_db", "analyze_build_run")]
PROOF = [evidence("requirements.txt", 1)]


def stack(root):
    return {"fields": {**{name: field("unknown", reason="no_signal") for name in STACK_FIELDS}, "language": field("confirmed", "python", PROOF)}, "errors": []}


def env(root):
    return {"fields": {"env_names": field("confirmed", ["PORT"], PROOF), "db_candidates": field("unknown", reason="no_signal")},
            "errors": [{"code": "explore_limit", "path": None}]}


def build(root):
    raise RuntimeError(str(root))


PARTS = {"build": build, "inspect_env": env, "inspect_stack": stack}


@pytest.fixture
def run(tmp_path, server, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "k")

    def go(*replies, case=CASE, budget=None, **kwargs):
        server.replies = [item if callable(item) else reply(item) for item in replies]
        given = {"case_id": "01", "commit": "abc1234", "budget": budget or Budget(), "model": "m", "synthetic_confirmed": True, "max_calls": 50,
                 "audit_path": str(tmp_path / "a.jsonl"), **PARTS}
        return run_arm2(case, **{**given, **kwargs})
    go.path, go.server = tmp_path, server
    return go


def test_the_record_has_the_same_keys_as_the_other_arms(run):
    record, zero = run(ask(*ALL), answer()), run_arm0(CASE, case_id="01", commit="abc1234", **PARTS)
    assert set(record) == set(zero) and set(record["usage"]) == set(zero["usage"]) and set(record["measurements"]) == set(zero["measurements"])
    assert (record["arm"], record["model_config"], record["service_root"], record["run_status"]) == (2, "m", ".", "success")
    assert list(record["fields"]) == list(FIELD_NAMES)
    assert record["usage"]["calls"] == len(record["llm_calls"]) == 2 and record["measurements"]["github_api_calls"] == 0
    assert write_record(run.path / "out", record).name == "01_arm2.json"
    assert str(CASE) not in json.dumps(record)


def test_values_the_tools_confirmed_equal_the_rule_arm(run):
    record, zero = run(ask(*ALL), answer(language=said("confirmed", "java", [("requirements.txt", 1)]))), run_arm0(CASE, case_id="01", commit="c", **PARTS)
    settled = {name: item for name, item in zero["fields"].items() if item["status"] in ("confirmed", "not_applicable")}
    assert {"language", "entry", "env_names", "start_command"} <= set(settled)
    assert {name: record["fields"][name] for name in settled} == settled
    assert {item["code"] for item in zero["errors"]} == set(codes(record)) == {"explore_limit", "build_analysis_failed"}


def test_a_stopped_case_equals_the_rule_arm(run):
    """모든 도구가 답한 뒤에 끊기면 남는 것은 0안의 결과다."""
    record, zero = run(ask(*ALL), http_error(400)), run_arm0(CASE, case_id="01", commit="c", **PARTS)
    assert record["fields"] == zero["fields"]
    assert (record["run_status"], record["stop_reason"]) == ("partial_failure", "error")


def test_fields_without_a_tool_result_say_the_agent_failed(run):
    record = run(ask(("analyze_stack", {})), budget=Budget(limit=1, reason="tokens"))
    assert (record["stop_reason"], record["fields"]["language"]["status"], record["fields"]["port"]["reason"]) == ("tokens", "confirmed", "agent_failed")


def test_the_model_sees_every_tool_and_can_read_files(run):
    run(ask(("read_file", {"path": "app/main.py"}), ("list_files", {})), answer())
    first, second = run.server.sent
    assert [tool["name"] for tool in first["tools"]] == [name for name, _ in ALL] + ["list_files", "search_files", "read_file"]
    assert first["instructions"] == INSTRUCTIONS
    given = [item["output"] for item in second["input"] if item.get("type") == "function_call_output"]
    assert json.loads(given[0])["data"]["path"] == "app/main.py"


def test_a_part_that_is_not_connected_answers_like_the_rule_arm(run):
    record, zero = run(ask(*ALL), http_error(400), **dict.fromkeys(PARTS)), run_arm0(CASE, case_id="01", commit="c")
    names = [name for name in FIELD_NAMES if name not in STACK_FIELDS]
    assert {name: record["fields"][name] for name in names} == {name: zero["fields"][name] for name in names}
    assert record["fields"]["language"]["reason"] == "not_implemented"


def test_an_unreadable_audit_line_is_added_once_to_the_case(run):
    def broken():
        with (run.path / "a.jsonl").open("a", encoding="utf-8") as handle:
            handle.write("{깨짐\n")
        return reply(answer())()
    record = run(ask(*ALL), broken)
    assert (record["usage"]["calls"], record["usage"]["unmeasured_calls"], len(record["llm_calls"])) == (3, 1, 2)
    assert record["usage"]["input_tokens"] is record["usage"]["cost_usd"] is None and "audit_bad_line" in codes(record)


def test_a_lost_request_leaves_the_case_total_unknown(run):
    def swapped():                                                             # 첫 요청의 줄이 모두 없어지고 깨진 줄이 하나 생겼다
        path = run.path / "a.jsonl"
        rows = path.read_text(encoding="utf-8").splitlines(keepends=True)
        first = json.loads(rows[0])["call_id"]
        path.write_text("".join(row for row in rows if first not in row) + "{깨짐\n", encoding="utf-8")
        return reply(answer())()
    record = run(ask(*ALL), swapped)
    assert [record["usage"][key] for key in ("calls", "unmeasured_calls", "input_tokens", "cost_usd")] == [None] * 4
    assert record["stop_reason"] == "error" and {"audit_bad_line", "audit_failed"} <= set(codes(record))


def test_a_service_in_a_subfolder(run):
    record = run(answer(), case=CASE.parent, service_root="01")
    assert record["service_root"] == "01"
    record = run(case=CASE.parent, service_root=str(CASE.parent.parent))
    assert (record["service_root"], codes(record)) == (None, ["invalid_root"])      # 0안·1안도 거절한 폴더는 null이다


def test_nothing_is_sent_without_the_synthetic_declaration(run):
    record = run(synthetic_confirmed=False)
    assert (codes(record), run.server.sent) == (["synthetic_case_unconfirmed"], [])


# ---- 지시문과 도구 ----
def test_the_instructions_cover_every_field_with_the_shared_guidance():
    for name in FIELD_NAMES:
        assert f"- {name}:" in INSTRUCTIONS
    assert "한 역할" not in INSTRUCTIONS and all(f"`{name}`" in INSTRUCTIONS for name, _ in ALL)
    for role in ROLE_FIELDS:                                                 # 오류 안내·상태·필드 설명은 3안과 글자까지 같다
        missing = [line for line in ROLE_INSTRUCTIONS[role].splitlines() if line not in INSTRUCTIONS]
        assert len(missing) == 2, missing                                    # 역할 소개와 분석 도구 이름만 다르다


def test_the_first_arm_is_told_the_same_field_rules():
    """1안의 글(`poc_field_rules`)과 이 글은 따로 두고 함께 고친다. 한쪽만 바뀌면 지시문의 차이가 방식의 차이처럼 보인다."""
    assert (poc_field_rules.STACK_DUTY, poc_field_rules.ENV_DB_DUTY) == (STACK_DUTY, ENV_DB_DUTY)


def test_only_the_agreed_languages_may_be_named():
    line = next(line for line in STACK_DUTY.splitlines() if line.startswith("- language:"))
    assert "python, javascript, typescript, java, kotlin 중 하나" in line and "c++와 rust는 confirmed로 적지 않고" in line and "이 일곱이 아니면 unknown" in line


def test_tools_for_one_role_can_be_picked_by_name(tmp_path):
    tools = analysis_tools(**PARTS)
    assert list(tools) == [name for name, _ in ALL] and all(tool.analysis for tool in tools.values())
    assert not any(tool.analysis for tool in file_tools())
    assert tools["analyze_env_db"].call(tmp_path)["run_status"] == "partial_failure"
    assert set(tools["analyze_env_db"].call(tmp_path)["fields"]) == set(ENV_FIELDS)
    failed = tools["analyze_build_run"].call(tmp_path)
    assert failed["errors"] == [{"code": "build_analysis_failed", "path": None}] and str(tmp_path) not in json.dumps(failed)
