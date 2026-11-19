# 03. GitHub 오픈소스 · MCP 서버 · CLI 조사 (H3·H5) — 2026-11-20(금)

| 항목 | 내용 |
|---|---|
| 작성 | 2026-11-20(금) · 조사 기준일 = 2026-11-20 (GitHub 수치는 이 날 조회) |
| 대상 가설 | H3 (복원 검증 백업 게이트 + 승인 바인딩을 갖춘 도구는 없다) · H5 (AWS MCP·CLI는 있으나 쓰기 안전장치가 약하다) |
| 표기 | ✅ 원문(README·소스·공식 문서)을 직접 열어 확인 / ⚠️ 검색 요약·2차 자료 / ⬜ 열지 못함·찾지 못함. 표 셀: ✔ 열어 보고 확인한 기능 · △ 부분적 · – 열어 본 범위(README·소스)에서 서술을 못 찾음(**"없음"이 아님**) · ? 열지 않음 |
| 방법 | GitHub REST API(`gh api`, 사용자 계정 인증 경유 — 비인증 한도 60회/시를 피하려는 것이고 모두 공개 저장소 읽기)로 stars·pushed_at·license·최신 릴리스, README·소스 원문 조회. 공식 MCP 레지스트리(registry.modelcontextprotocol.io) API 조회. AWS CLI 레퍼런스·AWS 문서 페이지 직접 조회 |
| 주의 | **stars는 인기도이지 품질이 아니다.** 0~수 개 stars 프로젝트가 다수이며 대부분 개인 실험·샘플이다. 선행 조사(`../alternatives/existing-tools-capability-matrix-20261119.md`)에서 다룬 cloud-nuke·aws-nuke(ekristen)·Cloud Custodian은 반복하지 않는다 |
| 검색어 | 개인·저장소 이름은 검색어에 쓰지 않았다(일반 용어만 사용) |

---

## 1. 결론

### H3 — "삭제 직전 복원 검증된 최신 백업을 요구해 막는 게이트 + 승인 바인딩(대상·조치·만료·재사용 방지)을 갖춘 도구는 없다"

**판정: 좁혀서 유지 (부분 반증). 원 문장 그대로는 유지 불가.**

| 요소 | 이번 조사 결과 | 판정 |
|---|---|---|
| (1) 삭제 전 **백업 선행 강제** | **이미 있다.** AWS 공식 샘플 `idle-resource-remediator`가 EBS 삭제 전 스냅샷 생성→`snapshot_completed` 대기→삭제를 **코드로 강제**(✅ 소스). `hunkim/aws-idle-cleanup`(Claude Code 스킬), `JEMALIACHRAF/cloud-agent`(DynamoDB `backup_first=True` 기본), `CloudSlash`(스냅샷→정지→분리 "Lazarus", 30일 보류+복원 명령)도 유사 | **차별점으로 주장 금지** |
| (2) 백업의 **복원 검증**(실제 복원해 확인) 후 삭제 허용 | 삭제 흐름에 결합한 오픈소스·MCP를 **찾지 못했다**(약 45개 열람). 가장 가까운 것: CloudSlash(복원 절차를 LocalStack E2E 시험으로 검증 — 개별 삭제 직전 게이트는 아님, ✅ README), AWS Backup 복원 테스트(기성 기능, 보고용; 선행 조사 S20) | **미발견 — 차별점 후보 유지(⬜, "없음" 아님)** |
| (3) 백업 **최근성(나이) 판정**을 게이트에 사용 | `idle-resource-remediator`의 `check_safety`는 "30일 이내 스냅샷"을 INFO로만 표시, 삭제를 막지 않음(✅ 소스). 삭제 직전 **새 스냅샷을 만들어 완료 대기**하므로 최근성은 구조적으로 충족. Prowler는 "스냅샷이 1개 이상 존재" 점검(✅ 메타데이터)만 | 최근성 단독은 차별점 약함 |
| (4) 승인의 **대상·조치 바인딩** | `m-saad-siddique/AWS-MCP`(정확한 인자 배열 일치 규칙·요청 단위 승인), `Optivue`(토큰이 `recommendation_id`·역할에 묶임, ✅ 소스) — 둘 다 **존재** | 단독 차별점 약함 |
| (5) 승인 **만료** | `m-saad-siddique/AWS-MCP`(대기 요청 자동 만료, ✅ `broker.js`), `Optivue`(토큰 4시간 TTL, ✅ 소스), `getnable/finopsmcp`(구매 권한 항목 `--expires`, ✅ README) | 존재 |
| (6) 승인 **1회용·재사용 방지** | `m-saad-siddique/AWS-MCP`: 요청마다 UUID와 상태 기계(pending→…, 재실행 안 함, README "interrupted work is never replayed" ✅). Optivue: 검증 함수가 `status != pending`이면 거부하나 **소비(consume) 처리는 이 파일에서 확인 못함**(⚠️) | 부분 존재 |
| (7) (1)~(6)을 **하나의 삭제 흐름으로 결합** + 승인 도구를 **별도 승인 서버**에만 둠 | 결합형을 **찾지 못했다**. 가장 가까운 조합 = `m-saad-siddique/AWS-MCP`(분리 승인+만료+감사 이력, 백업·복원 없음, **0 stars·2026-11-12 생성·"독립 보안 감사 없음" 명시**) + `idle-resource-remediator`(백업 강제·감사 CSV, 승인은 터미널 `input()`, 복원 검증 없음) | **통합 + 복원 검증이 차별점의 남은 핵** |

→ **살아남는 차별점 문장(제안)**: "삭제 요청이 승인되더라도, **실제 복원 시험을 통과한 최근 백업이 없으면 삭제 도구 호출 자체가 거절되고**, 승인 도구는 에이전트가 접근할 수 없는 별도 서버에만 있으며 승인은 대상·조치·만료에 묶여 1회만 쓰인다." 앞 절 (1)(4)(5)(6) 개별 요소는 선행 사례가 있으므로 **"처음"이라고 쓰지 말 것.**

### H5 — "AWS 비용·정리용 MCP·CLI는 있으나 쓰기 안전장치(승인·백업 검증)는 약하다"

**판정: 대체로 지지하되 "약하다"는 표현은 정정 필요.**

