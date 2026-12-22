"""D-132: 웹 앱 판정에 「서버를 띄우는 코드」 근거를 요구한다.

의존성 파일과 진입 파일 이름(`app.py`·`main.py`·`index.js`)만으로는 웹 앱으로 보지 않는다. 데스크톱 앱·React Native·Firebase 함수·
람다 처리기가 같은 이름을 쓰기 때문이다. 근거가 없으면 unknown으로 두고(사용자에게 묻는다), 함수·정적 사이트 같은 **다른 판정으로 바꾸지 않는다**.
"""
from __future__ import annotations

import dataclasses
from pathlib import Path

import pytest

from server_guard.analyzer_rules import analyze_rules
from server_guard.webapp_flow import suggest_design

SPRING_MAIN = (
    "package a;\n\n"
    "import org.springframework.boot.autoconfigure.SpringBootApplication;\n\n"
    "@SpringBootApplication\n"
    "public class App {\n"
    "    public static void main(String[] args) {}\n"
    "}\n"
)


def put(root: Path, files: dict[str, str]) -> Path:
    for name, content in files.items():
        p = root / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
    return root


def kind_of(root: Path) -> tuple[str, str, str]:
    p = analyze_rules(root)
    return p.kind, p.runtime, p.entry


# ---- Python: 진입 파일이 웹 프레임워크를 가져와야 웹 앱이다 ----

@pytest.mark.parametrize("entry, source", [
    ("app.py", "from flask import Flask\napp = Flask(__name__)\n"),
    ("main.py", "from fastapi import FastAPI\napp = FastAPI()\n"),
    ("main.py", "import fastapi\napp = fastapi.FastAPI()\n"),
    ("app.py", "import streamlit as st\nst.title('hi')\n"),
    ("app.py", "from aiohttp import web\napp = web.Application()\n"),
    ("app.py", "import aiohttp.web\n"),
    ("manage.py", "import os\n\ndef main():\n    from django.core.management import execute_from_command_line\n    execute_from_command_line()\n"),
    ("wsgi.py", "from django.core.wsgi import get_wsgi_application\napplication = get_wsgi_application()\n"),
])
def test_a_python_entry_that_imports_a_web_server_framework_is_a_web_app(tmp_path, entry, source):
    root = put(tmp_path, {"requirements.txt": "x\n", entry: source})
    assert kind_of(root) == ("web_app", "python", entry)


@pytest.mark.parametrize("source", [
    "from PySide6.QtWidgets import QApplication\napp = QApplication([])\napp.exec()\n",       # 데스크톱 앱
    "import json\n\ndef lambda_handler(event, context):\n    return json.dumps(event)\n",       # SAM 람다 처리기(app.py)
    "import argparse\n\nif __name__ == '__main__':\n    argparse.ArgumentParser().parse_args()\n",  # 명령줄 도구
    "app.run(port=5000)\n",                                                                   # 이름만 비슷한 호출
    "# from flask import Flask\nprint('hi')\n",                                               # 주석 속 문구
    '"""import flask"""\nprint("hi")\n',                                                       # 문자열 속 문구
    "x = 'from fastapi import FastAPI'\n",
    "from .server import app\n",                                                              # 상대 가져오기: 이 파일만으로는 모른다
    "from .fastapi import app\n",                                                             # 같은 이름의 내 모듈(상대 가져오기)
    "import flask_cors\nimport fastapi_utils\n",                                              # 이름이 비슷한 다른 패키지
    "import aiohttp\n\nasync def fetch(url):\n    async with aiohttp.ClientSession() as s:\n        return await s.get(url)\n",  # HTTP 클라이언트
    "from flask import Flask\napp = Flask(__name__\n",                                        # 문법 오류: 근거로 읽지 못한다
])
def test_a_python_entry_without_a_web_server_import_is_unknown(tmp_path, source):
    root = put(tmp_path, {"requirements.txt": "flask\nfastapi\n", "main.py": source})
    assert kind_of(root) == ("unknown", "unknown", "unknown")


def test_a_python_entry_truncated_at_the_read_limit_is_unknown(tmp_path):
    """20KB 상한에서 잘린 파일은 문법 트리를 만들 수 없어 근거가 없다고 본다(모르면 unknown)."""
    source = "from flask import Flask\napp = Flask(__name__)\nDATA = '''" + "x" * 25_000 + "'''\n"
    root = put(tmp_path, {"requirements.txt": "flask\n", "app.py": source})
    assert kind_of(root) == ("unknown", "unknown", "unknown")


