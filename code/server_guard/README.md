# server_guard — 측정 환경(L0 FakeCloud · L1 moto)과 삭제 게이트

[운영 화면의 계획 선택 계약](OPS_SELECTION.md)

기획서 [7-1 측정 환경 설계 · 7-2 삭제 실행 범위(B안)](../../docs/00_project-overview/비운영자-기획-v01-20261119.md)를 코드로 옮긴 **시험 장치**다.

[로그인 시 정리 보류 계약](CLEANUP_HOLD.md)
**자동 시험(`pytest`)은 실제 AWS를 호출하지 않는다**(자격증명 없음, 가짜 자격증명 + moto 안에서만 돈다). 실제 AWS를 호출하는 L2 스크립트(`l2_*.py`)는 소유자의 명시 승인(DEC-006) 뒤에 별도로 실행한다.

## 구성

| 파일 | 역할 |
|---|---|
| `clock.py` | 모의 시계(`SimClock`) — 수일을 즉시 흘리고 예약 작업(스냅샷 완료 등)을 시간순 실행 |
| `model.py` · `port.py` | 자원 모델 5종과 `CloudPort`(에이전트가 클라우드와 대화하는 유일한 통로). 로그 그룹의 가장 오래된 기록 읽기(`oldest_log_event` → `OldestLogEvent`)와 보존 기간 쓰기(`set_log_retention`) 포함 |
| `fake_cloud.py` | **L0** 메모리 자원 저장소(순수 상태 기계). 로그 스트림의 첫 기록 시각은 `add_log_stream`으로 넣는다 |
| `wrappers.py` | 권한(`Policy.v01()` = 시험 C 실측 정책, `Policy.sandbox()` = 모의 전용)과 장애 주입(응답 유실·반영 전 실패·요청 유실). 보존 기간 쓰기는 `allow_retention`이 있고 범위 안(`gate.in_scope`) 로그 그룹일 때만 |
| `boto3_cloud.py` | **L1** boto3 어댑터(시험은 moto 안에서만). 복원 검사는 L2와 같은 **얕은 검증** |
| `provision.py` | **시작 단계 템플릿**(11-24 시도, 팀 합의 ⬜): 규칙 인식 → 소유자·용도·만료 태그가 붙은 생성 계획 → 생성 게이트(삭제 게이트와 같은 승인 구조, **승인은 `plan_id`와 내용 지문 `plan_digest`에 묶임** — 지문 없는 생성 승인은 거부) → 만료 탐지 → 기존 정리 흐름. 구성: 인스턴스 유형·데이터 볼륨·IMDSv2·**공인 IP 끄기(명시)**·SSM 최신 이미지·기본 서브넷·보안 그룹 지정, 생성 후 값 재확인. 모의 환경(L0·moto)에서 시험했고, 실제 AWS 생성은 `l2_start_check`(C4, `deployer` → 이 생성 게이트 경유)로 소유자 개인 계정에서 한 경로만 확인했다 ✅(2026-11-30(월) 2차·12-01(화) 재실행). 다른 경로·팀 계정은 ⬜. 시험: `tests/test_provision.py` |
| `designer.py` | **② 구성 설계**(S0 3·4절, 팀 합의 ⬜): LLM이 제안한 설계서(JSON)를 **결정적 코드로 검사해 생성 계획으로 변환**(`design_to_plan`). 허용 값 밖(알 수 없는 필드·비밀번호 필드·다른 프로젝트·t3.micro 밖·디스크 30GB 초과·IMDSv2 아님·공개 접근·DB 엔진 불일치 등)은 고치지 않고 **사유 코드로 거부**. `access: ssm`이면 접속용 보안 그룹(인바운드 0개)·역할(SSM 정책 1개 고정)·프로파일은 **코드만 덧붙인다**(LLM은 못 씀). 설계서의 `reason`은 계획·승인 메시지에 넣지 않음. 게이트(`provision.py`)는 변환 결과를 같은 규칙으로 **다시** 검사(변조된 계획도 거부). DB·보안 그룹·프로파일은 어댑터(L0·L1)가 만들 수 있지만 **기본 `ProvisionPolicy()`는 여전히 이 종류를 허용하지 않는다**(`ProvisionPolicy(supported_kinds=DESIGN_KINDS)`로 열림, 실제 AWS는 C4 한 경로와 웹 실제 배포 모드의 서버·접속 자원 생성·되돌리기 4회(D-091 ③, CPC 기록 기준 — 다섯 번째 실행은 되돌리기 완료 기록 없음)만 확인 ✅·그 밖(DB 등)은 미확인 ⬜) |
| `pricing.py` · `unit_prices.csv` | 분석·설계 단계의 **예상 비용 계산**(D-121 ②의 단가표 × 시간). 계획의 자원 목록·리전·운영 일수 → 항목별 금액(서버·부트 디스크·데이터 디스크·공인 IPv4). 운영 기간 내내 24시간 켜 둔다고 가정하고, 단가가 없는 자원(DB·로그·함수)은 「계산 못 함」으로 남기고, 「확인 필요」가 남은 단가·출처 주소가 없는 단가·크기를 확인하지 못한 부트 디스크(서울 AWS)를 쓰면 금액은 내되 `complete`를 거짓으로 두며, 계획이 이미지를 직접 고른 서버의 부트 디스크는 「계산 못 함」이다. 클라우드·LLM 호출 없음. 설계 준비(`deployer.py`)가 설계서의 `ttl_days`(없으면 30일)로 시드니 단가를 계산해 승인 요청문(로컬 웹 화면 포함, 「예상 비용: 14.62 USD(…)」, 계산하지 못한 항목이 있으면 「계산된 항목 소계」와 빠진 항목 이름, `provision.py`는 문구만 받는다)과 `/api/design/prepare` 응답의 `estimate`에 싣는다. 승인 지문에는 들어가지 않고, 화면은 아직 연결하지 않음. 실제 청구 금액이 아니다. 시험 `tests/test_pricing.py`, `tests/test_cost_in_request.py` |
| `cost_compare.py` | **구성 비교와 예산 판정 계산**(D-121 ②·④, D-140). 같은 리전·일수의 견적 2~4개의 차이, 한도 대비 이내·도달·초과·미확정, 사용률·잔액·기간 말 예상액과 50·70·80·90% 단계를 낸다. 파일·클라우드·LLM을 쓰지 않고 **만들기 막기·중지 같은 조치를 하지 않는다**. 클라우드 비용을 확인하지 못했으면 80%·90% 조치 보류를 알린다. 아직 API·화면에서 부르지 않는다. 시험 `tests/test_cost_compare.py`. |
| `analyzer_rules.py` | **①-A 규칙 분석기**(시작 구현 S0 2·5절, 팀 합의 ⬜): 프로젝트 폴더를 파일 이름·내용으로 읽어 `ProjectProfile`(종류·런타임·프레임워크·진입점·포트·DB 필요 여부) 생성. `requirements.txt`·`package.json`·`pyproject.toml`·`Dockerfile`(`EXPOSE`)에서 규칙으로만 판단하고 모르면 `unknown`(추측 금지), `.env` 등 키 파일은 존재만 기록. LLM은 쓰지 않는다. 시험: `tests/test_analyzer_rules.py`. ①-C 평가(샘플 20개 `tests/data/projects/`, 정답 `tests/data/expected/`, 고정 시각은 `MANIFEST.md`): A1(필드 일치율 ≥90%) 실측 **개선 전 95.8%(115/120) → 개선 뒤 100%(120/120)**(그때의 정답 기준 — 팀 확정 정답으로 다시 잰 **현재 값은 114/120 = 95.0%이고 추측 채움 1건으로 A1의 「0건」 기준은 불합격**이다, D-093·예상 실패 2건)(D-062 규칙 개선 3단계, 단계별 측정은 `evidence/measurements/rule_analyzer_3stage_improvement.md`; ①-C는 개선할 빈틈을 찾는 데 쓴 세트라 조정에 사용했다), A2(모호 샘플 100% unknown) 실측 100% — `tests/test_analyzer_eval.py`. **지원·한계(2026-12-01(화) 측정, `evidence/measurements/rule_analyzer_generalization_20261201.md`)**: 측정 당시 인식하는 언어는 **Python·Node뿐**이었고 Java·Go·Ruby·PHP·.NET·Rust는 `unknown`이었다 — 그 뒤 **D-090(#225, 2026-12-04(금))으로 Java(Spring Boot: 빌드 파일 + `@SpringBootApplication` 클래스 정확히 1개)와 분석 루트 자체가 순수 Vite인 정적 프론트를 더했다**(Go·Ruby·PHP·.NET·Rust, 한 저장소 안 백엔드·프론트의 분리 인식은 그대로 범위 밖, 시험 `tests/test_analyzer_rules_scope.py`. **Java의 DB 엔진은 실행 범위 의존성 선언의 좌표가 드라이버와 정확히 같을 때만 인식한다** — D-095, 시험 `tests/test_analyzer_rules_java_db.py`). 종류가 웹 앱·함수가 아니면 Dockerfile `EXPOSE`도 읽지 않는다. `pyproject.toml`은 `requirements.txt` 줄 형식으로 읽어 PEP 621 목록(`"fastapi>=…",`)의 프레임워크·DB를 놓친다. 웹 앱 판정은 의존성 파일·진입 파일 이름에 더해 **서버를 띄우는 코드 근거**를 요구한다(D-132 — Python은 웹 프레임워크 `import`, 20KB 상한에서 잘린 파일은 근거 없음 · Node는 진입 파일의 `.listen(`·`createServer(` 호출 · Java는 실행 범위의 `spring-boot-starter-web`·`-webflux`). 근거가 없으면 `unknown`으로 두고 설계를 내지 않으므로 `package.json`+`index.js`만 있는 프로젝트도 `unknown`이다(이전에는 파일 이름만으로 판정해 데스크톱 앱·봇을 웹 앱으로 오판했다 — 실제 프로젝트 8개 중 2개). 위 120/120은 조정에 쓴 샘플 기준이다. |
| `build_run_mock.py` | **④ 빌드·실행 설정 도구의 모의 응답**(#417 PoC, 팀 합의 ⬜): 분석하지 않고 정해 둔 여섯 가지 응답(확정·후보·근거 부족·부분 실패·잠금 파일 근거·전체 실패)을 돌려준다. 도구를 부르는 쪽의 연결 시험용이며 필드 상태 이름·인자 이름·빌드 값은 임시다 |
| `agent_run_mock.py` | **공통 실행 함수의 모의 응답**(#417 PoC, 팀 합의 ⬜): 모델도 도구도 부르지 않고 정해 둔 상황 열다섯 가지를 돌려준다. 3안 취합을 먼저 만들기 위한 것이며 실행 함수는 아직 없다 |
| `start_command.py` | **④ 시작 명령 판정**(#417 PoC, 팀 합의 ⬜): 서비스 루트의 `Dockerfile` 마지막 단계(ENTRYPOINT·CMD)와 `package.json`의 `scripts.start`만 읽고 **명령은 실행하지 않는다**. 이어 쓴 줄(`\`)은 Docker처럼 공백을 끼우지 않고 그대로 붙이고, 그 사이의 빈 줄은 건너뛰며, 이어 쓴 채 파일이 끝난 명령도 읽는다. Docker의 `npm start`는 따라간 명령을 적는다. 두 근거가 다르면 후보로 남기고, 셸 연산자·환경변수·셸 스크립트·`prestart`가 있으면 확정하지 않는다. 링크·키 파일은 읽지 않고, 인자에 비밀값의 흔적이 있으면 명령을 내보내지 않는다(이름 없는 값은 알아보지 못한다). 확인용 사례와 정답 초안은 `tests/data/poc/` |
| `poc_fields.py` | #417 PoC가 함께 쓰는 판정 필드 이름 11개·상태 4개·필드 모양(값·후보·근거 줄·사유). 이름은 팀 합의 전 임시 |
| `poc_measure.py` | #417 PoC 측정: 경과 시간·CPU 시간(ms)·최대 메모리(MB). 못 잰 값은 `None`. 최대 메모리는 프로세스 최고값이라 사례마다 새 프로세스에서 잰다 |
| `entry_port.py` | **② 진입점·내부 포트 판정**(#417 PoC, 팀 합의 ⬜): ④의 시작 명령에서 진입점(`모듈:객체` 또는 파일 경로)과 포트를 읽는다. 포트는 명령 인자 → 직접 실행하는 파일 → Spring 설정 순서다. 환경변수 기본값은 후보, `EXPOSE`만 있거나 선언이 없으면 확정하지 않고 프레임워크 기본 포트를 추정하지 않는다. 기존 규칙 분석기에는 아직 연결하지 않았다 |
| `build_run.py` | **④ 빌드·실행 설정 도구의 실제 연결**(#417 PoC): 시작 명령은 `start_command`, 빌드 도구·빌드 명령은 주입한 함수가 판정한다(그 함수는 아직 없고 모양은 가정이다). 함수가 실패해도 시작 명령은 남기고 예외 문구·절대 경로는 내보내지 않는다(저장소 안 상대 경로의 `home` 같은 폴더 이름은 절대 경로로 보지 않는다. `packages/@workspace/home`처럼 `@`로 시작하는 폴더 이름 아래도 같다). 함수가 낸 필드 하나나 오류 목록의 모양이 틀리거나 그것을 읽는 도중 예외가 나면 그 필드(오류는 그 항목)만 실패로 두고 나머지 필드와 시작 명령은 남긴다 |
| `entry_port_tool.py` | **② 진입점·포트 도구**(#417 PoC, 팀 합의 ⬜): 인자는 서비스 루트 하나이고, 시작 명령은 도구 안에서 `start_command`로 판정해 `entry_port`에 넘긴다. 도구 이름은 `analyze_entry_port`다 |
| `poc_role_prompts.py` | **3안의 ②·④ 역할 지시문**(#417 PoC, 팀 합의 ⬜): 역할별 담당 필드·도구와 상태 기준을 적은 글이다. 실행 함수가 아직 없어 모델에 보낸 적은 없다 |
| `poc_runner.py` | **#417 PoC의 0안(규칙)·1안(규칙 + LLM 1회) 실행기**: 1안은 규칙이 확정하지 못한 필드만 묻고, 근거가 보낸 파일의 실제 줄이 아니면 버린다. 파일은 키 파일을 빼고 비밀값을 가려 보낸다. 시험은 가짜 LLM만 쓴다 — 실제 호출은 아직 0회이며 작업별 예산 승인(D-032) 뒤에만 한다. `version`·`env_names`·`db_candidates`·빌드 필드는 연결할 함수가 없어 미확인이다. 0안은 서버 여부·언어·버전·프레임워크를 판정할 함수를 끼울 자리(`inspect_stack`)가 있고, 끼우면 그 결과만 쓴다(참·거짓과 버전 문자열 모양만 검사). 결과 형식은 확정 전 |
| `poc_scoring.py` | #417 PoC 필드 채점: 정확·오확정·누락·올바른 보류(집합 필드는 tp·fp·fn). 정답이 미확인일 때 후보를 내면 `needs_review`로 사람이 보고, 「해당 없음」을 내면 오확정이다 |
| `poc_db_scoring.py` | #417 PoC `db_candidates` 채점([#486](https://github.com/jh3779/cpc/issues/486)): 이름을 찾았는지(후보·확정 모두 센 tp·fp·fn)와 확정했는지(판정)를 따로 본다. `score_record`가 이 필드에 기본으로 쓴다 |
| `poc_collect.py` | #417 PoC 결과 취합(C-10): 결과 JSON을 모아 빠짐·겹침·형식·비교 조건을 알리고, 정답으로 채점해 `scores.json`과 비교표·변화표(`report.md`)를 만든다. 원본은 고치지 않는다. `PYTHONPATH=src python -m server_guard.poc_collect --runs <결과 폴더> --answers tests/data/poc/answers --out <새 폴더>` |
| `deployer.py` | **③ 설계 기반 배포**(S0 1절 ③, 팀 합의 ⬜): `prepare_deployment`(설계서 검사·변환 → 계획 + 내용 지문 + 쉬운 말 승인 요청문, LLM의 `reason`은 **감사 기록에만**) → `make_approval`(지문을 담은 생성 승인) → `run_deployment`(게이트가 승인·지문·규칙을 다시 검사하고 만든 뒤 값 재확인). 접속 자원 → 서버 → DB 순으로 만들고, 중간에 실패하면 만든 자원에는 태그·만료일이 붙어 있어 찾을 수 있다. 다만 설계로 만든 자원의 「만료 → 정리 흐름」(S0 C3)은 **아직 끊겨 있다 ⬜** — 단계별로: ① **탐지**: 만료 탐지(`provision_expiry.find_expired`)는 어댑터 기본 조회와 DB만 따로 읽는데, 실제 AWS 어댑터의 기본 조회는 보안 그룹·인스턴스 프로파일·함수를 읽지 않아(`_ON_REQUEST_ONLY`, `boto3_cloud.py:334`) 이 종류는 만료돼도 후보에 오르지 않는다. ② **삭제 게이트**: 올라오더라도 함수는 `kind_not_supported`로 거부한다(`gate.py:231`). **보안 그룹은 지원한다**(D-101 ④ 1/4 — 쓰는 곳이 있거나 읽지 못하면 보류, 모의·moto ✅, 실제 AWS ⬜, `gate.py:184-193`). **인스턴스 프로파일도 지원한다**(D-101 ④ 2/4 — 붙은 서버가 있거나 서버 목록을 읽지 못하거나 다른 리전의 서버를 배제하지 못하면 보류, 모의·moto ✅, 실제 AWS ⬜, `gate.py:194-205`). 현재 정리용 IAM 정책(v03~v05)은 프로파일 삭제 호출 자체를 막아 **실제 환경에서는 어느 쪽이든 삭제가 일어나지 않는다**. ③ **DB**: 따로 읽어 탐지는 되지만 DB 백업 검증기를 넘기지 않는 흐름에서는 같은 이유로 거부한다(`gate.py:224-228`). 실제 배포 모드의 「이번 배포 되돌리기」는 정리 흐름이 아니라 이 계획 태그의 자원만 따로 지운다(`l2_start_check.sweep_run`, D-091 ②). **생성 뒤 재확인**(`provision._post_check`)은 새 종류까지 확장: 보안 그룹 인바운드 0개·DB 비공개·암호화·단일 AZ·엔진·클래스·접속용 역할 정책/신뢰·프로파일 역할·IMDSv2를 읽어 계획과 다르면 `DEVIATION`(**이탈을 발견한 자원에서 생성을 멈춤**, 뒤 자원은 `not_created`로 기록), **어댑터가 속성을 노출하지 않으면 정상으로 보지 않고** `post_check_unavailable`로 기록. 새 종류 어댑터(L0·L1)가 생긴 뒤에도 이 파일의 시험은 속성 계약을 따르는 대역으로 돌고, 실제 어댑터(moto)로 같은 설계를 끝까지 돌리는 시험은 `tests/test_boto3_access_resources.py`·`tests/test_contract_access_kinds.py`에 있다 |
| `boto3_cloud.py` 접속용 자원 확장 | **접속용 자원(보안 그룹 인바운드 0·아웃바운드 443, EC2용 역할+SSM 정책 1개+권한 경계, 인스턴스 프로파일)과 서버에 붙이기**(S0 3·9절, 팀 합의 ⬜). 새 종류는 기본 전체 조회에 넣지 않고 요청 시에만 읽는다. moto 시험(`tests/test_boto3_access_resources.py`)과, 실제 AWS에서는 **C4 한 경로(소유자 개인 계정·시드니, 11-30 2차 실행(정리 이전 코드)과 12-01 정리 이후 코드(후보 `2122b77`) 재실행 모두 합격 ✅)만 확인했고 같은 코드의 반복 실행·다른 리전·DB·팀 계정은 확인하지 않았다 ⬜** |
| `l2_start_check.py` | **시작 시험 C4 실행기**(S0 6절): 설계→승인→생성→재확인→SSM 세션 1회→인바운드 0 재확인→정리, **시작용 역할·별도 승인 표시**(`aws_session`)로만 실행. `--dry-run` 리허설. **실제 AWS(소유자 개인 계정, 시드니): 1차 22:20 KST 합격 아님 ❌(결함 2건 확인) → 수정 뒤 **2차 2026-11-30(월) 23:00 KST 합격 ✅**(생성 재확인 이탈 0·인바운드 0·아웃바운드 443만·SSM Online 10.5초·**세션 시작 API 성공**·정리 뒤 남은 자원 0) — [2차 결과](results/l2_start_ap-southeast-2_run2_pass_20261130.md)·[1차 결과](results/l2_start_ap-southeast-2_run1_failed.md)·[재실행 결과](results/l2_start_ap-southeast-2.md): 12-01(화) 정리 이후 코드(후보 `2122b77` = #139 7커밋 + 최적화 3커밋)로 개인 계정에서 **재실행해 합격 ✅**(정책 검증 147/147 · 생성 CREATED · 재확인 이탈 0 · 인바운드 0 · 443만 · SSM Online 10.5초 · 세션 시작 API 성공 · 정리 뒤 남은 자원 0, 소유자 콘솔 확인은 보고만 봄 ⚠️) — #139 머리 단독 실행·터미널 입출력·반복·다른 리전은 ⬜. 터미널 입출력은 미확인(플러그인 없음) ⬜, 각 1회 실행이라 반복·다른 리전은 미확인 ⬜**, 절차는 [시작 시험 실행 가이드](../../docs/05_execution/guides/시작-시험-실행-가이드-20261127.md) |
| `l2_start_policy_check.py` · `start_policy_cases.py` | **시작용 IAM 정책 검증(S0 B7)**: 사례표를 로컬 판정기(오프라인)와 실제 AWS 정책 시뮬레이터(읽기 전용, 합격 판정)로 대조. 정책은 `docs/02_technical-design/policies/IAM정책-시작용-v02.json` |
| `l2_compare.py` | **도구 비교 시험 하네스(D-081, 실제 AWS 실행 ✅ 네 단계 실행(`backup_restore` 2회, 나머지 1회 — `explorer`는 측정 결함을 고쳐 다시 잰 값) — 소유자 개인 계정 시드니 2026-12-03(목), 결과는 계획 문서 9절, 실행 보고서 정제본 `evidence/measurements/tool-compare-20261203/`(#205) — 「AWS 도구보다 빠르다·낫다」로 말하지 않음, 청구액 ⬜. 팀 계정 추가 실측 ✅ 2026-12-03(목) 20:32~21:09(시작 5/5 사용, 정상·복원 대기 중 중단·시간 상한, 결과는 계획 10-5, 정제 기록 `evidence/measurements/tool-compare-team-20261203/`), 시험 뒤 정리 ⬜ — D-086 초안, `--account team`)**: Resource Explorer·CloudFormation 삭제·AWS Backup 복원·CloudWatch 알람 중지를 우리 구현과 **같은 시나리오·같은 지표**로 잰다. 기본은 드라이런(계획·예상 비용만 출력), 실제 실행은 소유자가 `--approve`·MFA·단계별 y/N으로 직접 한다. **비교용 역할(`sg-compare-test`)·별도 승인 표시**(`aws_session`)로만 실행하고 단계가 선언한 API 호출만 허용한다(`ActionGuard`). 정책 `IAM정책-비교시험-v01.json`·설정 스택 `CFN템플릿-비교시험-v01.json`, 계획 [도구 비교 시험 계획](../../docs/06_qa-release/도구-비교-시험-계획-20261203.md). 시험은 `tests/` 아래 l2_compare·compare_policy·aws_session_compare 3개 파일(AWS 호출 없음). **템플릿**: 개인 계정은 `CFN템플릿-비교시험-v01.json`, 팀(공유) 계정은 `CFN템플릿-비교시험-팀-v01.json` — **팀 계정에 개인용 템플릿을 쓰지 않는다**(태그 조건 없는 복구 지점 삭제·인덱스 삭제 권한이 열린다). 팀 실행은 승인 파일과 실행 원장(시작 5회 상한, AWS 호출은 보내기 전에 한 줄씩 기록)이 필요하다(계획 10절) |
| `backup.py` · `gate.py` | 백업 검증기와 **삭제 게이트**(7-2절 판정표, 승인 바인딩 포함) |
| `org_read_guard.py` | 기관 조회 전후의 회원·연결 세대와 읽기 세션을 대조하는 함수. 실제 연결과 권한 원본은 별도 |
| `org_access.py` | 기관 소속·연결 세대를 대조하는 읽기 조회 라우트(`org_read_guard`·`admin_recovery` 연결)와 임시 SQLite 원본. `SERVER_GUARD_ORG_DB`가 있고 로그인을 켠 engine 모드일 때만 |
| `org_registration.py` | **기관 AWS 계정 연결의 등록 흐름**(WBS 1.1.2, D-137 ①·⑥): 연결마다 External ID를 발급하고, 관리자가 넣은 역할 ARN 셋이 `org_aws.check_connection`을 통과했을 때만 그 계정을 그 기관에 묶는다. 통과 전에는 계정 번호를 저장하지 않아 남의 계정을 선점할 수 없다. 이미 묶인 계정은 다른 연결로 등록할 수 없고, 끊은 연결은 쓸 수 없으며(끊기 직전에 마지막 연결 확인을 통과한 점검은 읽기 역할을 요청할 수 있고, 이미 받은 임시 자격은 만료될 때까지 남는다) 다시 열면 External ID를 새로 발급한다. 태그 접두어는 기관마다 하나로 고정하고, 계정이 묶인 적 없는 등록 대기는 기관마다 하나만 둔다. 저장은 메모리 구현만 있고, 웹 경로는 `org_registration_api.py`다(서버에는 아직 붙이지 않았다). 요청한 사람이 그 기관 관리자인지는 부르는 쪽이 확인한다. 시험은 `tests/test_org_registration.py`(실제 AWS 호출 0회) |
| `org_registration_api.py` | **기관 AWS 계정 연결의 등록 API**(WBS 1.1.2, D-137 ①): `org_registration`의 흐름을 `/api/org/{기관}/aws-connections` 아래 경로 7개(목록·발급·조회·템플릿·등록·끊기·다시 열기)로 연다. **서버에는 아직 붙이지 않았다** — 연결 저장(`cloud_accounts`)과 「이 사람이 이 기관의 담당인가」를 주는 쪽이 생기면 `build_router`에 넘긴다. 저장소를 읽고 쓸 때마다 로그인과 담당 여부를 다시 확인해, 점검하는 사이에 권한이 회수되면 저장하지 않는다. 담당이 아닌 기관·없는 연결·다른 기관의 연결은 같은 404다. External ID는 등록을 기다리는 연결에만 보인다 |
| `ownership.py` | **삭제 게이트의 소유자 대조 정책**(WBS 3.3, 모의까지): `gate.evaluate_delete(..., ownership=OwnershipPolicy(...))`가 승인·범위·태그 지문 검사 뒤에 부른다. 다른 계정이면서 두 팀이 모두 확인되고 서로 다르면 거부(`owner_mismatch`), 팀을 모르면 보류(`owner_team_unknown`), 요청자·만든 사람을 모르거나 기록을 읽지 못해도 보류. `owner_of`는 계획을 만든 사람을 돌려준다(지금 `plan_owners`는 로그인 계정만 기록하고 만들 당시의 팀 저장·조회는 호출자 연결과 함께 구현 ⬜). 자원을 가진 사람(A)이 다르면 그 필드도 나중에 더한다 ⬜. **넘기지 않으면 검사하지 않고(기본 꺼짐) 요청자 신원을 채워 넘기는 호출자 연결은 아직 없다** ⬜ |
| `stop_proof.py` | **서버의 백업이 멈춘 뒤에 뜬 것인지 증명**(D-099 ④): CPC가 스냅샷을 뜨기 직전에 붙인 태그(원본 서버·마지막 기동 시각)와 마지막 기동 뒤의 `StopInstances` 기록(CloudTrail)을 **둘 다** 요구한다. 읽지 못하면 보류. 서버 안에서 끈 경우·90일보다 오래전에 멈춘 서버는 기록이 없어 보류되고, 실제 AWS의 현재 정리 정책은 증명 태그와 서버 삭제를 허용하지 않는다(새 정책 필요, 실제 AWS ⬜) |
| `recovery_barrier.py` | 외부 원장과 복구 세대 대조 전 실행 차단. 운영 DB 연결 전 |
| `recovery_store.py` | 복구 세대와 자원 묶음 선점 트랜잭션. 시험용 스키마와 운영 이전은 분리 |
| `engine_evidence.py` | engine 전용 원본 기준 원장. 스냅샷 생성 전 원본과 복원 근거를 계획·서버 실행별로 연결 |
| `engine_state.py` | engine 모드의 선택형 영속 기록(감사·의도)과 `content` 복원 검사 연결(모의 포트). `SERVER_GUARD_WEB_STATE_DIR`·`SERVER_GUARD_WEB_RESTORE_CHECK` 설정이 있을 때만 |
| `shared_claims.py` | 웹 정리 삭제 호출 앞의 공용 선점(`recovery_store` 연결), 처리 중 표, 복구 전환 명령. `SERVER_GUARD_CLAIM_*` 설정이 있을 때만 |
| `db.py` | SQLite·MySQL 공용 데이터 접근 층(D-131 ①): 트랜잭션, 중복 거절 구분, 빈 DB에 `schema/` 표 만들기. 주소 형식은 `shared_claims`와 같다. 아직 서비스에 연결한 기능은 없다 |
| `db_migrate.py` | 기존 SQLite의 웹 서버 표, 기관·회원 표, 알림 전달 기록을 공용 DB로 옮기는 명령(D-131 ④⑤, D-144 ⑦). 세션은 옮기지 않고, 남긴 것을 보고한다. 옮긴 알림 원본은 쓰기를 막고, 이미 막힌 원본의 이전은 거절한다. 명령이 복사 중에 죽었거나 「알림 원본은 막힌 채」라고 알리면 **새 DB에 자료가 없는 것을 확인한 뒤에만** 원본에서 `moved_notification_delivery_*`·`moved_notification_review_*` 트리거 6개를 `DROP TRIGGER`로 지우고, 빈 DB를 새로 준비해 다시 실행한다 |
| `discord_delivery_shared.py` | 알림 전달 기록을 공용 DB `bot_deliveries`에 두는 저장소와 알림 키 규칙. `discord_notifications`의 저장소와 같은 동작. 만료 응답 코드가 아직 옛 표를 읽어 서비스에는 연결하지 않음 |
| `resource_registry.py` | 클라우드 자원을 공용 DB `resources`에 한 번 등록하고 번호를 돌려준다(D-144 ①). 담당은 `plan_owners`에서 읽고, 이미 있는 행은 비어 있던 계획·담당만 채운다. 아직 부르는 코드는 없다 |
| `safety_nets.py` | **삭제 안전망**(D-099 ⑤와 보호 존중): ⓪ **종료·중지·삭제 보호를 켠 자원은 보존**(`protection_hold` — 서버의 종료 보호·DB의 삭제 보호가 켜져 있거나 읽지 못하면 삭제 보류, 중지는 중지 보호가 켜진 것이 확인될 때만 거름, CPC는 보호를 켜지도 풀지도 않음) **삭제로 사라지는 볼륨의 안전망**: ① Recycle Bin이 **그 볼륨을 실제로 보관할 때만** 삭제 허용(규칙 종류 `EBS_VOLUME`·적용 중·리전/태그 범위·제외 태그가 볼륨과 맞아야 하고, 태그 수준은 모든 쌍이 맞을 때만, 값 없는 쌍·조회 실패는 보류) ② 백업을 뜬 뒤의 붙임·뗌 기록(`AttachVolume`·`DetachVolume`)이 있으면 보류 ③ 지운 뒤 남은 것 재검사(대상·함께 지워졌어야 할 볼륨·판정에 쓴 백업)를 감사 기록에 `clean`·`residual`·`unknown`으로 남긴다(삭제 결과는 바꾸지 않음). GCP 묶음은 끈다(AWS 개념) — 게이트뿐 아니라 파이프라인·LangGraph·MCP의 사전 보류도 같은 묶음(`profile`)을 따른다. 실제 AWS는 규칙 범위를 읽는 `rbin:GetRule`과 보호 설정을 읽는 `ec2:DescribeInstanceAttribute` 등 새 읽기 권한이 필요하고(CloudTrail 조회는 정리용 정책에 이미 있음) CloudTrail은 늦게 보일 수 있다(실제 AWS ⬜) |
| `executor.py` | 의도 기록·재조회·멱등 중지·스냅샷 중복 방지·재시작 복구(`resume`). **로그 그룹 보존 기간 설정**(`retention_denial`·`execute_set_retention`) — 「기록을 만드는 함수가 없고 6일보다 오래된 기록이 없을 때만 실행하는 설정 — 설정 뒤에는 지금 남은 기록도 생긴 지 7일이 지나면 지워지고 백업은 없음(되돌릴 수 없음)」: 승인 일치(같은 요청 ID 재사용은 `approval_reused`)·범위 안 로그 그룹·현재 보존 기간 없음·`/aws/lambda/<함수>`의 함수가 살아 있는 함수 목록에 없음·모든 기록이 6일(7일 − 하루 여유) 이내일 때만, 요청 ID를 의도 기록에 선점(실제 실행은 즉시 저장되는 `DurableIntentLog`)한 뒤 7일을 한 번 쓰고 다시 읽어 확인한다(읽기 실패·확인 못 함은 보류, 쓰기 재시도 없음, 감사·의도 기록은 필수 인자). 재시작 때 남은 보존 기간 의도는 `resume`이 값만 읽어 확정한다. 남는 위험: 확인 직후 같은 이름의 함수가 다시 생겨 과거 시각의 기록을 넣는 경합. 시험 `tests/test_log_retention.py`·`tests/test_boto3_log_retention.py` |
| `permit.py` | **허가 표**(1단계 PR 1-a, 팀 합의 ⬜ — 설계 `docs/02_technical-design/허가-표-1단계-상세설계-20261216.md`): ⑤(결정)이 발급하고 ⑥(실행)이 삭제 호출 직전에 **한 번만** 확정하는 표와 저장소. `Permit`(불변 값)·`PermitStore` 인터페이스·`MemoryPermitStore`·`DurablePermitStore`(파일 잠금 + 원자적 쓰기, 읽을 수 없는 파일은 멈춤). `confirm`이 한 잠금 안에서 상태·만료·같은 자원의 다른 표·세대 번호를 모두 확인하고, 허용 전이는 설계 3-5의 표가 전부다. `reconcile_action`은 재시작 복구 대조 규칙의 순수 판정 표. 일반 삭제는 `gate.decide_delete`에서 발급하고 `executor._execute_delete`에서 확정한다. 되돌리기 검토 표는 `rollback_targets_match`로 전체 선택과 계획 태그를 재확인하는 단계까지다. 직접 삭제를 새로 허용하지 않는다. `tests/test_permit_boundaries.py`에서 포트의 직접 참조와 허가 표 발급·확정 지점을 고정한다. 동적 호출 전체를 보장하지 않는다. 시험: `tests/test_permit_store.py`·`tests/test_permit_durable.py`·`tests/test_permit_reconcile.py`·`tests/test_permit_claim_gap.py` |
| `provider_profile.py` | 클라우드별 규칙 묶음(D-072): 역할을 쓰는 곳을 어디서 찾을지, 남은 로그 그룹의 이름 접두어. 기본 `AWS`(GCP 묶음은 `gcp_cloud.GCP`, 실행 시험용 — D-082), 게이트·탐지기는 묶음만 본다 |
| `scoped_budget.py` | 기관·회원·전체 원장 예약 및 SQLite 동시성 검사. 입력 원문 없이 논리 작업 키로 중복 전송을 차단. 자연어 기능(모델·원장 설정 포함)을 켠 서버에 `SERVER_GUARD_SCOPED_BUDGET_DIR`를 주면 `budget_wiring.py`가 연결한다(기본 꺼짐) |
| `budget_wiring.py` | `scoped_budget`을 자연어 호출 경로에 연결(담당자 파일은 감싸기만), 요청 식별값 중복 차단, 시작 때 정산. `SERVER_GUARD_SCOPED_BUDGET_DIR`가 있을 때만 |
| `detectors.py` | 규칙 기준선(B0): 방치 인스턴스·잔존 자원 탐지, **근거 인용 검증**, 역순 정리 계획. 로그 그룹 이름에서 함수 이름 읽기(`function_of_log_group` — 함수 이름 모양이 아니면 단정하지 않음)는 보존 기간 설정의 생산자 확인과 같이 쓴다 |
| `proposals.py` | 정리 요청→중지 제안(S02), 주입 문장을 데이터로만 취급(S09), 사람의 직접 삭제 사후 감지(S11), 공개 함수 URL 경고(S17) |
| `interpreters.py` | 자유 응답 구조화(S05): 규칙 해석기·재생형 LLM 슬롯·채점기·정답 초안 12문장 |
| `llm_arm.py` | **LLM 구성(B1)**: OpenAI 호출(표준 라이브러리, 사례별 예산과 역할 이름은 선택 인자)·S05·정리 판정·근거 인용 검증 → `results/llm_arm_summary.md` |
| `natural_language.py` · `natural_language_budget.py` · `natural_language_client.py` · `natural_language_schema.py` · `natural_language_experiment_comparison.py` · `natural_language_experiment_ledger.py` · `natural_language_experiment_scorer.py` · `natural_language_tuning.py` · `natural_language_tuning_cli.py` · `natural_language_tuning_sample.py` · `natural_language_final_eval.py` · `natural_language_final_eval_cli.py` | **자연어 분류 실험 실행기(#340·#342)**: 고정 문장·정답, 호출 예산·원장, 출력 분류 채점과 설정 비교를 담당한다. 조정 CLI의 `preflight`·`init-ledger`·`run`은 승인된 실험에만 사용한다. 최종 평가 CLI의 `preflight`·`start`는 실제 API를 부르지 않고, `run`만 확인 토큰·승인 메모·`OPENAI_API_KEY`를 갖춰 실행한다. 모의 전송 시험은 실제 API를 호출하지 않으며 제품 요청 경로와 연결하지 않는다. |
| `natural_language_service.py` | **자연어 시작 API 서비스**: 입력 길이(256자)·비용만 묻는 질문 거절, 기본 꺼짐과 이 컴퓨터(localhost)에서만 켜짐, 사용자별 분당 호출 제한과 동시 요청 막기, 하루 예산 예약을 거쳐 모델을 부르고, 거절·오류는 고정 안내(`unclear`)로 돌려준다. `POST /api/agent/interpret`가 쓰며 `SERVER_GUARD_NATURAL_LANGUAGE_ENABLED=1`과 `configure_natural_language` 호출이 있어야 켜진다. |
| `audit.py` · `manifest.py` | **감사 로그**(추가 전용 JSONL + 해시 체인, 비밀값 자동 가림)와 **복원 기준값**(파일 수·바이트·체크섬, 기준값 없으면 `SHALLOW_ONLY`) |
| `admin_recovery.py` | 관리자 교체·복구의 기관별 조회 사본과 검증된 신원 대조. 권한 부여와 원본 검증은 별도 |
| `secret_values.py` | **비밀값 모양의 단일 정의**(AWS 키·`sk-`·GitHub 토큰·Slack·Google·개인 키 블록) — 감사 로그·Discord 오류 문장·①-B LLM 전송 전 파일 내용 가림이 함께 쓴다(저장소 검사 `scripts/check_secrets.sh`와 같은 종류) |
| `reproposal.py` | **하네스 E 최소 구현**: 근거가 수집값과 어긋난 LLM 정리 제안만 코드가 만든 피드백으로 최대 2회 재제안, 끝내 어긋나면 `ask_owner`(`LLMProposer(max_reproposals=N)`, N은 0~2로 제한, **기본 2 = 켜짐(D-079)**, 0이면 끔, 권한 불변). 최초 응답의 구조 검사·중복 정규화는 꺼짐에서도 항상 실행 |
| `reproposal_measure.py` | 재제안 루프 켜짐·꺼짐 비교 측정(D-079): 데모 합성 세계에서 같은 최초 응답을 두 조건에 재사용해 차이를 재제안에만 귀속, 실제 호출 상한(`--max-calls`, 기본 40)과 정답 기준 판정(`judge`). 소유자 로컬 키로만 실행 — [측정 계획](../../docs/06_qa-release/재제안-루프-측정-계획-20261202.md) |
| `pipeline.py` · `demo.py` | **통합 흐름**: 수집 → 판정(규칙/LLM) → 백업·복원 검사 → 승인 채널 → 중지·삭제(게이트) → 감사 기록. `python -m server_guard.demo`로 11개 자원 시연 → `results/demo_run.md`. 보존 기간 설정 승인 요청은 `retention_request`(되돌릴 수 없음으로 표시, 되돌릴 수 있는 조치는 `REVERSIBLE_ACTIONS` = 중지·다시 시작) |
| `mcp_server.py` · `graph.py` | **MCP 서버**(승인 도구는 별도 승인자 서버에만)와 **LangGraph**(`interrupt()` 승인 대기·재시작 후 재개). `lg_cns` 환경에서 `tests/test_mcp_langgraph.py` 직접 실행 → `results/mcp_langgraph.md`. 실제 stdio 프로세스 연결은 `tests/test_mcp_stdio.py`(모의 L0, 아래 「MCP 클라이언트 연결」) |
| `discord_channel.py` · `dashboard.py` | **Discord 승인 채널**(반응 기반, 모의 전송기로만 시험)과 **읽기 전용 대시보드 HTML**(자원 이름·태그·설명·근거·승인자 등 외부에서 온 값에는 점선 밑줄 「외부 입력」 표지와 상단 안내문, B-6 초안 — 코드가 쓰는 상수와 똑같은 값은 표지하지 않음, #328) → `results/discord_dashboard.md`, `results/dashboard_demo.html` |
| `discord_buttons.py` | **Discord 2차 승인 버튼 누름 검사** (설계 #329 5-2절). 일회용 `custom_id`로 대기 표를 조회하고, 누를 때마다 로그인 허용·승인자·관리자 목록을 합친 뒤 별도의 현재 소속 명단으로 확인된 팀원만 인정해 권한·만료·상호작용 시각을 검사한다. 1인 프로젝트에서만 요청자 본인의 응답을 허용한다. 웹 로그인 권한이 없는 현직 팀장도 팀원 수에 든다(D-124). 명단은 CPC 계정 ID 기준이며 Discord 미연결 팀원도 센다. 누른 사람은 검증된 계정 연결로 확인하고 조회에 실패하면 거절한다. 통합 호출부는 등록과 버튼 클릭 전체를 연결 변경과 직렬화하고, 연결 변경을 반영하기 전에 이 계정의 기존 요청을 만료시킨다. 팀원이 둘 이상이고 요청자가 유일한 승인자면 요청자 아닌 관리자의 응답만 허용하며 `ClickResult.manager_decision`을 호출 측 감사 기록에 남긴다. 다른 관리자가 없으면 보류하고, 다른 팀원에게 승인 권한을 준 뒤 그 승인자의 응답을 받는다. 처음 받은 유효한 누름을 기록하고 응답에서 버튼을 제거한다. 대기 표는 기본으로 메모리에 두고, `database`에 경로를 주면 같은 POSIX 호스트의 SQLite 파일(권한 0600)에 두어 다시 열어도 유효 기간 안의 확정 응답을 읽으며 서로 다른 프로세스가 동시에 눌러도 확정은 하나뿐이다(동일 OS 계정을 신뢰하는 로컬·시험용 저장소이며, 운영 공유 DB는 D-123). Discord 연결·계정 확인·감사 저장은 호출 측에서 맡는다. 시험은 `tests/test_discord_buttons.py`. |
| `discord_watchdog.py` | S5 방치·확인 불가 알림 계획, 7일 재질문과 봇 임대의 로컬 모형. 방치 알림은 `creator_discord_id`를 받으면 그 사람만 멘션함. 실제 연결·전송·클라우드 실행은 별도 |
| `discord_repo_watch.py` · `discord_ops_notice.py` | 봇의 저장소 새 커밋 확인과 운영 변경 알림 전송(봇 설계 6-3절). 가짜 창구·가짜 GitHub·가짜 Discord로만 시험. 봇 상시 실행 프로세스, 채널 권한 계산, 서버 창구 연결은 ⬜ |
| `discord_account_link.py` | S4 계정 연결 모의 원장. 인증된 세션·재로그인 신원과 채널 확인을 주입하며 실제 OAuth·Discord·삭제 게이트는 연결하지 않음. `creator_discord_id(계정)`은 멘션할 Discord ID를 원장에서 읽어 하나로 정해질 때만 돌려줌(없거나 둘 이상이면 None) |
| `discord_responses.py` · `discord_bot_api.py` | 만료 연장·유지 응답과 실행 확정의 조건부 기록, 인증 범위를 주입하는 봇 창구(연결 DM 확인 `cpc:link:`만 받고 만료·방치 응답은 거절)의 오프라인 시험 구현. 운영 저장소·웹 앱·실제 Discord 연결은 별도 |
| `discord_interactions.py` | 서명을 검증한 Discord 응답만 만료·방치 알림 응답으로 적용하는 서비스 진입점의 오프라인 시험 구현. 서명 검증기는 주입한 모의이며 실제 검증·HTTP 수신은 별도 |
| `discord_expiry_execution.py` | **승인된** 만료 삭제 진입점(로컬 모의). 사람 `Approval`이 있어야만, 그리고 즉시 저장되는 감사 기록(`FileAuditLog`, 필수)과 함께 기존 삭제 게이트 `execute_delete`를 그대로 호출하고, 호출 직전에 만료 상태를 다시 확인해 바뀌었으면 `HELD`(`expiry_changed`, 클라우드 호출 0회)로 돌려준다. 공급자가 확정적으로 거부하면 만료 예약을 먼저 풀고 의도를 푼다(둘 사이에서 죽으면 의도가 「호출 표시 있음」으로 남아 새 승인만 막는다. 확정 거부 분기가 의도를 풀기 전에 공급자 요청 ID를 남기므로(#414) 사람이 `resolve_unknown_dispatch(..., evidence_kind="provider_call_failed")`로 닫을 수 있고, **요청 ID가 없거나 저장에 실패한 경우에만 막힌 채 남는다** — 호출자가 없는 모의 경로라 운영에서는 닿지 않는다). **응답이 없을 때의 자동 삭제(FR-36)는 아니며**(별도 허가·게이트가 필요하고 아직 없음), 운영에서 켜지 않는다 |
| `discord_notifications.py` | **Discord 만료 알림 전송과 전달 기록**. 전송기·채널 기록 조회기를 주입하고, SQLite에 전달 상태를 남겨 중복 전송을 방지하고 중단 뒤 기록을 복구. 서버가 기록한 만든 사람의 Discord 숫자 ID가 있으면 그 사람만 멘션하고(`allowed_mentions.users`), 없으면 멘션 없이 올림(D-120 ③) |
| `ops_status.py` | **운영 현황(읽기 전용, D-049)**: 범위 안 자원의 상태·마지막 활동(CPU)·방치 후보(기존 `detectors.py` 규칙 재사용)·만료일과 남은 일수를 한 번에 보여 주고, 조회가 실패하면 "없다"가 아니라 "확인하지 못했다"로 표시한다. 읽기만 하며 알림·비용 추정·Discord 봇은 없다. 어댑터가 태그를 읽지 않는 종류(실제 AWS 로그 그룹)는 "범위 밖"이 아니라 "확인하지 못함"으로 표시한다. 「먼저 볼 것(주의)」은 이 표시를 사유(만료 지남·만료 임박·방치 후보·확인하지 못함·보존 기간 미설정)별로 급한 순서로 묶어 건수와 함께 내보내며(`GET /api/ops/status`, 04 운영 화면), 읽지 못한 종류·판정은 「주의 없음」이 아니라 「확인하지 못함」이다 → `python -m server_guard.ops_status`(모의 환경), 대시보드 "운영 현황" 구역 |
| `a2a_extra.py` | A2A 추가: DB 저장소(sqlite)·지연·API 키·클라우드 쪽 복원 작업 → `results/a2a_extra.md` |
| `l2_demo.py` | **L2 실제 AWS**: 최소 권한 키로 시험 볼륨 1개의 통합 흐름(백업→복원 검사→승인→게이트→삭제), 허용 밖 호출 거부, CloudTrail 지연 → `results/l2_run.md`·`l2_t1.md`. **2026-12-06(일) 복원 검사 깊이 요구(D-067 ②) 뒤에는 실제 검사가 얕아 게이트가 삭제를 보류한다** — 마지막 정리 경로가 태그를 다시 확인해 시험 볼륨을 직접 지우고 실패로 끝난다(스냅샷은 남음, 실제 재실행 ⬜). 결과 파일은 그 전의 실행이다 |
| `l2_run_all.py` | **L2 실행기**: MFA 코드를 **한 번만** 입력하고 읽기 점검 → 정책 23건 → 통합 흐름(선택: 잔존물·방치)을 한 세션으로 이어서 실행. 승인 표시 없으면 코드를 묻기 전에 중단, 실제 변경 시험 앞에서 y/N 확인, 실패하면 이후 중단. 설정·사용법은 [L2 실행기 설정 가이드](../../docs/05_execution/guides/L2-실행기-설정-가이드-20261126.md). 시험 `tests/test_l2_run_all.py`(AWS 호출 없음) |
| `l2_policy_check.py` | **정책 23건 재구성(L2 T1)**: 정책의 리전별 판이 실제 AWS에서 허용 13·거부 10을 기대대로 하는지 확인(스냅샷 삭제는 DryRun, IAM 쓰기는 없는 이름 대상). 서울 11-19 원본 스크립트가 저장소에 없어 결과표를 보고 다시 구현했다. 시험 `tests/test_l2_policy_check.py`(AWS 호출 없음) → `results/l2_t1.md`(서울 11-19 원본 결과)·`results/l2_policy_check_sydney_20261126.md`(시드니 23/23) |
| `regions.py` | **승인한 리전 상수**(시드니 `ap-southeast-2`). `boto3`를 불러오지 않아 표준 라이브러리만으로 여는 로컬 웹(`webapp_flow`)과 API가 승인 리전을 알 수 있다. `aws_session.APPROVED_REGIONS`는 이 값을 다시 내보낸 같은 객체다. 시험 `tests/test_cost_in_request.py` |
| `aws_session.py` | **리전·세션 생성(실제 AWS 스크립트 공통)**: 리전 설정은 `SERVER_GUARD_REGION`(기본 서울)이지만 세션은 **시드니(`ap-southeast-2`)만** 연다. 목적별로 역할·승인 표시를 나눈다 — 정리(`sg-cleanup-test`·`SERVER_GUARD_ALLOW_REAL_AWS`), 시작(`sg-start-test`·`SERVER_GUARD_ALLOW_START_AWS`), 도구 비교(`sg-compare-test`·`SERVER_GUARD_ALLOW_COMPARE_AWS`, D-081). **MFA로 역할 맡기**(임시 자격 최대 1시간), 키·MFA 코드는 읽거나 저장하거나 출력하지 않음, 승인 표시·역할 이름·계정·리전이 어긋나면 **MFA 코드를 묻기 전에 중단**. **정리 세션은 저장소 밖 승인 팀 계정 번호 파일**(`~/.config/server-guard/approved_team_account_id` 또는 `SERVER_GUARD_APPROVED_TEAM_ACCOUNT_FILE`)과 설정 계정이 정확히 같아야 연다(D-084 ⑤′). 시험 `tests/test_aws_session.py`·`tests/test_aws_session_team_account.py`·`tests/test_aws_session_compare.py`(가짜 STS, AWS 호출 없음) |
| `org_aws.py` | **기관 AWS 계정 연결의 자격 층(WBS 1.1.2, D-137 — 기관 모드 먼저, 웹 연결 전)**: 기관 설정 템플릿(v03)이 만드는 연결 기록(같은 계정의 `<접두어>read·delete·tag` 역할 셋, 접두어·External ID는 템플릿 규칙, 아는 템플릿 버전)만 받는 `OrgCloudAccount`, 그 역할을 **External ID로 맡는** `assume_org_role`(MFA·장기 키 없음, 읽기는 세션 태그 없이·삭제·태그는 `provision-id`와 `<접두어>owner` 둘 다, 맡은 결과의 계정·역할 대조), 「한 기관의 요청은 그 기관의 연결로만 · 한 계정은 한 기관에만」을 지키는 저장 약속(`CloudAccountStore`, 메모리 구현만 — 공용 DB 쪽은 D-131), **읽기 역할만** 맡아 세 역할의 ARN·템플릿 버전 태그·신뢰 정책(브로커 하나·External ID 조건·세션 태그 두 키)을 대조하는 연결 점검 `check_connection`(브로커의 소스 신원 허용(v03)과 권한 정책도 — 인라인 정책은 템플릿의 그 하나·본문 일치, 관리형 정책 없음 · 점검 지역의 태그 키 충돌도 — 감시 키 6개가 붙었는데 `<접두어>owner`가 없거나 서비스가 그 기관에 발급한 owner ID가 아닌 자원이 있으면 사람 확인(첫 연결은 발급 목록이 비어 모두 충돌), 다 못 보면 미검증, D-117 ②). STS 클라이언트는 스스로 만들지 않고 주입받는다(브로커 신원 D-118 ② 전) |
| `org_connect.py` | **기관 연결 점검의 서비스 층**(WBS 1.1.2의 첫 조각, D-137): 그 기관의 연결 기록과 그 기관에 발급한 owner ID를 읽어 `org_aws.check_connection`을 부른다. 조회가 하나라도 실패하면 STS를 부르지 않고, 조회 실패를 「첫 연결」로 바꾸지 않는다. 사용자가 그 기관 소속인지는 부르는 쪽이 확인해야 한다. 저장 구현·웹 경로에는 아직 연결하지 않았고 실제 AWS 호출은 0회다 |
| `broker_sts.py` | **서비스 브로커 신원의 STS 클라이언트**(D-118 ②, IAM Roles Anywhere): 저장소 밖 설정 파일의 인증서·개인 키로 AWS 자격 도우미를 불러 임시 자격을 메모리에만 받고, 만료 15분 전부터 다시 받으며 그때 실패하면 멈춘다. 이 파일들은 서비스 사용자와 관리자만 바꿀 수 있는 폴더에 두고 심볼릭 링크 없는 경로로 적는다. 주변 AWS 자격으로 넘어가지 않고, 호출자가 설정한 브로커 역할이 아니면 클라이언트를 주지 않는다. `org_aws`의 `sts` 인자로 쓴다. 서버·실행기에는 아직 연결하지 않았다. 시험은 `tests/test_broker_sts.py`(실제 도우미·AWS 호출 0회) |
| `l2_org_check.py` | **기관 연결 점검 실행기**(읽기 전용): 저장소 밖 설정 파일(`org_check.example.json` 모양)과 브로커 프로파일로 `org_aws.check_connection`을 실제 AWS에 돌린다. 승인 표시(`SERVER_GUARD_ALLOW_ORG_CHECK`)·시드니 리전·따로 고정한 계정 번호·**따로 승인한 서비스 브로커 ARN(점검 계정 밖)**·호출자가 그 브로커 역할일 것 중 하나라도 어긋나면 역할을 맡지 않는다. 결과 파일은 첫 AWS 호출 전에 만든다. `--dry-run`은 AWS 호출 없이 설정만 검사. 준비 순서는 파일 머리글. 시험은 `tests/test_l2_org_check.py`. **실제 AWS 실행 ⬜** |
| `gcp_cloud.py` | **GCP 어댑터(L2, 실제 GCP 실행 시험용 — 「GCP 지원」 아님, D-082)**: `CloudPort`를 Compute Engine·IAM REST로 구현(인스턴스·디스크·스냅샷·서비스 계정). 승인 표시·프로젝트 정확 일치·`sg-` 가장 계정·서울 영역이 맞아야만 만들어지고(네트워크 전 거부), 바꾸는 호출은 `sg-` 이름에만, 리디렉션 미추적, 토큰은 gcloud 가장으로 메모리에만. 서비스 계정 사용처는 확인할 수 없는 서비스가 켜져 있으면 「모름」(보류). 가짜 전송 시험 `tests/test_gcp_cloud.py` |
| `gcp_live.py` | **GCP 실행 시험기**: `setup`(소유자 신원: API·시험 계정·맞춤 역할 3개, 삭제·중지·시작은 IAM 조건으로 `sg-` 이름에만) → `check`(읽기) → `run`(시나리오 11개 — 실제 GCP 11/11 ✅ 2026-12-03(목), D-082, 고치지 않은 게이트·실행기) → `teardown`(남은 `sg-` 0개 확인). 결과 파일에 프로젝트 ID·계정 없음. 오프라인 리허설 시험 `tests/test_gcp_live.py` |
| `ncp_cloud.py` | **지원 범위 밖 NCP 탐침**. 승인 표시·키·한국 리전을 확인한 뒤 서버·볼륨·스냅샷, Resource Manager 태그와 활동 이력을 조회한다. 키 소유자와 승인 계정을 대조할 수 없어 실제 쓰기는 꺼져 있다. 중지·시작·반납·태그 추가·스냅샷과 임시 볼륨의 생성·삭제는 대역으로만 시험한다. 복원 확인은 `shallow`까지만 관측해 기본 요구(`content`)에서 삭제는 `HOLD`다. [2026-12-22 실호출 기록](../../docs/06_qa-release/NCP-실행시험-기록-20261222.md)은 쓰기 비활성화 전의 결과다. 가짜 전송 시험 `tests/test_ncp_cloud.py`·`tests/test_ncp_signals.py`·`tests/test_ncp_snapshots.py`·`tests/test_ncp_restore.py` |
| `snapshot_journal.py` | NCP 모의 스냅샷에만 선택적으로 주입. 기본 메모리 기록은 재시작하면 사라지고, 같은 계정·리전에서 같은 SQLite 파일을 다시 열면 미확정 선점을 유지한다. 공급자가 명시적으로 거절한 요청은 같은 볼륨·같은 계획에서 같은 요청 ID로 다시 보낼 수 있다. **[알려진 한계]** 응답이 없던 요청을 대조하거나 푸는 기능은 없다. [시험 기록](../../docs/06_qa-release/NCP-실행시험-기록-20261222.md) |
| `ncp_live.py` | **NCP 읽기 전용 실호출 확인(`check`·`gate`, 탐침)**: `ncp_cloud.py`의 가정(서명 헤더·쪽 번호 0/1·`totalRows`·`blockStorageSize` 단위·오류 본문 모양·Resource Manager 상품/유형 이름·Cloud Activity Tracer의 이벤트 이름·시각 형식·보관 기간·자원 ID 필터 등)을 읽기 호출만으로 관측해 「확인/어긋남/관측 못 함」으로 적는다. 바꾸는 호출 없음, 승인 표시·키·`--approve`가 있어야 하고, 결과에는 필드 이름·건수·모양만 남기고 자원 이름·번호·계정은 쓰지 않는다. 반납 보호 오류 코드·스냅샷 만들기·시작 시각·반납 뒤 목록 부재·거절 응답 모양은 읽기로 볼 수 없어 「읽기 밖」으로 남기고, 종료 코드 0은 읽기 밖 항목이 없을 때만(늘 남으므로 최선은 4), 1=어긋남, 3=관측 못 함·중단, 2=가드다. 가짜 전송 시험 `tests/test_ncp_live.py` |
| `a2a_aws.py` | **A2A + 실제 AWS 복원 작업**: 작업 상태를 볼륨 태그에서 읽는 서비스, 재시작 비교 → `results/a2a_aws.md` (`lg_cns` 환경, boto3는 별도 경로) |
| `l2_resolve.py` | **결과 불명 삭제 의도(`UNKNOWN_CALL_OUTCOME`)를 사람이 확인한 뒤 닫는 전용 명령** — 의도 파일을 직접 고치지 않고 `executor.resolve_unknown_dispatch`를 불러 확인자·증거·기다린 시간(`--min-wait-minutes`, 기본값 없음)·감사 기록을 남긴다. 대상은 읽기 호출로만 다시 확인한다(실제 AWS 읽기는 소유자, 작업별 승인) |
| `l2_leftovers.py` · `l2_idle.py` | **L2 T3·T4**(남은 로그 그룹·역할 탐지·승인·게이트·보존 기간 설정 — 승인 뒤에는 제품 실행기 `executor.execute_set_retention`을 거치고, 의도·감사 기록은 즉시 저장되는 파일에 남기며 시작할 때 지난 실행의 의도를 먼저 확정한다)와 **T2**(방치 신호 → 승인 → 중지 → 되돌리기, 새 인스턴스 필요) → `results/l2_leftovers.md`(서울 11-19 ✅). T2(`l2_idle`)는 실제 AWS 미실행 ⬜(결과 파일 없음 — 정리용 v03은 보안 그룹을 읽지 못해 중지가 보류되므로 v03-r1 적용이 먼저다, [실제 환경 시험 절차](../../docs/06_qa-release/실제환경-시험-절차-20261203.md) S01) |
| `runner.py` | **조건 비교(B5)**: no_gate / approval_only / full_gate를 같은 시드·장애로 비교 → `results/mass_run.md` |
| `llm_arm2.py` | LLM 2차: 혼합 구조(날짜는 코드)·여러 모델 반복·55자원 판정 → `results/llm_arm2_summary.md` |
| `a2a_service.py` · `a2a_real.py` | **실제 A2A**(a2a-sdk 1.3.0, localhost) 단일 vs 분리 → `results/a2a_real.md` (`lg_cns` 환경에서 실행) |
| `provision_recognition.py` · `provision_plan.py` · `provision_intent.py` · `provision_audit_gap.py` · `provision_expiry.py` | **`provision.py`에서 분리한 부분**(2026-12-01(화) 구조 감사, 동작 불변): 규칙 인식(`Recognition`)·생성 요청·계획·결과 데이터 클래스·태그 규칙·**생성 의도 기록**(`CreateIntentLog`·`FileIntentLog`)·**감사 기록 불일치 탐지**(`audit_incomplete`·`audit_incomplete_detail`: 쓰기 전 기록은 있고 끝 기록이 없는 계획)·**만료 탐지와 정리 후보 제안**(`find_expired`·`ExpiryProposer`). `provision.py`가 같은 이름으로 다시 내보내므로 기존 `from server_guard.provision import …`는 그대로 동작한다. 게이트 평가·실행·복구는 시험이 `provision`의 이름을 바꿔치기 때문에 `provision.py`에 남겼다 |
| `extra_resources.py` | **추가 자원 확인 흐름**(D-101 ②, 모의): CPC가 만든 표시가 없는 `env=test` 자원의 태그를 다시 읽어 근거와 함께 보이고(`find_extra`), 승인자가 자원마다 정리·보존을 확인하며(`ExtraDecisions.confirm`, 지문에 묶임·감사 기록), **확인 전에는 삭제 후보로 올리지 않는 제안자**(`ExtraResourceProposer`). 확인은 삭제 승인이 아니다 — 후보는 승인·게이트를 그대로 거치고, 확인 때의 태그 지문은 승인을 거쳐 게이트가 지울 때 다시 대조한다. 기본 목록에 없는 종류(함수·보안 그룹·프로파일·DB 인스턴스·DB 스냅샷)는 종류별로 읽는다. **engine 모드의 웹 정리 세션·API(`GET·POST /api/cleanup/{plan_id}/extra`)에는 연결했고**(`web_backend.py`의 `CleanupBackend(extras=True)`, 시험 `test_extra_web_backend`·`test_api_extra`), 확인 화면·명령과 aws 모드 연결은 아직 없다(K-34) |
| `tag_keys.py` | **책임자 표시 태그의 이름 바꾸기 2단계(D-125)**: 새 이름 `responsible`을 읽고(없으면 옛 `owner`로 대체 읽기) 새 자원에 붙일 키를 정한다. 쓰기 스위치는 꺼져 있어 새 정책을 실제 AWS에 적용하기 전에는 옛 이름 그대로 쓴다. 다른 모듈을 가져오지 않는다 |
| `tag_digest.py` | 자원의 종류·ID·모든 태그 지문(D-101 ②). 다른 모듈을 가져오지 않는 공용 계산 — 삭제 게이트와 추가 자원 확인 흐름이 같은 값을 쓴다 |
| `expiry_day.py` | **만료일의 날짜 계산**: `expires` 태그는 한국 시간으로 그날 끝까지 유효하다(태그 2027-01-08 → 한국 시간 1월 9일 0시 만료). 계획 만들기·생성 게이트·만료 탐지·운영 현황·복원 확인용 임시 DB가 같은 계산을 쓴다. 시간대 없는 시각은 거부하고, 다른 모듈을 가져오지 않는다 |
| `restore_budget.py` · `block_integrity.py` · `boto3_ebs.py` · `boto3_block_check.py` | **복원 검사 2단계의 호출 예산과 `block_integrity` 검사기**(D-067 ②·D-100, 모의·단위 시험, 실제 AWS 호출 없음): 유료 호출(`ListSnapshotBlocks`·`GetSnapshotBlock`)마다 **영속 예약을 `fsync`한 뒤에만** 호출하는 원장(`FileBudgetLedger` — 검사 1회 64회·하루·계정·리전 1,000회, 재시도·결과 없는 예약도 셈)과, 블록 표본을 읽어 체크섬을 대조하는 검사기(`check_block_integrity` — 결과 깊이는 `block_integrity`이고 `content`를 주장하지 않음, 상한에 닿으면 `BUDGET_EXHAUSTED`로 보류). **`boto3_ebs.py`는 그 검사기의 실제 EBS direct API 읽기 어댑터**(호출 하나에 API 하나, 총 시도 1회, 모든 오류를 `CloudError`로 번역, 시험은 서비스 모델 대역·moto)이고, **`boto3_block_check.py`의 `enable_block_integrity(ledger, account)`를 켠 경우에만** 복원 검사 뒤에 이어진다(기본 꺼짐, 켜는 코드 경로는 아직 없음, 결과는 `block_integrity`까지만 주장)(설계: `docs/02_technical-design/복원-검사-2단계-설계-20261207.md`) |
| `content_check.py` · `content_check_mock.py` | **`content` 복원 검증기**(S4, D-100 ④, 모의·단위 시험, 실제 AWS 호출 없음 — 실제 어댑터 S5는 소유자 승인·비용 확인 뒤): 스냅샷을 격리 복원해 읽기 전용 임시 서버가 계산한 목록을 **백업 때 원본에서 저장한 기준 목록**과 대조한다. 임시 자원을 만들기 **전에** 의도를 남기고, 볼륨 복원·서버 실행마다 영속 예약(검사 1회 2호출·하루 5회, `FileContentLedger`)을 먼저 남기며, 15분 안에 결과가 없으면 실패, 성공·실패 모두 **태그로 다시 조회해** 임시 자원이 남았거나 확인하지 못하면 성공이 아니다. 중단 뒤에는 `recover_content_checks`가 의도·태그로 찾은 자원만 정리하고 새로 만들지 않는다. **기준 목록이 없으면 새 등급 `filesystem_readable`까지만 말하고 `content`로 부르지 않는다**(소유자 결정 ①) — 기본 요구 깊이에는 못 미쳐 삭제는 보류된다(설계: `docs/02_technical-design/복원-검사-2단계-설계-20261207.md`) |
| `approval_roles.py` | **삭제 2차 승인 역할 판정**(WBS 5.1, 모의·순수 함수 — Discord 버튼 검사와 역할 판정 공유, 실제 AWS 호출 없음): 요청자·승인자·관리자 명단(`Roster`)과 승인자의 Discord 연결 여부로 「승인·보류·거부」와 감사 표기(「본인 승인」·「관리자 결정」·「승인」)를 돌려준다(설계안 3-3절, D-119 ③④). 팀원이 한 명뿐일 때만 본인 승인이고, 둘 이상이면 요청자 본인의 승인은 거부, 요청자가 유일한 승인자이면 요청자가 아닌 관리자만 결정하며(없으면 보류), Discord를 연결하지 않았거나 읽지 못하면 보류한다. 문자열은 정규화하지 않는다 |
| `content_gate.py` | **`content` 검증기를 삭제 게이트에 꽂는 연결층**(WBS 3.1, 모의 포트까지 — 실제 AWS 호출 없음, 어댑터 S5는 소유자 승인 뒤): `BackupVerifier`와 같은 모양(`request`·`status`)이라 **`gate.py`는 바꾸지 않고**, `check_content` 결과를 건네 게이트의 규칙(성공만 통과, 상한 도달·모르는 상태·깊이 부족=보류)이 적용된다. **검증 실패·읽기 실패는 거부가 아니라 보류**로 건넨다(D-107 (3)①, 상태 `INCONCLUSIVE` — 이유는 남긴다). 스냅샷당 검사는 한 번만 돌고(다시 요청해도 통과 결과가 덮이지 않는다), 기준 목록은 스냅샷이 만들 때 기록한 값이다. 한 번 실패한 스냅샷은 같은 프로세스에서 다시 검사하지 않는다. 파이프라인은 상한 도달처럼 성공도 실패도 아닌 결과면 사람에게 승인을 묻지 않고 보류한다(`restore_pending`) — LangGraph 판도 같은 결과를 승인 전에 같은 코드로 보류한다(`graph.py`의 `_restore_unreadable` 분기, 시험 `tests/test_graph_restore_hold.py` — `langgraph`가 없는 환경에서는 건너뜀) |
| `boto3_common.py` · `boto3_compute.py` · `boto3_logs.py` · `boto3_access.py` · `boto3_db.py` | **`Boto3Cloud`를 자원 종류별 믹스인으로 나눈 부분**(동작 불변, 메서드 50개 본문 동일 확인): 공통 상수·태그(`common`), 인스턴스·볼륨·스냅샷·복원 검사(`compute`), 로그 그룹·함수·보존 기간 재확인용 스트림 읽기(`oldest_first_event`, 최대 `MAX_STREAM_PAGES`쪽)·보존 기간 쓰기(`logs`), 접속용 자원 — 보안 그룹·역할·인스턴스 프로파일(`access`), DB 인스턴스·스냅샷(`db`). 믹스인은 단독으로 쓰지 않고 `boto3_cloud.Boto3Cloud`가 합친다. `get`·`delete`·`create` 같은 여러 종류를 가로지르는 분기는 `boto3_cloud.py`에 남았다 |
| `analyzer_llm.py` · `analyzer.py` | **①-B 분석 보조**(S0 2·5절, 팀 합의 ⬜): `analyzer_llm`은 규칙이 모르는 필드만 골라 LLM에 보낼 **안전한 입력**(비밀 파일·링크·큰 파일 제외, 내용 속 비밀값 모양은 `<redacted>`로 가려 보냄)을 준비하고 제안을 받으며, `analyzer`는 제안을 **근거 줄로 검증해 규칙 결과에 병합**한다(규칙이 아는 값은 바꾸지 않음, 근거가 없거나 어긋나면 버림 — 근거는 보낸(가린) 내용과 대조하고 가린 자리에 걸친 근거도 버림). `analyzer_llm`은 LLM 호출기를 **주입받아** 부르고 두 모듈 모두 AWS를 호출하지 않는다 |
| `llm_prompts.py` | LLM 정리 판정의 **자원 사실표(`inventory_facts`)와 판정 프롬프트(`judgement_prompt`)** — 안전 핵심(`pipeline.LLMProposer`)과 측정 하네스(`llm_arm`·`llm_arm2`)가 같이 쓴다. 핵심이 실험 모듈을 거꾸로 import하던 것을 바로잡으려고 옮겼고 글자는 그대로다 |
| `webapp.py` · `webapp_flow.py` · `webapp_render.py` · `cleanup_demo.py` | **프로젝트 적용 화면(로컬 웹, 읽기 위주)** — `webapp`은 HTTP 서버·라우팅만, `webapp_flow`는 분석→설계서→계획→모의 실행 흐름(HTML 없음), `webapp_render`는 HTML 렌더링(분리 전 `webapp.<이름>`은 그대로 동작): `/`(폴더 분석 → 설계서 → 계획·승인 요청문·게이트 판정 → 모의 실행)·`/cleanup`(정리(모의) 결과)·`/start-template`(시작용 IAM 템플릿 안내·내려받기). `cleanup_demo`는 모의 환경에서 실제 정리 파이프라인을 돌려 결과를 구조로 돌려주고 화면은 그것만 읽는다. 실제 AWS를 부르지 않는다 |
| `api.py` | **프론트엔드(`frontend/`)용 JSON API**(FastAPI): `webapp.py`의 분석·설계·게이트 기능과 화면 API를 JSON으로 제공한다. `/api/analyze`·`/api/analyze/upload`·`/api/design/prepare`·`/api/design/start-template.json`은 모델을 부르지 않는다. `POST /api/agent/interpret`만 자연어 분류를 위해 설정이 유효하고 기본 비활성 기능을 켠 경우 OpenAI를 호출한다. 이 경로는 배포·삭제·운영 작업을 직접 실행하지 않는다. 배포·정리·운영 API는 `web_backend.py`를 따른다. |
| `web_backend.py` | **웹 배포·정리 화면의 실행 백엔드** — `SERVER_GUARD_WEB_BACKEND`로 서버 시작 때 고른다: `mock`(기본, 스텁 그대로 — 실제 AWS·게이트 미연결) · `engine`(가상 환경 `FakeCloud`에서 실제 게이트·지문 대조·정리 파이프라인) · `aws`(같은 엔진을 실제 AWS에서 — `aws_session`의 승인 표시·역할·MFA·계정·리전 가드, 배포는 재시작 복구 역할이 준비될 때까지 닫힘). 알 수 없는 값이면 서버가 시작하지 않는다. 배포 승인은 서버가 준비한 계획의 지문과 **전체가 같을 때만** 게이트로 간다. 정리 승인은 체크·백업 완료가 필요하고 승인할 때 화면에 보인 `env=test` 대상에만 적용되며, 「삭제 확인 완료」는 클라우드 재조회로만 정한다. aws 모드는 기록 폴더(`SERVER_GUARD_WEB_STATE_DIR`)의 감사·삭제 의도·백업 호출 의도 기록 파일 없이는 시작하지 않고(MFA 전에 확인), 과금 호출(스냅샷·복원 검사 임시 볼륨) 전에도 의도를 남기며(복원 검사 임시 볼륨에는 요청 태그(`cleanup-request-id`)를 달아 그 태그로만 우리 것을 찾고, 지우지 못한 것은 실제 ID로 추적해 지워질 때까지 닫지 않고, 24시간보다 오래된 스냅샷은 새로 만든다), 시작 때 남은 의도를 확정하고 확정 못 한 것이 있으면 새 실행을 막고, 정리용 정책 v03이 허용하는 조치(`env=test` 서버 중지·`purpose=restore-check` 볼륨 삭제)만 제안한다. aws 모드의 정리 세션도 승인 팀 계정 번호 파일이 설정 계정과 같아야 열린다(D-084 ⑤′, 아니면 MFA 전에 서버가 시작하지 않음). aws 모드는 실제 AWS에서 확인하지 않았다 ⬜(D-083). 위험 작업 요청은 화면이 직전에 다시 받은 서버 모드·인스턴스 ID를 함께 보내야 한다. 시험 `tests/test_web_backend.py`. 04 운영 화면은 `GET /api/ops/status`(읽기 전용, engine·aws만)로 `ops_status` 결과를 보이고, 조치(D-089)는 따로 받는다 — 같은 계획 세션의 정리 제안 중 중지 항목만 서버 하나씩 중지(정리와 같은 파이프라인, 정리 승인 상태와 따로, 뒤이은 정리 승인은 그 서버를 뺀다)·이 백엔드의 감사 기록이 마지막으로 실제 중지한 서버만 다시 시작(`executor.start_denial`, aws 모드는 기록 폴더의 감사 파일이 근거)·정리 제안 중 「함수를 지운 뒤 남은 로그 그룹」이면서 지금 보존 기간이 없는 것만 하나씩 보존 기간 설정(되돌릴 수 없음 — `Pipeline.run_retention` → `executor.execute_set_retention`, 의도는 정리 의도 기록에 남아 서버 시작 복구가 확정, engine 모드 시험 ✅·실제 AWS ⬜, aws 모드는 `v03_allows`가 열지 않아 대상이 보이지 않음)·모의 모드는 거절 — 팀 계정 연결 절차는 [가이드](../../docs/05_execution/guides/웹-aws-모드-팀계정-연결-가이드-20261203.md)(실제 AWS 실행 ⬜) |
| `web_history.py` | **웹 작업 기록(로컬 SQLite, 표준 라이브러리)** — `SERVER_GUARD_WEB_DB=<파일 경로>`를 주면 분석·설계·배포 승인·백업·정리 승인·정리 결과를 남기고, 서버를 다시 켜도 `GET /api/history`와 프로젝트 시작 화면에 보인다. **보여 주기용 기록이며 감사 로그나 상태 복원이 아니다**(승인·정리 판정은 읽지 않고, 다시 켜면 계획·가상 환경은 사라진다). 계정 번호·역할 ARN·분석한 폴더 경로·파일 원문은 저장하지 않는다. 경로를 줬는데 열지 못하면 서버를 시작하지 않고, 시작 뒤 쓰기 실패는 화면 동작을 막지 않고 알리며, 놓친 건수는 뒤 기록이 성공해도 서버를 다시 켤 때까지 남는다. 계획 ID처럼 보이는 값도 실제 날짜·시각 형식이 아니면 숫자를 가리고(형식이 맞아도 이름 부분의 12자리 숫자는 가린다), 같은 결과를 동시에 조회해도 한 줄만 남긴다. 설정이 없으면 저장하지 않는다. 시험 `tests/test_web_history.py` |
| `web_auth.py` | **웹 GitHub 로그인(D-088 초안, 기본 꺼짐)** — `SERVER_GUARD_WEB_AUTH=github`과 앱 Client ID·secret·허용 GitHub 숫자 ID(`SERVER_GUARD_ALLOWED_GITHUB_IDS`)·공개 주소(`SERVER_GUARD_WEB_PUBLIC_URL`)·`SERVER_GUARD_WEB_DB`가 모두 있어야 켜진다(하나라도 틀리면 서버를 시작하지 않는다). PKCE S256 검증값은 메모리에만 있으므로 로그인 시작과 콜백은 같은 프로세스에서 처리한다. 유휴 만료 기본값은 30분이며 `SERVER_GUARD_IDLE_SECONDS`(양의 정수 초, 절대 만료 이내)로 조정할 수 있다. 권한 변경 시 `revoke_user`를 호출하는 연동이 필요하다. state는 DB(해시·10분·1회용)와 쿠키 양쪽으로 대조하고, GitHub 토큰은 DB·파일에 쓰지 않고 서버 메모리에만 세션별로 두며(저장소 목록용, D-092 초안 — 로그아웃·세션 만료·서버 재시작 때 사라짐), 세션은 `HttpOnly` 쿠키·DB에는 해시만(12시간). 켜면 공개 경로(`/api/health`·`/api/auth/*`) 밖은 모두 세션이 필요하고, 계획·운영·정리·기록은 설계한 본인만 쓴다(남의 것과 없는 것은 같은 404). 서버 폴더 경로 분석은 닫히고, 실제 AWS 모드와 함께 켤 수 없다. 공개 주소는 브라우저 Origin과 같은 모양(스킴·호스트 소문자, 기본 포트 생략)으로 바꿔 그 Host·Origin 하나만 더 받고, 이 컴퓨터(127.0.0.1·localhost)가 아니면 https만 받는다. 화면은 같은 출처 `/api`로 부르고 개발 때는 Vite가 127.0.0.1:8000으로 넘긴다(화면은 `http://127.0.0.1:5173`으로만 연다). 실제 GitHub 로그인은 소유자가 본인 계정으로 로컬에서 들어가 봤다고 보고 ✅(2026-12-03(목) 23시대), 허용 밖 계정 거부는 실제 GitHub로 확인 ⬜. 시험 `tests/test_web_auth.py`(GitHub는 가짜). **화면**은 로그인을 켠 서버에서 로그인 화면을 먼저 보이고(`AuthGate`), 로그인 중에는 서버 경로 분석이 닫히므로 시작 화면에서 폴더를 끌어다 놓으면 설계 화면이 그 분석을 이어받는다 |
| `web_privacy.py` | 로그인 API 응답에는 캐시·프레임 차단 헤더와 서버 요청 ID를 붙인다. 진단에는 경로 템플릿과 상태만 사용한다. 공개 HTTPS는 설정한 호스트와 출처만 허용한다. 운영 프록시·오류 수집기와 별도 정적 화면의 CSP 검증은 남아 있다. |
| `web_limits.py` | 로그인 서버의 `SERVER_GUARD_WEB_LIMITS`는 `login`·`upload`·`github`·`approval` 네 항목의 JSON 객체다. 각 항목은 양의 정수 `requests`·`seconds`·`concurrent`·`body_bytes`를 받는다. 로그인 시작과 콜백에는 `login` 설정을 각각 독립적으로 적용한다. `upload`·`github`·`approval`은 로그인한 사용자마다 따로 세고, 로그인하지 않은 요청은 한 칸을 함께 쓴다(로그인 시작과 콜백은 사용자를 나누지 않고 각각 한 칸). 그래서 서버 전체의 상한은 사용자 수만큼 커진다. 횟수는 프로세스마다 따로 세고, `SERVER_GUARD_SESSION_GUARD_DB`를 함께 주면 같은 컴퓨터의 프로세스들이 한도를 함께 쓴다(`web_session_guard.py`). 미설정 시 꺼진다. 프록시도 본문 크기를 제한해야 한다. |
| `web_worker_guard.py` | 웹 작업자 사이의 요청 한도(회원마다 따로 센다)·회수 세대·주기 재인증 검사. SQLite 파일을 쓰며, 로그인을 켠 서버에 `SERVER_GUARD_SESSION_GUARD_DB`와 `SERVER_GUARD_WEB_LIMITS`를 주면 `web_session_guard.py`가 실제 앱에 연결한다(기본 꺼짐) |
| `web_session_guard.py` | `web_worker_guard`를 실제 ASGI 앱에 연결: 로그인 때 회수 세대 기록, 요청·전송 직전 대조, 작업 프로세스 공용 한도. `SERVER_GUARD_SESSION_GUARD_DB`가 있을 때만 |
| `web_deploy.py` | **웹 실제 배포 모드(`aws-start`, D-091 초안)의 승인 파일과 실행 원장** — 저장소 밖 `~/.config/server-guard/web_deploy_approval.json`(결정 D-091·설정 계정·승인자·시작 횟수 1~5)이 맞아야 서버가 시작하고, 같은 폴더의 `web_deploy_ledger.jsonl`이 배포 승인마다 **세션을 만들기 전에** 한 칸을 쓴다(세션을 못 만든 시작만 되돌림, 계정 번호는 쓰지 않음). `aws-start` 모드(`web_backend.py`)는 **시작용 역할**(`sg-start-test`, 계획 ID 세션 태그)로 C4에서 검증한 범위(서버 + SSM 접속용 보안 그룹·역할·프로파일)만 만들고, 승인 때 MFA를 한 번 받아(화면의 승인 카드에 넣은 코드를 그 세션을 만들 때 한 번 쓰고 버린다 — 파일·기록·응답에 남기지 않고 — 검증 오류(422)도 어느 엔드포인트든 입력값을 싣지 않는다 — 화면이 주지 않으면 서버 터미널이 묻는다) 그 세션(약 1시간)으로 운영 조회와 「이번 배포 되돌리기」(C4의 `sweep_run`, 이 계획 태그의 자원만)를 한다. 로그 그룹·DB는 시작용 권한(v03) 밖이라 제안·승인하지 않는다. 정리 화면은 이 모드에서 닫힌다(정리용 세션은 승인된 팀 계정에서만 열린다, D-084). **정리는 웹 서버가 맡지만 1시간 안 완료를 보장하지 않는다** — 50분 자동 되돌리기는 웹 서버 프로세스 안의 데몬 타이머(`web_backend.py`의 `_timer`)라 서버가 꺼지면(Ctrl-C 포함) 함께 사라지고, 다시 켜고 MFA를 넣어야 이어서 지운다(다시 켜는 시각에는 상한이 없다). 그 사이 보안 그룹·역할·프로파일은 남는다(서버(EC2)에는 아래의 자체 종료가 따로 있다). 2026-12-04(금) 21:06 실행은 CPC 기록상 되돌리기 완료가 없다(실행 기록 8절): 클라우드를 부르기 **전에** 「만드는 중」과 시작 시각을 기록 폴더의 `web_deploy_state.json`에 원자적으로 남기고(못 쓰면 시작하지 않음, 계정 번호 없이), 실행이 끝나면 만든 자원 ID·종류를 더한다(만든 뒤 기록을 못 쓰면 오류로 답하고 바로 지우기 시작하며 새 배포를 막는다). 시작 기록 뒤 50분이 되면 사람이 안 지웠어도 서버가 스스로 되돌리고, 다 지우지 못하면 2분마다 다시 시도한다(최대 30번). 만든 서버(EC2)는 켜진 뒤 50분에 **스스로 꺼지고 종료**되게 만들고 데이터 디스크도 함께 지워지게 한다(`InstanceInitiatedShutdownBehavior=terminate` — 이 프로그램이 멈춰도 서버 요금이 이어지지 않게, 실제 AWS 확인 ⬜). 배포 도중 멈춘 것(「만드는 중」 기록·의도 기록에서 확정한 것)은 다시 켤 때 바로 지운다. 지우지 않은 배포가 있으면 서버를 켤 때 그 계획의 MFA를 받아야 시작한다. 복구에서(또는 서버를 다시 켜지 않았어도 생성 응답을 잃어) 있는지 확정하지 못한 자원이 있으면 **지우기 전에** 의도 기록과 다시 대조해 찾은 자원도 함께 지우고, 확정될 때까지 「완료」로 닫지 않는다. 실행 중이거나 지우지 않은 다른 배포가 있으면 새 배포를 받지 않는다(한 번에 서버 한 대). 서버를 다시 켜면 기록을 읽어 되돌리기를 그대로 열고, 기한이 지났거나 지우다 멈춘 배포는 바로 이어서 지운다(세션이 없으면 MFA를 묻는다). 지우기 전에 「지우는 중」을 먼저 남기고, 지우는 작업은 서버 정상 종료 때 끝까지 기다린다. 기록 파일을 읽지 못하면 시작하지 않는다. 실행 칸은 세션(MFA)을 못 만든 시작만 되돌리고, 세션을 만든 뒤의 실패는 쓴 것으로 남긴다. 로그인과 함께 켤 수 없다. 실제 AWS: 서버·접속 자원 생성과 「이번 배포 되돌리기」 4회 ✅(2026-12-04 14:02·16:10·16:15·16:46, 매번 남은 것 0개 — CPC 기록 기준, `results/web_aws_start_sydney_20261204.md`, AWS 쪽 잔존은 첫 실행만 소유자 보고 ⚠️·뒤 3회 ⬜, D-091 ③ — 계획 ID는 시작용 역할 신뢰 정책의 세션 태그 조건에 맞춘 `plan-start-check-…`), 50분 자동 되돌리기·서버 자체 종료·앱 실행은 실제 AWS ⬜. 시험 `tests/test_web_aws_start.py`(가짜 STS·가상 클라우드) 배포 화면의 AWS 연결은 서버의 시작용 역할 **이름만**(계정 번호 없이, `GET /api/backend`의 `start_role_name`) 보이고 「이 역할로 연결」(`use_server_role`)로 ARN을 붙여 넣지 않고 연결한다 — 대조할 값이 서버 설정 하나라 결과는 같은 ARN을 붙여 넣은 것과 같고, 정해 둔 역할이 없는 모드(engine·mock)는 거절한다. 연결 전에는 승인 버튼을 막는다. **「연결됨」은 실제로 읽어 본 결과다**(D-094): 연결할 때 테스터 프로파일로 키·계정·사용자와 역할을 읽기만 해 확인하고(MFA 없이) — 역할은 정책 `sg-start-v03` 본문이 저장소 정책과 같고 다른 인라인·관리형 정책이 없어야 한다(시작 시험 가이드 2-4와 같은 `check_attachment`), 하나라도 실패하면 연결하지 않고 항목마다 할 일과 콘솔 링크를 돌려준다(`POST /api/deploy/aws/connect`의 `checks`) — 역할이 없을 때의 할 일은 **콘솔에서 템플릿 파일 업로드**(관리자 콘솔 로그인 한 번, 관리자 CLI 키 불필요, 링크는 그 리전의 CloudFormation 스택 생성 화면)가 먼저이고 설정 마법사는 대안이다(D-094 ⑤). 배포 세션이 끝났으면 되돌리기 카드가 MFA 코드를 다시 받는다(`mfa_needed`, 틀린 코드면 지우기를 시작하지 않는다). 처음 설정·실행은 저장소의 `scripts/web_aws_setup.sh`(프로파일·MFA 장치를 묻고 계정은 프로파일로 알아내 저장소 밖 `~/.config/server-guard/aws-start.env`를 권한 600으로 만든다. 테스터로는 읽기만 하고, 시작용 역할·정책이 없으면 소유자가 고른 관리자 프로파일로 검증된 템플릿 하나만 스택 `sg-start-permissions`로 만든다 — `create` 직접 입력, root·다른 계정 거부, D-094)와 `scripts/web_aws_start.sh`(설정이 없으면 마법사부터) — 시험 `tests/test_web_aws_scripts.py`(가짜 `aws` 명령: 읽기 명령과 `create`를 입력한 뒤의 `cloudformation deploy`만 답하고, 그 밖의 쓰기 명령이 오면 실패) |
| `app_run.py` | **앱 실행(R2, D-091 ③)** — 설계서의 서버에 `params.app = {source, workdir, runtime, entry, port?}`를 붙이면, 서버가 처음 켜질 때 **정해진 틀 하나의 시작 스크립트**로 공개 GitHub 저장소를 받아 Node(`node <entry>`)·Python(`python <entry>`, `requirements.txt`가 있으면 가상환경 설치)으로 systemd 서비스(`cpc-app`)를 띄운다. 값은 설계서 변환기·생성 게이트·스크립트 생성이 같은 검사(`validate_app`: `https://github.com/<계정>/<저장소>`만, 저장소 밖 경로·셸 문자·임의 명령 불가, 포트 1024~65535)를 하고 스크립트에 넣을 때 다시 셸 인용한다. 웹은 `/api/design/prepare`의 `app_source`를 받아 **분석 결과(시작 파일·런타임·포트)로만** `app`을 만든다(지어내지 않음, 지문에 묶임). 「앱 응답 확인」(`/api/deploy/app-check`)은 배포 때의 세션으로 서버 안에서 `systemctl is-active`와(포트를 알면) `curl`을 한 번 실행한다(SSM 비대화형 세션, 시작용 정책 v03이 허용한 문서, `session-manager-plugin` 필요). 서버 보안 설계(인바운드 0·아웃바운드 443)는 그대로다. 비공개 저장소는 받지 못한다. **승인한 커밋 하나에 고정**한다: 설계를 준비할 때 기본 브랜치의 지금 커밋(40자리)을 GitHub에서 확정해 `app.commit`으로 지문·승인 화면에 넣고, 서버는 그 커밋만 받아 `HEAD`가 같은지 확인한다(승인 뒤 저장소가 바뀌어도 검토하지 않은 코드를 실행하지 않음). **의존성도 그 커밋의 잠금 파일로만** 설치한다: 준비 때 그 커밋의 파일을 보고 Node는 `package-lock.json`(또는 `npm-shrinkwrap.json`)이 있으면 `npm ci`, Python은 `requirements.txt`의 **모든 의존성**이 버전 고정(`==`)·해시(`--hash=sha256:`)일 때만 `pip --require-hashes`(일부만 해시·주석 안 해시·다른 파일을 끌어오는 옵션 줄·잘린 파일은 서버를 만들기 전에 거부), 의존성 파일이 없으면 설치하지 않으며(`app.install`), 의존성 파일은 있는데 잠금·해시가 없으면 앱 실행을 넣지 않는다. 앱·설치 과정(`cpcapp`)은 nftables(사용자 기준)와 systemd `IPAddressDeny`로 **인스턴스 메타데이터(169.254.169.254·fd00:ec2::254)에 닿지 못한다**(서버 역할의 임시 자격을 가져가지 못하게, SSM 에이전트는 그대로). 앱 확인은 확인 명령 자체의 실패·결과 줄 없음을 「확인 실패」로, 만든 지 10분이 지나도 꺼져 있으면 「실패」로 보여 준다(「준비 중」과 구분). 실제 배포 모드에서는 시작 스크립트 맨 앞에 서버의 50분 뒤 자동 종료 예약이 붙는다. 실제 AWS 실행 ⬜. 시험 `tests/test_app_run.py` |
| `web_github.py` | **GitHub 저장소로 시작(D-092 초안)** — 시작 화면의 「GitHub」에서 저장소를 고르면 서버가 그 저장소의 기본 브랜치 압축 파일을 받아 임시 폴더에서 분석하고 지운다(`GET /api/github/repos`, `POST /api/analyze/github`). 로그인(D-088)했으면 **그 사람의 GitHub 토큰**으로 접근할 수 있는 저장소(GitHub App을 설치한 저장소, 비공개 포함)를, 로그인을 쓰지 않는 로컬 서버면 계정 이름의 **공개 저장소만** 본다(토큰 없이, GitHub 제한 시간당 60번). 토큰은 서버 메모리에만 두고, 만료된 세션·허용 목록에서 빠진 사람의 토큰은 로그인·요청 때마다 모두 지운다(그 세션으로 다시 오지 않아도). 목록은 최근에 바뀐 순서로 쪽을 넘기며 최대 500개까지 받고, 넘으면 잘렸다고 알리며 「계정/저장소」를 직접 넣어 분석할 수 있다. 부르는 곳은 `api.github.com` 고정이고 압축 파일은 `codeload.github.com`으로의 전환만 따라가며, 토큰은 전환된 곳으로 넘기지 않는다. 저장소 이름은 「계정/저장소」 형식만(브랜치·경로·주소 불가). 압축은 직접 풀어 일반 파일만 저장소 폴더 안에 쓰고(링크·장치 파일·`..`·절대 경로 버림, `node_modules` 등 의존성 폴더·2MB 넘는 파일 건너뜀), 받기 30MB·풀기 5,000개·60MB를 넘으면 멈춘다. 분석할 때 기본 브랜치의 커밋을 먼저 정하고 그 커밋을 받아 분석하며(`source_commit`), 공개 저장소면 설계 화면의 앱 실행 칸에 주소를 미리 채운다(넣는 것은 사람이 누를 때) — 같은 저장소로 앱 실행을 넣으면 **분석한 그 커밋**으로 승인·배포한다. 압축을 풀 때 건너뛰는 큰 파일·항목도 전체 해제량(300MB)·항목 수(2만) 상한에 센다. 실제 GitHub 공개 목록·분석은 로컬에서 확인 ✅(2026-12-04(금) 01시대, 소유자 공개 저장소 28개·Stutee 분석), 로그인한 사람의 비공개 저장소는 GitHub App 권한(Contents 읽기)·설치가 필요하고 실제 확인 ⬜. 시험 `tests/test_web_github.py`(GitHub는 가짜) |
| `repo_change.py` | **저장소 머리 변화 확인(추가 기능 초안)** — 지금 머리와 `repo_heads` 표(저장소·브랜치 → 마지막으로 본 머리)의 이전 머리를 비교하고, 바뀐 파일 경로만 보고 「문서만(`docs_only`)」과 「코드·설정 변경(`code_changed`)」을 **규칙으로** 가른다(모델 호출 없음). 애매하면(`.txt`·설정 폴더의 문서·잘린 목록·2MB를 넘는 비교 응답·비교 불가, 그리고 GitHub 비교 상태가 「이전 머리가 지금 머리의 조상(`ahead`)」이 아닐 때) 코드로 센다. 읽기만 하고 저장하지 않는다 — 분석을 마친 쪽이 `RepoHeadStore.save`를 부른다. 아직 어느 화면·API에도 연결하지 않았다. |
| `ops_change.py` | **운영 변경 알림의 비교 규칙**: 배포한 커밋과 지금 커밋의 분석 항목 11개를 비교해 「서버 구성 검토」(서버 여부·DB 후보)·「설정 확인」(나머지)·「확인하지 못함」으로 가른다. 처음부터 지금까지 모르는 항목은 알리지 않고 화면용으로만 둔다. 저장·호출 없음. 시험: `tests/test_ops_change.py`. |
| `ops_watch.py` | **운영 변경 알림의 저장**: 감시 대상(배포 커밋·지금 커밋), 알림, 변화 기록, 채택·보류·수정 요청 응답. 근거 경로는 저장하지 않고, 「확인」만 비교 기준을 옮긴다. 서버를 바꾸지 않는다. 시험: `tests/test_ops_watch.py`. |
| `ops_watch_api.py` | **운영 변경 알림 API**(`/api/ops/changes`): 계획 소유 확인 뒤 조회·확인·응답. `SERVER_GUARD_WEB_DB`를 줄 때만 저장한다. 감시 대상 등록과 저장소 확인은 아직 연결하지 않았다. |
| `a2a_common.py` · `a2a_sweep.py` | A2A 모듈의 SDK 없는 도구 — 공통 서식(`fmt`)·작업 ID를 파일 경로로 바꿀 때의 경로 순회 방어(`safe_task_file`)·작업 파일을 링크를 따르지 않고 열어 검사한 파일과 같은지(`fstat`) 대조한 뒤 **내용**을 돌려주는 읽기(`read_task_file`·`read_task_files`, 검사와 읽기 사이 바꿔치기 차단), 작업 디렉터리를 시작할 때 한 번 열어 핸들과 장치·inode 번호로 고정하고 읽기·목록·쓰기·삭제를 그 핸들 기준으로만 하는 `TaskDir`(디렉터리 자체를 외부 링크로 바꿔치기 차단, 핸들 기준 작업을 못 쓰는 플랫폼에서는 시작 단계에서 거부), 그리고 마지막 정리(이번 실행이 기록한 작업 ID와 일치하는 볼륨만 지움). 둘 다 `a2a-sdk` 없이 불러와진다 |
| `l2_survey.py` | **읽기 전용 계정 점검**: 보존 기간 없는 로그 그룹·연결 안 된 볼륨·태그 없는 인스턴스 개수만 센다(describe·list만, 자원 ID는 기본으로 기록하지 않음). n=1 계정의 관찰이며 일반화하지 않는다 |
| `separation.py` | **단일 vs 분리(B3·B4)** 비교 모델 → `results/single_vs_separated.md` |

### Discord S2·S3 로컬 시험 범위

- **HTTP 수신 전환 전에는 만료·방치 알림에 동작 버튼을 두지 않는다**(D-120, 2026-12-21). `ResponseStore`·`WatchStore`의 `buttons_enabled` 기본값이 `False`라 버튼 발급이 거부되고, 알림에는 대시보드 링크만 담는다. 아래 응답 규칙은 전환 뒤(`buttons_enabled=True`)의 동작을 시험한다.
- 만료 연장·유지 응답은 서비스가 발급한 버튼, 현재 계정 연결과 담당 번호를 확인한다. SQLite 모형에서 실행 확정과 응답을 같은 트랜잭션으로 대조하고 늦은 응답은 적용하지 않는다.
- 응답이 겹치면 오래된 세대의 응답을 자동 적용하지 않는다. 최종 겹침 처리 정책은 팀 결정 후 연결한다.
- 봇 창구 라우터는 인증기와 권한 범위를 주입해야 열리며, 전달 보고는 미검증으로만 보관한다. 생존 시각은 인증된 작업자와 서비스 시계로 기록한다.
- 수신 주소 등록(CPC 서비스의 공개 주소를 Discord 개발자 포털의 봇 설정에 적는 일), 운영 공용 DB·삭제 게이트·클라우드 태그 연결, 실제 Discord 호출과 자격 발급·회전은 아직 하지 않는다. 시험은 tests/test_discord_response_api.py에서 확인한다.

### 복구 저장소의 세대 전환 (시험용)

- 빈 전용 DB에서 `RecoveryStore.initialize_execution_test_schema()`로 기본 표 3개와 실행 중 표 `guard_inflight`를 만든다. `initialize_test_schema()`만 호출한 기존 시험 DB는 실행 중 표가 없어 사용할 수 없다. 운영 DB 이전은 별도다.
- `persist`의 성공은 요청과 자원 묶음을 선점했다는 뜻이다. 위임 직전에 `can_dispatch`로 세대·요청·전체 대상을 대조한다. 실행 종료가 확인된 뒤에만 `confirm_finished`를 호출한다. 결과 불명이나 작업자 중단은 시간을 근거로 풀지 않는다. 실행 중 행을 닫아도 자원 점유는 유지한다.
- 최초 설치를 제외한 전환은 이전 세대와 원장 위치로 `freeze_for_cutover`를 커밋하고, 처리 종료를 대조한 뒤 `can_publish`가 참일 때만 외부 원장을 발행한다. 발행자는 한 번에 하나만 동작해야 한다. 다음 세대의 `restore`도 동결과 처리 종료를 직접 확인한다. `ready`는 복원 중 -1, 동결 완료 0, 사용 가능 1이다. 복원 실패 후에는 해당 세대를 다시 동결하고 더 높은 세대로 복구한다.

## 실행

> **2026-11-25(수)부터 이 폴더(`code/server_guard`)가 작업 위치다**(기획 저장소 안, [코드 협업 가이드](../../docs/05_execution/guides/코드-협업-가이드-20261125.md)). 학습 저장소의 원본 폴더는 더 이상 고치지 않는다.

```bash
cd code/server_guard
uv sync && source .venv/bin/activate                      # 기준(D-075): .python-version(3.12)·uv.lock 그대로 .venv를 만든다(시험 도구·API 서버 포함). SDK 경로 시험까지는 uv sync --group sdk. .venv는 추적하지 않는다
# uv 없이(pip): python3.12 -m venv .venv && source .venv/bin/activate && pip install -r requirements.txt   # moto 5.2.5, boto3 1.44.5, pytest 9.2.0, pytest-xdist 3.8.0, cfn-lint 1.60.1(#118, 없으면 템플릿 시험이 실패), fastapi 0.120.1·uvicorn 0.38.0·python-multipart 0.0.34·httpx 0.28.1(프론트엔드용 api.py에 필요, 없으면 test_api.py를 건너뛰고 의존성 일치 시험 1건이 실패한다) — 고정 버전은 pyproject.toml과 같다(tests/test_dependency_pins.py)
PYTHONPATH=src python -m pytest                           # 기대: 9,376 통과, 256 건너뜀, 2 예상 실패(2026-12-27 12:17 KST, edu WSL(Ubuntu 26.04.1 LTS)·Python 3.12.16·sqlite 3.54.1·기본 uv 잠금 환경(`uv sync --frozen`, sdk 묶음 없음)·scripts/local_ci.sh @ `b611fb8d781a1dcd8c527e8a48f942aa0bc393f1` — `main` `31b87cba` 위에 구성 비교·예산 판정 계산 시험 101건을 더한 트리, 7 warnings, 종료 코드 0. 이전 정본: 8,820 통과, 256 건너뜀, 2 예상 실패(2026-12-26 18:31 KST, edu WSL(Ubuntu 26.04.1 LTS)·Python 3.12.16·sqlite 3.54.1·기본 uv 잠금 환경(`uv sync --frozen`, sdk 묶음 없음)·scripts/local_ci.sh @ `d7896f44f73c85d08f64e0061c1baa5dbd979163` — `main` `aaf54251` 위에 예상 비용을 승인 요청문과 설계 준비 응답에 싣는 시험 31건을 더한 트리, 9 warnings, 종료 코드 0. 이전 정본: 8,743 통과, 256 건너뜀, 2 예상 실패(2026-12-26 14:57 KST, edu WSL(Ubuntu 26.04.1 LTS)·Python 3.12.16·sqlite 3.54.1·기본 uv 잠금 환경(`uv sync --frozen`, sdk 묶음 없음)·scripts/local_ci.sh @ `bd0d7f3cb197571ccef31e3dbed4acc7d1d94d54` — `main` `1e2a9db0` 위에 예상 비용 계산 시험 121건(#513)을 더한 트리, 9 warnings, 종료 코드 0. 이전 정본: 8,738 통과, 256 건너뜀, 2 예상 실패(2026-12-26 14:37 KST, edu WSL(Ubuntu 26.04.1 LTS)·Python 3.12.16·sqlite 3.54.1·기본 uv 잠금 환경(`uv sync --frozen`, sdk 묶음 없음)·scripts/local_ci.sh @ `6e7d4b19e92c63b8cbe49a242b4bd28cc9e70b99` — `main` `187b575b` 위에 예상 비용 계산 시험 121건(#513)을 더한 트리, 9 warnings, 종료 코드 0. 이전 정본: 8,631 통과, 242 건너뜀, 2 예상 실패(2026-12-26 13:22 KST, macOS·Python 3.12.14·sqlite 3.53.1·기본 uv 잠금 환경(`uv sync --frozen`, sdk 묶음 없음)·scripts/local_ci.sh @ `e493413714e0a1eb0e0bd90feb642467bb83e28f` — `main` `01361f4c` 위에 분석기 후속 보완(끼울 자리·경로·빈 줄·잠금 파일 근거·줄 연결·필드별 격리)를 더한 트리, 23 warnings, 종료 코드 0. 이전 정본: 8,569 통과, 242 건너뜀, 2 예상 실패(2026-12-26 13:16 KST, `ddd7a7fa`, 같은 환경))))))

# 조건 비교·분리 비교 재현: PYTHONPATH=src python -m server_guard.runner --seeds 300 --out results/mass_run.md ; PYTHONPATH=src python -m server_guard.separation
# 프론트엔드용 API 서버 실행: PYTHONPATH=src uvicorn server_guard.api:app --reload --port 8000 (127.0.0.1·localhost 외 Host는 403으로 거부됨)
```
- 자연어 해석 API는 기본 꺼짐이다. 서버 시작 전에 `SERVER_GUARD_NATURAL_LANGUAGE_ENABLED=1`, `SERVER_GUARD_NATURAL_LANGUAGE_MODEL`, `SERVER_GUARD_NATURAL_LANGUAGE_MAX_INPUT_TOKENS`, `SERVER_GUARD_NATURAL_LANGUAGE_MAX_OUTPUT_TOKENS`, `SERVER_GUARD_NATURAL_LANGUAGE_INPUT_USD_PER_MILLION`, `SERVER_GUARD_NATURAL_LANGUAGE_OUTPUT_USD_PER_MILLION`, `SERVER_GUARD_NATURAL_LANGUAGE_PRICING_VERSION`, `SERVER_GUARD_NATURAL_LANGUAGE_LEDGER`와 로그인 비활성 시 `SERVER_GUARD_WEB_PUBLIC_URL=http://localhost`를 환경 변수로 설정해야 켜진다. 로그인을 켠 서버는 인증 설정의 공개 주소를 사용한다. 단가는 코드에 넣지 않고 USD/백만 토큰 값으로 주입한다. 유효한 응답을 받으면 같은 JSON 예산 원장에 모델·입출력 토큰·계산 비용·단가 버전을 기록하며 입력·응답 원문과 키는 기록하지 않는다. `OPENAI_API_KEY`도 환경 변수로만 받는다. 필수 값이 없거나 유효하지 않으면 요청을 외부로 보내지 않는다. 실패 시 서버 로그의 `natural_language_failure`에는 단계(`stage`), 오류 분류(`reason`), 공급자 HTTP 상태(`status`)만 기록하고 키·입력·응답 본문은 기록하지 않는다. 실제 OpenAI 호출은 별도 승인 전까지 하지 않는다.
- 실제 서버를 띄워 HTTP로 확인하는 시험은 `tests/test_e2e_server.py`(대역은 `tests/e2e_server.py`)이고, 실행과 되돌리기는 [서버 통합 실행 절차](../../docs/05_execution/서버-통합-실행-절차.md)에 있다.
- 시험은 **가짜 자격증명과 moto로만** 돌고 실제 AWS를 호출하지 않는다. `l2_*.py`·`a2a_aws.py`처럼 실제 AWS를 부르는 모듈은 **소유자 승인 없이 실행하지 않는다.**
- **SDK 포함 CI 기준선(#501)**: 7,907 통과, 110 건너뜀, 3 예상 실패(2026-12-25 22:48 KST, GitHub Actions CI·Ubuntu 26 이미지·Python 3.12.16·`uv sync --locked --group sdk`·[실행 51794200165](https://github.com/jh3779/cpc/actions/runs/51794200165) @ `f9d7e866` — `main` `63be08a2` 위에 #501을 더한 트리). 위 실행 블록의 기대값은 SDK 묶음을 설치하지 않은 환경의 값이라 직접 비교하지 않는다. 그 뒤 `main`에 들어온 시험은 이 수에 없다.
- **SDK 경로 시험(선택)**: `uv sync --group sdk`(또는 `pip install -r requirements-sdk.txt`)로 설치하면 기본 환경에서 건너뛰던 MCP·LangGraph·A2A 시험 **56건**(파일째 건너뛰던 5개 파일의 43건 — MCP stdio 연결 4건 포함 — 과 다른 파일의 개별 시험 13건. 2026-12-05(토) 두 환경에서 `--collect-only`와 `-rs`로 셈 ✅)도 실행된다(a2a-sdk 1.3.0·mcp 2.3.0·langgraph 1.2.24 고정). 2026-12-01(화) Python 3.14.7 새 가상환경에서 이 파일만으로 설치해 **2106 통과·건너뜀 0**을 재현했다 ✅(`main` `cd0756a` 기준). **2026-12-04(금) 19시 관찰 ⚠️**: `main` `1ced1d8`을 Python 3.14.7 SDK 가상환경(다른 세션이 만든 것 — 새 가상환경 재현 아님)에서 돌리면 `tests/test_mcp_langgraph.py`의 LangGraph 시험 3건(`test_graph_outcomes_equal_pipeline_outcomes_and_audit_trail` 등)이 실패한다 — 중지 감사 기록의 `details`가 파이프라인(`{'stop_called': True}`)과 그래프(`{}`)에서 다르다. 기본 환경에서는 이 파일이 건너뛰어져 드러나지 않았다. **2026-12-05(토) 고침 ✅**: LangGraph와 MCP 경로의 중지 감사 기록에 `stop_called`가 없던 것이 원인이다(그 경로로 멈춘 서버는 되돌리기 대상이 되지 못했다). 같은 날 `uv sync --frozen --group sdk`로 만든 새 가상환경(Python 3.12.14)에서 전체 시험 **3925 통과·건너뜀 0·3 예상 실패**. 2026-12-06(일) #285까지 반영한 트리에서 같은 환경으로 다시 재서 **3951 통과·건너뜀 0·3 예상 실패** ✅. 같은 날 D-067 ②(복원 검사 깊이) 반영 뒤 **3971 통과·건너뜀 0·2 예상 실패** ✅, D-099 서버 삭제 조건 반영 뒤 **4008 통과·건너뜀 0·2 예상 실패** ✅, 삭제 안전망 3가지 반영 뒤 **4075 통과·건너뜀 0·2 예상 실패** ✅. 접속 기록의 대상 필드 필수화(#293 자동 리뷰의 선택 개선) 반영 뒤 **4097 통과·건너뜀 0·2 예상 실패** ✅, 종료·중지·삭제 보호 존중(D-099 3번) 반영 뒤 **4150 통과·건너뜀 0·2 예상 실패** ✅, 같은 PR의 자동 리뷰 반영(거부된 중지의 감사 이벤트·DB 보호 재확인) 뒤 **4166 통과·건너뜀 0·2 예상 실패** ✅. 정리용 정책 v05 초안(D-099 3-B)의 시험 99건 반영 뒤 **4265 통과·건너뜀 0·2 예상 실패** ✅.
- 위 설치는 2026-11-25(수) 새 가상환경(Python 3.12)에서 재현했고(당시 223 통과), **1591 통과·4 건너뜀(기준선 330 → plan_digest 병합 460 → D1 새 시험 28건 = 488 → ② 구성 설계 새 시험 182건 = 670 → 자동 리뷰 반영 새 시험 4건 = 674 → ①-A 분석기 새 시험 15건 = 689 → MFA 역할 세션·L2 실행기 새 시험 208건 = 897 → 식별 태그 게이트 검사 새 시험 6건 = 903 → ③ 설계 기반 배포 새 시험 115건 = 1018 → 접속용 자원 어댑터·시작용 정책·시작 시험 실행기 새 시험 157건 = 1175 → 시작용 정책 ARN 연산자 새 시험 3건 = 1178 → #64 자동 리뷰 반영 새 시험 18건 = 1196 → #64 자동 리뷰 2차 반영 새 시험 4건 = 1200, 그 뒤 1591까지의 증가 이력은 [시험 건수 기준선 사슬](../../docs/06_qa-release/시험-건수-기준선-사슬-20261202.md) 3절에 있다)은 1200건까지 2026-11-27(금), 1591건 전체는 2026-11-29(일) 각각 로컬 가상환경(**Python 3.15.2**, CI는 3.12)에서 직접 실행했다** ✅. `a2a-sdk`·`mcp`·`langgraph`가 필요한 시험 4건(4개 파일·36개 시험)은 당시 재현하지 않았고, 2026-12-01(화) `requirements-sdk.txt`로 재현했다(아래 「SDK 경로 시험」 줄) ✅.
- #68 독립 시험 8개를 포함해 2026-11-29(일) WSL 가상환경(Python 3.12.3)에서 **1599 통과·4 건너뜀**을 직접 확인했다 ✅.
- 운영 현황(읽기 전용) 새 시험 18개를 포함해 2026-11-30(월) 새 가상환경(Python 3.15)에서 **1617 통과·4 건너뜀**을 직접 확인했다 ✅(17개 시점에 1616·89.7초).
- ①-B 분석기(#66) 새 시험 146개와 D2 시험 1개를 포함해 2026-11-30(월) 새 가상환경(Python 3.15)에서 **1764 통과·4 건너뜀**을 직접 확인했다 ✅(`main` `cdadc3d` 기준 10:39, 91.13초).
- DB 자원 종류(#58, 새 시험 22개)·DB 삭제 게이트(#60, 17개)·확인용 시험(#115, 1개)·시작용 권한 묶음 템플릿(#118, 15개)·웹 화면 Origin 수정(#123, 2개)·DB 종류 요청 시 조회(#114, 20개)·③ 접속용 자원 L0·계약 시험(#125, 44개)·#130의 호출자 확인(8개, 건수 문서 미갱신분)·정리(모의) 화면(12개)·시작용 IAM 템플릿 화면(10개)·#133의 첫 C4 결함 수정(14개, 건수 문서 미갱신분)·①-A Node·serverless 규칙 개선(100개: 단계 27 + 자동 리뷰 대응 73)을 포함해 2026-11-30(월) 새 가상환경(Python 3.15)에서 **2029 통과·4 건너뜀**을 직접 확인했다 ✅(`main` `db000f4`에 이 변경을 합친 트리 기준 12-01(화) 00:56, 병렬 20.29초, Python 3.15.2). 구조 불변 시험(#139, 41개: 의존 방향·공개 이름·README 대조와 그 시험 자체)을 더한 구조 정리 브랜치에서는 12-01(화) 09시대 **2070 통과·4 건너뜀**을 직접 확인했다 ✅(병합 전).

### MCP 클라이언트 연결 (모의 L0 — 실제 AWS를 부르지 않는다)
MCP 서버는 표준 입출력(stdio)으로 뜨고, 연결되는 클라우드는 **모의 세계(L0)**다(서버 안내문에 「no real AWS」). `tests/test_mcp_stdio.py`가 서버를 별도 프로세스로 띄워 진짜 MCP 클라이언트로 붙는 것을 확인한다: 에이전트용 도구 목록에 승인 도구 없음 · 승인 없는 삭제는 게이트가 거부 · 승인자 자격 증명은 서버 표준 오류(stderr)로만 · 한 프로세스(`--role all`)에서 제안 → 승인 요청 → 사람 승인 → 게이트 통과 삭제. 원격 전송·인증(OAuth)·실제 AWS 연결은 하지 않았다 ⬜.

```bash
# code/server_guard 폴더에서 실행. 먼저 uv sync --group sdk 로 .venv에 mcp 2.3.0을 설치한다(위 「실행」 첫 줄)
# Claude Code에 이 컴퓨터에서만 등록한다(--scope local — 저장소에 설정 파일을 만들지 않는다)
claude mcp add cpc-guard --scope local -e PYTHONPATH="${PWD}/src" -- "${PWD}/.venv/bin/python" -m server_guard.mcp_server --role agent --intents "${HOME}/.cpc-mcp/intents.json"
# 승인까지 한 클라이언트에서 해 보려면 --role all — 승인자 자격 증명은 서버 stderr(클라이언트의 MCP 로그)에만 나오고, 사람이 그 값을 직접 넣는다(시연용)
```
- **역할을 나눈 두 프로세스는 상태를 공유하지 않는다**: `--role agent`와 `--role approver`를 따로 띄우면 각자 모의 세계·승인 요청을 따로 가져, 에이전트의 승인 요청이 승인자 쪽 대기 목록에 보이지 않는다(시험으로 고정). 메모리 시험의 「두 서버가 같은 세션을 공유」는 같은 프로세스 안에서만 성립한다 — 실제 분리 운영에는 공유 저장소가 필요하다(후속 — 설계는 [블랙보드 설계](../../docs/02_technical-design/블랙보드-설계-20261207.md), D-102, 구현 ⬜).
- 의도·감사 기록은 `--intents`로 준 경로(감사는 `<이름>.audit.jsonl`)에 남는다. 기본값 `results/mcp_cleanup_intents.json`은 서버를 띄운 폴더 기준이라, 클라이언트에 등록할 때는 저장소 밖 경로를 주는 편이 낫다.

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
- **정책도 리전별이다**: 정리용 v01~v04·v03-r1 파일의 자원 ARN은 `ap-northeast-2`로 쓰여 있어 시드니에서는 리전 코드를 바꾼 판을 붙인다 — v03 시드니 판은 팀 시험 계정 적용본을 [`IAM정책-v03-시드니.json`](../../docs/02_technical-design/policies/IAM정책-v03-시드니.json)으로 넣었고(서울 판과의 차이는 리전 코드와 `rbin:ListRules` 읽기 문장 1개, 2026-12-04(금) 00:26 KST 적용 상태 확인 — [확인 기록](../../docs/02_technical-design/정리용-정책-v03-시드니-적용확인-20261204.md), 실제 권한 동작 시험 ⬜), v04 시드니 판은 소유자 개인 계정에 적용됐지만(D-084) 저장소에는 서울 원본만 있다(`l2_start_policy_check`의 `V04_SHA256`). 시작용(v01~v03·CFN 템플릿)과 비교 시험 정책·템플릿은 처음부터 `ap-southeast-2`다.
- 암호화된 볼륨의 스냅샷·복원 권한: 2026-11-26(목) 통합 흐름 1회에서 복원 검사 통과를 확인했다(얕은 검증). 스냅샷·복원 볼륨의 **암호화 속성 자체는 조회하지 않았다(⬜)**. 통합 흐름이 남긴 스냅샷은 정책상 지울 수 없어 계정 관리자가 삭제해야 하며, 삭제 확인은 `l2_survey`의 스냅샷 개수로 한다.

**공용 선점(중복 삭제 방지, 선택)** — 웹 정리와 명령줄·MCP가 같은 DB, 배포 범위와 원장 머리를 사용하면 하나의 자원을 한 번만 선점한다. 설정하지 않으면 기존 동작을 유지한다. 명령줄·MCP에 일부 항목만 설정하면 실행을 거절한다.

- 공용 선점을 쓰는 승인 삭제는 선점 후에 확정 표와 승인 시각, 대상, 백업을 다시 대조한다. 순서는 확정 표·대상·백업 재조회 → 점유·세대·동결 대조 → 시계만 읽는 승인 만료 확인이라서, 재조회나 허가 파일 읽기를 기다리는 동안 동결되거나 만료되면 공급자를 부르지 않는다. 시험 볼륨 예외 정리도 선점 뒤 태그를 다시 읽고 삭제 호출 직전에 점유·동결을 대조한다(점유를 확인하지 못하면 부르지 않고 점유를 남긴다). 실행기를 거치지 않는 삭제 호출도 선점 응답 뒤에 점유·동결을 한 번 대조하고 위임한다. 이 대조와 공급자 API 호출 사이에 동결되는 경우는 처리 중 행이 남아 `restore`를 막는 것으로 다룬다. 실행 시계(`dispatch_now`)가 없으면 보류한다. 이미 결과 불명인 점유는 재시작해도 자동으로 풀지 않는다.
- `demo`·`graph`·`dashboard` 명령과 기본 MCP 시연은 `engine/demo`를 공유한다. 다른 세계를 주입한 MCP 서버에는 신뢰하는 호출부가 웹과 같은 `claim_namespace`를 지정한다. 도구 요청은 범위를 고를 수 없다.
- `l2_demo`와 `l2_leftovers`는 웹과 같은 `aws/<리전>`으로 선점한다. 계정마다 배포 범위를 분리한다. 시험 볼륨 예외 정리도 같은 점유를 확인한다. 결과 불명 시 다시 삭제하지 않고 원장과 실제 상태를 대조한다.
- 이 설정이 승인·권한 확인을 대신하지 않는다. Discord와 공급자별 독립 시험 도구는 연결 범위에 포함하지 않는다.

| 환경 변수 | 값 |
|---|---|
| `SERVER_GUARD_CLAIM_DB` | `mysql://사용자:암호@호스트:포트/DB?ssl_ca=/경로`(`ssl_ca`는 필수. 같은 컴퓨터의 DB에만 `?ssl=disabled`) 또는 `sqlite:////절대/경로`. MySQL은 `uv sync --group mysql`(pip은 `pip install -r requirements-mysql.txt`) |
| `SERVER_GUARD_CLAIM_SCOPE` | 배포 하나를 가리키는 키 |
| `SERVER_GUARD_CLAIM_HEAD_FILE` | DB 밖에 두는 원장 머리 `{"generation": 1, "tail": 0}` |

```bash
python -m server_guard.shared_claims init-test-schema   # 빈 시험 DB 전용(SQLite·같은 컴퓨터의 MySQL)
echo '[]' > events.json
python -m server_guard.shared_claims restore --generation 1 --events events.json --identities-restored --notifications-restored
python -m server_guard.shared_claims status    # 세대·점유 수·처리 중 행
```

원장(`--events`)의 자원은 선점과 같은 키로 적는다: `engine/<계획 ID>/<자원 ID>` 또는 `aws/<리전>/<자원 ID>`. `--namespace`(`engine` 또는 `aws/<리전>`, 여러 번)로 준 접두어에 속하지 않는 자원이 하나라도 있으면 거부한다. 긴 이름도 원문으로 적는다 — 해시(`sha256:…`)는 어느 자원인지 확인할 수 없어 받지 않는다.

**운영 MySQL의 표**는 D-131 담당(데이터 접근 층·이전)이 만든다. 필요한 모양(제안, 모두 InnoDB):

```sql
guard_epoch(scope VARBINARY(255) PRIMARY KEY, generation BIGINT NOT NULL, tail BIGINT NOT NULL, ready INT NOT NULL)
guard_request(scope VARBINARY(255), request_id VARBINARY(255), generation BIGINT NOT NULL, PRIMARY KEY(scope, request_id))
guard_claim(scope VARBINARY(255), resource VARBINARY(255), request_id VARBINARY(255) NOT NULL, PRIMARY KEY(scope, resource))
guard_inflight(scope VARBINARY(255), claim_id VARBINARY(255), resource VARBINARY(255) NOT NULL, state VARCHAR(16) NOT NULL, PRIMARY KEY(scope, claim_id))
```

복구 전환 순서: ① `freeze --generation G --tail T` ② 실행 중인 서버를 모두 멈추고 `status`의 처리 중 행마다 종료를 확인해 `confirm-stopped --claim <ID>` ③ DB를 되돌렸다면 원장 머리 파일을 새 세대로 바꾼 뒤 `restore`. 동결 전이거나 처리 중 행이 남아 있으면 `restore`가 거부한다. 원장에서 시작·불명·완료인 자원은 다시 열기 **전에** 점유한다. 선점 저장에 실패하면 클라우드를 부르지 않고, 저장 결과를 알 수 없으면 그 서버 프로세스는 다시 켤 때까지 삭제하지 않는다. 결과를 모르는 호출의 점유를 푸는 명령은 없다.

**engine 모드의 영속 기록과 복원 검사(선택, 모의)** — 설정하지 않으면 지금처럼 메모리에만 둔다. 실제 AWS는 부르지 않는다.

| 환경 변수 | 값 |
|---|---|
| `SERVER_GUARD_WEB_STATE_DIR` | 감사 기록(계획마다 `audit-<해시>.jsonl`)·삭제/백업 의도 기록을 둘 폴더. 실제 AWS 모드의 기록 폴더와 **다른 폴더**여야 한다(폴더의 주인 모드를 `state-folder-mode`에 처음 한 번 정한다. 다른 모드는 동시에 시작해도 거부된다) |
| `SERVER_GUARD_WEB_RESTORE_CHECK` | `content`면 삭제 게이트의 복원 검증기를 격리 복원 검사(`content_gate`, 모의 포트)로 바꾼다. 기록 폴더가 필요하다 |

- 모의 세계는 서버를 다시 띄우면 처음 상태가 된다. 그래서 지난 실행의 삭제·백업 의도를 그 세계와 대조해 확정하지 **않는다**. 열린 의도가 남아 있으면 새 백업·승인을 거절한다(409). 모의 시험을 처음부터 다시 하려면 새 폴더를 지정한다. 실제 AWS 기록에는 이 방법을 쓰지 않는다.
- 만든 뒤 중단된 복원 검사도 같은 이유로 열린 채 남고, 다시 만들지 않는다. 만들기 전에 끊긴 검사만 시작 때 닫는다.
- 호출 상한 원장은 실제 UTC 날짜로 센다(하루 5건). 검사별 상한은 서버 인스턴스·계획마다 따로 센다(모의 자원 ID가 다시 같은 번호에서 시작하므로).
- engine의 `content` 검사는 상태 폴더의 `web_source_evidence.sqlite3`에 스냅샷 생성 전 모의 원본 기준을 저장한다. 생성 완료 후 스냅샷과 복원 요청을 한 번만 연결한다. 호출과 판정 시 `RestoreEvidence`를 통해 원장 행과 원본을 다시 확인한다. 근거가 없어지거나 달라지면 성공을 폐기하고 보류한다. 원본 기준은 모의 시각으로 24시간 유효하다.
- 같은 계획과 자원 번호라도 새 서버 실행은 과거 증거를 재사용하지 않는다. 복원 근거 DB를 임의로 지우지 않는다. 실제 AWS 데이터 수집·원장 신뢰 검증과 운영 이전은 별도다.

**기관 조회(임시 원본, 선택)** — `SERVER_GUARD_ORG_DB`를 주면 로그인을 켠 **engine 모드** 서버에 읽기 라우트 둘이 생긴다. 회원 서버(3.1·3.3)가 생기면 `org_access.OrgStore`를 그 원본으로 바꾼다. STS는 가상이라 AWS를 부르지 않는다. 파일 잠금을 쓰므로 **Linux·macOS에서만** 켤 수 있다(Windows에서는 설정을 주면 이유를 말하고 시작하지 않는다). 기관 저장소는 로그인 저장소(`SERVER_GUARD_WEB_DB`)와 **다른 파일**이어야 한다 — 같은 파일(다른 이름·링크 포함)이면 시작하지 않는다(조회 중 로그인 재확인의 쓰기가 조회의 읽기 잠금에 막힌다).

| 요청 | 뜻 |
|---|---|
| `GET /api/org/plans/{plan_id}` | 그 계획의 기관에 속한 회원에게만 정리 계획 행을 답한다. 조회 중 회수·연결 해제·세션 만료면 403, 남의 기관·없는 계획은 404, 저장된 연결의 템플릿 버전이 옛것이면 503(다시 연결 필요) |
| `GET /api/org/{org}/teams/{team}/admin` | 권한 원본(`set-admin-head`) 대조를 통과하고, 지금도 같은 소속 세대의 관리자 역할인 사람에게만 200 |

```bash
export SERVER_GUARD_ORG_DB=/경로/org.db SERVER_GUARD_ORG_EXTERNAL_ID=<16자 이상>
python -m server_guard.org_access init
python -m server_guard.org_access connect --org <기관 ID> --account <ACCT> --tag-prefix cpc- --template org-setup-v04 --region ap-northeast-2
python -m server_guard.org_access add-plan --org <기관 ID> --plan <계획 ID>
python -m server_guard.org_access add-member --org <기관 ID> --member <GitHub 숫자 ID>
python -m server_guard.org_access revoke-member --org <기관 ID> --member <GitHub 숫자 ID>   # 바로 반영
```

**템플릿 버전이 오른 뒤(`org-setup-v02`·`org-setup-v03` → `org-setup-v04`)**: 전에 옛 버전으로 저장한 연결은 새 서버가 읽지 않는다. 기관이 자기 계정의 스택을 v04로 올린 뒤(배포는 `EnableDeploy`로 따로 켜며 기본은 꺼짐), 운영자가 기관마다 `upgrade-template`를 실행한다. 이 명령은 **지금 연결돼 있는** 옛 버전 연결만 한 번에 확인하고 바꾼다. 목록을 뽑은 뒤 그사이 끊긴 기관이면 바꾸지 않고 `실패`로 끝난다. 전환에 `connect`를 쓰지 않는다 — `connect`는 끊은 기관도 다시 활성으로 만들어 남아 있던 회원이 계획을 다시 볼 수 있게 된다. 끊은 기관을 다시 여는 일은 운영자가 따로 정한다.

```bash
sqlite3 -readonly "$SERVER_GUARD_ORG_DB" "SELECT org FROM orgs WHERE active=1 AND template IN ('org-setup-v02', 'org-setup-v03')"   # 전환할 기관
python -m server_guard.org_access upgrade-template --org <기관 ID>
```

계정·접두어·External ID·리전과 회원·계획·관리자 이력은 그대로 남고, 연결 세대가 하나 올라 진행 중이던 조회는 거절된다.

회수·연결 변경·관리자 원본 변경 명령은 내보내는 중인 기관 응답이 끝난 뒤에 반영된다(30초 안에 안 끝나면 실패한다). 저장소 옆의 `.gate`·`.readers` 파일이 그 잠금이라 같은 컴퓨터의 프로세스만 지원하고, 응답 전송은 10초 상한이다.

**작업 프로세스 공용 세션 회수·한도(선택, 로그인을 켠 서버)** — `SERVER_GUARD_SESSION_GUARD_DB=/경로/guard.db`와 `SERVER_GUARD_WEB_LIMITS`를 함께 준다. 같은 컴퓨터의 작업 프로세스들이 이 파일을 함께 쓴다(여러 컴퓨터는 지원하지 않는다). 세션 최대 수명은 `SERVER_GUARD_SESSION_MAX_SECONDS`(기본 12시간)이며 지나면 401로 다시 로그인하게 하고, 로그인 상태 조회(`/api/auth/me`)도 로그인하지 않은 것으로 답한다. 켜기 전에 만든 세션은 다시 로그인해야 한다. `revoke`는 그 회원의 진행 중인 요청이 끝난 뒤에 완료된다(긴 조치가 돌고 있으면 그동안 기다린다). 완료 뒤에는 회수 전 세션으로 시작되는 외부 호출·상태 변경이 없고, 그 세션의 다음 요청은 401이다(처리 중이던 응답은 본문 없는 403). 조치가 10분 안에 끝나지 않으면 종료 코드 3으로 알린다(세션은 이미 회수됐고, 같은 명령을 다시 실행하면 이어서 기다린다). 요청 본문은 60초, 응답 전송은 30초 안에 끝나야 하고, 분류 한도가 없는 경로의 본문 상한은 1 MiB다.

```bash
python -m server_guard.web_session_guard revoke --member <GitHub 숫자 ID>   # 서버와 같은 로그인 환경 변수가 필요하다
python -m server_guard.web_session_guard clear-slots                        # 서버를 모두 멈춘 뒤에만
```

**범위 예산(선택, 자연어 시작을 켠 서버)** — `SERVER_GUARD_SCOPED_BUDGET_DIR=/경로`에 `config.json`을 둔다. `limits`는 범위마다 **정산이 끝나지 않은 호출의 최대 수**이고, `members`는 사용자(GitHub 숫자 ID, 로그인을 끈 서버는 `local`)의 기관 배정이다(임시 — 회원 서버가 생기면 바꾼다). 배정이 없는 사용자는 호출하지 않는다.

```json
{"limits": {"total": 20, "org": 10, "user": 2}, "members": {"101": "org-a"}}
```

`POST /api/agent/interpret`에 `Idempotency-Key` 머리글(8~64자 영문·숫자·`_-`)을 주면 같은 값은 다시 보내지 않는다. 일일 금액 상한은 범위 원장마다 기존 원장과 같은 값이다.

```bash
python -m server_guard.budget_wiring status            # 정산하지 못한 작업
python -m server_guard.budget_wiring release --job <ID> # 공급자에서 확인한 뒤 처리 중 칸만 비운다(예약액은 남는다)
```

`release`는 응답을 모르는 작업에만 쓴다. 사용량이 이미 확인된 작업(`status`의 `receipt`가 `true`)은 비우지 않고 `needs_settlement`를 출력한다 — 원장 쓰기 문제를 고치고 서버를 다시 시작하면 정산된다. 칸을 비운 뒤에 사용량이 확인되면 그때 정산하고, 정산하지 못하면 `status`에 `released`로 남아 다음 시작 때 정산된다. 응답은 검증됐는데 범위 영수증 쓰기만 실패한 작업은, 다음 시작 때 서비스 원장에 남은 검증 사용량으로 영수증을 되살려 정산한다(서비스 원장에도 사용량이 없으면 되살리지 않는다).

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

## 2026-12-18 자동 리뷰 보완 검증

- #340 최종 평가 실행 조건의 커밋 고정·모듈 해시 보완 뒤 전체 시험을 실행했다: Python 3.12, 4,898 passed, 49 skipped, 2 xfailed, 4 warnings. 명령: `PYTHONPATH=src .venv/bin/python -m pytest -p no:cacheprovider -n 4 --dist worksteal --tb=short --durations=15`.

## 한계

- 기대 결과는 기획서 판정표에서 가져온 **초안**이다. 평가용 정답 데이터는 팀이 확정해야 한다.
- `max_backup_age` 24시간 등은 시험 매개변수이며 성공 기준 수치가 아니다(11-25 확정).
- **LLM 구성(B1)**: 1차(gpt-4o-mini)와 2차(3모델·반복·혼합 구조·55자원, 약 1,310회 호출)를 실행했다(`results/llm_arm_summary.md`, `llm_arm2_summary.md`). 같은 조건에서도 실행마다 판정이 달라 기록 고정 재생 없이는 공정 비교가 안 된다.
- 조건 비교의 확률 가중치는 임의 설정이며 현장 빈도가 아니다. `separation.py`의 단일 vs 분리는 모델링이며, 실제 A2A 시험(`a2a_real.md`)에서 서비스 재시작에는 기본 설정으로 이득이 없음이 확인되어 모델의 가정이 수정되었다.
- 결과는 "모의 조건에서의 관측"으로만 말해야 한다.

## 웹 운영 조치의 계획 범위

로그인 모드에서 운영 현황은 소유 계획 ID가 있어야 조회할 수 있다. 계획이 선택되지 않으면 화면은 요청을 보내지 않는다. 로그인 없는 로컬 시연만 `ops-view` 전체 무대를 허용한다. API를 먼저 배포하고 계획 ID 전달 화면을 뒤이어 배포한다.


로컬 `aws` 백엔드에서 EC2 중지·재시작을 쓰려면 운영자가 서버를 시작하기 전에 `SERVER_GUARD_WEB_POWER_PLAN_ID`에 대상 계획 하나를 지정한다. 생략하면 두 조치는 닫힌다. 지정하면 서버가 계획 ID 형식을 검증한 뒤 STS 인라인 세션 정책의 `aws:ResourceTag/provision-id` 조건에 그 값을 직접 넣는다. 정리 역할의 기존 권한 안에서 `env=test`이고 계획 ID가 정확히 일치하는 인스턴스만 중지·시작할 수 있다. 정리 역할에는 세션 태그를 보내지 않으며 신뢰 정책과 MFA 조건은 그대로 유지한다. 계획을 바꾸려면 서버를 재시작한다. 로그인 서버의 실제 AWS 시작 차단은 유지한다. 검증 범위는 대역 STS와 모의 조치까지다.
