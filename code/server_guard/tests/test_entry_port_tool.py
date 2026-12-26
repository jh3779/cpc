"""② 진입점·포트 도구(#417 PoC). 에이전트는 서비스 루트만 넘긴다."""
from __future__ import annotations

import json

import pytest

from server_guard.build_run_mock import TOOL as BUILD_TOOL
from server_guard.entry_port_tool import TOOL, analyze_entry_port_tool

DOCKERFILE = 'FROM python:3.12\nCOPY . .\nCMD ["uvicorn", "main:app", "--port", "8000"]\n'


def _repo(tmp_path, files):
    for name, text in files.items():
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text(text, encoding="utf-8")
    return tmp_path


def test_only_the_service_root_is_an_argument():
    assert TOOL["name"] == "analyze_entry_port"
    assert TOOL["parameters"] == BUILD_TOOL["parameters"]


def test_reads_the_start_command_itself(tmp_path):
    result = analyze_entry_port_tool(_repo(tmp_path, {"Dockerfile": DOCKERFILE, "main.py": "app = object()\n"}))
    assert (result["run_status"], result["errors"]) == ("success", [])
    assert set(result["fields"]) == {"entry", "port"}
    assert (result["fields"]["entry"]["value"], result["fields"]["port"]["value"]) == ("main:app", 8000)


def test_a_broken_package_file_is_reported_with_a_relative_path(tmp_path):
    result = analyze_entry_port_tool(_repo(tmp_path, {"package.json": "{,}", "Dockerfile": DOCKERFILE,
                                                      "main.py": "app = object()\n"}))
    assert result["run_status"] == "partial_failure"
    assert result["errors"] == [{"code": "parse_error", "path": "package.json"}]
    assert str(tmp_path) not in json.dumps(result)


def test_no_start_command_is_unknown(tmp_path):
    result = analyze_entry_port_tool(_repo(tmp_path, {"main.py": "app = object()\n"}))
    assert {item["status"] for item in result["fields"].values()} == {"unknown"}


@pytest.mark.parametrize("name", ["missing", "file"])
def test_a_root_that_is_not_a_folder_is_a_failure(tmp_path, name):
    (tmp_path / "file").write_text("x", encoding="utf-8")
    result = analyze_entry_port_tool(tmp_path / name)
    assert result == {"run_status": "failure", "fields": {}, "errors": [{"code": "invalid_root", "path": None}]}


def test_a_linked_root_is_a_failure(tmp_path):
    (tmp_path / "real").mkdir()
    try:
        (tmp_path / "link").symlink_to(tmp_path / "real", target_is_directory=True)
    except OSError:
        pytest.skip("이 환경에서는 링크를 만들 수 없다")
    assert analyze_entry_port_tool(tmp_path / "link")["run_status"] == "failure"
