# 기존 도구 기능 대조표 — 같은 조건에서 이미 무엇을 하는가 (2026-11-19 조사)

| 항목 | 내용 |
|---|---|
| 작성 | 2026-11-19(목) · 웹 조사만 수행(AWS 호출·자격증명·제3자 도구 실행 없음) |
| 목적 | [기획서 v0.1](server-guard-nonops-plan-v01-20261119.md) 3절·3-1절의 "기존 수단 조사"(⚠️ 다수)를 **1차 자료를 직접 열어** 대조한다. 차별점을 주장하기 전에 기존 도구가 이미 하는 일을 확정하는 것이 목적이다 |
| 표기 | ✅ 1차 페이지를 열어 문장을 확인 / ⚠️ 2차·요약만 / ⬜ 찾지 못함. 표 셀의 ✔=하는 일, ✘=못 함(문서에 명시되었거나 해당 목록에 없음), ?=문서에서 확인 못 함 |
| 한계 | 대부분의 AWS 문서 페이지에는 게시일이 보이지 않았다. 문서는 바뀌므로 아래 내용은 **2026-11-19 조회 시점**이다. 버전이 보인 것만 적었다 |
| 읽는 법 | 4개 표(A~D)로 나눴다. 행 (a)~(m)은 의뢰서의 조건과 같다. 셀 끝 `[S번호]`는 5절이 아니라 **2절 출처 목록**의 번호다 |

## 0. 한 장 요약

1. **방치 서버 탐지·중지(a)는 AWS 기본 기능만으로 이미 가능하다.** Compute Optimizer의 idle 판정(14일간 최대 CPU 5% 미만, 하루 네트워크 5MB 미만)과 Cost Optimization Hub의 "중지" 버튼, CloudWatch 알람의 중지 동작, Instance Scheduler가 각각 있다 [S5,S7,S4,S3].
2. **로그 그룹 잔존의 비용 문제는 계정 단위 보존 정책 한 줄로 상당 부분 막힌다.** CloudWatch Logs에 계정 수준 보존 정책(접두사 지정, 기존 그룹에 소급 적용, dry-run, 최소 30일)이 공식 문서에 있다 [S13]. 팀의 "접는 신호"에 이 항목은 이미 해당할 수 있다.
3. **삭제 전 복원 검증된 신선한 백업을 삭제 조건으로 거는 AWS 기능은 찾지 못했다.** EC2 서비스 참조의 조건 키 전체를 확인했으나 스냅샷 존재·나이를 보는 키가 없다 [S27]. AWS Backup은 주기적 복원 테스트와 "최근 복구 지점" 점검을 **보고용**으로만 제공한다 [S20,S21].
4. **"함수 삭제 뒤 로그 그룹이 남는다"는 Lambda 공식 문서에 명시돼 있다** [S14] (팀 ⚠️를 ✅로 올릴 수 있음). 그러나 그 잔존물을 "그 함수에서 나온 것"으로 묶어 주는 기성 도구는 찾지 못했다(⬜, "없음"이 아님).
5. **승인의 대상·조치·만료·재사용 방지 바인딩**은 Budgets 작업의 수동 승인과 Systems Manager `aws:approve`가 가장 가깝지만, 만료·재사용 방지를 문서에서 확인하지 못했다. Change Manager는 **2025-11-07부터 신규 고객 불가**다 [S24].

## 1. 대조표

### 표 A — AWS 기본 기능(예방·방치 중지·비용 알림)