- 지지: awslabs/mcp에는 비용(billing-cost-management, pricing)·CloudWatch·CloudTrail·IAM·API·CCAPI 서버가 있고(✅ `src/` 목록), **EC2/EBS 전용 서버는 없다**(✅). 어떤 서버의 문서에도 **백업 존재·복원 검증을 쓰기 조건으로 거는 기능은 없다**(✅ aws-api·ccapi·iam README 직접 확인).
- 정정: 쓰기 안전장치가 **없는 것이 아니다.** ① `aws-api-mcp-server`: `READ_OPERATIONS_ONLY`, `REQUIRE_MUTATION_CONSENT`(MCP elicitation으로 사용자 동의), 보안 정책 파일의 `denyList`/`elicitList`(✅). ② `ccapi-mcp-server`: `--readonly`, 서버측 토큰 워크플로(설명→확인→실행 순서 강제), **삭제 이중 확인**, 정리는 직접 삭제 대신 IaC 템플릿 우선(✅ README). ③ 관리형 **AWS MCP Server**(aws/agent-toolkit-for-aws): `aws:ViaAWSMCPService`·`aws:CalledViaAWSMCP` IAM 조건 키로 **"MCP 경유 호출만 거부"하는 정책** 작성 가능, CloudTrail·CloudWatch 감사(✅ 공식 문서). 약한 곳은 **복원 검증·승인 바인딩(만료·1회)·승인 주체 분리** 세 가지다.
- 추가 주의: `aws-api-mcp-server`는 README 첫 줄에서 **AWS MCP Server로 대체(superseded)** 됐다고 밝히고, `iam-mcp-server`는 **deprecated**다(✅). 우리가 "기존 MCP"로 비교할 대상은 관리형 AWS MCP Server + IAM 조건 키까지 포함해야 한다.

---

## 2. MCP 서버 표

수치: stars / pushed_at(마지막 푸시) / license / 최신 릴리스. 가드 열 기호는 상단 표기 참조.
열 약어: **DR**=dry-run, **확인**=확인·승인, **백업**=삭제 전 백업, **복원**=복원 검증, **만료**=만료·1회 승인, **감사**=감사 로그.

### 2-1. 공식(AWS) — awslabs/mcp 및 AWS MCP Server

저장소 `awslabs/mcp`: 9,935 stars · pushed 2026-11-19 · Apache-2.0 · 릴리스 `2026.11.20261117195521`(2026-11-17) ✅. 하위 서버 약 70개(✅ `src/` 디렉터리 목록).

| 서버(경로) | 용도 | 쓰기 범위·안전장치(README 직접 확인) | DR | 확인 | 백업 | 복원 | 만료 | 감사 | 표시 |
|---|---|---|---|---|---|---|---|---|---|
| `aws-api-mcp-server` | AWS CLI 명령 호출(call_aws) — **README가 "AWS MCP Server로 대체됨" 명시** | 전 API 쓰기 가능. `READ_OPERATIONS_ONLY`(액세스 레벨이 Write가 아닌 것만), `REQUIRE_MUTATION_CONSENT`(elicitation, **기본 false**), `~/.aws/aws-api-mcp/mcp-security-policy.json`의 `denyList`·`elicitList`(**정확 일치만, 와일드카드 미지원**), 파일 접근 `workdir` 기본. "IAM이 1차 통제"라고 명시 | – | △ | – | – | – | – (텔레메트리 옵션만) | ✅ |
| `ccapi-mcp-server` | Cloud Control API로 리소스 CRUD | `--readonly`(환경변수로 우회 불가라고 명시), 서버측 **토큰 순차 워크플로**(자격 확인→설명→보안 스캔→실행), **삭제 이중 확인**, 대량 삭제 방지, "정리 작업은 직접 삭제 대신 IaC Generator" 서술, 기본 관리 태그 | △ (explain 단계, DR 아님) | ✔ | – | – | ? (토큰 만료 서술 못 찾음) | △ (토큰 체인·태그) | ✅ |
| `billing-cost-management-mcp-server` | Cost Explorer·Budgets·Compute Optimizer·Cost Optimization Hub·Free Tier·Savings Plans 조회 | 필요 권한 목록에 쓰기 동작이 보이지 않음(조회 중심). 삭제·중지 도구 없음 | n/a | n/a | n/a | n/a | n/a | – | ✅ |
| `cloudwatch-mcp-server` | 지표·알람·로그 분석(원인 분석 보조) | 조회·분석 도구(필요 권한에 `logs:StopQuery` 외 쓰기 없음) | n/a | n/a | n/a | n/a | n/a | – | ✅ |
| `cloudtrail-mcp-server` | CloudTrail 이벤트 조회(관리 이벤트 90일) | 조회 | n/a | n/a | n/a | n/a | n/a | n/a | ✅ |
| `aws-pricing-mcp-server` | 요금 조회 | 조회 | n/a | n/a | n/a | n/a | n/a | – | ✅ |
| `iam-mcp-server` | IAM 사용자·역할·키 관리 — **README: deprecated, 이후 업데이트 없음** | 쓰기 가능(`delete_user`에 `force` 옵션), `--readonly` 플래그. 확인 절차 서술 못 찾음 | – | – | – | – | – | – | ✅ |
| `eks-mcp-server` · `ecs-mcp-server` · `aws-serverless-mcp-server` | 컨테이너·서버리스 운영 | 기본 읽기 전용, `--allow-write`·`ALLOW_WRITE` 켜야 변경. ESM 도구는 "배포 전 사용자 확인 필요" 서술 | – | △ | – | – | – | – | ✅ (README 발췌만) |
| (없음) EC2·EBS·Lambda 정리 전용 | — | `src/` 목록에서 EC2/EBS/정리 전용 서버를 **찾지 못했다**(✅ 목록 확인) | | | | | | | |

### 2-2. 공식(AWS) — AWS MCP Server(관리형)

| 서버 | stars / pushed / license / 릴리스 | 용도 | 안전장치 | DR | 확인 | 백업 | 복원 | 만료 | 감사 | 표시 |
|---|---|---|---|---|---|---|---|---|---|---|
| `aws/agent-toolkit-for-aws` (AWS MCP Server·스킬·규칙) | 3,528 / 2026-11-19 / Apache-2.0 / GitHub 릴리스 없음(README 배지 GA) | 단일 인증 엔드포인트로 300+ 서비스 API, **샌드박스 Python 실행**(`aws___run_script`), 문서 검색 | IAM 조건 키 `aws:ViaAWSMCPService`·`aws:CalledViaAWSMCP`로 **에이전트 경유 호출만 거부 가능**(✅ 공식 문서 트러블슈팅 페이지의 정책 예시), CloudWatch 지표·CloudTrail 감사(✅ README). 규칙 파일은 "정리 여부를 사용자에게 물어라" 같은 **권고**(강제 아님) | – | △ (IAM Deny로 구현 가능, 기본 확인 절차 서술 못 찾음) | – | – | – | ✔ (CloudTrail) | ✅ README+공식 문서. GA 시점(2026-05)은 ⚠️(2차 자료, 날짜 불일치) |

### 2-3. 커뮤니티·레지스트리 등재 MCP

