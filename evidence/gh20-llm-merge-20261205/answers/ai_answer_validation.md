# AI 독립 정답지 — 작성 완료 수준과 검증 결과

- 작성일: 2026-12-05 · 작성: Claude Opus 5.5 (`claude-opus-5-5`)

## 1~4. 조사 범위

| 구분 | 수 |
|---|---:|
| 전체 조사 대상 저장소 | 20 |
| 조사 완료 | 20 |
| 일부 조사 완료 | 0 |
| 접근 실패·미조사 | 0 |

## 5~7. 판단 항목

| 구분 | 수 |
|---|---:|
| 전체 판단 항목 | 120 |
| 근거에 따라 값을 확정한 항목 | 57 |
| unknown 항목 | 63 |

| 판단 항목 | 전체 | 확정값 | unknown | 조사 미완료·접근 제약 |
|---|---:|---:|---:|---:|
| kind | 20 | 14 | 6 | 0 |
| runtime | 20 | 18 | 2 | 0 |
| framework | 20 | 9 | 11 | 0 |
| entry | 20 | 9 | 11 | 0 |
| port | 20 | 4 | 16 | 0 |
| needs.db_engine | 20 | 3 | 17 | 0 |

## 8. unknown 사유별 항목 수

| 사유 | 수 | 뜻 |
|---|---:|---|
| 근거 없음 | 40 | 관련 파일을 조사했으나 허용 값으로 확정할 근거가 없음(예: DB가 MongoDB·DynamoDB·SQLite, 서버 없음, CLI·라이브러리) |
| 후보 충돌 | 9 | 복수 후보가 있어 하나로 확정할 수 없음 |
| 규칙 적용 | 14 | 가이드 규칙(규칙 1·2·4·6)에 따라 unknown |
| 접근 제약 | 0 | 원본 파일 접근 실패 |
| 조사 미완료 | 0 | 조사를 충분히 수행하지 못함 |
| 합계 | 63 | |

## 9. 확신도별 항목 수

| 확신도 | 수 |
|---|---:|
| High | 94 |
| Medium | 26 |
| Low | 0 |

확정값·unknown 모두에 확신도를 매겼다. unknown이어도 규칙·조사 범위가 명확하면 High로 기록했다.

## 10. 근거 및 줄번호 확인 상태

- 판단 근거로 인용한 `파일:줄번호`+코드 원문 149건과 서술(충돌 근거·참고) 속 `파일:줄번호` 33건, 합계 182건을 고정 Commit 체크아웃에서 스크립트로 대조: 불일치 0건(대조 중 1건(11번 `--serve` 인자 줄)을 발견해 87행으로 고친 뒤 재대조).
- 근거가 없는 항목은 줄번호를 만들지 않고 `해당 줄 없음`과 확인 범위를 기록했다.
- entry로 적은 경로 9건은 모두 체크아웃에 실제 파일로 존재함을 확인했다.

## 11. 고정 Commit 준수 여부

- 20개 저장소 모두 CSV의 Commit SHA를 직접 fetch해 체크아웃했고 `git rev-parse HEAD`가 CSV의 SHA와 일치했다. 최신 main/master나 다른 Commit은 사용하지 않았다.
- answer_guide.md의 저장소·Commit 링크 20개와 CSV의 저장소·Commit이 모두 일치했다.
- 근거 URL은 모두 `blob/<고정 SHA>/<파일>#L<줄>` 형식이다.

## 12. CSV 형식 검증 결과

- UTF-8 BOM: 있음
- 다시 읽은 결과: 헤더 10개 컬럼·순서 원본과 동일, 데이터 20행, 행 순서·id·repo_url_at_commit 원본과 동일
- 판단값이 허용 값(kind·runtime·framework·needs.db_engine), 숫자 또는 unknown(port), 실제 존재하는 루트 기준 경로 또는 unknown(entry)인지 확인
- 쉼표·따옴표가 든 근거 메모는 CSV 인용 처리로 저장되었고 표준 csv 모듈로 다시 읽어 10개 컬럼으로 정상 분리됨
- CSV와 상세 근거 MD의 판단값 120개 대조: 일치
- 원본 answer_template.csv: 수정하지 않음(판단 칸이 모두 빈 원본 상태 유지: 확인)
- 자동 검사 오류: 없음

## 13. 독립성 준수 여부

- 준수. 금지 자료(`rule_preflight_DO_NOT_OPEN_BEFORE_ANSWERS.json`, 평가 대상 분석기 소스·결과, 기존·사용자·다른 AI 정답, 실험 기록, 이전 대화·메모리의 정답 정보)를 검색·열람하지 않았다. 도구 결과에 그 내용이 노출된 일도 없다.
- 입력은 answer_guide.md, answer_template.csv, 그리고 각 저장소의 고정 Commit 원본뿐이다. README는 방향 확인용으로만 보고 단독 근거로 쓰지 않았다(02번 README의 포트 5000은 근거에서 제외).

## 14. 사용자 검토가 필요한 항목

확신도가 High가 아닌 항목 전체다. 해석에 따라 값이 달라질 수 있으므로 두 정답지를 비교할 때 우선 확인을 권한다.

