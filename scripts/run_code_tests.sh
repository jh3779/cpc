#!/usr/bin/env bash
# 코드 시험(pytest)을 내 컴퓨터에서 돌린다 — GitHub Actions(ci.yml의 verify, D-116 전에는 code-tests)와 같은 시험, 같은 가짜 자격증명(실제 AWS·GCP는 부르지 않는다).
# GitHub Actions 사용량이 모자랄 때 CI 대신 각자 push 전에 돌리는 용도다(2026-11-28(토) 임시 운영, 이슈 참고).
#
# 사용: bash scripts/run_code_tests.sh                     → 전체 시험(코어가 여럿이면 병렬)
#       bash scripts/run_code_tests.sh --if-code-changed   → 현재 브랜치(HEAD)가 code/ 아래를 바꿨을 때만(수동 실행용)
#       bash scripts/run_code_tests.sh --if-code-changed --from-push-stdin
#                                                           → pre-push 훅이 쓴다: 훅이 stdin으로 주는 **실제로 올라가는 ref와 SHA**를 보고, 그중 하나라도 code/ 아래를 바꾸면 시험한다
#                                                             (다른 브랜치를 push해도 현재 브랜치만 보고 건너뛰지 않는다. 읽지 못하거나 비교할 수 없으면 시험한다 — 자동 리뷰 #74.
#                                                             시험은 체크아웃된 코드를 돌리므로, 올라가는 SHA가 HEAD가 아니거나 code/·scripts/·lefthook.yml에 저장하지 않은 변경이 있으면 시험하지 않고 멈춘다 — 자동 리뷰 #81)
# 환경: SG_PYTHON=/경로/python   시험용 파이썬(없으면 .venv → python3.12 → python3.11 → python3 순서로 pytest·moto가 있는 것을 찾는다)
#       SG_SKIP_TESTS=1          이번 push만 건너뛴다(권장하지 않음 — 건너뛰면 PR 본문에 이유를 적는다)
# 준비(한 번): cd code/server_guard && uv sync   (uv가 없으면: python3.12 -m venv .venv && source .venv/bin/activate && pip install -r requirements.txt)
set -u
ROOT="$(git rev-parse --show-toplevel)"
cd "$ROOT" || exit 1

# main 기준 병합 기점(origin/main 우선). 없으면 빈 문자열.
main_base() {
  local ref
  for ref in origin/main main; do
    if git rev-parse --verify -q "$ref" >/dev/null; then git merge-base "$ref" "$1" 2>/dev/null && return 0; fi
  done
  return 1
}

# pre-push가 stdin으로 주는 줄("<로컬 ref> <로컬 sha> <원격 ref> <원격 sha>")을 보고, **code/ 아래를 바꾸는(또는 확신이 없는) push의 올라가는 SHA**를 한 줄씩 출력한다.
# 아무것도 출력하지 않으면 시험할 코드가 없는 push다. 줄이 없으면 "HEAD"를 출력한다 — 확신이 없으면 시험한다.
push_code_shas() {
  local zero="0000000000000000000000000000000000000000" lref lsha rref rsha base changed seen=0
  while read -r lref lsha rref rsha; do
    [ -z "${lsha:-}" ] && continue
    seen=1
    [ "$lsha" = "$zero" ] && continue                                    # 원격 브랜치 삭제 push — 올라가는 코드가 없다
    if [ -n "${rsha:-}" ] && [ "$rsha" != "$zero" ] && git cat-file -e "${rsha}^{commit}" 2>/dev/null; then base="$rsha"
    else base="$(main_base "$lsha")" || { echo "$lsha"; continue; }; fi  # 새 브랜치이거나 원격 커밋이 로컬에 없다 → main 기준, 그것도 못 구하면 시험
    [ -z "$base" ] && { echo "$lsha"; continue; }
    changed="$(git diff --name-only "$base" "$lsha" 2>/dev/null)" || { echo "$lsha"; continue; }   # diff 자체가 실패하면 시험
    if printf '%s\n' "$changed" | grep -q '^code/'; then echo "$lsha"; fi
  done
  [ "$seen" = "0" ] && echo "HEAD"
  return 0
}

# 시험은 **현재 작업 트리**(체크아웃된 코드)를 돌린다. 올라가는 SHA가 HEAD가 아니거나 code/·scripts/·lefthook.yml에 저장하지 않은 변경이 있으면 시험한 코드와 올라가는 코드가 달라지므로 멈춘다(자동 리뷰 #81).
PUSH_TARGETS=""

if [ "${1:-}" = "--if-code-changed" ]; then
  if [ "${2:-}" = "--from-push-stdin" ]; then
    PUSH_TARGETS="$(push_code_shas)"
    if [ -z "$PUSH_TARGETS" ]; then
      echo "[code-tests] 올라가는 ref에 code/ 아래 변경이 없어 건너뜁니다."
      exit 0
    fi
  else
    base="$(main_base HEAD)" || base=""
    if [ -n "$base" ] && ! git diff --name-only "$base" HEAD | grep -q '^code/'; then
      echo "[code-tests] code/ 아래 변경이 없어 건너뜁니다."
      exit 0
    fi
  fi
fi

if [ "${SG_SKIP_TESTS:-}" = "1" ]; then
  echo "[code-tests] ⚠️ SG_SKIP_TESTS=1 — 코드 시험을 건너뜁니다. PR 본문에 건너뛴 이유를 적어 주세요."
  exit 0
fi

if [ -n "$PUSH_TARGETS" ]; then
  head_sha="$(git rev-parse HEAD 2>/dev/null || true)"
  while read -r target; do
    [ -z "$target" ] && continue
    [ "$target" = "HEAD" ] && continue
    if [ "$(git rev-parse "$target" 2>/dev/null || echo "$target")" != "$head_sha" ]; then
      cat >&2 <<'MSG'
