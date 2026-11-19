# 02. 상용 제품·AWS 기본 기능·보도자료 조사 (H2·H3)

| 항목 | 내용 |
|---|---|
| 조사일 | 2026-11-20(금) · 웹 조사만 수행(AWS 호출·자격증명·제3자 도구 실행 없음) |
| 다루는 가설 | H2(방치 탐지·중지·유휴 정리는 기성 제품이 이미 잘 한다) · H3(삭제 직전 복원 검증된 최신 백업 게이트 + 승인 바인딩을 갖춘 도구는 없다) |
| 선행 자료 | [기능 대조표(30건, 2026-11-19)](../alternatives/existing-tools-capability-matrix-20261119.md) — **다시 하지 않고 확장**했다. 이 보고서는 상용 제품·보도자료·2025~26 AI 에이전트·Recycle Bin/Snapshot Lock·Azure/GCP·국내 시장을 추가한다 |
| 표기 | ✅ 페이지를 직접 열어 본문을 확인 / ⚠️ 검색 결과 요약·2차 자료·벤더 홍보·본문이 열리지 않음 / ⬜ 찾지 못함 |
| 주의 | 벤더 문서·보도자료는 모두 판매 주체의 서술(⚠️ 마케팅 편향 가능)이다. 문서는 바뀌므로 2026-11-20 조회 시점 기준이다. "찾지 못함"은 "없음"이 아니다 |

---

## 1. 결론

### H2 — 방치 탐지·중지·유휴 정리는 기성 제품이 이미 잘 한다: **참(선행 조사보다 더 강하게)**

선행 조사(2026-11-19)는 "탐지·중지"까지가 기성 기능이라고 정리했다. 이번 조사에서 **"삭제 자동화"까지 이미 기성 기능이라는 점**이 새로 확인됐다.

