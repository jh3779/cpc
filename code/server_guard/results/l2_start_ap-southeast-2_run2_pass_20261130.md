# L2 C4 — 실제 AWS 접속 1회 (시작용 역할, 시드니)

실행 2026-11-30 14:00(UTC), 리전 ap-southeast-2. 키·MFA 코드는 기록하지 않았고 계정 번호는 `<ACCT>`로 가렸다.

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

- 이번 계획 ID: `plan-start-check-202611301400-c91d45ef` — 태그 `provision-id`가 이 값인 자원만 지운다(다른 자원은 건드리지 않는다).
- 만든 자원: sg-0a567413cc8a29e92, sg-start-check-ssm-role-c91d45ef, sg-start-check-ssm-profile-c91d45ef, i-07a3ca5058d62fb67
- 지우는 순서와 명령은 `docs/05_execution/guides/시작-시험-실행-가이드-20261127.md` 6절을 따른다(서버 → 디스크 → 프로파일 → 역할 → 보안 그룹).

## 타임라인

```
[14:00:39] 생성 시작: 계획 plan-start-check-<ACCT>-c91d45ef
[14:01:11] 생성 결과: CREATED  만든 자원 4개
[14:01:12] 보안 그룹 재확인: 인바운드 0개, 아웃바운드 포트 [443]
[14:01:12] SSM 관리형 노드 등록 대기
[14:01:22] SSM 상태: Online (10.5초)
[14:01:23] SSM 세션 시작·종료 성공(세션 server-guard-l2-4ajh437e9a6kendxutb2j33acy)
[14:01:23] 터미널 입출력 확인: 하지 않음(session-manager-plugin 없음 또는 --no-plugin) — 세션 시작 API 성공까지만 확인
[14:01:23] 정리 시작(이번 계획 ID 태그가 붙은 자원만)
[14:02:41] 정리 결과: 남은 자원 0개, 오류 2건
```

## 한계

- 세션 시작 API 성공은 Session Manager가 에이전트 연결을 승인했다는 뜻이다. 터미널 입출력은 `session-manager-plugin`이 있을 때만 추가로 확인한다.
- 한 번의 실행이다(반복·다른 리전·다른 이미지는 확인하지 않았다). 요금은 단가를 확인하지 못해 금액으로 말하지 않는다 ⬜.
