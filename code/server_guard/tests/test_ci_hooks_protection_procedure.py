"""docs/05_execution/CI와-훅.md 「소유자 전용: CI 켜기, 그리고 필수 검사 임시 해제와 복구」 명령 블록(D-077 ④ 후속, D-116에서 「켜기」 블록 추가).

문서에 적힌 명령을 그대로 꺼내 가짜 `gh`로 실행한다(실제 GitHub 호출 없음, HOME 격리, git 저장소가 아닌 임시 폴더에서 실행).
불변 조건:
  I1 대상 저장소를 이름(jh3779/cpc)으로 고정한다 — 현재 폴더의 원격·옛 이름(server-guard)에 의존하지 않는다.
  I2 GitHub가 알려 주는 실제 이름이 그 이름과 다르면(이름이 또 바뀜·다른 저장소·조회 실패) **아무것도 바꾸지 않고** 멈춘다.
  I3 해제는 보관본을 먼저 온전히 남긴 뒤에만 한다 — 보관 조회 실패·필수 검사가 이미 없음·보관 파일이 이미 있음이면 바꾸지 않고 멈추고, 기존 보관 파일을 덮어쓰지 않는다.
  I4 복구는 같은 저장소에만, 문서의 복구 값(필수 검사 verify, 승인 0명)으로 한다(D-116 이후 권하지 않는 이전 절차).
  I7 (D-116) CI 켜기는 라벨 `review-ready`를 먼저 만들고(이미 있으면 통과) 워크플로 `ci.yml`만 켠다 — 보호 규칙·필수 검사는 건드리지 않는다.
     라벨을 만들지도 확인하지도 못하면 켜지 않고 멈추고, 켠 뒤 `active`가 아니면 실패로 끝난다.
  I5 모든 호출은 github.com으로 간다(GH_HOST가 다른 서버를 가리켜도).
  I6 어느 변경 호출에서 실패해도 「필수 검사가 걸린 채 멈춤」 또는 「바뀐 것 없음」이다 — 해제는 워크플로를 끄고 꺼졌는지 확인한 뒤 마지막에 필수 검사를 풀고,
     복구는 필수 검사를 먼저 걸고 확인한 뒤 워크플로를 켠다."""
from __future__ import annotations

import json
import os
import re
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
DOC = ROOT / "docs" / "05_execution" / "CI와-훅.md"
HEAD = "**소유자 전용: CI 켜기, 그리고 필수 검사 임시 해제와 복구**"
REPO = "jh3779/cpc"
PROTECTION = {"required_status_checks": {"strict": False, "contexts": ["verify"]}, "enforce_admins": {"enabled": False}}

FAKE_GH = r"""#!/usr/bin/env bash
printf '%s\n' "$*" >> "$GH_LOG"
printf '%s\n' "${GH_HOST:-}" >> "$GH_LOG.host"
if [ -n "${FAKE_FAIL_MATCH:-}" ] && [[ "$*" == *"$FAKE_FAIL_MATCH"* ]]; then echo "HTTP 502" >&2; exit 1; fi
if [ "$1" = api ] && [ "$3" = --jq ] && [ "$4" = .full_name ]; then
  [ -n "${FAKE_NAME_FAIL:-}" ] && exit 1
  echo "$FAKE_FULL_NAME"; exit 0
fi
if [ "$1" = api ] && [ "$3" = --jq ] && [ "$4" = .state ]; then echo "${FAKE_WF_STATE:-disabled_manually}"; exit 0; fi
if [ "$1" = api ] && [ "$3" = --jq ]; then echo "${FAKE_CONTEXTS:-verify}"; exit 0; fi
if [ "$1" = api ] && [ "$2" = -X ] && [ "$3" = PUT ] && [ "${5:-}" = --input ]; then cat > "$PUT_BODY"; exit 0; fi
if [ "$1" = api ] && [ "$2" != -X ]; then
  [ -n "${FAKE_GET_FAIL:-}" ] && { echo "HTTP 500" >&2; exit 1; }
  printf '%s' "$FAKE_PROTECTION"; exit 0
fi
exit 0
"""


def section() -> str:
    text = DOC.read_text(encoding="utf-8")
    start = text.index(HEAD)
    end = text.index("\n## ", start)
    return text[start:end]


def blocks() -> dict[str, str]:
    """절 안의 `bash -euo pipefail <<'SH'` … `SH` 블록 세 개(CI 켜기·해제·복구)를 꺼낸다."""
    found = re.findall(r"^bash -euo pipefail <<'SH'\n.*?^SH$", section(), flags=re.S | re.M)
    assert len(found) == 3, "켜기·해제·복구 블록이 하나씩 있어야 한다"
    off = [b for b in found if "-X DELETE" in b]
    on = [b for b in found if "branches/main/protection\" --input -" in b]
    ci = [b for b in found if "labels" in b]
    assert len(off) == 1 and len(on) == 1 and len(ci) == 1
    return {"off": off[0], "on": on[0], "ci": ci[0]}


