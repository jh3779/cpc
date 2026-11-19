# L2(실제 AWS) 재개 안내 — 2026-11-19 밤 기준

## 지금 AWS(서울) 상태
| 자원 | 상태 | 비고 |
|---|---|---|
| 스냅샷 `snap-0622dead3118a79dd` | 남음 | 키로 삭제 불가 → **사용자가 콘솔에서 삭제** |
| 로그 그룹 `/aws/lambda/guard-test-fn` | 남음(보존 7일로 설정됨) | 시험 대상 → 사용자가 콘솔에서 삭제 |
| 역할 `guard-test-fn-role-…`(태그 env=test, created-for) | 남음 | 시험 대상 → 사용자가 IAM에서 삭제 |
| 인스턴스 `guard-test-idle` | **사용자가 종료함**(03:22 UTC), 볼륨 0개 | T2 미실행 |
| 사용자 `lg-cns-test` + 정책 `server-guard-iam-policy-v03`, 프로필 `lgcns-guard` | 유효 | 마지막에 정리 |

## 끝난 시험(결과 파일은 이 폴더)
T1 정책 검증 23/23(`l2_t1.md`) · 통합 흐름 56초와 CloudTrail 지연(`l2_run.md`) · T7 A2A+실제 복원 15/15(`a2a_aws.md`) · T3·T4 남은 자원 탐지·승인·게이트·보존 설정(`l2_leftovers.md`)

## 남은 시험
1. **T2 방치 신호 → 승인 → 중지 → 되돌리기**: 사용자가 소형 인스턴스 1대를 다시 만든다(태그 `env=test`를 **이름 및 태그 섹션의 "추가 태그 추가"**에서, 리소스 유형은 인스턴스·볼륨 모두, 공인 IP 비활성화). 만든 직후부터 CloudWatch CPU 지표가 읽히므로 바로 진행 가능. 실행:
   `cd practice/agentic-part/미니_프로젝트/server_guard && AWS_PROFILE=lgcns-guard PYTHONPATH=src /opt/homebrew/Caskroom/miniforge/base/envs/lgcns-server-guard/bin/python -m server_guard.l2_idle --idle-minutes 5`
   (방치 기준 5분은 시험 매개변수. 인스턴스를 건드리지 말 것. 코드는 시험 끝에 다시 시작해 원래 상태로 되돌린다)
2. (선택) T3 재실행(로그 그룹 범위를 접두어로 바꾼 뒤라 결과가 달라질 것: 게이트 ALLOW → IAM 거부 예상): `... -m server_guard.l2_leftovers` — 새 함수 `guard-test-…`를 만들고 호출 후 함수만 삭제하면 다시 시험 가능
3. (사용자 결정) **T5 실제 삭제**: 현재 계획(B안)은 실제 삭제 안 함. 하려면 정책 v04(접두어·태그 한정 삭제)가 필요하고, 로그 그룹은 태그가 없어 접두어로 범위를 정해야 함

## 정리 순서(반드시 이 순서)
1. 제가 서울 자원을 조회해 보고한다(자원 목록·0개 확인)
2. 사용자가 콘솔에서 **스냅샷 → 로그 그룹 → 역할 → (있으면 인스턴스 종료)** 삭제
3. 제가 다시 조회해 0개 확인을 보고한다("정리 끝")
4. 사용자가 **키 비활성화 → 키 삭제 → IAM 사용자 삭제 → 정책 삭제**, 로컬 `~/.aws/credentials`·`config`의 프로필 삭제

## 이어서 하기 전 알아둘 점
- 정책을 고친 직후에는 서비스별로 1~3분 반영이 늦다(CloudWatch는 한동안 허용·거부가 번갈아 나옴).
- 키·계정 번호는 어떤 기록 파일에도 넣지 않는다. 결과의 12자리 숫자는 해시값이다.
