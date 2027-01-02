"""실행 분석 결과를 #417 형식으로 바꾸는 코드(`analysis_execution`). 합의한 예시와 같은 결과가 나오는지부터 본다."""
from __future__ import annotations

import json
import os
import shutil
from pathlib import Path

import pytest

from server_guard import analysis_execution as execution
from server_guard.analysis_evidence import merge_evidence
from server_guard.analysis_execution import analyze_execution
from server_guard.entry_port import port_sources
from test_analysis_contract import DATA, FIELDS, _load, _refs, _table

DOCKER_UVICORN = 'FROM python:3.12\nWORKDIR /srv\nCOPY . .\nCMD ["uvicorn", "app.main:app"]\n'


def _repo(root: Path, files: dict[str, str]) -> Path:
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        path.chmod(0o755 if text.startswith("#!") else 0o644)
    return root


def _one(root: Path, files: dict[str, str], service_path: str = ".") -> dict:
    """서비스 하나의 결과. 어느 시험에서든 형식의 규칙을 함께 본다."""
    _repo(root, files)
    result = analyze_execution({"src-01": root}, [{"service_id": "svc-01", "source_id": "src-01", "service_path": service_path}], analysis_id="analysis-01")
    _check_shape(result, {"src-01": root})
    return result


def _check_shape(result: dict, roots: dict[str, Path]) -> None:
    rows = {row["evidence_id"]: row for row in result["evidence"]}
    assert merge_evidence(result["evidence"]) == result["evidence"]
    for row in result["evidence"]:
        assert row["type"] in _table("2-2."), row
        assert row["line_end"] <= len((roots[row["source_id"]] / row["path"]).read_text(encoding="utf-8").split("\n")), row
    assert {ref for service in result["services"] for field in service["fields"].values() for ref in _refs(field)} == set(rows)
    for service in result["services"]:
        fields = service["fields"]
        assert set(fields) == FIELDS
        for field in fields.values():
            assert list(field) == ["status", "value", "candidates", "evidence_refs", "reason"]
            assert (field["status"] == "confirmed") == (field["value"] is not None) == (field["reason"] is None)
            assert (field["status"] in ("candidate", "conflict")) == bool(field["candidates"])
            assert field["status"] != "conflict" or len(field["candidates"]) > 1
        for name in ("entry", "port"):
            assert fields[name]["reason"] != "no_start_command" or fields["start_command"]["reason"] == "no_run_command"
    for error in result["errors"]:
        assert list(error) == ["module", "target_type", "target_id", "path", "code", "retryable"] and error["code"] in _table("5-2.")
    assert (result["run_status"] == "success") == (not result["errors"])


def _fields(result: dict) -> dict:
    return result["services"][0]["fields"]


def _rows(result: dict, field: dict) -> list[tuple]:
    rows = {row["evidence_id"]: row for row in result["evidence"]}
    return [(rows[ref]["path"], rows[ref]["line_start"], rows[ref]["type"], rows[ref]["key"]) for ref in _refs(field)]


# ---- 합의한 예시 ----

def test_the_agreed_example_comes_out_of_the_analyzers():
    agreed = _load("execution_result")
    result = analyze_execution({name: DATA / "sources" / name for name in ("src-01", "src-02")}, agreed["services"], analysis_id="analysis-01")
    assert {name: result[name] for name in result if name not in ("services", "evidence")} == {
        name: agreed[name] for name in agreed if name not in ("services", "evidence")}
    for made, written in zip(result["services"], agreed["services"], strict=True):
        assert made["fields"] == written["fields"], written["service_id"]
    assert sorted(result["evidence"], key=lambda row: row["evidence_id"]) == sorted(agreed["evidence"], key=lambda row: row["evidence_id"])


def test_the_agreed_partial_failure_comes_out_when_a_file_is_too_large(tmp_path):
    agreed = _load("partial_failure")
    root = tmp_path / "src-01"
    shutil.copytree(DATA / "sources" / "src-01", root)
    server = root / "node" / "server.js"
    server.write_text(server.read_text(encoding="utf-8") + "//" + "x" * 20_000, encoding="utf-8")
    result = analyze_execution({"src-01": root}, agreed["services"], analysis_id=agreed["analysis_id"])
    for made, written in zip(result["services"], agreed["services"], strict=True):
        assert made["run_status"] == written["run_status"]
        assert made["fields"] == written["fields"], written["service_id"]
    assert result["errors"] == [error for error in agreed["errors"] if error["module"] == "execution"]


