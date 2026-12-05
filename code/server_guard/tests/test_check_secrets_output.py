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
    "discord-bot-token": "M" + "Tk" * 12 + "." + "Gx7_a1" + "." + "q-_9" * 8,        # 봇 토큰 모양(가짜): 첫 토막 25자 · 6자 · 32자
    "discord-webhook": "https://discord.com/api/web" + "hooks/" + "1" * 18 + "/" + "aB3_" * 16,
    "openai-project-id": "pr" + "oj_" + "Ab1" * 8,          # 키는 아니지만 계정을 가리키는 식별자(공개 전환 점검에서 이력에 1건 남았던 모양)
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


@pytest.mark.parametrize("value", [
    "M" + "Tk" * 12 + "." + "Gx7_a1b" + "." + "q-_9" * 8,                  # 가운데 7자
    "O" + "Dk4" * 9 + "ab" + "." + "Gx7_a1" + "." + "q-_9" * 8,            # 첫 토막 30자
    "Z" + "Tk" * 12 + "." + "Gx7_a1" + "." + "q-_9" * 8,                   # M·N·O가 아닌 첫 글자
], ids=["middle7", "first30", "other-start"])
def test_every_discord_token_shape_the_runtime_redaction_hides_is_also_blocked(repo, value):
    (repo / "s.txt").write_text(f"t = {value}\n", encoding="utf-8")
    git(repo, "add", "-A")
    r = check(repo)
    assert r.returncode == 1 and "s.txt:1 [discord-bot-token]" in r.stdout and not leaked(r.stdout + r.stderr, value)


@pytest.mark.parametrize("value", [
    "https://DISCORD.com/api/web" + "hooks/" + "1" * 18 + "/" + "aB3_" * 16,                # 호스트 대문자
    "HTTPS://Ptb.Discord.COM/API/Web" + "Hooks/" + "1" * 18 + "/" + "aB3_" * 16,            # 전부 섞임
    "https://DiscordApp.com/api/web" + "hooks/" + "1" * 18 + "/" + "aB3_" * 16,             # 옛 도메인
    "https://discord.com/api/v10/web" + "hooks/" + "1" * 18 + "/" + "aB3_" * 16,            # API 버전 칸
    "https://discord.com:443/api/web" + "hooks/" + "1" * 18 + "/" + "aB3_" * 16,            # 포트
    "https://canary.discord.com./api/web" + "hooks/" + "1" * 18 + "/" + "aB3_" * 16,        # 끝 점
], ids=["upper-host", "mixed-all", "app-domain", "api-version", "port", "trailing-dot"])
def test_other_spellings_of_a_webhook_url_are_blocked(repo, value):
    (repo / "s.txt").write_text(f"u = {value}\n", encoding="utf-8")
    git(repo, "add", "-A")
    r = check(repo)
    assert r.returncode == 1 and "s.txt:1 [discord-webhook]" in r.stdout and not leaked(r.stdout + r.stderr, value[-70:])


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


# ── 검사 대상 = 커밋·푸시에 들어가는 내용(#187 자동 리뷰 e00406d 필수 보완) ──
# C1 --staged는 인덱스(다음 커밋에 들어갈 사본)를 검사한다 — 작업 폴더만 깨끗하게 바꿔도 통과하지 않는다. 반대로 작업 폴더에만 있는 값은 커밋되지 않으므로 막지 않는다.
# C2 기본 모드(pre-push·CI)는 인덱스와 HEAD(커밋된 내용)를 검사한다.
# C3 한글·특수 문자 이름의 파일도 내용을 검사한다(git이 이름을 따옴표로 감싸 내보내 건너뛰던 문제).
def test_c1_staged_secret_with_a_cleaned_working_copy_is_caught(repo):
    value = FAKE["github-token"]
    (repo / "s.txt").write_text(f"{value}\n", encoding="utf-8")
    git(repo, "add", "s.txt")
    (repo / "s.txt").write_text("clean\n", encoding="utf-8")                          # 작업 폴더만 지우고 다시 add하지 않음
    r = check(repo, "--staged")
    assert r.returncode == 1 and "s.txt:1 [github-token]" in r.stdout and not leaked(r.stdout + r.stderr, value)


