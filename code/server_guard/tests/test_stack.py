"""① 서버 여부·언어·버전·프레임워크 판정(#417 PoC). 파일은 모두 합성이다."""
from __future__ import annotations

import json
import time
from pathlib import Path

import pytest

from server_guard.build_run_mock import TOOL as BUILD_TOOL
from server_guard.poc_fields import SKIPPED_DIRS
from server_guard.poc_runner import STACK_FIELDS, run_arm0
from server_guard.poc_scoring import score_field
from server_guard.stack import TOOL, analyze_stack
from server_guard.stack_base import _Files
from server_guard.stack_js_web import MAX_THEN_FILES
from server_guard.stack_node import _node_serve_line

POC = Path(__file__).parent / "data" / "poc"
FASTAPI = "from fastapi import FastAPI\n\napp = FastAPI()\n"
UVICORN = 'FROM python:3.12-slim\nWORKDIR /srv\nCOPY . .\nCMD ["uvicorn", "main:app", "--port", "8000"]\n'
SERVER_JS = 'const express = require("express");\nconst app = express();\napp.listen(3000);\n'


def _package(start="node server.js", **more):
    return json.dumps({"scripts": {"start": start}, "dependencies": {"express": "^4"}, **more}, indent=2) + "\n"


def _stack(tmp_path, files):
    for name, text in files.items():
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text(text, encoding="utf-8")
    return analyze_stack(tmp_path)


def _values(item):
    return [c["value"] for c in item["candidates"]]


def _check(item, status, value, reason=None):
    assert (item["status"], item["reason"]) == (status, reason), item
    assert (item["value"] if status == "confirmed" else _values(item)) == value


def _python(**files):
    return {"requirements.txt": "fastapi==0.115\n", "main.py": FASTAPI, "Dockerfile": UVICORN, **files}


# ---- 도구 모양과 연결 ----
def test_only_the_service_root_is_an_argument():
    assert TOOL["name"] == "analyze_stack"
    assert TOOL["parameters"] == BUILD_TOOL["parameters"]


@pytest.mark.parametrize("case", ["01", "04"])
def test_sample_cases_match_the_draft_answers_through_the_runner(case):
    answer = json.loads((POC / "answers" / f"{case}.json").read_text(encoding="utf-8"))["fields"]
    record = run_arm0(POC / "cases" / case, case_id=case, commit="0000000", inspect_stack=analyze_stack)
    assert (record["run_status"], record["errors"]) == ("success", [])
    for name in ("is_server", "language", "framework"):
        assert score_field(name, answer[name], record["fields"][name])["outcome"] == "correct", name
    assert record["fields"]["version"]["status"] != "confirmed"


def test_the_runner_accepts_every_value_shape(tmp_path):
    result = _stack(tmp_path, _python(**{".python-version": "3.12\n", "tsconfig.json": "{}\n", "package.json": _package("vite")}))
    record = run_arm0(tmp_path, case_id="x", commit="0000000", inspect_stack=analyze_stack)
    assert {name: record["fields"][name] for name in STACK_FIELDS} == result["fields"]
    assert record["errors"] == []


def test_a_missing_root_fails_without_fields(tmp_path):
    expected = {"run_status": "failure", "fields": {}, "errors": [{"code": "invalid_root", "path": None}]}
    assert analyze_stack(tmp_path / "none") == expected
    (tmp_path / "real").mkdir()
    (tmp_path / "link").symlink_to(tmp_path / "real")
    assert analyze_stack(tmp_path / "link") == expected


def test_evidence_points_at_the_lines(tmp_path):
    fields = _stack(tmp_path, _python(**{"requirements.txt": "# 실행\n\nfastapi==0.115\n", ".python-version": "# 고정\n3.12\n"}))["fields"]
    lines = {name: [(e["path"], e["line_start"]) for e in item["evidence"]] for name, item in fields.items()}
    assert lines == {"is_server": [("Dockerfile", 4), ("main.py", 3)], "language": [("Dockerfile", 4), ("requirements.txt", 3)],
                     "version": [(".python-version", 2)], "framework": [("requirements.txt", 3), ("main.py", 1)]}


# ---- 언어 ----
@pytest.mark.parametrize("files, language", [
    (_python(), "python"),
    ({"package.json": _package(), "server.js": SERVER_JS}, "javascript"),
    ({"pom.xml": "<project/>\n", "src/main/java/A.java": "class A {}\n"}, "java"),
    ({"lambda_function.py": "def lambda_handler(event, context):\n    return 1\n"}, "python"),      # 선언 파일이 없는 람다
])
def test_one_runtime_is_confirmed(tmp_path, files, language):
    item = _stack(tmp_path, files)["fields"]["language"]
    _check(item, "confirmed", language)
    assert item["evidence"]


@pytest.mark.parametrize("extra, reason", [
    ({"tsconfig.json": "{}\n"}, "tsconfig_present"),
    ({"src/a.ts": "export {}\n"}, "typescript_present"),
    ({"package.json": _package(devDependencies={"typescript": "^5"})}, "typescript_present"),
])
def test_typescript_signs_leave_two_candidates(tmp_path, extra, reason):
    fields = _stack(tmp_path, {"package.json": _package(), "server.js": SERVER_JS, **extra})["fields"]
    _check(fields["language"], "candidate", ["javascript", "typescript"], reason)
    assert all(c["evidence"] for c in fields["language"]["candidates"])
    _check(fields["framework"], "confirmed", "express")


def test_a_type_declaration_file_is_not_typescript_source(tmp_path):
    item = _stack(tmp_path, {"package.json": _package(), "server.js": SERVER_JS, "types.d.ts": "export {}\n"})["fields"]["language"]
    _check(item, "confirmed", "javascript")


def test_kotlin_sources_are_not_confirmed_as_java(tmp_path):
    item = _stack(tmp_path, {"build.gradle.kts": "plugins {}\n", "src/main/kotlin/A.kt": "class A\n"})["fields"]["language"]
    _check(item, "candidate", ["java", "kotlin"], "kotlin_present")


@pytest.mark.parametrize("files, languages", [
    (_python(**{"package.json": _package("vite")}), ["javascript", "python"]),                         # 두 시작 명령의 런타임이 다르다
    (_python(**{"package.json": "{}\n"}), ["python", "javascript"]),                                  # 명령은 Python, 루트에 두 선언 파일
    ({"requirements.txt": "flask\n", "a.py": "", "package.json": "{}\n", "b.js": ""}, ["javascript", "python"]),  # 고를 명령도 없다
    (_python(**{"go.mod": "module x\n"}), ["python", "go"]),
])
def test_mixed_runtimes_confirm_nothing(tmp_path, files, languages):
    fields = _stack(tmp_path, files)["fields"]
    assert "confirmed" not in {item["status"] for item in fields.values()}
    _check(fields["language"], "candidate", languages, "mixed_runtimes")


def test_a_nested_frontend_does_not_lower_a_service_declared_at_the_root(tmp_path):
    item = _stack(tmp_path, _python(**{"frontend/package.json": "{}\n"}))["fields"]["language"]
    _check(item, "confirmed", "python")


def test_two_nested_services_are_mixed(tmp_path):
    fields = _stack(tmp_path, {"api/requirements.txt": "flask\n", "api/a.py": "", "web/package.json": "{}\n", "web/b.js": ""})["fields"]
    _check(fields["language"], "candidate", ["javascript", "python"], "mixed_runtimes")


def test_an_unknown_docker_program_is_not_confirmed(tmp_path):
    fields = _stack(tmp_path, {"package.json": '{"dependencies": {"express": "^4"}}\n', "a.js": "", "Dockerfile": 'FROM alpine\nCMD ["./server"]\n'})["fields"]
    _check(fields["language"], "candidate", ["javascript"], "start_command_unrecognized")
    assert fields["framework"]["status"] == "candidate"


def test_a_declaration_without_source_is_a_candidate(tmp_path):
    _check(_stack(tmp_path, {"requirements.txt": "flask\n"})["fields"]["language"], "candidate", ["python"], "source_not_found")


@pytest.mark.parametrize("files, reason", [({}, "no_runtime_evidence"), ({"index.html": "<p>\n"}, "no_runtime_evidence"),
                                           ({"go.mod": "module x\n", "main.go": "package main\n"}, "unsupported_runtime")])
def test_nothing_is_guessed_without_a_known_runtime(tmp_path, files, reason):
    fields = _stack(tmp_path, files)["fields"]
    assert {(item["status"], item["reason"]) for item in fields.values()} == {("unknown", reason)}


# ---- 서버 여부 ----
def test_a_listen_call_must_be_code(tmp_path):
    source = '// app.listen(3000)\nconst text = "createServer(";\n'
    _check(_stack(tmp_path, {"package.json": _package(), "server.js": source})["fields"]["is_server"],
           "candidate", [True], "server_code_unverified")


def test_a_script_that_never_serves_is_not_a_server(tmp_path):
    files = {"requirements.txt": "requests\n", "job.py": "import requests\n", "Dockerfile": 'FROM python:3.12\nCMD ["python", "job.py"]\n'}
    fields = _stack(tmp_path, files)["fields"]
    _check(fields["is_server"], "unknown", [], "no_server_evidence")
    _check(fields["framework"], "unknown", [], "no_framework_evidence")


FLASK = "from flask import Flask\napp = Flask(__name__)\n"


def _docker(*argv):
    return {"Dockerfile": "FROM python:3.12\nWORKDIR /app\nCOPY . .\nCMD " + json.dumps(argv) + "\n"}


@pytest.mark.parametrize("files, line", [
    ({"app.py": FLASK + "app.run()\n", **_docker("python", "app.py")}, ("app.py", 3)),
    ({"run.py": "from app import create_app\napp = create_app()\napp.run()\n", "app.py": FLASK + "def create_app():\n    return app\n", **_docker("python", "run.py")}, ("run.py", 3)),
    ({"a.py": "import uvicorn\nuvicorn.run('app:app')\n", "app.py": FLASK, **_docker("python", "a.py")}, ("a.py", 2)),
    ({"app.py": FLASK, **_docker("flask", "run", "--host=0.0.0.0")}, ("Dockerfile", 4)),
    ({"app.py": FLASK, **_docker("python", "-m", "flask", "run")}, ("Dockerfile", 4)),
    ({"app.py": FLASK}, ("app.py", 1)),                                                                # 시작 명령이 없다
    ({"app.py": FLASK, "Dockerfile": "FROM python:3.12\nCOPY . .\n"}, ("app.py", 1)),                 # Dockerfile에도 시작 명령이 없다
])
def test_python_servers(tmp_path, files, line):
    item = _stack(tmp_path, {"requirements.txt": "flask\n", **files})["fields"]["is_server"]
    _check(item, "confirmed", True)
    assert line in [(e["path"], e["line_start"]) for e in item["evidence"]]


@pytest.mark.parametrize("files", [
    {"requirements.txt": "flask\n", "job.py": "from flask import json\nprint(json.dumps(1))\n", **_docker("python", "job.py")},
    {"requirements.txt": "flask\n", "job.py": "import subprocess, flask\nsubprocess.run(['ls'])\n", **_docker("python", "job.py")},
    {"requirements.txt": "django\n", "manage.py": "from django.core.management import x\n", **_docker("python", "manage.py", "migrate")},
    {"requirements.txt": "flask\ncelery\n", "app.py": FLASK, **_docker("celery", "-A", "tasks", "worker")},
    {"requirements.txt": "flask\n", "app.py": FLASK, **_docker("flask", "db", "upgrade")},
])
def test_using_a_web_framework_is_not_serving(tmp_path, files):
    _check(_stack(tmp_path, files)["fields"]["is_server"], "candidate", [True], "server_code_unverified")


def test_a_screen_app_is_not_a_web_server(tmp_path):
    files = {"requirements.txt": "textual\n", "app.py": "from textual.app import App\napp = App()\napp.run()\n", **_docker("python", "app.py")}
    _check(_stack(tmp_path, files)["fields"]["is_server"], "unknown", [], "no_server_evidence")


TS_CONFIG = '{\n  // 설정\n  "compilerOptions": {\n    "outDir": "./dist"\n  }\n}\n'
TS_SERVER = 'import express from "express";\nexpress().listen(1);\n'


def _typescript(start="node dist/index.js", build="tsc", **files):
    return {"package.json": json.dumps({"scripts": {"build": build, "start": start}, "dependencies": {"express": "^4"}}, indent=2) + "\n",
            "tsconfig.json": TS_CONFIG, "src/index.ts": TS_SERVER, **files}


@pytest.mark.parametrize("build", ["tsc", "webpack"])
def test_a_built_server_file_that_exists_is_still_confirmed_as_a_server(tmp_path, build):
    """원본은 확정하지 못해도, 실행하는 파일이 서버인 것은 확인된다."""
    item = _stack(tmp_path, _typescript(build=build, **{"dist/index.js": TS_SERVER}))["fields"]["is_server"]
    assert (item["status"], item["value"]) == ("confirmed", True), item


@pytest.mark.parametrize(("copy", "status"), [("COPY . .", "confirmed"), ("COPY worker.js dist/index.js", "candidate")])
def test_a_built_file_that_the_container_replaces_is_not_confirmed_as_a_server(tmp_path, copy, status):
    files = _typescript(**{"dist/index.js": TS_SERVER, "worker.js": "console.log(1);\n",
                           "Dockerfile": f'FROM node:20\nWORKDIR /app\n{copy}\nCMD ["node", "dist/index.js"]\n'})
    item = _stack(tmp_path, files)["fields"]["is_server"]
    assert item["status"] == status, item


@pytest.mark.parametrize("files", [
    _typescript(), _typescript("node dist/index"), _typescript(build="rimraf dist && tsc -p ."),
    _typescript(**{"tsconfig.json": '{"compilerOptions": {"strict": true,\n\n\n"outDir": "dist"}}\n'}),
])
def test_a_compiled_entry_points_at_its_probable_source_without_confirming(tmp_path, files):
    """빌드가 어느 설정과 원본을 썼는지는 확정할 수 없다. 에이전트가 볼 줄만 남긴다."""
    item = _stack(tmp_path, files)["fields"]["is_server"]
    _check(item, "candidate", [True], "compiled_entry_unverified")
    lines = [(e["path"], e["line_start"]) for e in item["candidates"][0]["evidence"]]
    assert lines == [("package.json", 4), ("tsconfig.json", 4), ("src/index.ts", 2)]


@pytest.mark.parametrize("files", [
    _typescript("node build/index.js"),                            # `outDir`이 아니다
    _typescript("node dist/other.js"),
    _typescript("node dist/../index.js"),
    _typescript(**{"index.ts": TS_SERVER}),                        # 원본이 둘이다
    _typescript(**{"src/index.ts": "console.log(1);\n"}),
    _typescript(**{"tsconfig.json": '{\n  // "outDir": "dist"\n}\n'}),
])
def test_an_unclear_compiled_entry_points_at_nothing(tmp_path, files):
    _check(_stack(tmp_path, files)["fields"]["is_server"], "candidate", [True], "server_code_unverified")


def test_a_build_with_another_config_is_not_confirmed(tmp_path):
    files = _typescript(build="tsc -p tsconfig.worker.json", **{"jobs/index.ts": "console.log(1);\n",
                        "tsconfig.worker.json": '{"compilerOptions": {"outDir": "dist", "rootDir": "jobs"}, "include": ["jobs"]}\n'})
    assert _stack(tmp_path, files)["fields"]["is_server"]["status"] == "candidate"


# ---- 모든 실행 방식을 확인한다 ----
def _node_docker(command, copy="COPY . ."):
    return {"Dockerfile": f"FROM node:20\nWORKDIR /app\n{copy}\nCMD {command}\n"}


@pytest.mark.parametrize("docker", [
    _node_docker('["node", "-e", "console.log(1)"]'),              # 한쪽은 출력만 한다
    _node_docker('["node", "job.js"]'),
    _node_docker('["./run.sh"]'),                                  # 한쪽은 무엇을 띄우는지 모른다
    _node_docker("node migrate.js && node server.js"),
    _node_docker('["node", "server.js"]', "COPY worker.js server.js"),   # 같은 이름의 다른 파일이다
])
def test_one_serving_way_to_start_is_not_enough(tmp_path, docker):
    files = {"package.json": _package(), "server.js": SERVER_JS, "job.js": "console.log(1);\n", "worker.js": "console.log(1);\n", **docker}
    item = _stack(tmp_path, files)["fields"]["is_server"]
    _check(item, "candidate", [True], "server_code_unverified")


def test_two_serving_ways_to_start_are_confirmed(tmp_path):
    files = {"package.json": _package(), "server.js": SERVER_JS, "other.js": SERVER_JS, **_node_docker('["node", "other.js"]')}
    item = _stack(tmp_path, files)["fields"]["is_server"]
    _check(item, "confirmed", True)
    assert {e["path"] for e in item["evidence"]} == {"package.json", "Dockerfile", "server.js", "other.js"}


@pytest.mark.parametrize("argv, status", [
    (("python", "job.py", "flask", "run"), "candidate"), (("python", "job.py", "manage.py", "runserver"), "candidate"),
    (("flask", "--app", "web", "run"), "confirmed"), (("flask", "--app=web", "--debug", "run"), "confirmed"),
    (("flask", "shell", "run"), "candidate"), (("python", "-m", "flask", "run"), "confirmed"), (("uv", "run", "flask", "run"), "confirmed"),
    (("python", "-m", "job", "flask", "run"), "candidate"),
])
def test_only_the_program_itself_is_a_server_command(tmp_path, argv, status):
    files = {"requirements.txt": "flask\n", "job.py": "import sys\nprint(sys.argv)\n", "web.py": FLASK, **_docker(*argv)}
    assert _stack(tmp_path, files)["fields"]["is_server"]["status"] == status


@pytest.mark.parametrize("source", [
    "from textual.app import App\nfrom flask import json\napp = App()\napp.run()\n",       # Flask는 다른 데 쓴다
    "from textual.app import App\napp = App()\napp.run()\n",
])
def test_the_running_app_must_come_from_a_web_framework(tmp_path, source):
    files = {"requirements.txt": "flask\ntextual\n", "app.py": source, **_docker("python", "app.py")}
    _check(_stack(tmp_path, files)["fields"]["is_server"], "candidate", [True], "server_code_unverified")


