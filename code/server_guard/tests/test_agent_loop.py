"""에이전트의 도구 실행 반복(#417 PoC). 모델은 가짜이고 네트워크로 보내지 않는다."""
from __future__ import annotations

import json
from itertools import count
from pathlib import Path

import pytest

from server_guard.agent_loop import FILE_CALLS_PER_CASE, FILE_CALLS_PER_ROLE, Tool, run_loop
from server_guard.entry_port_tool import TOOL as ENTRY_TOOL, analyze_entry_port_tool
from server_guard.llm_arm import AuditFailed, CallCapReached
from test_llm_budget import lines, server  # noqa: F401
from test_llm_turn import chat as real_chat, reply

CASE = Path(__file__).parent / "data" / "poc" / "cases" / "01"
ROOT = Path("/service")
READ = {"name": "read_file", "description": "d", "parameters": {
    "type": "object", "properties": {"project_root": {"type": "string"}, "path": {"type": "string"}, "line_start": {"type": "integer"}},
    "required": ["project_root", "path"], "additionalProperties": False}}
LIST = {"name": "list_files", "description": "d", "parameters": {
    "type": "object", "properties": {"project_root": {"type": "string"}}, "required": ["project_root"], "additionalProperties": False}}
OK = {"run_status": "success", "data": {}, "errors": []}
ANSWER = {"role": "assistant", "content": '{"fields": {}}'}
_ids = count()


def ask(*calls):
    """도구를 부르는 모델 메시지. 인자가 글자면 그대로, dict면 `project_root`를 채워 넣는다."""
    return {"role": "assistant", "content": None, "tool_calls": [
        {"id": f"c{next(_ids)}", "type": "function", "function": {
            "name": name, "arguments": given if isinstance(given, str) else json.dumps({"project_root": ".", **given})}} for name, given in calls]}


read, listing, stack = ("read_file", {"path": "a.py"}), ("list_files", {}), ("analyze_stack", {})


class Model:
    """정해 둔 답을 차례로 낸다. 예외면 올리고, 다 쓰면 마지막 답을 되풀이한다."""

    def __init__(self, *replies):
        self.replies, self.seen = list(replies), []

    def turn(self, messages, tools):
        self.seen.append((json.loads(json.dumps(messages)), tools))
        assert len(self.seen) < 100, "반복이 끝나지 않는다"
        found = self.replies.pop(0) if len(self.replies) > 1 else self.replies[0]
        if isinstance(found, BaseException):
            raise found
        return found


def loop(*replies, file_limit=FILE_CALLS_PER_ROLE, respond=None, used=None):
    used = [] if used is None else used

    def tool(name):
        def call(root, **arguments):
            used.append((name, root, arguments))
            return respond(name, arguments) if respond else OK
        return call

    tools = [Tool({**LIST, "name": "analyze_stack"}, tool("analyze_stack"), analysis=True), Tool(READ, tool("read_file")), Tool(LIST, tool("list_files"))]
    model = Model(*replies)
    return run_loop(model, "지시문", tools, ROOT, file_limit=file_limit), model, used


def codes(result):
    return [run.code for run in result.runs]


# ---- 대화 ----
def test_tool_results_go_back_to_the_model_until_it_answers():
    first = ask(stack, ("read_file", {"path": "a.py", "line_start": 2}))
    result, model, used = loop(first, ANSWER)
    assert (result.answer, result.stop_reason, result.errors) == (ANSWER["content"], None, [])
    assert used == [("analyze_stack", ROOT, {}), ("read_file", ROOT, {"path": "a.py", "line_start": 2})]      # 적힌 순서, project_root는 빼고
    messages, tools = model.seen[1]
    assert [m["role"] for m in messages] == ["system", "user", "assistant", "tool", "tool"]
    assert messages[0]["content"] == "지시문" and "JSON" in messages[1]["content"]
    assert [m["tool_call_id"] for m in messages[3:]] == [c["id"] for c in first["tool_calls"]]
    assert json.loads(messages[3]["content"]) == OK
    assert [t["function"]["name"] for t in tools] == ["analyze_stack", "read_file", "list_files"]
    assert (result.tool_calls, result.tool_calls_rejected) == (1, 0)                       # 분석 도구는 세지 않는다


def test_an_answer_without_tools():
    result, model, used = loop(ANSWER)
    assert (result.answer, used, len(model.seen)) == (ANSWER["content"], [], 1)


# ---- 인자 ----
@pytest.mark.parametrize("raw, code", [
    ("{깨짐", "invalid_arguments"), ("[]", "invalid_arguments"), ('{"project_root": "."}', "invalid_arguments"),
    ('{"project_root": ".", "path": 3}', "invalid_arguments"), ('{"project_root": ".", "path": "a", "x": 1}', "invalid_arguments"),
    ('{"project_root": ".", "path": "a", "line_start": true}', "invalid_arguments"), ('{"path": "a"}', "invalid_arguments"),
    ('{"project_root": "/etc", "path": "a"}', "invalid_root"), ('{"project_root": "..", "path": "a"}', "invalid_root"),
    ("[" * 100_000, "invalid_arguments"),
])
def test_bad_arguments_never_reach_the_tool_but_count(raw, code):
    result, _, used = loop(ask(("read_file", raw)), ANSWER)
    assert (codes(result), used, result.tool_calls) == ([code], [], 1)
    assert result.errors == [{"code": code}] and result.stop_reason is None


