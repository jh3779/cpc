# #417 PoC 실제 저장소 답안지 초안 — CPC 지원 스택 20개, 2026-12-29(화)

> **한 줄 요약**: CPC가 지원하는 기술 스택을 쓰는 공개 저장소 20개의 정답을 미리 적은 초안이다. 서비스 20개, 판정 필드 11개씩 모두 220칸이다. S01~S03은 [`jh3779`](https://github.com/jh3779/cpc/pull/623#issuecomment-8189975500)와 [`jeonggyoungkim`](https://github.com/jh3779/cpc/pull/623#pullrequestreview-6552365876)이 검토했다(그 뒤 S02에 더한 `JAVA_OPTS`는 `jeonggyoungkim`이 [확인했고](https://github.com/jh3779/cpc/pull/623#pullrequestreview-6553757752), 함께 제안한 `LOGURU_LEVEL`도 더했다). 이 세 답안은 [실제 저장소 9개 3회 실행](../poc-real-repos-9-20261230/README.md)의 정답으로 썼다(커밋 `6ea1d88d`, 그 뒤로 고치지 않았다). **S04~S20은 아직 다른 사람이 검토하지 않았고(⬜), 이 17개로 잰 결과도 없다.**

- `answers/<번호>.json` — 서비스마다 정답 하나. 모양은 합성 사례의 정답(`code/server_guard/tests/data/poc/answers`)과 같다.
- `repos.json` — 저장소 이름, 고정한 커밋, 라이선스, 서비스 폴더. 받은 코드는 이 저장소에 넣지 않는다.
- 번호는 S01~S20이다. [#620](https://github.com/jh3779/cpc/pull/620)의 답안지(R01~R20)와 겹치는 저장소는 없다.

## 저장소를 고른 방법

- FastAPI, Flask, Django, Express, Spring Boot에서 4개씩 골랐다. GitHub 검색 결과에서 시드 `20261229`로 무작위로 뽑았다.
- 언어, 프레임워크, DB(PostgreSQL·MySQL), 의존성·빌드 도구, 시작 방법 다섯 항목 가운데 넷 이상이 CPC의 지원 범위에 드는 저장소만 남겼다. 의존성 선언 파일과 파일 이름으로 판정했다.
- 라이선스는 MIT, Apache-2.0, BSD-2-Clause, BSD-3-Clause, ISC만 골랐다.
- 비밀값으로 보이는 값이 코드에 있는 저장소는 빼고 같은 방법으로 다시 뽑았다. `123456`이나 프로젝트 이름처럼 개발용 예시로 보이는 값은 남겼다.

## 어떻게 적었나

- Claude가 고정한 커밋의 파일을 GitHub에서 읽고 적었다. 저장소 코드는 실행하지 않았고, 분석기나 PoC 방식의 답은 보지 않았다.
- ✅ **D-032**: Claude에 전달된 것은 위 공개 저장소 20개의 고정한 커밋에 있는 파일 내용이다. 답안지 초안을 만든 이 작업에 한해 소유자(`jh3779`)가 D-032의 예외로 [사후 인정했다](https://github.com/jh3779/cpc/pull/623#issuecomment-8189975500). 0안~3안에 실제 저장소 코드를 보내는 실행은 여기에 들어가지 않으며 따로 승인받아야 한다.
- 기준은 `poc_field_rules.py`와 `poc_role_prompts.py`의 필드 기준(`main` `a6c39022`)이다.
- ✅ 근거 681곳이 고정한 커밋에 실제로 있는지 자동으로 대조했다. ⬜ 값의 판단이 맞는지는 사람이 봐야 한다.
- 환경변수 이름은 코드를 따로 검색해 빠진 것이 없는지 대조했다. 이름이 많은 서비스는 이름마다 처음 읽는 줄 하나만 근거로 적었다.
- `.env`로 시작하는 파일은 근거로 쓰지 않았다.

## 검토하는 법

- 「갈릴 수 있는 칸」을 먼저 보고, 나머지는 「서비스별 초안」에서 값과 근거 줄을 본다. 근거의 경로는 서비스 폴더 기준이고, 누르면 그 줄이 열린다.
- 후보인 칸은 후보 목록까지 같아야 맞은 것으로 채점한다. 값뿐 아니라 상태와 후보 목록도 본다.
- 분석기나 LLM의 결과를 보지 않고 코드만 보고 판단한다.
- 저장소 코드는 읽기만 한다. 설치하거나 실행하지 않는다.
- 검토가 끝나면 답을 고정하고 방식을 돌린다. 결과를 본 뒤에는 답을 고치지 않는다.
- 이 저장소들의 코드를 LLM에 보내는 것은 실행마다 따로 승인받는다([D-155](../../../docs/01_canonical/결정-기록.md) ④).

## 저장소 20개

| 번호 | 저장소 | 스택 | 커밋 | 라이선스 | 서비스 폴더 |
|---|---|---|---|---|---|
| S01 | [MarketSquare/robotframework-webservice](https://github.com/MarketSquare/robotframework-webservice/tree/13e51bf0a343d44afcc85e82b89619e95f3fab12) | FastAPI | `13e51bf0` | Apache-2.0 | `.` |
| S02 | [f3rb123/beetle](https://github.com/f3rb123/beetle/tree/1b0f7ae54f1ecfddfff1ff96ffc187461f23879a) | FastAPI | `1b0f7ae5` | Apache-2.0 | `backend` |
| S03 | [blueswen/fastapi-observability](https://github.com/blueswen/fastapi-observability/tree/2764dba3e8b9f2ad692eb5377db988414201940d) | FastAPI | `2764dba3` | MIT | `fastapi_app` |
| S04 | [Echoxiawan/Astra](https://github.com/Echoxiawan/Astra/tree/eb9ca2b7747a75002153a6bd800a504dd06f64c9) | FastAPI | `eb9ca2b7` | Apache-2.0 | `backend` |
| S05 | [schenkd/nginx-ui](https://github.com/schenkd/nginx-ui/tree/8c12f54d381aa6dee6e8bd683036beaaddc96eca) | Flask | `8c12f54d` | MIT | `.` |
| S06 | [projjal1/Pinterest-Flask](https://github.com/projjal1/Pinterest-Flask/tree/952df475a85fbb6509d8d73623c938c7d3bb5e34) | Flask | `952df475` | BSD-2-Clause | `.` |
| S07 | [caspii/dinkydash](https://github.com/caspii/dinkydash/tree/84f6c983de551b26d4f63de74d00518afc904534) | Flask | `84f6c983` | MIT | `.` |
| S08 | [hexbay/ocean_ctf](https://github.com/hexbay/ocean_ctf/tree/5a3f2ccd250f8a2a1ed10a3a76fe74237008a63f) | Flask | `5a3f2ccd` | MIT | `.` |
| S09 | [DALME/DALME-Online-Database](https://github.com/DALME/DALME-Online-Database/tree/b5416dbac3cd82adb363a548b369cbc96534a931) | Django | `b5416dba` | BSD-3-Clause | `.` |
| S10 | [simovilab/databus](https://github.com/simovilab/databus/tree/1be2da1c8b096cb6cf5f251af0201ca5f525792e) | Django | `1be2da1c` | Apache-2.0 | `backend` |
| S11 | [PyAr/pyarweb](https://github.com/PyAr/pyarweb/tree/f87f93cabcf4602efbeaf38f778c3448e40fc849) | Django | `f87f93ca` | Apache-2.0 | `.` |
| S12 | [Georiviere/Georiviere-admin](https://github.com/Georiviere/Georiviere-admin/tree/ba8f6389aa5d18f60998c9d1192b8f8ca1594a05) | Django | `ba8f6389` | BSD-2-Clause | `.` |
| S13 | [csadigital/ai-writer](https://github.com/csadigital/ai-writer/tree/e6b2ce2ba6bd9d755491e5fab98d56279140e36c) | Express | `e6b2ce2b` | ISC | `.` |
| S14 | [clintonwoo/hackernews-react-graphql](https://github.com/clintonwoo/hackernews-react-graphql/tree/6875c7233c2e0d82a910f8427c8d230f0858d048) | Express | `6875c723` | MIT | `.` |
| S15 | [alexvcasillas/react-forum-system](https://github.com/alexvcasillas/react-forum-system/tree/4ed750736651afe7524f8c331fee0bbe932349be) | Express | `4ed75073` | BSD-3-Clause | `backend` |
| S16 | [liyupi/yuindex](https://github.com/liyupi/yuindex/tree/1b74833b8a5edf71f9a832d4660748f2199a5f23) | Express | `1b74833b` | Apache-2.0 | `server` |
| S17 | [ronitgupta138/Apex-Matching-Engine](https://github.com/ronitgupta138/Apex-Matching-Engine/tree/e60935d50b76fd9075383d1cc5f0a307a2bacd4e) | Spring Boot | `e60935d5` | MIT | `.` |
| S18 | [jibitters/notifier](https://github.com/jibitters/notifier/tree/733e2849303735189e336e96064762221c8c428f) | Spring Boot | `733e2849` | Apache-2.0 | `.` |
| S19 | [ronitgupta138/Bharat-Spatial-Engine](https://github.com/ronitgupta138/Bharat-Spatial-Engine/tree/2fea64f4df6257cb83f8f23dd7278eb84401b72d) | Spring Boot | `2fea64f4` | MIT | `.` |
| S20 | [openquartz/easy-event](https://github.com/openquartz/easy-event/tree/cb6ce90d732771e9d63e0508079b5a47aa81c465) | Spring Boot | `cb6ce90d` | Apache-2.0 | `easyevent-admin/easyevent-admin-server` |

## DB가 없을 때의 표기

5개 서비스(S01, S03, S05, S18, S19)는 [#486](https://github.com/jh3779/cpc/issues/486)의 합의대로 `not_applicable`, 이유는 `no_database`로 적었다. 이 칸에 `unknown`으로 답하면 누락, 후보를 내면 사람 확인으로 채점된다. 지금 실행 코드는 이 칸에 `not_applicable`을 받지 않아 0안~3안 모두 정답을 낼 수 없다.

## 따로 집계하는 칸

아래 15칸은 네 방식 모두에서 기본 합계에서 빼고, 표 하나에 방식마다 따로 적는다. 새로 정한 기준이 아니라 [#620의 답안지](../poc-real-repos-20261229/README.md)와 #595에서 쓴 기준을 그대로 적용했다. 버전 20칸도 빼므로 기본 합계는 220칸 중 185칸이다. 파일 하나를 40KB까지 읽는 본 실험의 한도([제안](https://github.com/jh3779/cpc/issues/595#issuecomment-8209967118), [동의](https://github.com/jh3779/cpc/issues/595#issuecomment-8210068217))를 기준으로 셌다.

| 칸 | 서비스 | 정답 | 따로 적는 이유 |
|---|---|---|---|
| `db_candidates` 5칸 | S01, S03, S05, S18, S19 | 해당 없음 (`no_database`) | 실행 코드가 이 답을 받지 않는다([#486](https://github.com/jh3779/cpc/issues/486)). |
| `env_names` 1칸 | S20 | 빈 목록으로 확정 | 0안은 이름을 찾지 못하면 `unknown`을 낸다. 이름을 실제로 놓친 것과 섞이지 않게 한다. |
| `entry` 2칸 | S14, S15 | 빌드 전 원본 파일로 확정 | 0안의 규칙 분석기는 시작 명령이 띄우는 파일만 찾는다. |
| `build_command` 6칸 | S01, S06, S07, S09, S10, S11 | 해당 없음 | 셸 스크립트, `Procfile`, compose처럼 시작 명령 칸이 미확인인 자리의 줄을 근거로 적었다. 분석 도구는 이 칸에 `unknown`을 낼 수 있다. |
| `env_names` 1칸 | S02 | 후보 이름 54개 | 54개 중 8개는 정답의 근거가 40KB를 넘는 파일에만 있어, 네 방식 모두 찾을 수 없다. |

지금 코드의 한도는 20KB다(`analyzer_rules.py`의 `MAX_FILE_BYTES`). 20KB로 돌리면 S02의 `db_candidates`(근거가 37.9KB인 `database.py` 하나)와 S07의 `env_names`(42개 중 7개의 근거가 23.8KB인 `billing.py`에만 있음)도 빼서, 따로 세는 칸은 17칸, 기본 합계는 183칸이다.

**집계 방법**

1. 취합기(`poc_collect.py`)의 기본 대상은 합성 사례 `01`~`06`이다. `--cases`로 번호를 모두 넘긴다. 넘기지 않으면 한 칸도 채점되지 않는다.
   ```bash
   # 저장소 맨 위 폴더에서 돌린다. 앞의 두 줄만 바꾼다
   runs="$PWD/결과-폴더"
   out="$PWD/새-폴더"
   PYTHONPATH=code/server_guard/src python3 -m server_guard.poc_collect --runs "$runs" --out "$out" \
     --answers evidence/measurements/poc-real-repos-cpc-20261229/answers \
     --cases S01 S02 S03 S04 S05 S06 S07 S08 S09 S10 S11 S12 S13 S14 S15 S16 S17 S18 S19 S20
   ```
2. 합계를 내기 전에 네 방식 모두 서비스 20개의 채점 행이 있는지 확인한다.
3. 취합기의 표는 버전 칸만 합계에서 빼므로 그 합계를 그대로 쓰지 않는다. 위에서 정한 칸의 판정을 네 방식 모두에서 빼고 따로 센다.

## 환경변수 이름이 없을 때의 표기

S20은 빈 목록으로 확정했다. [#417](https://github.com/jh3779/cpc/issues/417#issuecomment-8203014166)의 10번에서 합의한 기준이다. 서비스 폴더의 Java 코드와 설정 파일에 환경변수를 읽는 곳이 없고, 설정 클래스도 없다. Kotlin 파일도 없다. 확인한 시작 파일의 줄을 근거로 적었다. `AdminInterceptor.java:23`의 `@Value`는 설정 항목 이름(`easyevent.admin.token`)을 읽는 것이고, `docker-compose.yml`의 `SPRING_DATASOURCE_*`는 값을 넣는 쪽이라 세지 않았다.

## 팀이 정할 것

지시문만으로 답이 하나로 정해지지 않는 곳이다. 초안은 오른쪽 칸의 방식으로 적었고, 팀이 다르게 정하면 고친다. 빌드 전 파일을 진입점으로 볼지(S14, S15)는 [#417](https://github.com/jh3779/cpc/issues/417#issuecomment-8203014166)의 5번에서 합의해 표에서 뺐다. 빌드 설정이나 명령으로 원본과의 연결이 보이면 원본을 확정한다.

| 정할 것 | 걸리는 서비스 | 초안에 적은 방식 |
|---|---|---|
| 시작 셸 스크립트나 Dockerfile의 시작 명령이 읽는 환경변수를 셀지 | S01, S09, S10, S17, S19 | 넣음. 지시문에는 「코드와 설정이 읽는」 이름이라고만 있음 |
| 서비스가 아닌 도우미 코드가 읽는 환경변수를 셀지 | S13, S18 | 넣음. 지시문은 테스트와 빌드 산출물 폴더만 뺌 |
| compose 파일의 `${이름}`을 환경변수로 셀지 | S08, S11 | 넣지 않음 |
| 이름을 인자로 받는 함수에서 호출하는 곳을 따라가면 이름이 나올 때 | S02, S07 | 이름은 모두 적고 상태는 후보 |
| DB 주소를 환경변수로 바꿀 수 있지만 드라이버가 하나뿐일 때 | S04, S06 | 확정 |
| 선언한 버전이 둘이고 서로 어긋나지 않을 때(`3.12`와 `>=3.12`) | S03, S10 | `.python-version`의 값으로 확정 |
| Dockerfile이 서비스 폴더 바로 아래에 없을 때 | S08, S09 | 근거로 씀 |
| `Procfile`과 compose의 명령을 어디까지 근거로 쓸지 | S06, S07, S08, S11 | 서버 여부·진입점·포트에는 쓰고 `start_command`에는 쓰지 않음 |
| `cross-env`, `pm2-runtime`처럼 다른 명령을 감싸는 도구를 시작 명령에 남길지 | S16 | 남김 |
| 설치 외의 단계(번역 파일 만들기)를 빌드 명령으로 볼지 | S12 | 미확인 |

## 갈릴 수 있는 칸

47칸이다. 여기부터 보면 된다.

| 서비스 | 칸 | 초안 | 판단 |
|---|---|---|---|
| S01 | `version` | 후보 `3.13`, `>=3.10`, `3.14` (근거끼리 다름) | 세 곳의 값이 다릅니다. |
| S01 | `entry` | 후보 `src/RobotFrameworkService/main.py` (PyPI 패키지를 설치해 실행함) | 컨테이너는 이 폴더의 파일이 아니라 PyPI에 올라간 같은 패키지를 설치해 실행합니다. |
| S01 | `env_names` | `PORT`, `RFS_PORT`, `SUITE_FOLDER`, `VARIABLE_FILES` | 시작 셸 스크립트가 읽는 이름을 넣었습니다. |
| S01 | `build_command` | 해당 없음 (설치 명령만 있음) | `uv build`가 `.github/workflows/python-publish.yml:27`에 있지만 패키지를 올릴 때 쓰는 명령이라 넣지 않았습니다. |
| S02 | `env_names` | 후보 이름 54개 | `os.environ.get(name)`처럼 이름을 인자로 받는 함수가 있습니다. 부르는 곳을 따라가 이름을 모두 적었지만 규칙대로 후보로 뒀습니다. |
| S03 | `version` | `3.12` | `.python-version`은 `3.12`, `pyproject.toml`은 `>=3.12`입니다. 서로 어긋나지 않아 앞의 값으로 확정했습니다. |
| S04 | `db_candidates` | `mysql`, `redis` | DB 주소는 환경변수로 바꿀 수 있습니다. 설치하는 드라이버가 MySQL용 하나라 `mysql`로 확정했습니다. `redis`는 설정에 접속 주소가 있고(`app/config.py:19`) 코드가 접속해서(`app/core/circuit_breaker.py:31`) 함께 확정했습니다. |
| S04 | `env_names` | 이름 61개 | `Settings` 클래스의 필드 이름을 환경변수 이름으로 적었습니다. 생성된 시험 스크립트 안에서 읽는 이름은 넣지 않았습니다. |
| S06 | `port` | 미확인 (명령에 포트 없음) | `Procfile`의 명령에 포트가 없습니다. `app.py:9`의 8000은 개발용 실행에서만 씁니다. |
| S06 | `db_candidates` | `sqlite` | DB 주소는 환경변수로 바꿀 수 있습니다. 다른 DB 드라이버가 없어 `sqlite`로 확정했습니다. |
| S06 | `start_command` | 미확인 (`Dockerfile`과 `scripts.start`에 명령 없음) | `Procfile`에 명령이 있지만 지시문이 보라고 한 자리가 아니라 미확인으로 뒀습니다. |
| S07 | `entry` | 후보 `app.py`, `wsgi:application` (근거끼리 다름) | 자체 설치용(`app.py`)과 클라우드용(`wsgi:application`) 실행 방법이 둘 다 있습니다. |
| S07 | `port` | 후보 `5000`, `8080` (근거끼리 다름) | 실행 방법에 따라 포트가 다릅니다. |
| S07 | `db_candidates` | `postgres` | 클라우드 방식에서만 PostgreSQL에 연결합니다. |
| S07 | `env_names` | 후보 이름 42개 | 이름을 인자로 받는 함수가 있습니다. 부르는 곳을 따라가 이름을 모두 적었지만 규칙대로 후보로 뒀습니다. |
| S08 | `start_command` | `gunicorn --worker-class=eventlet --workers=2 --bind=0.0.0.0:5000 --preload wsgi:app` (docker) | Dockerfile이 `install/docker/`에 있습니다. 분석기가 서비스 폴더 바로 아래의 `Dockerfile`만 찾으면 놓칩니다. |
| S09 | `version` | 후보 `3.7.2`, `3.6`, `3.7` (근거끼리 다름) | `runtime.txt`와 두 Dockerfile의 값이 다릅니다. |
| S09 | `port` | 미확인 (`EXPOSE`만 있음) | `-b 0.0.0.0`에 포트가 없습니다. gunicorn의 기본 포트는 추정하지 않았습니다. |
| S09 | `env_names` | 후보 이름 36개 | `docker/gunicorn.conf.py:3`이 `GUNICORN_`으로 시작하는 환경변수를 모두 읽습니다. |
| S09 | `start_command` | 미확인 (셸 스크립트로 시작) | 운영용과 개발용 Dockerfile이 모두 셸 스크립트로 시작합니다. |
| S10 | `version` | `3.14` | `.python-version`은 `3.14`, `pyproject.toml`은 `>=3.14`입니다. 서로 어긋나지 않아 앞의 값으로 확정했습니다. |
| S10 | `entry` | 후보 `databus.asgi:application`, `manage.py` (근거끼리 다름) | 개발 단계는 `manage.py`, 운영 단계는 `databus.asgi:application`을 띄웁니다. |
| S10 | `start_command` | 미확인 (셸 스크립트로 시작) | Dockerfile의 마지막 단계는 서버가 아니라 Celery 예약 작업입니다. 시작은 모두 셸 스크립트를 거칩니다. |
| S10 | `env_names` | 이름 34개 | 시작 셸 스크립트가 읽는 이름을 넣었습니다. |
| S11 | `entry` | 후보 `manage.py`, `pyarweb.wsgi:application` (근거끼리 다름) | 실행 명령은 compose의 `manage.py`뿐이지만 gunicorn 설정 파일과 WSGI 설정이 따로 있어 둘 다 후보로 뒀습니다. |
| S11 | `start_command` | 미확인 (`Dockerfile`과 `scripts.start`에 명령 없음) | compose에 명령이 있지만 지시문이 보라고 한 자리가 아니라 미확인으로 뒀습니다. |
| S12 | `port` | 후보 `8000` (환경변수 기본값) | 포트가 `GUNICORN_CMD_ARGS` 환경변수에 들어 있습니다. |
| S12 | `build_command` | 미확인 (설치 외의 빌드 단계가 있음) | 설치 뒤에 번역 파일을 만드는 `manage.py compilemessages`가 있습니다. 빌드 명령으로 볼지 정해지지 않아 미확인으로 뒀습니다. |
| S13 | `env_names` | 이름 12개 | 설치를 돕는 `scripts/setup.js`가 읽는 `npm_execpath`를 넣었습니다. `app.js:153`은 `process.env[key]`지만 바로 위 152줄에 이름이 적혀 있어 확정했습니다. |
| S14 | `framework` | 후보 `express`, `next` (프레임워크가 둘) | 시작 파일이 Express와 Next.js를 함께 띄웁니다. |
| S14 | `entry` | `server/server.ts` | 운영에서 실행하는 것은 `dist/server/server.js`입니다. 빌드 명령이 쓰는 `tsconfig-server.json`의 `outDir`가 `dist`라 원본과 이어져 확정했습니다. |
| S14 | `db_candidates` | 후보 `firebase` | 이 서비스의 DB가 아니라 Hacker News가 공개한 Firebase DB를 읽습니다. |
| S14 | `build_command` | 후보 `npm run build:prod`, `npm run build` (근거끼리 다름) | Dockerfile은 `npm run build:prod`를, `package.json`의 `build`는 `npm run build`를 가리킵니다. 명시된 빌드 명령이 서로 다르면 후보로 적는 [빌드 결과 형식](../../../docs/02_technical-design/CPC-417-B-도구인자-빌드결과-초안-20261224.md)의 기준을 따랐습니다. `build:prod`가 안에서 `build`를 부르지만, 채점기는 둘을 다른 답으로 셉니다. |
| S14 | `start_command` | 후보 `nodemon` (script) (한쪽에서만 명령을 얻음) | Dockerfile은 `npm run start:prod`로 시작합니다. 지시문이 따라가라고 한 것은 `npm start`뿐이라 Docker 쪽은 넣지 않고 `scripts.start`의 명령만 후보로 뒀습니다. |
| S15 | `entry` | `src/app.js` | 실행하는 것은 `dist/app.js`입니다. 빌드 명령 `babel src --out-dir dist`로 원본과 이어져 확정했습니다. |
| S15 | `build_tool` | 후보 `npm` (잠금 파일이 서비스 폴더 밖에 있음) | `yarn.lock`이 저장소 최상위에만 있습니다. 서비스 폴더 안에는 `npm run build`만 보여 `npm`을 후보로 뒀습니다. |
| S16 | `build_tool` | 후보 `yarn`, `npm` (근거끼리 다름) | 잠금 파일은 yarn인데 Dockerfile은 npm으로 설치합니다. |
| S16 | `start_command` | 후보 `pm2-runtime npm start` (docker), `cross-env NODE_ENV=prod node src/index.js` (script) (두 근거가 다름) | `cross-env`와 `pm2-runtime`을 명령에 그대로 뒀습니다. |
| S17 | `db_candidates` | `h2` | PostgreSQL은 드라이버만 있고 연결 설정이 없어 `h2`만 적었습니다. |
| S17 | `start_command` | 미확인 (명령 안에 환경변수 치환) | `sh -c` 안에 `${PORT:-8080}` 치환이 있습니다. |
| S18 | `version` | `11` | Kotlin의 버전(1.3.50)이 아니라 `java.version`을 적었습니다. |
| S18 | `env_names` | `MVNW_PASSWORD`, `MVNW_USERNAME` | 서비스가 아니라 Maven 내려받기 도우미(`.mvn/wrapper`)가 읽는 이름입니다. |
| S18 | `build_command` | 미확인 (빌드만 하는 명령이 없음) | jar를 만드는 명령이 CI의 `./mvnw clean verify sonar:sonar …`에만 있고 코드 품질 검사와 섞여 있습니다. |
| S19 | `env_names` | `JAVA_OPTS` | Dockerfile의 시작 명령이 읽는 이름입니다. 코드가 읽는 이름은 없습니다. |
| S20 | `version` | 후보 `8` (버전이 Dockerfile에만 있음) | `java.version`은 서비스 폴더 밖의 최상위 `pom.xml`에 있습니다. 폴더 안에는 Docker 이미지 태그(8)만 있습니다. |
| S20 | `db_candidates` | `mysql` | H2는 의존성과 조회 코드만 있고 연결 설정이 없어 `mysql`만 적었습니다. |
| S20 | `build_command` | 미확인 (빌드 명령 없음) | Dockerfile이 미리 만든 jar를 복사합니다. 서비스 폴더 안에는 그 jar를 만드는 명령이 없습니다. |

## 서비스별 초안

### [S01 MarketSquare/robotframework-webservice](https://github.com/MarketSquare/robotframework-webservice/tree/13e51bf0a343d44afcc85e82b89619e95f3fab12)

| 칸 | 초안 | 근거 |
|---|---|---|
| 서버인가 `is_server` | `True` | [docker-entrypoint.sh:9](https://github.com/MarketSquare/robotframework-webservice/blob/13e51bf0a343d44afcc85e82b89619e95f3fab12/docker-entrypoint.sh#L9), [src/RobotFrameworkService/main.py:111-114](https://github.com/MarketSquare/robotframework-webservice/blob/13e51bf0a343d44afcc85e82b89619e95f3fab12/src/RobotFrameworkService/main.py#L111-L114) |
| 언어 `language` | `python` | [pyproject.toml:11](https://github.com/MarketSquare/robotframework-webservice/blob/13e51bf0a343d44afcc85e82b89619e95f3fab12/pyproject.toml#L11), [docker-entrypoint.sh:9](https://github.com/MarketSquare/robotframework-webservice/blob/13e51bf0a343d44afcc85e82b89619e95f3fab12/docker-entrypoint.sh#L9) |
| 언어 버전 `version` | 후보 `3.13`, `>=3.10`, `3.14` (근거끼리 다름) | [.python-version:1](https://github.com/MarketSquare/robotframework-webservice/blob/13e51bf0a343d44afcc85e82b89619e95f3fab12/.python-version#L1), [pyproject.toml:11](https://github.com/MarketSquare/robotframework-webservice/blob/13e51bf0a343d44afcc85e82b89619e95f3fab12/pyproject.toml#L11), [Dockerfile:1](https://github.com/MarketSquare/robotframework-webservice/blob/13e51bf0a343d44afcc85e82b89619e95f3fab12/Dockerfile#L1) |
| 프레임워크 `framework` | `fastapi` | [src/RobotFrameworkService/main.py:7](https://github.com/MarketSquare/robotframework-webservice/blob/13e51bf0a343d44afcc85e82b89619e95f3fab12/src/RobotFrameworkService/main.py#L7), [src/RobotFrameworkService/main.py:27](https://github.com/MarketSquare/robotframework-webservice/blob/13e51bf0a343d44afcc85e82b89619e95f3fab12/src/RobotFrameworkService/main.py#L27), [pyproject.toml:28](https://github.com/MarketSquare/robotframework-webservice/blob/13e51bf0a343d44afcc85e82b89619e95f3fab12/pyproject.toml#L28) |
| 시작 파일 `entry` | 후보 `src/RobotFrameworkService/main.py` (PyPI 패키지를 설치해 실행함) | [docker-entrypoint.sh:9](https://github.com/MarketSquare/robotframework-webservice/blob/13e51bf0a343d44afcc85e82b89619e95f3fab12/docker-entrypoint.sh#L9), [Dockerfile:10](https://github.com/MarketSquare/robotframework-webservice/blob/13e51bf0a343d44afcc85e82b89619e95f3fab12/Dockerfile#L10), [pyproject.toml:48](https://github.com/MarketSquare/robotframework-webservice/blob/13e51bf0a343d44afcc85e82b89619e95f3fab12/pyproject.toml#L48), [src/RobotFrameworkService/main.py:72](https://github.com/MarketSquare/robotframework-webservice/blob/13e51bf0a343d44afcc85e82b89619e95f3fab12/src/RobotFrameworkService/main.py#L72) |
| 포트 `port` | 후보 `5003` (환경변수 기본값) | [Dockerfile:5](https://github.com/MarketSquare/robotframework-webservice/blob/13e51bf0a343d44afcc85e82b89619e95f3fab12/Dockerfile#L5), [docker-entrypoint.sh:9](https://github.com/MarketSquare/robotframework-webservice/blob/13e51bf0a343d44afcc85e82b89619e95f3fab12/docker-entrypoint.sh#L9), [src/RobotFrameworkService/main.py:90](https://github.com/MarketSquare/robotframework-webservice/blob/13e51bf0a343d44afcc85e82b89619e95f3fab12/src/RobotFrameworkService/main.py#L90) |
| 환경변수 이름 `env_names` | `PORT`, `RFS_PORT`, `SUITE_FOLDER`, `VARIABLE_FILES` | [docker-entrypoint.sh:3-4](https://github.com/MarketSquare/robotframework-webservice/blob/13e51bf0a343d44afcc85e82b89619e95f3fab12/docker-entrypoint.sh#L3-L4), [docker-entrypoint.sh:9](https://github.com/MarketSquare/robotframework-webservice/blob/13e51bf0a343d44afcc85e82b89619e95f3fab12/docker-entrypoint.sh#L9), [src/RobotFrameworkService/main.py:90](https://github.com/MarketSquare/robotframework-webservice/blob/13e51bf0a343d44afcc85e82b89619e95f3fab12/src/RobotFrameworkService/main.py#L90) |
| DB `db_candidates` | 해당 없음 (DB 없음) | — |
| 빌드 도구 `build_tool` | 후보 `uv`, `pip` (근거끼리 다름) | [uv.lock:1](https://github.com/MarketSquare/robotframework-webservice/blob/13e51bf0a343d44afcc85e82b89619e95f3fab12/uv.lock#L1), [Dockerfile:10](https://github.com/MarketSquare/robotframework-webservice/blob/13e51bf0a343d44afcc85e82b89619e95f3fab12/Dockerfile#L10) |
| 빌드 명령 `build_command` | 해당 없음 (설치 명령만 있음) | [Dockerfile:10](https://github.com/MarketSquare/robotframework-webservice/blob/13e51bf0a343d44afcc85e82b89619e95f3fab12/Dockerfile#L10), [docker-entrypoint.sh:9](https://github.com/MarketSquare/robotframework-webservice/blob/13e51bf0a343d44afcc85e82b89619e95f3fab12/docker-entrypoint.sh#L9) |
| 시작 명령 `start_command` | 미확인 (셸 스크립트로 시작) | [Dockerfile:16](https://github.com/MarketSquare/robotframework-webservice/blob/13e51bf0a343d44afcc85e82b89619e95f3fab12/Dockerfile#L16), [docker-entrypoint.sh:9](https://github.com/MarketSquare/robotframework-webservice/blob/13e51bf0a343d44afcc85e82b89619e95f3fab12/docker-entrypoint.sh#L9) |

### [S02 f3rb123/beetle](https://github.com/f3rb123/beetle/tree/1b0f7ae54f1ecfddfff1ff96ffc187461f23879a/backend)

| 칸 | 초안 | 근거 |
|---|---|---|
| 서버인가 `is_server` | `True` | [Dockerfile:61](https://github.com/f3rb123/beetle/blob/1b0f7ae54f1ecfddfff1ff96ffc187461f23879a/backend/Dockerfile#L61), [main.py:152](https://github.com/f3rb123/beetle/blob/1b0f7ae54f1ecfddfff1ff96ffc187461f23879a/backend/main.py#L152) |
| 언어 `language` | `python` | [Dockerfile:61](https://github.com/f3rb123/beetle/blob/1b0f7ae54f1ecfddfff1ff96ffc187461f23879a/backend/Dockerfile#L61), [requirements.txt:1](https://github.com/f3rb123/beetle/blob/1b0f7ae54f1ecfddfff1ff96ffc187461f23879a/backend/requirements.txt#L1) |
| 언어 버전 `version` | 후보 `3.11` (버전이 Dockerfile에만 있음) | [Dockerfile:1](https://github.com/f3rb123/beetle/blob/1b0f7ae54f1ecfddfff1ff96ffc187461f23879a/backend/Dockerfile#L1) |
| 프레임워크 `framework` | `fastapi` | [main.py:26](https://github.com/f3rb123/beetle/blob/1b0f7ae54f1ecfddfff1ff96ffc187461f23879a/backend/main.py#L26), [main.py:152](https://github.com/f3rb123/beetle/blob/1b0f7ae54f1ecfddfff1ff96ffc187461f23879a/backend/main.py#L152), [requirements.txt:1](https://github.com/f3rb123/beetle/blob/1b0f7ae54f1ecfddfff1ff96ffc187461f23879a/backend/requirements.txt#L1) |
| 시작 파일 `entry` | `main:app` | [Dockerfile:61](https://github.com/f3rb123/beetle/blob/1b0f7ae54f1ecfddfff1ff96ffc187461f23879a/backend/Dockerfile#L61), [main.py:152](https://github.com/f3rb123/beetle/blob/1b0f7ae54f1ecfddfff1ff96ffc187461f23879a/backend/main.py#L152) |
| 포트 `port` | `9005` | [Dockerfile:61](https://github.com/f3rb123/beetle/blob/1b0f7ae54f1ecfddfff1ff96ffc187461f23879a/backend/Dockerfile#L61) |
| 환경변수 이름 `env_names` | 후보 `ANTHROPIC_API_KEY`, `APKTOOL_PATH`, `CORTEX_ADMIN_PASSWORD`, `CORTEX_ADMIN_USERNAME`, `CORTEX_AI_MODEL`, `CORTEX_AI_PROVIDER`, `CORTEX_ALLOW_ANONYMOUS`, `CORTEX_BENCHMARK`, `CORTEX_BENCHMARK_APK_DIR`, `CORTEX_BENCHMARK_OUT`, `CORTEX_BUG_BOUNTY_MODE`, `CORTEX_CORPUS_TEXT_BUDGET_MB`, `CORTEX_CORS_ORIGINS`, `CORTEX_DATA_DIR`, `CORTEX_DISABLE_LIVE_CHECKS`, `CORTEX_ENABLE_CLOUD_CORRELATION`, `CORTEX_ENABLE_CLOUD_INTELLIGENCE`, `CORTEX_ENABLE_SECRET_VALIDATION`, `CORTEX_EVIDENCE_MAX_FILES`, `CORTEX_EVIDENCE_MAX_FILE_BYTES`, `CORTEX_JADX_HEAP`, `CORTEX_JADX_MAX_MB`, `CORTEX_JADX_STATE_DIR`, `CORTEX_JADX_THREADS`, `CORTEX_JADX_TIMEOUT`, `CORTEX_JWT_EXPIRE_HOURS`, `CORTEX_JWT_SECRET`, `CORTEX_MAX_CONCURRENT_SCANS`, `CORTEX_PERSIST_BINARY_READ_BYTES`, `CORTEX_PERSIST_MAX_BINARY_BYTES`, `CORTEX_PERSIST_MAX_BYTES`, `CORTEX_PERSIST_MAX_FILES`, `CORTEX_SAST_MAX_FILES`, `CORTEX_SAST_MAX_FILE_BYTES`, `CORTEX_SCAN_DIR`, `CORTEX_SCAN_TTL`, `CORTEX_SEMGREP_CONFIG_FILE`, `CORTEX_SEMGREP_DISABLE_PACKS`, `CORTEX_SEMGREP_EXTRA_CONFIG`, `CORTEX_SEMGREP_FILE_TIMEOUT`, `CORTEX_SEMGREP_MAX_FINDINGS`, `CORTEX_SEMGREP_PACKS`, `CORTEX_SEMGREP_TIMEOUT`, `CORTEX_WEBHOOKS_ALLOW_INTERNAL`, `DEEPSEEK_API_KEY`, `GEMINI_API_KEY`, `JADX_PATH`, `JAVA_OPTS`, `LOGURU_LEVEL`, `OLLAMA_HOST`, `OPENAI_API_KEY`, `REPORT_DIR`, `UPLOAD_DIR`, `VIRUSTOTAL_API_KEY` (이름을 알 수 없는 접근이 있음) | [ai_enrichment.py:40](https://github.com/f3rb123/beetle/blob/1b0f7ae54f1ecfddfff1ff96ffc187461f23879a/backend/ai_enrichment.py#L40), [decompiler.py:19](https://github.com/f3rb123/beetle/blob/1b0f7ae54f1ecfddfff1ff96ffc187461f23879a/backend/decompiler.py#L19), [auth.py:141](https://github.com/f3rb123/beetle/blob/1b0f7ae54f1ecfddfff1ff96ffc187461f23879a/backend/auth.py#L141), [auth.py:140](https://github.com/f3rb123/beetle/blob/1b0f7ae54f1ecfddfff1ff96ffc187461f23879a/backend/auth.py#L140), [ai_enrichment.py:33](https://github.com/f3rb123/beetle/blob/1b0f7ae54f1ecfddfff1ff96ffc187461f23879a/backend/ai_enrichment.py#L33), [analyzers/providers/__init__.py:44](https://github.com/f3rb123/beetle/blob/1b0f7ae54f1ecfddfff1ff96ffc187461f23879a/backend/analyzers/providers/__init__.py#L44), 그 밖의 47줄은 [`S02.json`](answers/S02.json) |
| DB `db_candidates` | `sqlite` | [database.py:5](https://github.com/f3rb123/beetle/blob/1b0f7ae54f1ecfddfff1ff96ffc187461f23879a/backend/database.py#L5), [database.py:39](https://github.com/f3rb123/beetle/blob/1b0f7ae54f1ecfddfff1ff96ffc187461f23879a/backend/database.py#L39) |
| 빌드 도구 `build_tool` | `pip` | [Dockerfile:36](https://github.com/f3rb123/beetle/blob/1b0f7ae54f1ecfddfff1ff96ffc187461f23879a/backend/Dockerfile#L36) |
| 빌드 명령 `build_command` | 해당 없음 (설치 명령만 있음) | [Dockerfile:36](https://github.com/f3rb123/beetle/blob/1b0f7ae54f1ecfddfff1ff96ffc187461f23879a/backend/Dockerfile#L36) |
| 시작 명령 `start_command` | `uvicorn main:app --host 0.0.0.0 --port 9005` (docker) | [Dockerfile:61](https://github.com/f3rb123/beetle/blob/1b0f7ae54f1ecfddfff1ff96ffc187461f23879a/backend/Dockerfile#L61) |

### [S03 blueswen/fastapi-observability](https://github.com/blueswen/fastapi-observability/tree/2764dba3e8b9f2ad692eb5377db988414201940d/fastapi_app)

| 칸 | 초안 | 근거 |
|---|---|---|
| 서버인가 `is_server` | `True` | [Dockerfile:11](https://github.com/blueswen/fastapi-observability/blob/2764dba3e8b9f2ad692eb5377db988414201940d/fastapi_app/Dockerfile#L11), [main.py:112-118](https://github.com/blueswen/fastapi-observability/blob/2764dba3e8b9f2ad692eb5377db988414201940d/fastapi_app/main.py#L112-L118) |
| 언어 `language` | `python` | [Dockerfile:11](https://github.com/blueswen/fastapi-observability/blob/2764dba3e8b9f2ad692eb5377db988414201940d/fastapi_app/Dockerfile#L11), [pyproject.toml:6](https://github.com/blueswen/fastapi-observability/blob/2764dba3e8b9f2ad692eb5377db988414201940d/fastapi_app/pyproject.toml#L6) |
| 언어 버전 `version` | `3.12` | [.python-version:1](https://github.com/blueswen/fastapi-observability/blob/2764dba3e8b9f2ad692eb5377db988414201940d/fastapi_app/.python-version#L1), [pyproject.toml:6](https://github.com/blueswen/fastapi-observability/blob/2764dba3e8b9f2ad692eb5377db988414201940d/fastapi_app/pyproject.toml#L6) |
| 프레임워크 `framework` | `fastapi` | [main.py:9](https://github.com/blueswen/fastapi-observability/blob/2764dba3e8b9f2ad692eb5377db988414201940d/fastapi_app/main.py#L9), [main.py:20](https://github.com/blueswen/fastapi-observability/blob/2764dba3e8b9f2ad692eb5377db988414201940d/fastapi_app/main.py#L20), [pyproject.toml:8](https://github.com/blueswen/fastapi-observability/blob/2764dba3e8b9f2ad692eb5377db988414201940d/fastapi_app/pyproject.toml#L8) |
| 시작 파일 `entry` | `main.py` | [Dockerfile:11](https://github.com/blueswen/fastapi-observability/blob/2764dba3e8b9f2ad692eb5377db988414201940d/fastapi_app/Dockerfile#L11), [main.py:112](https://github.com/blueswen/fastapi-observability/blob/2764dba3e8b9f2ad692eb5377db988414201940d/fastapi_app/main.py#L112) |
| 포트 `port` | 후보 `8000` (환경변수 기본값) | [main.py:14](https://github.com/blueswen/fastapi-observability/blob/2764dba3e8b9f2ad692eb5377db988414201940d/fastapi_app/main.py#L14), [main.py:118](https://github.com/blueswen/fastapi-observability/blob/2764dba3e8b9f2ad692eb5377db988414201940d/fastapi_app/main.py#L118) |
| 환경변수 이름 `env_names` | `APP_NAME`, `EXPOSE_PORT`, `OTLP_GRPC_ENDPOINT`, `TARGET_ONE_HOST`, `TARGET_TWO_HOST` | [main.py:13-15](https://github.com/blueswen/fastapi-observability/blob/2764dba3e8b9f2ad692eb5377db988414201940d/fastapi_app/main.py#L13-L15), [main.py:17-18](https://github.com/blueswen/fastapi-observability/blob/2764dba3e8b9f2ad692eb5377db988414201940d/fastapi_app/main.py#L17-L18) |
| DB `db_candidates` | 해당 없음 (DB 없음) | — |
| 빌드 도구 `build_tool` | `uv` | [uv.lock:1](https://github.com/blueswen/fastapi-observability/blob/2764dba3e8b9f2ad692eb5377db988414201940d/fastapi_app/uv.lock#L1), [Dockerfile:7](https://github.com/blueswen/fastapi-observability/blob/2764dba3e8b9f2ad692eb5377db988414201940d/fastapi_app/Dockerfile#L7) |
| 빌드 명령 `build_command` | 해당 없음 (설치 명령만 있음) | [Dockerfile:7](https://github.com/blueswen/fastapi-observability/blob/2764dba3e8b9f2ad692eb5377db988414201940d/fastapi_app/Dockerfile#L7) |
| 시작 명령 `start_command` | `python main.py` (docker) | [Dockerfile:11](https://github.com/blueswen/fastapi-observability/blob/2764dba3e8b9f2ad692eb5377db988414201940d/fastapi_app/Dockerfile#L11) |

### [S04 Echoxiawan/Astra](https://github.com/Echoxiawan/Astra/tree/eb9ca2b7747a75002153a6bd800a504dd06f64c9/backend)

| 칸 | 초안 | 근거 |
|---|---|---|
| 서버인가 `is_server` | `True` | [Dockerfile:27](https://github.com/Echoxiawan/Astra/blob/eb9ca2b7747a75002153a6bd800a504dd06f64c9/backend/Dockerfile#L27), [app/main.py:34](https://github.com/Echoxiawan/Astra/blob/eb9ca2b7747a75002153a6bd800a504dd06f64c9/backend/app/main.py#L34) |
| 언어 `language` | `python` | [Dockerfile:27](https://github.com/Echoxiawan/Astra/blob/eb9ca2b7747a75002153a6bd800a504dd06f64c9/backend/Dockerfile#L27), [pyproject.toml:5](https://github.com/Echoxiawan/Astra/blob/eb9ca2b7747a75002153a6bd800a504dd06f64c9/backend/pyproject.toml#L5) |
| 언어 버전 `version` | `>=3.10` | [pyproject.toml:5](https://github.com/Echoxiawan/Astra/blob/eb9ca2b7747a75002153a6bd800a504dd06f64c9/backend/pyproject.toml#L5) |
| 프레임워크 `framework` | `fastapi` | [app/main.py:4](https://github.com/Echoxiawan/Astra/blob/eb9ca2b7747a75002153a6bd800a504dd06f64c9/backend/app/main.py#L4), [app/main.py:34](https://github.com/Echoxiawan/Astra/blob/eb9ca2b7747a75002153a6bd800a504dd06f64c9/backend/app/main.py#L34), [requirements.txt:2](https://github.com/Echoxiawan/Astra/blob/eb9ca2b7747a75002153a6bd800a504dd06f64c9/backend/requirements.txt#L2) |
| 시작 파일 `entry` | `app.main:app` | [Dockerfile:27](https://github.com/Echoxiawan/Astra/blob/eb9ca2b7747a75002153a6bd800a504dd06f64c9/backend/Dockerfile#L27), [app/main.py:34](https://github.com/Echoxiawan/Astra/blob/eb9ca2b7747a75002153a6bd800a504dd06f64c9/backend/app/main.py#L34) |
| 포트 `port` | `8000` | [Dockerfile:27](https://github.com/Echoxiawan/Astra/blob/eb9ca2b7747a75002153a6bd800a504dd06f64c9/backend/Dockerfile#L27) |
| 환경변수 이름 `env_names` | `AI_AUTO_DISMISS_POPUP`, `AI_IMAGE_MODE`, `AI_MAX_CONSECUTIVE_FAILURES`, `AI_MAX_TOTAL_FAILURES`, `AI_PROVIDER_EXHAUSTION_SCOPE`, `AI_PROVIDER_PLAN_TTL_SECONDS`, `AI_PROVIDER_TIMEZONE`, `AI_REASONING_EFFORT`, `AI_TIMEOUT`, `ANDROID_CHROMEDRIVER_AUTODOWNLOAD`, `ANDROID_CHROMEDRIVER_DIR`, `ANDROID_CHROMEDRIVER_MAPPING_FILE`, `APP_NAME`, `BACKEND_HOST`, `BACKEND_PORT`, `BASE_URL`, `CELERY_BROKER_URL`, `CELERY_LOG_FILE`, `CELERY_QUEUE_NAMESPACE`, `CELERY_RESULT_BACKEND`, `DATABASE_URL`, `DB_ECHO`, `DEBUG`, `DEFAULT_APPIUM_URL`, `DEVICE_SYNC_INTERVAL`, `HOST`, `IOS_KEYCHAIN_PASSWORD`, `IOS_WEBVIEW_CONNECT_TIMEOUT`, `IOS_XCODE_ORG_ID`, `IOS_XCODE_SIGNING_ID`, `JWT_ALGORITHM`, `JWT_EXPIRE_MINUTES`, `JWT_SECRET_KEY`, `LDAP_ADMIN_DN`, `LDAP_ADMIN_PASSWORD`, `LDAP_BASE_DN`, `LDAP_SERVER`, `LOCAL_STORAGE_DIR`, `LOCAL_STORAGE_FALLBACK`, `OPENAI_API_BASE`, `OPENAI_API_KEY`, `OPENAI_CONFIGS`, `OPENAI_MODEL`, `OSS_ACCESS_KEY_ID`, `OSS_ACCESS_KEY_SECRET`, `OSS_BASE_PATH`, `OSS_BUCKET_NAME`, `OSS_CDN_DOMAIN`, `OSS_DISABLE_SSL_VERIFY`, `OSS_ENDPOINT`, `OSS_ICON_PREFIX`, `OSS_PACKAGE_PREFIX`, `OSS_REGION`, `OSS_SCREENSHOT_PREFIX`, `OSS_TESTCASE_PREFIX`, `PLAYWRIGHT_SERVER_URL`, `PORT`, `REDIS_URL`, `RSA_KEY_DIR`, `TEST_USERS`, `WEB_STORAGE_STATE_DIR` | [app/config.py:60](https://github.com/Echoxiawan/Astra/blob/eb9ca2b7747a75002153a6bd800a504dd06f64c9/backend/app/config.py#L60), [app/config.py:61](https://github.com/Echoxiawan/Astra/blob/eb9ca2b7747a75002153a6bd800a504dd06f64c9/backend/app/config.py#L61), [app/config.py:196](https://github.com/Echoxiawan/Astra/blob/eb9ca2b7747a75002153a6bd800a504dd06f64c9/backend/app/config.py#L196), [app/config.py:197](https://github.com/Echoxiawan/Astra/blob/eb9ca2b7747a75002153a6bd800a504dd06f64c9/backend/app/config.py#L197), [app/config.py:41](https://github.com/Echoxiawan/Astra/blob/eb9ca2b7747a75002153a6bd800a504dd06f64c9/backend/app/config.py#L41), [app/config.py:51](https://github.com/Echoxiawan/Astra/blob/eb9ca2b7747a75002153a6bd800a504dd06f64c9/backend/app/config.py#L51), 그 밖의 55줄은 [`S04.json`](answers/S04.json) |
| DB `db_candidates` | `mysql`, `redis` | [app/config.py:15](https://github.com/Echoxiawan/Astra/blob/eb9ca2b7747a75002153a6bd800a504dd06f64c9/backend/app/config.py#L15), [app/database.py:5-6](https://github.com/Echoxiawan/Astra/blob/eb9ca2b7747a75002153a6bd800a504dd06f64c9/backend/app/database.py#L5-L6), [requirements.txt:8](https://github.com/Echoxiawan/Astra/blob/eb9ca2b7747a75002153a6bd800a504dd06f64c9/backend/requirements.txt#L8), [app/config.py:19](https://github.com/Echoxiawan/Astra/blob/eb9ca2b7747a75002153a6bd800a504dd06f64c9/backend/app/config.py#L19), [app/core/circuit_breaker.py:31](https://github.com/Echoxiawan/Astra/blob/eb9ca2b7747a75002153a6bd800a504dd06f64c9/backend/app/core/circuit_breaker.py#L31) |
| 빌드 도구 `build_tool` | `pip` | [Dockerfile:8](https://github.com/Echoxiawan/Astra/blob/eb9ca2b7747a75002153a6bd800a504dd06f64c9/backend/Dockerfile#L8) |
| 빌드 명령 `build_command` | 해당 없음 (설치 명령만 있음) | [Dockerfile:8](https://github.com/Echoxiawan/Astra/blob/eb9ca2b7747a75002153a6bd800a504dd06f64c9/backend/Dockerfile#L8) |
| 시작 명령 `start_command` | `uvicorn app.main:app --host 0.0.0.0 --port 8000` (docker) | [Dockerfile:27](https://github.com/Echoxiawan/Astra/blob/eb9ca2b7747a75002153a6bd800a504dd06f64c9/backend/Dockerfile#L27) |

### [S05 schenkd/nginx-ui](https://github.com/schenkd/nginx-ui/tree/8c12f54d381aa6dee6e8bd683036beaaddc96eca)

| 칸 | 초안 | 근거 |
|---|---|---|
| 서버인가 `is_server` | `True` | [Dockerfile:14-15](https://github.com/schenkd/nginx-ui/blob/8c12f54d381aa6dee6e8bd683036beaaddc96eca/Dockerfile#L14-L15), [wsgi.py:5](https://github.com/schenkd/nginx-ui/blob/8c12f54d381aa6dee6e8bd683036beaaddc96eca/wsgi.py#L5) |
| 언어 `language` | `python` | [requirements.txt:1-9](https://github.com/schenkd/nginx-ui/blob/8c12f54d381aa6dee6e8bd683036beaaddc96eca/requirements.txt#L1-L9), [Dockerfile:15](https://github.com/schenkd/nginx-ui/blob/8c12f54d381aa6dee6e8bd683036beaaddc96eca/Dockerfile#L15) |
| 언어 버전 `version` | 후보 `3.7` (버전이 Dockerfile에만 있음) | [Dockerfile:1](https://github.com/schenkd/nginx-ui/blob/8c12f54d381aa6dee6e8bd683036beaaddc96eca/Dockerfile#L1) |
| 프레임워크 `framework` | `flask` | [app/__init__.py:1](https://github.com/schenkd/nginx-ui/blob/8c12f54d381aa6dee6e8bd683036beaaddc96eca/app/__init__.py#L1), [app/__init__.py:10](https://github.com/schenkd/nginx-ui/blob/8c12f54d381aa6dee6e8bd683036beaaddc96eca/app/__init__.py#L10), [requirements.txt:2](https://github.com/schenkd/nginx-ui/blob/8c12f54d381aa6dee6e8bd683036beaaddc96eca/requirements.txt#L2) |
| 시작 파일 `entry` | `wsgi:app` | [Dockerfile:14-15](https://github.com/schenkd/nginx-ui/blob/8c12f54d381aa6dee6e8bd683036beaaddc96eca/Dockerfile#L14-L15), [wsgi.py:5](https://github.com/schenkd/nginx-ui/blob/8c12f54d381aa6dee6e8bd683036beaaddc96eca/wsgi.py#L5) |
| 포트 `port` | `8080` | [Dockerfile:15](https://github.com/schenkd/nginx-ui/blob/8c12f54d381aa6dee6e8bd683036beaaddc96eca/Dockerfile#L15) |
| 환경변수 이름 `env_names` | `FLASK_CONFIG` | [wsgi.py:5](https://github.com/schenkd/nginx-ui/blob/8c12f54d381aa6dee6e8bd683036beaaddc96eca/wsgi.py#L5) |
| DB `db_candidates` | 해당 없음 (DB 없음) | — |
| 빌드 도구 `build_tool` | `pip` | [Dockerfile:5](https://github.com/schenkd/nginx-ui/blob/8c12f54d381aa6dee6e8bd683036beaaddc96eca/Dockerfile#L5) |
| 빌드 명령 `build_command` | 해당 없음 (설치 명령만 있음) | [Dockerfile:5](https://github.com/schenkd/nginx-ui/blob/8c12f54d381aa6dee6e8bd683036beaaddc96eca/Dockerfile#L5) |
| 시작 명령 `start_command` | `uwsgi --http 0.0.0.0:8080 --wsgi-file wsgi.py --callable app --processes 1 --threads 8` (docker) | [Dockerfile:14-15](https://github.com/schenkd/nginx-ui/blob/8c12f54d381aa6dee6e8bd683036beaaddc96eca/Dockerfile#L14-L15) |

### [S06 projjal1/Pinterest-Flask](https://github.com/projjal1/Pinterest-Flask/tree/952df475a85fbb6509d8d73623c938c7d3bb5e34)

| 칸 | 초안 | 근거 |
|---|---|---|
| 서버인가 `is_server` | `True` | [Procfile:1](https://github.com/projjal1/Pinterest-Flask/blob/952df475a85fbb6509d8d73623c938c7d3bb5e34/Procfile#L1), [wsgi.py:1](https://github.com/projjal1/Pinterest-Flask/blob/952df475a85fbb6509d8d73623c938c7d3bb5e34/wsgi.py#L1) |
| 언어 `language` | `python` | [Procfile:1](https://github.com/projjal1/Pinterest-Flask/blob/952df475a85fbb6509d8d73623c938c7d3bb5e34/Procfile#L1), [requirements.txt:1](https://github.com/projjal1/Pinterest-Flask/blob/952df475a85fbb6509d8d73623c938c7d3bb5e34/requirements.txt#L1) |
| 언어 버전 `version` | 미확인 (선언 없음) | — |
| 프레임워크 `framework` | `flask` | [pinterest/__init__.py:6](https://github.com/projjal1/Pinterest-Flask/blob/952df475a85fbb6509d8d73623c938c7d3bb5e34/pinterest/__init__.py#L6), [pinterest/__init__.py:14](https://github.com/projjal1/Pinterest-Flask/blob/952df475a85fbb6509d8d73623c938c7d3bb5e34/pinterest/__init__.py#L14), [requirements.txt:1](https://github.com/projjal1/Pinterest-Flask/blob/952df475a85fbb6509d8d73623c938c7d3bb5e34/requirements.txt#L1) |
| 시작 파일 `entry` | `wsgi:app` | [Procfile:1](https://github.com/projjal1/Pinterest-Flask/blob/952df475a85fbb6509d8d73623c938c7d3bb5e34/Procfile#L1), [wsgi.py:1](https://github.com/projjal1/Pinterest-Flask/blob/952df475a85fbb6509d8d73623c938c7d3bb5e34/wsgi.py#L1), [app.py:6](https://github.com/projjal1/Pinterest-Flask/blob/952df475a85fbb6509d8d73623c938c7d3bb5e34/app.py#L6) |
| 포트 `port` | 미확인 (명령에 포트 없음) | [Procfile:1](https://github.com/projjal1/Pinterest-Flask/blob/952df475a85fbb6509d8d73623c938c7d3bb5e34/Procfile#L1) |
| 환경변수 이름 `env_names` | `ADMIN_EMAIL`, `ADMIN_PASSWORD`, `DATABASE_URL`, `FLASK_DEBUG`, `SECRET_KEY` | [pinterest/__init__.py:19](https://github.com/projjal1/Pinterest-Flask/blob/952df475a85fbb6509d8d73623c938c7d3bb5e34/pinterest/__init__.py#L19), [pinterest/__init__.py:23-24](https://github.com/projjal1/Pinterest-Flask/blob/952df475a85fbb6509d8d73623c938c7d3bb5e34/pinterest/__init__.py#L23-L24), [pinterest/__init__.py:28](https://github.com/projjal1/Pinterest-Flask/blob/952df475a85fbb6509d8d73623c938c7d3bb5e34/pinterest/__init__.py#L28), [pinterest/__init__.py:30](https://github.com/projjal1/Pinterest-Flask/blob/952df475a85fbb6509d8d73623c938c7d3bb5e34/pinterest/__init__.py#L30), [app.py:9](https://github.com/projjal1/Pinterest-Flask/blob/952df475a85fbb6509d8d73623c938c7d3bb5e34/app.py#L9) |
| DB `db_candidates` | `sqlite` | [pinterest/__init__.py:23-25](https://github.com/projjal1/Pinterest-Flask/blob/952df475a85fbb6509d8d73623c938c7d3bb5e34/pinterest/__init__.py#L23-L25), [pinterest/__init__.py:52](https://github.com/projjal1/Pinterest-Flask/blob/952df475a85fbb6509d8d73623c938c7d3bb5e34/pinterest/__init__.py#L52) |
| 빌드 도구 `build_tool` | 미확인 (`requirements.txt`만 있음) | [requirements.txt:1](https://github.com/projjal1/Pinterest-Flask/blob/952df475a85fbb6509d8d73623c938c7d3bb5e34/requirements.txt#L1) |
| 빌드 명령 `build_command` | 해당 없음 (소스를 바로 실행) | [Procfile:1](https://github.com/projjal1/Pinterest-Flask/blob/952df475a85fbb6509d8d73623c938c7d3bb5e34/Procfile#L1) |
| 시작 명령 `start_command` | 미확인 (`Dockerfile`과 `scripts.start`에 명령 없음) | [Procfile:1](https://github.com/projjal1/Pinterest-Flask/blob/952df475a85fbb6509d8d73623c938c7d3bb5e34/Procfile#L1) |

### [S07 caspii/dinkydash](https://github.com/caspii/dinkydash/tree/84f6c983de551b26d4f63de74d00518afc904534)

| 칸 | 초안 | 근거 |
|---|---|---|
| 서버인가 `is_server` | `True` | [.do/app.yaml:271-275](https://github.com/caspii/dinkydash/blob/84f6c983de551b26d4f63de74d00518afc904534/.do/app.yaml#L271-L275), [app.py:22-27](https://github.com/caspii/dinkydash/blob/84f6c983de551b26d4f63de74d00518afc904534/app.py#L22-L27) |
| 언어 `language` | `python` | [.python-version:1](https://github.com/caspii/dinkydash/blob/84f6c983de551b26d4f63de74d00518afc904534/.python-version#L1), [run_app.sh:5](https://github.com/caspii/dinkydash/blob/84f6c983de551b26d4f63de74d00518afc904534/run_app.sh#L5) |
| 언어 버전 `version` | `3.11.15` | [.python-version:1](https://github.com/caspii/dinkydash/blob/84f6c983de551b26d4f63de74d00518afc904534/.python-version#L1) |
| 프레임워크 `framework` | `flask` | [web/__init__.py:10](https://github.com/caspii/dinkydash/blob/84f6c983de551b26d4f63de74d00518afc904534/web/__init__.py#L10), [web/__init__.py:27](https://github.com/caspii/dinkydash/blob/84f6c983de551b26d4f63de74d00518afc904534/web/__init__.py#L27), [requirements.txt:8](https://github.com/caspii/dinkydash/blob/84f6c983de551b26d4f63de74d00518afc904534/requirements.txt#L8) |
| 시작 파일 `entry` | 후보 `app.py`, `wsgi:application` (근거끼리 다름) | [run_app.sh:5](https://github.com/caspii/dinkydash/blob/84f6c983de551b26d4f63de74d00518afc904534/run_app.sh#L5), [app.py:19-27](https://github.com/caspii/dinkydash/blob/84f6c983de551b26d4f63de74d00518afc904534/app.py#L19-L27), [.do/app.yaml:275](https://github.com/caspii/dinkydash/blob/84f6c983de551b26d4f63de74d00518afc904534/.do/app.yaml#L275), [wsgi.py:101](https://github.com/caspii/dinkydash/blob/84f6c983de551b26d4f63de74d00518afc904534/wsgi.py#L101) |
| 포트 `port` | 후보 `5000`, `8080` (근거끼리 다름) | [app.py:25](https://github.com/caspii/dinkydash/blob/84f6c983de551b26d4f63de74d00518afc904534/app.py#L25), [.do/app.yaml:272](https://github.com/caspii/dinkydash/blob/84f6c983de551b26d4f63de74d00518afc904534/.do/app.yaml#L272) |
| 환경변수 이름 `env_names` | 후보 `ANTHROPIC_API_KEY`, `CHROME`, `CONDUCTOR_PORT`, `DATABASE_URL`, `DATABASE_URL_DIRECT`, `DINKYDASH_ADMIN_EMAILS`, `DINKYDASH_APP_HOST`, `DINKYDASH_APP_URL`, `DINKYDASH_CONFIG`, `DINKYDASH_DEBUG`, `DINKYDASH_DEV_EMAIL`, `DINKYDASH_FAMILY_CALLS_A_DAY`, `DINKYDASH_FEEDBACK_TO`, `DINKYDASH_GLOBAL_CALLS_PER_FAMILY`, `DINKYDASH_GLOBAL_CALL_FLOOR`, `DINKYDASH_HOST`, `DINKYDASH_MAIL_FROM`, `DINKYDASH_MAIL_REPLY_TO`, `DINKYDASH_MODE`, `DINKYDASH_PORT`, `DINKYDASH_SECRET_KEY`, `DINKYDASH_SITE_URL`, `DINKYDASH_WEBSITE_PORT`, `DINKYDASH_WORKER_INTERVAL`, `FATHOM_SITE_ID`, `GIT_SHA`, `GOOGLE_ADS_ID`, `GOOGLE_ADS_PAID_LABEL`, `GOOGLE_ADS_SIGNUP_LABEL`, `PGHOST`, `PGHOSTADDR`, `SENDGRID_API_KEY`, `SENTRY_DSN`, `SENTRY_ENVIRONMENT`, `STRIPE_AUTOMATIC_TAX`, `STRIPE_MONTHLY_PRICE_ID`, `STRIPE_PORTAL_CONFIGURATION_ID`, `STRIPE_SECRET_KEY`, `STRIPE_WEBHOOK_SECRET`, `STRIPE_YEARLY_PRICE_ID`, `TURNSTILE_SECRET_KEY`, `TURNSTILE_SITE_KEY` (이름을 알 수 없는 접근이 있음) | [dinkydash/runner.py:179](https://github.com/caspii/dinkydash/blob/84f6c983de551b26d4f63de74d00518afc904534/dinkydash/runner.py#L179), [website/generate_social_preview.py:78](https://github.com/caspii/dinkydash/blob/84f6c983de551b26d4f63de74d00518afc904534/website/generate_social_preview.py#L78), [dev.py:97](https://github.com/caspii/dinkydash/blob/84f6c983de551b26d4f63de74d00518afc904534/dev.py#L97), [dev.py:82](https://github.com/caspii/dinkydash/blob/84f6c983de551b26d4f63de74d00518afc904534/dev.py#L82), [dinkydash/db.py:213](https://github.com/caspii/dinkydash/blob/84f6c983de551b26d4f63de74d00518afc904534/dinkydash/db.py#L213), [web/family.py:19](https://github.com/caspii/dinkydash/blob/84f6c983de551b26d4f63de74d00518afc904534/web/family.py#L19), 그 밖의 35줄은 [`S07.json`](answers/S07.json) |
| DB `db_candidates` | `postgres` | [dinkydash/db.py:110](https://github.com/caspii/dinkydash/blob/84f6c983de551b26d4f63de74d00518afc904534/dinkydash/db.py#L110), [dinkydash/db.py:213](https://github.com/caspii/dinkydash/blob/84f6c983de551b26d4f63de74d00518afc904534/dinkydash/db.py#L213) |
| 빌드 도구 `build_tool` | `pip` | [.do/app.yaml:254](https://github.com/caspii/dinkydash/blob/84f6c983de551b26d4f63de74d00518afc904534/.do/app.yaml#L254) |
| 빌드 명령 `build_command` | 해당 없음 (설치 명령만 있음) | [.do/app.yaml:254](https://github.com/caspii/dinkydash/blob/84f6c983de551b26d4f63de74d00518afc904534/.do/app.yaml#L254), [run_app.sh:5](https://github.com/caspii/dinkydash/blob/84f6c983de551b26d4f63de74d00518afc904534/run_app.sh#L5) |
| 시작 명령 `start_command` | 미확인 (`Dockerfile`과 `scripts.start`에 명령 없음) | — |

### [S08 hexbay/ocean_ctf](https://github.com/hexbay/ocean_ctf/tree/5a3f2ccd250f8a2a1ed10a3a76fe74237008a63f)

| 칸 | 초안 | 근거 |
|---|---|---|
| 서버인가 `is_server` | `True` | [install/docker/ocean_web.Dockerfile:25](https://github.com/hexbay/ocean_ctf/blob/5a3f2ccd250f8a2a1ed10a3a76fe74237008a63f/install/docker/ocean_web.Dockerfile#L25), [docker-compose.yml:51-60](https://github.com/hexbay/ocean_ctf/blob/5a3f2ccd250f8a2a1ed10a3a76fe74237008a63f/docker-compose.yml#L51-L60) |
| 언어 `language` | `python` | [install/docker/ocean_web.Dockerfile:25](https://github.com/hexbay/ocean_ctf/blob/5a3f2ccd250f8a2a1ed10a3a76fe74237008a63f/install/docker/ocean_web.Dockerfile#L25), [requirements/base.txt:1](https://github.com/hexbay/ocean_ctf/blob/5a3f2ccd250f8a2a1ed10a3a76fe74237008a63f/requirements/base.txt#L1) |
| 언어 버전 `version` | 후보 `3.13` (버전이 Dockerfile에만 있음) | [install/docker/ocean_web.Dockerfile:1](https://github.com/hexbay/ocean_ctf/blob/5a3f2ccd250f8a2a1ed10a3a76fe74237008a63f/install/docker/ocean_web.Dockerfile#L1) |
| 프레임워크 `framework` | `flask` | [app/__init__.py:4](https://github.com/hexbay/ocean_ctf/blob/5a3f2ccd250f8a2a1ed10a3a76fe74237008a63f/app/__init__.py#L4), [app/__init__.py:21](https://github.com/hexbay/ocean_ctf/blob/5a3f2ccd250f8a2a1ed10a3a76fe74237008a63f/app/__init__.py#L21), [requirements/base.txt:1](https://github.com/hexbay/ocean_ctf/blob/5a3f2ccd250f8a2a1ed10a3a76fe74237008a63f/requirements/base.txt#L1) |
| 시작 파일 `entry` | `wsgi:app` | [install/docker/ocean_web.Dockerfile:25](https://github.com/hexbay/ocean_ctf/blob/5a3f2ccd250f8a2a1ed10a3a76fe74237008a63f/install/docker/ocean_web.Dockerfile#L25), [docker-compose.yml:60](https://github.com/hexbay/ocean_ctf/blob/5a3f2ccd250f8a2a1ed10a3a76fe74237008a63f/docker-compose.yml#L60), [wsgi.py:5](https://github.com/hexbay/ocean_ctf/blob/5a3f2ccd250f8a2a1ed10a3a76fe74237008a63f/wsgi.py#L5) |
| 포트 `port` | `5000` | [install/docker/ocean_web.Dockerfile:25](https://github.com/hexbay/ocean_ctf/blob/5a3f2ccd250f8a2a1ed10a3a76fe74237008a63f/install/docker/ocean_web.Dockerfile#L25), [docker-compose.yml:53](https://github.com/hexbay/ocean_ctf/blob/5a3f2ccd250f8a2a1ed10a3a76fe74237008a63f/docker-compose.yml#L53) |
| 환경변수 이름 `env_names` | `CSRF_SESSION_KEY`, `DB_HOST`, `DB_PASSWORD`, `DB_PORT`, `DB_USER`, `REDIS_HOST`, `REDIS_PASSWORD` | [config/config.py:26](https://github.com/hexbay/ocean_ctf/blob/5a3f2ccd250f8a2a1ed10a3a76fe74237008a63f/config/config.py#L26), [app/api/health.py:36](https://github.com/hexbay/ocean_ctf/blob/5a3f2ccd250f8a2a1ed10a3a76fe74237008a63f/app/api/health.py#L36), [config/config.py:14](https://github.com/hexbay/ocean_ctf/blob/5a3f2ccd250f8a2a1ed10a3a76fe74237008a63f/config/config.py#L14), [config/config.py:15](https://github.com/hexbay/ocean_ctf/blob/5a3f2ccd250f8a2a1ed10a3a76fe74237008a63f/config/config.py#L15), [config/config.py:13](https://github.com/hexbay/ocean_ctf/blob/5a3f2ccd250f8a2a1ed10a3a76fe74237008a63f/config/config.py#L13), [app/api/health.py:52](https://github.com/hexbay/ocean_ctf/blob/5a3f2ccd250f8a2a1ed10a3a76fe74237008a63f/app/api/health.py#L52), 그 밖의 1줄은 [`S08.json`](answers/S08.json) |
| DB `db_candidates` | `mysql`, `redis` | [config/config.py:32](https://github.com/hexbay/ocean_ctf/blob/5a3f2ccd250f8a2a1ed10a3a76fe74237008a63f/config/config.py#L32), [app/__init__.py:38](https://github.com/hexbay/ocean_ctf/blob/5a3f2ccd250f8a2a1ed10a3a76fe74237008a63f/app/__init__.py#L38), [app/extensions.py:9](https://github.com/hexbay/ocean_ctf/blob/5a3f2ccd250f8a2a1ed10a3a76fe74237008a63f/app/extensions.py#L9), [config/config.py:81](https://github.com/hexbay/ocean_ctf/blob/5a3f2ccd250f8a2a1ed10a3a76fe74237008a63f/config/config.py#L81) |
| 빌드 도구 `build_tool` | `pip` | [install/docker/ocean_web.Dockerfile:18](https://github.com/hexbay/ocean_ctf/blob/5a3f2ccd250f8a2a1ed10a3a76fe74237008a63f/install/docker/ocean_web.Dockerfile#L18) |
| 빌드 명령 `build_command` | 해당 없음 (설치 명령만 있음) | [install/docker/ocean_web.Dockerfile:18](https://github.com/hexbay/ocean_ctf/blob/5a3f2ccd250f8a2a1ed10a3a76fe74237008a63f/install/docker/ocean_web.Dockerfile#L18) |
| 시작 명령 `start_command` | `gunicorn --worker-class=eventlet --workers=2 --bind=0.0.0.0:5000 --preload wsgi:app` (docker) | [install/docker/ocean_web.Dockerfile:25](https://github.com/hexbay/ocean_ctf/blob/5a3f2ccd250f8a2a1ed10a3a76fe74237008a63f/install/docker/ocean_web.Dockerfile#L25) |

### [S09 DALME/DALME-Online-Database](https://github.com/DALME/DALME-Online-Database/tree/b5416dbac3cd82adb363a548b369cbc96534a931)

| 칸 | 초안 | 근거 |
|---|---|---|
| 서버인가 `is_server` | `True` | [docker/prod/Dockerfile.web:31](https://github.com/DALME/DALME-Online-Database/blob/b5416dbac3cd82adb363a548b369cbc96534a931/docker/prod/Dockerfile.web#L31), [docker/dev/Dockerfile.web:35](https://github.com/DALME/DALME-Online-Database/blob/b5416dbac3cd82adb363a548b369cbc96534a931/docker/dev/Dockerfile.web#L35) |
| 언어 `language` | `python` | [runtime.txt:1](https://github.com/DALME/DALME-Online-Database/blob/b5416dbac3cd82adb363a548b369cbc96534a931/runtime.txt#L1), [docker/prod/Dockerfile.web:31](https://github.com/DALME/DALME-Online-Database/blob/b5416dbac3cd82adb363a548b369cbc96534a931/docker/prod/Dockerfile.web#L31) |
| 언어 버전 `version` | 후보 `3.7.2`, `3.6`, `3.7` (근거끼리 다름) | [runtime.txt:1](https://github.com/DALME/DALME-Online-Database/blob/b5416dbac3cd82adb363a548b369cbc96534a931/runtime.txt#L1), [docker/prod/Dockerfile.web:1](https://github.com/DALME/DALME-Online-Database/blob/b5416dbac3cd82adb363a548b369cbc96534a931/docker/prod/Dockerfile.web#L1), [docker/dev/Dockerfile.web:1](https://github.com/DALME/DALME-Online-Database/blob/b5416dbac3cd82adb363a548b369cbc96534a931/docker/dev/Dockerfile.web#L1) |
| 프레임워크 `framework` | `django` | [dalme/wsgi.py:1](https://github.com/DALME/DALME-Online-Database/blob/b5416dbac3cd82adb363a548b369cbc96534a931/dalme/wsgi.py#L1), [requirements.txt:6](https://github.com/DALME/DALME-Online-Database/blob/b5416dbac3cd82adb363a548b369cbc96534a931/requirements.txt#L6) |
| 시작 파일 `entry` | `dalme.wsgi:application` | [docker/prod/Dockerfile.web:31](https://github.com/DALME/DALME-Online-Database/blob/b5416dbac3cd82adb363a548b369cbc96534a931/docker/prod/Dockerfile.web#L31), [dalme/wsgi.py:3](https://github.com/DALME/DALME-Online-Database/blob/b5416dbac3cd82adb363a548b369cbc96534a931/dalme/wsgi.py#L3) |
| 포트 `port` | 미확인 (`EXPOSE`만 있음) | [docker/prod/Dockerfile.web:30-31](https://github.com/DALME/DALME-Online-Database/blob/b5416dbac3cd82adb363a548b369cbc96534a931/docker/prod/Dockerfile.web#L30-L31) |
| 환경변수 이름 `env_names` | 후보 `AWS_ACCESS_KEY_ID`, `AWS_DEFAULT_REGION`, `AWS_ES_ENDPOINT`, `AWS_SECRET_ACCESS_KEY`, `AWS_STORAGE_BUCKET_NAME`, `DAM_API_KEY`, `DAM_API_USER`, `DAM_DB_NAME`, `DAM_HOSTNAME`, `DAM_PASSWORD`, `DAM_USERNAME`, `DATABASE_URL`, `DB_DATABASE`, `DB_HOST`, `DB_PASSWORD`, `DB_PORT`, `DB_USER`, `DJANGO_SUPERUSER_EMAIL`, `DJANGO_SUPERUSER_NAME`, `DJANGO_SUPERUSER_PASSWORD`, `EMAIL_HOST`, `EMAIL_PASSWORD`, `EMAIL_USER`, `ENABLE_DJANGO_EXTENSIONS`, `HEROKU_APP_NAME`, `LOG_TO_STDOUT`, `RDS_DB_NAME`, `RDS_HOSTNAME`, `RDS_PASSWORD`, `RDS_PORT`, `RDS_USERNAME`, `RECAPTCHA_PRIVATE_KEY`, `RECAPTCHA_PUBLIC_KEY`, `SECRET_KEY`, `WAIT_FOR_IT`, `ZOTERO_API_KEY` (이름을 알 수 없는 접근이 있음) | [dalme/devSettings.py:15](https://github.com/DALME/DALME-Online-Database/blob/b5416dbac3cd82adb363a548b369cbc96534a931/dalme/devSettings.py#L15), [dalme/devSettings.py:19](https://github.com/DALME/DALME-Online-Database/blob/b5416dbac3cd82adb363a548b369cbc96534a931/dalme/devSettings.py#L19), [dalme/devSettings.py:18](https://github.com/DALME/DALME-Online-Database/blob/b5416dbac3cd82adb363a548b369cbc96534a931/dalme/devSettings.py#L18), [dalme/devSettings.py:16](https://github.com/DALME/DALME-Online-Database/blob/b5416dbac3cd82adb363a548b369cbc96534a931/dalme/devSettings.py#L16), [dalme/devSettings.py:20](https://github.com/DALME/DALME-Online-Database/blob/b5416dbac3cd82adb363a548b369cbc96534a931/dalme/devSettings.py#L20), [dalme_app/models/resourcespace.py:15](https://github.com/DALME/DALME-Online-Database/blob/b5416dbac3cd82adb363a548b369cbc96534a931/dalme_app/models/resourcespace.py#L15), 그 밖의 28줄은 [`S09.json`](answers/S09.json) |
| DB `db_candidates` | `mysql` | [dalme/settings.py:237](https://github.com/DALME/DALME-Online-Database/blob/b5416dbac3cd82adb363a548b369cbc96534a931/dalme/settings.py#L237), [dalme/settings.py:246](https://github.com/DALME/DALME-Online-Database/blob/b5416dbac3cd82adb363a548b369cbc96534a931/dalme/settings.py#L246), [requirements.txt:29](https://github.com/DALME/DALME-Online-Database/blob/b5416dbac3cd82adb363a548b369cbc96534a931/requirements.txt#L29) |
| 빌드 도구 `build_tool` | `pip` | [docker/prod/Dockerfile.web:12-13](https://github.com/DALME/DALME-Online-Database/blob/b5416dbac3cd82adb363a548b369cbc96534a931/docker/prod/Dockerfile.web#L12-L13) |
| 빌드 명령 `build_command` | 해당 없음 (설치 명령만 있음) | [docker/prod/Dockerfile.web:12-13](https://github.com/DALME/DALME-Online-Database/blob/b5416dbac3cd82adb363a548b369cbc96534a931/docker/prod/Dockerfile.web#L12-L13), [docker/prod/Dockerfile.web:31](https://github.com/DALME/DALME-Online-Database/blob/b5416dbac3cd82adb363a548b369cbc96534a931/docker/prod/Dockerfile.web#L31) |
| 시작 명령 `start_command` | 미확인 (셸 스크립트로 시작) | [docker/prod/Dockerfile.web:28](https://github.com/DALME/DALME-Online-Database/blob/b5416dbac3cd82adb363a548b369cbc96534a931/docker/prod/Dockerfile.web#L28), [docker/dev/Dockerfile.web:32](https://github.com/DALME/DALME-Online-Database/blob/b5416dbac3cd82adb363a548b369cbc96534a931/docker/dev/Dockerfile.web#L32) |

### [S10 simovilab/databus](https://github.com/simovilab/databus/tree/1be2da1c8b096cb6cf5f251af0201ca5f525792e/backend)

| 칸 | 초안 | 근거 |
|---|---|---|
| 서버인가 `is_server` | `True` | [Dockerfile:70](https://github.com/simovilab/databus/blob/1be2da1c8b096cb6cf5f251af0201ca5f525792e/backend/Dockerfile#L70), [Dockerfile:64](https://github.com/simovilab/databus/blob/1be2da1c8b096cb6cf5f251af0201ca5f525792e/backend/Dockerfile#L64) |
| 언어 `language` | `python` | [pyproject.toml:6](https://github.com/simovilab/databus/blob/1be2da1c8b096cb6cf5f251af0201ca5f525792e/backend/pyproject.toml#L6), [Dockerfile:70](https://github.com/simovilab/databus/blob/1be2da1c8b096cb6cf5f251af0201ca5f525792e/backend/Dockerfile#L70) |
| 언어 버전 `version` | `3.14` | [.python-version:1](https://github.com/simovilab/databus/blob/1be2da1c8b096cb6cf5f251af0201ca5f525792e/backend/.python-version#L1), [pyproject.toml:6](https://github.com/simovilab/databus/blob/1be2da1c8b096cb6cf5f251af0201ca5f525792e/backend/pyproject.toml#L6) |
| 프레임워크 `framework` | `django` | [databus/asgi.py:13](https://github.com/simovilab/databus/blob/1be2da1c8b096cb6cf5f251af0201ca5f525792e/backend/databus/asgi.py#L13), [pyproject.toml:12](https://github.com/simovilab/databus/blob/1be2da1c8b096cb6cf5f251af0201ca5f525792e/backend/pyproject.toml#L12) |
| 시작 파일 `entry` | 후보 `databus.asgi:application`, `manage.py` (근거끼리 다름) | [Dockerfile:70](https://github.com/simovilab/databus/blob/1be2da1c8b096cb6cf5f251af0201ca5f525792e/backend/Dockerfile#L70), [databus/asgi.py:19](https://github.com/simovilab/databus/blob/1be2da1c8b096cb6cf5f251af0201ca5f525792e/backend/databus/asgi.py#L19), [Dockerfile:64](https://github.com/simovilab/databus/blob/1be2da1c8b096cb6cf5f251af0201ca5f525792e/backend/Dockerfile#L64) |
| 포트 `port` | `8000` | [Dockerfile:70](https://github.com/simovilab/databus/blob/1be2da1c8b096cb6cf5f251af0201ca5f525792e/backend/Dockerfile#L70), [Dockerfile:64](https://github.com/simovilab/databus/blob/1be2da1c8b096cb6cf5f251af0201ca5f525792e/backend/Dockerfile#L64) |
| 환경변수 이름 `env_names` | `ALLOWED_HOSTS`, `CORS_ALLOWED_ORIGINS`, `CSRF_TRUSTED_ORIGINS`, `DATABASE_URL`, `DB_HOST`, `DB_NAME`, `DB_PASSWORD`, `DB_PORT`, `DB_USER`, `DEBUG`, `DJANGO_SERVE_STATIC`, `DJANGO_SETUP`, `DJANGO_SUPERUSER_EMAIL`, `DJANGO_SUPERUSER_PASSWORD`, `DJANGO_SUPERUSER_USERNAME`, `ETA_DEFAULT_UNCERTAINTY_S`, `ETA_MAX_STOPS`, `GDAL_LIBRARY_PATH`, `GEOS_LIBRARY_PATH`, `MEDIA_URL`, `MQTT_CONSUMER_ENABLED`, `MQTT_HOST`, `MQTT_PORT`, `RABBITMQ_HOST`, `RABBITMQ_PASS`, `RABBITMQ_PORT`, `RABBITMQ_USER`, `REDIS_DB`, `REDIS_HOST`, `REDIS_PASSWORD`, `REDIS_PORT`, `SECRET_KEY`, `STATIC_URL`, `UV_PROJECT_ENVIRONMENT` | [databus/settings.py:32](https://github.com/simovilab/databus/blob/1be2da1c8b096cb6cf5f251af0201ca5f525792e/backend/databus/settings.py#L32), [databus/settings.py:161](https://github.com/simovilab/databus/blob/1be2da1c8b096cb6cf5f251af0201ca5f525792e/backend/databus/settings.py#L161), [databus/settings.py:45](https://github.com/simovilab/databus/blob/1be2da1c8b096cb6cf5f251af0201ca5f525792e/backend/databus/settings.py#L45), [docker-entrypoint.sh:33](https://github.com/simovilab/databus/blob/1be2da1c8b096cb6cf5f251af0201ca5f525792e/backend/docker-entrypoint.sh#L33), [databus/settings.py:125](https://github.com/simovilab/databus/blob/1be2da1c8b096cb6cf5f251af0201ca5f525792e/backend/databus/settings.py#L125), [databus/settings.py:122](https://github.com/simovilab/databus/blob/1be2da1c8b096cb6cf5f251af0201ca5f525792e/backend/databus/settings.py#L122), 그 밖의 28줄은 [`S10.json`](answers/S10.json) |
| DB `db_candidates` | `postgres`, `redis` | [databus/settings.py:121](https://github.com/simovilab/databus/blob/1be2da1c8b096cb6cf5f251af0201ca5f525792e/backend/databus/settings.py#L121), [pyproject.toml:33](https://github.com/simovilab/databus/blob/1be2da1c8b096cb6cf5f251af0201ca5f525792e/backend/pyproject.toml#L33), [databus/redis_client.py:24-26](https://github.com/simovilab/databus/blob/1be2da1c8b096cb6cf5f251af0201ca5f525792e/backend/databus/redis_client.py#L24-L26) |
| 빌드 도구 `build_tool` | `uv` | [uv.lock:1](https://github.com/simovilab/databus/blob/1be2da1c8b096cb6cf5f251af0201ca5f525792e/backend/uv.lock#L1), [docker-entrypoint.sh:182](https://github.com/simovilab/databus/blob/1be2da1c8b096cb6cf5f251af0201ca5f525792e/backend/docker-entrypoint.sh#L182) |
| 빌드 명령 `build_command` | 해당 없음 (설치 명령만 있음) | [docker-entrypoint.sh:182](https://github.com/simovilab/databus/blob/1be2da1c8b096cb6cf5f251af0201ca5f525792e/backend/docker-entrypoint.sh#L182), [Dockerfile:70](https://github.com/simovilab/databus/blob/1be2da1c8b096cb6cf5f251af0201ca5f525792e/backend/Dockerfile#L70) |
| 시작 명령 `start_command` | 미확인 (셸 스크립트로 시작) | [Dockerfile:52](https://github.com/simovilab/databus/blob/1be2da1c8b096cb6cf5f251af0201ca5f525792e/backend/Dockerfile#L52), [Dockerfile:85-88](https://github.com/simovilab/databus/blob/1be2da1c8b096cb6cf5f251af0201ca5f525792e/backend/Dockerfile#L85-L88) |

### [S11 PyAr/pyarweb](https://github.com/PyAr/pyarweb/tree/f87f93cabcf4602efbeaf38f778c3448e40fc849)

| 칸 | 초안 | 근거 |
|---|---|---|
| 서버인가 `is_server` | `True` | [docker-compose.yml:19](https://github.com/PyAr/pyarweb/blob/f87f93cabcf4602efbeaf38f778c3448e40fc849/docker-compose.yml#L19), [pyarweb/wsgi.py:14](https://github.com/PyAr/pyarweb/blob/f87f93cabcf4602efbeaf38f778c3448e40fc849/pyarweb/wsgi.py#L14) |
| 언어 `language` | `python` | [docker-compose.yml:19](https://github.com/PyAr/pyarweb/blob/f87f93cabcf4602efbeaf38f778c3448e40fc849/docker-compose.yml#L19), [requirements.txt:2](https://github.com/PyAr/pyarweb/blob/f87f93cabcf4602efbeaf38f778c3448e40fc849/requirements.txt#L2) |
| 언어 버전 `version` | 후보 `3.9` (버전이 Dockerfile에만 있음) | [Dockerfile:1](https://github.com/PyAr/pyarweb/blob/f87f93cabcf4602efbeaf38f778c3448e40fc849/Dockerfile#L1), [Dockerfile.prod:1](https://github.com/PyAr/pyarweb/blob/f87f93cabcf4602efbeaf38f778c3448e40fc849/Dockerfile.prod#L1) |
| 프레임워크 `framework` | `django` | [manage.py:8](https://github.com/PyAr/pyarweb/blob/f87f93cabcf4602efbeaf38f778c3448e40fc849/manage.py#L8), [requirements.txt:2](https://github.com/PyAr/pyarweb/blob/f87f93cabcf4602efbeaf38f778c3448e40fc849/requirements.txt#L2) |
| 시작 파일 `entry` | 후보 `manage.py`, `pyarweb.wsgi:application` (근거끼리 다름) | [docker-compose.yml:19](https://github.com/PyAr/pyarweb/blob/f87f93cabcf4602efbeaf38f778c3448e40fc849/docker-compose.yml#L19), [pyarweb/settings/base.py:92](https://github.com/PyAr/pyarweb/blob/f87f93cabcf4602efbeaf38f778c3448e40fc849/pyarweb/settings/base.py#L92), [pyarweb/wsgi.py:14](https://github.com/PyAr/pyarweb/blob/f87f93cabcf4602efbeaf38f778c3448e40fc849/pyarweb/wsgi.py#L14) |
| 포트 `port` | `8000` | [docker-compose.yml:19](https://github.com/PyAr/pyarweb/blob/f87f93cabcf4602efbeaf38f778c3448e40fc849/docker-compose.yml#L19), [pyarweb/gunicorn_cfg.py:1](https://github.com/PyAr/pyarweb/blob/f87f93cabcf4602efbeaf38f778c3448e40fc849/pyarweb/gunicorn_cfg.py#L1) |
| 환경변수 이름 `env_names` | `AZURE_ACCOUNT_KEY`, `AZURE_ACCOUNT_NAME`, `AZURE_CONTAINER`, `AZURE_QUERYSTRING_AUTH`, `AZURE_SSL`, `BASE_URL`, `DB_NAME`, `DB_PASS`, `DB_PORT`, `DB_SERVICE`, `DB_USER`, `DISCOURSE_API_KEY`, `DISCOURSE_BASE_URL`, `DISCOURSE_CATEGORY`, `DISCOURSE_USERNAME`, `EMAIL_FROM`, `EMAIL_HOST`, `EMAIL_HOST_PASSWORD`, `EMAIL_HOST_USER`, `EMAIL_PORT`, `EMAIL_TIMEOUT`, `EMAIL_USE_TLS`, `FACEBOOK_PAGE_ACCESS_TOKEN`, `FACEBOOK_PAGE_ID`, `GOOGLE_TRACKING_ID`, `MASTODON_API_BASE_URL`, `MASTODON_AUTH_TOKEN`, `POSTGRES_DB`, `POSTGRES_HOST`, `POSTGRES_PASSWORD`, `POSTGRES_PORT`, `POSTGRES_USER`, `SECRET_KEY`, `SENTRY_DSN`, `TELEGRAM_BOT_TOKEN`, `TELEGRAM_MODERATORS_CHAT_ID`, `TELEGRAM_PUBLIC_CHAT_ID`, `TWITTER_ACCESS_SECRET`, `TWITTER_ACCESS_TOKEN`, `TWITTER_CONSUMER_KEY`, `TWITTER_CONSUMER_SECRET` | [pyarweb/settings/base.py:257](https://github.com/PyAr/pyarweb/blob/f87f93cabcf4602efbeaf38f778c3448e40fc849/pyarweb/settings/base.py#L257), [pyarweb/settings/base.py:258](https://github.com/PyAr/pyarweb/blob/f87f93cabcf4602efbeaf38f778c3448e40fc849/pyarweb/settings/base.py#L258), [pyarweb/settings/base.py:259](https://github.com/PyAr/pyarweb/blob/f87f93cabcf4602efbeaf38f778c3448e40fc849/pyarweb/settings/base.py#L259), [pyarweb/settings/base.py:261](https://github.com/PyAr/pyarweb/blob/f87f93cabcf4602efbeaf38f778c3448e40fc849/pyarweb/settings/base.py#L261), [pyarweb/settings/base.py:260](https://github.com/PyAr/pyarweb/blob/f87f93cabcf4602efbeaf38f778c3448e40fc849/pyarweb/settings/base.py#L260), [pyarweb/settings/base.py:33](https://github.com/PyAr/pyarweb/blob/f87f93cabcf4602efbeaf38f778c3448e40fc849/pyarweb/settings/base.py#L33), 그 밖의 30줄은 [`S11.json`](answers/S11.json) |
| DB `db_candidates` | `postgres` | [pyarweb/settings/base.py:100](https://github.com/PyAr/pyarweb/blob/f87f93cabcf4602efbeaf38f778c3448e40fc849/pyarweb/settings/base.py#L100), [requirements.txt:24](https://github.com/PyAr/pyarweb/blob/f87f93cabcf4602efbeaf38f778c3448e40fc849/requirements.txt#L24) |
| 빌드 도구 `build_tool` | `pip` | [Dockerfile:10](https://github.com/PyAr/pyarweb/blob/f87f93cabcf4602efbeaf38f778c3448e40fc849/Dockerfile#L10), [Dockerfile.prod:9](https://github.com/PyAr/pyarweb/blob/f87f93cabcf4602efbeaf38f778c3448e40fc849/Dockerfile.prod#L9) |
| 빌드 명령 `build_command` | 해당 없음 (설치 명령만 있음) | [Dockerfile:10](https://github.com/PyAr/pyarweb/blob/f87f93cabcf4602efbeaf38f778c3448e40fc849/Dockerfile#L10), [docker-compose.yml:19](https://github.com/PyAr/pyarweb/blob/f87f93cabcf4602efbeaf38f778c3448e40fc849/docker-compose.yml#L19) |
| 시작 명령 `start_command` | 미확인 (`Dockerfile`과 `scripts.start`에 명령 없음) | [docker-compose.yml:19](https://github.com/PyAr/pyarweb/blob/f87f93cabcf4602efbeaf38f778c3448e40fc849/docker-compose.yml#L19) |

### [S12 Georiviere/Georiviere-admin](https://github.com/Georiviere/Georiviere-admin/tree/ba8f6389aa5d18f60998c9d1192b8f8ca1594a05)

| 칸 | 초안 | 근거 |
|---|---|---|
| 서버인가 `is_server` | `True` | [Dockerfile:111](https://github.com/Georiviere/Georiviere-admin/blob/ba8f6389aa5d18f60998c9d1192b8f8ca1594a05/Dockerfile#L111) |
| 언어 `language` | `python` | [Dockerfile:78](https://github.com/Georiviere/Georiviere-admin/blob/ba8f6389aa5d18f60998c9d1192b8f8ca1594a05/Dockerfile#L78), [requirements.txt:80](https://github.com/Georiviere/Georiviere-admin/blob/ba8f6389aa5d18f60998c9d1192b8f8ca1594a05/requirements.txt#L80) |
| 언어 버전 `version` | 후보 `3.9` (버전이 Dockerfile에만 있음) | [Dockerfile:28](https://github.com/Georiviere/Georiviere-admin/blob/ba8f6389aa5d18f60998c9d1192b8f8ca1594a05/Dockerfile#L28), [Dockerfile:78](https://github.com/Georiviere/Georiviere-admin/blob/ba8f6389aa5d18f60998c9d1192b8f8ca1594a05/Dockerfile#L78) |
| 프레임워크 `framework` | `django` | [georiviere/wsgi.py:12](https://github.com/Georiviere/Georiviere-admin/blob/ba8f6389aa5d18f60998c9d1192b8f8ca1594a05/georiviere/wsgi.py#L12), [requirements.txt:80](https://github.com/Georiviere/Georiviere-admin/blob/ba8f6389aa5d18f60998c9d1192b8f8ca1594a05/requirements.txt#L80) |
| 시작 파일 `entry` | `georiviere.wsgi:application` | [Dockerfile:111](https://github.com/Georiviere/Georiviere-admin/blob/ba8f6389aa5d18f60998c9d1192b8f8ca1594a05/Dockerfile#L111), [Dockerfile:104](https://github.com/Georiviere/Georiviere-admin/blob/ba8f6389aa5d18f60998c9d1192b8f8ca1594a05/Dockerfile#L104), [georiviere/wsgi.py:16](https://github.com/Georiviere/Georiviere-admin/blob/ba8f6389aa5d18f60998c9d1192b8f8ca1594a05/georiviere/wsgi.py#L16) |
| 포트 `port` | 후보 `8000` (환경변수 기본값) | [Dockerfile:95](https://github.com/Georiviere/Georiviere-admin/blob/ba8f6389aa5d18f60998c9d1192b8f8ca1594a05/Dockerfile#L95) |
| 환경변수 이름 `env_names` | `API_REDOC`, `API_SCHEMA`, `API_SWAGGER`, `CAPTURE_HOST`, `CAPTURE_PORT`, `CONVERSION_HOST`, `CONVERSION_PORT`, `CUSTOM_SETTINGS_FILE`, `DEFAULT_STRUCTURE`, `EMAIL_HOST`, `EMAIL_HOST_PASSWORD`, `EMAIL_HOST_PORT`, `EMAIL_HOST_USER`, `EMAIL_USE_SSL`, `EMAIL_USE_TLS`, `LANGUAGES`, `LANGUAGE_CODE`, `MEMCACHED_URL`, `PGPORT`, `POSTGRES_DB`, `POSTGRES_HOST`, `POSTGRES_PASSWORD`, `POSTGRES_USER`, `SECRET_KEY`, `SERVER_EMAIL`, `SERVER_NAME`, `SSL_ENABLED`, `TZ` | [georiviere/settings/__init__.py:472](https://github.com/Georiviere/Georiviere-admin/blob/ba8f6389aa5d18f60998c9d1192b8f8ca1594a05/georiviere/settings/__init__.py#L472), [georiviere/settings/__init__.py:470](https://github.com/Georiviere/Georiviere-admin/blob/ba8f6389aa5d18f60998c9d1192b8f8ca1594a05/georiviere/settings/__init__.py#L470), [georiviere/settings/__init__.py:471](https://github.com/Georiviere/Georiviere-admin/blob/ba8f6389aa5d18f60998c9d1192b8f8ca1594a05/georiviere/settings/__init__.py#L471), [georiviere/settings/__init__.py:338](https://github.com/Georiviere/Georiviere-admin/blob/ba8f6389aa5d18f60998c9d1192b8f8ca1594a05/georiviere/settings/__init__.py#L338), [georiviere/settings/__init__.py:339](https://github.com/Georiviere/Georiviere-admin/blob/ba8f6389aa5d18f60998c9d1192b8f8ca1594a05/georiviere/settings/__init__.py#L339), [georiviere/settings/__init__.py:336](https://github.com/Georiviere/Georiviere-admin/blob/ba8f6389aa5d18f60998c9d1192b8f8ca1594a05/georiviere/settings/__init__.py#L336), 그 밖의 22줄은 [`S12.json`](answers/S12.json) |
| DB `db_candidates` | `postgres` | [georiviere/settings/__init__.py:252-257](https://github.com/Georiviere/Georiviere-admin/blob/ba8f6389aa5d18f60998c9d1192b8f8ca1594a05/georiviere/settings/__init__.py#L252-L257) |
| 빌드 도구 `build_tool` | `pip` | [Dockerfile:84](https://github.com/Georiviere/Georiviere-admin/blob/ba8f6389aa5d18f60998c9d1192b8f8ca1594a05/Dockerfile#L84) |
| 빌드 명령 `build_command` | 미확인 (설치 외의 빌드 단계가 있음) | [Dockerfile:109](https://github.com/Georiviere/Georiviere-admin/blob/ba8f6389aa5d18f60998c9d1192b8f8ca1594a05/Dockerfile#L109) |
| 시작 명령 `start_command` | 미확인 (셸 스크립트로 시작) | [Dockerfile:52](https://github.com/Georiviere/Georiviere-admin/blob/ba8f6389aa5d18f60998c9d1192b8f8ca1594a05/Dockerfile#L52), [Dockerfile:111](https://github.com/Georiviere/Georiviere-admin/blob/ba8f6389aa5d18f60998c9d1192b8f8ca1594a05/Dockerfile#L111) |

### [S13 csadigital/ai-writer](https://github.com/csadigital/ai-writer/tree/e6b2ce2ba6bd9d755491e5fab98d56279140e36c)

| 칸 | 초안 | 근거 |
|---|---|---|
| 서버인가 `is_server` | `True` | [package.json:6](https://github.com/csadigital/ai-writer/blob/e6b2ce2ba6bd9d755491e5fab98d56279140e36c/package.json#L6), [app.js:151](https://github.com/csadigital/ai-writer/blob/e6b2ce2ba6bd9d755491e5fab98d56279140e36c/app.js#L151), [app.js:158](https://github.com/csadigital/ai-writer/blob/e6b2ce2ba6bd9d755491e5fab98d56279140e36c/app.js#L158) |
| 언어 `language` | `javascript` | [package.json:6](https://github.com/csadigital/ai-writer/blob/e6b2ce2ba6bd9d755491e5fab98d56279140e36c/package.json#L6) |
| 언어 버전 `version` | `>=22.12.0` | [package.json:38](https://github.com/csadigital/ai-writer/blob/e6b2ce2ba6bd9d755491e5fab98d56279140e36c/package.json#L38) |
| 프레임워크 `framework` | `express` | [app.js:2](https://github.com/csadigital/ai-writer/blob/e6b2ce2ba6bd9d755491e5fab98d56279140e36c/app.js#L2), [app.js:18](https://github.com/csadigital/ai-writer/blob/e6b2ce2ba6bd9d755491e5fab98d56279140e36c/app.js#L18), [package.json:27](https://github.com/csadigital/ai-writer/blob/e6b2ce2ba6bd9d755491e5fab98d56279140e36c/package.json#L27) |
| 시작 파일 `entry` | `app.js` | [package.json:6](https://github.com/csadigital/ai-writer/blob/e6b2ce2ba6bd9d755491e5fab98d56279140e36c/package.json#L6) |
| 포트 `port` | 후보 `3000` (환경변수 기본값) | [app.js:158](https://github.com/csadigital/ai-writer/blob/e6b2ce2ba6bd9d755491e5fab98d56279140e36c/app.js#L158) |
| 환경변수 이름 `env_names` | `DB_HOST`, `DB_NAME`, `DB_PASSWORD`, `DB_PORT`, `DB_USER`, `NODE_ENV`, `OPENAI_API_KEY`, `OPENAI_MODEL`, `PORT`, `SESSION_SECRET`, `TRUST_PROXY`, `npm_execpath` | [db.js:4-8](https://github.com/csadigital/ai-writer/blob/e6b2ce2ba6bd9d755491e5fab98d56279140e36c/db.js#L4-L8), [app.js:15](https://github.com/csadigital/ai-writer/blob/e6b2ce2ba6bd9d755491e5fab98d56279140e36c/app.js#L15), [app.js:20](https://github.com/csadigital/ai-writer/blob/e6b2ce2ba6bd9d755491e5fab98d56279140e36c/app.js#L20), [app.js:25](https://github.com/csadigital/ai-writer/blob/e6b2ce2ba6bd9d755491e5fab98d56279140e36c/app.js#L25), [app.js:152-153](https://github.com/csadigital/ai-writer/blob/e6b2ce2ba6bd9d755491e5fab98d56279140e36c/app.js#L152-L153), [app.js:158](https://github.com/csadigital/ai-writer/blob/e6b2ce2ba6bd9d755491e5fab98d56279140e36c/app.js#L158), 그 밖의 2줄은 [`S13.json`](answers/S13.json) |
| DB `db_candidates` | `mysql` | [db.js:2-11](https://github.com/csadigital/ai-writer/blob/e6b2ce2ba6bd9d755491e5fab98d56279140e36c/db.js#L2-L11), [package.json:30](https://github.com/csadigital/ai-writer/blob/e6b2ce2ba6bd9d755491e5fab98d56279140e36c/package.json#L30) |
| 빌드 도구 `build_tool` | `npm` | [package-lock.json:1](https://github.com/csadigital/ai-writer/blob/e6b2ce2ba6bd9d755491e5fab98d56279140e36c/package-lock.json#L1) |
| 빌드 명령 `build_command` | 해당 없음 (소스를 바로 실행) | [package.json:6](https://github.com/csadigital/ai-writer/blob/e6b2ce2ba6bd9d755491e5fab98d56279140e36c/package.json#L6) |
| 시작 명령 `start_command` | `node app.js` (script) | [package.json:6](https://github.com/csadigital/ai-writer/blob/e6b2ce2ba6bd9d755491e5fab98d56279140e36c/package.json#L6) |

### [S14 clintonwoo/hackernews-react-graphql](https://github.com/clintonwoo/hackernews-react-graphql/tree/6875c7233c2e0d82a910f8427c8d230f0858d048)

| 칸 | 초안 | 근거 |
|---|---|---|
| 서버인가 `is_server` | `True` | [package.json:24](https://github.com/clintonwoo/hackernews-react-graphql/blob/6875c7233c2e0d82a910f8427c8d230f0858d048/package.json#L24), [server/server.ts:208](https://github.com/clintonwoo/hackernews-react-graphql/blob/6875c7233c2e0d82a910f8427c8d230f0858d048/server/server.ts#L208) |
| 언어 `language` | 후보 `javascript`, `typescript` (`tsconfig.json`이 있음) | [package.json:24](https://github.com/clintonwoo/hackernews-react-graphql/blob/6875c7233c2e0d82a910f8427c8d230f0858d048/package.json#L24), [tsconfig.json:1](https://github.com/clintonwoo/hackernews-react-graphql/blob/6875c7233c2e0d82a910f8427c8d230f0858d048/tsconfig.json#L1), [nodemon.json:3](https://github.com/clintonwoo/hackernews-react-graphql/blob/6875c7233c2e0d82a910f8427c8d230f0858d048/nodemon.json#L3) |
| 언어 버전 `version` | `>=14.16.0` | [package.json:6](https://github.com/clintonwoo/hackernews-react-graphql/blob/6875c7233c2e0d82a910f8427c8d230f0858d048/package.json#L6) |
| 프레임워크 `framework` | 후보 `express`, `next` (프레임워크가 둘) | [server/server.ts:4](https://github.com/clintonwoo/hackernews-react-graphql/blob/6875c7233c2e0d82a910f8427c8d230f0858d048/server/server.ts#L4), [server/server.ts:62](https://github.com/clintonwoo/hackernews-react-graphql/blob/6875c7233c2e0d82a910f8427c8d230f0858d048/server/server.ts#L62), [server/server.ts:8](https://github.com/clintonwoo/hackernews-react-graphql/blob/6875c7233c2e0d82a910f8427c8d230f0858d048/server/server.ts#L8), [server/server.ts:43](https://github.com/clintonwoo/hackernews-react-graphql/blob/6875c7233c2e0d82a910f8427c8d230f0858d048/server/server.ts#L43) |
| 시작 파일 `entry` | `server/server.ts` | [server/server.ts:208](https://github.com/clintonwoo/hackernews-react-graphql/blob/6875c7233c2e0d82a910f8427c8d230f0858d048/server/server.ts#L208), [package.json:10](https://github.com/clintonwoo/hackernews-react-graphql/blob/6875c7233c2e0d82a910f8427c8d230f0858d048/package.json#L10), [tsconfig-server.json:6](https://github.com/clintonwoo/hackernews-react-graphql/blob/6875c7233c2e0d82a910f8427c8d230f0858d048/tsconfig-server.json#L6), [package.json:24](https://github.com/clintonwoo/hackernews-react-graphql/blob/6875c7233c2e0d82a910f8427c8d230f0858d048/package.json#L24) |
| 포트 `port` | 후보 `3000` (환경변수 기본값) | [src/config.ts:13](https://github.com/clintonwoo/hackernews-react-graphql/blob/6875c7233c2e0d82a910f8427c8d230f0858d048/src/config.ts#L13), [server/server.ts:208](https://github.com/clintonwoo/hackernews-react-graphql/blob/6875c7233c2e0d82a910f8427c8d230f0858d048/server/server.ts#L208) |
| 환경변수 이름 `env_names` | `APP_PORT`, `DB_URI`, `HN_API_URL`, `HN_API_VERSION`, `HOST_NAME`, `NODE_ENV` | [src/config.ts:5](https://github.com/clintonwoo/hackernews-react-graphql/blob/6875c7233c2e0d82a910f8427c8d230f0858d048/src/config.ts#L5), [src/config.ts:8-10](https://github.com/clintonwoo/hackernews-react-graphql/blob/6875c7233c2e0d82a910f8427c8d230f0858d048/src/config.ts#L8-L10), [src/config.ts:12-13](https://github.com/clintonwoo/hackernews-react-graphql/blob/6875c7233c2e0d82a910f8427c8d230f0858d048/src/config.ts#L12-L13) |
| DB `db_candidates` | 후보 `firebase` | [server/server.ts:49-51](https://github.com/clintonwoo/hackernews-react-graphql/blob/6875c7233c2e0d82a910f8427c8d230f0858d048/server/server.ts#L49-L51) |
| 빌드 도구 `build_tool` | `npm` | [package-lock.json:1](https://github.com/clintonwoo/hackernews-react-graphql/blob/6875c7233c2e0d82a910f8427c8d230f0858d048/package-lock.json#L1), [Dockerfile:13](https://github.com/clintonwoo/hackernews-react-graphql/blob/6875c7233c2e0d82a910f8427c8d230f0858d048/Dockerfile#L13) |
| 빌드 명령 `build_command` | 후보 `npm run build:prod`, `npm run build` (근거끼리 다름) | [Dockerfile:17](https://github.com/clintonwoo/hackernews-react-graphql/blob/6875c7233c2e0d82a910f8427c8d230f0858d048/Dockerfile#L17), [package.json:12](https://github.com/clintonwoo/hackernews-react-graphql/blob/6875c7233c2e0d82a910f8427c8d230f0858d048/package.json#L12), [package.json:10](https://github.com/clintonwoo/hackernews-react-graphql/blob/6875c7233c2e0d82a910f8427c8d230f0858d048/package.json#L10) |
| 시작 명령 `start_command` | 후보 `nodemon` (script) (한쪽에서만 명령을 얻음) | [package.json:23](https://github.com/clintonwoo/hackernews-react-graphql/blob/6875c7233c2e0d82a910f8427c8d230f0858d048/package.json#L23) |

### [S15 alexvcasillas/react-forum-system](https://github.com/alexvcasillas/react-forum-system/tree/4ed750736651afe7524f8c331fee0bbe932349be/backend)

| 칸 | 초안 | 근거 |
|---|---|---|
| 서버인가 `is_server` | `True` | [package.json:11](https://github.com/alexvcasillas/react-forum-system/blob/4ed750736651afe7524f8c331fee0bbe932349be/backend/package.json#L11), [src/app.js:81](https://github.com/alexvcasillas/react-forum-system/blob/4ed750736651afe7524f8c331fee0bbe932349be/backend/src/app.js#L81) |
| 언어 `language` | `javascript` | [package.json:11](https://github.com/alexvcasillas/react-forum-system/blob/4ed750736651afe7524f8c331fee0bbe932349be/backend/package.json#L11), [src/app.js:3](https://github.com/alexvcasillas/react-forum-system/blob/4ed750736651afe7524f8c331fee0bbe932349be/backend/src/app.js#L3) |
| 언어 버전 `version` | 미확인 (선언 없음) | — |
| 프레임워크 `framework` | `express` | [src/app.js:3](https://github.com/alexvcasillas/react-forum-system/blob/4ed750736651afe7524f8c331fee0bbe932349be/backend/src/app.js#L3), [src/app.js:22](https://github.com/alexvcasillas/react-forum-system/blob/4ed750736651afe7524f8c331fee0bbe932349be/backend/src/app.js#L22), [package.json:26](https://github.com/alexvcasillas/react-forum-system/blob/4ed750736651afe7524f8c331fee0bbe932349be/backend/package.json#L26) |
| 시작 파일 `entry` | `src/app.js` | [src/app.js:81](https://github.com/alexvcasillas/react-forum-system/blob/4ed750736651afe7524f8c331fee0bbe932349be/backend/src/app.js#L81), [package.json:13](https://github.com/alexvcasillas/react-forum-system/blob/4ed750736651afe7524f8c331fee0bbe932349be/backend/package.json#L13), [package.json:11](https://github.com/alexvcasillas/react-forum-system/blob/4ed750736651afe7524f8c331fee0bbe932349be/backend/package.json#L11) |
| 포트 `port` | 후보 `8080` (환경변수 기본값) | [src/config.js:4](https://github.com/alexvcasillas/react-forum-system/blob/4ed750736651afe7524f8c331fee0bbe932349be/backend/src/config.js#L4), [src/app.js:81](https://github.com/alexvcasillas/react-forum-system/blob/4ed750736651afe7524f8c331fee0bbe932349be/backend/src/app.js#L81) |
| 환경변수 이름 `env_names` | `AUTH_SECRET`, `ENV`, `MONGODB`, `PORT` | [src/app.js:20](https://github.com/alexvcasillas/react-forum-system/blob/4ed750736651afe7524f8c331fee0bbe932349be/backend/src/app.js#L20), [src/app.js:81](https://github.com/alexvcasillas/react-forum-system/blob/4ed750736651afe7524f8c331fee0bbe932349be/backend/src/app.js#L81), [src/db.js:8](https://github.com/alexvcasillas/react-forum-system/blob/4ed750736651afe7524f8c331fee0bbe932349be/backend/src/db.js#L8), [src/services/auth.service.js:13](https://github.com/alexvcasillas/react-forum-system/blob/4ed750736651afe7524f8c331fee0bbe932349be/backend/src/services/auth.service.js#L13) |
| DB `db_candidates` | `mongodb` | [src/db.js:6-13](https://github.com/alexvcasillas/react-forum-system/blob/4ed750736651afe7524f8c331fee0bbe932349be/backend/src/db.js#L6-L13), [package.json:31](https://github.com/alexvcasillas/react-forum-system/blob/4ed750736651afe7524f8c331fee0bbe932349be/backend/package.json#L31) |
| 빌드 도구 `build_tool` | 후보 `npm` (잠금 파일이 서비스 폴더 밖에 있음) | [package.json:14](https://github.com/alexvcasillas/react-forum-system/blob/4ed750736651afe7524f8c331fee0bbe932349be/backend/package.json#L14) |
| 빌드 명령 `build_command` | `npm run build` | [package.json:13-14](https://github.com/alexvcasillas/react-forum-system/blob/4ed750736651afe7524f8c331fee0bbe932349be/backend/package.json#L13-L14) |
| 시작 명령 `start_command` | `node dist/app.js` (script) | [package.json:11](https://github.com/alexvcasillas/react-forum-system/blob/4ed750736651afe7524f8c331fee0bbe932349be/backend/package.json#L11) |

### [S16 liyupi/yuindex](https://github.com/liyupi/yuindex/tree/1b74833b8a5edf71f9a832d4660748f2199a5f23/server)

| 칸 | 초안 | 근거 |
|---|---|---|
| 서버인가 `is_server` | `True` | [package.json:8](https://github.com/liyupi/yuindex/blob/1b74833b8a5edf71f9a832d4660748f2199a5f23/server/package.json#L8), [src/index.js:13](https://github.com/liyupi/yuindex/blob/1b74833b8a5edf71f9a832d4660748f2199a5f23/server/src/index.js#L13) |
| 언어 `language` | `javascript` | [package.json:8](https://github.com/liyupi/yuindex/blob/1b74833b8a5edf71f9a832d4660748f2199a5f23/server/package.json#L8), [src/index.js:1](https://github.com/liyupi/yuindex/blob/1b74833b8a5edf71f9a832d4660748f2199a5f23/server/src/index.js#L1) |
| 언어 버전 `version` | 후보 `16` (버전이 Dockerfile에만 있음) | [Dockerfile:3](https://github.com/liyupi/yuindex/blob/1b74833b8a5edf71f9a832d4660748f2199a5f23/server/Dockerfile#L3) |
| 프레임워크 `framework` | `express` | [src/server.js:1](https://github.com/liyupi/yuindex/blob/1b74833b8a5edf71f9a832d4660748f2199a5f23/server/src/server.js#L1), [src/server.js:26](https://github.com/liyupi/yuindex/blob/1b74833b8a5edf71f9a832d4660748f2199a5f23/server/src/server.js#L26), [package.json:17](https://github.com/liyupi/yuindex/blob/1b74833b8a5edf71f9a832d4660748f2199a5f23/server/package.json#L17) |
| 시작 파일 `entry` | `src/index.js` | [package.json:8](https://github.com/liyupi/yuindex/blob/1b74833b8a5edf71f9a832d4660748f2199a5f23/server/package.json#L8), [src/index.js:13](https://github.com/liyupi/yuindex/blob/1b74833b8a5edf71f9a832d4660748f2199a5f23/server/src/index.js#L13) |
| 포트 `port` | `7345` | [src/index.js:13](https://github.com/liyupi/yuindex/blob/1b74833b8a5edf71f9a832d4660748f2199a5f23/server/src/index.js#L13) |
| 환경변수 이름 `env_names` | `NODE_ENV` | [src/config/getConfig.js:6](https://github.com/liyupi/yuindex/blob/1b74833b8a5edf71f9a832d4660748f2199a5f23/server/src/config/getConfig.js#L6) |
| DB `db_candidates` | `mysql`, `redis` | [src/db.js:8-14](https://github.com/liyupi/yuindex/blob/1b74833b8a5edf71f9a832d4660748f2199a5f23/server/src/db.js#L8-L14), [src/db.js:20](https://github.com/liyupi/yuindex/blob/1b74833b8a5edf71f9a832d4660748f2199a5f23/server/src/db.js#L20), [src/server.js:13](https://github.com/liyupi/yuindex/blob/1b74833b8a5edf71f9a832d4660748f2199a5f23/server/src/server.js#L13), [src/server.js:59](https://github.com/liyupi/yuindex/blob/1b74833b8a5edf71f9a832d4660748f2199a5f23/server/src/server.js#L59) |
| 빌드 도구 `build_tool` | 후보 `yarn`, `npm` (근거끼리 다름) | [yarn.lock:1](https://github.com/liyupi/yuindex/blob/1b74833b8a5edf71f9a832d4660748f2199a5f23/server/yarn.lock#L1), [Dockerfile:11](https://github.com/liyupi/yuindex/blob/1b74833b8a5edf71f9a832d4660748f2199a5f23/server/Dockerfile#L11) |
| 빌드 명령 `build_command` | 해당 없음 (소스를 바로 실행) | [package.json:8](https://github.com/liyupi/yuindex/blob/1b74833b8a5edf71f9a832d4660748f2199a5f23/server/package.json#L8) |
| 시작 명령 `start_command` | 후보 `pm2-runtime npm start` (docker), `cross-env NODE_ENV=prod node src/index.js` (script) (두 근거가 다름) | [Dockerfile:17](https://github.com/liyupi/yuindex/blob/1b74833b8a5edf71f9a832d4660748f2199a5f23/server/Dockerfile#L17), [package.json:8](https://github.com/liyupi/yuindex/blob/1b74833b8a5edf71f9a832d4660748f2199a5f23/server/package.json#L8) |

### [S17 ronitgupta138/Apex-Matching-Engine](https://github.com/ronitgupta138/Apex-Matching-Engine/tree/e60935d50b76fd9075383d1cc5f0a307a2bacd4e)

| 칸 | 초안 | 근거 |
|---|---|---|
| 서버인가 `is_server` | `True` | [pom.xml:28](https://github.com/ronitgupta138/Apex-Matching-Engine/blob/e60935d50b76fd9075383d1cc5f0a307a2bacd4e/pom.xml#L28), [src/main/java/com/tradematching/TradeMatchingEngineApplication.java:7-13](https://github.com/ronitgupta138/Apex-Matching-Engine/blob/e60935d50b76fd9075383d1cc5f0a307a2bacd4e/src/main/java/com/tradematching/TradeMatchingEngineApplication.java#L7-L13) |
| 언어 `language` | `java` | [pom.xml:21](https://github.com/ronitgupta138/Apex-Matching-Engine/blob/e60935d50b76fd9075383d1cc5f0a307a2bacd4e/pom.xml#L21), [src/main/java/com/tradematching/TradeMatchingEngineApplication.java:9](https://github.com/ronitgupta138/Apex-Matching-Engine/blob/e60935d50b76fd9075383d1cc5f0a307a2bacd4e/src/main/java/com/tradematching/TradeMatchingEngineApplication.java#L9) |
| 언어 버전 `version` | `21` | [pom.xml:21](https://github.com/ronitgupta138/Apex-Matching-Engine/blob/e60935d50b76fd9075383d1cc5f0a307a2bacd4e/pom.xml#L21) |
| 프레임워크 `framework` | `spring` | [pom.xml:28](https://github.com/ronitgupta138/Apex-Matching-Engine/blob/e60935d50b76fd9075383d1cc5f0a307a2bacd4e/pom.xml#L28), [src/main/java/com/tradematching/TradeMatchingEngineApplication.java:7](https://github.com/ronitgupta138/Apex-Matching-Engine/blob/e60935d50b76fd9075383d1cc5f0a307a2bacd4e/src/main/java/com/tradematching/TradeMatchingEngineApplication.java#L7) |
| 시작 파일 `entry` | `src/main/java/com/tradematching/TradeMatchingEngineApplication.java` | [src/main/java/com/tradematching/TradeMatchingEngineApplication.java:7-13](https://github.com/ronitgupta138/Apex-Matching-Engine/blob/e60935d50b76fd9075383d1cc5f0a307a2bacd4e/src/main/java/com/tradematching/TradeMatchingEngineApplication.java#L7-L13) |
| 포트 `port` | 후보 `8080` (환경변수 기본값) | [src/main/resources/application.yml:2](https://github.com/ronitgupta138/Apex-Matching-Engine/blob/e60935d50b76fd9075383d1cc5f0a307a2bacd4e/src/main/resources/application.yml#L2), [Dockerfile:22](https://github.com/ronitgupta138/Apex-Matching-Engine/blob/e60935d50b76fd9075383d1cc5f0a307a2bacd4e/Dockerfile#L22) |
| 환경변수 이름 `env_names` | `PORT`, `SIMULATOR_ENABLED` | [src/main/resources/application.yml:2](https://github.com/ronitgupta138/Apex-Matching-Engine/blob/e60935d50b76fd9075383d1cc5f0a307a2bacd4e/src/main/resources/application.yml#L2), [src/main/resources/application.yml:20](https://github.com/ronitgupta138/Apex-Matching-Engine/blob/e60935d50b76fd9075383d1cc5f0a307a2bacd4e/src/main/resources/application.yml#L20), [Dockerfile:22](https://github.com/ronitgupta138/Apex-Matching-Engine/blob/e60935d50b76fd9075383d1cc5f0a307a2bacd4e/Dockerfile#L22) |
| DB `db_candidates` | `h2` | [src/main/resources/application.yml:8-10](https://github.com/ronitgupta138/Apex-Matching-Engine/blob/e60935d50b76fd9075383d1cc5f0a307a2bacd4e/src/main/resources/application.yml#L8-L10), [pom.xml:54-55](https://github.com/ronitgupta138/Apex-Matching-Engine/blob/e60935d50b76fd9075383d1cc5f0a307a2bacd4e/pom.xml#L54-L55) |
| 빌드 도구 `build_tool` | `maven` | [Dockerfile:9](https://github.com/ronitgupta138/Apex-Matching-Engine/blob/e60935d50b76fd9075383d1cc5f0a307a2bacd4e/Dockerfile#L9), [pom.xml:2](https://github.com/ronitgupta138/Apex-Matching-Engine/blob/e60935d50b76fd9075383d1cc5f0a307a2bacd4e/pom.xml#L2) |
| 빌드 명령 `build_command` | `mvn clean package -DskipTests` | [Dockerfile:9](https://github.com/ronitgupta138/Apex-Matching-Engine/blob/e60935d50b76fd9075383d1cc5f0a307a2bacd4e/Dockerfile#L9) |
| 시작 명령 `start_command` | 미확인 (명령 안에 환경변수 치환) | [Dockerfile:22](https://github.com/ronitgupta138/Apex-Matching-Engine/blob/e60935d50b76fd9075383d1cc5f0a307a2bacd4e/Dockerfile#L22) |

### [S18 jibitters/notifier](https://github.com/jibitters/notifier/tree/733e2849303735189e336e96064762221c8c428f)

| 칸 | 초안 | 근거 |
|---|---|---|
| 서버인가 `is_server` | `True` | [pom.xml:46](https://github.com/jibitters/notifier/blob/733e2849303735189e336e96064762221c8c428f/pom.xml#L46), [src/main/kotlin/ir/jibit/notifier/Application.kt:6-11](https://github.com/jibitters/notifier/blob/733e2849303735189e336e96064762221c8c428f/src/main/kotlin/ir/jibit/notifier/Application.kt#L6-L11) |
| 언어 `language` | `kotlin` | [pom.xml:25](https://github.com/jibitters/notifier/blob/733e2849303735189e336e96064762221c8c428f/pom.xml#L25), [src/main/kotlin/ir/jibit/notifier/Application.kt:9-10](https://github.com/jibitters/notifier/blob/733e2849303735189e336e96064762221c8c428f/src/main/kotlin/ir/jibit/notifier/Application.kt#L9-L10) |
| 언어 버전 `version` | `11` | [pom.xml:24](https://github.com/jibitters/notifier/blob/733e2849303735189e336e96064762221c8c428f/pom.xml#L24) |
| 프레임워크 `framework` | `spring` | [pom.xml:46](https://github.com/jibitters/notifier/blob/733e2849303735189e336e96064762221c8c428f/pom.xml#L46), [src/main/kotlin/ir/jibit/notifier/Application.kt:3](https://github.com/jibitters/notifier/blob/733e2849303735189e336e96064762221c8c428f/src/main/kotlin/ir/jibit/notifier/Application.kt#L3) |
| 시작 파일 `entry` | `src/main/kotlin/ir/jibit/notifier/Application.kt` | [src/main/kotlin/ir/jibit/notifier/Application.kt:6-11](https://github.com/jibitters/notifier/blob/733e2849303735189e336e96064762221c8c428f/src/main/kotlin/ir/jibit/notifier/Application.kt#L6-L11) |
| 포트 `port` | 미확인 (`EXPOSE`만 있음) | [Dockerfile:4](https://github.com/jibitters/notifier/blob/733e2849303735189e336e96064762221c8c428f/Dockerfile#L4) |
| 환경변수 이름 `env_names` | `MVNW_PASSWORD`, `MVNW_USERNAME` | [.mvn/wrapper/MavenWrapperDownloader.java:99-101](https://github.com/jibitters/notifier/blob/733e2849303735189e336e96064762221c8c428f/.mvn/wrapper/MavenWrapperDownloader.java#L99-L101) |
| DB `db_candidates` | 해당 없음 (DB 없음) | — |
| 빌드 도구 `build_tool` | `maven` | [pom.xml:2](https://github.com/jibitters/notifier/blob/733e2849303735189e336e96064762221c8c428f/pom.xml#L2), [.circleci/config.yml:15](https://github.com/jibitters/notifier/blob/733e2849303735189e336e96064762221c8c428f/.circleci/config.yml#L15) |
| 빌드 명령 `build_command` | 미확인 (빌드만 하는 명령이 없음) | [Dockerfile:2](https://github.com/jibitters/notifier/blob/733e2849303735189e336e96064762221c8c428f/Dockerfile#L2), [.circleci/config.yml:15](https://github.com/jibitters/notifier/blob/733e2849303735189e336e96064762221c8c428f/.circleci/config.yml#L15) |
| 시작 명령 `start_command` | `java -jar app.jar` (docker) | [Dockerfile:5](https://github.com/jibitters/notifier/blob/733e2849303735189e336e96064762221c8c428f/Dockerfile#L5) |

### [S19 ronitgupta138/Bharat-Spatial-Engine](https://github.com/ronitgupta138/Bharat-Spatial-Engine/tree/2fea64f4df6257cb83f8f23dd7278eb84401b72d)

| 칸 | 초안 | 근거 |
|---|---|---|
| 서버인가 `is_server` | `True` | [pom.xml:31](https://github.com/ronitgupta138/Bharat-Spatial-Engine/blob/2fea64f4df6257cb83f8f23dd7278eb84401b72d/pom.xml#L31), [src/main/java/com/bharatspatial/BharatSpatialApplication.java:6-11](https://github.com/ronitgupta138/Bharat-Spatial-Engine/blob/2fea64f4df6257cb83f8f23dd7278eb84401b72d/src/main/java/com/bharatspatial/BharatSpatialApplication.java#L6-L11) |
| 언어 `language` | `java` | [pom.xml:21](https://github.com/ronitgupta138/Bharat-Spatial-Engine/blob/2fea64f4df6257cb83f8f23dd7278eb84401b72d/pom.xml#L21), [src/main/java/com/bharatspatial/BharatSpatialApplication.java:9](https://github.com/ronitgupta138/Bharat-Spatial-Engine/blob/2fea64f4df6257cb83f8f23dd7278eb84401b72d/src/main/java/com/bharatspatial/BharatSpatialApplication.java#L9) |
| 언어 버전 `version` | `21` | [pom.xml:21](https://github.com/ronitgupta138/Bharat-Spatial-Engine/blob/2fea64f4df6257cb83f8f23dd7278eb84401b72d/pom.xml#L21) |
| 프레임워크 `framework` | `spring` | [pom.xml:31](https://github.com/ronitgupta138/Bharat-Spatial-Engine/blob/2fea64f4df6257cb83f8f23dd7278eb84401b72d/pom.xml#L31), [src/main/java/com/bharatspatial/BharatSpatialApplication.java:6](https://github.com/ronitgupta138/Bharat-Spatial-Engine/blob/2fea64f4df6257cb83f8f23dd7278eb84401b72d/src/main/java/com/bharatspatial/BharatSpatialApplication.java#L6) |
| 시작 파일 `entry` | `src/main/java/com/bharatspatial/BharatSpatialApplication.java` | [src/main/java/com/bharatspatial/BharatSpatialApplication.java:6-11](https://github.com/ronitgupta138/Bharat-Spatial-Engine/blob/2fea64f4df6257cb83f8f23dd7278eb84401b72d/src/main/java/com/bharatspatial/BharatSpatialApplication.java#L6-L11) |
| 포트 `port` | `8080` | [src/main/resources/application.yml:2](https://github.com/ronitgupta138/Bharat-Spatial-Engine/blob/2fea64f4df6257cb83f8f23dd7278eb84401b72d/src/main/resources/application.yml#L2) |
| 환경변수 이름 `env_names` | `JAVA_OPTS` | [Dockerfile:29](https://github.com/ronitgupta138/Bharat-Spatial-Engine/blob/2fea64f4df6257cb83f8f23dd7278eb84401b72d/Dockerfile#L29) |
| DB `db_candidates` | 해당 없음 (DB 없음) | — |
| 빌드 도구 `build_tool` | `maven` | [pom.xml:2](https://github.com/ronitgupta138/Bharat-Spatial-Engine/blob/2fea64f4df6257cb83f8f23dd7278eb84401b72d/pom.xml#L2), [Dockerfile:11](https://github.com/ronitgupta138/Bharat-Spatial-Engine/blob/2fea64f4df6257cb83f8f23dd7278eb84401b72d/Dockerfile#L11) |
| 빌드 명령 `build_command` | `./mvnw clean package -DskipTests -B` | [Dockerfile:11](https://github.com/ronitgupta138/Bharat-Spatial-Engine/blob/2fea64f4df6257cb83f8f23dd7278eb84401b72d/Dockerfile#L11) |
| 시작 명령 `start_command` | 미확인 (명령 안에 환경변수 치환) | [Dockerfile:29](https://github.com/ronitgupta138/Bharat-Spatial-Engine/blob/2fea64f4df6257cb83f8f23dd7278eb84401b72d/Dockerfile#L29) |

### [S20 openquartz/easy-event](https://github.com/openquartz/easy-event/tree/cb6ce90d732771e9d63e0508079b5a47aa81c465/easyevent-admin/easyevent-admin-server)

| 칸 | 초안 | 근거 |
|---|---|---|
| 서버인가 `is_server` | `True` | [pom.xml:23](https://github.com/openquartz/easy-event/blob/cb6ce90d732771e9d63e0508079b5a47aa81c465/easyevent-admin/easyevent-admin-server/pom.xml#L23), [src/main/java/com/openquartz/easyevent/admin/AdminApplication.java:10-16](https://github.com/openquartz/easy-event/blob/cb6ce90d732771e9d63e0508079b5a47aa81c465/easyevent-admin/easyevent-admin-server/src/main/java/com/openquartz/easyevent/admin/AdminApplication.java#L10-L16) |
| 언어 `language` | `java` | [Dockerfile:6](https://github.com/openquartz/easy-event/blob/cb6ce90d732771e9d63e0508079b5a47aa81c465/easyevent-admin/easyevent-admin-server/Dockerfile#L6), [src/main/java/com/openquartz/easyevent/admin/AdminApplication.java:14](https://github.com/openquartz/easy-event/blob/cb6ce90d732771e9d63e0508079b5a47aa81c465/easyevent-admin/easyevent-admin-server/src/main/java/com/openquartz/easyevent/admin/AdminApplication.java#L14) |
| 언어 버전 `version` | 후보 `8` (버전이 Dockerfile에만 있음) | [Dockerfile:1](https://github.com/openquartz/easy-event/blob/cb6ce90d732771e9d63e0508079b5a47aa81c465/easyevent-admin/easyevent-admin-server/Dockerfile#L1) |
| 프레임워크 `framework` | `spring` | [pom.xml:23](https://github.com/openquartz/easy-event/blob/cb6ce90d732771e9d63e0508079b5a47aa81c465/easyevent-admin/easyevent-admin-server/pom.xml#L23), [src/main/java/com/openquartz/easyevent/admin/AdminApplication.java:10](https://github.com/openquartz/easy-event/blob/cb6ce90d732771e9d63e0508079b5a47aa81c465/easyevent-admin/easyevent-admin-server/src/main/java/com/openquartz/easyevent/admin/AdminApplication.java#L10) |
| 시작 파일 `entry` | `src/main/java/com/openquartz/easyevent/admin/AdminApplication.java` | [src/main/java/com/openquartz/easyevent/admin/AdminApplication.java:10-16](https://github.com/openquartz/easy-event/blob/cb6ce90d732771e9d63e0508079b5a47aa81c465/easyevent-admin/easyevent-admin-server/src/main/java/com/openquartz/easyevent/admin/AdminApplication.java#L10-L16) |
| 포트 `port` | `8088` | [src/main/resources/application.yml:2](https://github.com/openquartz/easy-event/blob/cb6ce90d732771e9d63e0508079b5a47aa81c465/easyevent-admin/easyevent-admin-server/src/main/resources/application.yml#L2) |
| 환경변수 이름 `env_names` | 없음 (빈 목록으로 확정) | [src/main/java/com/openquartz/easyevent/admin/AdminApplication.java:15](https://github.com/openquartz/easy-event/blob/cb6ce90d732771e9d63e0508079b5a47aa81c465/easyevent-admin/easyevent-admin-server/src/main/java/com/openquartz/easyevent/admin/AdminApplication.java#L15) |
| DB `db_candidates` | `mysql` | [src/main/resources/application.yml:7-11](https://github.com/openquartz/easy-event/blob/cb6ce90d732771e9d63e0508079b5a47aa81c465/easyevent-admin/easyevent-admin-server/src/main/resources/application.yml#L7-L11), [pom.xml:34-35](https://github.com/openquartz/easy-event/blob/cb6ce90d732771e9d63e0508079b5a47aa81c465/easyevent-admin/easyevent-admin-server/pom.xml#L34-L35) |
| 빌드 도구 `build_tool` | `maven` | [pom.xml:2](https://github.com/openquartz/easy-event/blob/cb6ce90d732771e9d63e0508079b5a47aa81c465/easyevent-admin/easyevent-admin-server/pom.xml#L2) |
| 빌드 명령 `build_command` | 미확인 (빌드 명령 없음) | [Dockerfile:3-4](https://github.com/openquartz/easy-event/blob/cb6ce90d732771e9d63e0508079b5a47aa81c465/easyevent-admin/easyevent-admin-server/Dockerfile#L3-L4) |
| 시작 명령 `start_command` | `java -Djava.security.egd=file:/dev/./urandom -jar /app.jar` (docker) | [Dockerfile:6](https://github.com/openquartz/easy-event/blob/cb6ce90d732771e9d63e0508079b5a47aa81c465/easyevent-admin/easyevent-admin-server/Dockerfile#L6) |
