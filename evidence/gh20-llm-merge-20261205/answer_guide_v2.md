# 정답 작성 안내 (AI 호출 전에 작성)

- 열지 말 것: `rule_preflight_DO_NOT_OPEN_BEFORE_ANSWERS.json`
- 파일만 보고 확정할 수 없으면 `unknown`. 추측하지 않습니다. 코드는 실행하지 않고 읽기만 합니다.
- README 설명은 참고만 하고, 실행 코드·의존성 파일·설정 파일을 근거로 합니다.
- 「근거 메모」에는 `파일명:줄번호`를 적습니다.
- 저장소 화면에서 `.` 키를 누르면 웹 편집기가 열려 전체 검색(Ctrl+Shift+F)을 쓸 수 있습니다(GitHub 로그인 필요). 편집기가 연 커밋이 아래 링크의 커밋과 같은지 확인합니다.

## 칸별 확인 방법

| 칸 | 어디를 보나 | 무엇을 찾나 (검색어) | 쓸 수 있는 값 |
|---|---|---|---|
| kind | 루트의 코드, `serverless.yml`, `index.html` | 서버를 만드는 코드(`Flask(`, `FastAPI(`, `express()`, `manage.py`) / 함수 핸들러(`lambda_handler`, `exports.handler`, `functions:`) / HTML만 있는지 | `web_app` `function` `static_site` `unknown` |
| runtime | 의존성 파일, 코드 확장자, `serverless.yml`의 `runtime:` | `requirements.txt`·`pyproject.toml` → python, `package.json` + 실행 코드 → node | `python` `node` `unknown` |
| framework | `requirements.txt`, `pyproject.toml`, `package.json`의 `dependencies`, 코드의 import | `flask` `django` `fastapi` `express` | 네 가지 중 하나, 그 밖이면 `unknown` |
| entry | `package.json`의 `main`·`scripts.start`, `Procfile`, `Dockerfile`의 `CMD`, `serverless.yml`의 `handler:` | 실행이 시작되는 코드 파일 | 루트 기준 상대 경로(예 `src/index.js`) 또는 `unknown` |
| port | 진입 파일과 설정, 실행 명령 | `listen(`, `.run(`, `port=`, `--port`, `PORT` | 숫자 또는 `unknown` |
| needs.db_engine | 의존성 파일, DB 설정 코드, `docker-compose.yml` | `psycopg`, `asyncpg`, `"pg"`, `postgres` / `pymysql`, `mysqlclient`, `mysql2` | `postgres` `mysql` `unknown` |

## 판단 규칙 (기존 정답과 같은 관례, S0·D-093)

1. 포트는 서버를 실제로 여는 코드·실행 명령에 적힌 값만 인정합니다. `Dockerfile`의 `EXPOSE`만 있으면 `unknown`.
2. 진입 파일은 실행되는 코드 파일입니다. `serverless.yml` 같은 설정 파일은 쓰지 않고, 설정이 가리키는 파일이 없으면 `unknown`.
3. runtime·framework는 kind와 따로 정합니다. kind가 `unknown`이어도 의존성 파일로 확인되면 채웁니다.
4. 웹 신호와 함수 신호가 함께 있으면 `kind`와 `entry`는 `unknown`.
5. DB 엔진은 드라이버·의존성으로 확인합니다. 환경 변수 이름이나 README 설명만으로 정하지 않습니다.
6. 정적 사이트의 기존 정답은 `runtime`·`framework`·`entry`·`port`·`db_engine`이 모두 `unknown`입니다.


## v2 보탬 (2026-12-05(토), 소유자 `jh3779` 결정, PR #260)

**결과를 본 뒤 정한 기준이다.** 이 기준으로 만든 정답지 v2는 민감도 분석에만 쓰고, 주 결론은 호출 전에 고정한 v1(이 문서의 보탬 앞부분)으로 둔다.

