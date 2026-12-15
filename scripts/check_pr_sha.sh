#!/usr/bin/env bash
# PR 머리(HEAD) SHA와 PR 본문 「로컬 검증」 줄의 SHA가 같은지 **읽기 전용**으로 검사한다(이슈 #170 겪은 문제 6번).
# GitHub Actions가 꺼진 임시 운영(D-022)에서는 이 대조가 병합 전 방어선의 하나인데, 재정렬(리베이스·main 합치기)로 머리가 바뀌면 본문 SHA가 옛 값으로 남는 일이 PR마다 반복됐다.
# 게시·수정은 하지 않는다(gh pr view 로 읽기만 한다. `--require-ci`일 때만 커밋의 check-runs를 `gh api`로 **읽는다**).
#
# 사용: bash scripts/check_pr_sha.sh <PR번호>                 → 머리 SHA = 본문 「로컬 검증」 줄의 SHA 인지
#       bash scripts/check_pr_sha.sh <PR번호> --merge-ready   → 위에 더해 OPEN · 초안 아님 · mergeStateStatus=CLEAN 일 때만 통과(병합 직전 점검용)
#       bash scripts/check_pr_sha.sh <PR번호> --require-ci    → 위에 더해 **현재 머리 SHA에서 `ci.yml`이 만든 `verify` 실행이 성공했을 때만** 통과(D-116, CI를 필수 검사로 걸지 않는 대신 병합 전에 확인)
#                                                              `--merge-ready`와 함께 쓸 수 있다. `verify`가 여러 번 있으면 가장 최근에 시작한 실행이 기준이다. 인정하는 것은 워크플로 `ci.yml`이 이 머리 SHA로 만든 실행의 `verify`뿐이고(다른 워크플로의 같은 이름은 제외), 건너뜀은 실행 없음으로 본다.
# 환경: GH_BIN=/경로/gh   쓸 gh 실행 파일(기본: PATH의 gh). 시험에서 가짜 gh를 쓰려는 용도다.
# 기준: 본문에서 「로컬 검증」으로 시작하는 줄(앞의 `- [x] `·`- [ ] ` 허용)의 **마지막 `@ <16진수 7~40자리>`** 를 본문 SHA로 본다.
#       그런 줄이 여럿이면 **마지막 줄**이 기준이고(그 줄에 SHA가 없으면 앞 줄로 대신하지 않고 실패한다), 「로컬 검증」으로 시작하지 않는 줄의 `@ SHA`(예: 옛 머리를 언급한 문장)는 보지 않는다. CRLF 본문도 된다.
#       그 줄에 `이 줄은 무효` 또는 `⚠️ 저장하지 않은 변경이 있음`이 들어 있으면(scripts/local_ci.sh가 커밋하지 않은 변경이 있을 때 붙이는 문구) 무효로 보고 실패한다.
# 종료 코드: 0 일치(--merge-ready면 병합 가능까지) · 1 불일치·줄 없음·SHA 없음·무효·병합 불가 · 2 사용 오류 또는 gh 실패
set -u
GH="${GH_BIN:-gh}"

usage() {
  echo "사용: bash scripts/check_pr_sha.sh <PR번호> [--merge-ready] [--require-ci]" >&2
  echo "  PR 머리 SHA와 PR 본문 「로컬 검증」 줄의 SHA가 같은지 읽기 전용으로 검사합니다(--merge-ready: OPEN·초안 아님·CLEAN까지, --require-ci: 머리 SHA에서 ci.yml이 만든 verify의 성공까지)." >&2
  exit 2
}

pr=""
merge_ready=0
require_ci=0
for arg in "$@"; do
  case "$arg" in
    --merge-ready) merge_ready=1 ;;
    --require-ci) require_ci=1 ;;
    -h|--help) usage ;;
    -*) echo "[pr-sha] 알 수 없는 옵션: $arg" >&2; usage ;;
    *) [ -n "$pr" ] && { echo "[pr-sha] PR 번호는 하나만 받습니다: $pr, $arg" >&2; usage; }; pr="${arg#\#}" ;;
  esac
done
[ -z "$pr" ] && usage
case "$pr" in *[!0-9]*) echo "[pr-sha] PR 번호는 숫자여야 합니다: $pr" >&2; usage ;; esac

if ! command -v "$GH" >/dev/null 2>&1 && [ ! -x "$GH" ]; then
  echo "[pr-sha] gh 를 찾지 못했습니다($GH). GitHub CLI를 설치하거나 GH_BIN=/경로/gh 로 알려 주세요." >&2
  exit 2
fi
if ! command -v python3 >/dev/null 2>&1; then
  echo "[pr-sha] python3 가 필요합니다(gh의 JSON 응답을 읽는 데 씁니다)." >&2
  exit 2
fi

err="$(mktemp)"
json="$("$GH" pr view "$pr" --json headRefOid,body,state,isDraft,mergeStateStatus 2>"$err")"
rc=$?
if [ $rc -ne 0 ]; then
  echo "[pr-sha] ❌ gh pr view $pr 가 실패했습니다(종료 코드 $rc): $(head -c 300 "$err" | tr '\n' ' ')" >&2
  rm -f "$err"
  exit 2