def test_a_tool_that_was_not_offered_counts_as_a_file_call_and_its_name_is_not_kept():
    result, _, used = loop(ask(("rm_rf /Users/x", {})), ANSWER)
    assert (codes(result), used, result.tool_calls, result.runs[0].tool) == (["invalid_arguments"], [], 1, None)


# ---- 분석 도구의 횟수 ----
def test_an_accepted_analysis_is_not_repeated():
    result, _, used = loop(ask(stack), ask(stack), ANSWER)
    assert (codes(result), len(used)) == ([None, "call_limit_reached"], 1)
    assert (result.tool_calls, result.tool_calls_rejected, result.stop_reason) == (0, 0, None)


def test_a_refused_analysis_may_be_corrected_once():
    bad = ("analyze_stack", '{"project_root": "/x"}')
    result, _, used = loop(ask(bad), ask(stack), ask(stack), ANSWER)
    assert (codes(result), len(used)) == (["invalid_root", None, "call_limit_reached"], 1)
    result, _, used = loop(ask(bad), ask(bad), ask(stack), ANSWER)
    assert (codes(result), used) == (["invalid_root", "invalid_root", "call_limit_reached"], [])


def test_an_analysis_that_fails_for_another_reason_is_not_retried():
    failed = {"run_status": "partial_failure", "fields": {}, "errors": [{"code": "parse_error", "path": "package.json"}]}
    result, _, used = loop(ask(stack), ask(stack), ANSWER, respond=lambda *_: failed)
    assert (codes(result), len(used)) == (["parse_error", "call_limit_reached"], 1)
    assert result.errors == [{"code": "parse_error", "path": "package.json"}, {"code": "call_limit_reached"}]


# ---- 파일 도구의 횟수 ----
@pytest.mark.parametrize("limit", [FILE_CALLS_PER_ROLE, FILE_CALLS_PER_CASE])
@pytest.mark.parametrize("respond", [None, lambda *_: {"run_status": "failure", "errors": [{"code": "not_found", "path": "a.py"}]}], ids=["ok", "all-errors"])
def test_the_limit_is_shared_by_the_file_tools(limit, respond):
    asks = [ask(read if n % 2 else listing) for n in range(limit + 1)]
    result, _, used = loop(*asks, ANSWER, file_limit=limit, respond=respond)
    assert (len(used), result.tool_calls, result.tool_calls_rejected) == (limit, limit, 1)
    assert codes(result)[-1] == "call_limit_reached" and result.answer and result.stop_reason is None


def test_after_the_limit_even_bad_arguments_are_a_limit_rejection():
    result, _, _ = loop(*[ask(read)] * 5, ask(("read_file", "{")), ANSWER)
    assert codes(result)[-1] == "call_limit_reached" and result.tool_calls == 5


def test_a_model_that_keeps_calling_after_the_limit_answer_is_stopped():
    result, model, used = loop(ask(read))
    assert (len(used), result.tool_calls, result.tool_calls_rejected, len(model.seen)) == (5, 5, 3, 8)
    assert (result.answer, result.stop_reason) == (None, "error")
    assert result.errors == [{"code": "call_limit_reached"}, {"code": "tool_loop_stopped"}]


def test_changing_the_file_tool_does_not_start_a_new_count():
    result, _, _ = loop(*[ask(read)] * 5, ask(read), ask(listing), ask(("unknown", {})), ANSWER)
    assert (result.tool_calls_rejected, result.stop_reason) == (3, "error")


def test_rejections_are_counted_per_limit():
    result, _, _ = loop(*[ask(read)] * 5, ask(read, read, stack, stack, stack), ANSWER)
    assert (result.tool_calls_rejected, result.stop_reason, result.answer) == (2, None, ANSWER["content"])


def test_many_calls_in_one_reply_still_get_their_answers():
    """모델이 거절을 받아 보기 전에 부른 것은 되풀이가 아니다."""
    result, model, used = loop(ask(*[read] * 8), ANSWER)
    assert (len(used), result.tool_calls_rejected, result.answer, result.stop_reason) == (5, 3, ANSWER["content"], None)
    assert [json.loads(m["content"])["run_status"] for m in model.seen[1][0][3:]] == ["success"] * 5 + ["failure"] * 3
    result, _, used = loop(ask(*[stack] * 4), ANSWER)
    assert (len(used), result.answer, result.stop_reason) == (1, ANSWER["content"], None)


def test_after_the_limit_answer_the_second_repeat_stops_even_in_one_reply():
    result, model, _ = loop(ask(*[read] * 8), ask(read), ANSWER)
    assert (result.tool_calls_rejected, result.stop_reason) == (4, None)
    result, model, _ = loop(ask(*[read] * 8), ask(*[read] * 50))
    assert (len(result.runs), len(model.seen), result.stop_reason) == (10, 2, "error")