@pytest.mark.parametrize("tail", [
    "",                                  # 상한 뒤도 문법상 완전한 주석뿐: 앞부분은 파싱되지만 다 읽지 못했다
    "def broken(:\n",                    # 상한 뒤에 문법 오류: 앞부분만 파싱하면 놓친다
])
def test_review_a_python_entry_whose_parsable_prefix_hides_the_rest_is_unknown(tmp_path, tail):
    """자동 리뷰(#405 `bb3327cf`): 잘린 앞부분이 주석으로 끝나 문법상 완전하면 파싱에 성공해 web_app이 됐다. 잘렸으면 내용과 상관없이 근거가 없다."""
    source = "import flask\napp = flask.Flask(__name__)\n" + "# 설명\n" * 4_000 + tail
    assert len(source) > 20_000
    root = put(tmp_path, {"requirements.txt": "flask\n", "app.py": source})
    assert kind_of(root) == ("unknown", "unknown", "unknown")


def test_a_python_entry_exactly_at_the_read_limit_still_counts(tmp_path):
    """경계: 상한(20,000자)에 꼭 맞는 파일은 잘리지 않았으므로 근거로 본다(잘림 판정이 정상 파일까지 막지 않는다)."""
    head = "import flask\napp = flask.Flask(__name__)\n"
    source = head + "#" * (20_000 - len(head) - 1) + "\n"
    assert len(source) == 20_000
    root = put(tmp_path, {"requirements.txt": "flask\n", "app.py": source})
    assert kind_of(root)[:2] == ("web_app", "python")


