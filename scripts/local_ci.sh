#!/usr/bin/env bash
# GitHub CI(checks + pytest)와 같은 검사를 내 컴퓨터에서 한 번에 돌리고, **PR 본문에 붙일 한 줄**을 만든다.
# GitHub Actions 사용량이 모자랄 때의 임시 운영용이다(2026-11-28(토), 이슈 참고). 다시 Actions가 돌면 CI가 같은 검사를 한다.
#
# 사용: bash scripts/local_ci.sh              → 문서 검사(비밀값·링크) + 코드 시험 전체
#       bash scripts/local_ci.sh --docs-only  → 문서 검사만(코드 시험 생략, 빠름)
# 환경: SG_PYTHON 은 scripts/run_code_tests.sh 와 같다. SG_SKIP_TESTS=1 이면 시험을 돌리지 않고, 그 줄에 "건너뜀 … 통과가 아님"으로 적고 종료 코드 2를 돌려준다.
# 종료 코드: 0 통과 · 1 실패 · 2 시험을 건너뛴 실행(전체 검증 아님)
set -u
ROOT="$(git rev-parse --show-toplevel)"
cd "$ROOT" || exit 1
sha="$(git rev-parse --short HEAD)"
branch="$(git rev-parse --abbrev-ref HEAD)"
dirty=""; [ -n "$(git status --porcelain)" ] && dirty=" (⚠️ 저장하지 않은 변경이 있음 — 이 줄은 무효, 커밋 뒤 다시 실행)"
fail=0
docs_fail=0

echo "== 1/3 비밀값 패턴 검사 =="
bash scripts/check_secrets.sh || { fail=1; docs_fail=1; }
echo "== 2/3 상대 링크 검사 =="
python3 scripts/check_links.py --all || { fail=1; docs_fail=1; }

tests="건너뜀(--docs-only)"
skipped=0
if [ "${1:-}" != "--docs-only" ]; then
  echo "== 3/3 코드 시험(pytest) =="
  if [ "${SG_SKIP_TESTS:-}" = "1" ]; then
    # 시험을 돌리지 않았으면 **통과로 쓰지 않는다**: 이 한 줄이 PR 본문에 붙는 유일한 증거다(자동 리뷰 #74)
    skipped=1
    tests="⚠️ 건너뜀(SG_SKIP_TESTS=1) — 시험을 돌리지 않았으므로 통과가 아님, 본문에 이유를 적을 것"
    echo "[local-ci] ⚠️ SG_SKIP_TESTS=1 — 코드 시험을 돌리지 않았습니다."
  else
    out="$(mktemp)"
    bash scripts/run_code_tests.sh 2>&1 | tee "$out"
    rc=${PIPESTATUS[0]}
    if [ "$rc" -ne 0 ]; then fail=1; tests="❌ 실패"; else
      tests="$(grep -E '[0-9]+ passed' "$out" | tail -1 | sed -E 's/^[^0-9]*//; s/ in [0-9.]+s.*$//')"
      if [ -z "$tests" ]; then fail=1; tests="❌ 통과 건수를 확인하지 못함(통과로 보지 않음)"; fi       # 건수가 없으면 시험이 돌았다는 증거가 없다
    fi
    rm -f "$out"
  fi
fi

echo
if [ $docs_fail -eq 0 ]; then verdict="✅ 통과"; else verdict="❌ 실패"; fi
echo "PR 본문에 붙일 한 줄:"
echo "로컬 검증 $(date '+%Y-%m-%d %H:%M') · $branch @ $sha$dirty · 문서 검사(비밀값·링크) $verdict · 코드 시험 $tests"
[ $fail -ne 0 ] && exit 1
[ $skipped -ne 0 ] && exit 2        # 2 = 전체 검증이 아님(시험 건너뜀)
exit 0
