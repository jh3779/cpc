"""②·④ 역할 지시문(#417 PoC)이 코드의 필드·도구·상태 이름과 어긋나지 않는지."""
from __future__ import annotations

import json

import pytest

from server_guard.build_run_mock import TOOL as BUILD_TOOL
from server_guard.entry_port_tool import TOOL as ENTRY_PORT_TOOL
from server_guard.poc_fields import FIELD_NAMES, STATUSES
from server_guard.poc_role_prompts import ROLE_FIELDS, ROLE_INSTRUCTIONS, ROLE_TOOLS, compose_instructions
from server_guard.start_command import analyze_start_command

ROLES = sorted(ROLE_FIELDS)
# 도구 인자 초안(#483)의 「오류를 받은 에이전트가 다음에 할 일」 표에 있는 코드
ERROR_CODES = ("invalid_root", "path_outside_root", "invalid_arguments", "not_found", "secret_file", "unsafe_file",
               "unreadable", "too_large", "parse_error", "explore_limit", "build_analysis_failed", "tool_failed", "call_limit_reached")


def test_each_role_owns_its_fields_and_tool():
    assert ROLE_FIELDS == {"entrypoint": ("entry", "port"), "build_run": ("build_tool", "build_command", "start_command")}
    assert ROLE_TOOLS == {"entrypoint": ENTRY_PORT_TOOL["name"], "build_run": BUILD_TOOL["name"]}
    assert set(ROLE_INSTRUCTIONS) == set(ROLE_TOOLS) == set(ROLE_FIELDS)


@pytest.mark.parametrize("role", ROLES)
def test_the_instructions_name_their_own_tool_fields_and_states(role):
    text = ROLE_INSTRUCTIONS[role]
    assert f"`{ROLE_TOOLS[role]}`" in text and '{"project_root": "."}' in text and "{tool}" not in text
    assert all(f"- {name}:" in text for name in ROLE_FIELDS[role])
    assert all(status in text for status in STATUSES)


@pytest.mark.parametrize("role", ROLES)
def test_the_instructions_do_not_describe_other_fields(role):
    text = ROLE_INSTRUCTIONS[role]
    assert not [name for name in FIELD_NAMES if name not in ROLE_FIELDS[role] and f"- {name}:" in text]
    assert "env_names" not in text and "db_candidates" not in text and "is_server" not in text


@pytest.mark.parametrize("role", ROLES)
def test_one_value_that_cannot_be_confirmed_stays_a_candidate(role):
    """분석기는 후보가 하나뿐인 candidate를 낸다. 지시문이 이를 unknown·confirmed로 바꾸게 하면 안 된다."""
    text = ROLE_INSTRUCTIONS[role]
    assert "하나뿐이어도" in text
    assert "그 이유를 없애는 근거 줄" in text and "후보를 그대로 둔다" in text


@pytest.mark.parametrize("files", [
    {"Dockerfile": "FROM node:20\nCMD PORT=8000 node server.js\n"},
    {"Dockerfile": 'FROM node:20\nCMD ["node", "server.js"]\n',
     "package.json": json.dumps({"scripts": {"start": "node a.js && node b.js"}})},
])
def test_the_start_command_rules_cover_the_single_candidates_of_the_analyzer(tmp_path, files):
    for name, text in files.items():
        (tmp_path / name).write_text(text, encoding="utf-8")
    result = analyze_start_command(tmp_path)["field"]
    assert result["status"] == "candidate" and [c["argv"] for c in result["candidates"]] == [["node", "server.js"]]
    text = ROLE_INSTRUCTIONS["build_run"]
    assert "`이름=값` 대입이 있으면 대입을 뺀 명령을 candidate" in text
    assert "한쪽에서만 정적 명령" in text and "어느 쪽에서도" in text


def _guidance(text):
    """「오류를 받으면」 절의 안내 줄."""
    section = text.split("오류를 받으면", 1)[1].split("\n상태\n", 1)[0]
    return [line for line in section.split("\n") if line.startswith("- ")]


@pytest.mark.parametrize("role", ROLES)
def test_every_error_code_has_exactly_one_next_step(role):
    lines = _guidance(ROLE_INSTRUCTIONS[role])
    assert {code: sum(f"`{code}`" in line.split(":", 1)[0] for line in lines) for code in ERROR_CODES} == dict.fromkeys(ERROR_CODES, 1)