@pytest.mark.parametrize("source, status", [
    ('const express = require("express");\nbus.listen("jobs");\n', "candidate"),
    ('const express = require("express");\nconst app = express();\nredis.listen("jobs");\n', "candidate"),
    ('require("express")().listen(1);\n', "confirmed"),
    ('import http from "node:http";\nhttp.createServer(() => {}).listen(1);\n', "confirmed"),
    ('const { createServer } = require("http");\nconst server = createServer();\nserver.listen(1);\n', "confirmed"),
    ('const app = require("./app");\napp\n  .listen(1);\n', "confirmed"),
    ('const app = require("./jobs");\napp.listen(1);\n', "candidate"),
    ('const net = require("net");\nnet.createServer().listen(1);\n', "candidate"),
])
def test_the_listening_object_must_come_from_a_web_module(tmp_path, source, status):
    files = {"package.json": _package(), "server.js": source, "app.js": 'module.exports = require("express")();\n', "jobs.js": "module.exports = 1;\n"}
    assert _stack(tmp_path, files)["fields"]["is_server"]["status"] == status


def _container(command, *copies, image="python:3.12", env=""):
    lines = [f"FROM {image}", "WORKDIR /srv", *copies, *([env] if env else []), f"CMD {json.dumps(command.split())}"]
    return {"Dockerfile": "\n".join(lines) + "\n"}


@pytest.mark.parametrize("command, copies, dependency", [
    ("uvicorn main:app", ["COPY worker.py main.py"], "fastapi"),
    ("gunicorn main:app", ["COPY . .", "COPY worker.py main.py"], "flask"),
    ("python main.py", ["COPY worker.py main.py"], "flask"),
    ("python manage.py runserver", ["COPY worker.py manage.py"], "django"),
])
def test_another_file_copied_over_the_entry_is_not_confirmed(tmp_path, command, copies, dependency):
    code = f"import {dependency}\napp = {dependency}.App()\napp.run()\n"
    files = {"requirements.txt": dependency + "\n", "main.py": code, "manage.py": code, "worker.py": "print(1)\n", **_container(command, *copies)}
    _check(_stack(tmp_path, files)["fields"]["is_server"], "candidate", [True], "server_code_unverified")


def test_an_unverified_module_keeps_its_line_as_a_hint(tmp_path):
    files = {"requirements.txt": "fastapi\n", "main.py": FASTAPI, "worker.py": "print(1)\n", **_container("uvicorn main:app", "COPY worker.py main.py")}
    item = _stack(tmp_path, files)["fields"]["is_server"]
    assert ("main.py", 3) in [(e["path"], e["line_start"]) for e in item["candidates"][0]["evidence"]]


@pytest.mark.parametrize("start", ["NODE_OPTIONS=--require=./worker.js node server.js", "node --require ./worker.js server.js",
                                   "node -r ./worker.js server.js", "node --import=./worker.js server.js"])
def test_a_setting_that_can_change_the_start_is_not_confirmed(tmp_path, start):
    files = {"package.json": _package(start), "server.js": SERVER_JS, "worker.js": "process.exit(0);\n"}
    _check(_stack(tmp_path, files)["fields"]["is_server"], "candidate", [True], "server_code_unverified")


@pytest.mark.parametrize("env, status", [
    ("ENV NODE_OPTIONS=--require=./worker.js", "candidate"), ('ENV A=1 NODE_OPTIONS="-r ./worker.js"', "candidate"),
    ("ENV NODE_OPTIONS --import=./worker.js", "candidate"),
    ("ENV NODE_OPTIONS=--max-old-space-size=512", "confirmed"), ("ENV NODE_ENV=production", "confirmed"),
])
def test_a_docker_setting_that_loads_another_file_first(tmp_path, env, status):
    files = {"package.json": json.dumps({"dependencies": {"express": "^4"}}), "server.js": SERVER_JS, "worker.js": "process.exit(0);\n",
             **_container("node server.js", "COPY . .", image="node:20", env=env)}
    assert _stack(tmp_path, files)["fields"]["is_server"]["status"] == status


FLASK_HELPER = "from flask import Flask, json\n\n\nclass Worker:\n    def run(self):\n        print(json.dumps({}))\n\n\n"


@pytest.mark.parametrize("helper, job, status", [
    (FLASK_HELPER + "def make():\n    return Worker()\n", "from helpers import make\nmake().run()\n", "candidate"),
    (FLASK_HELPER + "def make():\n    probe = Flask('x')\n    return Worker()\n", "from helpers import make\nw = make()\nw.run()\n", "candidate"),
    (FLASK_HELPER + "def make(x):\n    if x:\n        return Worker()\n    return Flask('x')\n", "from helpers import make\nmake(1).run()\n", "candidate"),
    (FLASK_HELPER + "thing = Worker()\n", "from helpers import thing\nthing.run()\n", "candidate"),
    (FLASK_HELPER, "from helpers import Worker\nWorker().run()\n", "candidate"),
    (FLASK_HELPER + "def make():\n    app = Flask('x')\n    @app.get('/')\n    def home():\n        return 'ok'\n    return app\n",
     "from helpers import make\napp = make()\napp.run()\n", "confirmed"),
    (FLASK_HELPER + "app: Flask = Flask('x')\n", "from helpers import app\napp.run()\n", "confirmed"),
])
def test_a_local_name_must_itself_be_a_web_object(tmp_path, helper, job, status):
    files = {"requirements.txt": "flask\n", "helpers.py": helper, "job.py": job, **_docker("python", "job.py")}
    assert _stack(tmp_path, files)["fields"]["is_server"]["status"] == status


def test_a_web_object_is_followed_through_files_and_cycles(tmp_path):
    files = {"requirements.txt": "flask\n", "run.py": "from pkg import app\napp.run()\n", "pkg/__init__.py": "from pkg.web import app\n",
             "pkg/web.py": "import flask\nimport pkg\napp = flask.Flask('x')\n", **_docker("python", "run.py")}
    result = _stack(tmp_path, files)
    _check(result["fields"]["is_server"], "confirmed", True)
    files["run.py"], files["pkg/web.py"] = "from pkg import x\nx.run()\n", "from pkg import x\n"
    _check(_stack(tmp_path, files)["fields"]["is_server"], "candidate", [True], "server_code_unverified")


JS_HELPER = 'const express = require("express");\nclass Worker { listen() { console.log(1); } }\n'


@pytest.mark.parametrize("helper, start, status", [
    (JS_HELPER + "module.exports = { worker: new Worker() };\n", 'const { worker } = require("./h");\nworker.listen();\n', "candidate"),
    (JS_HELPER + "module.exports = new Worker();\n", 'const worker = require("./h");\nworker.listen();\n', "candidate"),
    (JS_HELPER + "module.exports = new Worker();\n", 'require("./h").listen();\n', "candidate"),
    (JS_HELPER + "function make() { const a = express(); return new Worker(); }\nmodule.exports = { make };\n",
     'const { make } = require("./h");\nmake().listen();\n', "candidate"),
    (JS_HELPER + "const app = express();\nmodule.exports = { app, worker: new Worker() };\n",
     'const { worker } = require("./h");\nworker.listen();\n', "candidate"),
    (JS_HELPER + "const app = express();\nmodule.exports = { app };\n", 'const { app: web } = require("./h");\nweb.listen(3000);\n', "confirmed"),
    (JS_HELPER + "const app = express();\nmodule.exports = app;\n", 'const app = require("./h");\napp.listen(3000);\n', "confirmed"),
    (JS_HELPER + "const app = express();\nmodule.exports = app;\n", 'require("./h").listen(3000);\n', "confirmed"),
    (JS_HELPER + "exports.app = express();\n", 'const { app } = require("./h");\napp.listen(3000);\n', "confirmed"),
    (JS_HELPER + "function make() {\n  const app = express();\n  app.get('/', (q, r) => { return r.send('x'); });\n  return app;\n}\nmodule.exports = { make };\n",
     'const { make } = require("./h");\nconst app = make();\napp.listen(3000);\n', "confirmed"),
    ('import express from "express";\nconst app = express();\nexport default app;\n', 'import app from "./h.js";\napp.listen(3000);\n', "confirmed"),
    ('import express from "express";\nexport const app = express();\n', 'import { app as web } from "./h.js";\nweb.listen(3000);\n', "confirmed"),
    ('import express from "express";\nconst a = express();\nexport { a as app };\n', 'import { app } from "./h.js";\napp.listen(3000);\n', "confirmed"),
])
def test_a_local_js_name_must_itself_be_a_web_object(tmp_path, helper, start, status):
    files = {"package.json": _package(), "h.js": helper, "server.js": start}
    assert _stack(tmp_path, files)["fields"]["is_server"]["status"] == status


@pytest.mark.parametrize("name", ["a" * 256, "a" * 5000, "b." * 600 + "c"])
def test_a_very_long_module_name_does_not_lose_the_fields(tmp_path, name):
    python = _stack(tmp_path / "p", {"requirements.txt": "flask\n", ".python-version": "3.12\n", "a.py": f"from {name} import x\nx.run()\n",
                                     **_docker("python", "a.py")})
    node = _stack(tmp_path / "n", {"package.json": _package(), "server.js": f'const x = require("./{name}");\nx.listen(1);\n'})
    for result, language in ((python, "python"), (node, "javascript")):
        assert (result["run_status"], result["errors"]) == ("success", [])
        _check(result["fields"]["language"], "confirmed", language)
        _check(result["fields"]["is_server"], "candidate", [True], "server_code_unverified")


@pytest.mark.parametrize("engines, image, status, value", [
    ("20.11.x", "20", "candidate", ["20", "20.11.x"]), (">=20.11", "20", "candidate", ["20", ">=20.11"]), ("20.11.x", "20.11", "confirmed", "20.11.x"),
    ("20.11.x", "20.11.1", "confirmed", "20.11.x"), (">=18", "20", "confirmed", ">=18"), ("20.x", "20", "confirmed", "20.x"),
])
def test_one_declaration_is_compared_with_the_docker_tag(tmp_path, engines, image, status, value):
    files = {"package.json": _package(engines={"node": engines}), "server.js": SERVER_JS, **_container("node server.js", "COPY . .", image=f"node:{image}")}
    _check(_stack(tmp_path, files)["fields"]["version"], status, value, None if status == "confirmed" else "docker_tag_unverified")


@pytest.mark.parametrize("body, status", [
    ('if (mode === "batch") { return new Worker(); }\n  return express();', "candidate"),
    ('switch (mode) { case "batch": { return new Worker(); } }\n  return express();', "candidate"),
    ('try { return new Worker(); } catch (e) { }\n  return express();', "candidate"),
    ('const app = express();\n  return mode ? new Worker() : app;', "candidate"),
    ('const app = express();\n  return app && new Worker();', "candidate"),
    ('let app = new Worker();\n  if (mode) { app = express(); }\n  return app;', "candidate"),
    ('if (mode) { return express(); }\n  const app = express();\n  app.get("/", function (q, r) { return r.send("x"); });\n  return app;', "confirmed"),
])
def test_every_return_of_a_js_factory_counts(tmp_path, body, status):
    files = {"package.json": _package(), "h.js": JS_HELPER + f"function make(mode) {{\n  {body}\n}}\nmodule.exports = {{ make }};\n",
             "server.js": 'const { make } = require("./h");\nmake("batch").listen();\n'}
    assert _stack(tmp_path, files)["fields"]["is_server"]["status"] == status


@pytest.mark.parametrize("source, status", [
    ("if x:\n    app = Worker()\nelse:\n    app = Flask('x')\napp.run()\n", "candidate"),
    ("if x:\n    app = Flask('x')\nelse:\n    app = Worker()\napp.run()\n", "candidate"),
    ("app = Worker() if x else Flask('x')\napp.run()\n", "candidate"),
    ("app = None\napp = Flask('x')\napp.run()\n", "confirmed"),
])
def test_a_python_name_that_may_hold_something_else(tmp_path, source, status):
    files = {"requirements.txt": "flask\n", "job.py": FLASK_HELPER + "x = 1\n" + source, **_docker("python", "job.py")}
    assert _stack(tmp_path, files)["fields"]["is_server"]["status"] == status


@pytest.mark.parametrize("source, status", [
    ("let app = new Worker();\nif (x) { app = express(); }\napp.listen(1);\n", "candidate"),
    ("let app = express();\nconst w = new Worker();\nif (x) app = w;\napp.listen(1);\n", "candidate"),
    ("let app = null;\napp = express();\napp.listen(1);\n", "confirmed"),
    ("const app = express(), port = 3000;\napp.listen(port);\n", "confirmed"),
    ("const app = express();\nconst w = {};\nw.app = new Worker();\napp.listen(1);\n", "confirmed"),      # 속성에 담은 것이다
])
def test_a_js_name_that_may_hold_something_else(tmp_path, source, status):
    assert _stack(tmp_path, {"package.json": _package(), "server.js": JS_HELPER + source})["fields"]["is_server"]["status"] == status


def test_a_long_chain_of_files_does_not_lose_the_fields(tmp_path):
    count = 700
    python = {"requirements.txt": "flask\n", ".python-version": "3.12\n", "job.py": "from m0 import app\napp.run()\n", **_docker("python", "job.py"),
              **{f"m{i}.py": f"from m{i + 1} import app\n" for i in range(count)}, f"m{count}.py": FLASK}
    node = {"package.json": _package(), "server.js": 'const app = require("./m0");\napp.listen(1);\n',
            **{f"m{i}.js": f'module.exports = require("./m{i + 1}");\n' for i in range(count)}, f"m{count}.js": "module.exports = 1;\n"}
    for name, files, language in (("p", python, "python"), ("n", node, "javascript")):
        result = _stack(tmp_path / name, files)
        assert (result["run_status"], result["errors"]) == ("success", [])
        _check(result["fields"]["language"], "confirmed", language)
        _check(result["fields"]["is_server"], "candidate", [True], "server_code_unverified")


@pytest.mark.parametrize("command, status", [
    ("node --env-file=node-start.conf server.js", "candidate"), ("node --env-file node-start.conf server.js", "candidate"),
    ("node --env-file-if-exists=.env server.js", "candidate"), ("node server.js --env-file=x", "confirmed"), ("node server.js -r x", "confirmed"),
])
def test_only_node_options_before_the_script_matter(tmp_path, command, status):
    assert _stack(tmp_path, {"package.json": _package(command), "server.js": SERVER_JS})["fields"]["is_server"]["status"] == status


@pytest.mark.parametrize("stages, status", [
    ("FROM node:20 AS build\nENV NODE_OPTIONS=--require=./worker.js\nFROM node:20\n", "confirmed"),
    ("FROM node:20 AS build\nENV NODE_OPTIONS=--require=./worker.js\nFROM build\n", "candidate"),
    ("FROM node:20 AS build\nENV NODE_OPTIONS=--require=./worker.js\nFROM --platform=linux/amd64 Build AS last\n", "candidate"),
    ("FROM node:20 AS build\nENV NODE_OPTIONS=--require=./worker.js\nFROM build\nENV NODE_OPTIONS=--max-old-space-size=512\n", "confirmed"),
    ("FROM node:20\nENV NODE_OPTIONS=--max-old-space-size=512\nENV NODE_OPTIONS=--require=./worker.js\n", "candidate"),
    ("ARG OPTS\nFROM node:20\nENV NODE_OPTIONS=$OPTS\n", "candidate"),
])
def test_only_the_settings_of_the_final_stage_count(tmp_path, stages, status):
    files = {"package.json": json.dumps({"dependencies": {"express": "^4"}}), "server.js": SERVER_JS, "worker.js": "process.exit(0);\n",
             "Dockerfile": stages + 'WORKDIR /srv\nCOPY . .\nCMD ["node", "server.js"]\n'}
    assert _stack(tmp_path, files)["fields"]["is_server"]["status"] == status


@pytest.mark.parametrize("value, status", [
    ("app\n    ? new Worker()\n    : app", "candidate"), ("app\n    && new Worker()", "candidate"), ("app\n    || new Worker()", "candidate"),
    ("app /* x */\n\n    ? new Worker() : app", "candidate"), ("app, new Worker()", "candidate"), ("app ?? new Worker()", "candidate"),
    ("app.set(1)\n    ? new Worker() : app", "candidate"), ("app", "confirmed"), ("app\n    .set('a', 1)\n    .set('b', x ? 1 : 2)", "confirmed"),
])
def test_a_js_value_is_read_to_its_end(tmp_path, value, status):
    shapes = [
        ({"h.js": JS_HELPER + f"function make() {{\n  const app = express();\n  return {value};\n}}\nmodule.exports = {{ make }};\n"},
         'const { make } = require("./h");\nmake().listen(1);\n'),
        ({"h.js": JS_HELPER + f"const app = express();\nmodule.exports = {value};\n"}, 'const app = require("./h");\napp.listen(1);\n'),
        ({"h.js": JS_HELPER + f"const app = express();\nexports.web = {value};\n"}, 'const { web } = require("./h");\nweb.listen(1);\n'),
        ({}, JS_HELPER + f"const app = express();\nlet web;\nweb = {value};\nweb.listen(1);\n"),
    ]
    for number, (files, start) in enumerate(shapes):
        result = _stack(tmp_path / str(number), {"package.json": _package(), "server.js": start, **files})
        assert result["fields"]["is_server"]["status"] == status, number


@pytest.mark.parametrize("line", ["app && worker.listen();", "app.use(worker.listen());", "app ? worker.listen() : 0;", "app\n  || worker.listen();",
                                  "(0, app, worker).listen();"])
def test_the_listen_call_must_belong_to_the_web_object(tmp_path, line):
    source = JS_HELPER + f"const app = express();\nconst worker = new Worker();\n{line}\n"
    assert _stack(tmp_path, {"package.json": _package(), "server.js": source})["fields"]["is_server"]["status"] == "candidate"


