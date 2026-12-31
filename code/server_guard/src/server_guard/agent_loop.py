"""에이전트 하나의 도구 실행 반복(#417 PoC, 팀 합의 ⬜). 모델이 답을 내거나 멈춰야 할 때까지 모델 호출과 도구 실행을 번갈아 한다.

run_loop(chat, instructions, tools, root, *, file_limit) -> LoopResult
run_left_out(tools, root, result) -> list[ToolRun]      모델이 실행하지 않은 분석 도구를 코드가 대신 실행한다(#595)

- `chat`은 `llm_responses.ResponsesChat`이고 `turn(messages, tools)`만 쓴다. 전송 재시도·감사 기록·예산은 `chat`이 맡는다. 받은 메시지는 그대로 이어 붙인다.
- 서비스 루트(`service_root_in`)와 합성 사례(D-032) 확인, 답 검사, 사용량 집계는 부르는 쪽이 한다. 이 모듈은 받은 도구만 실행한다.
- 도구를 부르는 횟수는 #483의 규칙이다: 파일 도구는 합쳐 `file_limit`회, 분석 도구는 한 번(첫 호출이 인자 오류면 한 번 더).
  모델이 `call_limit_reached`를 받아 본 뒤에도 그 도구를 두 번 더 부르면 끝낸다. 그래서 모델이 같은 도구를 되풀이해도 반드시 끝난다.
- 멈춘 이유는 `docs/02_technical-design/PoC-실행함수-명세-20261225.md`(#517) 5절의 표를 따른다. 예외 문구에는 경로나 응답이 섞일 수 있어 남기지 않는다.
"""
from __future__ import annotations

import json
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .llm_arm import AuditFailed, CallCapReached
from .poc_measure import Modules

__all__ = ["FILE_CALLS_PER_CASE", "FILE_CALLS_PER_ROLE", "LoopResult", "Tool", "ToolRun", "run_left_out", "run_loop"]

FILE_CALLS_PER_CASE = 20                                         # 2안
FILE_CALLS_PER_ROLE = 5                                          # 3안
_FILES = "files"                                                 # 파일 도구는 상한을 함께 쓴다
_REPEATS_TO_STOP = 2                                             # 상한이 찼다는 응답을 받아 본 뒤에 더 부른 횟수
_RETRYABLE = frozenset({"invalid_root", "invalid_arguments"})
_NOT_RUN = _RETRYABLE | {"call_limit_reached"}                    # 거절만 받아 도구가 돌지 않은 응답
_BUDGET_REASONS = ("calls", "tokens", "cost")
_TYPES: dict[str, type] = {"string": str, "integer": int}
_START = '서비스 루트는 "."이다. 담당 필드를 판정해 JSON으로 답하라.'


@dataclass(frozen=True)
class Tool:
    """모델에 보여 줄 도구 하나. `spec`은 `{"name", "description", "parameters"}`이고, `call(root, **인자)`에 `project_root`는 넘기지 않는다."""

    spec: dict[str, Any]
    call: Callable[..., dict[str, Any]]
    analysis: bool = False                                       # 분석 도구(①~④)인지, 파일 도구인지

    @property
    def name(self) -> str:
        return self.spec["name"]


@dataclass(frozen=True)
class ToolRun:
    """실행했거나 거절한 도구 호출 하나. 답의 근거를 확인할 때 쓴다. 파일 내용이 들어 있으므로 결과 파일에 옮기지 않는다."""

    tool: str | None                                             # 목록에 없는 이름은 모델이 지어낸 글이라 None이다
    arguments: dict[str, Any]
    response: dict[str, Any]

    @property
    def code(self) -> str | None:
        return next((item["code"] for item in _errors(self.response)), None)