def _korean_padded(total_bytes: int) -> str:
    """`import flask` 뒤를 한글 주석(글자당 3바이트)으로 채워 UTF-8로 정확히 `total_bytes`바이트가 되게 한다."""
    head = "import flask\napp = flask.Flask(__name__)\n# "
    body_bytes = total_bytes - len(head.encode()) - 1                          # 끝의 줄바꿈 1바이트
    source = head + "가" * (body_bytes // 3) + "#" * (body_bytes % 3) + "\n"
    assert len(source.encode()) == total_bytes
    return source


def test_review_the_read_limit_counts_bytes_not_characters(tmp_path):
    """자동 리뷰(#405 `85e23f9e`): 글자 수로 세면 한글 주석 3,000줄(27,041바이트·15,041글자) 파일이 20KB를 넘어도 web_app이 됐다."""
    source = "import flask\napp = flask.Flask(__name__)\n" + "# 설명\n" * 3_000
    assert len(source) < 20_000 < len(source.encode())
    root = put(tmp_path, {"requirements.txt": "flask\n", "app.py": source})
    assert kind_of(root) == ("unknown", "unknown", "unknown")


@pytest.mark.parametrize(("total_bytes", "expected"), [
    (20_000, ("web_app", "python")),         # 상한에 꼭 맞으면 잘리지 않았다
    (20_001, ("unknown", "unknown")),        # 1바이트라도 넘으면 근거 없음
])
def test_the_multibyte_read_limit_boundary(tmp_path, total_bytes, expected):
    root = put(tmp_path, {"requirements.txt": "flask\n", "app.py": _korean_padded(total_bytes)})
    assert kind_of(root)[:2] == expected


# ---- Node: 진입 파일이 서버를 띄워야 웹 앱이다 ----

@pytest.mark.parametrize("source", [
    "const express = require('express');\nconst app = express();\napp.listen(3000);\n",
    "import http from 'node:http';\nhttp.createServer((q, r) => r.end()).listen(8080);\n",
])
def test_a_node_entry_that_starts_a_server_is_a_web_app(tmp_path, source):
    root = put(tmp_path, {"package.json": '{"dependencies": {"express": "^4"}}', "index.js": source})
    assert kind_of(root) == ("web_app", "node", "index.js")


@pytest.mark.parametrize("source", [
    "import { AppRegistry } from 'react-native';\nAppRegistry.registerComponent('app', () => App);\n",  # React Native
    "const functions = require('firebase-functions');\nconst app = require('express')();\nexports.api = functions.https.onRequest(app);\n",  # Firebase 함수
    "console.log('hello');\n",
    "// app.listen(3000)\n",
    "const doc = 'call app.listen(3000) to start';\n",
])
def test_a_node_entry_without_a_server_call_is_unknown_even_with_express_installed(tmp_path, source):
    root = put(tmp_path, {"package.json": '{"dependencies": {"express": "^4"}}', "index.js": source})
    assert kind_of(root) == ("unknown", "unknown", "unknown")


# ---- Java: Spring Boot는 실행 범위 웹 의존성이 있어야 웹 앱이다 ----

@pytest.mark.parametrize("artifact", ["spring-boot-starter-web", "spring-boot-starter-webflux"])
def test_a_spring_boot_app_with_a_runtime_web_dependency_is_a_web_app(tmp_path, artifact):
    gradle = f"dependencies {{\n    implementation 'org.springframework.boot:{artifact}'\n}}\n"
    root = put(tmp_path, {"build.gradle": gradle, "src/main/java/a/App.java": SPRING_MAIN})
    assert kind_of(root)[:2] == ("web_app", "java")


@pytest.mark.parametrize("gradle", [
    "dependencies {\n    implementation 'org.springframework.boot:spring-boot-starter'\n}\n",                        # 배치·명령줄 앱
    "dependencies {\n    implementation 'org.springframework.boot:spring-boot-starter'\n"
    "    testImplementation 'org.springframework.boot:spring-boot-starter-web'\n}\n",                                   # 시험 전용
    "dependencies {\n    implementation 'com.example:spring-boot-starter-web'\n}\n",                                       # 그룹이 다른 같은 이름
])
def test_a_spring_boot_app_without_a_runtime_web_dependency_is_unknown(tmp_path, gradle):
    root = put(tmp_path, {"build.gradle": gradle, "src/main/java/a/App.java": SPRING_MAIN})
    assert kind_of(root) == ("unknown", "unknown", "unknown")


def test_a_maven_test_scoped_web_dependency_is_not_a_web_app(tmp_path):
    pom = ("<project><dependencies>\n<dependency><groupId>org.springframework.boot</groupId>"
           "<artifactId>spring-boot-starter-web</artifactId><scope>test</scope></dependency>\n</dependencies></project>\n")
    root = put(tmp_path, {"pom.xml": pom, "src/main/java/a/App.java": SPRING_MAIN})
    assert kind_of(root) == ("unknown", "unknown", "unknown")


# ---- 불변 조건: 좁히기만 한다(웹 앱 → unknown). 다른 판정으로 바뀌지 않는다 ----

def test_a_weak_web_entry_next_to_a_function_file_stays_unknown_not_function(tmp_path):
    root = put(tmp_path, {"requirements.txt": "x\n", "app.py": "print('hi')\n",
                          "lambda_function.py": "def lambda_handler(event, context):\n    return event\n"})
    assert kind_of(root) == ("unknown", "unknown", "unknown")


def test_a_weak_python_entry_next_to_a_node_handler_stays_unknown_not_node_function(tmp_path):
    root = put(tmp_path, {"requirements.txt": "x\n", "main.py": "print('hi')\n",
                          "package.json": "{}", "handler.js": "exports.handler = async (e) => e;\n"})
    assert kind_of(root) == ("unknown", "unknown", "unknown")


def test_a_weak_node_entry_in_a_vite_project_stays_unknown_not_static_site(tmp_path):
    """D-090의 정적 프론트 판정은 「Node 서버 진입 파일이 없다」가 전제다. 서버 호출이 없는 `index.js`가 있으면 그 전제가 서지 않는다."""
    root = put(tmp_path, {"package.json": '{"devDependencies": {"vite": "^5"}}', "index.html": "<!doctype html>\n",
                          "index.js": "console.log('hi');\n"})
    assert kind_of(root) == ("unknown", "unknown", "unknown")


def test_without_a_kind_no_design_is_proposed_even_with_web_and_db_dependencies(tmp_path):
    """서버 근거가 없으면 웹·DB 의존성이 있어도 설계를 제안하지 않는다(서버·DB 자원 0개). 종류가 unknown일 때 프레임워크 등을 채울지는
    D-093 ③의 정답 관례 문제라 여기서 고정하지 않는다 — 이 시험은 「설계가 나오지 않는다」만 본다."""
    root = put(tmp_path, {"requirements.txt": "flask\npsycopg2-binary\n", "main.py": "print('hi')\n"})
    p = analyze_rules(root)
    assert p.kind == "unknown"
    assert suggest_design(dataclasses.asdict(p)) is None
