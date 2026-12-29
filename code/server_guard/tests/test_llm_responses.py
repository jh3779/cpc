"""PoC가 쓰는 Responses API 창구(`llm_responses.ResponsesChat`)의 시험(#417). 네트워크로 보내지 않는다. 상한·감사 기록·재시도의 세부는 `Chat`의 시험이 본다."""
from __future__ import annotations

import json
import re
from itertools import count
from pathlib import Path

import pytest

from server_guard import llm_arm, llm_responses
from server_guard.agent_loop import Tool, run_loop
from server_guard.llm_responses import ResponsesChat
from server_guard.poc_runner import run_arm0, run_arm1
from test_llm_budget import USAGE, FakeBudget, _Resp, answer as chat_answer, http_error, lines, server  # noqa: F401
from test_llm_turn import CALL, MESSAGES, TOOLS

_NAMES = {"prompt_tokens": "input_tokens", "completion_tokens": "output_tokens"}
_ids = count()


def said(text, **more):
    return {"type": "message", "id": "msg_1", "role": "assistant", "status": "completed", "content": [{"type": "output_text", "text": text, "annotations": []}], **more}


def body(*output, usage=USAGE, **more):
    named = usage and {_NAMES.get(name, name): value for name, value in usage.items()}
    return {"id": "resp_1", "object": "response", "model": "m-1", "status": "completed", "error": None, "incomplete_details": None, "output": list(output),
            "usage": named, **more}


def sends(data):
    return lambda: _Resp(json.dumps(data).encode())


def items(message):
    """`Chat` 모양으로 적은 모델 메시지를 Responses의 출력 항목으로 바꾼다. 앞에는 추론 항목이 온다."""
    calls = [{"type": "function_call", "id": f"fc_{call['id']}", "call_id": call["id"], "status": "completed", **call["function"]}
             for call in message.get("tool_calls") or []]
    return [{"type": "reasoning", "id": f"rs_{next(_ids)}", "summary": [], "encrypted_content": "암호"},
            *([said(message["content"])] if message.get("content") is not None else []), *calls]


def reply(message, usage=USAGE):
    return sends(body(*items(message), usage=usage))


def chat(tmp_path=None, **kwargs):
    if tmp_path is not None:
        kwargs["audit_path"] = str(tmp_path / "a.jsonl")
    return ResponsesChat("k", "m", **kwargs)


# ---- 보내는 모양 ----
def test_the_request_has_the_agreed_settings(server):
    server.replies = [reply({"content": "{}"})]
    chat(max_output_tokens=8000).turn(MESSAGES, TOOLS)
    assert server.sent == [{"model": "m", "instructions": "지시", "input": [{"role": "user", "content": "JSON으로 답하세요"}], "reasoning": {"effort": "medium"},
                            "text": {"format": {"type": "json_object"}}, "store": False, "max_output_tokens": 8000,
                            "tools": [{"type": "function", **TOOLS[0]["function"], "strict": False}]}]


def test_only_this_client_uses_the_new_address_and_the_longer_wait(server, monkeypatch):
    seen = []

    def open_(req, timeout=0):
        seen.append((req.full_url, timeout))
        return (reply({"content": "{}"}) if req.full_url.endswith("/responses") else chat_answer("{}"))()
    monkeypatch.setattr(llm_arm, "_open", open_)
    assert chat().json_call("p") == llm_arm.Chat("k", "m").json_call("p") == {}
    assert seen == [("https://api.openai.com/v1/responses", 300), ("https://api.openai.com/v1/chat/completions", 60)]


