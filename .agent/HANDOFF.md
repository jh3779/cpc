# Agent Handoff

<!--
  이 문서는 항상 "현재 상태"만 담는다. 과거 세션 기록을 계속 덧붙이지 않는다.
  매 체크포인트마다 아래 섹션 전체를 다시 쓴다(append가 아니라 overwrite).
  지나간 기록이 필요하면 SESSION_LOG.md 또는 git history를 본다.
-->
_갱신: 2026-11-22(일) 23:40 — 체크포인트 #4 (팀원 응답 2건, PR #12 초안, 역할 사용처 빈칸 시험; 체크포인트 #3 내용 포함)_

## Current Objective
**11-24(화) 팀 모임에서 "방향 안건 5개"(타겟·가치 주장·구현 수준·기존 대기 항목·인터뷰 후속)와 역할 분담을 정하고, 결정되면 문서에 반영한다.** 이슈 #4에서 댓글로 의견을 받는다(마감 11-23(월)).
> ⚠️ 방향 안건은 2026-11-21(토) 사용자가 강사님 피드백을 공유하며 지시했다. 이 목표 문장을 사용자가 최종 확정했는지는 ⬜.

## Current Phase
미정 — `PROJECT_CONTEXT.md`의 Phases를 사용자가 의도적으로 비워 둠(자동 phase 전환 없음, 체크포인트는 제안으로만).

## Completed
- (11-21(토)까지) 이슈 #4, `.agent/` 초기화, 파일 이름 규칙·기획서 v03, D-009, 보안관제 인터뷰 1건 기록(PR #9), 월요일 합류 확인 생략(PR #11), 이슈 #4 방향 안건 5개 코멘트, 체크포인트 #1·#2(PR #7·#10).
- 2026-11-22(일) **팀원 응답 2건 확인**(Moreumi 11-21(토), jeonggyoungkim 11-22(일)). 요지: 안건 1 타겟은 **둘 다 어시스턴트 제안(나안: 알아도 빠뜨리는 사람)보다 더 낮춤**(Moreumi ① AI로 서비스를 만든 비전공 운영자 ② 클라우드 경험 부족 사용자 / jeonggyoungkim 다안: 안전 기능의 존재도 모르는 사람, 그룹 A·B). 안건 2는 안건 1 결정 후 재논의, 안건 3은 사실상 합의(+"승인해도 조건이 안 맞으면 실행하지 않는다"), 안건 4는 결정 순서 일치(백업 기준은 설정값·기본 24시간은 jeonggyoungkim 제안, 기성 도구 비교는 시간이 남을 때), 안건 5는 인터뷰 기록 갱신 O·새 단서 범위 포함 X(jeonggyoungkim), 키 사용처는 Moreumi가 관심.
- 2026-11-22(일) **PR #12 검토·보완**: 사용자(`jh3779`)가 올린 초안 PR(다른 세션에서 만든 것으로 보임, 강사 피드백 3건의 답·대상 한 문장·D-010). 코드·수치 주장을 대조해 맞음을 확인하고, 보완 커밋 `e0b7921`을 push(대상 문장을 "임시"로 표시·D-010 "임시 고정"·설계 후보 ①을 '사용 중이면 보류' 조건 후보로 상향) + PR 본문 갱신. 브랜치 전체는 main 대비 `+42 −0`.
- 2026-11-22(일) **코드 저장소 읽기 전용 확인 + 가상 AWS 시험**(DEC-004): 로컬 브랜치 `research/shared-role-gate-test`(`20073f4`, push 금지). 기존 시험 163 통과 재현, 신규 5건. 확인한 것: 게이트는 역할에 승인·범위만 통과하면 **사용 여부와 무관하게 ALLOW**(`gate.py:103-104`), 잔존 역할 탐지는 `created-for` 태그 의존(`detectors.py:45-47`), 다른 함수가 쓰는 역할을 삭제하면 살아 있는 함수가 사라진 역할을 가리킴(moto 기준). 전체 167 통과·4 건너뜀·1 xfail. 코드 저장소 커밋 `6c1ddbf` 기준.
- 2026-11-22(일) 이슈 #4에 **시험 상황 5개(T-1~T-5) 정리 댓글** 게시(`issuecomment-7080595204`).
- 사용자와 대상 논의: 비전공 창업자 → "AWS 한정" → "1인 백엔드·초보 개발자가 직접 만든 테스트·실험 자원"으로 수렴 중. **사용자가 최종 결정한 것은 아님(제안 단계) ⬜.**

## Last Work
- PR #12 수정은 **PR이 추가한 줄 안에서만, 줄 수를 늘리지 않고** 했다(다른 문서의 `file:line` 인용 보호, DEC-002). 줄 수는 `git diff --numstat`으로 셌다.
- 시험 복사본은 시험이 참조하는 `results/` 파일 6개만 가져오고, 링크 검사에 걸리는 README는 뺐다. `NOTICE.txt`에 push 금지 명시, upstream 해제.
- 시험은 현재 동작을 기록하는 특성화 시험 4개 + 기대 동작 `xfail(strict)` 1개. 고쳐지면 XPASS로 알려 줌.