| 서버 | stars | pushed_at | license | 릴리스 | 한 줄 용도 | DR | 확인 | 백업 | 복원 | 만료 | 감사 | 표시 |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| `aws-samples/sample-idle-resource-remediator-using-bedrock-agentcore` (MCP 서버 `src/mcp_server.py` 포함) | 2 | 2026-09-21 | MIT-0 | 없음 | 유휴 EC2·EBS·EIP 탐지 후 중지·스냅샷 후 삭제. "교육용, 운영 사용 목적 아님" 명시 | △ (`SimulatePrincipalPolicy`로 권한 사전 점검, 삭제 DR 아님) | **MCP 변형은 –**(`mcp_server.py`에 확인·승인 코드 0건 ✅), 에이전트 변형은 ✔(터미널 `input()` 2단계) | ✔ (스냅샷 생성→`snapshot_completed` 대기→삭제, 코드 강제) | – (완료 대기만, 복원 시험 없음) | – | △ (stdout/CSV, `reason` 필수) | ✅ README·소스 |
| `aws-samples/sample-cfm-tips-mcp` | 34 | 2026-03-20 | NOASSERTION | 없음 | 비용 최적화(CFM TIPS) 조회, 중지 인스턴스 식별 | n/a | n/a | n/a | n/a | n/a | △ (CloudTrail 권장) | ✅ README "읽기 전용, 수정·종료 불가" |
| `ravikiranvm/aws-finops-mcp-server` | 184 | 2025-06-11 | MIT | v0.1.1 (2025-06-08) | 비용·미사용 자원 감사(`run_finops_audit`) | n/a | n/a | n/a | n/a | n/a | – | ✅ README(읽기 전용 IAM). **17개월 가까이 푸시 없음** |
| `getnable/finopsmcp` ("nable") | 20 | 2026-10-31 | Apache-2.0 | v0.12.0 (2026-10-17) | 읽기 전용 낭비 스캔 + 코딩 에이전트 명령 **사전 가드**(훅). destroy·terminate는 **사람에게 멈춤**. 구매 권한 `authority.yaml`(승인자·**만료**) | – | ✔ (훅으로 `ask`, 클라이언트가 확인) | – | – | △ (구매 권한 항목 만료 ✔, 삭제 승인 만료는 서술 못 찾음) | ✔ (해시 체인 ledger, 로컬) | ✅ README. 가드는 "안전벨트이지 보안 경계가 아님"이라고 스스로 명시 |
| `m-saad-siddique/AWS-MCP` | 0 | 2026-11-19 | MIT | 없음 (생성 2026-11-12) | 에이전트의 AWS CLI 명령을 **로컬 브로커**가 받아 사람이 대시보드에서 승인 | – | **✔ 에이전트 토큰은 정책 변경·결과 공개 불가, 운영자 토큰만 승인**(✅) | – | – | ✔ (대기 요청 자동 만료 `broker.js` ✅, 규칙 만료, 요청 UUID·재실행 없음) | ✔ (영속 이력, 승인 전 감사 기록) | ✅ README+소스 일부. "초기 단계, 독립 보안 감사 없음" 명시 |
| `FerhatDundar/aws-mcp-connector` | 0 | 2026-10-18 | MIT | v0.1.2 (2026-08-02) | AWS CLI MCP, 기본 읽기 전용 | – | △ (`AWS_MCP_ALLOW_WRITE=true` + 호출마다 **`confirm=true` 인자** — 에이전트가 스스로 채울 수 있는 값) | – | – | – | – | ✅ README |
| `marcelobrake/aws-mcp` | 0 | 2026-03-26 | BSD-3-Clause | 없음 | 208개 AWS 도구, 읽기 전용 기본 | △ (읽기 전용 모드에서 `DryRun=True` 사용) | △ (민감 데이터 조회에만 **환경변수 고정 토큰** 요구; 대상·만료·1회 서술 못 찾음) | – | – | – | – | ✅ README (S3 객체 삭제 도구는 읽기 모드에서 차단) |
| `RajeevSirohi/mcp-server-terraform` | 1 | 2026-07-07 | MIT | v0.2.1 (2026-07-07) | Terraform plan·apply·destroy, 서버측 2단계 확인 | ✔ (첫 호출은 plan만) | ✔ (`confirmed: true` 두 번째 호출 — **같은 에이전트가 채울 수 있음**) | – | – | – | ✔ (`AUDIT_LOG_PATH`) | ✅ README. 읽기 전용·비파괴 모드 플래그 있음 |
| `hashicorp/terraform-mcp-server` | 1,562 | 2026-11-19 | MPL-2.0 | v1.4.1 (2026-10-23) | Terraform 레지스트리·HCP Terraform 연동 | – | △ (`ENABLE_TF_OPERATIONS`=명시 승인이 필요한 도구, 기본 false) | – | – | – | – | ✅ README 발췌 |
| `YawLabs/aws-mcp` | 5 | 2026-11-16 | MIT | v2.7.2 (2026-11-16) | AWS CLI 호출 + SSO 재로그인. CCAPI 래핑 `aws_resource_delete`·`aws_resource_diff`(DR) | ✔ (`aws_resource_diff`는 업데이트 DR) | △ (클라이언트 승인 창에 service·operation·params 표시) | – | – | – | – | ✅ README |
| `OptimNow/cloud-finops-skills` | 75 | 2026-11-19 | CC-BY-SA-4.0 | v1.52.0 (2026-11-14) | FinOps 지식·플레이북 7개 MCP 도구, **읽기 전용 역할 권장** | n/a | n/a | n/a | n/a | n/a | n/a | ✅ README(지식 서버, 자원 변경 도구 아님) |
| `jorosenberg/finops-mcp` | 1 | 2026-07-02 | MIT | 없음 | Compute Optimizer 추천을 **코드 변경(브랜치)** 으로 변환, 클라우드에 직접 적용 안 함 | △ | ✔ (사람이 코드 리뷰) | – | – | – | – | ✅ README |
| `prashantgupta123/aws-finops-mcp-server` | 2 | 2026-01-30 | MIT | 없음 | AWS FinOps 도구 모음(정리 후보 탐지 9종, 삭제 도구는 못 봄) | n/a | n/a | n/a | n/a | n/a | – | ⚠️ glama 목록 요약만(저장소 README 미열람) |
| `sarteta/mcp-aws-cost-doctor` | 0 | 2026-05-06 | MIT | 없음 | "읽기 전용 구조": delete·modify·terminate 도구 없음 | n/a | n/a | n/a | n/a | n/a | – | ✅ README |
| `Jincearanmula/aws-finops-lens-mcp` | 0 | 2026-10-22 | 없음 | 없음 | 읽기 전용 FinOps MCP | n/a | n/a | n/a | n/a | n/a | n/a | ⚠️ 저장소 설명문만 |

