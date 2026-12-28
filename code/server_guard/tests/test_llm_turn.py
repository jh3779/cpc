"""`Chat.turn`(도구를 쓰는 대화의 요청 한 번)과 감사 기록 실패 신호의 시험(#417). 네트워크로 보내지 않는다."""
import hashlib
import json

import pytest

from server_guard import llm_arm
from test_llm_budget import USAGE, FakeBudget, _Resp, http_error, lines, server  # noqa: F401

TOOLS = [{"type": "function", "function": {"name": "analyze_build_run", "description": "d", "parameters": {
    "type": "object", "properties": {"project_root": {"type": "string"}}, "required": ["project_root"], "additionalProperties": False}}}]
MESSAGES = [{"role": "system", "content": "지시"}, {"role": "user", "content": "JSON으로 답하세요"}]
CALL = {"id": "c1", "type": "function", "function": {"name": "analyze_build_run", "arguments": '{"project_root": "."}'}}


def reply(message, usage=USAGE):
    body = {"model": "m-1", "choices": [{"message": message}], "usage": usage}
    return lambda: _Resp(json.dumps(body).encode())


def chat(tmp_path=None, **kwargs):
    if tmp_path is not None:
        kwargs["audit_path"] = str(tmp_path / "a.jsonl")
    return llm_arm.Chat("k", "m", **kwargs)


def test_tool_request_comes_back_ready_to_append(server):
    server.replies = [reply({"role": "assistant", "content": None, "tool_calls": [CALL], "refusal": None})]
    got = chat().turn(MESSAGES, TOOLS)
    assert got == {"role": "assistant", "content": None, "tool_calls": [CALL]}
    assert server.sent[0]["messages"] == MESSAGES and server.sent[0]["tools"] == TOOLS


def test_final_answer_is_returned_as_text_even_if_it_is_not_json(server):
    server.replies = [reply({"content": "JSON 아님"})]
    assert chat().turn(MESSAGES, TOOLS) == {"role": "assistant", "content": "JSON 아님"}      # 답 검사는 실행 함수가 한다


def test_several_tool_requests_keep_their_order_and_broken_arguments_stay_text(server):
    second = {"id": "c2", "type": "function", "function": {"name": "모르는_도구", "arguments": "{깨짐"}}
    server.replies = [reply({"content": None, "tool_calls": [CALL, second]})]
    assert chat().turn(MESSAGES, TOOLS)["tool_calls"] == [CALL, second]


def test_no_tools_means_no_tools_key(server):
    server.replies = [reply({"content": "{}"})]
    chat().turn(MESSAGES, [])
    assert "tools" not in server.sent[0]


def test_hash_covers_every_message_and_the_record_does_not_follow_later_changes(server, tmp_path):
    server.replies = [reply({"content": None, "tool_calls": [CALL]}), reply({"content": "{}"})]
    c, messages = chat(tmp_path, role="build_run"), [dict(m) for m in MESSAGES]
    first = c.turn(messages, TOOLS)
    messages += [first, {"role": "tool", "tool_call_id": "c1", "content": "결과"}]
    c.turn(messages, TOOLS)
    first["tool_calls"].clear()
    shas = [hashlib.sha256(json.dumps(m, ensure_ascii=False, sort_keys=True).encode()).hexdigest()
            for m in (MESSAGES, [*MESSAGES, {"role": "assistant", "content": None, "tool_calls": [CALL]}, messages[-1]])]
    rows = lines(tmp_path / "a.jsonl")
    assert [r["prompt_sha256"] for r in rows] == [shas[0], shas[0], shas[1], shas[1]]
    assert [r["status"] for r in rows] == ["reserved", "ok"] * 2 and rows[0]["role"] == "build_run"
    assert c.record[0]["prompt"] == MESSAGES and c.record[0]["output"]["tool_calls"] == [CALL]


def test_budget_and_retries_work_as_in_json_call(server, tmp_path):
    server.replies = [http_error(503), reply({"content": "{}"})]
    budget = FakeBudget()
    chat(tmp_path, budget=budget).turn(MESSAGES, TOOLS)
    assert (budget.reserved, budget.recorded) == (2, [None, USAGE])
    assert [r["status"] for r in lines(tmp_path / "a.jsonl")] == ["reserved", "error", "reserved", "ok"]


@pytest.mark.parametrize("message", [
    "글", {"content": 3}, {"content": None, "tool_calls": "x"}, {"content": None, "tool_calls": [{"id": "c"}]},
    {"content": None, "tool_calls": [{**CALL, "id": None}]}, {"content": None, "tool_calls": [{**CALL, "type": "custom"}]},
    {"content": None, "tool_calls": [{**CALL, "function": {"name": "a", "arguments": {}}}]},
])
def test_unusable_response_is_an_error_but_its_usage_is_kept(server, tmp_path, message):
    server.replies = [reply(message)]
    budget = FakeBudget()
    with pytest.raises(ValueError):
        chat(tmp_path, budget=budget).turn(MESSAGES, TOOLS)
    last = lines(tmp_path / "a.jsonl")[-1]
    assert (last["status"], last["billed"], last["usage"]) == ("error", True, USAGE) and budget.recorded == [USAGE]


# ── 감사 기록 실패는 다른 중단과 구분되는 신호로 올린다 ──
def fail_on(monkeypatch, *statuses):
    real = llm_arm._append_audit

    def append(path, entry, reserved_in):
        if entry["status"] in statuses:
            raise OSError("disk")
        real(path, entry, reserved_in)
    monkeypatch.setattr(llm_arm, "_append_audit", append)


