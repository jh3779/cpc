# ①-C 평가 세트 — 정답 고정

S0(`docs/01_canonical/S0-시작-구현-인터페이스-성공기준-20261125.md`) 결정 6·측정 규칙에 따라,
①-B(LLM) 결과를 보기 전에 아래 20개 샘플의 `expected.json`을 고정한다.

**고정 시각: 2026-11-27(금) 01:18 KST** (jeonggyoungkim, ①-A 구현 완료 뒤·①-B 착수 전)

**팀 확정·재평가: 2026-12-04(금)** ([D-093](../../../../docs/01_canonical/결정-기록.md)) — 소유자 지시(「팀 확정으로 진행」)로 정답을 확정하면서, 분석기 코드·점수를 보지 않은 독립 검토의 이견을 소유자 선택(「독립 검토 정답으로 재평가」)대로 반영했다. 바꾼 칸(채점 필드 6칸 + 비채점 2칸):

| 샘플 | 필드 | 11-27 고정본 | 팀 확정 | 이유(S0 정답 작성 관례) |
|---|---|---|---|---|
| flask-mysql-dockerfile | port | 8080 | unknown | `app.py`에 서버를 여는 코드가 없고 8080은 `EXPOSE`뿐(①) |
| serverless-yml-node | entry | serverless.yml | index.js | 설정 파일이 아니라 `handler: index.handler`가 가리키는 파일(②), `node-lambda`와 같게 |
| ambiguous-both-signals | runtime·framework | unknown·unknown | python·flask | 파일이 모두 파이썬이고 `requirements.txt`에 flask(③), kind·entry는 그대로 unknown |
| partial-web-no-entry | runtime·framework | unknown·unknown | python·flask | `requirements.txt`의 flask(③), kind·entry·port는 그대로 unknown |
| empty-folder · unrecognized-misc | needs.db(비채점) | none | unknown | 근거 파일이 없다(⑤) |

정답 파일 해시(`scripts/report_analyzer_eval.py`의 「MANIFEST 해시」와 같은 방식 — `expected/*.json`을 파일 이름 순서로 이어 붙인 SHA-256): **11-27 고정본 `ca858a3a194d8c4f6e29ef62ed0ff3e06219b393c6b569d4c97d548c7c92083b`** → **D-093 팀 확정 `61a8502d25e937207792c55efe095c4cc59aedc37e3cee767e3f7dd8ffc2503d`**(`main` `95d1a96`, 2026-12-04 기록).

재평가 결과(분석기 `analyzer_rules.py`는 고치지 않음): **A1 114/120 = 95.0%(≥90% 충족), 추측 채움 1건(flask-mysql-dockerfile port) → 0건 기준 불합격**, A2 4/4. 11-27 고정본 기준 값(120/120)은 그때의 기록으로 남긴다. ①-B 공식 평가(A3·A4·A5, D-087)는 D-033대로 11-27 고정본으로 채점한 결과이며 다시 계산하지 않았다.

이후 바꾸면 "재평가"로 기록한다(결정 기록에 남길 것).

## 샘플 목록 (20개, 후퇴선 12개)

| # | 폴더명 | kind | 비고 |
|---|---|---|---|
| 1 | `flask-postgres-basic` | web_app | 코드에 `app.run(port=...)`로 포트 직접 지정 |
| 2 | `flask-mysql-dockerfile` | web_app | 포트는 `Dockerfile EXPOSE`로만 |
| 3 | `django-postgres` | web_app | `manage.py` 진입, 포트 불명(장고 기본 포트 추측 금지) |
| 4 | `fastapi-nodb-docker` | web_app | 포트는 `Dockerfile EXPOSE` |
| 5 | `flask-nodb-wsgi` | web_app | `wsgi.py` 진입, 포트 불명 |
| 6 | `express-mysql` | web_app | `server.js` + `app.listen(4000)` |
| 7 | `express-mongo` | web_app | `mongoose` 의존성(nosql) |
| 8 | `express-postgres-pg` | web_app | **알고 넣은 빈틈**(고정 당시): `pg` 드라이버를 분석기가 postgres로 인식하지 못했다 — D-062 1단계로 해소, 지금은 회귀 fixture |
| 9 | `lambda-basic` | function | `lambda_function.py` + `lambda_handler` |
| 10 | `lambda-with-deps` | function | 함수인데 `requirements.txt`에 psycopg2(RDS 붙는 람다) |
| 11 | `serverless-handler` | function | `handler.py` |
| 12 | `serverless-yml-node` | function | **알고 넣은 빈틈**(고정 당시): `serverless.yml`의 `runtime: nodejs20.x`를 읽지 않아 runtime이 unknown으로 나왔다 — D-062 2단계로 해소 |
| 13 | `node-lambda` | function | **알고 넣은 빈틈**(고정 당시): 함수 신호 목록이 `.py`/`.yml`만 가정해 node 람다(`index.js`)를 아예 인식하지 못했다 — D-062 3단계로 해소 |
| 14 | `static-plain-html` | static_site | html·css만 |
| 15 | `static-with-favicon` | static_site | html·css + `favicon.ico` |
| 16 | `static-many-pages` | static_site | html 여러 개 |
| 17 | `empty-folder` | unknown | 빈 폴더 |
| 18 | `ambiguous-both-signals` | unknown | 웹앱·함수 신호 동시 존재 |
| 19 | `unrecognized-misc` | unknown | `.md`·`.txt`만, 아무 신호 없음 |
| 20 | `partial-web-no-entry` | unknown | `requirements.txt`만 있고 진입 파일 없음 |

DB 사용 샘플: 1·3·6·7·8·10번(6개, 결정 6의 "3개 이상" 충족).
A2(모호·미지원 100% unknown) 대상: 17·18·19·20번.

8·12·13번은 **정답을 고정한 당시** `analyzer_rules.py`가 틀리게 답할 것을 알고도 넣은 샘플이다 — A1 실제 정확도를
정직하게 재려고 의도적으로 포함했다(채점 결과가 틀리게 나오는 게 이 샘플들의 목적이었다).
**2026-11-30(월) 밤 D-062의 규칙 개선으로 현재 분석기는 이 세 샘플을 맞힌다**(①-C 115/120 → 120/120) — 지금은 회귀 fixture이고, 개선 전 수치(95.8%)는 개선 전 커밋 `379663c`의 기록이다. 정답 파일은 바꾸지 않았다.