def test_c1_a_secret_only_in_the_working_copy_does_not_block_the_commit(repo):
    (repo / "ok.txt").write_text(FAKE["github-token"] + "\n", encoding="utf-8")       # 스테이징하지 않은 수정 — 커밋되지 않는다
    (repo / "n.txt").write_text("clean\n", encoding="utf-8")
    git(repo, "add", "n.txt")
    assert check(repo, "--staged").returncode == 0


def test_c2_committed_secret_with_a_cleaned_working_copy_is_caught_before_push(repo):
    (repo / "s.txt").write_text(FAKE["aws-access-key"] + "\n", encoding="utf-8")
    git(repo, "add", "s.txt")
    git(repo, "commit", "-q", "-m", "oops")
    (repo / "s.txt").write_text("clean\n", encoding="utf-8")                          # 커밋 뒤 작업 폴더만 깨끗하게
    r = check(repo)
    assert r.returncode == 1 and "s.txt:1 [aws-access-key]" in r.stdout
    assert "HEAD:" not in r.stdout and r.stdout.count("s.txt:1 [aws-access-key]") == 1   # 인덱스·HEAD에서 같은 줄은 한 번만, 이름은 그대로


def test_c1_staged_mode_checks_only_the_staged_files(repo):
    """pre-commit은 이번에 스테이징한 파일만 본다(이미 커밋된 다른 파일은 pre-push 전체 검사가 본다)."""
    (repo / "old.txt").write_text(FAKE["aws-access-key"] + "\n", encoding="utf-8")
    git(repo, "add", "old.txt")
    git(repo, "commit", "-q", "-m", "old")
    (repo / "n.txt").write_text("clean\n", encoding="utf-8")
    git(repo, "add", "n.txt")
    assert check(repo, "--staged").returncode == 0 and check(repo).returncode == 1


def test_c2_committed_secret_with_a_staged_removal_is_still_caught(repo):
    (repo / "s.txt").write_text(FAKE["aws-access-key"] + "\n", encoding="utf-8")
    git(repo, "add", "s.txt")
    git(repo, "commit", "-q", "-m", "oops")
    (repo / "s.txt").write_text("clean\n", encoding="utf-8")
    git(repo, "add", "s.txt")                                                           # 지운 것을 스테이징만 하고 커밋은 안 함 — 올라가는 커밋에는 값이 있다
    assert check(repo).returncode == 1


@pytest.mark.parametrize("fname", ["비밀.txt", "문서/설명 파일.md", "q\"uote.txt"])
@pytest.mark.parametrize("mode", [[], ["--staged"]])
def test_c3_files_with_non_ascii_or_quoted_names_are_scanned(repo, fname, mode):
    path = repo / fname
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(FAKE["google-api-key"] + "\n", encoding="utf-8")
    git(repo, "add", "-A")
    r = check(repo, *mode)
    assert r.returncode == 1 and f"{fname}:1 [google-api-key]" in r.stdout


# ── pre-push: 올라가는 모든 커밋을 검사(#187 자동 리뷰 067284b 필수 보완) ──
# P 원격에 새로 올라가는 커밋마다, 그 커밋이 추가·수정한 파일 내용에 비밀값이 있으면 막는다(마지막 커밋에서 지웠어도). 범위를 계산하지 못하면 막는다.
ZERO = "0" * 40


def head(repo):
    return subprocess.run(["git", "rev-parse", "HEAD"], cwd=repo, env=env(), capture_output=True, text=True, check=True).stdout.strip()


def push_check(repo, lines):
    return subprocess.run(["bash", "scripts/check_secrets.sh", "--from-push-stdin"], cwd=repo, env=env(), input="".join(l + "\n" for l in lines),
                          capture_output=True, text=True, timeout=60)


