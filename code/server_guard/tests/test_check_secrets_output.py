"""scripts/check_secrets.sh 의 출력 가림(공개 전환 점검, docs/01_canonical/보안.md 「GitHub Actions 실행 로그·아티팩트 검사」 칸).

불변 조건: 검사기의 출력(= CI 로그)에는 **파일·줄 번호·규칙 이름만** 나오고, 걸린 줄의 원문(비밀값 자체와 같은 줄의 다른 글자)은 나오지 않는다.
판정(종료 코드 0 통과 / 1 걸림)과 검사 범위(전체·--staged, 이진 파일 건너뜀, 위험한 파일 이름)는 바꾸지 않는다.
가짜 비밀값은 조각을 이어 붙여 만든다(이 시험 파일 자체가 검사에 걸리지 않게). 임시 git 저장소만 쓰고 GIT_* 환경 변수를 지운다."""
from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
SCRIPT = ROOT / "scripts" / "check_secrets.sh"

# 규칙 이름 → 그 규칙에만 걸리는 가짜 값(실제 키 아님)
FAKE = {
    "aws-access-key": "AK" + "IA" + "Q" * 16,
    "openai-style-key": "s" + "k-" + "x" * 24,
    "github-token": "gh" + "p_" + "y" * 32,
    "github-pat": "github" + "_pat_" + "z" * 24,
    "slack-token": "xo" + "xb-" + "1" * 12,
    "private-key": "-----BEGIN RSA " + "PRIVATE KEY-----",
    "google-api-key": "AI" + "za" + "w" * 32,
}
NEIGHBOR = "NEIGHBOR_TEXT_ON_THE_SAME_LINE"


def env():
    e = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    e.update(GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@example.com", GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@example.com")
    return e


def git(repo, *args):
    subprocess.run(["git", *args], cwd=repo, env=env(), check=True, capture_output=True, text=True)


@pytest.fixture
def repo(tmp_path):
    r = tmp_path / "r"
    (r / "scripts").mkdir(parents=True)
    shutil.copy(SCRIPT, r / "scripts" / "check_secrets.sh")
    git(r, "init", "-q")
    (r / "ok.txt").write_text("nothing here\n", encoding="utf-8")
    git(r, "add", "-A")
    git(r, "commit", "-q", "-m", "init")
    return r


def check(repo, *args):
    return subprocess.run(["bash", "scripts/check_secrets.sh", *args], cwd=repo, env=env(), capture_output=True, text=True, timeout=60)


def leaked(out, value):
    """원문이 조금이라도 새는지 — 값 전체뿐 아니라 규칙 접두사 뒤 8글자 조각도 본다."""
    return value in out or NEIGHBOR in out or value[4:12] in out


@pytest.mark.parametrize("rule", sorted(FAKE))
def test_a_hit_prints_file_line_and_rule_but_never_the_line_text(repo, rule):
    value = FAKE[rule]
    (repo / "s.txt").write_text(f"a\nb\nkey = {value}  {NEIGHBOR}\n", encoding="utf-8")
    git(repo, "add", "-A")
    r = check(repo)
    assert r.returncode == 1
    assert f"s.txt:3 [{rule}]" in r.stdout
    assert not leaked(r.stdout + r.stderr, value)


def test_staged_mode_is_masked_too(repo):
    value = FAKE["github-token"]
    (repo / "s.txt").write_text(f"{value} {NEIGHBOR}\n", encoding="utf-8")
    git(repo, "add", "s.txt")
    r = check(repo, "--staged")
    assert r.returncode == 1 and "s.txt:1 [github-token]" in r.stdout
    assert not leaked(r.stdout + r.stderr, value)


def test_every_hit_line_is_listed(repo):
    (repo / "s.txt").write_text(f"{FAKE['aws-access-key']}\nclean\n{FAKE['google-api-key']}\n", encoding="utf-8")
    git(repo, "add", "-A")
    out = check(repo).stdout
    assert "s.txt:1 [aws-access-key]" in out and "s.txt:3 [google-api-key]" in out


def test_clean_tree_passes(repo):
    r = check(repo)
    assert r.returncode == 0 and "통과" in r.stdout


def test_dangerous_file_names_are_still_reported(repo):
    (repo / ".env").write_text("X=1\n", encoding="utf-8")
    git(repo, "add", "-A")
    r = check(repo)
    assert r.returncode == 1 and ".env" in r.stdout


def test_binary_files_are_still_skipped(repo):
    (repo / "b.bin").write_bytes(b"\x00\x01" + FAKE["aws-access-key"].encode() + b"\x00")
    git(repo, "add", "-A")
    assert check(repo).returncode == 0


@pytest.mark.parametrize("fname", ["a|b.txt", "c&d.txt", "e f.txt"])
def test_file_names_with_shell_or_sed_special_characters_are_still_reported(repo, fname):
    """파일 이름이 출력 형식을 깨서 걸린 줄이 빠지면 조용히 통과해 버린다 — 이름에 |·&·공백이 있어도 걸려야 한다."""
    (repo / fname).write_text(FAKE["github-pat"] + "\n", encoding="utf-8")
    git(repo, "add", "-A")
    r = check(repo)
    assert r.returncode == 1 and f"{fname}:1 [github-pat]" in r.stdout
