#!/usr/bin/env bash
# 코드 시험(pytest)을 내 컴퓨터에서 돌린다 — GitHub Actions(code-tests)와 같은 시험, 같은 가짜 자격증명(실제 AWS·GCP는 부르지 않는다).
# GitHub Actions 사용량이 모자랄 때 CI 대신 각자 push 전에 돌리는 용도다(2026-11-28(토) 임시 운영, 이슈 참고).
#
# 사용: bash scripts/run_code_tests.sh                     → 전체 시험(코어가 여럿이면 병렬)
#       bash scripts/run_code_tests.sh --if-code-changed   → code/ 아래를 바꾼 push일 때만(훅이 쓴다: 문서만 바꾼 push는 건너뛴다)
# 환경: SG_PYTHON=/경로/python   시험용 파이썬(없으면 .venv → python3.12 → python3.11 → python3 순서로 pytest·moto가 있는 것을 찾는다)
#       SG_SKIP_TESTS=1          이번 push만 건너뛴다(권장하지 않음 — 건너뛰면 PR 본문에 이유를 적는다)
# 준비(한 번): cd code/server_guard && python3.12 -m venv .venv && source .venv/bin/activate && pip install -r requirements.txt
set -u
ROOT="$(git rev-parse --show-toplevel)"
cd "$ROOT" || exit 1

if [ "${1:-}" = "--if-code-changed" ]; then
  base=""
  for ref in origin/main main; do
    if git rev-parse --verify -q "$ref" >/dev/null; then base="$(git merge-base "$ref" HEAD 2>/dev/null)" && break; fi
  done
  if [ -n "$base" ] && ! git diff --name-only "$base" HEAD | grep -q '^code/'; then
    echo "[code-tests] code/ 아래 변경이 없어 건너뜁니다."
    exit 0
  fi
fi

if [ "${SG_SKIP_TESTS:-}" = "1" ]; then
  echo "[code-tests] ⚠️ SG_SKIP_TESTS=1 — 코드 시험을 건너뜁니다. PR 본문에 건너뛴 이유를 적어 주세요."
  exit 0
fi

PY=""
for cand in "${SG_PYTHON:-}" "$ROOT/code/server_guard/.venv/bin/python" "$ROOT/.venv/bin/python" python3.12 python3.11 python3; do
  [ -z "$cand" ] && continue
  command -v "$cand" >/dev/null 2>&1 || [ -x "$cand" ] || continue
  if "$cand" -c "import pytest, moto, boto3" >/dev/null 2>&1; then PY="$cand"; break; fi
done
if [ -z "$PY" ]; then
  cat >&2 <<'MSG'
[code-tests] ❌ 시험 도구(pytest·moto·boto3)가 있는 파이썬을 찾지 못했습니다.
  한 번만 준비하면 됩니다:
    cd code/server_guard && python3.12 -m venv .venv && source .venv/bin/activate && pip install -r requirements.txt
  (이 저장소 폴더 안의 .venv는 자동으로 찾습니다. 다른 곳에 있으면 SG_PYTHON=/경로/python 으로 알려 주세요.)
  지금 꼭 건너뛰어야 하면: SG_SKIP_TESTS=1 git push ...   (PR 본문에 이유를 적어 주세요)
MSG
  exit 1
fi

PAR=""
if "$PY" -c "import xdist" >/dev/null 2>&1; then PAR="-n auto --dist worksteal"; fi
echo "[code-tests] 시험 시작 ($("$PY" -c 'import sys;print(sys.version.split()[0])'), ${PAR:-순차}) — 약 1~2분"
cd "$ROOT/code/server_guard" || exit 1
# 실제 AWS·GCP를 부르지 않도록 CI와 같은 가짜 자격증명을 쓴다(내 AWS 설정·프로파일을 읽지 않는다).
env -u AWS_PROFILE AWS_ACCESS_KEY_ID=testing AWS_SECRET_ACCESS_KEY=testing AWS_SESSION_TOKEN=testing AWS_DEFAULT_REGION=ap-northeast-2 \
    AWS_CONFIG_FILE=/nonexistent AWS_SHARED_CREDENTIALS_FILE=/nonexistent PYTHONPATH=src \
    "$PY" -m pytest $PAR -rN -p no:cacheprovider
status=$?
if [ $status -ne 0 ]; then
  echo "[code-tests] ❌ 시험이 실패했습니다(종료 코드 $status). 위 실패를 고친 뒤 다시 push 해 주세요." >&2
fi
exit $status