**레지스트리·디렉터리 확인 현황**
- 공식 MCP 레지스트리(registry.modelcontextprotocol.io) API ✅: `aws`·`terraform`·`finops`·`idle`·`snapshot`·`cleanup` 검색. AWS 정리·삭제 승인형 서버는 **새로 나오지 않았다**. 그 외 등재 확인: `com.tomorrowcentral/aws-cloud-cost-sentinel`(요금·읽기 전용 유휴 스캔, 저장소 URL 없음), `com.idlefy/mcp`(VM을 일정 시간 임대해 **스스로 중지**, 저장소 URL 없음, 설명문만 ⚠️), `aws.api.us-east-1.ecs-mcp/server`·`eks-mcp/server`(AWS 관리형, 설명문만 ⚠️).
- PulseMCP: WebFetch 요약만 ⚠️(비용·리소스 관리 목록에 `AWS Cost Analysis`·`Cost Optimization Hub`·`YawLabs`·AWS 관리형 서버 등장, 정리·삭제 승인형 서버는 목록에 없었음). curl은 Cloudflare 차단.
- Glama: API는 인증 키 필요로 거절, 웹 검색 결과 페이지로만 확인(⚠️). Smithery: API 500 오류·검색 페이지 404. mcp.so: 검색 결과에 AWS 서버 없음(WebFetch 요약). → **이 세 곳은 체계적으로 조회하지 못했다**(9절).

---

## 3. 오픈소스 도구 표 (선행 3종 제외)

| 도구 | stars | pushed_at | license | 최신 릴리스 | 한 줄 용도 | DR | 확인 | 백업 | 복원 | 만료 | 감사 | 표시 |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| `wearedevilabs/CloudSlash` | 168 | 2026-09-11 | NOASSERTION(README는 AGPLv3 표기) | v2.2.6 (2026-02-03) | 낭비 탐지 + **"Lazarus" 보류 방식 정리**(스냅샷→정지→분리, 30일 만료 태그), `safe_cleanup.sh`/`undo_cleanup.sh` 생성 | △ (스크립트 생성 후 실행, "명시 확인 없이는 삭제 안 함") | ✔ | ✔ (스냅샷·tombstone) | △ (복원 절차를 LocalStack E2E 시험으로 검증 — **삭제 건마다 복원 시험을 거는 게이트는 아님**) | △ (30일 보류 기간 만료, 승인 만료 아님) | ✔ (tombstone 이력, WAL 매니페스트) | ✅ README 발췌(소스 미열람) |
| `nudgebee/nudgebee` | 523 | 2026-11-19 | NOASSERTION(README 배지 BSL 1.1) | v1.13.0 (2026-11-05) | 오픈소스 에이전트 운영 플랫폼(클라우드·K8s·FinOps), 낭비 탐지, **승인 게이트 러너북** | ? | ✔ ("remediations and runbook steps can require human approval") | – | – | ? | ✔ ("approvals recorded") | ✅ README만. 승인 만료·바인딩·백업 여부는 소스 미열람(⬜). awesome-agentic-finops 목록은 이를 "승인 게이트 러너북으로 수정 적용"하는 `vendor`로 분류(⚠️ 2차 목록) |
| `realadeel/CloudVac` | 30 | 2026-02-18 | AGPL-3.0 | 없음 | 로컬 웹 UI로 여러 프로필·리전 스캔 후 정리 | ✔ (**기본 `dryRun: true`**) | ✔ (끄고 확인해야 실행, 의존성 그래프 실행 계획 표시) | – | – | – | ? | ✅ README |
| `Herenn/zombie-hunter` | 2 | 2026-01-27 | MIT | 없음 | 좀비 자원 탐지 + **Slack 버튼 정리** | ✔ (기본 true) | ✔ (삭제 확인) | – (코드 검색에서 `create_snapshot` 0건 — 색인 불완전 가능, ⚠️) | – | – | ? | ✅ README |
| `loancrate/aws-cleaner` | 4 | 2026-11-06 | ISC | 없음 | 풀 리퀘스트 환경 단위 AWS 자원 대량 삭제 | ✔ (**기본 dry-run**) | – (보호 환경 목록) | – | – | – | – | ✅ README |
| `iEric0228/finops-zombie-hunter` | 0 | 2026-07-11 | MIT | 없음 | Lambda가 매주 좀비 EBS·EIP를 삭제(기본 dry-run) | ✔ (`dry_run=true` 기본) | – (보존 태그·최소 나이 조건) | – | – | – | ✔ (S3 보고서) | ✅ README |
| `Copubah/aws-resource-cleaner` | 0 | 2026-07-22 | MIT | 없음 | 유휴 자원 중지·삭제 스크립트 | ✔ (기본) | – (`DoNotDelete` 태그 제외) | – | – | – | ✔ (로테이션 로그) | ✅ README |
| `RahulSinha9/aws-idle-resource-cleaner` · `cdops-tech/CDOps-Cloud-Zombie-Hunter` · `cleancloud-io/cleancloud` | 3 / 12 / 122 | 2026-09-12 / 2026-01-23 / 2026-11-06 | 없음 / MIT / MIT | 없음 / 없음 / v1.32.0 | 모두 **읽기 전용 스캐너**(삭제 기능 없음 명시) | n/a | n/a | n/a | n/a | n/a | – | ✅ README |
| `sqlxpert/lights-off-aws` | 82 | 2026-10-31 | GPL-3.0 | v3.6.1 (2026-07-04) | 태그 기반 EC2·RDS 야간 중지, **AWS Backup 일정 트리거** 포함 | – | – | △ (백업 일정 실행, 삭제 게이트 아님) | – | – | ? | ✅ README 발췌 |
| `mlevit/aws-auto-cleanup` | 490 | 2023-02-11 | MIT | v2.4.0 (2022-12-21) | 허용 목록·TTL 기반 자원 삭제. **저장소 보관됨(archived)** | ? | ? | ? | ? | △ (TTL) | ? | ⚠️ README가 짧아(627바이트) 세부 미확인 |
| `tailwarden/komiser` | 4,152 | 2026-09-10 | NOASSERTION(선행 조사: Elastic License 2.0) | v3.1.22 (2024-12-02) | 멀티클라우드 자원·비용 인벤토리, 유휴·미태그 자원 표시 | n/a | n/a | n/a | n/a | n/a | ? | ✅ README(자동 조치 서술 못 찾음 — 선행 조사와 같음) |
| `turbot/steampipe` + `powerpipe` + `steampipe-mod-aws-thrifty` | 8,019 / 528 / 102 | 2026-11-19 / 2026-11-19 / 2026-05-28 | AGPL-3.0 / AGPL-3.0 / Apache-2.0 | v2.5.1 (11-17) / v1.6.0 (11-13) / 없음 | SQL로 클라우드 조회, thrifty 모드가 **미사용·저사용 자원 점검**(조회·보고 전용) | n/a | n/a | n/a | n/a | n/a | n/a | ✅ README(통제 목록 상세는 hub.powerpipe.io 미열람) |
| `prowler-cloud/prowler` | 15,288 | 2026-11-19 | Apache-2.0 | 5.51.0 (2026-11-19) | 보안·컴플라이언스 점검. **정리 도구는 아님**이나 `ec2_ebs_volume_snapshots_exists`(스냅샷 1개 이상 존재), `ec2_ebs_volume_protected_by_backup_plan` 점검 보유 | n/a | n/a | △ (존재 여부를 **보고**) | – | n/a | n/a | ✅ 점검 메타데이터 직접 확인 |
| `infracost/infracost` | 12,625 | 2026-11-16 | Apache-2.0 | v0.10.50 (2026-11-16) | Terraform·CloudFormation·CDK **배포 전** 비용·FinOps 정책 점검(에이전트 스킬 포함) | n/a | n/a | n/a | n/a | n/a | n/a | ✅ README. 정리·삭제 도구 아님 |
| `nccgroup/ScoutSuite` | 7,883 | 2025-09-23 | GPL-2.0 | 5.14.0 (2024-05-10) | 멀티클라우드 보안 감사 | ? | ? | ? | ? | ? | ? | ⬜ README 미열람(정리와 무관한 보안 점검으로 분류, 메타만 확인) |
| `kosty-cloud/kosty` · `snyk/driftctl` | 273 / 2,664 | 2026-10-19 / 2026-11-07 | MIT / Apache-2.0 | v3.6.1 / v0.40.0 (2023-12-01) | AWS 비용 낭비·보안 감사 / 인프라 드리프트 탐지 | ? | ? | ? | ? | ? | ? | ⬜ 저장소 메타만(README 미열람) |
| Terraform `lifecycle.prevent_destroy` (`hashicorp/terraform` 50,283 stars, pushed 2026-11-19, 릴리스 v1.17.2 2026-11-11) | | | NOASSERTION | | 계획 단계에서 특정 리소스 파괴를 거부하는 내장 설정 | – | △ (사람이 설정을 코드에서 풀어야 함) | – | – | – | – | ✅ 공식 문서 확인(설정 제거 시 우회 가능하다는 서술 포함) |

