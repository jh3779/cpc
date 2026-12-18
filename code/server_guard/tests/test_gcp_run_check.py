"""GCP 실행 시험의 수동 확인 스크립트(scripts/gcp_run_check.sh) — 가짜 `gcloud`·`curl`로만 시험한다(GCP를 부르지 않는다).

지키는 것: ① 모든 gcloud 호출에 --project와 --quiet(API 켜기 질문에 답하지 않는다) ② Compute API가 꺼져 있으면 compute 목록을 부르지 않는다
③ 권한 확인은 디스크·서버 두 곳만 묻고 프로젝트 주소는 부르지 않는다 ④ 토큰은 curl 인자에 넣지 않는다 ⑤ 실패한 요청은 HTTP 상태와 본문을 보이고
남은 요청을 보내지 않는다 ⑥ 출력에서 프로젝트 ID·프로젝트 번호를 가린다 ⑦ 조회가 실패하면 「통과」를 내지 않는다
⑧ 파일로 실행하므로 어떤 결과로 끝나도 부른 셸은 계속된다(2026-12-17 B 실행에서 붙여넣은 명령이 셸을 닫았다)
⑨ after는 기준선에 묶인 이 프로젝트·이 실행의 상태 파일로만 판정한다(#383 자동 리뷰: 다른 상태 파일로 「통과」하던 틈)
⑩ 서비스 계정 목록은 IAM 상태와 상관없이 읽고, 못 읽으면 0이 아니라 오류다(읽히면 남은 계정을 센다) ⑪ 정렬은 로케일과 상관없이 문자 코드 순 ⑫ 빈 서비스 목록은 오류(#383 소유자 리뷰)."""
from __future__ import annotations

import hashlib
import json
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[3]
SCRIPT = REPO / "scripts" / "gcp_run_check.sh"
PROJECT = "sg-fake-proj-1234"
NUMBER = "123456789012"
TOKEN = "ya29.fake-secret-token"
BASE = ["logging.googleapis.com", "serviceusage.googleapis.com"]
OURS = ["compute.googleapis.com", "iam.googleapis.com", "iamcredentials.googleapis.com"]
FP = hashlib.sha256(PROJECT.encode()).hexdigest()[:16]   # gcp_live._project_fp
RUN = "a1b2c3d4"

FAKE_GCLOUD = r"""#!/bin/bash
echo "$*" >> "$FAKE_LOG"
case " $* " in *" --quiet "*) ;; *) echo "NOQUIET $*" >> "$FAKE_LOG" ;; esac
case "$1 $2" in
  "services list")
    [ -n "${FAKE_SVC_FAIL:-}" ] && { echo "ERROR: denied on $FAKE_PROJECT" >&2; exit 1; }
    [ -n "${FAKE_SVC_EMPTY:-}" ] && exit 0
    case " $* " in *" --project=$FAKE_PROJECT "*) ;; *) echo "NOPROJECT $*" >> "$FAKE_LOG" ;; esac
    cat "$FAKE_SERVICES" ;;
  "compute instances"|"compute disks"|"compute snapshots")
    case " $* " in *" --project=$FAKE_PROJECT "*) ;; *) echo "NOPROJECT $*" >> "$FAKE_LOG" ;; esac
    grep -qx compute.googleapis.com "$FAKE_SERVICES" || { echo "API [compute.googleapis.com] not enabled on project [$FAKE_PROJECT]." >&2; exit 1; }
    v="FAKE_$(echo "$2" | tr a-z A-Z)"; printf '%b' "${!v:-}" ;;
  "iam service-accounts")
    case " $* " in *" --project=$FAKE_PROJECT "*) ;; *) echo "NOPROJECT $*" >> "$FAKE_LOG" ;; esac
    [ -n "${FAKE_SA_FAIL:-}" ] && { echo "ERROR: boom" >&2; exit 1; }
    if [ -n "${FAKE_SA_FAIL_WHEN_IAM_OFF:-}" ] && ! grep -qx iam.googleapis.com "$FAKE_SERVICES"; then
      echo "API [iam.googleapis.com] not enabled on project [$FAKE_PROJECT]." >&2; exit 1
    fi
    printf '%b' "${FAKE_SA:-}" ;;
  "auth print-access-token")
    [ -n "${FAKE_TOKEN_FAIL:-}" ] && { echo "ERROR: cannot impersonate sg-gcp-tester@$FAKE_PROJECT.iam.gserviceaccount.com" >&2; exit 1; }
    echo "WARNING: impersonating sg-gcp-tester@$FAKE_PROJECT.iam.gserviceaccount.com" >&2
    echo "$FAKE_TOKEN" ;;
  *) echo "FORBIDDEN $*" >> "$FAKE_LOG"; exit 99 ;;
esac
"""

