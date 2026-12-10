# 코드만 vs 코드+AI — A5 재분석과 공개 GitHub 20개 추가 실험

작성 2026-12-05(토) · 실행·작성: Moreumi(측정 담당)와 Claude Code · 상태: **정답지 사람 검토 전** · 표기: ✅ 직접 확인 / ⚠️ 추정 / ⬜ 미확인 · 공식 평가(A5, D-076·D-087)를 바꾸지 않는 **사후 분석과 추가 실험**이며 팀 합의 전

> **한 줄 요약**: 공식 A5에서 AI 병합이 점수를 올리지 못한 것은 "AI가 쓸모없어서"라기보다 실험 구조의 영향이 컸다. 규칙이 거의 다 맞힌 합성 세트였고, 검증기가 AI의 정답도 함께 막았다. 그래서 공개 GitHub 프로젝트 20개로 다시 재 보니 AI를 더하면 75.0% → 83.6%로 올랐지만 틀린 채움도 11칸 생겼다. 검증기는 틀린 채움을 0으로 막은 대신 맞는 채움도 42칸 중 32칸을 막았다(77.8%). 현 정답 기준(v1)에서는 어느 차이도 통계적으로 유의하지 않다(p ≥ 0.125). 결과를 본 뒤 소유자가 정한 정답지 v2로 다시 채점하면(민감도 분석, 2-8) 코드만 → 코드+AI의 p가 0.146에서 0.039로 바뀐다. 호출 전 판정 규칙에 따른 판정(「가설 지지되지 않음」)은 v1·v2 모두 같다.

## 용어

| 말 | 뜻 |
|---|---|
| 코드(규칙) | 규칙 분석기 `analyzer_rules.py` |
| AI | `gpt-6-sol`. 규칙이 `unknown`으로 남긴 칸만 제안한다 |
| 검증기 | AI 제안의 근거가 실제 파일에 있고 규칙으로 확인되는지 검사해 통과한 것만 반영하는 단계(`analyzer.py`의 `merge_with_report`) |
| 6필드 | `kind`·`runtime`·`framework`·`entry`·`port`·`needs.db_engine` |
| 360칸 | 프로젝트 20개 × 6필드 × 3회 |
| 맞게 채움 / 틀리게 채움 | 규칙이 `unknown`이던 칸에 값이 들어갔을 때 정답과 같음 / 다름(정답이 `unknown`인데 값을 넣은 경우 포함) |

---

## 1부. 공식 A5 재분석 (새 호출 없음)

### 1-1. 공식 결과 ✅
| 방식 | 1회 | 2회 | 3회 | 합계 |
|---|---:|---:|---:|---:|
| 코드만 | 115 | 115 | 115 | 345/360 (95.83%) |
| 코드+AI+검증기 | 114 | 114 | 113 | 341/360 (94.72%) |

출처: [공식 평가 결과](../pr66-eval-v04-results-20261203/RESULTS.md), 제품 코드 `e0e1bc9`, 정답 11-27 고정본.

### 1-2. 점수가 오르지 않은 이유 ✅
1. **올라갈 칸이 적었다.** 규칙이 틀린 칸이 회차당 5칸(프로젝트 3개)뿐이라 AI가 완벽해도 최대 +5였다.
2. **검증기가 AI의 정답을 버렸다.**

   | 프로젝트 | 규칙이 놓친 칸 | AI 제안 | 결과 |
   |---|---|---|---|
   | `node-lambda` | kind, runtime, entry | 3칸 모두 정답과 같음 | 3회 모두 거절 |
   | `serverless-yml-node` | runtime | 정답과 같음 | 3회 모두 거절 |
   | `express-postgres-pg` | db_engine | 제안 없음 | 변화 없음 |

3. **틀린 추측 일부는 통과했다.** `ambiguous-both-signals`(정답 `unknown`)에서 `port=5000`이 3회, `framework=flask`가 1회 채택돼 4칸이 깎였다.