def secret_then_removed(repo, value=None):
    value = value or FAKE["aws-access-key"]
    (repo / "s.txt").write_text(value + "\n", encoding="utf-8")
    git(repo, "add", "s.txt"); git(repo, "commit", "-q", "-m", "add")
    (repo / "s.txt").write_text("clean\n", encoding="utf-8")
    git(repo, "add", "s.txt"); git(repo, "commit", "-q", "-m", "remove")
    return value


def test_p_a_secret_committed_then_removed_in_the_same_push_is_caught(repo):
    base = head(repo)
    value = secret_then_removed(repo)
    assert check(repo).returncode == 0                                                   # 마지막 상태만 보면 통과한다
    r = push_check(repo, [f"refs/heads/main {head(repo)} refs/heads/main {base}"])
    assert r.returncode == 1 and "s.txt:1 [aws-access-key]" in r.stdout and not leaked(r.stdout + r.stderr, value)


def test_p_a_new_branch_push_checks_every_commit_not_on_a_remote(repo):
    secret_then_removed(repo)
    r = push_check(repo, [f"refs/heads/main {head(repo)} refs/heads/main {ZERO}"])
    assert r.returncode == 1 and "s.txt:1 [aws-access-key]" in r.stdout


def test_p_a_branch_that_is_not_checked_out_is_checked(repo):
    git(repo, "checkout", "-q", "-b", "other")
    secret_then_removed(repo)
    other = head(repo)
    git(repo, "checkout", "-q", "-")
    r = push_check(repo, [f"refs/heads/other {other} refs/heads/other {ZERO}"])
    assert r.returncode == 1 and "s.txt:1 [aws-access-key]" in r.stdout


def test_p_commits_already_on_the_remote_are_not_rechecked(repo):
    secret_then_removed(repo)
    already = head(repo)                                                                   # 이미 원격에 있는 지점(이번 push 범위 밖)
    (repo / "n.txt").write_text("clean\n", encoding="utf-8")
    git(repo, "add", "n.txt"); git(repo, "commit", "-q", "-m", "next")
    assert push_check(repo, [f"refs/heads/main {head(repo)} refs/heads/main {already}"]).returncode == 0


def test_p_a_branch_deletion_push_passes(repo):
    assert push_check(repo, [f"(delete) {ZERO} refs/heads/gone {head(repo)}"]).returncode == 0


def test_p_an_unknown_commit_fails_closed(repo):
    r = push_check(repo, [f"refs/heads/main {'1' * 40} refs/heads/main {ZERO}"])
    assert r.returncode == 1 and "범위" in (r.stdout + r.stderr)


def test_p_without_push_lines_it_checks_the_index_and_head(repo):
    (repo / "s.txt").write_text(FAKE["github-pat"] + "\n", encoding="utf-8")
    git(repo, "add", "s.txt"); git(repo, "commit", "-q", "-m", "x")
    assert push_check(repo, []).returncode == 1


def test_p_the_pre_push_hook_passes_the_pushed_refs():
    text = (ROOT / "lefthook.yml").read_text(encoding="utf-8")
    block = text[text.index("secrets-all:"):text.index("links-all:")]
    assert "check_secrets.sh --from-push-stdin" in block and "use_stdin: true" in block


# ── 검사 준비·검색이 실패하면 통과로 끝내지 않는다(#187 자동 리뷰 67165cd 필수 보완) ──
# F 임시 디렉터리·검사 대상 목록·git grep 중 하나라도 실패하면 종료 코드 1(막음)이다 — 「걸린 것 없음」과 구별한다.
def failing_git(tmp_path, sub):
    """`sub` 하위 명령만 실패(128)하고 나머지는 진짜 git으로 넘기는 가짜 git이 든 PATH."""
    real = shutil.which("git")
    d = tmp_path / f"fakegit-{sub}"
    d.mkdir()
    (d / "git").write_text(f'#!/usr/bin/env bash\nfor a in "$@"; do [ "$a" = {sub} ] && {{ echo "fatal: {sub} 실패" >&2; exit 128; }}; done\nexec "{real}" "$@"\n',
                           encoding="utf-8")
    (d / "git").chmod(0o755)
    return {**env(), "PATH": f"{d}{os.pathsep}{os.environ['PATH']}"}


