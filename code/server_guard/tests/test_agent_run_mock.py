import pytest

from server_guard.agent_run_mock import ROLE_FIELDS, SCENARIOS, mock_run_agent
from server_guard.poc_fields import FIELD_NAMES, STATUSES

ROLES = (None, "language", "entrypoint", "db_env", "build_run")
KEYS = {"role", "run_status", "stop_reason", "errors", "fields", "usage", "llm_calls", "tool_log", "modules", "elapsed_ms"}


def test_role_fields_cover_every_field_once():
    assert sorted(name for names in ROLE_FIELDS.values() for name in names) == sorted(FIELD_NAMES)


@pytest.mark.parametrize("scenario", SCENARIOS)
@pytest.mark.parametrize("role", ROLES)
def test_every_response_has_the_same_shape(role, scenario):
    got = mock_run_agent(role, scenario)
    assert set(got) == KEYS
    assert set(got["fields"]) == set(FIELD_NAMES if role is None else ROLE_FIELDS[role])
    assert got["run_status"] in ("success", "partial_failure", "failure")
    assert got["stop_reason"] in (None, "calls", "tokens", "cost", "error")
    if got["stop_reason"]:                       # 끊겼으면 남은 결과가 있는지로 나눈다(#459)
        left = any(item["status"] != "unknown" for item in got["fields"].values())
        assert got["run_status"] == ("partial_failure" if left else "failure")
    else:
        assert got["run_status"] == "success"    # 도구 오류가 있어도 끝까지 답했으면 정상 종료다(#459)
    usage = got["usage"]
    assert usage["calls"] == len(got["llm_calls"])
    assert (usage["input_tokens"] is None) == (usage["unmeasured_calls"] > 0)
    # 분석 도구는 파일 도구 횟수에 세지 않는다.
    files = [e for e in got["tool_log"] if not e["tool"].startswith("analyze_")]
    assert usage["tool_calls"] + usage["tool_calls_rejected"] == len(files)
    for name, item in got["fields"].items():
        assert item["status"] in STATUSES
        if item["status"] != "confirmed":
            assert item["value"] is None
        if item["status"] == "confirmed":
            assert item["evidence"] or item["candidates"]
        if name == "db_candidates":
            assert item["value"] is None


@pytest.mark.parametrize("role, reason", [("build_run", "role_failed"), (None, "agent_failed")])
def test_failure_keeps_analysis_results(role, reason):
    got = mock_run_agent(role, "llm_error")
    assert got["run_status"] == "partial_failure"
    assert got["fields"]["build_tool"]["status"] == "confirmed"
    assert got["fields"]["start_command"]["reason"] == reason


def test_interrupted_role_with_env_names_left_is_partial():
    """3안은 이 값을 결과 파일의 `roles`에 그대로 옮긴다(명세 5절)."""
    got = mock_run_agent("db_env", "llm_error")
    assert got["fields"]["env_names"]["status"] == "confirmed"
    assert got["run_status"] == "partial_failure"


@pytest.mark.parametrize("role", ROLES)
def test_failure_with_nothing_left(role):
    got = mock_run_agent(role, "llm_error_first")
    assert got["run_status"] == "failure"
    assert {item["reason"] for item in got["fields"].values()} == {"role_failed" if role else "agent_failed"}


def test_experiment_cap_is_told_apart_from_the_case_budget():
    cap, budget = mock_run_agent("db_env", "call_cap"), mock_run_agent("db_env", "calls_limit")
    assert cap["stop_reason"] == budget["stop_reason"] == "calls"
    assert [e["code"] for e in cap["errors"]] == ["llm_call_cap"] and budget["errors"] == []


def test_start_rejected_calls_nothing():
    got = mock_run_agent(None, "start_rejected")
    assert got["llm_calls"] == got["tool_log"] == []
    assert {item["status"] for item in got["fields"].values()} == {"unknown"}


def test_responses_do_not_share_objects():
    mock_run_agent("db_env")["fields"]["env_names"]["value"].append("X")
    mock_run_agent("build_run")["fields"]["start_command"]["value"]["condition"] = "x"
    assert mock_run_agent("db_env")["fields"]["env_names"]["value"] == ["DATABASE_URL"]
    assert mock_run_agent("build_run")["fields"]["start_command"]["value"]["condition"] == "docker"


@pytest.mark.parametrize("role, scenario", [("nobody", "success"), ("build_run", "nothing")])
def test_unknown_name_is_an_error(role, scenario):
    with pytest.raises(KeyError):
        mock_run_agent(role, scenario)


def test_call_ids_stay_unique_across_roles():
    ids = [call["call_id"] for role in ROLE_FIELDS for call in mock_run_agent(role)["llm_calls"]]
    assert len(set(ids)) == len(ids) == 8


def test_changing_argv_does_not_change_the_next_response():
    argv = mock_run_agent("build_run")["fields"]["start_command"]["value"]["argv"]
    original = list(argv)
    argv.append("--reload")
    assert mock_run_agent("build_run")["fields"]["start_command"]["value"]["argv"] == original


def test_audit_failure_is_reported_with_the_call_unmeasured():
    got = mock_run_agent("db_env", "audit_failed")
    assert [error["code"] for error in got["errors"]] == ["audit_failed"]
    assert got["llm_calls"][-1]["status"] == "unknown"
    assert got["usage"]["unmeasured_calls"] == 1


@pytest.mark.parametrize("scenario", SCENARIOS)
def test_unreadable_audit_lines_are_reported_separately(scenario):
    # 깨진 줄은 역할의 호출 수에 섞지 않고 따로 돌려준다. 모의 응답에는 깨진 줄이 없다.
    assert mock_run_agent("build_run", scenario)["usage"]["unreadable_audit_lines"] == 0


def test_tool_error_stays_in_errors_when_the_agent_still_answers():
    got = mock_run_agent("db_env", "partial_result")
    assert got["run_status"] == "success"
    assert [error["code"] for error in got["errors"]] == ["parse_error"]
    assert got["fields"]["db_candidates"]["reason"] == "parse_error"


def test_start_command_candidates_use_the_result_format():
    fields = mock_run_agent(None, "candidates")["fields"]
    assert {item["status"] for item in fields.values()} == {"candidate"}
    for name, item in fields.items():
        keys = {"argv", "condition", "evidence"} if name == "start_command" else {"value", "evidence"}
        assert all(set(option) == keys for option in item["candidates"])