FAKE_CURL = r"""#!/bin/bash
out=""; data=""; url=""; prev=""
for a in "$@"; do
  case "$prev" in -o) out="$a" ;; -d) data="$a" ;; esac
  case "$a" in https://*) url="$a" ;; esac
  prev="$a"
done
hdr=$(cat)
echo "CURL $*" >> "$FAKE_LOG"
case "$hdr" in *"Bearer $FAKE_TOKEN"*) ;; *) echo "NOTOKEN" >> "$FAKE_LOG" ;; esac
case "$url" in */disks/sg-ok/testIamPermissions) k=DISK ;; */instances/sg-vm/testIamPermissions) k=VM ;; *) k=OTHER ;; esac
e="FAKE_${k}_EXIT"; [ -n "${!e:-}" ] && { echo "curl: (28) Operation timed out" >&2; exit "${!e}"; }
b="FAKE_${k}_BODY"; s="FAKE_${k}_STATUS"
fail=0   # 진짜 curl처럼 -f면 4xx·5xx 본문을 버리고 22로 끝난다(12-17에 본문이 안 보인 원인)
for a in "$@"; do case "$a" in --fail) fail=1 ;; --*) ;; -*f*) fail=1 ;; esac; done
[ "$fail" = 1 ] && [ "${!s:-200}" -ge 400 ] && { echo "curl: (22) The requested URL returned error: ${!s}" >&2; exit 22; }
if [ -n "${!b:-}" ]; then printf '%s' "${!b}" > "$out"; else printf '%s' "$data" > "$out"; fi   # 기본: 물은 권한을 모두 돌려준다
printf '%s' "${!s:-200}"
"""


@pytest.fixture
def world(tmp_path):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name, body in (("gcloud", FAKE_GCLOUD), ("curl", FAKE_CURL)):
        (bin_dir / name).write_text(body, encoding="utf-8")
        (bin_dir / name).chmod(0o755)
    state_dir = tmp_path / "state"
    services = tmp_path / "services.txt"
    services.write_text("\n".join(BASE) + "\n", encoding="utf-8")
    env = {"PATH": f"{bin_dir}:/usr/bin:/bin", "HOME": str(tmp_path / "home"), "LANG": "C.UTF-8",
           "SERVER_GUARD_GCP_PROJECT": PROJECT, "SG_GCP_STATE_DIR": str(state_dir),
           "FAKE_LOG": str(tmp_path / "calls.log"), "FAKE_PROJECT": PROJECT, "FAKE_TOKEN": TOKEN,
           "FAKE_SERVICES": str(services)}
    return {"env": env, "dir": state_dir, "services": services, "log": tmp_path / "calls.log", "tmp": tmp_path}


def run(world, *args, **env) -> subprocess.CompletedProcess:
    return subprocess.run(["/bin/bash", str(SCRIPT), *args], capture_output=True, text=True,
                          env={**world["env"], **env}, timeout=30)


def calls(world) -> list[str]:
    return world["log"].read_text(encoding="utf-8").splitlines() if world["log"].exists() else []


def last(p: subprocess.CompletedProcess) -> str:
    return p.stdout.strip().splitlines()[-1]


