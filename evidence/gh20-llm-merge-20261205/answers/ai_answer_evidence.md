# AI 독립 정답지 — 상세 판단 근거

## 작성 정보

- 작성일: 2026-12-05
- 사용 모델: Claude Opus 5.5 (모델 ID `claude-opus-5-5`, 실행 환경이 알려 준 값)
- 판단 기준: answer_guide.md (판단 규칙 1~6, 칸별 확인 방법, 애매할 때)
- 조사 대상: answer_template.csv (20개 저장소, 120개 판단 항목)
- 조사 방식: CSV의 고정 Commit을 저장소별로 `git fetch --depth 1 origin <sha>` 후 체크아웃(읽기 전용, 임시 작업 폴더). 파일 목록(`git ls-files`)·원문 읽기·`git grep` 검색으로 정적 분석. 대상 코드 실행·의존성 설치·빌드·테스트 없음. 인용한 모든 `파일:줄번호`와 코드 원문은 스크립트로 체크아웃 원문과 자동 대조(182건, 불일치 0).
- 독립성 준수 여부: 준수. `rule_preflight_DO_NOT_OPEN_BEFORE_ANSWERS.json`, 평가 대상 분석기 코드·결과, 기존·사용자·다른 AI 정답, 실험 기록, 이전 대화·메모리의 정답 정보를 검색·열람·참고하지 않음. 작업 폴더의 다른 파일도 열지 않았고 입력 2개 파일과 GitHub 원본만 사용.
- 조사 환경의 제약: 없음(20개 저장소 모두 고정 Commit 체크아웃 성공, HEAD = CSV Commit 확인). 근거 URL은 고정 Commit 기준 GitHub blob 주소로 구성했으며 브라우저로 각 URL을 따로 열어 보지는 않음(내용은 같은 Commit 체크아웃에서 확인).
- 표기: 확신도 High/Medium/Low. unknown 사유는 근거 없음·후보 충돌·규칙 적용·접근 제약·조사 미완료로 구분(이번 작업에서 접근 제약·조사 미완료는 0건).
- 함수 신호의 범위: 가이드 kind 칸에 적힌 신호(`lambda_handler`, `exports.handler`, serverless.yml의 `functions:`)만 함수 신호로 셌다. vercel.json(05의 `builds`, 08의 `functions`)은 가이드의 확인 대상 파일이 아니어서 함수 신호로 세지 않았고, 05·08에 같은 기준을 적용했다. Vercel 설정을 함수 신호로 보면 05·08의 kind(08은 entry도)가 규칙 4로 unknown이 되므로 두 작성자가 기준을 함께 정할 쟁점으로 남긴다.
- entry 판단 순서: 가이드의 entry 정의(실행이 시작되는 코드 파일)와 규칙 2·4·6, '애매할 때'를 20개 저장소에 같은 순서로 적용했다. 가이드에 이 순서가 따로 적혀 있지는 않으며, 작성자가 정리한 적용 절차다.
  0. 먼저 규칙으로 정해지는 경우: 웹·함수 신호 공존(규칙 4)이면 unknown(11), 정적 사이트(규칙 6)면 unknown(17·18).
  1. 가이드가 든 실행 설정(package.json `main`·`scripts.start`, Procfile, Dockerfile `CMD`, serverless `handler:`)이 있으면 그 명령이 처음 실행하는 **저장소 안의** 코드 파일을 entry로 쓴다. 실행 명령이 외부 도구(gunicorn 등)면 그 도구가 불러오는 저장소 파일, 저장소의 콘솔 스크립트면 그 스크립트가 가리키는 파일이다. 적용: 01 `wsgi.py`(gunicorn `wsgi:app`), 06 `src/movienight/cli.py`(Dockerfile CMD `movienight` → `movienight.cli:main`), 07 `src/index.js`, 08 `express.js`, 13·14 `index.js`(package.json `main`).
  2. 실행 설정이나 진입 후보가 서로 다른 파일을 가리키면 unknown(후보 충돌). 적용: 03(`manage.py`/`config/wsgi.py`), 05(CLI·Vercel·예제 앱), 09·10(`main`/`bin`), 15·16(serverless handler 여러 개).
  3. 실행 설정이 없으면 직접 실행되는 파일(`__main__` 블록 또는 함수 핸들러)이 하나뿐일 때만 그 파일을 쓰고, 여럿이면 unknown. 적용: 02 `app.py`, 04 `manage.py`, 12 `lambda_handler.py` / 19는 여럿이라 unknown.
  4. 설정이 가리키는 파일이 저장소에 없으면 unknown(규칙 2). 적용: 20(`pyrig_runtime`은 외부 패키지).
  - 쟁점: 13처럼 kind가 unknown인 라이브러리에도 1단계(package.json `main`)를 적용했다. '라이브러리는 혼자 실행되지 않으므로 entry도 unknown'으로 보는 기준은 가이드에 없어 쓰지 않았고, 두 작성자가 함께 정할 항목으로 남긴다(13 entry 확신도 Medium).
- port 판단 순서: 가이드 규칙 1·6, 칸별 확인 방법, '애매할 때'를 같은 순서로 적용했다. 가이드에 이 순서가 따로 적혀 있지는 않으며, 작성자가 정리한 적용 절차다.
  0. 정적 사이트면 unknown(규칙 6). 적용: 17, 18.
  1. 인정하는 값: 서버를 여는 코드·실행 명령에 적힌 숫자. 환경 변수를 쓰더라도 코드에 기본값이 숫자로 적혀 있으면 인정한다(06 argparse `default=8000`, 07 `PORT` 기본값 3000, 08 `|| 9000`). 인정하지 않는 값: Dockerfile `EXPOSE`, compose `ports:` 매핑, README, 프레임워크·도구 기본값.
  2. 서버를 여는 경로들이 서로 다른 값을 내면 unknown(후보 충돌). 적용: 01(production Unix 소켓 / development 8008), 05(8718 / 3000).
  3. 경로가 여럿이어도 숫자를 내는 경로가 하나뿐이면 그 값을 쓴다(값이 없는 경로는 충돌로 세지 않음). 적용: 03 8000, 06 8000(모든 경로 일치).
  4. 값이 어디에도 없으면 unknown(근거 없음). 적용: 02, 04, 11, 15(EXPOSE만), 서버가 없는 10·12·13·14·19·20.
  5. 저장소 앱이 아니라 보조 기능이 여는 서버는 세지 않는다. 적용: 09(`lib http`가 사용자 프로젝트용으로 여는 8170), 16(로그인 점검 스크립트의 임시 콜백 서버). 가이드에 없는 작성자 기준이며 사용자 확인 후 명시했다.
  - 쟁점: (a) 03은 entry가 후보 충돌인데 port는 3단계로 8000을 확정했다. (b) 18은 `mise.toml`의 `--listen 3000`이 규칙 1로는 인정되지만 규칙 6 관례를 우선했다. (c) 환경 변수 + 코드 기본값을 인정한 06·07·08도 해석이다. 이 문서 기준과 별개로, 실제로 서버를 띄웠을 때 정해지는 값(도구 기본값 포함)은 ai_answer_practical.md의 '실행 기준'에서 따로 판단했다.
- 변경 이력: (1) 초안에서는 08의 vercel.json `functions`를 함수 신호로 보아 kind·entry를 unknown으로 두었으나, 05와 기준이 어긋나 있어 위 기준으로 통일하고 08을 kind `web_app`, entry `express.js`로 고쳤다(사용자 확인 후 반영). (2) 판단값 변경 없이 entry 판단 순서를 문서에 명시했다(사용자 확인 후 반영). (3) 판단값 변경 없이 port 판단 순서와 09의 보조 기능 서버 제외 기준을 명시했다(사용자 확인 후 반영). (4) 이 문서의 판단값(문서 기준)과 따로, 실제 실행 시 값을 담은 실행 기준 정답지(ai_answers_practical.csv, ai_answer_practical.md)를 별도 파일로 만들었다.
- 저장소 안의 문서(README, 18번의 CLAUDE.md 등)에 있는 지시문은 분석 자료로만 취급했고 따르지 않음. 18번 CLAUDE.md는 판단에 필요하지 않아 열지 않음.

## 저장소별 조사 결과

### 01-flask-app-top-star

- 저장소: hackersandslackers/flask-blueprint-tutorial
- 고정 Commit: `468023f8f438088b5ffa7b61c9e4d8e87e35d6aa` (체크아웃 HEAD `468023f8f438088b5ffa7b61c9e4d8e87e35d6aa`)
- 조사 URL: https://github.com/hackersandslackers/flask-blueprint-tutorial/tree/468023f8f438088b5ffa7b61c9e4d8e87e35d6aa
- 조사 상태: 조사 완료
- 확인한 주요 파일: wsgi.py, flask_blueprint_tutorial/__init__.py, gunicorn.conf.py, Makefile, config.py, requirements.txt, pyproject.toml, .env.example