### 1-3. 검증기가 JS 정답을 막은 원인 ✅
고정본 검증기를 샘플에 직접 돌려 확인했다.
- JS 파일은 `const x = require("...")`, `const app = express()`, `app.listen(숫자)` 세 형태만 인정한다. 다른 줄이 하나라도 있으면 **파일 전체의 근거를 버린다**(`_javascript_facts`, 코드 주석: "A line match inside an unknown scope is not proof of a top-level ... binding").
- 그래서 `exports.handler = async (event) => {`는 최상위에 있어도 인정되지 않는다. `serverless.yml`은 `functions:`만 읽고 `runtime: nodejs20.x`는 읽지 않는다.
- 보수적으로 설계된 것이며 버그로 보기보다는 **AI의 이득을 제한한 설계 조건**이다. 현재 `main`의 검증기도 같은 결과를 낸다(규칙 분석기는 이후 D-062로 이 샘플들을 맞히게 됨).

### 1-4. 같은 응답을 검증기 없이 다시 채점 ⚠️ 사후 분석
저장된 응답(12-03 실행)을 그대로 쓰고 검증기만 뺐다. 위 두 줄이 공식 점수와 같게 재현돼 채점 방식을 확인했다.

| 정답 기준 | 코드만 | 코드+AI(검증기 없음) | 코드+AI+검증기 |
|---|---:|---:|---:|
| 11-27 고정본(공식) | 345 | 345 (맞게 12 · 틀리게 12) | 341 (맞게 0 · 틀리게 4) |
| 12-04 수정본([D-093](../../docs/01_canonical/결정-기록.md)) | 327 | 345 (맞게 21 · 틀리게 3) | 325 (맞게 1 · 틀리게 3) |

- 공식 정답으로는 검증기를 빼도 코드만과 같다. 수정 정답으로는 검증기 없는 쪽이 18칸 높다. **정답 기준에 따라 결론이 달라진다.**
- 부호 검정: 가장 큰 차이(수정 정답, 코드만 → 코드+AI)도 4개 개선·0개 악화로 p=0.125.
- D-093 정답은 AI 실행 다음 날 확정됐고 공식 결과는 다시 계산하지 않기로 돼 있어, 이 표는 참고용이다.

---

## 2부. 공개 GitHub 20개 추가 실험 (2026-12-05)

### 2-1. 무엇을 재나
규칙이 `unknown`을 많이 남기는 처음 보는 프로젝트에서 AI가 빈칸을 더 맞게 채우는지, 검증기가 그 결과를 어떻게 바꾸는지.

### 2-2. 샘플과 비교 방법 ✅
| 항목 | 내용 |
|---|---|
| 바꾼 것 | 조건 3개: A 코드만 / B 코드+AI(형식이 맞는 제안을 `unknown` 칸에 그대로) / C 코드+AI+검증기 |
| 똑같이 둔 것 | 제품 코드 `e0e1bc9`(공식 A5와 같은 분석기·프롬프트·검증기), 모델 `gpt-6-sol`, 요청 형식, 6필드, 3회. **B와 C는 같은 응답을 쓴다** |
| 샘플 | 공개 GitHub 20개 — 유형 10개 × (별 최상위 1개 + 별 0개 1개), MIT, fork·archived 제외, 커밋 고정. 검색 결과에서 조건을 처음 만족한 것을 선택 |
| 정답 | 별도 Claude 스레드가 분석 결과를 보지 않고 작성한 문서 기준 정답지. 호출 전 해시 고정(12-05 00:58 KST) |

### 2-3. 사전 가설
규칙이 `unknown`으로 남긴 칸에서, 코드+AI는 코드만보다 맞힌 칸이 많다.

### 2-4. 판정 규칙(호출 전 고정)
B 또는 C가 A보다 유의하게 높고(프로젝트 단위 부호 검정, 양측 p<0.05) 틀린 채움이 늘지 않을 때만 "AI가 낫다".

