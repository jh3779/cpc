#!/bin/bash
# GCP 실행 시험의 수동 확인(docs/06_qa-release/GCP-실행시험-절차-20261214.md). GCP에는 읽기만 하고, 쓰는 것은 저장소 밖의 기준선 파일뿐이다.
#   bash scripts/gcp_run_check.sh baseline          # 1절 6번: 켜진 서비스 이름 목록을 기준선으로 저장
#   bash scripts/gcp_run_check.sh leftover          # 1절 6번·3절 ④ 끄기 전: sg- 자원(인스턴스·디스크·스냅샷·서비스 계정)이 0개인지
#   bash scripts/gcp_run_check.sh bind <상태파일>    # 2절 A-1·B-1 직후: 기준선을 이 프로젝트·이 실행의 상태 파일에 묶는다
#   bash scripts/gcp_run_check.sh perm              # 3절 ③: 시험 서비스 계정의 쓰기·삭제 권한 반영(읽기 전용 testIamPermissions)
#   bash scripts/gcp_run_check.sh after <상태파일>   # 3절 ④ 끈 뒤: 켜진 서비스를 기준선과 이름으로 대조(묶인 상태 파일만)
# - 붙여넣지 않고 파일로 실행한다. 2026-12-17(목) B 실행에서 붙여넣은 확인 명령의 `exit`가 바깥 셸까지 닫았다(#332).
#   `bash <파일>`로 실행하면 어떤 결과로 끝나도 이 프로세스만 끝난다.
# - 프로젝트는 SERVER_GUARD_GCP_PROJECT에서만 읽는다. 모든 gcloud 호출에 --project와 --quiet를 붙인다.
#   --quiet: 「API를 켜고 다시 시도할까요?」 질문에 기본값(아니요)으로 답해 API를 켜지 않고 오류로 끝난다
#   (gcloud 595.0.0 도움말·소스 확인, 절차서 1절 5번). 같은 날 이 질문에 y로 답해 Compute가 시험기 밖에서 켜졌다.
# - 출력에서 프로젝트 ID는 <ID>, 10자리 이상 숫자(프로젝트 번호 등)는 <NUM>으로 가린다.
# - 기준선은 프로젝트 지문(gcp_live._project_fp와 같은 sha256 앞 16자리)과 함께 저장하고, bind가 실행 ID를 더한다.
#   after는 기준선·상태 파일의 지문과 실행 ID가 모두 같을 때만 판정한다 — 다른 실행·프로젝트의 상태 파일로 「통과」하지 않는다(#383 자동 리뷰).
# - 종료 코드: 0 통과 · 1 실패(남은 것 있음 등) · 2 오류(조회 실패·사용법) · 3 아직(perm, 권한 반영 대기) · 4 확인 필요(after)
set -u -o pipefail
umask 077
export LC_ALL=C    # sort·comm 순서를 파이썬 sorted(문자 코드 순)와 맞춘다 — 로케일마다 순서가 다르면 comm이 겹치는 이름을 놓친다(#383 소유자 리뷰)

P="${SERVER_GUARD_GCP_PROJECT:-}"
D="${SG_GCP_STATE_DIR:-${HOME}/.config/server-guard}"
ZONE="asia-northeast3-a"          # gcp_live.ZONE
BEFORE="${D}/gcp_services_before.txt"
META="${D}/gcp_services_before.json"   # {"project_fp": …, "run": null | 실행 ID}
TESTER="sg-gcp-tester"            # gcp_live의 시험 서비스 계정(가장 대상)

mask() { sed -E -e "s/${P}/<ID>/g" -e 's/[0-9]{10,}/<NUM>/g'; }
fail() { echo "$1" | mask >&2; echo "${2:-오류}"; exit "${3:-2}"; }
g() { gcloud "$@" --project="${P}" --quiet; }
count() { printf '%s' "$1" | grep -c . || true; }
usage() {
  sed -n '2,7p' "$0" >&2
  exit 2
}

[ -n "${P}" ] || { echo "SERVER_GUARD_GCP_PROJECT가 비어 있다(절차서 1절 5번)." >&2; echo "오류"; exit 2; }
echo "${P}" | grep -Eq '^[a-z][a-z0-9-]{4,28}[a-z0-9]$' || { echo "SERVER_GUARD_GCP_PROJECT가 프로젝트 ID 모양이 아니다." >&2; echo "오류"; exit 2; }
command -v gcloud >/dev/null 2>&1 || fail "gcloud 명령이 없다."
T=$(mktemp -d) || fail "임시 폴더를 만들지 못했다."
trap 'rm -rf "${T}"' EXIT

