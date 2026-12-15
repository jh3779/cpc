"""`scripts/check_pr_sha.sh` — PR 머리 SHA와 PR 본문 「로컬 검증」 줄의 SHA 대조(이슈 #170 겪은 문제 6번).

GitHub Actions가 꺼진 임시 운영(D-022)에서 이 대조가 병합 전 방어선의 하나다. 진짜 `gh`는 부르지 않는다: 임시 폴더의 가짜 `gh`가 미리 정한 JSON을 출력하고,
`GH_BIN`으로 그 파일을 가리킨다. 게시·수정 호출(`pr edit` 등)이 한 번이라도 오면 가짜 `gh`가 실패하고 기록을 남겨 시험이 잡는다(읽기 전용 확인)."""
from __future__ import annotations

import json
import stat
import subprocess
from pathlib import Path

import pytest

from test_local_scripts import clean_env

ROOT = Path(__file__).resolve().parents[3]
SCRIPT = ROOT / "scripts" / "check_pr_sha.sh"

HEAD = "cebded6a1b2c3d4e5f60718293a4b5c6d7e8f901"
OLD = "ddbb69d"
LINE_OK = "로컬 검증 2026-12-02 03:27 · chore/agent-checkpoint-33 @ cebded6 · 문서 검사(비밀값·링크) ✅ 통과 · 코드 시험 2223 passed, 8 skipped"
LINE_OLD = LINE_OK.replace("cebded6", OLD)

FAKE_GH = """#!/bin/sh
# 가짜 gh: `gh pr view <번호> --json ...` 와 (`--require-ci`용) 워크플로 ci.yml의 실행 목록·커밋의 check-runs **읽기**만 받아 미리 정한 JSON을 출력한다. 그 밖의 호출은 기록하고 실패한다.
echo "$@" >> "$FAKE_GH_LOG"
if [ "$1" = "api" ] && [ "$#" -eq 2 ]; then
  case "$2" in
    repos/{owner}/{repo}/commits/*/check-runs?per_page=100)
      if [ -n "${FAKE_RUNS_FAIL:-}" ]; then echo "HTTP 502" >&2; exit 1; fi
      cat "$FAKE_RUNS_JSON"; exit 0 ;;
    repos/{owner}/{repo}/actions/workflows/ci.yml/runs?head_sha=*\\&per_page=100)
      if [ -n "${FAKE_WFRUNS_FAIL:-}" ]; then echo "HTTP 502" >&2; exit 1; fi
      cat "$FAKE_WFRUNS_JSON"; exit 0 ;;
  esac
fi
if [ "$1" = "pr" ] && [ "$2" = "view" ]; then
  if [ -n "${FAKE_GH_FAIL:-}" ]; then echo "GraphQL: Could not resolve to a PullRequest" >&2; exit 1; fi
  cat "$FAKE_GH_JSON"; exit 0
fi
echo "허용하지 않는 gh 호출: $*" >&2; exit 99
"""


@pytest.fixture
def gh(tmp_path):
    """(실행 함수, 호출 기록 파일). `check(body, *args, **pr)`는 가짜 gh를 쓰는 스크립트를 돌려 CompletedProcess를 돌려준다."""
    fake = tmp_path / "gh"
    fake.write_text(FAKE_GH, encoding="utf-8")
    fake.chmod(fake.stat().st_mode | stat.S_IEXEC)
    log = tmp_path / "gh.log"
    log.write_text("", encoding="utf-8")
    data = tmp_path / "pr.json"

    runs_file = tmp_path / "runs.json"
    wf_file = tmp_path / "wfruns.json"

    def check(body="", *args, head=HEAD, state="OPEN", draft=False, merge="CLEAN", fail=False, num="165", gh_bin=None, runs=None, runs_fail=False, wfruns=None, wfruns_fail=False):
        data.write_text(json.dumps({"headRefOid": head, "body": body, "state": state, "isDraft": draft, "mergeStateStatus": merge}), encoding="utf-8")
        runs_file.write_text(json.dumps({"check_runs": runs if runs is not None else []}), encoding="utf-8")
        wf_file.write_text(json.dumps({"workflow_runs": wfruns if wfruns is not None else [wfrun()]}), encoding="utf-8")   # 기본: ci.yml 실행 하나(check suite 11)
        argv = [] if num is None else [num]
        env = clean_env(GH_BIN=gh_bin or str(fake), FAKE_GH_JSON=str(data), FAKE_GH_LOG=str(log), FAKE_RUNS_JSON=str(runs_file), FAKE_WFRUNS_JSON=str(wf_file),
                        **({"FAKE_GH_FAIL": "1"} if fail else {}), **({"FAKE_RUNS_FAIL": "1"} if runs_fail else {}), **({"FAKE_WFRUNS_FAIL": "1"} if wfruns_fail else {}))
        return subprocess.run(["bash", str(SCRIPT), *argv, *args], cwd=ROOT, env=env, capture_output=True, text=True, timeout=60)

    check.log = log
    return check


