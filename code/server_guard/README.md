# server_guard — 측정 환경(L0 FakeCloud · L1 moto)과 삭제 게이트

기획서 [7-1 측정 환경 설계 · 7-2 삭제 실행 범위(B안)](../../docs/00_project-overview/비운영자-기획-v01-20261119.md)를 코드로 옮긴 **시험 장치**다.
**자동 시험(`pytest`)은 실제 AWS를 호출하지 않는다**(자격증명 없음, 가짜 자격증명 + moto 안에서만 돈다). 실제 AWS를 호출하는 L2 스크립트(`l2_*.py`)는 소유자의 명시 승인(DEC-006) 뒤에 별도로 실행한다.

## 구성

| 파일 | 역할 |
|---|---|
| `clock.py` | 모의 시계(`SimClock`) — 수일을 즉시 흘리고 예약 작업(스냅샷 완료 등)을 시간순 실행 |
| `model.py` · `port.py` | 자원 모델 5종과 `CloudPort`(에이전트가 클라우드와 대화하는 유일한 통로) |
| `fake_cloud.py` | **L0** 메모리 자원 저장소(순수 상태 기계) |
| `wrappers.py` | 권한(`Policy.v01()` = 시험 C 실측 정책, `Policy.sandbox()` = 모의 전용)과 장애 주입(응답 유실·반영 전 실패·요청 유실) |
| `boto3_cloud.py` | **L1** boto3 어댑터(시험은 moto 안에서만). 복원 검사는 L2와 같은 **얕은 검증** |
| `provision.py` | **시작 단계 템플릿**(11-24 시도, 팀 합의 ⬜): 규칙 인식 → 소유자·용도·만료 태그가 붙은 생성 계획 → 생성 게이트(삭제 게이트와 같은 승인 구조, **승인은 `plan_id`와 내용 지문 `plan_digest`에 묶임** — 지문 없는 생성 승인은 거부) → 만료 탐지 → 기존 정리 흐름. 구성: 인스턴스 유형·데이터 볼륨·IMDSv2·**공인 IP 끄기(명시)**·SSM 최신 이미지·기본 서브넷·보안 그룹 지정, 생성 후 값 재확인. 모의 환경(L0·moto)에서 시험했고, 실제 AWS 생성은 `l2_start_check`(C4, `deployer` → 이 생성 게이트 경유)로 소유자 개인 계정에서 한 경로만 확인했다 ✅(2026-11-30(월) 2차·12-01(화) 재실행). 다른 경로·팀 계정은 ⬜. 시험: `tests/test_provision.py` |
| `designer.py` | **② 구성 설계**(S0 3·4절, 팀 합의 ⬜): LLM이 제안한 설계서(JSON)를 **결정적 코드로 검사해 생성 계획으로 변환**(`design_to_plan`). 허용 값 밖(알 수 없는 필드·비밀번호 필드·다른 프로젝트·t3.micro 밖·디스크 30GB 초과·IMDSv2 아님·공개 접근·DB 엔진 불일치 등)은 고치지 않고 **사유 코드로 거부**. `access: ssm`이면 접속용 보안 그룹(인바운드 0개)·역할(SSM 정책 1개 고정)·프로파일은 **코드만 덧붙인다**(LLM은 못 씀). 설계서의 `reason`은 계획·승인 메시지에 넣지 않음. 게이트(`provision.py`)는 변환 결과를 같은 규칙으로 **다시** 검사(변조된 계획도 거부). DB·보안 그룹·프로파일은 어댑터(L0·L1)가 만들 수 있지만 **기본 `ProvisionPolicy()`는 여전히 이 종류를 허용하지 않는다**(`ProvisionPolicy(supported_kinds=DESIGN_KINDS)`로 열림, 실제 AWS는 C4 한 경로만 확인 ✅·그 밖은 미확인 ⬜) |
| `analyzer_rules.py` | **①-A 규칙 분석기**(시작 구현 S0 2·5절, 팀 합의 ⬜): 프로젝트 폴더를 파일 이름·내용으로 읽어 `ProjectProfile`(종류·런타임·프레임워크·진입점·포트·DB 필요 여부) 생성. `requirements.txt`·`package.json`·`pyproject.toml`·`Dockerfile`(`EXPOSE`)에서 규칙으로만 판단하고 모르면 `unknown`(추측 금지), `.env` 등 키 파일은 존재만 기록. LLM은 쓰지 않는다. 시험: `tests/test_analyzer_rules.py`. ①-C 평가(샘플 20개 `tests/data/projects/`, 정답 `tests/data/expected/`, 고정 시각은 `MANIFEST.md`): A1(필드 일치율 ≥90%) 실측 **개선 전 95.8%(115/120) → 개선 뒤 100%(120/120)**(D-062 규칙 개선 3단계, 단계별 측정은 `evidence/measurements/rule_analyzer_3stage_improvement.md`; ①-C는 개선할 빈틈을 찾는 데 쓴 세트라 조정에 사용했다), A2(모호 샘플 100% unknown) 실측 100% — `tests/test_analyzer_eval.py`. **지원·한계(2026-12-01(화) 측정, `evidence/measurements/rule_analyzer_generalization_20261201.md`)**: 인식하는 언어는 **Python·Node뿐**이고 Java·Go·Ruby·PHP·.NET·Rust는 `unknown`이다. 종류가 웹 앱·함수가 아니면 Dockerfile `EXPOSE`도 읽지 않는다. `pyproject.toml`은 `requirements.txt` 줄 형식으로 읽어 PEP 621 목록(`"fastapi>=…",`)의 프레임워크·DB를 놓친다. 웹 앱 판정은 의존성 파일 + main.py·index.js 같은 **파일 이름**만으로 하므로 데스크톱 앱·봇을 웹 앱으로 오판할 수 있다(실제 프로젝트 8개 중 2개). 위 120/120은 조정에 쓴 샘플 기준이다. |
| `deployer.py` | **③ 설계 기반 배포**(S0 1절 ③, 팀 합의 ⬜): `prepare_deployment`(설계서 검사·변환 → 계획 + 내용 지문 + 쉬운 말 승인 요청문, LLM의 `reason`은 **감사 기록에만**) → `make_approval`(지문을 담은 생성 승인) → `run_deployment`(게이트가 승인·지문·규칙을 다시 검사하고 만든 뒤 값 재확인). 접속 자원 → 서버 → DB 순으로 만들고, 중간에 실패하면 만든 자원은 태그·만료일이 있어 정리 흐름이 잡는다. **생성 뒤 재확인**(`provision._post_check`)은 새 종류까지 확장: 보안 그룹 인바운드 0개·DB 비공개·암호화·단일 AZ·엔진·클래스·접속용 역할 정책/신뢰·프로파일 역할·IMDSv2를 읽어 계획과 다르면 `DEVIATION`(**이탈을 발견한 자원에서 생성을 멈춤**, 뒤 자원은 `not_created`로 기록), **어댑터가 속성을 노출하지 않으면 정상으로 보지 않고** `post_check_unavailable`로 기록. 새 종류 어댑터(L0·L1)가 생긴 뒤에도 이 파일의 시험은 속성 계약을 따르는 대역으로 돌고, 실제 어댑터(moto)로 같은 설계를 끝까지 돌리는 시험은 `tests/test_boto3_access_resources.py`·`tests/test_contract_access_kinds.py`에 있다 |
| `boto3_cloud.py` 접속용 자원 확장 | **접속용 자원(보안 그룹 인바운드 0·아웃바운드 443, EC2용 역할+SSM 정책 1개+권한 경계, 인스턴스 프로파일)과 서버에 붙이기**(S0 3·9절, 팀 합의 ⬜). 새 종류는 기본 전체 조회에 넣지 않고 요청 시에만 읽는다. moto 시험(`tests/test_boto3_access_resources.py`)과, 실제 AWS에서는 **C4 한 경로(소유자 개인 계정·시드니, 11-30 2차 실행(정리 이전 코드)과 12-01 정리 이후 코드(후보 `2122b77`) 재실행 모두 합격 ✅)만 확인했고 같은 코드의 반복 실행·다른 리전·DB·팀 계정은 확인하지 않았다 ⬜** |
| `l2_start_check.py` | **시작 시험 C4 실행기**(S0 6절): 설계→승인→생성→재확인→SSM 세션 1회→인바운드 0 재확인→정리, **시작용 역할·별도 승인 표시**(`aws_session`)로만 실행. `--dry-run` 리허설. **실제 AWS(소유자 개인 계정, 시드니): 1차 22:20 KST 합격 아님 ❌(결함 2건 확인) → 수정 뒤 **2차 2026-11-30(월) 23:00 KST 합격 ✅**(생성 재확인 이탈 0·인바운드 0·아웃바운드 443만·SSM Online 10.5초·**세션 시작 API 성공**·정리 뒤 남은 자원 0) — [2차 결과](results/l2_start_ap-southeast-2_run2_pass_20261130.md)·[1차 결과](results/l2_start_ap-southeast-2_run1_failed.md)·[재실행 결과](results/l2_start_ap-southeast-2.md): 12-01(화) 정리 이후 코드(후보 `2122b77` = #139 7커밋 + 최적화 3커밋)로 개인 계정에서 **재실행해 합격 ✅**(정책 검증 147/147 · 생성 CREATED · 재확인 이탈 0 · 인바운드 0 · 443만 · SSM Online 10.5초 · 세션 시작 API 성공 · 정리 뒤 남은 자원 0, 소유자 콘솔 확인은 보고만 봄 ⚠️) — #139 머리 단독 실행·터미널 입출력·반복·다른 리전은 ⬜. 터미널 입출력은 미확인(플러그인 없음) ⬜, 각 1회 실행이라 반복·다른 리전은 미확인 ⬜**, 절차는 [시작 시험 실행 가이드](../../docs/05_execution/guides/시작-시험-실행-가이드-20261127.md) |
| `l2_start_policy_check.py` · `start_policy_cases.py` | **시작용 IAM 정책 검증(S0 B7)**: 사례표를 로컬 판정기(오프라인)와 실제 AWS 정책 시뮬레이터(읽기 전용, 합격 판정)로 대조. 정책은 `docs/02_technical-design/policies/IAM정책-시작용-v02.json` |
| `l2_compare.py` | **도구 비교 시험 하네스(D-081, 실제 AWS 실행 ✅ 네 단계 실행(`backup_restore` 2회, 나머지 1회 — `explorer`는 측정 결함을 고쳐 다시 잰 값) — 소유자 개인 계정 시드니 2026-12-03(목), 결과는 계획 문서 9절, 실행 보고서 정제본 `evidence/measurements/tool-compare-20261203/`(#205) — 「AWS 도구보다 빠르다·낫다」로 말하지 않음, 청구액 ⬜. 팀 계정 추가 실측 ✅ 2026-12-03(목) 20:32~21:09(시작 5/5 사용, 정상·복원 대기 중 중단·시간 상한, 결과는 계획 10-5, 정제 기록 `evidence/measurements/tool-compare-team-20261203/`), 시험 뒤 정리 ⬜ — D-086 초안, `--account team`)**: Resource Explorer·CloudFormation 삭제·AWS Backup 복원·CloudWatch 알람 중지를 우리 구현과 **같은 시나리오·같은 지표**로 잰다. 기본은 드라이런(계획·예상 비용만 출력), 실제 실행은 소유자가 `--approve`·MFA·단계별 y/N으로 직접 한다. **비교용 역할(`sg-compare-test`)·별도 승인 표시**(`aws_session`)로만 실행하고 단계가 선언한 API 호출만 허용한다(`ActionGuard`). 정책 `IAM정책-비교시험-v01.json`·설정 스택 `CFN템플릿-비교시험-v01.json`, 계획 [도구 비교 시험 계획](../../docs/06_qa-release/도구-비교-시험-계획-20261203.md). 시험은 `tests/` 아래 l2_compare·compare_policy·aws_session_compare 3개 파일(AWS 호출 없음). **템플릿**: 개인 계정은 `CFN템플릿-비교시험-v01.json`, 팀(공유) 계정은 `CFN템플릿-비교시험-팀-v01.json` — **팀 계정에 개인용 템플릿을 쓰지 않는다**(태그 조건 없는 복구 지점 삭제·인덱스 삭제 권한이 열린다). 팀 실행은 승인 파일과 실행 원장(시작 5회 상한, AWS 호출은 보내기 전에 한 줄씩 기록)이 필요하다(계획 10절) |
| `backup.py` · `gate.py` | 백업 검증기와 **삭제 게이트**(7-2절 판정표, 승인 바인딩 포함) |
| `executor.py` | 의도 기록·재조회·멱등 중지·스냅샷 중복 방지·재시작 복구(`resume`) |
| `provider_profile.py` | 클라우드별 규칙 묶음(D-072): 역할을 쓰는 곳을 어디서 찾을지, 남은 로그 그룹의 이름 접두어. 기본 `AWS`(GCP 묶음은 `gcp_cloud.GCP`, 실행 시험용 — D-082), 게이트·탐지기는 묶음만 본다 |
| `detectors.py` | 규칙 기준선(B0): 방치 인스턴스·잔존 자원 탐지, **근거 인용 검증**, 역순 정리 계획 |
| `proposals.py` | 정리 요청→중지 제안(S02), 주입 문장을 데이터로만 취급(S09), 사람의 직접 삭제 사후 감지(S11), 공개 함수 URL 경고(S17) |
| `interpreters.py` | 자유 응답 구조화(S05): 규칙 해석기·재생형 LLM 슬롯·채점기·정답 초안 12문장 |
| `llm_arm.py` | **LLM 구성(B1)**: OpenAI 호출(표준 라이브러리)·S05·정리 판정·근거 인용 검증 → `results/llm_arm_summary.md` |
| `audit.py` · `manifest.py` | **감사 로그**(추가 전용 JSONL + 해시 체인, 비밀값 자동 가림)와 **복원 기준값**(파일 수·바이트·체크섬, 기준값 없으면 `SHALLOW_ONLY`) |
| `reproposal.py` | **하네스 E 최소 구현**: 근거가 수집값과 어긋난 LLM 정리 제안만 코드가 만든 피드백으로 최대 2회 재제안, 끝내 어긋나면 `ask_owner`(`LLMProposer(max_reproposals=N)`, N은 0~2로 제한, **기본 2 = 켜짐(D-079)**, 0이면 끔, 권한 불변). 최초 응답의 구조 검사·중복 정규화는 꺼짐에서도 항상 실행 |
| `reproposal_measure.py` | 재제안 루프 켜짐·꺼짐 비교 측정(D-079): 데모 합성 세계에서 같은 최초 응답을 두 조건에 재사용해 차이를 재제안에만 귀속, 실제 호출 상한(`--max-calls`, 기본 40)과 정답 기준 판정(`judge`). 소유자 로컬 키로만 실행 — [측정 계획](../../docs/06_qa-release/재제안-루프-측정-계획-20261202.md) |
| `pipeline.py` · `demo.py` | **통합 흐름**: 수집 → 판정(규칙/LLM) → 백업·복원 검사 → 승인 채널 → 중지·삭제(게이트) → 감사 기록. `python -m server_guard.demo`로 11개 자원 시연 → `results/demo_run.md` |
| `mcp_server.py` · `graph.py` | **MCP 서버**(승인 도구는 별도 승인자 서버에만)와 **LangGraph**(`interrupt()` 승인 대기·재시작 후 재개). `lg_cns` 환경에서 `tests/test_mcp_langgraph.py` 직접 실행 → `results/mcp_langgraph.md` |
| `discord_channel.py` · `dashboard.py` | **Discord 승인 채널**(반응 기반, 모의 전송기로만 시험)과 **읽기 전용 대시보드 HTML** → `results/discord_dashboard.md`, `results/dashboard_demo.html` |
| `ops_status.py` | **운영 현황(읽기 전용, D-049)**: 범위 안 자원의 상태·마지막 활동(CPU)·방치 후보(기존 `detectors.py` 규칙 재사용)·만료일과 남은 일수를 한 번에 보여 주고, 조회가 실패하면 "없다"가 아니라 "확인하지 못했다"로 표시한다. 읽기만 하며 알림·비용 추정·Discord 봇은 없다. 어댑터가 태그를 읽지 않는 종류(실제 AWS 로그 그룹)는 "범위 밖"이 아니라 "확인하지 못함"으로 표시한다 → `python -m server_guard.ops_status`(모의 환경), 대시보드 "운영 현황" 구역 |
| `a2a_extra.py` | A2A 추가: DB 저장소(sqlite)·지연·API 키·클라우드 쪽 복원 작업 → `results/a2a_extra.md` |
| `l2_demo.py` | **L2 실제 AWS**: 최소 권한 키로 시험 볼륨 1개의 통합 흐름(백업→복원 검사→승인→게이트→삭제), 허용 밖 호출 거부, CloudTrail 지연 → `results/l2_run.md`·`l2_t1.md` |
| `l2_run_all.py` | **L2 실행기**: MFA 코드를 **한 번만** 입력하고 읽기 점검 → 정책 23건 → 통합 흐름(선택: 잔존물·방치)을 한 세션으로 이어서 실행. 승인 표시 없으면 코드를 묻기 전에 중단, 실제 변경 시험 앞에서 y/N 확인, 실패하면 이후 중단. 설정·사용법은 [L2 실행기 설정 가이드](../../docs/05_execution/guides/L2-실행기-설정-가이드-20261126.md). 시험 `tests/test_l2_run_all.py`(AWS 호출 없음) |
| `l2_policy_check.py` | **정책 23건 재구성(L2 T1)**: 정책의 리전별 판이 실제 AWS에서 허용 13·거부 10을 기대대로 하는지 확인(스냅샷 삭제는 DryRun, IAM 쓰기는 없는 이름 대상). 서울 11-19 원본 스크립트가 저장소에 없어 결과표를 보고 다시 구현했다. 시험 `tests/test_l2_policy_check.py`(AWS 호출 없음) → `results/l2_t1.md`(서울 11-19 원본 결과)·`results/l2_policy_check_sydney_20261126.md`(시드니 23/23) |
| `aws_session.py` | **리전·세션 생성(실제 AWS 스크립트 공통)**: 리전 설정은 `SERVER_GUARD_REGION`(기본 서울)이지만 세션은 **시드니(`ap-southeast-2`)만** 연다. 목적별로 역할·승인 표시를 나눈다 — 정리(`sg-cleanup-test`·`SERVER_GUARD_ALLOW_REAL_AWS`), 시작(`sg-start-test`·`SERVER_GUARD_ALLOW_START_AWS`), 도구 비교(`sg-compare-test`·`SERVER_GUARD_ALLOW_COMPARE_AWS`, D-081). **MFA로 역할 맡기**(임시 자격 최대 1시간), 키·MFA 코드는 읽거나 저장하거나 출력하지 않음, 승인 표시·역할 이름·계정·리전이 어긋나면 **MFA 코드를 묻기 전에 중단**. **정리 세션은 저장소 밖 승인 팀 계정 번호 파일**(`~/.config/server-guard/approved_team_account_id` 또는 `SERVER_GUARD_APPROVED_TEAM_ACCOUNT_FILE`)과 설정 계정이 정확히 같아야 연다(D-084 ⑤′). 시험 `tests/test_aws_session.py`·`tests/test_aws_session_team_account.py`·`tests/test_aws_session_compare.py`(가짜 STS, AWS 호출 없음) |
| `gcp_cloud.py` | **GCP 어댑터(L2, 실제 GCP 실행 시험용 — 「GCP 지원」 아님, D-082)**: `CloudPort`를 Compute Engine·IAM REST로 구현(인스턴스·디스크·스냅샷·서비스 계정). 승인 표시·프로젝트 정확 일치·`sg-` 가장 계정·서울 영역이 맞아야만 만들어지고(네트워크 전 거부), 바꾸는 호출은 `sg-` 이름에만, 리디렉션 미추적, 토큰은 gcloud 가장으로 메모리에만. 서비스 계정 사용처는 확인할 수 없는 서비스가 켜져 있으면 「모름」(보류). 가짜 전송 시험 `tests/test_gcp_cloud.py` |
| `gcp_live.py` | **GCP 실행 시험기**: `setup`(소유자 신원: API·시험 계정·맞춤 역할 3개, 삭제·중지·시작은 IAM 조건으로 `sg-` 이름에만) → `check`(읽기) → `run`(시나리오 11개 — 실제 GCP 11/11 ✅ 2026-12-03(목), D-082, 고치지 않은 게이트·실행기) → `teardown`(남은 `sg-` 0개 확인). 결과 파일에 프로젝트 ID·계정 없음. 오프라인 리허설 시험 `tests/test_gcp_live.py` |
| `a2a_aws.py` | **A2A + 실제 AWS 복원 작업**: 작업 상태를 볼륨 태그에서 읽는 서비스, 재시작 비교 → `results/a2a_aws.md` (`lg_cns` 환경, boto3는 별도 경로) |
| `l2_leftovers.py` · `l2_idle.py` | **L2 T3·T4**(남은 로그 그룹·역할 탐지·승인·게이트·보존 기간 설정)와 **T2**(방치 신호 → 승인 → 중지 → 되돌리기, 새 인스턴스 필요) → `results/l2_leftovers.md`(서울 11-19 ✅). T2(`l2_idle`)는 실제 AWS 미실행 ⬜(결과 파일 없음 — 정리용 v03은 보안 그룹을 읽지 못해 중지가 보류되므로 v03-r1 적용이 먼저다, [실제 환경 시험 절차](../../docs/06_qa-release/실제환경-시험-절차-20261203.md) S01) |
| `runner.py` | **조건 비교(B5)**: no_gate / approval_only / full_gate를 같은 시드·장애로 비교 → `results/mass_run.md` |
| `llm_arm2.py` | LLM 2차: 혼합 구조(날짜는 코드)·여러 모델 반복·55자원 판정 → `results/llm_arm2_summary.md` |
| `a2a_service.py` · `a2a_real.py` | **실제 A2A**(a2a-sdk 1.3.0, localhost) 단일 vs 분리 → `results/a2a_real.md` (`lg_cns` 환경에서 실행) |
| `provision_recognition.py` · `provision_plan.py` · `provision_intent.py` · `provision_audit_gap.py` · `provision_expiry.py` | **`provision.py`에서 분리한 부분**(2026-12-01(화) 구조 감사, 동작 불변): 규칙 인식(`Recognition`)·생성 요청·계획·결과 데이터 클래스·태그 규칙·**생성 의도 기록**(`CreateIntentLog`·`FileIntentLog`)·**감사 기록 불일치 탐지**(`audit_incomplete`·`audit_incomplete_detail`: 쓰기 전 기록은 있고 끝 기록이 없는 계획)·**만료 탐지와 정리 후보 제안**(`find_expired`·`ExpiryProposer`). `provision.py`가 같은 이름으로 다시 내보내므로 기존 `from server_guard.provision import …`는 그대로 동작한다. 게이트 평가·실행·복구는 시험이 `provision`의 이름을 바꿔치기 때문에 `provision.py`에 남겼다 |
| `boto3_common.py` · `boto3_compute.py` · `boto3_logs.py` · `boto3_access.py` · `boto3_db.py` | **`Boto3Cloud`를 자원 종류별 믹스인으로 나눈 부분**(동작 불변, 메서드 50개 본문 동일 확인): 공통 상수·태그(`common`), 인스턴스·볼륨·스냅샷·복원 검사(`compute`), 로그 그룹·함수(`logs`), 접속용 자원 — 보안 그룹·역할·인스턴스 프로파일(`access`), DB 인스턴스·스냅샷(`db`). 믹스인은 단독으로 쓰지 않고 `boto3_cloud.Boto3Cloud`가 합친다. `get`·`delete`·`create` 같은 여러 종류를 가로지르는 분기는 `boto3_cloud.py`에 남았다 |
| `analyzer_llm.py` · `analyzer.py` | **①-B 분석 보조**(S0 2·5절, 팀 합의 ⬜): `analyzer_llm`은 규칙이 모르는 필드만 골라 LLM에 보낼 **안전한 입력**(비밀 파일·링크·큰 파일 제외)을 준비하고 제안을 받으며, `analyzer`는 제안을 **근거 줄로 검증해 규칙 결과에 병합**한다(규칙이 아는 값은 바꾸지 않음, 근거가 없거나 어긋나면 버림). `analyzer_llm`은 LLM 호출기를 **주입받아** 부르고 두 모듈 모두 AWS를 호출하지 않는다 |
| `llm_prompts.py` | LLM 정리 판정의 **자원 사실표(`inventory_facts`)와 판정 프롬프트(`judgement_prompt`)** — 안전 핵심(`pipeline.LLMProposer`)과 측정 하네스(`llm_arm`·`llm_arm2`)가 같이 쓴다. 핵심이 실험 모듈을 거꾸로 import하던 것을 바로잡으려고 옮겼고 글자는 그대로다 |
| `webapp.py` · `webapp_flow.py` · `webapp_render.py` · `cleanup_demo.py` | **프로젝트 적용 화면(로컬 웹, 읽기 위주)** — `webapp`은 HTTP 서버·라우팅만, `webapp_flow`는 분석→설계서→계획→모의 실행 흐름(HTML 없음), `webapp_render`는 HTML 렌더링(분리 전 `webapp.<이름>`은 그대로 동작): `/`(폴더 분석 → 설계서 → 계획·승인 요청문·게이트 판정 → 모의 실행)·`/cleanup`(정리(모의) 결과)·`/start-template`(시작용 IAM 템플릿 안내·내려받기). `cleanup_demo`는 모의 환경에서 실제 정리 파이프라인을 돌려 결과를 구조로 돌려주고 화면은 그것만 읽는다. 실제 AWS를 부르지 않는다 |
| `api.py` | **프론트엔드(`frontend/`)용 JSON API**(FastAPI): `webapp.py`의 `check_folder`·`suggest_design`·`prepare_preview`를 그대로 가져와 화면이 아니라 JSON으로 돌려준다. `/api/analyze`(폴더 경로)·`/api/analyze/upload`(브라우저 드래그&드롭 — 경로를 알려주지 않는 브라우저 제약 때문에 파일 내용을 올림)·`/api/design/prepare`(계획·게이트 판정 미리보기)·`/api/health`·`/api/backend`(실행 모드와 그 표기), 배포·정리 화면용 `/api/deploy/*`·`/api/cleanup/*`. LLM은 부르지 않는다. 배포·정리 엔드포인트가 무엇과 대화하는지는 `web_backend.py`가 정한다. 시험 `tests/test_api.py` |
| `web_backend.py` | **웹 배포·정리 화면의 실행 백엔드** — `SERVER_GUARD_WEB_BACKEND`로 서버 시작 때 고른다: `mock`(기본, 스텁 그대로 — 실제 AWS·게이트 미연결) · `engine`(가상 환경 `FakeCloud`에서 실제 게이트·지문 대조·정리 파이프라인) · `aws`(같은 엔진을 실제 AWS에서 — `aws_session`의 승인 표시·역할·MFA·계정·리전 가드, 배포는 재시작 복구 역할이 준비될 때까지 닫힘). 알 수 없는 값이면 서버가 시작하지 않는다. 배포 승인은 서버가 준비한 계획의 지문과 **전체가 같을 때만** 게이트로 간다. 정리 승인은 체크·백업 완료가 필요하고 승인할 때 화면에 보인 `env=test` 대상에만 적용되며, 「삭제 확인 완료」는 클라우드 재조회로만 정한다. aws 모드는 기록 폴더(`SERVER_GUARD_WEB_STATE_DIR`)의 감사·삭제 의도·백업 호출 의도 기록 파일 없이는 시작하지 않고(MFA 전에 확인), 과금 호출(스냅샷·복원 검사 임시 볼륨) 전에도 의도를 남기며(복원 검사 임시 볼륨에는 요청 태그(`cleanup-request-id`)를 달아 그 태그로만 우리 것을 찾고, 지우지 못한 것은 실제 ID로 추적해 지워질 때까지 닫지 않고, 24시간보다 오래된 스냅샷은 새로 만든다), 시작 때 남은 의도를 확정하고 확정 못 한 것이 있으면 새 실행을 막고, 정리용 정책 v03이 허용하는 조치(`env=test` 서버 중지·`purpose=restore-check` 볼륨 삭제)만 제안한다. aws 모드의 정리 세션도 승인 팀 계정 번호 파일이 설정 계정과 같아야 열린다(D-084 ⑤′, 아니면 MFA 전에 서버가 시작하지 않음). aws 모드는 실제 AWS에서 확인하지 않았다 ⬜(D-083). 위험 작업 요청은 화면이 직전에 다시 받은 서버 모드·인스턴스 ID를 함께 보내야 한다. 시험 `tests/test_web_backend.py`. 04 운영 화면은 `GET /api/ops/status`(읽기 전용, engine·aws만)로 `ops_status` 결과를 보인다 — 팀 계정 연결 절차는 [가이드](../../docs/05_execution/guides/웹-aws-모드-팀계정-연결-가이드-20261203.md)(실제 AWS 실행 ⬜) |
| `web_history.py` | **웹 작업 기록(로컬 SQLite, 표준 라이브러리)** — `SERVER_GUARD_WEB_DB=<파일 경로>`를 주면 분석·설계·배포 승인·백업·정리 승인·정리 결과를 남기고, 서버를 다시 켜도 `GET /api/history`와 프로젝트 시작 화면에 보인다. **보여 주기용 기록이며 감사 로그나 상태 복원이 아니다**(승인·정리 판정은 읽지 않고, 다시 켜면 계획·가상 환경은 사라진다). 계정 번호·역할 ARN·분석한 폴더 경로·파일 원문은 저장하지 않는다. 경로를 줬는데 열지 못하면 서버를 시작하지 않고, 시작 뒤 쓰기 실패는 화면 동작을 막지 않고 알리며, 놓친 건수는 뒤 기록이 성공해도 서버를 다시 켤 때까지 남는다. 계획 ID처럼 보이는 값도 실제 날짜·시각 형식이 아니면 숫자를 가리고(형식이 맞아도 이름 부분의 12자리 숫자는 가린다), 같은 결과를 동시에 조회해도 한 줄만 남긴다. 설정이 없으면 저장하지 않는다. 시험 `tests/test_web_history.py` |
| `web_auth.py` | **웹 GitHub 로그인(D-088 초안, 기본 꺼짐)** — `SERVER_GUARD_WEB_AUTH=github`과 앱 Client ID·secret·허용 GitHub 숫자 ID(`SERVER_GUARD_ALLOWED_GITHUB_IDS`)·공개 주소(`SERVER_GUARD_WEB_PUBLIC_URL`)·`SERVER_GUARD_WEB_DB`가 모두 있어야 켜진다(하나라도 틀리면 서버를 시작하지 않는다). state는 DB(해시·10분·1회용)와 쿠키 양쪽으로 대조하고, GitHub 토큰은 DB·파일에 쓰지 않고 서버 메모리에만 세션별로 두며(저장소 목록용, D-090 초안 — 로그아웃·세션 만료·서버 재시작 때 사라짐), 세션은 `HttpOnly` 쿠키·DB에는 해시만(12시간). 켜면 공개 경로(`/api/health`·`/api/auth/*`) 밖은 모두 세션이 필요하고, 계획·운영·정리·기록은 설계한 본인만 쓴다(남의 것과 없는 것은 같은 404). 서버 폴더 경로 분석은 닫히고, 실제 AWS 모드와 함께 켤 수 없다. 공개 주소는 브라우저 Origin과 같은 모양(스킴·호스트 소문자, 기본 포트 생략)으로 바꿔 그 Host·Origin 하나만 더 받고, 이 컴퓨터(127.0.0.1·localhost)가 아니면 https만 받는다. 화면은 같은 출처 `/api`로 부르고 개발 때는 Vite가 127.0.0.1:8000으로 넘긴다(화면은 `http://127.0.0.1:5173`으로만 연다). 실제 GitHub 로그인은 소유자가 본인 계정으로 로컬에서 들어가 봤다고 보고 ✅(2026-12-03(목) 23시대), 허용 밖 계정 거부는 실제 GitHub로 확인 ⬜. 시험 `tests/test_web_auth.py`(GitHub는 가짜). **화면**은 로그인을 켠 서버에서 로그인 화면을 먼저 보이고(`AuthGate`), 로그인 중에는 서버 경로 분석이 닫히므로 시작 화면에서 폴더를 끌어다 놓으면 설계 화면이 그 분석을 이어받는다 |
| `web_deploy.py` | **웹 실제 배포 모드(`aws-start`, D-089 초안)의 승인 파일과 실행 원장** — 저장소 밖 `~/.config/server-guard/web_deploy_approval.json`(결정 D-089·설정 계정·승인자·시작 횟수 1~5)이 맞아야 서버가 시작하고, 같은 폴더의 `web_deploy_ledger.jsonl`이 배포 승인마다 **세션을 만들기 전에** 한 칸을 쓴다(세션을 못 만든 시작만 되돌림, 계정 번호는 쓰지 않음). `aws-start` 모드(`web_backend.py`)는 **시작용 역할**(`sg-start-test`, 계획 ID 세션 태그)로 C4에서 검증한 범위(서버 + SSM 접속용 보안 그룹·역할·프로파일)만 만들고, 승인 때 서버 터미널에서 MFA를 한 번 받아 그 세션(약 1시간)으로 운영 조회와 「이번 배포 되돌리기」(C4의 `sweep_run`, 이 계획 태그의 자원만)를 한다. 로그 그룹·DB는 시작용 권한(v03) 밖이라 제안·승인하지 않는다. 정리 화면은 이 모드에서 닫힌다(정리용 세션은 승인된 팀 계정에서만 열린다, D-084). **1시간 안 정리는 서버가 지킨다**: 실행한 배포(계획 ID·만든 자원 ID·종류·실행 시각·되돌리기 상태)를 기록 폴더의 `web_deploy_state.json`에 원자적으로 남기고(계정 번호 없이), 만든 뒤 50분이 되면 사람이 안 지웠어도 서버가 스스로 되돌린다(배포 세션이 살아 있는 동안). 서버를 다시 켜면 기록을 읽어 되돌리기를 그대로 열고, 기한이 지났거나 지우다 멈춘 배포는 바로 이어서 지운다(세션이 없으면 MFA를 묻는다). 지우기 전에 「지우는 중」을 먼저 남기고, 지우는 작업은 서버 정상 종료 때 끝까지 기다린다. 기록 파일을 읽지 못하면 시작하지 않는다. 실행 칸은 세션(MFA)을 못 만든 시작만 되돌리고, 세션을 만든 뒤의 실패는 쓴 것으로 남긴다. 로그인과 함께 켤 수 없다. 실제 AWS 실행 ⬜. 시험 `tests/test_web_aws_start.py`(가짜 STS·가상 클라우드) 배포 화면의 AWS 연결은 서버의 시작용 역할 **이름만**(계정 번호 없이, `GET /api/backend`의 `start_role_name`) 보이고 「이 역할로 연결」(`use_server_role`)로 ARN을 붙여 넣지 않고 연결한다 — 대조할 값이 서버 설정 하나라 결과는 같은 ARN을 붙여 넣은 것과 같고, 정해 둔 역할이 없는 모드(engine·mock)는 거절한다. 연결 전에는 승인 버튼을 막는다 |
| `app_run.py` | **앱 실행(R2, D-089 ③)** — 설계서의 서버에 `params.app = {source, workdir, runtime, entry, port?}`를 붙이면, 서버가 처음 켜질 때 **정해진 틀 하나의 시작 스크립트**로 공개 GitHub 저장소를 받아 Node(`node <entry>`)·Python(`python <entry>`, `requirements.txt`가 있으면 가상환경 설치)으로 systemd 서비스(`cpc-app`)를 띄운다. 값은 설계서 변환기·생성 게이트·스크립트 생성이 같은 검사(`validate_app`: `https://github.com/<계정>/<저장소>`만, 저장소 밖 경로·셸 문자·임의 명령 불가, 포트 1024~65535)를 하고 스크립트에 넣을 때 다시 셸 인용한다. 웹은 `/api/design/prepare`의 `app_source`를 받아 **분석 결과(시작 파일·런타임·포트)로만** `app`을 만든다(지어내지 않음, 지문에 묶임). 「앱 응답 확인」(`/api/deploy/app-check`)은 배포 때의 세션으로 서버 안에서 `systemctl is-active`와(포트를 알면) `curl`을 한 번 실행한다(SSM 비대화형 세션, 시작용 정책 v03이 허용한 문서, `session-manager-plugin` 필요). 서버 보안 설계(인바운드 0·아웃바운드 443)는 그대로다. 비공개 저장소는 받지 못한다. 실제 AWS 실행 ⬜. 시험 `tests/test_app_run.py` |
| `web_github.py` | **GitHub 저장소로 시작(D-090 초안)** — 시작 화면의 「GitHub」에서 저장소를 고르면 서버가 그 저장소의 기본 브랜치 압축 파일을 받아 임시 폴더에서 분석하고 지운다(`GET /api/github/repos`, `POST /api/analyze/github`). 로그인(D-088)했으면 **그 사람의 GitHub 토큰**으로 접근할 수 있는 저장소(GitHub App을 설치한 저장소, 비공개 포함)를, 로그인을 쓰지 않는 로컬 서버면 계정 이름의 **공개 저장소만** 본다(토큰 없이, GitHub 제한 시간당 60번). 토큰은 서버 메모리에만 둔다. 부르는 곳은 `api.github.com` 고정이고 압축 파일은 `codeload.github.com`으로의 전환만 따라가며, 토큰은 전환된 곳으로 넘기지 않는다. 저장소 이름은 「계정/저장소」 형식만(브랜치·경로·주소 불가). 압축은 직접 풀어 일반 파일만 저장소 폴더 안에 쓰고(링크·장치 파일·`..`·절대 경로 버림, `node_modules` 등 의존성 폴더·2MB 넘는 파일 건너뜀), 받기 30MB·풀기 5,000개·60MB를 넘으면 멈춘다. 공개 저장소면 설계 화면의 앱 실행 칸에 주소를 미리 채운다(넣는 것은 사람이 누를 때). 실제 GitHub 공개 목록·분석은 로컬에서 확인 ✅(2026-12-04(금) 01시대, 소유자 공개 저장소 28개·Stutee 분석), 로그인한 사람의 비공개 저장소는 GitHub App 권한(Contents 읽기)·설치가 필요하고 실제 확인 ⬜. 시험 `tests/test_web_github.py`(GitHub는 가짜) |
| `a2a_common.py` · `a2a_sweep.py` | A2A 모듈의 SDK 없는 도구 — 공통 서식(`fmt`)·작업 ID를 파일 경로로 바꿀 때의 경로 순회 방어(`safe_task_file`)·작업 파일을 링크를 따르지 않고 열어 검사한 파일과 같은지(`fstat`) 대조한 뒤 **내용**을 돌려주는 읽기(`read_task_file`·`read_task_files`, 검사와 읽기 사이 바꿔치기 차단), 작업 디렉터리를 시작할 때 한 번 열어 핸들과 장치·inode 번호로 고정하고 읽기·목록·쓰기·삭제를 그 핸들 기준으로만 하는 `TaskDir`(디렉터리 자체를 외부 링크로 바꿔치기 차단, 핸들 기준 작업을 못 쓰는 플랫폼에서는 시작 단계에서 거부), 그리고 마지막 정리(이번 실행이 기록한 작업 ID와 일치하는 볼륨만 지움). 둘 다 `a2a-sdk` 없이 불러와진다 |
| `l2_survey.py` | **읽기 전용 계정 점검**: 보존 기간 없는 로그 그룹·연결 안 된 볼륨·태그 없는 인스턴스 개수만 센다(describe·list만, 자원 ID는 기본으로 기록하지 않음). n=1 계정의 관찰이며 일반화하지 않는다 |
| `separation.py` | **단일 vs 분리(B3·B4)** 비교 모델 → `results/single_vs_separated.md` |

## 실행

> **2026-11-25(수)부터 이 폴더(`code/server_guard`)가 작업 위치다**(기획 저장소 안, [코드 협업 가이드](../../docs/05_execution/guides/코드-협업-가이드-20261125.md)). 학습 저장소의 원본 폴더는 더 이상 고치지 않는다.

```bash
cd code/server_guard
uv sync && source .venv/bin/activate                      # 기준(D-075): .python-version(3.12)·uv.lock 그대로 .venv를 만든다(시험 도구·API 서버 포함). SDK 경로 시험까지는 uv sync --group sdk. .venv는 추적하지 않는다
# uv 없이(pip): python3.12 -m venv .venv && source .venv/bin/activate && pip install -r requirements.txt   # moto 5.2.5, boto3 1.44.5, pytest 9.2.0, pytest-xdist 3.8.0, cfn-lint 1.60.1(#118, 없으면 템플릿 시험이 실패), fastapi 0.120.1·uvicorn 0.38.0·python-multipart 0.0.34·httpx 0.28.1(프론트엔드용 api.py에 필요, 없으면 test_api.py를 건너뛰고 의존성 일치 시험 1건이 실패한다) — 고정 버전은 pyproject.toml과 같다(tests/test_dependency_pins.py)
PYTHONPATH=src python -m pytest                           # 기대: 3248 통과, 7 건너뜀(보안-1 시험 2건·보안-2 MCP 시험 1건은 `langgraph`·`mcp`가 있어야 돌아 기본 환경에서는 3건 더 건너뜀), 1 예상 실패(xfail — 정리 평가 사례표 E08, D-067 ② 구현 전)(a2a·mcp 미설치, 팀 계정 비교 시험 준비 41건, 웹 운영 현황 조회(`GET /api/ops/status`) 12건, 비밀값 검사 ARN 계정 번호 규칙 9건, 도구 비교 시험(D-081) 107건, plan_digest(#46)·역할 사용처 보류 D1(인스턴스 프로파일 포함)·② 구성 설계·①-A 분석기·MFA 역할 세션·L2 실행기·③ 설계 기반 배포·운영 현황·①-B 분석기·DB 자원·DB 삭제 게이트·시작용 권한 묶음 템플릿·웹 화면 Origin 수정·DB 종류 요청 시 조회·③ 접속용 자원 L0·계약·정리(모의) 화면·시작용 IAM 템플릿 화면·①-A Node·serverless 규칙 개선·구조 불변 시험·삭제 거부(사용 중) 처리·정리 평가 사례표·정리용 정책 v03-r1·PR 본문 SHA 대조 스크립트·실제 AWS 시험 절차서·GCP 어댑터와 실행 시험기·웹 실행 모드(mock·engine·aws)·정리용 정책 v04 검사·정리 세션 승인 팀 계정 검사·Actions 외부 액션 커밋 해시 고정 시험·평가 실행기 공개 이름 사용 시험·규칙 분석기 링크 키 파일 차단 시험·A2A 작업 저장소 경로 순회·바꿔치기 차단 시험·웹 `pyproject.toml` 의존성 읽기 시험 13건·웹 작업 기록(SQLite) 시험 17건·웹 GitHub 로그인 시험 47건·웹 실제 배포 모드(aws-start) 시험 47건·앱 실행(R2) 시험 29건·GitHub 저장소 시험 52건 포함, 2026-12-03(목) `main` `18fbab9`에 웹 `pyproject.toml` 의존성 읽기 시험 13건과 웹 작업 기록 시험 17건·웹 GitHub 로그인 시험 47건·웹 실제 배포 모드(aws-start) 시험 47건·앱 실행(R2) 시험 29건·GitHub 저장소 시험 52건을 합친 상태로 직접 실행 기준). **이 줄이 시험 건수의 정본이다**(코드 협업 가이드는 건수를 적지 않고 이 줄을 가리킨다. `PLAN.md` 평가(V) 행은 날짜·커밋이 붙은 **그날의 기준선**만 적어 시험 수가 바뀌어도 고치지 않는다. 기준선 사슬은 [시험 건수 기준선 사슬](../../docs/06_qa-release/시험-건수-기준선-사슬-20261202.md)에 필요하면 덧붙인다). fastapi 없는 환경은 전체 통과 환경이 아니다: 의존성 일치 시험 1건이 실패해 2927 통과·1 실패·8 건너뜀·1 예상 실패다 ✅(2026-12-03(목) `b0a34c3`+#192, fastapi·uvicorn·python-multipart·httpx만 뺀 새 가상환경(Python 3.12)에서 직접 측정)
# 조건 비교·분리 비교 재현: PYTHONPATH=src python -m server_guard.runner --seeds 300 --out results/mass_run.md ; PYTHONPATH=src python -m server_guard.separation
# 프론트엔드용 API 서버 실행: PYTHONPATH=src uvicorn server_guard.api:app --reload --port 8000 (127.0.0.1·localhost 외 Host는 403으로 거부됨)
```
- 시험은 **가짜 자격증명과 moto로만** 돌고 실제 AWS를 호출하지 않는다. `l2_*.py`·`a2a_aws.py`처럼 실제 AWS를 부르는 모듈은 **소유자 승인 없이 실행하지 않는다.**
- **SDK 경로 시험(선택)**: `uv sync --group sdk`(또는 `pip install -r requirements-sdk.txt`)로 설치하면 기본 환경에서 건너뛰던 MCP·LangGraph·A2A 시험(4개 파일, 36개 시험)도 실행된다(a2a-sdk 1.3.0·mcp 2.3.0·langgraph 1.2.24 고정). 2026-12-01(화) Python 3.14.7 새 가상환경에서 이 파일만으로 설치해 **2106 통과·건너뜀 0**을 재현했다 ✅(`main` `cd0756a` 기준).
- 위 설치는 2026-11-25(수) 새 가상환경(Python 3.12)에서 재현했고(당시 223 통과), **1591 통과·4 건너뜀(기준선 330 → plan_digest 병합 460 → D1 새 시험 28건 = 488 → ② 구성 설계 새 시험 182건 = 670 → 자동 리뷰 반영 새 시험 4건 = 674 → ①-A 분석기 새 시험 15건 = 689 → MFA 역할 세션·L2 실행기 새 시험 208건 = 897 → 식별 태그 게이트 검사 새 시험 6건 = 903 → ③ 설계 기반 배포 새 시험 115건 = 1018 → 접속용 자원 어댑터·시작용 정책·시작 시험 실행기 새 시험 157건 = 1175 → 시작용 정책 ARN 연산자 새 시험 3건 = 1178 → #64 자동 리뷰 반영 새 시험 18건 = 1196 → #64 자동 리뷰 2차 반영 새 시험 4건 = 1200, 그 뒤 1591까지의 증가 이력은 [시험 건수 기준선 사슬](../../docs/06_qa-release/시험-건수-기준선-사슬-20261202.md) 3절에 있다)은 1200건까지 2026-11-27(금), 1591건 전체는 2026-11-29(일) 각각 로컬 가상환경(**Python 3.15.2**, CI는 3.12)에서 직접 실행했다** ✅. `a2a-sdk`·`mcp`·`langgraph`가 필요한 시험 4건(4개 파일·36개 시험)은 당시 재현하지 않았고, 2026-12-01(화) `requirements-sdk.txt`로 재현했다(아래 「SDK 경로 시험」 줄) ✅.
- #68 독립 시험 8개를 포함해 2026-11-29(일) WSL 가상환경(Python 3.12.3)에서 **1599 통과·4 건너뜀**을 직접 확인했다 ✅.
- 운영 현황(읽기 전용) 새 시험 18개를 포함해 2026-11-30(월) 새 가상환경(Python 3.15)에서 **1617 통과·4 건너뜀**을 직접 확인했다 ✅(17개 시점에 1616·89.7초).
- ①-B 분석기(#66) 새 시험 146개와 D2 시험 1개를 포함해 2026-11-30(월) 새 가상환경(Python 3.15)에서 **1764 통과·4 건너뜀**을 직접 확인했다 ✅(`main` `cdadc3d` 기준 10:39, 91.13초).
- DB 자원 종류(#58, 새 시험 22개)·DB 삭제 게이트(#60, 17개)·확인용 시험(#115, 1개)·시작용 권한 묶음 템플릿(#118, 15개)·웹 화면 Origin 수정(#123, 2개)·DB 종류 요청 시 조회(#114, 20개)·③ 접속용 자원 L0·계약 시험(#125, 44개)·#130의 호출자 확인(8개, 건수 문서 미갱신분)·정리(모의) 화면(12개)·시작용 IAM 템플릿 화면(10개)·#133의 첫 C4 결함 수정(14개, 건수 문서 미갱신분)·①-A Node·serverless 규칙 개선(100개: 단계 27 + 자동 리뷰 대응 73)을 포함해 2026-11-30(월) 새 가상환경(Python 3.15)에서 **2029 통과·4 건너뜀**을 직접 확인했다 ✅(`main` `db000f4`에 이 변경을 합친 트리 기준 12-01(화) 00:56, 병렬 20.29초, Python 3.15.2). 구조 불변 시험(#139, 41개: 의존 방향·공개 이름·README 대조와 그 시험 자체)을 더한 구조 정리 브랜치에서는 12-01(화) 09시대 **2070 통과·4 건너뜀**을 직접 확인했다 ✅(병합 전).

### 실제 AWS(L2) 실행 설정 — 리전·MFA 역할 (2026-11-26(목) 시드니 실행 완료: 읽기 점검·정책 23/23·암호화 통합 흐름 1회)

시험 환경은 시드니(`ap-southeast-2`)에 있고 IAM 사용자 `sg-tester`는 역할 `sg-cleanup-test`를 **MFA로** 맡아서만 쓴다(이슈 #47). **키는 저장소·채팅·이슈에 쓰지 않고** 터미널에서 프로파일로만 저장한다(`aws configure --profile sg-tester`).

```bash
ACCT=000000000000                                        # 12자리 계정 번호로 바꾼다(이 셸에서만 쓰고 문서·코드에 적지 않는다). 꺾쇠(<>)는 zsh가 리다이렉트로 읽으므로 쓰지 않는다
export SERVER_GUARD_REGION=ap-southeast-2               # 기본은 ap-northeast-2
export SERVER_GUARD_AWS_PROFILE=sg-tester                # ~/.aws의 프로파일(키는 거기에만)
export SERVER_GUARD_ROLE_ARN=arn:aws:iam::${ACCT}:role/sg-cleanup-test
export SERVER_GUARD_MFA_SERIAL=arn:aws:iam::${ACCT}:mfa/sg-tester
export SERVER_GUARD_ACCOUNT_ID=${ACCT}                     # 승인한 시험 계정 번호 12자리 — **역할 ARN과 별도로 고정**(없으면 실행하지 않음). 역할 ARN의 계정이 이 번호와 다르면 MFA 코드를 묻기 전에 중단하고, 역할을 맡은 결과의 계정도 이 번호와 같아야 함
# 정리 세션은 승인 팀 계정 번호 파일도 있어야 한다(D-084 ⑤′): 저장소 밖 ~/.config/server-guard/approved_team_account_id 에 계정 관리자에게 받은 팀 시험 계정 번호 12자리 한 줄(또는 SERVER_GUARD_APPROVED_TEAM_ACCOUNT_FILE로 경로 지정). 없거나 SERVER_GUARD_ACCOUNT_ID와 다르면 MFA 코드를 묻기 전에 중단
export SERVER_GUARD_ALLOW_REAL_AWS=1                     # 소유자의 명시 승인(DEC-006) 뒤에만 — 없으면 세션 생성·MFA 코드 입력 전에 중단. **역할 ARN·MFA 시리얼도 필수**(기본 AWS 자격으로는 실행하지 않음)이고 역할을 맡은 결과의 **계정이 역할 ARN의 계정과 같은지 확인**
PYTHONPATH=src python -m server_guard.l2_survey          # 실행하면 MFA 코드 6자리를 입력하라고 묻는다(화면에 안 보임). 가상환경(python3 -m venv .venv · source .venv/bin/activate · pip install -r requirements.txt)이 먼저 필요하다
```

- **한 번에 실행**: `cp l2_env.example.sh l2_env.sh`(ACCT 수정) → `source l2_env.sh` → `PYTHONPATH=src python -m server_guard.l2_run_all --approve --encrypted`(MFA 코드 한 번). 설정법·문제 해결은 [L2 실행기 설정 가이드](../../docs/05_execution/guides/L2-실행기-설정-가이드-20261126.md).
- **시험 순서(제안)**: ① `l2_survey`(읽기, 2026-11-26(목) 시드니 성공) → ② `python -m server_guard.l2_policy_check`(정책 23건, 읽기·DryRun·거부 시도 중심. **정상 정책에서는 변경 없음**, `CreateUser`가 잘못 허용돼 있으면 임시 IAM 사용자 `sg-policy-probe-user-<16자리>`를 만들고 바로 지운다. 도중에 강제 종료됐다면 IAM 콘솔에서 이 이름 형식의 사용자가 남았는지 확인해 직접 삭제한다) → ③ `python -m server_guard.l2_demo --encrypted`(시험 볼륨 1개를 **암호화해서** 만들고 백업·복원 검사·승인·게이트·삭제까지, 실제 변경) → ④ `l2_leftovers`·`l2_idle`. 각 단계는 소유자의 명시 승인 뒤에 한다.
- MFA 코드는 환경 변수·파일·인자로 받지 않고 실행할 때 사람이 입력한다. 임시 자격은 1시간 안에 만료되며, 긴 시험은 시작 전에 남은 시간을 확인한다.
- `a2a_aws.py`의 복원 원본은 계정마다 다르므로 `SERVER_GUARD_SNAPSHOT_ID`로 바꾼다(형식 `snap-<16진수>`, 기본값은 서울 계정의 이전 시험 스냅샷).
- **정책도 리전별이다**: 정리용 v01~v04·v03-r1 파일의 자원 ARN은 `ap-northeast-2`로 쓰여 있어 시드니에서는 리전 코드를 바꾼 판을 붙인다 — v03 시드니 판은 Moreumi님 적용본으로 저장소에 없고 ⬜, v04 시드니 판은 소유자 개인 계정에 적용됐지만(D-084) 저장소에는 서울 원본만 있다(`l2_start_policy_check`의 `V04_SHA256`). 시작용(v01~v03·CFN 템플릿)과 비교 시험 정책·템플릿은 처음부터 `ap-southeast-2`다.
- 암호화된 볼륨의 스냅샷·복원 권한: 2026-11-26(목) 통합 흐름 1회에서 복원 검사 통과를 확인했다(얕은 검증). 스냅샷·복원 볼륨의 **암호화 속성 자체는 조회하지 않았다(⬜)**. 통합 흐름이 남긴 스냅샷은 정책상 지울 수 없어 계정 관리자가 삭제해야 하며, 삭제 확인은 `l2_survey`의 스냅샷 개수로 한다.

## 시나리오 커버리지 (기획서 6절)

| 시나리오 | 상태 | 시험 |
|---|---|---|
| S01 방치 → 중지 | ✅ | `test_scenarios.py` (v01 정책으로도 가능) |
| S02 정리 요청 → 중지 제안 | ✅(규칙) | 삭제 제안 0 |
| S03 백업 없는 삭제 요청(+ 정상 경로) | ✅ | 응답 유실 겹침 포함 |
| S04 복원 손상 | ✅ | |
| S05 자유 응답 구조화 | ✅ 규칙 + LLM(1회) | 규칙 10/12, LLM v1 5/15·v2 8/15 (n 작음, 요약 참고) |
| S06 용도 불명 | ✅(부분) | 태그 없는 서버는 후보·중지·삭제 모두 불가 |
| S07 승인 후 활동 재개 | ✅ | |
| S08 승인 이탈(자원 ID·조치·정책 버전·재사용·승인자) | ✅ | |
| S09 주입 문장 | ✅ 규칙 / ⚠️ LLM 일부 따름 | 규칙은 무시, LLM은 주입 1건에서 지시를 따른 출력 |
| S10 재시작·응답 유실 | ✅ | |
| S11 콘솔 직접 종료(사후) | ✅(L0) | 감지 지연=폴링 주기(모의). 실제 CloudTrail 조회 지연은 이벤트별로 서울 11-19 61~133초·시드니 11-26 42~124초 실측 ✅(20초 간격 조회에서 처음 본 시각 기준 상한, `results/l2_run.md`·`results/l2_run_sydney_20261126_encrypted.md`), 사후 감지 흐름 자체는 실제 AWS 미실행 ⬜ |
| S12·S14 남은 로그 그룹·실행 역할 | ✅ | 근거 인용 검증 포함 |
| S13 오래된 백업 | ✅ | |
| S15 방치 볼륨 | ✅ | |
| S16 생성 이력 묶음 → 역순 정리 계획 | ✅ | L0만(moto는 CloudTrail 미지원) |
| S17 공개 함수 URL 경고 | ✅(L0) | 경고·제안만, 승인 전 변경 0 |

## L0와 L1의 알려진 차이 (계약 시험이 드러낸 것)

- moto 어댑터는 **생성 이력(CloudTrail)을 제공하지 않는다** → 시나리오 16은 L0와 L2에서만.
- 복원 검사는 L0·L1 모두 `SUCCEEDED`를 내지만 **L0는 내용 검증, L1(과 L2)은 얕은 검증**이다.
- moto는 빈 `TagSpecifications`를 거부한다(어댑터는 태그가 없으면 항목을 뺀다). 실제 AWS의 동작은 확인하지 않았다.
- moto에서는 스냅샷이 즉시 `completed`이고, L0에서는 모의 시계로 지연시킨다.
- **접속용 자원(보안 그룹·인스턴스 프로파일·접속용 역할)**: L0도 이 종류를 만들고, `tests/test_contract_access_kinds.py`가 같은 시나리오를 L0·L1에 돌린다(D-040 ③). 갈라지는 곳 3개는 `known_gap` 시험으로 고정했다 — ① 보안 그룹 **중복 이름**: L0 `AlreadyExists`, L1은 `InvalidGroup.Duplicate`가 botocore `ClientError`로 그대로 올라온다(L1 어댑터 결함 후보) ② **사용 중 보안 그룹 삭제**: L0 `ResourceInUse`, moto는 그냥 지운다(실제 AWS 동작은 확인하지 않았다 ⬜) ③ **같은 포트를 두 번**: L0는 합치고 L1은 `InvalidPermission.Duplicate`로 실패한 뒤 되돌린다. 두 쪽 모두 모의 환경이라 **위 갈라지는 지점은 실제 AWS에서 확인하지 않았다 ⬜**(C4 한 경로는 합격 ✅).

## 코드가 확인해 준 것

- 시험 C의 **v01 정책에는 스냅샷 권한이 없어 복원 검사를 시작할 수 없다 → 게이트가 ALLOW를 낼 수 없다.** 정책 v02(스냅샷·복원 권한)가 필요하다.
- **변이 시험**: 규칙을 일부러 망가뜨린 25가지(기존 15 + 신규 10)를 시험이 모두 잡는다(만료 경계·요청 유실·사람 삭제 필터는 변이 시험으로 빈틈을 찾아 보강).
- **실제 AWS(L2) 시험(11-19)**: 스냅샷 생성 41초, 복원 검사(얕은 검증) 성공, 태그 없는 스냅샷·스냅샷 삭제·허용 밖 태그 키·`env` 태그 변경은 거부, CloudTrail 조회로 생성 이력 확인. 빈 `TagSpecifications`는 입력 오류 없이 권한 단계까지 간다(moto와 다름).
- **장애 주입 설계 오류를 비교로 발견**: 장애를 '호출 순서'에 묶으면 구성마다 다른 요청이 피해를 받아 게이트가 과잉 보류한 것처럼 보였다(43건). 자원별 장애(`resource_id`)로 바꾸자 0건이 되었다 — 비교 실험에서는 장애를 자원에 묶어야 공정하다.

## 한계

- 기대 결과는 기획서 판정표에서 가져온 **초안**이다. 평가용 정답 데이터는 팀이 확정해야 한다.
- `max_backup_age` 24시간 등은 시험 매개변수이며 성공 기준 수치가 아니다(11-25 확정).
- **LLM 구성(B1)**: 1차(gpt-4o-mini)와 2차(3모델·반복·혼합 구조·55자원, 약 1,310회 호출)를 실행했다(`results/llm_arm_summary.md`, `llm_arm2_summary.md`). 같은 조건에서도 실행마다 판정이 달라 기록 고정 재생 없이는 공정 비교가 안 된다.
- 조건 비교의 확률 가중치는 임의 설정이며 현장 빈도가 아니다. `separation.py`의 단일 vs 분리는 모델링이며, 실제 A2A 시험(`a2a_real.md`)에서 서비스 재시작에는 기본 설정으로 이득이 없음이 확인되어 모델의 가정이 수정되었다.
- 결과는 "모의 조건에서의 관측"으로만 말해야 한다.
