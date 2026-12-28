# 기관 계정의 승인 삭제 1회 — 실제 AWS

시작 2026-12-28 03:21:34 UTC · 리전 ap-southeast-2 · 템플릿 org-setup-v05 · 대상 보안 그룹 1개

계정 번호·External ID·ARN·그룹 ID 전체·만든 사람 ID는 적지 않는다.

## 결과: 중단

- 이유: 대상 보안 그룹이 이 리전에 없다
- 삭제 호출은 없었다

| 역할 | 보낸 AWS 요청 | 횟수 |
|---|---|---|
| read | DescribeSecurityGroups | 1 |