def out(r):
    return r.stdout + r.stderr


def test_matching_seven_char_sha_passes(gh):
    r = gh(f"## 확인\n\n{LINE_OK}\n")
    assert r.returncode == 0, out(r)
    assert "✅ #165 머리 cebded6 = 본문 cebded6" in r.stdout, out(r)


def test_mismatching_sha_fails_and_says_how_to_fix(gh):
    r = gh(f"{LINE_OLD}\n")
    assert r.returncode == 1, out(r)
    assert "❌ #165 머리 cebded6 ≠ 본문 ddbb69d" in r.stdout and "갱신하세요" in r.stdout, out(r)


def test_prefix_match_accepts_longer_body_sha_but_not_a_non_prefix(gh):
    assert gh(LINE_OK.replace("cebded6", HEAD[:12])).returncode == 0                       # 12자리도 접두 일치면 통과
    assert gh(LINE_OK.replace("cebded6", "ebded6a")).returncode == 1                         # 머리의 중간 부분은 접두가 아니다
    assert gh(LINE_OK.replace("cebded6", "CEBDED6")).returncode == 0                         # 대소문자는 구분하지 않는다


def test_body_without_a_local_verification_line_fails(gh):
    r = gh("## 설명\n\n- [x] 다른 확인 @ cebded6\n머리 @ cebded6 에서 시험했습니다\n")      # @ SHA가 있어도 「로컬 검증」 줄이 아니면 기준이 아니다
    assert r.returncode == 1 and "「로컬 검증」으로 시작하는 줄이 없습니다" in r.stdout, out(r)


def test_local_verification_line_without_a_sha_fails(gh):
    r = gh("로컬 검증 2026-12-02 03:27 · 문서 검사 ✅ 통과 · 코드 시험 건너뜀(--docs-only)\n")
    assert r.returncode == 1 and "SHA" in r.stdout and "없습니다" in r.stdout, out(r)
    assert gh("로컬 검증 … @ abc12 · 짧은 SHA\n").returncode == 1                           # 7자리 미만은 SHA로 보지 않는다


def test_a_last_line_without_a_sha_fails_even_if_an_earlier_line_matches(gh):
    """자동 리뷰(#176)가 든 반례: 맞는 앞 줄 + SHA가 빠진 새 마지막 줄 → 마지막 줄이 기준이므로 앞 줄로 통과시키지 않는다."""
    r = gh(f"{LINE_OK}\n\n로컬 검증 2026-12-02 05:00 · 문서 검사 ✅ 통과(SHA 빠짐)\n")
    assert r.returncode == 1 and "SHA" in r.stdout and "없습니다" in r.stdout, out(r)
    assert gh(f"{LINE_OLD}\n{LINE_OK}\n로컬 검증 … 마지막 줄\n").returncode == 1
    assert gh(f"로컬 검증 … SHA 없는 앞 줄\n{LINE_OK}\n").returncode == 0                  # 반대: 앞 줄에 SHA가 없는 것은 상관없다(마지막 줄이 기준)


def test_checkbox_forms_are_recognized(gh):
    body = f"- [x] 로컬 검증 줄의 SHA가 현재 PR 머리와 같음 — {LINE_OK}\n"
    assert gh(body).returncode == 0
    assert gh(f"- [x] {LINE_OK}\n").returncode == 0
    assert gh(f"- [ ] {LINE_OK}\n").returncode == 0
    r = gh(f"- [x] 로컬 검증 줄의 SHA가 현재 PR 머리와 같음 — {LINE_OLD}\n")
    assert r.returncode == 1 and "본문 ddbb69d" in r.stdout, out(r)


