# 시작 에이전트 분석·설계 평가

지표 정의·시험지·결과·해석은 [시작 에이전트 평가지표 v01](../../../docs/05_execution/시작-에이전트-평가지표-v01-20261202.md)에 있다. 이 폴더에는 그 문서가 쓰는 시험지·실행기·결과를 둔다. 모든 입력은 합성이며 실제 사용자 프로젝트는 외부로 보내지 않는다.

| 파일 | 내용 |
|---|---|
| `fixtures/projects/` · `fixtures/answer_key.json` | 분석 시험지: 합성 프로젝트 5개와 8필드 정답, 설계 검증 V01~V05·X01~X05 기대 판정 |
| `fixtures/design_cases.json` | 설계 제안 시험지: 사례 6개의 입력 프로필·사용자 요구·정답·채점 기준 |
| `run_eval.py` | 결정적 실행(LLM 없음): 규칙 분석 40필드 + 설계 검증 10건 |
| `llm_call.py` | LLM 실행기 공용 호출: 팀 `llm_arm.Chat`으로 호출 상한(`--max-calls`)·감사 기록·응답의 실제 모델 기록 |
| `run_llm_eval.py` | 분석 규칙+LLM 병합 측정(같은 입력 3회). 호출 전에 파일 수집을 먼저 점검한다 |
| `run_design_eval.py` | 설계 제안 참조 프롬프트 측정(3회) + 같은 제안을 `design_to_plan`으로 검증 |
| `results/` | 2026-12-01 실행 결과와 12-02 재측정(설계 15회 유효, 분석 12회는 입력 누락으로 무효), 감사 기록 `llm-audit.jsonl`. 12-01 분석 LLM 원자료는 `../results/llm-evaluation-20261201T135804Z.jsonl` |

```bash
cd code/server_guard
PYTHONPATH=src python evaluation/run_eval.py                      # 키 불필요
PYTHONPATH=src python -m pytest tests/test_start_eval_cases.py    # 정답·기록 결과 고정 시험, 키 불필요
```

LLM 실행기(`run_llm_eval.py`, `run_design_eval.py`)는 실제 API를 호출한다. 키는 본인 환경 변수 `OPENAI_API_KEY`에만 두고, 모델을 고정하며, **`--max-calls`로 실행 전에 상한을 정해야 한다**(필수). 상한은 감사 기록 파일(`--audit-log`, 기본 `results/llm-audit.jsonl`)에 이미 있는 호출 수부터 이어 센다. 설계 평가는 6개 사례 × 3회로 신규 호출 18회가 필요하다. 기본 감사 기록의 기존 호출 27회를 포함해 상한을 계산하므로, 같은 파일을 이어 쓸 경우 실행 직전 기록 수를 확인해 `기존 호출 수 + 18`로 `--max-calls`를 정한다. 현재 27회 기준 설계 평가 명령은 `--max-calls 45`다. 신규 18회는 소유자가 2026-12-19에 누적 상한 45회까지 사전 승인했다. 기존 기록과 신규 18회의 합이 45회를 넘으면 다시 승인받는다. [소유자 승인](https://github.com/jh3779/cpc/pull/338#issuecomment-7857661040) 남은 횟수가 이번 실행에 필요한 호출 수보다 적으면 **호출 전에** 중단한다. 감사 기록에는 호출마다 UTC 시각·요청 모델·응답의 실제 모델·프롬프트 SHA-256(분석 측정은 파일 내용의 비밀값 모양을 `<redacted>`로 가린 뒤 실제로 보낸 프롬프트의 해시. 시험지에 가릴 것이 있으면 사전 점검이 호출 전에 멈춘다)·사용량이 남는다(시험지는 합성이라 프롬프트·응답 원문도 남는다. 키는 남지 않는다).

```bash
# OPENAI_API_KEY는 본인 환경 변수. 분석은 Linux에서 돌릴 것(Windows OneDrive 폴더에서는 파일 검사가 어긋날 수 있어 호출 전 점검이 멈춘다)
PYTHONPATH=src python evaluation/run_llm_eval.py    --model <모델> --max-calls <상한>
PYTHONPATH=src python evaluation/run_design_eval.py --model <모델> --max-calls 45  # 현재 감사 기록 27회 기준
```
