"""OpenAI Responses API로 보내는 `Chat`(#417 PoC 1안~3안).

- Chat Completions에서는 추론을 켠 채로 도구를 부를 수 없어 PoC만 이 창구를 쓴다. 다른 곳은 `llm_arm.Chat`을 그대로 쓴다.
- 호출 상한, 감사 기록, 예산, 재시도, 오류 처리는 모두 `Chat`의 것이다. 여기서는 요청과 응답의 모양만 바꾼다.
- 추론 정도와 응답 대기 시간은 세 방식이 같아야 하므로 인자로 받지 않고 여기서 정한다.
- 응답을 OpenAI에 저장하지 않는다(`store: false`). 그래서 모델이 준 추론 항목(암호화된 글)을 다음 요청에 우리가 돌려보낸다.
- 사용량은 `Chat`과 같은 이름(`prompt_tokens`·`completion_tokens`)으로 바꿔 적는다. 출력 토큰에는 추론 토큰이 들어 있다.
"""
from __future__ import annotations

from typing import Any

from .llm_arm import Chat

__all__ = ["REASONING_EFFORT", "TIMEOUT_SECONDS", "URL", "ResponsesChat"]

URL = "https://api.openai.com/v1/responses"
REASONING_EFFORT = "medium"
TIMEOUT_SECONDS = 300
_USAGE = (("prompt_tokens", "input_tokens"), ("completion_tokens", "output_tokens"), ("total_tokens", "total_tokens"),
          ("prompt_tokens_details", "input_tokens_details"), ("completion_tokens_details", "output_tokens_details"))


class ResponsesChat(Chat):
    """`json_call`과 `turn`의 쓰는 법은 `Chat`과 같다. `turn`이 돌려준 메시지에는 받은 항목 그대로(`output_items`)가 함께 있다."""

    _timeout = TIMEOUT_SECONDS

    def _address(self) -> str:
        return URL

    def _payload(self, body: dict[str, Any]) -> dict[str, Any]:
        payload: dict[str, Any] = {"model": self.model, "input": [], "reasoning": {"effort": REASONING_EFFORT},
                                   "text": {"format": {"type": "json_object"}}, "store": False}
        for message in body["messages"]:
            if message["role"] == "system":
                payload["instructions"] = message["content"]
            elif message["role"] == "tool":
                payload["input"].append({"type": "function_call_output", "call_id": message["tool_call_id"], "output": message["content"]})
            elif message["role"] == "assistant":                 # 추론 항목까지 받은 순서대로 돌려보낸다
                payload["input"] += message["output_items"]
            else:
                payload["input"].append({"role": message["role"], "content": message["content"]})
        if "tools" in body:                                      # strict를 빼면 서버가 엄격한 형식으로 바꿀 수 있어, `Chat`처럼 끈다고 적는다
            payload["tools"] = [{"type": "function", **tool["function"], "strict": False} for tool in body["tools"]]
        if self.max_output_tokens is not None:
            payload["max_output_tokens"] = self.max_output_tokens
        return payload

    def _received(self, data: Any) -> Any:
        if not isinstance(data, dict):
            return data
        usage = data.get("usage")
        named = {ours: usage[theirs] for ours, theirs in _USAGE if theirs in usage} if isinstance(usage, dict) else None
        return {**data, "usage": named, "choices": [{"finish_reason": _finish_reason(data)}]}

    def _message(self, data: Any) -> dict[str, Any]:
        """끝까지 만든 답만 받는다. 출력 상한에서 잘린 답은 ValueError(읽을 수 없는 답), 서버가 실패한 응답은 SystemExit(호출 실패)이다."""
        status = data.get("status")
        if status == "incomplete":
            raise ValueError("모델의 답이 끝나지 않았습니다")
        if status != "completed":
            raise SystemExit(f"API 응답 상태 {status!r}")
        try:
            calls = [{"id": item["call_id"], "type": "function", "function": {"name": item["name"], "arguments": item["arguments"]}}
                     for item in data["output"] if item["type"] == "function_call"]
            texts = [part["text"] for item in data["output"] if item["type"] == "message" and item.get("phase") != "commentary"   # 중간 설명은 답이 아니다
                     for part in item["content"] if part["type"] == "output_text"]
            return {"content": "".join(texts) if texts else None, "tool_calls": calls, "output_items": data["output"]}
        except (AttributeError, KeyError, TypeError) as e:
            raise ValueError("모델 메시지 모양이 다릅니다") from e

    def _turn_of(self, message: Any) -> dict[str, Any]:
        return {**super()._turn_of(message), "output_items": message["output_items"]}


def _finish_reason(data: dict[str, Any]) -> str | None:
    """`Chat`과 같은 이름으로 바꾼 끝난 이유. 출력 상한에서 잘렸으면 `length`다."""
    status, output, details = data.get("status"), data.get("output"), data.get("incomplete_details")
    if status == "completed":
        called = isinstance(output, list) and any(isinstance(item, dict) and item.get("type") == "function_call" for item in output)
        return "tool_calls" if called else "stop"
    if status == "incomplete" and isinstance(details, dict):
        return "length" if details.get("reason") == "max_output_tokens" else details.get("reason")
    return status if isinstance(status, str) else None