**A. 함수 신호의 범위**: AWS 구문(`lambda_handler`, `exports.handler`, `serverless.yml`의 `functions:`)뿐 아니라 다른 플랫폼의 서버리스 함수 배포 설정(예: `vercel.json`의 `functions`·`@vercel/*` 빌드)도 함수 신호로 본다. 웹 서버 신호와 함께 있으면 규칙 4에 따라 `kind`·`entry`는 `unknown`.

**B. entry 판단 순서**
1. 명시적인 실행·배포 설정이 가리키는 코드 파일(`package.json`의 `scripts.start`, `Procfile`, `Dockerfile`의 `CMD`, 프로세스 관리자 설정, `serverless.yml`의 `handler:` 등)
2. `package.json`의 `bin`, `pyproject.toml`의 `[project.scripts]`(또는 `setup.py`의 `console_scripts`)가 가리키는 **저장소 안** 코드 파일. 같은 파일·함수로 모이는 여러 이름은 후보 하나로 센다
3. 위 근거가 하나도 없을 때만 라이브러리 `main`을 마지막 대안으로 허용한다
- 같은 단계에 서로 다른 후보가 둘 이상이면 `unknown`. 가리키는 대상이 저장소 밖 패키지면 근거가 아니다.

**C. 포트 관례**
- 코드에 숫자로 적힌 기본값은 인정한다(예: `process.env.PORT || 3000`의 3000).
- 도구의 암묵 기본값(Flask 5000 등)과 `Dockerfile`의 `EXPOSE`만 있는 경우는 인정하지 않는다.
- 명시된 값끼리 충돌하거나 Unix 소켓과 TCP가 함께 있으면 `unknown`.
- 숫자가 한 실행 경로에만 있고 다른 경로는 포트를 지정하지 않으면 그 숫자를 쓴다(예: 03).
- **평가 대상 앱**은 저장소가 배포하려는 주 애플리케이션이다. 보조 기능(개발용 미리보기, 점검 스크립트, CLI의 부가 명령)이 여는 서버는 포트로 세지 않는다.
- 정적 사이트는 규칙 6이 우선한다.

## 애매할 때
후보가 둘 이상(예: `examples/` 안의 앱, postgres와 mysql 모두 지원)이어서 하나로 못 정하면 `unknown`으로 쓰고 메모에 후보를 남깁니다. 두 작성자가 따로 쓴 뒤 다른 칸만 함께 정합니다.

## 프로젝트별로 열어 볼 파일
파일 이름만 보고 고른 출발점이며 정답을 뜻하지 않습니다. 목록 밖의 파일도 확인하세요.