[code-tests] ❌ 올라가는 브랜치가 지금 체크아웃된 브랜치(HEAD)가 아니라서, 올라가는 코드를 시험할 수 없습니다.
  이 훅은 체크아웃된 코드를 시험하므로, 현재 브랜치의 시험이 통과해도 다른 브랜치의 실패 코드가 그대로 올라갈 수 있습니다.
  올라갈 브랜치를 체크아웃(git switch <브랜치>)한 뒤 다시 push 해 주세요.
  지금 꼭 건너뛰어야 하면: SG_SKIP_TESTS=1 git push ...   (PR 본문에 이유를 적어 주세요)
MSG
      exit 1
    fi
  done <<< "$PUSH_TARGETS"
  if [ -n "$(git status --porcelain -- code scripts lefthook.yml 2>/dev/null)" ]; then
    cat >&2 <<'MSG'
[code-tests] ❌ code/·scripts/·lefthook.yml에 저장하지 않은 변경이 있어, 시험한 코드(와 이 검사 스크립트)가 올라가는 커밋과 달라질 수 있습니다.
  커밋하거나(git commit) 치운 뒤(git stash) 다시 push 해 주세요.
  지금 꼭 건너뛰어야 하면: SG_SKIP_TESTS=1 git push ...   (PR 본문에 이유를 적어 주세요)
MSG
    exit 1
  fi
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
    cd code/server_guard && uv sync
  (uv가 없으면: cd code/server_guard && python3.12 -m venv .venv && source .venv/bin/activate && pip install -r requirements.txt)
  (이 저장소 폴더 안의 .venv는 자동으로 찾습니다. 다른 곳에 있으면 SG_PYTHON=/경로/python 으로 알려 주세요.)
  지금 꼭 건너뛰어야 하면: SG_SKIP_TESTS=1 git push ...   (PR 본문에 이유를 적어 주세요)
MSG
  exit 1
fi

# 시험 환경이 잠금과 같은지 확인한다(D-075, #165 자동 리뷰) — 예전 가상환경으로 시험해 통과하는 일을 막는다.
#  · uv로 만든 환경이면(pyvenv.cfg의 `uv =` 줄) `uv sync --locked --check --inexact`로 잠금 전체(간접 의존성 포함)와 대조한다. 환경은 바꾸지 않는다.
#  · 이 브랜치(작업 트리 포함)가 main 기준으로 의존성 파일을 바꿨으면 uv 환경에서만 시험한다 — pip 환경은 직접 의존성만 고정이라 새 잠금을 시험했다고 할 수 없다.
#  · 직접 의존성의 고정 버전은 어느 환경이든 tests/test_dependency_pins.py가 시험 안에서 확인한다.
ENV_DIR="$("$PY" -c 'import sys;print(sys.prefix)')"
UV_ENV=0
if [ -f "$ENV_DIR/pyvenv.cfg" ] && grep -q '^uv = ' "$ENV_DIR/pyvenv.cfg" && command -v uv >/dev/null 2>&1; then UV_ENV=1; fi
DEP_CHANGED=0
dep_base="$(main_base HEAD)" || dep_base=""
if [ -n "$dep_base" ] && git diff --name-only "$dep_base" -- code/server_guard/pyproject.toml code/server_guard/uv.lock \
     code/server_guard/.python-version 'code/server_guard/requirements*.txt' | grep -q .; then DEP_CHANGED=1; fi
# SDK 묶음(`uv sync --group sdk`)이 하나라도 깔린 환경은 그 묶음까지 넣어 대조한다 — 기본 묶음(dev)만 대조하면 SDK 쪽 간접 의존성이 낡아도 통과한다(#165 자동 리뷰 2차).
UV_GROUPS=""
SDK_INSTALLED="$("$PY" -c 'import re, sys, tomllib
from importlib.metadata import PackageNotFoundError, version
def has(n):
    try:
        version(n); return True
    except PackageNotFoundError:
        return False
g = tomllib.load(open(sys.argv[1], "rb"))["dependency-groups"]["sdk"]
print(1 if any(has(re.split(r"[\[=<>~!; ]", s, maxsplit=1)[0]) for s in g) else 0)' "$ROOT/code/server_guard/pyproject.toml" 2>/dev/null)"
[ "$SDK_INSTALLED" = "1" ] && UV_GROUPS="--group sdk"
if [ "$UV_ENV" = "1" ]; then
  # shellcheck disable=SC2086
  if ! (cd "$ROOT/code/server_guard" && VIRTUAL_ENV="" UV_PROJECT_ENVIRONMENT="$ENV_DIR" uv sync --locked --check --inexact $UV_GROUPS -q); then
    cat >&2 <<MSG
[code-tests] ❌ 시험 환경($ENV_DIR)이 uv.lock과 다릅니다(또는 uv.lock이 pyproject.toml과 맞지 않습니다).
  예전 패키지로 시험해 통과하지 않도록 먼저 맞춰 주세요:  cd code/server_guard && uv sync --locked ${UV_GROUPS}
MSG
    exit 1
  fi
elif [ "$DEP_CHANGED" = "1" ]; then
  cat >&2 <<'MSG'
[code-tests] ❌ 이 브랜치가 의존성 파일(pyproject.toml·uv.lock·.python-version·requirements*.txt)을 바꿨는데, 시험 환경이 uv로 만든 환경이 아니거나 uv가 없습니다.
  바뀐 잠금 그대로 시험해야 하므로 uv 환경에서 돌려 주세요:  cd code/server_guard && uv sync --locked   (CI와 같은 uv 0.12.5 권장)
  다른 곳의 uv 환경이면 SG_PYTHON=/경로/.venv/bin/python 으로 알려 주세요.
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