1. **AWS Compute Optimizer Automation**: 32일 이상 미연결 EBS 볼륨을 **스냅샷 생성 후 삭제**하는 조치를 규칙(일·주·월 일정, 계정·조직 단위)으로 자동 실행하고, 완료된 건은 스냅샷에서 **롤백**할 수 있다 ✅ [P4,P5]. re:Invent 2025에 발표됐다(2025-12-05자 FinOps Foundation 정리 ✅ [P8]). AWS 문서에 별도 요금 서술은 찾지 못했다(Compute Optimizer 본체는 추가 요금 없음 ✅ [P12']).
2. **Datadog Cloud Cost Management 비용 최적화 자동화**: AWS 12종·GCP 2종·Azure 2종의 삭제·변경 자동화(미연결 EBS 볼륨, 미사용 EBS 스냅샷, 미사용 EC2 인스턴스, 미사용 RDS, NAT 게이트웨이 등). EBS는 삭제 전 스냅샷, EC2는 AMI 생성이 **기본값(끌 수 있음)**, Slack·Teams **승인 선택 기능** ✅ [P15].
3. **CloudFix**(AWS Marketplace, 월 $149~): 30일 이상 중지된 인스턴스에 붙은 EBS 볼륨을 스냅샷 후 삭제하는 fixer ✅ [P19]. **AMS Trusted Remediator**: 미사용 EBS 삭제(스냅샷 기본 켜짐)·idle EC2 중지 ✅ [P13].
4. 탐지·중지는 전과 같이 AWS 기본 기능(Compute Optimizer idle, Cost Optimization Hub "중지", Budgets 작업)과 다수 상용 제품이 한다.

단, 이번 조사에서 **EC2 서버 하나 수준을 넘어 "Lambda 함수 삭제 뒤 남은 로그 그룹·실행 역할을 묶어 정리"하는 상용 제품은 찾지 못했다**(⬜, Datadog은 로그 그룹 *보존 기간 설정*만 자동화 ✅ [P15]).

### H3 — 삭제 직전 복원 검증된 최신 백업 게이트 + 승인 바인딩을 갖춘 도구는 없다: **"부분적으로만 참 — 원래 문장은 철회하고 좁혀야 함"**

| 쪼갠 주장 | 판정 | 근거 |
|---|---|---|
| (a) "삭제 전에 백업(스냅샷)을 만든다" | **차별점 아님(철회)** | Compute Optimizer Automation·Datadog·CloudFix·AMS Trusted Remediator가 이미 한다 ✅ [P4,P15,P19,P13]. Datadog은 **전부 선택 사항**(스냅샷을 끌 수 있고 NAT 게이트웨이·Azure SQL은 스냅샷 없음) ✅ [P15] |
| (b) "복원 검증된(실제로 복원해 본) + 일정 나이 이내인 백업이 없으면 삭제를 막는다" | **찾지 못함(⬜) — 차별점 후보로 유지** | AWS Backup 복원 테스트는 **보고용**이고 삭제와 연결되지 않는다(선행 S20·S21). Compute Optimizer는 삭제 *전*에 복원을 검증한다는 서술이 없고, 롤백은 삭제 *후* 스냅샷에서 새 볼륨을 만드는 방식이며 스냅샷을 지웠거나 볼륨 구성을 바꿨으면 실패한다고 문서가 밝힌다 ✅ [P5]. 이번 조사 대상 24개 제품 중 (b)를 하는 것은 없었다 |
| (c) "승인이 대상·조치·만료에 묶이고 재사용되지 않는다" | **명시적 서술 찾지 못함(⬜) — 단 "승인 게이트 자체"는 차별점 아님** | Vantage(작업 계획 게시 → 명시적 클릭 → 일회성 승인, Owner만) ✅ [P17], Datadog(Slack·Teams 승인 후 실행) ✅ [P15], Azure SRE Agent(제안 작업별 Approve/Deny, 관리자만) ✅ [P27], PagerDuty(조치별 승인 설정) ✅ [P26], SSM `aws:approve`(승인자·최소 승인 수·기본 7일/최대 30일 제한) ✅ [P12]가 **이미 "사람 승인 후 실행"을 제공**한다. 만료·재사용 방지를 **명시적 속성으로 문서화한** 곳은 없었다(승인 요청이 특정 실행에 1:1이라 암묵적으로 묶일 가능성은 있으나 문서로 확인 안 됨) |
| (d) "(a)+(b)+(c)를 한 흐름(승인→최신 백업 확인→중지→삭제→기록)으로 통합" | 찾지 못함(⬜) | 위 조각이 제품마다 흩어져 있다. 가장 가까운 것은 Datadog(승인+스냅샷+예약 실행) ✅ [P15] |

**한 줄 요약**: "삭제 전 백업"과 "사람 승인"은 이미 기성 기능이다. 남는 차별점 후보는 ① **복원 검증 + 나이 상한을 삭제의 실패-폐쇄(fail-closed) 전제 조건으로 거는 것**, ② **승인 토큰의 대상·조치·만료·1회용 바인딩을 명시하고 검증 가능하게 하는 것**, ③ **Lambda·로그 그룹·IAM 역할 같은 EBS 밖 자원의 잔존물 묶음 정리**다. 세 가지 모두 "찾지 못함"이지 "없음"이 아니며, ①·②는 **소규모 팀에게 실제로 필요한 수준인지**가 별도 검증 과제다(3절의 Recycle Bin 평가 참조).

---

## 2. 비교표

표기: 삭제 = 해당 제품이 자원을 **삭제할 수 있는가**(✔ 기능 서술 확인 / △ 일부·계획 / ✘ 서술 없음). 대상 고객·가격은 공개된 것만.

### 2-A. AWS 기본 기능·AWS 에이전트

| # | 제품/서비스 | 주체 | 날짜 | 자동화 범위 | 삭제 가능? | 안전장치 | 대상 고객·가격 | 확인 | URL |
|---|---|---|---|---|---|---|---|---|---|
| P1 | Cost Optimization Hub "idle EC2 중지" | AWS | 문서 날짜 없음(2026-11-20 조회) | idle EC2를 콘솔에서 사람이 눌러 **중지만** | ✘ (중지만, 삭제 버튼 없음) | 확인 창(대상·잃는 것·계속 과금되는 것 표시), 본인 자격증명·IAM·SCP 적용, CloudTrail 기록. **일정·자동 실행·지출 제한 안 함**. ASG·Karpenter·EKS 관리 인스턴스는 불가 | 무료 | ✅ | https://docs.aws.amazon.com/cost-management/latest/userguide/coh-stop-idle-resources.html |
| P2 | Compute Optimizer idle 권고 확대 | AWS | 2026-06-08 | idle 권고 6종 추가(DynamoDB 프로비저닝·ElastiCache·MemoryDB·DocumentDB·WorkSpaces·SageMaker 엔드포인트). 권고만 | ✘ (권고만) | "조치 전 평가" 안내. 자동 조치 서술 없음 | Compute Optimizer 추가 요금 없음 | ✅ | https://aws.amazon.com/about-aws/whats-new/2026/06/aws-compute-optimizer-six-new-idle |
| P3 | Compute Optimizer idle NAT 게이트웨이 권고 | AWS | re:Invent 2025(2025-12-05자 요약) | 32일 CloudWatch 지표로 미사용 NAT 식별 | ✘ (권고만) | HA 구성 보호 | — | ✅(요약글) | https://www.finops.org/insights/aws-reinvent-2025-finops-updates/ |
| P4 | **Compute Optimizer Automation — "스냅샷 후 미연결 EBS 삭제"** | AWS | re:Invent 2025 발표(요약글 ✅). 스냅샷 태그는 2026-02-24 이후분 | 32일 이상 미연결 EBS를 **스냅샷 만든 뒤 삭제**, gp2→gp3 업그레이드. 규칙(일·주·월, 지역·태그·크기·절감액 조건), 계정·조직 단위 | **✔ (EBS 볼륨)** | 삭제 전 스냅샷 자동 생성, 미리보기(일치 조치 목록), 태그 옵트아웃, 사전 적격 검사(⚠️ 2차). **규칙에 조건이 없으면 범위 내 모든 계정·지역에 적용**(문서 경고). 승인 단계 서술 못 찾음 | 요금 서술 못 찾음 | ✅ | https://docs.aws.amazon.com/compute-optimizer/latest/ug/automation-rules.html , .../automation-rec.html |
| P5 | (위) 롤백·이벤트 | AWS | 〃 | 완료 이벤트를 최대 10건씩 롤백 | — | 롤백 = **원본 스냅샷에서 새 볼륨 생성**(볼륨 ID 변경, 태그 복원). **스냅샷을 지웠거나 볼륨 구성을 바꾸면 롤백 실패**. 이벤트 단계 이력(6개월~1년 보관 표시) | — | ✅ | https://docs.aws.amazon.com/compute-optimizer/latest/ug/automation-events.html |
| P6 | AWS FinOps Agent(프리뷰) | AWS | 2026-06-09(What's New) | 비용 질문 답변, 최적화 기회 제시, 이상 조사, 정기 FinOps 작업. Cost Optimization Hub·Compute Optimizer 권고를 가져옴 | ✘ (리소스 변경 서술 없음. Jira 티켓·Slack 게시) | 프리뷰 무료. 승인 절차 서술 없음. AWS 담당자 발언: "완전 자율 조치는 신뢰를 쌓아야 한다"(사람 개입 설계) | **"비용 관리 인력이 없는 소규모 조직"을 대상으로 명시**(SiliconANGLE) — 우리 대상 고객과 겹침. 프리뷰 중 무료, 이후 요금 미공개 | ✅ | https://aws.amazon.com/about-aws/whats-new/2026/06/aws-finops-agent-preview/ , https://siliconangle.com/2026/06/11/aws-launches-finops-agent-bring-ai-cost-governance-cloud-spend-finopsx/ |
| P7 | AWS DevOps Agent | AWS | re:Invent 2025 프리뷰, GA 2026-03-31경(⚠️ 검색·URL 경로. 2차 자료는 04-06도 언급) | 장애 자동 조사·근본 원인·**완화 계획 제시**·예방 권고. 코드 변경 위험 분석(프리뷰) | ✘ (비용·정리 에이전트 아님. 완화 "계획·되돌림 포함" 제공이라고만 서술) | 승인 절차 서술 못 찾음(문서·제품 페이지). Agent Space로 접근 범위 정의. AWS Support 플랜에 크레딧 포함 | 대형 고객 사례(항공·통신). 요금 세부 못 찾음 | ✅(문서·제품 페이지) / GA 날짜 ⚠️ | https://docs.aws.amazon.com/devopsagent/latest/userguide/about-aws-devops-agent.html , https://aws.amazon.com/devops-agent/ |
| P8 | Amazon Q for FinOps / Billing MCP 서버 | AWS | re:Invent 2025 | 절감 탐색·비용 추정·예산 추적·이상 원인. 오픈소스 Billing and Cost Management MCP | ✘ | 조회·분석 중심 | — | ✅(요약글만) | https://www.finops.org/insights/aws-reinvent-2025-finops-updates/ |
| P9 | AWS MCP Server | AWS | 2026-05-06 GA | 모든 AWS API를 호출하는 `call_aws`, 샌드박스 스크립트, 스킬 | △ (호출자 IAM 권한만큼 가능) | "IAM 기반 가드레일", CloudTrail·CloudWatch 지표. **승인 기능 서술 없음**(2차 자료는 사람/에이전트 권한 분리를 IAM·SCP로 하라고 권장 ⚠️) | 추가 요금 없음 | ✅(What's New) | https://aws.amazon.com/about-aws/whats-new/2026/05/aws-mcp-server/ |
| P10 | EBS Recycle Bin | AWS | 문서 날짜 없음(Snapshot Lock은 2023-11, Rule Lock은 2022-11, 태그 제외는 2024-11 — 후자 셋은 검색 요약 ⚠️) | **삭제된 EBS 볼륨(1~7일)·스냅샷·EBS 기반 AMI(1~365일)를 보존 규칙 기간 내 복구**. 인스턴스 종료로 삭제된 볼륨도 보호 | — (삭제를 **되돌리는** 기능) | 규칙을 **미리** 만들어 둬야 보존됨(규칙 없이 삭제하면 영구 삭제). 태그·리전 단위 규칙. Rule Lock(⚠️). 보존 중 볼륨·스냅샷은 정상 과금. EC2 인스턴스·Lambda·로그 그룹·IAM 역할은 대상 아님(지원 자원 목록에 없음) | 추가 요금 없음(보존분 스토리지 과금) | ✅ | https://docs.aws.amazon.com/ebs/latest/userguide/recycle-bin.html , .../recycle-bin-factors.html , .../recycle-bin-concepts.html |
| P11 | EBS Snapshot Lock | AWS | 2023-11-15 | 개별 스냅샷을 기간 동안 삭제 불가로 잠금 | — (삭제를 **막는** 기능) | 잠금 중 "계정 소유자도 삭제 불가", 설정 변경 가능/불가 두 방식. 승인·백업 검증 아님 | 추가 요금 없음 | ✅ | https://aws.amazon.com/about-aws/whats-new/2023/11/amazon-ebs-snapshot-lock/ |
| P12 | SSM Automation `aws:approve`·Change Manager | AWS | Change Manager 신규 고객 불가 2025-11-07(선행 S24 ✅, 이번 검색 재확인 ⚠️) | 런북 일시정지→승인자 승인 후 재개 | 런북 내용에 따라 | 승인자 최대 10명·최소 승인 수, **기본 7일/최대 30일 제한(만료)**, 멀티 계정·리전 자동화 미지원. 승인은 *해당 자동화 실행*에 결합(대상·조치 해시 바인딩이나 재사용 방지의 **명시 서술은 없음**) | 소규모 팀에 신규 불가(Change Manager) | ✅(`aws:approve`) | https://docs.aws.amazon.com/systems-manager/latest/userguide/automation-action-approve.html |
| P13 | AMS Trusted Remediator(Compute Optimizer 연동) | AWS(Managed Services) | 문서 날짜 없음. **AMS Advanced는 2027-06-30 지원 종료** | idle EBS 삭제, idle EC2·RDS 중지, 리사이징 | **✔ (EBS 볼륨)** | 삭제 전 스냅샷(기본 true, 끌 수 있음), 최소 미연결 일수(기본 7, 최대 62), 리사이징 전 AMI | AMS 고객(엔터프라이즈) | ✅ | https://docs.aws.amazon.com/managedservices/latest/userguide/tr-supported-recommendations-co.html |
| P14 | AWS Backup 복원 테스트(2026 업데이트) | AWS | 2026-07 리전 확대, 2026-10 Redshift 지원(둘 다 검색 요약 ⚠️) | 주기적 실제 복원 테스트 | — | 검증은 선택·이벤트 기반(람다), 결과는 **보고용**. 검증 창이 끝나면 복원 자원은 삭제. **삭제 게이트와 결합하는 서술 못 찾음**(선행 S20·S21 ✅ 유지) | — | ⚠️(이번) / ✅(선행) | https://aws.amazon.com/about-aws/whats-new/2026/07/aws-backup-restore-testing-regions/ |

### 2-B. FinOps·비용 플랫폼·SRE 에이전트(상용)

| # | 제품/서비스 | 주체 | 날짜 | 자동화 범위 | 삭제 가능? | 안전장치 | 대상 고객·가격 | 확인 | URL |
|---|---|---|---|---|---|---|---|---|---|
| P15 | **Datadog Cloud Cost — 비용 최적화 자동화(Cost Optimization Automations)** | Datadog | 문서 날짜 없음(GA·프리뷰 여부 서술 없음) | 16종: 미연결 EBS 볼륨·미사용 EBS 스냅샷·DynamoDB 백업/테이블·**미사용 EC2 인스턴스**·**RDS**·NAT·Redshift·CloudWatch Logs 보존 설정·gp2→gp3 등(+GCP·Azure 디스크) | **✔ (다수 자원)** | **삭제 전 스냅샷(EBS·GCP 디스크·Azure 디스크)/AMI(EC2) 기본 켜짐(끌 수 있음)**, RDS·Redshift·DynamoDB는 항상 최종 백업, NAT·Azure SQL은 백업 없음(복구 불가). **Slack·Teams 승인 선택 기능**(대상 요약 게시 → 승인해야 실행). 주기·태그 필터·실행당 자원 수 상한, 변경 이력. 복원 검증·백업 나이 조건 서술 없음 | Datadog 고객. 자동화는 Datadog Workflows 추가 과금 | ✅ | https://docs.datadoghq.com/cloud_cost_management/recommendations/cost_optimization_automation/ |
| P16 | Datadog Bits AI(SRE·Agent Builder 등) | Datadog | DASH 2026(⚠️ 2차 기사 다수) | 알림 조사·근본 원인·코드 수정 제안. 원격 조치는 Agent Builder·가드레일 내 스크립트 | 스크립트에 따라 | 제품 페이지에 비용 에이전트 없음. 승인 서술 없음(2차 자료에 "승인 없이도 가능" 서술 ⚠️) | AI 크레딧 과금(2차 ⚠️) | ✅(제품 페이지) | https://www.datadoghq.com/product/bits-ai/ |
| P17 | Vantage — FinOps Agent / Autopilot | Vantage | FinOps Agent GA 2025-11-20 | Slack 기반 에이전트. **현재 실행은 약정 구매(Savings Plans·RI)만**. 미연결 볼륨 삭제·S3 계층 변경·IaC PR은 "계획"(시기 미정) | △ (삭제는 **계획 단계**) | 모드 두 가지: 자율 / **Owner 승인**(작업 계획 게시 → **명시적 클릭** → 일회성 승인, Owner만). 감사 로그(승인자·변경 자원·실행 시각), 역할 임시 가정 후 해제, 큰 약정은 당일 늦게 큐잉. 무료 체험은 실행 불가 | 무료(월 추적 지출 $2,500까지)·Pro $30/월·Business $200/월·Enterprise 협의. Autopilot은 절감액의 5% | ✅ | https://docs.vantage.sh/vantage_finops_agent , https://www.vantage.sh/blog/finops-ai-agent , https://www.vantage.sh/pricing |
| P18 | Harness CCM — AutoStopping·Asset Governance·Infra Remediation Agent | Harness | 2026-11-12 블로그(2026-11-13 갱신) | 유휴 시 중지·트래픽 시 재시작, 태그 기반 일정 중지 규칙 자동 생성, 비용 인사이트→IaC **PR** 생성 | △ (중지 중심, 파이프라인 예제는 `deleteCloudResources: False`) | **사람이 모든 PR을 검토·병합**, 폭발 반경 점수, 고위험은 승인자 요구. Asset Governance 예제에 승인·백업 단계 없음 | 가격 미공개 | ✅(블로그·파이프라인 문서) / AutoStopping 세부 ⚠️ | https://www.harness.io/blog/close-the-loop-on-cloud-waste , https://developer.harness.io/docs/cloud-cost-management/kb-reference-architecture/patterns/asset-governance-autostopping-pipeline-ec2 |
| P19 | CloudFix | CloudFix(Marketplace) | 문서 날짜 없음 | AWS 절감 fixer 자동 실행(SSM 런북) | **✔ (30일 이상 중지된 인스턴스의 EBS 볼륨)** | 스냅샷 후 삭제(복원 파라미터를 스냅샷 태그에 저장), 임계 일수 설정 가능. **자동 롤백 없음**(수동 재생성). Change Manager 연동(다단계 승인). 일부 저위험 fixer는 승인 없이 실행 | Starter $149/월(연 AWS 지출 25만 달러까지)~Enterprise $2,999/월, 스캔은 무료 | ✅ | https://cloudfix.kayako.com/article/16964-delete-ebs-volumes-attached-to-long-stopped-ec2-instances , https://aws.amazon.com/marketplace/pp/B09VX7K13T |
| P20 | Flexera One(Cloudability 계열) | Flexera | 문서 날짜 없음 | idle 자원·고아 볼륨·스냅샷 식별, 정책 엔진(90+ 기본 정책) | △ ("승인 워크플로 후 종료" 서술. ⚠️ 마케팅) | 승인 워크플로 | 요금 미공개. 2차 리뷰는 "승인 클릭·스크립트 필요" ⚠️ | ✅(제품 페이지) | https://www.flexera.com/products/flexera-one/cloud-cost-optimization |
| P21 | Cast AI | Cast AI | 2026-09-21 블로그 | **쿠버네티스 노드** 통합·리사이징 자동화 | 노드 교체(범용 클라우드 자원 아님) | 노드 템플릿, 절감 임계값 사전 점검, PDB 준수, 정책 밖 조치는 사람 승인, 추천만 모드, 비상 정지, 감사 로그 | — | ✅(블로그) | https://cast.ai/blog/how-cast-ai-automation-decides/ |
| P22 | Antimetal | Antimetal | 페이지 날짜 없음(데모 표시일은 2026-10-22이나 회사 일정 아님) | "Ledger Patrol" 등 에이전트가 유휴 용량·낭비 지출 탐지, **코드·설정 수정 PR 생성** | △ (수정을 PR로 제안·적용) | 사람 검토 후 승인, CI 확인, 병합 후 48시간 관찰 후 재오픈 | 엔지니어링 팀. 가격 미공개 | ✅ | https://www.antimetal.com/ |
| P23 | nOps | nOps | 날짜 없음 | **약정(RI·SP) 구매·관리 자동화**, AI 비용 가시성, FinOps AI 에이전트. 유휴 자원 정리 서술 없음 | ✘ | — | 스타트업~엔터프라이즈, 가격 미공개 | ✅ | https://www.nops.io/ |
| P24 | CloudZero | CloudZero | 날짜 없음 | 비용 할당·AI 지출 가시성. 유휴 정리 자동화 서술 없음 | ✘ | — | 단계별 요금(수치 미공개) | ✅ | https://www.cloudzero.com/ |
| P25 | ProsperOps | ProsperOps | 날짜 없음 | 약정 자동 관리(ADM), 일정(Scheduler). 유휴 정리·EBS 서술 없음 | ✘ | — | 성과 연동("pays for itself") | ✅ | https://www.prosperops.com/ |
| P26 | PagerDuty Paige(SRE 에이전트) | PagerDuty | 2026-11-03 | 알림 조사·런북 실행(서비스 재시작·K8s 복구)·승인된 해결 적용. 자율 해결은 "coming soon" | 런북에 따라(정리 목적 아님) | **조치별 사람 승인 설정**, 그룹별 권한, 근거 표시·롤백 | 가격 미공개(데모) | ✅ | https://www.pagerduty.com/blog/ai/meet-paige-sre-agent/ |

### 2-C. Azure·GCP·국내

| # | 제품/서비스 | 주체 | 날짜 | 자동화 범위 | 삭제 가능? | 안전장치 | 대상·가격 | 확인 | URL |
|---|---|---|---|---|---|---|---|---|---|
| P27 | Azure SRE Agent | Microsoft | GA 2026-03-11(검색 ⚠️), 실행 모드 문서 갱신 2026-06 | 장애 조사·완화 실행, 정기 작업 | Azure 쓰기 작업 가능 | **Review 모드: 인프라 쓰기 작업에 Approve/Deny(관리자만)**. Autonomous 모드는 승인 없이 실행. **응답 계획·정기 작업의 기본값은 Autonomous**, 에이전트 전역 기본값은 Review. 승인 대상은 "Azure 인프라 작업"만(알림 발송 등은 제외) | — | ✅ | https://learn.microsoft.com/azure/sre-agent/run-modes |
| P28 | Azure Copilot Optimization Agent(프리뷰) | Microsoft | 문서 날짜 2026-06-22(갱신 2026-08-10) | 비용·탄소 최적화 권고 설명, CLI·PowerShell **스크립트 생성** | ✘ (스크립트를 사람이 배포) | 지원 자원은 **VM·VMSS뿐**. 예산·알림 자동 생성 불가 | — | ✅ | https://learn.microsoft.com/en-us/azure/operations/optimization |
| P29 | Google Cloud 사용률·낭비 인사이트(Gemini Cloud Assist) / Recommender | Google | 프리뷰 표기(날짜 없음) | idle VM·**idle 디스크**·GKE·Cloud SQL 낭비 인사이트, Gemini 요약·메일 보고. idle 디스크 추천기 = "백업 후 미사용 디스크 제거" | ✘ (인사이트·권고. 적용은 사람) | Recommender Viewer 권한, 프로젝트 권한 필요 | — | ✅(인사이트 문서, 추천기 목록은 한 줄 설명만) | https://docs.cloud.google.com/billing/docs/how-to/finops-utilization-insights , https://docs.cloud.google.com/recommender/docs/recommenders |
| P30 | OpsNow AutoSavings(베스핀글로벌) | OpsNow | 한국 도입 발표 2025-03-31 | **RI·SP 약정 자동 매매**, 적정 사이징 권고(14일 지표), 비용 이상 탐지 | ✘ (청구 계층만 변경, 인스턴스 변경 권한 없음 — 벤더 주장) | "사용자 승인 없이 인스턴스를 시작·중지·수정하지 않음"(벤더 주장 ⚠️), 읽기 전용 권한, 감사 기록 | MSP·일반 기업. 요금 미공개 | ✅(제품 페이지·CIO 기사) | https://www.opsnow.com/en/t1e2s3t4123123123/home-t3 , https://www.cio.com/article/3950216/ |
| P31 | LG CNS FinOps 클리닉 | LG CNS | 2023-03-21 | 멀티클라우드 비용 조회·이상 탐지, 3개월 사용 데이터 권고, **파워 스케줄링(미사용 시간 자동 중단)** | ✘ (중단만) | 서술 없음 | 대기업 멀티클라우드. 요금 미공개 | ✅(보도자료, 오래됨) | https://www.lg.co.kr/media/release/26043 |
| P32 | 국내 공공 가이드(행안부·NIA 등) | — | — | 찾지 못함 | — | — | — | ⬜ | (검색 결과에 공공기관 비용관리 가이드 없음 ⚠️) |

---

## 3. 우리에게 불리한 증거 (필수)

정직하게 평가한다. 아래는 **기성 제품이 이미 같은 일을 하거나 우리 설계를 중복·불필요하게 만들 수 있는 증거**다.

### 3-1. 삭제 자동화·삭제 전 백업·승인이 이미 한 제품 안에 있다 (가장 큰 불리)

- **Datadog 비용 최적화 자동화(P15)**가 우리 기획의 핵심 흐름과 가장 가깝다: 미사용 EBS·EC2·RDS 등 삭제 + **삭제 전 스냅샷/AMI 기본값** + **Slack·Teams 승인 후 실행** + 주기·태그 필터·실행당 상한 + 변경 이력 ✅. 우리와 다른 점은 (1) 복원 검증·백업 나이 조건 없음, (2) 승인 만료·재사용 방지 서술 없음, (3) 자체가 Datadog 고객 전제라는 점뿐이다.
- **Compute Optimizer Automation(P4~P5)**은 AWS 자체·무료 기능(본체 무료, 자동화 요금 못 찾음)으로 "스냅샷 → 삭제 → 롤백"을 일정 규칙으로 제공한다 ✅. 소규모·단일 계정 팀이 **추가 도구 없이** 이미 쓸 수 있다. 사용자 수·가격 문턱 면에서 우리가 이길 수 없다.
- "삭제 전 백업을 요구한다"는 문장 하나는 **더 이상 차별점이 아니다**(CloudFix·AMS Trusted Remediator·Datadog·Compute Optimizer 모두 해당).
- 사람 승인도 **업계 기본기**가 됐다: Vantage(명시적 클릭·일회성·Owner만), Azure SRE Agent(Review 기본), PagerDuty, Datadog, AWS FinOps Agent의 "사람 개입 설계" 발언 ✅. "AI는 제안만, 실행은 코드와 사람"은 방향은 옳지만 **독자 차별점이라고 말하기 어렵다**.

### 3-2. Recycle Bin이 EBS 삭제의 위험을 이미 크게 줄인다 — 우리 게이트 필요성 평가

✅ 근거: EBS 문서 [P10]
- 삭제된 **EBS 볼륨(1~7일)·스냅샷·EBS 기반 AMI(1~365일)** 를 보존 규칙 기간 안에 그대로 복구할 수 있고, **인스턴스 종료로 삭제된 볼륨도 보호 대상**이다. 추가 요금은 없고(보존 중 스토리지는 과금), AWS Backup·DLM이 지운 스냅샷도 규칙에 맞으면 보존된다.
- **리전 단위 규칙**을 태그 제외와 함께 한 번 만들어 두면 이후 삭제는 전부 되돌릴 수 있다. Snapshot Lock(P11)은 백업 스냅샷 자체를 삭제 불가로 잠글 수 있다(소유자도 불가, 변경 불가 설정 가능).
- 즉 **"EBS 볼륨을 잘못 지웠다"는 사고는 Recycle Bin 규칙 1개로 상당 부분 막힌다.** 복원은 "원래 볼륨 그대로" 돌아오므로 "백업이 복원되는지 모르는 문제"가 생기지 않는다(7일 안에서는). 이 범위에서는 **복원 검증된 백업 게이트가 사실상 불필요**하다고 인정해야 한다.
- 그럼에도 남는 빈틈(근거 ✅):
  1. **규칙이 먼저 있어야 한다.** 규칙 없이 삭제하면 영구 삭제다. 첫 규칙은 즉시 적용되지 않을 수 있다("최종 일관성"). 소규모 팀이 규칙을 만들어 뒀는지는 별개 문제다 → *우리 게이트가 "Recycle Bin 규칙 존재"를 확인하면 보강이 됨*.
  2. **보존 기간이 짧다.** 볼륨은 최대 7일이다. 방치 판정(32일 이상)과 삭제 사이의 시차보다 짧은 "뒤늦게 발견되는 문제"(월말 배치 등)는 못 막는다.
  3. **EBS 밖은 대상이 아니다.** 지원 자원 목록은 볼륨·스냅샷·AMI뿐이다 ✅. **EC2 인스턴스 구성, Lambda 함수 코드·설정, CloudWatch 로그 그룹 데이터, IAM 역할·정책**은 되돌릴 수단이 없다(이 4종에 대한 AWS 복구 기능은 이번에 찾지 못함 ⬜ — 없다는 확인이 아님). 우리 기획의 범위(EC2·EBS·Lambda·CloudWatch Logs·IAM 역할)에서 **EBS 비중이 1/5**이므로, 게이트의 효용은 EBS 밖에서 살아남는다.
  4. Recycle Bin은 복구 가능성을 주지만 **"누가·언제·왜 삭제했는가"의 승인 기록**은 주지 않는다(CloudTrail만).
- 평가: **"EBS 삭제 안전" 서사는 Recycle Bin 앞에서 약해졌다.** 차별점은 "백업 게이트"가 아니라 "EBS 밖 자원의 잔존물 정리 + 승인·기록 통합"으로 옮겨야 한다.

### 3-3. 접근성·가격 면에서 기성 대안이 더 쉽다

- Compute Optimizer·Cost Optimization Hub·Recycle Bin·Snapshot Lock은 **무료·기본 기능**이다 ✅. Vantage는 무료 티어(월 추적 지출 $2,500)와 Pro $30/월이 있다 ✅. CloudFix는 월 $149부터다 ✅. 팀이 직접 만드는 에이전트는 **개발 시간 비용**을 이겨야 한다.
- **AWS FinOps Agent(프리뷰, 2026-06-09)가 "비용 관리 인력이 없는 소규모 조직"을 명시적으로 겨냥**한다 ✅(SiliconANGLE). 지금은 권고·티켓까지지만, 같은 AWS가 Compute Optimizer Automation을 이미 갖고 있어 **연결되면 우리 제안과 구조가 같아진다**(추정).
- AWS Change Manager가 신규 고객에게 닫혀(2025-11-07) 소규모 팀이 쓸 수 있는 AWS 네이티브 승인 흐름은 `aws:approve`뿐인데 이는 약점이기도 하고 우리 기회이기도 하다(4절).

### 3-4. 문제 크기를 줄이는 증거

- 로그 그룹 보존은 **계정 수준 보존 정책**으로 상당 부분 해소(선행 S13 ✅), Datadog도 로그 보존 설정을 자동화한다 ✅ [P15]. Compute Optimizer가 idle 권고를 2026-06 6종 더 확대하고 NAT까지 포함해(✅ [P2,P3]) 탐지 사각지대가 줄고 있다.
- Vantage·Harness·Antimetal·Cast AI가 모두 **"사람 승인/PR 병합"을 마지막 단계로 두는 방향**이어서, 승인 게이트는 경쟁 제품도 곧 따라올 수 있다(방어 가능성 낮음).

---

## 4. 우리에게 유리한 증거

1. **복원 검증된 최신 백업을 삭제의 전제 조건으로 거는 제품은 조사한 24개 중 없었다.** AWS Backup 복원 테스트는 보고용이며 삭제와 연동되지 않고(선행 S20·S21, 이번 2026-07·10 업데이트도 리전·지원 자원 확대 수준 ⚠️), Compute Optimizer의 롤백은 삭제 *후* 스냅샷 의존(스냅샷을 지우면 롤백 실패) ✅ [P5]. 사전 복원 검증이 있다는 서술은 찾지 못했다(⬜).
2. **Compute Optimizer Automation의 위험 신호**: 규칙에 조건을 안 주면 범위 내 **모든 계정·지역의 일치 조치에 적용**된다는 문서 경고 ✅. 규칙 단위 승인 단계 서술은 찾지 못함. 시험 시 "스냅샷이 존재하지만 불완전·오래됨·복원 불가인 경우 삭제하는가"는 문서만으로 확인 안 됨(⬜) — **검증 가능한 대조군**이 된다.
3. **Datadog 자동화의 안전장치는 모두 선택 사항**이다: 스냅샷은 끌 수 있고, NAT 게이트웨이·Azure SQL은 백업 자체가 없으며(복구 불가), 승인은 "선택 기능"이다 ✅. "기본 안전(secure by default)·fail-closed"라는 설계 철학 차이를 주장할 수 있다.
4. **승인 바인딩(대상·조치·만료·1회용)을 명시한 제품이 없다.** 가장 가까운 Vantage는 "일회성 승인 + 작업 계획 게시 + 명시적 클릭"이지만 만료·대상 해시는 서술 없음 ✅. SSM `aws:approve`는 시간 제한(7~30일)만 있다 ✅. Azure SRE Agent는 Approve/Deny가 **Azure 인프라 작업에만** 걸리고, 응답 계획·정기 작업의 **기본값이 Autonomous**다 ✅.
5. **EBS 밖 자원 잔존물 묶음 정리 제품 없음**: Lambda 삭제 뒤 로그 그룹·실행 역할 묶음을 다루는 상용 제품은 찾지 못했다. Compute Optimizer·Datadog 자동화 대상 목록에 해당 항목이 없다 ✅(⬜ 완전 부재 확인은 아님). Recycle Bin 지원 자원에도 없다 ✅.
6. **AWS 스스로가 "사람이 개입하는 설계"를 표방**한다(FinOps Agent는 리소스를 변경하지 않고 티켓·알림까지, 담당자 발언 ✅). "AI 제안 / 결정적 코드 + 사람 승인" 구조가 업계 방향과 일치한다는 근거로 쓸 수 있다(H4 지지).
7. **AWS 네이티브 승인 흐름의 공백**: Change Manager 신규 불가(2025-11-07), `aws:approve`는 멀티 계정·리전 자동화 미지원 ✅. 에이전트·MCP 호출에 대한 승인은 AWS MCP Server에 서술이 없고(GA 2026-05-06, IAM·CloudTrail만 ✅ [P9]) AWS DevOps Agent 문서에도 승인 절차 서술을 찾지 못했다 ✅ [P7]. 소규모 팀이 "에이전트의 쓰기 작업"에 붙일 승인 계층은 비어 있다.
8. **Vantage의 삭제 기능은 "계획" 단계**라 아직 출시 전이다 ✅ [P17] — 시장이 삭제 자동화로 가고 있다는 신호이자, 지금은 선점할 여지가 남아 있다는 신호(단 시간 제한이 짧다).

---

## 5. 기획서에 반영할 구체적 제안

1. **차별점 문장 교체**: "삭제 전 백업 + 승인"은 삭제. 대신 아래 3개로 한정해 쓴다 — (ⅰ) *복원 검증(실제 복원 성공 기록) + 나이 상한을 만족하지 못하면 삭제를 거부하는 fail-closed 게이트*, (ⅱ) *대상·조치·계획 해시·만료·1회용 승인 토큰*, (ⅲ) *EBS 밖 자원(Lambda·로그 그룹·IAM 역할)의 잔존물 묶음과 근거*. 모두 "2026-11-20 기준 조사 24건에서 찾지 못함"이라는 한정어를 붙인다.
2. **복구 가능성 증거를 등급화**: `Recycle Bin 규칙 존재(EBS 한정, 최대 7일)` < `스냅샷 존재` < `복원 검증된 최신 스냅샷`. EBS는 Recycle Bin 규칙 존재 확인을 게이트 입력에 포함하고, EBS 밖은 자체 백업·내보내기 수단(예: 함수 패키지·구성 내보내기, 로그 내보내기, 역할·정책 JSON)을 요구하는 방식을 설계한다.
3. **비교 기준선(baseline)에 Compute Optimizer Automation·Datadog 자동화를 올린다**. 팀이 시험으로 보일 것: 같은 합성 시나리오(스냅샷 불완전·오래됨·복원 불가·미연결 볼륨 삭제)에서 기성은 삭제를 진행하고 우리는 막는다는 **차이를 실측**. 단 기성 도구를 실제 실행하지 않고 문서·미리보기(일치 조치 목록 보기 ✅)로만 비교할 수 있는 범위를 먼저 정한다 — 실행 결과를 보지 않은 부분은 "문서상 서술 없음"으로만 쓴다.
4. **EBS 시나리오는 "접는 신호" 재점검**: EBS 단독 정리는 *Recycle Bin 규칙 + Compute Optimizer Automation(옵트아웃 태그·조건 필수)* 가이드로 대체 가능성이 크다. 에이전트의 몫은 EBS 밖 + 승인 + 기록 통합으로 좁힌다. 가이드 축소 가능성을 발표에서 정직하게 언급한다.
5. **포지셔닝 근거 보강**: "전담 인력 없는 팀"을 겨냥한 AWS FinOps Agent(프리뷰)를 *경쟁이 아니라 입력원*으로 둘 수 있다(Cost Optimization Hub·Compute Optimizer 권고를 우리 수집 단계 입력으로 쓰고, 삭제 전 게이트·승인을 우리가 담당). AWS 에이전트가 쓰기 작업을 열기 전의 **승인 계층**이라는 위치를 명확히 한다(DevOps Agent·MCP Server에 승인 서술 없음 ✅).
6. **승인 바인딩 시 비교할 속성표**를 기획서에 넣는다: 대상 식별자 / 조치 종류 / 계획 해시 / 만료 / 1회용 / 승인자 신원 / 감사 기록. Vantage(일회성·Owner)·Datadog(채널 승인)·SSM(7~30일 만료)·Azure(관리자만)를 열로 두고 우리 설계가 *명시적으로 보장하는 칸*만 채운다(문서 서술 없음 = "미확인"으로 표기).
7. **가격·도입 문턱 방어선**: 대안이 무료·저가이므로 "도입이 얼마나 쉬운가(설정 몇 단계, IAM 권한 범위, 추가 비용)"를 평가 지표에 넣는다. 최소 권한 IAM 정책(조회+중지 / 삭제는 별도 역할)이 우리 설계의 실용 장점이 될 수 있다.
8. **2026-12 발표 전 재조사 항목**: AWS FinOps Agent GA·요금, Compute Optimizer Automation의 승인·확인 옵션 추가 여부, Vantage 삭제 기능 출시. 이들이 "승인 + 복원 검증"을 도입하면 차별점이 사라진다.

---

## 6. 한계·확인 못한 것

| # | 항목 | 이유 |
|---|---|---|
| 1 | Compute Optimizer Automation의 **승인 옵션 유무, 스냅샷 완료 대기·검증 동작, 요금** | 문서에서 서술을 찾지 못함. FAQ 등 미열람. 실행 시험은 하지 않음(⬜). "없음"이 아니라 "찾지 못함" |
| 2 | Datadog 자동화의 **승인 만료·재사용 방지**, GA/프리뷰 상태, 스냅샷 완료 확인 | 문서에 서술 없음. Bits AI·DASH 2026 내용은 2차 기사 검색 요약만(⚠️) |
| 3 | AWS DevOps Agent GA 공지 본문·요금, "AWS Cloud Operations/Cloud Financial Management" 블로그 일부(`announcing-general-availability`, `automation-and-trust-in-finops`, `aws-finops-agent-is-now-public-preview`) | 페이지 본문이 열리지 않고 제목·내비게이션만 반환됨. GA 날짜 2026-03-31은 검색 결과·URL 경로 기반(⚠️), 2차 자료는 04-06도 언급 |
| 4 | Recycle Bin 도입 시점(볼륨 지원 추가일), Rule Lock·태그 제외 날짜 | 문서에 날짜 없음. 날짜는 검색 요약(⚠️) |
| 5 | Lambda·로그 그룹·IAM 역할 **삭제 후 복구 수단** 유무 | 이번에 해당 AWS 문서를 열지 않음. "없음"이 아니라 미확인(⬜) |
| 6 | Spot by NetApp, CloudHealth, Cloudability 1차 문서 | 열람하지 않음(Flexera 제품 페이지와 2차 비교글만). 이 제품들의 정리 자동화 범위는 ⚠️ |
| 7 | Harness AutoStopping 세부(트래픽 감지·프록시 등) | 검색 요약만(⚠️). 파이프라인 문서와 2026-11-12 블로그만 ✅ |
| 8 | Vantage MCP 서버 읽기 전용 여부 | 문서 접근이 405 오류. 검색 요약(⚠️: 초기 버전 읽기 전용)만 |
| 9 | Cloudflare AI 운영 에이전트 | 검색에서 해당 제품을 찾지 못함(⬜) |
| 10 | 국내: 메가존클라우드·클라우드메이트·삼성SDS 구체 서비스, **공공기관 비용관리 가이드** | 공식 서비스 페이지·문서를 찾지 못함(⬜). 국내 자료는 OpsNow(제품 페이지·CIO 기사)와 LG CNS(2023년 보도자료)뿐이며 둘 다 약정·가시성 위주 |
| 11 | Azure Advisor 미연결 디스크 권고의 실제 범위 | 출처 간 상충(2차 자료). Azure 자원은 Optimization Agent(VM·VMSS만 ✅)와 Datadog 목록(미연결 디스크 삭제)으로만 확인 |
| 12 | GCP idle 디스크 추천기의 스냅샷 선행 여부 | 추천기 목록의 한 줄 설명("백업 후 제거")만 ✅, 상세 문서는 404 |
| 13 | 가격 | 공개된 것만 표기(Vantage·CloudFix·Compute Optimizer 본체). 다수 제품은 미공개 |
| 14 | 일반 | 모든 제품은 벤더 서술이며 실제 동작은 시험하지 않았다. 문서가 없다는 것이 기능이 없다는 뜻은 아니다. 결과는 2026-11-20 시점이며 AWS·Datadog·Vantage 기능이 빠르게 바뀌고 있다 |

---

## 부록. 출처 목록 (조회 2026-11-20)

| ID | 출처 | 표시 |
|---|---|---|
| P1 | Cost Optimization Hub 중지 https://docs.aws.amazon.com/cost-management/latest/userguide/coh-stop-idle-resources.html | ✅ |
| P2 | Compute Optimizer idle 6종 https://aws.amazon.com/about-aws/whats-new/2026/06/aws-compute-optimizer-six-new-idle | ✅ |
| P3·P8 | FinOps Foundation re:Invent 2025 FinOps 업데이트(2025-12-05) https://www.finops.org/insights/aws-reinvent-2025-finops-updates/ | ✅(2차 정리글) |
| P4 | Compute Optimizer 권고 조치·자동화 규칙 https://docs.aws.amazon.com/compute-optimizer/latest/ug/automation-rec.html , `.../automation-rules.html` | ✅ |
| P5 | Compute Optimizer 자동화 이벤트·롤백 https://docs.aws.amazon.com/compute-optimizer/latest/ug/automation-events.html | ✅ |
| P4b | aws-news 미러(자동 EBS 최적화) https://aws-news.com/article/2025-11-21-introducing-automated-amazon-ebs-volume-optimization-in-aws-compute-optimizer | ⚠️ 2차 |
| P6 | AWS FinOps Agent https://aws.amazon.com/about-aws/whats-new/2026/06/aws-finops-agent-preview/ , https://siliconangle.com/2026/06/11/aws-launches-finops-agent-bring-ai-cost-governance-cloud-spend-finopsx/ | ✅ |
| P7 | AWS DevOps Agent 문서·제품 페이지 https://docs.aws.amazon.com/devopsagent/latest/userguide/about-aws-devops-agent.html , https://aws.amazon.com/devops-agent/ | ✅ (GA 공지 본문 ⚠️) |
| P9 | AWS MCP Server GA https://aws.amazon.com/about-aws/whats-new/2026/05/aws-mcp-server/ | ✅ |
| P10 | EBS Recycle Bin 개요·동작·고려사항·볼륨 복구 https://docs.aws.amazon.com/ebs/latest/userguide/recycle-bin.html , `.../recycle-bin-concepts.html` , `.../recycle-bin-factors.html` , `.../recycle-bin-working-with-volumes.html` | ✅ |
| P11 | EBS Snapshot Lock https://aws.amazon.com/about-aws/whats-new/2023/11/amazon-ebs-snapshot-lock/ | ✅ |
| P12 | SSM `aws:approve` https://docs.aws.amazon.com/systems-manager/latest/userguide/automation-action-approve.html | ✅ |
| P13 | AMS Trusted Remediator https://docs.aws.amazon.com/managedservices/latest/userguide/tr-supported-recommendations-co.html | ✅ |
| P14' | AWS Backup 복원 테스트 2026 업데이트(검색 결과) | ⚠️ |
| P12' | Compute Optimizer 요금 https://aws.amazon.com/compute-optimizer/pricing/ | ✅ (자동화 요금 서술 없음) |
| P15 | Datadog 비용 최적화 자동화 https://docs.datadoghq.com/cloud_cost_management/recommendations/cost_optimization_automation/ | ✅ |
| P16 | Datadog Bits AI https://www.datadoghq.com/product/bits-ai/ | ✅ |
| P17 | Vantage Autopilot https://www.vantage.sh/features/autopilot · FinOps Agent 문서 https://docs.vantage.sh/vantage_finops_agent · 블로그(2025-11-20) https://www.vantage.sh/blog/finops-ai-agent · 가격 https://www.vantage.sh/pricing | ✅ |
| P18 | Harness 블로그(2026-11-12) https://www.harness.io/blog/close-the-loop-on-cloud-waste · 파이프라인 문서 | ✅ |
| P19 | CloudFix 도움말 https://cloudfix.kayako.com/article/16964-delete-ebs-volumes-attached-to-long-stopped-ec2-instances , `.../123417-executing-cloudfix-fixers-no-approval-needed` · Marketplace https://aws.amazon.com/marketplace/pp/B09VX7K13T | ✅ |
| P20 | Flexera https://www.flexera.com/products/flexera-one/cloud-cost-optimization | ✅ (벤더 홍보) |
| P21 | Cast AI(2026-09-21) https://cast.ai/blog/how-cast-ai-automation-decides/ | ✅ |
| P22 | Antimetal https://www.antimetal.com/ | ✅ |
| P23 | nOps https://www.nops.io/ | ✅ |
| P24 | CloudZero https://www.cloudzero.com/ | ✅ |
| P25 | ProsperOps https://www.prosperops.com/ | ✅ |
| P26 | PagerDuty Paige(2026-11-03) https://www.pagerduty.com/blog/ai/meet-paige-sre-agent/ | ✅ |
| P27 | Azure SRE Agent 실행 모드 https://learn.microsoft.com/azure/sre-agent/run-modes | ✅ |
| P28 | Azure Copilot Optimization Agent https://learn.microsoft.com/en-us/azure/operations/optimization | ✅ |
| P29 | GCP 낭비 인사이트 https://docs.cloud.google.com/billing/docs/how-to/finops-utilization-insights · 추천기 목록 https://docs.cloud.google.com/recommender/docs/recommenders | ✅ |
| P30 | OpsNow https://www.opsnow.com/en/t1e2s3t4123123123/home-t3 · CIO 기사(2025-03-31) https://www.cio.com/article/3950216/ | ✅ |
| P31 | LG CNS FinOps 클리닉(2023-03-21) https://www.lg.co.kr/media/release/26043 | ✅ |
| — | 검색 요약만 본 항목: Datadog DASH 2026 기사, Azure SRE Agent GA 날짜(Message Center), Recycle Bin Rule Lock/태그 제외 날짜, Harness AutoStopping, Vantage MCP, Cloud Change Manager 신규 불가(선행 S24는 ✅) | ⚠️ |