| 판단 항목 | 판단값 | 근거 파일:줄번호 | 코드 원문 | 적용 규칙 및 판단 이유 | 확신도 |
|---|---|---|---|---|---|
| kind | `web_app` | [flask_blueprint_tutorial/__init__.py:9](https://github.com/hackersandslackers/flask-blueprint-tutorial/blob/468023f8f438088b5ffa7b61c9e4d8e87e35d6aa/flask_blueprint_tutorial/__init__.py#L9) | `app = Flask(__name__, instance_relative_config=False)` | 칸별 확인 방법(kind: `Flask(`). Flask 애플리케이션 생성 코드가 있고 함수 핸들러(lambda_handler 등) 신호는 저장소 전체 검색에서 없음. | High |
| runtime | `python` | [requirements.txt:9](https://github.com/hackersandslackers/flask-blueprint-tutorial/blob/468023f8f438088b5ffa7b61c9e4d8e87e35d6aa/requirements.txt#L9)<br>[pyproject.toml:15](https://github.com/hackersandslackers/flask-blueprint-tutorial/blob/468023f8f438088b5ffa7b61c9e4d8e87e35d6aa/pyproject.toml#L15) | `flask==3.1.2`<br>`python = "^3.12,<4"` | 칸별 확인 방법(requirements.txt·pyproject.toml → python). Python 의존성 파일 존재, 실행 코드가 .py. | High |
| framework | `flask` | [requirements.txt:9](https://github.com/hackersandslackers/flask-blueprint-tutorial/blob/468023f8f438088b5ffa7b61c9e4d8e87e35d6aa/requirements.txt#L9)<br>[flask_blueprint_tutorial/__init__.py:3](https://github.com/hackersandslackers/flask-blueprint-tutorial/blob/468023f8f438088b5ffa7b61c9e4d8e87e35d6aa/flask_blueprint_tutorial/__init__.py#L3) | `flask==3.1.2`<br>`from flask import Flask` | 칸별 확인 방법(의존성·import). flask 의존성과 import 확인. | High |
| entry | `wsgi.py` | [gunicorn.conf.py:13](https://github.com/hackersandslackers/flask-blueprint-tutorial/blob/468023f8f438088b5ffa7b61c9e4d8e87e35d6aa/gunicorn.conf.py#L13)<br>[Makefile:35](https://github.com/hackersandslackers/flask-blueprint-tutorial/blob/468023f8f438088b5ffa7b61c9e4d8e87e35d6aa/Makefile#L35)<br>[wsgi.py:5](https://github.com/hackersandslackers/flask-blueprint-tutorial/blob/468023f8f438088b5ffa7b61c9e4d8e87e35d6aa/wsgi.py#L5) | `wsgi_app = "wsgi:app"`<br>`-m gunicorn -w 4 wsgi:app`<br>`app = create_app()` | 칸별 확인 방법(실행 명령이 가리키는 코드 파일). gunicorn 설정과 Makefile run 명령이 모두 wsgi:app(= wsgi.py)를 가리키고 파일이 존재함. | High |
| port | `unknown` | [gunicorn.conf.py:14](https://github.com/hackersandslackers/flask-blueprint-tutorial/blob/468023f8f438088b5ffa7b61c9e4d8e87e35d6aa/gunicorn.conf.py#L14)<br>[gunicorn.conf.py:22](https://github.com/hackersandslackers/flask-blueprint-tutorial/blob/468023f8f438088b5ffa7b61c9e4d8e87e35d6aa/gunicorn.conf.py#L22)<br>[.env.example:1](https://github.com/hackersandslackers/flask-blueprint-tutorial/blob/468023f8f438088b5ffa7b61c9e4d8e87e35d6aa/.env.example#L1) | `bind = "unix:flask.sock"`<br>`bind = ["127.0.0.1:8008"]`<br>`ENVIRONMENT=production` | [unknown 사유: 후보 충돌] 판단 규칙 1, 애매할 때(후보 둘 이상 → unknown). gunicorn 바인드가 ENVIRONMENT에 따라 다름: 기본·production은 Unix 소켓(TCP 포트 없음), development만 127.0.0.1:8008. .env.example은 production. 하나로 확정할 수 없음. | Medium |
| needs.db_engine | `unknown` | 해당 줄 없음 | — | [unknown 사유: 근거 없음] 판단 규칙 5. DB 드라이버(psycopg·pymysql 등) 의존성·DB 연결 코드 없음. 데이터는 data/products.json(config.py:43) 파일 사용. | High |

[항목별 상세 기록]

- 고정 Commit 근거 URL:
  - https://github.com/hackersandslackers/flask-blueprint-tutorial/blob/468023f8f438088b5ffa7b61c9e4d8e87e35d6aa/flask_blueprint_tutorial/__init__.py#L9
  - https://github.com/hackersandslackers/flask-blueprint-tutorial/blob/468023f8f438088b5ffa7b61c9e4d8e87e35d6aa/requirements.txt#L9
  - https://github.com/hackersandslackers/flask-blueprint-tutorial/blob/468023f8f438088b5ffa7b61c9e4d8e87e35d6aa/pyproject.toml#L15
  - https://github.com/hackersandslackers/flask-blueprint-tutorial/blob/468023f8f438088b5ffa7b61c9e4d8e87e35d6aa/flask_blueprint_tutorial/__init__.py#L3
  - https://github.com/hackersandslackers/flask-blueprint-tutorial/blob/468023f8f438088b5ffa7b61c9e4d8e87e35d6aa/gunicorn.conf.py#L13
  - https://github.com/hackersandslackers/flask-blueprint-tutorial/blob/468023f8f438088b5ffa7b61c9e4d8e87e35d6aa/Makefile#L35
  - https://github.com/hackersandslackers/flask-blueprint-tutorial/blob/468023f8f438088b5ffa7b61c9e4d8e87e35d6aa/wsgi.py#L5
  - https://github.com/hackersandslackers/flask-blueprint-tutorial/blob/468023f8f438088b5ffa7b61c9e4d8e87e35d6aa/gunicorn.conf.py#L14
  - https://github.com/hackersandslackers/flask-blueprint-tutorial/blob/468023f8f438088b5ffa7b61c9e4d8e87e35d6aa/gunicorn.conf.py#L22
  - https://github.com/hackersandslackers/flask-blueprint-tutorial/blob/468023f8f438088b5ffa7b61c9e4d8e87e35d6aa/.env.example#L1
- 복수 후보 및 충돌 근거:
  - port: 후보: 8008(development 설정, gunicorn.conf.py:22) / Unix 소켓 unix:flask.sock(gunicorn.conf.py:14, production)
- unknown 처리 사유:
  - port: 후보 충돌 — gunicorn 바인드가 ENVIRONMENT에 따라 다름: 기본·production은 Unix 소켓(TCP 포트 없음), development만 127.0.0.1:8008. .env.example은 production. 하나로 확정할 수 없음.
  - needs.db_engine: 근거 없음 — DB 드라이버(psycopg·pymysql 등) 의존성·DB 연결 코드 없음. 데이터는 data/products.json(config.py:43) 파일 사용. (확인 범위: requirements.txt, pyproject.toml, 전체 코드에서 psycopg|asyncpg|pymysql|mysqlclient|postgres|mysql 검색(.gitignore의 db.sqlite3 외 결과 없음))
- 접근 실패 파일: 없음
- 추가 확인 필요 사항:
  - port (`unknown`, Medium)

### 02-flask-app-zero-star

- 저장소: aybarsDevHope/PythonCLIAndStoreProject
- 고정 Commit: `8d9ce0028957825eed2a370a88f23a7b5e79cd8f` (체크아웃 HEAD `8d9ce0028957825eed2a370a88f23a7b5e79cd8f`)
- 조사 URL: https://github.com/aybarsDevHope/PythonCLIAndStoreProject/tree/8d9ce0028957825eed2a370a88f23a7b5e79cd8f
- 조사 상태: 조사 완료
- 확인한 주요 파일: app.py, main.py, models.py, crud/ortak.py, routes/*, requirements.txt, schema.sql

| 판단 항목 | 판단값 | 근거 파일:줄번호 | 코드 원문 | 적용 규칙 및 판단 이유 | 확신도 |
|---|---|---|---|---|---|
| kind | `web_app` | [app.py:16](https://github.com/aybarsDevHope/PythonCLIAndStoreProject/blob/8d9ce0028957825eed2a370a88f23a7b5e79cd8f/app.py#L16) | `app = Flask(__name__)` | 칸별 확인 방법(kind: `Flask(`). Flask 앱 생성 코드 존재. 함수 핸들러 신호 없음. main.py는 표준 라이브러리만 쓰는 대화형 CLI로 웹·함수 신호가 아님. | High |
| runtime | `python` | [requirements.txt:1](https://github.com/aybarsDevHope/PythonCLIAndStoreProject/blob/8d9ce0028957825eed2a370a88f23a7b5e79cd8f/requirements.txt#L1) | `flask` | 칸별 확인 방법(requirements.txt → python). Python 의존성 파일과 .py 코드. | High |
| framework | `flask` | [requirements.txt:1](https://github.com/aybarsDevHope/PythonCLIAndStoreProject/blob/8d9ce0028957825eed2a370a88f23a7b5e79cd8f/requirements.txt#L1)<br>[app.py:3](https://github.com/aybarsDevHope/PythonCLIAndStoreProject/blob/8d9ce0028957825eed2a370a88f23a7b5e79cd8f/app.py#L3) | `flask`<br>`from flask import Flask, jsonify` | 칸별 확인 방법. flask 의존성·import. | High |
| entry | `app.py` | [app.py:51](https://github.com/aybarsDevHope/PythonCLIAndStoreProject/blob/8d9ce0028957825eed2a370a88f23a7b5e79cd8f/app.py#L51)<br>[app.py:52](https://github.com/aybarsDevHope/PythonCLIAndStoreProject/blob/8d9ce0028957825eed2a370a88f23a7b5e79cd8f/app.py#L52) | `if __name__ == "__main__":`<br>`app.run(debug=True)` | 칸별 확인 방법(실행이 시작되는 코드 파일). 웹 서버를 여는 실행 코드는 app.py의 __main__ 블록뿐. Procfile·Dockerfile 등 실행 설정 파일은 없음. | Medium |
| port | `unknown` | [app.py:52](https://github.com/aybarsDevHope/PythonCLIAndStoreProject/blob/8d9ce0028957825eed2a370a88f23a7b5e79cd8f/app.py#L52) | `app.run(debug=True)` | [unknown 사유: 근거 없음] 판단 규칙 1, 칸별 확인 방법(기본 포트 추측 금지). app.run()에 port 인자가 없고 다른 실행 명령·설정에도 포트 값 없음. Flask 기본값(5000)이나 README의 5000은 근거로 쓰지 않음. | High |
| needs.db_engine | `postgres` | [requirements.txt:4](https://github.com/aybarsDevHope/PythonCLIAndStoreProject/blob/8d9ce0028957825eed2a370a88f23a7b5e79cd8f/requirements.txt#L4)<br>[models.py:30](https://github.com/aybarsDevHope/PythonCLIAndStoreProject/blob/8d9ce0028957825eed2a370a88f23a7b5e79cd8f/models.py#L30) | `psycopg2-binary`<br>`engine = create_engine(os.environ["DATABASE_URL"], echo=False)` | 판단 규칙 5(드라이버 의존성). PostgreSQL 드라이버 psycopg2-binary 의존성. mysql 계열 드라이버 없음. | High |

[항목별 상세 기록]

- 고정 Commit 근거 URL:
  - https://github.com/aybarsDevHope/PythonCLIAndStoreProject/blob/8d9ce0028957825eed2a370a88f23a7b5e79cd8f/app.py#L16
  - https://github.com/aybarsDevHope/PythonCLIAndStoreProject/blob/8d9ce0028957825eed2a370a88f23a7b5e79cd8f/requirements.txt#L1
  - https://github.com/aybarsDevHope/PythonCLIAndStoreProject/blob/8d9ce0028957825eed2a370a88f23a7b5e79cd8f/app.py#L3
  - https://github.com/aybarsDevHope/PythonCLIAndStoreProject/blob/8d9ce0028957825eed2a370a88f23a7b5e79cd8f/app.py#L51
  - https://github.com/aybarsDevHope/PythonCLIAndStoreProject/blob/8d9ce0028957825eed2a370a88f23a7b5e79cd8f/app.py#L52
  - https://github.com/aybarsDevHope/PythonCLIAndStoreProject/blob/8d9ce0028957825eed2a370a88f23a7b5e79cd8f/requirements.txt#L4
  - https://github.com/aybarsDevHope/PythonCLIAndStoreProject/blob/8d9ce0028957825eed2a370a88f23a7b5e79cd8f/models.py#L30
- 복수 후보 및 충돌 근거:
  - entry: main.py(main.py:7 print_menu 등, JSON 파일 기반 CLI 프로그램)는 별개 실행 파일이지만 웹 앱의 진입점이 아님
  - needs.db_engine: 참고: schema.sql:2 `SERIAL PRIMARY KEY`(PostgreSQL 문법)도 일치
- unknown 처리 사유:
  - port: 근거 없음 — app.run()에 port 인자가 없고 다른 실행 명령·설정에도 포트 값 없음. Flask 기본값(5000)이나 README의 5000은 근거로 쓰지 않음. (확인 범위: app.py, 저장소 전체 port|PORT|--port 검색)
- 접근 실패 파일: 없음
- 추가 확인 필요 사항:
  - entry (`app.py`, Medium)

### 03-django-app-top-star

- 저장소: HackSoftware/Django-Styleguide-Example
- 고정 Commit: `a70ef43d7df03706c1211d4fcfd70b4b0120ba1e` (체크아웃 HEAD `a70ef43d7df03706c1211d4fcfd70b4b0120ba1e`)
- 조사 URL: https://github.com/HackSoftware/Django-Styleguide-Example/tree/a70ef43d7df03706c1211d4fcfd70b4b0120ba1e
- 조사 상태: 조사 완료
- 확인한 주요 파일: manage.py, config/wsgi.py, config/asgi.py, config/django/base.py, Procfile, docker-compose.yml, docker/*.Dockerfile, docker/web_entrypoint.sh, gunicorn.conf.py, requirements.txt, requirements/base.txt, requirements/local.txt, .env.example

| 판단 항목 | 판단값 | 근거 파일:줄번호 | 코드 원문 | 적용 규칙 및 판단 이유 | 확신도 |
|---|---|---|---|---|---|
| kind | `web_app` | [manage.py:10](https://github.com/HackSoftware/Django-Styleguide-Example/blob/a70ef43d7df03706c1211d4fcfd70b4b0120ba1e/manage.py#L10)<br>[Procfile:2](https://github.com/HackSoftware/Django-Styleguide-Example/blob/a70ef43d7df03706c1211d4fcfd70b4b0120ba1e/Procfile#L2) | `from django.core.management import execute_from_command_line`<br>`web: gunicorn config.wsgi:application` | 칸별 확인 방법(kind: `manage.py`). Django manage.py와 웹 프로세스 실행 명령 존재. 함수 핸들러 신호 없음(celery worker는 함수 신호 아님). | High |
| runtime | `python` | [requirements.txt:1](https://github.com/HackSoftware/Django-Styleguide-Example/blob/a70ef43d7df03706c1211d4fcfd70b4b0120ba1e/requirements.txt#L1)<br>[requirements/base.txt:1](https://github.com/HackSoftware/Django-Styleguide-Example/blob/a70ef43d7df03706c1211d4fcfd70b4b0120ba1e/requirements/base.txt#L1) | `-r requirements/base.txt`<br>`Django==5.2.7` | 칸별 확인 방법. Python 의존성 파일. | High |
| framework | `django` | [requirements/base.txt:1](https://github.com/HackSoftware/Django-Styleguide-Example/blob/a70ef43d7df03706c1211d4fcfd70b4b0120ba1e/requirements/base.txt#L1) | `Django==5.2.7` | 칸별 확인 방법. Django 의존성과 manage.py. | High |
| entry | `unknown` | [docker-compose.yml:24](https://github.com/HackSoftware/Django-Styleguide-Example/blob/a70ef43d7df03706c1211d4fcfd70b4b0120ba1e/docker-compose.yml#L24)<br>[Procfile:2](https://github.com/HackSoftware/Django-Styleguide-Example/blob/a70ef43d7df03706c1211d4fcfd70b4b0120ba1e/Procfile#L2) | `command: python manage.py runserver 0.0.0.0:8000`<br>`web: gunicorn config.wsgi:application` | [unknown 사유: 후보 충돌] 애매할 때(후보 둘 이상 → unknown). 실행 명령이 두 개이고 서로 다른 파일을 가리킴: docker-compose(개발)는 manage.py, Procfile(배포)은 config/wsgi.py. 어느 쪽이 진입점인지 가이드 규칙만으로 하나로 정할 수 없음. | Medium |
| port | `8000` | [docker-compose.yml:24](https://github.com/HackSoftware/Django-Styleguide-Example/blob/a70ef43d7df03706c1211d4fcfd70b4b0120ba1e/docker-compose.yml#L24) | `runserver 0.0.0.0:8000` | 판단 규칙 1(실행 명령에 적힌 값). 서버를 여는 실행 명령에 적힌 숫자는 docker-compose의 runserver 0.0.0.0:8000 하나뿐. | Medium |
| needs.db_engine | `postgres` | [requirements/base.txt:3](https://github.com/HackSoftware/Django-Styleguide-Example/blob/a70ef43d7df03706c1211d4fcfd70b4b0120ba1e/requirements/base.txt#L3)<br>[config/django/base.py:108](https://github.com/HackSoftware/Django-Styleguide-Example/blob/a70ef43d7df03706c1211d4fcfd70b4b0120ba1e/config/django/base.py#L108) | `psycopg2==2.9.11`<br>`env.db("DATABASE_URL", default="postgres:///styleguide_example")` | 판단 규칙 5. psycopg2 드라이버 의존성과 postgres DB 설정. mysql 드라이버 없음. | High |

[항목별 상세 기록]

- 고정 Commit 근거 URL:
  - https://github.com/HackSoftware/Django-Styleguide-Example/blob/a70ef43d7df03706c1211d4fcfd70b4b0120ba1e/manage.py#L10
  - https://github.com/HackSoftware/Django-Styleguide-Example/blob/a70ef43d7df03706c1211d4fcfd70b4b0120ba1e/Procfile#L2
  - https://github.com/HackSoftware/Django-Styleguide-Example/blob/a70ef43d7df03706c1211d4fcfd70b4b0120ba1e/requirements.txt#L1
  - https://github.com/HackSoftware/Django-Styleguide-Example/blob/a70ef43d7df03706c1211d4fcfd70b4b0120ba1e/requirements/base.txt#L1
  - https://github.com/HackSoftware/Django-Styleguide-Example/blob/a70ef43d7df03706c1211d4fcfd70b4b0120ba1e/docker-compose.yml#L24
  - https://github.com/HackSoftware/Django-Styleguide-Example/blob/a70ef43d7df03706c1211d4fcfd70b4b0120ba1e/requirements/base.txt#L3
  - https://github.com/HackSoftware/Django-Styleguide-Example/blob/a70ef43d7df03706c1211d4fcfd70b4b0120ba1e/config/django/base.py#L108
- 복수 후보 및 충돌 근거:
  - entry: 후보: manage.py / config/wsgi.py (docker/web_entrypoint.sh:3도 config.wsgi를 가리키나 어디에서도 호출되지 않음)
  - port: Procfile:2 gunicorn은 바인드 미지정(기본값 추측 안 함), docker/web_entrypoint.sh:3은 $PORT(값 없음·미사용). 배포 경로의 포트가 다를 수 있어 Medium
  - needs.db_engine: 참고: docker-compose.yml:5 image: postgres:14.1
- unknown 처리 사유:
  - entry: 후보 충돌 — 실행 명령이 두 개이고 서로 다른 파일을 가리킴: docker-compose(개발)는 manage.py, Procfile(배포)은 config/wsgi.py. 어느 쪽이 진입점인지 가이드 규칙만으로 하나로 정할 수 없음.
- 접근 실패 파일: 없음
- 추가 확인 필요 사항:
  - entry (`unknown`, Medium)
  - port (`8000`, Medium)

### 04-django-app-zero-star

- 저장소: karangupta12-stack/DevPulse
- 고정 Commit: `4c390db2e5feaed8a27818c17ca195cadfdee056` (체크아웃 HEAD `4c390db2e5feaed8a27818c17ca195cadfdee056`)
- 조사 URL: https://github.com/karangupta12-stack/DevPulse/tree/4c390db2e5feaed8a27818c17ca195cadfdee056
- 조사 상태: 조사 완료
- 확인한 주요 파일: manage.py, projectos/settings.py, projectos/asgi.py, projectos/wsgi.py, requirements.txt, .env.example, .github/workflows/ci.yml, frontend/package.json, frontend/vite.config.ts, deployment/*

| 판단 항목 | 판단값 | 근거 파일:줄번호 | 코드 원문 | 적용 규칙 및 판단 이유 | 확신도 |
|---|---|---|---|---|---|
| kind | `web_app` | [manage.py:11](https://github.com/karangupta12-stack/DevPulse/blob/4c390db2e5feaed8a27818c17ca195cadfdee056/manage.py#L11)<br>[projectos/settings.py:110](https://github.com/karangupta12-stack/DevPulse/blob/4c390db2e5feaed8a27818c17ca195cadfdee056/projectos/settings.py#L110) | `from django.core.management import execute_from_command_line`<br>`ASGI_APPLICATION = 'projectos.asgi.application'` | 칸별 확인 방법(kind: `manage.py`). Django 프로젝트(manage.py, settings). 함수 신호 없음. frontend/는 Vite React SPA로 서버 코드 아님. | High |
| runtime | `python` | [requirements.txt:1](https://github.com/karangupta12-stack/DevPulse/blob/4c390db2e5feaed8a27818c17ca195cadfdee056/requirements.txt#L1) | `Django>=5.0,<6.0` | 칸별 확인 방법. 루트 Python 의존성 파일. frontend/package.json은 빌드용(vite)이며 서버 실행 코드 없음. | High |
| framework | `django` | [requirements.txt:1](https://github.com/karangupta12-stack/DevPulse/blob/4c390db2e5feaed8a27818c17ca195cadfdee056/requirements.txt#L1) | `Django>=5.0,<6.0` | 칸별 확인 방법. Django 의존성. | High |
| entry | `manage.py` | [manage.py:21](https://github.com/karangupta12-stack/DevPulse/blob/4c390db2e5feaed8a27818c17ca195cadfdee056/manage.py#L21) | `if __name__ == '__main__':` | 칸별 확인 방법(실행이 시작되는 코드 파일). Procfile·Dockerfile·compose 등 실행 설정이 없음. 직접 실행되는 파일(__main__)은 manage.py뿐이고 asgi.py·wsgi.py는 실행 명령이 가리키지 않는 모듈. | Medium |
| port | `unknown` | 해당 줄 없음 | — | [unknown 사유: 근거 없음] 판단 규칙 1·2(기본 포트 추측 금지). 서버를 여는 실행 명령·코드에 포트 값 없음(.env.example:10 DB_PORT=5432는 DB 포트). | High |
| needs.db_engine | `postgres` | [requirements.txt:5](https://github.com/karangupta12-stack/DevPulse/blob/4c390db2e5feaed8a27818c17ca195cadfdee056/requirements.txt#L5)<br>[projectos/settings.py:163](https://github.com/karangupta12-stack/DevPulse/blob/4c390db2e5feaed8a27818c17ca195cadfdee056/projectos/settings.py#L163) | `psycopg2-binary>=2.9.9`<br>`"ENGINE": "django.db.backends.postgresql"` | 판단 규칙 5. psycopg2-binary 드라이버와 postgresql 엔진 설정. mysql 근거 없음. | High |

[항목별 상세 기록]

- 고정 Commit 근거 URL:
  - https://github.com/karangupta12-stack/DevPulse/blob/4c390db2e5feaed8a27818c17ca195cadfdee056/manage.py#L11
  - https://github.com/karangupta12-stack/DevPulse/blob/4c390db2e5feaed8a27818c17ca195cadfdee056/projectos/settings.py#L110
  - https://github.com/karangupta12-stack/DevPulse/blob/4c390db2e5feaed8a27818c17ca195cadfdee056/requirements.txt#L1
  - https://github.com/karangupta12-stack/DevPulse/blob/4c390db2e5feaed8a27818c17ca195cadfdee056/manage.py#L21
  - https://github.com/karangupta12-stack/DevPulse/blob/4c390db2e5feaed8a27818c17ca195cadfdee056/requirements.txt#L5
  - https://github.com/karangupta12-stack/DevPulse/blob/4c390db2e5feaed8a27818c17ca195cadfdee056/projectos/settings.py#L163
- 복수 후보 및 충돌 근거:
  - runtime: frontend/package.json:7 "dev": "vite" (프런트 개발 서버, 백엔드 런타임 아님)
  - entry: 후보로 검토: projectos/asgi.py(daphne 의존성 requirements.txt:11 있으나 실행 명령 없음), projectos/wsgi.py. 실행 명령 근거가 저장소에 없어 Medium
  - needs.db_engine: search/management/commands/reconcile_search.py:6 import sqlite3는 임시 색인 비교용
- unknown 처리 사유:
  - port: 근거 없음 — 서버를 여는 실행 명령·코드에 포트 값 없음(.env.example:10 DB_PORT=5432는 DB 포트). (확인 범위: 저장소 전체 runserver|daphne|gunicorn|uvicorn|--port|listen 검색(README.md:109 runserver만 존재, 포트 없음), .github/workflows/ci.yml)
- 접근 실패 파일: 없음
- 추가 확인 필요 사항:
  - entry (`manage.py`, Medium)

### 05-fastapi-app-top-star

- 저장소: msoedov/langcorn
- 고정 Commit: `f7fde47ee609c0623e7cc629eb01348bde3cf9c1` (체크아웃 HEAD `f7fde47ee609c0623e7cc629eb01348bde3cf9c1`)
- 조사 URL: https://github.com/msoedov/langcorn/tree/f7fde47ee609c0623e7cc629eb01348bde3cf9c1
- 조사 상태: 조사 완료
- 확인한 주요 파일: pyproject.toml, requirements.txt, vercel.json, langcorn/__main__.py, langcorn/__init__.py, langcorn/server/api.py, examples/app.py, examples/vercel.py

| 판단 항목 | 판단값 | 근거 파일:줄번호 | 코드 원문 | 적용 규칙 및 판단 이유 | 확신도 |
|---|---|---|---|---|---|
| kind | `web_app` | [langcorn/server/api.py:202](https://github.com/msoedov/langcorn/blob/f7fde47ee609c0623e7cc629eb01348bde3cf9c1/langcorn/server/api.py#L202)<br>[langcorn/__main__.py:15](https://github.com/msoedov/langcorn/blob/f7fde47ee609c0623e7cc629eb01348bde3cf9c1/langcorn/__main__.py#L15) | `app = app or FastAPI()`<br>`server = uvicorn.Server(config)` | 칸별 확인 방법(kind: `FastAPI(`). FastAPI 앱을 만들고 uvicorn 서버를 실행하는 코드가 있음. 함수 핸들러 신호 없음. | Medium |
| runtime | `python` | [pyproject.toml:18](https://github.com/msoedov/langcorn/blob/f7fde47ee609c0623e7cc629eb01348bde3cf9c1/pyproject.toml#L18) | `python = "^3.9"` | 칸별 확인 방법. pyproject.toml Python 프로젝트. | High |
| framework | `fastapi` | [pyproject.toml:19](https://github.com/msoedov/langcorn/blob/f7fde47ee609c0623e7cc629eb01348bde3cf9c1/pyproject.toml#L19)<br>[langcorn/server/api.py:6](https://github.com/msoedov/langcorn/blob/f7fde47ee609c0623e7cc629eb01348bde3cf9c1/langcorn/server/api.py#L6) | `fastapi = ">=0.104.1,<0.110.0"`<br>`from fastapi import Depends, FastAPI` | 칸별 확인 방법. fastapi 의존성·import. | High |
| entry | `unknown` | [pyproject.toml:15](https://github.com/msoedov/langcorn/blob/f7fde47ee609c0623e7cc629eb01348bde3cf9c1/pyproject.toml#L15)<br>[vercel.json:5](https://github.com/msoedov/langcorn/blob/f7fde47ee609c0623e7cc629eb01348bde3cf9c1/vercel.json#L5)<br>[examples/app.py:5](https://github.com/msoedov/langcorn/blob/f7fde47ee609c0623e7cc629eb01348bde3cf9c1/examples/app.py#L5) | `langcorn = "langcorn.__main__:entrypoint"`<br>`"src": "examples/vercel.py"`<br>`app: FastAPI = create_service(` | [unknown 사유: 후보 충돌] 애매할 때(examples/ 안의 앱 등 후보 둘 이상 → unknown). 진입 후보가 여럿: 패키지 CLI(langcorn/__main__.py), Vercel 배포 대상(examples/vercel.py), 예제 앱(examples/app.py). | Medium |
| port | `unknown` | [langcorn/__main__.py:11](https://github.com/msoedov/langcorn/blob/f7fde47ee609c0623e7cc629eb01348bde3cf9c1/langcorn/__main__.py#L11)<br>[vercel.json:2](https://github.com/msoedov/langcorn/blob/f7fde47ee609c0623e7cc629eb01348bde3cf9c1/vercel.json#L2) | `def server(self, *lc: str, port=8718`<br>`--port 3000` | [unknown 사유: 후보 충돌] 판단 규칙 1, 애매할 때. 실행 코드·명령에 서로 다른 포트 값 두 개: CLI server 명령 기본값 8718, vercel devCommand 3000. | Medium |
| needs.db_engine | `unknown` | 해당 줄 없음 | — | [unknown 사유: 근거 없음] 판단 규칙 5. postgres·mysql 드라이버 의존성·연결 코드 없음(chromadb는 dev 의존성의 벡터 DB). | High |

[항목별 상세 기록]

- 고정 Commit 근거 URL:
  - https://github.com/msoedov/langcorn/blob/f7fde47ee609c0623e7cc629eb01348bde3cf9c1/langcorn/server/api.py#L202
  - https://github.com/msoedov/langcorn/blob/f7fde47ee609c0623e7cc629eb01348bde3cf9c1/langcorn/__main__.py#L15
  - https://github.com/msoedov/langcorn/blob/f7fde47ee609c0623e7cc629eb01348bde3cf9c1/pyproject.toml#L18
  - https://github.com/msoedov/langcorn/blob/f7fde47ee609c0623e7cc629eb01348bde3cf9c1/pyproject.toml#L19
  - https://github.com/msoedov/langcorn/blob/f7fde47ee609c0623e7cc629eb01348bde3cf9c1/langcorn/server/api.py#L6
  - https://github.com/msoedov/langcorn/blob/f7fde47ee609c0623e7cc629eb01348bde3cf9c1/pyproject.toml#L15
  - https://github.com/msoedov/langcorn/blob/f7fde47ee609c0623e7cc629eb01348bde3cf9c1/vercel.json#L5
  - https://github.com/msoedov/langcorn/blob/f7fde47ee609c0623e7cc629eb01348bde3cf9c1/examples/app.py#L5
  - https://github.com/msoedov/langcorn/blob/f7fde47ee609c0623e7cc629eb01348bde3cf9c1/langcorn/__main__.py#L11
  - https://github.com/msoedov/langcorn/blob/f7fde47ee609c0623e7cc629eb01348bde3cf9c1/vercel.json#L2
- 복수 후보 및 충돌 근거:
  - kind: 저장소 성격은 LangChain을 REST로 노출하는 패키지(라이브러리+CLI)이고 실제 앱은 examples/에 있어 Medium. vercel.json:3-6의 @vercel/python 배포는 가이드 목록의 함수 신호가 아니므로 세지 않음(08과 같은 기준). Vercel 설정을 함수 신호로 보면 규칙 4로 kind unknown
  - entry: 후보: langcorn/__main__.py / examples/vercel.py / examples/app.py
  - port: 후보: 8718(langcorn/__main__.py:11,14) / 3000(vercel.json:2)
- unknown 처리 사유:
  - entry: 후보 충돌 — 진입 후보가 여럿: 패키지 CLI(langcorn/__main__.py), Vercel 배포 대상(examples/vercel.py), 예제 앱(examples/app.py).
  - port: 후보 충돌 — 실행 코드·명령에 서로 다른 포트 값 두 개: CLI server 명령 기본값 8718, vercel devCommand 3000.
  - needs.db_engine: 근거 없음 — postgres·mysql 드라이버 의존성·연결 코드 없음(chromadb는 dev 의존성의 벡터 DB). (확인 범위: pyproject.toml, requirements.txt, 전체 코드 DB 드라이버 검색)
- 접근 실패 파일: 없음
- 추가 확인 필요 사항:
  - kind (`web_app`, Medium)
  - entry (`unknown`, Medium)
  - port (`unknown`, Medium)

### 06-fastapi-app-zero-star

- 저장소: nbomers/movienight
- 고정 Commit: `1ffe8a7e4db2a09eae3a43808ac948b510dd1dec` (체크아웃 HEAD `1ffe8a7e4db2a09eae3a43808ac948b510dd1dec`)
- 조사 URL: https://github.com/nbomers/movienight/tree/1ffe8a7e4db2a09eae3a43808ac948b510dd1dec
- 조사 상태: 조사 완료
- 확인한 주요 파일: pyproject.toml, requirements.txt, Dockerfile, docker-compose.yml, deploy/movienight.service, .env.example, src/movienight/cli.py, src/movienight/main.py, src/movienight/database.py

| 판단 항목 | 판단값 | 근거 파일:줄번호 | 코드 원문 | 적용 규칙 및 판단 이유 | 확신도 |
|---|---|---|---|---|---|
| kind | `web_app` | [src/movienight/main.py:51](https://github.com/nbomers/movienight/blob/1ffe8a7e4db2a09eae3a43808ac948b510dd1dec/src/movienight/main.py#L51) | `app = FastAPI(` | 칸별 확인 방법(kind: `FastAPI(`). FastAPI 앱 생성 코드와 uvicorn 실행 코드 존재. 함수 신호 없음. | High |
| runtime | `python` | [requirements.txt:1](https://github.com/nbomers/movienight/blob/1ffe8a7e4db2a09eae3a43808ac948b510dd1dec/requirements.txt#L1) | `fastapi==0.115.0` | 칸별 확인 방법. Python 의존성 파일. | High |
| framework | `fastapi` | [pyproject.toml:26](https://github.com/nbomers/movienight/blob/1ffe8a7e4db2a09eae3a43808ac948b510dd1dec/pyproject.toml#L26)<br>[src/movienight/main.py:4](https://github.com/nbomers/movienight/blob/1ffe8a7e4db2a09eae3a43808ac948b510dd1dec/src/movienight/main.py#L4) | `"fastapi>=0.115,<1"`<br>`from fastapi import FastAPI` | 칸별 확인 방법. fastapi 의존성·import. | High |
| entry | `src/movienight/cli.py` | [Dockerfile:24](https://github.com/nbomers/movienight/blob/1ffe8a7e4db2a09eae3a43808ac948b510dd1dec/Dockerfile#L24)<br>[pyproject.toml:43](https://github.com/nbomers/movienight/blob/1ffe8a7e4db2a09eae3a43808ac948b510dd1dec/pyproject.toml#L43)<br>[src/movienight/cli.py:76](https://github.com/nbomers/movienight/blob/1ffe8a7e4db2a09eae3a43808ac948b510dd1dec/src/movienight/cli.py#L76) | `CMD ["movienight", "serve"`<br>`movienight = "movienight.cli:main"`<br>`uvicorn.run("movienight.main:app"` | 칸별 확인 방법(Dockerfile CMD가 가리키는 코드 파일). Dockerfile CMD와 systemd 유닛(deploy/movienight.service:16)이 movienight 명령을 실행하고, 이 명령은 pyproject 스크립트로 movienight.cli:main에 연결되어 cli.py에서 uvicorn을 시작함. | Medium |
| port | `8000` | [Dockerfile:24](https://github.com/nbomers/movienight/blob/1ffe8a7e4db2a09eae3a43808ac948b510dd1dec/Dockerfile#L24)<br>[deploy/movienight.service:16](https://github.com/nbomers/movienight/blob/1ffe8a7e4db2a09eae3a43808ac948b510dd1dec/deploy/movienight.service#L16)<br>[src/movienight/cli.py:16](https://github.com/nbomers/movienight/blob/1ffe8a7e4db2a09eae3a43808ac948b510dd1dec/src/movienight/cli.py#L16) | `"--port", "8000"`<br>`--port 8000`<br>`parser.add_argument("--port", type=int, default=8000` | 판단 규칙 1(실행 명령·코드의 값). Dockerfile CMD, systemd ExecStart, CLI 코드 기본값이 모두 8000으로 일치(EXPOSE 8000만 근거로 쓰지 않음). | High |
| needs.db_engine | `unknown` | [src/movienight/database.py:6](https://github.com/nbomers/movienight/blob/1ffe8a7e4db2a09eae3a43808ac948b510dd1dec/src/movienight/database.py#L6)<br>[.env.example:11](https://github.com/nbomers/movienight/blob/1ffe8a7e4db2a09eae3a43808ac948b510dd1dec/.env.example#L11) | `_is_sqlite = settings.DATABASE_URL.startswith("sqlite")`<br>`DATABASE_URL=sqlite:///./movienight.db` | [unknown 사유: 근거 없음] 판단 규칙 5(허용 값: postgres·mysql·unknown). SQLAlchemy+SQLite 사용. postgres·mysql 드라이버 의존성 없음 → 허용 값 중 해당 없음. | High |

[항목별 상세 기록]

- 고정 Commit 근거 URL:
  - https://github.com/nbomers/movienight/blob/1ffe8a7e4db2a09eae3a43808ac948b510dd1dec/src/movienight/main.py#L51
  - https://github.com/nbomers/movienight/blob/1ffe8a7e4db2a09eae3a43808ac948b510dd1dec/requirements.txt#L1
  - https://github.com/nbomers/movienight/blob/1ffe8a7e4db2a09eae3a43808ac948b510dd1dec/pyproject.toml#L26
  - https://github.com/nbomers/movienight/blob/1ffe8a7e4db2a09eae3a43808ac948b510dd1dec/src/movienight/main.py#L4
  - https://github.com/nbomers/movienight/blob/1ffe8a7e4db2a09eae3a43808ac948b510dd1dec/Dockerfile#L24
  - https://github.com/nbomers/movienight/blob/1ffe8a7e4db2a09eae3a43808ac948b510dd1dec/pyproject.toml#L43
  - https://github.com/nbomers/movienight/blob/1ffe8a7e4db2a09eae3a43808ac948b510dd1dec/src/movienight/cli.py#L76
  - https://github.com/nbomers/movienight/blob/1ffe8a7e4db2a09eae3a43808ac948b510dd1dec/deploy/movienight.service#L16
  - https://github.com/nbomers/movienight/blob/1ffe8a7e4db2a09eae3a43808ac948b510dd1dec/src/movienight/cli.py#L16
  - https://github.com/nbomers/movienight/blob/1ffe8a7e4db2a09eae3a43808ac948b510dd1dec/src/movienight/database.py#L6
  - https://github.com/nbomers/movienight/blob/1ffe8a7e4db2a09eae3a43808ac948b510dd1dec/.env.example#L11
- 복수 후보 및 충돌 근거:
  - entry: 후보: src/movienight/main.py(FastAPI app 객체 정의 파일, cli.py가 uvicorn에 넘김). 콘솔 스크립트를 한 단계 따라간 해석이라 Medium
- unknown 처리 사유:
  - needs.db_engine: 근거 없음 — SQLAlchemy+SQLite 사용. postgres·mysql 드라이버 의존성 없음 → 허용 값 중 해당 없음. (확인 범위: pyproject.toml, requirements.txt, 전체 코드 DB 드라이버 검색)
- 접근 실패 파일: 없음
- 추가 확인 필요 사항:
  - entry (`src/movienight/cli.py`, Medium)

### 07-express-app-top-star

- 저장소: hagopj13/node-express-boilerplate
- 고정 Commit: `179ae84efec61b14206d0305d941daed6c6d07f9` (체크아웃 HEAD `179ae84efec61b14206d0305d941daed6c6d07f9`)
- 조사 URL: https://github.com/hagopj13/node-express-boilerplate/tree/179ae84efec61b14206d0305d941daed6c6d07f9
- 조사 상태: 조사 완료
- 확인한 주요 파일: package.json, src/index.js, src/app.js, src/config/config.js, ecosystem.config.json, Dockerfile, docker-compose*.yml, .env.example

| 판단 항목 | 판단값 | 근거 파일:줄번호 | 코드 원문 | 적용 규칙 및 판단 이유 | 확신도 |
|---|---|---|---|---|---|
| kind | `web_app` | [src/app.js:17](https://github.com/hagopj13/node-express-boilerplate/blob/179ae84efec61b14206d0305d941daed6c6d07f9/src/app.js#L17)<br>[src/index.js:9](https://github.com/hagopj13/node-express-boilerplate/blob/179ae84efec61b14206d0305d941daed6c6d07f9/src/index.js#L9) | `const app = express();`<br>`server = app.listen(config.port` | 칸별 확인 방법(kind: `express()`). Express 앱 생성·listen. 함수 신호 없음. | High |
| runtime | `node` | [package.json:11](https://github.com/hagopj13/node-express-boilerplate/blob/179ae84efec61b14206d0305d941daed6c6d07f9/package.json#L11) | `"node": ">=12.0.0"` | 칸별 확인 방법(package.json + 실행 코드 → node). package.json과 JS 실행 코드. | High |
| framework | `express` | [package.json:57](https://github.com/hagopj13/node-express-boilerplate/blob/179ae84efec61b14206d0305d941daed6c6d07f9/package.json#L57) | `"express": "^4.17.1"` | 칸별 확인 방법. dependencies의 express. | High |
| entry | `src/index.js` | [package.json:6](https://github.com/hagopj13/node-express-boilerplate/blob/179ae84efec61b14206d0305d941daed6c6d07f9/package.json#L6)<br>[ecosystem.config.json:5](https://github.com/hagopj13/node-express-boilerplate/blob/179ae84efec61b14206d0305d941daed6c6d07f9/ecosystem.config.json#L5)<br>[package.json:15](https://github.com/hagopj13/node-express-boilerplate/blob/179ae84efec61b14206d0305d941daed6c6d07f9/package.json#L15) | `"main": "src/index.js"`<br>`"script": "src/index.js"`<br>`nodemon src/index.js` | 칸별 확인 방법(package.json main·scripts.start). main, start(pm2 ecosystem → src/index.js), dev 스크립트가 모두 src/index.js를 가리킴. | High |
| port | `3000` | [src/config/config.js:10](https://github.com/hagopj13/node-express-boilerplate/blob/179ae84efec61b14206d0305d941daed6c6d07f9/src/config/config.js#L10)<br>[src/config/config.js:37](https://github.com/hagopj13/node-express-boilerplate/blob/179ae84efec61b14206d0305d941daed6c6d07f9/src/config/config.js#L37)<br>[src/index.js:9](https://github.com/hagopj13/node-express-boilerplate/blob/179ae84efec61b14206d0305d941daed6c6d07f9/src/index.js#L9) | `PORT: Joi.number().default(3000)`<br>`port: envVars.PORT`<br>`app.listen(config.port` | 판단 규칙 1(서버를 여는 코드의 값). listen(config.port)의 값은 코드에 명시된 PORT 기본값 3000(프레임워크 기본값이 아닌 저장소 코드의 값). .env.example:2 PORT=3000, docker-compose.yml:10 '3000:3000'도 일치. | High |
| needs.db_engine | `unknown` | [package.json:65](https://github.com/hagopj13/node-express-boilerplate/blob/179ae84efec61b14206d0305d941daed6c6d07f9/package.json#L65) | `"mongoose": "^5.7.7"` | [unknown 사유: 근거 없음] 판단 규칙 5. MongoDB(mongoose) 사용. postgres·mysql 드라이버 없음. | High |

[항목별 상세 기록]

- 고정 Commit 근거 URL:
  - https://github.com/hagopj13/node-express-boilerplate/blob/179ae84efec61b14206d0305d941daed6c6d07f9/src/app.js#L17
  - https://github.com/hagopj13/node-express-boilerplate/blob/179ae84efec61b14206d0305d941daed6c6d07f9/src/index.js#L9
  - https://github.com/hagopj13/node-express-boilerplate/blob/179ae84efec61b14206d0305d941daed6c6d07f9/package.json#L11
  - https://github.com/hagopj13/node-express-boilerplate/blob/179ae84efec61b14206d0305d941daed6c6d07f9/package.json#L57
  - https://github.com/hagopj13/node-express-boilerplate/blob/179ae84efec61b14206d0305d941daed6c6d07f9/package.json#L6
  - https://github.com/hagopj13/node-express-boilerplate/blob/179ae84efec61b14206d0305d941daed6c6d07f9/ecosystem.config.json#L5
  - https://github.com/hagopj13/node-express-boilerplate/blob/179ae84efec61b14206d0305d941daed6c6d07f9/package.json#L15
  - https://github.com/hagopj13/node-express-boilerplate/blob/179ae84efec61b14206d0305d941daed6c6d07f9/src/config/config.js#L10
  - https://github.com/hagopj13/node-express-boilerplate/blob/179ae84efec61b14206d0305d941daed6c6d07f9/src/config/config.js#L37
  - https://github.com/hagopj13/node-express-boilerplate/blob/179ae84efec61b14206d0305d941daed6c6d07f9/package.json#L65
- 복수 후보 및 충돌 근거:
  - 없음
- unknown 처리 사유:
  - needs.db_engine: 근거 없음 — MongoDB(mongoose) 사용. postgres·mysql 드라이버 없음. (확인 범위: package.json dependencies, docker-compose.yml(mongo 이미지))
- 접근 실패 파일: 없음
- 추가 확인 필요 사항:
  - 없음

### 08-express-app-zero-star

- 저장소: jarif87/github-stats
- 고정 Commit: `c95a2904cf222097446bacc41fff9b9c1c5e126c` (체크아웃 HEAD `c95a2904cf222097446bacc41fff9b9c1c5e126c`)
- 조사 URL: https://github.com/jarif87/github-stats/tree/c95a2904cf222097446bacc41fff9b9c1c5e126c
- 조사 상태: 조사 완료
- 확인한 주요 파일: package.json, express.js, vercel.json, api/*.js, .env.example, .vercelignore

| 판단 항목 | 판단값 | 근거 파일:줄번호 | 코드 원문 | 적용 규칙 및 판단 이유 | 확신도 |
|---|---|---|---|---|---|
| kind | `web_app` | [express.js:15](https://github.com/jarif87/github-stats/blob/c95a2904cf222097446bacc41fff9b9c1c5e126c/express.js#L15)<br>[express.js:36](https://github.com/jarif87/github-stats/blob/c95a2904cf222097446bacc41fff9b9c1c5e126c/express.js#L36) | `const app = express();`<br>`app.listen(port, "0.0.0.0"` | 칸별 확인 방법(kind: `express()`), 가이드 목록의 신호만 인정(05와 같은 기준). 가이드가 든 웹 신호 express()와 listen이 있음. 가이드가 든 함수 신호(lambda_handler·exports.handler·serverless.yml의 functions:)는 없음. vercel.json은 가이드의 확인 대상 파일이 아니므로 함수 신호로 세지 않아 규칙 4를 적용하지 않음. | Medium |
| runtime | `node` | [package.json:8](https://github.com/jarif87/github-stats/blob/c95a2904cf222097446bacc41fff9b9c1c5e126c/package.json#L8)<br>[package.json:12](https://github.com/jarif87/github-stats/blob/c95a2904cf222097446bacc41fff9b9c1c5e126c/package.json#L12) | `"node": ">=22"`<br>`"start": "node express.js"` | 칸별 확인 방법. package.json + JS 실행 코드. | High |
| framework | `express` | [express.js:2](https://github.com/jarif87/github-stats/blob/c95a2904cf222097446bacc41fff9b9c1c5e126c/express.js#L2)<br>[package.json:41](https://github.com/jarif87/github-stats/blob/c95a2904cf222097446bacc41fff9b9c1c5e126c/package.json#L41) | `import express from "express";`<br>`"express": "^5.2.1"` | 칸별 확인 방법(의존성·import), 판단 규칙 3. express.js에서 express를 import해 서버를 만듦. | Medium |
| entry | `express.js` | [package.json:12](https://github.com/jarif87/github-stats/blob/c95a2904cf222097446bacc41fff9b9c1c5e126c/package.json#L12)<br>[package.json:11](https://github.com/jarif87/github-stats/blob/c95a2904cf222097446bacc41fff9b9c1c5e126c/package.json#L11) | `"start": "node express.js"`<br>`"dev": "node express.js"` | 칸별 확인 방법(package.json scripts.start). scripts.start와 dev가 모두 express.js를 실행하고 파일이 존재함(package.json에 main 없음). | Medium |
| port | `9000` | [express.js:34](https://github.com/jarif87/github-stats/blob/c95a2904cf222097446bacc41fff9b9c1c5e126c/express.js#L34)<br>[express.js:36](https://github.com/jarif87/github-stats/blob/c95a2904cf222097446bacc41fff9b9c1c5e126c/express.js#L36) | `\|\| 9000`<br>`app.listen(port, "0.0.0.0"` | 판단 규칙 1(서버를 여는 코드의 값). listen에 넘기는 port의 코드 기본값 9000. .env.example:1 PORT=9000도 일치. | High |
| needs.db_engine | `unknown` | [package.json:28](https://github.com/jarif87/github-stats/blob/c95a2904cf222097446bacc41fff9b9c1c5e126c/package.json#L28) | `"redis": "^5.8.2"` | [unknown 사유: 근거 없음] 판단 규칙 5. redis(캐시)만 있고 postgres·mysql 드라이버 없음. | High |

[항목별 상세 기록]

- 고정 Commit 근거 URL:
  - https://github.com/jarif87/github-stats/blob/c95a2904cf222097446bacc41fff9b9c1c5e126c/express.js#L15
  - https://github.com/jarif87/github-stats/blob/c95a2904cf222097446bacc41fff9b9c1c5e126c/express.js#L36
  - https://github.com/jarif87/github-stats/blob/c95a2904cf222097446bacc41fff9b9c1c5e126c/package.json#L8
  - https://github.com/jarif87/github-stats/blob/c95a2904cf222097446bacc41fff9b9c1c5e126c/package.json#L12
  - https://github.com/jarif87/github-stats/blob/c95a2904cf222097446bacc41fff9b9c1c5e126c/express.js#L2
  - https://github.com/jarif87/github-stats/blob/c95a2904cf222097446bacc41fff9b9c1c5e126c/package.json#L41
  - https://github.com/jarif87/github-stats/blob/c95a2904cf222097446bacc41fff9b9c1c5e126c/package.json#L11
  - https://github.com/jarif87/github-stats/blob/c95a2904cf222097446bacc41fff9b9c1c5e126c/express.js#L34
  - https://github.com/jarif87/github-stats/blob/c95a2904cf222097446bacc41fff9b9c1c5e126c/package.json#L28
- 복수 후보 및 충돌 근거:
  - kind: 반대 해석: vercel.json:2 "functions"와 api/*.js의 핸들러형 default export(api/index.js:22)를 함수 신호로 보면 규칙 4로 kind·entry unknown. 같은 해석을 05(vercel.json의 @vercel/python 배포)에도 적용해야 함. 두 작성자가 기준을 함께 정할 항목
  - framework: express가 dependencies가 아닌 devDependencies에만 있음(Vercel 배포 경로에서는 미사용) → Medium
  - entry: Vercel 설정을 함수 신호로 보는 해석에서는 규칙 4로 unknown(후보 api/*.js). kind와 같은 쟁점이라 Medium
- unknown 처리 사유:
  - needs.db_engine: 근거 없음 — redis(캐시)만 있고 postgres·mysql 드라이버 없음. (확인 범위: package.json, 전체 코드 DB 드라이버 검색)
- 접근 실패 파일: 없음
- 추가 확인 필요 사항:
  - kind (`web_app`, Medium)
  - framework (`express`, Medium)
  - entry (`express.js`, Medium)

### 09-node-other-top-star

- 저장소: acode/cli
- 고정 Commit: `88dce0f58f60c48c1423d8ceb595a228a10b4344` (체크아웃 HEAD `88dce0f58f60c48c1423d8ceb595a228a10b4344`)
- 조사 URL: https://github.com/acode/cli/tree/88dce0f58f60c48c1423d8ceb595a228a10b4344
- 조사 상태: 조사 완료
- 확인한 주요 파일: package.json, index.js, cli/bin.js, cli/cli.js, cli/commands/http.js, cli/local_http.js, cli/local_gateway.js, cli/templates/functionscript/*

| 판단 항목 | 판단값 | 근거 파일:줄번호 | 코드 원문 | 적용 규칙 및 판단 이유 | 확신도 |
|---|---|---|---|---|---|
| kind | `unknown` | [package.json:4](https://github.com/acode/cli/blob/88dce0f58f60c48c1423d8ceb595a228a10b4344/package.json#L4)<br>[cli/bin.js:8](https://github.com/acode/cli/blob/88dce0f58f60c48c1423d8ceb595a228a10b4344/cli/bin.js#L8) | `"description": "Command Line tools for Autocode`<br>`CLI.run(process.argv.slice(2));` | [unknown 사유: 근거 없음] 칸별 확인 방법(허용 값 web_app·function·static_site 해당 없음 → unknown). Autocode용 CLI 도구. 가이드의 웹 신호(Flask(·express() 등)·함수 신호(lambda_handler·exports.handler·functions:)·HTML 전용 구조 모두 해당 없음. | Medium |
| runtime | `node` | [package.json:10](https://github.com/acode/cli/blob/88dce0f58f60c48c1423d8ceb595a228a10b4344/package.json#L10)<br>[cli/bin.js:1](https://github.com/acode/cli/blob/88dce0f58f60c48c1423d8ceb595a228a10b4344/cli/bin.js#L1) | `"node": ">=6.0.0"`<br>`#!/usr/bin/env node` | 칸별 확인 방법, 판단 규칙 3. package.json + JS 실행 코드. | High |
| framework | `unknown` | [package.json:41](https://github.com/acode/cli/blob/88dce0f58f60c48c1423d8ceb595a228a10b4344/package.json#L41) | `"functionscript": "^2.10.6"` | [unknown 사유: 근거 없음] 칸별 확인 방법(네 가지 외 → unknown). flask·django·fastapi·express 의존성·import 없음(functionscript 등). | High |
| entry | `unknown` | [package.json:5](https://github.com/acode/cli/blob/88dce0f58f60c48c1423d8ceb595a228a10b4344/package.json#L5)<br>[index.js:1](https://github.com/acode/cli/blob/88dce0f58f60c48c1423d8ceb595a228a10b4344/index.js#L1)<br>[package.json:33](https://github.com/acode/cli/blob/88dce0f58f60c48c1423d8ceb595a228a10b4344/package.json#L33) | `"main": "index.js"`<br>`module.exports = {};`<br>`"stdlib": "cli/bin.js"` | [unknown 사유: 후보 충돌] 애매할 때(후보 둘 이상 → unknown). package.json main은 빈 모듈 index.js, 실제 실행되는 CLI는 bin의 cli/bin.js. 가이드가 보는 main과 실제 실행 파일이 달라 하나로 확정하지 않음. | Medium |
| port | `unknown` | [cli/commands/http.js:56](https://github.com/acode/cli/blob/88dce0f58f60c48c1423d8ceb595a228a10b4344/cli/commands/http.js#L56)<br>[cli/local_http.js:69](https://github.com/acode/cli/blob/88dce0f58f60c48c1423d8ceb595a228a10b4344/cli/local_http.js#L69) | `\|\| 8170`<br>`gateway.listen(PORT);` | [unknown 사유: 근거 없음] 판단 규칙 1. 저장소 자체의 실행(CLI)은 서버를 열지 않음. 8170은 `lib http` 하위 명령이 사용자 프로젝트용 로컬 개발 게이트웨이를 열 때의 기본값. | Medium |
| needs.db_engine | `unknown` | 해당 줄 없음 | — | [unknown 사유: 근거 없음] 판단 규칙 5. DB 드라이버 의존성·연결 코드 없음. | High |

[항목별 상세 기록]

- 고정 Commit 근거 URL:
  - https://github.com/acode/cli/blob/88dce0f58f60c48c1423d8ceb595a228a10b4344/package.json#L4
  - https://github.com/acode/cli/blob/88dce0f58f60c48c1423d8ceb595a228a10b4344/cli/bin.js#L8
  - https://github.com/acode/cli/blob/88dce0f58f60c48c1423d8ceb595a228a10b4344/package.json#L10
  - https://github.com/acode/cli/blob/88dce0f58f60c48c1423d8ceb595a228a10b4344/cli/bin.js#L1
  - https://github.com/acode/cli/blob/88dce0f58f60c48c1423d8ceb595a228a10b4344/package.json#L41
  - https://github.com/acode/cli/blob/88dce0f58f60c48c1423d8ceb595a228a10b4344/package.json#L5
  - https://github.com/acode/cli/blob/88dce0f58f60c48c1423d8ceb595a228a10b4344/index.js#L1
  - https://github.com/acode/cli/blob/88dce0f58f60c48c1423d8ceb595a228a10b4344/package.json#L33
  - https://github.com/acode/cli/blob/88dce0f58f60c48c1423d8ceb595a228a10b4344/cli/commands/http.js#L56
  - https://github.com/acode/cli/blob/88dce0f58f60c48c1423d8ceb595a228a10b4344/cli/local_http.js#L69
- 복수 후보 및 충돌 근거:
  - kind: `lib http` 하위 명령이 사용자 프로젝트를 위한 로컬 게이트웨이 서버를 엶(cli/local_http.js:69). 이를 웹 신호로 보면 다른 판단 가능. 템플릿의 module.exports 함수(cli/templates/functionscript/functions/__main__.js:6)는 생성용 템플릿
  - entry: 후보: index.js(main) / cli/bin.js(bin)
  - port: 후보: 8170(하위 명령 로컬 서버). '저장소 앱이 아니라 보조 기능이 여는 서버는 포트로 세지 않는다'는 기준을 적용했다. 이 기준은 가이드에 없는 작성자 기준이며 사용자 확인 후 명시함(port 판단 순서 5단계)
- unknown 처리 사유:
  - kind: 근거 없음 — Autocode용 CLI 도구. 가이드의 웹 신호(Flask(·express() 등)·함수 신호(lambda_handler·exports.handler·functions:)·HTML 전용 구조 모두 해당 없음.
  - framework: 근거 없음 — flask·django·fastapi·express 의존성·import 없음(functionscript 등).
  - entry: 후보 충돌 — package.json main은 빈 모듈 index.js, 실제 실행되는 CLI는 bin의 cli/bin.js. 가이드가 보는 main과 실제 실행 파일이 달라 하나로 확정하지 않음.
  - port: 근거 없음 — 저장소 자체의 실행(CLI)은 서버를 열지 않음. 8170은 `lib http` 하위 명령이 사용자 프로젝트용 로컬 개발 게이트웨이를 열 때의 기본값.
  - needs.db_engine: 근거 없음 — DB 드라이버 의존성·연결 코드 없음. (확인 범위: package.json, 전체 코드 DB 드라이버 검색)
- 접근 실패 파일: 없음
- 추가 확인 필요 사항:
  - kind (`unknown`, Medium)
  - entry (`unknown`, Medium)
  - port (`unknown`, Medium)

### 10-node-other-zero-star

- 저장소: financedistrict-platform/fd-agent-wallet-cli
- 고정 Commit: `3246579131789cb7acc617878029dae7554027e3` (체크아웃 HEAD `3246579131789cb7acc617878029dae7554027e3`)
- 조사 URL: https://github.com/financedistrict-platform/fd-agent-wallet-cli/tree/3246579131789cb7acc617878029dae7554027e3
- 조사 상태: 조사 완료
- 확인한 주요 파일: package.json, bin/fdx.js, bin/commands/*, src/index.js, src/*.js, .env.example

| 판단 항목 | 판단값 | 근거 파일:줄번호 | 코드 원문 | 적용 규칙 및 판단 이유 | 확신도 |
|---|---|---|---|---|---|
| kind | `unknown` | [package.json:4](https://github.com/financedistrict-platform/fd-agent-wallet-cli/blob/3246579131789cb7acc617878029dae7554027e3/package.json#L4)<br>[bin/fdx.js:12](https://github.com/financedistrict-platform/fd-agent-wallet-cli/blob/3246579131789cb7acc617878029dae7554027e3/bin/fdx.js#L12) | `"description": "Agent wallet CLI`<br>`const program = new Command();` | [unknown 사유: 근거 없음] 칸별 확인 방법(허용 값 해당 없음 → unknown). 원격 MCP 서버를 호출하는 CLI 클라이언트. 서버 생성·listen 코드, 함수 핸들러, HTML 모두 없음. | Medium |
| runtime | `node` | [package.json:57](https://github.com/financedistrict-platform/fd-agent-wallet-cli/blob/3246579131789cb7acc617878029dae7554027e3/package.json#L57)<br>[bin/fdx.js:1](https://github.com/financedistrict-platform/fd-agent-wallet-cli/blob/3246579131789cb7acc617878029dae7554027e3/bin/fdx.js#L1) | `"node": ">=18.0.0"`<br>`#!/usr/bin/env node` | 칸별 확인 방법, 판단 규칙 3. package.json + JS 실행 코드. | High |
| framework | `unknown` | [package.json:44](https://github.com/financedistrict-platform/fd-agent-wallet-cli/blob/3246579131789cb7acc617878029dae7554027e3/package.json#L44) | `"commander": "^14.0.3"` | [unknown 사유: 근거 없음] 칸별 확인 방법. 네 가지 프레임워크 의존성·import 없음(commander, MCP SDK). | High |
| entry | `unknown` | [package.json:5](https://github.com/financedistrict-platform/fd-agent-wallet-cli/blob/3246579131789cb7acc617878029dae7554027e3/package.json#L5)<br>[package.json:13](https://github.com/financedistrict-platform/fd-agent-wallet-cli/blob/3246579131789cb7acc617878029dae7554027e3/package.json#L13) | `"main": "src/index.js"`<br>`"fdx": "bin/fdx.js"` | [unknown 사유: 후보 충돌] 애매할 때(후보 둘 이상 → unknown). main(src/index.js)은 라이브러리 export만 하는 모듈(src/index.js:8 module.exports), 실제 실행되는 CLI는 bin의 bin/fdx.js. | Medium |
| port | `unknown` | 해당 줄 없음 | — | [unknown 사유: 근거 없음] 판단 규칙 1. 서버를 여는 코드·실행 명령 없음(listen·createServer 검색 결과 없음). | High |
| needs.db_engine | `unknown` | 해당 줄 없음 | — | [unknown 사유: 근거 없음] 판단 규칙 5. DB 드라이버 없음(토큰은 파일 저장소 사용). | High |

[항목별 상세 기록]

- 고정 Commit 근거 URL:
  - https://github.com/financedistrict-platform/fd-agent-wallet-cli/blob/3246579131789cb7acc617878029dae7554027e3/package.json#L4
  - https://github.com/financedistrict-platform/fd-agent-wallet-cli/blob/3246579131789cb7acc617878029dae7554027e3/bin/fdx.js#L12
  - https://github.com/financedistrict-platform/fd-agent-wallet-cli/blob/3246579131789cb7acc617878029dae7554027e3/package.json#L57
  - https://github.com/financedistrict-platform/fd-agent-wallet-cli/blob/3246579131789cb7acc617878029dae7554027e3/bin/fdx.js#L1
  - https://github.com/financedistrict-platform/fd-agent-wallet-cli/blob/3246579131789cb7acc617878029dae7554027e3/package.json#L44
  - https://github.com/financedistrict-platform/fd-agent-wallet-cli/blob/3246579131789cb7acc617878029dae7554027e3/package.json#L5
  - https://github.com/financedistrict-platform/fd-agent-wallet-cli/blob/3246579131789cb7acc617878029dae7554027e3/package.json#L13
- 복수 후보 및 충돌 근거:
  - entry: 후보: src/index.js(main) / bin/fdx.js(bin)
- unknown 처리 사유:
  - kind: 근거 없음 — 원격 MCP 서버를 호출하는 CLI 클라이언트. 서버 생성·listen 코드, 함수 핸들러, HTML 모두 없음.
  - framework: 근거 없음 — 네 가지 프레임워크 의존성·import 없음(commander, MCP SDK).
  - entry: 후보 충돌 — main(src/index.js)은 라이브러리 export만 하는 모듈(src/index.js:8 module.exports), 실제 실행되는 CLI는 bin의 bin/fdx.js.
  - port: 근거 없음 — 서버를 여는 코드·실행 명령 없음(listen·createServer 검색 결과 없음). (확인 범위: bin/, src/ 전체 listen(|createServer|port 검색)
  - needs.db_engine: 근거 없음 — DB 드라이버 없음(토큰은 파일 저장소 사용). (확인 범위: package.json, 전체 코드 DB 드라이버 검색)
- 접근 실패 파일: 없음
- 추가 확인 필요 사항:
  - kind (`unknown`, Medium)
  - entry (`unknown`, Medium)

### 11-python-lambda-top-star

- 저장소: anjishnu/ask-alexa-pykit
- 고정 Commit: `a47c278ca7a60532bbe1a9b789f6c37e609fea8b` (체크아웃 HEAD `a47c278ca7a60532bbe1a9b789f6c37e609fea8b`)
- 조사 URL: https://github.com/anjishnu/ask-alexa-pykit/tree/a47c278ca7a60532bbe1a9b789f6c37e609fea8b
- 조사 상태: 조사 완료
- 확인한 주요 파일: lambda_function.py, examples/*/lambda_function.py, setup.py, setup.cfg, ask/*

| 판단 항목 | 판단값 | 근거 파일:줄번호 | 코드 원문 | 적용 규칙 및 판단 이유 | 확신도 |
|---|---|---|---|---|---|
| kind | `unknown` | [lambda_function.py:9](https://github.com/anjishnu/ask-alexa-pykit/blob/a47c278ca7a60532bbe1a9b789f6c37e609fea8b/lambda_function.py#L9)<br>[lambda_function.py:96](https://github.com/anjishnu/ask-alexa-pykit/blob/a47c278ca7a60532bbe1a9b789f6c37e609fea8b/lambda_function.py#L96) | `def lambda_handler(request_obj, context=None):`<br>`server = flask.Flask(__name__)` | [unknown 사유: 규칙 적용] 판단 규칙 4(웹 신호와 함수 신호 공존 → kind·entry unknown). 함수 신호(lambda_handler)와 웹 신호(Flask( — --serve 로컬 모드)가 같은 파일에 함께 있음. | High |
| runtime | `python` | [setup.py:1](https://github.com/anjishnu/ask-alexa-pykit/blob/a47c278ca7a60532bbe1a9b789f6c37e609fea8b/setup.py#L1) | `from distutils.core import setup` | 칸별 확인 방법(코드 확장자·의존성 파일), 판단 규칙 3. setup.py와 .py 코드. | High |
| framework | `flask` | [lambda_function.py:95](https://github.com/anjishnu/ask-alexa-pykit/blob/a47c278ca7a60532bbe1a9b789f6c37e609fea8b/lambda_function.py#L95) | `import flask` | 칸별 확인 방법(코드의 import), 판단 규칙 3. 코드에서 flask를 import해 서버를 만듦. | Medium |
| entry | `unknown` | [lambda_function.py:9](https://github.com/anjishnu/ask-alexa-pykit/blob/a47c278ca7a60532bbe1a9b789f6c37e609fea8b/lambda_function.py#L9) | `def lambda_handler(` | [unknown 사유: 규칙 적용] 판단 규칙 4. 웹·함수 신호 공존으로 규칙상 unknown. | High |
| port | `unknown` | [lambda_function.py:101](https://github.com/anjishnu/ask-alexa-pykit/blob/a47c278ca7a60532bbe1a9b789f6c37e609fea8b/lambda_function.py#L101) | `server.run()` | [unknown 사유: 근거 없음] 판단 규칙 1·2. 로컬 Flask server.run()에 포트 인자 없음. 기본값 추측 안 함. | High |
| needs.db_engine | `unknown` | 해당 줄 없음 | — | [unknown 사유: 근거 없음] 판단 규칙 5. DB 드라이버·연결 코드 없음. | High |

[항목별 상세 기록]

- 고정 Commit 근거 URL:
  - https://github.com/anjishnu/ask-alexa-pykit/blob/a47c278ca7a60532bbe1a9b789f6c37e609fea8b/lambda_function.py#L9
  - https://github.com/anjishnu/ask-alexa-pykit/blob/a47c278ca7a60532bbe1a9b789f6c37e609fea8b/lambda_function.py#L96
  - https://github.com/anjishnu/ask-alexa-pykit/blob/a47c278ca7a60532bbe1a9b789f6c37e609fea8b/setup.py#L1
  - https://github.com/anjishnu/ask-alexa-pykit/blob/a47c278ca7a60532bbe1a9b789f6c37e609fea8b/lambda_function.py#L95
  - https://github.com/anjishnu/ask-alexa-pykit/blob/a47c278ca7a60532bbe1a9b789f6c37e609fea8b/lambda_function.py#L101
- 복수 후보 및 충돌 근거:
  - kind: Flask는 `--serve` 옵션의 로컬 실행용(lambda_function.py:83-101). 주 용도는 Lambda이나 규칙 4를 그대로 적용
  - framework: setup.py에 install_requires가 없어 의존성 파일 근거는 없음. 로컬 테스트 모드에서만 쓰여 Medium. unknown 판단도 가능
  - entry: 후보: lambda_function.py(루트), examples/*/lambda_function.py(예제 3개)
- unknown 처리 사유:
  - kind: 규칙 적용 — 함수 신호(lambda_handler)와 웹 신호(Flask( — --serve 로컬 모드)가 같은 파일에 함께 있음.
  - entry: 규칙 적용 — 웹·함수 신호 공존으로 규칙상 unknown.
  - port: 근거 없음 — 로컬 Flask server.run()에 포트 인자 없음. 기본값 추측 안 함. (확인 범위: 저장소 전체 port|PORT 검색)
  - needs.db_engine: 근거 없음 — DB 드라이버·연결 코드 없음. (확인 범위: setup.py, 전체 코드 DB 드라이버 검색)
- 접근 실패 파일: 없음
- 추가 확인 필요 사항:
  - framework (`flask`, Medium)

### 12-python-lambda-zero-star

- 저장소: Jashanpreet2408/aws-cloudwatch-alert-parser
- 고정 Commit: `456cfbce3791ba9aea44e2451b583a637181ca83` (체크아웃 HEAD `456cfbce3791ba9aea44e2451b583a637181ca83`)
- 조사 URL: https://github.com/Jashanpreet2408/aws-cloudwatch-alert-parser/tree/456cfbce3791ba9aea44e2451b583a637181ca83
- 조사 상태: 조사 완료
- 확인한 주요 파일: lambda_handler.py, tests/test_lambda_handler.py, pytest.ini, .github/workflows/ci.yml, samples/*

| 판단 항목 | 판단값 | 근거 파일:줄번호 | 코드 원문 | 적용 규칙 및 판단 이유 | 확신도 |
|---|---|---|---|---|---|
| kind | `function` | [lambda_handler.py:40](https://github.com/Jashanpreet2408/aws-cloudwatch-alert-parser/blob/456cfbce3791ba9aea44e2451b583a637181ca83/lambda_handler.py#L40) | `def lambda_handler(event: Dict[str, Any], context: Any = None)` | 칸별 확인 방법(kind: `lambda_handler`). Lambda 핸들러만 존재, 웹 신호 없음. | High |
| runtime | `python` | [lambda_handler.py:2](https://github.com/Jashanpreet2408/aws-cloudwatch-alert-parser/blob/456cfbce3791ba9aea44e2451b583a637181ca83/lambda_handler.py#L2) | `import json` | 칸별 확인 방법(코드 확장자). 의존성 파일은 없으나 실행 코드가 .py뿐(표준 라이브러리만 사용). | High |
| framework | `unknown` | 해당 줄 없음 | — | [unknown 사유: 근거 없음] 칸별 확인 방법. 외부 프레임워크 import 없음(json, uuid, datetime, typing만). | High |
| entry | `lambda_handler.py` | [lambda_handler.py:40](https://github.com/Jashanpreet2408/aws-cloudwatch-alert-parser/blob/456cfbce3791ba9aea44e2451b583a637181ca83/lambda_handler.py#L40) | `def lambda_handler(` | 칸별 확인 방법(실행되는 핸들러 파일). 유일한 실행 코드 파일이자 핸들러 정의 파일. serverless.yml 등 설정은 없음. | High |
| port | `unknown` | 해당 줄 없음 | — | [unknown 사유: 근거 없음] 판단 규칙 1. 함수형 코드로 서버를 열지 않음. | High |
| needs.db_engine | `unknown` | 해당 줄 없음 | — | [unknown 사유: 근거 없음] 판단 규칙 5. DB 관련 코드·의존성 없음. | High |

[항목별 상세 기록]

- 고정 Commit 근거 URL:
  - https://github.com/Jashanpreet2408/aws-cloudwatch-alert-parser/blob/456cfbce3791ba9aea44e2451b583a637181ca83/lambda_handler.py#L40
  - https://github.com/Jashanpreet2408/aws-cloudwatch-alert-parser/blob/456cfbce3791ba9aea44e2451b583a637181ca83/lambda_handler.py#L2
- 복수 후보 및 충돌 근거:
  - runtime: 의존성 파일 없음(CI도 pytest만 설치, ci.yml:24)
- unknown 처리 사유:
  - framework: 근거 없음 — 외부 프레임워크 import 없음(json, uuid, datetime, typing만). (확인 범위: lambda_handler.py import 문(2-5행))
  - port: 근거 없음 — 함수형 코드로 서버를 열지 않음. (확인 범위: 전체 파일)
  - needs.db_engine: 근거 없음 — DB 관련 코드·의존성 없음. (확인 범위: 전체 파일)
- 접근 실패 파일: 없음
- 추가 확인 필요 사항:
  - 없음

### 13-node-lambda-top-star

- 저장소: jeremydaly/lambda-warmer
- 고정 Commit: `2b247a007aea8397fd4007e69e7bada943257dbe` (체크아웃 HEAD `2b247a007aea8397fd4007e69e7bada943257dbe`)
- 조사 URL: https://github.com/jeremydaly/lambda-warmer/tree/2b247a007aea8397fd4007e69e7bada943257dbe
- 조사 상태: 조사 완료
- 확인한 주요 파일: package.json, index.js, lib/lambda-service.js, types/index.d.ts

| 판단 항목 | 판단값 | 근거 파일:줄번호 | 코드 원문 | 적용 규칙 및 판단 이유 | 확신도 |
|---|---|---|---|---|---|
| kind | `unknown` | [index.js:122](https://github.com/jeremydaly/lambda-warmer/blob/2b247a007aea8397fd4007e69e7bada943257dbe/index.js#L122)<br>[package.json:4](https://github.com/jeremydaly/lambda-warmer/blob/2b247a007aea8397fd4007e69e7bada943257dbe/package.json#L4) | `module.exports = (event, cfg = {}, context) =>`<br>`"description": "Keep your Lambda functions warm"` | [unknown 사유: 근거 없음] 칸별 확인 방법(함수 신호: lambda_handler·exports.handler·functions:). Lambda 함수 안에서 호출하는 npm 라이브러리. exports.handler·serverless 설정 같은 배포 단위 핸들러가 없고 웹 신호도 없음. | Medium |
| runtime | `node` | [package.json:5](https://github.com/jeremydaly/lambda-warmer/blob/2b247a007aea8397fd4007e69e7bada943257dbe/package.json#L5) | `"main": "index.js"` | 칸별 확인 방법, 판단 규칙 3. package.json + JS 코드. | High |
| framework | `unknown` | 해당 줄 없음 | — | [unknown 사유: 근거 없음] 칸별 확인 방법. dependencies 없음(devDependencies만), 네 가지 프레임워크 import 없음. | High |
| entry | `index.js` | [package.json:5](https://github.com/jeremydaly/lambda-warmer/blob/2b247a007aea8397fd4007e69e7bada943257dbe/package.json#L5) | `"main": "index.js"` | 칸별 확인 방법(package.json main). main이 가리키는 index.js가 존재하고 다른 후보(bin·start) 없음. | Medium |
| port | `unknown` | 해당 줄 없음 | — | [unknown 사유: 근거 없음] 판단 규칙 1. 서버를 여는 코드 없음. | High |
| needs.db_engine | `unknown` | 해당 줄 없음 | — | [unknown 사유: 근거 없음] 판단 규칙 5. DB 의존성 없음. | High |

[항목별 상세 기록]

- 고정 Commit 근거 URL:
  - https://github.com/jeremydaly/lambda-warmer/blob/2b247a007aea8397fd4007e69e7bada943257dbe/index.js#L122
  - https://github.com/jeremydaly/lambda-warmer/blob/2b247a007aea8397fd4007e69e7bada943257dbe/package.json#L4
  - https://github.com/jeremydaly/lambda-warmer/blob/2b247a007aea8397fd4007e69e7bada943257dbe/package.json#L5
- 복수 후보 및 충돌 근거:
  - kind: index.js:122의 (event, cfg, context) 서명을 함수 신호로 보면 function 가능 → 사용자 검토 필요
  - entry: 라이브러리의 main이라 '실행이 시작되는 파일'로 볼지 해석 여지 → Medium
- unknown 처리 사유:
  - kind: 근거 없음 — Lambda 함수 안에서 호출하는 npm 라이브러리. exports.handler·serverless 설정 같은 배포 단위 핸들러가 없고 웹 신호도 없음.
  - framework: 근거 없음 — dependencies 없음(devDependencies만), 네 가지 프레임워크 import 없음. (확인 범위: package.json, index.js, lib/lambda-service.js)
  - port: 근거 없음 — 서버를 여는 코드 없음. (확인 범위: index.js, lib/)
  - needs.db_engine: 근거 없음 — DB 의존성 없음. (확인 범위: package.json, 전체 코드)
- 접근 실패 파일: 없음
- 추가 확인 필요 사항:
  - kind (`unknown`, Medium)
  - entry (`index.js`, Medium)

### 14-node-lambda-zero-star

- 저장소: gilbertchiao/aws-rds-health-monitor
- 고정 Commit: `3aa72f2d09d41a3949da25d16fa81b3b29ba3138` (체크아웃 HEAD `3aa72f2d09d41a3949da25d16fa81b3b29ba3138`)
- 조사 URL: https://github.com/gilbertchiao/aws-rds-health-monitor/tree/3aa72f2d09d41a3949da25d16fa81b3b29ba3138
- 조사 상태: 조사 완료
- 확인한 주요 파일: package.json, index.js, tests/index.test.js, .github/workflows/ci.yml

| 판단 항목 | 판단값 | 근거 파일:줄번호 | 코드 원문 | 적용 규칙 및 판단 이유 | 확신도 |
|---|---|---|---|---|---|
| kind | `function` | [index.js:136](https://github.com/gilbertchiao/aws-rds-health-monitor/blob/3aa72f2d09d41a3949da25d16fa81b3b29ba3138/index.js#L136) | `exports.handler = async (_event, _context) =>` | 칸별 확인 방법(kind: `exports.handler`). Lambda 핸들러만 있고 웹 신호 없음. | High |
| runtime | `node` | [package.json:21](https://github.com/gilbertchiao/aws-rds-health-monitor/blob/3aa72f2d09d41a3949da25d16fa81b3b29ba3138/package.json#L21) | `"node": ">=24"` | 칸별 확인 방법. package.json + JS 실행 코드. | High |
| framework | `unknown` | [package.json:25](https://github.com/gilbertchiao/aws-rds-health-monitor/blob/3aa72f2d09d41a3949da25d16fa81b3b29ba3138/package.json#L25) | `"@aws-sdk/client-rds"` | [unknown 사유: 근거 없음] 칸별 확인 방법. 네 가지 프레임워크 없음(AWS SDK만). | High |
| entry | `index.js` | [package.json:5](https://github.com/gilbertchiao/aws-rds-health-monitor/blob/3aa72f2d09d41a3949da25d16fa81b3b29ba3138/package.json#L5)<br>[index.js:136](https://github.com/gilbertchiao/aws-rds-health-monitor/blob/3aa72f2d09d41a3949da25d16fa81b3b29ba3138/index.js#L136) | `"main": "index.js"`<br>`exports.handler` | 칸별 확인 방법. main과 핸들러 정의 파일이 일치. | High |
| port | `unknown` | 해당 줄 없음 | — | [unknown 사유: 근거 없음] 판단 규칙 1. 서버를 여는 코드 없음. | High |
| needs.db_engine | `unknown` | [index.js:4](https://github.com/gilbertchiao/aws-rds-health-monitor/blob/3aa72f2d09d41a3949da25d16fa81b3b29ba3138/index.js#L4) | `require('@aws-sdk/client-rds')` | [unknown 사유: 근거 없음] 판단 규칙 5(드라이버·의존성). RDS 관리 API(DescribeDBInstances) 클라이언트만 있고 DB 드라이버(pg·mysql2)는 없음. DB에 접속하지 않음. | High |

[항목별 상세 기록]

- 고정 Commit 근거 URL:
  - https://github.com/gilbertchiao/aws-rds-health-monitor/blob/3aa72f2d09d41a3949da25d16fa81b3b29ba3138/index.js#L136
  - https://github.com/gilbertchiao/aws-rds-health-monitor/blob/3aa72f2d09d41a3949da25d16fa81b3b29ba3138/package.json#L21
  - https://github.com/gilbertchiao/aws-rds-health-monitor/blob/3aa72f2d09d41a3949da25d16fa81b3b29ba3138/package.json#L25
  - https://github.com/gilbertchiao/aws-rds-health-monitor/blob/3aa72f2d09d41a3949da25d16fa81b3b29ba3138/package.json#L5
  - https://github.com/gilbertchiao/aws-rds-health-monitor/blob/3aa72f2d09d41a3949da25d16fa81b3b29ba3138/index.js#L4
- 복수 후보 및 충돌 근거:
  - needs.db_engine: tests/index.test.js:57,64의 Engine: 'mysql'·'postgres'는 모니터링 대상 RDS 응답의 목업 값
- unknown 처리 사유:
  - framework: 근거 없음 — 네 가지 프레임워크 없음(AWS SDK만).
  - port: 근거 없음 — 서버를 여는 코드 없음. (확인 범위: index.js)
  - needs.db_engine: 근거 없음 — RDS 관리 API(DescribeDBInstances) 클라이언트만 있고 DB 드라이버(pg·mysql2)는 없음. DB에 접속하지 않음.
- 접근 실패 파일: 없음
- 추가 확인 필요 사항:
  - 없음

### 15-serverless-top-star

- 저장소: msfidelis/serverless-architecture-boilerplate
- 고정 Commit: `96b924b1bbea676b78aedb0d7220c9b550dc256b` (체크아웃 HEAD `96b924b1bbea676b78aedb0d7220c9b550dc256b`)
- 조사 URL: https://github.com/msfidelis/serverless-architecture-boilerplate/tree/96b924b1bbea676b78aedb0d7220c9b550dc256b
- 조사 상태: 조사 완료
- 확인한 주요 파일: serverless.yml, serverless-dynamic.js, handlers/*.yml, modules/**/*.js, package.json, Dockerfile, docker-compose.yml, configs/*.yml

| 판단 항목 | 판단값 | 근거 파일:줄번호 | 코드 원문 | 적용 규칙 및 판단 이유 | 확신도 |
|---|---|---|---|---|---|
| kind | `function` | [serverless.yml:93](https://github.com/msfidelis/serverless-architecture-boilerplate/blob/96b924b1bbea676b78aedb0d7220c9b550dc256b/serverless.yml#L93)<br>[handlers/books-endpoints.yml:4](https://github.com/msfidelis/serverless-architecture-boilerplate/blob/96b924b1bbea676b78aedb0d7220c9b550dc256b/handlers/books-endpoints.yml#L4) | `functions: ${file(serverless-dynamic.js)}`<br>`handler: modules/books/endpoints/create.create` | 칸별 확인 방법(kind: `functions:`·handler). Serverless Framework 함수 정의. 웹 서버 생성 코드 없음. | High |
| runtime | `node` | [serverless.yml:5](https://github.com/msfidelis/serverless-architecture-boilerplate/blob/96b924b1bbea676b78aedb0d7220c9b550dc256b/serverless.yml#L5) | `runtime: nodejs12.x` | 칸별 확인 방법(serverless.yml runtime:). nodejs 런타임 지정. | High |
| framework | `unknown` | [package.json:22](https://github.com/msfidelis/serverless-architecture-boilerplate/blob/96b924b1bbea676b78aedb0d7220c9b550dc256b/package.json#L22) | `"bluebird"` | [unknown 사유: 근거 없음] 칸별 확인 방법. 네 가지 프레임워크 의존성·import 없음. | High |
| entry | `unknown` | [handlers/books-endpoints.yml:4](https://github.com/msfidelis/serverless-architecture-boilerplate/blob/96b924b1bbea676b78aedb0d7220c9b550dc256b/handlers/books-endpoints.yml#L4)<br>[handlers/books-workers.yml:3](https://github.com/msfidelis/serverless-architecture-boilerplate/blob/96b924b1bbea676b78aedb0d7220c9b550dc256b/handlers/books-workers.yml#L3)<br>[handlers/_not-found.yml:3](https://github.com/msfidelis/serverless-architecture-boilerplate/blob/96b924b1bbea676b78aedb0d7220c9b550dc256b/handlers/_not-found.yml#L3) | `modules/books/endpoints/create.create`<br>`modules/books/functions/worker/handler.worker`<br>`modules/redirects.notFound` | [unknown 사유: 후보 충돌] 애매할 때(후보 둘 이상 → unknown). handler:가 여러 파일(create·read·update·delete·worker/handler·redirects)을 가리켜 하나로 정할 수 없음. | Medium |
| port | `unknown` | [Dockerfile:13](https://github.com/msfidelis/serverless-architecture-boilerplate/blob/96b924b1bbea676b78aedb0d7220c9b550dc256b/Dockerfile#L13)<br>[package.json:8](https://github.com/msfidelis/serverless-architecture-boilerplate/blob/96b924b1bbea676b78aedb0d7220c9b550dc256b/package.json#L8) | `EXPOSE 3000`<br>`serverless offline start --stage local` | [unknown 사유: 규칙 적용] 판단 규칙 1(EXPOSE만 → unknown), 판단 규칙 2(기본 포트 추측 금지). EXPOSE 3000만 있고 실행 명령(serverless offline start)에는 포트 값 없음. | High |
| needs.db_engine | `unknown` | [serverless.yml:26](https://github.com/msfidelis/serverless-architecture-boilerplate/blob/96b924b1bbea676b78aedb0d7220c9b550dc256b/serverless.yml#L26) | `dynamodb:DescribeTable` | [unknown 사유: 근거 없음] 판단 규칙 5. DynamoDB만 사용, postgres·mysql 근거 없음. | High |

[항목별 상세 기록]

- 고정 Commit 근거 URL:
  - https://github.com/msfidelis/serverless-architecture-boilerplate/blob/96b924b1bbea676b78aedb0d7220c9b550dc256b/serverless.yml#L93
  - https://github.com/msfidelis/serverless-architecture-boilerplate/blob/96b924b1bbea676b78aedb0d7220c9b550dc256b/handlers/books-endpoints.yml#L4
  - https://github.com/msfidelis/serverless-architecture-boilerplate/blob/96b924b1bbea676b78aedb0d7220c9b550dc256b/serverless.yml#L5
  - https://github.com/msfidelis/serverless-architecture-boilerplate/blob/96b924b1bbea676b78aedb0d7220c9b550dc256b/package.json#L22
  - https://github.com/msfidelis/serverless-architecture-boilerplate/blob/96b924b1bbea676b78aedb0d7220c9b550dc256b/handlers/books-workers.yml#L3
  - https://github.com/msfidelis/serverless-architecture-boilerplate/blob/96b924b1bbea676b78aedb0d7220c9b550dc256b/handlers/_not-found.yml#L3
  - https://github.com/msfidelis/serverless-architecture-boilerplate/blob/96b924b1bbea676b78aedb0d7220c9b550dc256b/Dockerfile#L13
  - https://github.com/msfidelis/serverless-architecture-boilerplate/blob/96b924b1bbea676b78aedb0d7220c9b550dc256b/package.json#L8
  - https://github.com/msfidelis/serverless-architecture-boilerplate/blob/96b924b1bbea676b78aedb0d7220c9b550dc256b/serverless.yml#L26
- 복수 후보 및 충돌 근거:
  - entry: 후보: modules/books/endpoints/{create,read,update,delete}.js, modules/books/functions/worker/handler.js, modules/redirects.js. package.json main(index.js)은 파일이 없음
  - port: docker-compose.yml:22 '3000:3000'은 포트 매핑이며 서버를 여는 명령이 아님. serverless.yml:80 port: 8000은 DynamoDB Local 포트
- unknown 처리 사유:
  - framework: 근거 없음 — 네 가지 프레임워크 의존성·import 없음.
  - entry: 후보 충돌 — handler:가 여러 파일(create·read·update·delete·worker/handler·redirects)을 가리켜 하나로 정할 수 없음.
  - port: 규칙 적용 — EXPOSE 3000만 있고 실행 명령(serverless offline start)에는 포트 값 없음.
  - needs.db_engine: 근거 없음 — DynamoDB만 사용, postgres·mysql 근거 없음.
- 접근 실패 파일: 없음
- 추가 확인 필요 사항:
  - entry (`unknown`, Medium)

### 16-serverless-zero-star

- 저장소: Stilpz/aws-lambda-crud-nodejs
- 고정 Commit: `bb50ee23571136f28505690c2a9885e0557677ed` (체크아웃 HEAD `bb50ee23571136f28505690c2a9885e0557677ed`)
- 조사 URL: https://github.com/Stilpz/aws-lambda-crud-nodejs/tree/bb50ee23571136f28505690c2a9885e0557677ed
- 조사 상태: 조사 완료
- 확인한 주요 파일: serverless.yml, functions/*.yml, src/handlers/*.js, package.json, resources/*.yml, scripts/pkce-login.mjs

| 판단 항목 | 판단값 | 근거 파일:줄번호 | 코드 원문 | 적용 규칙 및 판단 이유 | 확신도 |
|---|---|---|---|---|---|
| kind | `function` | [serverless.yml:137](https://github.com/Stilpz/aws-lambda-crud-nodejs/blob/bb50ee23571136f28505690c2a9885e0557677ed/serverless.yml#L137)<br>[functions/hello.yml:2](https://github.com/Stilpz/aws-lambda-crud-nodejs/blob/bb50ee23571136f28505690c2a9885e0557677ed/functions/hello.yml#L2) | `functions:`<br>`handler: src/handlers/hello.hello` | 칸별 확인 방법(kind: `functions:`·handler). Serverless 함수 7개 정의, 앱 웹 서버 코드 없음. | High |
| runtime | `node` | [serverless.yml:84](https://github.com/Stilpz/aws-lambda-crud-nodejs/blob/bb50ee23571136f28505690c2a9885e0557677ed/serverless.yml#L84) | `runtime: nodejs24.x` | 칸별 확인 방법. nodejs 런타임 지정. | High |
| framework | `unknown` | [package.json:16](https://github.com/Stilpz/aws-lambda-crud-nodejs/blob/bb50ee23571136f28505690c2a9885e0557677ed/package.json#L16) | `"@middy/core"` | [unknown 사유: 근거 없음] 칸별 확인 방법(네 가지 외 → unknown). middy(Lambda 미들웨어)는 허용 값 밖. | High |
| entry | `unknown` | [functions/createTask.yml:2](https://github.com/Stilpz/aws-lambda-crud-nodejs/blob/bb50ee23571136f28505690c2a9885e0557677ed/functions/createTask.yml#L2)<br>[functions/hello.yml:2](https://github.com/Stilpz/aws-lambda-crud-nodejs/blob/bb50ee23571136f28505690c2a9885e0557677ed/functions/hello.yml#L2) | `handler: src/handlers/addTask.addTask`<br>`handler: src/handlers/hello.hello` | [unknown 사유: 후보 충돌] 애매할 때(후보 둘 이상 → unknown). handler 7개가 서로 다른 파일을 가리킴. | Medium |
| port | `unknown` | 해당 줄 없음 | — | [unknown 사유: 근거 없음] 판단 규칙 1. 앱 서버를 여는 코드·명령 없음. | High |
| needs.db_engine | `unknown` | [package.json:14](https://github.com/Stilpz/aws-lambda-crud-nodejs/blob/bb50ee23571136f28505690c2a9885e0557677ed/package.json#L14) | `"@aws-sdk/client-dynamodb"` | [unknown 사유: 근거 없음] 판단 규칙 5. DynamoDB만 사용. | High |

[항목별 상세 기록]

- 고정 Commit 근거 URL:
  - https://github.com/Stilpz/aws-lambda-crud-nodejs/blob/bb50ee23571136f28505690c2a9885e0557677ed/serverless.yml#L137
  - https://github.com/Stilpz/aws-lambda-crud-nodejs/blob/bb50ee23571136f28505690c2a9885e0557677ed/functions/hello.yml#L2
  - https://github.com/Stilpz/aws-lambda-crud-nodejs/blob/bb50ee23571136f28505690c2a9885e0557677ed/serverless.yml#L84
  - https://github.com/Stilpz/aws-lambda-crud-nodejs/blob/bb50ee23571136f28505690c2a9885e0557677ed/package.json#L16
  - https://github.com/Stilpz/aws-lambda-crud-nodejs/blob/bb50ee23571136f28505690c2a9885e0557677ed/functions/createTask.yml#L2
  - https://github.com/Stilpz/aws-lambda-crud-nodejs/blob/bb50ee23571136f28505690c2a9885e0557677ed/package.json#L14
- 복수 후보 및 충돌 근거:
  - kind: scripts/pkce-login.mjs:40 createServer는 수동 로그인 점검용 보조 스크립트의 임시 콜백 서버(앱 서버 아님)
  - entry: 후보: src/handlers/{hello,addTask,getTasks,getTask,updateTask,patchTask,deleteTask}.js
  - port: scripts/pkce-login.mjs:61 server.listen은 REDIRECT_URI에서 읽은 포트의 임시 콜백 서버
- unknown 처리 사유:
  - framework: 근거 없음 — middy(Lambda 미들웨어)는 허용 값 밖.
  - entry: 후보 충돌 — handler 7개가 서로 다른 파일을 가리킴.
  - port: 근거 없음 — 앱 서버를 여는 코드·명령 없음. (확인 범위: serverless.yml, package.json scripts, src/, scripts/)
  - needs.db_engine: 근거 없음 — DynamoDB만 사용.
- 접근 실패 파일: 없음
- 추가 확인 필요 사항:
  - entry (`unknown`, Medium)

### 17-static-site-top-star

- 저장소: MarketingPipeline/Simply-Docs
- 고정 Commit: `b50d2a8bf2528af6fa8aaf891d8668348d38f477` (체크아웃 HEAD `b50d2a8bf2528af6fa8aaf891d8668348d38f477`)
- 조사 URL: https://github.com/MarketingPipeline/Simply-Docs/tree/b50d2a8bf2528af6fa8aaf891d8668348d38f477
- 조사 상태: 조사 완료
- 확인한 주요 파일: index.html, pages/*.html, assets/style.css (저장소 전체 8개 파일)

| 판단 항목 | 판단값 | 근거 파일:줄번호 | 코드 원문 | 적용 규칙 및 판단 이유 | 확신도 |
|---|---|---|---|---|---|
| kind | `static_site` | [index.html:10](https://github.com/MarketingPipeline/Simply-Docs/blob/b50d2a8bf2528af6fa8aaf891d8668348d38f477/index.html#L10)<br>[index.html:29](https://github.com/MarketingPipeline/Simply-Docs/blob/b50d2a8bf2528af6fa8aaf891d8668348d38f477/index.html#L29) | `<link rel="stylesheet" href="./assets/style.css">`<br>`prism.min.js` | 칸별 확인 방법(HTML만 있는지). HTML·CSS와 CDN 스크립트만 존재. 서버 코드·의존성 파일·함수 핸들러 없음. | High |
| runtime | `unknown` | 해당 줄 없음 | — | [unknown 사유: 규칙 적용] 판단 규칙 6(정적 사이트 관례: runtime·framework·entry·port·db_engine 모두 unknown). 정적 사이트 관례. | High |
| framework | `unknown` | 해당 줄 없음 | — | [unknown 사유: 규칙 적용] 판단 규칙 6(정적 사이트 관례: runtime·framework·entry·port·db_engine 모두 unknown). 정적 사이트 관례. | High |
| entry | `unknown` | 해당 줄 없음 | — | [unknown 사유: 규칙 적용] 판단 규칙 6(정적 사이트 관례: runtime·framework·entry·port·db_engine 모두 unknown). 정적 사이트 관례(index.html은 코드 진입 파일로 쓰지 않음). | High |
| port | `unknown` | 해당 줄 없음 | — | [unknown 사유: 규칙 적용] 판단 규칙 6(정적 사이트 관례: runtime·framework·entry·port·db_engine 모두 unknown). 정적 사이트 관례, 서버 실행 명령 없음. | High |
| needs.db_engine | `unknown` | 해당 줄 없음 | — | [unknown 사유: 규칙 적용] 판단 규칙 6(정적 사이트 관례: runtime·framework·entry·port·db_engine 모두 unknown). 정적 사이트 관례, DB 근거 없음. | High |

[항목별 상세 기록]

- 고정 Commit 근거 URL:
  - https://github.com/MarketingPipeline/Simply-Docs/blob/b50d2a8bf2528af6fa8aaf891d8668348d38f477/index.html#L10
  - https://github.com/MarketingPipeline/Simply-Docs/blob/b50d2a8bf2528af6fa8aaf891d8668348d38f477/index.html#L29
- 복수 후보 및 충돌 근거:
  - 없음
- unknown 처리 사유:
  - runtime: 규칙 적용 — 정적 사이트 관례. (확인 범위: 저장소 전체(의존성 파일 없음))
  - framework: 규칙 적용 — 정적 사이트 관례. (확인 범위: 저장소 전체)
  - entry: 규칙 적용 — 정적 사이트 관례(index.html은 코드 진입 파일로 쓰지 않음). (확인 범위: 저장소 전체)
  - port: 규칙 적용 — 정적 사이트 관례, 서버 실행 명령 없음. (확인 범위: 저장소 전체)
  - needs.db_engine: 규칙 적용 — 정적 사이트 관례, DB 근거 없음. (확인 범위: 저장소 전체)
- 접근 실패 파일: 없음
- 추가 확인 필요 사항:
  - 없음

### 18-static-site-zero-star

- 저장소: TomasHutnan/drill
- 고정 Commit: `0746ae2e9c159506517bdb277a5e1fe7db4cba13` (체크아웃 HEAD `0746ae2e9c159506517bdb277a5e1fe7db4cba13`)
- 조사 URL: https://github.com/TomasHutnan/drill/tree/0746ae2e9c159506517bdb277a5e1fe7db4cba13
- 조사 상태: 조사 완료
- 확인한 주요 파일: index.html, js/*.js, js/views/*.js, mise.toml, CNAME, .nojekyll, scripts/check-sources.js, tests/*.test.js

| 판단 항목 | 판단값 | 근거 파일:줄번호 | 코드 원문 | 적용 규칙 및 판단 이유 | 확신도 |
|---|---|---|---|---|---|
| kind | `static_site` | [index.html:17](https://github.com/TomasHutnan/drill/blob/0746ae2e9c159506517bdb277a5e1fe7db4cba13/index.html#L17)<br>[CNAME:1](https://github.com/TomasHutnan/drill/blob/0746ae2e9c159506517bdb277a5e1fe7db4cba13/CNAME#L1) | `<script type="module" src="js/app.js"></script>`<br>`drill.hutnan.dev` | 칸별 확인 방법(HTML만 있는지). index.html + 브라우저 ES 모듈(js/)로 동작하는 정적 사이트(.nojekyll·CNAME: GitHub Pages 배포 형태). 서버 코드·함수 핸들러·package.json 없음. | High |
| runtime | `unknown` | 해당 줄 없음 | — | [unknown 사유: 규칙 적용] 판단 규칙 6(정적 사이트 관례: runtime·framework·entry·port·db_engine 모두 unknown). 정적 사이트 관례. | High |
| framework | `unknown` | 해당 줄 없음 | — | [unknown 사유: 규칙 적용] 판단 규칙 6(정적 사이트 관례: runtime·framework·entry·port·db_engine 모두 unknown). 정적 사이트 관례, 프레임워크 없음. | High |
| entry | `unknown` | 해당 줄 없음 | — | [unknown 사유: 규칙 적용] 판단 규칙 6(정적 사이트 관례: runtime·framework·entry·port·db_engine 모두 unknown). 정적 사이트 관례. | High |
| port | `unknown` | [mise.toml:6](https://github.com/TomasHutnan/drill/blob/0746ae2e9c159506517bdb277a5e1fe7db4cba13/mise.toml#L6) | `run = "npx --yes serve@14 --listen 3000 ."` | [unknown 사유: 규칙 적용] 판단 규칙 6(정적 사이트 관례: runtime·framework·entry·port·db_engine 모두 unknown). 정적 사이트 관례를 적용해 unknown. | Medium |
| needs.db_engine | `unknown` | 해당 줄 없음 | — | [unknown 사유: 규칙 적용] 판단 규칙 6(정적 사이트 관례: runtime·framework·entry·port·db_engine 모두 unknown). 정적 사이트 관례, DB 근거 없음. | High |

[항목별 상세 기록]

- 고정 Commit 근거 URL:
  - https://github.com/TomasHutnan/drill/blob/0746ae2e9c159506517bdb277a5e1fe7db4cba13/index.html#L17
  - https://github.com/TomasHutnan/drill/blob/0746ae2e9c159506517bdb277a5e1fe7db4cba13/CNAME#L1
  - https://github.com/TomasHutnan/drill/blob/0746ae2e9c159506517bdb277a5e1fe7db4cba13/mise.toml#L6
- 복수 후보 및 충돌 근거:
  - runtime: mise.toml:2 node = "24"와 tests/·scripts/의 Node 스크립트는 개발·테스트 도구
  - entry: 참고: index.html이 js/app.js를 로드(index.html:17)
  - port: mise.toml의 개발 서버 명령에 --listen 3000이 있음(정적 파일 미리보기용). 관례와 규칙 1이 충돌할 수 있어 Medium·사용자 검토 필요
  - needs.db_engine: sets/pb007/exam/L07.txt의 MySQL 언급은 퀴즈 문항 텍스트
- unknown 처리 사유:
  - runtime: 규칙 적용 — 정적 사이트 관례. (확인 범위: 저장소 전체(package.json·requirements 없음))
  - framework: 규칙 적용 — 정적 사이트 관례, 프레임워크 없음. (확인 범위: 저장소 전체)
  - entry: 규칙 적용 — 정적 사이트 관례. (확인 범위: 저장소 전체)
  - port: 규칙 적용 — 정적 사이트 관례를 적용해 unknown.
  - needs.db_engine: 규칙 적용 — 정적 사이트 관례, DB 근거 없음. (확인 범위: 저장소 전체)
- 접근 실패 파일: 없음
- 추가 확인 필요 사항:
  - port (`unknown`, Medium)

### 19-python-lib-top-star

- 저장소: astanin/python-tabulate
- 고정 Commit: `268615a5c27dc40e5c22454c07b44d5c50410da0` (체크아웃 HEAD `268615a5c27dc40e5c22454c07b44d5c50410da0`)
- 조사 URL: https://github.com/astanin/python-tabulate/tree/268615a5c27dc40e5c22454c07b44d5c50410da0
- 조사 상태: 조사 완료
- 확인한 주요 파일: pyproject.toml, tabulate/__init__.py, tabulate/__main__.py, tabulate/cli.py, benchmark/requirements.txt, tox.ini

| 판단 항목 | 판단값 | 근거 파일:줄번호 | 코드 원문 | 적용 규칙 및 판단 이유 | 확신도 |
|---|---|---|---|---|---|
| kind | `unknown` | [pyproject.toml:21](https://github.com/astanin/python-tabulate/blob/268615a5c27dc40e5c22454c07b44d5c50410da0/pyproject.toml#L21)<br>[pyproject.toml:33](https://github.com/astanin/python-tabulate/blob/268615a5c27dc40e5c22454c07b44d5c50410da0/pyproject.toml#L33) | `"Topic :: Software Development :: Libraries"`<br>`tabulate = "tabulate.cli:_main"` | [unknown 사유: 근거 없음] 칸별 확인 방법(허용 값 해당 없음 → unknown). 표 출력 라이브러리+CLI. 웹 서버·함수 핸들러·정적 HTML 신호 없음. | Medium |
| runtime | `python` | [pyproject.toml:23](https://github.com/astanin/python-tabulate/blob/268615a5c27dc40e5c22454c07b44d5c50410da0/pyproject.toml#L23) | `requires-python = ">=3.10"` | 칸별 확인 방법, 판단 규칙 3. pyproject.toml Python 프로젝트. | High |
| framework | `unknown` | 해당 줄 없음 | — | [unknown 사유: 근거 없음] 칸별 확인 방법. 네 가지 프레임워크 의존성·import 없음(선택 의존성 wcwidth만). | High |
| entry | `unknown` | [pyproject.toml:33](https://github.com/astanin/python-tabulate/blob/268615a5c27dc40e5c22454c07b44d5c50410da0/pyproject.toml#L33)<br>[tabulate/__main__.py:3](https://github.com/astanin/python-tabulate/blob/268615a5c27dc40e5c22454c07b44d5c50410da0/tabulate/__main__.py#L3)<br>[tabulate/__init__.py:2897](https://github.com/astanin/python-tabulate/blob/268615a5c27dc40e5c22454c07b44d5c50410da0/tabulate/__init__.py#L2897) | `tabulate = "tabulate.cli:_main"`<br>`_main()`<br>`if __name__ == "__main__":` | [unknown 사유: 후보 충돌] 애매할 때(후보 둘 이상 → unknown). 가이드의 진입 근거(package.json·Procfile·Dockerfile·serverless)가 없고 실행 가능한 파일이 여럿. | Medium |
| port | `unknown` | 해당 줄 없음 | — | [unknown 사유: 근거 없음] 판단 규칙 1. 서버 없음. | High |
| needs.db_engine | `unknown` | 해당 줄 없음 | — | [unknown 사유: 근거 없음] 판단 규칙 5. DB 드라이버 없음. | High |

[항목별 상세 기록]

- 고정 Commit 근거 URL:
  - https://github.com/astanin/python-tabulate/blob/268615a5c27dc40e5c22454c07b44d5c50410da0/pyproject.toml#L21
  - https://github.com/astanin/python-tabulate/blob/268615a5c27dc40e5c22454c07b44d5c50410da0/pyproject.toml#L33
  - https://github.com/astanin/python-tabulate/blob/268615a5c27dc40e5c22454c07b44d5c50410da0/pyproject.toml#L23
  - https://github.com/astanin/python-tabulate/blob/268615a5c27dc40e5c22454c07b44d5c50410da0/tabulate/__main__.py#L3
  - https://github.com/astanin/python-tabulate/blob/268615a5c27dc40e5c22454c07b44d5c50410da0/tabulate/__init__.py#L2897
- 복수 후보 및 충돌 근거:
  - entry: 후보: tabulate/cli.py(콘솔 스크립트) / tabulate/__main__.py(python -m) / tabulate/__init__.py(__main__ 블록)
  - needs.db_engine: test/test_input.py:298 sqlite3는 입력 형식 테스트
- unknown 처리 사유:
  - kind: 근거 없음 — 표 출력 라이브러리+CLI. 웹 서버·함수 핸들러·정적 HTML 신호 없음.
  - framework: 근거 없음 — 네 가지 프레임워크 의존성·import 없음(선택 의존성 wcwidth만). (확인 범위: pyproject.toml, benchmark/requirements.txt, tabulate/*.py import)
  - entry: 후보 충돌 — 가이드의 진입 근거(package.json·Procfile·Dockerfile·serverless)가 없고 실행 가능한 파일이 여럿.
  - port: 근거 없음 — 서버 없음. (확인 범위: tabulate/*.py)
  - needs.db_engine: 근거 없음 — DB 드라이버 없음. (확인 범위: pyproject.toml, 전체 코드)
- 접근 실패 파일: 없음
- 추가 확인 필요 사항:
  - kind (`unknown`, Medium)
  - entry (`unknown`, Medium)

### 20-python-lib-zero-star

- 저장소: Winipedia/winiutils
- 고정 Commit: `5d85a5b9449446e44151fb1c4eafd2c6a00c921a` (체크아웃 HEAD `5d85a5b9449446e44151fb1c4eafd2c6a00c921a`)
- 조사 URL: https://github.com/Winipedia/winiutils/tree/5d85a5b9449446e44151fb1c4eafd2c6a00c921a
- 조사 상태: 조사 완료
- 확인한 주요 파일: pyproject.toml, src/winiutils/**/*.py, .github/workflows/*.yml

| 판단 항목 | 판단값 | 근거 파일:줄번호 | 코드 원문 | 적용 규칙 및 판단 이유 | 확신도 |
|---|---|---|---|---|---|
| kind | `unknown` | [pyproject.toml:4](https://github.com/Winipedia/winiutils/blob/5d85a5b9449446e44151fb1c4eafd2c6a00c921a/pyproject.toml#L4) | `description = "A utility library for Python development"` | [unknown 사유: 근거 없음] 칸별 확인 방법(허용 값 해당 없음 → unknown). 유틸리티 라이브러리. 서버·함수 핸들러·HTML 신호 없음. | Medium |
| runtime | `python` | [pyproject.toml:6](https://github.com/Winipedia/winiutils/blob/5d85a5b9449446e44151fb1c4eafd2c6a00c921a/pyproject.toml#L6) | `requires-python = ">=3.12"` | 칸별 확인 방법, 판단 규칙 3. pyproject.toml Python 프로젝트. | High |
| framework | `unknown` | [pyproject.toml:32](https://github.com/Winipedia/winiutils/blob/5d85a5b9449446e44151fb1c4eafd2c6a00c921a/pyproject.toml#L32) | `"polars>=2.2.0"` | [unknown 사유: 근거 없음] 칸별 확인 방법. 네 가지 프레임워크 의존성 없음. | High |
| entry | `unknown` | [pyproject.toml:45](https://github.com/Winipedia/winiutils/blob/5d85a5b9449446e44151fb1c4eafd2c6a00c921a/pyproject.toml#L45) | `winiutils = "pyrig_runtime.rig.cli.main:main"` | [unknown 사유: 규칙 적용] 판단 규칙 2(설정이 가리키는 파일이 없으면 unknown). 유일한 실행 설정(콘솔 스크립트)이 외부 패키지 pyrig_runtime을 가리키며 저장소 안에 해당 파일 없음. __main__ 블록도 없음. | High |
| port | `unknown` | 해당 줄 없음 | — | [unknown 사유: 근거 없음] 판단 규칙 1. 서버 없음. | High |
| needs.db_engine | `unknown` | 해당 줄 없음 | — | [unknown 사유: 근거 없음] 판단 규칙 5. DB 드라이버 없음. | High |

[항목별 상세 기록]

- 고정 Commit 근거 URL:
  - https://github.com/Winipedia/winiutils/blob/5d85a5b9449446e44151fb1c4eafd2c6a00c921a/pyproject.toml#L4
  - https://github.com/Winipedia/winiutils/blob/5d85a5b9449446e44151fb1c4eafd2c6a00c921a/pyproject.toml#L6
  - https://github.com/Winipedia/winiutils/blob/5d85a5b9449446e44151fb1c4eafd2c6a00c921a/pyproject.toml#L32
  - https://github.com/Winipedia/winiutils/blob/5d85a5b9449446e44151fb1c4eafd2c6a00c921a/pyproject.toml#L45
- 복수 후보 및 충돌 근거:
  - 없음
- unknown 처리 사유:
  - kind: 근거 없음 — 유틸리티 라이브러리. 서버·함수 핸들러·HTML 신호 없음.
  - framework: 근거 없음 — 네 가지 프레임워크 의존성 없음.
  - entry: 규칙 적용 — 유일한 실행 설정(콘솔 스크립트)이 외부 패키지 pyrig_runtime을 가리키며 저장소 안에 해당 파일 없음. __main__ 블록도 없음.
  - port: 근거 없음 — 서버 없음. (확인 범위: src/ 전체)
  - needs.db_engine: 근거 없음 — DB 드라이버 없음. (확인 범위: pyproject.toml, src/ 전체)
- 접근 실패 파일: 없음
- 추가 확인 필요 사항:
  - kind (`unknown`, Medium)
