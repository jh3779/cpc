"""규칙 분석기가 **링크가 가리키는 대상**이 키 파일이면 읽지 않는지 검사한다(D-070 보안-4, S0 2절 규칙 ⑥ 「키 파일은 열지 않는다」).

`_read_text`는 링크의 **이름**(`requirements.txt`)만 키 파일 패턴과 대조해, 같은 분석 폴더 안의 `requirements.txt → .env` 링크를 따라가
`.env` 내용을 읽었다(루트 밖을 가리키는 링크만 거부했다). LLM 경로(`analyzer_llm.read_safe_bytes`)는 링크 자체를 거부해 영향이 없다.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from server_guard.analyzer_rules import _read_text, analyze_rules

SECRET_NAMES = [".env", ".env.production", "deploy.pem", "id_rsa", "credentials-prod.json", "my-accesskeys.csv"]
MARKER = "SECRET_KEY=inside-leak"


def _project(tmp_path: Path) -> Path:
    root = tmp_path / "todo-app"
    root.mkdir()
    (root / "app.py").write_text("from flask import Flask\napp = Flask(__name__)\n", encoding="utf-8")
    return root


@pytest.mark.parametrize("secret", SECRET_NAMES)
def test_a_link_to_a_secret_file_inside_the_root_is_not_read(tmp_path, secret):
    root = _project(tmp_path)
    (root / secret).write_text("flask==3.0.0\n" + MARKER + "\n", encoding="utf-8")
    link = root / "requirements.txt"
    try:
        link.symlink_to(secret)
    except OSError:
        pytest.skip("symlink 생성 불가")
    assert _read_text(link, root) == ""


def test_the_profile_learns_nothing_from_a_secret_reached_through_a_link(tmp_path):
    root = _project(tmp_path)
    (root / ".env").write_text("psycopg2-binary==2.9.9\n" + MARKER + "\n", encoding="utf-8")    # 읽혔다면 DB 엔진이 postgres로 판정된다
    try:
        (root / "requirements.txt").symlink_to(".env")
    except OSError:
        pytest.skip("symlink 생성 불가")
    profile = analyze_rules(root)
    assert profile.needs.db_engine == "unknown", profile.needs
    assert all("inside-leak" not in e.value for e in profile.evidence)


def test_the_same_dependency_through_a_link_to_an_ordinary_file_is_still_seen(tmp_path):
    root = _project(tmp_path)
    (root / "deps.txt").write_text("psycopg2-binary==2.9.9\n", encoding="utf-8")
    try:
        (root / "requirements.txt").symlink_to("deps.txt")
    except OSError:
        pytest.skip("symlink 생성 불가")
    assert analyze_rules(root).needs.db_engine == "postgres"      # 대조군: 일반 파일로 가는 링크는 그대로 읽는다


def test_a_link_to_an_ordinary_file_inside_the_root_is_still_read(tmp_path):
    root = _project(tmp_path)
    (root / "deps.txt").write_text("flask==3.0.0\n", encoding="utf-8")
    link = root / "requirements.txt"
    try:
        link.symlink_to("deps.txt")
    except OSError:
        pytest.skip("symlink 생성 불가")
    assert _read_text(link, root) == "flask==3.0.0\n"          # 일반 파일로 가는 루트 안 링크는 그대로 읽는다(동작 불변)
