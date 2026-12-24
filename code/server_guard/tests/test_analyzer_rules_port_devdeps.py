"""①-A 규칙 분석기 — 주석·문자열 속 포트를 확정하지 않고, 개발용 의존성의 DB 드라이버를 근거로 삼지 않는다.

두 방향을 함께 본다: **틀린 값을 채우지 않는 것**과, 지금 맞히던 값이 **그대로 잡히는 것**."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from server_guard.analyzer_rules import analyze_rules


def put(root: Path, files: dict[str, str]) -> Path:
    for name, content in files.items():
        p = root / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
    return root


def flask_app(tmp_path: Path, body: str, extra: dict[str, str] | None = None):
    files = {"requirements.txt": "flask\n", "app.py": "from flask import Flask\napp = Flask(__name__)\n" + body}
    return analyze_rules(put(tmp_path, {**files, **(extra or {})}))


def express_app(tmp_path: Path, body: str, extra: dict[str, str] | None = None):
    files = {"package.json": json.dumps({"name": "x", "dependencies": {"express": "^4.0.0"}}),
             "server.js": 'const express = require("express");\nconst app = express();\n' + body}
    return analyze_rules(put(tmp_path, {**files, **(extra or {})}))


def evidence(profile, field: str):
    return next((e for e in profile.evidence if e.field == field), None)


# ---- 포트: Python ----
@pytest.mark.parametrize("noise", [
    "# app.run(port=8080)\n",
    '"""실행 예: app.run(port=8080)"""\n',
    'HELP = "app.run(port=8080)"\n',
    "# sock.listen(8080)\n",
])
def test_a_python_port_in_a_comment_or_string_is_not_taken(tmp_path, noise):
    p = flask_app(tmp_path, noise + "app.run()\n")
    assert p.port == "unknown" and evidence(p, "port") is None


def test_the_real_python_port_wins_over_an_earlier_commented_one(tmp_path):
    p = flask_app(tmp_path, "# app.run(port=8080)\napp.run(port=5000)\n")
    assert p.port == 5000 and evidence(p, "port").value == "app.run(port=5000)"


def test_a_commented_python_port_falls_back_to_dockerfile_expose(tmp_path):
    p = flask_app(tmp_path, "# app.run(port=8080)\napp.run()\n", {"Dockerfile": "FROM python:3.12\nEXPOSE 8000\n"})
    assert p.port == 8000 and evidence(p, "port").path == "Dockerfile"


@pytest.mark.parametrize("body", [
    'app.run(host="0.0.0.0", port=5000)\n',
    'app.run(\n    host="0.0.0.0",\n    port=5000,\n)\n',
    'if __name__ == "__main__":\n    app.run(port=5000, debug=True)\n',
])
def test_literal_python_ports_that_were_found_before_are_still_found(tmp_path, body):
    p = flask_app(tmp_path, body)
    assert p.port == 5000
    assert evidence(p, "port").value in (tmp_path / "app.py").read_text(encoding="utf-8")   # 근거는 원문 그대로


def test_the_first_literal_python_port_in_the_file_is_kept(tmp_path):
    p = flask_app(tmp_path, 'if __name__ == "__main__":\n    app.run(port=5001)\napp.run(port=5002)\n')
    assert p.port == 5001                                                                    # 트리 순회 순서가 아니라 글의 순서


@pytest.mark.parametrize("body", ["app.run(port=PORT)\n", "app.run(port=True)\n", "worker.run(port=5000)\n"])
def test_python_calls_that_are_not_a_literal_app_port_stay_unknown(tmp_path, body):
    assert flask_app(tmp_path, body).port == "unknown"


# ---- 포트: JavaScript ----
@pytest.mark.parametrize("noise", [
    "// app.listen(8080)\n",
    "/* 예전 설정\napp.listen(8080)\n*/\n",
    'const help = "app.listen(8080)";\n',
    "const help = `app.listen(8080)`;\n",
])
def test_a_node_port_in_a_comment_or_string_is_not_taken(tmp_path, noise):
    p = express_app(tmp_path, noise + "app.listen(process.env.PORT);\n")
    assert p.kind == "web_app" and p.port == "unknown" and evidence(p, "port") is None


def test_the_real_node_port_wins_over_an_earlier_commented_one(tmp_path):
    p = express_app(tmp_path, "// app.listen(8080)\napp.listen(3000);\n")
    assert p.port == 3000 and evidence(p, "port").value == ".listen(3000"


def test_a_commented_node_port_falls_back_to_dockerfile_expose(tmp_path):
    p = express_app(tmp_path, "// app.listen(8080)\napp.listen(process.env.PORT);\n", {"Dockerfile": "FROM node:22\nEXPOSE 4000\n"})
    assert p.port == 4000


# ---- DB: 개발용 의존성 ----
def node_db(tmp_path: Path, dependencies: dict[str, str], dev: dict[str, str]):
    manifest = {"name": "x", "dependencies": {"express": "^4.0.0", **dependencies}, "devDependencies": dev}
    return analyze_rules(put(tmp_path, {"package.json": json.dumps(manifest),
                                        "server.js": 'const e = require("express");\ne().listen(3000);\n'}))


@pytest.mark.parametrize("driver", ["pg", "pg-promise", "mysql2", "mongoose"])
def test_a_database_driver_only_in_dev_dependencies_is_not_evidence(tmp_path, driver):
    p = node_db(tmp_path, {}, {driver: "^1.0.0"})
    assert (p.needs.db, p.needs.db_engine) == ("unknown", "unknown")
    assert evidence(p, "needs.db") is None and evidence(p, "needs.db_engine") is None


def test_a_dev_dependency_driver_does_not_make_the_runtime_engine_ambiguous(tmp_path):
    p = node_db(tmp_path, {"mysql2": "^3.0.0"}, {"pg": "^8.0.0"})
    assert (p.needs.db, p.needs.db_engine) == ("sql", "mysql")


def test_a_driver_in_both_sections_is_read_from_dependencies(tmp_path):
    p = node_db(tmp_path, {"pg": "^8.0.0"}, {"pg": "^7.0.0"})
    assert (p.needs.db_engine, evidence(p, "needs.db_engine").value) == ("postgres", '"pg": "^8.0.0"')


def test_a_framework_listed_in_dev_dependencies_is_still_read(tmp_path):
    """DB 판정만 좁힌다 — 프레임워크 판정은 지금처럼 두 구역을 모두 본다."""
    p = analyze_rules(put(tmp_path, {"package.json": json.dumps({"name": "x", "devDependencies": {"express": "^4.0.0"}}),
                                     "server.js": 'const e = require("express");\ne().listen(3000);\n'}))
    assert p.framework == "express"