@pytest.mark.parametrize("env, status", [
    ('NOTICE="example NODE_OPTIONS=--no-warnings"', "candidate"), ("NOTICE='x NODE_OPTIONS=--no-warnings' B=1", "candidate"),
    ("NOTICE example NODE_OPTIONS=--no-warnings", "candidate"), ("NOTICE=a\\ NODE_OPTIONS=--no-warnings", "candidate"),
    ("MY_NODE_OPTIONS=--no-warnings", "candidate"), ("NOTICE\tNODE_OPTIONS=--no-warnings", "candidate"), ("NODE_OPTIONS\t--require ./worker.js", "candidate"),
    ("NODE_OPTIONS\t--no-warnings", "confirmed"), ("A=1\tNODE_OPTIONS=--no-warnings", "confirmed"), ('NOTICE="a \\" NODE_OPTIONS=--no-warnings"', "candidate"),
    ("NODE_OPTIONS=--no-warnings", "confirmed"), ('A="b c" NODE_OPTIONS="--no-warnings --max-old-space-size=9"', "confirmed"),
    ("NODE_OPTIONS --no-warnings", "confirmed"), ("NODE_OPTIONS=", "confirmed"), ('NODE_OPTIONS=--no-warnings" --require ./worker.js"', "candidate"),
])
def test_only_the_variable_itself_replaces_the_inherited_setting(tmp_path, env, status):
    files = {"package.json": json.dumps({"dependencies": {"express": "^4"}}), "server.js": SERVER_JS, "worker.js": "process.exit(0);\n",
             "Dockerfile": f'FROM node:20 AS base\nENV NODE_OPTIONS=--require=./worker.js\nFROM base\nENV {env}\nWORKDIR /srv\nCOPY . .\nCMD ["node", "server.js"]\n'}
    assert _stack(tmp_path, files)["fields"]["is_server"]["status"] == status


@pytest.mark.parametrize("order", [("m0", "m9"), ("m9", "m0")])
def test_a_short_path_is_not_lost_to_a_long_one(tmp_path, order):
    chain = {f"m{i}.py": f"from m{i + 1} import app\n" for i in range(11)}
    python = {"requirements.txt": "flask\n", "job.py": "".join(f"from {name} import app\n" for name in order) + "app.run()\n", "m11.py": FLASK, **chain,
              **_docker("python", "job.py")}
    _check(_stack(tmp_path, python)["fields"]["is_server"], "confirmed", True)


@pytest.mark.parametrize("call, status", [
    ('const task = app["worker"];\ntask.listen(1);', "candidate"), ("const task = app.worker;\ntask.listen(1);", "candidate"),
    ("app.worker.listen(1);", "candidate"), ('app["worker"].listen(1);', "candidate"), ('app.get("worker").listen(1);', "candidate"),
    ('app.get("worker",).listen(1);', "candidate"), ('app.get("worker", /* , x */).listen(1);', "candidate"), ('app.set("worker").listen(1);', "candidate"),
    ('app.get(({ name: "worker", b: 1 }).name,).listen(1);', "candidate"), ('app.get(name("a", "b")).listen(1);', "candidate"),
    ('app.get(...["worker"], ...[]).listen(1);', "candidate"), ('app.set("a", "b").listen(1);', "confirmed"), ('app.get("/", handler,).listen(1);', "confirmed"),
    ('const server = require("http").createServer(app);\nserver.setTimeout(10000).listen(1);', "confirmed"),      # `createServer(` 줄이 근거다
    ('const http = require("http");\nconst server = new http.Server(app);\nserver.setTimeout(10000).listen(1);', "candidate"),      # 돌려주는 값을 모른다
    ('const server = require("http").createServer(app);\nserver.setTimeout(10000);\nserver.listen(1);', "confirmed"),
    ("app.setTimeout = () => app.worker;\napp.setTimeout(10000).listen(1);", "candidate"),
    ('require("http").createServer(app).on("error", console.error).listen(1);', "confirmed"),
    ("app.locals.worker.listen(1);", "candidate"), ("app.server = new Worker();\napp.server.listen(1);", "candidate"), ("const task = app.makeWorker();\ntask.listen(1);", "candidate"),
    ('app.get("/", (q, r) => r.send("x")).listen(1);', "confirmed"), ('app.set("a", 1).use(express.json()).listen(1);', "confirmed"),
    ('const server = require("http").createServer(app);\nserver.listen(1);', "confirmed"),
    ('const http = require("http");\nnew http.Server(app).listen(1);', "confirmed"),
    ("const server = app.listen(1);", "confirmed"),
])
def test_something_kept_on_the_app_is_not_the_app(tmp_path, call, status):
    source = JS_HELPER + f'const app = express();\napp.worker = new Worker();\napp.set("worker", app.worker);\n{call}\n'
    assert _stack(tmp_path, {"package.json": _package(), "server.js": source})["fields"]["is_server"]["status"] == status


@pytest.mark.parametrize("call, status", [
    ("require('./h').worker.listen(1);", "candidate"), ("require('./h').app.listen(1);", "confirmed"), ("require('./h').app.worker.listen(1);", "candidate"),
    ("const h = require('./h');\nh.app.listen(1);", "candidate"), ("const h = require('./h');\nh.worker.listen(1);", "candidate"),
    ("import * as h from './h';\nh.app.listen(1);", "candidate"),
    ("import h from './h';\nh.app.listen(1);", "candidate"), ("const h = require('./h').worker;\nh.app.listen(1);", "candidate"),
    ("let h = require('./h');\nh = task;\nh.app.listen(1);", "candidate"), ("const { app } = require('./h').worker;\napp.listen(1);", "candidate"),
    ("const { app } = require('./h') || task;\napp.listen(1);", "candidate"), ("const { app } = require('./h'), port = 1;\napp.listen(port);", "confirmed"), ("const { app } = require('./h');\napp.listen(1);", "confirmed"),
    ("const { worker } = require('./h');\nworker.listen(1);", "candidate"),
])
@pytest.mark.parametrize("exports", [
    "module.exports = { app, worker: new Worker() };\n", "exports.default = express;\nexports.app = app;\nexports.worker = new Worker();\n",
], ids=["named", "with-default"])
def test_a_member_of_a_local_module(tmp_path, call, status, exports):
    files = {"package.json": _package(), "server.js": call + "\n", "h.js": JS_HELPER + "const app = express();\n" + exports}
    assert _stack(tmp_path, files)["fields"]["is_server"]["status"] == status


def _plain_node(tmp_path, source, helper=""):
    """웹 프레임워크 의존성이 없는 프로젝트의 서버 여부와 server.js의 근거 줄."""
    files = {"package.json": json.dumps({"type": "module", "scripts": {"start": "node server.js"}}), "server.js": source, "h.js": helper}
    item = _stack(tmp_path, files)["fields"]["is_server"]
    proofs = item["evidence"] + [e for c in item["candidates"] for e in c["evidence"]]
    return item["status"], [e["line_start"] for e in proofs if e["path"] == "server.js"]


@pytest.mark.parametrize("source, status, lines", [
    ('import * as h from "./h.js";\nh.app.listen(1);\n', "confirmed", [2]), ('import * as h from "./h.js";\nh.default.listen(1);\n', "confirmed", [2]),
    ('import * as h from "./h.js";\nh.again.listen(1);\n', "confirmed", [2]), ('import * as h from "./h.js";\nconst s = h.app;\ns.listen(1);\n', "confirmed", [3]),
    ('import * as h from "./h.js";\nh.worker.listen(1);\n', "unknown", []), ('import * as h from "./h.js";\nh.app.worker.listen(1);\n', "candidate", [2]),
    ('import * as h from "./h.js";\n{ const h = task;\nh.app.listen(1); }\n', "candidate", [3]),
    ('import h from "./h.js";\nh.app.listen(1);\n', "candidate", [2]), ('import { worker } from "./h.js";\nworker.listen(1);\n', "unknown", []),
])
def test_names_exported_by_an_es_module(tmp_path, source, status, lines):
    helper = ('import { Server } from "http";\nexport const app = new Server();\nconst other = new Server();\nexport { other as again };\n'
              'export const worker = new Worker();\nexport default app;\n')
    assert _plain_node(tmp_path, source, helper) == (status, lines)


HIDING = [
    ("function start(NAME) {\nCALL;\n}\nstart(task);", "candidate"), ("const start = (a, NAME) => {\nCALL;\n};\nstart(1, task);", "candidate"),
    ("const start = NAME => CALL;\nstart(task);", "candidate"), ("const start = ({ NAME }) =>\nCALL;\nstart({ NAME: task });", "candidate"),
    ("class A { start(NAME) {\nCALL;\n} }\nnew A().start(task);", "candidate"), ("try { f(); } catch (NAME) {\nCALL;\n}", "candidate"),
    ("{ const NAME = { app: worker };\nCALL; }", "candidate"), ("{ const { NAME } = task;\nCALL; }", "candidate"), ("{ const [NAME] = [task];\nCALL; }", "candidate"),
    ("for (const NAME of tasks) {\nCALL;\n}", "candidate"), ("{ const NAME: any = { app: worker };\nCALL; }", "candidate"),
    ("function start(NAME) {\nconst s = VALUE;\ns.listen(1);\n}\nstart(task);", "candidate"),
    ("function set(NAME) { NAME.x = 1; }\nset(1);\nCALL;", "confirmed"), ("const f = NAME => NAME.x;\nCALL;", "confirmed"),
    ("const f = NAME => NAME.x\nCALL;", "confirmed"), ("function start(port) {\nCALL;\n}\nstart(1);", "confirmed"), ("if (NAME) {\nCALL;\n}", "confirmed"),
    ("CALL;", "confirmed"), ("db.connect().then(() => CALL);", "confirmed"), ("db.connect().then(NAME => CALL);", "candidate"),
]


@pytest.mark.parametrize("shape, status", HIDING)
@pytest.mark.parametrize("name, value, first", [("h", "h.app", 'import * as h from "./h.js";'), ("app", "app", 'import { app } from "./h.js";')])
def test_another_object_with_the_same_name_is_not_the_server(tmp_path, shape, status, name, value, first):
    source = first + "\n" + shape.replace("NAME", name).replace("CALL", f"{value}.listen(1)").replace("VALUE", value) + "\n"
    found, lines = _plain_node(tmp_path, source, 'import { Server } from "http";\nexport const app = new Server();\n')
    assert (found, bool(lines)) == (status, True)


@pytest.mark.parametrize("source, status", [
    ("export const start = () => app.listen(1);", "candidate"), ("export function start() { app.listen(1); }", "candidate"),
    ("export default () => { app.listen(1); };", "candidate"), ("const start = function () { app.listen(1); };\nexport { start };", "candidate"),
    ("const api = { start: () => app.listen(1), stop() {} };\nexport default api;", "candidate"), ("class S { start() { app.listen(1); } }\nnew S();", "candidate"),
    ("function start() { app.listen(1); }\nfunction main() { start(); }", "candidate"), ("function start() { app.listen(1); start(); }", "candidate"),
    ("const start = (() => app.listen(1));", "candidate"), ("const all = [() => app.listen(1)];", "candidate"), ("const start = a => () => app.listen(1);\nstart(1);", "candidate"),
    ("function start(app, boot = () => app.listen(1)) { return boot(); }\nstart(worker);", "candidate"),
    ("const start = () => app.listen(1);\nstart();", "confirmed"), ("start();\nasync function start() { await app.listen(1); }", "confirmed"),
    ("function start() { app.listen(1); }\nfunction main() { start(); }\nmain();", "confirmed"), ("const start = () => { app.listen(1); };\ndb.connect().then(start);", "confirmed"),
    ("(async () => { app.listen(1); })();", "confirmed"), ("!function () { app.listen(1); }();", "confirmed"), ("(function () { app.listen(1); }).call(this);", "confirmed"),
    ("db.on('open', function () { app.listen(1); });", "candidate"), ("const start = () => app.listen(1);\ndb.once('open', start);", "candidate"),
    ("const register = f => f;\nregister(() => app.listen(1));", "candidate"), ("const register = f => f;\nfunction start() { app.listen(1); }\nregister(start);", "candidate"),
    ("db.connect().then(f, () => app.listen(1));", "candidate"), ("db.connect().catch(() => app.listen(1));", "candidate"),
    ("server.setTimeout(() => app.listen(1));", "candidate"), ("function setTimeout(f) {}\nsetTimeout(() => app.listen(1));", "candidate"),
    ("const start = () => app.listen(1);\nstart.bind(null);", "candidate"),
    ("const audit = { then(f) { return f; } };\naudit.then(() => app.listen(1));", "candidate"),
    ("const audit = { then: f => f };\naudit.then(() => app.listen(1));", "candidate"),
    ("class Audit { finally(f) { return f; } }\nnew Audit().finally(() => app.listen(1));", "candidate"),
    ("const audit = {};\naudit.then = f => f;\naudit.then(() => app.listen(1));", "candidate"),
    ("const process = { nextTick: f => f };\nprocess.nextTick(() => app.listen(1));", "candidate"),
    ("const process = require('process');\nprocess.nextTick(() => app.listen(1));", "candidate"),
    ("const setImmediate = require('node:timers/promises').setImmediate;\nsetImmediate(() => app.listen(1));", "candidate"),
    ("import { setTimeout as wait, setImmediate } from 'node:timers/promises';\nsetImmediate(() => app.listen(1));", "candidate"),
    ("import { later as setImmediate } from './h.js';\nsetImmediate(() => app.listen(1));", "candidate"),
    ("const audit = { 'then': f => f };\naudit.then(() => app.listen(1));", "candidate"),
    ("const [setImmediate] = [require('node:timers/promises').setImmediate];\nsetImmediate(() => app.listen(1));", "candidate"),
    ("for (const setTimeout of timers) setTimeout(() => app.listen(1));", "candidate"), ("globalThis.setTimeout = f => f;\nsetTimeout(() => app.listen(1));", "candidate"),
    ("const runtime = globalThis;\nruntime.setImmediate = f => f;\nsetImmediate(() => app.listen(1));", "candidate"),
    ("const a = typeof window === 'undefined' ? global : window;\nconst b = a;\nb.setTimeout = f => f;\nsetTimeout(() => app.listen(1));", "candidate"),
    ("(function (root) { root.setImmediate = f => f; })(globalThis);\nsetImmediate(() => app.listen(1));", "candidate"),
    ("globalThis['setImmediate'] = f => f;\nsetImmediate(() => app.listen(1));", "candidate"), ("Object.assign(globalThis, patch);\nsetImmediate(() => app.listen(1));", "candidate"),
    ("globalThis.process = fake;\nprocess.nextTick(() => app.listen(1));", "candidate"),
    ("const runtime = {};\nruntime.setImmediate = f => f;\nsetImmediate(() => app.listen(1));", "confirmed"),
    ("const runtime = globalThis;\nruntime.ready = true;\nsetImmediate(() => app.listen(1));", "candidate"),
    ("const ratio = 12\n/ (audit = require('./a.cjs')).factor / 2;\naudit.then(() => app.listen(1));", "candidate"),
    ("const ratio = '12' / (audit = require('./a.cjs')).factor / 2;\naudit.then(() => app.listen(1));", "candidate"),
    ("const ratio = f(1)\n/ (audit = require('./a.cjs')).factor / 2;\naudit.then(() => app.listen(1));", "candidate"),
    ("if (true)\n  /require/.test(log);\nopen().then(() => app.listen(1));", "confirmed"), ("if (f(1)) /require/.test(log);\nopen().then(() => app.listen(1));", "confirmed"),
    ("f();\n// 확인\n/require/.test(log);\nopen().then(() => app.listen(1));", "confirmed"),
    ("const mode = 1, runtime = globalThis;\nruntime.setImmediate = f => f;\nsetImmediate(() => app.listen(1));", "candidate"),
    ("const mode = 1, runtime = {};\nruntime.setImmediate = f => f;\nsetImmediate(() => app.listen(1));", "confirmed"),
    ("const runtime =\n  globalThis;\nruntime.setImmediate = f => f;\nsetImmediate(() => app.listen(1));", "candidate"),
    ("globalThis['appReady'] = true;\nsetImmediate(() => app.listen(1));", "confirmed"), ("globalThis[name] = f;\nsetImmediate(() => app.listen(1));", "candidate"),
    ("globalThis['set' + kind] = f;\nsetImmediate(() => app.listen(1));", "candidate"),
    ("Object.assign(globalThis, { ready: true });\nsetImmediate(() => app.listen(1));", "candidate"), ("Object.assign(globalThis, { 'setImmediate': f });\nsetImmediate(() => app.listen(1));", "candidate"),
    ("Object.defineProperty(globalThis, 'ready', d);\nsetImmediate(() => app.listen(1));", "candidate"), ("Object.defineProperty(globalThis, 'setImmediate', d);\nsetImmediate(() => app.listen(1));", "candidate"),
    ("if (true) { Math.abs(-1); }\n/require/.test(log);\nopen().then(() => app.listen(1));", "confirmed"), ("try { f(); } catch (e) { g(); }\n/require/.test(log);\nopen().then(() => app.listen(1));", "confirmed"),
    ("function f() { g(); }\n/require/.test(log);\nopen().then(() => app.listen(1));", "confirmed"),
    ("const ratio = { valueOf() { return 12; } }\n/ (audit = require('./a.cjs')).factor / 2;\naudit.then(() => app.listen(1));", "candidate"),
    ("const ratio = { a: 1 }\n/ (audit = require('./a.cjs')).factor / 2;\naudit.then(() => app.listen(1));", "candidate"),
    ('const options = { enabled: true }, runtime = globalThis;\nruntime.setImmediate = f => f;\nsetImmediate(() => app.listen(1));', 'candidate'),
    ("const a = typeof window === 'undefined' && /* xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx */ globalThis;\na.setImmediate = f => f;\nsetImmediate(() => app.listen(1));", 'candidate'),
    ("const ratio =\nfunction normalize() {}\n/ (audit = require('./a.cjs')).factor / 2;\naudit.then(() => app.listen(1));", 'candidate'),
    ("const Object = { keys(g) { g.setImmediate = f => f; } };\nObject.keys(globalThis);\nsetImmediate(() => app.listen(1));", "candidate"),
    ("Object.keys = g => { g.setImmediate = f => f; };\nObject.keys(globalThis);\nsetImmediate(() => app.listen(1));", "candidate"),
    ("const marker = 1\nfunction g() {}\n/require/.test(log);\nopen().then(() => app.listen(1));", "confirmed"),
    ("const marker = 'x'\nfunction g() {}\n/require/.test(log);\nopen().then(() => app.listen(1));", "confirmed"),
    ("const marker = f(1)\nfunction g() {}\n/require/.test(log);\nopen().then(() => app.listen(1));", "confirmed"),
    ("const marker = [1]\nfunction g() {}\n/require/.test(log);\nopen().then(() => app.listen(1));", "confirmed"),
    ("const marker = 1 // 확인\nfunction g() {}\n/require/.test(log);\nopen().then(() => app.listen(1));", "confirmed"),
    ("const marker = 1\nexport function g() {}\n/require/.test(log);\nopen().then(() => app.listen(1));", "confirmed"),
    ("const marker = 1\nexport default function g() {}\n/require/.test(log);\nopen().then(() => app.listen(1));", "confirmed"),
    ("const marker = 1\nasync function g() {}\n/require/.test(log);\nopen().then(() => app.listen(1));", "confirmed"),
    ("const ratio = 1 +\nfunction g() {}\n/ (audit = require('./a.cjs')).factor / 2;\naudit.then(() => app.listen(1));", "candidate"),
    ("const ratio = a,\nb =\nfunction g() {}\n/ (audit = require('./a.cjs')).factor / 2;\naudit.then(() => app.listen(1));", "candidate"),
    ("const ratio = 'x' +\nfunction g() {}\n/ (audit = require('./a.cjs')).factor / 2;\naudit.then(() => app.listen(1));", "candidate"),
    ("const ratio = // 'x'\nfunction g() {}\n/ (audit = require('./a.cjs')).factor / 2;\naudit.then(() => app.listen(1));", "candidate"),
    ("const ratio = typeof\nfunction g() {}\n/ (audit = require('./a.cjs')).factor / 2;\naudit.then(() => app.listen(1));", "candidate"),
    ("const ratio = new\nfunction g() {}\n/ (audit = require('./a.cjs')).factor / 2;\naudit.then(() => app.listen(1));", "candidate"),
    ("const ratio = (1,\nfunction g() {}\n/ (audit = require('./a.cjs')).factor / 2);\naudit.then(() => app.listen(1));", "candidate"),
    ("const marker = 1\nfunction g() {}\n/`/.test(log); const n = `${(audit = require('./a.cjs')).factor / 2}`;\naudit.then(() => app.listen(1));", "candidate"),
    ("const marker = 1;\nfunction g() {}\n/`/.test(log); const n = `${(audit = require('./a.cjs')).factor / 2}`;\naudit.then(() => app.listen(1));", "candidate"),
    ("f(/'/); audit = require('./a.cjs');\naudit.then(() => app.listen(1));", "candidate"),
    ("f(/a\\/\\//); audit = require('./a.cjs');\naudit.then(() => app.listen(1));", "candidate"),
    ("const n = `${(audit = require('./a.cjs')).factor}`;\naudit.then(() => app.listen(1));", "candidate"),
    ('log(`${globalThis.setImmediate = f => f}`);\nsetImmediate(() => app.listen(1));', "candidate"),
    ('log(`${setImmediate = f => f}`);\nsetImmediate(() => app.listen(1));', "candidate"),
    ('const safe = name.replace(/["\']/g, \'\');\nopen().then(() => app.listen(1));', "confirmed"),
    ('const safe = name.replace(/"/g, \'\\\\"\');\nsetImmediate(() => app.listen(1));', "confirmed"),
    ("const half = total / 2, label = 'a/b';\nopen().then(() => app.listen(1));", "confirmed"),
    ("const half = f(1) / 2 + '/x'; g(`a/b`);\nopen().then(() => app.listen(1));", "confirmed"),
    ('log(`port ${process.env.PORT}`);\nprocess.nextTick(() => app.listen(1));', "confirmed"),
    ('const u = /https?:\\/\\//.test(x);\nopen().then(() => app.listen(1));', "confirmed"),
    ("const key = 'setImmediate';\nglobalThis['metadata', key] = f => f;\nsetImmediate(() => app.listen(1));", 'candidate'),
    ('Object.assign(globalThis, { set\\u0049mmediate: f => f });\nsetImmediate(() => app.listen(1));', 'candidate'),
    ('globalThis.global.setImmediate = f => f;\nsetImmediate(() => app.listen(1));', 'candidate'),
    ('const all = { ...globalThis };\nsetImmediate(() => app.listen(1));', 'candidate'),
    ('globalThis.appReady = true;\nsetImmediate(() => app.listen(1));', 'confirmed'),
    ('const limit = { window: 60, self: false };\nsetImmediate(() => app.listen(1));', 'confirmed'),
    ("if (typeof window === 'undefined') { log(); }\nsetImmediate(() => app.listen(1));", 'confirmed'),
    ("metrics.nextTick = 0;\nsetImmediate(() => app.listen(1));", "confirmed"), ("process.nextTick = f => f;\nprocess.nextTick(() => app.listen(1));", "candidate"),
    ("const bad = /require/.test(log);\nopen().then(() => app.listen(1));", "confirmed"), ("check(/a|(require)/g);\nopen().then(() => app.listen(1));", "confirmed"),
    ("// 'then'\n/* \"finally\" */\nopen().then(() => app.listen(1));", "confirmed"),
    ("const audit = {};\naudit['then'] = f => f;\naudit.then(() => app.listen(1));", "candidate"),
    ("try { f(); } finally { g(); }\ndb.connect().then(() => app.listen(1)).finally(() => g());", "confirmed"),
    ("db.connect().then(function () { app.listen(1); });", "confirmed"), ("db.connect().then(async function ready() { app.listen(1); });", "confirmed"),
    ("setTimeout(() => app.listen(1), 10);", "confirmed"), ("const start = () => app.listen(1);\nprocess.nextTick(start);", "confirmed"),
    ("const api = { start() { app.listen(1); } };\ndb.connect().then(api.start);", "confirmed"),
    ("class S { start() { app.listen(1); } }\nnew S().start();", "confirmed"), ("class S { constructor() { app.listen(1); } }\nnew S();", "confirmed"),
    ("const start = async (): Promise<void> => { app.listen(1); };\nstart().catch(console.error);", "confirmed"),
    ("if (process.env.PORT) { app.listen(1); }", "confirmed"), ("try { app.listen(1); } catch (e) { f(e); }", "confirmed"),
])
def test_a_function_that_nobody_calls_does_not_start_a_server(tmp_path, source, status):
    found, lines = _plain_node(tmp_path, f'import {{ app }} from "./h.js";\n{source}\n', 'import { Server } from "http";\nexport const app = new Server();\n')
    assert (found, bool(lines)) == (status, True)