def run_with(repo, e, *args):
    return subprocess.run(["bash", "scripts/check_secrets.sh", *args], cwd=repo, env=e, capture_output=True, text=True, timeout=60)


@pytest.mark.parametrize("mode", [[], ["--staged"]])
def test_f_an_unusable_temp_dir_blocks_instead_of_passing(repo, tmp_path, mode):
    (repo / "s.txt").write_text(FAKE["github-token"] + "\n", encoding="utf-8")
    git(repo, "add", "s.txt")
    d = tmp_path / "fakemktemp"
    d.mkdir()
    (d / "mktemp").write_text('#!/bin/sh\necho "mktemp: 만들 수 없음" >&2\nexit 1\n', encoding="utf-8")   # 디스크 가득 참 등(macOS는 잘못된 TMPDIR이면 /tmp로 돌아가 이 방법으로 만든다)
    (d / "mktemp").chmod(0o755)
    r = run_with(repo, {**env(), "PATH": f"{d}{os.pathsep}{os.environ['PATH']}"}, *mode)
    assert r.returncode == 1 and "통과" not in r.stdout


@pytest.mark.parametrize("mode", [[], ["--staged"]])
def test_f_a_failing_git_grep_blocks_instead_of_passing(repo, tmp_path, mode):
    (repo / "s.txt").write_text(FAKE["github-token"] + "\n", encoding="utf-8")
    git(repo, "add", "s.txt")
    r = run_with(repo, failing_git(tmp_path, "grep"), *mode)
    assert r.returncode == 1 and "통과" not in r.stdout


def test_f_a_failing_file_listing_blocks_instead_of_passing(repo, tmp_path):
    (repo / "s.txt").write_text(FAKE["github-token"] + "\n", encoding="utf-8")
    git(repo, "add", "s.txt")                                                            # 인덱스에만 있음 — 목록을 못 만들면 놓친다
    r = run_with(repo, failing_git(tmp_path, "ls-files"))
    assert r.returncode == 1 and "통과" not in r.stdout


def test_f_a_failing_line_lookup_blocks_instead_of_passing(repo, tmp_path):
    """걸린 파일을 찾은 뒤 줄 번호를 찾는 두 번째 git grep(-h)만 실패해도 통과로 끝내지 않는다."""
    (repo / "s.txt").write_text(FAKE["github-token"] + "\n", encoding="utf-8")
    git(repo, "add", "s.txt")
    r = run_with(repo, failing_git(tmp_path, "-h"))
    assert r.returncode == 1 and "통과" not in r.stdout


def test_f_a_failing_staged_listing_blocks_instead_of_passing(repo, tmp_path):
    (repo / "s.txt").write_text(FAKE["github-token"] + "\n", encoding="utf-8")
    git(repo, "add", "s.txt")
    r = run_with(repo, failing_git(tmp_path, "diff"), "--staged")
    assert r.returncode == 1 and "통과" not in r.stdout


# ── 결과 기록·이름 검사·파일 고르기 실패도 막는다(#187 자동 리뷰 87e7f1d 필수 보완) ──
def failing_tool(tmp_path, tool, when):
    """`tool`을 인자에 `when`이 있을 때만 실패(2)시키고 나머지는 진짜 도구로 넘기는 PATH."""
    real = shutil.which(tool)
    d = tmp_path / f"fake-{tool}-{abs(hash(when))}"
    d.mkdir()
    (d / tool).write_text(f'#!/usr/bin/env bash\nfor a in "$@"; do [ "$a" = "{when}" ] && {{ echo "{tool}: 실패" >&2; exit 2; }}; done\nexec "{real}" "$@"\n',
                          encoding="utf-8")
    (d / tool).chmod(0o755)
    return {**env(), "PATH": f"{d}{os.pathsep}{os.environ['PATH']}"}