# ---- 포트 ----

@pytest.mark.parametrize("code, name, line", [
    ("app.listen(process.env.PORT || 3000);\n", "PORT", 1),
    ("const port = Number(process.env['WEB_PORT']) || 3000;\n\napp.listen(port);\n", "WEB_PORT", 1),
    ("const mode = process.env.MODE || 1; app.listen(process.env.PORT || 3000);\n", "PORT", 1),       # 한 줄에 다른 환경변수가 먼저 나온다
    ("app.listen(process.env?.PORT || 3000);\n", "PORT", 1), ("app.listen(process.env?.['PORT'] || 3000);\n", "PORT", 1),
    ("app.listen(process.env[name] || 3000);\n", None, 1)])
def test_a_node_default_names_the_variable_it_comes_from(tmp_path, code, name, line):
    result = _one(tmp_path, {"package.json": '{"scripts": {"start": "node server.js"}}', "server.js": code})
    port = _fields(result)["port"]
    assert (port["status"], port["reason"]) == ("candidate", "env_default")
    assert [option["value"] for option in port["candidates"]] == [{"default": 3000, "env_name": name, "effective": None}]
    assert _rows(result, port) == [("server.js", line, "environment_reference", name)]


@pytest.mark.parametrize("code, line", [
    ("import os\nimport uvicorn\nuvicorn.run(app, port=int(os.getenv('PORT', '7000')))\n", 3),
    ("import os\nPORT = int(os.environ.get('PORT', 7000))\nuvicorn.run(app, port=PORT)\n", 2),       # 읽는 줄은 부르는 줄이 아니다
    ("import os\nPORT = os.environ.get('PORT') or 7000\nuvicorn.run(app, port=int(PORT))\n", 2)])
def test_a_python_default_points_at_the_line_that_reads_the_variable(tmp_path, code, line):
    result = _one(tmp_path, {"package.json": '{"scripts": {"start": "python main.py"}}', "main.py": code})
    port = _fields(result)["port"]
    assert [option["value"] for option in port["candidates"]] == [{"default": 7000, "env_name": "PORT", "effective": None}]
    assert _rows(result, port) == [("main.py", line, "environment_reference", "PORT")]


def test_a_variable_without_a_default_is_unknown_but_still_named(tmp_path):
    result = _one(tmp_path, {"package.json": '{"scripts": {"start": "node server.js"}}', "server.js": "app.listen(process.env.PORT);\n"})
    port = _fields(result)["port"]
    assert (port["status"], port["reason"]) == ("unknown", "env_dynamic")
    assert _rows(result, port) == [("server.js", 1, "environment_reference", "PORT")]


SPRING = {"Dockerfile": 'FROM eclipse-temurin:21\nCOPY build/libs/app.jar app.jar\nCMD ["java", "-jar", "app.jar"]\n',
          "src/main/java/App.java": "@SpringBootApplication\nclass App {}\n"}


@pytest.mark.parametrize("config, status, value, row", [
    ("server.port=8081\n", "confirmed", {"default": None, "env_name": None, "effective": 8081}, ("port_setting", "server.port")),
    ("server.port=${WEB_PORT:8081}\n", "candidate", {"default": 8081, "env_name": "WEB_PORT", "effective": None}, ("environment_reference", "WEB_PORT"))])
def test_spring_ports_come_from_the_settings_file(tmp_path, config, status, value, row):
    result = _one(tmp_path, {**SPRING, "src/main/resources/application.properties": config})
    port, entry = _fields(result)["port"], _fields(result)["entry"]
    assert port["status"] == status and (port["value"] or port["candidates"][0]["value"]) == value
    assert _rows(result, port) == [("src/main/resources/application.properties", 1, *row)]
    assert _rows(result, entry)[-1] == ("src/main/java/App.java", 1, "server_object", "SpringBootApplication")


