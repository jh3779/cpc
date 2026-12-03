# L2 도구 비교 시험 — 실제 AWS(소유자 개인 계정, ap-southeast-2) 실행 2026-12-03 05:15(UTC)

> **주의**: `ours_snapshot_s`는 AWS Backup이 먼저 스냅샷을 뜬 같은 볼륨에서 잰 값이다(순서 편향 가능, 열째 실행은 새 볼륨).

실행 번호 `ee09edb8`. 키·계정 번호는 기록하지 않았다. 아래 값은 **1회 실행**이며 반복·다른 리전은 확인하지 않았다 ⬜.

| 단계 | 결과 | 남은 자원 |
|---|---|---|
| backup_restore | ✅ | 없음 ✅ |

## backup_restore 측정
```json
{
  "aws_backup_job_s": 62.6,
  "aws_restore_job_s": 77.2,
  "aws_total_s": 139.8,
  "ours_check_reason": "",
  "ours_check_verdict": "SUCCEEDED/shallow",
  "ours_check_verdict_s": 2.62,
  "ours_restore_available_s": 6.4,
  "ours_snapshot_s": 53.2,
  "ours_total_s": 59.6
}
```

표기: 폴링 간격이 해상도이다(15초 단위 값은 ±15초). 우리 쪽 시간은 승인 대기를 뺀 기계 지연이다.
