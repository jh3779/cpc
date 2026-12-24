"""④ 도구의 실제 연결(#417 PoC). B의 빌드 함수는 주입으로 대신한다(인터페이스는 가정, 확인 전)."""
from __future__ import annotations

from server_guard.build_run import analyze_build_run
from server_guard.build_run_mock import mock_analyze_build_run
from server_guard.poc_fields import field

DOCKERFILE = 'FROM python:3.12\nCMD ["uvicorn", "main:app", "--port", "8000"]\n'


def _build(_root):
    return {"fields": {"build_tool": field("confirmed", "pip"), "build_command": field("not_applicable", reason="install_only")}, "errors": []}


def _root(tmp_path):
    (tmp_path / "Dockerfile").write_text(DOCKERFILE, encoding="utf-8")
    return tmp_path


def test_same_shape_as_the_mock(tmp_path):
    real, mock = analyze_build_run(_root(tmp_path), build=_build), mock_analyze_build_run(".", "success")
    assert set(real) == set(mock) and set(real["fields"]) == set(mock["fields"])
    assert real["run_status"] == "success"


def test_build_failure_keeps_start_command(tmp_path):
    def boom(_root):
        raise ValueError("bad config")

    result = analyze_build_run(_root(tmp_path), build=boom)
    assert result["run_status"] == "partial_failure"
    assert result["fields"]["start_command"]["status"] == "confirmed"
    assert result["fields"]["build_tool"]["status"] == "unknown"
    assert "bad config" not in str(result)          # 예외 문구는 그대로 내보내지 않는다


def test_invalid_root_is_failure(tmp_path):
    result = analyze_build_run(tmp_path / "nope", build=_build)
    assert (result["run_status"], result["fields"]) == ("failure", {})


def test_paths_and_free_text_from_the_build_function_are_not_passed_through(tmp_path):
    def leaky(_root):
        return {"fields": {"build_tool": field("confirmed", "pip", [{"path": "/private/x/requirements.txt", "line_start": 1, "line_end": 1}],
                                               reason="opened /private/x")},
                "errors": [{"code": "Traceback: boom", "path": "/private/x"}]}

    result = analyze_build_run(_root(tmp_path), build=leaky)
    assert "/private/x" not in str(result) and "Traceback" not in str(result)
    assert result["run_status"] == "partial_failure" and result["fields"]["build_command"]["reason"] == "build_analysis_failed"