def test_an_unconfirmed_literal_is_not_called_a_default(tmp_path):
    """컨테이너 경로를 확인하지 못해 후보로 둔 숫자는 환경변수의 기본값이 아니다."""
    result = _one(tmp_path, {"Dockerfile": 'FROM node:20\nWORKDIR /srv\nCOPY dist /srv\nCMD ["node", "server.js"]\n', "server.js": "app.listen(3000);\n"})
    port = _fields(result)["port"]
    assert (port["status"], port["reason"]) == ("candidate", "container_path_unverified")
    assert port["candidates"][0]["value"] == {"default": None, "env_name": None, "effective": 3000}
    assert _rows(result, port) == [("server.js", 1, "port_setting", "port")]


@pytest.mark.parametrize("line, kind", [
    ("app = FastAPI()", "server_object"), ("app: FastAPI = fastapi.FastAPI(title='x')", "server_object"),
    ("from factory import app", "server_evidence"), ("app = create_app()", "server_evidence"), ("app = other", "server_evidence"),
    ("async def app(scope, receive, send): ...", "server_evidence")])
def test_only_a_line_that_makes_the_server_is_called_a_server_object(tmp_path, line, kind):
    result = _one(tmp_path, {"Dockerfile": DOCKER_UVICORN, "app/main.py": f"import fastapi\n{line}\n"})
    entry = _fields(result)["entry"]
    assert entry["value"] == "app.main:app" and _rows(result, entry)[-1] == ("app/main.py", 2, kind, "app")


# ---- 상태 ----

def test_values_that_contradict_each_other_are_a_conflict(tmp_path):
    result = _one(tmp_path, {"package.json": '{"scripts": {"start": "node server.js"}}', "server.js": "app.listen(4000);\nadmin.listen(3000);\n",
                             "yarn.lock": "", "package-lock.json": "{}"})
    port, tool = _fields(result)["port"], _fields(result)["build_tool"]
    assert (port["status"], port["reason"]) == ("conflict", "conflicting_values")
    assert [option["value"]["effective"] for option in port["candidates"]] == [4000, 3000]
    assert (tool["status"], tool["reason"]) == ("conflict", "conflicting_evidence") and {row[2] for row in _rows(result, tool)} == {"lock_file"}


def test_each_port_names_its_own_variable(tmp_path):
    result = _one(tmp_path, {"package.json": '{"scripts": {"start": "node server.js"}}',
                             "server.js": "admin.listen(process.env.ADMIN_PORT || 9000);\napp.listen(process.env.PORT || 3000);\n"})
    port = _fields(result)["port"]
    assert port["status"] == "conflict" and [(option["value"]["env_name"], option["value"]["default"]) for option in port["candidates"]] == [
        ("ADMIN_PORT", 9000), ("PORT", 3000)]


@pytest.mark.parametrize("name, code", [
    ("server.js", "app.listen(3000); admin.listen(process.env.ADMIN_PORT || 9000);\n"),
    ("server.py", 'app.run(port=3000); admin_app.run(port=int(os.environ.get("ADMIN_PORT", 9000)))\n')])
def test_two_ports_on_one_line_keep_their_own_source(tmp_path, name, code):
    program = "node" if name.endswith(".js") else "python"
    result = _one(tmp_path, {"package.json": json.dumps({"scripts": {"start": f"{program} {name}"}}), name: code})
    port = _fields(result)["port"]
    assert [option["value"] for option in port["candidates"]] == [{"default": None, "env_name": None, "effective": 3000},
                                                                  {"default": 9000, "env_name": "ADMIN_PORT", "effective": None}]
    assert _rows(result, port) == [(name, 1, "port_setting", "port"), (name, 1, "environment_reference", "ADMIN_PORT")]


def test_two_variables_on_one_line_keep_their_own_names(tmp_path):
    result = _one(tmp_path, {"package.json": '{"scripts": {"start": "node server.js"}}',
                             "server.js": "admin.listen(process.env.ADMIN_PORT || 9000); app.listen(process.env.PORT || 3000);\n"})
    assert [(option["value"]["env_name"], option["value"]["default"]) for option in _fields(result)["port"]["candidates"]] == [("ADMIN_PORT", 9000), ("PORT", 3000)]


