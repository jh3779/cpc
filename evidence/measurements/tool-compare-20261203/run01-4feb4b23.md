# L2 도구 비교 시험 — 실제 AWS(소유자 개인 계정, ap-southeast-2) 실행 2026-12-03 02:22(UTC)

실행 번호 `4feb4b23`. 키·계정 번호는 기록하지 않았다. 아래 값은 **1회 실행**이며 반복·다른 리전은 확인하지 않았다 ⬜.

| 단계 | 결과 | 남은 자원 |
|---|---|---|
| explorer | 건너뜀: 이 리전에 Resource Explorer 인덱스가 이미 있다 — 처음부터 있던 것은 건드리지 않는다 | 없음 ✅ |
| cfn_delete | ❌ RuntimeError: 스택 생성이 ROLLBACK_FAILED로 끝났다 | 스택 sgcmp-4feb4b23-stack (AccessDenied) |

표기: 폴링 간격이 해상도이다(15초 단위 값은 ±15초). 우리 쪽 시간은 승인 대기를 뺀 기계 지연이다.
