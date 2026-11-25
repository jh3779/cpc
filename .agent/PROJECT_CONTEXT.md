# Project Context

<!--
  거의 바뀌지 않는 정보만 담는다. 세션마다 갱신하는 문서가 아니다.
  자주 바뀌는 것(지금 뭘 하고 있는지)은 HANDOFF.md로.
  ⬜ 표시 섹션은 init 시점에 사용자 확인을 받지 않은 항목이다(추측으로 채우지 않음).
-->

## Goal
서버 관리 전담이 없는 팀의 AWS **테스트(비운영) 환경 정리**에서 삭제 사고를 막는 에이전트(server-guard)의 **기획서와 그 근거**를 모으는 저장소. LG CNS AI 캠퍼스 미니 프로젝트이며 사전 발표 **2026-12-02(수)**, 최종 발표 **2026-12-05(토)**. (근거: `README.md:3`, PLAN 머리)

이 저장소에는 **기획·근거 문서와 코드(`code/server_guard/`)**가 있다. 코드는 2026-11-25(수) PR #26으로 학습 저장소에서 이전했고(DEC-007), 구현(모의 환경·실제 AWS 어댑터·게이트·MCP·LangGraph·시작 입구, 시험 main 289건(PR #40 병합 시 330건), 2026-11-25(수) 기준, 하네스 E 재제안 루프 포함)은 이제 여기서 작업한다. 소유자의 학습 저장소 `lgcns-ai-campus`의 원본 폴더(`practice/agentic-part/미니_프로젝트/server_guard/`)는 **더 이상 수정하지 않는다.** 시험 **결과 스냅샷**은 `evidence/measurements/`에 있다. 두 곳이 어긋나면 이 저장소의 `code/`가 우선이다. (근거: `README.md`, DEC-007) **시작 단계 구현 범위**(분석 → 설계 → 배포, SSM 접속·DB 생성·실제 API 시험 포함, 정리용 IAM 정책 v03은 변경 금지·시작용 정책 분리)는 `docs/alternatives/S0-시작-구현-인터페이스-성공기준-20261125.md`와 결정 기록 D-016이 정본이다(DEC-008·DEC-010, 팀 합의 ⬜).

## Current Product Direction
- 신규성을 주장하지 않는다. 방치 탐지·중지·스냅샷 후 삭제·승인은 기성 기능으로 인정하고, 남는 자리를 ⓐ 복원 시험 통과를 삭제의 실패-폐쇄 조건으로 ⓑ EBS 밖 잔존물(함수·로그 그룹·IAM 역할) 묶음 정리 ⓒ 승인·감사 포함 통합 흐름으로 한정한다. 조사 약 70건에서 "찾지 못한 것"이지 "없음이 증명된 것"이 아니다. (PLAN 1절 '신규성은 주장하지 않는다'·3절 '남는 자리', 결정 D-006)
- LLM은 제안만 하고 실행 판정은 결정적 코드(게이트)가 한다. 자동 중지 기본값은 꺼짐. 삭제는 항상 승인 필수. 실제 AWS 삭제는 하지 않는다(B안). (PLAN 4절 위임 경계, D-002·D-005)
- 사용자 가치(판단 시간·화면 수)는 측정하지 않고 범위 제외로 제안 중이다(사용자 확인 전). (PLAN 7절 '사용자 인터뷰·시험 불가', D-007)
- 상태: 사용자 결정으로 확정 진행, **팀 전원 합의 ⬜**. (D-003)

## Phases (비워 둠 — 2026-11-20 사용자 결정)
<!--
  Phases는 사용자가 "비워 두기"로 정했다. Exit Criteria 없이 추정으로 채우면 handoff 스킬의 phase 자동 전환이 오작동한다.
  참고 후보(확정 아님): PLAN.md 8절 일정 — 11-23~24 팀 합의·역할 / 11-25 성공 기준 확정 / 11-26~30 시험·원문 확인 /
  12-01 덱 동결 / 12-02 사전 발표 / 12-03~04 피드백 반영 / 12-05 최종 발표.
  채워지기 전까지 handoff는 소프트 트리거(제안)로만 동작한다.
