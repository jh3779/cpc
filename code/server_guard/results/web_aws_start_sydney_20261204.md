# 웹 실제 배포 모드(aws-start) 실제 AWS 실행 기록 — 시드니, 2026-12-04(금)

작성 2026-12-04(금) · 실행: 소유자(`jh3779`)가 자기 컴퓨터에서 웹 화면으로 실행(DEC-006 — 에이전트는 AWS를 부르지 않았다) · 정리: 체크포인트 #42 세션이 CPC 기록 파일을 **직접 열어** 옮김 · 표기: ✅ 직접 확인 / ⚠️ 보고만 / ⬜ 미확인

관련: [결정 기록 D-091 ③](../../../docs/01_canonical/결정-기록.md) · #247(계획 ID를 시작용 역할 신뢰 정책에 맞춤) · 계정 번호는 `<ACCT>`, EC2·보안 그룹 ID는 앞뒤 4자리만 적는다.

## 1. 범위와 판정

| 항목 | 판정 | 근거 |
|---|---|---|
| 리전·계정 | ✅ 시드니(ap-southeast-2) · 소유자 개인 계정 | 서버 프로세스 환경 값 `SERVER_GUARD_REGION`(계정 번호는 가림) |
| 서버·접속 자원 생성(보안 그룹·서버 역할·인스턴스 프로파일·EC2 1대) | ✅ CPC 기록 | 아래 2절 감사 기록 `provisioned` 4건 · 원장 `finish created 4` |
| 「이번 배포 되돌리기」(직접 누름) · 남은 것 0개 | ✅ CPC 기록 | 감사 기록 `deploy_teardown_done left 0` · 원장 `teardown done left 0` · 상태 파일 `teardown.status = done`, `left = []` |
| 되돌리기의 확인 방식 | ✅ 코드 | 이 계획 태그로 종류별 재조회 + 생성 때 기록한 ID 4개 개별 재조회(`l2_start_check._list_left_by_kind`·`_recheck_created_ids`) |
| RDS(DB) 종류 재조회 | ⚠️ 조회 실패(의도된 경고) | 상태 파일 `errors`: `db_instance:AccessDenied`·`final_list:db_instance:AccessDenied` — 시작용 권한(v03)에 RDS 조회 권한이 없다. 계획에 DB가 없어 합격을 막지 않는다(D-048 C안). 시작용 권한으로는 DB를 만들 수 없다 |
| AWS 쪽 잔존 확인(콘솔·읽기 전용 점검) | ⚠️ 소유자 보고 「없음」 | 12-04(금) 오후 소유자가 대화로 알림. 확인 방식(콘솔 EC2 목록 또는 읽기 전용 점검 스크립트)·원문 출력은 받지 않았다 |
| 앱 실행(R2)·앱 응답 확인 | ⬜ 이번 실행에 없음 | 상태 파일 `app: null` |
| 50분 자동 되돌리기 · EC2 50분 자체 종료 | ⬜ 이번 실행에서 쓰이지 않음 | 직접 되돌리기가 먼저였다(`teardown.auto = false`) |

## 2. CPC 감사 기록(이 계획, `~/.server-guard-web/aws-start/web_audit.jsonl`)

| 시각(UTC) | 사건 | 코드 | 대상 |
|---|---|---|---|
| 2026-12-04T05:02:34 | gate_decision | ok | `plan-start-check-stutee-202612040501-e82a573e9685` |
| 2026-12-04T05:02:42 | provisioned | security_group | `sg-00f9…1871` |
| 2026-12-04T05:02:43 | provisioned | role | `sg-stutee-ssm-role-e82a573e9685` |
| 2026-12-04T05:02:44 | provisioned | instance_profile | `sg-stutee-ssm-profile-e82a573e9685` |
| 2026-12-04T05:03:00 | provisioned | instance | `i-0697…dad9` |
| 2026-12-04T05:04:48 | executed | deploy_teardown_done | `plan-start-check-stutee-202612040501-e82a573e9685` |

(KST = UTC + 9시간. 14:02:34 게이트 통과 · 14:02:42~14:03:00 생성 · 14:04:48 되돌리기 완료.)