@pytest.fixture
def world(tmp_path):
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    gh = bin_ / "gh"
    gh.write_text(FAKE_GH, encoding="utf-8")
    gh.chmod(0o755)
    home, cwd = tmp_path / "home", tmp_path / "not-a-repo"
    home.mkdir()
    cwd.mkdir()
    return {"tmp": tmp_path, "bin": bin_, "home": home, "cwd": cwd, "log": tmp_path / "gh.log", "put": tmp_path / "put.json"}


def run(world, which, **over):
    env = {k: v for k, v in os.environ.items() if not k.startswith(("GIT_", "GH_", "GITHUB_"))}
    env.update(PATH=f"{world['bin']}{os.pathsep}{env['PATH']}", HOME=str(world["home"]), GH_LOG=str(world["log"]),
               PUT_BODY=str(world["put"]), FAKE_FULL_NAME=REPO, FAKE_PROTECTION=json.dumps(PROTECTION))
    env.update({k: v for k, v in over.items() if v is not None})
    r = subprocess.run(["bash", "-c", blocks()[which]], cwd=world["cwd"], env=env, capture_output=True, text=True, errors="replace", timeout=60)
    calls = world["log"].read_text(encoding="utf-8").splitlines() if world["log"].exists() else []
    return r, calls


def changing(calls):
    """저장소를 바꾸는 호출(보호 규칙 변경·워크플로 켜고 끄기)."""
    return [c for c in calls if " -X " in f" {c}"]


def backups(world):
    return sorted(world["home"].glob("protection-backup*"))


def test_i1_the_section_names_the_repo_and_never_the_old_name_or_the_current_folder():
    s = "\n".join(re.findall(r"^```bash\n(.*?)^```$", section(), flags=re.S | re.M))  # 명령(코드 블록)만 본다 — 설명 문장은 옛 이름을 말할 수 있다
    assert s.count("REPO=jh3779/cpc") == 3 and "server-guard" not in s
    assert not re.search(r"\bgh workflow\b", s)                                 # 현재 폴더의 원격·켜짐 상태에 따라 대상을 찾는 명령을 쓰지 않는다
    for line in s.splitlines():
        if re.search(r"\bgh api\b", line):
            assert 'repos/$REPO' in line, line


def test_i3_release_keeps_a_backup_first_then_changes_only_the_named_repo(world):
    r, calls = run(world, "off")
    assert r.returncode == 0, r.stderr
    assert calls[0] == f"api repos/{REPO} --jq .full_name"
    assert calls[1] == f"api repos/{REPO}/branches/main/protection"
    assert changing(calls) == [f"api -X PUT repos/{REPO}/actions/workflows/ci.yml/disable",
                               f"api -X DELETE repos/{REPO}/branches/main/protection/required_status_checks"]   # 필수 검사는 마지막에 푼다
    (b,) = backups(world)
    assert json.loads(b.read_text(encoding="utf-8")) == PROTECTION


@pytest.mark.parametrize("which", ["off", "on", "ci"])
@pytest.mark.parametrize("over", [{"FAKE_FULL_NAME": "jh3779/renamed-again"}, {"FAKE_FULL_NAME": "someone/else"}, {"FAKE_NAME_FAIL": "1"}])
def test_i2_a_different_or_unknown_repo_changes_nothing(world, which, over):
    r, calls = run(world, which, **over)
    assert r.returncode != 0 and changing(calls) == [] and not world["put"].exists()
    assert backups(world) == []
    assert f"대상이 {REPO}가 아니거나" in r.stderr                                    # 멈춘 이유가 그대로 보인다(변수 이름 뒤 한글이 붙어 깨지지 않게)


def test_i3_a_failed_backup_read_stops_before_release(world):
    r, calls = run(world, "off", FAKE_GET_FAIL="1")
    assert r.returncode != 0 and changing(calls) == []


def test_i3_already_released_protection_stops_without_changes(world):
    r, calls = run(world, "off", FAKE_PROTECTION=json.dumps({"enforce_admins": {"enabled": False}}))
    assert r.returncode != 0 and changing(calls) == []


def test_i3_an_existing_backup_file_is_never_overwritten(world):
    fixed = world["bin"] / "date"
    fixed.write_text("#!/bin/sh\necho 20261202-140000\n", encoding="utf-8")       # 같은 초에 두 번 → 같은 보관 파일 이름
    fixed.chmod(0o755)
    old = world["home"] / "protection-backup-cpc-20261202-140000.json"
    old.write_text("OLD", encoding="utf-8")
    r, calls = run(world, "off")
    assert r.returncode != 0 and changing(calls) == []
    assert old.read_text(encoding="utf-8") == "OLD"