def test_repeats_are_counted_per_limit():
    asks = [ask(*[read] * 6, stack, stack), ask(read, stack)]
    assert loop(*asks, ANSWER)[0].stop_reason is None
    assert loop(*asks, ask(stack), ANSWER)[0].stop_reason == "error"


def test_a_repeated_analysis_also_ends():
    result, model, used = loop(ask(stack))
    assert (len(used), len(model.seen), result.stop_reason, result.tool_calls_rejected) == (1, 4, "error", 0)


# ---- 도구가 깨졌을 때 ----
@pytest.mark.parametrize("broken", [lambda *_: 1 / 0, lambda *_: {"x": Path("/Users/someone")}, lambda *_: ["글"], lambda *_: {"x": float("nan")}])
def test_a_broken_tool_does_not_end_the_run_or_leak_its_message(broken):
    result, model, _ = loop(ask(read), ANSWER, respond=broken)
    assert (codes(result), result.answer) == (["tool_failed"], ANSWER["content"])
    assert "/Users/" not in json.dumps(model.seen[1][0]) and result.errors == [{"code": "tool_failed"}]


# ---- 멈추는 이유 ----
class BudgetExceeded(Exception):
    """#509의 예외와 같은 모양."""

    def __init__(self, reason):
        super().__init__(reason)
        self.reason = reason


@pytest.mark.parametrize("raised, stop, errors", [
    (CallCapReached("상한"), "calls", ["llm_call_cap"]), (AuditFailed("/Users/x/a.jsonl"), "error", ["audit_failed"]),
    (SystemExit("API 오류 500"), "error", ["llm_call_failed"]), (OSError("연결"), "error", ["llm_call_failed"]),
    (ValueError("모양"), "error", ["invalid_answer"]), (json.JSONDecodeError("x", "", 0), "error", ["llm_call_failed"]),
    (BudgetExceeded("calls"), "calls", []), (BudgetExceeded("tokens"), "tokens", []), (BudgetExceeded("cost"), "cost", []),
    (BudgetExceeded("이상한 값"), "error", ["llm_call_failed"]),
], ids=lambda value: type(value).__name__ if isinstance(value, BaseException) else None)
def test_the_reason_is_kept_with_the_results_so_far(raised, stop, errors):
    result, _, _ = loop(ask(stack), raised)
    assert (result.answer, result.stop_reason, [e["code"] for e in result.errors]) == (None, stop, errors)
    assert [run.response for run in result.runs] == [OK]                      # 멈추기 전의 도구 결과는 남는다
    assert "/Users/" not in json.dumps(result.errors)


def test_the_users_interrupt_is_not_swallowed():
    with pytest.raises(KeyboardInterrupt):
        loop(KeyboardInterrupt())


def test_two_tools_with_one_name_are_a_mistake():
    with pytest.raises(ValueError):
        run_loop(Model(ANSWER), "지시문", [Tool(READ, print), Tool(READ, print)], ROOT, file_limit=1)


@pytest.mark.parametrize("parameters", [{"type": "object"}, {"properties": {"path": {}}}, {"properties": {"deep": {"type": "boolean"}}}, {"properties": []}])
def test_a_tool_whose_arguments_cannot_be_checked_is_a_mistake(parameters):
    model = Model(ANSWER)
    with pytest.raises(ValueError):
        run_loop(model, "지시문", [Tool({"name": "x", "description": "d", "parameters": parameters}, print)], ROOT, file_limit=1)
    assert model.seen == []


# ---- 실제 `Chat`과 실제 분석 도구 ----
def test_with_the_real_chat_and_the_entry_tool(server, tmp_path):
    server.replies = [reply(ask(("analyze_entry_port", {}))), reply(ANSWER)]
    chat = real_chat(tmp_path, max_calls=2, role="entrypoint")
    result = run_loop(chat, "지시문", [Tool(ENTRY_TOOL, analyze_entry_port_tool, analysis=True)], CASE, file_limit=FILE_CALLS_PER_ROLE)
    assert result.answer == ANSWER["content"]
    assert result.runs[0].response == analyze_entry_port_tool(CASE)
    assert json.loads(server.sent[1]["messages"][-1]["content"]) == result.runs[0].response
    assert [row["status"] for row in lines(tmp_path / "a.jsonl")] == ["reserved", "ok"] * 2


def test_the_approved_cap_stops_the_real_chat_and_keeps_the_tool_result(server, tmp_path):
    server.replies = [reply(ask(("analyze_entry_port", {})))] * 2
    result = run_loop(real_chat(tmp_path, max_calls=1), "지시문", [Tool(ENTRY_TOOL, analyze_entry_port_tool, analysis=True)], CASE, file_limit=5)
    assert (result.stop_reason, result.errors[-1], len(server.sent), len(result.runs)) == ("calls", {"code": "llm_call_cap"}, 1, 1)
