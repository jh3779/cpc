"""①-A 규칙 분석기 시험. S0 2절 예시 A(웹앱)·예시 B(함수)와 모호·정적 사이트 사례를 검증한다."""
from pathlib import Path

from server_guard.analyzer_rules import analyze_rules


def _write(root: Path, name: str, content: str) -> None:
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def test_example_a_flask_postgres(tmp_path: Path) -> None:
    root = tmp_path / "todo-app"
    _write(root, "requirements.txt", "flask==3.0.0\npsycopg2-binary==2.9.9\n")
    _write(root, "app.py", "from flask import Flask\napp = Flask(__name__)\napp.run(port=5000)\n")

    profile = analyze_rules(root)

    assert profile.kind == "web_app"
    assert profile.runtime == "python"
    assert profile.framework == "flask"
    assert profile.entry == "app.py"
    assert profile.port == 5000
    assert profile.needs.db == "sql"
    assert profile.needs.db_engine == "postgres"
    fields = {e.field for e in profile.evidence}
    assert {"framework", "port", "needs.db", "needs.db_engine"} <= fields


def test_example_b_lambda_function(tmp_path: Path) -> None:
    root = tmp_path / "resize-fn"
    _write(root, "lambda_function.py", "def lambda_handler(event, context):\n    return event\n")

    profile = analyze_rules(root)

    assert profile.kind == "function"
    assert profile.runtime == "python"
    assert profile.entry == "lambda_function.py"
    assert profile.needs.db == "unknown"
    kind_evidence = [e for e in profile.evidence if e.field == "kind"]
    assert kind_evidence and "lambda_handler" in kind_evidence[0].value


def test_express_node_app(tmp_path: Path) -> None:
    root = tmp_path / "api-node"
    _write(root, "package.json", '{"dependencies": {"express": "^4.18.2"}}')
    _write(root, "server.js", "const app = require('express')();\napp.listen(3000);\n")

    profile = analyze_rules(root)

    assert profile.kind == "web_app"
    assert profile.runtime == "node"
    assert profile.framework == "express"
    assert profile.port == 3000


def test_port_falls_back_to_dockerfile_expose(tmp_path: Path) -> None:
    root = tmp_path / "docker-web"
    _write(root, "requirements.txt", "flask==3.0.0\n")
    _write(root, "app.py", "from flask import Flask\napp = Flask(__name__)\n")
    _write(root, "Dockerfile", "FROM python:3.12-slim\nEXPOSE 3000\nCMD [\"python\", \"app.py\"]\n")

    profile = analyze_rules(root)

    assert profile.port == 3000
    port_evidence = [e for e in profile.evidence if e.field == "port"]
    assert port_evidence and "Dockerfile" in port_evidence[0].path


def test_ambiguous_both_signals_stays_unknown(tmp_path: Path) -> None:
    root = tmp_path / "mixed"
    _write(root, "requirements.txt", "flask==3.0.0\n")
    _write(root, "app.py", "app.run(port=5000)\n")
    _write(root, "lambda_function.py", "def lambda_handler(event, context):\n    return event\n")

    profile = analyze_rules(root)

    assert profile.kind == "unknown"


def test_static_site_detected(tmp_path: Path) -> None:
    root = tmp_path / "landing"
    _write(root, "index.html", "<html></html>")
    _write(root, "style.css", "body {}")

    profile = analyze_rules(root)

    assert profile.kind == "static_site"


def test_empty_folder_is_unknown(tmp_path: Path) -> None:
    root = tmp_path / "empty"
    root.mkdir()

    profile = analyze_rules(root)

    assert profile.kind == "unknown"
    assert profile.runtime == "unknown"
    assert profile.evidence == []


def test_secret_file_content_never_read(tmp_path: Path) -> None:
    root = tmp_path / "with-secret"
    _write(root, "requirements.txt", "flask==3.0.0\n")
    _write(root, "app.py", "app.run(port=5000)\n")
    _write(root, ".env", "DB_PASSWORD=super-secret\n")

    profile = analyze_rules(root)

    assert all("super-secret" not in e.value for e in profile.evidence)