enabled() {  # 켜진 서비스 이름(정렬) → 파일 $1. 실패하면 파일을 남기지 않는다.
  if ! g services list --enabled --format="value(config.name)" 2>"${T}/svc.err" | sort > "$1.tmp" || [ ! -s "$1.tmp" ]; then
    rm -f "$1.tmp"
    mask < "${T}/svc.err" >&2
    return 1
  fi
  mv "$1.tmp" "$1"
}

fp() { python3 -I -c 'import hashlib,sys; print(hashlib.sha256(sys.argv[1].encode()).hexdigest()[:16])' "${P}"; }

state_read() {  # state_read <상태파일> → "run" 출력. 이 프로젝트의 #378 이후 형식이 아니면 실패한다.
  python3 -I -c '
import json, sys
try:
    st = json.load(open(sys.argv[1]))
except Exception:
    print("상태 파일을 읽지 못했다", file=sys.stderr); sys.exit(1)
if not isinstance(st, dict) or not isinstance(st.get("run"), str) or not isinstance(st.get("enabled_apis"), list):
    print("상태 파일 형식이 틀렸다", file=sys.stderr); sys.exit(1)
if st.get("project_fp") != sys.argv[2]:
    print("상태 파일이 지금 프로젝트의 것이 아니다", file=sys.stderr); sys.exit(1)
if not isinstance(st.get("pending_apis"), list):
    print("PR #378 이전 형식의 상태 파일이다(pending_apis 없음) — 이 확인에 쓰지 않는다(절차서 2절)", file=sys.stderr); sys.exit(1)
print(st["run"])' "$1" "$(fp)"
}

meta_get() {  # meta_get <키> → 값(없으면 빈 줄). 기준선 정보가 없거나 다른 프로젝트 것이면 실패한다.
  python3 -I -c '
import json, sys
try:
    m = json.load(open(sys.argv[1]))
except Exception:
    sys.exit(1)
if m.get("project_fp") != sys.argv[2]:
    sys.exit(3)
v = m.get(sys.argv[3])
print(v if isinstance(v, str) else "")' "${META}" "$(fp)" "$1"
}

cmd_baseline() {
  mkdir -p "${D}"
  rm -f "${BEFORE}" "${META}"
  enabled "${BEFORE}" || fail "켜진 서비스를 읽지 못했다 — 기준선을 저장하지 않았다. 다음 단계로 가지 않는다."
  python3 -I -c 'import json,sys; json.dump({"project_fp": sys.argv[2], "run": None}, open(sys.argv[1], "w"))' "${META}" "$(fp)" \
    || { rm -f "${BEFORE}"; fail "기준선 정보를 저장하지 못했다."; }
  echo "기준선 저장됨: $(wc -l < "${BEFORE}" | tr -d ' ')개"
}

cmd_bind() {
  local state=${1:-} run bound rc
  [ -n "${state}" ] || usage
  [ -s "${BEFORE}" ] || fail "기준선이 없다 — 1절 6번(baseline)을 먼저 한다."
  run=$(state_read "${state}" 2>"${T}/st.err") || fail "$(cat "${T}/st.err"): ${state}"
  bound=$(meta_get run); rc=$?
  [ "${rc}" = 3 ] && fail "기준선이 지금 프로젝트의 것이 아니다 — baseline을 다시 한다."
  [ "${rc}" = 0 ] || fail "기준선 정보(${META})를 읽지 못했다 — baseline을 다시 한다."
  if [ -n "${bound}" ] && [ "${bound}" != "${run}" ]; then
    fail "기준선이 이미 다른 실행(${bound})에 묶여 있다 — 이 실행 전에 baseline을 새로 저장했어야 한다. 멈추고 #332에 알린다."
  fi
  python3 -I -c '
import json, sys
m = json.load(open(sys.argv[1])); m["run"] = sys.argv[2]
json.dump(m, open(sys.argv[1] + ".tmp", "w"))' "${META}" "${run}" && mv "${META}.tmp" "${META}" || fail "기준선 정보를 저장하지 못했다."
  echo "기준선을 실행 ${run}에 묶었다"
}