@pytest.mark.parametrize("tool,when", [("cut", "-d:"), ("grep", "-Fxq")])
def test_f_a_failing_result_or_selection_step_blocks_instead_of_passing(repo, tmp_path, tool, when):
    """줄 번호 결과 기록(cut -d:) · 출처별 파일 고르기(grep -Fxq) · 이름 목록 정리(sort -u) 중 하나가 실패해도 통과로 끝내지 않는다."""
    (repo / "s.txt").write_text(FAKE["github-token"] + "\n", encoding="utf-8")
    git(repo, "add", "s.txt")
    r = run_with(repo, failing_tool(tmp_path, tool, when))
    assert r.returncode == 1 and "통과" not in r.stdout


def test_f_a_failing_name_listing_blocks_instead_of_passing(repo, tmp_path):
    """내용은 깨끗하고 위험한 이름(.env)만 있을 때, 이름 목록을 읽지 못하면 「해당 없음」으로 끝내지 않는다."""
    (repo / ".env").write_text("X=1\n", encoding="utf-8")
    git(repo, "add", "-A")
    real = shutil.which("cat")
    d = tmp_path / "fakecat"
    d.mkdir()
    (d / "cat").write_text(f'#!/usr/bin/env bash\ncase "$*" in *files.*) echo "cat: 실패" >&2; exit 1;; esac\nexec "{real}" "$@"\n', encoding="utf-8")
    (d / "cat").chmod(0o755)
    r = run_with(repo, {**env(), "PATH": f"{d}{os.pathsep}{os.environ['PATH']}"})
    assert r.returncode == 1 and "통과" not in r.stdout


# ── 검색 결과 파일을 열지 못한 1을 「걸린 것 없음」으로 받지 않는다(#187 자동 리뷰 95206d2 필수 보완) ──
@pytest.mark.parametrize("blocked", ["hit", "lines"])
def test_f_an_unwritable_search_output_is_not_taken_as_no_match(repo, tmp_path, blocked):
    """bash는 결과 파일을 열지 못하면 명령을 실행하지 않고 1을 돌려준다 — git grep의 1(없음)과 같아 통과로 끝나면 안 된다.
    가짜 mktemp가 임시 디렉터리 안 결과 파일 자리에 폴더를 미리 만들어 그 파일만 열 수 없게 한다."""
    (repo / "s.txt").write_text(FAKE["github-token"] + "\n", encoding="utf-8")
    git(repo, "add", "s.txt")
    real = shutil.which("mktemp")
    d = tmp_path / f"mk-{blocked}"
    d.mkdir()
    (d / "mktemp").write_text(f'#!/usr/bin/env bash\nt=$("{real}" "$@") || exit 1\nmkdir "$t/{blocked}"\necho "$t"\n', encoding="utf-8")
    (d / "mktemp").chmod(0o755)
    r = run_with(repo, {**env(), "PATH": f"{d}{os.pathsep}{os.environ['PATH']}"})
    assert r.returncode == 1 and "통과" not in r.stdout


def test_f_a_failing_result_sink_blocks_even_when_the_search_succeeds(repo, tmp_path):
    """검색은 성공(0)했는데 결과를 받는 쪽(cat)이 입력을 다 읽고 실패해도 통과로 끝내지 않는다(검색 종료 코드만으로는 못 잡는 경우)."""
    (repo / "s.txt").write_text(FAKE["github-token"] + "\n", encoding="utf-8")
    git(repo, "add", "s.txt")
    real = shutil.which("cat")
    d = tmp_path / "sinkcat"
    d.mkdir()
    (d / "cat").write_text(f'#!/usr/bin/env bash\n[ $# -eq 0 ] && {{ "{real}" > /dev/null; exit 1; }}\nexec "{real}" "$@"\n', encoding="utf-8")
    (d / "cat").chmod(0o755)
    r = run_with(repo, {**env(), "PATH": f"{d}{os.pathsep}{os.environ['PATH']}"})
    assert r.returncode == 1 and "통과" not in r.stdout