fi
rm -f "$err"

# JSON 한 필드를 문자열로 꺼낸다(불리언은 true/false, 없으면 빈 문자열). JSON이 아니면 실패한다.
field() {
  printf '%s' "$json" | python3 -I -c '
import json, sys
v = json.load(sys.stdin).get(sys.argv[1])
print("" if v is None else (str(v).lower() if isinstance(v, bool) else v))' "$1"
}
head_full="$(field headRefOid)" || { echo "[pr-sha] ❌ gh 응답을 JSON으로 읽지 못했습니다." >&2; exit 2; }
state="$(field state)"
draft="$(field isDraft)"
merge_state="$(field mergeStateStatus)"
body="$(field body | tr -d '\r')"             # CRLF 본문이면 줄 끝의 \r 을 지운다
head_full="$(printf '%s' "$head_full" | tr 'A-F' 'a-f')"
if ! printf '%s' "$head_full" | grep -Eq '^[0-9a-f]{40}$'; then
  echo "[pr-sha] ❌ gh 응답의 headRefOid 를 읽지 못했습니다: '$head_full'" >&2
  exit 2
fi
head7="${head_full:0:7}"

reasons=()          # 실패 이유(여럿일 수 있다)
summary=""          # 한 줄 요약
body_sha=""

# 「로컬 검증」으로 시작하는 줄 가운데 **마지막 줄**이 기준이다(SHA가 없는 줄도 센다 — 마지막 줄에 SHA가 없으면 앞 줄로 대신하지 않고 실패한다). 그 줄의 마지막 `@ <hex 7~40>` 가 본문 SHA다.
sha_of_line() { printf '%s\n' "$1" | sed -nE 's/.*@ ([0-9A-Fa-f]{7,40})([^0-9A-Za-z].*)?$/\1/p'; }
all_lines="$(printf '%s\n' "$body" | grep -E '^[[:space:]]*([-*][[:space:]]+\[[ xX]\][[:space:]]+)?로컬 검증' || true)"
line=""
others=()
while IFS= read -r l; do
  [ -z "$l" ] && continue
  if [ -n "$line" ]; then            # 앞 줄의 SHA는 낡은 값 경고에만 쓴다
    prev_sha="$(sha_of_line "$line")"
    [ -n "$prev_sha" ] && others+=("$(printf '%s' "$prev_sha" | tr 'A-F' 'a-f')")
  fi
  line="$l"
done <<< "$all_lines"
line_sha=""
[ -n "$line" ] && line_sha="$(sha_of_line "$line")"

if [ -z "$all_lines" ]; then
  summary="❌ #$pr 본문에 「로컬 검증」으로 시작하는 줄이 없습니다 — bash scripts/local_ci.sh 가 낸 「로컬 검증 …」 줄을 본문에 붙이세요"
  reasons+=("로컬 검증 줄 없음")
elif [ -z "$line_sha" ]; then
  summary="❌ #$pr 본문의 마지막 「로컬 검증」 줄에 \`@ <SHA>\`(7~40자리 16진수)가 없습니다 — local_ci.sh 가 낸 줄 그대로 붙이세요"
  reasons+=("로컬 검증 줄에 SHA 없음")
elif printf '%s' "$line" | grep -Eq '이 줄은 무효|⚠️ 저장하지 않은 변경이 있음'; then
  summary="❌ #$pr 본문 「로컬 검증」 줄이 무효입니다(저장하지 않은 변경이 있었음) — 커밋 뒤 bash scripts/local_ci.sh 를 다시 돌려 줄을 갱신하세요"
  reasons+=("로컬 검증 줄 무효(저장하지 않은 변경)")
else
  body_sha="$(printf '%s' "$line_sha" | tr 'A-F' 'a-f')"
  case "$head_full" in
    "$body_sha"*) summary="✅ #$pr 머리 $head7 = 본문 $body_sha" ;;
    *) summary="❌ #$pr 머리 $head7 ≠ 본문 $body_sha — 본문 「로컬 검증」 줄을 머리 SHA로 갱신하세요"
       reasons+=("머리 SHA와 본문 SHA 불일치") ;;
  esac
  # 같은 본문의 다른 「로컬 검증」 줄(예: 체크박스 줄)이 옛 SHA로 남았는지 알려 준다(판정에는 쓰지 않는다).
  for o in "${others[@]+"${others[@]}"}"; do
    case "$head_full" in "$o"*) ;; *) echo "[pr-sha] ⚠️ 같은 본문의 다른 「로컬 검증」 줄에 옛 SHA $o 가 남아 있습니다(판정은 마지막 줄 기준)." ;; esac
  done
fi

