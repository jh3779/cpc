"""②·④ 역할 지시문(#417 PoC)이 코드의 필드·도구·상태 이름과 어긋나지 않는지."""
from __future__ import annotations

import pytest

from server_guard.build_run_mock import TOOL as BUILD_TOOL
from server_guard.entry_port_tool import TOOL as ENTRY_PORT_TOOL
from server_guard.poc_fields import FIELD_NAMES, STATUSES
from server_guard.poc_role_prompts import ROLE_FIELDS, ROLE_INSTRUCTIONS, ROLE_TOOLS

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