def assert_clean(world, p):
    lines = calls(world)
    assert not [x for x in lines if x.startswith(("FORBIDDEN", "NOQUIET", "NOPROJECT", "NOTOKEN"))], lines
    assert PROJECT not in p.stdout + p.stderr
    assert NUMBER not in p.stdout + p.stderr
    assert TOKEN not in p.stdout + p.stderr
    assert not [x for x in lines if x.startswith("CURL") and TOKEN in x], "토큰이 curl 인자에 있다"


def set_services(world, names):
    world["services"].write_text("".join(n + "\n" for n in names), encoding="utf-8")


# ---- baseline ----

def test_baseline_saves_sorted_names(world):
    set_services(world, ["serviceusage.googleapis.com", "logging.googleapis.com"])
    p = run(world, "baseline")
    assert p.returncode == 0 and last(p) == "기준선 저장됨: 2개"
    assert (world["dir"] / "gcp_services_before.txt").read_text() == "logging.googleapis.com\nserviceusage.googleapis.com\n"
    assert json.loads((world["dir"] / "gcp_services_before.json").read_text()) == {"project_fp": FP, "run": None}
    assert_clean(world, p)


def test_baseline_fp_matches_gcp_live():
    from server_guard import gcp_live
    assert gcp_live._project_fp(PROJECT) == FP


def test_baseline_failure_leaves_no_file(world):
    world["dir"].mkdir()
    (world["dir"] / "gcp_services_before.txt").write_text("old\n")
    (world["dir"] / "gcp_services_before.json").write_text(json.dumps({"project_fp": FP, "run": "old"}))
    p = run(world, "baseline", FAKE_SVC_FAIL="1")
    assert p.returncode == 2 and last(p) == "오류"
    assert not (world["dir"] / "gcp_services_before.txt").exists()
    assert not (world["dir"] / "gcp_services_before.json").exists()
    assert not list(world["dir"].glob("*.tmp"))
    assert PROJECT not in p.stderr and "<ID>" in p.stderr


# ---- leftover ----

def test_leftover_skips_compute_when_api_off(world):
    p = run(world, "leftover")
    assert p.returncode == 0 and last(p) == "통과"
    assert "Compute API 꺼짐" in p.stdout
    assert not [x for x in calls(world) if x.startswith("compute ")], "꺼진 Compute를 불렀다(켜기 질문이 나올 수 있다)"
    assert_clean(world, p)


def test_leftover_counts_and_masks_leftovers(world):
    set_services(world, BASE + OURS)
    p = run(world, "leftover", FAKE_DISKS="sg-ok\\n", FAKE_SA=f"sg-a@{PROJECT}.iam.gserviceaccount.com\\n")
    assert p.returncode == 1 and last(p) == "남은 것 있음"
    assert "disks: 1" in p.stdout and "instances: 0" in p.stdout and "service-accounts(sg-): 1" in p.stdout
    assert "sg-a@<ID>.iam.gserviceaccount.com" in p.stdout
    assert_clean(world, p)


def test_leftover_clean_with_compute_on(world):
    set_services(world, BASE + OURS)
    p = run(world, "leftover")
    assert p.returncode == 0 and last(p) == "통과"
    assert {x.split()[1] for x in calls(world) if x.startswith("compute ")} == {"instances", "disks", "snapshots"}
    assert_clean(world, p)


def test_leftover_query_error_is_not_pass(world):
    set_services(world, BASE + OURS)                      # IAM이 켜져 있는데 못 읽음 → 오류
    p = run(world, "leftover", FAKE_SA_FAIL="1")
    assert p.returncode == 2 and last(p) == "오류"


def test_leftover_iam_off_unreadable_is_not_pass(world):
    """IAM이 꺼져 목록을 못 읽어도 0개라는 증거가 아니다 — 남은 계정을 놓친 「통과」를 내지 않는다(#383 자동 리뷰 `e7e7ee95`)."""
    p = run(world, "leftover", FAKE_SA_FAIL_WHEN_IAM_OFF="1", FAKE_SA="sg-old@x\\n")
    assert p.returncode == 2 and last(p) == "오류"
    assert "통과" not in p.stdout and "service-accounts(sg-): 0" not in p.stdout
    assert "0으로 보지 않는다" in p.stderr
    assert_clean(world, p)