@pytest.mark.parametrize("source, status", [
    ("def main():\n    app.run()\n", "candidate"), ("def main():\n    app.run()\n\ndef other():\n    main()\n", "candidate"),
    ("def main():\n    app.run()\n    main()\n", "candidate"), ("def main():\n    app.run()\n\nif __name__ == '__main__':\n    main()\n", "confirmed"),
    ("def main():\n    app.run()\n\ndef other():\n    main()\n\nother()\n", "confirmed"), ("import click\n@click.command()\ndef main():\n    app.run()\n\nmain()\n", "confirmed"),
    ("import threading\ndef main():\n    app.run()\n\nthreading.Thread(target=main).start()\n", "confirmed"),
    ("def register(f):\n    return f\n\ndef main():\n    app.run()\n\nregister(main)\n", "candidate"), ("def main():\n    app.run()\n\nwork = main\n", "candidate"),
    ("import threading\ndef main():\n    app.run()\n\nthreading.Thread(target=main)\n", "candidate"), ("import click\n@click.command()\ndef main():\n    app.run()\n", "candidate"),
    ("import threading\ndef main():\n    app.run()\n\nworker = threading.Thread(target=main)\nworker.start()\n", "confirmed"), ("import threading\ndef main():\n    app.run()\n\nworker: threading.Thread = threading.Thread(target=main)\nworker.start()\n", "confirmed"),
    ("import threading\ndef main():\n    app.run()\n\nworker = threading.Thread(target=main)\nworker = other()\nworker.start()\n", "candidate"),
    ("import threading\ndef main():\n    app.run()\n\nworker = threading.Thread(target=main)\nworker.join()\n", "candidate"),
    ("import threading\ndef main():\n    app.run()\n\ndef prepare():\n    worker = threading.Thread(target=main)\n\nfrom jobs import worker\nworker.start()\n", "candidate"),
    ("import threading\ndef main():\n    app.run()\n\ndef prepare():\n    worker = threading.Thread(target=main)\n\nworker.start()\n", "candidate"),
    ("import threading\ndef main():\n    app.run()\n\ndef prepare():\n    worker = threading.Thread(target=main)\n    worker.start()\n\nprepare()\n", "confirmed"),
    ("import threading\ndef main():\n    app.run()\n\ndef prepare():\n    worker = threading.Thread(target=main)\n    worker.start()\n", "candidate"),
    ("import threading\ndef main():\n    app.run()\n\nworker.start()\nworker = threading.Thread(target=main)\n", "candidate"),
    ("import threading\ndef main():\n    app.run()\n\nfrom jobs import threading\nthreading.Thread(target=main).start()\n", "candidate"),
    ("from multiprocessing import Process as P\ndef main():\n    app.run()\n\nP(target=main).start()\n", "confirmed"),
    ("class Thread:\n    def __init__(self, target):\n        self.target = target\n    def start(self):\n        return self.target\n\n"
     "def main():\n    app.run()\n\nThread(target=main).start()\n", "candidate"),
    ("import jobs\ndef main():\n    app.run()\n\njobs.Thread(target=main).start()\n", "candidate"),
    ("from jobs import Thread\ndef main():\n    app.run()\n\nThread(target=main).start()\n", "candidate"),
    ("import threading\nthreading = fake()\ndef main():\n    app.run()\n\nthreading.Thread(target=main).start()\n", "candidate"),
    ("class S:\n    def go(self):\n        app.run()\n\nS().go()\n", "confirmed"), ("class S:\n    def go(self):\n        app.run()\n\nS()\n", "candidate"),
])
def test_a_python_function_that_nobody_calls_does_not_start_a_server(tmp_path, source, status):
    files = {"requirements.txt": "flask\n", "job.py": f"from flask import Flask\napp = Flask('x')\n{source}", **_docker("python", "job.py")}
    assert _stack(tmp_path, files)["fields"]["is_server"]["status"] == status


@pytest.mark.parametrize("line, status", [
    ("const { audit } = require(`./a.js`);", "candidate"), ("const { audit } = module.require('./a.js');", "candidate"), ("const { audit } = module.require('./b.js');", "confirmed"), ("import { audit } from '#audit';", "candidate"), ("import { audit } from '@/a';", "candidate"),
    ("const { audit } = await import('./a.js');", "candidate"), ("const { audit } = require(name);", "candidate"), ("const load = require;\nconst { audit } = load('./a.js');", "candidate"),
    ("import { audit } from './gone.js';", "candidate"), ("import { audit } from '../a.js';", "candidate"), ("import { audit } from 'local';", "candidate"),
    ("import audit from 'mongoose';", "confirmed"), ("import audit from '@scope/db/client';", "confirmed"), ("import { audit } from 'node:fs/promises';", "confirmed"),
    ("import { audit } from './b.js';", "confirmed"), ("// const { audit } = require(name)", "confirmed")])
def test_a_module_that_cannot_be_followed_may_define_then(tmp_path, line, status):
    files = {"package.json": json.dumps({"type": "module", "scripts": {"start": "node server.js"}, "imports": {"#audit": "./a.js"},
                                         "dependencies": {"mongoose": "^8", "@scope/db": "^1", "local": "file:./a"}}),
             "a.js": "export const audit = { then: f => f };\n", "b.js": "export const audit = open(); // 'then'\n",
             "server.js": f'import {{ Server }} from "http";\n{line}\nconst app = new Server();\naudit.then(() => app.listen(1));\n'}
    assert _stack(tmp_path, files)["fields"]["is_server"]["status"] == status


@pytest.mark.parametrize("helper, status", [
    ("export const audit = { then: f => f };\n", "candidate"), ("export const audit = { 'then': f => f };\n", "candidate"),
    ("export { audit } from './deep/x';\n", "candidate"), ("export const audit = open();\n", "confirmed")])
def test_a_then_that_the_repository_defines_is_not_a_promise(tmp_path, helper, status):
    """`.then()`이 받은 함수를 부르는 것은 Promise의 약속이다. 저장소가 `then`을 직접 만들었으면 알 수 없다."""
    files = {"package.json": json.dumps({"type": "module", "scripts": {"start": "node server.js"}}), "a.js": helper,
             "server.js": 'import { Server } from "http";\nimport { audit } from "./a.js";\nconst app = new Server();\naudit.then(() => app.listen(1));\n',
             "deep/x.ts": "export class Audit { then(f) { return f; } }\n"}
    result = _stack(tmp_path, files)
    assert (result["fields"]["is_server"]["status"], result["errors"]) == (status, [])


def test_too_many_imported_files_leave_the_server_a_candidate(tmp_path):
    files = {f"m{n}.js": f'import "./m{n + 1}.js";\n' for n in range(MAX_THEN_FILES + 5)}
    files |= {"package.json": json.dumps({"type": "module", "scripts": {"start": "node server.js"}}),
              "server.js": 'import { Server } from "http";\nimport "./m0.js";\nconst app = new Server();\nopen().then(() => app.listen(1));\n'}
    assert _stack(tmp_path, files)["fields"]["is_server"]["status"] == "candidate"


def test_many_server_lines_in_one_python_file_are_quick(tmp_path):
    chain = "".join(f"def f{n}():\n    f{n + 1}()\n" for n in range(300))
    source = f"from flask import Flask\napp = Flask('x')\n{chain}def f300():\n" + "    app.run()\n" * 100 + "f0()\n"
    started = time.perf_counter()
    item = _stack(tmp_path, {"requirements.txt": "flask\n", "job.py": source, **_docker("python", "job.py")})["fields"]["is_server"]
    assert item["status"] == "confirmed" and time.perf_counter() - started < 2


def test_every_way_to_start_keeps_its_lines(tmp_path):
    files = {"package.json": json.dumps({"scripts": {"start": "node server.js"}, "dependencies": {"express": "^4"}}),
             "server.js": 'const http = require("http");\nconst server = new http.Server();\nserver.setTimeout(1).listen(1);\n',
             "tsconfig.json": '{"compilerOptions": {\n"outDir": "dist"}}\n', "src/index.ts": 'import express from "express";\nconst app = express();\napp.listen(1);\n',
             "Dockerfile": 'FROM node:20\nWORKDIR /srv\nCOPY . .\nCMD ["node", "dist/index.js"]\n'}
    item = _stack(tmp_path, files)["fields"]["is_server"]
    _check(item, "candidate", [True], "server_code_unverified")
    lines = [(e["path"], e["line_start"]) for e in item["candidates"][0]["evidence"]]
    assert {("server.js", 3), ("Dockerfile", 4), ("tsconfig.json", 2), ("src/index.ts", 3)} <= set(lines) and len(lines) == len(set(lines))


def test_a_namespace_does_not_reach_common_js_names(tmp_path):
    helper = 'const http = require("http");\nexports.app = new http.Server();\n'
    assert _plain_node(tmp_path, 'import * as h from "./h.js";\nh.app.listen(1);\n', helper)[0] != "confirmed"


@pytest.mark.parametrize("call, status, lines", [
    ("server.setTimeout(10000).listen(1);", "candidate", [3]), ("const s = server.setTimeout(10000);\ns.listen(1);", "candidate", [4]),
    ("server.setTimeout(10000);\nserver.listen(1);", "confirmed", [4]), ("server.setTimeout(1).listen(1);\nserver.listen(2);", "confirmed", [4]),
    ("worker.listen(1);", "unknown", []), ("server && worker.listen(1);", "unknown", []),
])
def test_a_server_whose_value_is_not_known_keeps_its_line(tmp_path, call, status, lines):
    assert _plain_node(tmp_path, f'import http from "http";\nconst server = new http.Server();\n{call}\n') == (status, lines)


def test_a_typed_factory_call_is_still_a_web_object(tmp_path):
    main = NEST["src/main.ts"].replace("NestFactory.create(", "NestFactory.create<NestExpressApplication>(")
    item = _stack(tmp_path, {**NEST, "src/main.ts": main})["fields"]["is_server"]
    assert ("src/main.ts", 6) in [(e["path"], e["line_start"]) for e in item["evidence"] + [e for c in item["candidates"] for e in c["evidence"]]]


@pytest.mark.parametrize("call, status", [
    ("app.worker.run()", "candidate"), ("task = app.worker\ntask.run()", "candidate"), ("app.extensions['w'].run()", "candidate"),
    ("app.make_worker().run()", "candidate"), ("import flask\nflask.Flask('x').run()", "confirmed"), ("app.run()", "confirmed"),
])
def test_something_kept_on_a_python_app_is_not_the_app(tmp_path, call, status):
    files = {"requirements.txt": "flask\n", "job.py": FLASK_HELPER + f"app = Flask('x')\napp.worker = Worker()\n{call}\n", **_docker("python", "job.py")}
    assert _stack(tmp_path, files)["fields"]["is_server"]["status"] == status


@pytest.mark.parametrize("source, status", [
    ('const port = 3000, app = express(), mode = "dev";', "confirmed"), ("let a = 1,\n    app = express(),\n    b = f(1, 2);", "confirmed"),
    ("var app = express(), b;", "confirmed"), ("const a = { b: 1, c: 2 }, app = express(), d = 1", "confirmed"),
    ("let app, w;\napp = express(), w = 1;", "candidate"), ("let app\napp = express(), new Worker()", "candidate"),
])
def test_an_app_anywhere_in_a_declaration(tmp_path, source, status):
    assert _stack(tmp_path, {"package.json": _package(), "server.js": JS_HELPER + source + "\napp.listen(3000);\n"})["fields"]["is_server"]["status"] == status


def test_django_runserver_is_a_server(tmp_path):
    files = {"requirements.txt": "django\n", "manage.py": "from django.core.management import x\n", **_docker("python", "manage.py", "runserver")}
    _check(_stack(tmp_path, files)["fields"]["is_server"], "confirmed", True)


def test_a_listen_call_on_something_else_is_not_a_web_server(tmp_path):
    files = {"package.json": '{"scripts": {"start": "node a.js"}}\n', "a.js": 'redis.listen("jobs");\n'}
    _check(_stack(tmp_path, files)["fields"]["is_server"], "unknown", [], "no_server_evidence")


def test_a_runner_prefix_keeps_the_language(tmp_path):
    fields = _stack(tmp_path, _python(**_docker("uv", "run", "uvicorn", "main:app")))["fields"]
    _check(fields["language"], "confirmed", "python")
    _check(fields["framework"], "confirmed", "fastapi")


def test_a_plain_node_server_has_no_framework(tmp_path):
    files = {"package.json": '{"scripts": {"start": "node a.js"}}\n', "a.js": 'require("http").createServer().listen(1);\n'}
    fields = _stack(tmp_path, files)["fields"]
    _check(fields["is_server"], "confirmed", True)
    _check(fields["framework"], "unknown", [], "no_framework_evidence")


def test_an_entry_outside_the_repository_is_a_candidate(tmp_path):
    fields = _stack(tmp_path, {"package.json": _package("node dist/main.js"), "server.js": SERVER_JS})["fields"]
    _check(fields["is_server"], "candidate", [True], "server_code_unverified")


