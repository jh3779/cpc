# Agent Handoff

<!--
  이 문서는 항상 "현재 상태"만 담는다. 과거 세션 기록을 계속 덧붙이지 않는다.
  매 체크포인트마다 아래 섹션 전체를 다시 쓴다(append가 아니라 overwrite).
  지나간 기록이 필요하면 SESSION_LOG.md 또는 git history를 본다.
-->
_갱신: 2026-11-20(금) — 체크포인트 #1 + PR #2 병합 반영_

## Current Objective
**11-24(화) 팀 모임에서 역할 분담을 정할 수 있게 의견을 모으고, 결정되면 문서에 반영한다.** (이슈 #4, 의견 마감 11-23(월))
> ⚠️ 이 목표는 PLAN.md 8절 일정과 이슈 #4에서 도출한 것이며 **사용자가 직접 확정하지 않았다.** 다른 작업이 우선이면 사용자가 바꾼다.

## Current Phase
미정 — `PROJECT_CONTEXT.md`의 Phases를 사용자가 의도적으로 비워 둠(자동 phase 전환 없음, 체크포인트는 제안으로만).

## Completed
- 2026-11-20(금) 저장소 파악, 역할 분담 논의용 이슈 **#4** 생성(`decision` 라벨).
- `.agent/` 초기화(PROJECT_CONTEXT·HANDOFF·DECISIONS) → **PR #5 병합**(`fd93aba`).
- 파일 이름 규칙 정립 + docs 27개 이름 일괄 변경 + 참조 170곳 갱신 + 제안서 v02 기반 **기획서 v03 추가** → **PR #6 병합**(`6376bca`).
- 이슈 #4 본문의 깨진 링크 6곳을 새 경로로 보정.
- dependabot **PR #2**(`actions/checkout` 4→7) 병합(`78076a8`) — 마지막 열린 PR. PR 브랜치에서 v7로 돌린 `checks` 통과를 근거로 병합.

## Last Work
- 이름 변경은 스크립트(세션 스크래치패드 `rename_docs.py`, **저장소에는 없음**)로 처리: `git mv` 27건(대소문자만 다른 건 임시 이름 경유), 옛 이름 참조 치환. `DECISIONS.md`만 `.agent/`와 `collaboration/`이 겹쳐서 `collaboration/` 경로가 붙은 경우와 `docs/collaboration/` 안의 형제 참조에만 치환.
- `evidence/`는 학습 저장소 복사본이라 **이름 변경에서 제외**(규칙 3-3 예외). AWS 정책 이름 `server-guard-iam-policy-v03`(`evidence/measurements/L2_RESUME.md:10`)과 발표 대본의 `server-guard-nonops-plan` 인용(`docs/presentation/presentation-script-v01-20261119.md:34`)은 **의도적으로 그대로**.
- 새 기획서의 수치는 `evidence/measurements/`와 대조(L2 56초·거부 3건 `l2_run.md:11,13-15`, 게이트 1378/841/0 `mass_run.md:9-11`, A2A 8.0→6.0 `a2a_real.md:8-10`, LLM 47/52.7/54.7 `llm_arm2_summary.md:23-26,67`).
- PR #6은 팀원 응답 0건인 채 **소유자 지시로 병합**(큰 변경 규칙의 "팀원 1명 이상 응답"을 소유자가 면제).

## Current State
- 이 체크포인트 시점 `main` = `origin/main` = `78076a8`, 열린 PR 없음. **체크포인트 결과(`.agent/` 3파일)는 `chore/` 브랜치 PR로 공유**(사용자 결정, 병합 전까지는 이 PR이 열린 PR).
- 로컬 검사: `check_links.py --all` 61개 문서 통과 · `check_secrets.sh` 통과.
- 열린 이슈: **#4**. CI는 PR에서만 실행(D-008)이라 `main`에서 `checkout@v7`을 다시 돌린 기록은 없음(PR 브랜치 실행으로 검증).
- 팀원(`Moreumi`, `jeonggyoungkim`)의 응답은 이슈·PR 어디에도 아직 없음. collaborator 목록에는 `jh3779`만 보였음(초대 수락 여부 ⬜).
- lefthook은 설치돼 있으나 `.git/hooks`에 **연결되지 않음**(`lefthook install` 안 함). 같은 검사를 스크립트로 직접 돌려 대체 중.

## Open Issues
- **역할 분담 미정**(이슈 #4) — 의견 마감 11-23(월), 결정 11-24(화). 담당 칸은 전부 "미지정".
- **팀 전원 합의 ⬜**, 사용자 가치 범위 제외 처분(D-007) 사용자 확인 ⬜, 백업 신선도 기준·자율 수준 구간 ⬜(11-25(수)).
- **D-009(파일 이름 규칙)는 `decision/file-naming-rules` 브랜치에서 기록 중**(사용자 요청). 팀 합의는 **합의 미확인**으로 적음.
- 팀원이 이름 변경에 이의를 낼 수 있음(대소문자만 바뀐 파일은 pull 뒤 폴더가 어색해 보일 수 있다고 PR에 안내).
- PR #5 본문(병합 완료)의 옛 링크는 의도적으로 고치지 않음.

## Important Decisions
- 프로젝트(기획) 결정 원본: `docs/collaboration/decisions.md`(D-001~D-008). 복붙하지 않는다.
- 에이전트 권한·검증 습관: [DEC-001](DECISIONS.md) · [DEC-002](DECISIONS.md)

## Failed Attempts
1. **새 파일을 만들고 `git add` 전에 링크 검사를 돌려 "통과"를 믿음.** `check_links.py`는 `git ls-files` 기준이라 untracked 새 문서는 검사에서 빠졌다(통과 메시지가 "60개 문서"로 변화 없었음). 다음에 **새 파일을 추가한 직후** 문서 수가 그대로면, 스테이징(`git add`) 후 재실행하고 개수가 +1인지 확인한다.
2. **`.agent/`를 `git add` 했더니 "ignored" 오류.** 근본 원인은 전역 `~/.gitignore:13`의 `.agent/` 규칙. 다음에 `The following paths are ignored`를 보면 `git check-ignore -v`로 규칙 출처를 확인하고, **사용자 의도(커밋 지시)가 명확할 때만** 해당 저장소 한정 `git add -f`로 추가한다(전역 설정은 건드리지 않는다).
3. **PR 본문의 집계 숫자를 눈으로 세어 틀림**(접두어 제거 14→실제 12, 표기 통일 4→실제 5). 다음에 PR·이슈 본문에 개수·합계를 쓸 때는 `git diff -M --name-status | grep -c` 같은 명령 출력으로 세고, 합계가 맞는지 대조한 뒤 게시한다.

## Relevant Files
- 이슈·일정: `docs/collaboration/roles-and-schedule.md`, `docs/collaboration/decisions.md`
- 기획: `PLAN.md`, `docs/topic-proposal-v03-20261120.md`(최신), `docs/topic-proposal-v02-20261119.md`(이전 판)
- 규칙: `docs/collaboration/document-rules.md` 3절(파일 이름 규칙)
- 이전 체크포인트(팀용 보고서): `docs/checkpoints/checkpoint-20261120.md`

## Next Action
1. **11-23(월) 이후 이슈 #4 댓글을 확인**하고 11-24(화) 결정 내용을 `roles-and-schedule.md` 담당 칸과 `decisions.md`에 반영하는 PR 준비(push·PR은 사용자 확인 후).
2. D-009 기록 PR(`decision/file-naming-rules`)의 push·PR 여부를 사용자에게 확인하고, 병합되면 이 항목을 지운다.

## Definition of Done
- 이슈 #4에서 역할 분담이 결정되어 `roles-and-schedule.md`의 "미지정"이 채워지고, `decisions.md`에 기록(팀 합의 상태 포함)되며, 이 HANDOFF가 새 상태로 갱신된다.
