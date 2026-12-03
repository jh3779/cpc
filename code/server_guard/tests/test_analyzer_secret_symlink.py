"""규칙 분석기가 **링크가 가리키는 대상**이 키 파일이면 읽지 않는지 검사한다(D-070 보안-4, S0 2절 규칙 ⑥ 「키 파일은 열지 않는다」).

`_read_text`는 링크의 **이름**(`requirements.txt`)만 키 파일 패턴과 대조해, 같은 분석 폴더 안의 `requirements.txt → .env` 링크를 따라가
`.env` 내용을 읽었다(루트 밖을 가리키는 링크만 거부했다). LLM 경로(`analyzer_llm.read_safe_bytes`)는 링크 자체를 거부해 영향이 없다.

자동 리뷰(#191) 후속: 검사는 `real = path.resolve()`로 하고 실제 읽기는 원래 링크 `path.open()`이라, 검사와 열기 **사이**에 링크를 `.env`로 바꾸면 우회됐다(TOCTOU).
그래서 검사한 확정 경로 `real`을 링크를 따르지 않는 `O_NOFOLLOW`로 열어 읽는다. 검사와 열기 사이의 교체는 `is_secret_file` 호출에 끼어들어 결정적으로 재현한다.

자동 리뷰(#191, 24da32f) 2차: Windows처럼 `os.O_NOFOLLOW`가 없으면 플래그가 0이 되어 링크를 따라갔고, `fstat`은 대상(일반 파일)을 봐서 통과했다.
불변 조건: **`O_NOFOLLOW` 유무와 관계없이**, 검사 뒤 링크로 바뀐 경로의 대상 내용은 읽지 않는다. 열기 전 `lstat`(링크 아님·일반 파일)과
열린 핸들의 `fstat`이 같은 파일(st_dev·st_ino)일 때만 읽고, 같은지 확인할 수 없으면 읽지 않는다(실패-폐쇄).
아래 `nofollow` 매개변수는 두 경우를 모두 돌린다 — `O_NOFOLLOW`가 없는 경우는 지워서 흉내 내므로 어느 플랫폼에서도 건너뛰지 않는다.
"""
from __future__ import annotations

import os
from pathlib import Path

import pytest

from server_guard import analyzer_rules
from server_guard.analyzer_rules import _read_text, analyze_rules

SECRET_NAMES = [".env", ".env.production", "deploy.pem", "id_rsa", "credentials-prod.json", "my-accesskeys.csv"]
MARKER = "SECRET_KEY=inside-leak"


def _project(tmp_path: Path) -> Path:
    root = tmp_path / "todo-app"
    root.mkdir()
    (root / "app.py").write_text("from flask import Flask\napp = Flask(__name__)\n", encoding="utf-8")
    return root


@pytest.fixture(params=["with_O_NOFOLLOW", "without_O_NOFOLLOW"])
def nofollow(request, monkeypatch):
    """`O_NOFOLLOW`가 있는 플랫폼과 없는 플랫폼(Windows 등)을 모두 흉내 낸다. 없는 경우는 지워서 만들므로 건너뛰지 않는다."""
    if request.param == "without_O_NOFOLLOW":
        monkeypatch.delattr(os, "O_NOFOLLOW", raising=False)
    elif not hasattr(os, "O_NOFOLLOW"):
        pytest.skip("이 플랫폼에는 O_NOFOLLOW가 없다(없는 경우는 다른 매개변수가 돌린다)")
    return request.param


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


def test_a_link_to_an_ordinary_file_inside_the_root_is_still_read(tmp_path, nofollow):
    root = _project(tmp_path)
    (root / "deps.txt").write_text("flask==3.0.0\n", encoding="utf-8")
    link = root / "requirements.txt"
    try:
        link.symlink_to("deps.txt")
    except OSError:
        pytest.skip("symlink 생성 불가")
    assert _read_text(link, root) == "flask==3.0.0\n"          # 일반 파일로 가는 루트 안 링크는 그대로 읽는다(동작 불변)


# ---- 자동 리뷰 #191 후속: 검사한 경로와 여는 경로를 같게 한다(TOCTOU) ----
def _swap_during_check(monkeypatch, swap):
    """`_read_text`가 링크 대상의 이름을 검사하는 순간(두 번째 `is_secret_file` 호출)에 `swap()`을 실행한다 — 검사와 열기 사이의 교체를 결정적으로 만든다."""
    real_check = analyzer_rules.is_secret_file
    calls = {"n": 0}

    def hooked(name):
        calls["n"] += 1
        result = real_check(name)
        if calls["n"] == 2:
            swap()
        return result
    monkeypatch.setattr(analyzer_rules, "is_secret_file", hooked)
    return calls