---

## 4. CLI 기능 표 (AWS CLI v2 레퍼런스 직접 조회, 문서 표기 버전 2.41.1)

| 기능 | CLI 명령 | 확인한 사실 | 우리 용도·한계 | 표시 |
|---|---|---|---|---|
| dry-run (EC2) | `aws ec2 delete-volume`·`terminate-instances`·`stop-instances`·`delete-snapshot` `--dry-run` | 설명이 "**권한 점검만 하고 실제 실행은 하지 않음**"이다. 대상 영향(연결 여부·백업 존재)을 보여 주는 미리보기가 **아니다** | "dry-run 통과 = 안전"이 아님. 영향 미리보기는 별도 구현 필요 | ✅ |
| dry-run 부재 | `aws lambda delete-function`, `aws iam delete-role`, `aws logs delete-log-group` | 세 명령 레퍼런스에서 `--dry-run` 옵션을 찾지 못함 | Lambda·IAM·로그 그룹 삭제는 CLI 차원 미리보기가 없다(권한 시뮬레이터·자체 판정 필요) | ✅ (옵션 없음 확인) |
| 종료·중지 보호 | `aws ec2 modify-instance-attribute --disable-api-termination` / `--disable-api-stop` | 존재 | 선행 조사 S1·S2와 동일(권한자가 해제 가능) | ✅ |
| 스냅샷 잠금 | `aws ec2 lock-snapshot` (governance/compliance 모드, cool-off 기간) | "우발·악의적 삭제로부터 지정 기간 보호"라고 설명 | **복원 검증을 마친 백업을 잠그는 용도**로 활용 가능(우리 설계에 추가할 만한 기성 기능) | ✅ |
| 휴지통 | `aws rbin create-rule`(`EBS_VOLUME`·`EBS_SNAPSHOT`·`EC2_IMAGE`), `aws ec2 restore-snapshot-from-recycle-bin` | 보존 규칙 기간 동안 복구 | 선행 조사 S23과 동일 | ✅ |
| 로그 그룹 삭제 보호 | `aws logs put-log-group-deletion-protection` | 켜면 모든 삭제 작업을 차단 | 로그 그룹 잔존 정리 전 해제 절차를 승인에 묶을 수 있음 | ✅ |
| 백업 복원 | `aws backup start-restore-job` | "ARN으로 식별한 저장 자원을 복구" | 복원 검증의 실행 수단 | ✅ |
| 복원 시험 계획 | `aws backup create-restore-testing-plan` (+ `put-restore-validation-result`) | 복원 시험 계획 생성 후 별도 선택 단계, 검증 결과 기록 명령 존재 | 선행 조사 S20: 보고용. **삭제 요청과 연결하는 명령은 없음** | ✅ |
| `aws configure agent-toolkit` | AWS CLI 통합(AWS MCP Server 설정) | `aws/agent-toolkit-for-aws` README의 빠른 시작에 명시 | 관리형 MCP 서버 연결 경로 | ✅ README (명령 자체는 실행·확인 안 함) |
| 백업·승인을 요구하는 **CLI 래퍼** | — | GitHub 검색(여러 표현)으로 AWS CLI 삭제를 **백업 확인·승인에 묶는 래퍼**를 **찾지 못함**. 가까운 것은 코딩 에이전트용 명령 가드(아래 5절 `destructive_command_guard` 등) — 백업을 보지 않고 **패턴 차단·확인**만 함 | 미발견(⬜, "없음" 아님) | ⚠️ |

---

## 5. AI 에이전트·가드 프로젝트 표 (LLM이 클라우드 정리·파괴적 작업에 관여하는 것)

