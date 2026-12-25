"""②·④ 역할 지시문(#417 PoC)이 코드의 필드·도구·상태 이름과 어긋나지 않는지."""
from __future__ import annotations

import json

import pytest

from server_guard.build_run_mock import TOOL as BUILD_TOOL
from server_guard.entry_port_tool import TOOL as ENTRY_PORT_TOOL
from server_guard.poc_fields import FIELD_NAMES, STATUSES
from server_guard.poc_role_prompts import ROLE_FIELDS, ROLE_INSTRUCTIONS, ROLE_TOOLS
from server_guard.start_command import analyze_start_command

ROLES = sorted(ROLE_FIELDS)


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
