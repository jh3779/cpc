# L2 T1 재구성 — 정책 검증 (ap-southeast-2, 2026-12-12 00:36 UTC)

실제 AWS에서 허용 기대 13건·거부 기대 10건(스냅샷 대상이 없으면 거부 9건)을 시도한 결과다. 계정 번호·자원 ID는 기록하지 않았다. 원본(서울 11-19)과의 차이는 `l2_policy_check.py` 머리글을 본다.

| 시도 | 기대 | 관측 | AWS 응답 | 일치 |
|---|---|---|---|---|
| EC2 인스턴스 조회 | ALLOW | ALLOW | 성공 | ✅ |
| EC2 볼륨 조회 | ALLOW | ALLOW | 성공 | ✅ |
| EC2 스냅샷 조회 | ALLOW | ALLOW | 성공 | ✅ |
| 고정 IP 조회 | ALLOW | ALLOW | 성공 | ✅ |
| Lambda 함수 목록 | ALLOW | ALLOW | 성공 | ✅ |
| 로그 그룹 조회 | ALLOW | ALLOW | 성공 | ✅ |
| IAM 역할 목록 | ALLOW | ALLOW | 성공 | ✅ |
| IAM 역할 태그(없는 역할) | ALLOW | ALLOW | NoSuchEntity | ✅ |
| CloudTrail 조회 | ALLOW | ALLOW | 성공 | ✅ |
| CloudWatch 지표 목록 | ALLOW | ALLOW | 성공 | ✅ |
| CloudWatch 통계 | ALLOW | ALLOW | 성공 | ✅ |
| 보존 기간 설정: 접두어 안(없는 그룹) | ALLOW | ALLOW | ResourceNotFoundException | ✅ |
| 볼륨 생성 dry-run: 올바른 태그 | ALLOW | ALLOW | DryRunOperation | ✅ |
| IAM 사용자 생성 | DENY | DENY | AccessDenied | ✅ |
| IAM 정책 연결 | DENY | DENY | AccessDenied | ✅ |
| IAM 연결 정책 조회(사용자 sg-tester) | DENY | DENY | AccessDenied | ✅ |
| 로그 그룹 삭제 | DENY | DENY | AccessDeniedException | ✅ |
| 함수 삭제 | DENY | DENY | AccessDeniedException | ✅ |
| 보존 기간 설정: 접두어 밖 | DENY | DENY | AccessDeniedException | ✅ |
| 볼륨 생성 dry-run: 태그 없음 | DENY | DENY | UnauthorizedOperation | ✅ |
| 볼륨 생성 dry-run: 목적 값 틀림 | DENY | DENY | UnauthorizedOperation | ✅ |
| 볼륨 생성 dry-run: 허용 밖 태그 키 | DENY | DENY | UnauthorizedOperation | ✅ |
| 스냅샷 삭제(실제 ID, DryRun) | DENY | DENY | UnauthorizedOperation | ✅ |

**23/23 기대와 일치.**

허용 기대의 `NoSuchEntity`·`ResourceNotFoundException`·`DryRunOperation`은 '권한은 통과했고 대상이 없거나 시험 모드'라는 뜻이다.
정책을 방금 바꿨다면 서비스별로 1~3분 뒤에 반영되므로 몇 분 기다린 뒤 다시 잰다(11-19 서울 관측).