def test_crlf_body_is_handled(gh):
    ok = gh(f"## 확인\r\n\r\n{LINE_OK}\r\n")
    assert ok.returncode == 0 and "본문 cebded6" in ok.stdout, out(ok)
    bad = gh(f"## 확인\r\n\r\n{LINE_OLD}\r\n")
    assert bad.returncode == 1 and "본문 ddbb69d" in bad.stdout, out(bad)
    # 줄 끝의 \r 이 SHA에 섞여 들어가 일치를 깨뜨리지 않는다(SHA가 줄 맨 끝인 경우)
    assert gh("로컬 검증 · b @ cebded6\r\n").returncode == 0


def test_only_the_local_verification_line_counts_not_other_old_shas(gh):
    body = f"이전 머리 @ {OLD} 에서 한 시험은 아래 재정렬로 무효입니다.\n- 참고: main 합치기 전 @ 1111111\n\n{LINE_OK}\n\n(끝) 비교용 @ 2222222\n"
    r = gh(body)
    assert r.returncode == 0 and "본문 cebded6" in r.stdout, out(r)                          # 첫 `@ sha`(ddbb69d)가 아니라 「로컬 검증」 줄이 기준
    r2 = gh(f"앞쪽 줄 @ cebded6\n\n{LINE_OLD}\n")                                           # 반대: 앞쪽 줄이 맞아도 「로컬 검증」 줄이 옛 값이면 실패
    assert r2.returncode == 1 and "본문 ddbb69d" in r2.stdout, out(r2)


def test_last_sha_on_the_line_and_last_line_win(gh):
    r = gh(f"로컬 검증 … 비교 @ {OLD} 이후 · {LINE_OK}\n")                                  # 한 줄 안에서는 마지막 `@ sha`
    assert r.returncode == 0, out(r)
    r2 = gh(f"{LINE_OLD}\n{LINE_OK}\n")                                                      # 줄이 여럿이면 마지막 줄
    assert r2.returncode == 0 and "⚠️" in r2.stdout and OLD in r2.stdout, out(r2)             # 통과하되 옛 SHA가 남은 줄이 있다고 알려 준다
    assert gh(f"{LINE_OK}\n{LINE_OLD}\n").returncode == 1


def test_line_with_unsaved_changes_marker_is_void(gh):
    void = LINE_OK.replace("@ cebded6", "@ cebded6 (⚠️ 저장하지 않은 변경이 있음 — 이 줄은 무효, 커밋 뒤 다시 실행)")
    r = gh(f"{void}\n")
    assert r.returncode == 1 and "무효" in r.stdout and "저장하지 않은 변경" in r.stdout, out(r)   # SHA가 머리와 같아도 무효 줄은 실패
    assert gh(LINE_OK.replace("@ cebded6", "@ cebded6 (이 줄은 무효)") + "\n").returncode == 1


def test_a_clean_checkbox_that_merely_mentions_the_marker_is_not_void(gh):
    body = f"- [x] 로컬 검증 줄에 「저장하지 않은 변경이 있음」이 없다 · @ cebded6\n"
    assert gh(body).returncode == 0                                                          # 문구를 언급만 한 줄(⚠️·'이 줄은 무효' 없음)은 무효가 아니다


@pytest.mark.parametrize("kwargs, needle", [
    ({"merge": "DIRTY"}, "mergeStateStatus=DIRTY"),
    ({"merge": "BLOCKED"}, "mergeStateStatus=BLOCKED"),
    ({"merge": "UNKNOWN"}, "UNKNOWN"),
    ({"draft": True}, "초안"),
    ({"state": "CLOSED"}, "state=CLOSED"),
    ({"state": "MERGED"}, "state=MERGED"),
])
def test_merge_ready_fails_when_not_clean_open_and_ready(gh, kwargs, needle):
    r = gh(f"{LINE_OK}\n", "--merge-ready", **kwargs)
    assert r.returncode == 1, out(r)
    assert needle in r.stdout and "병합 준비가 안 됐습니다" in r.stdout, out(r)
    assert gh(f"{LINE_OK}\n", **kwargs).returncode == 0                                      # --merge-ready 없이는 SHA만 본다


def test_merge_ready_passes_when_sha_matches_and_clean_open_ready(gh):
    r = gh(f"{LINE_OK}\n", "--merge-ready")
    assert r.returncode == 0 and "병합 가능" in r.stdout, out(r)
    assert gh(f"{LINE_OK}\n", "--merge-ready", num="165").returncode == 0


