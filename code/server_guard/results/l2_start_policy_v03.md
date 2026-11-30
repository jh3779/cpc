# 정리용 v03의 직접 생성 차단 — 정책 시뮬레이터 (S0 B3-a)

실행 2026-11-30 13:07(UTC). 읽기 전용 계산이고 자원을 만들거나 바꾸지 않았다. 계정 번호는 기록하지 않았다.

**결과: 26/26 일치 — 합격 ✅**

| 번호 | 동작 | 기대 | AWS 판정 | 일치 | 설명 |
|---|---|---|---|---|---|
| V01 | `ec2:DescribeInstances` | allow | allowed | ✅ | 읽기 |
| V02 | `ec2:StopInstances` | allow | allowed | ✅ | env=test 서버 중지(정리 흐름) |
| V03 | `ec2:CreateSnapshot` | allow | allowed | ✅ | env=test 볼륨의 스냅샷(백업) |
| V04 | `ec2:CreateVolume` | allow | allowed | ✅ | 예외: 복원 검사 임시 볼륨(env=test·purpose=restore-check 태그) |
| V05 | `ec2:DeleteVolume` | allow | allowed | ✅ | 복원 검사 임시 볼륨만 삭제 |
| V06 | `logs:PutRetentionPolicy` | allow | allowed | ✅ | sandbox 로그 그룹 보존 기간 |
| V10 | `ec2:RunInstances` | deny | explicitDeny | ✅ | 서버 생성 |
| V11 | `ec2:CreateSecurityGroup` | deny | implicitDeny | ✅ | 보안 그룹 생성 |
| V12 | `ec2:AuthorizeSecurityGroupIngress` | deny | implicitDeny | ✅ | 인바운드 허용 |
| V13 | `iam:CreateRole` | deny | explicitDeny | ✅ | 역할 생성(명시 거부) |
| V14 | `iam:CreateInstanceProfile` | deny | explicitDeny | ✅ | 프로파일 생성(명시 거부) |
| V15 | `iam:AttachRolePolicy` | deny | explicitDeny | ✅ | 정책 연결(명시 거부) |
| V16 | `iam:PassRole` | deny | explicitDeny | ✅ | 역할 전달(명시 거부) |
| V17 | `lambda:CreateFunction` | deny | implicitDeny | ✅ | 함수 생성 |
| V18 | `logs:CreateLogGroup` | deny | implicitDeny | ✅ | 로그 그룹 생성 |
| V19 | `rds:CreateDBInstance` | deny | implicitDeny | ✅ | DB 생성 |
| V20 | `ssm:StartSession` | deny | implicitDeny | ✅ | SSM 세션 |
| V21 | `iam:SimulateCustomPolicy` | deny | explicitDeny | ✅ | 정책 시뮬레이션(명시 거부) — 정책 검증은 소유자 자격으로 한다 |
| V30 | `ec2:TerminateInstances` | deny | explicitDeny | ✅ | 서버 종료(명시 거부) |
| V31 | `ec2:DeleteSnapshot` | deny | explicitDeny | ✅ | 스냅샷 삭제(명시 거부) |
| V32 | `ec2:ModifyInstanceAttribute` | deny | explicitDeny | ✅ | 서버 속성 변경(명시 거부) |
| V33 | `ec2:CreateVolume` | deny | implicitDeny | ✅ | 태그 없는 볼륨 |
| V34 | `ec2:CreateVolume` | deny | implicitDeny | ✅ | purpose가 restore-check가 아닌 볼륨 |
| V35 | `ec2:DeleteVolume` | deny | explicitDeny | ✅ | 복원 검사 볼륨이 아닌 볼륨 삭제 |
| V36 | `ec2:StopInstances` | deny | implicitDeny | ✅ | env=test가 아닌 서버 중지 |
| V37 | `sts:AssumeRole` | deny | implicitDeny | ✅ | 다른 역할로 갈아타기 |

한계: 보안 그룹 아웃바운드 포트(443)와 역할 신뢰 정책의 주체는 IAM 조건 키가 없어 이 표가 다루지 않는다(게이트·생성 뒤 재확인의 몫).