## 3. 시작 원장(`~/.config/server-guard/web_deploy_ledger.jsonl`, 12-04 전체)

| 시각(UTC) | 사건 | 계획 | 비고 |
|---|---|---|---|
| 2026-12-04T00:35:23 | start | `plan-stutee-202612040032-14cb98961ca7` |  |
| 2026-12-04T00:35:24 | released | `plan-stutee-202612040032-14cb98961ca7` | why=SessionConfigError |
| 2026-12-04T00:35:34 | start | `plan-stutee-202612040032-14cb98961ca7` |  |
| 2026-12-04T00:35:35 | released | `plan-stutee-202612040032-14cb98961ca7` | why=SessionConfigError |
| 2026-12-04T04:33:42 | start | `plan-stutee-202612040433-076bc5f2a24f` |  |
| 2026-12-04T04:33:43 | released | `plan-stutee-202612040433-076bc5f2a24f` | why=MfaRejected |
| 2026-12-04T04:34:51 | start | `plan-stutee-202612040433-076bc5f2a24f` |  |
| 2026-12-04T04:34:52 | released | `plan-stutee-202612040433-076bc5f2a24f` | why=MfaRejected |
| 2026-12-04T04:49:39 | start | `plan-stutee-202612040449-56d57d63a081` |  |
| 2026-12-04T04:49:41 | released | `plan-stutee-202612040449-56d57d63a081` | why=MfaRejected |
| 2026-12-04T05:02:27 | start | `plan-start-check-stutee-202612040501-e82a573e9685` |  |
| 2026-12-04T05:03:08 | finish | `plan-start-check-stutee-202612040501-e82a573e9685` | outcome=created, created=4 |
| 2026-12-04T05:04:48 | teardown | `plan-start-check-stutee-202612040501-e82a573e9685` | outcome=done, left=0 |

