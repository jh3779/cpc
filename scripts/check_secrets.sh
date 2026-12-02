#!/usr/bin/env bash
# 비밀값·위험한 파일 이름 검사. 패턴 기반이라 전부를 잡지는 못한다(사람이 한 번 더 확인).
# 사용: bash scripts/check_secrets.sh            → 추적 중인 파일 전체(인덱스와 HEAD의 내용 — pre-push·CI)
#       bash scripts/check_secrets.sh --staged   → 스테이징된 변경만(인덱스의 내용 — pre-commit 훅)
# 검사하는 것은 **커밋·푸시에 실제로 들어가는 내용**(git이 가진 사본)이다. 작업 폴더만 바꾼 내용은 보지 않는다.
# 걸린 줄은 「파일:줄 [규칙 이름]」으로만 출력하고 **원문은 출력하지 않는다**(출력이 CI 로그에 남으므로 — docs/01_canonical/보안.md 공개 전환 점검의 Actions 로그 칸).
set -u
cd "$(git rev-parse --show-toplevel)"
gitq() { git -c core.quotePath=false -c color.grep=never "$@"; }   # 한글·특수 문자 이름을 따옴표로 감싸지 않게(감싸면 그 파일을 건너뛰었다)
staged=0
[ "${1:-}" = "--staged" ] && staged=1
if [ "$staged" -eq 1 ]; then
  files=$(gitq diff --cached --name-only --diff-filter=ACM -z | tr '\0' '\n')   # -z: 이름을 따옴표로 감싸지 않는다
  sources="--cached"
else
  files=$(gitq ls-files -z | tr '\0' '\n')
  sources="--cached"
  git rev-parse -q --verify HEAD >/dev/null && sources="--cached HEAD"   # 커밋된 내용도 본다(지운 것을 스테이징만 해도 올라가는 커밋에는 남아 있다)
fi
[ -z "$files" ] && exit 0
fail=0
# 파일 이름
bad_names=$(echo "$files" | grep -E '(^|/)(\.env(\..*)?|.*\.pem|.*credentials.*\.json|.*accessKeys.*\.csv|id_rsa|serviceAccountKey.*|client_secret.*)$' || true)
if [ -n "$bad_names" ]; then echo "[위험한 파일 이름]"; echo "$bad_names"; fail=1; fi
# 내용 패턴 — 규칙 이름과 정규식
rules='aws-access-key	(AKIA|ASIA)[0-9A-Z]{16}
openai-style-key	(^|[^A-Za-z0-9])sk-[A-Za-z0-9_-]{20,}
github-token	ghp_[A-Za-z0-9]{30,}
github-pat	github_pat_[A-Za-z0-9_]{20,}
slack-token	xox[baprs]-[A-Za-z0-9-]{10,}
private-key	-----BEGIN [A-Z ]*PRIVATE KEY-----
google-api-key	AIza[0-9A-Za-z_-]{30,}'
pattern=$(echo "$rules" | cut -f2 | paste -sd'|' -)          # 모든 규칙을 합친 것 — 먼저 걸린 파일만 찾고, 그 파일만 규칙별로 다시 본다(속도)
hits=$(for src in $sources; do
  gitq grep -I -l -z -E -e "$pattern" $src -- 2>/dev/null | while IFS= read -r -d '' f; do
    [ "$src" = HEAD ] && f=${f#HEAD:}
    if [ "$staged" -eq 1 ]; then printf '%s\n' "$files" | grep -Fxq -- "$f" || continue; fi   # --staged는 스테이징된 파일만
    echo "$rules" | while IFS=$'\t' read -r name re; do
      gitq grep -I -h -n -E -e "$re" $src -- ":(literal)$f" 2>/dev/null | cut -d: -f1 | while read -r n; do printf '%s:%s [%s]\n' "$f" "$n" "$name"; done   # 줄 번호만 남긴다(원문 버림)
    done
  done
done | sort -u)
if [ -n "$hits" ]; then echo "[비밀값 의심 패턴]"; echo "$hits"; fail=1; fi
if [ "$fail" -eq 0 ]; then echo "비밀값 검사 통과(패턴 기반, 완전하지 않음)"; fi
exit "$fail"