### 2-5. 결과 ✅
| 조건 | 1회 | 2회 | 3회 | 합계 | 맞게 채움 | 틀리게 채움 |
|---|---:|---:|---:|---:|---:|---:|
| A 코드만 | 90 | 90 | 90 | **270/360 (75.0%)** | – | – |
| B 코드+AI | 100 | 102 | 99 | **301/360 (83.6%)** | 42 | 11 |
| C 코드+AI+검증기 | 94 | 93 | 93 | **280/360 (77.8%)** | 10 | 0 |

| 비교 | 개선 | 악화 | 동일 | p |
|---|---:|---:|---:|---:|
| A → B | 9 | 3 | 8 | 0.146 |
| B → C | 4 | 9 | 7 | 0.267 |
| A → C | 4 | 0 | 16 | 0.125 |

- **판정: 가설 지지되지 않음.** 방향은 B·C 모두 A보다 높지만 유의하지 않고, B는 틀린 채움이 늘었다.
- 검증기 거절 90건: 근거 불인정 69 · JS 해석 불가 18 · 입력 불완전 3.
- 회차당 정답 `unknown` 63/120칸, 코드가 틀린 칸 30칸.
- 응답 60건 모두 `gpt-6-sol`, 690,935토큰. 별도로 이전 키의 지출 한도 초과(429) 2건은 응답 없이 기록만 남김(같은 슬롯을 새 키로 다시 받아 빠진 칸 없음).