- 시작 6 · 세션 전 실패로 되돌림 5 → **사용 1/5**. 되돌린 5건: `SessionConfigError` 2건(09:35 KST — 무효 키) · `MfaRejected` 3건(13:33·13:34·13:49 KST — 계획 ID `plan-<프로젝트>-…`가 신뢰 정책의 세션 태그 조건 `plan-start-check-*`에 맞지 않아 역할을 맡지 못함, 화면에는 MFA 거절로 보임 → #247).

## 4. 상태 파일(`web_deploy_state.json`, 이 계획)

```json
{
 "phase": "executed",
 "kinds": [
  "security_group",
  "role",
  "instance_profile",
  "instance"
 ],
 "app": null,
 "unknown": [],
 "teardown": {
  "auto": false,
  "errors": [
   "db_instance:AccessDenied",
   "final_list:db_instance:AccessDenied"
  ],
  "left": [],
  "status": "done"
 },
 "created": [
  "sg-00f9…1871",
  "sg-stutee-ssm-role-e82a573e9685",
  "sg-stutee-ssm-profile-e82a573e9685",
  "i-0697…dad9"
 ]
}
```

## 5. 다시 확인하려면

- CPC 쪽: 위 세 파일(저장소 밖, 소유자 컴퓨터)을 같은 방식으로 다시 연다.
- AWS 쪽(읽기 전용, 소유자 실행): 시드니 EC2 목록에서 위 서버가 「종료됨」인지, IAM에 `sg-stutee-ssm-role-e82a573e9685`·`sg-stutee-ssm-profile-e82a573e9685`가 없는지, 태그 `provision-id=plan-start-check-stutee-202612040501-e82a573e9685`가 붙은 자원이 없는지 본다. 이 결과를 원문으로 남기면 1절의 ⚠️를 ✅로 바꿀 수 있다.

## 6. 같은 날 추가 실행 2회(16:10·16:15 KST, 소유자 실행 — 시연 녹화로 보임)

체크포인트 #49 세션이 같은 세 기록 파일을 직접 열어 옮겼다(자동 생성, 계정 번호·자원 ID 가림). 판정은 1절과 같다: 생성·되돌리기·남은 것 0개 ✅(CPC 기록), RDS 재조회 ⚠️(의도된 경고), **AWS 쪽 잔존 확인은 이 두 실행에 대해 받지 않았다 ⬜**, 앱 실행·50분 자동 되돌리기 ⬜(두 번 모두 직접 되돌림).

### `plan-start-check-stutee-202612040709-f79a4a5e11ce`

| 시각(UTC) | 사건 | 코드 | 대상 |
|---|---|---|---|
| 2026-12-04T07:10:21 | gate_decision | ok | `plan-start-check-stutee-202612040709-f79a4a5e11ce` |
| 2026-12-04T07:10:29 | provisioned | security_group | `sg-09d6…5496` |
| 2026-12-04T07:10:31 | provisioned | role | `sg-stutee-ssm-role-f79a4a5e11ce` |
| 2026-12-04T07:10:33 | provisioned | instance_profile | `sg-stutee-ssm-profile-f79a4a5e11ce` |
| 2026-12-04T07:10:49 | provisioned | instance | `i-03b8…3f83` |
| 2026-12-04T07:12:58 | executed | deploy_teardown_done | `plan-start-check-stutee-202612040709-f79a4a5e11ce` |

원장: 07:10:13Z start → 07:10:57Z finish(outcome=created, created=4) → 07:12:58Z teardown(outcome=done, left=0)

상태 파일: `phase=executed`, `app=None`, `teardown.status=done`, `auto=False`, `left=[]`, `errors=['db_instance:AccessDenied', 'final_list:db_instance:AccessDenied']`

### `plan-start-check-servertest-sample-202612040714-0193df65ea1f`

| 시각(UTC) | 사건 | 코드 | 대상 |
|---|---|---|---|
| 2026-12-04T07:15:16 | gate_decision | ok | `plan-start-check-servertest-sample-202612040714-0193df65ea1f` |
| 2026-12-04T07:15:24 | provisioned | security_group | `sg-0260…8882` |
| 2026-12-04T07:15:25 | provisioned | role | `sg-servertest-sample-ssm-role-0193df65ea1f` |
| 2026-12-04T07:15:27 | provisioned | instance_profile | `sg-servertest-sample-ssm-profile-0193df65ea1f` |
| 2026-12-04T07:15:36 | provisioned | instance | `i-0734…5946` |
| 2026-12-04T07:17:41 | executed | deploy_teardown_done | `plan-start-check-servertest-sample-202612040714-0193df65ea1f` |

원장: 07:15:09Z start → 07:15:43Z finish(outcome=created, created=4) → 07:17:41Z teardown(outcome=done, left=0)

상태 파일: `phase=executed`, `app=None`, `teardown.status=done`, `auto=False`, `left=[]`, `errors=['db_instance:AccessDenied', 'final_list:db_instance:AccessDenied']`

원장 합계(12-04): 시작 8 · 세션 전 실패로 되돌림 5 → **사용 3/5**(남은 시작 2회).

## 7. 같은 날 추가 실행 1회 더(16:46 KST, 소유자 실행)

6절과 같은 방식(원본에서 자동 생성, 가림). 판정도 같다: 생성·되돌리기·남은 것 0개 ✅(CPC 기록), RDS 재조회 ⚠️(의도된 경고), AWS 쪽 잔존 확인 ⬜, 앱 실행·50분 자동 되돌리기 ⬜(직접 되돌림).

### `plan-start-check-recall-casebook-202612040742-61addf290ecd`

| 시각(UTC) | 사건 | 코드 | 대상 |
|---|---|---|---|
| 2026-12-04T07:46:19 | gate_decision | ok | `plan-start-check-recall-casebook-202612040742-61addf290ecd` |
| 2026-12-04T07:46:27 | provisioned | security_group | `sg-01b8…1192` |
| 2026-12-04T07:46:28 | provisioned | role | `sg-recall-casebook-ssm-role-61addf290ecd` |
| 2026-12-04T07:46:30 | provisioned | instance_profile | `sg-recall-casebook-ssm-profile-61addf290ecd` |
| 2026-12-04T07:46:45 | provisioned | instance | `i-05a9…1e0c` |
| 2026-12-04T07:49:11 | executed | deploy_teardown_done | `plan-start-check-recall-casebook-202612040742-61addf290ecd` |

원장: 07:46:12Z start → 07:46:53Z finish(outcome=created, created=4) → 07:49:11Z teardown(outcome=done, left=0)

상태 파일: `phase=executed`, `app=None`, `teardown.status=done`, `auto=False`, `left=[]`, `errors=['db_instance:AccessDenied', 'final_list:db_instance:AccessDenied']`

원장 합계(12-04, 이 실행까지): 시작 9 · 세션 전 실패로 되돌림 5 → **사용 4/5**(남은 시작 1회). 6절 끝의 합계는 그 시점 값이다.

## 8. 다섯 번째 실행(12-04(금) 21:06 KST, 소유자 실행) — CPC 기록상 되돌리기 미완료

이 절은 2026-12-05(토)에 덧붙였다. 1~7절의 「4회」와 「사용 4/5」는 이 실행을 담지 않은 값이다.

| 항목 | 판정 | 근거 |
|---|---|---|
| 서버·접속 자원 생성(4개) | ✅ | 감사 기록 `provisioned` 4건 · 원장 `finish created 4` · 아래 CloudTrail |
| AWS 쪽 삭제 호출 | ✅ 네 자원 모두에 CPC 세션의 호출이 있다 | 아래 CloudTrail: 서버 종료 21:07:50·21:08:02 → 인스턴스 프로파일 21:08:30 → 역할 21:08:33 → 보안 그룹 21:08:34(KST). 세션 이름 `server-guard-l2`는 CPC가 역할을 맡을 때 붙인다(`aws_session.py:49`·`:286`) |
| 삭제 호출의 성공·지금 잔존 | ⚠️ 받은 점검 출력과 알려진 ID 조회에서 남은 것이 보이지 않음 | CloudTrail 출력에는 오류 코드가 없다 ⬜. 점검 출력에는 점검 계정(호출 주체)·시각 줄이 없고, ID 조회 출력에는 시각만 있다(아래 두 절). 12-07(월) 재점검에서도 보이지 않았다(이 절 끝) |
| CPC의 「이번 배포 되돌리기」 완료 기록 | ❌ 없음(원인 ⬜) | 원장에 `teardown` 항목 없음 · 감사 기록에 `deploy_teardown_done` 없음 · 상태 파일 `teardown.status = running`, `auto = false`, `attempts = 0`(12-05(토) 11:36 KST 확인). 시연 녹화(저장소 밖)는 「되돌리는 중(서버 종료 대기)」에서 끝난다 ⚠️. 12-05(토) 11:25 KST에 웹 서버 프로세스가 없었고 언제 꺼졌는지는 모른다 |
| 누가 시작했는가 | ⚠️ 사람이 누른 되돌리기 | `auto = false`이고 첫 삭제 호출이 생성 약 32초 뒤라 50분 자동 되돌리기가 아니다. 소유자 보고 「우리가 만든 서비스의 정리 버튼을 사용함」 |
| 만든 뒤 1시간 안 정리(D-091 ①) | 삭제 호출은 생성 약 76초 안 ✅ · CPC 기록으로 완료 확인 안 됨 | 50분 자동 되돌리기가 실제 AWS에서 동작한 적은 여전히 없다 ⬜ |

| 시각(UTC) | 사건 | 코드 | 대상 |
|---|---|---|---|
| 2026-12-04T12:06:58 | gate_decision | ok | `plan-start-check-servertest-sample-202612041206-a18fbe438dfe` |
| 2026-12-04T12:07:06 | provisioned | security_group | `sg-09b7…cc4e` |
| 2026-12-04T12:07:07 | provisioned | role | `sg-servertest-sample-ssm-role-a18fbe438dfe` |
| 2026-12-04T12:07:08 | provisioned | instance_profile | `sg-servertest-sample-ssm-profile-a18fbe438dfe` |
| 2026-12-04T12:07:18 | provisioned | instance | `i-05c8…33db` |

원장: 12:06:52Z start → 12:07:25Z finish(outcome=created, created=4) → **teardown 없음**. 원장 합계: 시작 10 · 세션 전 실패로 되돌림 5 → **사용 5/5**.

### CloudTrail 이벤트 기록(소유자 조회, 2026-12-05(토) 12:03 KST)

AWS CloudShell에서 `aws cloudtrail lookup-events`(조회만, 시작 시각 2026-12-04T12:00Z, EC2는 `ap-southeast-2`, IAM은 `us-east-1`, 열: 시각·호출 주체 이름·첫 번째 자원)의 출력이다. 자원 ID는 가렸고, CPC 세션이 아닌 호출 주체 이름은 바꿔 적었다. 에이전트는 AWS를 부르지 않았다(DEC-006).

```text
Sat Dec  5 03:03:39 AM UTC 2026
== RunInstances
2026-12-04T12:07:17+00:00  server-guard-l2      vpc-09e9…9636
2026-12-04T12:07:11+00:00  server-guard-l2      ami-0730…0078
== TerminateInstances
2026-12-04T12:08:02+00:00  server-guard-l2      i-05c8…33db
2026-12-04T12:07:50+00:00  server-guard-l2      i-05c8…33db
== CreateSecurityGroup
2026-12-04T12:07:04+00:00  server-guard-l2      vpc-09e9…9636
== DeleteSecurityGroup
2026-12-04T12:08:34+00:00  server-guard-l2      sg-09b7…cc4e
== CreateRole
2026-12-04T12:07:06+00:00  server-guard-l2      AROA…(역할 ID)
== DeleteRole
2026-12-04T13:00:25+00:00  (CPC 세션 아닌 주체)  sg-start-test
2026-12-04T12:08:33+00:00  server-guard-l2      sg-servertest-sample-ssm-role-a18fbe438dfe
== DeleteInstanceProfile
2026-12-04T12:08:30+00:00  server-guard-l2      sg-servertest-sample-ssm-profile-a18fbe438dfe
```

- 계정 일치 ✅: 서버·보안 그룹 ID와 역할·프로파일 이름이 이 실행의 감사 기록(위 표)과 같다.
- `RunInstances`가 두 번(12:07:11·12:07:17)이다. 새 인스턴스 프로파일의 IAM 전파 지연에 대한 재시도(`boto3_compute.py:244-252`)로 **추정** ⚠️ — 첫 호출의 오류 코드는 출력에 없다. 감사 기록과 종료 호출의 서버는 하나다.
- 시작용 역할 `sg-start-test`의 삭제 호출이 12-04(금) 22:00:25 KST에 있다 ✅(성공 여부 ⬜).

### 소유자의 읽기 전용 점검 출력(2026-12-05(토), 붙여 받은 원문의 해당 부분) — ⚠️

점검은 조회·목록 명령만 쓰는 스크립트(저장소 밖)로 했다. **붙여 받은 출력에 점검 계정(호출 주체)과 시각 줄이 없어**, 아래 `(없음)`은 「받은 출력에서 찾지 못함」으로만 쓴다.

```text
== 1. 21:06 배포의 네 자원
[EC2(종료되지 않은 것)] (없음)
[보안 그룹] (없음)
[IAM 역할] (없음)
[인스턴스 프로파일] (없음)
```

- 이하 요약 ⚠️: 시드니(ap-southeast-2)·서울(ap-northeast-2) 각각의 종료되지 않은 EC2 · EBS 볼륨 · 자기 스냅샷 · 자기 AMI · 탄력 IP · `sg-`/`sgcmp`/`server-guard` 이름의 보안 그룹 · RDS 인스턴스 · RDS 수동 스냅샷 · CloudFormation 스택 · CloudWatch 알람 · Lambda 함수 · 로그 그룹 · AWS Backup 금고, 그리고 IAM의 같은 이름 규칙의 역할 · 인스턴스 프로파일 · 관리형 정책이 `(없음)`. 사용자 `sg-tester`는 `NoSuchEntity`. 남은 IAM 사용자 이름은 옮기지 않는다.
- **점검하지 않은 것** ⬜: 두 리전 밖, S3, Resource Explorer, 서비스 연결 역할, 청구액, 팀 계정.

### 알려진 ID·이름 조회(소유자, 2026-12-05(토) 12:09 KST) — ⚠️

AWS CloudShell에서 이 실행의 네 자원을 ID·이름으로 조회했다(`describe-instances`·`describe-security-groups`는 ID 필터, `get-role`·`get-instance-profile`은 이름). 붙여 받은 출력 가운데 네 자원에 관한 부분이며, 계정 설정에 관한 한 줄은 옮기지 않았다.

```text
Sat Dec  5 03:09:33 AM UTC 2026
(서버·보안 그룹 조회: 출력 없음)
aws: [ERROR]: An error occurred (NoSuchEntity) when calling the GetRole operation: The role with name sg-servertest-sample-ssm-role-a18fbe438dfe cannot be found.
aws: [ERROR]: An error occurred (NoSuchEntity) when calling the GetInstanceProfile operation: Instance Profile sg-servertest-sample-ssm-profile-a18fbe438dfe cannot be found.
```

- **이 출력에도 호출 계정 줄이 없다**(조회 명령에 그 확인을 넣지 않았다). 6분 전 CloudTrail 조회로 계정 일치를 확인한 CloudShell에서 이어 실행했다는 것은 전제이므로 판정은 ⚠️로 둔다.

### 소유자의 읽기 전용 재점검(2026-12-07(월) 21:41 KST)

12-05(토)와 같은 점검 스크립트(저장소 밖, 조회·목록 명령만)를 소유자가 Mac 터미널에서 다시 실행했다. 이번에는 **시각 줄과 호출 주체 줄이 같은 출력에 있다.** 호출 주체의 내용은 계정 설정에 관한 것이라 옮기지 않는다. 에이전트는 AWS를 부르지 않았다(DEC-006).

```text
== CPC 남은 자원 점검 2026-12-07 21:41 KST
== 1. 21:06 배포의 네 자원
[EC2(종료되지 않은 것)] (없음)
[보안 그룹] (없음)
[IAM 역할] (없음)
[인스턴스 프로파일] (없음)
```

- 이하 요약 ✅(위 출력의 범위 안): 시드니(ap-southeast-2)·서울(ap-northeast-2) 각각의 종료되지 않은 EC2 · EBS 볼륨 · 자기 스냅샷 · 자기 AMI · 탄력 IP · `sg-`/`sgcmp`/`server-guard` 이름의 보안 그룹 · RDS 인스턴스 · RDS 수동 스냅샷 · CloudFormation 스택 · CloudWatch 알람 · Lambda 함수 · 로그 그룹 · AWS Backup 금고, 그리고 IAM의 같은 이름 규칙의 역할 · 인스턴스 프로파일 · 관리형 정책이 `(없음)`. 사용자 `sg-tester`는 `NoSuchEntity`. 남은 IAM 사용자 이름은 옮기지 않는다.
- 이 범위에는 시작용 역할 `sg-start-test`와 권한 스택 `sg-start-permissions`도 들어간다 — 둘 다 보이지 않았다.
- **배포한 계정이 맞는가** ⚠️(소유자 보고): 소유자가 점검에 쓴 프로파일의 계정 번호와 로컬 배포 승인 파일의 `account`를 값을 화면에 찍지 않고 비교해 「같은 계정」이라고 알려 왔다.
- **[알려진 한계]** **점검하지 않은 것** ⬜([알려진 한계 목록](../../../docs/03_safety-systems/알려진-한계-목록-20261207.md) K-14·K-15): 두 리전 밖, S3, Resource Explorer, 서비스 연결 역할, 청구액, 팀 계정, 삭제 호출의 성공 여부(CloudTrail의 오류 코드). **지금 없다는 것이 CPC의 삭제 호출이 성공해서 없어졌다는 증거는 아니다.**
- **[알려진 한계]**(K-14): CPC의 상태 파일은 이 점검으로 바뀌지 않았다 — `teardown.status = running`을 닫는 일은 남아 있다 ⬜.
