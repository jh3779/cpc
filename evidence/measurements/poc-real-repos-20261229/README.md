# #417 PoC 실제 저장소 답안지 초안 — 2026-12-29(화)

> **한 줄 요약**: 0안~3안을 실제 코드로 비교하려고 공개 저장소 20개의 정답을 미리 적은 초안이다. 서비스 25개, 판정 필드 11개씩 모두 275칸이다. **R08~R17(12개 서비스)은 `jeonggyoungkim`이, R01~R07과 R18~R20(13개 서비스)은 `Moreumi`가 검토했다(✅). 답은 아직 고정하지 않았고(⬜), 이 답안지로 잰 결과도 없다.**

- `answers/<번호>.json` — 서비스마다 정답 하나. 모양은 합성 사례의 정답(`code/server_guard/tests/data/poc/answers`)과 같다.
- `repos.json` — 저장소 이름, 고정한 커밋, 라이선스, 서비스 폴더. 받은 코드는 이 저장소에 넣지 않는다.

## 어떻게 적었나

- Claude가 고정한 커밋의 파일을 읽고 적었다. 공개 저장소의 코드로 답안지 초안을 만든 작업은 소유자(`jh3779`)가 D-032의 예외로 [사후 인정했다](https://github.com/jh3779/cpc/pull/623#issuecomment-8189975500). 0안~3안의 LLM에 이 코드를 보내려면 따로 승인을 받아야 한다.
- 분석기는 돌리지 않았다. 정답이 분석기의 답에 끌려가지 않게 하려는 것이다.
- ✅ 근거 409줄은 적은 글자가 그 줄에 실제로 있는지 자동으로 대조했다. ⬜ 값의 판단이 맞는지는 사람이 봐야 한다.
- 환경변수 이름은 코드를 따로 검색해 빠진 것이 없는지 대조했다.
- `.env`로 시작하는 파일은 근거로 쓰지 않았다.

## 검토하는 법

- 「갈릴 수 있는 칸」을 먼저 보고, 나머지는 「서비스별 초안」에서 값과 근거 줄을 본다. 근거의 경로는 서비스 폴더 기준이고, 제목을 누르면 그 폴더가 열린다.
- 분석기나 LLM의 결과를 보지 않고 코드만 보고 판단한다.
- 저장소 코드는 읽기만 한다. 설치하거나 실행하지 않는다.
- 검토가 끝나면 답을 고정하고 방식을 돌린다. 결과를 본 뒤에는 답을 고치지 않는다.

## 저장소 20개

| 번호 | 저장소 | 커밋 | 라이선스 | 서비스 폴더 |
|---|---|---|---|---|
| R01 | [lvthillo/python-flask-docker](https://github.com/lvthillo/python-flask-docker/tree/e328c6e4426686c8ea8a9d92b3fb9bee490bac55) | `e328c6e4` | MIT | `.` |
| R02 | [testdrivenio/django-on-docker](https://github.com/testdrivenio/django-on-docker/tree/26be9cd5f891734425e4fe754d6340b92180b471) | `26be9cd5` | MIT | `app` |
| R03 | [rafsaf/minimal-fastapi-postgres-template](https://github.com/rafsaf/minimal-fastapi-postgres-template/tree/261109fb4e0b1cb0473d6487818d41b10acb3627) | `261109fb` | MIT | `.` |
| R04 | [renceInbox/fastapi-todo](https://github.com/renceInbox/fastapi-todo/tree/62a71a9b0383c5d90f595cdd44754af61e4d2634) | `62a71a9b` | MIT | `.` |
| R05 | [alexOarga/docker-nginx-flask-celery-mysql-redis](https://github.com/alexOarga/docker-nginx-flask-celery-mysql-redis/tree/6193820088bb01a1541ee7354c1769448547e506) | `61938200` | MIT | `.` |
| R06 | [davidefiocco/streamlit-fastapi-model-serving](https://github.com/davidefiocco/streamlit-fastapi-model-serving/tree/311c838ba8a974a43cc4c4ccf1b11e254c71c41e) | `311c838b` | MIT | `fastapi`, `streamlit` |
| R07 | [AliBigdeli/FastApi-GRPC-Todo-Microservice-App](https://github.com/AliBigdeli/FastApi-GRPC-Todo-Microservice-App/tree/91d6621a3f2d6af45dba40da5bd463f11c7b96a6) | `91d6621a` | MIT | `services/todo-api`, `services/todo-grpc` |
| R08 | [geshan/nodejs-posgresql](https://github.com/geshan/nodejs-posgresql/tree/3a2251f95efa96cc533dd9a20530ee157c31f2a6) | `3a2251f9` | MIT | `.` |
| R09 | [didinj/node-express-postgresql-sequelize](https://github.com/didinj/node-express-postgresql-sequelize/tree/d65ad9447d1957b9e7efdf31c43b47a0907227a4) | `d65ad944` | MIT | `.` |
| R10 | [danielfsousa/express-rest-boilerplate](https://github.com/danielfsousa/express-rest-boilerplate/tree/b8bed6d7cfce3cf2ef89ec1b5e47b52dfc50e874) | `b8bed6d7` | MIT | `.` |
| R11 | [YuLeven/nodejs-graphql-mysql-example](https://github.com/YuLeven/nodejs-graphql-mysql-example/tree/a40cdc193143bb6b3ca8df1eb6d718731ccb2d6f) | `a40cdc19` | MIT | `.` |
| R12 | [mongodb-developer/mern-stack-example](https://github.com/mongodb-developer/mern-stack-example/tree/030c7a4e4f32c3f3db7688456552434634cfb14e) | `030c7a4e` | Apache-2.0 | `mern/server`, `mern/client` |
| R13 | [SafdarJamal/crud-app](https://github.com/SafdarJamal/crud-app/tree/6fbad40bd63375f23a89e927ec241d95aadfb676) | `6fbad40b` | MIT | `.` |
| R14 | [w3cj/express-api-starter-ts](https://github.com/w3cj/express-api-starter-ts/tree/c46ad4526400e0ae6640fdaa94d037aa7573600c) | `c46ad452` | MIT | `.` |
| R15 | [antonio-lazaro/prisma-express-typescript-boilerplate](https://github.com/antonio-lazaro/prisma-express-typescript-boilerplate/tree/346d60f6eb21dcee98f9ad63794958283091f248) | `346d60f6` | MIT | `.` |
| R16 | [msanvarov/nest-rest-typeorm-boilerplate](https://github.com/msanvarov/nest-rest-typeorm-boilerplate/tree/c528b47f91583a0017a8b388dfde405d700799fc) | `c528b47f` | MIT | `.` |
| R17 | [robertlinde/next-nest-turbo-boilerplate](https://github.com/robertlinde/next-nest-turbo-boilerplate/tree/8b906821824c47d7cef8ae05b36768f7142e23f0) | `8b906821` | MIT | `apps/nestjs-backend`, `apps/nextjs-frontend` |
| R18 | [khoubyari/spring-boot-rest-example](https://github.com/khoubyari/spring-boot-rest-example/tree/c10defe2d3f44327495ffde0b1ab05470a8f1453) | `c10defe2` | MIT | `.` |
| R19 | [huseynovvusal/spring-blog-api](https://github.com/huseynovvusal/spring-blog-api/tree/840d997872d5eeb9e60f1904fac6f11da8032822) | `840d9978` | MIT | `.` |
| R20 | [ivangfr/springboot-react-jwt-token](https://github.com/ivangfr/springboot-react-jwt-token/tree/9a838b1fbb11f2438135c242048249aff35815e1) | `9a838b1f` | MIT | `order-api`, `order-ui` |

## 따로 집계하는 칸

아래 31칸은 방식을 비교하는 기본 합계에서 빼고, 표를 하나 더 만들어 방식마다 따로 적습니다. 버전 25칸도 전부터 합계에서 빼므로, 기본 합계는 275칸 중 219칸입니다.

| 칸 | 서비스 | 정답 | 따로 적는 이유 |
|---|---|---|---|
| `db_candidates` 9칸 | R01, R06a, R06b, R07a, R12b, R13, R14, R17b, R20b | 해당 없음 (`no_database`) | 분석하는 쪽은 `unknown`을 내기로 했습니다([#486](https://github.com/jh3779/cpc/issues/486)). |
| `env_names` 11칸 | R01, R04, R06a, R06b, R07a, R12b, R13, R17b, R18, R20a, R20b | 빈 목록으로 확정 | 0안은 이름을 찾지 못하면 `unknown`을 냅니다. 이름을 실제로 놓친 것과 섞이지 않게 합니다. |
| `env_names` 1칸 | R03 | 이름 18개로 확정 | 묶음 이름을 적지 않는다는 기준이 지시문에 아직 없습니다. 그 이름까지 답하면 오확정으로 셉니다(아래 「환경변수를 적은 기준」). |
| `build_command` 4칸 | R03, R04, R05, R10 | 해당 없음 | 정답이 쓰는 근거가 분석 도구보다 넓습니다(아래 「빌드가 필요 없다고 적은 기준」). |
| `build_command` 2칸 | R18, R19 | 후보 | 정답은 README와 CI 설정의 명령까지 적었지만, 0안의 분석기는 `Dockerfile`과 `package.json`만 읽습니다. |
| `entry` 4칸 | R14, R15, R16, R17a | 빌드 전 원본 파일로 확정 | 0안의 규칙 분석기는 시작 명령이 띄우는 파일만 찾습니다(아래 「진입점을 적은 기준」). |

**집계 방법**: 채점 결과에는 서비스와 칸마다 판정이 남습니다. 네 방식 모두에서 위 31칸의 판정을 기본 합계에서 빼고, 같은 31칸을 따로 셉니다. 취합기(`poc_collect.py`)의 표는 버전만 빼므로 그 합계를 그대로 쓰지 않습니다.

## DB가 없을 때의 표기

위 9개 서비스는 #486의 합의대로 `not_applicable`, 이유는 `no_database`로 적었습니다. 채점기(`poc_db_scoring.py`)는 낸 값에 따라 다르게 셉니다.

- `unknown`을 내면 누락(`missed`)으로 셉니다.
- DB 후보를 내면 사람이 다시 볼 칸(`needs_review`)으로 셉니다.
- DB를 쓴다고 확정하면 오확정(`wrong_confirmed`)으로 셉니다.

## 환경변수를 적은 기준

- 애플리케이션 코드와 실행 설정이 읽는 이름을 적습니다.
- 설정 클래스로 읽는 이름은 확정하고 대문자로 적습니다(R03, [정리](https://github.com/jh3779/cpc/issues/417#issuecomment-8203014166)의 4번).
- 읽는 곳이 없으면 빈 목록으로 확정하고, 확인한 시작 파일의 줄을 근거로 적습니다([정리](https://github.com/jh3779/cpc/issues/417#issuecomment-8203014166)의 10번). 화면만 있는 폴더는 화면을 시작하는 파일의 줄을 적었습니다. 위 11개 서비스에 Kotlin 파일은 없습니다. 설정 클래스는 R18에만 있고, 「갈릴 수 있는 칸」에 따로 적었습니다.
- 값을 넣기만 하는 코드는 읽는 것으로 보지 않습니다(R12a의 `seed.js:18`). 밖에서 준 값이 있으면 그 값을 쓰는 `os.environ.setdefault`는 읽는 것으로 봅니다(R02의 `DJANGO_SETTINGS_MODULE`).
- 설정 클래스 안에 묶음이 있으면 `DATABASE__HOSTNAME`처럼 끝 항목까지 이은 이름만 적습니다(R03). 묶음 전체를 JSON으로 받는 `DATABASE`, `SECURITY`, `PROMETHEUS`는 같은 값을 넣는 다른 방법이라 적지 않습니다. ⬜ `Moreumi`는 이 셋도 넣자고 제안했습니다. 끝 항목의 이름만 적는다는 기준이 지시문에 들어간 코드로 1안~3안을 실행할 때만 이 칸을 기본 합계에 넣고, 그 전에는 따로 집계합니다.
- 배포 스크립트만 읽는 이름(R10의 `DEPLOY_SERVER`), 함께 띄우는 다른 컨테이너만 쓰는 이름(R17a의 `POSTGRES_DB`), 프레임워크가 스스로 읽거나 넣는 이름(R17b의 `PORT`, R20b의 `import.meta.env.DEV`)은 적지 않습니다. ⬜ `Moreumi`는 `DEV`도 넣자고 제안했습니다.

## 진입점을 적은 기준

- 빌드 결과물을 실행하더라도, 빌드 설정이나 빌드 명령으로 원본 파일과의 연결이 보이면 **원본 파일을 확정**합니다. 연결이 보이지 않으면 후보로 적습니다. [#417](https://github.com/jh3779/cpc/issues/417#issuecomment-8203014166)의 5번에서 합의한 기준입니다.
- R14, R15, R16, R17a의 `entry`가 여기에 해당합니다. 모두 `tsconfig.json`의 `outDir`와 빌드 명령을 근거로 적었습니다.
- ⬜ 지금은 지시문(`poc_role_prompts.py`)과 0안의 규칙 분석기(`entry_port.py`)가 모두 시작 명령이 띄우는 파일을 답합니다. 지시문만 고치면 0안은 여전히 다른 기준으로 답하므로, 이 4칸은 네 방식 모두에서 기본 합계에서 빼고 따로 집계합니다.
- 규칙 분석기와 지시문을 모두 이 기준으로 고친 코드로 네 방식을 실행할 때만 이 4칸을 기본 합계에 넣습니다.

## 빌드가 필요 없다고 적은 기준

빌드 명령이 없고 소스를 바로 실행하는 줄이 서비스 폴더 안에 있을 때만 `not_applicable`로 적었습니다.

- R03, R04, R05, R10은 셸 스크립트, compose, 또는 여러 단계로 된 명령에 소스를 바로 실행하는 줄이 있어 그 줄을 근거로 적었습니다. 시작 명령 칸은 지시문이 보라고 한 자리에서 명령 하나를 얻지 못해 미확인입니다.
- [빌드 결과 형식](../../../docs/02_technical-design/CPC-417-B-도구인자-빌드결과-초안-20261224.md)의 판정 순서는 시작 명령 분석의 결과만 쓰므로, 분석 도구는 이 4칸에 `unknown`을 낼 수 있습니다. 정답에는 도구가 찾을 수 있는지와 상관없이 실제 상태를 적고, 비교할 때 따로 집계합니다.
- 다른 두 답안지([#623](https://github.com/jh3779/cpc/pull/623), [#628](https://github.com/jh3779/cpc/pull/628))도 같은 방식으로 적었습니다.
- R02는 그 줄이 서비스 폴더 밖에만 있고, R09는 시작하는 줄이 없어 `unknown`으로 적었습니다.

## 팀이 정할 것

초안은 아래 제안대로 적었습니다.

| 정할 것 | 걸리는 저장소 | 제안 | 의견 |
|---|---|---|---|
| 화면만 있는 폴더의 서버 여부 | R12b, R13, R20b | 「아님」으로 확정 | ✅ `jeonggyoungkim` 동의([검토](https://github.com/jh3779/cpc/pull/620#pullrequestreview-6553777284)), `Moreumi` 동의([검토](https://github.com/jh3779/cpc/issues/417#issuecomment-8189866260)) |
| 화면만 있는 폴더의 프레임워크, 진입점, 포트 | R12b, R13, R20b | 이번 실험은 `unknown`(`no_server`) | ✅ `jeonggyoungkim` 동의([검토](https://github.com/jh3779/cpc/pull/620#pullrequestreview-6553777284)), `Moreumi` 동의([검토](https://github.com/jh3779/cpc/pull/620#issuecomment-8206795823)) |
| Next.js를 서버로 볼지 | R17b | 서버로 봄 | ✅ `jeonggyoungkim` 동의([검토](https://github.com/jh3779/cpc/pull/620#pullrequestreview-6553777284)), `Moreumi` 동의([검토](https://github.com/jh3779/cpc/pull/620#issuecomment-8206795823)) |
| NestJS, Streamlit, Next.js를 프레임워크 값으로 적을지 | R06b, R16, R17 | 이름 그대로 적음 | `jeonggyoungkim` 동의([검토](https://github.com/jh3779/cpc/pull/620#pullrequestreview-6553777284)). `nest`, `nextjs`처럼 허용할 다른 표기를 고정 전에 정하자고 제안. `Moreumi`도 동의([검토](https://github.com/jh3779/cpc/pull/620#issuecomment-8206795823)). ⬜ 허용할 표기는 아직 정하지 않음 |
| gRPC 서버를 서버로 볼지 | R07b | 서버로 봄 | ✅ `jeonggyoungkim` 동의([검토](https://github.com/jh3779/cpc/pull/620#pullrequestreview-6553777284)), `Moreumi` 동의([검토](https://github.com/jh3779/cpc/pull/620#issuecomment-8206795823)) |
| 빌드 전 파일(`src/*.ts`)을 진입점으로 볼지 | R14, R15, R16, R17a | 빌드 설정으로 실행 파일과의 연결이 보이면 확정 | ✅ `Moreumi` 제안([정리](https://github.com/jh3779/cpc/issues/417#issuecomment-8203014166)의 5번), `jeonggyoungkim` 동의([#417](https://github.com/jh3779/cpc/issues/417#issuecomment-8205602326)) |
| API와 작업자가 한 폴더에 있을 때 | R05 | API를 기준으로 적음 | ✅ `jeonggyoungkim` 동의([검토](https://github.com/jh3779/cpc/pull/620#pullrequestreview-6553777284)), `Moreumi` 동의([검토](https://github.com/jh3779/cpc/pull/620#issuecomment-8206795823)) |
| 개발용과 운영용 Dockerfile이 다를 때 | R02 | `Dockerfile`을 기준으로 함 | `jeonggyoungkim`은 운영 배포 설정이 가리키는 파일을 먼저 보자고 제안([검토](https://github.com/jh3779/cpc/pull/620#pullrequestreview-6553777284)). R02는 `docker-compose.prod.yml`이 `Dockerfile.prod`를 가리키지만, 버전과 시작 명령의 답은 두 파일이 같음. `Moreumi`는 이번 실험에 한해 `Dockerfile` 기준에 동의([검토](https://github.com/jh3779/cpc/pull/620#issuecomment-8206795823)) |
| `yarn build`와 `yarn run build` | yarn을 쓰는 곳 | 같은 명령으로 채점. 채점기는 아직 글자가 같아야 정답으로 세므로, 답을 고정하기 전에 고침 | ✅ `jeonggyoungkim` 동의([검토](https://github.com/jh3779/cpc/pull/620#pullrequestreview-6553777284)), `Moreumi` 동의([검토](https://github.com/jh3779/cpc/issues/417#issuecomment-8189866260)) |

## 갈릴 수 있는 칸

45칸입니다. 여기부터 봐 주시면 됩니다.

| 서비스 | 칸 | 초안 | 판단 |
|---|---|---|---|
| R12b | `is_server` | `False` | 화면만 있는 폴더를 「서버 아님」으로 확정했습니다. 개발 서버를 띄우는 명령은 서버로 보지 않았습니다. |
| R13 | `is_server` | `False` | 화면만 있는 폴더를 「서버 아님」으로 확정했습니다. 개발 서버를 띄우는 명령은 서버로 보지 않았습니다. |
| R20b | `is_server` | `False` | 화면만 있는 폴더를 「서버 아님」으로 확정했습니다. 개발 서버를 띄우는 명령은 서버로 보지 않았습니다. |
| R02 | `is_server` | 후보 `True` | 서버를 띄우는 명령이 서비스 폴더 밖의 compose 파일에만 있어 후보로 뒀습니다. |
| R07a | `is_server` | 후보 `True` | 서버를 띄우는 명령이 서비스 폴더 밖의 compose 파일에만 있어 후보로 뒀습니다. |
| R07b | `is_server` | `True` | 웹이 아닌 gRPC 서버를 서버로 확정했습니다. |
| R07b | `framework` | 미확인 (not_a_web_framework) | gRPC 서버는 확인되지만 웹 프레임워크를 적는 칸이라, 이번 실험에서는 미확인으로 뒀습니다. |
| R06b | `framework` | `streamlit` | `streamlit`을 웹 프레임워크로 봤습니다. |
| R16 | `framework` | `nestjs` | 이름을 `nestjs`로 적었습니다. `nest`나 `@nestjs/core`로 답하면 틀린 것으로 채점됩니다. |
| R17a | `framework` | `nestjs` | 이름을 `nestjs`로 적었습니다. `nest`나 `@nestjs/core`로 답하면 틀린 것으로 채점됩니다. |
| R17b | `framework` | `next` | 이름을 `next`로 적었습니다. `nextjs`로 답하면 틀린 것으로 채점됩니다. |
| R02 | `entry` | 후보 `manage.py`, `hello_django.wsgi:application` | 시작 명령이 폴더 안에 없어 후보로 뒀습니다. |
| R07a | `entry` | 후보 `app.main:app` | 시작 명령이 폴더 안에 없어 후보로 뒀습니다. |
| R14 | `entry` | `src/index.ts` | 실행하는 것은 빌드 결과물이지만 빌드 설정으로 원본과의 연결이 보여, 원본 파일로 확정했습니다. |
| R15 | `entry` | `src/index.ts` | 실행하는 것은 빌드 결과물이지만 빌드 설정으로 원본과의 연결이 보여, 원본 파일로 확정했습니다. |
| R16 | `entry` | `src/main.ts` | 실행하는 것은 빌드 결과물이지만 빌드 설정으로 원본과의 연결이 보여, 원본 파일로 확정했습니다. |
| R17a | `entry` | `src/main.ts` | 실행하는 것은 빌드 결과물이지만 빌드 설정으로 원본과의 연결이 보여, 원본 파일로 확정했습니다. |
| R17b | `entry` | 미확인 (framework_convention) | Next.js는 시작 파일이 따로 없어 미확인으로 뒀습니다. |
| R09 | `entry` | `server.js` | 시작 명령이 없지만 서버를 여는 파일이 하나라 확정했습니다. `package.json`이 가리키는 `index.js`는 없습니다. |
| R20b | `port` | 미확인 (no_server) | 개발 서버 포트 3000은 서비스 포트로 보지 않았습니다. |
| R17b | `port` | 후보 `3000` | `ENV PORT=3000`을 덮을 수 있는 기본값으로 봤습니다. |
| R02 | `env_names` | `DATABASE, DEBUG, DJANGO_ALLOWED_HOSTS, DJANGO_SETTINGS_MODULE, SECRET_KEY, SQL_DATABASE, SQL_ENGINE, SQL_HOST, SQL_PASSWORD, SQL_PORT, SQL_USER` | `DJANGO_SETTINGS_MODULE`은 `os.environ.setdefault`로 기본값만 정하고 밖에서 준 값을 그대로 쓰므로 넣었습니다. |
| R03 | `env_names` | `DATABASE__DB, DATABASE__HOSTNAME, DATABASE__PASSWORD, DATABASE__PORT, DATABASE__USERNAME, LOG_LEVEL, PROMETHEUS__ADDR, PROMETHEUS__ENABLED, PROMETHEUS__PORT, PROMETHEUS__STOP_DELAY_SECS, SECURITY__ALLOWED_HOSTS, SECURITY__BACKEND_CORS_ORIGINS, SECURITY__JWT_ACCESS_TOKEN_EXPIRE_SECS, SECURITY__JWT_ALGORITHM, SECURITY__JWT_ISSUER, SECURITY__JWT_REFRESH_TOKEN_EXPIRE_SECS, SECURITY__JWT_SECRET_KEY, SECURITY__PASSWORD_BCRYPT_ROUNDS` | 설정 클래스의 필드 18개를 모두 환경변수로 확정했습니다. 이름은 대문자로 적고, 중첩 이름은 `__`로 이었습니다. |
| R12a | `env_names` | `ATLAS_URI, PORT` | `seed.js:18`은 환경변수에 값을 넣기만 합니다. 이름을 알 수 없는 읽기가 아니라서 읽는 이름 둘을 확정했습니다. |
| R17b | `env_names` | `없음` | 코드는 환경변수를 읽지 않습니다. Next.js가 스스로 읽는 `PORT`는 넣지 않았습니다. |
| R18 | `env_names` | `없음` | Spring 설정 클래스(`ServiceProperties.java:11`)가 있지만 값은 `application.yml`에서 읽고, 환경변수 이름을 따로 적은 곳은 없어 빈 목록으로 뒀습니다. |
| R20b | `env_names` | `없음` | `Constants.js:13`의 `import.meta.env.DEV`는 Vite가 넣는 상수라 환경변수로 세지 않았습니다. |
| R09 | `db_candidates` | 후보 `postgres`, `mysql` | 개발은 postgres, 시험과 운영은 mysql입니다. 드라이버는 postgres만 있습니다. |
| R02 | `db_candidates` | 후보 `sqlite`, `postgres` | DB 종류를 환경변수로 골라 후보로 뒀습니다. |
| R16 | `db_candidates` | 후보 `mysql` | DB 종류를 환경변수로 골라 후보로 뒀습니다. |
| R18 | `db_candidates` | `h2` | `h2`만 적었습니다. `hsqldb`는 의존성에만 있고 설정에 없습니다. |
| R03 | `build_tool` | 후보 `uv`, `pip` | 잠금 파일은 uv인데 설치는 pip로 합니다. 규칙대로 둘 다 후보로 뒀습니다. |
| R07a | `build_command` | `python -m grpc_tools.protoc -I ./protobuf --python_out=. --grpc_python_out=. todo.proto` | protobuf 코드 생성을 빌드 명령으로 확정했습니다. |
| R07b | `build_command` | `python -m grpc_tools.protoc -I ./protobuf --python_out=. --grpc_python_out=. todo.proto` | protobuf 코드 생성을 빌드 명령으로 확정했습니다. |
| R17a | `build_command` | `npm run build` | Dockerfile은 `turbo run build`를 쓰지만 `package.json`의 `build`를 답으로 적었습니다. |
| R17b | `build_command` | `npm run build` | Dockerfile은 `turbo run build`를 쓰지만 `package.json`의 `build`를 답으로 적었습니다. |
| R18 | `build_command` | 후보 `mvn clean package` | README에만 있는 명령이라 후보로 뒀습니다. |
| R19 | `build_command` | 후보 `./gradlew clean build`, `./gradlew assemble` | README와 CI 설정의 명령이 달라 둘 다 후보로 뒀습니다. |
| R03 | `start_command` | 미확인 (dynamic_or_multi_step) | 셸 스크립트나 compose에 명령이 있지만 지시문이 보라고 한 자리가 아니라 미확인으로 뒀습니다. 진입점과 포트는 그 줄을 근거로 확정했습니다. |
| R04 | `start_command` | 미확인 (dynamic_or_multi_step) | 셸 스크립트나 compose에 명령이 있지만 지시문이 보라고 한 자리가 아니라 미확인으로 뒀습니다. 진입점과 포트는 그 줄을 근거로 확정했습니다. |
| R05 | `start_command` | 미확인 (no_run_command) | 셸 스크립트나 compose에 명령이 있지만 지시문이 보라고 한 자리가 아니라 미확인으로 뒀습니다. 진입점과 포트는 그 줄을 근거로 확정했습니다. |
| R13 | `start_command` | `react-scripts start` (script) | `scripts.start`가 개발 서버지만 규칙에 적힌 자리라 확정했습니다. |
| R20b | `start_command` | `vite` (script) | `scripts.start`가 개발 서버지만 규칙에 적힌 자리라 확정했습니다. |
| R17a | `start_command` | 후보 `node dist/src/main` (docker), `nest start` (script) | 파일 이름이 소문자 `dockerfile`입니다. 분석기가 `Dockerfile`만 찾으면 놓칩니다. |
| R17b | `start_command` | `node_modules/.bin/next start` (docker) | 파일 이름이 소문자 `dockerfile`입니다. 분석기가 `Dockerfile`만 찾으면 놓칩니다. |

## 서비스별 초안

### [R01 lvthillo/python-flask-docker](https://github.com/lvthillo/python-flask-docker/tree/e328c6e4426686c8ea8a9d92b3fb9bee490bac55)

| 칸 | 초안 | 근거 |
|---|---|---|
| `is_server` | `True` | `Dockerfile:8`, `src/app.py:18` |
| `language` | `python` | `Dockerfile:7`, `src/app.py:1` |
| `version` | 후보 `3.15` | `Dockerfile:1` |
| `framework` | `flask` | `src/app.py:1`, `src/app.py:4` |
| `entry` | `src/app.py` | `Dockerfile:8` |
| `port` | `8080` | `src/app.py:18` |
| `env_names` | `없음` | `src/app.py:18` |
| `db_candidates` | 해당 없음 (no_database) | - |
| `build_tool` | `pip` | `Dockerfile:5` |
| `build_command` | 해당 없음 (install_only) | - |
| `start_command` | `python src/app.py` (docker) | `Dockerfile:7`, `Dockerfile:8` |

### [R02 testdrivenio/django-on-docker / app](https://github.com/testdrivenio/django-on-docker/tree/26be9cd5f891734425e4fe754d6340b92180b471/app)

| 칸 | 초안 | 근거 |
|---|---|---|
| `is_server` | 후보 `True` | `manage.py:18`, `requirements.txt:1` |
| `language` | `python` | `Dockerfile:17`, `manage.py:1` |
| `version` | 후보 `3.11.4` | `Dockerfile:2` |
| `framework` | `django` | `requirements.txt:1`, `manage.py:11` |
| `entry` | 후보 `manage.py`, `hello_django.wsgi:application` | `manage.py:22`, `hello_django/wsgi.py:16` |
| `port` | 미확인 (not_declared) | - |
| `env_names` | `DATABASE, DEBUG, DJANGO_ALLOWED_HOSTS, DJANGO_SETTINGS_MODULE, SECRET_KEY, SQL_DATABASE, SQL_ENGINE, SQL_HOST, SQL_PASSWORD, SQL_PORT, SQL_USER` | `entrypoint.sh:3`, `hello_django/settings.py:23`, `hello_django/settings.py:25`, `hello_django/settings.py:29`, `hello_django/settings.py:82-87`, `manage.py:9`, `hello_django/wsgi.py:14` |
| `db_candidates` | 후보 `sqlite`, `postgres` | `hello_django/settings.py:82`, `requirements.txt:3`, `entrypoint.sh:3` |
| `build_tool` | `pip` | `Dockerfile:17` |
| `build_command` | 미확인 (no_build_command) | - |
| `start_command` | 미확인 (dynamic_or_multi_step) | `Dockerfile:28`, `entrypoint.sh:17` |

### [R03 rafsaf/minimal-fastapi-postgres-template](https://github.com/rafsaf/minimal-fastapi-postgres-template/tree/261109fb4e0b1cb0473d6487818d41b10acb3627)

| 칸 | 초안 | 근거 |
|---|---|---|
| `is_server` | `True` | `Dockerfile:43`, `app/main.py:15` |
| `language` | `python` | `pyproject.toml:17`, `app/main.py:3` |
| `version` | `>=3.15,<3.16` | `pyproject.toml:17` |
| `framework` | `fastapi` | `app/main.py:3`, `app/main.py:15` |
| `entry` | `app.main:app` | `Dockerfile:43`, `app/main.py:15` |
| `port` | `8000` | `Dockerfile:43` |
| `env_names` | `DATABASE__DB, DATABASE__HOSTNAME, DATABASE__PASSWORD, DATABASE__PORT, DATABASE__USERNAME, LOG_LEVEL, PROMETHEUS__ADDR, PROMETHEUS__ENABLED, PROMETHEUS__PORT, PROMETHEUS__STOP_DELAY_SECS, SECURITY__ALLOWED_HOSTS, SECURITY__BACKEND_CORS_ORIGINS, SECURITY__JWT_ACCESS_TOKEN_EXPIRE_SECS, SECURITY__JWT_ALGORITHM, SECURITY__JWT_ISSUER, SECURITY__JWT_REFRESH_TOKEN_EXPIRE_SECS, SECURITY__JWT_SECRET_KEY, SECURITY__PASSWORD_BCRYPT_ROUNDS` | `app/core/config.py:29-39`, `app/core/config.py:43-47`, `app/core/config.py:51-54`, `app/core/config.py:57`, `app/core/config.py:62`, `app/core/config.py:79` |
| `db_candidates` | `postgres` | `app/core/config.py:68`, `app/core/database_session.py:24` |
| `build_tool` | 후보 `uv`, `pip` | `uv.lock:1`, `Dockerfile:10`, `Dockerfile:19` |
| `build_command` | 해당 없음 (install_only) | `Dockerfile:19`, `Dockerfile:43` |
| `start_command` | 미확인 (dynamic_or_multi_step) | `Dockerfile:39`, `Dockerfile:43`, `init.sh:8` |

### [R04 renceInbox/fastapi-todo](https://github.com/renceInbox/fastapi-todo/tree/62a71a9b0383c5d90f595cdd44754af61e4d2634)

| 칸 | 초안 | 근거 |
|---|---|---|
| `is_server` | `True` | `start:7`, `main.py:21` |
| `language` | `python` | `main.py:4`, `requirements.txt:7` |
| `version` | 후보 `3.12` | `Dockerfile:1` |
| `framework` | `fastapi` | `main.py:4`, `main.py:21` |
| `entry` | `main:app` | `start:7`, `main.py:21` |
| `port` | `8001` | `start:7` |
| `env_names` | `없음` | `main.py:21` |
| `db_candidates` | `sqlite` | `database.py:5`, `database.py:7` |
| `build_tool` | `pip` | `Dockerfile:9` |
| `build_command` | 해당 없음 (install_only) | `Dockerfile:9`, `start:7` |
| `start_command` | 미확인 (dynamic_or_multi_step) | `docker-compose.yml:12`, `start:7` |

### [R05 alexOarga/docker-nginx-flask-celery-mysql-redis](https://github.com/alexOarga/docker-nginx-flask-celery-mysql-redis/tree/6193820088bb01a1541ee7354c1769448547e506)

| 칸 | 초안 | 근거 |
|---|---|---|
| `is_server` | `True` | `docker-compose.yml:38`, `src/app/app.py:15` |
| `language` | `python` | `src/app/app.py:7`, `requirements.txt:1` |
| `version` | 후보 `3.7.10` | `docker/backend/Dockerfile:2` |
| `framework` | `flask` | `src/app/app.py:7`, `src/app/app.py:15` |
| `entry` | `src.app.wsgi:app` | `docker-compose.yml:38`, `src/app/wsgi.py:1` |
| `port` | `5000` | `docker-compose.yml:38` |
| `env_names` | `APP_SETTINGS, CELERY_BROKER_URL, CELERY_IMPORTS, CELERY_RESULT_BACKEND, MYSQL_DATABASE, MYSQL_HOST, MYSQL_PASSWORD, MYSQL_USER, REDIS_BROKER_URL, SECRET_KEY` | `src/app/app.py:16`, `src/app/config.py:8`, `src/app/config.py:25-28`, `src/app/config.py:32-34`, `src/app/celery_app.py:8` |
| `db_candidates` | `mysql`, `redis` | `src/app/config.py:24`, `src/app/app.py:22`, `src/app/app.py:32`, `src/app/celery_app.py:6` |
| `build_tool` | `pip` | `docker/backend/Dockerfile:14` |
| `build_command` | 해당 없음 (install_only) | `docker/backend/Dockerfile:14`, `docker-compose.yml:38` |
| `start_command` | 미확인 (no_run_command) | `docker-compose.yml:38` |

### [R06a davidefiocco/streamlit-fastapi-model-serving / fastapi](https://github.com/davidefiocco/streamlit-fastapi-model-serving/tree/311c838ba8a974a43cc4c4ccf1b11e254c71c41e/fastapi)

| 칸 | 초안 | 근거 |
|---|---|---|
| `is_server` | `True` | `Dockerfile:15`, `server.py:10` |
| `language` | `python` | `server.py:6`, `requirements.txt:1` |
| `version` | 후보 `3.9` | `Dockerfile:1` |
| `framework` | `fastapi` | `server.py:6`, `server.py:10` |
| `entry` | `server:app` | `Dockerfile:15`, `server.py:10` |
| `port` | `8000` | `Dockerfile:15` |
| `env_names` | `없음` | `server.py:10` |
| `db_candidates` | 해당 없음 (no_database) | - |
| `build_tool` | `pip` | `Dockerfile:9` |
| `build_command` | 해당 없음 (install_only) | - |
| `start_command` | `uvicorn server:app --host 0.0.0.0 --port 8000` (docker) | `Dockerfile:15` |

### [R06b davidefiocco/streamlit-fastapi-model-serving / streamlit](https://github.com/davidefiocco/streamlit-fastapi-model-serving/tree/311c838ba8a974a43cc4c4ccf1b11e254c71c41e/streamlit)

| 칸 | 초안 | 근거 |
|---|---|---|
| `is_server` | `True` | `Dockerfile:15` |
| `language` | `python` | `ui.py:7`, `requirements.txt:1` |
| `version` | 후보 `3.9` | `Dockerfile:1` |
| `framework` | `streamlit` | `ui.py:7`, `Dockerfile:15` |
| `entry` | `ui.py` | `Dockerfile:15` |
| `port` | 미확인 (expose_only) | `Dockerfile:13` |
| `env_names` | `없음` | `ui.py:7` |
| `db_candidates` | 해당 없음 (no_database) | - |
| `build_tool` | `pip` | `Dockerfile:9` |
| `build_command` | 해당 없음 (install_only) | - |
| `start_command` | `streamlit run ui.py` (docker) | `Dockerfile:15` |

### [R07a AliBigdeli/FastApi-GRPC-Todo-Microservice-App / services/todo-api](https://github.com/AliBigdeli/FastApi-GRPC-Todo-Microservice-App/tree/91d6621a3f2d6af45dba40da5bd463f11c7b96a6/services/todo-api)

| 칸 | 초안 | 근거 |
|---|---|---|
| `is_server` | 후보 `True` | `app/main.py:14`, `requirements.txt:2` |
| `language` | `python` | `app/main.py:3`, `requirements.txt:1` |
| `version` | 후보 `3.10` | `Dockerfile:1` |
| `framework` | `fastapi` | `app/main.py:3`, `app/main.py:14` |
| `entry` | 후보 `app.main:app` | `app/main.py:14` |
| `port` | 미확인 (not_declared) | - |
| `env_names` | `없음` | `app/main.py:14` |
| `db_candidates` | 해당 없음 (no_database) | - |
| `build_tool` | `pip` | `Dockerfile:8` |
| `build_command` | `python -m grpc_tools.protoc -I ./protobuf --python_out=. --grpc_python_out=. todo.proto` | `Dockerfile:13` |
| `start_command` | 미확인 (no_run_command) | - |

### [R07b AliBigdeli/FastApi-GRPC-Todo-Microservice-App / services/todo-grpc](https://github.com/AliBigdeli/FastApi-GRPC-Todo-Microservice-App/tree/91d6621a3f2d6af45dba40da5bd463f11c7b96a6/services/todo-grpc)

| 칸 | 초안 | 근거 |
|---|---|---|
| `is_server` | `True` | `app/main.py:126`, `app/main.py:133` |
| `language` | `python` | `app/main.py:1`, `requirements.txt:1` |
| `version` | 후보 `3.10` | `Dockerfile:1` |
| `framework` | 미확인 (not_a_web_framework) | `app/main.py:1`, `app/main.py:126` |
| `entry` | `app/main.py` | `app/main.py:133` |
| `port` | `50051` | `app/main.py:132` |
| `env_names` | `DATABASE_URL` | `app/main.py:13` |
| `db_candidates` | 후보 `postgres` | `requirements.txt:5`, `app/main.py:16` |
| `build_tool` | `pip` | `Dockerfile:14` |
| `build_command` | `python -m grpc_tools.protoc -I ./protobuf --python_out=. --grpc_python_out=. todo.proto` | `Dockerfile:24` |
| `start_command` | 미확인 (no_run_command) | `Dockerfile:27` |

### [R08 geshan/nodejs-posgresql](https://github.com/geshan/nodejs-posgresql/tree/3a2251f95efa96cc533dd9a20530ee157c31f2a6)

| 칸 | 초안 | 근거 |
|---|---|---|
| `is_server` | `True` | `package.json:6`, `bin/www:28` |
| `language` | `javascript` | `package.json:6`, `app.js:1` |
| `version` | 후보 `20`, `~18.9.0` | `Dockerfile:1`, `render.yaml:14` |
| `framework` | `express` | `app.js:1`, `app.js:9` |
| `entry` | `bin/www` | `package.json:6` |
| `port` | 후보 `3000` | `bin/www:15` |
| `env_names` | `DB_HOST, DB_NAME, DB_PASSWORD, DB_PORT, DB_USER, LIST_PER_PAGE, PORT` | `config.js:5-9`, `config.js:11`, `bin/www:15` |
| `db_candidates` | `postgres` | `services/db.js:1`, `services/db.js:3` |
| `build_tool` | `npm` | `package-lock.json:1` |
| `build_command` | 해당 없음 (runs_source_directly) | - |
| `start_command` | `node ./bin/www` (docker) | `Dockerfile:11`, `package.json:6` |

### [R09 didinj/node-express-postgresql-sequelize](https://github.com/didinj/node-express-postgresql-sequelize/tree/d65ad9447d1957b9e7efdf31c43b47a0907227a4)

| 칸 | 초안 | 근거 |
|---|---|---|
| `is_server` | `True` | `server.js:12` |
| `language` | `javascript` | `server.js:1`, `package.json:12` |
| `version` | 미확인 (not_declared) | - |
| `framework` | `express` | `server.js:1`, `server.js:2` |
| `entry` | `server.js` | `server.js:12` |
| `port` | 후보 `3000` | `server.js:10` |
| `env_names` | 후보 `NODE_ENV`, `PORT` | `models/index.js:8`, `server.js:10` |
| `db_candidates` | 후보 `postgres`, `mysql` | `config/config.json:7`, `models/index.js:16`, `config/config.json:14`, `config/config.json:21` |
| `build_tool` | `npm` | `package-lock.json:1` |
| `build_command` | 미확인 (no_build_command) | - |
| `start_command` | 미확인 (no_run_command) | - |

### [R10 danielfsousa/express-rest-boilerplate](https://github.com/danielfsousa/express-rest-boilerplate/tree/b8bed6d7cfce3cf2ef89ec1b5e47b52dfc50e874)

| 칸 | 초안 | 근거 |
|---|---|---|
| `is_server` | `True` | `src/index.js:12`, `package.json:16` |
| `language` | `javascript` | `package.json:16`, `src/config/express.js:1` |
| `version` | `>=8` | `package.json:10` |
| `framework` | `express` | `src/config/express.js:1`, `src/config/express.js:18` |
| `entry` | `src/index.js` | `package.json:16`, `package.json:32` |
| `port` | 미확인 (expose_only) | `Dockerfile:3`, `src/config/vars.js:11` |
| `env_names` | `EMAIL_HOST, EMAIL_PASSWORD, EMAIL_PORT, EMAIL_USERNAME, JWT_EXPIRATION_MINUTES, JWT_SECRET, MONGO_URI, MONGO_URI_TESTS, NODE_ENV, PORT` | `src/config/vars.js:10-13`, `src/config/vars.js:15`, `src/config/vars.js:19-22` |
| `db_candidates` | `mongodb` | `src/config/mongoose.js:27`, `src/index.js:9` |
| `build_tool` | `yarn` | `yarn.lock:1`, `Dockerfile:11` |
| `build_command` | 해당 없음 (runs_source_directly) | `package.json:16`, `package.json:32` |
| `start_command` | 미확인 (dynamic_or_multi_step) | `Dockerfile:14`, `package.json:32`, `package.json:15` |

### [R11 YuLeven/nodejs-graphql-mysql-example](https://github.com/YuLeven/nodejs-graphql-mysql-example/tree/a40cdc193143bb6b3ca8df1eb6d718731ccb2d6f)

| 칸 | 초안 | 근거 |
|---|---|---|
| `is_server` | `True` | `package.json:7`, `src/index.js:45` |
| `language` | `javascript` | `package.json:7`, `src/index.js:1` |
| `version` | 미확인 (not_declared) | - |
| `framework` | `express` | `src/index.js:1`, `src/index.js:14` |
| `entry` | `src/index.js` | `package.json:7` |
| `port` | 후보 `8080` | `src/index.js:19` |
| `env_names` | `MYSQL_DB_ADDRESS, MYSQL_DB_NAME, MYSQL_DB_PASSWORD, MYSQL_DB_POOL_SIZE, MYSQL_DB_USER, NODE_ENV, PORT, STAGE` | `src/lib/mysqlConnector.js:6-10`, `src/util/util.js:2`, `src/index.js:19`, `src/index.js:47` |
| `db_candidates` | `mysql` | `src/lib/mysqlConnector.js:1`, `src/lib/mysqlConnector.js:14` |
| `build_tool` | `npm` | `package-lock.json:1` |
| `build_command` | 해당 없음 (runs_source_directly) | - |
| `start_command` | `node src/index.js` (script) | `package.json:7` |

### [R12a mongodb-developer/mern-stack-example / mern/server](https://github.com/mongodb-developer/mern-stack-example/tree/030c7a4e4f32c3f3db7688456552434634cfb14e/mern/server)

| 칸 | 초안 | 근거 |
|---|---|---|
| `is_server` | `True` | `package.json:8`, `server.js:13` |
| `language` | `javascript` | `package.json:8`, `server.js:1` |
| `version` | 미확인 (not_declared) | - |
| `framework` | `express` | `server.js:1`, `server.js:6` |
| `entry` | `server.js` | `package.json:8`, `server.js:13` |
| `port` | 후보 `5050` | `server.js:5` |
| `env_names` | `ATLAS_URI, PORT` | `db/connection.js:3`, `server.js:5`, `seed.js:22` |
| `db_candidates` | `mongodb` | `db/connection.js:4`, `db/connection.js:15` |
| `build_tool` | `npm` | `package-lock.json:1` |
| `build_command` | 해당 없음 (runs_source_directly) | - |
| `start_command` | `node --env-file=config.env server` (script) | `package.json:8` |

### [R12b mongodb-developer/mern-stack-example / mern/client](https://github.com/mongodb-developer/mern-stack-example/tree/030c7a4e4f32c3f3db7688456552434634cfb14e/mern/client)

| 칸 | 초안 | 근거 |
|---|---|---|
| `is_server` | `False` | `package.json:7-10` |
| `language` | `javascript` | `package.json:13`, `vite.config.js:1` |
| `version` | 미확인 (not_declared) | - |
| `framework` | 미확인 (no_server) | - |
| `entry` | 미확인 (no_server) | - |
| `port` | 미확인 (no_server) | - |
| `env_names` | `없음` | `src/main.jsx:45` |
| `db_candidates` | 해당 없음 (no_database) | - |
| `build_tool` | `npm` | `package-lock.json:1` |
| `build_command` | `npm run build` | `package.json:8` |
| `start_command` | 미확인 (no_run_command) | - |

### [R13 SafdarJamal/crud-app](https://github.com/SafdarJamal/crud-app/tree/6fbad40bd63375f23a89e927ec241d95aadfb676)

| 칸 | 초안 | 근거 |
|---|---|---|
| `is_server` | `False` | `package.json:20-21` |
| `language` | `javascript` | `package.json:14`, `src/index.js:1` |
| `version` | 미확인 (not_declared) | - |
| `framework` | 미확인 (no_server) | - |
| `entry` | 미확인 (no_server) | - |
| `port` | 미확인 (no_server) | - |
| `env_names` | `없음` | `src/index.js:6` |
| `db_candidates` | 해당 없음 (no_database) | - |
| `build_tool` | `npm` | `package-lock.json:1` |
| `build_command` | `npm run build` | `package.json:21` |
| `start_command` | `react-scripts start` (script) | `package.json:20` |

### [R14 w3cj/express-api-starter-ts](https://github.com/w3cj/express-api-starter-ts/tree/c46ad4526400e0ae6640fdaa94d037aa7573600c)

| 칸 | 초안 | 근거 |
|---|---|---|
| `is_server` | `True` | `package.json:14`, `src/index.ts:5` |
| `language` | 후보 `javascript`, `typescript` | `package.json:14`, `tsconfig.json:1` |
| `version` | 미확인 (not_declared) | - |
| `framework` | `express` | `src/app.ts:2`, `src/app.ts:11` |
| `entry` | `src/index.ts` | `src/index.ts:5`, `package.json:14`, `tsconfig.json:7`, `package.json:16` |
| `port` | 후보 `3000` | `src/env.ts:5` |
| `env_names` | `NODE_ENV, PORT` | `src/env.ts:4`, `src/env.ts:5` |
| `db_candidates` | 해당 없음 (no_database) | - |
| `build_tool` | `pnpm` | `pnpm-lock.yaml:1` |
| `build_command` | `pnpm run build` | `package.json:16` |
| `start_command` | `node --env-file=.env dist/src/index.js` (script) | `package.json:14` |

### [R15 antonio-lazaro/prisma-express-typescript-boilerplate](https://github.com/antonio-lazaro/prisma-express-typescript-boilerplate/tree/346d60f6eb21dcee98f9ad63794958283091f248)

| 칸 | 초안 | 근거 |
|---|---|---|
| `is_server` | `True` | `src/index.ts:10`, `package.json:8` |
| `language` | 후보 `javascript`, `typescript` | `ecosystem.config.json:5`, `tsconfig.json:1` |
| `version` | 미확인 (not_declared) | `Dockerfile:1` |
| `framework` | `express` | `src/app.ts:1`, `package.json:91` |
| `entry` | `src/index.ts` | `src/index.ts:10`, `ecosystem.config.json:5`, `tsconfig.json:4`, `package.json:24` |
| `port` | 후보 `3000` | `src/config/config.ts:10` |
| `env_names` | `DATABASE_URL, EMAIL_FROM, JWT_ACCESS_EXPIRATION_MINUTES, JWT_REFRESH_EXPIRATION_DAYS, JWT_RESET_PASSWORD_EXPIRATION_MINUTES, JWT_SECRET, JWT_VERIFY_EMAIL_EXPIRATION_MINUTES, NODE_ENV, PORT, SMTP_HOST, SMTP_PASSWORD, SMTP_PORT, SMTP_USERNAME` | `src/config/config.ts:9-28`, `prisma/schema.prisma:10` |
| `db_candidates` | `postgres` | `prisma/schema.prisma:9`, `src/index.ts:8` |
| `build_tool` | `yarn` | `yarn.lock:1`, `Dockerfile:11` |
| `build_command` | `yarn run build` | `package.json:24` |
| `start_command` | 미확인 (dynamic_or_multi_step) | `package.json:8`, `docker-compose.prod.yml:6` |

### [R16 msanvarov/nest-rest-typeorm-boilerplate](https://github.com/msanvarov/nest-rest-typeorm-boilerplate/tree/c528b47f91583a0017a8b388dfde405d700799fc)

| 칸 | 초안 | 근거 |
|---|---|---|
| `is_server` | `True` | `Dockerfile:30`, `src/main.ts:61` |
| `language` | 후보 `javascript`, `typescript` | `Dockerfile:30`, `tsconfig.json:1` |
| `version` | `>=20.11.0` | `package.json:11` |
| `framework` | `nestjs` | `src/main.ts:4`, `src/main.ts:19` |
| `entry` | `src/main.ts` | `src/main.ts:61`, `Dockerfile:30`, `tsconfig.json:14`, `package.json:14` |
| `port` | 후보 `3333` | `src/main.ts:59`, `Dockerfile:16` |
| `env_names` | `APP_ENV, DB_DATABASE, DB_HOST, DB_PASSWORD, DB_PORT, DB_TYPE, DB_USERNAME, MCP_CLIENT_REMOTES, MCP_SERVER_NAME, MCP_SERVER_VERSION, PORT, WEBTOKEN_ENCRYPTION_KEY, WEBTOKEN_EXPIRATION_TIME` | `src/app.module.ts:24-42`, `src/main.ts:59` |
| `db_candidates` | 후보 `mysql` | `src/app.module.ts:34`, `package.json:49`, `docker-compose.yml:12` |
| `build_tool` | `npm` | `package-lock.json:1` |
| `build_command` | `npm run build` | `Dockerfile:9`, `package.json:14` |
| `start_command` | 후보 `node dist/main.js` (docker), `nest start` (script) | `Dockerfile:30`, `package.json:16` |

### [R17a robertlinde/next-nest-turbo-boilerplate / apps/nestjs-backend](https://github.com/robertlinde/next-nest-turbo-boilerplate/tree/8b906821824c47d7cef8ae05b36768f7142e23f0/apps/nestjs-backend)

| 칸 | 초안 | 근거 |
|---|---|---|
| `is_server` | `True` | `dockerfile:52`, `src/main.ts:48` |
| `language` | 후보 `javascript`, `typescript` | `dockerfile:52`, `tsconfig.json:1` |
| `version` | 후보 `24.19.0` | `dockerfile:30` |
| `framework` | `nestjs` | `src/main.ts:2`, `src/main.ts:11` |
| `entry` | `src/main.ts` | `src/main.ts:48`, `dockerfile:52`, `tsconfig.json:11`, `package.json:5` |
| `port` | 후보 `4000` | `src/main.ts:48`, `dockerfile:49` |
| `env_names` | `ENABLE_SWAGGER, FRONTEND_HOST, HOST, MAILDEV_WEB_PORT, MAIL_HOST, MAIL_PASS, MAIL_PORT, MAIL_USER, NODE_ENV, PORT, POSTGRES_DB_NAME, POSTGRES_DEBUG_MODE, POSTGRES_HOST, POSTGRES_PASSWORD, POSTGRES_PORT, POSTGRES_TIMEZONE, POSTGRES_USER, REDIS_HOST, REDIS_PASSWORD, REDIS_PORT` | `src/config/app.config.ts:4-25`, `src/main.ts:18` |
| `db_candidates` | `postgres`, `redis` | `mikro-orm.config.ts:9`, `src/app.module.ts:22`, `src/redis/redis.service.ts:24` |
| `build_tool` | `npm` | `dockerfile:17`, `package.json:78` |
| `build_command` | `npm run build` | `package.json:5` |
| `start_command` | 후보 `node dist/src/main` (docker), `nest start` (script) | `dockerfile:52`, `package.json:6` |

### [R17b robertlinde/next-nest-turbo-boilerplate / apps/nextjs-frontend](https://github.com/robertlinde/next-nest-turbo-boilerplate/tree/8b906821824c47d7cef8ae05b36768f7142e23f0/apps/nextjs-frontend)

| 칸 | 초안 | 근거 |
|---|---|---|
| `is_server` | `True` | `dockerfile:53` |
| `language` | 후보 `javascript`, `typescript` | `dockerfile:53`, `tsconfig.json:1` |
| `version` | 후보 `24.19.0` | `dockerfile:30` |
| `framework` | `next` | `package.json:24`, `dockerfile:53` |
| `entry` | 미확인 (framework_convention) | `dockerfile:53` |
| `port` | 후보 `3000` | `dockerfile:50` |
| `env_names` | `없음` | `dockerfile:53` |
| `db_candidates` | 해당 없음 (no_database) | - |
| `build_tool` | `npm` | `dockerfile:17`, `package.json:47` |
| `build_command` | `npm run build` | `package.json:6` |
| `start_command` | `node_modules/.bin/next start` (docker) | `dockerfile:53` |

### [R18 khoubyari/spring-boot-rest-example](https://github.com/khoubyari/spring-boot-rest-example/tree/c10defe2d3f44327495ffde0b1ab05470a8f1453)

| 칸 | 초안 | 근거 |
|---|---|---|
| `is_server` | `True` | `src/main/java/com/khoubyari/example/Application.java:31`, `pom.xml:32` |
| `language` | `java` | `pom.xml:124`, `src/main/java/com/khoubyari/example/Application.java:1` |
| `version` | `1.8` | `pom.xml:124` |
| `framework` | `spring` | `pom.xml:14`, `pom.xml:32` |
| `entry` | `src/main/java/com/khoubyari/example/Application.java` | `src/main/java/com/khoubyari/example/Application.java:30` |
| `port` | `8090` | `src/main/resources/application.yml:13` |
| `env_names` | `없음` | `src/main/java/com/khoubyari/example/Application.java:31` |
| `db_candidates` | `h2` | `src/main/resources/application.yml:9-10`, `pom.xml:55` |
| `build_tool` | `maven` | `pom.xml:1`, `README.md:11` |
| `build_command` | 후보 `mvn clean package` | `README.md:11` |
| `start_command` | 미확인 (no_run_command) | `README.md:14` |

### [R19 huseynovvusal/spring-blog-api](https://github.com/huseynovvusal/spring-blog-api/tree/840d997872d5eeb9e60f1904fac6f11da8032822)

| 칸 | 초안 | 근거 |
|---|---|---|
| `is_server` | `True` | `Dockerfile:4`, `src/main/java/com/huseynovvusal/springblogapi/SpringBlogApiApplication.java:18`, `build.gradle:34` |
| `language` | `java` | `build.gradle:2`, `src/main/java/com/huseynovvusal/springblogapi/SpringBlogApiApplication.java:1` |
| `version` | `24` | `build.gradle:15` |
| `framework` | `spring` | `build.gradle:6`, `build.gradle:34` |
| `entry` | `src/main/java/com/huseynovvusal/springblogapi/SpringBlogApiApplication.java` | `src/main/java/com/huseynovvusal/springblogapi/SpringBlogApiApplication.java:17` |
| `port` | 후보 `8082` | `src/main/resources/application-server.yml:2` |
| `env_names` | `ACTIVE_PROFILE, API_SERVER_PORT, CLIENT_APP_URL, JWT_EXPIRATION_TIME, JWT_SECRET_KEY, OPENAPI_SERVER_DESCRIPTION, OPENAPI_SERVER_URL, SPRING_DATASOURCE_PASSWORD, SPRING_DATASOURCE_URL, SPRING_DATASOURCE_USERNAME, SPRING_MAIL_HOST, SPRING_MAIL_PASSWORD, SPRING_MAIL_PORT, SPRING_MAIL_USERNAME` | `src/main/resources/application.yml:3`, `src/main/resources/application.yml:12-14`, `src/main/resources/application.yml:26-29`, `src/main/resources/application.yml:49-50`, `src/main/resources/application.yml:56`, `src/main/resources/application.yml:66-67`, `src/main/resources/application-server.yml:2` |
| `db_candidates` | `postgres` | `src/main/resources/application.yml:12`, `build.gradle:38` |
| `build_tool` | `gradle` | `build.gradle:1`, `README.md:38` |
| `build_command` | 후보 `./gradlew clean build`, `./gradlew assemble` | `README.md:38`, `.github/workflows/ci.yml:36` |
| `start_command` | `java -jar /app.jar` (docker) | `Dockerfile:4` |

### [R20a ivangfr/springboot-react-jwt-token / order-api](https://github.com/ivangfr/springboot-react-jwt-token/tree/9a838b1fbb11f2438135c242048249aff35815e1/order-api)

| 칸 | 초안 | 근거 |
|---|---|---|
| `is_server` | `True` | `src/main/java/com/ivanfranchin/orderapi/OrderApiApplication.java:10`, `pom.xml:50` |
| `language` | `java` | `pom.xml:30`, `src/main/java/com/ivanfranchin/orderapi/OrderApiApplication.java:1` |
| `version` | `25` | `pom.xml:30` |
| `framework` | `spring` | `pom.xml:7`, `pom.xml:50` |
| `entry` | `src/main/java/com/ivanfranchin/orderapi/OrderApiApplication.java` | `src/main/java/com/ivanfranchin/orderapi/OrderApiApplication.java:9` |
| `port` | 미확인 (not_declared) | - |
| `env_names` | `없음` | `src/main/java/com/ivanfranchin/orderapi/OrderApiApplication.java:10` |
| `db_candidates` | `postgres` | `src/main/resources/application.yml:8`, `pom.xml:81` |
| `build_tool` | `maven` | `pom.xml:1`, `mvnw:1` |
| `build_command` | 미확인 (tasks_not_guessed) | - |
| `start_command` | 미확인 (no_run_command) | - |

### [R20b ivangfr/springboot-react-jwt-token / order-ui](https://github.com/ivangfr/springboot-react-jwt-token/tree/9a838b1fbb11f2438135c242048249aff35815e1/order-ui)

| 칸 | 초안 | 근거 |
|---|---|---|
| `is_server` | `False` | `package.json:30-31` |
| `language` | `javascript` | `package.json:11`, `vite.config.js:1` |
| `version` | 미확인 (not_declared) | - |
| `framework` | 미확인 (no_server) | - |
| `entry` | 미확인 (no_server) | - |
| `port` | 미확인 (no_server) | `vite.config.js:11` |
| `env_names` | `없음` | `src/index.jsx:7` |
| `db_candidates` | 해당 없음 (no_database) | - |
| `build_tool` | `npm` | `package-lock.json:1` |
| `build_command` | `npm run build` | `package.json:31` |
| `start_command` | `vite` (script) | `package.json:30` |