@pytest.mark.parametrize("role", ROLES)
def test_a_rejected_analysis_call_may_be_made_once_more(role):
    assert "`invalid_root`·`invalid_arguments`로 거절된 호출은 이 한 번으로 세지 않고 한 번 더 부른다" in ROLE_INSTRUCTIONS[role]


def test_another_role_can_reuse_the_common_part():
    text = compose_instructions("analyze_stack", "\n담당 필드\n- language: 언어\n")
    assert "`analyze_stack`" in text and "- language: 언어" in text and "{tool}" not in text
    assert _guidance(text) == _guidance(ROLE_INSTRUCTIONS["entrypoint"])
    assert '{"fields":' in text


@pytest.mark.parametrize("role", ROLES)
def test_a_full_tool_does_not_stop_the_tools_that_still_have_calls(role):
    # 도구 인자 초안(#483): 분석 도구의 상한이 찼다고 파일 도구까지 쓰지 않으면 근거를 찾을 기회가 사라진다
    line = next(l for l in _guidance(ROLE_INSTRUCTIONS[role]) if "`call_limit_reached`" in l.split(":", 1)[0])
    assert "상한이 찬 도구는 다시 부르지 않는다" in line
    assert "횟수가 남은 도구가 있으면 쓰고, 없으면 모은 근거로 답한다" in line
    assert "도구를 더 부르지 않고" not in line


def test_db_candidates_stays_in_candidates_even_when_confirmed():
    # 결과 기록 형식 초안(#459): 채점은 db_candidates를 candidates에서만 읽는다. DB를 맡는 역할도 이 공통 답 모양을 쓴다
    text = compose_instructions("analyze_env_db", "\n담당 필드\n- env_names: 환경변수 이름\n- db_candidates: DB 후보\n")
    rules = [line for line in text.split("\n") if "db_candidates" in line and "candidates에 담는다" in line]
    assert len(rules) == 1 and "confirmed여도 value를 null로 두고" in rules[0]
    lines = text.split("\n")                                                 # 일반 규칙 바로 다음 줄이어야 예외로 읽힌다
    assert lines[lines.index(rules[0]) - 1].startswith("- confirmed만 value를 채우고")


def test_the_db_exception_is_only_for_the_role_that_owns_the_field():
    other = compose_instructions("analyze_stack", "\n담당 필드\n- language: 언어\n")
    assert "db_candidates" not in other and all("db_candidates" not in ROLE_INSTRUCTIONS[role] for role in ROLES)
    owner = compose_instructions("analyze_env_db", "\n담당 필드\n- db_candidates: DB 후보\n")
    assert [line for line in owner.split("\n") if "db_candidates" not in line] == other.replace(
        "`analyze_stack`", "`analyze_env_db`").replace("- language: 언어\n", "").split("\n")


def test_the_start_command_may_keep_a_path_that_other_fields_may_not():
    """실행 함수는 도구가 낸 후보의 경로를 보지 않고 새 명령의 컨테이너 경로를 받는다(#517 4절 7번). 지시문이 금지하면 모델이 그 후보를 답에서 뺀다."""
    lines = ROLE_INSTRUCTIONS["build_run"].split("\n")
    at = next(i for i, line in enumerate(lines) if "절대 경로는 답에 넣지 않는다" in line)
    rule = lines[at + 1]                                                     # 일반 규칙 바로 다음 줄이어야 예외로 읽힌다
    assert rule.startswith("- `start_command`만은") and "비밀값은 여기서도 넣지 않는다" in rule
    assert "분석 도구가 낸 후보는 어떤 경로가 있어도 그대로 답" in rule
    assert "`/app/server.js` 같은 컨테이너 안의 경로를 적어도 된다" in rule
    assert all(path in rule for path in ("`/Users/…`", "`/home/…`", "`~`", "`C:\\`"))       # 답 검사가 버리는 경로


def test_the_path_exception_is_only_for_the_role_that_owns_the_start_command():
    other = compose_instructions("analyze_stack", "\n담당 필드\n- language: 언어\n")
    for text in (other, ROLE_INSTRUCTIONS["entrypoint"]):
        assert "비밀값처럼 보이는 값과 절대 경로는 답에 넣지 않는다" in text and "`start_command`만은" not in text
    owner = compose_instructions("analyze_stack", "\n담당 필드\n- start_command: 시작 명령\n")
    assert owner.count("`start_command`만은") == 1