### 2-6. 결과를 어떻게 말할 수 있는가
- 틀린 채움 11칸의 내용(#260 검토): 후보가 둘 이상이라 정답이 `unknown`인 칸에서 하나를 고른 경우 9칸(01 port 2 · 05 port 3 · 09 port 1 · 19 entry 3), 명백한 오답 2칸(19 kind `function`). 검증기는 11칸 모두 거절했다.

- 말할 수 있는 것: "공개 프로젝트 20개에서 AI를 더하면 맞힌 칸이 늘었지만 틀린 답도 함께 들어왔고, 검증 절차는 틀린 답을 모두 막는 대신 맞는 답 대부분도 막았다. 현 정답 기준에서는 어느 차이도 이 표본에서 통계적으로 유의하지 않다."
- 함께 말할 것: "정답 해석에 따라 코드만 → 코드+AI의 p가 0.146에서 0.039로 바뀐다(사후 기준, 2-7). 호출 전 판정 규칙으로는 어느 쪽이든 가설이 지지되지 않는다."
- 말할 수 없는 것: v2의 p=0.039를 근거로 한 「유의하게 나왔다」, "AI가 낫다/못하다"의 일반화, 공식 A5 결과의 변경, 현재 `main` 제품의 성능.

### 2-7. 민감도 분석 — 정답지 v2 (사후 수정) ⚠️
결과를 본 뒤 #260 검토에서 정답 해석 쟁점 세 가지가 나왔고, 소유자(`jh3779`)가 2026-12-05(토) 정했다. 기준은 [`answer_guide_v2.md`](answer_guide_v2.md)의 「v2 보탬」, 바뀐 6칸과 근거는 [`answers/ai_answers_v2_changes.md`](answers/ai_answers_v2_changes.md)에 있다.
- A. 다른 플랫폼의 서버리스 배포 설정(`vercel.json`)도 함수 신호로 본다 → 05·08 kind, 08 entry를 `unknown`
- B. entry에 `bin`·`project.scripts`를 실행 근거로 넣는다 → 09·10·19 entry에 값. **근거 대조 검토(GPT-6 Astra, 피평가 모델과 같은 제공사)가 제안하고 소유자가 채택했으며, 피평가 모델 점수를 올리는 방향이다.**
- C. 포트 관례를 가이드에 명시(값 변화 없음, 09 port 사유만 정정)

같은 응답(새 호출 없음)으로 다시 채점했다(`tools/score_versions.py`, 출력 [`run/score_v1_v2.txt`](run/score_v1_v2.txt)).

| 조건 | v1 합계(주 결론) | v2 합계(민감도) | v2 맞게 / 틀리게 채움 |
|---|---:|---:|---:|
| A 코드만 | 270 (75.0%) | 261 (72.5%) | – |
| B 코드+AI | 301 (83.6%) | 297 (82.5%) | 44 / 9 |
| C 코드+AI+검증기 | 280 (77.8%) | 271 (75.3%) | 10 / 0 |

| 비교 | v1 p | v2 p |
|---|---:|---:|
| A → B | 0.146 (개선 9 · 악화 3) | 0.039 (개선 10 · 악화 2) |
| B → C | 0.267 | 0.092 |
| A → C | 0.125 | 0.125 |

- **정답 해석에 따라 코드만 → 코드+AI의 p가 0.146에서 0.039로 바뀐다.** v2에서 p가 0.05 아래로 내려가지만, 결과를 본 뒤 정한 기준이므로 「유의하게 나왔다」고 쓰지 않는다(소유자 지시).
- 호출 전 판정 규칙(「틀린 채움이 늘지 않을 때만」)에 따른 판정은 v1·v2 모두 **「가설 지지되지 않음」**이다(v2에서도 틀린 채움 9칸).
- 공식 A5(D-076·D-087)와는 별개다.

### 2-8. 한계
- 정답지를 AI(Claude)가 썼고 **사람 검토가 없다**. 작성 스레드가 스스로 정한 해석(entry·port 판단 순서, `vercel.json`을 함수 신호로 보지 않음, 보조 서버 포트 제외)은 팀 결정 전 ⬜.
- 결과가 갈린 프로젝트가 최대 12개라 검정력이 낮다.
- 큰 저장소는 파일 20개·60KB 제한으로 일부만 AI에 전송됐다.
- 이 분석을 한 대화는 호출 전 점검에서 규칙 결과를 봤다. 정답 작성에는 관여하지 않았다.
- 08번(`jarif87/github-stats`)은 `LICENSE`의 저작권자가 `ryo-ma`이고 README에도 `ryo-ma`가 나온다. GitHub 포크 표시는 없고 생성일이 2026-12-03이어서, 다른 프로젝트를 복사한 저장소로 보인다 ⚠️. 「fork 제외」·「별 0개」 선정 취지와 어긋날 수 있다(#260 검토).
- 정답지 검토(#260)는 두 갈래 모두 AI 보조 검토였다(독립 답안 대조는 정답 작성 모델과 같은 계열, 근거 대조는 피평가 모델과 같은 제공사). **사람 검토는 아직 없다** ⬜.

---

## 종합

| 질문 | 답 |
|---|---|
| 공식 A5에서 AI가 못 이긴 이유는? | 규칙이 거의 다 맞힌 합성 세트였고, 검증기가 AI의 정답 4칸을 막고 틀린 추측 4칸은 통과시켰다 |
| 검증기가 결과에 영향을 주나? | 준다. AI를 더한 쪽에만 작용하며, 틀린 답과 맞는 답을 함께 거른다 |
| 처음 보는 프로젝트에서는? | (v1, 주 결론) AI를 더하면 점수는 오르는 방향이지만 유의하지 않고, 검증기 없이는 틀린 답이 늘어난다 정답 해석(v2)에 따라 p가 0.146 → 0.039로 바뀌지만 사후 기준이고, 판정은 그대로다 |
| 다음에 할 일 | ① 정답지 사람 검토(결과가 갈린 칸부터) ② 해석 항목을 팀 이슈에서 확정 ③ 확정 정답으로 재채점(추가 호출 불필요) ④ 유의성을 원하면 프로젝트 수 확대 ⑤ 검증기가 `exports.handler`·`runtime:` 등을 읽도록 개선할지 결정 |

## 파일

| 파일 | 내용 |
|---|---|
| [`selection.json`](selection.json) | 20개 저장소, 고정 커밋, 선정 조건(검색어·순위) |
| [`answer_guide.md`](answer_guide.md), [`answer_template.csv`](answer_template.csv), [`answer_guide_v2.md`](answer_guide_v2.md) | 정답 작성 안내(판단 규칙·프로젝트별 링크)와 빈 양식 |
| [`answers/ai_answers.csv`](answers/ai_answers.csv) | **채점에 쓴 정답지**(문서 기준) |
| [`answers/ai_answers_v2.csv`](answers/ai_answers_v2.csv), [`answers/ai_answers_v2_changes.md`](answers/ai_answers_v2_changes.md) | 정답지 v2(사후 수정, 민감도 분석용)와 바뀐 6칸·근거·해시 |
| [`answers/ai_answer_evidence.md`](answers/ai_answer_evidence.md) | 120칸의 근거(고정 커밋 줄 링크·원문·확신도) |
| [`answers/ai_answer_validation.md`](answers/ai_answer_validation.md) | 정답지 집계와 확신도 Medium 26칸 목록 |
| [`answers/ai_answer_prompt.md`](answers/ai_answer_prompt.md) | 정답 작성 스레드에 보낸 요청문 |
| [`run/plan_frozen.json`](run/plan_frozen.json) | 호출 전 고정한 계획과 정답지 해시 |
| [`run/rule_preflight.json`](run/rule_preflight.json) | 호출 전 점검(규칙 결과·전송 파일·비밀값 패턴) |
| [`run/ledger_export.json`](run/ledger_export.json) | 호출 62건(응답 60·거절 2). 응답 원문과 근거 인용문은 빼고 `response_sha256`만 남김 — 원본 로컬 원장 SHA-256 `6973fb5de32ef05c81bdb1ffced2da58c31c315480587231e68046441faf18d8` |
| [`run/score.txt`](run/score.txt), [`run/score_v1_v2.txt`](run/score_v1_v2.txt) | 채점 출력(v1), v1·v2 나란히 채점 |
| [`tools/`](tools/) | 수집(`collect.py`·`fetch.py`)·점검(`preflight.py`)·안내(`files.py`·`guide.py`)·호출(`run_calls.py`)·채점(`score_gh20.py`)·A5 재채점(`a5_replay_*.py`)·v1·v2 채점(`score_versions.py`). **실행한 그대로**(단, `run_calls.py`는 실행 뒤 오류 메시지의 프로젝트 ID 가림 한 곳만 고침, #260)이며 작업 폴더 기준 상대 경로(`frozen/` = `e0e1bc9` 압축 해제본 등)를 쓴다 |

### 재현 방법
- 정답지·`selection.json`·`answer_guide.md`의 해시(`run/plan_frozen.json`)는 **CRLF 줄 끝 기준**이다. 저장소에는 LF로 저장되므로, 비교 전에 줄 끝을 CRLF로 바꾼다(그대로 두면 `score_gh20.py` 5번 줄 `assert`에서 멈춘다).
- 스크립트는 실행 당시 폴더 구조를 쓴다: `answers/ai_answers.csv` → `ai_answers.csv`, `run/ledger_export.json` → `run/ledger.jsonl`(한 줄에 레코드 하나)로 놓고 실행한다. 공개본 기록에는 근거 인용문이 빠져 있어 채점(`score_gh20.py`)은 되지만 검증기 재실행은 되지 않는다.
- 기록의 OpenAI 프로젝트 ID는 `proj_<PROJ>`로 가렸다(#260 검토 1).

### 표본 저장소의 라이선스와 출처
인용한 코드는 모두 아래 고정 커밋의 원본이며, 20개 모두 `LICENSE`가 MIT 허락 문구다(받아 둔 원본에서 확인 ✅, 법률 검토 아님).

| # | 저장소 | 저작권자(`LICENSE`) |
|---|---|---|
| 01 | [hackersandslackers/flask-blueprint-tutorial](https://github.com/hackersandslackers/flask-blueprint-tutorial/tree/468023f8f438088b5ffa7b61c9e4d8e87e35d6aa) | Hackers and Slackers |
| 02 | [aybarsDevHope/PythonCLIAndStoreProject](https://github.com/aybarsDevHope/PythonCLIAndStoreProject/tree/8d9ce0028957825eed2a370a88f23a7b5e79cd8f) | Aybars Alper |
| 03 | [HackSoftware/Django-Styleguide-Example](https://github.com/HackSoftware/Django-Styleguide-Example/tree/a70ef43d7df03706c1211d4fcfd70b4b0120ba1e) | HackSoft |
| 04 | [karangupta12-stack/DevPulse](https://github.com/karangupta12-stack/DevPulse/tree/4c390db2e5feaed8a27818c17ca195cadfdee056) | Karan Gupta |
| 05 | [msoedov/langcorn](https://github.com/msoedov/langcorn/tree/f7fde47ee609c0623e7cc629eb01348bde3cf9c1) | Alexander Miasoiedov / Myasoedov |
| 06 | [nbomers/movienight](https://github.com/nbomers/movienight/tree/1ffe8a7e4db2a09eae3a43808ac948b510dd1dec) | Noah Bomers |
| 07 | [hagopj13/node-express-boilerplate](https://github.com/hagopj13/node-express-boilerplate/tree/179ae84efec61b14206d0305d941daed6c6d07f9) | Hagop Jamkojian |
| 08 | [jarif87/github-stats](https://github.com/jarif87/github-stats/tree/c95a2904cf222097446bacc41fff9b9c1c5e126c) | ryo-ma |
| 09 | [acode/cli](https://github.com/acode/cli/tree/88dce0f58f60c48c1423d8ceb595a228a10b4344) | Polybit Inc. |
| 10 | [financedistrict-platform/fd-agent-wallet-cli](https://github.com/financedistrict-platform/fd-agent-wallet-cli/tree/3246579131789cb7acc617878029dae7554027e3) | Finance District |
| 11 | [anjishnu/ask-alexa-pykit](https://github.com/anjishnu/ask-alexa-pykit/tree/a47c278ca7a60532bbe1a9b789f6c37e609fea8b) | Anjishnu Kumar |
| 12 | [Jashanpreet2408/aws-cloudwatch-alert-parser](https://github.com/Jashanpreet2408/aws-cloudwatch-alert-parser/tree/456cfbce3791ba9aea44e2451b583a637181ca83) | Jashanpreet Singh |
| 13 | [jeremydaly/lambda-warmer](https://github.com/jeremydaly/lambda-warmer/tree/2b247a007aea8397fd4007e69e7bada943257dbe) | Jeremy Daly |
| 14 | [gilbertchiao/aws-rds-health-monitor](https://github.com/gilbertchiao/aws-rds-health-monitor/tree/3aa72f2d09d41a3949da25d16fa81b3b29ba3138) | Shih-Hao Chiao (Gilbert Chiao) |
| 15 | [msfidelis/serverless-architecture-boilerplate](https://github.com/msfidelis/serverless-architecture-boilerplate/tree/96b924b1bbea676b78aedb0d7220c9b550dc256b) | Matheus Fidelis |
| 16 | [Stilpz/aws-lambda-crud-nodejs](https://github.com/Stilpz/aws-lambda-crud-nodejs/tree/bb50ee23571136f28505690c2a9885e0557677ed) | Stiven Danilo López Cardona |
| 17 | [MarketingPipeline/Simply-Docs](https://github.com/MarketingPipeline/Simply-Docs/tree/b50d2a8bf2528af6fa8aaf891d8668348d38f477) | MarketingPipeline |
| 18 | [TomasHutnan/drill](https://github.com/TomasHutnan/drill/tree/0746ae2e9c159506517bdb277a5e1fe7db4cba13) | Tomáš Hutňan |
| 19 | [astanin/python-tabulate](https://github.com/astanin/python-tabulate/tree/268615a5c27dc40e5c22454c07b44d5c50410da0) | Sergey Astanin and contributors |
| 20 | [Winipedia/winiutils](https://github.com/Winipedia/winiutils/tree/5d85a5b9449446e44151fb1c4eafd2c6a00c921a) | Winipedia |

채점에 쓰지 않은 실행 기준 정답지(`ai_answers_practical.csv`)는 올리지 않았다(호출 전 결정: 기본 채점은 문서 기준만).