def test_leftover_iam_off_but_readable_counts_leftover(world):
    """IAM이 꺼져 있어도 읽히면(12-17 실제) 이전 실행이 남긴 계정을 놓치지 않는다."""
    p = run(world, "leftover", FAKE_SA=f"sg-old@{PROJECT}.iam.gserviceaccount.com\\n")
    assert p.returncode == 1 and last(p) == "남은 것 있음"
    assert "sg-old@<ID>" in p.stdout


@pytest.mark.parametrize("cmd", ["baseline", "leftover"])
def test_empty_service_list_is_error(world, cmd):
    p = run(world, cmd, FAKE_SVC_EMPTY="1")
    assert p.returncode == 2 and last(p) == "오류"
    assert not (world["dir"] / "gcp_services_before.txt").exists()


# ---- perm ----

def test_perm_pass_asks_disk_and_vm_only(world):
    p = run(world, "perm")
    assert p.returncode == 0 and last(p) == "통과", p.stdout + p.stderr
    urls = [x for x in calls(world) if x.startswith("CURL")]
    assert len(urls) == 2
    assert all("compute.googleapis.com" in u for u in urls)
    assert not [u for u in urls if "cloudresourcemanager" in u], "프로젝트 주소를 불렀다"
    assert "디스크 sg-ok: 모두 있음" in p.stdout and "서버 sg-vm: 모두 있음" in p.stdout
    assert "미리 확인하지 않는다" in p.stdout
    assert_clean(world, p)


def test_perm_missing_conditional_is_wait_and_asks_both(world):
    body = json.dumps({"permissions": ["compute.disks.get", "compute.disks.createSnapshot", "compute.disks.setLabels"]})
    p = run(world, "perm", FAKE_DISK_BODY=body)
    assert p.returncode == 3 and last(p).startswith("아직")
    assert "디스크 sg-ok: 없음 compute.disks.delete" in p.stdout
    assert len([x for x in calls(world) if x.startswith("CURL")]) == 2
    assert_clean(world, p)


def test_perm_http_error_shows_status_and_masked_body_then_stops(world):
    body = json.dumps({"error": {"code": 404, "message": f"projects/{PROJECT} (number {NUMBER}) not found"}})
    p = run(world, "perm", FAKE_DISK_STATUS="404", FAKE_DISK_BODY=body)
    assert p.returncode == 2 and "바로 B-4" in last(p)
    assert "디스크 sg-ok: HTTP 404" in p.stdout
    assert "projects/<ID> (number <NUM>) not found" in p.stdout
    assert len([x for x in calls(world) if x.startswith("CURL")]) == 1, "오류 뒤에 남은 요청을 보냈다"
    assert_clean(world, p)


def test_perm_curl_failure_is_error(world):
    p = run(world, "perm", FAKE_VM_EXIT="28")
    assert p.returncode == 2 and "바로 B-4" in last(p)
    assert "서버 sg-vm: 호출 오류(curl 28)" in p.stdout


def test_perm_bad_json_is_error(world):
    p = run(world, "perm", FAKE_DISK_BODY="<html>")
    assert p.returncode == 2 and "응답을 읽지 못함" in p.stdout


def test_perm_token_failure_masks_and_sends_nothing(world):
    p = run(world, "perm", FAKE_TOKEN_FAIL="1")
    assert p.returncode == 2 and last(p) == "오류"
    assert "바로 B-4" in p.stderr and "sg-gcp-tester@<ID>" in p.stderr
    assert not [x for x in calls(world) if x.startswith("CURL")]
    assert_clean(world, p)


# ---- after ----

def make_state(world, enabled=OURS, pending=(), run_id=RUN, fp=FP, name="state.json", old_format=False):
    path = world["tmp"] / name
    st = {"run": run_id, "project_fp": fp, "enabled_apis": list(enabled), "pending_apis": list(pending)}
    if old_format:
        del st["pending_apis"]
    path.write_text(json.dumps(st), encoding="utf-8")
    return str(path)


