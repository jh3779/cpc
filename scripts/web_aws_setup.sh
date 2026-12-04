#!/bin/bash
# CPC 웹 실제 배포 모드(aws-start, D-091) 처음 설정 마법사 — 설정 파일을 손으로 쓰지 않아도 되게 묻고 확인해서 만든다.
#   bash scripts/web_aws_setup.sh
# - 만드는 파일: ~/.config/server-guard/aws-start.env (권한 600, 저장소 밖). 바꾸려면 SG_AWS_START_ENV에 경로를 준다.
# - 묻는 것: AWS 프로파일(~/.aws에 이미 있는 것)과 MFA 장치. 계정 번호는 프로파일로 직접 알아내고(sts get-caller-identity) 맞는지 확인만 받는다.
#   역할(sg-start-test)·권한 경계(sg-start-boundary)·리전(시드니)은 시작용 정책이 정해 둔 이름이라 묻지 않는다.
# - 테스터 프로파일로는 읽기만 한다: sts get-caller-identity · iam list-role-policies(시작용 역할) · iam list-mfa-devices.
# - 시작용 역할·정책이 없으면(D-094) **소유자가 고른 관리자 프로파일**로 저장소의 검증된 CloudFormation 템플릿 하나만 스택으로 만든다
#   (`sg-start-permissions`: 경계 sg-start-boundary · 역할 sg-start-test(정책 sg-start-v03, MFA 필수) · 테스터 정책 sg-start-tester).
#   만들기 전에 무엇을 만드는지 보여 주고 `create`를 직접 입력받는다. root 자격은 거부한다. 다른 IAM 변경·다른 템플릿은 하지 않는다.
# - 키·MFA 코드는 묻지도 저장하지도 않는다. 키는 `aws configure --profile <이름>`으로 ~/.aws에만 넣는다.
set -u -o pipefail
umask 077

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
OUT="${SG_AWS_START_ENV:-${HOME}/.config/server-guard/aws-start.env}"
TEMPLATE="${ROOT}/docs/02_technical-design/policies/CFN템플릿-시작용-v01.json"   # 정책 JSON에서 생성기가 만든 템플릿(손으로 고치지 않음, 2026-11-30 실제 생성 성공)
STACK="sg-start-permissions"
POLICY_NAME="sg-start-v03"
RETRY_SLEEP="${SG_SETUP_RETRY_SLEEP:-5}"          # 만든 직후 IAM 반영을 기다리는 간격(초)
CONSOLE_USERS="https://console.aws.amazon.com/iam/home#/users"
REGION="ap-southeast-2"                       # 시작용 정책·승인 범위가 시드니 리전만 허용한다(aws_session.APPROVED_REGIONS)
ROLE_NAME="sg-start-test"                      # 시작용 정책 v03의 역할 이름(시작 시험 가이드 2절)
BOUNDARY_NAME="sg-start-boundary"              # 시작용 정책이 접속용 역할에 요구하는 권한 경계 이름
die() { echo "멈춤: $1" >&2; exit 1; }
mask() { sed -E 's/[0-9]{8}([0-9]{4})/********\1/g'; }   # 화면에 계정 번호 12자리를 그대로 보이지 않는다(끝 4자리만)
ask() {  # ask <질문> <기본값> → 답(빈 줄이면 기본값)
  local answer
  printf '%s' "$1" >&2
  IFS= read -r answer || answer=""
  [ -n "${answer}" ] && printf '%s' "${answer}" || printf '%s' "$2"
}
yes_no() {  # yes_no <질문> <기본 y|n> → 0이면 예
  local a
  a=$(ask "$1" "$2")
  case "${a}" in y|Y|yes|YES|예|네) return 0 ;; *) return 1 ;; esac
}

command -v aws >/dev/null 2>&1 || die "aws 명령이 없어요 — AWS CLI를 설치한 뒤 다시 실행해 주세요(https://docs.aws.amazon.com/cli/latest/userguide/getting-started-install.html)."

if [ -f "${OUT}" ]; then
  yes_no "설정 파일이 이미 있어요(${OUT}). 새로 만들까요? [y/N]: " n || { echo "그대로 두었어요."; exit 0; }
fi

echo "CPC 실제 배포 모드 처음 설정 — 키와 MFA 코드는 묻지 않아요. 역할이 없으면 만들기 전에 꼭 물어요."
echo