| 저장소 | 항목 | AI 판단값 | 확신도 | 쟁점 |
|---|---|---|---|---|
| 01-flask-app-top-star | port | `unknown` | Medium | 후보: 8008(development 설정, gunicorn.conf.py:22) / Unix 소켓 unix:flask.sock(gunicorn.conf.py:14, production) |
| 02-flask-app-zero-star | entry | `app.py` | Medium | main.py(main.py:7 print_menu 등, JSON 파일 기반 CLI 프로그램)는 별개 실행 파일이지만 웹 앱의 진입점이 아님 |
| 03-django-app-top-star | entry | `unknown` | Medium | 후보: manage.py / config/wsgi.py (docker/web_entrypoint.sh:3도 config.wsgi를 가리키나 어디에서도 호출되지 않음) |
| 03-django-app-top-star | port | `8000` | Medium | Procfile:2 gunicorn은 바인드 미지정(기본값 추측 안 함), docker/web_entrypoint.sh:3은 $PORT(값 없음·미사용). 배포 경로의 포트가 다를 수 있어 Medium |
| 04-django-app-zero-star | entry | `manage.py` | Medium | 후보로 검토: projectos/asgi.py(daphne 의존성 requirements.txt:11 있으나 실행 명령 없음), projectos/wsgi.py. 실행 명령 근거가 저장소에 없어 Medium |
| 05-fastapi-app-top-star | kind | `web_app` | Medium | 저장소 성격은 LangChain을 REST로 노출하는 패키지(라이브러리+CLI)이고 실제 앱은 examples/에 있어 Medium. vercel.json:3-6의 @vercel/python 배포는 가이드 목록의 함수 신호가 아니므로 세지 않음(08과 같은 기준). Vercel 설정을 함수 신호로 보면 규칙 4로 kind unknown |
| 05-fastapi-app-top-star | entry | `unknown` | Medium | 후보: langcorn/__main__.py / examples/vercel.py / examples/app.py |
| 05-fastapi-app-top-star | port | `unknown` | Medium | 후보: 8718(langcorn/__main__.py:11,14) / 3000(vercel.json:2) |
| 06-fastapi-app-zero-star | entry | `src/movienight/cli.py` | Medium | 후보: src/movienight/main.py(FastAPI app 객체 정의 파일, cli.py가 uvicorn에 넘김). 콘솔 스크립트를 한 단계 따라간 해석이라 Medium |
| 08-express-app-zero-star | kind | `web_app` | Medium | 반대 해석: vercel.json:2 "functions"와 api/*.js의 핸들러형 default export(api/index.js:22)를 함수 신호로 보면 규칙 4로 kind·entry unknown. 같은 해석을 05(vercel.json의 @vercel/python 배포)에도 적용해야 함. 두 작성자가 기준을 함께 정할 항목 |
| 08-express-app-zero-star | framework | `express` | Medium | express가 dependencies가 아닌 devDependencies에만 있음(Vercel 배포 경로에서는 미사용) → Medium |
| 08-express-app-zero-star | entry | `express.js` | Medium | Vercel 설정을 함수 신호로 보는 해석에서는 규칙 4로 unknown(후보 api/*.js). kind와 같은 쟁점이라 Medium |
| 09-node-other-top-star | kind | `unknown` | Medium | `lib http` 하위 명령이 사용자 프로젝트를 위한 로컬 게이트웨이 서버를 엶(cli/local_http.js:69). 이를 웹 신호로 보면 다른 판단 가능. 템플릿의 module.exports 함수(cli/templates/functionscript/functions/__main__.js:6)는 생성용 템플릿 |
| 09-node-other-top-star | entry | `unknown` | Medium | 후보: index.js(main) / cli/bin.js(bin) |
| 09-node-other-top-star | port | `unknown` | Medium | 후보: 8170(하위 명령 로컬 서버). '저장소 앱이 아니라 보조 기능이 여는 서버는 포트로 세지 않는다'는 기준을 적용했다. 이 기준은 가이드에 없는 작성자 기준이며 사용자 확인 후 명시함(port 판단 순서 5단계) |
| 10-node-other-zero-star | kind | `unknown` | Medium | 원격 MCP 서버를 호출하는 CLI 클라이언트. 서버 생성·listen 코드, 함수 핸들러, HTML 모두 없음. |
| 10-node-other-zero-star | entry | `unknown` | Medium | 후보: src/index.js(main) / bin/fdx.js(bin) |
| 11-python-lambda-top-star | framework | `flask` | Medium | setup.py에 install_requires가 없어 의존성 파일 근거는 없음. 로컬 테스트 모드에서만 쓰여 Medium. unknown 판단도 가능 |
| 13-node-lambda-top-star | kind | `unknown` | Medium | index.js:122의 (event, cfg, context) 서명을 함수 신호로 보면 function 가능 → 사용자 검토 필요 |
| 13-node-lambda-top-star | entry | `index.js` | Medium | 라이브러리의 main이라 '실행이 시작되는 파일'로 볼지 해석 여지 → Medium |
| 15-serverless-top-star | entry | `unknown` | Medium | 후보: modules/books/endpoints/{create,read,update,delete}.js, modules/books/functions/worker/handler.js, modules/redirects.js. package.json main(index.js)은 파일이 없음 |
| 16-serverless-zero-star | entry | `unknown` | Medium | 후보: src/handlers/{hello,addTask,getTasks,getTask,updateTask,patchTask,deleteTask}.js |
| 18-static-site-zero-star | port | `unknown` | Medium | mise.toml의 개발 서버 명령에 --listen 3000이 있음(정적 파일 미리보기용). 관례와 규칙 1이 충돌할 수 있어 Medium·사용자 검토 필요 |
| 19-python-lib-top-star | kind | `unknown` | Medium | 표 출력 라이브러리+CLI. 웹 서버·함수 핸들러·정적 HTML 신호 없음. |
| 19-python-lib-top-star | entry | `unknown` | Medium | 후보: tabulate/cli.py(콘솔 스크립트) / tabulate/__main__.py(python -m) / tabulate/__init__.py(__main__ 블록) |
| 20-python-lib-zero-star | kind | `unknown` | Medium | 유틸리티 라이브러리. 서버·함수 핸들러·HTML 신호 없음. |
