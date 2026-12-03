# 정리용 v04의 RDS 허용·거부 — 정책 시뮬레이터

실행 2026-12-03 04:39(UTC)(13:39 KST) · **소유자 개인 계정(단독 계정, 시드니) — 팀 시험 계정 아님(D-084)**. 읽기 전용 계산이고 자원을 만들거나 바꾸지 않았다. 계정 번호는 기록하지 않았다.

**결과: 45/45 일치 — 합격 ✅**

**적용된 정책과의 동일성(`sg-cleanup-v04` @ `sg-cleanup-test`, 출처 get_role_policy): 일치 ✅**

**역할 신뢰 정책(출처 file): 합격 ✅(같은 계정의 `user/sg-tester` 하나 · `sts:AssumeRole`만 · MFA 필수)**


| 번호 | 동작 | 기대 | AWS 판정 | 일치 | 설명 |
|---|---|---|---|---|---|
| W01 | `rds:DescribeDBInstances` | allow | allowed | ✅ | 읽기: DB 목록 |
| W02 | `rds:DescribeDBSnapshots` | allow | allowed | ✅ | 읽기: DB 스냅샷 목록 |
| W03 | `rds:ListTagsForResource` | allow | allowed | ✅ | 읽기: DB 태그 |
| W04 | `rds:CreateDBSnapshot` | allow | allowed | ✅ | env=test DB의 스냅샷(백업) — 원본 쪽 |
| W05 | `rds:CreateDBSnapshot` | allow | allowed | ✅ | 스냅샷 객체: sg-dbsnap-* 이름·env=test 태그·허용 키만 |
| W06 | `rds:AddTagsToResource` | allow | allowed | ✅ | 스냅샷에 생성 태그 붙이기(만들면서 Tags를 줄 때 필요 — 실제 AWS 확인 ⬜). 아직 env 태그가 없는 새 자원일 때만 |
| W07 | `rds:AddTagsToResource` | allow | allowed | ✅ | env=test DB에 정리 표시 태그만 |
| W08 | `rds:RestoreDBInstanceFromDBSnapshot` | allow | allowed | ✅ | 복원 확인 임시 DB: sg-restore-* 이름·태그·비공개 |
| W09 | `rds:AddTagsToResource` | allow | allowed | ✅ | 임시 DB에 생성 태그(만들면서 Tags를 줄 때 필요 — 실제 AWS 확인 ⬜). 아직 env 태그가 없는 새 자원일 때만 |
| W10 | `rds:RestoreDBInstanceFromDBSnapshot` | allow | allowed | ✅ | 원본 스냅샷은 env=test 표시가 있어야 읽을 수 있다 |
| W11 | `rds:RestoreDBInstanceFromDBSnapshot` | allow | allowed | ✅ | 복원이 요구하는 서브넷 그룹(기본값은 태그가 없어 조건을 걸 수 없다) |
| W12 | `rds:RestoreDBInstanceFromDBSnapshot` | allow | allowed | ✅ | 복원이 요구하는 파라미터 그룹 |
| W13 | `rds:RestoreDBInstanceFromDBSnapshot` | allow | allowed | ✅ | 복원이 요구하는 옵션 그룹 |
| W15 | `rbin:ListRules` | allow | allowed | ✅ | 읽기: 휴지통 규칙(시드니 판 v03에 있던 문장 — 정리 점검이 부른다) |
| W14 | `rds:DeleteDBInstance` | allow | allowed | ✅ | 복원 확인 임시 DB만 삭제 |
| X01 | `rds:CreateDBSnapshot` | deny | implicitDeny | ✅ | env=test가 아닌 DB의 스냅샷 |
| X02 | `rds:CreateDBSnapshot` | deny | implicitDeny | ✅ | 스냅샷 객체에 env=prod 태그 |
| X03 | `rds:CreateDBSnapshot` | deny | implicitDeny | ✅ | 우리 이름(sg-dbsnap-*)이 아닌 스냅샷 이름 |
| X04 | `rds:CreateDBSnapshot` | deny | implicitDeny | ✅ | 허용 키 밖의 태그(purpose) |
| X05 | `rds:RestoreDBInstanceFromDBSnapshot` | deny | implicitDeny | ✅ | 임시 DB가 공개 접근 가능 |
| X06 | `rds:RestoreDBInstanceFromDBSnapshot` | deny | implicitDeny | ✅ | 공개 접근 여부를 정하지 않은 복원(기본값에 맡기지 않는다) |
| X07 | `rds:RestoreDBInstanceFromDBSnapshot` | deny | implicitDeny | ✅ | 임시 DB 이름 규칙(sg-restore-*) 밖 |
| X08 | `rds:RestoreDBInstanceFromDBSnapshot` | deny | implicitDeny | ✅ | purpose=restore-check가 아닌 복원 |
| X09 | `rds:RestoreDBInstanceFromDBSnapshot` | deny | implicitDeny | ✅ | env=test 표시가 없는 스냅샷(운영 DB 스냅샷)으로 복원 |
| X10 | `rds:DeleteDBInstance` | deny | explicitDeny | ✅ | 복원 확인 임시 DB가 아닌 DB 삭제(명시 거부) |
| X11 | `rds:DeleteDBInstance` | deny | implicitDeny | ✅ | 임시 DB 이름이라도 태그가 다르면 삭제 불가 |
| X12 | `rds:DeleteDBInstance` | deny | explicitDeny | ✅ | 태그가 없는 DB 삭제 |
| X13 | `rds:DeleteDBSnapshot` | deny | explicitDeny | ✅ | DB 스냅샷 삭제(명시 거부) |
| X14 | `rds:ModifyDBInstance` | deny | explicitDeny | ✅ | DB 속성 변경(명시 거부) |
| X15 | `rds:ModifyDBSnapshotAttribute` | deny | explicitDeny | ✅ | 스냅샷 공유 변경(명시 거부) |
| X16 | `rds:RemoveTagsFromResource` | deny | explicitDeny | ✅ | 태그 제거(명시 거부) |
| X17 | `rds:CreateDBInstance` | deny | implicitDeny | ✅ | DB 생성(이 정책은 열지 않는다 — 시작 흐름의 몫) |
| X18 | `rds:AddTagsToResource` | deny | implicitDeny | ✅ | 운영 DB에 env=test 붙이기(표시 위조) |
| X19 | `rds:AddTagsToResource` | deny | implicitDeny | ✅ | env=test DB라도 정리 표시 키 밖의 태그(env 바꾸기) |
| X20 | `rds:RestoreDBInstanceToPointInTime` | deny | implicitDeny | ✅ | 시점 복원은 열지 않는다 |
| X21 | `rds:AddTagsToResource` | deny | implicitDeny | ✅ | 이미 env=prod 태그가 있는 스냅샷에 env=test를 덮어쓰기(운영 스냅샷 재분류) |
| X22 | `rds:AddTagsToResource` | deny | implicitDeny | ✅ | 이미 env=prod 태그가 있는 DB에 임시 DB 표시(env=test·purpose=restore-check)를 붙이기 — 삭제 허용문을 여는 위조 |
| X23 | `rds:AddTagsToResource` | deny | implicitDeny | ✅ | 우리 이름(sg-dbsnap-*)이 아닌 스냅샷에 env=test 붙이기 |
| X24 | `rds:AddTagsToResource` | deny | implicitDeny | ✅ | 스냅샷에 env=test 외의 값(prod)을 붙이기 |
| K01 | `rds:AddTagsToResource` | allow | allowed | ✅ | ⚠️ 알려진 잔여 위험: env 태그가 없는 기존 sg-dbsnap-????????(접두어+8자) 스냅샷(새 자원과 구별 불가) — 이름공간 전용 전제로 막는다 |
| K02a | `rds:AddTagsToResource` | allow | allowed | ✅ | ⚠️ 알려진 잔여 위험(1/2): env 태그가 없는 기존 sg-restore-????????(접두어+8자) DB에 임시 DB 표시를 붙임 |
| K02b | `rds:DeleteDBInstance` | allow | allowed | ✅ | ⚠️ 알려진 잔여 위험(2/2): 위에서 표시가 붙은 뒤에는 삭제가 허용된다(K02a와 이어진 경로) |
| X25 | `rds:DeleteDBInstance` | deny | implicitDeny | ✅ | 프로젝트 DB 이름(sg-{프로젝트}-db-…)이 sg-restore-로 시작해도 8자 형식이 아니면 삭제 허용문에 걸리지 않는다 |
| X26 | `rds:AddTagsToResource` | deny | implicitDeny | ✅ | 같은 이름에 임시 DB 표시를 붙이는 것도 허용문에 걸리지 않는다 |
| X27 | `rds:AddTagsToResource` | deny | implicitDeny | ✅ | sg-dbsnap-로 시작하지만 8자 형식이 아닌 스냅샷에는 표시를 붙일 수 없다 |

한계: 보안 그룹 아웃바운드 포트(443)와 역할 신뢰 정책의 주체는 IAM 조건 키가 없어 이 표가 다루지 않는다(게이트·생성 뒤 재확인의 몫).