# 1) 프로파일
PROFILES=$(aws configure list-profiles 2>/dev/null | tr -d '\r')
[ -n "${PROFILES}" ] || die "~/.aws에 프로파일이 없어요 — 먼저 터미널에서 'aws configure --profile sg-tester'로 테스터 사용자의 키를 넣어 주세요(키는 이 마법사가 받지 않아요)."
DEFAULT_PROFILE=$(printf '%s\n' "${PROFILES}" | grep -x 'sg-tester' || printf '%s\n' "${PROFILES}" | head -n 1)
echo "~/.aws의 프로파일:"
printf '%s\n' "${PROFILES}" | awk '{ printf "  %d) %s\n", NR, $0 }'
PICK=$(ask "쓸 프로파일 번호나 이름 [${DEFAULT_PROFILE}]: " "${DEFAULT_PROFILE}")
case "${PICK}" in
  *[!0-9]*) PROFILE="${PICK}" ;;
  *) PROFILE=$(printf '%s\n' "${PROFILES}" | sed -n "${PICK}p") ;;
esac
printf '%s\n' "${PROFILES}" | grep -qx -- "${PROFILE}" || die "그런 프로파일이 없어요: ${PICK}"
[[ "${PROFILE}" =~ ^[A-Za-z0-9_.+-]{1,64}$ ]] || die "프로파일 이름에 쓸 수 없는 글자가 있어요"

# 2) 계정 — 프로파일로 직접 알아낸다(사람이 12자리를 옮겨 적지 않게)
ACCT=$(aws sts get-caller-identity --profile "${PROFILE}" --query Account --output text 2>/dev/null | tr -d '\r\n ')
[[ "${ACCT}" =~ ^[0-9]{12}$ ]] || die "프로파일 ${PROFILE}로 계정을 확인하지 못했어요 — 키가 맞는지 'aws sts get-caller-identity --profile ${PROFILE}'로 확인해 주세요."
yes_no "계정 $(printf '%s' "${ACCT}" | mask)(끝 4자리)이 실제 배포를 승인한 계정이 맞나요? [y/N]: " n || die "계정이 다르면 다른 프로파일로 다시 실행해 주세요."

# 3) 역할을 맡을 사용자 — 시작용 역할의 신뢰 정책은 IAM 사용자 sg-tester만 받는다(템플릿에 고정)
WHO=$(aws sts get-caller-identity --profile "${PROFILE}" --query Arn --output text 2>/dev/null | tr -d '\r\n ')
case "${WHO}" in
  *":user/sg-tester") ;;
  *) die "프로파일 ${PROFILE}은 sg-tester 사용자의 키가 아니에요 — 시작용 역할은 sg-tester만 맡을 수 있어요. IAM 콘솔에서 sg-tester 사용자의 접근 키를 만들어 'aws configure --profile sg-tester'로 넣어 주세요(${CONSOLE_USERS})." ;;
esac

# 4) 시작용 역할·정책 — 테스터 권한으로 읽을 수 있는 것은 이 역할의 정책 목록뿐이다
ROLE_ARN="arn:aws:iam::${ACCT}:role/${ROLE_NAME}"
BOUNDARY_ARN="arn:aws:iam::${ACCT}:policy/${BOUNDARY_NAME}"
ADMIN=""
role_ready() {
  aws iam list-role-policies --profile "${PROFILE}" --role-name "${ROLE_NAME}" --query PolicyNames --output text 2>/dev/null | tr '\t' '\n' | tr -d '\r' | grep -qx "${POLICY_NAME}"
}
if role_ready; then
  echo "✅ 시작용 역할 ${ROLE_NAME}이 있고 정책 ${POLICY_NAME}이 붙어 있어요."
