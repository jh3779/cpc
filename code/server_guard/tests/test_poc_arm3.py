"""3안 순차 실행(`poc_arm3`). 모델은 부르지 않는다. 모의 응답(#517)과, 가짜 서버를 붙인 실제 실행 함수로 본다."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from server_guard.agent_run_mock import mock_run_agent
from server_guard.db_env import analyze_env_db
from server_guard.poc_arm2 import ENV_DB_DUTY, STACK_DUTY
from server_guard.poc_arm3 import INSTRUCTIONS, ROLE_FIELDS, ROLE_TOOLS, run_arm3
from server_guard.poc_budget import ROLES, Budget
from server_guard.poc_runner import run_arm0
from test_agent_loop import ask
from test_agent_run import answer
from test_llm_budget import server  # noqa: F401
from test_llm_responses import reply

CASE = Path(__file__).parent / "data" / "poc" / "cases" / "01"
SETTLED = ("confirmed", "not_applicable")


def _budget():
    return Budget(40, 1_000_000, 10.0, 1.0, 2.0)


def _agent(scenes=None, seen=None, change=None):
    """역할마다 정한 모의 응답을 돌려주는 실행 함수."""
    def agent(role, **kwargs):
        if seen is not None:
            seen.append((role, kwargs))
        result = mock_run_agent(role, (scenes or {}).get(role, "success"))
        if change:
            change(role, result)
        return result
    return agent


def _run(tmp_path, agent, **kwargs):
    given = {"case_id": "01", "commit": "c", "budget": _budget(), "model": "m", "synthetic_confirmed": True}
    return run_arm3(tmp_path, agent=agent, **{**given, **kwargs})


def test_four_roles_run_in_order_with_their_own_instructions_and_tools(tmp_path):
    seen, budget = [], _budget()
    record = _run(tmp_path, _agent(seen=seen), budget=budget, max_calls=50, audit_path="a.jsonl")
    assert [role for role, _ in seen] == list(ROLES)
    for role, kwargs in seen:
        assert kwargs["instructions"] == INSTRUCTIONS[role] and kwargs["fields"] == ROLE_FIELDS[role]
        assert [tool.name for tool in kwargs["tools"]] == [ROLE_TOOLS[role], "list_files", "search_files", "read_file"]
        assert kwargs["budget"] is budget and kwargs["case_dir"] == tmp_path        # 역할 몫은 실행 함수가 만든다
        assert (kwargs["max_calls"], kwargs["audit_path"], kwargs["synthetic_confirmed"]) == (50, "a.jsonl", True)
    assert list(record["fields"]) == [name for role in ROLES for name in ROLE_FIELDS[role]]
    assert record["run_status"] == "success" and record["stop_reason"] is None and record["errors"] == []


def test_language_and_env_db_use_the_same_duty_text_as_arm2():
    assert STACK_DUTY in INSTRUCTIONS["language"] and ENV_DB_DUTY in INSTRUCTIONS["db_env"]
    assert set(INSTRUCTIONS) == set(ROLES)


def test_usage_is_the_sum_of_the_roles(tmp_path):
    record = _run(tmp_path, _agent())
    assert record["usage"] == {"calls": 8, "input_tokens": 8000, "output_tokens": 800, "cost_usd": 0.008,
                               "unmeasured_calls": 0, "tool_calls": 0, "tool_calls_rejected": 0}
    assert [record["roles"][role]["calls"] for role in ROLES] == [2, 2, 2, 2]
    assert len(record["llm_calls"]) == 8 and {call["role"] for call in record["llm_calls"]} == set(ROLES)
    assert record["measurements"]["parallel_estimate_ms"] == 200


@pytest.mark.parametrize("scene, code, reason", [("call_cap", "llm_call_cap", "calls"), ("audit_failed", "audit_failed", "error")])
def test_a_halting_code_stops_the_remaining_roles(tmp_path, scene, code, reason):
    seen = []
    record = _run(tmp_path, _agent({"entrypoint": scene}, seen=seen))
    assert [role for role, _ in seen] == ["language", "entrypoint"]
    assert record["stop_reason"] == reason and record["run_status"] == "partial_failure"
    assert {"code": code, "role": "entrypoint"} in record["errors"]
    for role in ("db_env", "build_run"):
        assert record["roles"][role] == {"run_status": "failure", "stop_reason": reason, "calls": 0, "input_tokens": 0,
                                         "output_tokens": 0, "elapsed_ms": 0, "tool_calls": 0, "tool_calls_rejected": 0}
        assert all(record["fields"][name]["reason"] == "not_run" for name in ROLE_FIELDS[role])
    assert record["fields"]["language"]["status"] == "confirmed" and len(record["fields"]) == 11


@pytest.mark.parametrize("scene", ["calls_limit", "tokens_limit", "cost_limit"])
def test_one_role_out_of_budget_does_not_stop_the_others(tmp_path, scene):
    seen = []
    record = _run(tmp_path, _agent({"language": scene}, seen=seen))
    assert len(seen) == 4 and record["stop_reason"] == scene.split("_")[0]
    assert record["roles"]["build_run"]["run_status"] == "success" and record["run_status"] == "partial_failure"


def test_an_error_in_one_role_is_recorded_only_in_that_role(tmp_path):
    record = _run(tmp_path, _agent({"db_env": "llm_error"}))
    assert record["roles"]["db_env"]["stop_reason"] == "error" and record["stop_reason"] is None
    assert record["run_status"] == "partial_failure"
    assert record["usage"]["input_tokens"] is None and record["usage"]["cost_usd"] is None
    assert record["usage"]["calls"] == 8 and record["usage"]["unmeasured_calls"] == 1


def test_every_role_stopped_by_an_error_makes_the_case_an_error(tmp_path):
    record = _run(tmp_path, _agent(dict.fromkeys(ROLES, "llm_error")))
    assert [record["roles"][role]["stop_reason"] for role in ROLES] == ["error"] * 4 and record["stop_reason"] == "error"


def test_three_stopped_roles_do_not_make_the_case_an_error(tmp_path):
    record = _run(tmp_path, _agent(dict.fromkeys(ROLES[:3], "llm_error")))
    assert record["stop_reason"] is None and record["run_status"] == "partial_failure"


def test_a_budget_limit_comes_before_the_errors_of_the_other_roles(tmp_path):
    record = _run(tmp_path, _agent({**dict.fromkeys(ROLES, "llm_error"), "build_run": "tokens_limit"}))
    assert all(record["roles"][role]["stop_reason"] for role in ROLES) and record["stop_reason"] == "tokens"


def test_unreadable_audit_lines_are_added_once_to_the_case_total(tmp_path):
    def bad_line(role, result):
        if role == "entrypoint":
            result["usage"]["unreadable_audit_lines"] = 2
            result["errors"].append({"code": "audit_bad_line", "role": role})

    seen = []
    record = _run(tmp_path, _agent(seen=seen, change=bad_line))
    assert len(seen) == 4                                                   # 이 코드로는 멈추지 않는다
    assert (record["usage"]["calls"], record["usage"]["unmeasured_calls"]) == (10, 2)
    assert record["usage"]["input_tokens"] is None and record["usage"]["cost_usd"] is None
    assert [record["roles"][role]["calls"] for role in ROLES] == [2, 2, 2, 2]


def test_uncounted_usage_makes_the_totals_null(tmp_path):
    def uncounted(role, result):
        if role == "db_env":
            result["usage"].update(calls=None, input_tokens=None, output_tokens=None, cost_usd=None, unmeasured_calls=None,
                                   unreadable_audit_lines=None)

    record = _run(tmp_path, _agent(change=uncounted))
    assert record["usage"]["calls"] is None and record["usage"]["unmeasured_calls"] is None
    assert record["usage"]["tool_calls"] == 0


def test_record_keys_follow_the_result_format(tmp_path):
    record = _run(tmp_path, _agent())
    assert record["rule_version"] == record["commit"] == "c" and record["service_root"] == "."
    assert set(record) == {"schema_version", "case_id", "arm", "commit", "service_root", "rule_version",
                           "model_config", "run_status", "stop_reason", "errors", "roles", "fields",
                           "measurements", "usage", "llm_calls"}
    assert set(record["measurements"]) == {"elapsed_ms", "parallel_estimate_ms", "cpu_ms", "max_memory_mb", "modules", "github_api_calls"}
    json.dumps(record)


# ---- 실제 실행 함수 (모델만 가짜) ----
@pytest.fixture
def parts():
    """0안과 같은 실제 분석 도구. ①(#526)·④(#494)가 `main`에 없으면 이 도구를 쓰는 시험만 건너뛴다."""
    return {"build": pytest.importorskip("server_guard.build_rules").detect_build, "inspect_env": analyze_env_db,
            "inspect_stack": pytest.importorskip("server_guard.stack").analyze_stack}


def _real(tmp_path, server, monkeypatch, **kwargs):
    monkeypatch.setenv("OPENAI_API_KEY", "k")
    given = {"case_id": "01", "commit": "c", "budget": _budget(), "model": "m", "synthetic_confirmed": True,
             "max_calls": 100, "audit_path": str(tmp_path / "a.jsonl")}
    return run_arm3(CASE, **{**given, **kwargs})


def test_the_real_function_keeps_the_rule_values_when_the_agent_adds_nothing(tmp_path, server, monkeypatch, parts):
    zero = run_arm0(CASE, case_id="01", commit="c", **parts)
    echo = answer(**zero["fields"])
    server.replies = [reply(item) for role in ROLES for item in (ask((ROLE_TOOLS[role], {})), echo)]
    record = _real(tmp_path, server, monkeypatch, **parts)
    assert record["run_status"] == "success" and record["usage"]["calls"] == 8
    for name, item in zero["fields"].items():
        assert record["fields"][name]["status"] == item["status"], name
        if item["status"] in SETTLED:
            assert record["fields"][name] == item, name


@pytest.mark.parametrize("cap, reason, halts", [(4, "calls", {"audit_failed", "llm_call_cap"}), (5, "error", {"audit_failed"})])
def test_the_approved_cap_is_not_hidden_when_a_role_loses_its_last_line(tmp_path, server, monkeypatch, parts, cap, reason, halts):
    """두 번째 역할이 마지막 승인 호출을 보냈는데 완료 줄을 쓰지 못했다. 남은 역할은 요청을 보내지 않는다."""
    from server_guard import llm_arm

    def lost(*_):
        raise OSError("disk")

    def last():
        monkeypatch.setattr(llm_arm, "_append_audit", lost)
        return reply(answer())()
    server.replies = [reply(ask((ROLE_TOOLS["language"], {}))), reply(answer()), reply(ask((ROLE_TOOLS["entrypoint"], {}))), last]
    record = _real(tmp_path, server, monkeypatch, max_calls=cap, **parts)
    assert record["stop_reason"] == record["roles"]["entrypoint"]["stop_reason"] == reason
    assert {error["code"] for error in record["errors"]} & {"audit_failed", "llm_call_cap"} == halts
    assert len(server.sent) == record["usage"]["calls"] == 4
    for role in ("db_env", "build_run"):
        assert record["roles"][role]["calls"] == 0 and all(record["fields"][name]["reason"] == "not_run" for name in ROLE_FIELDS[role])


def test_every_role_says_where_its_time_went(tmp_path, server, monkeypatch, parts):
    server.replies = [reply(item) for role in ROLES for item in (ask((ROLE_TOOLS[role], {}), ("list_files", {})), answer())]
    record = _real(tmp_path, server, monkeypatch, **parts)
    assert [(row["role"], row["module"], row["calls"]) for row in record["measurements"]["modules"]] == [
        item for role in ROLES for item in ((role, "llm", 2), (role, ROLE_TOOLS[role], 1), (role, "list_files", 1))]


def test_the_real_function_refuses_a_root_outside_the_case_without_calling(tmp_path, server, monkeypatch):
    record = _real(tmp_path, server, monkeypatch, service_root="..")
    assert record["run_status"] == "failure" and record["usage"]["calls"] == 0
    assert record["service_root"] is None and record["stop_reason"] == "error"
    assert {error["code"] for error in record["errors"]} == {"invalid_root"}