FIXED, ADMIN = ({"default": None, "env_name": None, "effective": 3000}, {"default": 3000, "env_name": "ADMIN_PORT", "effective": None})


@pytest.mark.parametrize("name, code, lines", [
    ("server.js", 'app.listen(3000, "127.0.0.1"); admin.listen(process.env.ADMIN_PORT || 3000, "127.0.0.2");\n', (1, 1)),
    ("server.js", "app.listen(3000);\nadmin.listen(process.env.ADMIN_PORT || 3000);\n", (1, 2)),
    ("server.py", 'app.run(port=3000); admin_app.run(port=int(os.environ.get("ADMIN_PORT", 3000)))\n', (1, 1))])
def test_the_same_number_from_two_sources_keeps_both(tmp_path, name, code, lines):
    program = "node" if name.endswith(".js") else "python"
    result = _one(tmp_path, {"package.json": json.dumps({"scripts": {"start": f"{program} {name}"}}), name: code})
    port = _fields(result)["port"]
    assert port["status"] == "conflict" and [option["value"] for option in port["candidates"]] == [FIXED, ADMIN]
    assert _rows(result, port) == [(name, lines[0], "port_setting", "port"), (name, lines[1], "environment_reference", "ADMIN_PORT")]


def test_two_variables_with_the_same_default_keep_both_names(tmp_path):
    result = _one(tmp_path, {"package.json": '{"scripts": {"start": "node server.js"}}',
                             "server.js": "admin.listen(process.env.ADMIN_PORT || 3000); app.listen(process.env.PORT || 3000);\n"})
    port = _fields(result)["port"]
    assert (port["status"], port["reason"]) == ("candidate", "env_default")
    assert [(option["value"]["env_name"], option["value"]["default"]) for option in port["candidates"]] == [("ADMIN_PORT", 3000), ("PORT", 3000)]


def test_the_same_number_from_two_ways_to_start_keeps_both_sources(tmp_path):
    """한 방법은 포트를 고정하고 다른 방법은 환경변수의 기본값을 쓰면, 숫자가 같아도 둘 다 남긴다."""
    result = _one(tmp_path, {"Dockerfile": 'FROM node:20\nWORKDIR /srv\nCOPY . .\nCMD ["node", "server.js"]\n', "package.json": '{"scripts": {"start": "node dev.js"}}',
                             "server.js": "app.listen(3000);\n", "dev.js": "app.listen(process.env.ADMIN_PORT || 3000);\n"})
    port = _fields(result)["port"]
    assert (port["status"], port["reason"]) == ("candidate", "execution_condition_not_selected")
    assert [option["value"] for option in port["candidates"]] == [FIXED, ADMIN]


def test_values_that_depend_on_how_it_is_started_stay_candidates(tmp_path):
    result = _one(tmp_path, {"Dockerfile": 'FROM node:20\nWORKDIR /srv\nCOPY . .\nCMD ["node", "server.js"]\n',
                             "package.json": '{"scripts": {"start": "node dev.js"}}', "server.js": "app.listen(3000);\n", "dev.js": "app.listen(4000);\n"})
    for name in ("start_command", "entry", "port"):
        field = _fields(result)[name]
        assert (field["status"], field["reason"], len(field["candidates"])) == ("candidate", "execution_condition_not_selected", 2), name
    command = _fields(result)["start_command"]
    assert [option["value"] for option in command["candidates"]] == [{"argv": ["node", "server.js"], "condition": "docker"},
                                                                     {"argv": ["node", "dev.js"], "condition": "package_script"}]
    assert _rows(result, command) == [("Dockerfile", 4, "run_command", "CMD"), ("package.json", 1, "run_command", "scripts.start")]


def test_one_value_with_contradicting_evidence_stays_a_candidate(tmp_path):
    """부르는 스크립트가 없어 확정하지 못한 명령 하나는, 어긋나는 값이 둘이 아니므로 충돌이 아니다."""
    result = _one(tmp_path, {"Dockerfile": "FROM node:20\nCOPY . .\nRUN npm run build\n", "package.json": "{}"})
    command = _fields(result)["build_command"]
    assert (command["status"], command["reason"], len(command["candidates"])) == ("candidate", "conflicting_evidence", 1)


