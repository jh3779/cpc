# server-guard 문서 허브

이 폴더는 SA-CHO 프로젝트(비공개 저장소)의 `docs/` 구조(번호 폴더 + 허브 README)를 따라 **역할별로 번호를 붙여** 나눈 것입니다. 처음 읽는다면 저장소 루트의 [`README.md`](../README.md)와 [`PLAN.md`](../PLAN.md)부터 보고, 아래에서 필요한 폴더로 들어가세요.
파일 이름·날짜·버전 규칙은 [문서 작성 규칙](05_execution/문서-규칙.md)을 따릅니다(폴더 이름은 `번호_영문-소문자-하이픈`, 파일 이름은 한글-하이픈).

> **일정 안내**: 지금은 동결 없이 개발합니다([D-098](01_canonical/결정-기록.md)). 이전 문서의 「동결」 표기는 당시 기록입니다.

## 1) 문서 폴더 구조

```text
docs/
├─ README.md
├─ 00_project-overview/
├─ 01_canonical/
├─ 02_technical-design/
│  └─ policies/
├─ 03_safety-systems/
├─ 04_scenarios/
├─ 05_execution/
│  └─ guides/
├─ 06_qa-release/
├─ 07_research/
│  └─ validity/
├─ erd/
├─ art/
│  └─ ui-ux-20261204/
└─ 99_archive/
   └─ deprecated/
```

## 2) 추천 읽기 순서 (제안 ⬜ 팀 합의 전)

1. [`PLAN.md`](../PLAN.md) — 정리된 기획서(충돌하면 근거 문서가 우선)
2. [`01_canonical/결정-기록.md`](01_canonical/결정-기록.md) — 지금까지의 결정과 팀 합의 상태
3. [`00_project-overview/주제-제안-v03-20261120.md`](00_project-overview/주제-제안-v03-20261120.md) — 무엇을, 왜 하는가
4. [`01_canonical/S0-시작-구현-인터페이스-성공기준-20261125.md`](01_canonical/S0-시작-구현-인터페이스-성공기준-20261125.md) — 시작 구현의 계약과 성공 기준
5. [`02_technical-design/에이전트-아키텍처-설계-20261125.md`](02_technical-design/에이전트-아키텍처-설계-20261125.md) — 전체 구조
6. [`03_safety-systems/위임-경계-20261120.md`](03_safety-systems/위임-경계-20261120.md) — 에이전트에게 맡기는 범위
7. [`05_execution/guides/코드-협업-가이드-20261125.md`](05_execution/guides/코드-협업-가이드-20261125.md) — 코드 담당·인터페이스
8. [`07_research/validity/00-타당성-종합-20261120.md`](07_research/validity/00-타당성-종합-20261120.md) — 근거와 한계

9. [B-4·B-5 사용자 경험 및 서비스 한계](05_execution/사용자-경험-및-서비스-한계-v01-20261129.md) — 발표·시연용 설명 초안 및 검증 범위
10. [정리 에이전트 평가지표 v03](05_execution/정리-에이전트-평가지표-v03-20261201.md) — 백업·승인·삭제 단계별 지표, 에이전트 운영 비용, 지표를 실제로 재 본 모의 사례표 35건(정답은 시험으로 고정)(초안, [v02](05_execution/정리-에이전트-평가지표-v02-20261201.md)는 사례표 이전 판, [v01](05_execution/정리-에이전트-평가지표-v01-20261201.md)은 비용 절 이전 판)
11. [시작 에이전트 평가지표 v01](05_execution/시작-에이전트-평가지표-v01-20261202.md) — 분석·설계 단계별 지표, 합성 시험지(분석 5개·설계 제안 5개·설계 검증 10개), 2026-12-01 측정 결과와 해석(정답·기록 결과는 시험으로 고정)(초안)
12. [실제 AWS 시험 절차](06_qa-release/실제환경-시험-절차-20261203.md) — 가상 전용 시나리오를 실제 AWS(시드니)에서 돌리는 준비 문서. 다른 계정(기관)의 자원을 승인받아 지운 결과는 [기관 계정 승인 삭제 시험 기록](06_qa-release/기관계정-승인삭제-시험-기록-20261228.md)
13. [GCP 실제 환경 시험 절차](06_qa-release/GCP-실행시험-절차-20261214.md) — 12-03 GCP 시험을 다시 돌리는 절차 초안(읽기 전용 준비 → 전체, 한도·정리 확인 포함)
14. [배포·접속 확인 점검표](05_execution/배포-접속-확인-점검표-20261219.md) — WBS 7.2: 웹 서비스를 OCI에 올리기 전 준비·배포 순서 초안·배포 후 확인·되돌리기, 로컬 사전 확인 결과와 배포를 막는 문제(초안, 실제 배포 전)
15. [서비스 신원 시험 절차서](06_qa-release/서비스-신원-시험-절차서-20261219.md) — WBS 2.3: 인증서(IAM Roles Anywhere)로 받은 브로커 신원이 고객 역할 호출을 1시간 넘게 이어 가는지 소유자가 실행할 절차 초안(미실행, 「유지」 정의·계정 구성은 소유자 결정)
16. [서버 통합 실행 절차](05_execution/서버-통합-실행-절차.md) — 보안 모듈이 걸리는 요청 경로, 실제 서버 HTTP 시험, 끄고 되돌리기(모의 범위)