def baseline(world, names=BASE, bound=RUN, fp=FP):
    world["dir"].mkdir(exist_ok=True)
    (world["dir"] / "gcp_services_before.txt").write_text("".join(n + "\n" for n in sorted(names)), encoding="utf-8")
    (world["dir"] / "gcp_services_before.json").write_text(json.dumps({"project_fp": fp, "run": bound}), encoding="utf-8")


def meta(world):
    return json.loads((world["dir"] / "gcp_services_before.json").read_text())


# ---- bind ----

def test_bind_ties_baseline_to_run(world):
    baseline(world, bound=None)
    p = run(world, "bind", make_state(world))
    assert p.returncode == 0 and last(p) == f"기준선을 실행 {RUN}에 묶었다"
    assert meta(world) == {"project_fp": FP, "run": RUN}
    assert not calls(world), "bind가 GCP를 불렀다"


def test_bind_same_run_again_is_ok(world):
    baseline(world)
    assert run(world, "bind", make_state(world)).returncode == 0


def test_bind_refuses_baseline_of_other_run(world):
    baseline(world, bound="ffff0000")
    p = run(world, "bind", make_state(world))
    assert p.returncode == 2 and "다른 실행(ffff0000)" in p.stderr
    assert meta(world)["run"] == "ffff0000"


@pytest.mark.parametrize("kw, msg", [({"fp": "0" * 16}, "지금 프로젝트의 것이 아니다"), ({"old_format": True}, "#378 이전 형식")])
def test_bind_refuses_wrong_state(world, kw, msg):
    baseline(world, bound=None)
    p = run(world, "bind", make_state(world, **kw))
    assert p.returncode == 2 and msg in p.stderr
    assert meta(world)["run"] is None


def test_bind_refuses_baseline_of_other_project(world):
    baseline(world, bound=None, fp="0" * 16)
    p = run(world, "bind", make_state(world))
    assert p.returncode == 2 and "baseline을 다시" in p.stderr


def test_bind_without_baseline_is_error(world):
    p = run(world, "bind", make_state(world))
    assert p.returncode == 2 and "baseline" in p.stderr


def test_after_pass(world):
    baseline(world)
    p = run(world, "after", make_state(world))
    assert p.returncode == 0 and last(p) == "통과"
    assert "우리가 켰는데 남은 API: 없음" in p.stdout
    assert_clean(world, p)


def test_after_left_api_fails(world):
    baseline(world)
    set_services(world, BASE + ["iam.googleapis.com"])
    p = run(world, "after", make_state(world))
    assert p.returncode == 1 and last(p) == "실패"


def test_after_gone_service_fails(world):
    baseline(world, BASE + ["oslogin.googleapis.com"])
    p = run(world, "after", make_state(world))
    assert p.returncode == 1 and "없어진 서비스: oslogin.googleapis.com" in p.stdout


def test_after_pending_enabled_needs_check(world):
    baseline(world)
    set_services(world, BASE + ["compute.googleapis.com"])
    p = run(world, "after", make_state(world, enabled=[], pending=["compute.googleapis.com"]))
    assert p.returncode == 4 and last(p) == "확인 필요"


def test_after_added_dependency_still_passes(world):
    baseline(world)
    set_services(world, BASE + ["oslogin.googleapis.com"])
    p = run(world, "after", make_state(world))
    assert p.returncode == 0 and "늘어난 서비스: oslogin.googleapis.com" in p.stdout


def test_after_query_failure_is_not_pass(world):
    baseline(world)
    p = run(world, "after", make_state(world), FAKE_SVC_FAIL="1")
    assert p.returncode == 2 and last(p) == "오류" and "통과" not in p.stdout


def test_after_empty_service_list_is_not_pass(world):
    baseline(world)
    p = run(world, "after", make_state(world), FAKE_SVC_EMPTY="1")
    assert p.returncode == 2 and "통과" not in p.stdout


