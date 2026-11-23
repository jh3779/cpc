# server-guard — 테스트 환경 삭제 사고를 막는 정리 에이전트 (기획·근거 저장소)

서버 관리 전담이 없는 팀의 AWS 테스트 환경 정리에서, **복원 시험 통과를 삭제의 필수 조건으로 걸고**, 함수 삭제 뒤 남은 로그 그룹·역할 같은 **EBS 밖 잔존물**까지 묶어 승인·감사 기록과 한 흐름으로 잇는 에이전트의 **기획서와 그 근거**를 모은 저장소다. LG CNS AI 캠퍼스 미니 프로젝트(사전 발표 2026-12-02, 최종 발표 2026-12-05).

> **신규성을 주장하지 않는다.** 방치 탐지·중지·스냅샷 후 삭제·승인·만료는 기성 기능이다. 남는 자리는 조사한 약 70건에서 "찾지 못한 것"이지 "없음이 증명된 것"이 아니다. 상세는 `PLAN.md` 3절.

상태(2026-11-20): 사용자 결정으로 **확정 진행**, 팀 전원 합의 ⬜ · 사용자 가치 미측정 · 정답 라벨은 작성자 초안.

## 처음 오셨나요? (비전공자도 읽을 수 있게)
**이 프로젝트는 한마디로 이렇습니다.** 회사나 팀이 인터넷으로 컴퓨터(AWS)를 빌려 연습용으로 쓰다 보면, **쓰지 않는 것이 켜져서 요금이 나가거나, 정리하다 중요한 것을 잘못 지우는 사고**가 납니다. 그래서 **AI가 "정리할 것"을 찾아 알려 주되, 지우기 전에는 ① 백업이 정말 되살아나는지 시험하고 ② 사람의 허락을 받고 ③ 마지막 검문소(게이트)에서 한 번 더 확인**하게 만드는 프로그램을 기획하고 있습니다. 우리는 "세상에 처음"이라고 주장하지 않고, **이미 있는 도구들과 무엇이 다른지 정직하게** 보이려 합니다.

| 하고 싶은 것 | 어디로 |
|---|---|
| **내용만 읽고 싶다** | [`PLAN.md`](PLAN.md)(맨 위 "쉬운 설명" 먼저) → 모르는 단어는 [쉬운 용어 사전](docs/glossary.md) |
| **문서를 고치고 싶다**(설치 없이 웹으로) | [`CONTRIBUTING.md`](CONTRIBUTING.md) → [웹에서 고치는 방법](docs/collaboration/web-guide.md) |
| **근거를 확인하고 싶다** | [타당성 종합](docs/validity/00-validity-assessment-20261120.md) |

**지금 어디까지 왔나요?** → [체크포인트 2026-11-20](docs/checkpoints/checkpoint-20261120.md)(시험·조사·결정·할 일을 쉬운 말로 정리)

## 협업하는 방법
**[`CONTRIBUTING.md`](CONTRIBUTING.md)부터 읽는다.** `main`은 보호되어 있어 모든 변경은 브랜치 → PR이다(승인 수 0, 대신 코멘트 해결 필수). 상세: [브랜치 규칙](docs/collaboration/branching.md) · [리뷰 가이드](docs/collaboration/review-guide.md) · [문서 작성 규칙·파일 이름 규칙](docs/collaboration/document-rules.md) · [결정 기록](docs/collaboration/decisions.md) · [역할과 일정](docs/collaboration/roles-and-schedule.md) · [보안 규칙](docs/collaboration/security.md) · [로컬 훅(lefthook)과 CI/CD](docs/collaboration/ci-and-hooks.md)

## 읽는 순서
1. [`PLAN.md`](PLAN.md) — **정리된 기획서(한 곳에 모은 결론).** 충돌하면 아래 근거 문서가 우선한다
   - 같은 내용을 **장면 → 근거 → 만들 것 → 비교 → 일정 → 한계** 순서로 읽고 싶다면 → [`docs/topic-proposal-v03-20261120.md`](docs/topic-proposal-v03-20261120.md) (제안서 v02의 구성을 뼈대로 11-20 기준 결과·결정을 반영한 기획서)