# ------------------------------------------------------------------ ARN 안의 계정 번호(2026-12-03(목): 실행 보고서의 AWS 오류 문구가 커밋에 들어갔는데 검사가 통과했다)
REAL_LOOKING = "4" * 12                                   # 실제 계정이 아니다. 이 파일이 검사에 걸리지 않게 조각으로 만든다
FAKES = ("1234567890" + "12", "9" * 12, "0" * 12)          # 문서·시험이 쓰는 자리 표시 번호는 허용한다


def arn(account: str, rest: str = "assumed-role/x/y") -> str:
    return "arn:" + "aws:sts::" + account + ":" + rest


def test_an_account_number_inside_an_arn_is_caught_and_not_printed(repo):
    (repo / "report.md").write_text(f"ok\nUser: {arn(REAL_LOOKING)} is not authorized {NEIGHBOR}\n", encoding="utf-8")
    git(repo, "add", "-A")
    r = check(repo)
    assert r.returncode == 1 and "report.md:2 [aws-account-in-arn]" in r.stdout
    assert REAL_LOOKING not in r.stdout + r.stderr and NEIGHBOR not in r.stdout + r.stderr


@pytest.mark.parametrize("text", [arn(FAKES[0]), arn(FAKES[1]), arn(FAKES[2]), "arn:" + "aws:ec2:ap-southeast-2::snapshot/*",
                                  "arn:" + "aws:iam::<ACCT>:role/x", "run id " + "4" * 12])
def test_placeholder_accounts_accountless_arns_and_bare_numbers_pass(repo, text):
    (repo / "a.md").write_text(text + "\n", encoding="utf-8")
    git(repo, "add", "-A")
    r = check(repo)
    assert r.returncode == 0, r.stdout + r.stderr


def test_a_real_looking_arn_on_the_same_line_as_a_placeholder_one_is_still_caught(repo):
    (repo / "a.md").write_text(f"{arn(FAKES[0])} -> {arn(REAL_LOOKING)}\n", encoding="utf-8")
    git(repo, "add", "-A")
    r = check(repo)
    assert r.returncode == 1 and "a.md:1 [aws-account-in-arn]" in r.stdout


def test_an_account_number_removed_by_a_later_commit_is_still_caught_at_push(repo):
    (repo / "r.md").write_text(arn(REAL_LOOKING) + "\n", encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "leak")
    (repo / "r.md").unlink()
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "remove")
    head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=repo, env=env(), capture_output=True, text=True).stdout.strip()
    r = subprocess.run(["bash", "scripts/check_secrets.sh", "--from-push-stdin"], cwd=repo, env=env(), capture_output=True, text=True, timeout=60,
                       input=f"refs/heads/x {head} refs/heads/x {'0' * 40}\n")
    assert r.returncode == 1 and "[aws-account-in-arn]" in r.stdout and REAL_LOOKING not in r.stdout + r.stderr


# ---- L2 실행 설정(계정 번호가 들어가는 개인 파일)과 그 백업 — 이름을 바꾼 백업도 막는다(#246 리뷰) ----
# 불변 조건: 파일 이름(마지막 경로 조각)에 `l2_env.sh`가 들어가면 개인 설정이나 그 사본이다 — 편집기 백업(`~`·`.swp`·`#…#`)도 같다.
L2_ENV_COPIES = ["l2_env.sh", "code/server_guard/l2_env.sh.bak-mfa-name", "x/l2_env.sh.orig", "code/server_guard/l2_env.sh~",
                 "code/server_guard/.l2_env.sh.swp", "code/server_guard/#l2_env.sh#", "code/server_guard/l2_env.sh.swo"]


@pytest.mark.parametrize("fname", L2_ENV_COPIES)
def test_personal_l2_env_files_and_their_backups_are_dangerous_names(repo, fname):
    p = repo / fname
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("X=1\n", encoding="utf-8")
    git(repo, "add", "-f", "-A")
    r = check(repo, "--staged")
    assert r.returncode == 1 and "[위험한 파일 이름]" in r.stdout and Path(fname).name in r.stdout