def test_merge_ready_still_fails_on_a_sha_mismatch_even_if_clean(gh):
    r = gh(f"{LINE_OLD}\n", "--merge-ready")
    assert r.returncode == 1 and "≠" in r.stdout, out(r)


def test_merge_ready_reports_every_reason(gh):
    r = gh(f"{LINE_OLD}\n", "--merge-ready", state="CLOSED", draft=True, merge="DIRTY")
    assert r.returncode == 1, out(r)
    for needle in ("불일치", "state=CLOSED", "초안", "DIRTY"):
        assert needle in r.stdout, out(r)


def test_missing_or_bad_arguments_are_a_usage_error(gh):
    for argv in ([], ["abc"], ["165", "166"], ["165", "--nope"]):
        r = subprocess.run(["bash", str(SCRIPT), *argv], cwd=ROOT, env=clean_env(GH_BIN="/nonexistent/gh"), capture_output=True, text=True, timeout=60)
        assert r.returncode == 2 and "사용:" in r.stderr, (argv, out(r))
    assert gh("", num=None).returncode == 2                                                  # 인자 없음 — 가짜 gh가 있어도 사용 오류


def test_gh_failure_is_exit_2_not_a_verdict(gh):
    r = gh(f"{LINE_OK}\n", fail=True)
    assert r.returncode == 2 and "gh pr view 165" in r.stderr and "PullRequest" in r.stderr, out(r)
    assert r.stdout == "" or "✅" not in r.stdout, out(r)
    missing = gh(f"{LINE_OK}\n", gh_bin="/nonexistent/gh")
    assert missing.returncode == 2 and "gh 를 찾지 못했습니다" in missing.stderr, out(missing)


def test_bad_gh_output_is_exit_2(gh, tmp_path):
    fake = tmp_path / "gh_bad"
    fake.write_text("#!/bin/sh\necho 'not json'\n", encoding="utf-8")
    fake.chmod(fake.stat().st_mode | stat.S_IEXEC)
    assert gh("", gh_bin=str(fake)).returncode == 2
    fake.write_text("#!/bin/sh\necho '{\"headRefOid\": \"\", \"body\": \"x\"}'\n", encoding="utf-8")   # 머리 SHA가 비어 있으면 판정하지 않는다
    assert gh("", gh_bin=str(fake)).returncode == 2


def test_script_is_read_only_it_only_calls_gh_pr_view(gh):
    gh(f"{LINE_OK}\n", "--merge-ready")
    gh(f"{LINE_OLD}\n")
    calls = [c for c in gh.log.read_text(encoding="utf-8").splitlines() if c]
    assert calls and all(c.startswith("pr view 165 --json ") for c in calls), calls          # --require-ci 없이는 gh api를 부르지 않는다
    src = SCRIPT.read_text(encoding="utf-8")
    for forbidden in ("pr edit", "pr comment", "pr review", "pr merge", "gh api", "issue "):
        assert f'"$GH" {forbidden}' not in src and f"$GH {forbidden}" not in src


# ── --require-ci (D-116): 머리 SHA에 성공한 `verify` 실행이 있어야 한다. 읽기만 한다 ──
def run(name="verify", status="completed", conclusion="success", started="2026-12-15T01:00:00Z", app="github-actions", suite=11):
    return {"name": name, "status": status, "conclusion": conclusion, "started_at": started, "app": {"slug": app}, "check_suite": {"id": suite}}


def wfrun(suite=11, head=HEAD):
    """워크플로 `ci.yml`의 실행 하나(GitHub의 workflow run). 그 실행이 만든 check suite의 id가 `check_suite_id`다."""
    return {"id": suite * 100, "check_suite_id": suite, "head_sha": head, "path": ".github/workflows/ci.yml"}


def test_require_ci_passes_with_a_successful_verify_run_on_the_head(gh):
    r = gh(f"{LINE_OK}\n", "--require-ci", runs=[run()])
    assert r.returncode == 0 and "CI(verify) 성공" in r.stdout, out(r)
    assert gh(f"{LINE_OK}\n", "--merge-ready", "--require-ci", runs=[run()]).returncode == 0