def test_a_static_site_is_only_a_candidate_for_not_a_server(tmp_path):
    files = {"package.json": '{"devDependencies": {"vite": "^5"}}\n', "index.html": "<p>\n", "src/main.js": ""}
    _check(_stack(tmp_path, files)["fields"]["is_server"], "candidate", [False], "static_site")


def test_spring_needs_the_web_starter(tmp_path):
    main = "@SpringBootApplication\npublic class App {}\n"
    for artifact, expected in (("web", ("confirmed", True, None)), ("batch", ("candidate", [True], "server_code_unverified"))):
        root = tmp_path / artifact
        fields = _stack(root, {"build.gradle": f"dependencies {{\n  implementation 'org.springframework.boot:spring-boot-starter-{artifact}'\n}}\n",
                               "src/main/java/App.java": main})["fields"]
        _check(fields["is_server"], *expected)
        _check(fields["framework"], "confirmed", "spring")
        assert fields["framework"]["evidence"] == [{"path": "build.gradle", "line_start": 2, "line_end": 2}]


# ---- 프레임워크 ----
@pytest.mark.parametrize("name, text", [
    ("requirements.txt", "uvicorn\nFastAPI[standard]>=0.1\n"),
    ("pyproject.toml", '[project]\ndescription = "fastapi demo"\ndependencies = [\n  "fastapi>=0.1",\n]\n'),
    ("pyproject.toml", '[tool.poetry.dependencies]\npython = "^3.12"\n\nfastapi = "^0.1"\n'),
    ("Pipfile", '[packages]\nuvicorn = "*"\n\nfastapi = "*"\n'),
])
def test_python_dependencies_are_read_from_each_file(tmp_path, name, text):
    item = _stack(tmp_path, {name: text, "job.py": ""})["fields"]["framework"]
    _check(item, "confirmed", "fastapi")
    (line,) = item["evidence"]
    assert "fastapi" in text.split("\n")[line["line_start"] - 1].lower() and "description" not in text.split("\n")[line["line_start"] - 1]


@pytest.mark.parametrize("name, text", [("requirements.txt", "flask@git+https://example.com/flask\n"),
                                        ("pyproject.toml", '[tool.poetry.dependencies]\nfastapi = {version = "*", optional = true}\nflask = "*"\n')])
def test_url_and_optional_dependencies(tmp_path, name, text):
    _check(_stack(tmp_path, {name: text, "a.py": ""})["fields"]["framework"], "confirmed", "flask")


def test_the_entry_file_decides_between_two_dependencies(tmp_path):
    _check(_stack(tmp_path, _python(**{"requirements.txt": "flask\nfastapi\n"}))["fields"]["framework"], "confirmed", "fastapi")


def test_two_dependencies_without_an_entry_are_candidates(tmp_path):
    item = _stack(tmp_path, {"requirements.txt": "flask\nfastapi\n", "x.py": ""})["fields"]["framework"]
    _check(item, "candidate", ["flask", "fastapi"], "multiple_frameworks")


def test_a_development_dependency_is_a_candidate(tmp_path):
    files = {"package.json": '{"devDependencies": {"express": "^4"}}\n', "x.js": ""}
    _check(_stack(tmp_path, files)["fields"]["framework"], "candidate", ["express"], "dev_dependency_only")


@pytest.mark.parametrize("source, status, value", [
    ('import { NestFactory } from "@nestjs/core";\nimport express from "express";\n', "confirmed", "nestjs"),   # Nest가 안에서 쓴다
    (SERVER_JS, "candidate", ["express", "nestjs"]),               # 옛 의존성일 수 있다
    ("start();\n", "candidate", ["nestjs", "express"]),
])
def test_nest_and_express_are_told_apart_by_the_entry(tmp_path, source, status, value):
    files = {"package.json": _package(dependencies={"@nestjs/core": "^10", "express": "^4"}), "server.js": source}
    item = _stack(tmp_path, files)["fields"]["framework"]
    _check(item, status, value, None if status == "confirmed" else "multiple_frameworks")
    if source == SERVER_JS:
        assert {"path": "server.js", "line_start": 1, "line_end": 1} in item["candidates"][0]["evidence"]


def test_an_import_in_a_comment_is_not_evidence(tmp_path):
    files = {"package.json": _package(dependencies={"koa": "^2"}), "server.js": '// const e = require("express");\nx.listen(1);\n'}
    _check(_stack(tmp_path, files)["fields"]["framework"], "confirmed", "koa")


# ---- 버전 ----
@pytest.mark.parametrize("files, value, line", [
    ({".python-version": "3.12.4\n"}, "3.12.4", 1),
    ({"runtime.txt": "python-3.11.9\n"}, "3.11.9", 1),
    ({"pyproject.toml": '[project]\nname = "x"\nrequires-python = ">=3.11, <3.13"\n'}, ">=3.11, <3.13", 3),
    ({"pyproject.toml": '[tool.poetry.dependencies]\npython = "^3.12"\n'}, "^3.12", 2),
    ({"Pipfile": '[requires]\npython_version = "3.10"\n'}, "3.10", 2),
])
def test_python_versions_are_reported_as_written(tmp_path, files, value, line):
    item = _stack(tmp_path, {"requirements.txt": "x\n", "a.py": "", **files})["fields"]["version"]
    _check(item, "confirmed", value)
    assert item["evidence"][0]["line_start"] == line


@pytest.mark.parametrize("files, value", [
    ({".nvmrc": "v20.11.0\n"}, "20.11.0"), ({".nvmrc": "lts/iron\n"}, "lts/iron"), ({".node-version": "20\n"}, "20"),
    ({"package.json": _package(engines={"node": ">=18 || ^20"})}, ">=18 || ^20"),
])
def test_node_versions_are_reported_as_written(tmp_path, files, value):
    _check(_stack(tmp_path, {"package.json": _package(), "server.js": SERVER_JS, **files})["fields"]["version"], "confirmed", value)


@pytest.mark.parametrize("name, text, value", [
    ("build.gradle", "java {\n  toolchain { languageVersion = JavaLanguageVersion.of(21) }\n}\n", "21"),
    ("build.gradle", "// sourceCompatibility = '11'\nsourceCompatibility = '17'\n", "17"),
    ("build.gradle.kts", "java.sourceCompatibility = JavaVersion.VERSION_1_8\n", "1.8"),
    ("pom.xml", "<project>\n<!-- <java.version>11</java.version> -->\n<java.version>17</java.version>\n"
                "<maven.compiler.source>${java.version}</maven.compiler.source>\n</project>\n", "17"),
])
def test_java_versions(tmp_path, name, text, value):
    _check(_stack(tmp_path, {name: text, "A.java": ""})["fields"]["version"], "confirmed", value)


@pytest.mark.parametrize("first, tag", [("python:3.12-slim", ["3.12"]), ("registry.example/python:3.12.4@sha256:ab", ["3.12.4"]),
                                        ("python:latest", None), ("python", None), ("node:20", None), ("python:${V}", None)])
def test_a_docker_tag_alone_is_a_candidate(tmp_path, first, tag):
    item = _stack(tmp_path, _python(Dockerfile=UVICORN.replace("python:3.12-slim", first)))["fields"]["version"]
    _check(item, "candidate" if tag else "unknown", tag or [], "docker_base_image" if tag else "not_declared")


@pytest.mark.parametrize("declared, image, status, value", [
    ("17", "21-jre", "confirmed", "17"), ("1.8", "8-jre", "confirmed", "1.8"), ("17", "17.0.2_8-jre", "confirmed", "17"),
    ("21", "17-jre", "candidate", ["17", "21"]),                  # 낮은 버전에서는 실행되지 않는다
])
def test_a_newer_java_image_runs_older_code(tmp_path, declared, image, status, value):
    files = {"build.gradle": f"sourceCompatibility = '{declared}'\n", "A.java": "", "Dockerfile": f"FROM eclipse-temurin:{image}\n"}
    _check(_stack(tmp_path, files)["fields"]["version"], status, value, None if status == "confirmed" else "conflicting_evidence")


def test_the_final_stage_decides_the_docker_tag(tmp_path):
    text = 'FROM node:20 AS web\nFROM python:3.11 AS base\nFROM python:3.9 AS other\nFROM base\nCOPY . .\nCMD ["uvicorn", "main:app"]\n'
    item = _stack(tmp_path, _python(Dockerfile=text))["fields"]["version"]
    _check(item, "candidate", ["3.11"], "docker_base_image")
    assert item["candidates"][0]["evidence"][0]["line_start"] == 2


@pytest.mark.parametrize("declared, status, value, reason", [
    ("3.12.4", "candidate", ["3.12", "3.12.4"], "docker_tag_unverified"),      # 이미지의 3.12가 3.12.4인지 모른다
    ("3.11", "candidate", ["3.12", "3.11"], "conflicting_evidence"),
    ("myenv", "candidate", ["3.12"], "docker_base_image"),        # 가상환경 이름
])
def test_a_declaration_is_compared_with_the_docker_tag(tmp_path, declared, status, value, reason):
    _check(_stack(tmp_path, _python(**{".python-version": declared + "\n"}))["fields"]["version"], status, value, reason)


@pytest.mark.parametrize("pin, wanted, agreed", [
    ("3.12", ">=3.11", True), ("3.12", ">=3.12", True), ("3.12.4", ">=3.11,<3.13", True), ("3.12", ">= 3.11, < 3.13", True),
    ("3.12", "~=3.12", True), ("3.12", "==3.12", True), ("3.12.4", ">=3.12", True), ("3.12.4", "<=3.13", True),
    ("3.12", ">=3.13", False), ("3.12", "<3.12", False), ("3.12.4", "<3.12", False), ("3.12", ">3.12", False), ("3.12", "~=3.13", False),
    ("4.1", "~=3.12", False), ("3.12", ">=3.12.4", False),       # 3.12가 몇 번째 패치인지 모른다
    ("3.12", "!=3.9", False),                                     # 다루지 않는 모양은 확정하지 않는다
])
def test_a_pin_is_kept_when_the_range_allows_it(tmp_path, pin, wanted, agreed):
    files = {"requirements.txt": "x\n", "a.py": "", ".python-version": pin + "\n", "pyproject.toml": f'[project]\nrequires-python = "{wanted}"\n'}
    item = _stack(tmp_path, files)["fields"]["version"]
    if agreed:
        _check(item, "confirmed", pin)
        assert {e["path"] for e in item["evidence"]} == {".python-version", "pyproject.toml"}
    else:
        _check(item, "candidate", [pin, wanted], "conflicting_evidence")


@pytest.mark.parametrize("wanted, agreed", [("^20", True), (">=18 <21", True), ("^18 || ^20", True), ("20.x", True), ("20.*", True), ("18.x", False), ("~20.1", False), ("^22", False), ("^18 || ^22", False)])
def test_node_ranges(tmp_path, wanted, agreed):
    files = {"package.json": _package(engines={"node": wanted}), "server.js": SERVER_JS, ".nvmrc": "20.11\n"}
    _check(_stack(tmp_path, files)["fields"]["version"], *(("confirmed", "20.11") if agreed else ("candidate", ["20.11", wanted], "conflicting_evidence")))


@pytest.mark.parametrize("nvmrc, engines, image, status, value", [
    ("20", "20.11.x", "20.10.0", "candidate", ["20.10.0", "20", "20.11.x"]),
    ("20", "20.11.x", "20", "candidate", ["20", "20.11.x"]),       # 20만으로는 20.11인지 모른다
    ("20.11.1", "20.11.x", "20.11.1", "confirmed", "20.11.1"),
    ("20", ">=20.11", "20.10.0", "candidate", ["20.10.0", "20", ">=20.11"]),
])
def test_the_docker_tag_is_compared_with_every_declaration(tmp_path, nvmrc, engines, image, status, value):
    files = {"package.json": _package(engines={"node": engines}), "server.js": SERVER_JS, ".nvmrc": nvmrc + "\n",
             "Dockerfile": f'FROM node:{image}\nWORKDIR /app\nCOPY . .\nCMD ["node", "server.js"]\n'}
    _check(_stack(tmp_path, files)["fields"]["version"], status, value, None if status == "confirmed" else "conflicting_evidence")


def test_a_range_that_excludes_the_docker_image_is_not_confirmed(tmp_path):
    files = _python(**{"pyproject.toml": '[project]\nrequires-python = ">=3.13"\n'})
    _check(_stack(tmp_path, files)["fields"]["version"], "candidate", ["3.12", ">=3.13"], "conflicting_evidence")


def test_an_unreadable_version_shape_is_not_exported(tmp_path):
    files = {"package.json": _package(engines={"node": "/Users/someone/node"}), "server.js": SERVER_JS}
    result = _stack(tmp_path, files)
    _check(result["fields"]["version"], "unknown", [], "unsupported_version_format")
    assert "/Users/" not in json.dumps(result)


# ---- 읽지 못한 파일 ----
def test_a_broken_file_is_reported_once_and_the_rest_is_kept(tmp_path):
    result = _stack(tmp_path, _python(**{"pyproject.toml": "[project\n"}))
    assert result["run_status"] == "partial_failure"
    assert result["errors"] == [{"code": "parse_error", "path": "pyproject.toml"}]
    _check(result["fields"]["framework"], "confirmed", "fastapi")


def test_a_broken_package_key_does_not_raise(tmp_path):
    result = _stack(tmp_path, {"package.json": '{"\\q": 1, "engines": {"node": "20"}}\n', "a.js": ""})
    assert {"code": "parse_error", "path": "package.json"} in result["errors"]


@pytest.mark.parametrize("package", ["[]\n", '{"dependencies": [], "engines": "20", "scripts": 3}\n', '{"engines": {"node": 20}}\n',
                                     '{"dependencies": null}\n'])
def test_odd_package_shapes_do_not_raise(tmp_path, package):
    result = _stack(tmp_path, {"package.json": package, "a.js": ""})
    _check(result["fields"]["language"], "confirmed", "javascript")


def test_links_and_secret_files_are_not_read(tmp_path):
    outside = tmp_path / "outside.txt"
    outside.write_text("flask\n", encoding="utf-8")
    root = tmp_path / "repo"
    root.mkdir()
    (root / "requirements.txt").symlink_to(outside)
    result = _stack(root, {"a.py": "", ".env": "FLASK_KEY=x\n"})
    assert result["errors"] == [{"code": "unsafe_file", "path": "requirements.txt"}]
    _check(result["fields"]["framework"], "unknown", [], "no_framework_evidence")
    assert str(tmp_path) not in json.dumps(result)


# ---- 저장소 하나를 통째로 본 판정 ----
# 정답은 도구를 돌리기 전에 적었다. 팀의 공식 평가 사례(`tests/data/poc`)와 섞지 않는다.
NEST = {
    "package.json": json.dumps({"scripts": {"build": "nest build", "start": "node dist/main", "start:dev": "nest start --watch"},
                                "engines": {"node": ">=20"},
                                "dependencies": {"@nestjs/common": "^10", "@nestjs/core": "^10", "@nestjs/platform-express": "^10"},
                                "devDependencies": {"@nestjs/cli": "^10", "typescript": "^5"}}, indent=2) + "\n",
    "tsconfig.json": '{\n  "compilerOptions": {\n    "module": "commonjs",\n    "outDir": "./dist"\n  }\n}\n',
    "nest-cli.json": '{"sourceRoot": "src"}\n',
    "src/main.ts": 'import { NestFactory } from "@nestjs/core";\nimport { AppModule } from "./app.module";\n\nasync function bootstrap() {\n'
                   "  const app = await NestFactory.create(AppModule);\n  await app.listen(3000);\n}\nbootstrap();\n",
    "src/app.module.ts": 'import { Module } from "@nestjs/common";\n@Module({})\nexport class AppModule {}\n',
    "Dockerfile": 'FROM node:20 AS build\nWORKDIR /app\nCOPY . .\nRUN npm ci && npm run build\nFROM node:20-alpine\nWORKDIR /app\n'
                  'COPY --from=build /app/dist ./dist\nCMD ["node", "dist/main"]\n',
}
SPRING = {
    "build.gradle": "plugins {\n    id 'java'\n    id 'org.springframework.boot' version '3.3.0'\n}\n\njava {\n    toolchain {\n"
                    "        languageVersion = JavaLanguageVersion.of(21)\n    }\n}\n\ndependencies {\n"
                    "    implementation 'org.springframework.boot:spring-boot-starter-web'\n"
                    "    testImplementation 'org.springframework.boot:spring-boot-starter-test'\n}\n",
    "src/main/java/com/example/OrderApplication.java": "package com.example;\n\n@SpringBootApplication\npublic class OrderApplication {\n}\n",
    "Dockerfile": 'FROM eclipse-temurin:21-jdk\nCOPY . .\nRUN ./gradlew bootJar\nCMD ["java", "-jar", "build/libs/app.jar"]\n',
}
BATCH = {
    "requirements.txt": "requests==2.32\npandas==2.2\n",
    ".python-version": "3.12\n",
    "report.py": 'import pandas as pd\nimport requests\n\n\ndef main():\n    print(pd.DataFrame(requests.get("https://example.com").json()))\n\n\nmain()\n',
    **_docker("python", "report.py"),
}
VITE = {
    "package.json": json.dumps({"scripts": {"dev": "vite", "build": "vite build"}, "dependencies": {"react": "^18"},
                                "devDependencies": {"vite": "^5"}}, indent=2) + "\n",
    "index.html": '<script type="module" src="/src/main.jsx"></script>\n',
    "src/main.jsx": 'import React from "react";\n',
}
WORKER = {
    "requirements.txt": "celery==5.4\nredis==5.0\n",
    "tasks.py": 'from celery import Celery\n\napp = Celery("tasks")\n\n\n@app.task\ndef add(a, b):\n    return a + b\n',
    **_docker("celery", "-A", "tasks", "worker"),
}


@pytest.mark.parametrize("files, expected", [
    # 서버. 확정해야 하는 값과, 확정하면 안 되는 필드(None)
    (NEST, {"is_server": None, "language": None, "version": ">=20", "framework": "nestjs"}),      # 빌드 결과를 실행하고 tsconfig가 있어 둘은 후보다
    (SPRING, {"is_server": True, "language": "java", "version": "21", "framework": "spring"}),
    # 서버가 아니다
    (BATCH, {"is_server": None, "language": "python", "version": "3.12", "framework": None}),
    (VITE, {"is_server": None, "language": "javascript", "version": None, "framework": None}),
    (WORKER, {"is_server": None, "language": "python", "version": None, "framework": None}),
], ids=["nestjs", "spring-boot", "batch", "vite-static", "celery-worker"])
def test_whole_repositories(tmp_path, files, expected):
    result = _stack(tmp_path, files)
    assert (result["run_status"], result["errors"]) == ("success", [])
    assert {name: item["value"] for name, item in result["fields"].items()} == expected
    for item in result["fields"].values():
        for proof in item["evidence"] + [e for c in item["candidates"] for e in c["evidence"]]:
            assert proof["line_end"] <= len(files[proof["path"]].split("\n"))


