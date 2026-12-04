# 보류 세트(holdout) — ①-A 규칙 분석기 개선의 전후 비교용

**이 7개 샘플과 정답은 규칙 분석기(`analyzer_rules.py`)를 고치기 전에 만들고 고정했다**(2026-11-30(월) 밤, 개선 전 기준선 커밋). 정답은 코드를 보고 맞춘 것이 아니라 먼저 적었다.
①-C 20개(`tests/data/projects/`)는 개선할 빈틈을 찾는 데 쓴 세트라 **조정에 사용한 세트**이고, 이 보류 세트는 **조정에 쓰지 않은** 세트다. 둘을 따로 보고한다.

| 샘플 | 역할 | 보는 것 |
|---|---|---|
| holdout-express-mysql2 | 대조군(이미 맞음) | 개선 뒤에도 그대로 맞아야 한다(회귀 감시) |
| holdout-express-pg-promise | 개선 대상 | `pg`가 아닌 다른 Postgres 드라이버(`pg-promise`) |
| holdout-esm-lambda | 개선 대상 | ESM 문법 `export const handler` (`index.mjs`) |
| holdout-node-lambda-handlerjs | 개선 대상 | 다른 파일 이름·내보내기 `module.exports.handler` (`handler.js`) |
| holdout-serverless-python-yml | 개선 대상 | `serverless.yml`의 `runtime: python3.12` |
| holdout-node-script-no-handler | 음성 대조군 | 핸들러가 없으면 함수로 **추측하지 않는다**(추측 채움 0건) |
| holdout-web-and-handler-export | 모호 대조군 | 웹 신호가 있으면 함수로 바꾸지 않는다 |

한계: 합성 샘플 7개라 일반 프로젝트의 결과로 읽을 수 없고, 개선 대상 4개는 고친 규칙과 같은 계열(Node·serverless)이다. 정답은 작성자(에이전트) 초안이었고 **2026-12-04(금) D-093으로 팀 확정**했다 — 독립 검토 이견 2개 샘플을 반영: `holdout-serverless-python-yml`의 entry `serverless.yml` → `unknown`(가리키는 `app.py`가 없다), `holdout-web-and-handler-export`의 kind `web_app` → `unknown`·entry `server.js` → `unknown`(같은 파일에 웹·함수 신호 — S0 정답 작성 관례 ④). 정답 파일 해시(위와 같은 방식, `holdout/expected/*.json` 7개): 11-30 고정본 `c0d9cae3fb8083a66bd767d5b757af44a3f5567f2ca70638decaa86469ec2729` → D-093 팀 확정 `e29361d67b84e6a6c08c54c2a7dbfae1c38570e636630780b601d648af58b499`(`main` `95d1a96`). 분석기는 고치지 않았고 **재평가 결과 39/42 = 92.9%, 추측 채움 3건**(위 표의 「모호 대조군」은 이제 분석기가 틀리는 샘플이다).
재현: `python3 scripts/report_rule_improvement.py` (code/server_guard 안에서) — 개선 전 커밋에서 돌리면 기준선, 개선 뒤 커밋에서 돌리면 개선 결과가 나온다.

사후 발견(2026-11-30(월) 밤, 정답은 바꾸지 않음): `holdout-web-and-handler-export`의 웹 진입점이 `server.js`인데 이 파일은 Node 람다 후보 파일 목록(`index.js`·`index.mjs`·`handler.js`·`handler.mjs`)에 없어서, **이 모호 대조군은 우리가 보호하려던 분기를 지나지 않는 약한 대조군**이다. 같은 경우를 `index.js`로 바꾼 단위 시험(`tests/test_analyzer_rules_node.py`)으로 보강했다.