def test_require_ci_asks_for_the_exact_head_sha(gh):
    gh(f"{LINE_OK}\n", "--require-ci", runs=[run()])
    calls = gh.log.read_text(encoding="utf-8").splitlines()
    assert f"api repos/{{owner}}/{{repo}}/commits/{HEAD}/check-runs?per_page=100" in calls, calls
    assert f"api repos/{{owner}}/{{repo}}/actions/workflows/ci.yml/runs?head_sha={HEAD}&per_page=100" in calls, calls


@pytest.mark.parametrize("runs, needle", [
    ([], "성공한 CI(verify) 실행이 없습니다"),
    ([run(name="pytest")], "성공한 CI(verify) 실행이 없습니다"),                                     # 이름이 다른 검사는 인정하지 않는다
    ([run(app="some-other-app")], "성공한 CI(verify) 실행이 없습니다"),                              # 이름만 같은 다른 앱의 상태는 인정하지 않는다
    ([run(status="in_progress", conclusion=None)], "아직 끝나지 않았습니다"),
    ([run(conclusion="failure")], "success가 아닙니다(failure)"),
    ([run(conclusion="cancelled")], "success가 아닙니다(cancelled)"),
    ([run(conclusion="skipped")], "성공한 CI(verify) 실행이 없습니다"),                             # 건너뜀은 통과가 아니다(실행한 적이 없는 것으로 본다)
    ([run(conclusion="success", started="2026-12-15T01:00:00Z"), run(conclusion="failure", started="2026-12-15T02:00:00Z")], "success가 아닙니다(failure)"),   # 가장 최근 실행이 기준
])
def test_require_ci_fails_unless_the_latest_verify_run_succeeded(gh, runs, needle):
    r = gh(f"{LINE_OK}\n", "--require-ci", runs=runs)
    assert r.returncode == 1 and needle in r.stdout, out(r)


def test_require_ci_accepts_a_later_success_after_an_earlier_failure(gh):
    runs = [run(conclusion="failure", started="2026-12-15T01:00:00Z"), run(conclusion="success", started="2026-12-15T02:00:00Z")]
    assert gh(f"{LINE_OK}\n", "--require-ci", runs=runs).returncode == 0


# ── 출처 고정(자동 리뷰 필수 보완 ②): 이름이 `verify`이고 앱이 github-actions여도 **ci.yml이 만든 실행**이 아니면 인정하지 않는다 ──
def test_a_verify_job_from_another_workflow_is_not_accepted(gh):
    foreign = run(suite=22)                                              # 같은 이름·같은 앱, 그러나 ci.yml의 실행(suite 11)이 아니다
    r = gh(f"{LINE_OK}\n", "--require-ci", runs=[foreign])
    assert r.returncode == 1 and "성공한 CI(verify) 실행이 없습니다" in r.stdout, out(r)


def test_a_later_foreign_success_does_not_mask_a_failed_ci_yml_run(gh):
    runs = [run(conclusion="failure", started="2026-12-15T01:00:00Z", suite=11), run(conclusion="success", started="2026-12-15T02:00:00Z", suite=22)]
    r = gh(f"{LINE_OK}\n", "--require-ci", runs=runs)
    assert r.returncode == 1 and "success가 아닙니다(failure)" in r.stdout, out(r)


def test_no_ci_yml_run_for_the_head_means_none_even_with_a_matching_name(gh):
    r = gh(f"{LINE_OK}\n", "--require-ci", runs=[run()], wfruns=[])
    assert r.returncode == 1 and "성공한 CI(verify) 실행이 없습니다" in r.stdout, out(r)


def test_a_ci_yml_run_of_another_commit_is_not_accepted(gh):
    r = gh(f"{LINE_OK}\n", "--require-ci", runs=[run()], wfruns=[wfrun(head="0" * 40)])
    assert r.returncode == 1 and "성공한 CI(verify) 실행이 없습니다" in r.stdout, out(r)


def test_a_later_skipped_run_from_another_label_does_not_undo_a_success(gh):
    runs = [run(conclusion="success", started="2026-12-15T01:00:00Z", suite=11), run(conclusion="skipped", started="2026-12-15T02:00:00Z", suite=12)]
    r = gh(f"{LINE_OK}\n", "--require-ci", runs=runs, wfruns=[wfrun(11), wfrun(12)])
    assert r.returncode == 0 and "CI(verify) 성공" in r.stdout, out(r)