def test_after_sort_order_does_not_depend_on_locale(world):
    """C가 아닌 로케일에서 순서가 다른 sort를 흉내 낸다. 스크립트가 LC_ALL=C로 고정하지 않으면 남은 API를 놓친다."""
    fake_sort = world["tmp"] / "bin" / "sort"
    fake_sort.write_text('#!/bin/bash\nif [ "${LC_ALL:-}" = C ]; then exec /usr/bin/sort "$@"; else exec /usr/bin/sort -r "$@"; fi\n')
    fake_sort.chmod(0o755)
    names = BASE + ["iam.googleapis.com", "iam-x.googleapis.com", "aaa.googleapis.com"]
    baseline(world, names=BASE + ["iam-x.googleapis.com", "aaa.googleapis.com"])
    set_services(world, names)
    p = run(world, "after", make_state(world), LC_ALL="en_US.UTF-8")
    assert p.returncode == 1 and last(p) == "실패", p.stdout + p.stderr
    assert "우리가 켰는데 남은 API: iam.googleapis.com" in p.stdout


def test_after_without_baseline_is_error(world):
    p = run(world, "after", make_state(world))
    assert p.returncode == 2 and "1절 6번" in p.stderr


def test_after_old_state_of_other_run_is_not_pass(world):
    """리뷰 재현: enabled_apis가 빈 다른 실행의 상태 파일을 넣으면, 남은 Compute가 「늘어난 서비스」로만 보여 통과하던 경우."""
    baseline(world)
    set_services(world, BASE + ["compute.googleapis.com"])
    p = run(world, "after", make_state(world, enabled=[], run_id="0ld0ld00", name="old.json"))
    assert p.returncode == 2 and "통과" not in p.stdout and "다른 실행의 상태 파일" in p.stderr


def test_after_state_of_other_project_is_not_pass(world):
    baseline(world)
    p = run(world, "after", make_state(world, fp="0" * 16))
    assert p.returncode == 2 and "지금 프로젝트의 것이 아니다" in p.stderr


def test_after_baseline_of_other_project_is_not_pass(world):
    baseline(world, fp="0" * 16)
    p = run(world, "after", make_state(world))
    assert p.returncode == 2 and "통과" not in p.stdout


def test_after_unbound_baseline_is_not_pass(world):
    baseline(world, bound=None)
    p = run(world, "after", make_state(world))
    assert p.returncode == 2 and "bind를 먼저" in p.stderr


def test_after_old_format_state_is_refused(world):
    baseline(world)
    p = run(world, "after", make_state(world, old_format=True))
    assert p.returncode == 2 and "#378 이전 형식" in p.stderr


def test_baseline_resets_binding(world):
    baseline(world)
    assert run(world, "baseline").returncode == 0
    assert meta(world)["run"] is None


# ---- 공통 ----

def test_missing_project_is_usage_error(world):
    p = run(world, "leftover", SERVER_GUARD_GCP_PROJECT="")
    assert p.returncode == 2 and not calls(world)


def test_bad_project_shape_is_refused(world):
    p = run(world, "leftover", SERVER_GUARD_GCP_PROJECT="a/b; rm -rf")
    assert p.returncode == 2 and not calls(world)


def test_unknown_command_prints_usage(world):
    p = run(world, "delete")
    assert p.returncode == 2 and "baseline" in p.stderr and not calls(world)


@pytest.mark.parametrize("shell", ["/bin/bash", "/bin/zsh"])
def test_calling_shell_survives_error_exit(world, shell):
    if not Path(shell).exists():
        pytest.skip(f"{shell} 없음")
    p = subprocess.run([shell, "-c", f'bash "{SCRIPT}" perm; echo "rc=$?"; echo "셸 계속"'], capture_output=True, text=True,
                       env={**world["env"], "FAKE_DISK_STATUS": "404"}, timeout=30)
    assert "rc=2" in p.stdout and "셸 계속" in p.stdout
