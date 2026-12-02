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
# 내용 패턴 — 규칙 이름과 정규식. 걸린 줄은 「파일:줄 [규칙 이름]」으로만 출력하고 **원문은 출력하지 않는다**
# (출력이 CI 로그에 남으므로 비밀값을 다시 퍼뜨리지 않게 — docs/01_canonical/보안.md 공개 전환 점검의 Actions 로그 칸)
rules='aws-access-key	(AKIA|ASIA)[0-9A-Z]{16}
openai-style-key	(^|[^A-Za-z0-9])sk-[A-Za-z0-9_-]{20,}
github-token	ghp_[A-Za-z0-9]{30,}
github-pat	github_pat_[A-Za-z0-9_]{20,}
slack-token	xox[baprs]-[A-Za-z0-9-]{10,}
private-key	-----BEGIN [A-Z ]*PRIVATE KEY-----
google-api-key	AIza[0-9A-Za-z_-]{30,}'
pattern=$(echo "$rules" | cut -f2 | paste -sd'|' -)          # 모든 규칙을 합친 것 — 파일마다 한 번 걸러 내고, 걸린 파일만 규칙별로 다시 본다(속도)
hits=$(echo "$files" | while read -r f; do
  [ -f "$f" ] && grep -IqE -e "$pattern" -- "$f" 2>/dev/null || continue
  echo "$rules" | while IFS="$(printf '\t')" read -r name re; do
    grep -InE -e "$re" -- "$f" 2>/dev/null | cut -d: -f1 | while read -r n; do printf '%s:%s [%s]\n' "$f" "$n" "$name"; done   # 줄 번호만 남긴다(원문 버림)
  done
done)
if [ -n "$hits" ]; then echo "[비밀값 의심 패턴]"; echo "$hits"; fail=1; fi
if [ "$fail" -eq 0 ]; then echo "비밀값 검사 통과(패턴 기반, 완전하지 않음)"; fi
exit "$fail"
