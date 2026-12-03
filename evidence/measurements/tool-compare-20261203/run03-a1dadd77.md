# L2 도구 비교 시험 — 실제 AWS(소유자 개인 계정, ap-southeast-2) 실행 2026-12-03 02:38(UTC)

> **정정**: 이 실행의 `explorer` 시간값은 쓰지 않는다. 세 자원을 모두 만든 뒤에야 조회를 시작해 지연이 아니다(열째 실행에서 다시 쟀다).

실행 번호 `a1dadd77`. 키·계정 번호는 기록하지 않았다. 아래 값은 **1회 실행**이며 반복·다른 리전은 확인하지 않았다 ⬜.

| 단계 | 결과 | 남은 자원 |
|---|---|---|
| explorer | ✅ | 없음 ✅ |
| cfn_delete | ❌ Timeout: 스택 삭제: 900초 안에 끝나지 않았다 | 없음 ✅ |

## explorer 측정
```json
{
  "explorer_missing": [],
  "explorer_visible_s": {
    "ec2:snapshot": 1.8,
    "ec2:volume": 45.3,
    "logs:log-group": 77.8
  },
  "index_existing": true,
  "ours_found": {
    "ec2:snapshot": true,
    "ec2:volume": true,
    "logs:log-group": true
  },
  "ours_list_s": 1.77
}
```
- 이 리전에 Resource Explorer 인덱스가 이미 있어 그대로 썼다(만들지도 지우지도 않음). 이번 실행이 만든 것은 보기와 시험 자원뿐이다.

표기: 폴링 간격이 해상도이다(15초 단위 값은 ±15초). 우리 쪽 시간은 승인 대기를 뺀 기계 지연이다.
