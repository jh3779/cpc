# L2 C4 — 실제 AWS 접속 1회 (시작용 역할, 시드니)

실행 2026-12-01 01:58(UTC), 리전 ap-southeast-2. 키·MFA 코드는 기록하지 않았고 계정 번호는 `<ACCT>`로 가렸다.

**결과: 합격 ✅**

| 항목 | 결과 |
|---|---|
| 생성(승인된 계획대로) 상태 | CREATED |
| 생성 뒤 재확인 이탈 | 0건 ✅ |
| 인바운드 규칙 0개 | ✅ |
| 아웃바운드 443만 | ✅ |
| SSM 관리형 노드 Online | ✅ (10.5초) |
| SSM 세션 시작 API 성공(C4 기능 합격선) | ✅ |
| 터미널 입출력 확인(플러그인, 선택) | —(하지 않음) |
| 정리 뒤 남은 자원 | 0개 ✅ |

## 정리 중 오류

- db_instance:AccessDenied
- final_list:db_instance:AccessDenied

## 수동 정리 안내(이번 실행의 자원)

- 이번 계획 ID: `plan-start-check-202612010158-378a543c` — 태그 `provision-id`가 이 값인 자원만 지운다(다른 자원은 건드리지 않는다).
- 만든 자원: sg-02119c6ad574ff799, sg-start-check-ssm-role-378a543c, sg-start-check-ssm-profile-378a543c, i-06aefe07e14d4afde
- 지우는 순서와 명령은 `docs/05_execution/guides/시작-시험-실행-가이드-20261127.md` 6절을 따른다(서버 → 디스크 → 프로파일 → 역할 → 보안 그룹).

## 타임라인

```
[01:58:36] 생성 시작: 계획 plan-start-check-<ACCT>-378a543c
[01:59:08] 생성 결과: CREATED  만든 자원 4개
[01:59:09] 보안 그룹 재확인: 인바운드 0개, 아웃바운드 포트 [443]
[01:59:09] SSM 관리형 노드 등록 대기
[01:59:19] SSM 상태: Online (10.5초)
[01:59:20] SSM 세션 시작·종료 성공(세션 server-guard-l2-jskntt6j5oa268jkc3rfyqzrrq)
[01:59:20] 터미널 입출력 확인: 하지 않음(session-manager-plugin 없음 또는 --no-plugin) — 세션 시작 API 성공까지만 확인
[01:59:20] 정리 시작(이번 계획 ID 태그가 붙은 자원만)
[02:00:39] 정리 결과: 남은 자원 0개, 오류 2건
```

## 한계

- 세션 시작 API 성공은 Session Manager가 에이전트 연결을 승인했다는 뜻이다. 터미널 입출력은 `session-manager-plugin`이 있을 때만 추가로 확인한다.
- 한 번의 실행이다(반복·다른 리전·다른 이미지는 확인하지 않았다). 요금은 단가를 확인하지 못해 금액으로 말하지 않는다 ⬜.

## 실행 코드 정보 (사후 기록 — 실행기가 자동으로 적은 값이 아님)

- **코드 리비전: `2122b77`** (로컬 브랜치 `chore/c4-rerun-candidate` = 구조 정리 PR #139의 7커밋(머리 `a311def`) + 최적화 3커밋: `provision` 만료 탐지 분리, MCP·LangGraph 분해, `l2_start_check` 분해).
- **작업 트리 상태**: 소스·시험 파일(`code/server_guard/src`·`tests`)의 추적 파일 변경 없음 — 실행 뒤 `git diff 2122b77 -- code/server_guard/src code/server_guard/tests`가 비어 있음을 확인했다(✅). 변경된 추적 파일은 실행 결과 파일(이 보고서·감사 기록·`l2_start_policy.md`)뿐이고, 추적하지 않는 로컬 파일이 있었다(이전 실행의 의도 기록·잠금 4개, `l2_env.sh`).
- **한계**: 실행기가 리비전·미저장 변경 여부를 보고서에 자동으로 기록하지 않아 이 절은 실행 뒤 사람이 확인해 적었다(후속 후보: 보고서에 SHA와 변경 여부 자동 기록). 이 리비전은 **#139 머리(`a311def`)가 아니며 #139 단독 실행은 확인하지 않았다 ⬜**.
- 같은 실행의 정책 검증 결과는 `l2_start_policy.md`(147/147)에 있다.
