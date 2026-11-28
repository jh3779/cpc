# 문서 지도

프로젝트 문서는 **목적별 폴더**로 나뉘어 있습니다. 처음 읽는다면 저장소 루트의 [`README.md`](../README.md)와 [`PLAN.md`](../PLAN.md)부터 보고, 아래에서 필요한 폴더로 들어가세요.
파일 이름·날짜·버전 규칙은 [문서 작성 규칙](05_execution/문서-규칙.md)을 따릅니다(폴더 이름은 영문 소문자, 파일 이름은 한글-하이픈).

| 폴더 | 무엇이 있나 | 대표 문서 |
|---|---|---|
| [`overview/`](overview/) | 기획·개요: 주제 제안서(v01~v03), 문제 정의, 초기 기획안, 쉬운 용어 사전 | [주제 제안 v03](00_project-overview/주제-제안-v03-20261120.md) · [용어 사전](00_project-overview/용어-사전.md) |
| [`research/`](07_research/) | 조사·근거: 타당성 조사(`research/validity/`), 인터뷰, 기성 도구 비교, 강사 피드백·멘토링, GCP 자료, 시험하지 않은 실험 목록 | [타당성 종합](07_research/validity/00-타당성-종합-20261120.md) |
| [`design/`](design/) | 설계·사양: 시작 구현 S0, 에이전트 아키텍처, 위임 경계, 승인 피로, 하네스, 시나리오, D4 자율 수준. 최소 권한 정책 JSON은 `policies/` | [S0](01_canonical/S0-시작-구현-인터페이스-성공기준-20261125.md) · [위임 경계](03_safety-systems/위임-경계-20261120.md) |
| [`experiments/`](06_qa-release/) | 시험 기록: GCP 실행 시험, 게이트·공유 역할 시험 (자동 실측 결과는 저장소 루트의 [`evidence/measurements/`](../evidence/measurements/)) | [GCP 실행 시험 기록](06_qa-release/GCP-실행시험-기록-20261123.md) |
| [`process/`](process/) | 협업 규칙: 브랜치·리뷰·문서 작성·결정 기록·역할과 일정·보안·CI·웹 사용법. 실행·협업 가이드는 `guides/` | [결정 기록](01_canonical/결정-기록.md) · [역할과 일정](05_execution/역할과-일정.md) |
| [`reports/`](05_execution/) | 체크포인트(팀용 쉬운 말 보고서)와 발표 대본 | [체크포인트 11-20](05_execution/체크포인트-20261120.md) |

**자주 찾는 문서**
- 병합·승인 규칙: [CONTRIBUTING](../CONTRIBUTING.md) → [브랜치 규칙](05_execution/브랜치-규칙.md) · [리뷰 가이드](05_execution/리뷰-가이드.md)
- 실제 AWS 시험 실행 설정: [L2 실행기 설정 가이드](05_execution/guides/L2-실행기-설정-가이드-20261126.md)
- 코드 협업(담당·인터페이스): [코드 협업 가이드](05_execution/guides/코드-협업-가이드-20261125.md)

**폴더를 나눈 기준(2026-11-27(금) 재구성)**: 이전에는 설계·조사·시나리오·정책 JSON이 `alternatives/` 하나에 섞여 있었습니다. 이번에 목적별로 나눴고 파일 이름은 바꾸지 않았습니다. 팀 합의 ⬜(제안 구조).
