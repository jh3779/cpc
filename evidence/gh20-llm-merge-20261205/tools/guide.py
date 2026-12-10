import json,pathlib,sys,urllib.parse
exec(open('tools/files.py',encoding='utf-8').read().split('for s in sel:')[0])
dst=pathlib.Path(sys.argv[1])
HEAD='''# 정답 작성 안내 (AI 호출 전에 작성)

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

## 애매할 때
후보가 둘 이상(예: `examples/` 안의 앱, postgres와 mysql 모두 지원)이어서 하나로 못 정하면 `unknown`으로 쓰고 메모에 후보를 남깁니다. 두 작성자가 따로 쓴 뒤 다른 칸만 함께 정합니다.

## 프로젝트별로 열어 볼 파일
파일 이름만 보고 고른 출발점이며 정답을 뜻하지 않습니다. 목록 밖의 파일도 확인하세요.
'''
out=[HEAD]
for s in sel:
    root=pathlib.Path('gh20',s['id'])
    fs=[p.relative_to(root).as_posix() for p in root.rglob('*') if p.is_file()]
    fs=[f for f in fs if not any(x in f.split('/') for x in('node_modules','test','tests','.git','vendor'))]
    key=lambda f:(f.count('/'),f)
    pick=lambda c,n:sorted([f for f in fs if c(f.split('/')[-1].lower())],key=key)[:n]
    link=lambda f:f"[{f}](https://github.com/{s['repo']}/blob/{s['sha']}/{urllib.parse.quote(f)})"
    out.append(f"\n### {s['id']}\n[{s['repo']} 전체 보기](https://github.com/{s['repo']}/tree/{s['sha']})")
    for label,l in (('의존성',pick(lambda b:b in DEP,4)),('설정·실행',pick(lambda b:b in CFG or ('settings' in b and b.endswith('.py')),5)),('시작 파일 후보',pick(lambda b:ENT.match(b),6)),('설명(참고)',pick(lambda b:b=='readme.md',1))):
        out.append(f"- {label}: "+(' · '.join(map(link,l)) if l else '해당 이름의 파일 없음 → 전체 보기에서 확인'))
(dst/'answer_guide.md').write_text('\n'.join(out)+'\n',encoding='utf-8')
print('ok')