## Current State
- (2026-11-22(일) 23:31 조회) `main` = `origin/main` = `42b0c65`. 열린 PR **#12 초안**(`docs/instructor-feedback-and-value-scope`, 커밋 2개, +42 −0, 4파일, MERGEABLE, 초안이라 CI는 `skipping`). 팀원 리뷰·댓글 0건.
- 이슈 **#4**: 댓글 4개(사용자 2, Moreumi, jeonggyoungkim). 협력자 `jeonggyoungkim`·`Moreumi` write, 초대 대기 0건.
- 로컬 브랜치: `chore/agent-checkpoint-4`(이 체크포인트, `chore/agent-checkpoint-3` 커밋 `bc89a84` 포함, 미푸시) · `chore/agent-checkpoint-3`(위에 포함, 푸시 불필요) · `research/shared-role-gate-test`(로컬 전용) · `docs/instructor-feedback-and-value-scope`(= origin `e0b7921`).
- 로컬 검사: `check_links.py --all` 63개 문서 통과 · `check_secrets.sh` 통과. CI는 PR에서만(D-008), lefthook 미연결(스크립트로 직접 검사).
- 시험 재현(테스트 브랜치 `sandbox/server_guard`에서): 가짜 자격증명 환경변수(`AWS_ACCESS_KEY_ID=testing` 등 + `AWS_CONFIG_FILE=/nonexistent`)를 주고 `…/envs/lgcns-server-guard/bin/python -m pytest -p no:cacheprovider`. 실제 AWS 호출 모듈(`l2_*.py`)은 실행하지 않는다.

