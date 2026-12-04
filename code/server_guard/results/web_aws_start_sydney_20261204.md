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
