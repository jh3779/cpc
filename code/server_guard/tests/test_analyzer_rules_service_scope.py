"""다른 서비스 폴더의 의존성 파일을 실행 대상에 섞지 않는다(C02).

불변 조건: 프레임워크·DB·웹 앱 판정의 근거가 되는 의존성 파일은 진입 파일을 담은 폴더나 그 상위 폴더에 있고,
진입 파일의 런타임에 속한다.
"""
from pathlib import Path

import pytest

from server_guard.analyzer_rules import ProjectProfile, analyze_rules

_FASTAPI = "from fastapi import FastAPI\napp = FastAPI()\n"
_EXPRESS = 'const express = require("express");\nconst app = express();\napp.listen(8080);\n'
_EXPRESS_DEPS = '{"dependencies": {"express": "4"}}'
_SPRING_APP = ("package x;\n@SpringBootApplication\npublic class App {\n"
               "  public static void main(String[] a) {}\n}\n")
_WEB_POM = ("<project><dependencies>"
            "<dependency><groupId>org.springframework.boot</groupId><artifactId>spring-boot-starter-web</artifactId></dependency>"
            "<dependency><groupId>org.postgresql</groupId><artifactId>postgresql</artifactId></dependency>"
            "</dependencies></project>")


def _analyze(tmp_path: Path, files: dict[str, str]) -> ProjectProfile:
    root = tmp_path / "repo"
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return analyze_rules(root, read_pep621=True)


def _evidence_paths(profile: ProjectProfile) -> set[str]:
    return {e.path for e in profile.evidence}


def test_sibling_requirements_are_not_applied_to_another_service(tmp_path):
    p = _analyze(tmp_path, {"a/requirements.txt": "flask\npsycopg2-binary\n",
                            "b/requirements.txt": "fastapi\n", "b/main.py": _FASTAPI})
    assert (p.kind, p.entry, p.framework) == ("web_app", "b/main.py", "fastapi")
    assert (p.needs.db, p.needs.db_engine) == ("unknown", "unknown")
    assert not any(path.startswith("a/") for path in _evidence_paths(p))


def test_entry_without_its_own_manifest_does_not_borrow_a_sibling_one(tmp_path):
    p = _analyze(tmp_path, {"a/requirements.txt": "flask\npsycopg2-binary\n", "b/main.py": _FASTAPI})
    assert (p.kind, p.framework, p.needs.db) == ("unknown", "unknown", "unknown")


@pytest.mark.parametrize("other", ["jobs/requirements.txt", "requirements.txt"])
def test_node_service_does_not_read_python_manifest(tmp_path, other):
    p = _analyze(tmp_path, {other: "psycopg2-binary\n",
                            "backend/package.json": _EXPRESS_DEPS, "backend/server.js": _EXPRESS})
    assert (p.runtime, p.framework, p.needs.db) == ("node", "express", "unknown")


def test_sibling_java_build_file_does_not_make_a_web_app(tmp_path):
    p = _analyze(tmp_path, {"a/pom.xml": _WEB_POM, "b/pom.xml": "<project></project>",
                            "b/src/main/java/x/App.java": _SPRING_APP})
    assert (p.kind, p.framework, p.needs.db) == ("unknown", "unknown", "unknown")


def test_function_does_not_take_db_from_sibling(tmp_path):
    p = _analyze(tmp_path, {"fn/lambda_function.py": "def lambda_handler(event, context):\n    return 1\n",
                            "jobs/requirements.txt": "psycopg2-binary\n"})
    assert (p.kind, p.needs.db) == ("function", "none")


# ── 그대로여야 하는 것: 상위 폴더의 공용 의존성 파일 ─────────────────────────────

def test_root_manifest_still_applies_to_nested_python_entry(tmp_path):
    p = _analyze(tmp_path, {"requirements.txt": "fastapi\npsycopg2-binary\n", "src/app/main.py": _FASTAPI})
    assert (p.kind, p.framework, p.needs.db_engine) == ("web_app", "fastapi", "postgres")


def test_root_build_file_still_applies_to_java_module(tmp_path):
    p = _analyze(tmp_path, {"pom.xml": _WEB_POM, "svc/src/main/java/x/App.java": _SPRING_APP})
    assert (p.kind, p.framework, p.needs.db_engine) == ("web_app", "spring", "postgres")


def test_service_manifest_next_to_entry_is_read_when_sibling_sorts_first(tmp_path):
    p = _analyze(tmp_path, {"a/package.json": '{"dependencies": {"mongoose": "8"}}',
                            "b/package.json": '{"dependencies": {"express": "4", "pg": "8"}}', "b/server.js": _EXPRESS})
    assert (p.framework, p.needs.db_engine) == ("express", "postgres")