## Open Issues
- **팀 응답 대기**: 안건 1 문장 통합(비전공 운영자 포함 여부)이 가장 큰 쟁점. 의견 마감 11-23(월), 결정 11-24(화). 담당 칸은 전부 "미지정".
- **PR #12**: 큰 변경이라 팀원 1명 이상 응답 후 병합(`CONTRIBUTING.md:59`). 초안 유지. 대상 문장은 "임시"로 표시됨. **병합 시 PLAN.md 줄이 밀려** 다른 문서의 PLAN 줄 인용이 어긋난다(이슈 #4 안건 코멘트는 고정 링크 `74201f4`라 안전).
- **교수님 카톡**: 발송 여부 ⬜. 초안 1번 질문의 대상 문장("알아도 누락하는 개발자")이 팀원 의견(더 낮춤)과 어긋나 **보내기 전 수정 필요**(수정본 요청 대기).
- **사용자 대상 제안**(AWS 한정, 1인 백엔드·초보 개발자) 확정 ⬜. 약점: 1인이면 승인이 자기 승인(PLAN 2절 "승인자 1~2명" 가정 충돌), 동기 중 AWS 경험자 수 미확인, 기성 도구 대비 가치 미측정.
- **설계 빈칸 T-5(역할 사용처)**: '표시만' vs '사용 중이면 보류' 팀 결정 ⬜. 필요한 조회 권한이 정책 v03에 있는지 ⬜(`wrappers.py`에서 못 찾았고 정책 JSON은 안 열어 봄). **실제 AWS에서의 동작 ⬜**(moto 한정).
- **기성 도구 비교(`compare_env` 단계 1)**: dry-run 후보 식별 비교라 우리 차별점(복원 조건·승인 바인딩)은 시험하지 못함. 포기 순서 1번(`roles-and-schedule.md:34`). 읽기 전용 키·시드 실행은 사용자 몫.
- 복원 검증은 실제 AWS(L1·L2)에서 **얕은 검증**(내용 손상은 모의 L0에서만). "능가" 주장 금지, "시험한 상황에서 기본 설정이 못 막은 N건"까지만.
- **이슈 #4 본문**에 "11-23(월) 15분 합류 확인에서 먼저 얘기해도 됩니다"가 남음(수정은 사용자 확인 필요). 월요일 일정 변경은 `decisions.md`에 미기록.
- **팀 합의 ⬜**: D-003·D-007·D-009·D-010(PR #12) 모두 "합의 미확인". 백업 신선도 기준·자율 수준 구간은 11-25(수) 확정(결과 보기 전).
- 디스코드 공지 2종 발송 여부 ⬜. 인터뷰 응답(지인 1명·직무 다름·가정 다수)은 문제 빈도·가치 근거로 쓰지 않는다.

## Important Decisions
- 프로젝트(기획) 결정 원본: `docs/collaboration/decisions.md`(D-001~D-009, PR #12가 병합되면 D-010). 복붙하지 않는다.
- 에이전트 권한·검증 습관: [DEC-001](DECISIONS.md) · [DEC-002](DECISIONS.md) · [DEC-003](DECISIONS.md)(이번에 작업 디렉터리 상태 보탬) · [DEC-004](DECISIONS.md)(시험 코드는 읽기 전용 + 로컬 sandbox 복사본)

## Failed Attempts
1. **새 파일을 만들고 `git add` 전에 링크 검사를 돌려 "통과"를 믿음.** `check_links.py`는 `git ls-files` 기준이라 untracked 새 문서는 빠진다. 다음에 새 파일 추가 직후 문서 수가 그대로면 스테이징 후 재실행해 +1을 확인한다. (→ DEC-002) *(이번에도 시험 복사본의 깨진 링크가 `git add` 후에야 잡혔다.)*
2. **`.agent/`를 `git add` 했더니 "ignored" 오류.** 원인은 전역 `~/.gitignore:13`. 다음에 `The following paths are ignored`를 보면 `git check-ignore -v`로 출처를 확인하고, 사용자 의도가 명확할 때만 저장소 한정 `git add -f`를 쓴다.
3. **PR 본문의 집계 숫자를 눈으로 세어 틀림.** 다음에 개수·합계는 명령 출력으로 세고 합계를 대조한 뒤 게시한다. (→ DEC-002)
4. **세션 초반에 조회한 외부 상태를 "현재"로 문서·공지에 적어 낡음**(초대 "대기 중", "D-009 PR 진행 중"). 다음에 공지·HANDOFF에 초대/PR/CI 상태를 쓸 때는 그 시점에 `gh`로 재조회한다. (→ DEC-003)
5. **`file:line` 인용을 출력 해석으로 추정해 두 번 틀림**(PLAN.md:70을 69로, 합류 확인이 PLAN.md:124에도 있다고). 다음에 줄 번호·내용을 쓰기 전에 `sed -n 'Np'`·`grep -n`으로 그 줄을 직접 열어 확인한다. 표 행을 나누면 뒤 줄이 밀리므로 한 줄 안에서 고친다. (→ DEC-002)
6. **HANDOFF가 가리킨 로컬·원격 상태가 세션 사이에 낡음**: 작업 디렉터리의 HEAD가 `chore/agent-checkpoint-3`에서 PR #12 브랜치로 바뀌어 있었고, HANDOFF의 "열린 PR 없음"도 틀렸다(다른 세션이 올린 것으로 보임). 다음에 세션을 재개하거나 편집·커밋하기 전에는 `git branch --show-current`·`git status -sb`·`gh pr list`를 먼저 실행해 HANDOFF와 대조하고, 어긋나면 사용자에게 알린다. (→ DEC-003 보탬)

## Relevant Files
- 이슈·일정: 이슈 #4(+안건·시험 정리 댓글), `docs/collaboration/roles-and-schedule.md`, `docs/collaboration/decisions.md`
- 기획: `PLAN.md`, `docs/topic-proposal-v03-20261120.md`(최신), PR #12 브랜치의 PLAN 1·7·9·10·11절 추가분
- 인터뷰: `docs/alternatives/interview-guide-20261120.md`, `docs/alternatives/interview-security-ops-20261121.md`
- 기성 도구·런북: `docs/alternatives/existing-tools-capability-matrix-20261119.md`, `docs/alternatives/expert-runbook-mapping-20261120.md`
- 코드(읽기 전용, 저장소 밖): `lgcns-ai-campus/practice/agentic-part/미니_프로젝트/server_guard/` — `src/server_guard/gate.py`, `detectors.py`, `boto3_cloud.py`, `compare_env/`
- 시험 복사본: 브랜치 `research/shared-role-gate-test`의 `sandbox/server_guard/tests/test_shared_role_gap.py`(로컬 전용)
- 규칙: `CONTRIBUTING.md`, `docs/collaboration/document-rules.md`

## Next Action
1. **11-23(월) 마감 후 이슈 #4 댓글 확인**(안건 1~5, 역할 분담, 시험 정리 댓글 반응) → 11-24(화) 모임 결과를 `decisions.md`(D-011~, 합의 상태 포함)·`roles-and-schedule.md` 담당 칸·`PLAN.md`에 반영하는 PR 준비(push·PR은 사용자 확인 후). PR #12 병합 여부에 따라 기준 브랜치와 PLAN 줄 번호가 달라진다.
2. **사용자 확인 대기**: ① 교수님 카톡 1번 질문 수정본 필요 여부·발송 여부 ② 이슈 #4 본문의 합류 확인 문장 수정 ③ 월요일 일정 변경을 `decisions.md`에 기록할지 ④ PR #12를 언제 Ready for review로 바꿀지 ⑤ T-5를 '사용 중이면 보류'로 고치는 시험을 테스트 브랜치(가상 AWS 한정)에서 이어갈지.
3. 11-25(수) 성공 기준 수치(백업 신선도 기준, 자율 수준 구간) 확정 준비 — 결과를 보기 **전**에 고정.

## Definition of Done
- 이슈 #4에서 방향 안건과 역할 분담이 결정되어 `roles-and-schedule.md`의 "미지정"이 채워지고, `decisions.md`에 기록(팀 합의 상태 포함)되며, PR #12의 처분(병합·수정·닫기)이 정해지고, 이 HANDOFF가 새 상태로 갱신된다.
