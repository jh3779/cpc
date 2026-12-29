# 기관 계정의 승인 삭제 1회 — 실제 AWS

시작 2026-12-28 04:17:32 UTC · 리전 ap-southeast-2 · 템플릿 org-setup-v05 · 대상 보안 그룹 1개

계정 번호·External ID·ARN·그룹 ID 전체·만든 사람 ID는 적지 않는다.

## 결과: 합격

- 조회: 대상 1개, 태그 일치, 쓰는 곳 0개, 같은 계획의 다른 자원 0개
- 승인: 그룹 ID를 직접 입력함
- 삭제: EXECUTED, 삭제 호출 1회
- 잔여(instance·volume·snapshot·security_group): 0개
- 감사 기록: 해시 체인 정상

| 역할 | 보낸 AWS 요청 | 횟수 |
|---|---|---|
| read | DescribeSecurityGroups | 30 |
| read | DescribeNetworkInterfaces | 6 |
| read | DescribeInstances | 2 |
| read | DescribeVolumes | 2 |
| read | DescribeSnapshots | 2 |
| delete | DeleteSecurityGroup | 1 |