else
  echo "시작용 역할·정책이 아직 없어요(또는 테스터 권한 정책 sg-start-tester가 없어요)."
  if yes_no "CPC가 관리자 프로파일로 지금 만들까요? [y/N]: " n; then
    [ -f "${TEMPLATE}" ] || die "템플릿 파일이 없어요: ${TEMPLATE}"
    OTHERS=$(printf '%s\n' "${PROFILES}" | grep -vx -- "${PROFILE}" || true)
    [ -n "${OTHERS}" ] || die "관리자 프로파일이 없어요 — IAM 콘솔에서 관리자 사용자(AdministratorAccess)를 만들고 그 키로 'aws configure --profile cpc-admin'을 한 뒤 다시 실행해 주세요(${CONSOLE_USERS}). root 키는 쓰지 않아요."
    echo "관리자 프로파일 후보:"
    printf '%s\n' "${OTHERS}" | awk '{ printf "  - %s\n", $0 }'
    ADMIN=$(ask "역할을 만들 관리자 프로파일 이름: " "")
    printf '%s\n' "${OTHERS}" | grep -qx -- "${ADMIN}" || die "그런 관리자 프로파일이 없어요: ${ADMIN}"
    [[ "${ADMIN}" =~ ^[A-Za-z0-9_.+-]{1,64}$ ]] || die "프로파일 이름에 쓸 수 없는 글자가 있어요"
    ADMIN_ARN=$(aws sts get-caller-identity --profile "${ADMIN}" --query Arn --output text 2>/dev/null | tr -d '\r\n ')
    [ -n "${ADMIN_ARN}" ] || die "관리자 프로파일 ${ADMIN}의 키를 확인하지 못했어요"
    case "${ADMIN_ARN}" in
      *":root") die "root 자격은 쓰지 않아요 — IAM 콘솔에서 관리자 사용자를 만들어 그 키로 프로파일을 만든 뒤 다시 실행해 주세요(${CONSOLE_USERS})." ;;
    esac
    [ "$(printf '%s' "${ADMIN_ARN}" | cut -d: -f5)" = "${ACCT}" ] || die "관리자 프로파일의 계정이 위 계정과 달라요"
    echo
    echo "CPC가 만들 것(스택 ${STACK}, 리전 ${REGION}, 과금 자원 없음):"
    echo "  - 관리형 정책 ${BOUNDARY_NAME}: 배포가 만드는 접속용 역할의 최대 권한(권한 경계)"
    echo "  - 역할 ${ROLE_NAME} + 인라인 정책 ${POLICY_NAME}: 서버 1대와 접속 자원만 만들고 이 계획 태그의 자원만 지움, sg-tester가 MFA로만 맡음"
    echo "  - 관리형 정책 sg-start-tester: sg-tester에 연결(역할 맡기·이 역할 정책 읽기·시뮬레이터, 쓰기 없음)"
    echo "  템플릿: docs/02_technical-design/policies/CFN템플릿-시작용-v01.json(다른 IAM은 바꾸지 않아요)"
    [ "$(ask "만들려면 create 를 입력해 주세요(그 밖의 입력은 취소): " "")" = "create" ] || die "만들지 않았어요."
    aws cloudformation deploy --template-file "${TEMPLATE}" --stack-name "${STACK}" --capabilities CAPABILITY_NAMED_IAM \
      --region "${REGION}" --profile "${ADMIN}" --no-fail-on-empty-changeset \
      || die "스택을 만들지 못했어요 — AWS 콘솔 CloudFormation > ${STACK} > 이벤트에서 이유를 확인해 주세요(같은 이름의 역할·정책이 이미 있으면 실패해요)."
    OUT_ROLE=$(aws cloudformation describe-stacks --stack-name "${STACK}" --region "${REGION}" --profile "${ADMIN}" \
      --query "Stacks[0].Outputs[?OutputKey=='StartRoleArn'].OutputValue" --output text 2>/dev/null | tr -d '\r\n ')
    OUT_BOUNDARY=$(aws cloudformation describe-stacks --stack-name "${STACK}" --region "${REGION}" --profile "${ADMIN}" \
      --query "Stacks[0].Outputs[?OutputKey=='StartBoundaryArn'].OutputValue" --output text 2>/dev/null | tr -d '\r\n ')
    [ "${OUT_ROLE}" = "${ROLE_ARN}" ] && [ "${OUT_BOUNDARY}" = "${BOUNDARY_ARN}" ] || die "스택 출력이 예상한 역할·경계와 달라요 — 콘솔에서 스택 출력을 확인해 주세요."
    TRY=0
    until role_ready; do
      TRY=$((TRY + 1)); [ "${TRY}" -le 6 ] || die "만들었지만 sg-tester로 역할을 아직 읽지 못했어요 — 1~2분 뒤 이 마법사를 다시 실행해 주세요."
      sleep "${RETRY_SLEEP}"
    done
    echo "✅ 만들었어요: 역할 ${ROLE_NAME}·정책 ${POLICY_NAME}·경계 ${BOUNDARY_NAME}·테스터 정책 sg-start-tester."
  else
    echo "⚠️ 만들지 않았어요 — 웹의 「연결 확인」에서 ❌로 보여요. 이 마법사를 다시 실행하면 그때 만들 수 있어요."
  fi
fi