### 01-flask-app-top-star
[hackersandslackers/flask-blueprint-tutorial 전체 보기](https://github.com/hackersandslackers/flask-blueprint-tutorial/tree/468023f8f438088b5ffa7b61c9e4d8e87e35d6aa)
- 의존성: [pyproject.toml](https://github.com/hackersandslackers/flask-blueprint-tutorial/blob/468023f8f438088b5ffa7b61c9e4d8e87e35d6aa/pyproject.toml) · [requirements.txt](https://github.com/hackersandslackers/flask-blueprint-tutorial/blob/468023f8f438088b5ffa7b61c9e4d8e87e35d6aa/requirements.txt)
- 설정·실행: [.env.example](https://github.com/hackersandslackers/flask-blueprint-tutorial/blob/468023f8f438088b5ffa7b61c9e4d8e87e35d6aa/.env.example)
- 시작 파일 후보: [wsgi.py](https://github.com/hackersandslackers/flask-blueprint-tutorial/blob/468023f8f438088b5ffa7b61c9e4d8e87e35d6aa/wsgi.py)
- 설명(참고): [README.md](https://github.com/hackersandslackers/flask-blueprint-tutorial/blob/468023f8f438088b5ffa7b61c9e4d8e87e35d6aa/README.md)

### 02-flask-app-zero-star
[aybarsDevHope/PythonCLIAndStoreProject 전체 보기](https://github.com/aybarsDevHope/PythonCLIAndStoreProject/tree/8d9ce0028957825eed2a370a88f23a7b5e79cd8f)
- 의존성: [requirements.txt](https://github.com/aybarsDevHope/PythonCLIAndStoreProject/blob/8d9ce0028957825eed2a370a88f23a7b5e79cd8f/requirements.txt)
- 설정·실행: 해당 이름의 파일 없음 → 전체 보기에서 확인
- 시작 파일 후보: [app.py](https://github.com/aybarsDevHope/PythonCLIAndStoreProject/blob/8d9ce0028957825eed2a370a88f23a7b5e79cd8f/app.py) · [main.py](https://github.com/aybarsDevHope/PythonCLIAndStoreProject/blob/8d9ce0028957825eed2a370a88f23a7b5e79cd8f/main.py)
- 설명(참고): [README.md](https://github.com/aybarsDevHope/PythonCLIAndStoreProject/blob/8d9ce0028957825eed2a370a88f23a7b5e79cd8f/README.md)

### 03-django-app-top-star
[HackSoftware/Django-Styleguide-Example 전체 보기](https://github.com/HackSoftware/Django-Styleguide-Example/tree/a70ef43d7df03706c1211d4fcfd70b4b0120ba1e)
- 의존성: [pyproject.toml](https://github.com/HackSoftware/Django-Styleguide-Example/blob/a70ef43d7df03706c1211d4fcfd70b4b0120ba1e/pyproject.toml) · [requirements.txt](https://github.com/HackSoftware/Django-Styleguide-Example/blob/a70ef43d7df03706c1211d4fcfd70b4b0120ba1e/requirements.txt) · [config/settings/debug_toolbar/setup.py](https://github.com/HackSoftware/Django-Styleguide-Example/blob/a70ef43d7df03706c1211d4fcfd70b4b0120ba1e/config/settings/debug_toolbar/setup.py) · [config/settings/loggers/setup.py](https://github.com/HackSoftware/Django-Styleguide-Example/blob/a70ef43d7df03706c1211d4fcfd70b4b0120ba1e/config/settings/loggers/setup.py)
- 설정·실행: [.env.example](https://github.com/HackSoftware/Django-Styleguide-Example/blob/a70ef43d7df03706c1211d4fcfd70b4b0120ba1e/.env.example) · [Procfile](https://github.com/HackSoftware/Django-Styleguide-Example/blob/a70ef43d7df03706c1211d4fcfd70b4b0120ba1e/Procfile) · [docker-compose.yml](https://github.com/HackSoftware/Django-Styleguide-Example/blob/a70ef43d7df03706c1211d4fcfd70b4b0120ba1e/docker-compose.yml) · [config/settings/debug_toolbar/settings.py](https://github.com/HackSoftware/Django-Styleguide-Example/blob/a70ef43d7df03706c1211d4fcfd70b4b0120ba1e/config/settings/debug_toolbar/settings.py) · [config/settings/loggers/settings.py](https://github.com/HackSoftware/Django-Styleguide-Example/blob/a70ef43d7df03706c1211d4fcfd70b4b0120ba1e/config/settings/loggers/settings.py)
- 시작 파일 후보: [manage.py](https://github.com/HackSoftware/Django-Styleguide-Example/blob/a70ef43d7df03706c1211d4fcfd70b4b0120ba1e/manage.py) · [config/asgi.py](https://github.com/HackSoftware/Django-Styleguide-Example/blob/a70ef43d7df03706c1211d4fcfd70b4b0120ba1e/config/asgi.py) · [config/wsgi.py](https://github.com/HackSoftware/Django-Styleguide-Example/blob/a70ef43d7df03706c1211d4fcfd70b4b0120ba1e/config/wsgi.py)
- 설명(참고): [README.md](https://github.com/HackSoftware/Django-Styleguide-Example/blob/a70ef43d7df03706c1211d4fcfd70b4b0120ba1e/README.md)

### 04-django-app-zero-star
[karangupta12-stack/DevPulse 전체 보기](https://github.com/karangupta12-stack/DevPulse/tree/4c390db2e5feaed8a27818c17ca195cadfdee056)
- 의존성: [requirements.txt](https://github.com/karangupta12-stack/DevPulse/blob/4c390db2e5feaed8a27818c17ca195cadfdee056/requirements.txt) · [frontend/package.json](https://github.com/karangupta12-stack/DevPulse/blob/4c390db2e5feaed8a27818c17ca195cadfdee056/frontend/package.json)
- 설정·실행: [.env.example](https://github.com/karangupta12-stack/DevPulse/blob/4c390db2e5feaed8a27818c17ca195cadfdee056/.env.example) · [projectos/settings.py](https://github.com/karangupta12-stack/DevPulse/blob/4c390db2e5feaed8a27818c17ca195cadfdee056/projectos/settings.py)
- 시작 파일 후보: [manage.py](https://github.com/karangupta12-stack/DevPulse/blob/4c390db2e5feaed8a27818c17ca195cadfdee056/manage.py) · [frontend/index.html](https://github.com/karangupta12-stack/DevPulse/blob/4c390db2e5feaed8a27818c17ca195cadfdee056/frontend/index.html) · [projectos/asgi.py](https://github.com/karangupta12-stack/DevPulse/blob/4c390db2e5feaed8a27818c17ca195cadfdee056/projectos/asgi.py) · [projectos/wsgi.py](https://github.com/karangupta12-stack/DevPulse/blob/4c390db2e5feaed8a27818c17ca195cadfdee056/projectos/wsgi.py)
- 설명(참고): [README.md](https://github.com/karangupta12-stack/DevPulse/blob/4c390db2e5feaed8a27818c17ca195cadfdee056/README.md)

### 05-fastapi-app-top-star
[msoedov/langcorn 전체 보기](https://github.com/msoedov/langcorn/tree/f7fde47ee609c0623e7cc629eb01348bde3cf9c1)
- 의존성: [pyproject.toml](https://github.com/msoedov/langcorn/blob/f7fde47ee609c0623e7cc629eb01348bde3cf9c1/pyproject.toml) · [requirements.txt](https://github.com/msoedov/langcorn/blob/f7fde47ee609c0623e7cc629eb01348bde3cf9c1/requirements.txt)
- 설정·실행: 해당 이름의 파일 없음 → 전체 보기에서 확인
- 시작 파일 후보: [examples/app.py](https://github.com/msoedov/langcorn/blob/f7fde47ee609c0623e7cc629eb01348bde3cf9c1/examples/app.py)
- 설명(참고): [Readme.md](https://github.com/msoedov/langcorn/blob/f7fde47ee609c0623e7cc629eb01348bde3cf9c1/Readme.md)

### 06-fastapi-app-zero-star
[nbomers/movienight 전체 보기](https://github.com/nbomers/movienight/tree/1ffe8a7e4db2a09eae3a43808ac948b510dd1dec)
- 의존성: [pyproject.toml](https://github.com/nbomers/movienight/blob/1ffe8a7e4db2a09eae3a43808ac948b510dd1dec/pyproject.toml) · [requirements.txt](https://github.com/nbomers/movienight/blob/1ffe8a7e4db2a09eae3a43808ac948b510dd1dec/requirements.txt)
- 설정·실행: [.env.example](https://github.com/nbomers/movienight/blob/1ffe8a7e4db2a09eae3a43808ac948b510dd1dec/.env.example) · [Dockerfile](https://github.com/nbomers/movienight/blob/1ffe8a7e4db2a09eae3a43808ac948b510dd1dec/Dockerfile) · [docker-compose.yml](https://github.com/nbomers/movienight/blob/1ffe8a7e4db2a09eae3a43808ac948b510dd1dec/docker-compose.yml)
- 시작 파일 후보: [src/movienight/cli.py](https://github.com/nbomers/movienight/blob/1ffe8a7e4db2a09eae3a43808ac948b510dd1dec/src/movienight/cli.py) · [src/movienight/main.py](https://github.com/nbomers/movienight/blob/1ffe8a7e4db2a09eae3a43808ac948b510dd1dec/src/movienight/main.py) · [src/movienight/frontend/index.html](https://github.com/nbomers/movienight/blob/1ffe8a7e4db2a09eae3a43808ac948b510dd1dec/src/movienight/frontend/index.html) · [src/movienight/frontend/js/app.js](https://github.com/nbomers/movienight/blob/1ffe8a7e4db2a09eae3a43808ac948b510dd1dec/src/movienight/frontend/js/app.js)
- 설명(참고): [README.md](https://github.com/nbomers/movienight/blob/1ffe8a7e4db2a09eae3a43808ac948b510dd1dec/README.md)

### 07-express-app-top-star
[hagopj13/node-express-boilerplate 전체 보기](https://github.com/hagopj13/node-express-boilerplate/tree/179ae84efec61b14206d0305d941daed6c6d07f9)
- 의존성: [package.json](https://github.com/hagopj13/node-express-boilerplate/blob/179ae84efec61b14206d0305d941daed6c6d07f9/package.json)
- 설정·실행: [.env.example](https://github.com/hagopj13/node-express-boilerplate/blob/179ae84efec61b14206d0305d941daed6c6d07f9/.env.example) · [Dockerfile](https://github.com/hagopj13/node-express-boilerplate/blob/179ae84efec61b14206d0305d941daed6c6d07f9/Dockerfile) · [docker-compose.yml](https://github.com/hagopj13/node-express-boilerplate/blob/179ae84efec61b14206d0305d941daed6c6d07f9/docker-compose.yml)
- 시작 파일 후보: [src/app.js](https://github.com/hagopj13/node-express-boilerplate/blob/179ae84efec61b14206d0305d941daed6c6d07f9/src/app.js) · [src/index.js](https://github.com/hagopj13/node-express-boilerplate/blob/179ae84efec61b14206d0305d941daed6c6d07f9/src/index.js) · [src/controllers/index.js](https://github.com/hagopj13/node-express-boilerplate/blob/179ae84efec61b14206d0305d941daed6c6d07f9/src/controllers/index.js) · [src/models/index.js](https://github.com/hagopj13/node-express-boilerplate/blob/179ae84efec61b14206d0305d941daed6c6d07f9/src/models/index.js) · [src/services/index.js](https://github.com/hagopj13/node-express-boilerplate/blob/179ae84efec61b14206d0305d941daed6c6d07f9/src/services/index.js) · [src/validations/index.js](https://github.com/hagopj13/node-express-boilerplate/blob/179ae84efec61b14206d0305d941daed6c6d07f9/src/validations/index.js)
- 설명(참고): [README.md](https://github.com/hagopj13/node-express-boilerplate/blob/179ae84efec61b14206d0305d941daed6c6d07f9/README.md)

### 08-express-app-zero-star
[jarif87/github-stats 전체 보기](https://github.com/jarif87/github-stats/tree/c95a2904cf222097446bacc41fff9b9c1c5e126c)
- 의존성: [package.json](https://github.com/jarif87/github-stats/blob/c95a2904cf222097446bacc41fff9b9c1c5e126c/package.json)
- 설정·실행: [.env.example](https://github.com/jarif87/github-stats/blob/c95a2904cf222097446bacc41fff9b9c1c5e126c/.env.example)
- 시작 파일 후보: [api/index.js](https://github.com/jarif87/github-stats/blob/c95a2904cf222097446bacc41fff9b9c1c5e126c/api/index.js) · [src/index.js](https://github.com/jarif87/github-stats/blob/c95a2904cf222097446bacc41fff9b9c1c5e126c/src/index.js) · [themes/index.js](https://github.com/jarif87/github-stats/blob/c95a2904cf222097446bacc41fff9b9c1c5e126c/themes/index.js) · [src/Schemas/index.js](https://github.com/jarif87/github-stats/blob/c95a2904cf222097446bacc41fff9b9c1c5e126c/src/Schemas/index.js) · [src/StaticRenderRegeneration/index.js](https://github.com/jarif87/github-stats/blob/c95a2904cf222097446bacc41fff9b9c1c5e126c/src/StaticRenderRegeneration/index.js) · [src/Types/index.js](https://github.com/jarif87/github-stats/blob/c95a2904cf222097446bacc41fff9b9c1c5e126c/src/Types/index.js)
- 설명(참고): [README.md](https://github.com/jarif87/github-stats/blob/c95a2904cf222097446bacc41fff9b9c1c5e126c/README.md)

### 09-node-other-top-star
[acode/cli 전체 보기](https://github.com/acode/cli/tree/88dce0f58f60c48c1423d8ceb595a228a10b4344)
- 의존성: [package.json](https://github.com/acode/cli/blob/88dce0f58f60c48c1423d8ceb595a228a10b4344/package.json) · [cli/templates/functionscript/package.json](https://github.com/acode/cli/blob/88dce0f58f60c48c1423d8ceb595a228a10b4344/cli/templates/functionscript/package.json)
- 설정·실행: 해당 이름의 파일 없음 → 전체 보기에서 확인
- 시작 파일 후보: [index.js](https://github.com/acode/cli/blob/88dce0f58f60c48c1423d8ceb595a228a10b4344/index.js) · [cli/cli.js](https://github.com/acode/cli/blob/88dce0f58f60c48c1423d8ceb595a228a10b4344/cli/cli.js)
- 설명(참고): [README.md](https://github.com/acode/cli/blob/88dce0f58f60c48c1423d8ceb595a228a10b4344/README.md)

### 10-node-other-zero-star
[financedistrict-platform/fd-agent-wallet-cli 전체 보기](https://github.com/financedistrict-platform/fd-agent-wallet-cli/tree/3246579131789cb7acc617878029dae7554027e3)
- 의존성: [package.json](https://github.com/financedistrict-platform/fd-agent-wallet-cli/blob/3246579131789cb7acc617878029dae7554027e3/package.json)
- 설정·실행: [.env.example](https://github.com/financedistrict-platform/fd-agent-wallet-cli/blob/3246579131789cb7acc617878029dae7554027e3/.env.example)
- 시작 파일 후보: [src/index.js](https://github.com/financedistrict-platform/fd-agent-wallet-cli/blob/3246579131789cb7acc617878029dae7554027e3/src/index.js)
- 설명(참고): [README.md](https://github.com/financedistrict-platform/fd-agent-wallet-cli/blob/3246579131789cb7acc617878029dae7554027e3/README.md)

### 11-python-lambda-top-star
[anjishnu/ask-alexa-pykit 전체 보기](https://github.com/anjishnu/ask-alexa-pykit/tree/a47c278ca7a60532bbe1a9b789f6c37e609fea8b)
- 의존성: [setup.py](https://github.com/anjishnu/ask-alexa-pykit/blob/a47c278ca7a60532bbe1a9b789f6c37e609fea8b/setup.py)
- 설정·실행: 해당 이름의 파일 없음 → 전체 보기에서 확인
- 시작 파일 후보: [lambda_function.py](https://github.com/anjishnu/ask-alexa-pykit/blob/a47c278ca7a60532bbe1a9b789f6c37e609fea8b/lambda_function.py) · [examples/basic/lambda_function.py](https://github.com/anjishnu/ask-alexa-pykit/blob/a47c278ca7a60532bbe1a9b789f6c37e609fea8b/examples/basic/lambda_function.py) · [examples/twitter/lambda_function.py](https://github.com/anjishnu/ask-alexa-pykit/blob/a47c278ca7a60532bbe1a9b789f6c37e609fea8b/examples/twitter/lambda_function.py) · [examples/useful_science/lambda_function.py](https://github.com/anjishnu/ask-alexa-pykit/blob/a47c278ca7a60532bbe1a9b789f6c37e609fea8b/examples/useful_science/lambda_function.py)
- 설명(참고): [README.md](https://github.com/anjishnu/ask-alexa-pykit/blob/a47c278ca7a60532bbe1a9b789f6c37e609fea8b/README.md)

### 12-python-lambda-zero-star
[Jashanpreet2408/aws-cloudwatch-alert-parser 전체 보기](https://github.com/Jashanpreet2408/aws-cloudwatch-alert-parser/tree/456cfbce3791ba9aea44e2451b583a637181ca83)
- 의존성: 해당 이름의 파일 없음 → 전체 보기에서 확인
- 설정·실행: 해당 이름의 파일 없음 → 전체 보기에서 확인
- 시작 파일 후보: [lambda_handler.py](https://github.com/Jashanpreet2408/aws-cloudwatch-alert-parser/blob/456cfbce3791ba9aea44e2451b583a637181ca83/lambda_handler.py)
- 설명(참고): [README.md](https://github.com/Jashanpreet2408/aws-cloudwatch-alert-parser/blob/456cfbce3791ba9aea44e2451b583a637181ca83/README.md)

### 13-node-lambda-top-star
[jeremydaly/lambda-warmer 전체 보기](https://github.com/jeremydaly/lambda-warmer/tree/2b247a007aea8397fd4007e69e7bada943257dbe)
- 의존성: [package.json](https://github.com/jeremydaly/lambda-warmer/blob/2b247a007aea8397fd4007e69e7bada943257dbe/package.json)
- 설정·실행: 해당 이름의 파일 없음 → 전체 보기에서 확인
- 시작 파일 후보: [index.js](https://github.com/jeremydaly/lambda-warmer/blob/2b247a007aea8397fd4007e69e7bada943257dbe/index.js)
- 설명(참고): [README.md](https://github.com/jeremydaly/lambda-warmer/blob/2b247a007aea8397fd4007e69e7bada943257dbe/README.md)

### 14-node-lambda-zero-star
[gilbertchiao/aws-rds-health-monitor 전체 보기](https://github.com/gilbertchiao/aws-rds-health-monitor/tree/3aa72f2d09d41a3949da25d16fa81b3b29ba3138)
- 의존성: [package.json](https://github.com/gilbertchiao/aws-rds-health-monitor/blob/3aa72f2d09d41a3949da25d16fa81b3b29ba3138/package.json)
- 설정·실행: 해당 이름의 파일 없음 → 전체 보기에서 확인
- 시작 파일 후보: [index.js](https://github.com/gilbertchiao/aws-rds-health-monitor/blob/3aa72f2d09d41a3949da25d16fa81b3b29ba3138/index.js)
- 설명(참고): [README.md](https://github.com/gilbertchiao/aws-rds-health-monitor/blob/3aa72f2d09d41a3949da25d16fa81b3b29ba3138/README.md)

### 15-serverless-top-star
[msfidelis/serverless-architecture-boilerplate 전체 보기](https://github.com/msfidelis/serverless-architecture-boilerplate/tree/96b924b1bbea676b78aedb0d7220c9b550dc256b)
- 의존성: [package.json](https://github.com/msfidelis/serverless-architecture-boilerplate/blob/96b924b1bbea676b78aedb0d7220c9b550dc256b/package.json)
- 설정·실행: [Dockerfile](https://github.com/msfidelis/serverless-architecture-boilerplate/blob/96b924b1bbea676b78aedb0d7220c9b550dc256b/Dockerfile) · [docker-compose.yml](https://github.com/msfidelis/serverless-architecture-boilerplate/blob/96b924b1bbea676b78aedb0d7220c9b550dc256b/docker-compose.yml) · [serverless.yml](https://github.com/msfidelis/serverless-architecture-boilerplate/blob/96b924b1bbea676b78aedb0d7220c9b550dc256b/serverless.yml)
- 시작 파일 후보: [modules/books/functions/worker/handler.js](https://github.com/msfidelis/serverless-architecture-boilerplate/blob/96b924b1bbea676b78aedb0d7220c9b550dc256b/modules/books/functions/worker/handler.js)
- 설명(참고): [README.md](https://github.com/msfidelis/serverless-architecture-boilerplate/blob/96b924b1bbea676b78aedb0d7220c9b550dc256b/README.md)

### 16-serverless-zero-star
[Stilpz/aws-lambda-crud-nodejs 전체 보기](https://github.com/Stilpz/aws-lambda-crud-nodejs/tree/bb50ee23571136f28505690c2a9885e0557677ed)
- 의존성: [package.json](https://github.com/Stilpz/aws-lambda-crud-nodejs/blob/bb50ee23571136f28505690c2a9885e0557677ed/package.json)
- 설정·실행: [serverless.yml](https://github.com/Stilpz/aws-lambda-crud-nodejs/blob/bb50ee23571136f28505690c2a9885e0557677ed/serverless.yml)
- 시작 파일 후보: 해당 이름의 파일 없음 → 전체 보기에서 확인
- 설명(참고): [README.md](https://github.com/Stilpz/aws-lambda-crud-nodejs/blob/bb50ee23571136f28505690c2a9885e0557677ed/README.md)

### 17-static-site-top-star
[MarketingPipeline/Simply-Docs 전체 보기](https://github.com/MarketingPipeline/Simply-Docs/tree/b50d2a8bf2528af6fa8aaf891d8668348d38f477)
- 의존성: 해당 이름의 파일 없음 → 전체 보기에서 확인
- 설정·실행: 해당 이름의 파일 없음 → 전체 보기에서 확인
- 시작 파일 후보: [index.html](https://github.com/MarketingPipeline/Simply-Docs/blob/b50d2a8bf2528af6fa8aaf891d8668348d38f477/index.html)
- 설명(참고): [README.md](https://github.com/MarketingPipeline/Simply-Docs/blob/b50d2a8bf2528af6fa8aaf891d8668348d38f477/README.md)

### 18-static-site-zero-star
[TomasHutnan/drill 전체 보기](https://github.com/TomasHutnan/drill/tree/0746ae2e9c159506517bdb277a5e1fe7db4cba13)
- 의존성: 해당 이름의 파일 없음 → 전체 보기에서 확인
- 설정·실행: 해당 이름의 파일 없음 → 전체 보기에서 확인
- 시작 파일 후보: [index.html](https://github.com/TomasHutnan/drill/blob/0746ae2e9c159506517bdb277a5e1fe7db4cba13/index.html) · [js/app.js](https://github.com/TomasHutnan/drill/blob/0746ae2e9c159506517bdb277a5e1fe7db4cba13/js/app.js)
- 설명(참고): [README.md](https://github.com/TomasHutnan/drill/blob/0746ae2e9c159506517bdb277a5e1fe7db4cba13/README.md)

### 19-python-lib-top-star
[astanin/python-tabulate 전체 보기](https://github.com/astanin/python-tabulate/tree/268615a5c27dc40e5c22454c07b44d5c50410da0)
- 의존성: [pyproject.toml](https://github.com/astanin/python-tabulate/blob/268615a5c27dc40e5c22454c07b44d5c50410da0/pyproject.toml) · [benchmark/requirements.txt](https://github.com/astanin/python-tabulate/blob/268615a5c27dc40e5c22454c07b44d5c50410da0/benchmark/requirements.txt)
- 설정·실행: 해당 이름의 파일 없음 → 전체 보기에서 확인
- 시작 파일 후보: [tabulate/cli.py](https://github.com/astanin/python-tabulate/blob/268615a5c27dc40e5c22454c07b44d5c50410da0/tabulate/cli.py)
- 설명(참고): [README.md](https://github.com/astanin/python-tabulate/blob/268615a5c27dc40e5c22454c07b44d5c50410da0/README.md)

### 20-python-lib-zero-star
[Winipedia/winiutils 전체 보기](https://github.com/Winipedia/winiutils/tree/5d85a5b9449446e44151fb1c4eafd2c6a00c921a)
- 의존성: [pyproject.toml](https://github.com/Winipedia/winiutils/blob/5d85a5b9449446e44151fb1c4eafd2c6a00c921a/pyproject.toml)
- 설정·실행: 해당 이름의 파일 없음 → 전체 보기에서 확인
- 시작 파일 후보: 해당 이름의 파일 없음 → 전체 보기에서 확인
- 설명(참고): [README.md](https://github.com/Winipedia/winiutils/blob/5d85a5b9449446e44151fb1c4eafd2c6a00c921a/README.md)
