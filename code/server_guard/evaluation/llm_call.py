"""평가 실행기 공용 LLM 호출 — 팀 `llm_arm.Chat`을 그대로 써서 D-032의 기록·상한 조건을 맞춘다.

- 키: 환경 변수 OPENAI_API_KEY에서만 읽는다(`llm_arm.load_key`, 파일 금지).
- 상한: `--max-calls`(담당자가 실행 전에 정한 값). 감사 기록 파일에 이미 있는 호출부터 이어 세므로,
  두 실행기가 같은 감사 기록을 쓰면 상한이 두 실행기 합계에 걸린다. 남은 호출 수가 이번 실행에 필요한 수보다 적으면 **호출 전에** 중단한다.
- 감사 기록: 호출마다 UTC 시각·요청 모델·응답의 실제 모델·프롬프트 SHA-256·사용량을 한 줄씩 바로 남긴다(`Chat`의 기능).
  시험지는 합성이라 프롬프트·응답 원문도 감사 기록에 남는다. 키는 남지 않는다.
"""
from __future__ import annotations

import time
from pathlib import Path

from server_guard.llm_arm import Chat, _prior_calls, load_key

DEFAULT_AUDIT = Path(__file__).resolve().parent / "results" / "llm-audit.jsonl"


def add_cli(parser) -> None:
    parser.add_argument("--model", required=True, help="요청 모델을 고정한다(응답의 실제 모델은 따로 기록)")
    parser.add_argument("--max-calls", type=int, required=True,
                        help="담당자가 정한 실제 호출 상한(감사 기록의 기존 호출을 포함한 누적)")
    parser.add_argument("--audit-log", default=str(DEFAULT_AUDIT), help="감사 기록 JSONL 경로")


def open_chat(args, planned_calls: int) -> Chat:
    audit = str(Path(args.audit_log).resolve())
    used = _prior_calls(audit)
    if used + planned_calls > args.max_calls:
        raise SystemExit(f"호출 상한 {args.max_calls}회 중 {used}회를 이미 썼고 이번 실행에 {planned_calls}회가 필요해 "
                         "호출 전에 중단합니다(상한을 늘리려면 담당자 재승인).")
    return Chat(load_key(), args.model, max_calls=args.max_calls, audit_path=audit)


def timed_call(chat: Chat, prompt: str) -> tuple[dict, dict, float, str | None]:
    """한 번 호출하고 (응답 JSON, 사용량, 지연 ms, 응답의 실제 모델)을 돌려준다. 지연에는 `Chat`의 재시도 대기도 들어간다."""
    start = time.perf_counter()
    out = chat.json_call(prompt)
    latency = round((time.perf_counter() - start) * 1000, 2)
    last = chat.record[-1]
    return out, last.get("usage") or {}, latency, last.get("model_actual")
