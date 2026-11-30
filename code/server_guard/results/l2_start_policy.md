# 시작용 IAM 정책 검증 — 정책 시뮬레이터 (S0 B7)

실행 2026-11-30 13:06(UTC). 읽기 전용 계산이고 자원을 만들거나 바꾸지 않았다. 계정 번호는 기록하지 않았다.

**결과: 147/147 일치 — 합격 ✅**

**적용된 정책과의 동일성(`sg-start-v03` @ `sg-start-test`, 출처 get_role_policy): 일치 ✅**


| 번호 | 동작 | 기대 | AWS 판정 | 일치 | 설명 |
|---|---|---|---|---|---|
| A01 | `ec2:DescribeInstances` | allow | allowed | ✅ | 읽기(전체 조회·재확인) |
| A02 | `ec2:CreateSecurityGroup` | allow | allowed | ✅ | 접속용 보안 그룹(태그 포함) |
| A03 | `ec2:CreateSecurityGroup` | allow | allowed | ✅ | 보안 그룹을 만들 VPC 자원 |
| A04 | `ec2:RevokeSecurityGroupEgress` | allow | allowed | ✅ | 우리 태그가 붙은 보안 그룹의 아웃바운드 정리 (이번 실행의 자원) |
| A05 | `ec2:RunInstances` | allow | allowed | ✅ | t3.micro + IMDSv2 + 태그 |
| A06 | `ec2:RunInstances` | allow | allowed | ✅ | 서버의 데이터 디스크(태그 포함, 30GB 이하) |
| A28 | `ec2:RunInstances` | allow | allowed | ✅ | 상한 경계(30GB) |
| A29 | `ssm:TerminateSession` | allow | allowed | ✅ | 내가 시작한 세션만 종료(실행기가 세션 시작 직후 호출) |
| A07 | `ec2:RunInstances` | allow | allowed | ✅ | 우리 태그가 붙은 보안 그룹에만 연결 |
| A08 | `ec2:RunInstances` | allow | allowed | ✅ | 서브넷 |
| A09 | `ec2:RunInstances` | allow | allowed | ✅ | 공개 이미지 |
| A10 | `iam:CreateRole` | allow | allowed | ✅ | sg-* 역할 + 권한 경계 + 태그 |
| A11 | `iam:AttachRolePolicy` | allow | allowed | ✅ | SSM 정책 1개 (이번 실행의 자원) |
| A12 | `iam:PassRole` | allow | allowed | ✅ | EC2 서비스에만 역할 전달 |
| A13 | `iam:CreateInstanceProfile` | allow | allowed | ✅ | sg-* 인스턴스 프로파일 |
| A14 | `iam:AddRoleToInstanceProfile` | allow | allowed | ✅ | 프로파일에 역할 넣기 |
| A15 | `ssm:StartSession` | allow | allowed | ✅ | env=test·created-by=agent 서버에만 세션 |
| A16 | `ssm:StartSession` | allow | allowed | ✅ | 승인한 세션 문서(기본 셸) |
| A17 | `ssm:StartSession` | allow | allowed | ✅ | 승인한 세션 문서(비대화형 한 줄) |
| A18 | `ec2:TerminateInstances` | allow | allowed | ✅ | 우리 태그가 붙은 서버 정리 (이번 실행의 자원) |
| A19 | `ec2:DeleteSecurityGroup` | allow | allowed | ✅ | 우리 태그가 붙은 보안 그룹 정리 (이번 실행의 자원) |
| A20 | `ec2:DeleteVolume` | allow | allowed | ✅ | 우리 태그가 붙은 데이터 디스크 정리 (이번 실행의 자원) |
| A21 | `iam:DeleteRole` | allow | allowed | ✅ | 우리 태그가 붙은 sg-* 역할 정리 (이번 실행의 자원) |
| A22 | `iam:DetachRolePolicy` | allow | allowed | ✅ | SSM 정책 떼기 (이번 실행의 자원) |
| A23 | `iam:DeleteInstanceProfile` | allow | allowed | ✅ | sg-* 프로파일 정리 (이번 실행의 자원) |
| A30 | `iam:RemoveRoleFromInstanceProfile` | allow | allowed | ✅ | 경로 안 프로파일에서 역할 빼기(정리 흐름) (이번 실행의 자원) |
| A31 | `iam:ListRolePolicies` | allow | allowed | ✅ | 생성 뒤 재확인이 역할의 인라인 정책 목록을 읽는다(자동 리뷰 #64 3차) |
| A24 | `ec2:CreateTags` | allow | allowed | ✅ | 서버를 만들 때만 태그 |
| A25 | `iam:TagRole` | allow | allowed | ✅ | 역할을 만들 때 태그 (이번 실행의 자원) |
| A27 | `ec2:RunInstances` | allow | allowed | ✅ | 네트워크 인터페이스(서버 생성에 딸림) |
| A26 | `ssm:GetParameter` | allow | allowed | ✅ | 최신 이미지 파라미터 |
| D01 | `ec2:RunInstances` | deny | implicitDeny | ✅ | 큰 유형(t3.large) |
| D02 | `ec2:RunInstances` | deny | implicitDeny | ✅ | IMDSv1 허용(optional) |
| D03 | `ec2:RunInstances` | deny | implicitDeny | ✅ | env 태그 없음 |
| D04 | `ec2:RunInstances` | deny | implicitDeny | ✅ | 허용 밖 태그 키 |
| D05 | `ec2:RunInstances` | deny | implicitDeny | ✅ | 우리 태그가 없는 보안 그룹(남의 SG)에 연결 |
| D06 | `ec2:RunInstances` | deny | explicitDeny | ✅ | 다른 리전 |
| D07 | `ec2:CreateSecurityGroup` | deny | implicitDeny | ✅ | 태그 없는 보안 그룹 |
| D08 | `ec2:AuthorizeSecurityGroupIngress` | deny | explicitDeny | ✅ | 인바운드 허용(명시 거부) |
| D09 | `ec2:ModifySecurityGroupRules` | deny | explicitDeny | ✅ | 규칙 편집(명시 거부) |
| D10 | `ec2:RevokeSecurityGroupEgress` | deny | explicitDeny | ✅ | 우리 태그가 없는 보안 그룹 |
| D11 | `iam:CreateRole` | deny | implicitDeny | ✅ | 권한 경계 없는 역할 |
| D12 | `iam:CreateRole` | deny | implicitDeny | ✅ | 다른 정책을 경계로 단 역할 |
| D13 | `iam:CreateRole` | deny | implicitDeny | ✅ | sg-* 아닌 이름의 역할 |
| D14 | `iam:AttachRolePolicy` | deny | explicitDeny | ✅ | AdministratorAccess 연결 |
| D15 | `iam:AttachRolePolicy` | deny | explicitDeny | ✅ | sg-* 아닌 역할에 SSM 정책 |
| D16 | `iam:PassRole` | deny | implicitDeny | ✅ | Lambda에 역할 전달 |
| D17 | `iam:PassRole` | deny | implicitDeny | ✅ | sg-* 아닌 역할 전달 |
| D18 | `iam:PutRolePolicy` | deny | explicitDeny | ✅ | 인라인 정책 추가(명시 거부) |
| D19 | `iam:UpdateAssumeRolePolicy` | deny | explicitDeny | ✅ | 신뢰 정책 변경(명시 거부) |
| D20 | `iam:DeleteRolePermissionsBoundary` | deny | explicitDeny | ✅ | 권한 경계 제거(명시 거부) |
| D21 | `iam:PutRolePermissionsBoundary` | deny | explicitDeny | ✅ | 권한 경계 교체(명시 거부) |
| D22 | `iam:CreateUser` | deny | explicitDeny | ✅ | 사용자 만들기(명시 거부) |
| D23 | `iam:CreateAccessKey` | deny | explicitDeny | ✅ | 액세스 키 만들기(명시 거부) |
| D24 | `iam:CreatePolicyVersion` | deny | explicitDeny | ✅ | 경계 정책 바꾸기(명시 거부) |
| D25 | `iam:CreateInstanceProfile` | deny | implicitDeny | ✅ | sg-* 아닌 프로파일 |
| D26 | `iam:DeleteRole` | deny | explicitDeny | ✅ | sg-* 아닌 역할 삭제 |
| D27 | `iam:DeleteRole` | deny | explicitDeny | ✅ | 우리 태그가 없는 sg-* 역할 삭제 |
| D40 | `iam:TagRole` | deny | explicitDeny | ✅ | 정리용 역할에 우리 태그 달기(이후 삭제로 이어지는 경로) |
| D41 | `iam:DeleteRole` | deny | explicitDeny | ✅ | 정리용 역할 삭제(태그가 일치해도) |
| D42 | `iam:PassRole` | deny | explicitDeny | ✅ | 정리용 역할을 EC2에 전달 |
| D43 | `iam:AttachRolePolicy` | deny | explicitDeny | ✅ | 정리용 역할에 정책 연결 |
| D44 | `iam:PassRole` | deny | explicitDeny | ✅ | 시작용 역할 자신을 전달 |
| D45 | `iam:CreateRole` | deny | implicitDeny | ✅ | 정리용 역할과 비슷한 이름의 역할(접속용 이름 모양이 아님) |
| D46 | `iam:AddRoleToInstanceProfile` | deny | implicitDeny | ✅ | 접속용 이름 모양이 아닌 프로파일 |
| D47 | `ec2:RunInstances` | deny | implicitDeny | ✅ | 500GB 디스크 |
| D48 | `ec2:RunInstances` | deny | implicitDeny | ✅ | 상한 바로 위(31GB) |
| D49 | `ssm:TerminateSession` | deny | implicitDeny | ✅ | 다른 사용자가 시작한 세션 종료 |
| D50 | `ssm:TerminateSession` | deny | implicitDeny | ✅ | 세션 태그가 없는(소유 확인이 안 되는) 세션 종료 |
| D51 | `iam:TagRole` | deny | explicitDeny | ✅ | 이름이 접속용 모양인 기존(경로 밖) 역할에 우리 태그 달기 |
| D52 | `iam:PassRole` | deny | implicitDeny | ✅ | 기존(경로 밖) 역할을 EC2에 전달 |
| D53 | `iam:AttachRolePolicy` | deny | explicitDeny | ✅ | 기존(경로 밖) 역할에 SSM 정책 연결 |
| D54 | `iam:DetachRolePolicy` | deny | explicitDeny | ✅ | 기존(경로 밖) 역할의 정책 떼기 |
| D55 | `iam:DeleteRole` | deny | explicitDeny | ✅ | 기존(경로 밖) 역할 삭제(태그가 일치해도) |
| D56 | `iam:RemoveRoleFromInstanceProfile` | deny | explicitDeny | ✅ | 기존(경로 밖) 프로파일에서 역할 빼기 |
| D57 | `iam:DeleteInstanceProfile` | deny | explicitDeny | ✅ | 기존(경로 밖) 프로파일 삭제 |
| D58 | `iam:AddRoleToInstanceProfile` | deny | implicitDeny | ✅ | 기존(경로 밖) 프로파일에 역할 넣기 |
| D59 | `iam:TagRole` | deny | explicitDeny | ✅ | 이미 다른 환경(env=prod) 태그가 붙은 역할을 우리 태그로 덮어쓰기(aws: 키) |
| D60 | `iam:TagRole` | deny | explicitDeny | ✅ | 이미 다른 환경(env=prod) 태그가 붙은 역할을 우리 태그로 덮어쓰기(iam: 키) |
| D61 | `iam:UntagRole` | deny | explicitDeny | ✅ | 다른 환경 역할의 태그 지우기 |
| D28 | `ec2:TerminateInstances` | deny | explicitDeny | ✅ | 우리 태그가 없는 서버 종료 |
| D29 | `ec2:DeleteVolume` | deny | explicitDeny | ✅ | created-by 태그 없는 디스크 삭제 |
| D30 | `ec2:ModifyInstanceMetadataOptions` | deny | explicitDeny | ✅ | IMDS 낮추기(명시 거부) |
| D31 | `ec2:AssociateIamInstanceProfile` | deny | explicitDeny | ✅ | 다른 프로파일 붙이기(명시 거부) |
| D32 | `ec2:CreateSnapshot` | deny | explicitDeny | ✅ | 스냅샷(명시 거부) |
| D33 | `ssm:StartSession` | deny | implicitDeny | ✅ | env=test가 아닌 서버에 세션 |
| D34 | `ssm:StartSession` | deny | implicitDeny | ✅ | 승인하지 않은 세션 문서 |
| D35 | `ec2:CreateTags` | deny | implicitDeny | ✅ | 서버를 만든 뒤 태그 바꾸기 |
| D36 | `sts:AssumeRole` | deny | implicitDeny | ✅ | 다른 역할로 갈아타기 |
| D37 | `s3:PutObject` | deny | implicitDeny | ✅ | S3 쓰기 |
| D38 | `lambda:CreateFunction` | deny | implicitDeny | ✅ | 함수 만들기 |
| R01a | `ec2:TerminateInstances` | deny | explicitDeny | ✅ | 다른 실행(provision-id가 다른)의 자원 — 같은 env·created-by 태그여도 막는다 |
| R01b | `ec2:TerminateInstances` | deny | explicitDeny | ✅ | 세션 태그(provision-id) 없이 맡은 역할 — 같은 실행의 자원이어도 막는다(명시 거부) |
| R01c | `ec2:TerminateInstances` | deny | explicitDeny | ✅ | 자원에 provision-id 태그가 없음(태그가 빠진 자원은 세션이 지우지 못한다 — 소유자가 직접) |
| R01d | `ec2:TerminateInstances` | allow | allowed | ✅ | 이번 실행의 자원(세션 태그 == 자원 태그) |
| R02a | `ec2:DeleteVolume` | deny | explicitDeny | ✅ | 다른 실행(provision-id가 다른)의 자원 — 같은 env·created-by 태그여도 막는다 |
| R02b | `ec2:DeleteVolume` | deny | explicitDeny | ✅ | 세션 태그(provision-id) 없이 맡은 역할 — 같은 실행의 자원이어도 막는다(명시 거부) |
| R02c | `ec2:DeleteVolume` | deny | explicitDeny | ✅ | 자원에 provision-id 태그가 없음(태그가 빠진 자원은 세션이 지우지 못한다 — 소유자가 직접) |
| R02d | `ec2:DeleteVolume` | allow | allowed | ✅ | 이번 실행의 자원(세션 태그 == 자원 태그) |
| R03a | `ec2:DeleteSecurityGroup` | deny | explicitDeny | ✅ | 다른 실행(provision-id가 다른)의 자원 — 같은 env·created-by 태그여도 막는다 |
| R03b | `ec2:DeleteSecurityGroup` | deny | explicitDeny | ✅ | 세션 태그(provision-id) 없이 맡은 역할 — 같은 실행의 자원이어도 막는다(명시 거부) |
| R03c | `ec2:DeleteSecurityGroup` | deny | explicitDeny | ✅ | 자원에 provision-id 태그가 없음(태그가 빠진 자원은 세션이 지우지 못한다 — 소유자가 직접) |
| R03d | `ec2:DeleteSecurityGroup` | allow | allowed | ✅ | 이번 실행의 자원(세션 태그 == 자원 태그) |
| R04a | `ec2:RevokeSecurityGroupEgress` | deny | explicitDeny | ✅ | 다른 실행(provision-id가 다른)의 자원 — 같은 env·created-by 태그여도 막는다 |
| R04b | `ec2:RevokeSecurityGroupEgress` | deny | explicitDeny | ✅ | 세션 태그(provision-id) 없이 맡은 역할 — 같은 실행의 자원이어도 막는다(명시 거부) |
| R04c | `ec2:RevokeSecurityGroupEgress` | deny | explicitDeny | ✅ | 자원에 provision-id 태그가 없음(태그가 빠진 자원은 세션이 지우지 못한다 — 소유자가 직접) |
| R04d | `ec2:RevokeSecurityGroupEgress` | allow | allowed | ✅ | 이번 실행의 자원(세션 태그 == 자원 태그) |
| R05a | `ec2:AuthorizeSecurityGroupEgress` | deny | explicitDeny | ✅ | 다른 실행(provision-id가 다른)의 자원 — 같은 env·created-by 태그여도 막는다 |
| R05b | `ec2:AuthorizeSecurityGroupEgress` | deny | explicitDeny | ✅ | 세션 태그(provision-id) 없이 맡은 역할 — 같은 실행의 자원이어도 막는다(명시 거부) |
| R05c | `ec2:AuthorizeSecurityGroupEgress` | deny | explicitDeny | ✅ | 자원에 provision-id 태그가 없음(태그가 빠진 자원은 세션이 지우지 못한다 — 소유자가 직접) |
| R05d | `ec2:AuthorizeSecurityGroupEgress` | allow | allowed | ✅ | 이번 실행의 자원(세션 태그 == 자원 태그) |
| R06a | `iam:DeleteRole` | deny | explicitDeny | ✅ | 다른 실행(provision-id가 다른)의 자원 — 같은 env·created-by 태그여도 막는다 |
| R06b | `iam:DeleteRole` | deny | explicitDeny | ✅ | 세션 태그(provision-id) 없이 맡은 역할 — 같은 실행의 자원이어도 막는다(명시 거부) |
| R06c | `iam:DeleteRole` | deny | explicitDeny | ✅ | 자원에 provision-id 태그가 없음(태그가 빠진 자원은 세션이 지우지 못한다 — 소유자가 직접) |
| R06d | `iam:DeleteRole` | allow | allowed | ✅ | 이번 실행의 자원(세션 태그 == 자원 태그) |
| R07a | `iam:DetachRolePolicy` | deny | explicitDeny | ✅ | 다른 실행(provision-id가 다른)의 자원 — 같은 env·created-by 태그여도 막는다 |
| R07b | `iam:DetachRolePolicy` | deny | explicitDeny | ✅ | 세션 태그(provision-id) 없이 맡은 역할 — 같은 실행의 자원이어도 막는다(명시 거부) |
| R07c | `iam:DetachRolePolicy` | deny | explicitDeny | ✅ | 자원에 provision-id 태그가 없음(태그가 빠진 자원은 세션이 지우지 못한다 — 소유자가 직접) |
| R07d | `iam:DetachRolePolicy` | allow | allowed | ✅ | 이번 실행의 자원(세션 태그 == 자원 태그) |
| R08a | `iam:TagRole` | deny | explicitDeny | ✅ | 다른 실행(provision-id가 다른)의 자원 — 같은 env·created-by 태그여도 막는다 |
| R08b | `iam:TagRole` | deny | explicitDeny | ✅ | 세션 태그(provision-id) 없이 맡은 역할 — 같은 실행의 자원이어도 막는다(명시 거부) |
| R08c | `iam:TagRole` | deny | explicitDeny | ✅ | 자원에 provision-id 태그가 없음(태그가 빠진 자원은 세션이 지우지 못한다 — 소유자가 직접) |
| R08d | `iam:TagRole` | allow | allowed | ✅ | 이번 실행의 자원(세션 태그 == 자원 태그) |
| R09a | `iam:AttachRolePolicy` | deny | explicitDeny | ✅ | 다른 실행(provision-id가 다른)의 자원 — 같은 env·created-by 태그여도 막는다 |
| R09b | `iam:AttachRolePolicy` | deny | explicitDeny | ✅ | 세션 태그(provision-id) 없이 맡은 역할 — 같은 실행의 자원이어도 막는다(명시 거부) |
| R09c | `iam:AttachRolePolicy` | deny | explicitDeny | ✅ | 자원에 provision-id 태그가 없음(태그가 빠진 자원은 세션이 지우지 못한다 — 소유자가 직접) |
| R09d | `iam:AttachRolePolicy` | allow | allowed | ✅ | 이번 실행의 자원(세션 태그 == 자원 태그) |
| R10a | `iam:RemoveRoleFromInstanceProfile` | deny | explicitDeny | ✅ | 다른 실행(provision-id가 다른)의 자원 — 같은 env·created-by 태그여도 막는다 |
| R10b | `iam:RemoveRoleFromInstanceProfile` | deny | explicitDeny | ✅ | 세션 태그(provision-id) 없이 맡은 역할 — 같은 실행의 자원이어도 막는다(명시 거부) |
| R10c | `iam:RemoveRoleFromInstanceProfile` | deny | explicitDeny | ✅ | 자원에 provision-id 태그가 없음(태그가 빠진 자원은 세션이 지우지 못한다 — 소유자가 직접) |
| R10d | `iam:RemoveRoleFromInstanceProfile` | allow | allowed | ✅ | 이번 실행의 자원(세션 태그 == 자원 태그) |
| R11a | `iam:DeleteInstanceProfile` | deny | explicitDeny | ✅ | 다른 실행(provision-id가 다른)의 자원 — 같은 env·created-by 태그여도 막는다 |
| R11b | `iam:DeleteInstanceProfile` | deny | explicitDeny | ✅ | 세션 태그(provision-id) 없이 맡은 역할 — 같은 실행의 자원이어도 막는다(명시 거부) |
| R11c | `iam:DeleteInstanceProfile` | deny | explicitDeny | ✅ | 자원에 provision-id 태그가 없음(태그가 빠진 자원은 세션이 지우지 못한다 — 소유자가 직접) |
| R11d | `iam:DeleteInstanceProfile` | allow | allowed | ✅ | 이번 실행의 자원(세션 태그 == 자원 태그) |
| R12a | `iam:TagInstanceProfile` | deny | explicitDeny | ✅ | 다른 실행(provision-id가 다른)의 자원 — 같은 env·created-by 태그여도 막는다 |
| R12b | `iam:TagInstanceProfile` | deny | explicitDeny | ✅ | 세션 태그(provision-id) 없이 맡은 역할 — 같은 실행의 자원이어도 막는다(명시 거부) |
| R12c | `iam:TagInstanceProfile` | deny | explicitDeny | ✅ | 자원에 provision-id 태그가 없음(태그가 빠진 자원은 세션이 지우지 못한다 — 소유자가 직접) |
| R12d | `iam:TagInstanceProfile` | allow | allowed | ✅ | 이번 실행의 자원(세션 태그 == 자원 태그) |
| T01 | `iam:TagRole` | deny | explicitDeny | ✅ | 다른 실행(B)의 역할을 자기 실행(A) 값으로 다시 태그(요청 provision-id=A) — 재태그 뒤 삭제를 여는 위조 |
| T02 | `iam:TagRole` | deny | explicitDeny | ✅ | 자기 실행(A)의 역할에 **다른 실행 ID(B)**를 써 넣기 |
| T03 | `iam:TagRole` | allow | allowed | ✅ | 자기 실행(A)의 역할에 자기 실행 ID(A)로 태그 |
| T08 | `iam:TagInstanceProfile` | deny | explicitDeny | ✅ | 다른 실행(B)의 프로파일을 자기 실행(A) 값으로 다시 태그(요청 provision-id=A) — 재태그 뒤 역할 제거·삭제를 여는 위조(자동 리뷰 #78 3차) |
| T04 | `iam:TagInstanceProfile` | deny | explicitDeny | ✅ | 자기 실행(A)의 프로파일에 다른 실행 ID(B)를 써 넣기 |
| T05 | `ec2:CreateTags` | deny | explicitDeny | ✅ | 생성 시 태그에 다른 실행 ID(B)를 써 넣기(세션은 A) |
| T06 | `ec2:CreateTags` | allow | allowed | ✅ | 생성 시 태그에 자기 실행 ID(A) |
| T07 | `iam:DetachRolePolicy` | deny | explicitDeny | ✅ | T01의 재태그가 막혔으므로 다른 실행의 역할에서 정책을 분리하지 못한다 |

한계: 보안 그룹 아웃바운드 포트(443)와 역할 신뢰 정책의 주체는 IAM 조건 키가 없어 이 표가 다루지 않는다(게이트·생성 뒤 재확인의 몫).