# 5) MFA 장치 — 테스터로 읽고, 못 읽으면(권한 없음) 관리자 프로파일이 있으면 그것으로 sg-tester의 장치를 읽는다
list_devices() { aws iam list-mfa-devices "$@" --query 'MFADevices[].SerialNumber' --output text 2>/dev/null | tr '\t' '\n' | tr -d '\r' | grep -v '^None$' | grep -v '^$' || true; }
DEVICES=$(list_devices --profile "${PROFILE}")
if [ -z "${DEVICES}" ] && [ -n "${ADMIN}" ]; then DEVICES=$(list_devices --profile "${ADMIN}" --user-name sg-tester); fi
COUNT=$(printf '%s' "${DEVICES}" | grep -c . || true)
if [ "${COUNT}" = "1" ]; then
  if yes_no "MFA 장치 $(printf '%s' "${DEVICES}" | mask)를 쓸까요? [Y/n]: " y; then MFA="${DEVICES}"; else MFA=""; fi
elif [ "${COUNT}" -gt 1 ] 2>/dev/null; then
  echo "MFA 장치:"
  printf '%s\n' "${DEVICES}" | mask | awk '{ printf "  %d) %s\n", NR, $0 }'
  N=$(ask "쓸 장치 번호 [1]: " 1)
  case "${N}" in *[!0-9]*|"") die "번호로 골라 주세요" ;; esac
  MFA=$(printf '%s\n' "${DEVICES}" | sed -n "${N}p")
else
  echo "MFA 장치를 읽지 못했어요(없거나 읽기 권한이 없어요). 없다면 IAM 콘솔 > 사용자 sg-tester > 보안 자격 증명에서 인증 앱을 등록해 주세요(${CONSOLE_USERS}) — 실물 기기 등록이라 CPC가 대신할 수 없어요."
  MFA=""
fi
if [ -z "${MFA}" ]; then
  MFA=$(ask "MFA 장치 ARN을 붙여 넣어 주세요(IAM 콘솔 > 사용자 > 보안 자격 증명, arn:aws:iam::…:mfa/…): " "")
fi
MFA=$(printf '%s' "${MFA}" | tr -d '\r\n ')
[[ "${MFA}" =~ ^arn:aws:iam::[0-9]{12}:mfa/[A-Za-z0-9+=,.@_/-]+$ ]] || die "MFA 장치 ARN 형식이 아니에요(arn:aws:iam::계정:mfa/이름)"
[ "$(printf '%s' "${MFA}" | cut -d: -f5)" = "${ACCT}" ] || die "MFA 장치의 계정이 위 계정과 달라요"

echo
echo "저장할 내용(계정은 끝 4자리만 보여요):"
{
  echo "  프로파일   ${PROFILE}"
  echo "  계정       ${ACCT}"
  echo "  리전       ${REGION}"
  echo "  MFA 장치   ${MFA}"
  echo "  시작용 역할 ${ROLE_ARN}"
  echo "  권한 경계   ${BOUNDARY_ARN}"
} | mask
yes_no "${OUT}에 저장할까요? [Y/n]: " y || { echo "저장하지 않았어요."; exit 1; }

mkdir -p "$(dirname "${OUT}")" || die "설정 폴더를 만들지 못했어요"
TMP="${OUT}.tmp.$$"
{
  echo "# CPC 웹 실제 배포 모드(aws-start) 설정 — scripts/web_aws_setup.sh가 만들었어요. 키·MFA 코드는 들어 있지 않아요."
  echo "# 저장소에 올리지 않아요(저장소 밖 파일). 다시 만들려면: bash scripts/web_aws_setup.sh"
  echo "export SERVER_GUARD_AWS_PROFILE=${PROFILE}"
  echo "export SERVER_GUARD_ACCOUNT_ID=${ACCT}"
  echo "export SERVER_GUARD_REGION=${REGION}"
  echo "export SERVER_GUARD_MFA_SERIAL=${MFA}"
  echo "export SERVER_GUARD_START_ROLE_ARN=${ROLE_ARN}"
  echo "export SERVER_GUARD_START_BOUNDARY_ARN=${BOUNDARY_ARN}"
} > "${TMP}" || { rm -f "${TMP}"; die "설정 파일을 쓰지 못했어요"; }
chmod 600 "${TMP}" && mv "${TMP}" "${OUT}" || { rm -f "${TMP}"; die "설정 파일을 옮기지 못했어요"; }
echo "저장했어요: ${OUT}"
echo "다음: bash scripts/web_aws_start.sh"