cmd_leftover() {
  local total=0 names n k
  enabled "${T}/now.txt" || fail "켜진 서비스를 읽지 못했다."
  if grep -qx 'compute.googleapis.com' "${T}/now.txt"; then
    for k in instances disks snapshots; do
      names=$(g compute "${k}" list --filter='name~^sg-' --format='value(name)' 2>"${T}/c.err") \
        || { mask < "${T}/c.err" >&2; fail "compute ${k} 목록을 읽지 못했다."; }
      n=$(count "${names}"); total=$((total + n))
      echo "${k}: ${n}"
      [ "${n}" = 0 ] || printf '%s\n' "${names}" | mask | sed 's/^/  - /'
    done
  else
    echo "instances·disks·snapshots: 0(Compute API 꺼짐 — 조회하지 않음)"
  fi
  # 서비스 계정은 IAM API가 꺼져 있어도 남을 수 있어 먼저 읽어 본다(12-17 실제 실행에서는 꺼진 상태에서도 읽혔다).
  # 읽지 못했을 때 IAM이 꺼져 있으면 0으로 적고, 켜져 있으면 오류로 멈춘다(정리 직후에는 켜져 있다).
  if names=$(g iam service-accounts list --filter='email~^sg-' --format='value(email)' 2>"${T}/i.err"); then
    n=$(count "${names}"); total=$((total + n))
    echo "service-accounts(sg-): ${n}"
    [ "${n}" = 0 ] || printf '%s\n' "${names}" | mask | sed 's/^/  - /'
  elif ! grep -qx 'iam.googleapis.com' "${T}/now.txt"; then
    echo "service-accounts(sg-): 0(IAM API 꺼짐 — 목록을 읽지 못함)"
    mask < "${T}/i.err" | sed 's/^/  (참고) /' >&2
  else
    mask < "${T}/i.err" >&2; fail "서비스 계정 목록을 읽지 못했다."
  fi
  [ "${total}" = 0 ] && { echo "통과"; exit 0; }
  echo "남은 것 있음"; exit 1
}

ask() {  # ask <이름표> <주소> <권한…> → 0 모두 있음 · 1 권한 없음 · 2 호출·응답 오류
  local label=$1 url=$2 body code rc
  shift 2
  body=$(python3 -I -c 'import json,sys; print(json.dumps({"permissions": sys.argv[1:]}))' "$@")
  # 토큰은 표준 입력으로 넘긴다(curl 인자·프로세스 목록에 남기지 않는다). 실패해도 상태와 본문을 보이도록 -f를 쓰지 않는다.
  code=$(printf 'Authorization: Bearer %s\n' "${tok}" \
    | curl -sS --connect-timeout 10 --max-time 30 -o "${T}/resp" -w '%{http_code}' \
        -X POST -H @- -H "Content-Type: application/json" -d "${body}" "${url}" 2>"${T}/curl.err") || {
    rc=$?
    echo "${label}: 호출 오류(curl ${rc})"
    mask < "${T}/curl.err"
    return 2
  }
  if [ "${code}" != 200 ]; then
    echo "${label}: HTTP ${code}"
    head -c 2000 "${T}/resp" | mask
    echo
    return 2
  fi
  python3 -I -c '
import json, sys
try:
    got = set(json.load(open(sys.argv[1])).get("permissions") or [])
except Exception:
    print(sys.argv[2] + ": 응답을 읽지 못함"); sys.exit(2)
miss = [w for w in sys.argv[3:] if w not in got]
print(sys.argv[2] + ": " + ("모두 있음" if not miss else "없음 " + ", ".join(miss))); sys.exit(1 if miss else 0)' "${T}/resp" "${label}" "$@"
}

