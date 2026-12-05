#!/usr/bin/env bash
# 비밀값·위험한 파일 이름 검사. 패턴 기반이라 전부를 잡지는 못한다(사람이 한 번 더 확인).
# 사용: bash scripts/check_secrets.sh                    → 추적 중인 파일 전체(인덱스와 HEAD의 내용 — CI·local_ci)
#       bash scripts/check_secrets.sh --staged           → 스테이징된 변경만(인덱스의 내용 — pre-commit 훅)
#       bash scripts/check_secrets.sh --from-push-stdin  → pre-push 훅이 stdin으로 주는 「<로컬 ref> <로컬 sha> <원격 ref> <원격 sha>」를 읽어
#                                                          **원격에 새로 올라가는 모든 커밋**이 추가·수정한 파일을 검사한다(마지막 커밋에서 지웠어도 이력에 남으므로).
#                                                          올라가는 범위를 계산하지 못하면 막는다. 줄이 없으면 기본 검사(인덱스·HEAD)를 한다.
# 검사하는 것은 **커밋·푸시에 실제로 들어가는 내용**(git이 가진 사본)이다. 작업 폴더만 바꾼 내용은 보지 않는다.
# 걸린 줄은 「파일:줄 [규칙 이름]」으로만 출력하고 **원문은 출력하지 않는다**(출력이 CI 로그에 남으므로 — docs/01_canonical/보안.md 공개 전환 점검의 Actions 로그 칸).
set -u -o pipefail
# 검사 준비·검색이 실패하면 「걸린 것 없음」으로 끝내지 않고 막는다(종료 코드 1) — 이 검사가 push 전 유일한 방어선일 수 있다
die() { echo "[비밀값 검사] $1 — 검사하지 못해 막습니다" >&2; exit 1; }
top=$(git rev-parse --show-toplevel) && cd "$top" || die "저장소 최상위 폴더를 찾지 못했습니다"
# 검색 결과를 파일에 받는다. 결과 파일을 열지 못하면 bash가 1을 돌려줘 git grep의 「없음(1)」과 섞이므로,
# 결과는 별도 프로세스(cat)로 받아 검색 종료 코드와 쓰기 종료 코드를 따로 본다. 검색 종료 코드는 $rc에 남긴다(0 걸림 · 1 없음).
search_to() { local file=$1; shift; "$@" 2>/dev/null | cat > "$file"; local st=("${PIPESTATUS[@]}"); rc=${st[0]}
  [ "${st[1]}" -eq 0 ] && [ -f "$file" ] && [ -r "$file" ] || die "검색 결과를 쓰지 못했습니다($file)"; [ "$rc" -le 1 ] || die "git grep이 실패했습니다(종료 코드 $rc)"; }
readable() { local x; for x in "$@"; do [ -f "$x" ] && [ -r "$x" ] || die "검사 중간 파일을 읽지 못했습니다($x)"; done; }   # 반복문 입력(< 파일)을 열지 못하면 반복이 조용히 건너뛰어지므로 먼저 확인
gitq() { git -c core.quotePath=false -c color.grep=never "$@"; }   # 한글·특수 문자 이름을 따옴표로 감싸지 않게(감싸면 그 파일을 건너뛰었다)
zero="0000000000000000000000000000000000000000"
mode="all"
case "${1:-}" in --staged) mode="staged" ;; --from-push-stdin) mode="push" ;; esac
fail=0
# 검사할 (출처, 그 출처에서 볼 파일 목록) — 출처는 --cached(인덱스)·HEAD·커밋 SHA. 출처는 $tmp/sources에 줄마다, 파일 목록은 $tmp/files.<번호>
tmp=$(mktemp -d) && [ -n "$tmp" ] && [ -d "$tmp" ] || die "임시 디렉터리를 만들지 못했습니다"
trap 'rm -rf "$tmp"' EXIT
n=0
next_target() { n=$((n+1)); printf '%s\n' "$1" >> "$tmp/sources" || die "대상 목록을 쓰지 못했습니다"; out="$tmp/files.$n"; }   # 바깥 셸에서 부른다(파이프 뒤에서 부르면 번호가 늘지 않는다)
if [ "$mode" = "push" ]; then
  seen=0
  while read -r lref lsha rref rsha; do
    [ -z "${lsha:-}" ] && continue
    seen=1
    [ "$lsha" = "$zero" ] && continue                                              # 원격 브랜치 삭제 — 올라가는 내용이 없다
    if [ -n "${rsha:-}" ] && [ "$rsha" != "$zero" ] && git cat-file -e "${rsha}^{commit}" 2>/dev/null; then
      commits=$(git rev-list "$rsha..$lsha" 2>/dev/null) || { echo "[비밀값 검사] 올라가는 범위($rsha..$lsha)를 계산하지 못해 막습니다" >&2; exit 1; }
    else
      commits=$(git rev-list "$lsha" --not --remotes 2>/dev/null) || { echo "[비밀값 검사] 올라가는 범위($lsha)를 계산하지 못해 막습니다" >&2; exit 1; }   # 새 브랜치·원격 커밋이 로컬에 없음 → 어느 원격에도 없는 커밋 전부
    fi
    for c in $commits; do
      if git rev-parse -q --verify "${c}^1" >/dev/null; then
        next_target "$c"; gitq diff --name-only -z --diff-filter=ACMRT "${c}^1" "$c" | tr '\0' '\n' > "$out" || { echo "[비밀값 검사] 커밋 $c의 변경 파일을 구하지 못해 막습니다" >&2; exit 1; }   # 첫 부모 대비 추가·수정한 파일(병합의 충돌 해결 포함)
      else
        next_target "$c"; gitq ls-tree -r --name-only -z "$c" | tr '\0' '\n' > "$out" || { echo "[비밀값 검사] 커밋 $c의 파일을 구하지 못해 막습니다" >&2; exit 1; }   # 첫 커밋은 전부
      fi
    done
  done
  [ "$seen" = "0" ] && mode="all"                                                  # 줄이 없으면(수동 실행 등) 기본 검사