# ---- 빌드 근거 ----

def test_build_evidence_names_the_script_or_the_docker_line(tmp_path):
    result = _one(tmp_path, {"Dockerfile": "FROM node:20\nCOPY . .\nRUN npm ci\nRUN npm run build:web\n",
                             "package.json": '{\n  "scripts": {\n    "build": "vite build",\n    "build:web": "vite build"\n  }\n}\n'})
    rows = _rows(result, _fields(result)["build_command"])
    assert ("package.json", 4, "build_command", "scripts.build:web") in rows and ("Dockerfile", 4, "build_command", "RUN") in rows
    assert _rows(result, _fields(result)["build_tool"]) == [("Dockerfile", 3, "install_command", "RUN"), ("Dockerfile", 4, "build_command", "RUN")]


def test_a_build_that_is_not_shown_still_names_its_script(tmp_path):
    result = _one(tmp_path, {"Dockerfile": "FROM node:20\nCOPY . .\nRUN ./prepare\nRUN npm run build:web\n",
                             "package.json": '{\n  "scripts": {\n    "build:web": "vite build"\n  }\n}\n'})
    command = _fields(result)["build_command"]
    assert command["status"] == "unknown" and ("package.json", 3, "build_command", "scripts.build:web") in _rows(result, command)


@pytest.mark.parametrize("name, kind, key", [("uv.lock", "lock_file", None), ("pom.xml", "build_setting", None), ("pyproject.toml", "build_setting", "tool.poetry")])
def test_the_file_that_names_the_build_tool(tmp_path, name, kind, key):
    result = _one(tmp_path, {name: "[tool.poetry]\n"})
    assert _rows(result, _fields(result)["build_tool"]) == [(name, 1, kind, key)]


# ---- 시작 스크립트와 출력 폴더 ----

def test_the_start_script_and_the_line_that_copies_it_have_their_own_evidence(tmp_path):
    result = _one(tmp_path, {"Dockerfile": 'FROM node:20\nADD run.sh /run.sh\nENTRYPOINT ["/run.sh"]\n', "run.sh": "#!/bin/sh\nnode a.js\n",
                             "package.json": '{"scripts": {"start": "sh run.sh"}}'})
    script = _fields(result)["start_script"]
    assert (script["status"], script["value"]) == ("confirmed", "run.sh")
    assert _rows(result, script) == [("Dockerfile", 2, "file_copy", "ADD"), ("Dockerfile", 3, "run_command", "ENTRYPOINT"), ("package.json", 1, "run_command", "scripts.start")]


def test_the_output_folder_may_be_in_another_folder_of_the_same_repository(tmp_path):
    result = _one(tmp_path, {"web/package.json": '{"scripts": {"build": "vite build"}}', "web/vite.config.js": "export default { build: { outDir: '../api/static' } }"}, "web")
    output = _fields(result)["output_path"]
    assert (output["status"], output["value"]) == ("confirmed", "../api/static")
    assert _rows(result, output) == [("web/vite.config.js", 1, "build_setting", "build.outDir")]


# ---- 이유 ----

def test_an_unreadable_start_file_is_not_a_missing_start_command(tmp_path):
    result = _one(tmp_path, {"package.json": '{"scripts": {"start": "node a.js"}, "x": "' + "x" * 20_000 + '"}'})
    fields = _fields(result)
    assert {name: fields[name]["reason"] for name in ("start_command", "entry", "port")} == dict.fromkeys(("start_command", "entry", "port"), "too_large")
    assert fields["start_script"]["reason"] == fields["output_path"]["reason"] == "too_large" and [error["path"] for error in result["errors"]] == ["package.json"]


def test_a_missing_file_and_a_file_that_was_not_read_have_different_reasons(tmp_path):
    missing = _one(tmp_path / "a", {"package.json": '{"scripts": {"start": "node server.js"}}'})
    assert _fields(missing)["entry"]["reason"] == "module_not_found" and missing["errors"] == []
    hidden = _one(tmp_path / "b", {"package.json": '{"main": "src/server.js", "scripts": {"start": "node ."}}', "src/server.js": "x" * 20_001})
    assert _fields(hidden)["entry"]["reason"] == _fields(hidden)["port"]["reason"] == "too_large"