2. [`docs/validity/00-validity-assessment-20261120.md`](docs/validity/00-validity-assessment-20261120.md) — 타당성·차별성 종합 판정(기성 도구 대비, 불리한 증거 포함)
3. [`docs/alternatives/problem-definition-v03-20261120.md`](docs/alternatives/problem-definition-v03-20261120.md) — 문제 정의 v03 · [`…instructor-feedback-answers-20261123.md`](docs/alternatives/instructor-feedback-answers-20261123.md) — 강사 피드백 두 건과 우리의 답
4. [`…delegation-boundary-20261120.md`](docs/alternatives/delegation-boundary-20261120.md) — 에이전트가 하는 것 / 사람에게 묻는 것 / 막는 것
5. [`…scenario-story-20261120.md`](docs/alternatives/scenario-story-20261120.md) — 정상·모호·위험 세 장면
6. [`…expert-runbook-mapping-20261120.md`](docs/alternatives/expert-runbook-mapping-20261120.md) — 전문가 정리 절차(AWS Well-Architected)와 게이트 대응
7. [`…approval-fatigue-design-20261120.md`](docs/alternatives/approval-fatigue-design-20261120.md) — "사람이 다 승인해도 안전한가"
8. [`…interview-guide-20261120.md`](docs/alternatives/interview-guide-20261120.md) — 인터뷰 통합 가이드(현재 인터뷰 불가, 가능해지면 사용) · [`…interview-security-ops-20261121.md`](docs/alternatives/interview-security-ops-20261121.md) — 보안관제 직무자 1명 인터뷰 기록(관찰 1건) · [`…gate-shared-role-test-20261122.md`](docs/alternatives/gate-shared-role-test-20261122.md) — 역할 사용처 확인 빈칸 시험 기록(가상 AWS)
9. [`docs/presentation/presentation-script-v01-20261119.md`](docs/presentation/presentation-script-v01-20261119.md) — 발표 대본 초안 · [`docs/topic-proposal-v02-20261119.md`](docs/topic-proposal-v02-20261119.md) — 제안서 v02(이전 판)
10. [`docs/alternatives/nonops-plan-v01-20261119.md`](docs/alternatives/nonops-plan-v01-20261119.md) — 상세 작업 기획서 원본(시나리오 17개, 측정 환경, 일정) · [`…gcp-live-test-20261123.md`](docs/alternatives/gcp-live-test-20261123.md) — GCP 실행 시험 기록(확장 가능성, AWS·GCP 안전장치 비교) · [`…untested-experiments-20261123.md`](docs/alternatives/untested-experiments-20261123.md) — 미시험 항목과 실험 준비

## 구조
```
PLAN.md                     정리된 기획서
CONTRIBUTING.md             협업 가이드(핵심 규칙 8개, 작업 흐름)
.github/                    PR·이슈 템플릿, CI(ci.yml)·릴리스(release.yml)·dependabot
lefthook.yml                로컬 훅(pre-commit·commit-msg·pre-push)
scripts/                    검사 스크립트(비밀값·링크·브랜치 이름·커밋 메시지)
docs/
  collaboration/            브랜치 규칙·리뷰 가이드·문서 작성 규칙·결정 기록·역할과 일정·보안 규칙
  alternatives/             기획·설계 문서 원본과 이전 버전(v0.8, 최초안), 최소 권한 정책 v01~v03(JSON), 기성 도구 매트릭스
  validity/                 타당성 조사 보고서 01~06(통계·제품·GitHub/MCP/CLI·국내 사례·에이전트 안전·해외 사례)과 종합 00, GPT 시트 검토 07
  presentation/             발표 대본 초안 v01
  topic-proposal-vNN-*.md   제안서·기획서(v03이 최신, 이전 판은 지우지 않고 보관)
  glossary.md               쉬운 용어 사전
evidence/measurements/      시험 결과 스냅샷(모의 시연, 실제 AWS L2, LLM 비교, MCP·LangGraph·Discord·대시보드)
```

## 근거 표기
✅ 시험·원문 직접 확인 / ⚠️ 2차 요약·벤더 자료·에이전트 보고만 / 🟡 가정 / ⬜ 미확인. 조사 보고서(`docs/validity/`)는 병렬 에이전트가 썼고 종합 00의 3절에 **내가 직접 확인한 항목을 따로 표시**했다. 사례·수치는 발표 전 원문을 다시 연다.

## 코드는 여기에 없다
구현(모의 환경·실제 AWS 어댑터·게이트·MCP·LangGraph·시험 163건)은 학습 저장소 `lgcns-ai-campus`의 `practice/agentic-part/미니_프로젝트/server_guard/`에 있다(2026-11-20 작업 트리 기준, 미커밋 변경 포함). 이 저장소에는 시험 **결과 스냅샷**만 복사했다. 두 곳이 어긋나면 코드 저장소가 우선이다.

## 알려진 한계
- 복사한 문서 안의 상대 링크 중 학습 저장소의 다른 문서(`00-overview.md`, `candidates-comparison.md`, `team-meeting-2026-11-18.md`, `day-54.md`)와 코드 경로를 가리키는 10개는 이 저장소에서 열리지 않는다.
- 일부 문서에 작성자 이름과 내부 일정이 있다. **공개 저장소로 전환하기 전에** 개인 정보·팀 정보·계정 정보를 다시 점검해야 한다(시험 결과의 계정 번호는 `<ACCT>`로 가림, 키는 기록하지 않음, 11-20 패턴 검사 0건).