def test_a_failed_workflow_runs_lookup_is_exit_2_not_a_verdict(gh):
    r = gh(f"{LINE_OK}\n", "--require-ci", runs=[run()], wfruns_fail=True)
    assert r.returncode == 2 and "워크플로 실행 조회가 실패" in r.stderr and "✅" not in r.stdout, out(r)


def test_require_ci_does_not_hide_a_sha_mismatch(gh):
    r = gh(f"{LINE_OLD}\n", "--require-ci", runs=[run()])
    assert r.returncode == 1 and "≠" in r.stdout, out(r)


def test_without_require_ci_the_check_runs_are_not_read(gh):
    gh(f"{LINE_OK}\n", "--merge-ready", runs=[])
    assert not any(c.startswith("api ") for c in gh.log.read_text(encoding="utf-8").splitlines())


def test_a_failed_check_runs_lookup_is_exit_2_not_a_verdict(gh):
    r = gh(f"{LINE_OK}\n", "--require-ci", runs=[run()], runs_fail=True)
    assert r.returncode == 2 and "check-runs 조회가 실패" in r.stderr and "✅" not in r.stdout, out(r)


def test_the_only_api_calls_in_the_script_are_reads_of_ci_yml_runs_and_check_runs():
    src = SCRIPT.read_text(encoding="utf-8")
    api_calls = [ln for ln in src.splitlines() if '"$GH" api' in ln and not ln.lstrip().startswith("#")]
    assert len(api_calls) == 2 and "actions/workflows/ci.yml/runs" in api_calls[0] and "check-runs" in api_calls[1], api_calls
    for call in api_calls:
        for forbidden in ("-X ", "--method", "--input", "-f ", "-F ", "--field"):
            assert forbidden not in call, forbidden                                              # 읽기(GET)만


# ── 문서 정합성(자동 리뷰 필수 보완 ①): 병합 절차를 적은 곳은 CI를 켠 뒤의 조건(--require-ci)을 함께 적는다 ──
def _tracked_markdown():
    names = subprocess.run(["git", "ls-files", "*.md"], cwd=ROOT, env=clean_env(), capture_output=True, text=True, check=True).stdout.split("\n")
    skip = {"docs/01_canonical/결정-기록.md", ".agent/DECISIONS.md"}                      # 날짜가 붙은 결정 기록은 그때의 문장을 바꾸지 않는다(보탬으로 잇는다)
    return [n for n in names if n and n not in skip and (ROOT / n).is_file()]


def test_every_merge_procedure_line_names_require_ci_after_the_ci_is_turned_on():
    bad = []
    for name in _tracked_markdown():
        for no, line in enumerate((ROOT / name).read_text(encoding="utf-8").splitlines(), 1):
            if "check_pr_sha" in line and "--merge-ready" in line and "--require-ci" not in line and not line.startswith("bash scripts/check_pr_sha.sh"):
                bad.append(f"{name}:{no}")
    assert not bad, f"병합 절차에 --require-ci가 빠졌습니다(CI를 켠 뒤에는 필요 — D-116): {bad}"


def test_the_stacked_pr_merge_step_and_the_emergency_path_check_verify_not_the_removed_checks():
    text = (ROOT / "docs" / "05_execution" / "브랜치-규칙.md").read_text(encoding="utf-8")
    d_row = next(ln for ln in text.splitlines() if ln.startswith("| (d) 병합 직전"))
    assert "--require-ci" in d_row, d_row                                                       # 스택 PR 병합 직전 절차
    urgent = text.split("## 7. 급할 때", 1)[1].split("\n## ", 1)[0]
    assert "`checks`·`pytest` ✅를 직접 확인" not in urgent and "verify" in urgent, urgent       # 삭제된 검사 이름 대신 현재 머리의 verify
    context = (ROOT / ".agent" / "PROJECT_CONTEXT.md").read_text(encoding="utf-8")
    assert any("--merge-ready" in ln and "--require-ci" in ln for ln in context.splitlines() if "PR 병합" in ln), "PROJECT_CONTEXT 병합 조건"
    decisions = (ROOT / ".agent" / "DECISIONS.md").read_text(encoding="utf-8")
    assert any("--require-ci" in ln and "보탬 (2026-12-15" in ln for ln in decisions.splitlines()), "DEC-001 보탬(2026-12-15)"