| 프로젝트 | stars | pushed_at | license | 릴리스 | 한 줄 용도 | DR | 확인·승인 | 백업 | 복원 | 만료·1회 | 감사 | 파괴적 작업 처리 방식 |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| `aws-samples/sample-idle-resource-remediator-using-bedrock-agentcore` | 2 | 2026-09-21 | MIT-0 | 없음 | Strands+Bedrock 에이전트가 유휴 EC2·EBS·EIP 탐지·정리 | △ | ✔ (에이전트 도구 내부 `input()` 2단계 — **터미널 사람**. MCP 변형은 승인 없음) | ✔ (스냅샷 필수, 코드 강제) | – | – | △ (CSV: who·what·when·why·snapshot ID) | 60일 지표로 유휴 확인 → ASG 소속 BLOCKED 등 안전 신호 → 배치 상한 5개. **Bedrock Guardrail·위협 모델 파일 포함**. 단 **MCP 서버 변형에서는 한 번의 호출로 볼륨이 삭제됨**(✅ `snapshot_and_delete_volume`에 확인 코드 없음) |
| `hunkim/aws-idle-cleanup` | 0 | 2026-09-29 | MIT | 없음 | Claude Code 스킬: 유휴 자원 탐지 후 안전 제거 | – | ✔ (**삭제마다 사용자 확인**, 이름·리전·사유·월 비용 표시) | ✔ (EBS 스냅샷·RDS 최종 스냅샷 선행) | – (복원 방법 안내만) | – | – | 읽기 전용 스캔 먼저 → 확인 → 백업 → 삭제 → 재스캔. **LLM(Claude)이 지시문을 따르는 방식 — 서버 강제 아님** |
| `JEMALIACHRAF/cloud-agent` | 1 | 2026-05-25 | 없음 | 없음 | Electron+LangGraph 데스크톱 AWS 비서, 3단계 위험 정리(T1 되돌림·T2 저위험 낭비·T3 파괴) | △ ("plan card") | ✔ (`interrupt_before` 체크포인트 + 승인 카드, T3은 추가 경고) | △ (`dynamodb_delete_table`은 `backup_first=True`, RDS 삭제는 최종 스냅샷 기본) | – | – | ? | 그래프 중단점으로 파괴 도구 전 승인 대기. EBS 삭제 전 백업은 서술 못 찾음 |
| `VenkataAnilKumar/Optivue` | 2 | 2026-04-17 | MIT | 없음 | Bedrock Agents 기반 **승인형 FinOps** | ? | ✔ (**토큰 이중 승인**) | – | – | ✔ (**토큰 4시간 TTL, `recommendation_id`·승인자 역할에 결합**, 소스 ✅ `approval.py`. 소비 처리·단일 사용은 ⚠️ 미확인) | ✔ (README) | 승인 없이 쓰기 불가를 표방하나 **실제 실행 어댑터는 `create_ticket`·`notify_owner`뿐**(✅ 디렉터리 목록) — 삭제·중지 구현 아님. 승인 토큰이 `get_approval_status` 응답에 노출되는 구조(에이전트 자기 승인 가능성 ⚠️ 코드 미추적) |
| `SamirPathan8124/cloud-pulse-agent` | 0 | 2026-10-30 | 없음 | 없음 | 알람·비용 신호를 받아 에이전트가 **Terraform 수정 PR만 제안** | – | ✔ (사람이 PR 병합, 배포 환경 승인 + Discord 알림) | – | – | – | – | "에이전트는 PR로 제안만, 안전은 CI 정책·plan·승인·최소 권한 역할이 보장" 서술 — **에이전트가 자격증명을 쥐지 않는** 설계 |
| `nudgebee/nudgebee` | 523 | 2026-11-19 | NOASSERTION(BSL 1.1) | v1.13.0 | (3절 참조) 에이전트가 낭비 탐지, 러너북에 승인 게이트 | ? | ✔ | – | – | ? | ✔ | README 서술. 소스 미열람 |
| `aws-samples/sample-agentic-cost-optimizer` | 17 | 2026-11-13 | MIT-0 | 없음 | Lambda 메모리 등 **분석·보고서 생성**(S3·DynamoDB 감사) | n/a | n/a | n/a | n/a | n/a | ✔ (DynamoDB journal) | 변경 실행 도구 서술 못 찾음 |
| `Dicklesworthstone/destructive_command_guard` (dcg) | 6,368 | 2026-11-17 | NOASSERTION | v0.16.0 (2026-11-01) | 코딩 에이전트 **명령 가로채기 훅**, 50+ 보안 팩 중 `cloud.aws`가 `ec2 terminate-instances` 등 차단 | – | △ (차단 후 안전 대안 제시, 사람이 훅 해제 가능) | – | – | – | △ ("auditable") | **패턴 차단**. 백업·복원·승인 바인딩 없음. 에이전트가 쓰는 셸 명령 층에서 동작(MCP 서버 도구 호출은 별개) |
| `roboticforce/agent-guardrails` | 17 | 2026-07-29 | MIT | 없음 | "사람이 즉석에서 승인해도 **하드 정책으로 차단**"하는 훅 모음(terraform destroy·클라우드 삭제 등) | – | **의도적으로 승인 대신 하드 차단** | – | – | – | – | 철학이 우리와 반대: 승인 불신 → 금지 |
| `CantinaDigital/touchid-guard` | 0 | 2026-05-28 | MIT | v0.1.0 (2026-05-28) | 파괴적 명령 전 **Touch ID**(모델이 대신할 수 없는 물리적 사람 확인) | – | ✔ (**에이전트가 만족·건너뛸 수 없는 승인** 서술) | – | – | – | – | 승인 주체를 에이전트 밖(생체)으로 분리하는 같은 발상의 소형 사례 |

---

## 6. 우리에게 불리한 증거 (차별성 반증 후보)

