#!/usr/bin/env bash
# GitHub CI(checks + pytest)와 같은 검사를 내 컴퓨터에서 한 번에 돌리고, **PR 본문에 붙일 한 줄**을 만든다.
# GitHub Actions 사용량이 모자랄 때의 임시 운영용이다(2026-11-28(토), 이슈 참고). 다시 Actions가 돌면 CI가 같은 검사를 한다.
#
# 사용: bash scripts/local_ci.sh              → 문서 검사(비밀값·링크) + 코드 시험 전체
#       bash scripts/local_ci.sh --docs-only  → 문서 검사만(코드 시험 생략, 빠름)
# 환경: SG_PYTHON, SG_SKIP_TESTS 는 scripts/run_code_tests.sh 와 같다.
set -u
ROOT="$(git rev-parse --show-toplevel)"
cd "$ROOT" || exit 1
sha="$(git rev-parse --short HEAD)"
branch="$(git rev-parse --abbrev-ref HEAD)"
dirty=""; [ -n "$(git status --porcelain)" ] && dirty=" (⚠️ 저장하지 않은 변경이 있음)"
fail=0
docs_fail=0

echo "== 1/3 비밀값 패턴 검사 =="
bash scripts/check_secrets.sh || { fail=1; docs_fail=1; }
echo "== 2/3 상대 링크 검사 =="
python3 scripts/check_links.py --all || { fail=1; docs_fail=1; }

tests="건너뜀(--docs-only)"
if [ "${1:-}" != "--docs-only" ]; then
  echo "== 3/3 코드 시험(pytest) =="
  out="$(mktemp)"
  bash scripts/run_code_tests.sh 2>&1 | tee "$out"
  rc=${PIPESTATUS[0]}
  if [ "$rc" -ne 0 ]; then fail=1; tests="❌ 실패"; else
    tests="$(grep -E '[0-9]+ passed' "$out" | tail -1 | sed -E 's/^[^0-9]*//; s/ in [0-9.]+s.*$//')"
    [ -z "$tests" ] && tests="통과(건수 확인 못 함)"
  fi
  rm -f "$out"
fi

echo
if [ $docs_fail -eq 0 ]; then verdict="✅ 통과"; else verdict="❌ 실패"; fi
echo "PR 본문에 붙일 한 줄:"
echo "로컬 검증 $(date '+%Y-%m-%d %H:%M') · $branch @ $sha$dirty · 문서 검사(비밀값·링크) $verdict · 코드 시험 $tests"
exit $fail