fi
if [ "$mode" = "staged" ]; then
  next_target "--cached"; gitq diff --cached --name-only --diff-filter=ACM -z | tr '\0' '\n' > "$out" || die "스테이징된 파일 목록을 만들지 못했습니다"
elif [ "$mode" = "all" ]; then
  next_target "--cached"; gitq ls-files -z | tr '\0' '\n' > "$out" || die "추적 중인 파일 목록을 만들지 못했습니다"
  if git rev-parse -q --verify HEAD >/dev/null; then next_target "HEAD"; gitq ls-tree -r --name-only -z HEAD | tr '\0' '\n' > "$out" || die "HEAD 파일 목록을 만들지 못했습니다"; fi   # 지운 것을 스테이징만 해도 올라가는 커밋에는 남아 있다
fi
[ -s "$tmp/sources" ] || exit 0
# 파일 이름
cat "$tmp"/files.* > "$tmp/names" || die "파일 이름 목록을 읽지 못했습니다"
bad_names=$(grep -E '(^|/)(\.env(\..*)?|.*\.pem|.*credentials.*\.json|.*accessKeys.*\.csv|id_rsa|serviceAccountKey.*|client_secret.*|[^/]*l2_env\.sh[^/]*)$' "$tmp/names" | sort -u); rc=$?
[ "$rc" -le 1 ] || die "위험한 파일 이름을 검사하지 못했습니다"                 # grep 1 = 해당 없음
if [ -n "$bad_names" ]; then echo "[위험한 파일 이름]"; echo "$bad_names"; fail=1; fi
# 내용 패턴 — 규칙 이름과 정규식. 실행 중 문자열 가림(감사 기록·Discord·LLM 전송)은 code/server_guard/src/server_guard/secret_values.py가 같은 종류를 본다.
# github-token: gh + p(개인)·o(OAuth)·u(사용자-서버)·s(서버-서버)·r(갱신) 토큰.
# discord-bot-token: 23~30자 . 6~7자 . 27자 이상(secret_values의 공용 정의와 같은 범위). discord-webhook: 웹훅 URL(뒤의 토큰만 알면 누구나 그 채널에 보낼 수 있다). 주소 앞부분은 대소문자를 가리지 않고 끝 점·포트·API 버전 칸도 본다.
# aws-account-in-arn·openai-project-id는 키가 아닌 식별자지만 공개 저장소에 남기지 않으므로 똑같이 막는다(아래에서 자리 표시·낱말은 지우고 다시 본다).
rules='aws-access-key	(AKIA|ASIA)[0-9A-Z]{16}
openai-style-key	(^|[^A-Za-z0-9])sk-[A-Za-z0-9_-]{20,}
github-token	gh[pousr]_[A-Za-z0-9]{30,}
github-pat	github_pat_[A-Za-z0-9_]{20,}
slack-token	xox[baprs]-[A-Za-z0-9-]{10,}
private-key	-----BEGIN [A-Z ]*PRIVATE KEY-----
google-api-key	AIza[0-9A-Za-z_-]{30,}
discord-bot-token	[A-Za-z0-9_-]{23,30}\.[A-Za-z0-9_-]{6,7}\.[A-Za-z0-9_-]{27,}
discord-webhook	[Dd][Ii][Ss][Cc][Oo][Rr][Dd]([Aa][Pp][Pp])?\.[Cc][Oo][Mm]\.?(:[0-9]+)?/[Aa][Pp][Ii](/[Vv][0-9]+)?/[Ww][Ee][Bb][Hh][Oo][Oo][Kk][Ss]/[0-9]{15,}/[A-Za-z0-9_-]{40,}
aws-account-in-arn	arn:aws[a-z-]*:[a-z0-9-]*:[a-z0-9-]*:[0-9]{12}:
openai-project-id	proj_[A-Za-z0-9]{10,}'
printf '%s\n' "$rules" > "$tmp/rules" || die "규칙 목록을 쓰지 못했습니다"     # 반복에 here-string(<<<)을 쓰지 않는다 — bash가 그 임시 파일을 못 만들면 조용히 건너뛴다
pattern=$(cut -f2 "$tmp/rules" | paste -sd'|' -) && [ -n "$pattern" ] || die "규칙을 합치지 못했습니다"   # 모든 규칙을 합친 것 — 먼저 걸린 파일만 찾고, 그 파일만 규칙별로 다시 본다(속도)
i=0
: > "$tmp/hits" || die "결과 파일을 쓰지 못했습니다"
readable "$tmp/sources" "$tmp/rules" "$tmp/hits"
while IFS= read -r src; do                                                       # 바깥 셸에서 돈다(검색 실패를 여기서 잡는다)
  i=$((i+1)); list="$tmp/files.$i"
  [ -s "$list" ] || continue
  search_to "$tmp/hit" gitq grep -I -l -z -E -e "$pattern" "$src" --
  while IFS= read -r -d '' f; do
    [ "$src" = "--cached" ] || f=${f#"$src":}                                   # 트리 검색 결과의 「출처:」 접두어를 뗀다
    grep -Fxq -- "$f" "$list"; rc=$?                                            # 그 출처에서 볼 파일만(1 = 아님, 2 이상 = 오류)
    [ "$rc" -le 1 ] || die "검사 대상 목록을 읽지 못했습니다"
    [ "$rc" -eq 0 ] || continue
    while IFS=$'\t' read -r name re; do
      search_to "$tmp/lines" gitq grep -I -h -n -E -e "$re" "$src" -- ":(literal)$f"
      if [ "$name" = "aws-account-in-arn" ]; then                                  # 자리 표시 번호(123456789012·999999999999·000000000000)의 ARN은 지우고 다시 본다
        sed -E 's/:(123456789012|999999999999|000000000000):/:placeholder:/g' "$tmp/lines" | cat > "$tmp/real"; st=("${PIPESTATUS[@]}")
        [ "${st[0]}" -eq 0 ] && [ "${st[1]}" -eq 0 ] && [ -f "$tmp/real" ] && [ -r "$tmp/real" ] || die "계정 번호 검사 중간 파일을 만들지 못했습니다"
        search_to "$tmp/lines" grep -E -e "$re" "$tmp/real"
      fi
      if [ "$name" = "openai-project-id" ]; then                                   # proj_ 뒤가 영어 소문자 낱말뿐인 식별자(변수 이름 등)는 지우고 다시 본다 — 실제 ID는 대소문자·숫자가 섞인다. 가린 표기 proj_<PROJ>는 처음부터 안 걸린다
        sed -E 's/proj_[a-z]+([^A-Za-z0-9]|$)/proj_word\1/g' "$tmp/lines" | cat > "$tmp/real"; st=("${PIPESTATUS[@]}")
        [ "${st[0]}" -eq 0 ] && [ "${st[1]}" -eq 0 ] && [ -f "$tmp/real" ] && [ -r "$tmp/real" ] || die "프로젝트 ID 검사 중간 파일을 만들지 못했습니다"
        search_to "$tmp/lines" grep -E -e "$re" "$tmp/real"
      fi
      cut -d: -f1 "$tmp/lines" | while read -r ln; do printf '%s:%s [%s]\n' "$f" "$ln" "$name"; done >> "$tmp/hits" \
        || die "검출 결과를 쓰지 못했습니다"                                      # 줄 번호만 남긴다(원문 버림)
    done < "$tmp/rules"
  done < "$tmp/hit"
done < "$tmp/sources"
hits=$(sort -u "$tmp/hits") || die "결과를 정리하지 못했습니다"
if [ -n "$hits" ]; then echo "[비밀값 의심 패턴]"; echo "$hits"; fail=1; fi
if [ "$fail" -eq 0 ]; then echo "비밀값 검사 통과(패턴 기반, 완전하지 않음)"; fi
exit "$fail"