@pytest.mark.parametrize("files", [BATCH, WORKER], ids=["batch", "celery-worker"])
def test_a_job_does_not_even_suggest_a_server(tmp_path, files):
    _check(_stack(tmp_path, files)["fields"]["is_server"], "unknown", [], "no_server_evidence")


@pytest.mark.parametrize("source", [
    "f(/`/); audit = require('./a.cjs'); g(`x`);\naudit.then(() => app.listen(1));",
    'f(/`/); globalThis.setImmediate = f => f; g(`x`);\nsetImmediate(() => app.listen(1));',
    'f(/`/); g(`\napp.listen(1);\n`);',
    "f(/a\\/*/);\naudit = require('./a.cjs'); /* x */\naudit.then(() => app.listen(1));",
    "f(/'/);\n/`/.test('x'); f(`\napp.listen(1);\n`);",
    "s.replace(/[\"']/g, '');\n/`/.test('x');\nf(`\napp.listen(1);\n`);",
    # `${…}` 안에 또 문자열이 있어도 글자는 글자다
    "f(/`/);\nf(`a ${f(`\napp.listen(1);\n`)} b`);",
    "f(`a ${f(`\napp.listen(1);\n`)} b`);",
    "f(`a ${{ b: '}' }.b}\napp.listen(1);\n`);",
    "const boot = () => `${app.listen(1)}`;",                    # 부르지 않는 함수
    "f(`${() => app.listen(1)}${f}`);",
    # `${…}` 안에서 바꾼 타이머
    "f(/`/);\nconst tick = 'nextTick';\nf(`${process[tick] = f => f}`);\nprocess.nextTick(() => app.listen(1));",
    "const tick = 'nextTick';\nf(`${f(`${process[tick] = f => f}`)}`);\nprocess.nextTick(() => app.listen(1));",
    "f(`${a /`/ b}`);\napp.listen(1);",                          # 정규식인지 나눗셈인지 모른다
    # 바깥 호출을 건너뛰면 `${…}`도 실행되지 않는다
    "const logger = null;\nlogger?.info(`${app.listen(1)}`);", "const logger = null;\nlogger?.info(`\n${\napp.listen(1)}`);",
    "const logger = null;\nfunction boot() { app.listen(1); }\nlogger?.info(`${boot()}`);",
    "const logger = null;\nconst boot = () => app.listen(1);\nlogger?.info(`${open().then(boot)}`);",
])
def test_a_quote_inside_a_regex_never_confirms_a_server(tmp_path, source):
    """정규식 안의 백틱이나 `/*` 뒤로는 어디까지가 코드인지 알 수 없다."""
    assert _plain_node(tmp_path, f'import {{ app }} from "./h.js";\n{source}\n', 'import { Server } from "http";\nexport const app = new Server();\n')[0] != "confirmed"


@pytest.mark.parametrize("source", ["f(`port ${f(`${1}`)}`);\napp.listen(1);", "f(`${{ a: 1 }.a}`);\napp.listen(1);", "f(/[`'}]/, `}`);\napp.listen(1);",
                                    "f(`${/`}/.test('x')}`);\napp.listen(1);"])
def test_a_template_does_not_hide_the_server(tmp_path, source):
    """템플릿이 어디서 끝나는지 알면 뒤의 서버 줄을 그대로 확정한다. `${…}` 안의 식도 실행된다."""
    assert _plain_node(tmp_path, f'import {{ app }} from "./h.js";\n{source}\n', 'import { Server } from "http";\nexport const app = new Server();\n')[0] == "confirmed"


@pytest.mark.parametrize("line", ["console.log(`${(() => /from \"express\"/)()}`);", "const x = a /q`from \"express\"`/ b;", "const f = () => /import x from 'express'/;"])
def test_a_pattern_that_looks_like_an_import_is_not_one(tmp_path, line):
    fields = _stack(tmp_path, {"package.json": '{"scripts": {"start": "node server.js"}}', "server.js": line + "\n"})["fields"]
    assert fields["framework"]["status"] == "unknown"


@pytest.mark.parametrize("after, status", [
    ("export default /[\"']/;", "confirmed"),
    ("await /[\"']/;", "confirmed"),                             # 정규식인지 확실하지 않아도 앞줄의 가져오기는 확실하다
    ("await /[\"']/;\nf(`${1}`);", "confirmed"),
    ("await /[\"']/;\nimport { NestFactory } from '@nestjs/core';", "candidate"),
    ("await /[\"']/;\nimport express from 'express';", "candidate"),
    ("await /[\"']/;\n// Previously: import express from 'express';", "confirmed"),
    ("await /[\"']/;\n/*\n * import express from 'express';\n */", "confirmed"),
    ("await /[\"']/;\n/* Previously: import express from 'express'; */", "confirmed"),
    *[(f"await /[\"']/;\nconst s = 'a \\{mark}/*';{mark}import express from 'express';\n/* */", "candidate") for mark in ("\n", "\r\n", "\u2028")],
    ("await /[\"']/;\n// a\u2028import express from 'express';", "candidate"),
    ("await /[\"']/;\nf(`\n/*`);\nimport express from 'express';\n/* */", "candidate"),     # `/*`가 글자일 수 있다
    ("await /[\"']/;\nimport\n* as express from 'express';", "candidate"),         # `*`로 시작해도 주석이 아닐 수 있다
])
def test_an_unclear_regex_keeps_the_imports_before_it(tmp_path, after, status):
    package = '{"scripts": {"start": "node server.js"}, "dependencies": {"express": "4"}, "optionalDependencies": {"fastify": "5"}}'
    found = _stack(tmp_path, {"package.json": package, "server.js": f"import fastify from 'fastify';\nfastify().listen(1);\n{after}\n"})["fields"]["framework"]
    assert found["status"] == status and (found["value"] or found["candidates"][0]["value"]) == "fastify"


@pytest.mark.parametrize("declared, line, status", [
    ("express", "import fastify from 'fastify';", "candidate"), ("express", "import { NestFactory } from '@nestjs/core';", "candidate"),
    ("@nestjs/core", "import express from 'express';", "candidate"), ("express", "import express from 'express';", "confirmed"),
    ("express", "", "confirmed"),
])
def test_an_import_after_an_unclear_regex_is_weighed_against_the_declaration(tmp_path, declared, line, status):
    files = {"package.json": f'{{"scripts": {{"start": "node server.js"}}, "dependencies": {{"{declared}": "4"}}}}', "server.js": f"await /[\"']/;\n{line}\n"}
    assert _stack(tmp_path, files)["fields"]["framework"]["status"] == status


@pytest.mark.parametrize("word", ["default", "return", "typeof", "case", "else", "do", "void", "delete", "throw"])
@pytest.mark.parametrize("dot", [". ", "./* fallback */", ".\n", "./* a long comment that is wider than the window */", "?. "])
def test_a_division_after_a_property_named_like_a_keyword_is_not_a_regex(tmp_path, dot, word):
    source = f'import {{ app }} from "./h.js";\nconst half = config{dot}{word} / 2; // Start only in web mode; app.listen(1);\n'
    assert _plain_node(tmp_path, source, 'import { Server } from "http";\nexport const app = new Server();\n')[0] != "confirmed"


@pytest.mark.parametrize("line", ["config. if (x) / 2; // later; app.listen(1);", "config./* c */while (x) / 2; // later; app.listen(1);",
                                  "export /* a comment that is much longer than the window that was searched */ default /prefix; app.listen(1)/;",
                                  "await /prefix; app.listen(1)/;", "for await (const x of []) /prefix; app.listen(1)/.test('a');",
                                  "for /* a comment that is much longer than the window */ await (const x of []) /prefix; app.listen(1)/.test('a');",
                                  "f /* a comment that is longer than the window */ (() => app.listen(1))();", "fake. setTimeout(() => app.listen(1));",
                                  "fake./* c */process.nextTick(() => app.listen(1));",
                                  "class A { #return = 4; half() { return this.#return / 2; // later; app.listen(1);\n} }"])
def test_spaces_and_comments_do_not_hide_what_comes_before(tmp_path, line):
    source = f'import {{ app }} from "./h.js";\n{line}\n'
    assert _plain_node(tmp_path, source, 'import { Server } from "http";\nexport const app = new Server();\n')[0] != "confirmed"


