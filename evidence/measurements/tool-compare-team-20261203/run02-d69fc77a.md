# L2 도구 비교 시험 — 실제 AWS(팀 시험 계정, ap-southeast-2) 실행 2026-12-03 11:55(UTC)

실행 번호 `d69fc77a`. 키·계정 번호는 기록하지 않았다. 아래 값은 **1회 실행**이며 반복·다른 리전은 확인하지 않았다 ⬜.

| 단계 | 결과 | 남은 자원 |
|---|---|---|
| backup_restore | ✅ | 없음 ✅ |

## backup_restore 측정
```json
{
  "aws_backup_job_s": 77.8,
  "aws_restore_job_s": 76.9,
  "aws_total_s": 154.7,
  "ours_check_reason": "",
  "ours_check_verdict": "SUCCEEDED/shallow",
  "ours_check_verdict_s": 2.48,
  "ours_restore_available_s": 6.2,
  "ours_snapshot_s": 42.4,
  "ours_total_s": 48.6
}
```

표기: 폴링 간격이 해상도이다(15초 단위 값은 ±15초). 우리 쪽 시간은 승인 대기를 뺀 기계 지연이다.

팀 계정 실행 원장: 시작 2/5번째.
