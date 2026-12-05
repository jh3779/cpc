#!/bin/bash
# CPC 웹을 실제 AWS 배포 모드(aws-start, D-091)로 띄운다 — 터미널에서:
#   bash scripts/web_aws_start.sh
# - 설정이 없으면 처음 설정 마법사(scripts/web_aws_setup.sh)를 먼저 실행한다. 설정 파일 순서: SG_L2_ENV(직접 지정) →
#   ~/.config/server-guard/aws-start.env(마법사가 만든 것) → code/server_guard/l2_env.sh(손으로 쓴 옛 파일).
# - 처음 한 번 승인 파일(~/.config/server-guard/web_deploy_approval.json: D-091, 시작 5회)을 만든다(승인한 사람 이름만 묻는다).
# - MFA 코드는 화면의 승인 카드에 넣는다. 서버를 켤 때 지우지 않은 배포가 남아 있으면 그때만 이 터미널이 묻는다.
# - 서버를 켜 둔 동안에는 만든 뒤 50분에 서버가 스스로 지우기를 시도한다. 그 전에 배포 화면의 「이번 배포가 만든 자원 지우기」로 지울 수 있다. 끝낼 때는 Ctrl-C —
#   지우기 전에 끄면 다시 켜서 MFA를 넣기 전까지 자원이 남는다.
# 화면 주소: http://127.0.0.1:5173  (localhost로 열지 않는다)
set -u -o pipefail
umask 077
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
CFG_DIR="${HOME}/.config/server-guard"
SETTINGS="${SG_AWS_START_ENV:-${CFG_DIR}/aws-start.env}"
LEGACY="${ROOT}/code/server_guard/l2_env.sh"
PY="${SG_PYTHON:-${ROOT}/code/server_guard/.venv/bin/python}"
APPROVAL="${CFG_DIR}/web_deploy_approval.json"
STATE="${HOME}/.server-guard-web/aws-start"
die() { echo "멈춤: $1" >&2; exit 1; }

if [ -n "${SG_L2_ENV:-}" ]; then
  ENV_FILE="${SG_L2_ENV}"
elif [ -f "${SETTINGS}" ]; then
  ENV_FILE="${SETTINGS}"
elif [ -f "${LEGACY}" ]; then
  ENV_FILE="${LEGACY}"
else
  echo "처음 설정이 없어요 — 설정 마법사를 먼저 실행할게요."
  SG_AWS_START_ENV="${SETTINGS}" bash "${ROOT}/scripts/web_aws_setup.sh" || die "처음 설정을 마치지 못했어요"
  ENV_FILE="${SETTINGS}"
fi
[ -f "${ENV_FILE}" ] || die "설정 파일이 없어요: ${ENV_FILE}"
[ -d "${ROOT}/code/server_guard/src/server_guard" ] || die "코드 폴더가 없어요: ${ROOT}"
# shellcheck disable=SC1090
. "${ENV_FILE}"
for V in SERVER_GUARD_ACCOUNT_ID SERVER_GUARD_AWS_PROFILE SERVER_GUARD_MFA_SERIAL SERVER_GUARD_REGION SERVER_GUARD_START_ROLE_ARN SERVER_GUARD_START_BOUNDARY_ARN; do
  [ -n "${!V:-}" ] || die "${ENV_FILE}에 ${V}가 없어요 — 'bash scripts/web_aws_setup.sh'로 다시 만들어 주세요"
done
case "${SERVER_GUARD_START_ROLE_ARN}" in *":role/sg-start-test") ;; *) die "시작용 역할이 sg-start-test가 아니에요" ;; esac

if [ -f "${APPROVAL}" ] && grep -q '"decision": "D-089"' "${APPROVAL}"; then
  # 결정 번호가 D-089 → D-091로 바뀌었다(main에 먼저 들어간 D-089와 겹쳐서, 내용·상한은 같다). 옛 파일은 옆에 두고 승인을 다시 받는다.
  echo "승인 파일이 옛 결정 번호(D-089)로 되어 있어요 — 번호만 D-091로 바뀌었어요(개인 계정·5회·t3.micro 1대·1시간 안 정리·\$5 그대로). 승인을 다시 받을게요."
  mv "${APPROVAL}" "${APPROVAL}.d089.bak" || die "옛 승인 파일을 옮기지 못했어요"
