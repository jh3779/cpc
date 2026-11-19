#!/usr/bin/env bash
# 비밀값·위험한 파일 이름 검사. 패턴 기반이라 전부를 잡지는 못한다(사람이 한 번 더 확인).
# 사용: bash scripts/check_secrets.sh            → 추적 중인 파일 전체
#       bash scripts/check_secrets.sh --staged   → 스테이징된 변경만(pre-commit 훅)
set -u
cd "$(git rev-parse --show-toplevel)"
if [ "${1:-}" = "--staged" ]; then
  files=$(git diff --cached --name-only --diff-filter=ACM)
else
  files=$(git ls-files)
fi
[ -z "$files" ] && exit 0
fail=0
# 파일 이름
bad_names=$(echo "$files" | grep -E '(^|/)(\.env(\..*)?|.*\.pem|.*credentials.*\.json|.*accessKeys.*\.csv|id_rsa|serviceAccountKey.*|client_secret.*)$' || true)
if [ -n "$bad_names" ]; then echo "[위험한 파일 이름]"; echo "$bad_names"; fail=1; fi
# 내용 패턴
pattern='(AKIA|ASIA)[0-9A-Z]{16}|(^|[^A-Za-z0-9])sk-[A-Za-z0-9_-]{20,}|ghp_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{20,}|xox[baprs]-[A-Za-z0-9-]{10,}|-----BEGIN [A-Z ]*PRIVATE KEY-----|AIza[0-9A-Za-z_-]{30,}'
hits=$(echo "$files" | while read -r f; do [ -f "$f" ] && grep -InE "$pattern" "$f" 2>/dev/null | sed "s|^|$f:|" | cut -c1-160; done)
if [ -n "$hits" ]; then echo "[비밀값 의심 패턴]"; echo "$hits"; fail=1; fi
if [ "$fail" -eq 0 ]; then echo "비밀값 검사 통과(패턴 기반, 완전하지 않음)"; fi
exit "$fail"
