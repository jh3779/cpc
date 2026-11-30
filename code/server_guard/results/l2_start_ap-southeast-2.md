# L2 C4 — 실제 AWS 접속 1회 (시작용 역할, 시드니)

실행 2026-11-30 13:20(UTC), 리전 ap-southeast-2. 키·MFA 코드는 기록하지 않았고 계정 번호는 `<ACCT>`로 가렸다.

**결과: 합격 아님 ❌**

| 항목 | 결과 |
|---|---|
| 생성(승인된 계획대로) 상태 | DEVIATION |
| 생성 뒤 재확인 이탈 | 1건 ['public_ip_missing:i-0c191ae5d6edbc10d'] |
| 인바운드 규칙 0개 | —(하지 않음) |
| 아웃바운드 443만 | —(하지 않음) |
| SSM 관리형 노드 Online | —(하지 않음) |
| SSM 세션 시작 API 성공(C4 기능 합격선) | —(하지 않음) |
| 터미널 입출력 확인(플러그인, 선택) | —(하지 않음) |
| 정리 뒤 남은 자원 | ['(조회 실패 — 남은 자원을 확인하지 못했다)'] |

## 문제점

- 배포가 정상 완료되지 않았다: DEVIATION
- 정리 뒤 남은 자원을 확인하지 못했다(조회 실패) — 보고서의 수동 정리 안내로 직접 확인한다

## 정리 중 오류

- db_instance:AccessDenied
- final_list:db_instance:AccessDenied
- final_get:sg-start-check-ssm-role-26565a28:AccessDenied

## 수동 정리 안내(이번 실행의 자원)

- 이번 계획 ID: `plan-start-check-202611301320-26565a28` — 태그 `provision-id`가 이 값인 자원만 지운다(다른 자원은 건드리지 않는다).
- 만든 자원: sg-0e7b349b2e595b946, sg-start-check-ssm-role-26565a28, sg-start-check-ssm-profile-26565a28, i-0c191ae5d6edbc10d
- 지우는 순서와 명령은 `docs/05_execution/guides/시작-시험-실행-가이드-20261127.md` 6절을 따른다(서버 → 디스크 → 프로파일 → 역할 → 보안 그룹).

## 타임라인

```
[13:20:19] 생성 시작: 계획 plan-start-check-<ACCT>-26565a28
[13:20:45] 생성 결과: DEVIATION public_ip_missing:i-0c191ae5d6edbc10d 만든 자원 4개
[13:20:45] 정리 시작(이번 계획 ID 태그가 붙은 자원만)
[13:21:47] 정리 결과: 남은 자원 1개, 오류 3건
```

## 한계

- 세션 시작 API 성공은 Session Manager가 에이전트 연결을 승인했다는 뜻이다. 터미널 입출력은 `session-manager-plugin`이 있을 때만 추가로 확인한다.
- 한 번의 실행이다(반복·다른 리전·다른 이미지는 확인하지 않았다). 요금은 단가를 확인하지 못해 금액으로 말하지 않는다 ⬜.