@dataclass
class LoopResult:
    answer: str | None = None                                    # 모델의 답 원문. 멈췄으면 None
    stop_reason: str | None = None
    errors: list[dict[str, Any]] = field(default_factory=list)
    runs: list[ToolRun] = field(default_factory=list)            # 부른 순서대로
    tool_calls: int = 0                                          # 접수한 파일 도구 호출
    tool_calls_rejected: int = 0                                 # 상한 때문에 거절한 파일 도구 호출
    modules: Modules = field(default_factory=Modules)            # 실제로 돌린 도구와 모델 호출에 걸린 시간. 거절한 호출은 넣지 않는다

    def add_error(self, code: str, path: Any = None) -> None:
        item = {"code": code, **({"path": path} if isinstance(path, str) else {})}
        if item not in self.errors:
            self.errors.append(item)

    def stop(self, reason: str, *codes: str) -> "LoopResult":
        self.stop_reason = reason
        for code in codes:
            self.add_error(code)
        return self


def _errors(response: dict[str, Any]) -> list[dict[str, Any]]:
    items = response.get("errors")
    return [item for item in items if isinstance(item, dict) and isinstance(item.get("code"), str)] if isinstance(items, list) else []


def _refused(code: str) -> dict[str, Any]:
    return {"run_status": "failure", "errors": [{"code": code, "path": None}]}


def _arguments(raw: str, parameters: dict[str, Any]) -> dict[str, Any] | None:
    """모델이 적은 인자. JSON 객체가 아니거나 도구의 인자 정의와 다르면 None."""
    try:
        given = json.loads(raw)
    except (ValueError, RecursionError):
        return None
    known = parameters["properties"]
    if not isinstance(given, dict) or set(given) - set(known) or set(parameters.get("required", ())) - set(given):
        return None
    fits = all(type(value) is _TYPES[known[name]["type"]] for name, value in given.items())      # `true`는 정수가 아니다
    return given if fits else None


class _Tools:
    """도구의 상한을 세고 실행한다."""

    def __init__(self, tools: Sequence[Tool], root: Path, file_limit: int, result: LoopResult) -> None:
        self.by_name = {tool.name: tool for tool in tools}
        if len(self.by_name) != len(tools):
            raise ValueError("도구 이름이 겹칩니다")
        for tool in tools:                                       # 인자를 검사할 수 없는 정의는 첫 요청 전에 알린다
            known = tool.spec["parameters"].get("properties")
            if not isinstance(known, dict) or any(not isinstance(item, dict) or item.get("type") not in _TYPES for item in known.values()):
                raise ValueError(f"도구 인자의 정의를 읽을 수 없습니다: {tool.name}")
        self.root, self.file_limit, self.result = root, file_limit, result
        self.left = {tool.name: 1 for tool in tools if tool.analysis}
        self.retried: set[str] = set()
        self.refused: set[str] = set()                           # 상한 때문에 거절한 도구
        self.told: set[str] = set()                              # 그중 모델이 거절 응답을 받아 본 것
        self.repeats: dict[str, int] = {}

    def run(self, name: str, raw: str) -> tuple[dict[str, Any], bool]:
        """(모델에 돌려줄 응답, 여기서 끝내야 하는지)."""
        tool = self.by_name.get(name)
        group = tool.name if tool and tool.analysis else _FILES  # 목록에 없는 도구도 파일 도구 1회로 센다
        arguments: dict[str, Any] = {}
        if not self._take(group):
            response = _refused("call_limit_reached")
            self.refused.add(group)
            self.repeats[group] = self.repeats.get(group, 0) + (group in self.told)
            self.result.tool_calls_rejected += group == _FILES
        else:
            given = _arguments(raw, tool.spec["parameters"]) if tool else None
            if tool is None or given is None:
                response = _refused("invalid_arguments")
            elif given.pop("project_root", None) != ".":
                response = _refused("invalid_root")
            else:
                arguments = given
                response = self.result.modules.run(tool.name, _call, tool, self.root, given)
            if tool and tool.analysis and group not in self.retried and self._rejected(response):
                self.retried.add(group)
                self.left[group] = 1                             # 인자를 고쳐 한 번 더 부를 수 있다
        self.result.runs.append(ToolRun(tool.name if tool else None, arguments, response))
        for item in _errors(response):
            self.result.add_error(item["code"], item.get("path"))
        return response, self.repeats.get(group, 0) >= _REPEATS_TO_STOP

    def answered(self) -> None:
        """지금까지의 응답을 모델에 보낸다. 한 답에서 몰아 부른 것은 모델이 거절을 모르고 부른 것이라 되풀이로 세지 않는다."""
        self.told |= self.refused

    def _take(self, group: str) -> bool:
        """횟수가 남았으면 하나 쓴다. 접수한 호출은 오류로 끝나도 돌려주지 않는다."""
        if group == _FILES:
            if self.result.tool_calls >= self.file_limit:
                return False
            self.result.tool_calls += 1
            return True
        if not self.left[group]:
            return False
        self.left[group] = 0
        return True

    @staticmethod
    def _rejected(response: dict[str, Any]) -> bool:
        return response.get("run_status") == "failure" and any(item["code"] in _RETRYABLE for item in _errors(response))