## 3) 폴더 목적

- [`00_project-overview/`](00_project-overview/): 기획·개요 — 주제 제안서(현재판 v03), 문제 정의 v03, 기획안, 쉬운 용어 사전
- [`01_canonical/`](01_canonical/): **충돌이 생기면 우선하는 기준 문서** — 시작 구현 S0 계약, 결정 기록, 보안
- [`02_technical-design/`](02_technical-design/): 기술 설계 — 에이전트 아키텍처, C파트 설계, [CPC 화면설계(Figma 링크)](02_technical-design/CPC-화면설계-20261130.md), [추가 자원 확인 기능명세서(초안)](02_technical-design/추가-자원-확인-기능명세서-20261211.md), [정리용 정책 v04(RDS)](02_technical-design/정리용-정책-v04-RDS-20261129.md), [정리용 정책 v05(서버 삭제 초안)](02_technical-design/정리용-정책-v05-서버삭제-20261207.md), [블랙보드 설계](02_technical-design/블랙보드-설계-20261207.md), [복원 검사 2단계 설계(호출 예산·`block_integrity`·`content` 검증기)](02_technical-design/복원-검사-2단계-설계-20261207.md), [정리용 v03 시드니 판 적용 확인](02_technical-design/정리용-정책-v03-시드니-적용확인-20261204.md), [역할·권한 설계 확정안(WBS 2.1 결정 재료, 합의 미확인)](02_technical-design/역할-권한-설계-확정안-20261219.md), [기관 설정 템플릿(AWS) 초안](02_technical-design/기관-설정-템플릿-초안-20261219.md), [Discord 봇 설계(늘 켜진 봇·watchdog·버튼 승인·전달 기록, 초안)](02_technical-design/Discord-봇-설계-20261211.md), [소유 대조 게이트 연결 설계 메모(WBS 3.3, 제안)](02_technical-design/소유-대조-게이트-연결-설계-20261219.md), [GCP 연동 설계 메모(초안, 결정 아님)](02_technical-design/GCP-연동-설계메모-20261212.md), [감사 원장 필드 확정안·ERD 대조(제안)](02_technical-design/감사-원장-필드-확정안-20261219.md), [백업 잠금·삭제 상한·실제 AWS 내용 복원 검사 설계(초안)](02_technical-design/백업-잠금-삭제상한-복원검사-설계-20261228.md), [저장소 분석 PoC 도구 인자·빌드 결과 형식(#417, 초안)](02_technical-design/CPC-417-B-도구인자-빌드결과-초안-20261224.md). 최소 권한 정책 JSON은 `policies/`, [#417 PoC 결과 기록 형식(초안)](02_technical-design/PoC-결과기록-형식-20261224.md), [#417 PoC 공통 실행 함수 명세(초안)](02_technical-design/PoC-실행함수-명세-20261225.md)
- [`03_safety-systems/`](03_safety-systems/): 안전 시스템 설계 — 위임 경계, 승인 피로, D4 자율 수준 정의, 하네스 6요소·재제안 루프, [알려진 한계 목록](03_safety-systems/알려진-한계-목록-20261207.md), [보안 점검 최소판 v1](03_safety-systems/보안-점검-최소판-v1-20261219.md)
- [`04_scenarios/`](04_scenarios/): 시나리오 — 대표 시나리오, 서비스 시나리오, 시나리오 이야기
- [`05_execution/`](05_execution/): 협업·운영 — 브랜치·리뷰·문서 작성 규칙, 역할과 일정, CI와 훅, 웹 사용법, 체크포인트. 실행·협업 가이드는 `guides/`
- [`06_qa-release/`](06_qa-release/): 시험 기록 — GCP 실행 시험(1·2차, [3차 읽기 전용](06_qa-release/GCP-실행시험-기록-20261216.md), [6차 임시 프로젝트 A·B](06_qa-release/GCP-실행시험-기록-20261224.md)), [NCP 실행 시험 기록(탐침 — 지원 범위 아님)](06_qa-release/NCP-실행시험-기록-20261222.md), 게이트·공유 역할 시험, 실제 AWS 시험 절차, 도구 비교 시험, LLM 평가 결과, 팀 내 10분 시험, 재제안 루프 측정 계획, [시험 건수 기준선 사슬](06_qa-release/시험-건수-기준선-사슬-20261202.md), [에이전트 기능 비교(20개 제품 문서 조사)](06_qa-release/에이전트-기능-비교-20261207.md), [AWS 도구 미측정 4종 시험 계획](06_qa-release/AWS-도구-미측정-4종-시험-계획-20261207.md), [승인 역할 판정 시험 기준(왜·어떤 기준으로 시험하고 변조했나)](06_qa-release/승인-역할-판정-시험-기준-20261217.md), [변조 시험 현황(삭제 안전 코어 4건 98가지 변조·놓친 14가지 보강)](06_qa-release/변조-시험-현황-20261219.md) (자동 실측 결과는 저장소 루트의 [`evidence/measurements/`](../evidence/measurements/))
- [`07_research/`](07_research/): 조사·근거 — 인터뷰, 기성 도구 비교, 강사 피드백·멘토링, [팀 회의 손글씨 메모 정리](07_research/팀회의-손글씨메모-정리-20261212.md)(확인 전 초안), GCP 자료, 시험하지 않은 실험 목록. 타당성 조사는 `validity/`
- [`erd/`](erd/README.md): 공용 DB ERD 원본(DBML)과 미리보기 링크
- [`art/`](art/): 디자인 기록 — [현재 웹 UI/UX 기록(2026-12-04)](art/ui-ux-20261204/README.md)(색 팔레트·컴포넌트·워크플로우·와이어프레임·클릭 분석, HTML)
- [`99_archive/deprecated/`](99_archive/deprecated/): 상위 판이 있어 직접 쓰지 않는 옛 판(문제 정의 v02, 주제 제안 v01·v02, 테스트서버 정리 기획 v01, **D4 자율 수준 정의 1.0판**(현행은 `03_safety-systems/`의 v02)). 지우지 않고 보존합니다

## 4) 파일명 불변 원칙

이 구조로 옮길 때 **파일 이름은 하나도 바꾸지 않고 폴더만 옮겼습니다**(문서 64개, 삭제·병합·분리 없음). 문서를 옮기거나 새 판을 만들 때도 같은 원칙을 지킵니다.

- 한글·날짜·버전이 들어간 기존 파일명 유지(규칙은 [문서 작성 규칙](05_execution/문서-규칙.md) 3절)
- 새 판을 만들어도 **이전 판은 지우지 않습니다.** 더 이상 직접 쓰지 않으면 `99_archive/deprecated/`로 옮깁니다
- 폴더를 옮기면 같은 변경에서 링크·경로 참조를 모두 고칩니다(`python3 scripts/check_links.py --all`로 확인)

## 5) 기준 문서 우선순위 (제안 ⬜ 팀 합의 전)

문서 사이에 내용이 충돌하면 아래 순서로 판단합니다. 다만 [`PLAN.md`](../PLAN.md)(정리본)와 근거 문서가 충돌하면 **근거 문서가 우선**한다는 기존 규칙은 그대로입니다.

1. [결정 기록](01_canonical/결정-기록.md)
2. [S0 시작 구현 인터페이스·성공 기준](01_canonical/S0-시작-구현-인터페이스-성공기준-20261125.md)
3. [보안](01_canonical/보안.md)
4. [위임 경계](03_safety-systems/위임-경계-20261120.md)
5. [에이전트 아키텍처 설계](02_technical-design/에이전트-아키텍처-설계-20261125.md)
6. 개별 설계·시나리오(`03_safety-systems/`, `04_scenarios/`)
7. 가이드·시험 기록·조사(`05_execution/`, `06_qa-release/`, `07_research/`)

## 6) 이전 폴더 → 새 폴더 (2026-11-28(토) 재구성)

2026-11-27(금)의 [D-020](01_canonical/결정-기록.md) 구성(`overview/` `research/` `design/` `experiments/` `process/` `reports/`)에서 옮겼습니다.

| 이전 | 새 위치 |
|---|---|
| `overview/` | `00_project-overview/` (옛 판 4개는 `99_archive/deprecated/`, D4 1.0판도 같은 곳) |
| `design/` | `01_canonical/`(S0) · `02_technical-design/`(아키텍처·C파트·`policies/`) · `03_safety-systems/`(위임 경계·승인 피로·D4·하네스) · `04_scenarios/`(시나리오 3종) |
| `process/` | `01_canonical/`(결정 기록·보안) · `05_execution/`(규칙·일정·CI·웹 사용법), `guides/`는 `05_execution/guides/` |
| `reports/` | `05_execution/` |
| `experiments/` | `06_qa-release/` |
| `research/` | `07_research/` (`validity/` 포함) |

이전 경로로 적힌 외부 링크(디스코드·이슈·PR 댓글)는 이 표로 찾으세요. 팀 합의 ⬜(제안 구조, 결정 [D-021](01_canonical/결정-기록.md)).
