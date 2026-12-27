# 기관 템플릿 v04 정책 — IAM 정책 시뮬레이터 결과

실행 2026-12-27 13:28 KST · `iam:SimulateCustomPolicy`(조회 전용, 자원·정책을 만들지 않음) · 템플릿 `CFN템플릿-기관설정-v04.json` · 요청 원본 [cases.jsonl](cases.jsonl)

사례 239개(시뮬레이터 호출 439회) 모두 기대와 같았다 — 허용 기대 40개, 거부 기대 199개. 삭제 역할 81개 · 태그 역할 52개 · 학생 정책 58개 · 읽기 역할 9개 · 배포 역할 39개.

- 정책 문서는 템플릿에서 꺼내 접두어 `cpc-`로 채웠다. 학생 정책은 **모든 동작을 허용하는 정책과 함께** 넣어, 다른 권한이 넓어도 Deny가 막는지 보았다.
- 요청 문맥(태그·세션 태그 값)은 사례가 직접 넣은 값이다. 실제 호출 때 AWS 서비스가 그 값을 실어 주는지는 확인하지 않았다 ⬜.
- 「판정 근거」: `explicitDeny`는 Deny 문장이, `implicitDeny`는 허용 문장이 없어서 거부된 것이다. 한 사례가 여러 요청이면 처음 거부된 요청의 값이다.