1. **"삭제 전 백업 강제"는 이미 AWS 공식 샘플에 코드로 있다.** `idle-resource-remediator`(AWS 소유 `aws-samples`, MIT-0)는 `snapshot_and_delete_volume`에서 스냅샷 완료를 기다린 뒤 삭제하고, 삭제 직전 호출은 `check_safety`(ASG·최근 네트워크·IAM 프로필 신호)를 먼저 거친다(✅ `src/mcp_server.py` 285~318행). 기획서의 "백업 없이 삭제 못 하게 막는다"를 새로운 것처럼 쓰면 이 샘플로 즉시 반박된다. 다만 "운영 사용 목적 아님" 명시, 2 stars.
2. **"별도 승인 + 만료 + 요청 단위 바인딩 + 감사"를 구현한 MCP가 이미 존재한다**: `m-saad-siddique/AWS-MCP`. 에이전트 토큰은 정책 변경·결과 공개를 못 하고 운영자 토큰만 승인할 수 있으며(✅ README 133·148행), 대기 요청은 자동 만료(✅ `broker.js` 72~74행), 정확한 인자 일치 규칙·영속 이력이 있다. 우리의 "승인 도구는 별도 서버에만" 설계와 구조적으로 가깝다. 다만 0 stars·생성 2026-11-12·"독립 보안 감사 없음"이며 **백업·복원·정리 판정이 없는 범용 CLI 승인기**다.
3. **관리형 AWS MCP Server의 IAM 조건 키**(`aws:ViaAWSMCPService`·`aws:CalledViaAWSMCP`)로 "에이전트 경유 호출은 삭제·종료 전부 거부, 사람 자격증명으로만 삭제"가 **AWS 기능만으로** 구현된다(✅ 공식 문서 예시는 전체 거부 Deny). 우리 승인 분리의 일부 목적(에이전트가 직접 삭제하지 못하게 함)을 플랫폼이 대신한다. 단, ⚠️ 2차 글 한 건은 Lambda 같은 다른 경유 서비스로 키가 사라질 수 있다고 주장(저장소·원문 미열람). 또한 이 키는 **백업 존재·나이를 모른다**(선행 조사 S27: EC2 조건 키에 스냅샷 키 없음).
4. **`aws-api-mcp-server`의 `REQUIRE_MUTATION_CONSENT`·`elicitList`와 `ccapi-mcp-server`의 삭제 이중 확인**은 "삭제 전 사람 확인"을 공식 서버가 이미 제공한다(✅). 발표에서 "기존 MCP는 승인이 없다"고 말하면 틀린 문장이 된다. 우리 주장은 "확인은 있으나 **대상·조치·만료 바인딩과 승인 주체 분리, 백업 게이트가 없다**"로 한정해야 한다. (단 `REQUIRE_MUTATION_CONSENT` 기본값은 false, `elicitList`는 정확 일치만 지원 — README가 직접 밝힌 한계.)
5. **같은 문제를 다른 방식으로 풀어 에이전트 자체를 불필요하게 만든 설계**: `cloud-pulse-agent`(제안은 PR뿐, 실행 권한은 CI), `jorosenberg/finops-mcp`(클라우드를 직접 안 건드리고 코드 변경만 생성), `roboticforce/agent-guardrails`(승인 대신 하드 차단). "에이전트가 삭제 권한을 가진 채 승인으로 막는다"보다 **"에이전트는 삭제 권한이 없고 사람·CI가 실행"** 이 더 단순한 대안이다(발상은 우리 위임 경계 문서와 같으나, 그 경우 별도 승인 서버를 만들 필요가 줄어든다).
6. **미사용 자원 탐지·중지 도구는 성숙·다수**: Komiser(4,152 stars)·Steampipe thrifty·cleancloud·CloudSlash(168)·Compute Optimizer MCP 경유 추천 등. 탐지·중지 부분은 차별 근거가 아니다(H2와 일치).
7. **"삭제 전 스냅샷 완료 대기"만으로도 흔한 사고는 막힌다**는 반론이 가능하다. 복원 검증이 추가로 막는 사고(스냅샷은 completed지만 복원 불가·불완전)가 **실제로 얼마나 발생하는지**는 이 조사에서 근거를 찾지 못했다(04 보고서 영역). 복원 검증의 한계 가치가 낮다면 H3 핵심이 약해진다.
8. **관리형 에이전트 서비스의 급성장**: AWS가 `aws/agent-toolkit-for-aws`를 "AWS Labs 서버의 후속"으로 밀고 있고, README가 "AWS Labs의 좋은 것은 시간이 지나며 이관"된다고 밝힌다(✅). 기능 격차가 시간이 지나 메워질 가능성(예: 승인·백업 게이트 추가)을 배제할 수 없다. 이는 증거라기보다 위험 신호다.

---

## 7. 유리한 증거 (차별성 지지)

1. **어느 오픈소스·MCP도 삭제 게이트를 "복원 시험 통과"에 묶지 않았다**(열람 약 45건). 가장 앞선 `idle-resource-remediator`도 스냅샷 `completed`까지만 본다. AWS 자체도 복원 시험(Backup)은 보고용, IAM 조건 키에 백업 키 없음(선행 조사).
2. **공식 MCP 서버의 확인은 "같은 프로세스 내 동의 플래그·elicitation" 수준**이며 승인 주체가 에이전트 클라이언트 UI에 의존한다. 대상·조치·만료 바인딩 서술은 awslabs 서버 문서 어디에도 못 찾았다(✅ README 직접 확인 범위). 커뮤니티의 `confirm=true`(FerhatDundar)·`confirmed: true`(RajeevSirohi)는 **에이전트가 직접 채울 수 있는 인자**다 — 승인 분리 필요성을 보여 주는 사례다. (RajeevSirohi README는 "Claude에게 plan 제시 전엔 넘기지 말라고 지시"함.)
3. **승인 바인딩 구현체는 모두 정리·백업과 결합되지 않았고 성숙도가 낮다**: Optivue는 실행 어댑터가 티켓·알림뿐, m-saad AWS-MCP는 범용 명령 승인기.
4. **MCP 변형의 `idle-resource-remediator`는 승인이 없다**: 같은 프로젝트의 에이전트 변형은 터미널 확인을 두었으나 MCP로 노출한 `snapshot_and_delete_volume`은 확인 코드가 없다(✅ 소스 0건). 즉 "도구를 MCP로 노출하면 승인이 사라진다"는 우리 문제의식(승인 도구는 별도 서버·에이전트 접근 불가)을 AWS 샘플이 오히려 예시한다.
5. **스냅샷 잠금(`lock-snapshot`)·Recycle Bin·Backup 복원 테스트 등 부품은 기성**이므로 구현 부담이 낮고, 이들을 **하나의 삭제 게이트로 엮은 통합 도구는 미발견**이다.
6. **하드 차단 접근(`roboticforce`)과 생체 승인(`touchid-guard`)** 같은 반대·유사 발상이 등장하는 것은 "승인 분리" 문제가 실제로 인식되고 있다는 신호다(시장 존재 증거까지는 아님).

---

## 8. 기획서에 반영할 제안

1. **차별점 문장 교체**: "백업 필수·승인 필요"가 아니라 "**복원 시험을 통과한 최근 백업이 없으면 삭제 호출이 거절되며, 승인은 대상·조치·만료에 묶인 1회용이고 승인 도구는 에이전트가 접근할 수 없는 별도 서버에만 있다**"로 쓴다. 개별 요소(백업 선행·확인·만료)에 "최초"를 붙이지 않는다.
2. **가장 가까운 선행 사례를 기획서·발표에 명시**하고 차이를 표로 제시: ① `idle-resource-remediator`(백업 강제·승인 터미널·MCP 변형 승인 없음·복원 검증 없음) ② `m-saad-siddique/AWS-MCP`(분리 승인·만료, 백업·정리 판정 없음) ③ `ccapi-mcp-server`·`aws-api-mcp-server`(공식 동의·이중 확인, 바인딩·백업 없음) ④ 관리형 AWS MCP Server의 IAM 조건 키.
3. **IAM 조건 키를 설계에 포함할지 결정**: `aws:ViaAWSMCPService` Deny는 승인 분리의 보강책(심층 방어)으로 쓰되, 이것으로 충분하지 않은 이유를 "백업 존재·나이를 IAM이 모름 + 승인 바인딩 없음"으로 정리한다. 이 키가 **자체 MCP 서버에도 붙는지**는 확인하지 못했으므로(관리형 서버 경유 호출에만 붙는 것으로 보임, ⚠️) 설계 전에 공식 문서로 확인한다.
4. **복원 검증 차별점의 가치를 시험으로 입증**: 비교 시험 제안(가상 환경 L0/L1 한정, 실제 계정 삭제 없음) — "스냅샷은 `completed`이지만 복원이 실패하는 경우"(예: 암호화 키 접근 불가, 기본 VPC·서브넷 부재로 EC2 복원 실패 — 선행 조사에 문서화된 사례)를 만들어 **`idle-resource-remediator` 방식(완료 대기만)은 통과하고 우리 게이트는 막는지** 대조한다. 이것이 "남은 핵"의 유일한 실증이다.
5. **용어 정정**: 기획서·발표의 "기존 MCP는 쓰기 안전장치가 약하다"를 "**쓰기 확인은 있으나 승인 바인딩·승인 주체 분리·복원 검증 백업 게이트가 없다**"로 바꾼다(H5 판정).
6. **위임 경계 대안 비교 한 줄 추가**: "에이전트에 삭제 권한을 주지 않고 PR·CI로 실행하는 방식(cloud-pulse-agent류)"과 비교해 우리 접근이 더 나은 조건(테스트 환경 정리처럼 코드로 선언되지 않은 자원, IaC 밖 자원)을 명시한다. 그렇지 않으면 6절 5번 반박에 대응이 없다.
7. **복원 검증 구현은 기성 기능 활용**: AWS Backup 복원 테스트·`start-restore-job`·`lock-snapshot`을 재사용해 "새 백업 시스템"이 아니라 "**게이트 로직**"이 우리 기여임을 분명히 한다.
8. **발표 예상 질문 추가**: "공식 `REQUIRE_MUTATION_CONSENT`로 충분하지 않나?", "IAM 조건 키로 에이전트 삭제를 막으면 되지 않나?", "AWS 샘플이 이미 스냅샷 후 삭제를 하지 않나?" — 위 1·2·3번으로 답변.