def test_another_unread_file_does_not_explain_a_missing_one(tmp_path):
    result = _one(tmp_path, {"package.json": '{"scripts": {"start": "node server.js"}}', "Dockerfile": "#" * 20_001})
    assert _fields(result)["entry"]["reason"] == "module_not_found" and [error["path"] for error in result["errors"]] == ["Dockerfile"]


def test_a_port_that_would_not_be_in_the_unread_file_keeps_its_reason(tmp_path):
    result = _one(tmp_path, {"Dockerfile": DOCKER_UVICORN, "app/main.py": "#" * 20_001})
    assert (_fields(result)["entry"]["reason"], _fields(result)["port"]["reason"]) == ("too_large", "port_not_declared")
    spring = _one(tmp_path / "s", {**SPRING, "src/main/resources/application.yml": "#" * 20_001})
    assert (_fields(spring)["entry"]["status"], _fields(spring)["port"]["reason"]) == ("confirmed", "too_large")


# ---- 경로와 실패 ----

def test_paths_start_at_the_top_of_the_repository(tmp_path):
    result = _one(tmp_path, {"apps/api/Dockerfile": DOCKER_UVICORN, "apps/api/app/main.py": "app = 1\n", "apps/api/pyproject.toml": "broken ["}, "apps/api")
    assert {row["path"] for row in result["evidence"]} == {"apps/api/Dockerfile", "apps/api/app/main.py"}
    assert result["errors"] == [{"module": "execution", "target_type": "service", "target_id": "svc-01", "path": "apps/api/pyproject.toml",
                                 "code": "parse_error", "retryable": False}]
    assert _fields(result)["entry"]["value"] == "app.main:app" and result["run_status"] == "partial_failure"


def test_a_service_that_cannot_be_opened_does_not_hide_the_others(tmp_path):
    _repo(tmp_path, {"api/Dockerfile": DOCKER_UVICORN, "api/app/main.py": "app = 1\n"})
    os.symlink(tmp_path / "api", tmp_path / "linked")
    places = [("src-01", "api"), ("src-01", "none"), ("src-01", "../x"), ("src-01", "linked"), ("src-09", ".")]
    services = [{"service_id": f"svc-{index:02d}", "source_id": source, "service_path": path} for index, (source, path) in enumerate(places, 1)]
    result = analyze_execution({"src-01": tmp_path}, services, analysis_id="analysis-01")
    _check_shape(result, {"src-01": tmp_path})
    assert [service["run_status"] for service in result["services"]] == ["success"] + ["failure"] * 4 and result["run_status"] == "partial_failure"
    assert {(error["code"], error["path"], error["retryable"]) for error in result["errors"]} == {("invalid_root", None, False)}
    assert analyze_execution({}, services, analysis_id="analysis-01")["run_status"] == "failure"


def test_a_crash_says_nothing_about_the_machine(tmp_path, monkeypatch, caplog):
    def broken(_root):
        raise RuntimeError(f"{tmp_path}/secret")
    monkeypatch.setattr(execution, "detect_build", broken)
    result = _one(tmp_path, {"Dockerfile": DOCKER_UVICORN})
    assert [(error["code"], error["retryable"]) for error in result["errors"]] == [("analysis_failed", True)] and result["run_status"] == "failure"
    assert str(tmp_path) not in json.dumps(result) + caplog.text and "RuntimeError" in caplog.text


def test_the_result_holds_no_source_text(tmp_path):
    result = _one(tmp_path, {"package.json": '{"scripts": {"start": "node server.js"}}',
                             "server.js": "const pw = 'hunter2hunter2'; app.listen(process.env.PORT || 3000);\n"})
    assert "hunter2" not in json.dumps(result) and "listen" not in json.dumps(result)


def test_a_line_that_is_not_a_port_names_no_variable():
    assert port_sources("const x = process.env.X || 1;\napp.listen(3000);\n", "a.js", 1) == [None]
    assert port_sources("import os\nx = os.getenv('X', 1)\n", "a.py", 2) == [None]
