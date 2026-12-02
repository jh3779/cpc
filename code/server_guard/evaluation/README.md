# 시작 에이전트 분석·설계 평가

지표 정의·시험지·결과·해석은 [시작 에이전트 평가지표 v01](../../../docs/05_execution/시작-에이전트-평가지표-v01-20261202.md)에 있다. 이 폴더에는 그 문서가 쓰는 시험지·실행기·결과를 둔다. 모든 입력은 합성이며 실제 사용자 프로젝트는 외부로 보내지 않는다.

| 파일 | 내용 |
|---|---|
| `fixtures/projects/` · `fixtures/answer_key.json` | 분석 시험지: 합성 프로젝트 5개와 8필드 정답, 설계 검증 V01~V05·X01~X05 기대 판정 |
| `fixtures/design_cases.json` | 설계 제안 시험지: 사례 5개의 입력 프로필·사용자 요구·정답·채점 기준 |
| `run_eval.py` | 결정적 실행(LLM 없음): 규칙 분석 40필드 + 설계 검증 10건 |
| `run_llm_eval.py` | 분석 규칙+LLM 병합 측정(같은 입력 3회) |
| `run_design_eval.py` | 설계 제안 참조 프롬프트 측정(3회) + 같은 제안을 `design_to_plan`으로 검증 |
| `results/` | 2026-12-01 실행 결과. 분석 LLM 원자료는 `../results/llm-evaluation-20261201T135804Z.jsonl` |

```bash
cd code/server_guard
PYTHONPATH=src python evaluation/run_eval.py                      # 키 불필요
PYTHONPATH=src python -m pytest tests/test_start_eval_cases.py    # 정답·기록 결과 고정 시험, 키 불필요
```

LLM 실행기(`run_llm_eval.py`, `run_design_eval.py`)는 실제 API를 호출한다. S0 6절의 실제 API 시험 규칙을 따른다. 키는 본인 환경 변수 `OPENAI_API_KEY`에만 두고, 모델을 고정하며, 호출 전에 승인 상한을 확인한다. 이 두 실행기는 팀 `Chat`의 호출 상한·감사 기록을 쓰지 않으므로, 실행 전에 호출 수(각 15회)를 직접 확인해야 한다. 호출마다 UTC 시각·모델·프롬프트 해시·지연·토큰을 JSONL에 남긴다. 프롬프트 원문과 키는 남기지 않는다.