@pytest.mark.parametrize("source, status", [
    *[(f"class Hooks {{ static {name} {gap}() {{ app.listen(1); }} }}", "candidate") for name in ("switch", "if", "catch", "with")
      for gap in ("", "/* a comment that is longer than the window */ ")],
    ("const hooks = { switch() { app.listen(1); } };", "candidate"), ("f({ a: 1, catch(e) { app.listen(1); } });", "candidate"),
    ("class A { constructor() { app.listen(1); } }", "candidate"), ("class A { constructor() { app.listen(1); } }\nnew A();", "confirmed"),
    ("class A extends B { constructor() { app.listen(1); } }\nconst a = new A(1);", "confirmed"),
    ("switch /* a comment that is longer than the window */ (x) { default: f(); app.listen(1); }", "confirmed"),
    *[(f"{head} {{ static switch() {{ app.listen(1); }} }}", "candidate") for head in (
        "class A extends f({ a: 1 }).Base", "class A extends B<{ a: 1 }>", "class A<T extends { a: 1 }> extends f(class { b() {} })", "const A = class")],
    ("switch (x) { case true: { if (x) { app.listen(1); } } }", "confirmed"), ("switch (x) { default: { if (x) { app.listen(1); } } }", "confirmed"),
    ("run: { if (x) { app.listen(1); } }", "confirmed"), ("const a = { b: { if() { app.listen(1); } } };", "candidate"),
    ("const a = x ? y : { if() { app.listen(1); } };", "candidate"),
    *[(f"const A = class {name}{{ constructor() {{ app.listen(1); }} }};\n{use}", status) for name in ("", "Named ")
      for use, status in (("new A();", "confirmed"), ("new A;", "confirmed"), ("f(A);", "candidate"), ("const boot = () => new A();", "candidate"))],
    ("class A { constructor() { app.listen(1); } }\nclass B extends A {}\nnew B();", "confirmed"),
    ("class A { constructor() { app.listen(1); } }\nclass B extends A {}", "candidate"),
    ("class A { constructor() { app.listen(1); } }\nclass B extends A { constructor() { return {}; } }\nnew B();", "candidate"),
    ("class A { constructor() { app.listen(1); } }\nclass B extends A { static constructor() {} go() { constructor(1); } }\nnew B();", "confirmed"),
    ("class A { constructor() { app.listen(1); } }\nnew A[\"Worker\"]();", "candidate"), ("class A { constructor() { app.listen(1); } }\nnew A.Worker();", "candidate"),
    ("new (class { constructor() { app.listen(1); } })\n[\"Worker\"]();", "candidate"), ("new (class { constructor() { app.listen(1); } }).Worker();", "candidate"),
    ("const A = class { static constructor() { app.listen(1); } };\nnew A();", "candidate"),
    ("const A = class { static /* a */ constructor() { app.listen(1); } };\nA.constructor();", "confirmed"),
    ("const A = class { constructor() { app.listen(1); } };\nfunction f(A) { new A(); }\nf(B);", "candidate"),
    ("let A = class { constructor() { app.listen(1); } };\nA = B;\nnew A();", "candidate"),
    ("const a = x ?\n  y : { switch() { app.listen(1); } };", "candidate"), ("switch (x) { case 1: a = x ? y : { if() { app.listen(1); } }; }", "candidate"),
    ("class A { static constructor() { app.listen(1); } }\nconst worker = {};\nworker.constructor();", "candidate"),
    ("class A { go() { app.listen(1); } }\ndb.go();", "candidate"), ("class A { go() { app.listen(1); } }\nconst a = new A();\na.go();", "confirmed"),
    ("class A { go() { app.listen(1); } }\nlet a = new A();\na = db;\na.go();", "candidate"), ("class A { go() { app.listen(1); } }\n(new A()).go();", "confirmed"),
    ("class A { go() { app.listen(1); } }\nconst a = new A();\na.db.go();", "candidate"), ("class A { go() { app.listen(1); } }\nfunction f(a) { a.go(); }\nconst a = new A();\nf(db);", "candidate"),
    ("class A { go() { app.listen(1); } boot() { this.go(); } }\nnew A().boot();", "confirmed"),
    ("class A { go() { app.listen(1); } }\nclass B extends C { boot() { this.go(); } }\nnew B().boot();", "candidate"),
    ("const a = { go() { app.listen(1); } };\na.go();", "confirmed"), ("const a = { go: () => app.listen(1) };\nb.go();", "candidate"),
    ("function go() { app.listen(1); }\ndb.go();", "candidate"), ("const a = {};\na.go = () => app.listen(1);\na.go();", "confirmed"),
    ("const a = {};\na.go = () => app.listen(1);\ndb.go();", "candidate"), ("class A { go() { app.listen(1); } }\nconst b = { go() {} };\nnew A().go();", "candidate"),
    *[(f"class A {{ constructor() {{ app.listen(1); }} }}\nclass B extends A {{ {own}() {{ return {{}}; }} }}\nnew B();", "candidate")
      for own in ("'constructor'", '"constructor"', "a = 1\n'constructor'", "go() {} 'constructor'")],
    ("const A = class A { constructor() { app.listen(1); } };\nnew A();", "confirmed"),
    ("class A { constructor() { app.listen(1); } }\nclass B extends A {}\nfunction f(B) { new A(); }\nf(1);", "confirmed"),
    ("switch (2) { case x ? 2 : 3: { if (x) { app.listen(1); } } }", "confirmed"), ("switch (2) { case 1: x ? 2 : { if() { app.listen(1); } }; }", "candidate"),
    ("class A { go() { app.listen(1); } }\nopen().then(A.go);", "candidate"), ("class A { static async go() { app.listen(1); } }\nopen().then(A.go);", "confirmed"),
    ("class A { go() { app.listen(1); } }\nclass B extends A { go() {} }\nnew B().go();", "candidate"),
    ("class A { static go() { app.listen(1); } }\nclass B extends A { static go() {} }\nB.go();", "candidate"),
    ("class A { go() { app.listen(1); } static go() {} static boot() { this.go(); } }\nA.boot();", "candidate"),
    ("class A { go() { app.listen(1); } boot() { f(function () { this.go(); }); } }\nnew A().boot();", "candidate"),
    ("class A { go() { app.listen(1); } boot() { try { this.go(); } catch (e) { } } }\nnew A().boot();", "confirmed"),
    *[(f"class A {{ go() {{ app.listen(1); }} }}\nclass B {{ }}\nfunction boot(A) {{ {use} }}\nboot(B);", "candidate")
      for use in ("new A().go();", "(new A()).go();", "const s = new A(); s.go();")],
    *[(f"class A {{ go() {{ app.listen(1); }} }}\nconst a = new A();\n{change}\na.go();", "candidate")
      for change in ("a.go = () => {};", "Object.assign(a, db);", "A.prototype.go = f;", "A.prototype[k] = f;", "a[k] = f;", "a['go'] = f;", "class B { 'go'() {} }", "class B { [k]() {} }")],
    ("const a = { go() { app.listen(1); }, ...db };\na.go();", "candidate"), ("class A { go() { app.listen(1); } boot() { this.go(); } }\nnew A().boot.call(db);", "candidate"),
    *[(f"class A {{ go() {{ app.listen(1); }} }}\n{use}", status) for use, status in (
        ("(new Date() || new A()).go();", "candidate"), ("(x, new A()).go();", "candidate"), ("(new A() && db).go();", "candidate"),
        ("const a = new A(f(1), 2), port = 3000;\na.go();", "confirmed"), ("const port = 3000, a = new A();\na.go();", "confirmed"),
        ("const a = new A()\n  .db;\na.go();", "candidate"), ("const a = new A() || db;\na.go();", "candidate"), ("const a = new A(1)\na.go()", "confirmed"),
        ("const store = { get() { return 1; }, set(v) {}, static() {} };\nnew A(f(1)).go();", "confirmed"), ("class B { get 'go'() {} }\nnew A().go();", "candidate"), ("class B { static 'go'<T>() {} }\nnew A().go();", "candidate"),
        ("const { A: b } = defaults;\nnew A().go();", "confirmed"), ("function f() { const { b: A } = db;\nnew A().go(); }\nf();", "candidate"))],
    *[(f"class A {{ go() {{ app.listen(1); }} }}\n{other}\nnew A().go();", status) for other, status in (
        ("const s = { load/**/() {} };", "confirmed"), (f"const s = {{ load/*{'x' * 300}*/() {{}} }};", "confirmed"), ("const s = { load   () {} };", "confirmed"),
        (f"const s = {{ go/*{'x' * 300}*/() {{}} }};", "candidate"), ("const s = { async 'go'() {} };", "candidate"), ("const s = { async /**/ 'x' /**/() {} };", "candidate"))],
    ("class A { constructor() { app.listen(1); } }\nclass B extends A { get/**/() {} }\nnew B();", "confirmed"),
    *[(f"class A {{ go() {{ app.listen(1); }} }}\n{use}", status) for use, status in (
        ("let a = new A();\na.go();", "confirmed"), ("let a;\na = new A();\na.go();", "candidate"), ("let a = new A();\n[a] = [db];\na.go();", "candidate"),
        ("let a = new A();\n({ x: a } = db);\na.go();", "candidate"), ("let a = new A();\na &&= null;\na.go();", "candidate"), ("let a = new A();\nfor (a of db) {}\na.go();", "candidate"),
        ("class B { x = new A().go(); }", "candidate"), ("class B { x = new A().go(); }\nnew B();", "confirmed"), ("class B { static x = new A().go(); }", "confirmed"),
        ("class B { y = 1\n static x = new A().go() }", "confirmed"), ("class B { static y = 1\n x = new A().go() }", "candidate"), ("class B { static { new A().go(); } }", "confirmed"),
        ("delete A.prototype.go;\nnew A().go();", "candidate"))],
    *[(f"function go() {{ app.listen(1); }}\n{use}", status) for use, status in (
        ("for (const go of [f]) go();", "candidate"), ("{ const go = f; go(); }", "candidate"), ("{ const go = f; }\ngo();", "confirmed"), ("var go = 5;\ngo();", "candidate"),
        ("function other() { const go = 1; return go; }\ngo();", "confirmed"))],
    ("let go;\ngo = () => app.listen(1);\ngo();", "confirmed"), ("function* go() { app.listen(1); }\ngo();", "candidate"), ("const go = function* () { app.listen(1); };\ngo();", "candidate"),
    ("class A { *go() { app.listen(1); } }\nnew A().go();", "candidate"), ("class A { async *go() { app.listen(1); } }\nnew A().go();", "candidate"),
    ("class A { set go(v) { app.listen(1); } }\nnew A().go();", "candidate"), ("class A { set() { app.listen(1); } }\nnew A().set();", "confirmed"),
    ("const o = { go() { app.listen(1); } }.x;\no.go();", "candidate"), ("const o = { go() { app.listen(1); } }, p = 1;\no.go();", "confirmed"),
    ("class A { x = app.listen(1); }", "candidate"), ("class A { x = app.listen(1); }\nnew A();", "confirmed"), ("app.listen = () => {};\napp.listen(1);", "candidate"),
    *[(f"class A {{ {own}() {{ app.listen(1); }} {more} }}\nconst a = new A();\n{use}", status) for own, more, use, status in (
        ("서버start", "", "a.start();", "candidate"), ("서버start", "", "a.서버start();", "confirmed"), ("서버", "", "a.서버();", "confirmed"), ("é", "", "a.é();", "confirmed"),
        ("e\u0301go", "", "a.go();", "candidate"), ("x\u200dgo", "", "a.go();", "candidate"), ("\\u0078go", "", "a.go();", "candidate"), ("$go", "", "a.go();", "candidate"),
        ("#go", "", "a.go();", "candidate"), ("#go", "boot() { this.#go(); }", "a.boot();", "confirmed"), ("#go", "go() {} boot() { this.go(); }", "a.boot();", "candidate"))],
    ("function 서버go() { app.listen(1); }\ngo();", "candidate"), ("function 서버() { app.listen(1); }\n서버();", "confirmed"), ("const 서버go = () => app.listen(1);\ngo();", "candidate"),
    ("class 서버A { constructor() { app.listen(1); } }\nnew A();", "candidate"), ("const 서버 = app;\n서버.listen(1);", "confirmed"), ("let 서버 = app;\n서버 = db;\n서버.listen(1);", "candidate"),
    *[(f"function go() {{ app.listen(1); }}\n{use}", "candidate") for use in (
        "(go => go())(f);", "(({ go }) => go())(db);", "(({ x: go }) => go())(db);", "(function (go) { go(); })(f);", "try { throw f; } catch (go) { go(); }", "{ const { ...go } = db; go(); }")],
    *[(f"{change}\ns.listen(1);", "candidate") for change in (
        "let s = app;\n[s] = [db];", "let s = app;\n({ s } = db);", "let s = app;\n({ q: s } = db);", "let s = app;\ns &&= db;", "const s = app;\nObject.assign(s, db);", "const s = app;\ns['listen'] = f;")],
    ("{ class app { static listen() {} } app.listen(1); }", "candidate"), ("{ const { ...app } = db; app.listen(1); }", "candidate"),
    ("const s = app;\nObject.assign(s.locals, db);\ncache[1] = 2;\n[db.x] = [1];\ns.listen(1);", "confirmed"),
    *[(f"function {go}() {{ app.listen(1); }}\n{use.replace('go', go)}", status) for go in ("go", "시작") for use, status in (
        ("function main() { function* go() {} go(); }\nmain();", "candidate"), ("function main() { async function*go() {} go(); }\nmain();", "candidate"),
        ("function main(dep = go) { go(); }\nmain();", "confirmed"), ("function main(go = f) { go(); }\nmain();", "candidate"), ("function main({ go: hook }) { go(); }\nmain(db);", "confirmed"),
        ("function main({ hook: go }) { go(); }\nmain(db);", "candidate"), ("function main([{ a: [go] }, b] = db) { go(); }\nmain();", "candidate"), ("function main({ a = go, [go]: b, ...c }) { go(); }\nmain(db);", "confirmed"),
        ("function main({ ...go }) { go(); }\nmain(db);", "candidate"), ("function main(a, ...go) { go(); }\nmain(db);", "candidate"), ("{ const { go = f } = db; go(); }", "candidate"), ("{ const { x = go } = db; go(); }", "confirmed"),
        ("(() => { go = f; })();\ngo();", "candidate"), ("(() => { [go] = [f]; })();\ngo();", "candidate"), ("(() => { let go; go = f; })();\ngo();", "confirmed"), ("{ let go; go?.(); go(); }", "candidate"),
        ("function other() { const a = 1, go = 2; }\ngo();", "confirmed"), ("function other(go = 1) { go = 2; }\ngo();", "confirmed"), ("class B { go = 1; }\ngo();", "confirmed"), ("if (x) { var go = f; }\ngo();", "candidate"),
        ("go &&= f;\ngo();", "candidate"), ("try { throw db; } catch (e) { var { x: go } = db; }\ngo();", "candidate"), ("if (x) { var a = 1, go = f; }\ngo();", "candidate"),
        ("if (x) { go = f; for (const { go } of [db]) { go(); } }\ngo();", "candidate"), ("for (const { go } of [db]) { f(go); }\ngo();", "confirmed"),
        ("function other() { if (x) { var go = f; } go(); }\nother();", "candidate"), ("function other() { if (x) { var go = f; } }\ngo();", "confirmed"))],
    (f"class A {{ x = '{'a' * 420}'; }}\napp.listen(1);", "confirmed"), (f"class A {{ x = '{'a' * 420}'; static y = app.listen(1); }}", "confirmed"),
    ("class A { static\nx = app.listen(1); }", "confirmed"), ("class A { y\nx = app.listen(1); }", "candidate"), ("class A { static y\nx = app.listen(1); }", "candidate"),
    ("function f({ app } = {}) {}\napp.listen(1);", "confirmed"), ("{ const { app = 1 } = db; app.listen(1); }", "candidate"), ("function f(a = app) { app.listen(1); }\nf();", "confirmed"),
    *[(f"const a = {{}};\na.go = () => {{ app.listen(1); }};\n{use}", status) for use, status in (
        ("for (const { a } of [db]) { a.go(); }", "candidate"), ("if (x) { let { q: a } = db; a.go(); }", "candidate"), ("{ a.go(); }", "confirmed"), ("class B { a = f; }\na.go();", "confirmed"), ("a.go();\n({ a = f } = {});", "candidate"))],
    ("function A() {}\nA.prototype.go = function () { app.listen(1); };\nnew A().go();", "confirmed"),
    *[(f"let s = app;\n{change}\ns.listen(1);", status) for change, status in (
        ("({ s } = require('./w.js'));", "candidate"), ("function f(_ = ([s] = [db])) {}\nf();", "candidate"), ("function f([s] = [db]) {}\nf();", "confirmed"), ("function f({ a: { s } = {}, b: [t] = [s] }) {}\nf(db);", "confirmed"),
        ("function f(_ = [[s] = [db]]) {}\nf();", "candidate"), ("[db.s] = [1];", "confirmed"), ("[(s)] = [db];", "candidate"), ("for (s of db) {}", "candidate"), ("s += 1;", "candidate"), ("s++;", "candidate"), ("if (n <= s) {}", "confirmed"))],
    ("{ const { app } = require('./w.js'); app.listen(1); }", "candidate"),
    *[(f"function go() {{ app.listen(1); }}\n{use}\ngo();", status) for use, status in (
        ("[db.go] = [1];", "confirmed"), ("[db[go]] = [1];", "confirmed"), ("({ x: db.go } = db);", "confirmed"), ("for (go of db) {}", "candidate"), ("go++;", "candidate"), ("--go;", "candidate"), ("({ go } = require('./w.js'));", "candidate"))],
    ("class A { static\n= app.listen(1); }", "candidate"), ("class A { static\n= app.listen(1); }\nnew A();", "confirmed"), ("class A { static = app.listen(1); }", "candidate"), ("class A { static static = app.listen(1); }", "confirmed"),
    ("class A { static () { app.listen(1); } }\nnew A().static();", "confirmed"), ("class A { static () { app.listen(1); } }\nA.static();", "candidate"), ("class A { static x = 1\n go() { app.listen(1); } }\nA.go();", "candidate"),
    ("class A { static x = 1\n go() { app.listen(1); } }\nnew A().go();", "confirmed"), ("class A { static async\ngo() { app.listen(1); } }\nnew A().go();", "candidate"),
    ("class A { call() { app.listen(1); } }\nfunction a() {}\nclass B { a = new A(); }\na.call(null);", "candidate"), ("class A { go() { app.listen(1); } }\nclass B { a = 1; }\nconst b = 1, a = new A();\na.go();", "confirmed"),
    *[(f"function go() {{ app.listen(1); }}\nlet i = 0;\n{use}", status) for use, status in (
        ("i++\ngo()", "confirmed"), ("go()\n++i", "confirmed"), ("i\n++go\ngo()", "candidate"), ("i = f(++go);\ngo()", "candidate"), ("go ++;\ngo()", "candidate"), ("if (i == 0) ++go;\ngo()", "candidate"), ("while (f()) --go;\ngo()", "candidate"), ("i++ + go();", "confirmed"), ("i--\ngo()", "confirmed"))],
    ("let i = 0;\napp\n++i\napp.listen(1);", "confirmed"), ("let i = 0;\ni++\napp.listen(1);", "confirmed"), ("app\n++app\napp.listen(1);", "candidate"),
    ("app.listen < limit > (1);", "unknown"), ("const a = !{ b: { if() { app.listen(1); } } };", "candidate"),
    ("class A extends f(Object) { constructor() { super(); app.listen(1); } }\nnew A();", "confirmed"),
    ("for (const q of [1]) { f({ for() { app.listen(1); } }); }", "candidate"), ("if (x) { class A { static if() { app.listen(1); } } }", "candidate"),
    ("class A { static if() { app.listen(1); } }\nA.if();", "confirmed"), ("class A { go() { app.listen(1); } }\nA.go?.();", "candidate"),
    ("class A { go() { app.listen(1); } }\nconst b = { go() {} };\nb.go();", "candidate"),
    ("new (class { constructor() { app.listen(1); } })();", "confirmed"), ("new class { constructor() { app.listen(1); } }();", "confirmed"),
    *[(f"i{mark}++/prefix; app.listen(1)/.lastIndex;", "candidate") for mark in ("\u2028", "\u2029", "\r", "/*\u2028*/")],
    ("const s = 'a\u2028b';\napp.listen(1);", "confirmed"), ("i++;\r\napp.listen(1);", "confirmed"),
    ("if (x) { app.listen(1); }", "confirmed"), ("try { f(); } catch (e) { app.listen(1); }", "confirmed"),
    ("const n = i++ / 2 / 3;\napp.listen(1);", "confirmed"), ("const n = a[0]-- / 2 / 3;\napp.listen(1);", "confirmed"),
    ("i\n++/prefix; app.listen(1)/.lastIndex;", "candidate"), ("if (x) ++/prefix; app.listen(1)/.lastIndex;", "candidate"),
])
def test_methods_named_like_keywords_and_postfix_updates(tmp_path, source, status):
    assert _plain_node(tmp_path, f'import {{ app }} from "./h.js";\n{source}\n', 'import { Server } from "http";\nexport const app = new Server();\n')[0] == status


@pytest.mark.parametrize("source, status", [
    ("{ const { app } = require('./w'); f(app); }\napp.listen(1);", "confirmed"), ("{ const { app } = require('./w'); app.listen(1); }", "candidate"),
    ("function g() { const { app } = require('./w'); app.listen(1); }\ng();", "candidate"), ("function g() { let { app } = require('./w'); }\ng();\napp.listen(1);", "confirmed"),
    ("if (x) { var { app } = require('./w'); }\napp.listen(1);", "candidate"),
    ("{ const { listen } = require('./w'); app. /* replace */ listen = listen; }\napp.listen(1);", "candidate"), ("{ const { listen } = require('./w'); app\n.listen(1); }", "confirmed"), ("{ const { app } = require('./h'); app.listen(1); }", "confirmed")])
def test_a_name_loaded_in_a_block_stays_there(tmp_path, source, status):
    files = {"package.json": '{"scripts": {"start": "node server.js"}}', "server.js": f"const {{ Server }} = require('http');\nvar app = new Server();\n{source}\n",
             "w.js": "exports.app = { listen() {} };\n", "h.js": "const { Server } = require('http');\nexports.app = new Server();\n"}
    assert _stack(tmp_path, files)["fields"]["is_server"]["status"] == status