fi
if [ ! -f "${APPROVAL}" ]; then
  echo "웹 실제 배포 승인 파일을 만들어요(D-091: 개인 계정, 시작 3회 + 재시도 2회 = 5회, t3.micro 1대, 1시간 안에 정리 — 자동 정리는 서버를 켜 둔 동안만, \$5)."
  printf '승인한 사람(본인 이름 또는 GitHub 계정): '; IFS= read -r WHO || WHO=""
  [ -n "${WHO// /}" ] || die "승인한 사람이 비어 있어요"
  case "${WHO}" in *'"'*|*'\'*) die "이름에 따옴표나 역슬래시를 넣지 말아 주세요" ;; esac
  mkdir -p "${CFG_DIR}" || die "설정 폴더를 만들지 못했어요"
  printf '{"decision": "D-091", "account": "%s", "approved_by": "%s", "max_starts": 5}\n' "${SERVER_GUARD_ACCOUNT_ID}" "${WHO}" > "${APPROVAL}" || die "승인 파일을 쓰지 못했어요"
  chmod 600 "${APPROVAL}"
  echo "저장했어요: ${APPROVAL}"
fi
LEDGER="${CFG_DIR}/web_deploy_ledger.jsonl"
if [ -f "${LEDGER}" ]; then
  STARTS=$(grep -c '"event": "start"' "${LEDGER}"); RELEASED=$(grep -c '"event": "released"' "${LEDGER}")
  echo "지금까지 쓴 시작 횟수: $((STARTS - RELEASED)) / 5"
fi

unset SERVER_GUARD_WEB_AUTH SERVER_GUARD_ALLOW_REAL_AWS
export SERVER_GUARD_WEB_BACKEND=aws-start SERVER_GUARD_ALLOW_START_AWS=1 SERVER_GUARD_WEB_STATE_DIR="${STATE}" SERVER_GUARD_WEB_DB="${HOME}/.server-guard-web/history.db"
[ "${SG_DRY:-0}" = "1" ] && { echo "설정 확인만 했어요(SG_DRY=1): ${ENV_FILE}"; exit 0; }
[ -x "${PY}" ] || die "파이썬 가상환경이 없어요: ${PY} — 'cd code/server_guard && uv sync'로 만든 뒤 다시 실행해 주세요(다른 곳에 있으면 SG_PYTHON으로 지정)"
[ -d "${ROOT}/frontend/node_modules" ] || die "화면 의존성이 없어요 — 'cd frontend && npm ci'를 먼저 실행해 주세요"
for P in 8000 5173; do lsof -nP -iTCP:${P} -sTCP:LISTEN >/dev/null 2>&1 && die "포트 ${P}을 이미 쓰는 프로그램이 있어요 — 먼저 꺼 주세요"; done

# 화면 로그는 실행마다 새로 만든 개인 폴더에 쓴다(umask 077) — 공용 /tmp의 고정 이름은 다른 사용자가 미리 링크를 걸어 둘 수 있다(#230 리뷰)
LOG_DIR=$(mktemp -d "${TMPDIR:-/tmp}/cpc-vite.XXXXXX") || die "화면 로그 폴더를 만들지 못했어요"
( cd "${ROOT}/frontend" && npx vite > "${LOG_DIR}/vite.log" 2>&1 ) &
VITE_PID=$!
trap 'kill ${VITE_PID} 2>/dev/null' EXIT INT TERM
echo
echo "화면: http://127.0.0.1:5173 (몇 초 뒤 열려요). MFA 코드는 화면의 승인 카드에 넣어요. 끝낼 때 Ctrl-C."
echo "화면 로그: ${LOG_DIR}/vite.log"
cd "${ROOT}/code/server_guard" && PYTHONPATH=src "${PY}" -m uvicorn server_guard.api:app --host 127.0.0.1 --port 8000
