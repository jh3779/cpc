# L2 도구 비교 시험 — 실제 AWS(소유자 개인 계정, ap-southeast-2) 실행 2026-12-03 05:36(UTC)

실행 번호 `38cdcb7d`. 키·계정 번호는 기록하지 않았다. 아래 값은 **1회 실행**이며 반복·다른 리전은 확인하지 않았다 ⬜.

| 단계 | 결과 | 남은 자원 |
|---|---|---|
| explorer | ✅ | 없음 ✅ |
| backup_restore | ✅ | 없음 ✅ |

## explorer 측정
```json
{
  "explorer_first_check": [],
  "explorer_missing": [],
  "explorer_visible_s": {
    "ec2:snapshot": 8.6,
    "ec2:volume": 18.2,
    "logs:log-group": 119.4
  },
  "index_existing": true,
  "ours_first_check": [
    "ec2:snapshot",
    "ec2:volume",
    "logs:log-group"
  ],
  "ours_found": {
    "ec2:snapshot": true,
    "ec2:volume": true,
    "logs:log-group": true
  },
  "ours_list_s": 2.31,
  "ours_visible_s": {
    "ec2:snapshot": 2.6,
    "ec2:volume": 4.3,
    "logs:log-group": 3.4
  },
  "poll_interval_s": 5.0
}
```
- 이 리전에 Resource Explorer 인덱스가 이미 있어 그대로 썼다(만들지도 지우지도 않음). 이번 실행이 만든 것은 보기와 시험 자원뿐이다.

## backup_restore 측정
```json
{
  "aws_backup_job_s": 63.1,
  "aws_restore_job_s": 77.2,
  "aws_total_s": 140.3,
  "ours_check_reason": "",
  "ours_check_verdict": "SUCCEEDED/shallow",
  "ours_check_verdict_s": 2.28,
  "ours_restore_available_s": 6.4,
  "ours_snapshot_s": 33.6,
  "ours_total_s": 40.0
}
```

표기: 폴링 간격이 해상도이다(15초 단위 값은 ±15초). 우리 쪽 시간은 승인 대기를 뺀 기계 지연이다.