| 조건 | A1 EC2 종료·중지 보호 [S1,S2] | A2 Instance Scheduler / CloudWatch 알람 중지 [S3,S4] | A3 Compute Optimizer·Cost Optimization Hub·Trusted Advisor [S5,S6,S7] | A4 Budgets 작업 / Cost Anomaly Detection [S8,S9] |
|---|---|---|---|---|
| (a) 방치 서버 탐지·중지 | ✘ idle 탐지 없음. 중지·종료를 **막는** 쪽 | ✔ 알람: CPU 낮음→중지(문서 예시 10%·24시간). Scheduler: 태그+일정 중지. Scheduler의 idle 탐지 ? | ✔ idle EC2(최대 CPU<5%·네트워크<5MB/일·14일). Hub에서 **사람이 눌러** 중지(자동 아님). TA 저사용 EC2는 legacy(일평균 CPU≤10%, 14일 중 4일) | △ 예산 초과 시 지정 EC2·RDS 중지 가능. 비용 데이터가 늦다(Budgets 하루 최대 3회 갱신, CAD 최대 24시간) |
| (b) 잔존 자원 탐지 | ✘ | ✘ | △ 연결 안 된 EBS(32일)·읽기쓰기 거의 없는 EBS 탐지. **로그 그룹·IAM 역할은 idle 목록에 없음** | ✘ |
| (c) 연관 자원 묶음 | ✘ | ✘ | ? 자원 단위 목록. 관계 표시 서술 없음 | ✘ (CAD는 원인을 서비스·계정·리전·사용유형으로 분해) |
| (d) 삭제 전 백업 존재 확인 | ✘ | ✘ | △ EBS idle 권고문에 "스냅샷 만들고 삭제 고려" **안내만** (강제 없음) | ✘ |
| (e) 복원 검증·백업 나이 | ✘ | ✘ | ✘ | ✘ |
| (f) 승인(대상·조치·만료·재사용) | ✘ 속성 켜고 끄기뿐 | ✘ | △ 중지 전 확인 창(대상·잃는 것 표시). 승인 바인딩은 아님 | ✔ 작업별 자동/**수동 승인** 선택. 대상·조치는 사전 정의. 만료·재사용 방지 ? |
| (g) 근거 제공 | ✘ | ? | ✔ 지표·기간 기반 권고, 예상 절감액 | ✔ CAD 원인 순위(서비스·계정·리전·사용유형) |
| (h) 되돌릴 수 있는 중지 우선 | ✔ 중지·종료 모두 차단 | ✔ stop과 terminate를 구분해 안내 | ✔ Hub는 **stop만** 제공(종료·삭제 버튼 없음) | ✔ 대상 동작이 EC2·RDS 중지 |
| (i) 감사 기록 | ? | △ 알람 이력 30일 보관. 변조 탐지 ? | △ 중지 시 CloudTrail에 주체 기록. 변조 탐지 ? | ? |
| (j) 중복 실행 방지·멱등 | ? | ? | ? | ? |
| (k) 미리보기 | 해당 없음 | ? | 권고 목록이 곧 미리보기 | ? |
| (l) 설정·권한·난이도 | 속성 1개. **OS 종료·예정 이벤트·Auto Scaling·Spot·인스턴스 스토어 루트는 못 막음** | Scheduler는 스택 배포 필요, 모든 리전의 태그 대상에 영향. 알람은 서비스 연결 역할 필요 | Compute Optimizer·Hub 옵트인 필요. TA 플랜 요건 ? | 작업용 IAM 역할 필요. 관리 계정에서 타 계정 EC2는 못 지정 |
| (m) 비용 | 별도 과금 서술 없음 | Scheduler 문서 표기 추정 월 13.15달러(미국 동부) | Hub의 중지 기능 무료. Compute Optimizer 본체 요금 ? | ? |

### 표 B — 인벤토리·점검·로그 설정

| 조건 | B1 Resource Explorer·Tag Editor [S10,S11] | B2 AWS Config 관리형 규칙 [S12] | B3 CloudWatch Logs 보존·계정 정책·삭제 보호 [S13,S14] | B4 IAM Access Analyzer(미사용 접근) [S16] |
|---|---|---|---|---|
| (a) 방치 서버 | ✘ | △ `ec2-stopped-instance`: 중지된 지 N일(기본 30) 초과. **running idle은 아님** | ✘ | ✘ |
| (b) 잔존 자원 | △ 검색·목록. 필터 목록에 **상태·연결 여부 없음**. IAM 태그는 색인 안 됨. 로그 그룹·IAM 역할 지원 여부 ? | ✔ `ec2-volume-inuse-check`(미연결 볼륨 비준수). 로그 그룹 `cw-loggroup-retention-period-check`는 **만료 없음을 준수로 처리** → "보존 미설정" 탐지 못 함 | ✘ 고아 탐지 기능 없음. 예방 쪽: 보존 설정·삭제 보호 | ✔ 미사용 IAM **역할**·키·암호 탐지(함수 삭제 잔존 여부 판정은 별개) |
| (c) 연관 묶음 | △ `application` 태그/그룹으로 묶음(태그가 먼저 있어야 함). 자동 연관 ✘. Tag Editor는 태그 없는 자원 조회 가능, 유형 최대 20개 | ✘ | ✘ | ✘ |
| (d) 백업 존재 확인 | ✘ | △ `ebs-resources-protected-by-backup-plan`: **백업 플랜에 포함됐는지**(최근 백업 존재가 아님) | ✘ | ✘ |
| (e) 복원 검증·나이 | ✘ | ✘ | ✘ | ✘ |
| (f) 승인 | ✘ | ✘ (수정 조치 연동은 열어 보지 않음 ?) | ✘ | ✘ |
| (g) 근거 | 검색 결과 속성 | 규칙별 준수/비준수 | dry-run: 영향 그룹 수·저장량 상위 20개 | findings(미사용 기간·서비스) |
| (h) 되돌릴 수 있는 조치 우선 | — | — | △ 보존 설정은 설정이지만 **짧게 줄이면 기존 로그가 삭제**됨(문서 경고, 되돌릴 수 없음) | — |
| (i) 감사 기록 | ? | ? | ? | ? |
| (j) 멱등 | ? | ? | 정책은 선언형(멱등 여부 ?) | ? |
| (k) 미리보기 | 읽기 전용 검색 | ? | ✔ `--dry-run`(정책 생성·삭제 시) | 읽기 전용 |
| (l) 난이도·지연 | 2025-10-06부터 기본 활성(현재 리전 검색). 교차 리전은 집계 리전 지정 필요. 결과 최대 1,000건 | 규칙 설정 필요. 볼륨 규칙은 인스턴스 이벤트 직후 **일시 비준수**가 생길 수 있다고 문서가 설명 | 정책은 **생성 24시간 뒤 적용**, 최소 30일, 소급 적용 시 기존 장기 보존을 **덮어씀** | 분석기 생성 필요 |
| (m) 비용 | 검색 무료(인벤토리 구축 중 API 호출 비용 가능) | ? | 보존 설정 자체 비용 서술 없음 | **유료**(분석 역할·사용자 수 기준) |

### 표 C — 정리(삭제) 도구

| 조건 | C1 cloud-nuke(gruntwork-io) v0.53.0 [S17] | C2 aws-nuke(ekristen) v3.69.1 [S18] | C3 Cloud Custodian 0.9.53.0 [S30] | C4 Komiser [S31] |
|---|---|---|---|---|
| (a) 방치 서버 | ✘ idle 판정 없음. EC2는 **종료**(소스에서 TerminateInstances 확인). 종료 보호 켜진 인스턴스는 제외 | ✘ idle 판정 없음. EC2 삭제. 설정에 종료·중지 보호 **해제** 옵션 있음 | ✔ `offhour`/`onhour` 태그 일정으로 **stop**. 지표 기반 idle 필터 ? | ⚠️ 페이지에 idle·미태그 자원 표시 문구만 |
| (b) 잔존 자원 | ✔ 나이·태그·이름 기준. EBS는 available·creating·error 상태만 대상(소스). 로그 그룹·IAM 역할·Lambda 지원. "함수 삭제 뒤 고아"는 판단 못 함 | ✔ 속성 필터: EC2Volume `State`, 로그 그룹 `LastEvent`·`RetentionInDays`, IAMRole `LastUsedDate`. 단 필터는 **지킬 것**을 지정하는 방식 | ✔ EBS `Attachments: []` 필터 + 지연 삭제. 로그 그룹·IAM 역할 리소스 지원 ? | ? |
| (c) 연관 묶음 | △ VPC 하위 자원은 의존 순서로 자동 정리. 그 외 ✘ | ✘ 의존성 무시하고 재시도(`--max-wait-retries` 있음) | ✘ 정책 하나가 리소스 유형 하나 | ? |
| (d) 삭제 전 백업 확인 | ✘ AWS Backup이 만든 자원은 자동 제외(백업 확인이 아니라 보호) | ✘ | ✘ EBS `delete`에 스냅샷 선행 옵션 없음(소스). 같은 정책에 snapshot 동작을 넣을 수는 있으나 완료·복원 확인 ? | ✘ |
| (e) 복원 검증·나이 | ✘ | ✘ | ✘ | ✘ |
| (f) 승인 | △ 확인 프롬프트(`--force`로 생략). 대상·만료 바인딩 ✘. `cloud-nuke-after` 날짜 태그로 보호, `cloud-nuke-excluded=true` 태그로 제외 | △ 계정 별칭 입력 확인 2회+지연(기본 10초). 차단 목록(blocklist) | △ `mark-for-op`: **N일 뒤 조치**를 태그로 예약, `unmark`로 취소. 사람 승인은 아님 | ? |
| (g) 근거 | 목록(table/json, 파일 출력). 사유는 나이·이름 수준 | `would remove`/`filtered by config` 출력 | 표시 태그 메시지, `notify` 동작 | ? |
| (h) 되돌릴 수 있는 조치 우선 | ✘ 삭제 위주 | ✘ | ✔ 정책 단계화(예: 중지 → 표시 → 삭제) 가능 | ? |
| (i) 감사 기록 | 로그·출력 파일. 변조 탐지 ✘ | ? | ? (클라우드 측 CloudTrail 의존) | ? |
| (j) 멱등·중복 방지 | 일부 자원은 첫 발견 시각 태그(`cloud-nuke-first-seen`)를 써서 나이를 잼 | 반복 실행으로 의존성 해소 | 같은 날 삭제 정책을 돌려야 함(문서 주의). offhours는 인스턴스 나이 1시간 필터로 재중지 방지 | ? |
| (k) 미리보기 | ✔ `--dry-run`, `inspect-aws` | ✔ **기본이 dry-run**, `--no-dry-run`이어야 삭제 | ✔ `custodian run --dryrun` | ? |
| (l) 난이도·기본 동작 | 기본 `cloud-nuke aws`는 **계정 전체 삭제**(README가 운영 계정 금지 경고). config로 유형·태그·시간 필터 | 설정 파일 필수, 계정 ID·별칭 확인 | YAML 정책, Python | ? |
| (m) 비용 | MIT 라이선스 | MIT 라이선스 | 라이선스 ? | Elastic License 2.0 |

### 표 D — 백업·승인·권한 가드레일

| 조건 | D1 AWS Backup 복원 테스트 + Audit Manager [S20,S21] | D2 DLM·Recycle Bin [S22,S23] | D3 SSM `aws:approve` / Change Manager [S24,S25] | D4 IAM 조건·SCP·권한 경계 [S26~S29] |
|---|---|---|---|---|
| (a)(b)(c) | ✘ | ✘ | ✘ | ✘ |
| (d) 삭제 전 백업 확인 | △ Audit Manager "백업 플랜에 포함" 컨트롤(24시간 주기). **삭제를 막지는 않음** | △ DLM은 태그 대상 스냅샷을 자동 생성(다른 방식 스냅샷은 관리 못 함). 존재 확인 기능 ✘ | ✘ | **✘ 조건 키 없음**: EC2 `DeleteVolume`의 키는 태그·크기·암호화·`ParentSnapshot` 등. 스냅샷 존재·나이 키 ✘ (`SnapshotTime`은 `DeleteSnapshot`용) |
| (e) 복원 검증·나이 | ✔ **주기적 실제 복원**(EC2·EBS 등 지원), 복구 지점은 최신 또는 무작위(범위 1~365일). 성공은 복원 작업 완료가 기본, **내용 검증은 고객이 만드는 Lambda**(선택). 최신성: "최근 복구 지점 생성" 컨트롤(1~744시간/1~31일). 모두 **보고용** | ? DLM의 복원 가능성 검증 서술 ? | ✘ | ✘ |
| (f) 승인 | ✘ | ✘ | ✔ `aws:approve`: 승인자 최대 10명, 최소 승인 수, 기본 7일·최대 30일 시간 제한. 대상·조치는 **런북 실행에 결합**(추론 ⚠️). 재사용 방지 ?. Change Manager는 신규 불가 | △ 태그 조건 허용·거부 가능(`aws:ResourceTag`). 승인 개념 ✘. 태그를 승인 신호로 쓰면 태그 부여 권한도 막아야 함(추론) |
| (g) 근거 | 복원 작업 상태·소요 시간 | — | 승인자 결정(`ApproverDecisions`), 변경 요청 사유 | — |
| (h) 되돌릴 수 있는 조치 우선 | — | ✔ **Recycle Bin**: 삭제된 볼륨·스냅샷·AMI를 보존 규칙 기간 동안 복구(보관분은 정상 요금) | — | — |
| (i) 감사 기록 | CloudTrail에 `StartRestoreJob` 기록 | CloudTrail·EventBridge 연동 | Change Manager는 CloudTrail Lake 연동(변조 탐지 ?) | — |
| (j) 멱등·중복 방지 | ? | ? | Change Manager는 동시 실행·오류 임계 제어 | — |
| (k) 미리보기 | ? | — | ? | ? (정책 시뮬레이터는 열어 보지 않음) |
| (l) 난이도 | 복원 전용 계정 권장, 서비스 연결 역할, 기본 VPC·서브넷 부재 시 EC2 복원 실패 사례 문서화 | 규칙 사전 설정 필요 | `aws:approve`는 멀티 계정·리전 Automation 미지원 | **SCP는 Organizations(모든 기능) 필요, 관리 계정에는 적용 안 됨, 서비스 연결 역할에도 안 닿음** |
| (m) 비용 | 복원 테스트당 비용 + 복원된 자원 비용 | DLM 추가 비용 없음(스냅샷 요금 별도). Recycle Bin 추가 비용 없음 | Change Manager 종량 과금 | IAM·SCP 자체 비용 서술 없음 |

## 2. 출처 목록 (조회 2026-11-19, 모두 직접 열람)

| ID | 출처 | 표시 |
|---|---|---|
| S1 | EC2 중지 보호 https://docs.aws.amazon.com/AWSEC2/latest/UserGuide/ec2-stop-protection.html | ✅ |
| S2 | EC2 종료 보호 https://docs.aws.amazon.com/AWSEC2/latest/UserGuide/Using_ChangingDisableAPITermination.html | ✅ |
| S3 | Instance Scheduler on AWS 개요 https://docs.aws.amazon.com/solutions/latest/instance-scheduler-on-aws/solution-overview.html | ✅ |
| S4 | CloudWatch 알람 EC2 동작 https://docs.aws.amazon.com/AmazonCloudWatch/latest/monitoring/UsingAlarmActions.html | ✅ |
| S5 | Compute Optimizer idle 권고 https://docs.aws.amazon.com/compute-optimizer/latest/ug/view-idle-recommendations.html | ✅ |
| S6 | Trusted Advisor 비용 점검 https://docs.aws.amazon.com/awssupport/latest/user/cost-optimization-checks.html | ✅ (플랜 요건은 페이지에 없음) |
| S7 | Cost Optimization Hub 개요·idle 중지 https://docs.aws.amazon.com/cost-management/latest/userguide/cost-optimization-hub.html , `.../coh-stop-idle-resources.html` | ✅ |
| S8 | Budgets 관리·작업 `.../budgets-managing-costs.html`, `.../budgets-controls.html`, `.../budgets-action-configure.html` | ✅ |
| S9 | Cost Anomaly Detection `.../manage-ad.html` | ✅ |
| S10 | Resource Explorer 개요·쿼리 문법 https://docs.aws.amazon.com/resource-explorer/latest/userguide/welcome.html , `.../using-search-query-syntax.html` | ✅ |
| S11 | Tag Editor https://docs.aws.amazon.com/tag-editor/latest/userguide/find-resources-to-tag.html | ✅ |
| S12 | Config 규칙 4건: `ec2-volume-inuse-check`, `cw-loggroup-retention-period-check`, `ec2-stopped-instance`, `ebs-resources-protected-by-backup-plan` (docs.aws.amazon.com/config/latest/developerguide/<규칙명>.html) | ✅ |
| S13 | CloudWatch Logs 로그 그룹 관리(보존·계정 정책) https://docs.aws.amazon.com/AmazonCloudWatch/latest/logs/Working-with-log-groups-and-streams.html , 삭제 보호 `.../protecting-log-groups-from-deletion.html` | ✅ |
| S14 | Lambda Python 로깅 "Deleting logs" https://docs.aws.amazon.com/lambda/latest/dg/python-logging.html , 로그 그룹 구성 `.../monitoring-cloudwatchlogs-loggroups.html` | ✅ (함수 삭제 시 로그 그룹 유지 명시) |
| S15 | Lambda **실행 역할**이 함수 삭제 뒤 남는다는 서술: 검색 결과 요약만 | ⚠️ |
| S16 | IAM Access Analyzer https://docs.aws.amazon.com/IAM/latest/UserGuide/what-is-access-analyzer.html | ✅ |
| S17 | cloud-nuke: README·docs(cli-usage, configuration, supported-resources)·소스(`aws/resources/ebs.go`, `ec2.go`)·릴리스 v0.53.0(2026-10-20), https://github.com/gruntwork-io/cloud-nuke (GitHub API로 열람) | ✅ |
| S18 | aws-nuke(ekristen): README·docs(quick-start, cli-usage, config-filtering, resources/*)·릴리스 v3.69.1(2026-11-05), https://github.com/ekristen/aws-nuke | ✅ |
| S19 | rebuy-de/aws-nuke 저장소 상태(보관됨, 마지막 푸시 2024-10-15, 마지막 릴리스 v2.25.0) | ✅ |
| S20 | AWS Backup 복원 테스트·검증 https://docs.aws.amazon.com/aws-backup/latest/devguide/restore-testing.html , `.../restore-testing-validation.html` | ✅ |
| S21 | Backup Audit Manager 컨트롤 `.../controls-and-remediation.html` | ✅ |
| S22 | Data Lifecycle Manager https://docs.aws.amazon.com/ebs/latest/userguide/snapshot-lifecycle.html | ✅ (개요만) |
| S23 | EBS Recycle Bin https://docs.aws.amazon.com/ebs/latest/userguide/recycle-bin.html | ✅ |
| S24 | Systems Manager Change Manager https://docs.aws.amazon.com/systems-manager/latest/userguide/change-manager.html | ✅ |
| S25 | Automation `aws:approve` `.../automation-action-approve.html` | ✅ |
| S26 | EC2 IAM 예시 정책(태그 조건 종료 허용) https://docs.aws.amazon.com/AWSEC2/latest/UserGuide/ExamplePolicies_EC2.html | ✅ |
| S27 | EC2 서비스 참조 JSON(액션·조건 키 전체) https://servicereference.us-east-1.amazonaws.com/v1/ec2/ec2.json | ✅ (2026-11-19 수신) |
| S28 | SCP https://docs.aws.amazon.com/organizations/latest/userguide/orgs_manage_policies_scps.html | ✅ |
| S29 | 권한 경계 https://docs.aws.amazon.com/IAM/latest/UserGuide/access_policies_boundaries.html | ✅ |
| S30 | Cloud Custodian: 문서 원본(ebsgarbagecollect, ec2offhours, quickstart)·`c7n/resources/ebs.py`·릴리스 0.9.53.0(2026-10-01), https://github.com/cloud-custodian/cloud-custodian | ✅ |
| S31 | Komiser README https://github.com/mlabouardy/komiser | ✅ (일부만, 자동 조치 서술 없음) |
| S32 | 계정 수준 보존 정책 출시 시점(2026-11-09로 서술)을 알리는 개인 블로그(classmethod) | ⚠️ 시점 확인용 단서일 뿐. 정책 내용 자체는 S13이 ✅ |

## 3. 도구별 메모

**EC2 종료·중지 보호 [S1,S2]** 중지 보호는 중지뿐 아니라 콘솔·CLI·API 경유 종료도 막지만 종료 보호 속성을 자동으로 켜지는 않는다(팀 서술과 일치). 못 막는 것: OS 안에서의 shutdown, AWS의 예정 이벤트, Auto Scaling의 종료, Spot(둘 다 불가), 인스턴스 스토어 루트(중지 보호 불가). 보호는 **속성 변경 권한자**가 풀 수 있어서, "사람이 잘못 누른 종료"는 막아도 "권한 있는 사람이 일부러 푼 뒤의 삭제"는 못 막는다(추론).

**방치 탐지·중지 [S3~S7]** 가장 겹친다. Hub는 idle EC2에 한해 콘솔에서 중지를 직접 실행하게 하며, 자동 실행·일정·지출 제한은 하지 않는다고 문서가 밝힌다. 따라서 "중지를 자동으로, 응답 없으면 대신"은 기성 기능이 아니고, "사람이 눌러야 중지"는 이미 기성 기능이다. 알람 중지는 idle 기준을 사용자가 정해야 하고 데이터 누락 시 INSUFFICIENT_DATA가 될 수 있다고 문서가 경고한다.

**Budgets·CAD [S8,S9]** 작업이 수동 승인 모드를 지원하고 대상 EC2·RDS를 지정할 수 있어 "승인 후 중지"의 단순형은 이미 있다. 다만 비용 데이터가 하루 최대 3회(8~12시간 간격) 갱신되어 방치 **시간** 단축에는 느리다. CAD는 알림과 원인 분해까지이고 조치 기능은 서술에 없다.

**Resource Explorer·Tag Editor [S10,S11]** 필터 목록에 상태·연결 여부가 없어 "연결 안 된 볼륨" 질의는 불가(팀 ⚠️ 확인). 2025-10-06부터 기본 활성이라 도입 문턱은 낮아졌다. 인벤토리이므로 (b)의 "목록 수집 단계"로 활용 가능하나 판정 근거는 제공하지 않는다.

**AWS Config [S12]** 미연결 볼륨은 규칙 하나로 가능. **로그 그룹 보존 규칙은 "만료 없음"을 준수로 보므로 팀이 겨냥한 "보존 미설정" 사고를 잡지 못한다**(규칙 설명 직접 확인). 이 규칙의 이름만 보고 쓰면 오판할 수 있다.

**CloudWatch Logs [S13]** 계정 수준 보존 정책이 공식 문서에 있다: 접두사 또는 전체, 소급(RETROACTIVE)/신규만(NEW_ONLY), 겹치면 가장 긴 기간, 최소 30일, 생성 24시간 뒤 적용, `--dry-run` 제공. 예시 자체가 `/aws/lambda` 접두사다. 로그 그룹 삭제 보호도 있다(기본 꺼짐). 경고 한 가지: 소급 적용은 기존에 더 길게 잡은 보존 기간을 줄여 **로그를 삭제**한다.

**cloud-nuke [S17]** 목록·삭제 대상 유형 125개 이상(README 서술). EC2·EBS·스냅샷·Lambda·로그 그룹·IAM 역할 모두 지원. 필터: `--older-than/--newer-than`, `--resource-type/--exclude-resource-type`, `--region`, config의 `names_regex`·`time_after/time_before`·`tags`(AND/OR)·유형별 `timeout`. `--list-unaliased`류는 **KMS 키 전용**이다. 기본 동작은 계정 전체 삭제 + 확인 프롬프트이고 README가 운영 환경 사용을 강하게 경고한다. 백업 확인·승인 바인딩·사유 설명은 없다.

**aws-nuke [S18,S19]** 2026년 시점에 유지되는 것은 **ekristen/aws-nuke**(v3.69.1, 2026-11-05)다. 원조 rebuy-de는 2024-10 보관(archived)됐고, ekristen README는 자신이 포크라고 밝힌다. 기본이 dry-run이며, 삭제하려면 `--no-dry-run`과 계정 별칭 입력이 필요하다. 문서가 삭제 시도에 대해 "without caring about the dependencies"라고 직접 설명하고 재시도 루프로 해소한다.

**AWS Backup [S20,S21]** 복원 테스트는 **실제로 복원 작업을 돌린다**는 점에서 팀의 L2 "얕은 검증"과 같은 층이다. 지원 유형에 EC2·EBS 포함. 성공 판정은 기본적으로 복원 완료이고, 내용 검증은 EventBridge+Lambda로 사용자가 구현해 결과를 기록한다(한번 기록하면 변경 불가). 최신성 점검 컨트롤도 별도로 있다. 그러나 "이 삭제 요청 직전" 검사와 결합하는 서술은 찾지 못했다.

**SSM 승인 [S24,S25]** `aws:approve`는 승인자·최소 승인 수·시간 제한을 갖는다. 승인이 어떤 자원·조치에 묶이는지는 런북 파라미터에 의존하며 문서가 "승인 바인딩"으로 서술하지 않는다(⬜). Change Manager는 변경 요청·템플릿·캘린더·CloudTrail Lake가 있으나 신규 고객에게 닫혔다.

**IAM 가드레일 [S26~S29]** 태그 조건으로 종료·중지·삭제를 허용·거부하는 것은 공식 예시로 확인된다. SCP는 Organizations가 필요하고 관리 계정에는 적용되지 않아 소규모 단일 계정 팀에는 안 맞을 수 있다. **백업의 존재·나이를 조건으로 거는 키는 없다.** 따라서 "삭제를 백업 확인에 묶는" 일은 정책이 아니라 정책 **밖의 확인 단계**가 해야 한다(팀 설계와 같은 방향).

**Cloud Custodian [S30]** 가장 개념이 가깝다. `mark-for-op`(N일 뒤 조치 예약)+`marked-for-op` 필터+`unmark`로 **유예 후 삭제** 구조가 이미 있고, `notify`, `--dryrun`, offhours 중지가 있다. EBS 삭제 동작은 스냅샷·복원 확인 옵션이 없다(소스). 승인은 "유예 시간"이지 승인자 행위가 아니다.

**그 외** Cost Optimization Hub는 위에 포함. Komiser는 인벤토리·비용 대시보드이고 자동 조치 서술이 없다(⬜). Well-Architected Tool·steampipe는 조사하지 않았다(⬜, 5절).

## 4. 우리 기획과 겹치는 부분 / 겹치지 않는 부분

### 4-1. 이미 기존 도구가 하는 일 (차별점 주장 금지)

| 팀 주장 요소 | 이미 있는 것 | 근거 |
|---|---|---|
| 방치 서버 탐지 | idle 판정(CPU·네트워크·14일), 알람 기반 중지, 일정 중지 | S3,S4,S5 |
| 사람이 확인한 뒤 중지 | Hub의 "중지" 버튼(확인 창에 손실 내용 표시) | S7 |
| 예산 초과 시 승인 후 중지 | Budgets 작업 수동 승인 | S8 |
| 연결 안 된 볼륨 탐지 | Compute Optimizer(32일), Config 규칙, cloud-nuke 상태 필터, Custodian 필터 | S5,S12,S17,S30 |
| 로그 그룹 보존 미설정 예방 | 계정 수준 보존 정책(접두사 지정·dry-run), 삭제 보호 | S13 |
| 미사용 실행 역할 탐지 | IAM Access Analyzer 미사용 접근, aws-nuke `LastUsedDate` 필터 | S16,S18 |
| 복원 시험의 존재 | AWS Backup 복원 테스트(주기·EC2/EBS 지원·사용자 검증 훅) | S20 |
| 백업 최신성 점검 | Audit Manager "최근 복구 지점" 컨트롤(보고용) | S21 |
| 삭제 후 되돌림 | Recycle Bin(볼륨·스냅샷·AMI) | S23 |
| 유예 후 삭제 + 취소 | Cloud Custodian `mark-for-op` / `unmark` | S30 |
| 삭제 미리보기 | cloud-nuke `--dry-run`, aws-nuke 기본 dry-run, Custodian `--dryrun` | S17,S18,S30 |

### 4-2. 이번 조사에서 찾지 못한 것 (차별점 후보, 단 "없음"이 아니라 ⬜)

1. **삭제 요청 직전에 "복원 검증된 + 일정 나이 이내" 백업을 요구해 삭제를 막는 게이트.** IAM 조건 키에는 없음 ✅(S27). Backup 컨트롤은 보고용 ✅(S21). 도구 쪽은 cloud-nuke·aws-nuke·Custodian 모두 해당 기능을 문서·소스에서 못 찾음.
2. **함수 삭제 뒤 남은 로그 그룹·실행 역할을 "그 함수의 잔존물"로 묶어 근거와 함께 제시.** Resource Explorer의 묶음은 태그·애플리케이션 선행이 필요하고 IAM 태그는 색인되지 않음 ✅. 연관 판정을 하는 기성 도구는 찾지 못함 ⬜.
3. **승인의 대상·조치·만료·재사용 방지 바인딩.** Budgets·`aws:approve`가 근접하나 만료·재사용 방지 서술 ⬜. 다른 기성 정리 도구는 확인 프롬프트·유예 기간 수준.
4. **위 1~3을 하나의 흐름(승인 → 최신 백업 확인 → 중지 → 삭제 → 기록)으로 묶는 것.** 각 조각은 위 표에 흩어져 있고 통합 도구는 찾지 못함 ⬜(팀 기획서 3-1 결론과 일치하나, 여전히 "찾지 못함"이지 "없음"이 아님).

### 4-3. 에이전트가 불필요해질 수 있는 지점 (팀의 접는 신호 점검)

- **로그 그룹 잔존 비용(시나리오 12·14)**: 계정 수준 보존 정책(예: `/aws/lambda` 접두사에 N일)과 신규 로그 그룹 대상 `NEW_ONLY`만으로 "보존 없음" 상태 자체가 사라진다 [S13]. 남는 비용은 N일치 저장분뿐이다. 이 시나리오는 **가이드로 축소**할 근거가 있다. (단, 로그 그룹을 지우는 일과 역할 정리는 정책으로 해결되지 않는다.)
- **방치 과금(M1)**: 알람 중지·Scheduler·Hub 중지로 "중지 자체"는 기성 기능이다. 에이전트의 몫은 "응답 없으면 중지" 같은 **대화·정책 계층**에 한정된다. 사용자가 이런 기능을 몰랐다는 전언(기획서 5절 3번)이 사실이면, 도구를 만들기보다 **안내 문서**가 더 싸다.
- **콘솔 오조작 종료(M2)**: 종료 보호+중지 보호를 켜면 콘솔·CLI·API 경유 종료는 막힌다 [S1,S2]. 에이전트가 해야 할 일은 보호 속성을 **일괄로 켜는 설정 점검**으로 줄 수 있다. 한계(OS 종료, 권한자 해제)는 기성 기능으로 못 막는다.
- **접는 판정 보조**: 위 세 항목이 모두 "기본 설정으로 해결"에 해당하면 팀의 접는 신호(기본 설정만으로 막히면 가이드로 축소)가 발동한다. 남는 근거는 4-2의 1·3·4(백업 게이트·승인 바인딩·통합 흐름)뿐이고, 이는 시험으로 검증되지 않은 가설이다.

## 5. 확인하지 못한 것(⬜)과 이유

| # | 항목 | 이유 |
|---|---|---|
| 1 | Resource Explorer가 IAM 역할·로그 그룹을 지원 유형에 포함하는지 | 지원 유형 페이지를 열지 않음 |
| 2 | Instance Scheduler의 idle 탐지·승인 기능 | 개요 페이지에 서술 없음(없다는 명시도 없음) |
| 3 | Trusted Advisor 비용 점검의 지원 플랜 요건 | 페이지에 요건이 없고(제외 API 설명에만 상위 플랜 언급) 다른 페이지는 열지 않음 |
| 4 | DLM의 복원 가능성 검증·삭제 차단 | 열린 페이지가 개요뿐 |
| 5 | Backup 복원 테스트 **계획 상세**(`restore-testing-plan` 페이지) | 가져오기가 본문 없이 제목만 반환해 사용하지 않음. 선택 알고리즘 이름은 열람한 다른 페이지(복구 지점 선택: 최신 또는 무작위, 기간 창)로 대체 |
| 6 | `aws:approve`의 승인 재사용 방지, Change Manager의 자원 바인딩 세부 | 개요·액션 페이지에 서술 없음. 하위 페이지는 열지 않음 |
| 7 | Custodian의 로그 그룹·IAM 역할 리소스, 지표 기반 idle 필터, 라이선스, `notify` 상세 | 정책 예시 문서 중 EBS·offhours만 열람 |
| 8 | Komiser의 자동 조치·최근 유지 상태 | README에 서술 없음 |
| 9 | steampipe, Well-Architected Tool | 시간상 조사하지 않음(이 도구들은 조회·점검 위주로 보이나 확인 안 함) |
| 10 | AWS Billing·Cost Management MCP 서버, Lambda 함수 URL 문서, CloudTrail 90일 서술 | 팀 3-1 항목 중 이번에 다시 열지 않음 |
| 11 | Lambda **실행 역할**이 함수 삭제 뒤 남는다는 공식 문장 | 검색 요약만(S15 ⚠️). 팀의 시험 B(직접 재현)가 더 강한 근거 |
| 12 | 계정 수준 보존 정책의 **공식 출시 공지·날짜** | 공식 What's New를 찾지 못했고 개인 블로그(S32 ⚠️)만 시점을 말함. 정책 내용은 S13 ✅ |
| 13 | Config·Compute Optimizer 본체·CAD·Budgets 요금, aws-nuke 보호 해제 설정의 **기본값** | 요금·기본값 페이지를 열지 않음 |
| 14 | cloud-nuke의 EC2 **중지**(stop) 지원 여부 | 소스에서 종료만 확인했고 전체 소스를 읽지는 않음(⚠️ 부분 확인) |

## 6. 다음 측정에 쓸 수 있는 관찰 가능한 항목 (지금 실행 제안 아님, 읽기 전용·dry-run 범위)

| 관찰 대상 | 관찰할 것 | 근거 |
|---|---|---|
| cloud-nuke `inspect-aws --output-format json`·`--dry-run` | 출력 필드(리소스 유형·ID·나이 포함 여부), 사유 표시 여부, EBS가 available 상태만 나오는지, 로그 그룹·역할이 함수 이름 접두어로 필터되는지 | S17 |
| aws-nuke 기본 dry-run 출력 | `would remove` / `filtered by config` 줄 형식, `LastEvent`·`LastUsedDate` 속성 필터로 "미사용 역할·로그 그룹"을 재현할 수 있는지 | S18 |
| `aws logs put-account-policy --dry-run` | 영향 로그 그룹 수·저장량 상위 20개 출력 형식, `/aws/lambda` 접두사 적용 시 실제 영향 | S13 (정책은 만들지 않고 dry-run만) |
| Resource Explorer 쿼리 | `resourcetype:ec2:volume`, `resourcetype:logs:log-group`, `tag:none` 결과가 상태 필드를 담는지, IAM 역할이 검색되는지(⬜ 1번 해소) | S10 |
| Config 규칙 평가 | `ec2-volume-inuse-check`·`ebs-resources-protected-by-backup-plan` 평가 지연, 로그 그룹 규칙이 만료 없음을 정말 준수로 처리하는지 | S12 |
| Compute Optimizer idle 권고 | 새 볼륨·인스턴스가 권고에 나타나기까지 걸리는 시간(문서: 일 1회 갱신, EBS 미연결 32일 이력) → 방치 탐지 지연 하한 | S5 |
| Budgets·CAD | 비용 데이터 지연(문서: 최대 하루 3회 갱신/24시간)이 "방치 시간" 지표에 주는 하한 | S8,S9 |
| Backup 복원 테스트 상태값 | 작업 상태·검증 상태 필드가 팀의 "복원 검증"과 같은 의미인지(이름만 같은 다른 개념인지) | S20 |
| IAM 정책 시뮬레이터(읽기 전용) | 태그 조건 deny가 `DeleteVolume`·`TerminateInstances`에 기대대로 평가되는지(정책 v03과 대조) | S26,S27 |
| Custodian `--dryrun` | 정책 단계화(mark → delete)를 팀 흐름과 같은 가상 계정에서 비교 가능한지 | S30 |

## 7. 정정 사항 (기획서 3-1 표 대조)

| 3-1 항목 | 직접 열람 결과 | 판정 |
|---|---|---|
| EC2 종료·중지 보호: 별도 속성, 오토스케일링 못 막음 | 중지 보호 페이지 직접 확인. **추가**: OS 종료·예정 이벤트도 못 막음, Spot·인스턴스 스토어 루트 불가 | 확인 ✅ (보강) |
| Resource Explorer: 연결 안 됨 필터 불가(⚠️) | 필터 목록에 상태·연결 필터 없음을 직접 확인. IAM 태그 색인 안 됨. **정정**: 2025-10-06부터 기본 활성, 교차 리전은 집계 리전 설정 필요 | ⚠️→✅ (문서에 "불가"를 명시한 것이 아니라 목록에 **없음**) |
| CloudWatch Logs 기본 "만료 없음" | 공식 페이지 직접 확인 | ⚠️→✅ |
| 계정 단위 보존 정책 신기능 ⬜ | **존재함**(접두사·소급·dry-run·최소 30일·24시간 뒤 적용). 팀 표 3-1의 "미확인 ⬜"은 해소되며 접는 신호 평가에 직접 영향 | ⬜→✅ (출시일은 ⬜) |
| Lambda 로그 그룹: 함수 삭제 뒤 남음(공식 문장 확인 못함 ⚠️) | Lambda 공식 Python 로깅 페이지에 함수 삭제 시 로그 그룹이 자동 삭제되지 않는다는 서술이 있다 | ⚠️→✅ (역할 잔존은 여전히 ⚠️) |
| Budgets 작업: 임계 초과 시 EC2·RDS 중지(⚠️) | 공식 문서로 확인: IAM 정책·SCP 적용 또는 특정 EC2·RDS 지정, **자동 또는 수동 승인**. 타 계정 EC2는 지정 불가. 데이터는 하루 최대 3회 갱신 | ⚠️→✅ (+지연 정보) |
| Cost Anomaly Detection: 알림까지(⚠️) | 공식 문서로 확인: 알림·원인 분해, 최대 24시간 지연, 신규 모니터 24시간, 신규 서비스 이력 10일. 조치 기능 서술 없음 | ⚠️→✅ |
| cloud-nuke: 미리보기·나이 필터 | `--dry-run`, `inspect-aws`, `--older-than` 직접 확인. **추가**: 기본 동작이 계정 전체 삭제이고 확인 프롬프트가 있음, 태그·이름 정규식·시간·유형별 timeout 필터, 보호 태그 | 확인 ✅ (보강) |
| aws-nuke: 계정 전체 삭제로 운영·비운영 구분 못함 | **부분 정정**: 계정 차단 목록, 계정 별칭 확인, 기본 dry-run, 속성 필터가 있다. "구분 못 함"은 과장 | 모순 ❌ (부분) |
| 링크 pkg.go.dev/github.com/gruntwork-io/aws-nuke | 해당 경로는 cloud-nuke의 **옛 저장소 이름**으로 보인다(별 수·릴리스·푸시 시각이 cloud-nuke와 동일, GitHub API 직접 확인). 유지되는 "aws-nuke"는 ekristen/aws-nuke | 정정 필요 ⚠️ (동일 저장소라는 해석은 추정) |
| 백업 신선도를 검사하는 항목은 검색에서 못 찾음(2절 10번) | AWS Backup Audit Manager에 "최근 복구 지점 생성" 컨트롤이 있음(보고용). 삭제 게이트와는 결합되지 않음 | **모순 ❌**("못 찾음"은 틀림, 단 차별점은 "삭제 게이트화") |
| AWS Instance Scheduler 등(최초안 ⚠️) | 직접 확인: 태그·일정 기반 EC2·RDS 시작/중지, 모든 리전 영향, 추정 월 13.15달러(미국 동부). idle 탐지·승인 서술 없음 | ⚠️→✅ |
| 삭제 전 백업 요구는 기성 기능 없음(결론) | EC2 조건 키 전체에서 스냅샷 존재·나이 키 없음을 직접 확인. Backup 컨트롤은 보고용 | 확인 ✅ (단 "찾지 못함"의 한계는 유지) |
| CloudTrail 90일·생성자 필드, Billing MCP, 함수 URL | 이번에 다시 열지 않음 | 확인 불가 ⬜ |