if [ $merge_ready -eq 1 ]; then
  [ "$state" != "OPEN" ] && reasons+=("state=$state (OPEN 아님)")
  [ "$draft" != "false" ] && reasons+=("초안(draft) PR 이거나 확인하지 못함(isDraft=$draft)")
  if [ "$merge_state" != "CLEAN" ]; then
    hint=""; [ "$merge_state" = "UNKNOWN" ] && hint=" — 방금 push했다면 잠시 뒤 다시 확인하세요"
    reasons+=("mergeStateStatus=$merge_state (CLEAN 아님)$hint")
  fi
fi

if [ $require_ci -eq 1 ]; then
  # 읽기만 한다(GET 두 번). ① 워크플로 `ci.yml`이 이 머리 SHA로 만든 실행의 check suite id를 모으고, ② 머리 SHA의 check-runs 중 **그 suite에서 나온** `verify`(GitHub Actions)만 인정한다.
  # 이름·앱만 같은 다른 워크플로의 `verify`는 suite가 달라 인정하지 않는다. 건너뜀(라벨이 달라 작업이 건너뛰어진 실행)은 돈 적이 없는 것으로 보고 무시한다 — 성공 뒤에 다른 라벨이 붙어도 성공이 지워지지 않고, 건너뜀뿐이면 「실행 없음」이다.
  cerr="$(mktemp)"
  wf="$("$GH" api "repos/{owner}/{repo}/actions/workflows/ci.yml/runs?head_sha=$head_full&per_page=100" 2>"$cerr")"
  rc=$?
  if [ $rc -ne 0 ]; then
    echo "[pr-sha] ❌ gh api 워크플로 실행 조회가 실패했습니다(종료 코드 $rc): $(head -c 300 "$cerr" | tr '\n' ' ')" >&2
    rm -f "$cerr"
    exit 2
  fi
  suites="$(printf '%s' "$wf" | python3 -I -c '
import json, sys
d = json.load(sys.stdin)
head = sys.argv[1].lower()
print(" ".join(str(r["check_suite_id"]) for r in d.get("workflow_runs", []) if str(r.get("head_sha", "")).lower() == head and r.get("check_suite_id") is not None))
' "$head_full")" || { echo "[pr-sha] ❌ gh api 워크플로 실행 응답을 JSON으로 읽지 못했습니다." >&2; rm -f "$cerr"; exit 2; }
  runs="$("$GH" api "repos/{owner}/{repo}/commits/$head_full/check-runs?per_page=100" 2>"$cerr")"
  rc=$?
  if [ $rc -ne 0 ]; then
    echo "[pr-sha] ❌ gh api check-runs 조회가 실패했습니다(종료 코드 $rc): $(head -c 300 "$cerr" | tr '\n' ' ')" >&2
    rm -f "$cerr"
    exit 2
  fi
  rm -f "$cerr"
  ci_state="$(printf '%s' "$runs" | python3 -I -c '
import json, sys
d = json.load(sys.stdin)
suites = set(sys.argv[1].split())
mine = [r for r in d.get("check_runs", []) if r.get("name") == "verify" and (r.get("app") or {}).get("slug") == "github-actions" and str((r.get("check_suite") or {}).get("id")) in suites and r.get("conclusion") != "skipped"]
if not mine:
    print("none")
else:
    r = max(mine, key=lambda x: x.get("started_at") or "")
    print("pending" if r.get("status") != "completed" else ("ok" if r.get("conclusion") == "success" else "failed:" + str(r.get("conclusion"))))
' "$suites")" || { echo "[pr-sha] ❌ gh api 응답을 JSON으로 읽지 못했습니다." >&2; exit 2; }
  case "$ci_state" in
    ok) ;;
    none) reasons+=("머리 $head7 에 성공한 CI(verify) 실행이 없습니다 — PR에 review-ready 라벨을 붙이거나 gh workflow run ci.yml --ref <브랜치> 로 돌리세요") ;;
    pending) reasons+=("CI(verify)가 아직 끝나지 않았습니다 — 끝난 뒤 다시 확인하세요") ;;
    failed:*) reasons+=("CI(verify) 결과가 success가 아닙니다(${ci_state#failed:}) — 실패를 고친 뒤 라벨을 다시 붙이세요") ;;
    *) reasons+=("CI(verify) 상태를 읽지 못했습니다($ci_state)") ;;
  esac
fi

if [ ${#reasons[@]} -eq 0 ]; then
  [ $merge_ready -eq 1 ] && summary="$summary · 병합 가능(OPEN · 초안 아님 · CLEAN)"
  [ $require_ci -eq 1 ] && summary="$summary · CI(verify) 성공"
  echo "[pr-sha] $summary"
  exit 0
fi
# 본문 SHA는 맞는데 병합 조건만 걸린 경우에도 ✅ 한 줄 대신 ❌ 요약을 낸다.
case "$summary" in "✅"*) summary="❌ #$pr 머리 $head7 = 본문 $body_sha 이지만 병합 준비가 안 됐습니다" ;; esac
echo "[pr-sha] $summary"
for r in "${reasons[@]}"; do echo "  - $r"; done
exit 1
