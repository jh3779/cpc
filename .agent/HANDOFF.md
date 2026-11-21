# Agent Handoff

<!--
  이 문서는 항상 "현재 상태"만 담는다. 과거 세션 기록을 계속 덧붙이지 않는다.
  매 체크포인트마다 아래 섹션 전체를 다시 쓴다(append가 아니라 overwrite).
  지나간 기록이 필요하면 SESSION_LOG.md 또는 git history를 본다.
-->
_갱신: 2026-11-21(토) — 체크포인트 #2 (PR #8·#9 병합 반영)_

## Current Objective
**11-24(화) 팀 모임에서 역할 분담을 정할 수 있게 의견을 모으고, 결정되면 문서에 반영한다.** (이슈 #4, 의견 마감 11-23(월))
> ⚠️ 이 목표는 PLAN.md 8절 일정과 이슈 #4에서 도출한 것이며 **사용자가 직접 확정하지 않았다.** 다른 작업이 우선이면 사용자가 바꾼다.

## Current Phase
미정 — `PROJECT_CONTEXT.md`의 Phases를 사용자가 의도적으로 비워 둠(자동 phase 전환 없음, 체크포인트는 제안으로만).

## Completed
- (11-20(금), 체크포인트 #1 이전) 이슈 #4 생성, `.agent/` 초기화(PR #5), 파일 이름 규칙·27개 이름 변경·기획서 v03(PR #6), dependabot PR #2, 체크포인트 #1 반영(PR #7).
- 2026-11-20(금) **D-009(파일 이름 규칙) 결정 기록** → **PR #8 병합**(`34346fc`, 합의 미확인).
- 2026-11-21(토) **보안관제 직무자 1명 인터뷰 기록** `docs/alternatives/interview-security-ops-20261121.md` 추가 + README 연결 → **PR #9 병합**(`cb855ff`). 답변을 E2 약함 1건 / E4 / 가정 시나리오로 분류, 편향·한계 명시.
- 2026-11-21(토) 레포 초대 수락 확인: 협력자 목록에 `jeonggyoungkim`·`Moreumi` 둘 다 **write**, 대기 초대 0건.
- 교수님께 보낼 질문 초안 작성(사용자가 발송 — 발송 여부 ⬜).

## Last Work
- 인터뷰 기록은 응답 원문을 직접 읽고 분류. 우리 기획과의 연결은 PLAN.md 줄(31·76·83·126)을 열어 대조. 인터뷰이는 익명(이름·회사·관계 미기록), 메신저 원문은 **저장소에 없음**(요청자 보관).
- 인터뷰 설계 요약을 질문 **전에** 먼저 알려 `interview-guide-20261120.md` 원칙 2(도구는 맨 마지막)와 다르게 진행 → 문서 한계에 명시.
- PR #9는 팀원 응답 0건인 채 **소유자 지시로 병합**("일반 문서" 12시간 대기 규칙 면제, #6·#7·#8과 동일).

## Current State
- `main` = `origin/main` = `cb855ff`, 열린 PR 없음(이 체크포인트 PR이 열리면 그것이 유일). 열린 이슈 **#4**(댓글 0건, 2026-11-21(토) 기준).
- 로컬 검사: `check_links.py --all` 63개 문서 통과 · `check_secrets.sh` 통과.
- 팀원 두 분 모두 협력자(write). 이슈·PR에 팀원 응답은 아직 없음.
- lefthook은 설치돼 있으나 `.git/hooks`에 **연결되지 않음**. 같은 검사를 스크립트로 직접 돌려 대체 중. CI는 PR에서만 실행(D-008).

## Open Issues
- **역할 분담 미정**(이슈 #4) — 의견 마감 11-23(월), 결정 11-24(화). 담당 칸은 전부 "미지정".
- **팀 전원 합의 ⬜**: D-003·D-007·D-009 모두 합의 미확인. 사용자 가치 범위 제외 처분(D-007) 사용자 확인 ⬜, 백업 신선도 기준·자율 수준 구간 ⬜(11-25(수)).
- **PLAN.md:118("인터뷰 불가") 문장 갱신 여부 미정** — 인터뷰 관찰 1건이 생겼으나 큰 변경이라 팀 응답이 필요해 PR #9에서 일부러 고치지 않음.
- **인터뷰에서 나온 새 단서 2개(⬜)**: 반복 알림의 "직전 건과 달라진 점" 화면, 키 사용처·교체 담당 기록 — 현재 범위 포함 여부는 PLAN과 **대조하지 않음**. 11-24(화) 안건 후보.
- **디스코드 공지 초안**(세션 스크래치패드 `discord-draft.md`, 저장소에는 없음)이 낡음: "GitHub 초대 수락" 항목 삭제 필요, PR #8·#9 내용 미반영.
- 인터뷰 응답은 **지인 1명·직무 다름·가정 사례 다수** — 문제 빈도·사용자 가치 근거로 쓰지 않는다.

## Important Decisions
- 프로젝트(기획) 결정 원본: `docs/collaboration/decisions.md`(D-001~D-009). 복붙하지 않는다.
- 에이전트 권한·검증 습관: [DEC-001](DECISIONS.md) · [DEC-002](DECISIONS.md) · [DEC-003](DECISIONS.md)

## Failed Attempts
1. **새 파일을 만들고 `git add` 전에 링크 검사를 돌려 "통과"를 믿음.** `check_links.py`는 `git ls-files` 기준이라 untracked 새 문서는 검사에서 빠진다. 다음에 새 파일을 추가한 직후 문서 수가 그대로면, 스테이징 후 재실행해 +1인지 확인한다. (→ DEC-002)
2. **`.agent/`를 `git add` 했더니 "ignored" 오류.** 원인은 전역 `~/.gitignore:13`. 다음에 `The following paths are ignored`를 보면 `git check-ignore -v`로 출처를 확인하고, 사용자 의도가 명확할 때만 저장소 한정 `git add -f`를 쓴다(전역 설정은 건드리지 않음).
3. **PR 본문의 집계 숫자를 눈으로 세어 틀림.** 다음에 개수·합계는 명령 출력으로 세고 합계를 대조한 뒤 게시한다. (→ DEC-002)
4. **세션 초반에 조회한 외부 상태를 "현재"로 문서·공지에 적어 낡음.** 팀원 초대를 "대기 중"으로 알고 디스코드 초안에 썼으나 실제로는 수락 상태였고, HANDOFF의 "D-009 PR 진행 중"도 병합 뒤 낡았다. 근본 원인은 시점 의존 상태(초대·PR·CI)를 재조회 없이 옮겨 적은 것. 다음에 **공지·HANDOFF에 초대/PR/CI 상태를 쓸 때는 그 시점에 `gh`로 재조회**하고 조회 시각을 병기한다. (→ DEC-003)

## Relevant Files
- 이슈·일정: `docs/collaboration/roles-and-schedule.md`, `docs/collaboration/decisions.md`
- 기획: `PLAN.md`, `docs/topic-proposal-v03-20261120.md`(최신), `docs/topic-proposal-v02-20261119.md`(이전 판)
- 인터뷰: `docs/alternatives/interview-guide-20261120.md`(질문표·읽는 법), `docs/alternatives/interview-security-ops-20261121.md`(1건 기록)
- 규칙: `docs/collaboration/document-rules.md` 3절(파일 이름 규칙)
- 이전 체크포인트(팀용 보고서): `docs/checkpoints/checkpoint-20261120.md`

## Next Action
1. **11-23(월) 마감 후 이슈 #4 댓글을 확인**하고 11-24(화) 결정 내용을 `roles-and-schedule.md` 담당 칸과 `decisions.md`에 반영하는 PR 준비(push·PR은 사용자 확인 후).
2. **사용자 확인 대기**: ① 디스코드 초안 수정본(초대 수락 항목 삭제, PR #8·#9 반영) 필요 여부 ② 교수님 질문 발송 후 답변 기록 방식(인터뷰 문서에 추가할지).
3. PLAN.md:118 갱신 여부와 인터뷰 새 단서 2개의 범위 포함 여부를 11-24(화) 모임 안건으로 올릴지 사용자에게 제안.

## Definition of Done
- 이슈 #4에서 역할 분담이 결정되어 `roles-and-schedule.md`의 "미지정"이 채워지고, `decisions.md`에 기록(팀 합의 상태 포함)되며, 이 HANDOFF가 새 상태로 갱신된다.
