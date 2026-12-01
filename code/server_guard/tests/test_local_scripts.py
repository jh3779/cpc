"""임시 운영(GitHub Actions 중단)에서 유일한 방어선인 **로컬 검증 스크립트**의 정직함을 고정한다(#74 자동 리뷰 후속).

① 시험을 건너뛴 실행이 PR용 한 줄에 '통과'로 나오지 않는다 ② pre-push 훅은 현재 브랜치가 아니라 **실제로 올라가는 ref**를 보고 시험 여부를 정한다
③ 건수를 읽지 못하면 통과로 보지 않는다. 실제 AWS·네트워크는 쓰지 않는다(임시 git 저장소와 가짜 파이썬만 쓴다)."""
from __future__ import annotations

import os
import shutil
import stat
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
SCRIPTS = ROOT / "scripts"
ZERO = "0" * 40


def clean_env(**extra):
    """**git이 훅에 넘기는 `GIT_*` 환경 변수를 모두 뺀 환경**. pre-push 훅 안에서 이 시험이 돌면 `GIT_DIR`·`GIT_INDEX_FILE` 등이 export되어 있어, 임시 저장소를 만든다고 한 명령이
    **진짜 저장소를 건드린다**(실제로 `git init`이 진짜 저장소의 `core.bare`를 `true`로 바꾸고 가짜 커밋·브랜치가 생겼다 — 2026-11-29(일) 사고). 그래서 모든 git 호출에서 이 변수들을 지운다."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(extra)
    return env


def run(cmd, cwd, env=None, stdin=None):
    base = clean_env() if env is None else {k: v for k, v in env.items() if not k.startswith("GIT_")}
    return subprocess.run(cmd, cwd=cwd, env=base, input=stdin, capture_output=True, text=True, timeout=60)


def git(cwd, *args):
    r = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, check=True,
                       env=clean_env(GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@example.com", GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@example.com"))
    return r.stdout.strip()


@pytest.fixture
def repo(tmp_path):
    """main(문서만) 위에 `docs-branch`(문서만 바꿈)와 `code-branch`(code/ 바꿈)가 있는 임시 저장소. 현재 브랜치는 docs-branch."""
    git(tmp_path, "init", "-q", "-b", "main")
    assert Path(git(tmp_path, "rev-parse", "--show-toplevel")).resolve() == tmp_path.resolve()          # 진짜 저장소가 아니라 임시 저장소를 보고 있다는 확인(사고 재발 방지)
    (tmp_path / "scripts").mkdir()
    shutil.copy(SCRIPTS / "run_code_tests.sh", tmp_path / "scripts" / "run_code_tests.sh")
    (tmp_path / "code" / "server_guard").mkdir(parents=True)
    (tmp_path / "README.md").write_text("base\n", encoding="utf-8")
    (tmp_path / "code" / "server_guard" / "keep.txt").write_text("k\n", encoding="utf-8")
    git(tmp_path, "add", "-A")
    git(tmp_path, "commit", "-q", "-m", "base")
    git(tmp_path, "switch", "-q", "-c", "code-branch")
    (tmp_path / "code" / "server_guard" / "x.py").write_text("x = 1\n", encoding="utf-8")
    git(tmp_path, "add", "-A")
    git(tmp_path, "commit", "-q", "-m", "code")
    git(tmp_path, "switch", "-q", "main")
    git(tmp_path, "switch", "-q", "-c", "docs-branch")
    (tmp_path / "README.md").write_text("docs change\n", encoding="utf-8")
    git(tmp_path, "add", "-A")
    git(tmp_path, "commit", "-q", "-m", "docs")
    return tmp_path


@pytest.fixture
def fake_python(tmp_path_factory):
    """pytest·moto가 있는 척하는 가짜 파이썬: import 확인은 성공하고, `-m pytest`는 통과 줄을 출력한다."""
    p = tmp_path_factory.mktemp("py") / "python"
    p.write_text("#!/bin/sh\ncase \"$1\" in\n  -c) exit 0 ;;\n  -m) echo '7 passed in 0.1s'; exit 0 ;;\nesac\nexit 0\n", encoding="utf-8")
    p.chmod(p.stat().st_mode | stat.S_IEXEC)
    return str(p)


def sha(repo, ref):
    return git(repo, "rev-parse", ref)


def hook(repo, lines, fake_python):
    env = {**os.environ, "SG_PYTHON": fake_python}
    env.pop("SG_SKIP_TESTS", None)
    return run(["bash", "scripts/run_code_tests.sh", "--if-code-changed", "--from-push-stdin"], repo, env, "\n".join(lines) + "\n")


def test_pushing_a_code_branch_that_is_checked_out_runs_the_tests(repo, fake_python):
    git(repo, "switch", "-q", "code-branch")                                                              # 올라가는 브랜치를 체크아웃했다 → 시험한 코드 = 올라가는 코드
    line = f"refs/heads/code-branch {sha(repo, 'code-branch')} refs/heads/code-branch {ZERO}"
    r = hook(repo, [line], fake_python)
    assert r.returncode == 0 and "시험 시작" in r.stdout and "건너뜁니다" not in r.stdout, r.stdout + r.stderr


def test_pushing_a_code_branch_that_is_not_checked_out_is_refused_not_tested_against_the_wrong_tree(repo, fake_python):
    line = f"refs/heads/code-branch {sha(repo, 'code-branch')} refs/heads/code-branch {ZERO}"           # 현재 브랜치는 docs-branch
    r = hook(repo, [line], fake_python)
    assert r.returncode != 0 and "체크아웃" in r.stderr and "시험 시작" not in r.stdout, r.stdout + r.stderr   # docs-branch 시험이 통과했다고 code-branch를 올리지 않는다


def test_a_pushed_code_change_with_unsaved_code_edits_is_refused(repo, fake_python):
    git(repo, "switch", "-q", "code-branch")
    (repo / "code" / "server_guard" / "x.py").write_text("x = 2\n", encoding="utf-8")                     # 커밋하지 않은 변경 — 시험은 이 코드를 돌리지만 올라가는 것은 커밋이다
    line = f"refs/heads/code-branch {sha(repo, 'code-branch')} refs/heads/code-branch {ZERO}"
    r = hook(repo, [line], fake_python)
    assert r.returncode != 0 and "저장하지 않은 변경" in r.stderr and "시험 시작" not in r.stdout, r.stdout + r.stderr


def test_unsaved_edits_to_the_check_scripts_or_hook_config_are_refused_too(repo, fake_python):
    """시험이 복사해 쓰는 `scripts/`·`lefthook.yml`의 미저장 수정은 커밋에 없는 정상 버전으로 시험을 통과시킬 수 있다(자동 리뷰 #81)."""
    git(repo, "switch", "-q", "code-branch")
    (repo / "scripts" / "run_code_tests.sh").write_text((repo / "scripts" / "run_code_tests.sh").read_text(encoding="utf-8") + "\n# local edit\n", encoding="utf-8")
    line = f"refs/heads/code-branch {sha(repo, 'code-branch')} refs/heads/code-branch {ZERO}"
    r = hook(repo, [line], fake_python)
    assert r.returncode != 0 and "저장하지 않은 변경" in r.stderr and "시험 시작" not in r.stdout, r.stdout + r.stderr


def test_the_local_ci_line_says_it_is_void_when_there_are_unsaved_changes(repo, fake_python, tmp_path):
    for name in ("local_ci.sh", "check_secrets.sh", "check_links.py"):
        shutil.copy(SCRIPTS / name, repo / "scripts" / name)
    git(repo, "add", "-A"); git(repo, "commit", "-q", "-m", "scripts")
    (repo / "README.md").write_text("edited but not committed\n", encoding="utf-8")
    env = {**os.environ, "SG_PYTHON": fake_python}
    env.pop("SG_SKIP_TESTS", None)
    r = run(["bash", "scripts/local_ci.sh", "--docs-only"], repo, env)
    last = [l for l in r.stdout.splitlines() if l.startswith("로컬 검증")][-1]
    assert "저장하지 않은 변경이 있음" in last and "이 줄은 무효" in last, last


def test_unsaved_docs_edits_do_not_block_a_code_push(repo, fake_python):
    git(repo, "switch", "-q", "code-branch")
    (repo / "README.md").write_text("scratch notes\n", encoding="utf-8")                                  # code/ 밖의 변경은 시험 대상 코드와 무관하다
    line = f"refs/heads/code-branch {sha(repo, 'code-branch')} refs/heads/code-branch {ZERO}"
    r = hook(repo, [line], fake_python)
    assert r.returncode == 0 and "시험 시작" in r.stdout, r.stdout + r.stderr


def test_the_skip_switch_still_lets_a_non_checked_out_branch_through(repo, fake_python):
    line = f"refs/heads/code-branch {sha(repo, 'code-branch')} refs/heads/code-branch {ZERO}"
    env = {**os.environ, "SG_PYTHON": fake_python, "SG_SKIP_TESTS": "1"}
    r = run(["bash", "scripts/run_code_tests.sh", "--if-code-changed", "--from-push-stdin"], repo, env, line + "\n")
    assert r.returncode == 0 and "SG_SKIP_TESTS=1" in r.stdout, r.stdout + r.stderr


def test_pushing_only_a_docs_branch_skips_the_tests(repo, fake_python):
    line = f"refs/heads/docs-branch {sha(repo, 'docs-branch')} refs/heads/docs-branch {ZERO}"
    r = hook(repo, [line], fake_python)
    assert r.returncode == 0 and "건너뜁니다" in r.stdout and "시험 시작" not in r.stdout, r.stdout + r.stderr


def test_any_code_change_among_several_pushed_refs_runs_the_tests(repo, fake_python):
    git(repo, "switch", "-q", "code-branch")
    lines = [f"refs/heads/docs-branch {sha(repo, 'docs-branch')} refs/heads/docs-branch {ZERO}",
             f"refs/heads/code-branch {sha(repo, 'code-branch')} refs/heads/code-branch {ZERO}"]
    r = hook(repo, lines, fake_python)
    assert "시험 시작" in r.stdout, r.stdout


def test_an_existing_remote_branch_is_compared_against_what_the_remote_already_has(repo, fake_python):
    git(repo, "switch", "-q", "code-branch")
    (repo / "README.md").write_text("more docs\n", encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "docs on top of code")
    old, new = sha(repo, "code-branch~1"), sha(repo, "code-branch")
    r = hook(repo, [f"refs/heads/code-branch {new} refs/heads/code-branch {old}"], fake_python)          # 원격은 이미 code/ 변경을 갖고 있고 이번 push는 문서뿐이다
    assert "건너뜁니다" in r.stdout and "시험 시작" not in r.stdout, r.stdout


def test_a_branch_deletion_push_has_no_code_to_test(repo, fake_python):
    r = hook(repo, [f"(delete) {ZERO} refs/heads/old {sha(repo, 'docs-branch')}"], fake_python)
    assert "건너뜁니다" in r.stdout, r.stdout


def test_no_refs_on_stdin_means_the_tests_run_because_we_are_not_sure(repo, fake_python):
    env = {**os.environ, "SG_PYTHON": fake_python}
    r = run(["bash", "scripts/run_code_tests.sh", "--if-code-changed", "--from-push-stdin"], repo, env, "")
    assert "시험 시작" in r.stdout, r.stdout


def test_an_unknown_remote_commit_and_no_main_baseline_falls_back_to_running_the_tests(repo, fake_python):
    git(repo, "branch", "-q", "-m", "main", "trunk")                                                    # main 기준을 구할 수 없다
    line = f"refs/heads/docs-branch {sha(repo, 'docs-branch')} refs/heads/docs-branch {'a' * 40}"      # 원격이 가진 커밋을 로컬이 모른다
    r = hook(repo, [line], fake_python)
    assert "시험 시작" in r.stdout, r.stdout


def test_the_manual_mode_still_looks_at_the_current_branch(repo, fake_python):
    env = {**os.environ, "SG_PYTHON": fake_python}
    r = run(["bash", "scripts/run_code_tests.sh", "--if-code-changed"], repo, env)
    assert "건너뜁니다" in r.stdout, r.stdout                                                           # docs-branch는 code/를 바꾸지 않았다


def test_lefthook_passes_stdin_to_the_code_tests_command():
    text = (ROOT / "lefthook.yml").read_text(encoding="utf-8")
    block = text[text.index("code-tests:"):]
    assert "--from-push-stdin" in block and "use_stdin: true" in block


# ---- local_ci.sh: 시험을 건너뛴 실행을 통과로 쓰지 않는다 ----
def local_ci(env_extra, args=()):
    env = {**os.environ, **env_extra}
    env.pop("SG_SKIP_TESTS", None) if "SG_SKIP_TESTS" not in env_extra else None
    return run(["bash", "scripts/local_ci.sh", *args], ROOT, env)


def test_a_skipped_test_run_is_not_reported_as_a_pass_and_exits_with_2():
    r = local_ci({"SG_SKIP_TESTS": "1"})
    last = [l for l in r.stdout.splitlines() if l.startswith("로컬 검증")][-1]
    assert "건너뜀(SG_SKIP_TESTS=1)" in last and "통과가 아님" in last and "통과(건수" not in last, last
    assert r.returncode == 2, (r.returncode, r.stdout[-600:])


def test_the_docs_only_mode_still_says_the_tests_were_skipped_and_exits_0():
    r = local_ci({}, ["--docs-only"])
    last = [l for l in r.stdout.splitlines() if l.startswith("로컬 검증")][-1]
    assert "코드 시험 건너뜀(--docs-only)" in last, last
    assert r.returncode == 0


def test_a_test_run_that_prints_no_pass_count_is_not_a_pass(repo, tmp_path):
    """가짜 파이썬이 통과 줄 없이 성공 코드만 돌려주면(시험이 돌았다는 증거 없음) 통과로 쓰지 않는다 — 임시 저장소에서 local_ci를 돌려 확인한다."""
    for name in ("local_ci.sh", "run_code_tests.sh", "check_secrets.sh", "check_links.py"):
        shutil.copy(SCRIPTS / name, repo / "scripts" / name)
    silent = tmp_path / "silent_python"
    silent.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    silent.chmod(silent.stat().st_mode | stat.S_IEXEC)
    env = {**os.environ, "SG_PYTHON": str(silent)}
    env.pop("SG_SKIP_TESTS", None)
    r = run(["bash", "scripts/local_ci.sh"], repo, env)
    last = [l for l in r.stdout.splitlines() if l.startswith("로컬 검증")][-1]
    assert "건수를 확인하지 못함" in last and "통과(건수" not in last, last
    assert r.returncode == 1


def test_these_tests_survive_the_git_environment_a_pre_push_hook_exports(repo, fake_python, tmp_path_factory, monkeypatch):
    """회귀 시험: 훅이 `GIT_DIR`·`GIT_INDEX_FILE`을 export한 환경에서 돌려도 **그 저장소는 건드리지 않는다**. (미끼 저장소를 가리키게 해 둔다 — 진짜 저장소를 가리키면 이 시험이 깨질 때 사고가 난다.)"""
    decoy = tmp_path_factory.mktemp("decoy") / "decoy.git"
    subprocess.run(["git", "init", "-q", "--bare", str(decoy)], check=True, env=clean_env())
    before = (decoy / "config").read_text(encoding="utf-8")
    git(repo, "switch", "-q", "code-branch")                                                              # 올라가는 브랜치를 체크아웃해 둔다(아니면 훅이 멈춘다)
    monkeypatch.setenv("GIT_DIR", str(decoy))
    monkeypatch.setenv("GIT_INDEX_FILE", str(decoy / "index"))
    line = f"refs/heads/code-branch {sha(repo, 'code-branch')} refs/heads/code-branch {ZERO}"
    r = hook(repo, [line], fake_python)
    assert "시험 시작" in r.stdout, r.stdout + r.stderr
    assert (decoy / "config").read_text(encoding="utf-8") == before                                       # 설정이 바뀌지 않았다
    assert not any((decoy / "refs" / "heads").iterdir()) and not (decoy / "index").exists()                # 브랜치·인덱스가 생기지 않았다


@pytest.fixture
def uv_env(tmp_path_factory):
    """uv로 만든 것처럼 보이는 가짜 가상환경(pyvenv.cfg에 `uv =` 줄)과, 받은 인자를 기록하는 가짜 `uv`. 실제 uv·네트워크는 쓰지 않는다."""
    base = tmp_path_factory.mktemp("uvenv")
    venv = base / "venv"
    (venv / "bin").mkdir(parents=True)
    (venv / "pyvenv.cfg").write_text("home = /x\nuv = 0.12.5\n", encoding="utf-8")
    py = venv / "bin" / "python"
    py.write_text("#!/bin/sh\ncase \"$1\" in\n  -c)\n    case \"$2\" in\n"
                  "      *sys.prefix*) echo \"$(dirname \"$(dirname \"$0\")\")\" ;;\n"
                  "      *dependency-groups*) echo \"${FAKE_SDK:-0}\" ;;\n    esac\n    exit 0 ;;\n"
                  "  -m) echo '7 passed in 0.1s'; exit 0 ;;\nesac\nexit 0\n", encoding="utf-8")
    uvbin = base / "bin"
    uvbin.mkdir()
    uv = uvbin / "uv"
    uv.write_text("#!/bin/sh\necho \"$@\" >> \"$UV_LOG\"\nexit \"${FAKE_UV_EXIT:-0}\"\n", encoding="utf-8")
    for f in (py, uv):
        f.chmod(f.stat().st_mode | stat.S_IEXEC)
    return {"python": str(py), "path": f"{uvbin}{os.pathsep}{os.environ.get('PATH', '')}", "log": base / "uv.log"}


def _manual_run(repo, uv_env, sdk, uv_exit):
    env = {**os.environ, "SG_PYTHON": uv_env["python"], "PATH": uv_env["path"], "UV_LOG": str(uv_env["log"]),
           "FAKE_SDK": sdk, "FAKE_UV_EXIT": uv_exit}
    env.pop("SG_SKIP_TESTS", None)
    return run(["bash", "scripts/run_code_tests.sh"], repo, env)


@pytest.mark.parametrize("sdk, group_flag", [("1", True), ("0", False)])
def test_a_uv_environment_is_checked_against_the_lock_including_the_sdk_group_when_installed(repo, uv_env, sdk, group_flag):
    """SDK 묶음이 깔린 uv 환경은 `--group sdk`까지 넣어 잠금과 대조한다 — 기본 묶음만 대조하면 SDK 쪽 간접 의존성이 낡아도 통과한다(#165 자동 리뷰 2차)."""
    r = _manual_run(repo, uv_env, sdk, "0")
    assert r.returncode == 0 and "7 passed" in r.stdout, r.stderr
    args = uv_env["log"].read_text(encoding="utf-8")
    assert "sync --locked --check --inexact" in args and ("--group sdk" in args) is group_flag


def test_a_uv_environment_that_differs_from_the_lock_is_not_tested(repo, uv_env):
    r = _manual_run(repo, uv_env, "1", "1")
    assert r.returncode == 1 and "uv.lock과 다릅니다" in r.stderr and "passed" not in r.stdout
