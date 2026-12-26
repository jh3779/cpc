"""④ 도구 모의 응답(`build_run_mock`)이 스스로 정한 약속을 지키는지 본다. 모의를 쓰는 쪽이 이 모양에 맞춰 코드를 짜기 때문이다."""
from __future__ import annotations

import json

import pytest

from server_guard.build_run_mock import FIXTURES, RESPONSES, TOOL, mock_analyze_build_run

FIELD_NAMES = {"build_tool", "build_command", "start_command"}
# 있는 것만으로 빌드 도구의 근거가 되는 잠금 파일. 내용을 읽지 않으므로 근거는 1행을 가리킨다.
LOCK_FILES = {"package-lock.json": "npm", "yarn.lock": "yarn", "pnpm-lock.yaml": "pnpm", "poetry.lock": "poetry", "uv.lock": "uv"}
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


def _tool_is_backed(value, evidence, files):
    """확정한 빌드 도구를 근거가 뒷받침하는가: 인용한 줄에 도구 이름이 있거나, 그 도구의 잠금 파일 1행을 가리킨다."""
    for item in evidence:
        name = item["path"].rsplit("/", 1)[-1]
        if LOCK_FILES.get(name) == value and (item["line_start"], item["line_end"]) == (1, 1):
            return True
        if name not in LOCK_FILES and any(
                value in line for line in files[item["path"]].splitlines()[item["line_start"] - 1:item["line_end"]]):
            return True
    return False


@pytest.mark.parametrize("scenario,name,field", [f for f in _fields() if f[1] == "build_tool" and f[2]["status"] == "confirmed"])
def test_a_confirmed_build_tool_is_named_by_a_cited_line(scenario, name, field):
    """`package.json`은 npm·Yarn·pnpm이 함께 쓴다. 도구 이름이 적힌 줄이나 그 도구의 잠금 파일이 근거에 없으면 확정하지 않는다."""
    assert _tool_is_backed(field["value"], field["evidence"], FIXTURES[scenario]), (field["value"], field["evidence"])


def test_the_lock_file_example_confirms_the_tool_without_naming_it():
    """잠금 파일 예외가 실제 예시로 쓰이는지 본다: 인용한 줄 어디에도 `npm`이라는 글자가 없다."""
    field = RESPONSES["lock_file"]["fields"]["build_tool"]
    assert (field["status"], field["value"]) == ("confirmed", "npm")
    assert field["evidence"] == [{"path": "package-lock.json", "line_start": 1, "line_end": 1}]
    assert "npm" not in "".join(FIXTURES["lock_file"].values())


def _ev(path, start=1, end=None):
    return {"path": path, "line_start": start, "line_end": end or start}


@pytest.mark.parametrize("value,evidence", [
    ("npm", [_ev("package-lock.json")]), ("yarn", [_ev("yarn.lock")]), ("pnpm", [_ev("pnpm-lock.yaml")]),
    ("poetry", [_ev("poetry.lock")]), ("uv", [_ev("uv.lock")]), ("npm", [_ev("apps/web/package-lock.json")]),
    ("npm", [_ev("Dockerfile", 2)]), ("npm", [_ev("package.json"), _ev("package-lock.json")]),
])
def test_a_lock_file_or_a_line_naming_the_tool_backs_it(value, evidence):
    files = dict.fromkeys(("package-lock.json", "apps/web/package-lock.json", "yarn.lock", "pnpm-lock.yaml", "poetry.lock", "uv.lock"), "x\ny\n")
    files.update({"Dockerfile": "FROM node:20\nRUN npm ci\n", "package.json": "{}\n"})
    assert _tool_is_backed(value, evidence, files)


@pytest.mark.parametrize("value,evidence", [
    ("npm", [_ev("package.json")]),                              # 세 도구가 함께 쓰는 파일
    ("npm", [_ev("yarn.lock")]), ("yarn", [_ev("package-lock.json")]), ("pip", [_ev("uv.lock")]),   # 다른 도구의 잠금 파일
    ("yarn", [_ev("yarn.lock", 2)]), ("npm", [_ev("package-lock.json", 1, 2)]),                    # 1행이 아닌 근거
    ("yarn", [_ev("yarn.lock.bak")]), ("npm", [_ev("package-lock.json.txt")]),                     # 잠금 파일 이름이 아님
    ("npm", [_ev("Dockerfile", 1)]), ("npm", []),
    ("yarn", [_ev("package-lock.json", 3)]),                     # 잠금 파일 안에 다른 도구 이름이 적혀 있어도 근거가 아니다
])
def test_other_evidence_does_not_back_the_tool(value, evidence):
    files = {"package.json": "{}\n", "yarn.lock": "a\nb\n", "package-lock.json": "{\n  \"x\": 1,\n  \"yarn\": 1\n}\n",
             "uv.lock": "a\n", "yarn.lock.bak": "a\n", "package-lock.json.txt": "a\n",
             "Dockerfile": "FROM node:20\nRUN npm ci\n"}
    assert not _tool_is_backed(value, evidence, files)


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