def test_reservation_that_cannot_be_written_stops_before_the_request(server, monkeypatch, tmp_path):
    def fail(f, entry):
        raise OSError("disk")
    monkeypatch.setattr(llm_arm, "_append_line", fail)
    with pytest.raises(llm_arm.AuditFailed):
        chat(tmp_path).turn(MESSAGES, TOOLS)
    assert server.sent == []


@pytest.mark.parametrize("prepare", [
    lambda p: p.mkdir(),                                        # 열 수 없음
    lambda p: p.write_bytes(b"\xff\xfe\n"),                     # 글자로 읽을 수 없음
])
def test_audit_file_that_cannot_be_read_stops_before_the_request(server, tmp_path, prepare):
    prepare(tmp_path / "a.jsonl")
    with pytest.raises(llm_arm.AuditFailed):
        chat(tmp_path, max_calls=5).turn(MESSAGES, TOOLS)
    assert server.sent == []


def test_completion_line_failure_is_an_audit_failure(server, monkeypatch, tmp_path):
    fail_on(monkeypatch, "ok")
    server.replies = [reply({"content": "{}"})]
    budget = FakeBudget()
    with pytest.raises(llm_arm.AuditFailed):
        chat(tmp_path, budget=budget).turn(MESSAGES, TOOLS)
    assert budget.recorded == [USAGE] and lines(tmp_path / "a.jsonl")[-1]["billed"] is True


@pytest.mark.parametrize("code", [503, 400])
def test_error_line_failure_stops_without_a_retry(server, monkeypatch, tmp_path, code):
    fail_on(monkeypatch, "error")
    server.replies = [http_error(code), reply({"content": "{}"})]
    with pytest.raises(llm_arm.AuditFailed):
        chat(tmp_path).turn(MESSAGES, TOOLS)
    assert len(server.sent) == 1
    assert [r["status"] for r in lines(tmp_path / "a.jsonl")] == ["reserved"]          # 예약 줄은 남아 계속 센다


def test_user_interrupt_is_not_hidden_by_an_audit_failure(server, monkeypatch, tmp_path):
    def killed():
        raise KeyboardInterrupt
    fail_on(monkeypatch, "error")
    server.replies = [killed]
    with pytest.raises(KeyboardInterrupt):
        chat(tmp_path).turn(MESSAGES, TOOLS)


def test_other_stops_are_not_audit_failures(server, tmp_path):
    with pytest.raises(llm_arm.CallCapReached):
        chat(tmp_path, max_calls=0).turn(MESSAGES, TOOLS)
    server.replies = [http_error(400)]
    with pytest.raises(SystemExit) as error:
        chat(tmp_path).turn(MESSAGES, TOOLS)
    assert not isinstance(error.value, (llm_arm.AuditFailed, llm_arm.CallCapReached))


def test_json_call_keeps_its_old_behaviour_when_an_error_line_cannot_be_written(server, monkeypatch, tmp_path):
    fail_on(monkeypatch, "error")
    server.replies = [http_error(503), reply({"content": '{"ok": true}'})]
    assert chat(tmp_path).json_call("p") == {"ok": True}


class BrokenBudget(FakeBudget):
    def record(self, usage):
        super().record(usage)
        raise OSError("budget")


@pytest.mark.parametrize("first", [reply({"content": "{}"}), reply("글"), http_error(503), http_error(400)])
def test_audit_failure_is_reported_even_if_the_budget_also_fails(server, monkeypatch, tmp_path, first):
    fail_on(monkeypatch, "ok", "error")
    server.replies = [first, reply({"content": "{}"})]
    budget = BrokenBudget()
    with pytest.raises(llm_arm.AuditFailed) as error:
        chat(tmp_path, budget=budget).turn(MESSAGES, TOOLS)
    assert "budget" in str(error.value.__cause__)                # 함께 난 예산 오류도 보인다
    assert len(budget.recorded) == len(server.sent) == 1


def test_budget_failure_alone_is_not_an_audit_failure(server, tmp_path):
    server.replies = [http_error(400)]
    with pytest.raises(OSError, match="budget"):
        chat(tmp_path, budget=BrokenBudget()).turn(MESSAGES, TOOLS)


@pytest.mark.parametrize("message", [{"content": None, "refusal": "거절"}, {}, {"content": None, "tool_calls": []}])
def test_response_without_an_answer_or_a_tool_request_is_an_error(server, tmp_path, message):
    server.replies = [reply(message)]
    with pytest.raises(ValueError):
        chat(tmp_path).turn(MESSAGES, TOOLS)
    last = lines(tmp_path / "a.jsonl")[-1]
    assert (last["status"], last["billed"], last["usage"]) == ("error", True, USAGE)


def test_user_stop_while_reserving_is_passed_on_and_nothing_is_sent(server, monkeypatch, tmp_path):
    def stop(f, entry):
        raise KeyboardInterrupt
    monkeypatch.setattr(llm_arm, "_append_line", stop)
    with pytest.raises(KeyboardInterrupt):
        chat(tmp_path).turn(MESSAGES, TOOLS)
    assert server.sent == []


@pytest.mark.parametrize("status, first", [("ok", reply({"content": '{"ok": true}'})), ("error", http_error(503))])
def test_strict_json_call_reports_audit_failure_like_turn(server, monkeypatch, tmp_path, status, first):
    fail_on(monkeypatch, status)
    server.replies = [first, reply({"content": '{"ok": true}'})]
    with pytest.raises(llm_arm.AuditFailed):
        chat(tmp_path).json_call("p", strict=True)
    assert len(server.sent) == 1


def test_strict_json_call_answers_as_usual(server, tmp_path):
    server.replies = [reply({"content": '{"ok": true}'})]
    assert chat(tmp_path).json_call("p", strict=True) == {"ok": True}
    assert [r["status"] for r in lines(tmp_path / "a.jsonl")] == ["reserved", "ok"]