def test_a_replaced_address_is_used_by_both_clients(monkeypatch):
    """주소를 미리 복사해 두면 시험이 주소를 바꿔도 실제 서버로 요청이 나간다."""
    seen = []

    def open_(req, timeout=0):
        seen.append(req.full_url)
        return (reply({"content": "{}"}) if "new" in req.full_url else chat_answer("{}"))()
    monkeypatch.setattr(llm_arm, "_open", open_)
    monkeypatch.setattr(llm_arm, "URL", "http://127.0.0.1/old")
    monkeypatch.setattr(llm_responses, "URL", "http://127.0.0.1/new")
    llm_arm.Chat("k", "m").json_call("p")
    chat().json_call("p")
    assert seen == ["http://127.0.0.1/old", "http://127.0.0.1/new"]


def test_one_question_without_tools(server):
    server.replies = [reply({"content": '{"ok": true}'})]
    assert chat().json_call("질문") == {"ok": True}
    assert server.sent[0]["input"] == [{"role": "user", "content": "질문"}] and not {"tools", "instructions", "max_output_tokens"} & set(server.sent[0])


# ---- 도구를 부르는 대화 ----
def test_reasoning_goes_back_in_the_order_it_came(server):
    first = items({"content": "먼저 봅니다", "tool_calls": [CALL, {**CALL, "id": "c2"}]})
    first[1]["phase"] = "commentary"
    server.replies = [sends(body(*first)), reply({"content": '{"fields": {}}'})]
    given = {"name": "analyze_build_run", "description": "d", "parameters": TOOLS[0]["function"]["parameters"]}
    done = {"run_status": "success", "errors": []}
    result = run_loop(chat(), "지시문", [Tool(given, lambda root: done, analysis=True)], Path("."), file_limit=5)
    assert (result.answer, result.stop_reason) == ('{"fields": {}}', None)
    asked, returned = server.sent[1]["input"][1:5], server.sent[1]["input"][5:]
    assert asked == first and server.sent[1]["instructions"] == "지시문"          # 추론·단계 표시·식별자까지 받은 그대로다
    assert [(item["type"], item["call_id"]) for item in returned] == [("function_call_output", "c1"), ("function_call_output", "c2")]
    assert json.loads(returned[0]["output"]) == done


def test_the_record_does_not_follow_later_changes(server):
    server.replies = [reply({"content": None, "tool_calls": [CALL]})]
    c = chat()
    got = c.turn(MESSAGES, TOOLS)
    assert got["tool_calls"] == [CALL] and got["content"] is None
    got["output_items"].clear()
    assert len(c.record[0]["output"]["output_items"]) == 2


def test_an_interim_note_is_not_part_of_the_answer(server):
    server.replies = [sends(body(said("살펴보겠습니다", phase="commentary"), said('{"a": 1}', phase="final_answer")))]
    assert chat().json_call("p") == {"a": 1}


# ---- 사용량과 기록 ----
def test_usage_is_counted_under_the_names_the_budget_reads(server, tmp_path):
    from server_guard.poc_budget import Budget
    details = {"input_tokens": 1000, "output_tokens": 500, "total_tokens": 1500, "input_tokens_details": {"cached_tokens": 3},
               "output_tokens_details": {"reasoning_tokens": 400}}
    server.replies = [sends(body(said("{}"), usage=details))]
    budget = Budget(5, 10_000, 1.0, 2.0, 10.0)
    chat(tmp_path, budget=budget).json_call("p")
    spent = budget.summary()
    assert (spent["input_tokens"], spent["output_tokens"], spent["unmeasured_calls"]) == (1000, 500, 0)
    assert spent["cost_usd"] == pytest.approx(0.007)
    row = lines(tmp_path / "a.jsonl")[-1]
    assert row["usage"] == {"prompt_tokens": 1000, "completion_tokens": 500, "total_tokens": 1500, "prompt_tokens_details": {"cached_tokens": 3},
                            "completion_tokens_details": {"reasoning_tokens": 400}}
    assert (row["status"], row["model_actual"], row["finish_reason"]) == ("ok", "m-1", "stop")