def _call(tool: Tool, root: Path, arguments: dict[str, Any]) -> dict[str, Any]:
    try:
        response = tool.call(root, **arguments)
        json.dumps(response, ensure_ascii=False, allow_nan=False)
    except Exception:                                            # 도구 하나가 깨져도 모은 결과는 남긴다
        return _refused("tool_failed")
    return response if isinstance(response, dict) else _refused("tool_failed")


def run_left_out(tools: Sequence[Tool], root: Path, result: LoopResult) -> list[ToolRun]:
    """모델이 부르지 않았거나 거절만 받은 분석 도구를 실행해 그 응답을 돌려준다. 어느 도구였는지와 도구의 오류는 `errors`에 남긴다.

    모델이 본 결과가 아니므로 `result.runs`에는 넣지 않는다. 넣으면 모델의 근거로 인정된다."""
    ran = {run.tool for run in result.runs if run.code not in _NOT_RUN}
    left = []
    for tool in tools:
        if not tool.analysis or tool.name in ran:
            continue
        result.errors.append({"code": "tool_not_called", "tool": tool.name})
        left.append(ToolRun(tool.name, {}, result.modules.run(tool.name, _call, tool, root, {})))
        for item in _errors(left[-1].response):
            result.add_error(item["code"], item.get("path"))
    return left


def run_loop(chat: Any, instructions: str, tools: Sequence[Tool], root: Path, *, file_limit: int) -> LoopResult:
    """모델이 답을 내면 `answer`에 원문을, 멈췄으면 `stop_reason`과 `errors`를 채운다. 어느 쪽이든 그때까지의 도구 결과가 `runs`에 남는다."""
    result = LoopResult()
    runner = _Tools(tools, root, file_limit, result)
    shown = [{"type": "function", "function": tool.spec} for tool in tools]
    messages: list[dict[str, Any]] = [{"role": "system", "content": instructions}, {"role": "user", "content": _START}]
    while True:
        try:
            reply = result.modules.run("llm", chat.turn, messages, shown)
        except CallCapReached:
            return result.stop("calls", "llm_call_cap")
        except AuditFailed:
            return result.stop("error", "audit_failed")
        except (json.JSONDecodeError, UnicodeError):             # 서버의 응답 자체를 읽을 수 없다
            return result.stop("error", "llm_call_failed")
        except ValueError:                                       # 답도 도구 호출도 없는 모델 메시지(거절 등)
            return result.stop("error", "invalid_answer")
        except (Exception, SystemExit) as exc:                   # `Chat`은 API 오류를 SystemExit로 올린다
            reason = getattr(exc, "reason", None)
            if type(exc).__name__ == "BudgetExceeded" and reason in _BUDGET_REASONS:      # #509가 병합되면 가져와서 잡는다 ⬜
                return result.stop(reason)
            return result.stop("error", "llm_call_failed")
        if not reply.get("tool_calls"):
            result.answer = reply["content"]
            return result
        runner.answered()                                        # 이 답은 앞의 도구 응답을 모두 받아 본 뒤의 것이다
        messages.append(reply)
        for call in reply["tool_calls"]:                         # 적힌 순서대로 하나씩
            response, finished = runner.run(call["function"]["name"], call["function"]["arguments"])
            if finished:
                return result.stop("error", "tool_loop_stopped")
            messages.append({"role": "tool", "tool_call_id": call["id"], "content": json.dumps(response, ensure_ascii=False)})