-->

## Architecture
(문서 저장소. 설계 대상 시스템의 구조는 `PLAN.md` 4절 기준.)
```
수집(EC2·EBS·Lambda·CloudWatch Logs·IAM 역할)
  → 판정(규칙 B0 / LLM B1, 제안만)
  → 인용 근거를 수집값과 대조
  → (삭제 시) 백업·복원 검사 → 승인 요청 → 게이트 재검사(DENY/HOLD/ALLOW) → 실행 → 감사 기록(해시 체인)
```
문서 근거 체계: `PLAN.md`(정리본, 충돌하면 근거 문서가 우선) → `docs/validity/`(타당성 조사) → `docs/alternatives/`(설계 원본) → `evidence/measurements/`(시험 결과).

## Tech Stack
- 이 저장소: Markdown 문서, GitHub(PR·이슈 템플릿·Actions), lefthook, Python 3 검사 스크립트(`scripts/`), bash.
- 설계 대상(`code/server_guard/`): Python, AWS(boto3·moto), MCP, LangGraph. (근거: `code/server_guard/README.md`, PLAN 6절)

## Directory Structure
```
PLAN.md                 정리된 기획서
CONTRIBUTING.md         협업 가이드
.github/                PR·이슈 템플릿, ci.yml, release.yml, dependabot
lefthook.yml            pre-commit(브랜치명·비밀값·링크)·commit-msg·pre-push
scripts/                check_branch_name.sh · check_commit_msg.py · check_links.py · check_secrets.sh
docs/collaboration/     브랜치·리뷰·문서 작성·결정 기록·역할과 일정·보안·CI·웹 가이드
docs/alternatives/      설계 원본·이전 버전·최소 권한 정책 JSON(v01~v03)
docs/validity/          타당성 조사 01~07 + 종합 00
docs/presentation/      발표 대본 v01
docs/checkpoints/       날짜별 체크포인트(팀용 쉬운 말 보고서)
evidence/measurements/  시험 결과 스냅샷
```

## Constraints
<!-- 2026-11-20(금) 사용자 확인: 아래 7개를 에이전트 제약으로 확정. 추가 금지 사항은 현재 없음. -->
저장소 문서에 명시된 규칙(에이전트에게도 적용):
- `main`은 보호됨. 모든 변경은 브랜치 → PR. 병합은 Squash and merge만. **병합 필수 검사는 `checks`(문서)와 `pytest`(코드 시험) 둘 다**(2026-11-25(수) 적용, D-017, 초안 PR은 건너뜀). 필수 `pytest`가 돌지 않은 PR은 병합이 막히니 새 push·재오픈으로 한 번 돌린다. (`CONTRIBUTING.md:15`, `CONTRIBUTING.md:52`)
- 브랜치 이름 `종류/영문-소문자-하이픈`, PR·커밋 제목 `[종류] 한 줄 요약`. 커밋 메시지에는 날짜를 쓰지 않음. (`CONTRIBUTING.md:37-49`, `docs/collaboration/문서-규칙.md:21`)
- 비밀번호·키·계정 번호·개인정보 금지(계정 번호는 `<ACCT>`로 가림). (`CONTRIBUTING.md:18`, `README.md:59`)
- 숫자·주장에는 출처와 ✅⚠️🟡⬜ 표기, 상대 날짜 뒤에 실제 날짜 병기. (`docs/collaboration/문서-규칙.md:3`)
- 발표에서 "시중에 없다·새롭다·비용을 줄인다" 등 하지 않기로 한 말을 문서에 쓰지 않음. (PLAN 10절)
- 12-01(화) 이후 신규 기능·범위 추가 금지(`freeze` 라벨). (`docs/collaboration/역할과-일정.md:29`)
- 큰 변경(PLAN 결론·범위·성공 기준, 발표 대본)은 팀원 1명 이상의 답, 결정은 팀원 2명 의견 후 반영. (`CONTRIBUTING.md:58-60`)