@pytest.mark.parametrize("usage", [None, "x", {}, {"input_tokens": 3}])
def test_a_missing_usage_is_unmeasured(server, usage):
    from server_guard.poc_budget import Budget
    server.replies = [sends({**body(said("{}")), "usage": usage})]
    budget = Budget(5, 10_000, 1.0, 2.0, 10.0)
    chat(budget=budget).json_call("p")
    assert budget.summary()["unmeasured_calls"] == 1


def test_a_retry_is_reserved_again(server, tmp_path):
    server.replies = [http_error(503), reply({"content": "{}"})]
    budget = FakeBudget()
    chat(tmp_path, budget=budget).turn(MESSAGES, TOOLS)
    assert (budget.reserved, budget.recorded) == (2, [None, USAGE])
    assert [row["status"] for row in lines(tmp_path / "a.jsonl")] == ["reserved", "error", "reserved", "ok"]


# ---- 쓸 수 없는 응답: 이미 과금됐으므로 사용량은 남긴다 ----
CUT = {"status": "incomplete", "incomplete_details": {"reason": "max_output_tokens"}}


@pytest.mark.parametrize("data, error, finish", [
    (body(said('{"fields": {}}'), **CUT), ValueError, "length"),                                       # 읽을 수 있어 보여도 끝나지 않은 답이다
    (body(*items({"tool_calls": [CALL]}), **CUT), ValueError, "length"),
    (body(status="incomplete", incomplete_details={"reason": "content_filter"}), ValueError, "content_filter"),
    (body(status="failed", error={"code": "server_error", "message": "x"}), SystemExit, "failed"),
    (body(items({})[0]), ValueError, "stop"),                                                          # 추론만 있고 답이 없다
    (body({"type": "message", "content": [{"type": "refusal", "refusal": "거절"}]}), ValueError, "stop"),
    (body({"type": "function_call", "name": "x"}), ValueError, "tool_calls"),
    (body("글"), ValueError, "stop"), ({**body(), "output": None}, ValueError, "stop"),
])
def test_an_unusable_reply_keeps_its_usage(server, tmp_path, data, error, finish):
    server.replies = [sends(data)]
    budget = FakeBudget()
    with pytest.raises(error):
        chat(tmp_path, budget=budget).turn(MESSAGES, TOOLS)
    row = lines(tmp_path / "a.jsonl")[-1]
    assert (row["status"], row["billed"], row["usage"], row["finish_reason"]) == ("error", True, USAGE, finish)
    assert budget.recorded == [USAGE] and len(server.sent) == 1


@pytest.mark.parametrize("data", [[], "x", None, {}])
def test_a_reply_of_another_shape_is_an_error_not_a_crash(server, tmp_path, data):
    server.replies = [sends(data)]
    with pytest.raises((LookupError, TypeError, AttributeError, ValueError, SystemExit)):
        chat(tmp_path).turn(MESSAGES, TOOLS)
    assert [row["status"] for row in lines(tmp_path / "a.jsonl")] == ["reserved", "error"]


# ---- 1안 ----
@pytest.mark.parametrize("message, more, errors", [
    ({"content": '{"fields": {}}'}, {}, []), ({"content": '{"fields": {}}'}, CUT, ["invalid_answer"]),
    ({"content": None}, {}, ["invalid_answer"]), ({"content": "{}"}, {"status": "failed"}, ["llm_call_failed"])])
def test_the_one_question_arm_reads_the_new_shape(server, tmp_path, message, more, errors):
    root = tmp_path / "case"
    root.mkdir()
    (root / "main.py").write_text("print(1)\n", encoding="utf-8")
    (root / "requirements.txt").write_text("fastapi==1.0\n", encoding="utf-8")
    server.replies = [sends(body(*items(message), **more))]
    record = run_arm1(run_arm0(root, case_id="01", commit="c"), root, chat(tmp_path, max_calls=3), synthetic_case=True)
    assert [error["code"] for error in record["errors"] if re.match("llm|invalid|audit", error["code"])] == errors
    assert (record["usage"]["calls"], record["usage"]["input_tokens"], record["usage"]["output_tokens"]) == (1, 10, 5)
