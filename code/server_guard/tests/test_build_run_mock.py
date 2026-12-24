"""④ 도구 모의 응답(`build_run_mock`)이 스스로 정한 약속을 지키는지 본다. 모의를 쓰는 쪽이 이 모양에 맞춰 코드를 짜기 때문이다."""
from __future__ import annotations

import json

import pytest

from server_guard.build_run_mock import FIXTURES, RESPONSES, TOOL, mock_analyze_build_run

FIELD_NAMES = {"build_tool", "build_command", "start_command"}
STATUSES = {"confirmed", "candidate", "not_applicable", "unknown"}


def _fields():
    return [(scenario, name, field) for scenario, response in RESPONSES.items()
            for name, field in response["fields"].items()]


def _evidence(field):
    return list(field["evidence"]) + [e for c in field["candidates"] for e in c["evidence"]]


@pytest.mark.parametrize("scenario", RESPONSES)
def test_every_response_has_the_same_top_level_shape(scenario):
    response = mock_analyze_build_run(".", scenario)
    assert set(response) == {"run_status", "fields", "errors"}
    assert response["run_status"] in {"success", "partial_failure", "failure"}
    json.dumps(response)


@pytest.mark.parametrize("scenario", [s for s in RESPONSES if s != "failure"])
def test_a_run_that_analyzed_something_returns_all_three_fields(scenario):
    assert set(RESPONSES[scenario]["fields"]) == FIELD_NAMES


def test_a_failed_run_returns_no_fields_and_says_why():
    response = RESPONSES["failure"]
    assert response["fields"] == {} and response["errors"]


@pytest.mark.parametrize("scenario", ["partial_failure", "failure"])
def test_errors_mean_the_run_did_not_fully_succeed(scenario):
    assert RESPONSES[scenario]["errors"] and RESPONSES[scenario]["run_status"] != "success"


@pytest.mark.parametrize("scenario,name,field", _fields())
def test_only_a_confirmed_field_carries_a_value(scenario, name, field):
    assert field["status"] in STATUSES
    if field["status"] == "confirmed":
        assert field["value"] is not None and field["evidence"]
    else:
        assert field["value"] is None and field["reason"]
    assert bool(field["candidates"]) == (field["status"] == "candidate")


@pytest.mark.parametrize("scenario,name,field", _fields())
def test_evidence_points_at_lines_that_exist_in_the_fixtures(scenario, name, field):
    for item in _evidence(field):
        lines = FIXTURES[scenario][item["path"]].splitlines()
        assert 1 <= item["line_start"] <= item["line_end"] <= len(lines), item


@pytest.mark.parametrize("scenario,name,field", [f for f in _fields() if f[1] == "start_command"])
def test_the_cited_line_really_contains_the_start_command(scenario, name, field):
    """줄 번호가 범위 안이라는 것만으로는 부족하다: 인용한 줄에 그 명령의 모든 인자가 있어야 한다(`EXPOSE 9000`은 포트만 같다)."""
    commands = [dict(field["value"], evidence=field["evidence"])] if field["value"] else field["candidates"]
    for command in commands:
        item, = command["evidence"]
        line = FIXTURES[scenario][item["path"]].splitlines()[item["line_start"] - 1]
        assert all(arg in line for arg in command["argv"]), (command["argv"], line)


@pytest.mark.parametrize("scenario,name,field", [f for f in _fields() if f[1] == "build_tool" and f[2]["status"] == "confirmed"])
def test_a_confirmed_build_tool_is_named_by_a_cited_line(scenario, name, field):
    """`package.json`은 npm·Yarn·pnpm이 함께 쓴다. 도구 이름이 적힌 줄이 근거에 없으면 확정하지 않는다."""
    cited = [line for item in field["evidence"]
             for line in FIXTURES[scenario][item["path"]].splitlines()[item["line_start"] - 1:item["line_end"]]]
    assert any(field["value"] in line for line in cited), (field["value"], cited)


def test_missing_evidence_is_not_an_execution_error():
    response = RESPONSES["insufficient_evidence"]
    assert response["run_status"] == "success" and not response["errors"]
    assert {name: f["status"] for name, f in response["fields"].items()} == dict.fromkeys(FIELD_NAMES, "unknown")


def test_the_partial_failure_fixture_really_fails_to_parse():
    with pytest.raises(json.JSONDecodeError):
        json.loads(FIXTURES["partial_failure"]["package.json"])
    for scenario in ("candidate", "insufficient_evidence"):
        json.loads(FIXTURES[scenario]["package.json"])


def test_callers_cannot_change_the_stored_responses():
    mock_analyze_build_run(".")["fields"].clear()
    assert set(mock_analyze_build_run(".")["fields"]) == FIELD_NAMES


def test_the_tool_schema_does_not_expose_the_test_only_scenario():
    assert set(TOOL["parameters"]["properties"]) == {"project_root"}
    with pytest.raises(KeyError):
        mock_analyze_build_run(".", "no-such-scenario")