def test_swapping_the_link_to_a_secret_file_between_the_check_and_the_open_reads_nothing_secret(tmp_path, monkeypatch, nofollow):
    root = _project(tmp_path)
    (root / ".env").write_text("flask==3.0.0\n" + MARKER + "\n", encoding="utf-8")
    (root / "deps.txt").write_text("flask==3.0.0\n", encoding="utf-8")
    link = root / "requirements.txt"
    try:
        link.symlink_to("deps.txt")                                # 처음에는 일반 파일을 가리킨다(검사 통과)
    except OSError:
        pytest.skip("symlink 생성 불가")

    def swap():
        link.unlink()
        link.symlink_to(".env")                                    # 검사 직후 키 파일로 바꾼다

    calls = _swap_during_check(monkeypatch, swap)
    text = _read_text(link, root)
    assert calls["n"] == 2, "교체가 끼어들 자리를 못 찾았다 — 이 시험이 아무것도 시험하지 못한다"
    assert "inside-leak" not in text, text


def test_replacing_the_checked_target_itself_with_a_link_to_a_secret_file_is_refused(tmp_path, monkeypatch, nofollow):
    root = _project(tmp_path)
    (root / ".env").write_text("flask==3.0.0\n" + MARKER + "\n", encoding="utf-8")
    target = root / "deps.txt"
    target.write_text("flask==3.0.0\n", encoding="utf-8")
    link = root / "requirements.txt"
    try:
        link.symlink_to("deps.txt")
    except OSError:
        pytest.skip("symlink 생성 불가")

    def swap():
        target.unlink()
        target.symlink_to(".env")                                  # 검사한 확정 대상 자체를 링크로 바꾼다

    calls = _swap_during_check(monkeypatch, swap)
    assert _read_text(link, root) == ""
    assert calls["n"] == 2


def test_replacing_the_checked_target_with_a_link_right_before_the_open_reads_nothing_secret(tmp_path, monkeypatch, nofollow):
    """검사(`lstat` 포함)를 모두 지난 뒤 `os.open` 직전에 확정 대상을 키 파일 링크로 바꾼다 — 열린 핸들 대조만 이 교체를 잡는다."""
    root = _project(tmp_path)
    (root / ".env").write_text("flask==3.0.0\n" + MARKER + "\n", encoding="utf-8")
    target = root / "deps.txt"
    target.write_text("flask==3.0.0\n", encoding="utf-8")
    link = root / "requirements.txt"
    try:
        link.symlink_to("deps.txt")
    except OSError:
        pytest.skip("symlink 생성 불가")
    real_target = target.resolve()
    real_open = os.open
    swapped = []

    def open_after_swap(path, flags, *args, **kwargs):
        if not swapped and Path(path) == real_target:
            target.unlink()
            target.symlink_to(".env")                              # 모든 검사가 끝난 뒤, 여는 순간 직전에 바꾼다
            swapped.append(flags)
        return real_open(path, flags, *args, **kwargs)
    monkeypatch.setattr(os, "open", open_after_swap)

    text = _read_text(link, root)
    assert swapped, "교체가 끼어들 자리를 못 찾았다 — 이 시험이 아무것도 시험하지 못한다"
    assert "inside-leak" not in text, text
    assert text == ""                                              # 바뀐 경로는 읽지 않는다(원래 내용도 돌려주지 않는다)


def test_a_file_whose_identity_cannot_be_verified_is_not_read(tmp_path, monkeypatch, nofollow):
    """st_ino가 0이라 열기 전·후가 같은 파일인지 확인할 수 없으면 읽지 않는다(실패-폐쇄)."""
    root = _project(tmp_path)
    (root / "requirements.txt").write_text("flask==3.0.0\n", encoding="utf-8")
    real_lstat, real_fstat = os.lstat, os.fstat

    def no_ino(info):
        fields = list(info[:10])
        fields[1] = 0                                              # st_ino
        return os.stat_result(fields)
    monkeypatch.setattr(os, "lstat", lambda *a, **k: no_ino(real_lstat(*a, **k)))
    monkeypatch.setattr(os, "fstat", lambda *a, **k: no_ino(real_fstat(*a, **k)))
    assert _read_text(root / "requirements.txt", root) == ""


def test_a_regular_file_is_read_exactly_as_before_up_to_the_size_limit(tmp_path, nofollow):
    root = _project(tmp_path)
    body = "가나다라" * 10_000 + "\r\nflask==3.0.0\n"
    (root / "requirements.txt").write_text(body, encoding="utf-8", newline="")
    got = _read_text(root / "requirements.txt", root)
    assert len(got) == analyzer_rules.MAX_FILE_BYTES            # 문자 수 기준 한도(기존 동작 불변)
    assert got == body[:analyzer_rules.MAX_FILE_BYTES]