| 정책 | 사례 | 기대 | 판정 | 판정 근거 |
|---|---|---|---|---|
| 삭제 역할 | ec2:TerminateInstances · 태그 셋이 모두 맞음 | 허용 | 허용 | `allowed` |
| 삭제 역할 | ec2:TerminateInstances · env가 prod | 거부 | 거부 | `explicitDeny` |
| 삭제 역할 | ec2:TerminateInstances · env 없음 | 거부 | 거부 | `explicitDeny` |
| 삭제 역할 | ec2:TerminateInstances · 다른 계획 | 거부 | 거부 | `explicitDeny` |
| 삭제 역할 | ec2:TerminateInstances · 계획 태그 없음 | 거부 | 거부 | `explicitDeny` |
| 삭제 역할 | ec2:TerminateInstances · 다른 학생 | 거부 | 거부 | `explicitDeny` |
| 삭제 역할 | ec2:TerminateInstances · 소유 태그 없음 | 거부 | 거부 | `explicitDeny` |
| 삭제 역할 | ec2:TerminateInstances · 태그 하나도 없음 | 거부 | 거부 | `explicitDeny` |
| 삭제 역할 | ec2:TerminateInstances · 세션에 계획 없음 | 거부 | 거부 | `explicitDeny` |
| 삭제 역할 | ec2:TerminateInstances · 세션에 학생 없음 | 거부 | 거부 | `explicitDeny` |
| 삭제 역할 | ec2:TerminateInstances · 세션·자원 모두 계획 없음 | 거부 | 거부 | `explicitDeny` |
| 삭제 역할 | ec2:DeleteVolume · 태그 셋이 모두 맞음 | 허용 | 허용 | `allowed` |
| 삭제 역할 | ec2:DeleteVolume · env가 prod | 거부 | 거부 | `explicitDeny` |
| 삭제 역할 | ec2:DeleteVolume · env 없음 | 거부 | 거부 | `explicitDeny` |
| 삭제 역할 | ec2:DeleteVolume · 다른 계획 | 거부 | 거부 | `explicitDeny` |
| 삭제 역할 | ec2:DeleteVolume · 계획 태그 없음 | 거부 | 거부 | `explicitDeny` |
| 삭제 역할 | ec2:DeleteVolume · 다른 학생 | 거부 | 거부 | `explicitDeny` |
| 삭제 역할 | ec2:DeleteVolume · 소유 태그 없음 | 거부 | 거부 | `explicitDeny` |
| 삭제 역할 | ec2:DeleteVolume · 태그 하나도 없음 | 거부 | 거부 | `explicitDeny` |
| 삭제 역할 | ec2:DeleteVolume · 세션에 계획 없음 | 거부 | 거부 | `explicitDeny` |
| 삭제 역할 | ec2:DeleteVolume · 세션에 학생 없음 | 거부 | 거부 | `explicitDeny` |
| 삭제 역할 | ec2:DeleteVolume · 세션·자원 모두 계획 없음 | 거부 | 거부 | `explicitDeny` |
| 삭제 역할 | ec2:DeleteSnapshot · 태그 셋이 모두 맞음 | 허용 | 허용 | `allowed` |
| 삭제 역할 | ec2:DeleteSnapshot · env가 prod | 거부 | 거부 | `explicitDeny` |
| 삭제 역할 | ec2:DeleteSnapshot · env 없음 | 거부 | 거부 | `explicitDeny` |
| 삭제 역할 | ec2:DeleteSnapshot · 다른 계획 | 거부 | 거부 | `explicitDeny` |
| 삭제 역할 | ec2:DeleteSnapshot · 계획 태그 없음 | 거부 | 거부 | `explicitDeny` |
| 삭제 역할 | ec2:DeleteSnapshot · 다른 학생 | 거부 | 거부 | `explicitDeny` |
| 삭제 역할 | ec2:DeleteSnapshot · 소유 태그 없음 | 거부 | 거부 | `explicitDeny` |
| 삭제 역할 | ec2:DeleteSnapshot · 태그 하나도 없음 | 거부 | 거부 | `explicitDeny` |
| 삭제 역할 | ec2:DeleteSnapshot · 세션에 계획 없음 | 거부 | 거부 | `explicitDeny` |
| 삭제 역할 | ec2:DeleteSnapshot · 세션에 학생 없음 | 거부 | 거부 | `explicitDeny` |
| 삭제 역할 | ec2:DeleteSnapshot · 세션·자원 모두 계획 없음 | 거부 | 거부 | `explicitDeny` |
| 삭제 역할 | ec2:DeleteSecurityGroup · 태그 셋이 모두 맞음 | 허용 | 허용 | `allowed` |
| 삭제 역할 | ec2:DeleteSecurityGroup · env가 prod | 거부 | 거부 | `explicitDeny` |
| 삭제 역할 | ec2:DeleteSecurityGroup · env 없음 | 거부 | 거부 | `explicitDeny` |
| 삭제 역할 | ec2:DeleteSecurityGroup · 다른 계획 | 거부 | 거부 | `explicitDeny` |
| 삭제 역할 | ec2:DeleteSecurityGroup · 계획 태그 없음 | 거부 | 거부 | `explicitDeny` |
| 삭제 역할 | ec2:DeleteSecurityGroup · 다른 학생 | 거부 | 거부 | `explicitDeny` |
| 삭제 역할 | ec2:DeleteSecurityGroup · 소유 태그 없음 | 거부 | 거부 | `explicitDeny` |
| 삭제 역할 | ec2:DeleteSecurityGroup · 태그 하나도 없음 | 거부 | 거부 | `explicitDeny` |
| 삭제 역할 | ec2:DeleteSecurityGroup · 세션에 계획 없음 | 거부 | 거부 | `explicitDeny` |
| 삭제 역할 | ec2:DeleteSecurityGroup · 세션에 학생 없음 | 거부 | 거부 | `explicitDeny` |
| 삭제 역할 | ec2:DeleteSecurityGroup · 세션·자원 모두 계획 없음 | 거부 | 거부 | `explicitDeny` |
| 삭제 역할 | lambda:DeleteFunction · 태그 셋이 모두 맞음 | 허용 | 허용 | `allowed` |
| 삭제 역할 | lambda:DeleteFunction · env가 prod | 거부 | 거부 | `explicitDeny` |
| 삭제 역할 | lambda:DeleteFunction · env 없음 | 거부 | 거부 | `explicitDeny` |
| 삭제 역할 | lambda:DeleteFunction · 다른 계획 | 거부 | 거부 | `explicitDeny` |
| 삭제 역할 | lambda:DeleteFunction · 계획 태그 없음 | 거부 | 거부 | `explicitDeny` |
| 삭제 역할 | lambda:DeleteFunction · 다른 학생 | 거부 | 거부 | `explicitDeny` |
| 삭제 역할 | lambda:DeleteFunction · 소유 태그 없음 | 거부 | 거부 | `explicitDeny` |
| 삭제 역할 | lambda:DeleteFunction · 태그 하나도 없음 | 거부 | 거부 | `explicitDeny` |
| 삭제 역할 | lambda:DeleteFunction · 세션에 계획 없음 | 거부 | 거부 | `explicitDeny` |
| 삭제 역할 | lambda:DeleteFunction · 세션에 학생 없음 | 거부 | 거부 | `explicitDeny` |
| 삭제 역할 | lambda:DeleteFunction · 세션·자원 모두 계획 없음 | 거부 | 거부 | `explicitDeny` |
| 삭제 역할 | logs:DeleteLogGroup · 태그 셋이 모두 맞음 | 허용 | 허용 | `allowed` |
| 삭제 역할 | logs:DeleteLogGroup · env가 prod | 거부 | 거부 | `explicitDeny` |
| 삭제 역할 | logs:DeleteLogGroup · env 없음 | 거부 | 거부 | `explicitDeny` |
| 삭제 역할 | logs:DeleteLogGroup · 다른 계획 | 거부 | 거부 | `explicitDeny` |
| 삭제 역할 | logs:DeleteLogGroup · 계획 태그 없음 | 거부 | 거부 | `explicitDeny` |
| 삭제 역할 | logs:DeleteLogGroup · 다른 학생 | 거부 | 거부 | `explicitDeny` |
| 삭제 역할 | logs:DeleteLogGroup · 소유 태그 없음 | 거부 | 거부 | `explicitDeny` |
| 삭제 역할 | logs:DeleteLogGroup · 태그 하나도 없음 | 거부 | 거부 | `explicitDeny` |
| 삭제 역할 | logs:DeleteLogGroup · 세션에 계획 없음 | 거부 | 거부 | `explicitDeny` |
| 삭제 역할 | logs:DeleteLogGroup · 세션에 학생 없음 | 거부 | 거부 | `explicitDeny` |
| 삭제 역할 | logs:DeleteLogGroup · 세션·자원 모두 계획 없음 | 거부 | 거부 | `explicitDeny` |
| 삭제 역할 | rds:DeleteDBInstance · 태그 셋이 모두 맞음 | 허용 | 허용 | `allowed` |
| 삭제 역할 | rds:DeleteDBInstance · env가 prod | 거부 | 거부 | `explicitDeny` |
| 삭제 역할 | rds:DeleteDBInstance · env 없음 | 거부 | 거부 | `explicitDeny` |
| 삭제 역할 | rds:DeleteDBInstance · 다른 계획 | 거부 | 거부 | `explicitDeny` |
| 삭제 역할 | rds:DeleteDBInstance · 계획 태그 없음 | 거부 | 거부 | `explicitDeny` |
| 삭제 역할 | rds:DeleteDBInstance · 다른 학생 | 거부 | 거부 | `explicitDeny` |
| 삭제 역할 | rds:DeleteDBInstance · 소유 태그 없음 | 거부 | 거부 | `explicitDeny` |
| 삭제 역할 | rds:DeleteDBInstance · 태그 하나도 없음 | 거부 | 거부 | `explicitDeny` |
| 삭제 역할 | rds:DeleteDBInstance · 세션에 계획 없음 | 거부 | 거부 | `explicitDeny` |
| 삭제 역할 | rds:DeleteDBInstance · 세션에 학생 없음 | 거부 | 거부 | `explicitDeny` |
| 삭제 역할 | rds:DeleteDBInstance · 세션·자원 모두 계획 없음 | 거부 | 거부 | `explicitDeny` |
| 삭제 역할 | ec2:CreateTags · 삭제 밖의 동작 | 거부 | 거부 | `implicitDeny` |
| 삭제 역할 | ec2:StopInstances · 삭제 밖의 동작 | 거부 | 거부 | `implicitDeny` |
| 삭제 역할 | ec2:RunInstances · 삭제 밖의 동작 | 거부 | 거부 | `implicitDeny` |
| 삭제 역할 | iam:DeleteRole · 삭제 밖의 동작 | 거부 | 거부 | `implicitDeny` |
| 태그 역할 | ec2:CreateTags · expires 쓰기 | 허용 | 허용 | `allowed` |
| 태그 역할 | ec2:CreateTags · keep·delete-lock 쓰기 | 허용 | 허용 | `allowed` |
| 태그 역할 | ec2:DeleteTags · expires 지우기 | 허용 | 허용 | `allowed` |
| 태그 역할 | ec2:CreateTags · cpc-owner 쓰기 | 거부 | 거부 | `explicitDeny` |
| 태그 역할 | ec2:CreateTags · env 쓰기 | 거부 | 거부 | `explicitDeny` |
| 태그 역할 | ec2:CreateTags · 대문자 ENV 쓰기 | 거부 | 거부 | `explicitDeny` |
| 태그 역할 | ec2:CreateTags · 허용 키에 env를 섞음 | 거부 | 거부 | `explicitDeny` |
| 태그 역할 | ec2:CreateTags · 모르는 키 | 거부 | 거부 | `implicitDeny` |
| 태그 역할 | ec2:DeleteTags · provision-id 지우기 | 거부 | 거부 | `explicitDeny` |
| 태그 역할 | ec2:DeleteTags · 키 목록 없는 지우기 | 거부 | 거부 | `explicitDeny` |
| 태그 역할 | ec2:CreateTags · 다른 학생 자원 | 거부 | 거부 | `implicitDeny` |
| 태그 역할 | ec2:CreateTags · env=prod 자원 | 거부 | 거부 | `implicitDeny` |
| 태그 역할 | ec2:CreateTags · 세션 태그 없음 | 거부 | 거부 | `explicitDeny` |
| 태그 역할 | rds:AddTagsToResource · expires 쓰기 | 허용 | 허용 | `allowed` |
| 태그 역할 | rds:AddTagsToResource · keep·delete-lock 쓰기 | 허용 | 허용 | `allowed` |
| 태그 역할 | rds:RemoveTagsFromResource · expires 지우기 | 허용 | 허용 | `allowed` |
| 태그 역할 | rds:AddTagsToResource · cpc-owner 쓰기 | 거부 | 거부 | `explicitDeny` |
| 태그 역할 | rds:AddTagsToResource · env 쓰기 | 거부 | 거부 | `explicitDeny` |
| 태그 역할 | rds:AddTagsToResource · 대문자 ENV 쓰기 | 거부 | 거부 | `explicitDeny` |
| 태그 역할 | rds:AddTagsToResource · 허용 키에 env를 섞음 | 거부 | 거부 | `explicitDeny` |
| 태그 역할 | rds:AddTagsToResource · 모르는 키 | 거부 | 거부 | `implicitDeny` |
| 태그 역할 | rds:RemoveTagsFromResource · provision-id 지우기 | 거부 | 거부 | `explicitDeny` |
| 태그 역할 | rds:RemoveTagsFromResource · 키 목록 없는 지우기 | 거부 | 거부 | `explicitDeny` |
| 태그 역할 | rds:AddTagsToResource · 다른 학생 자원 | 거부 | 거부 | `implicitDeny` |
| 태그 역할 | rds:AddTagsToResource · env=prod 자원 | 거부 | 거부 | `implicitDeny` |
| 태그 역할 | rds:AddTagsToResource · 세션 태그 없음 | 거부 | 거부 | `explicitDeny` |
| 태그 역할 | lambda:TagResource · expires 쓰기 | 허용 | 허용 | `allowed` |
| 태그 역할 | lambda:TagResource · keep·delete-lock 쓰기 | 허용 | 허용 | `allowed` |
| 태그 역할 | lambda:UntagResource · expires 지우기 | 허용 | 허용 | `allowed` |
| 태그 역할 | lambda:TagResource · cpc-owner 쓰기 | 거부 | 거부 | `explicitDeny` |
| 태그 역할 | lambda:TagResource · env 쓰기 | 거부 | 거부 | `explicitDeny` |
| 태그 역할 | lambda:TagResource · 대문자 ENV 쓰기 | 거부 | 거부 | `explicitDeny` |
| 태그 역할 | lambda:TagResource · 허용 키에 env를 섞음 | 거부 | 거부 | `explicitDeny` |
| 태그 역할 | lambda:TagResource · 모르는 키 | 거부 | 거부 | `implicitDeny` |
| 태그 역할 | lambda:UntagResource · provision-id 지우기 | 거부 | 거부 | `explicitDeny` |
| 태그 역할 | lambda:UntagResource · 키 목록 없는 지우기 | 거부 | 거부 | `explicitDeny` |
| 태그 역할 | lambda:TagResource · 다른 학생 자원 | 거부 | 거부 | `implicitDeny` |
| 태그 역할 | lambda:TagResource · env=prod 자원 | 거부 | 거부 | `implicitDeny` |
| 태그 역할 | lambda:TagResource · 세션 태그 없음 | 거부 | 거부 | `explicitDeny` |
| 태그 역할 | logs:TagResource · expires 쓰기 | 허용 | 허용 | `allowed` |
| 태그 역할 | logs:TagResource · keep·delete-lock 쓰기 | 허용 | 허용 | `allowed` |
| 태그 역할 | logs:UntagResource · expires 지우기 | 허용 | 허용 | `allowed` |
| 태그 역할 | logs:TagResource · cpc-owner 쓰기 | 거부 | 거부 | `explicitDeny` |
| 태그 역할 | logs:TagResource · env 쓰기 | 거부 | 거부 | `explicitDeny` |
| 태그 역할 | logs:TagResource · 대문자 ENV 쓰기 | 거부 | 거부 | `explicitDeny` |
| 태그 역할 | logs:TagResource · 허용 키에 env를 섞음 | 거부 | 거부 | `explicitDeny` |
| 태그 역할 | logs:TagResource · 모르는 키 | 거부 | 거부 | `implicitDeny` |
| 태그 역할 | logs:UntagResource · provision-id 지우기 | 거부 | 거부 | `explicitDeny` |
| 태그 역할 | logs:UntagResource · 키 목록 없는 지우기 | 거부 | 거부 | `explicitDeny` |
| 태그 역할 | logs:TagResource · 다른 학생 자원 | 거부 | 거부 | `implicitDeny` |
| 태그 역할 | logs:TagResource · env=prod 자원 | 거부 | 거부 | `implicitDeny` |
| 태그 역할 | logs:TagResource · 세션 태그 없음 | 거부 | 거부 | `explicitDeny` |
| 학생 정책 | ec2:RunInstances(instance) · 자기 소유 태그 | 허용 | 허용 | `allowed` |
| 학생 정책 | ec2:RunInstances(instance) · 소유 태그 없음 | 거부 | 거부 | `explicitDeny` |
| 학생 정책 | ec2:RunInstances(instance) · 남의 소유 태그 | 거부 | 거부 | `explicitDeny` |
| 학생 정책 | ec2:RunInstances(instance) · env를 함께 붙임 | 거부 | 거부 | `explicitDeny` |
| 학생 정책 | ec2:RunInstances(instance) · 학생 주체에 소유 태그 없음 | 거부 | 거부 | `explicitDeny` |
| 학생 정책 | ec2:RunInstances(volume) · 자기 소유 태그 | 허용 | 허용 | `allowed` |
| 학생 정책 | ec2:RunInstances(volume) · 소유 태그 없음 | 거부 | 거부 | `explicitDeny` |
| 학생 정책 | ec2:RunInstances(volume) · 남의 소유 태그 | 거부 | 거부 | `explicitDeny` |
| 학생 정책 | ec2:RunInstances(volume) · env를 함께 붙임 | 거부 | 거부 | `explicitDeny` |
| 학생 정책 | ec2:RunInstances(volume) · 학생 주체에 소유 태그 없음 | 거부 | 거부 | `explicitDeny` |
| 학생 정책 | ec2:CreateVolume(volume) · 자기 소유 태그 | 허용 | 허용 | `allowed` |
| 학생 정책 | ec2:CreateVolume(volume) · 소유 태그 없음 | 거부 | 거부 | `explicitDeny` |
| 학생 정책 | ec2:CreateVolume(volume) · 남의 소유 태그 | 거부 | 거부 | `explicitDeny` |
| 학생 정책 | ec2:CreateVolume(volume) · env를 함께 붙임 | 거부 | 거부 | `explicitDeny` |
| 학생 정책 | ec2:CreateVolume(volume) · 학생 주체에 소유 태그 없음 | 거부 | 거부 | `explicitDeny` |
| 학생 정책 | ec2:CreateSnapshot(snapshot) · 자기 소유 태그 | 허용 | 허용 | `allowed` |
| 학생 정책 | ec2:CreateSnapshot(snapshot) · 소유 태그 없음 | 거부 | 거부 | `explicitDeny` |
| 학생 정책 | ec2:CreateSnapshot(snapshot) · 남의 소유 태그 | 거부 | 거부 | `explicitDeny` |
| 학생 정책 | ec2:CreateSnapshot(snapshot) · env를 함께 붙임 | 거부 | 거부 | `explicitDeny` |
| 학생 정책 | ec2:CreateSnapshot(snapshot) · 학생 주체에 소유 태그 없음 | 거부 | 거부 | `explicitDeny` |
| 학생 정책 | ec2:CreateSecurityGroup(sg) · 자기 소유 태그 | 허용 | 허용 | `allowed` |
| 학생 정책 | ec2:CreateSecurityGroup(sg) · 소유 태그 없음 | 거부 | 거부 | `explicitDeny` |
| 학생 정책 | ec2:CreateSecurityGroup(sg) · 남의 소유 태그 | 거부 | 거부 | `explicitDeny` |
| 학생 정책 | ec2:CreateSecurityGroup(sg) · env를 함께 붙임 | 거부 | 거부 | `explicitDeny` |
| 학생 정책 | ec2:CreateSecurityGroup(sg) · 학생 주체에 소유 태그 없음 | 거부 | 거부 | `explicitDeny` |
| 학생 정책 | lambda:CreateFunction(fn) · 자기 소유 태그 | 허용 | 허용 | `allowed` |
| 학생 정책 | lambda:CreateFunction(fn) · 소유 태그 없음 | 거부 | 거부 | `explicitDeny` |
| 학생 정책 | lambda:CreateFunction(fn) · 남의 소유 태그 | 거부 | 거부 | `explicitDeny` |
| 학생 정책 | lambda:CreateFunction(fn) · env를 함께 붙임 | 거부 | 거부 | `explicitDeny` |
| 학생 정책 | lambda:CreateFunction(fn) · 학생 주체에 소유 태그 없음 | 거부 | 거부 | `explicitDeny` |
| 학생 정책 | logs:CreateLogGroup(log) · 자기 소유 태그 | 허용 | 허용 | `allowed` |
| 학생 정책 | logs:CreateLogGroup(log) · 소유 태그 없음 | 거부 | 거부 | `explicitDeny` |
| 학생 정책 | logs:CreateLogGroup(log) · 남의 소유 태그 | 거부 | 거부 | `explicitDeny` |
| 학생 정책 | logs:CreateLogGroup(log) · env를 함께 붙임 | 거부 | 거부 | `explicitDeny` |
| 학생 정책 | logs:CreateLogGroup(log) · 학생 주체에 소유 태그 없음 | 거부 | 거부 | `explicitDeny` |
| 학생 정책 | rds:CreateDBInstance(db) · 자기 소유 태그 | 허용 | 허용 | `allowed` |
| 학생 정책 | rds:CreateDBInstance(db) · 소유 태그 없음 | 거부 | 거부 | `explicitDeny` |
| 학생 정책 | rds:CreateDBInstance(db) · 남의 소유 태그 | 거부 | 거부 | `explicitDeny` |
| 학생 정책 | rds:CreateDBInstance(db) · env를 함께 붙임 | 거부 | 거부 | `explicitDeny` |
| 학생 정책 | rds:CreateDBInstance(db) · 학생 주체에 소유 태그 없음 | 거부 | 거부 | `explicitDeny` |
| 학생 정책 | ec2:CreateTags · 자기 자원에 자유 키 쓰기 | 허용 | 허용 | `allowed` |
| 학생 정책 | ec2:DeleteTags · 자기 자원의 자유 키 지우기 | 허용 | 허용 | `allowed` |
| 학생 정책 | ec2:DeleteTags · 소유 태그 지우기 | 거부 | 거부 | `explicitDeny` |
| 학생 정책 | ec2:DeleteTags · 대소문자를 바꿔 소유 태그 지우기 | 거부 | 거부 | `explicitDeny` |
| 학생 정책 | ec2:CreateTags · 소유 태그를 남의 값으로 | 거부 | 거부 | `explicitDeny` |
| 학생 정책 | ec2:CreateTags · 남의 자원에 쓰기 | 거부 | 거부 | `explicitDeny` |
| 학생 정책 | ec2:CreateTags · 주인 없는 자원을 자기 것으로 | 거부 | 거부 | `explicitDeny` |
| 학생 정책 | ec2:CreateTags · env 쓰기 | 거부 | 거부 | `explicitDeny` |
| 학생 정책 | ec2:CreateTags · expires 쓰기 | 거부 | 거부 | `explicitDeny` |
| 학생 정책 | ec2:DeleteTags · delete-lock 지우기 | 거부 | 거부 | `explicitDeny` |
| 학생 정책 | ec2:DeleteTags · 키 목록 없는 지우기 | 거부 | 거부 | `explicitDeny` |
| 학생 정책 | ec2:RunInstances(기존 보안 그룹) · 기존 자원 쪽 평가 | 허용 | 허용 | `allowed` |
| 학생 정책 | ec2:RunInstances(이미지) · 기존 자원 쪽 평가 | 허용 | 허용 | `allowed` |
| 학생 정책 | ec2:RunInstances(이미지의 스냅샷) · 기존 자원 쪽 평가 | 허용 | 허용 | `allowed` |
| 학생 정책 | ec2:RunInstances(서브넷) · 기존 자원 쪽 평가 | 허용 | 허용 | `allowed` |
| 학생 정책 | ec2:CreateVolume(원본 스냅샷) · 기존 자원 쪽 평가 | 허용 | 허용 | `allowed` |
| 학생 정책 | ec2:CreateSnapshot(원본 볼륨) · 기존 자원 쪽 평가 | 허용 | 허용 | `allowed` |
| 학생 정책 | ec2:CreateSecurityGroup(VPC) · 기존 자원 쪽 평가 | 허용 | 허용 | `allowed` |
| 읽기 역할 | 서버·볼륨·역할 조회 | 허용 | 허용 | `allowed` |
| 읽기 역할 | ec2:TerminateInstances | 거부 | 거부 | `implicitDeny` |
| 읽기 역할 | ec2:DeleteVolume | 거부 | 거부 | `implicitDeny` |
| 읽기 역할 | ec2:CreateTags | 거부 | 거부 | `explicitDeny` |
| 읽기 역할 | ec2:RunInstances | 거부 | 거부 | `implicitDeny` |
| 읽기 역할 | s3:GetObject | 거부 | 거부 | `implicitDeny` |
| 읽기 역할 | secretsmanager:GetSecretValue | 거부 | 거부 | `implicitDeny` |
| 읽기 역할 | iam:CreateUser | 거부 | 거부 | `implicitDeny` |
| 읽기 역할 | sts:AssumeRole | 거부 | 거부 | `implicitDeny` |
| 배포 역할 | 정상 서버 만들기 | 허용 | 허용 | `allowed` |
| 배포 역할 | 구매 방식을 싣지 않은 서버 | 허용 | 허용 | `allowed` |
| 배포 역할 | 정상 보안 그룹 | 허용 | 허용 | `allowed` |
| 배포 역할 | 큰 서버 | 거부 | 거부 | `implicitDeny` |
| 배포 역할 | IMDSv1 허용 | 거부 | 거부 | `implicitDeny` |
| 배포 역할 | 30GB 넘는 디스크 | 거부 | 거부 | `implicitDeny` |
| 배포 역할 | 태그 없음 | 거부 | 거부 | `implicitDeny` |
| 배포 역할 | 디스크에만 태그 없음 | 거부 | 거부 | `implicitDeny` |
| 배포 역할 | 다른 계획의 태그 | 거부 | 거부 | `implicitDeny` |
| 배포 역할 | 디스크에 다른 학생의 태그 | 거부 | 거부 | `implicitDeny` |
| 배포 역할 | env가 test가 아님 | 거부 | 거부 | `implicitDeny` |
| 배포 역할 | 허용 목록 밖의 태그 | 거부 | 거부 | `implicitDeny` |
| 배포 역할 | 만료일 없음 | 거부 | 거부 | `implicitDeny` |
| 배포 역할 | 디스크에만 만료일 없음 | 거부 | 거부 | `implicitDeny` |
| 배포 역할 | 빈 만료일 | 거부 | 거부 | `implicitDeny` |
| 배포 역할 | 날짜 모양이 아닌 만료일 | 거부 | 거부 | `implicitDeny` |
| 배포 역할 | 스팟 서버(중단되면 AWS가 지운다) | 거부 | 거부 | `implicitDeny` |
| 배포 역할 | 삭제 잠금 태그 | 거부 | 거부 | `implicitDeny` |
| 배포 역할 | 기관의 보안 그룹 | 거부 | 거부 | `implicitDeny` |
| 배포 역할 | 다른 계획의 보안 그룹 | 거부 | 거부 | `implicitDeny` |
| 배포 역할 | 다른 학생의 보안 그룹 | 거부 | 거부 | `implicitDeny` |
| 배포 역할 | 아마존이 아닌 이미지 | 거부 | 거부 | `implicitDeny` |
| 배포 역할 | 계정의 다른 역할 넘기기 | 거부 | 거부 | `implicitDeny` |
| 배포 역할 | 삭제 역할 넘기기 | 거부 | 거부 | `implicitDeny` |
| 배포 역할 | 계획 세션 태그 없음 | 거부 | 거부 | `explicitDeny` |
| 배포 역할 | 학생 세션 태그 없음 | 거부 | 거부 | `explicitDeny` |
| 배포 역할 | ec2:TerminateInstances(자기 자원) | 거부 | 거부 | `explicitDeny` |
| 배포 역할 | ec2:DeleteVolume(자기 자원) | 거부 | 거부 | `explicitDeny` |
| 배포 역할 | ec2:DeleteSecurityGroup(자기 자원) | 거부 | 거부 | `explicitDeny` |
| 배포 역할 | ec2:StopInstances(자기 자원) | 거부 | 거부 | `implicitDeny` |
| 배포 역할 | ec2:DeleteTags(자기 자원) | 거부 | 거부 | `explicitDeny` |
| 배포 역할 | ec2:CreateSnapshot(자기 자원) | 거부 | 거부 | `explicitDeny` |
| 배포 역할 | ec2:AuthorizeSecurityGroupIngress(자기 자원) | 거부 | 거부 | `explicitDeny` |
| 배포 역할 | ec2:ModifySecurityGroupRules(자기 자원) | 거부 | 거부 | `explicitDeny` |
| 배포 역할 | ec2:ModifyInstanceAttribute(자기 자원) | 거부 | 거부 | `explicitDeny` |
| 배포 역할 | ec2:ModifyInstanceMetadataOptions(자기 자원) | 거부 | 거부 | `explicitDeny` |
| 배포 역할 | ec2:AssociateIamInstanceProfile(자기 자원) | 거부 | 거부 | `explicitDeny` |
| 배포 역할 | ssm:StartSession(자기 자원) | 거부 | 거부 | `explicitDeny` |
| 배포 역할 | ssm:SendCommand(자기 자원) | 거부 | 거부 | `explicitDeny` |