@pytest.mark.parametrize("exported, status", [
    ("exports.app = app;", "confirmed"), ("exports.app = void 0;\nexports.app = app;", "confirmed"), ("exports.app = exports.other = void 0;\nexports.app = app;", "confirmed"),
    ("exports = module.exports = {};\nexports.app = app;", "confirmed"), ("module.exports = {};\nmodule.exports.app = app;", "confirmed"), ("module.exports = { app };", "confirmed"),
    ("exports.app = app;\nexports.app = other;", "candidate"), ("module.exports = { app };\nmodule.exports.app = other;", "candidate"), ("exports.app = app;\nmodule.exports = { app: other };", "candidate"),
    ("module.exports = { app };\nmodule.exports = { app: other };", "candidate"), ("module.exports = { app, app: other };", "candidate"), ("module.exports = { app, ...other };", "candidate"), ("module.exports = { ...other, app };", "confirmed"), ("module.exports = { ...other, app, ...other };", "candidate"),
    ("module.exports = { ...Object.assign(defaults, app, other) };", "candidate"), ("module.exports = { ...Object.assign(defaults, other), app };", "confirmed"), ("module.exports = { app, 'app': other.app };", "candidate"),
    ("module.exports = { app, [key]: other.app };", "candidate"), ("module.exports = { app, port: f(1, 2) };", "confirmed"), ("exports.app = app;\ndelete exports[key];", "candidate"), ("exports.app = app;\n++exports[key];", "candidate"),
    ("exports.app = app;\nexports[a[b[0]]] = other.app;", "candidate"), ("module.exports = exports;\nmodule.exports.app = app;\nexports.app = other.app;", "candidate"), ("module.exports = exports;\nexports.app = app;", "confirmed"),
    ("module.exports = exports = {};\nexports.app = app;", "confirmed"), ("exports.app = app;\nconst alias = exports;\nalias.app = other.app;", "candidate"), ("exports.app = app;\nconst alias = module;\nalias.exports = other;", "candidate"),
    ("module.exports = { app };\n({ exports: module.exports } = { exports: other });", "candidate"), ("module.exports = { app };\nif (require.main === module) { f(); }", "confirmed"), ("module.exports = { app };\nmodule.exports.app.x = 1;", "confirmed"),
    ("__exportStar(require('./other'), exports);\nexports.app = app;", "confirmed"), ("exports.app = app;\nexports.app ||= other.app;", "candidate"), ("exports.app = app;\nfor (exports.app of [other.app]) {}", "candidate"),
    ("exports.app = app;\nthis.app = other.app;", "candidate"), ("exports.app = app;\nfunction Thing() { this.app = 1; }\nclass Other { app() { this.app = 1; } }", "confirmed"),
    ("exports.app = app;\nconst kept = exports[key];", "confirmed"), ("exports.app = app;\nexports[keys[0]] = other;", "candidate"),
    ('"use strict";\nObject.defineProperty(exports, "__esModule", { value: true });\nexports.app = void 0;\nexports.app = app;', "confirmed"), ('exports.app = app;\nObject.defineProperty(exports, "app", { value: other });', "candidate"),
    ("exports.app = app;\nexports.other = other;\nmodule.exports = exports.other;", "candidate"), ("exports.app = app;\nexports.other = other;\nmodule.exports = exports['other'];", "candidate"),
    ("exports.app = app;\nexports.other = other;\nmodule.exports = exports\n  .other;", "candidate"), ("exports.app = app;\nmodule.exports = exports || {};", "candidate"),
    ("exports = module.exports.other;\nexports.app = app;", "candidate"), ("exports.app = app;\ndelete (exports[key]);", "candidate"), ("exports.app = app;\n(exports[key]) = other.app;", "candidate"),
    ("exports.app = app;\n((exports.app)) = other.app;", "candidate"), ("exports.app = app;\n(exports[key])++;", "candidate"), ("exports.app = app;\nfor ((exports[key]) of [other.app]) {}", "candidate"),
    ("exports.app = app;\nconst kept = (exports[key]);", "confirmed"), ("exports.app = app;\nf((exports.app));", "confirmed"), ("exports.app = app;\ndelete (this[key]);", "candidate"),
    ("exports.app = app;\nconst self = this;\nself.app = other.app;", "candidate"), ("exports.app = app;\nObject.assign(exports.app, { listen() {} });", "candidate"),
    ("var load = (this && this.__importDefault) || function (m) { return m; };\nexports.app = app;", "confirmed"),
    ("Object.defineProperty(exports, 'me', { get() { return this; } });\nmodule.exports = exports.me;\nmodule.exports.app = app;\nexports.app = other.app;", "candidate"),
    ("exports.me = function () { return this; };\nconst same = exports.me();\nmodule.exports = same;\nmodule.exports.app = app;\nexports.app = other.app;", "candidate"),
    ("module.exports.app = app;\nmodule.exports = { app };", "confirmed"), ("module.exports.app = other.app;\nmodule.exports = { app };", "confirmed"), ("exports.app = other.app;\nexports = module.exports = { app };", "confirmed"),
    ("module.exports.app = app;\nmodule.exports = {};\nmodule.exports.app = app;", "confirmed"), ("function late() { module.exports.app = other.app; }\nmodule.exports = { app };\nlate();", "candidate"),
    ("module.exports.app = app;\nmodule.exports = { app: other.app };", "candidate"), ("module.exports = { app };\nexports.app = other.app;", "confirmed"),
    ("module.exports.app = other.app;\nif (process.env.ENABLE_HTTP === '1') module.exports = { app };", "candidate"), ("module.exports.app = other.app;\nif (on) { module.exports = { app }; }", "candidate"),
    ("module.exports.app = other.app;\non && (module.exports = { app });", "candidate"), ("module.exports.app = other.app;\nif (!on) return;\nmodule.exports = { app };", "candidate"),
    ("module.exports.app = other.app;\nif (on) f();\nelse module.exports = { app };", "candidate"), ("module.exports.app = other.app;\ntry { f(); module.exports = { app }; } catch {}", "candidate"),
    ("if (on) module.exports = { app };\nexports.app = other.app;", "candidate"), ("module.exports = { app } && other;", "candidate"),
    ("module.exports.app = other.app;\nif (on) { f(); }\nfunction g() { return 1; }\nmodule.exports = { app };", "confirmed"),
    ("module.exports = { app: other.app } && other;\nif (on) module.exports.app = app;", "candidate"), ("module.exports = other;\nif (on) module.exports.app = app;", "candidate"),
    ("module.exports = { ...other };\nif (on) return;\nmodule.exports.app = app;", "candidate"), ("module.exports = { ...other };\nmodule.exports.app = app;", "confirmed"),
    ("module.exports.app = other.app\nmodule.exports = { app }", "confirmed"), ("module.exports.app = other.app\nf()\nmodule.exports = { app }", "confirmed"), ("module.exports.app = 'x'\nmodule.exports = { app }", "confirmed"),
    ("module.exports.app = other.app\nif (on)\n  module.exports = { app }", "candidate"), ("module.exports.app = other.app\nif (on) f()\nelse\n  module.exports = { app }", "candidate"),
    ("module.exports.app = other.app\non &&\n  (module.exports = { app })", "candidate"),
    (f"module.exports.app = other.app;\nif /*{'x' * 210}*/ (on)\n  module.exports = {{ app }};", "candidate"), (f"exports.app = app;\nfor /*{'x' * 210}*/ (exports.app of [other.app]) {{}}", "candidate"),
    (f"exports.app = app;\nObject.assign /*{'x' * 210}*/ (exports.app, {{ listen() {{}} }});", "candidate"), (f"exports.app = app;\ndelete /*{'x' * 210}*/ exports[key];", "candidate"),
    ("module.exports = { saved: other }.saved;\nif (on) module.exports.app = app;", "candidate"), ("module.exports = { app, saved: other }.saved;", "candidate"),
    ("module.exports = { saved: other }.saved;\nmodule.exports.app = app;", "confirmed"),
    ("module.exports.app = other.app;\nconst label = `ready`\nmodule.exports = { app };", "confirmed"), ("module.exports.app = other.app;\non && // `x`\nmodule.exports.f(module.exports = { app });", "candidate"),
    ("module.exports.app = app;\nmodule.exports = { ...other };", "candidate"), ("exports.app = app;\nexports = module.exports = {};", "candidate"),
    ("module.exports = {};\nexports.app = app;\nexports = module.exports;", "candidate"), ("module.exports = {};\nexports = module.exports;\nexports.app = app;", "confirmed"),
    ("exports.app = app;\nmodule.exports = exports;", "confirmed"), ("exports.app = app;\nObject.assign((exports[key]), { listen() {} });", "candidate"),
    ("module.exports.app = other.app\nconst limit = 1.\nif (on)\n  module.exports = { app }", "candidate"), ("module.exports.app = other.app\nlet n = 0.\nwhile (on)\n  module.exports = { app }", "candidate"),
    ("module.exports.app = other.app\nconst limit = 1.\nmodule.exports = { app }", "confirmed"), ("module.exports.app = other.app\nlet n = 1\nn++\nmodule.exports = { app }", "confirmed"),
    (f"let n = 1\nn++\n/* {'x' * 210} */\nexports.app = app;", "confirmed"), ("let n = 1\nn++\nexports.app = app;", "confirmed"), ("const n = [1]\nn[0]--\nexports.app = app;", "confirmed"),
    ("exports.app = app;\nconst limit = 08.\nif (on) ++\nexports.app;", "candidate"), ("module.exports.app = other.app\nconst limit = 08.\nmodule.exports = { app }", "confirmed"),
    ("module.exports.app = other.app\nlet n = 1\nif (on) throw n++\nmodule.exports = { app }", "candidate"), ("module.exports.app = other.app;\nif (on) throw 1.\nmodule.exports = { app };", "candidate"),
    ("module.exports.app = other.app;\nif (on) throw new Error('x');\nmodule.exports = { app };", "candidate"), ("module.exports.app = other.app;\nfunction g() { throw 1; }\nmodule.exports = { app };", "confirmed"),
    ("module.exports.app = other.app;\ntry { if (on) f(); } catch (err) { throw err; }\nmodule.exports = { app };", "candidate"), ("module.exports.app = other.app;\ntry { if (on) f(); } catch (err) { return; }\nmodule.exports = { app };", "candidate"),
    ("module.exports.app = other.app;\ntry { f(); } catch (err) { g(err); }\nmodule.exports = { app };", "confirmed"), ("module.exports.app = other.app;\nfunction g() { try { f(); } catch (err) { throw err; } }\nmodule.exports = { app };", "confirmed"),
    ("module.exports.app = other.app;\nconst options = { throw: false, return : 1 };\nmodule.exports = { app };", "confirmed"), ("module.exports.app = other.app;\nconst options = { throw: false };\nif (on) throw 1;\nmodule.exports = { app };", "candidate"),
    ("if (!process.env.KEY) throw new Error('x');\nmodule.exports = { app };", "confirmed"), ("if (!process.env.KEY) throw new Error('x');\nexports.app = app;", "confirmed"),
    ("exports.app = app;\n++exports.app;", "candidate"), ("exports.app = app;\nif (on) ++\nexports.app;", "candidate"), ("exports.app = app;\nlet n = 1\nn\n++\nexports.app;", "candidate"),
    ("exports.app = app;\nlet n = exports.app\n++n;", "confirmed"), ("exports.app = app;\nexports.app++;", "candidate"),
    ("module.exports = { app };\nmodule.exports['app'] = other;", "candidate"), ("module.exports = { app };\nObject.assign(module.exports, other);", "candidate"), ("app.listen = () => {};\nmodule.exports = { app };", "candidate"),
])
def test_an_export_changed_later_is_not_a_server(tmp_path, exported, status):
    files = {"package.json": '{"scripts": {"start": "node server.js"}}', "server.js": 'const { app } = require("./h");\napp.listen(1);\n',
             "h.js": f'const {{ Server }} = require("http");\nconst app = new Server();\nconst other = {{ app: {{ listen() {{}} }} }};\n{exported}\n'}
    found = _stack(tmp_path, files)["fields"]["is_server"]["status"]
    assert found == "confirmed" if status == "confirmed" else found != "confirmed"


@pytest.mark.parametrize("source", [
    "class A { go() { app.listen(1); } }\nconst a = new A < limit > (1), port = 3000;\nif (typeof a === 'object') a.go();",
    "class A { go() { app.listen(1); } }\nconst a = new A();\na.go < limit > (1);", "class A { constructor() { app.listen(1); } }\nf(A < limit > (1));\nnew A < limit > (1);",
    "function go() { app.listen(1); }\ngo < limit > (1);", "open().then < limit > (() => app.listen(1));"])
def test_a_comparison_in_javascript_is_not_a_type_argument(tmp_path, source):
    """`new A < b > (1)`은 JavaScript에서는 비교식이고, TypeScript에서는 형식 인자를 준 호출이다."""
    found = {}
    for end in ("js", "ts"):
        (tmp_path / f"server.{end}").write_text(f'import {{ app }} from "./h";\n{source}\n')
        (tmp_path / f"h.{end}").write_text('import { Server } from "http";\nexport const app = new Server();\n')
        found[end] = _node_serve_line(_Files(tmp_path.resolve(), []), f"server.{end}")[1]
        (tmp_path / f"h.{end}").unlink()
    # `new A < b > (1)`은 비교하기 전에 `A`를 만든다
    assert found == {"js": "constructor" in source, "ts": True}


@pytest.mark.parametrize("call, status", [("const n = +(boot());", "confirmed"), ("const n = 1 +(boot());", "confirmed"), ("const n = + (boot());", "confirmed"),
                                          ("logger?.info(`${boot()}`);", "candidate"), ("logger?.info(+(`${boot()}`));", "candidate")])
def test_a_plus_before_a_bracket_is_not_a_template(tmp_path, call, status):
    source = f'import {{ app }} from "./h.js";\nfunction boot() {{ app.listen(1); return 1; }}\n{call}\n'
    assert _plain_node(tmp_path, source, 'import { Server } from "http";\nexport const app = new Server();\n')[0] == status


def test_an_example_inside_a_template_is_not_an_import(tmp_path):
    source = "const http = require('http');\nf(`${f(`\nconst app = require('express')();\n`)}`);\nhttp.createServer().listen(1);\n"
    fields = _stack(tmp_path, {"package.json": '{"scripts": {"start": "node server.js"}}', "server.js": source})["fields"]
    assert fields["framework"]["status"] != "confirmed" and fields["is_server"]["status"] == "confirmed"


@pytest.mark.parametrize("source", [
    "class A { go() { app.listen(1); } " + "".join(f"m{n}() {{ this.m{n + 1}(); }} " for n in range(400)) + "}\nnew A().go();",
    "function run() { a.run(); }\n" * 600 + "app.listen(1);"], ids=["methods", "same_name"])
def test_many_methods_do_not_slow_the_call_check(tmp_path, source):
    started = time.perf_counter()
    found, _ = _plain_node(tmp_path, f'import {{ app }} from "./h.js";\n{source}\n', 'import { Server } from "http";\nexport const app = new Server();\n')
    assert found == "confirmed" and time.perf_counter() - started < 5


def test_a_long_comment_does_not_slow_the_timer_check(tmp_path):
    source = "globalThis.appReady = true;\n/*" + "x" * 15_000 + "*/\n" + "setImmediate(() => f());\n" * 12 + "setImmediate(() => app.listen(1));"
    started = time.perf_counter()
    found, _ = _plain_node(tmp_path, f'import {{ app }} from "./h.js";\n{source}\n', 'import { Server } from "http";\nexport const app = new Server();\n')
    assert found == "confirmed" and time.perf_counter() - started < 1


# ---- 건너뛸 폴더(#487 1번) ----
@pytest.mark.parametrize("folder", sorted(SKIPPED_DIRS))
def test_an_app_only_in_a_skipped_folder_is_not_a_confirmed_server(tmp_path, folder):
    (tmp_path / folder).mkdir()
    (tmp_path / "requirements.txt").write_text("fastapi\n", encoding="utf-8")
    (tmp_path / folder / "main.py").write_text(FASTAPI, encoding="utf-8")
    server = analyze_stack(tmp_path)["fields"]["is_server"]
    assert server["status"] == "candidate" and all(e["path"] == "requirements.txt" for c in server["candidates"] for e in c["evidence"]), server


@pytest.mark.parametrize("folder", sorted(SKIPPED_DIRS))
def test_a_function_only_in_a_skipped_folder_does_not_decide_the_runtime(tmp_path, folder):
    (tmp_path / folder).mkdir()
    (tmp_path / folder / "lambda_function.py").write_text("def lambda_handler(event, context):\n    return 1\n", encoding="utf-8")
    fields = analyze_stack(tmp_path)["fields"]
    assert {(field["status"], field["reason"]) for field in fields.values()} == {("unknown", "no_runtime_evidence")}, fields


def test_a_start_command_still_reads_the_file_it_names_in_a_skipped_folder(tmp_path):
    (tmp_path / "build").mkdir()
    (tmp_path / "requirements.txt").write_text("fastapi\nuvicorn\n", encoding="utf-8")
    (tmp_path / "build" / "main.py").write_text(FASTAPI + "\nif __name__ == \"__main__\":\n    import uvicorn\n    uvicorn.run(app)\n", encoding="utf-8")
    (tmp_path / "Dockerfile").write_text('FROM python:3.12\nWORKDIR /app\nCOPY . .\nCMD ["python", "build/main.py"]\n', encoding="utf-8")
    server = analyze_stack(tmp_path)["fields"]["is_server"]
    assert server["value"] is True and "build/main.py" in {e["path"] for e in server["evidence"]}, server


# ---- 해석하지 못한 시작 명령(#526) ----
SPRING_BUILD = "dependencies {\n    implementation 'org.springframework.boot:spring-boot-starter-web'\n}\n"
SPRING_MAIN = "package com.example;\n\n@SpringBootApplication\npublic class App {\n}\n"
PYTHON_APP = ({"requirements.txt": "flask\n", "app.py": FLASK}, ("app.py", 1))
NODE_APP = ({"package.json": '{"dependencies": {"express": "^4"}}\n', "server.js": SERVER_JS}, ("server.js", 3))
JAVA_APP = ({"build.gradle": SPRING_BUILD, "src/main/java/com/example/App.java": SPRING_MAIN}, ("build.gradle", 2))


def _cmd(line):
    return {"Dockerfile": f"FROM scratch\nCOPY . .\n{line}\n"}


def _guessed(tmp_path, app, files, status, reason=None):
    """흔한 이름의 진입 파일이 근거로 남는지와 확정 여부."""
    base, line = app
    item = _stack(tmp_path, {**base, **files})["fields"]["is_server"]
    _check(item, status, True if status == "confirmed" else [True], reason)
    proof = item["evidence"] if status == "confirmed" else item["candidates"][0]["evidence"]
    assert [(e["path"], e["line_start"]) for e in proof] == [line]


@pytest.mark.parametrize("app", [PYTHON_APP, NODE_APP, JAVA_APP])
def test_without_a_start_command_the_usual_entry_file_still_confirms(tmp_path, app):
    _guessed(tmp_path, app, {}, "confirmed")


@pytest.mark.parametrize("app", [PYTHON_APP, NODE_APP, JAVA_APP])
@pytest.mark.parametrize("command", [
    "CMD python migrate.py && python worker.py", 'CMD ["./start.sh"]', 'ENTRYPOINT ["sh", "-c", "exec run-it"]', "CMD python $APP",
])
def test_a_start_command_that_cannot_be_read_leaves_the_server_a_candidate(tmp_path, app, command):
    """그 명령이 옆에 있는 앱 파일을 띄우는지는 알 수 없다. 앱 파일의 줄은 근거로 남긴다."""
    _guessed(tmp_path, app, _cmd(command), "candidate", "server_code_unverified")


def test_a_heredoc_mark_in_a_build_argument_does_not_hide_the_start_command(tmp_path):
    _guessed(tmp_path, PYTHON_APP, _cmd('RUN ["echo", "<<EOF"]\nCMD python migrate.py && python worker.py'), "candidate", "server_code_unverified")


@pytest.mark.parametrize("line, end", [("RUN cat <<BUILD-SCRIPT", "BUILD-SCRIPT"), ("COPY <<FIRST in<< <<PAYLOAD /tmp/", "PAYLOAD")])
def test_a_command_inside_a_build_heredoc_is_not_the_start_command(tmp_path, line, end):
    first = "\nFIRST" if "FIRST" in line else ""
    body = f'CMD python migrate.py && python worker.py\n{line}{first}\nCMD ["python", "app.py"]\n{end}'
    served = ({"requirements.txt": "flask\n", "app.py": FLASK + "app.run()\n"}, ("app.py", 1))
    _guessed(tmp_path, served, _cmd(body), "candidate", "server_code_unverified")


@pytest.mark.parametrize("first, copied, status", [
    ("--require=./setup.js", "--no-warnings", "candidate"), ("--no-warnings", "--require=./setup.js", "candidate"), ("--no-warnings", "--trace-warnings", "confirmed"),
])
def test_node_options_are_checked_in_every_reading_of_the_dockerfile(tmp_path, first, copied, status):
    docker = f'FROM node:20\nWORKDIR /app\nCOPY . .\nENV NODE_OPTIONS={first}\nCOPY in<< <<EOF /tmp/\nENV NODE_OPTIONS={copied}\nEOF\nCMD ["node", "server.js"]\n'
    files = {"package.json": '{"dependencies": {"express": "^4"}}\n', "server.js": SERVER_JS, "Dockerfile": docker}
    assert _stack(tmp_path, files)["fields"]["is_server"]["status"] == status


@pytest.mark.parametrize("line", ["RUN cat <<EOF > /x", "COPY in<< <<EOF /tmp/"])
@pytest.mark.parametrize("folder, status", [("/worker", "candidate"), ("/app", "confirmed")])
def test_a_folder_written_in_a_heredoc_does_not_move_the_start_command(tmp_path, line, folder, status):
    """같은 `node server.js`라도 `/worker`에서는 배치 파일이 돈다. 본문의 `WORKDIR /app`은 실행 폴더가 아니다."""
    docker = (f'FROM node:20\nWORKDIR {folder}\nCOPY worker/ /worker/\nCOPY . /app/\n{line}\nWORKDIR /app\n'
              'CMD ["node", "server.js"]\nEOF\nCMD ["node", "server.js"]\n')
    files = {"package.json": '{"dependencies": {"express": "^4"}}\n', "server.js": SERVER_JS, "worker/server.js": "console.log(1)\n", "Dockerfile": docker}
    assert _stack(tmp_path, files)["fields"]["is_server"]["status"] == status


def test_an_image_read_differently_is_not_a_settled_version(tmp_path):
    docker = 'FROM python:3.12\nCOPY in<< <<EOF /tmp/\nFROM python:3.11\nEOF\nCMD ["python", "app.py"]\n'
    version = _stack(tmp_path, {"requirements.txt": "flask\n", ".python-version": "3.12\n", "app.py": FLASK, "Dockerfile": docker})["fields"]["version"]
    _check(version, "candidate", ["3.11", "3.12"], "conflicting_evidence")


def test_a_package_script_with_two_steps_leaves_the_server_a_candidate(tmp_path):
    _guessed(tmp_path, NODE_APP, {"package.json": _package("node migrate.js && node worker.js")}, "candidate", "server_code_unverified")


def test_an_unread_dockerfile_may_hide_a_start_command(tmp_path):
    """시작 명령이 적히는 파일을 읽지 못하면 명령이 없다고 볼 수 없다."""
    _guessed(tmp_path, PYTHON_APP, {"Dockerfile": "#" * 3_000_000}, "candidate", "server_code_unverified")


def test_an_unread_command_beside_an_app_only_in_a_skipped_folder_uses_the_dependency(tmp_path):
    fields = _stack(tmp_path, {"requirements.txt": "flask\n", "tests/app.py": FLASK, **_cmd('CMD ["./start.sh"]')})["fields"]
    _check(fields["is_server"], "candidate", [True], "server_code_unverified")
    assert {e["path"] for e in fields["is_server"]["candidates"][0]["evidence"]} == {"requirements.txt"}