## Coding Rules
(코드는 `code/server_guard/`에 있고 시험은 `cd code/server_guard && PYTHONPATH=src python -m pytest`(main 289 통과·4 건너뜀, PR #40 병합 시 330 통과·4 건너뜀, 4건은 `a2a`·`mcp` 미설치로 모듈 단위 건너뜀)로 돌린다. 문서 규칙은 `docs/collaboration/문서-규칙.md`, 검사는 `lefthook.yml`·`scripts/`이며 GitHub에서는 `ci.yml`(`checks`)과 `code-tests.yml`(`pytest`)이 돈다.)

## Agent Permissions
<!-- 2026-11-20(금) 사용자 확인: "브랜치·커밋까지 자율" -->
- **자율**: 파일 읽기·수정, 작업 브랜치 생성(`종류/영문-하이픈`), 로컬 커밋(커밋 메시지 `[종류] 요약`, 날짜 없음), **`git push`(이미 열린 PR의 브랜치·지시받은 브랜치, 2026-11-25(수) 사용자 지시 "푸시도 알아서 해줘")**. 푸시 확인창은 전역 `ask` 규칙에서 나오며 우회 설정은 분류기가 막는다(DEC-001 보탬).
- **확인 후에만**: PR 생성·병합·저장소 설정 변경(보호 규칙 등, 지시받은 범위만), 이슈 생성·댓글·라벨 변경, 리뷰 요청 등 **저장소 밖(팀원에게 알림이 가는) 동작.** **리뷰 요청(리뷰어 지정, `@멘션`으로 응답을 요청하는 문구)은 사용자가 "리뷰 요청"을 명시할 때만 한다. "PR 만들어줘"는 리뷰 요청을 포함하지 않는다**(2026-11-23(월) 사용자 지시). 사용자가 리뷰 요청을 지시한 게시물에는 첫 줄 또는 마지막 줄에 응답할 사람 `@태그` + "확인 요청드립니다"를 넣고, 응답이 필요 없는 정보 공유 게시물은 `@태그` 없이 쓴다.
- **금지**: `main` 직접 커밋·푸시, 보호 규칙 우회(`LEFTHOOK=0`, `--no-verify` 등), 비밀값·계정 번호 기록, 실제 클라우드(AWS·GCP) 자원 조작(**예외: 사용자가 명시 승인한 전용 임시 프로젝트 실행 시험, DEC-006 절차로만**).
- 학습 저장소(`lgcns-ai-campus`)의 `server_guard` 원본 폴더는 수정하지 않는다(코드는 이 저장소 `code/server_guard/`로 이전, DEC-007). 학습 저장소의 다른 파일은 이 저장소의 범위 밖이며 건드리기 전에 먼저 알린다.

## Definition of Done
<!-- 2026-11-20(금) 사용자 확인: "PLAN.md 성공 기준 + 12-05 발표" -->
- `PLAN.md` 1절 성공 기준을 충족한다: 승인·백업 조건을 어긴 삭제 0건(시험한 조건), 복구 가능성, 판정·근거 일치율. **수치는 11-25(수) 확정 전 ⬜**이며 결과를 보기 전에 고정한다.
- 사용자 가치는 측정하지 않고 범위 제외로 한다(D-007, 사용자 확인 전 ⬜).
- 한계·"측정하지 못한 것"을 발표에 정직하게 밝힌다(PLAN 10절의 금지 문구를 쓰지 않는다).
- **2026-12-05(토) 최종 발표 완료**, 사전 발표 12-02(수), 덱 동결 12-01(화).

---
_최초 작성: 2026-11-20 · 마지막 검토: 2026-11-20 (Phases만 의도적으로 비워 둠 — 필요 시 채움)_
