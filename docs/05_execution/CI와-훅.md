# 자동 검사(CI)와 내 컴퓨터 검사(훅), 릴리스

> ⚠️ **현재 상태(2026-11-28(토)부터, D-022): GitHub 자동 검사가 꺼져 있습니다.** Actions 사용량 소진으로 `checks`·`pytest`가 필수 검사에서 빠졌고 워크플로 `ci`·`code-tests`도 꺼졌습니다. 그래서 **아래 문서에서 "GitHub가 대신 걸러 준다"·"웹 브라우저로만 작업해도 안전하다"·"①을 건너뛰어도 ②에서 걸린다"고 쓴 곳은 복구 뒤 기준이며, 지금은 맞지 않습니다.** 지금은 **내 컴퓨터 검사(훅)와 PR 본문의 "로컬 검증" 줄이 유일한 방어선**이라 훅을 설치하고(2절) 2-1절 절차를 따라 주세요. 복구되면 이 안내를 지웁니다(D-022의 "함께 되돌릴 문서" 목록).

> **한 줄 요약**: 비밀번호가 실수로 올라가거나 링크가 깨지는 일을 **기계가 대신 걸러 주는 장치**입니다. **(복구 뒤 기준 — 지금은 위 ⚠️ 참고)** 웹 브라우저로만 작업해도 안전합니다. GitHub가 알아서 검사하기 때문에 내 컴퓨터에 아무것도 설치하지 않아도 됩니다.
> 모르는 단어는 [쉬운 용어 사전](../00_project-overview/용어-사전.md).
>
> ⚠️ **현재 임시 운영(2026-11-28(토)~, [결정 기록 D-022](../01_canonical/결정-기록.md))**: GitHub 자동 검사(`checks`·`pytest`)가 **꺼져 있고 병합 필수 검사에서도 빠져 있습니다.** 아래 1절·요약의 "GitHub가 알아서 검사한다"는 **복구 뒤(다음 달 초 ⬜)의 평소 상태**이고, **지금의 실제 상태는 [2-1절](#2-1-github-actions-사용량이-모자랄-때--내-컴퓨터에서-같은-검사-돌리기-임시-운영-2026-11-28토) 한 곳**에만 적습니다.

비유하면 **검문소가 두 곳**입니다.
- **① 우리 집 현관(내 컴퓨터, lefthook)** — 저장·올리기 직전에 가방을 한 번 봅니다. *설치하면 좋지만 필수는 아닙니다.*
- **② 건물 입구(GitHub, CI)** — 제출서(PR)를 낼 때마다 **누구든 자동으로** 검사합니다. *필수 검사이며 팀원은 건너뛸 수 없습니다(저장소 소유자의 관리자 병합만 예외, D-019). **단 2026-11-28(토)부터 사용량 소진으로 임시 해제 중입니다(D-022, 아래 2-1)**.*

두 검문소는 **문서 검사에 같은 도구(`scripts/` 폴더)** 를 쓰기 때문에 그 결과가 같습니다. ①을 건너뛰어도 ②에서 걸립니다(**복구 뒤 기준 — 지금은 ②가 꺼져 있어 걸리지 않습니다**). **코드 시험(`pytest`)은 평소에는 GitHub(②)에서만 돌지만, 임시 운영 동안은 ①의 push 훅이 `code/` 변경이 있을 때 돌립니다(2-1절).** 훅을 설치하지 않았거나 건너뛰면 시험 없이 올라갈 수 있으니 PR 본문의 "로컬 검증" 한 줄로 확인합니다. 직접 돌리려면: `bash scripts/local_ci.sh`.

## 1. 건물 입구 검사(GitHub CI) — 저절로 돌아갑니다
PR을 올리면 1~2분 안에 **검사 두 개**가 돕니다: **`checks`**(문서 검사, 안에서 아래 순서로 검사)와 **`pytest`**(코드 시험, 워크플로 이름 `code-tests`, **모든 PR(초안 제외)**에서 실행, 병합 필수 검사로 지정됨 — D-017, 2026-11-25(수) 21:06 적용 ✅. `checks`·`pytest` 둘 다 ✅여야 병합 가능 — 소유자의 관리자 병합만 예외). PR 화면 맨 아래에 ✅ 또는 ❌로 보입니다.

| 단계 | 무엇을 보나 | 통과 못 하면? | 필수? |
|---|---|---|---|
| 비밀값 검사 | **비밀번호·키처럼 보이는 글자**, AWS ARN 안의 **계정 번호**(자리 표시 번호는 제외, ARN 밖의 번호는 잡지 못함)나 `.env` 같은 위험한 파일이 있는지 | **반영할 수 없음** | ✅ 필수 |
| 링크 검사 | 문서 안의 **링크가 열리는지**(깨진 링크는 실패) | **반영할 수 없음** | ✅ 필수 |
| 연결 안 된 문서 | 어디에서도 링크되지 않은 문서가 있는지 | 노란 **경고만**(반영 가능) | 참고 |
| 필수 문서 | 꼭 있어야 하는 문서(PLAN·README·협업 규칙 등)가 **빠지지 않았는지** | 노란 **경고만**(반영 가능) | 참고 |
| 이름 규칙 | **작업 칸 이름**과 **PR 제목**이 규칙(`종류/…`, `[종류] 요약`)을 따르는지 | 노란 **경고만**(반영 가능) | 참고 |

> 승인이 있어도(GitHub 설정상 필수는 아님 — D-054로 0명, 이전 D-019는 1명. 팀 규칙은 D-104의 Approve 1명) **`checks`가 ✅여야만**(`checks`와 `pytest` **둘 다 ✅여야만**, D-017 — 2026-11-25(수) 21:06 적용) 반영됩니다(필수 두 단계 중 하나라도 실패하면 ❌). 그래서 "비밀번호가 든 수정"이 실수로 원본에 들어갈 일이 없습니다(**단, 소유자가 관리자 병합으로 우회하면 이 검사도 함께 건너뛰므로**, 우회 전에 `checks`·`pytest`의 ✅를 직접 확인합니다). 참고 단계의 **노란 경고**는 PR의 `Summary` 화면(`Annotations`)에서 볼 수 있고 반영을 막지 않습니다.

### ❌ 빨간 X가 떴을 때 (증상 → 해결)
PR 아래 `checks` 오른쪽 **`Details`** 를 눌러 **빨간 X가 붙은 단계**의 로그 끝을 보세요.

| 로그에 나온 말 | 뜻 | 해결 |
|---|---|---|
| `[비밀값 의심 패턴]` | 비밀번호·키처럼 보이는 글자가 있다 | 그 글자를 지우고 다시 저장. **진짜 키였다면 발급받은 곳에서 먼저 삭제**([보안 규칙](../01_canonical/보안.md)) |
| `[위험한 파일 이름]` | `.env`, `*.pem` 같은 파일이 올라갔다 | 그 파일을 PR에서 빼기 |
| `깨진 링크: 파일 → 링크` | 링크가 가리키는 파일이 없다 | 링크 주소(파일 이름·경로)를 고치기. 일부러 둔 것이면 팀원에게 물어보기 |
| `브랜치 이름 규칙 위반` / `PR 제목 규칙 위반` | 이름·제목 형식이 다르다 | 제목을 `[docs] 한 줄 요약` 형태로 고치기(PR 제목 옆 `Edit`). 작업 칸 이름은 다음에 규칙대로 |
| `필수 문서 없음` | 꼭 있어야 할 문서가 지워졌다 | 지운 파일을 되살리기 |

**`pytest`가 ❌일 때**: PR 아래 `pytest` 오른쪽 **`Details`** 에서 실패한 시험 이름과 로그 끝을 봅니다. 내 컴퓨터에서 `cd code/server_guard && PYTHONPATH=src python -m pytest`로 같은 시험을 재현할 수 있습니다(기준선: 330 통과·4 건너뜀(2026-11-26(목)) + 새로 추가된 시험, 4건은 `a2a`·`mcp` 미설치로 건너뜀). **문서만 바꾼 PR에서 실패하면** `main`이 이미 깨져 있거나 일시적인 설치 오류일 수 있으니 한 번 다시 실행(`Re-run jobs`)해 보고, 같으면 PR에 알려 주세요. 5분 안에 끝나지 않으면 자동으로 멈춥니다.

## 2. 우리 집 현관 검사(내 컴퓨터, lefthook) — 선택
터미널을 쓰는 분만 하면 됩니다. 설치하면 **저장하기 전에 먼저 알려 줘서** PR에서 빨간 X를 덜 만납니다.

```bash
# 1) 프로그램 설치(운영체제에 맞는 한 가지, 이미 있으면 생략)
brew install lefthook                 # macOS
winget install evilmartians.lefthook  # Windows (PowerShell)
scoop install lefthook                # Windows (scoop을 쓰는 경우, winget 대신)

# 2) 이 저장소 폴더에서
lefthook install          # 한 번만
lefthook run pre-commit   # 저장하지 않고 검사만 해 보기
```
- **설치 방법의 출처(✅ 2026-11-25(수) 공식 문서에서 확인)**: [Winget](https://lefthook.dev/installation/winget/)·[Scoop](https://lefthook.dev/installation/scoop/) 페이지의 명령과 [설치 안내](https://lefthook.dev/install/)(그 밖의 방법·바이너리 직접 내려받기). 예전에 적어 둔 `lefthook.dev/installation/` 주소는 열리지 않아(404) 바꿨습니다.
- **Windows 주의(⬜ 직접 시험하지 못함)**: 이 저장소의 훅(`lefthook.yml`)은 `bash scripts/...`와 `python3 scripts/...`를 실행합니다. **Git Bash(Git for Windows)나 WSL처럼 `bash`가 있는 터미널**에서 설치·실행하고, `python3` 이름으로 파이썬이 실행되는지 확인하세요. 순수 PowerShell·cmd에는 `bash`가 없을 수 있고 파이썬이 `python`·`py`로만 있는 경우가 많아, 이때는 훅이 오류로 막힐 수 있습니다. 막히면 **설치하지 않아도 됩니다**(선택). GitHub가 PR에서 같은 검사를 다시 하니, 겪은 문제를 이슈나 PR 댓글로 알려 주시면 안내를 고치겠습니다.

| 시점 | 무엇을 확인하나 |
|---|---|
| **저장(commit) 직전** | ① `main`에서 바로 저장하려 하지 않는지, 작업 칸 이름이 규칙인지 ② 비밀번호 모양의 글자 ③ 고친 문서의 링크 |
| **저장 메시지를 쓸 때** | 첫 줄이 비어 있지 않은지, **72자 이하**인지, `WIP`(작업 중)로 시작하지 않는지 |
| **올리기(push) 직전** | 전체 비밀값 검사와 전체 링크 검사, 그리고 **올라가는 ref가 `code/` 아래를 바꿨다면 코드 시험(pytest)** (2026-11-28(토) 추가, 아래 2-1 — 훅은 현재 브랜치가 아니라 **실제로 push되는 ref**를 봅니다. 단 시험은 체크아웃된 코드를 돌리므로 **다른 브랜치를 push하려면 먼저 그 브랜치로 `git switch` 해야 하고, `code/`·`scripts/`·`lefthook.yml`에 저장하지 않은 변경이 있으면 멈춥니다**) |

- 실패하면 **고치는 방법이 화면에 나옵니다.** 의도한 깨진 링크는 `scripts/link-allowlist.txt`에 한 줄(`파일|링크`) 추가합니다. 지금 있는 10개는 학습 저장소 문서를 가리키던 것이라 이미 허용되어 있습니다.
- 급하게 건너뛰기(권장하지 않음): `LEFTHOOK=0 git commit ...` — 어차피 GitHub 검사에서 다시 걸립니다.


### 2-1. GitHub Actions 사용량이 모자랄 때 — 내 컴퓨터에서 같은 검사 돌리기 (임시 운영, 2026-11-28(토))
이번 달 GitHub Actions 무료 사용량을 다 쓰면 `checks`·`pytest`가 돌지 않아 PR이 병합 필수 검사에서 멈춥니다. 그동안은 **각자 push 전에 같은 검사를 내 컴퓨터에서** 돌립니다.

**한 번만 준비** (lefthook 설치는 위 2절, 시험용 파이썬은 아래)
```bash
cd code/server_guard && uv sync && cd ../..   # 기준(D-075). uv가 없으면: python3.12 -m venv .venv && source .venv/bin/activate && pip install -r requirements.txt
lefthook install        # 이미 했다면 생략
```
- `code/server_guard/.venv`는 훅이 자동으로 찾습니다(추적하지 않는 폴더). 다른 곳에 만들었다면 `SG_PYTHON=/경로/python`으로 알려 주세요.

**평소에는** 아무것도 안 해도 됩니다. `git push`를 하면 훅이 알아서 돕니다.
- 문서만 바꾼 push → 비밀값·링크 검사만(몇 초)
- `code/` 아래를 바꾼 push → 위에 더해 **코드 시험 전체**(약 1~2분, 실제 AWS·GCP는 부르지 않는 가짜 자격증명으로만)
- 시험이 하나라도 실패하면 push가 멈추고 실패 내용이 화면에 나옵니다.

**PR 올리기 전에 한 번에 확인**(CI와 같은 검사 + PR 본문에 붙일 한 줄):
```bash
bash scripts/local_ci.sh              # 문서 검사 + 코드 시험 전체
bash scripts/local_ci.sh --docs-only  # 문서만 바꿨을 때(빠름)
```
마지막에 나오는 **"로컬 검증 … 코드 시험 N passed" 한 줄을 PR 본문에 붙여 주세요.** 리뷰어는 이 줄이 있는지, 본인 컴퓨터에서 의심되는 부분을 다시 돌려 볼 수 있는지 확인합니다.

**건너뛰어야 한다면**: `SG_SKIP_TESTS=1 git push ...`(코드 시험만 건너뜀). 건너뛴 이유를 PR 본문에 적어 주세요. `SG_SKIP_TESTS=1 bash scripts/local_ci.sh`는 마지막 줄에 **"건너뜀 … 통과가 아님"** 이라고 적고 종료 코드 2를 돌려줍니다(통과로 쓰지 마세요). 시험이 돌았는데 통과 건수를 읽지 못해도 통과로 쓰지 않습니다(종료 코드 1). `LEFTHOOK=0`은 비밀값·링크 검사까지 끄므로 쓰지 마세요.

**알아 둘 점**
- 이 임시 운영 동안은 **자동 검사가 병합을 막아 주지 않습니다.** 사람(작성자·리뷰어)이 위 한 줄과 시험 결과를 확인하는 것이 유일한 방어선입니다.
- 훅은 내 컴퓨터에서만 돕니다. 설치하지 않았거나 `--no-verify`로 건너뛰면 아무도 모릅니다 — PR 본문의 한 줄로 확인합니다.
- **"⚠️ 저장하지 않은 변경이 있음"이 붙은 검증 줄은 무효입니다.** 커밋하지 않은 수정까지 검사한 결과라 올라가는 커밋의 검증이 아닙니다 — 커밋하거나 치운 뒤 다시 실행해 그 줄을 붙입니다.
- **검증 줄은 마지막 push와 묶어서 봅니다.** 병합 직전에 "로컬 검증 … @ <SHA>"의 SHA가 **현재 PR 머리와 같아야** 하고, 승인·검증 뒤에 새 커밋을 push했다면 **검증 줄을 다시 붙이고 승인한 사람에게 다시 봐 달라고** 합니다. (보호 규칙의 `require_last_push_approval`을 켜면 서버가 강제하지만 설정 변경이라 소유자가 정합니다 ⬜.)
- Actions 사용량이 돌아오면(다음 달 초) 아래 복구 절차로 필수 검사를 되돌립니다. 훅은 그대로 둬도 됩니다.

**병합 직전: PR 머리와 본문 검증 줄의 SHA 대조** (Actions 중단 중의 방어선, 이슈 #170 6번 — 재정렬(리베이스·`main` 합치기)로 머리가 바뀔 때마다 본문 SHA가 옛 값으로 남는 일이 PR마다 반복돼 눈으로 대조하던 것을 스크립트로 옮겼습니다)
```bash
bash scripts/check_pr_sha.sh <PR번호>                 # 머리 SHA = 본문 「로컬 검증」 줄의 SHA 인지
bash scripts/check_pr_sha.sh <PR번호> --merge-ready   # 위에 더해 OPEN · 초안 아님 · mergeStateStatus=CLEAN 일 때만 통과(병합 직전 점검)
```
- 읽기 전용입니다(`gh pr view`만 부름 — 본문·댓글·PR을 고치지 않습니다). `gh`가 로그인되어 있어야 합니다. 쓸 `gh`를 바꾸려면 `GH_BIN=/경로/gh`.
- 본문에서 **「로컬 검증」으로 시작하는 줄**(`- [x] `·`- [ ] ` 허용)의 마지막 `@ <SHA 7~40자리>`만 봅니다. 줄이 여럿이면 마지막 줄이 기준이고, 「로컬 검증」으로 시작하지 않는 줄의 `@ SHA`(옛 머리를 언급한 문장 등)는 보지 않습니다.
- 종료 코드: **0** 일치(`--merge-ready`면 병합 가능까지) · **1** 불일치 · 줄 또는 SHA 없음 · 줄에 `이 줄은 무효`/`⚠️ 저장하지 않은 변경이 있음`이 있음 · 병합 불가 · **2** 사용 오류 또는 `gh` 실패(판정 못 함 — 통과로 보지 마세요).
- 실패하면 `❌ … 머리 X ≠ 본문 Y — 본문 「로컬 검증」 줄을 머리 SHA로 갱신하세요`가 나옵니다. 본문을 고치는 것(`gh pr edit` 등)은 사람이 직접 합니다. 이 검사는 **SHA가 같다는 것만** 보며, 그 줄의 검증 내용(건수·통과 여부)과 리뷰 지적 해결 여부는 사람이 따로 확인합니다.
- 시험: `code/server_guard/tests/test_check_pr_sha.py`(가짜 `gh` 사용, 실제 GitHub 호출 없음).

**소유자 전용: 필수 검사 임시 해제와 복구** (보호 규칙 변경은 소유자만. 해제 전 설정은 기록해 둡니다. 결정·범위·복구 책임: [결정 기록 D-022](../01_canonical/결정-기록.md))

각 블록을 **통째로** 붙여 실행합니다(블록 하나가 별도 `bash`로 돌아, 중간에 멈춰도 터미널은 닫히지 않습니다). 대상 저장소는 이름 `jh3779/cpc`로 고정하고(현재 폴더의 원격·옛 이름 `server-guard`에 의존하지 않음, D-077 ④), GitHub가 알려 주는 실제 이름이 다르면 **아무것도 바꾸지 않고** 멈춥니다.
```bash
# 임시 해제 — 사용량을 더 쓰지 않도록 워크플로를 먼저 끄고, 꺼진 것을 확인한 뒤 마지막에 필수 검사 두 개만 뺀다(승인 0명(D-054)·선형 이력·대화 해결 규칙은 유지)
bash -euo pipefail <<'SH'
export GH_HOST=github.com                                          # 다른 GitHub 서버를 가리키는 설정이 있어도 github.com만
REPO=jh3779/cpc
[ "$(gh api "repos/$REPO" --jq .full_name)" = "$REPO" ] || { echo "대상이 ${REPO}가 아니거나 확인하지 못했습니다 — 아무것도 바꾸지 않고 멈춥니다" >&2; exit 1; }
B="$HOME/protection-backup-cpc-$(date +%Y%m%d-%H%M%S).json"
set -o noclobber                                                   # 이미 있는 보관 파일은 덮어쓰지 않는다(있으면 여기서 멈춤)
gh api "repos/$REPO/branches/main/protection" > "$B"             # 해제 전 설정 보관 — 조회에 실패하면 여기서 멈춘다
python3 -c 'import json,sys; c=(json.load(open(sys.argv[1])).get("required_status_checks") or {}).get("contexts"); sys.exit(0 if c else "필수 검사가 이미 없습니다(해제된 상태) — 바꾸지 않고 멈춥니다")' "$B"
for w in ci.yml code-tests.yml; do gh api -X PUT "repos/$REPO/actions/workflows/$w/disable"; done   # 이름으로 찾는 방식과 달리 이미 꺼져 있어도 같은 결과
for w in ci.yml code-tests.yml; do
  [ "$(gh api "repos/$REPO/actions/workflows/$w" --jq .state)" = disabled_manually ] || { echo "${w}가 꺼지지 않았습니다 — 필수 검사는 그대로 두고 멈춥니다" >&2; exit 1; }
done
gh api -X DELETE "repos/$REPO/branches/main/protection/required_status_checks"   # 마지막에 푼다 — 앞에서 멈추면 필수 검사가 걸린 그대로다
echo "해제했습니다. 해제 전 설정: $B"
SH
```
```bash
# 복구 — 필수 검사(checks·pytest)를 먼저 되돌리고 걸린 것을 확인한 뒤 워크플로를 켠다(중간에 멈추면 PR은 필수 검사로 막힌 채다)
bash -euo pipefail <<'SH'
export GH_HOST=github.com
REPO=jh3779/cpc
[ "$(gh api "repos/$REPO" --jq .full_name)" = "$REPO" ] || { echo "대상이 ${REPO}가 아니거나 확인하지 못했습니다 — 아무것도 바꾸지 않고 멈춥니다" >&2; exit 1; }
gh api -X PUT "repos/$REPO/branches/main/protection" --input - <<'JSON'
{"required_status_checks":{"strict":false,"contexts":["checks","pytest"]},"enforce_admins":false,
 "required_pull_request_reviews":{"required_approving_review_count":0,"dismiss_stale_reviews":false,"require_code_owner_reviews":false,"require_last_push_approval":false},
 "restrictions":null,"required_linear_history":true,"required_conversation_resolution":true,"allow_force_pushes":false,"allow_deletions":false}
JSON
[ "$(gh api "repos/$REPO/branches/main/protection" --jq '.required_status_checks.contexts | sort | join(",")')" = "checks,pytest" ] || { echo "필수 검사가 checks·pytest로 걸리지 않았습니다 — 워크플로는 켜지 않고 멈춥니다" >&2; exit 1; }
for w in ci.yml code-tests.yml; do gh api -X PUT "repos/$REPO/actions/workflows/$w/enable"; done    # 이미 켜져 있어도 같은 결과
gh api "repos/$REPO/branches/main/protection" --jq '{contexts: .required_status_checks.contexts, approvals: .required_pull_request_reviews.required_approving_review_count}'
SH
```
- 위 복구 값은 2026-11-28(토) 해제 직전 설정(필수 검사 `checks`·`pytest`, `strict=false`, 승인 1명 → **복구 값은 2026-11-30(월) D-054의 0명**, 관리자 우회 가능(`enforce_admins=false`), 선형 이력, 대화 해결 필수)을 옮긴 것이며 **승인 수만 현재 값(0명)으로 바꿨습니다**(1로 두면 복구하면서 D-054가 되돌려집니다). 복구 블록의 마지막 줄이 `contexts`에 `checks`·`pytest`, `approvals`에 `0`을 보여 주는지 확인하세요.
- 해제 블록은 해제 전 설정을 `~/protection-backup-cpc-<시각>.json`에 **새 파일로** 남긴 뒤에만 해제합니다(조회 실패·필수 검사가 이미 없음·같은 이름의 파일이 이미 있음이면 바꾸지 않고 멈춤).
- **어느 호출에서 실패해도 PR은 필수 검사로 막힌 채 멈추거나 아무것도 바뀌지 않게** 순서를 정했습니다: 해제는 워크플로를 끄고 꺼진 것을 다시 조회한 뒤 마지막에 필수 검사를 풀고, 복구는 필수 검사를 먼저 걸고 확인한 뒤 워크플로를 켭니다. 모든 호출은 `GH_HOST=github.com`으로 고정합니다. 두 블록은 시험 `code/server_guard/tests/test_ci_hooks_protection_procedure.py`가 이 문서에서 그대로 꺼내 가짜 `gh`로 실행해 고정합니다(실제 GitHub 호출 없음).

## 3. 릴리스(문서 스냅샷 남기기)
이 저장소의 "완성품"은 **기획서와 근거 문서 묶음**입니다. 필요한 시점에 **그 순간의 모습을 도장 찍어 보관**합니다.

```bash
git switch main && git pull --ff-only
git tag -a v1.0.0 -m "첫 배포본" && git push origin v1.0.0
```
태그(이름표)를 올리면 GitHub가 비밀값을 한 번 더 검사하고, `PLAN.md`·`README.md`·`CONTRIBUTING.md`·`docs/`·`evidence/` 묶음 파일과 변경 요약으로 **릴리스**를 만듭니다. 저장소가 비공개라 **팀원만** 볼 수 있습니다. 웹사이트로 공개 배포하지는 않습니다(비공개 내용을 밖으로 내보내지 않기 위해).
권장 이름표: **`v1.0.0` 첫 배포본 · `v1.1.0` 다음 판**. 터미널이 어려우면 소유자에게 요청하세요.

## 4. 도구 버전 자동 업데이트
`dependabot`이 **한 달에 한 번**(검사 실행을 아끼려고 느슨하게) GitHub 검사 도구의 새 버전을 알려 주는 제출서(`[chore]`)를 올립니다. 검사가 ✅면 반영하면 됩니다. **⚠️ 2026-11-29(일)부터 이 GitHub Actions 버전 업데이트를 임시로 꺼 두었습니다(D-024, `.github/dependabot.yml` 제거 — Actions 사용량 소진 기간, 보안 업데이트 설정은 별도). 되돌리는 방법은 결정 기록 D-024에 있습니다.**

**외부 액션은 태그가 아니라 40자리 커밋 해시로 고정합니다**(D-070 보안-5, 2026-12-02(수)). `uses: actions/checkout@<해시>  # v7.0.1`처럼 같은 줄 주석에 정식 버전을 남기고, 태그는 액션 저장소 쪽에서 다른 커밋으로 옮겨질 수 있어 쓰지 않습니다(`contents: write` 권한이 있는 릴리스 워크플로가 특히 그렇습니다). 이 규칙은 `tests/test_workflow_action_pins.py`가 지킵니다. **버전을 올릴 때**: 새 정식 릴리스 태그가 가리키는 커밋 해시를 조회해(`gh api repos/<소유자>/<저장소>/git/ref/tags/<태그>`, 주석 태그면 한 번 더 따라가서) 해시와 주석을 **함께** 바꿉니다. dependabot을 다시 켜면 해시와 주석을 같이 올리는 제출서를 만든다고 알려져 있으나, 이 저장소에서는 꺼 둔 상태라 확인하지 못했습니다 ⬜.

## 4-1. 비용(요금) — 얼마나 드나요?
GitHub Actions는 **비공개 저장소에서 달마다 무료 사용량**이 있고(저장소 주인이 Pro이면 월 **3,000분**, 리눅스 기준), 넘기면 요금이 붙습니다. 우리 설정은 이 사용량을 **거의 쓰지 않게** 짰습니다.

| 절약 방법 | 효과 |
|---|---|
| **검사를 작업 1개(`checks`)로 합침** | GitHub는 작업마다 **1분 단위로 올림 청구**합니다. 4개로 나누면 실행 1회에 약 4분, 1개면 **약 1분**(문서 검사 기준, 코드 시험 `pytest`는 별도 작업 1개로 약 1분 더 듭니다 — D-017) |
| **`checks`는 PR에서만 실행**(`main`에 병합된 뒤에는 다시 돌리지 않음, 코드 시험 `pytest`는 `main`에서 `code/**`가 바뀐 push에서도 돎) | 병합된 내용은 PR에서 이미 검사됨 → 병합마다 1분씩 아낌 |
| **같은 PR에 새로 올리면 이전 실행 취소** | 연달아 고쳐 올려도 마지막 한 번만 돔 |
| **초안(Draft) PR은 건너뜀**(`checks`와 `pytest` 모두) | 작업 중인 PR은 검사하지 않고, "리뷰 준비"로 바꾸면 그때 돕니다 |
| **제한 시간**(`checks` 3분, `pytest` 5분, 릴리스 5분) | 멈춰 버린 실행이 분을 계속 쓰는 일 방지 |
| **dependabot 월 1회**(GitHub Actions 버전 업데이트, ⚠️ D-024로 2026-11-29(일)부터 임시 중단) | 도구 업데이트 PR이 검사를 돌리는 횟수를 줄임 |
| **릴리스는 태그를 올릴 때만** | 평소엔 0분 |

**대략 계산**: 문서 검사(`checks`)만 있을 때는 PR 한 번에 고쳐 올리기를 3번 한다고 쳐도 약 3분, 한 달에 PR이 50개여도 **150분 정도**(무료 3,000분의 5%)였습니다. **코드 시험(`pytest`)이 초안이 아닌 모든 PR에서 돌게 된 뒤(D-017)** 에는 한 번에 약 2분(`checks` 약 1분 + `pytest` 약 1분, 최근 `code-tests` 실행 3건이 모두 약 1분 ✅), 3번 고쳐 올리면 약 6분, **한 달에 PR이 50개면 약 300분(무료 3,000분의 10%)** 으로 이전 추산의 두 배입니다. 새 push가 오면 같은 PR의 이전 실행은 취소되고, 문서 위주 저장소라 `checks` 한 번은 10~15초입니다. (50개·3번은 가정한 값이고 실제 PR 수는 모릅니다 ⬜)
**안전장치(저장소 주인이 한 번 설정 권장)**: GitHub `Settings → Billing and plans → Budgets and alerts`에서 **Actions 지출 한도를 $0**으로 두면, 무료 사용량을 다 써도 **요금이 나가지 않고 검사만 멈춥니다**. (내 컴퓨터 훅 `lefthook`은 GitHub 요금과 무관합니다.)

## 5. 이 설정을 바꾸고 싶다면
`chore/` 작업 칸으로 제출서를 냅니다. **필수 검사 목록을 바꾸는 것**은 잠금 규칙 변경이므로 `decision/`로 올려 [결정 기록](../01_canonical/결정-기록.md)에 남기고, 저장소 주인이 설정을 바꿉니다.