def test_the_l2_env_example_is_not_a_dangerous_name(repo):
    (repo / "l2_env.example.sh").write_text("ACCT=000000000000\n", encoding="utf-8")
    git(repo, "add", "-A")
    assert check(repo, "--staged").returncode == 0


@pytest.mark.parametrize("path, ignored", [*[(c, True) for c in L2_ENV_COPIES], ("code/server_guard/l2_env.example.sh", False)])
def test_gitignore_keeps_personal_l2_env_files_and_backups_out(path, ignored):
    r = subprocess.run(["git", "check-ignore", "--no-index", "-q", path], cwd=ROOT, env=env(), capture_output=True, text=True)
    assert r.returncode == (0 if ignored else 1), r.stderr


# ---- GitHub App·OAuth 토큰과 OpenAI 프로젝트 ID(2026-12-05 공개 전환 점검: ghp_·github_pat_만 보고 gho_·ghu_·ghs_·ghr_·proj_는 통과했다) ----
# 불변 조건: GitHub 토큰은 접두어 gh + p(개인)·o(OAuth)·u(사용자-서버)·s(서버-서버)·r(갱신) 모두 [github-token]으로 막는다.
# OpenAI 프로젝트 ID는 [openai-project-id]로 막되, 가린 표기(proj_<PROJ>)와 영어 소문자 낱말 식별자(proj_dependencies)는 통과한다.
@pytest.mark.parametrize("kind", ["o", "u", "s", "r"])
def test_github_app_and_oauth_tokens_are_caught_and_not_printed(repo, kind):
    value = "gh" + kind + "_" + "Q7" * 18
    (repo / "s.txt").write_text(f"x\ntoken = {value}  {NEIGHBOR}\n", encoding="utf-8")
    git(repo, "add", "-A")
    r = check(repo)
    assert r.returncode == 1 and "s.txt:2 [github-token]" in r.stdout
    assert not leaked(r.stdout + r.stderr, value)


def test_an_openai_project_id_removed_by_a_later_commit_is_still_caught_at_push(repo):
    base = head(repo)
    value = secret_then_removed(repo, FAKE["openai-project-id"])
    assert check(repo).returncode == 0                                                   # 마지막 상태만 보면 통과한다
    r = push_check(repo, [f"refs/heads/main {head(repo)} refs/heads/main {base}"])
    assert r.returncode == 1 and "s.txt:1 [openai-project-id]" in r.stdout and not leaked(r.stdout + r.stderr, value)


@pytest.mark.parametrize("text", [
    "proj_<PROJ>",                                       # 저장소에 이미 쓰는 가린 표기
    "proj_" + "dependencies = load()",                   # 영어 소문자 낱말 식별자
    "proj_" + "settings_dir_name_here",                  # 밑줄로 끊긴 짧은 낱말들
    "proj_" + "Ab1",                                     # 10글자 미만
    "ghost_" + "Q7" * 18,                                # gh + 다른 글자 + _ (토큰 접두어 아님)
    "gh" + "x_" + "Q7" * 18,                             # 없는 접두어
    "gh" + "s_" + "Q7" * 10,                             # 30글자 미만
])
def test_masked_project_ids_and_lookalike_words_pass(repo, text):
    (repo / "s.txt").write_text(f"{text}\n", encoding="utf-8")
    git(repo, "add", "-A")
    r = check(repo)
    assert r.returncode == 0, r.stdout


def test_a_real_looking_project_id_on_the_same_line_as_a_lowercase_word_is_still_caught(repo):
    (repo / "s.txt").write_text("proj_" + f"dependencies {FAKE['openai-project-id']}\n", encoding="utf-8")
    git(repo, "add", "-A")
    r = check(repo)
    assert r.returncode == 1 and "s.txt:1 [openai-project-id]" in r.stdout