cmd_perm() {
  local base="https://compute.googleapis.com/compute/v1/projects/${P}/zones/${ZONE}" waiting=0 rc
  command -v curl >/dev/null 2>&1 || fail "curl 명령이 없다."
  tok=$(gcloud auth print-access-token --impersonate-service-account="${TESTER}@${P}.iam.gserviceaccount.com" --quiet 2>"${T}/tok.err") \
    || { mask < "${T}/tok.err" >&2; fail "토큰을 받지 못함 — 다시 시도하지 않고 바로 B-4로 간다."; }
  [ -n "${tok}" ] || fail "빈 토큰 — 다시 시도하지 않고 바로 B-4로 간다."
  echo "프로젝트 수준 만들기 권한(compute.disks.create·compute.snapshots.create)은 미리 확인하지 않는다(B-3에서 거부되면 4절 8번)."
  # 권한 없음(1)은 모아 두고 다음 자원도 묻는다. 오류(2)는 남은 요청을 보내지 않고 바로 끝낸다.
  for spec in "디스크 sg-ok|${base}/disks/sg-ok/testIamPermissions|compute.disks.get compute.disks.createSnapshot compute.disks.setLabels compute.disks.delete" \
              "서버 sg-vm|${base}/instances/sg-vm/testIamPermissions|compute.instances.get compute.instances.stop compute.instances.start"; do
    IFS='|' read -r label url perms <<< "${spec}"
    # shellcheck disable=SC2086  # 권한 목록을 낱말로 나눠 넘긴다
    ask "${label}" "${url}" ${perms} | mask
    rc=${PIPESTATUS[0]}
    if [ "${rc}" = 1 ]; then waiting=1
    elif [ "${rc}" != 0 ]; then echo "오류: 다시 시도하지 않고 바로 B-4로 간다"; exit 2; fi
  done
  [ "${waiting}" = 1 ] && { echo "아직: 1~2분 뒤 다시(B-1 끝에서 5분이 지나면 B-4)"; exit 3; }
  echo "통과"
}

cmd_after() {
  local state=${1:-} left unknown gone added run bound rc
  [ -n "${state}" ] || usage
  [ -s "${state}" ] || fail "상태 파일이 없다: ${state}"
  [ -s "${BEFORE}" ] || fail "기준선(${BEFORE})이 없다 — 1절 6번을 먼저 한다."
  run=$(state_read "${state}" 2>"${T}/st.err") || fail "$(cat "${T}/st.err"): ${state}"
  bound=$(meta_get run); rc=$?
  [ "${rc}" = 3 ] && fail "기준선이 지금 프로젝트의 것이 아니다 — 「통과」가 아니다."
  [ "${rc}" = 0 ] || fail "기준선 정보(${META})를 읽지 못했다 — 「통과」가 아니다."
  [ -n "${bound}" ] || fail "기준선이 어느 실행에도 묶여 있지 않다 — 이 상태 파일로 bind를 먼저 한다."
  [ "${bound}" = "${run}" ] || fail "상태 파일의 실행(${run})이 기준선에 묶인 실행(${bound})과 다르다 — 다른 실행의 상태 파일이다. 「통과」가 아니다."
  echo "실행 ${run}의 상태 파일과 기준선으로 대조한다"
  enabled "${D}/gcp_services_after.txt" || fail "켜진 서비스를 읽지 못했다 — 「통과」가 아니다."
  python3 -I -c '
import json, sys
st = json.load(open(sys.argv[1]))
open(sys.argv[2], "w").write("".join(x + "\n" for x in sorted(st["enabled_apis"])))
open(sys.argv[3], "w").write("".join(x + "\n" for x in sorted(st.get("pending_apis") or [])))' \
    "${state}" "${T}/ours.txt" "${T}/pending.txt" || fail "상태 파일을 읽지 못했다: ${state}"
  left=$(comm -12 "${T}/ours.txt" "${D}/gcp_services_after.txt")
  unknown=$(comm -12 "${T}/pending.txt" "${D}/gcp_services_after.txt")
  gone=$(comm -23 "${BEFORE}" "${D}/gcp_services_after.txt")
  added=$(comm -13 "${BEFORE}" "${D}/gcp_services_after.txt")
  echo "이번 실행이 켠 API: $(tr '\n' ' ' < "${T}/ours.txt")"
  echo "우리가 켰는데 남은 API: ${left:-없음}"
  echo "없어진 서비스: ${gone:-없음}"
  echo "늘어난 서비스: ${added:-없음}"
  echo "켜려다 결과를 모르는 API(켜져 있음): ${unknown:-없음}"
  if [ -n "${left}" ] || [ -n "${gone}" ]; then echo "실패"; exit 1
  elif [ -n "${unknown}" ]; then echo "확인 필요"; exit 4
  fi
  echo "통과"
}

case "${1:-}" in
  baseline) cmd_baseline ;;
  leftover) cmd_leftover ;;
  bind) shift; cmd_bind "$@" ;;
  perm) cmd_perm ;;
  after) shift; cmd_after "$@" ;;
  *) usage ;;
esac