---

## 9. 한계·확인 못한 것

| # | 항목 | 사유 |
|---|---|---|
| 1 | **MCP 디렉터리 체계적 조회 실패**: Smithery(API 500·검색 페이지 404), Glama(API 키 필요, 웹 검색 결과만), PulseMCP(curl Cloudflare 차단, WebFetch 요약만 ⚠️), mcp.so(AWS 서버 미노출). 공식 MCP 레지스트리만 API로 조회 ✅ | 접근 제한. 이 세 곳에 정리·삭제 승인형 서버가 더 있을 수 있다 |
| 2 | GitHub 검색 한계: 여러 단어 검색어는 결과 0건이 자주 나옴, 코드 검색은 신생 저장소를 색인하지 못함 | 검색어를 단순화해 반복. **"찾지 못함"은 "없음"이 아님** |
| 3 | stars 0~수 개의 개인·신생 저장소가 다수. README의 기능 주장은 **소스로 검증하지 않은 것이 많다**(소스까지 연 것: idle-resource-remediator, m-saad AWS-MCP `broker.js` 일부, Optivue `approval.py`) | 시간 |
| 4 | `nudgebee` 승인 게이트의 만료·바인딩·백업 여부, CloudSlash의 실제 삭제 전 복원 경로, `Herenn/zombie-hunter`의 Slack 핸들러 | 소스 미열람(README 발췌만). nudgebee는 가장 성숙한 승인 게이트 후보이므로 **추가 확인 가치가 큼** |
| 5 | `ScoutSuite`·`kosty`·`driftctl`·`Steampipe thrifty` 통제 목록 상세·Komiser 자동 조치 | README 미열람 또는 서술 없음 |
| 6 | Optivue의 승인 토큰 **소비(1회 사용) 처리**와 에이전트가 토큰을 읽어 스스로 승인할 수 있는지 | `approval.py` 일부만 열람, 상태 갱신 코드 경로 미추적 ⚠️ |
| 7 | 관리형 AWS MCP Server의 IAM 조건 키 상세: AWS Security Blog 원문은 본문이 로드되지 않았고 서비스 인가 참조 페이지는 JS 렌더링으로 못 읽음. **공식 문서의 트러블슈팅 페이지에 Deny 예시 정책 ✅만 확인** | 키가 우리 자체 MCP 서버에도 붙는지는 미확인 |
| 8 | AWS MCP Server GA 일자: 2차 자료 사이에 불일치(2026-03-02 vs 2026-05-06), 저장소 README 배지만 GA | 공식 공지 미열람 ⚠️ |
| 9 | Dev.to 글의 "다른 컴퓨팅 서비스를 거치면 IAM 키가 사라진다"는 주장 | 검색 요약만, 원문 미열람 ⚠️ |
| 10 | AWS CLI 레퍼런스는 v2.41.1 표기 페이지 기준. 인스턴스 보호·rbin 세부 옵션·`start-restore-job` 파라미터 전체는 열지 않음 | 요약 확인 |
| 11 | 상용 제품(Stacklet·Vantage·CloudHealth 등)은 02 보고서 영역으로 제외 | 범위 |
| 12 | GitHub API는 사용자 계정 인증으로 호출(공개 데이터). 수치는 2026-11-20 조회값이며 stars는 인기도일 뿐 | — |

## 출처 요약 (모두 2026-11-20 조회)

- GitHub API·README·소스: awslabs/mcp(`src/aws-api-mcp-server`, `ccapi-mcp-server`, `iam-mcp-server`, `billing-cost-management-mcp-server`, `cloudwatch-mcp-server`, `cloudtrail-mcp-server`, `aws-pricing-mcp-server`, `eks/ecs/aws-serverless`), aws/agent-toolkit-for-aws, aws-samples/sample-idle-resource-remediator-using-bedrock-agentcore(`src/mcp_server.py`·`src/agent.py`), aws-samples/sample-cfm-tips-mcp, aws-samples/sample-agentic-cost-optimizer, m-saad-siddique/AWS-MCP(`src/broker.js`), VenkataAnilKumar/Optivue(`approval.py`), getnable/finopsmcp, wearedevilabs/CloudSlash, nudgebee/nudgebee, FerhatDundar/aws-mcp-connector, marcelobrake/aws-mcp, RajeevSirohi/mcp-server-terraform, hashicorp/terraform-mcp-server, YawLabs/aws-mcp, hunkim/aws-idle-cleanup, JEMALIACHRAF/cloud-agent, SamirPathan8124/cloud-pulse-agent, Dicklesworthstone/destructive_command_guard, roboticforce/agent-guardrails, CantinaDigital/touchid-guard 외 3절 표의 각 저장소.
- AWS 문서: docs.aws.amazon.com/agent-toolkit(`understanding-mcp-server-tools`, `security_iam_troubleshoot.md`, `security-iam.md`), AWS CLI 레퍼런스(`ec2/delete-volume`·`terminate-instances`·`stop-instances`·`delete-snapshot`·`lock-snapshot`·`modify-instance-attribute`, `lambda/delete-function`, `logs/delete-log-group`·`put-log-group-deletion-protection`, `iam/delete-role`, `rbin/create-rule`, `backup/start-restore-job`·`create-restore-testing-plan`), developer.hashicorp.com Terraform lifecycle.
- 레지스트리: registry.modelcontextprotocol.io(API), pulsemcp.com·mcp.so·glama.ai(웹 요약 ⚠️).