def test_i4_restore_applies_the_documented_values_to_the_named_repo_only(world):
    r, calls = run(world, "on")
    assert r.returncode == 0, r.stderr
    assert changing(calls) == [f"api -X PUT repos/{REPO}/branches/main/protection --input -",       # 필수 검사를 먼저 건다
                               f"api -X PUT repos/{REPO}/actions/workflows/ci.yml/enable"]
    body = json.loads(world["put"].read_text(encoding="utf-8"))
    assert body["required_status_checks"]["contexts"] == ["verify"]
    assert body["required_pull_request_reviews"]["required_approving_review_count"] == 0       # D-054
    assert body["enforce_admins"] is False and body["required_linear_history"] is True
    i_put = calls.index(f"api -X PUT repos/{REPO}/branches/main/protection --input -")
    i_on = calls.index(f"api -X PUT repos/{REPO}/actions/workflows/ci.yml/enable")
    assert any(c.startswith(f"api repos/{REPO}/branches/main/protection --jq") for c in calls[i_put:i_on])   # 걸렸는지 확인한 뒤에 켠다


@pytest.mark.parametrize("which", ["off", "on", "ci"])
def test_i5_every_call_goes_to_github_com_even_if_gh_host_points_elsewhere(world, which):
    r, calls = run(world, which, GH_HOST="ghe.example.internal", FAKE_WF_STATE="active" if which == "ci" else None)
    assert r.returncode == 0, r.stderr
    hosts = (world["tmp"] / "gh.log.host").read_text(encoding="utf-8").splitlines()
    assert len(hosts) == len(calls) and set(hosts) == {"github.com"}


@pytest.mark.parametrize("fail", ["ci.yml/disable"])
def test_i6_release_stops_with_checks_still_required_if_disabling_fails(world, fail):
    r, calls = run(world, "off", FAKE_FAIL_MATCH=fail)
    assert r.returncode != 0 and not any("-X DELETE" in c for c in calls)


def test_i6_release_stops_if_a_workflow_is_not_actually_disabled(world):
    r, calls = run(world, "off", FAKE_WF_STATE="active")
    assert r.returncode != 0 and not any("-X DELETE" in c for c in calls)


@pytest.mark.parametrize("over", [{"FAKE_FAIL_MATCH": "branches/main/protection --input"}, {"FAKE_CONTEXTS": "other"}])
def test_i6_restore_turns_workflows_on_only_after_the_checks_are_required(world, over):
    r, calls = run(world, "on", **over)
    assert r.returncode != 0 and not any("/enable" in c for c in calls)


# ── I7: CI 켜기(D-116) ──
def test_i7_enabling_creates_the_label_first_then_enables_only_ci_yml_and_leaves_protection_alone(world):
    r, calls = run(world, "ci", FAKE_WF_STATE="active")
    assert r.returncode == 0, r.stderr
    assert changing(calls) == [f"api -X POST repos/{REPO}/labels -f name=review-ready -f color=0e8a16 -f description=리뷰 받을 준비 완료 - 붙이면 CI(verify)가 한 번 돕니다(D-116)",
                               f"api -X PUT repos/{REPO}/actions/workflows/ci.yml/enable"]                 # 라벨이 먼저, 켜기는 그 뒤
    assert not any("protection" in c for c in calls) and not world["put"].exists()                       # 보호 규칙·필수 검사는 읽지도 바꾸지도 않는다
    assert not any("code-tests" in c for c in calls)


def test_i7_an_existing_label_is_fine_but_an_unreadable_one_stops_before_enabling(world):
    r, calls = run(world, "ci", FAKE_WF_STATE="active", FAKE_FAIL_MATCH="-X POST")                        # 만들기는 실패(이미 있음) — 조회는 성공
    assert r.returncode == 0 and any(c.endswith("ci.yml/enable") for c in calls)
    world["log"].unlink()                                                                                  # 두 번째 실행의 호출만 본다
    r, calls = run(world, "ci", FAKE_WF_STATE="active", FAKE_FAIL_MATCH="labels")                          # 만들기도 조회도 실패
    assert r.returncode != 0 and not any("/enable" in c for c in calls)


def test_i7_enabling_fails_loudly_if_the_workflow_does_not_become_active(world):
    r, calls = run(world, "ci", FAKE_WF_STATE="disabled_manually")
    assert r.returncode != 0 and "켜지지 않았습니다" in r.stderr
