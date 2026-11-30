# ①-A 규칙 분석기 3단계 개선 — 전후 측정 (2026-11-30(월))

> **한 줄 요약**: 규칙 분석기가 놓치던 Node·serverless 패턴 3가지를 한 단계씩 고쳤고, 단계마다 같은 스크립트로 정답 일치율을 쟀다.
> ①-C 20개는 **115/120(95.8%) → 120/120(100%)**, 개선 전에 정답을 고정한 보류 7개는 **34/42(81.0%) → 42/42(100%)**, 정답이 unknown인데 값을 채운 **추측 채움은 전 단계 0건**이다.
> 단, ①-C는 빈틈을 찾는 데 쓴 세트(조정에 사용)이고 보류 세트도 같은 계열(Node·serverless)이라 **일반 프로젝트의 성능을 보증하지 않는다**(아래 한계).

## 방법 (순서가 중요하다)
1. **개선 전에** 보류 세트 7개(개선 대상 4 + 대조군 3)와 정답을 만들어 고정하고, 전후 비교 스크립트를 추가해 **기준선 커밋**을 남겼다(규칙 코드는 바꾸지 않음).
2. 규칙을 **한 가지씩** 고쳐 단계마다 커밋했다. 각 단계는 앞 단계 위에 **추가만** 하는 변경이다(코드 +15줄, +22줄 등).
3. 단계마다 같은 스크립트 `scripts/report_rule_improvement.py`(호출·네트워크 없음)로 두 세트를 쟀다.
4. ①-C는 **조정에 사용한 세트**, 보류 7개는 **조정에 쓰지 않은 세트**로 따로 보고한다(`tests/data/holdout/MANIFEST.md`).

## 결과
| 단계 | 커밋 | 바뀐 규칙 | ①-C 20개(조정에 사용) | 보류 7개(조정에 쓰지 않음) | 추측 채움 |
|---|---|---|---|---|---|
| 기준선 | `379663c` | — | 115/120 (95.8%) | 34/42 (81.0%) | 0 |
| 1단계 | `40ef17d` | Node Postgres 드라이버 `pg`·`pg-promise` 인식 | 116/120 (96.7%) | 35/42 (83.3%) | 0 |
| 2단계 | `d70751f` | `serverless.yml`의 `runtime:`으로 런타임 판정 | 117/120 (97.5%) | 36/42 (85.7%) | 0 |
| 3단계 | `794e12a` | Node 람다(`handler` 내보내기) 인식 | **120/120 (100%)** | **42/42 (100%)** | 0 |

## 단계별로 무엇을 어떻게 바꿨나
- **1단계 — Node Postgres 드라이버.** `package.json`에서 `pg`·`pg-promise`를 Postgres 드라이버로 본다. **Node 전용 표를 따로 두었다**: ①-B 검증기(`analyzer.py`)가 공유하는 `_DB_ENGINE_MARKERS`는 바꾸지 않았고(시험이 고정), `requirements.txt`의 `pg`는 Postgres로 추측하지 않는다.
  고쳐진 샘플: `express-postgres-pg`(db_engine) · 보류 `holdout-express-pg-promise`.
- **2단계 — `serverless.yml` 런타임.** `runtime:` 줄로 정한다(`nodejs*`→node, `python*`→python). **줄이 없거나 모르는 값(`provided.al2`)이거나 서로 다른 런타임이 섞이면 unknown**, 주석(`# runtime:`)은 읽지 않는다. 근거 줄을 `evidence`에 남긴다.
  고쳐진 샘플: `serverless-yml-node`(runtime) · 보류 `holdout-serverless-python-yml`.
- **3단계 — Node 람다.** 함수 파일·웹 진입점이 **둘 다 없을 때만** `index.js`·`index.mjs`·`handler.js`·`handler.mjs`에서 `exports.handler`·`module.exports.handler`·ESM `export … handler`를 찾아 `kind=function, runtime=node, entry=그 파일`로 본다. 줄 맨 앞에서 시작해야 하므로 주석·문자열 속 문구와 `handlerFoo` 같은 이름은 맞지 않는다.
  고쳐진 샘플: `node-lambda`(kind·runtime·entry 3개) · 보류 `holdout-esm-lambda`·`holdout-node-lambda-handlerjs`(각 3개).

## 새로 틀리게 채우지 않는다는 근거
- 시험 27건(`tests/test_analyzer_rules_node.py`): 새로 맞히는 것만큼 **과잉 반응을 막는 것**을 본다 — 주석·문자열 속 핸들러, 비슷한 이름, 핸들러 없는 스크립트, 웹 신호가 있으면 함수로 바꾸지 않음, 기존 함수 신호 우선, 모르거나 섞인 런타임은 unknown, Python 파일의 `pg`는 Postgres가 아님, ①-B 공유 표 불변.
- **변조 시험 14종을 모두 잡는다**(표 적용 범위·정규식 고정·순서·근거 기록 등을 일부러 깨 봄). 처음에는 2종이 변조 설계나 시험이 약해 놓쳤고, 시험을 고친 뒤 모두 잡았다.
- **사후 발견(정답은 바꾸지 않음)**: 보류 세트의 모호 대조군 `holdout-web-and-handler-export`는 웹 진입점이 `server.js`라서 Node 람다 후보 파일이 아니어서 **보호하려던 분기를 지나지 않는 약한 대조군**이었다. 같은 경우를 `index.js`로 바꾼 단위 시험으로 보강했다.

## 한계 (⬜·🟡)
- **일반화는 보증하지 못한다.** 보류 7개는 조정에 쓰지 않았지만 같은 계열(Node·serverless)에서 골랐고(고친 규칙과 같은 패밀리), 합성 샘플이다. 실제 프로젝트 폴더에서의 일치율은 재지 않았다(⬜).
- 정답은 작성자(에이전트) 초안이고 팀 확정 전이다(①-C 정답은 11-27(금) 고정본). 정경님·Moreumi 님 의견 ⬜.
- **공식 평가와의 관계**: 공식 평가(A3·A4·A5)의 제품 커밋은 `e0e1bc9`로 고정돼 있고(D-050·D-053) **이 개선 전의 규칙을 그대로 쓴다** — 영향이 없다. 다만 이 개선 이후 main의 규칙 단독 일치율이 ①-C에서 100%라 "규칙+LLM이 규칙보다 오를 여지"가 없어졌다(관찰, 🟡).
- 개선이 닿지 않는 것: 다른 언어·프레임워크(Go·Java 등), `serverless.yml`의 함수별 런타임 혼합(unknown으로 둠), `pg`가 아닌 다른 Node DB 드라이버(`postgres`·`knex` 등).

## 재현
```bash
cd code/server_guard
python3 scripts/report_rule_improvement.py      # 현재 코드의 두 세트 성적 (호출·네트워크 없음)
```
단계별 재현은 아래 커밋을 차례로 체크아웃해 같은 명령을 돌린다. 이 PR이 스쿼시 병합되면 단계 커밋은 PR 머리 참조로 받는다(`git fetch origin pull/<PR 번호>/head`, D-053과 같은 방식).
기준선 `379663c` · 1단계 `40ef17d` · 2단계 `d70751f` · 3단계 `794e12a`.
