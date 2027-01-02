"""2안·3안이 함께 쓰는 공통 실행 함수(#417 PoC, 팀 합의 ⬜). 에이전트 하나를 끝까지 돌리고 답을 검사한다. 2안은 한 번, 3안은 역할마다 부른다.

run_agent(role, *, instructions, fields, tools, service_root, case_dir, budget, model, synthetic_confirmed, max_calls, audit_path)
    -> {"role", "run_status", "stop_reason", "errors", "fields", "usage", "llm_calls", "tool_log", "modules", "elapsed_ms"}

- 모양과 규칙은 `docs/02_technical-design/PoC-실행함수-명세-20261225.md`(#517)를 따른다. 모의 응답(`agent_run_mock`)과 같은 모양이다.
- 사례가 비밀값 없는 합성 사례인지는 부르는 쪽이 확인하고 `synthetic_confirmed=True`로 알린다(D-032). 이 함수는 내용을 검사해 확인하지 않는다.
- 분석 도구가 확정한 값은 모델의 답으로 바꾸지 않는다. 나머지는 도구가 준 줄이나 모델이 읽은 줄을 근거로 댄 값만 받는다.
- DB는 근거 줄에 그 DB의 연결 코드나 접속 설정이 있을 때만 확정한다(1안과 같은 검사, #597). 없으면 도구의 후보와 함께 후보로 둔다.
- 모델이 답을 마쳤는데 부르지 않은 분석 도구가 있으면, 답을 검사한 뒤 코드가 그 도구를 실행해 채운다(#595). 중간에 멈춘 실행은 채우지 않는다.
- 결과 파일 저장, 3안 취합, 깨진 감사 줄을 사례 합계에 더하는 것은 실행기가 한다.
- 키는 환경 변수에서만 읽는다(`llm_arm.load_key`). 실제 LLM 호출은 작업별 예산 승인 뒤에만 한다(D-032).
"""
from __future__ import annotations

import json
import os
import time
from collections.abc import Sequence
from copy import deepcopy
from pathlib import Path
from typing import Any

from .agent_loop import FILE_CALLS_PER_CASE, FILE_CALLS_PER_ROLE, LoopResult, Tool, ToolRun, run_left_out, run_loop
from .llm_arm import load_key
from .llm_responses import ResponsesChat
from .poc_fields import FIELD_NAMES, SET_FIELDS, STATUSES, field
from .poc_runner import (NOT_APPLICABLE_FIELDS, audit_attempts, audit_end, audit_usage, lower_to_candidate, names_case_folder, option_value, unproven_db,
                         usable, valid_value)
from .service_root import service_root_in

__all__ = ["run_agent"]

_SETTLED = ("confirmed", "not_applicable")
# 있는 것만으로 `build_tool`의 근거인 파일. 20KB를 넘어 읽지 못하는 일이 많아, 나온 것만 알아도 그 도구의 근거로 1행을 인정한다(#483)
_LOCK_FILES = {"package-lock.json": "npm", "npm-shrinkwrap.json": "npm", "yarn.lock": "yarn", "pnpm-lock.yaml": "pnpm", "poetry.lock": "poetry",
               "uv.lock": "uv"}
Lines = dict[str, set[int]]


def run_agent(role: str | None, *, instructions: str, fields: Sequence[str], tools: Sequence[Tool], service_root: str | Path,
              case_dir: str | Path, budget: Any, model: str, synthetic_confirmed: bool, max_calls: int | None = None,
              audit_path: str | None = None, max_output_tokens: int | None = None) -> dict[str, Any]:
    """`role`이 None이면 2안이다. `budget`은 사례의 `Budget`이고 역할 몫은 여기서 만든다. 시작 조건이 안 되면 모델을 부르지 않고 실패로 돌려준다."""
    if not fields or set(fields) - set(FIELD_NAMES):
        raise ValueError("fields")
    started = time.perf_counter()
    root = service_root_in(case_dir, service_root)
    chat = None
    refusal = "synthetic_case_unconfirmed" if synthetic_confirmed is not True else "invalid_root" if root is None else None
    if refusal is None:
        chat, refusal = _chat(role, budget, model, max_calls, audit_path, max_output_tokens)
    offset = audit_end(chat) if chat else 0
    if chat is None or root is None:
        result = LoopResult().stop("error", refusal or "llm_config_missing")
    else:
        result = run_loop(chat, instructions, tools, root, file_limit=FILE_CALLS_PER_CASE if role is None else FILE_CALLS_PER_ROLE)
    calls, bad_lines = audit_attempts(chat, offset, 0, 0) if chat and chat.call_ids else ([], 0)
    for call in calls:
        call["role"] = role
    if bad_lines:
        result.add_error("audit_bad_line")
    # 감사 파일을 읽지 못했거나, 보낸 요청의 줄이 통째로 없어졌다. 깨진 줄이 있어도 그 요청의 것인지는 알 수 없다
    uncounted = bad_lines is None or chat is not None and len(calls) < len(chat.call_ids)
    if uncounted or any(call["status"] == "unknown" for call in calls):      # 요청을 셀 수 없거나 완료 줄이 없다
        result.stop("error", "audit_failed")
    failed = {item["code"] for item in result.errors}
    if chat is not None and "audit_failed" in failed and ("llm_call_cap" in failed or chat.at_cap):
        result.stop("calls", "llm_call_cap")                     # 추가 승인이 필요하다는 표시는 감사 실패로 가리지 않는다
    names = {tool.name for tool in tools if tool.analysis}
    found = _analyzed(result.runs, names, fields)
    answer = _answer(result) if result.stop_reason is None else None
    if answer is None:
        reason = "agent_failed" if role is None else "role_failed"
        checked = {name: found.get(name) or field("unknown", reason=reason) for name in fields}
        left = any(item["status"] != "unknown" for item in checked.values())
        status = "partial_failure" if left else "failure"
    else:
        case_paths = {os.path.abspath(case_dir), os.path.realpath(case_dir)} - {os.sep}
        checked, status = _checked(answer, fields, found, _seen(result.runs, found), case_paths, result), "success"
        if root is not None:                                     # 답을 받았으면 언제나 있다
            left = _analyzed(run_left_out(tools, root, result), names, [name for name in fields if name not in found])
            _fill(checked, left, result)
            _lower_unproven_db(checked, {**found, **left}.get("db_candidates"), root, result)
    return {"role": role, "run_status": status, "stop_reason": result.stop_reason,
            "errors": [{**item, "role": role} if role else item for item in result.errors], "fields": checked,
            "usage": _usage(calls, bad_lines, uncounted, role, budget, result), "llm_calls": calls,
            "tool_log": [{"tool": run.tool, "code": run.code} for run in result.runs],
            "modules": [{**({"role": role} if role else {}), **row} for row in result.modules.rows()],
            "elapsed_ms": round((time.perf_counter() - started) * 1000)}


def _chat(role: str | None, budget: Any, model: str, max_calls: int | None, audit_path: str | None,
          max_output_tokens: int | None) -> tuple[ResponsesChat | None, str | None]:
    """(호출 객체, 시작하지 않는 이유). 사례 예산, 승인받은 전체 호출 상한, 감사 파일이 모두 있어야 시작한다."""
    if budget is None:
        return None, "llm_config_missing"
    try:
        chat = ResponsesChat(load_key(), model, max_calls, audit_path, budget=budget if role is None else budget.for_role(role), role=role,
                             max_output_tokens=max_output_tokens)
    except PermissionError:                                      # 배포된 서비스에서는 실험을 돌리지 않는다
        return None, "service_disabled"
    except SystemExit:                                           # 키가 없거나 상한이 숫자가 아니다
        return None, "llm_config_missing"
    return (chat, None) if chat.max_calls is not None and chat.audit_path else (None, "llm_config_missing")


def _usage(calls: list[dict[str, Any]], bad_lines: int | None, uncounted: bool, role: str | None, budget: Any,
           result: LoopResult) -> dict[str, Any]:
    """호출 수와 토큰은 감사 기록에서, 비용은 예산 객체에서 읽는다. 재지 못한 호출이 있으면 합계는 null이다."""
    usage = audit_usage(calls, None if uncounted else 0)
    if usage["calls"] == 0:
        usage["cost_usd"] = 0
    elif usage["unmeasured_calls"] == 0:
        spent = budget.summary()
        usage["cost_usd"] = (spent if role is None else spent["by_role"][role])["cost_usd"]
    return {**usage, "unreadable_audit_lines": bad_lines, "tool_calls": result.tool_calls, "tool_calls_rejected": result.tool_calls_rejected}


# ---- 답 검사 (명세 4절) ----
def _analyzed(runs: list[ToolRun], names: set[str], fields: Sequence[str]) -> dict[str, dict[str, Any]]:
    """분석 도구가 낸 담당 필드."""
    found: dict[str, dict[str, Any]] = {}
    for run in runs:
        given = run.response.get("fields") if run.tool in names else None
        for name, item in given.items() if isinstance(given, dict) else ():
            if name in fields and name not in found and _well_formed(item):
                found[name] = deepcopy(item)
    return found


def _well_formed(item: Any) -> bool:
    """약속한 모양의 도구 결과인지. 틀린 모양 하나 때문에 이미 부른 모델의 결과까지 잃지 않게 한다."""
    options = item.get("candidates") if isinstance(item, dict) else None
    if not isinstance(options, list) or item.get("status") not in STATUSES:
        return False
    return all(isinstance(holder, dict) and isinstance(holder.get("evidence"), list) and all(
        isinstance(entry, dict) and isinstance(entry.get("path"), str) and type(entry.get("line_start")) is int and type(entry.get("line_end")) is int
        for entry in holder["evidence"]) for holder in (item, *options))


def _lock_tool(path: str) -> str | None:
    return _LOCK_FILES.get(path.rsplit("/", 1)[-1])


def _seen(runs: list[ToolRun], found: dict[str, dict[str, Any]]) -> tuple[Lines, set[str]]:
    """(근거로 인정하는 줄, 있는 것만 아는 잠금 파일). 줄은 분석 도구가 준 것과 모델이 읽거나 검색한 것이다."""
    seen: Lines = {}
    locks: set[str] = set()
    for item in found.values():
        for proof in (item, *item["candidates"]):
            for entry in proof["evidence"]:
                if _lock_tool(entry["path"]) and entry["line_start"] == entry["line_end"] == 1:
                    locks.add(entry["path"])
                    continue
                seen.setdefault(entry["path"], set()).update(range(entry["line_start"], entry["line_end"] + 1))
    for run in runs:
        data = run.response.get("data")
        if not isinstance(data, dict) or not data:
            continue
        if run.tool == "read_file":
            seen.setdefault(data["path"], set()).update(range(data["line_start"], data["line_end"] + 1))
        elif run.tool == "search_files":
            for match in data["matches"]:
                seen.setdefault(match["path"], set()).add(match["line"])
        elif run.tool == "list_files":
            locks.update(path for path in data["files"] if _lock_tool(path))
    return seen, locks


def _shown(name: str, values: list, seen: Lines, locks: set[str]) -> Lines:
    """이 값의 근거로 댈 수 있는 줄. 잠금 파일은 있는 것만으로는 그 파일을 쓰는 `build_tool`의 근거일 뿐이다."""
    return seen if name != "build_tool" else {**seen, **{path: seen.get(path, set()) | {1} for path in locks if _lock_tool(path) in values}}


def _answer(result: LoopResult) -> dict[str, Any] | None:
    try:
        answer = json.loads(result.answer or "")
        if isinstance(answer, dict) and isinstance(answer.get("fields"), dict):
            return answer["fields"]
    except (ValueError, RecursionError):
        pass
    result.stop("error", "invalid_answer")
    return None


def _checked(answer: dict[str, Any], fields: Sequence[str], found: dict[str, dict[str, Any]], seen: tuple[Lines, set[str]],
             case_paths: set[str], result: LoopResult) -> dict[str, dict[str, Any]]:
    """담당 필드만 검사해 담는다. 받지 못한 답은 `errors`에 어느 필드인지 남긴다(1안과 같은 코드).

    모델이 모른다고 하거나, 답하지 않거나, 받지 못할 답을 내면 도구가 낸 후보를 남긴다. 1안도 그렇다."""
    checked = {}
    for name in fields:
        tooled, item = found.get(name), answer.get(name)
        if tooled and tooled["status"] in _SETTLED:
            checked[name] = tooled
            continue
        accepted = _accept(name, item, tooled, *seen, case_paths)
        if accepted is None and item is not None and not (isinstance(item, dict) and item.get("status") == "unknown"):
            result.errors.append({"code": "llm_field_rejected", "field": name})
        kept = tooled if tooled and tooled["status"] == "candidate" else field("unknown")
        checked[name] = accepted or kept
        if tooled and tooled["status"] == checked[name]["status"]:       # 상태가 바뀌었으면 도구가 적은 이유는 맞지 않는다
            checked[name]["reason"] = tooled.get("reason")
    if set(answer) - set(fields):
        result.errors.append({"code": "llm_field_rejected"})             # 이름은 모델이 지어낸 글일 수 있어 남기지 않는다
    return checked


def _fill(checked: dict[str, dict[str, Any]], ruled: dict[str, dict[str, Any]], result: LoopResult) -> None:
    """검사를 마친 답에 코드가 대신 부른 도구의 결과를 채운다. 모델이 도구를 불렀을 때처럼 확정값은 도구를, 후보는 받은 답을 따른다.

    모델은 이 결과를 보지 않았으므로 그 줄은 근거로 인정하지 않는다. 받은 답과 다른 확정값으로 바꾸면 `errors`에 남긴다."""
    for name, item in ruled.items():
        given = checked[name]
        if item["status"] in _SETTLED:
            if given["status"] != "unknown" and _said(name, given) != _said(name, item):
                result.errors.append({"code": "llm_field_replaced", "field": name})
        elif given["status"] != "unknown":
            if given["status"] == item["status"]:                # 도구를 부른 실행과 같은 이유를 남긴다
                given["reason"] = item.get("reason")
            continue
        checked[name] = item


def _lower_unproven_db(checked: dict[str, dict[str, Any]], ruled: dict[str, Any] | None, root: Path, result: LoopResult) -> None:
    """모델이 확정한 DB 가운데 연결 근거가 없는 것이 있거나 도구가 DB를 하나로 정할 수 없다고 했으면 목록 전체를 후보로 낮추고, 도구의 후보도 남긴다(1안과 같다). 도구가 확정한 값은 보지 않는다.

    DB 이름이 없는 연결은 저장소가 선언한 DB를 알아야 가릴 수 있어, 부르지 않은 도구의 결과까지 채운 뒤에 본다."""
    item, ruled = checked.get("db_candidates"), ruled or field("unknown")
    if item is None or item["status"] != "confirmed" or ruled["status"] in _SETTLED or not unproven_db(item["candidates"], ruled, root):
        return
    named = [option["value"] for option in item["candidates"]]
    options = [*item["candidates"], *(option for option in ruled["candidates"] if option["value"] not in named)]
    checked["db_candidates"] = field("candidate", candidates=options, evidence=item["evidence"], reason=ruled.get("reason") if ruled["status"] == "candidate" else None)
    result.errors.append({"code": "llm_field_rejected", "field": "db_candidates"})


def _said(name: str, item: dict[str, Any]) -> tuple[str, set[str]]:
    """근거와 순서를 뺀 판정. 두 판정이 같은지 볼 때만 쓴다."""
    value = item.get("value")
    values = value if name in SET_FIELDS and isinstance(value, list) else [] if value is None else [value]
    return item["status"], {json.dumps(each, sort_keys=True) for each in [*values, *(option_value(name, option) for option in item["candidates"])]}


def _accept(name: str, item: Any, tooled: dict[str, Any] | None, seen: Lines, locks: set[str], case_paths: set[str]) -> dict[str, Any] | None:
    """받을 수 있는 답이면 결과 모양으로 옮긴다. 아니면 None. 후보는 받을 수 없는 것만 뺀다."""
    item = lower_to_candidate(name, item)
    status = item.get("status") if isinstance(item, dict) else None
    given = item.get("evidence") if isinstance(item, dict) else None
    if status == "not_applicable":
        proof = _proof(given, seen)
        return field(status, evidence=proof) if proof and name in NOT_APPLICABLE_FIELDS else None
    known = [option_value(name, option) for option in tooled["candidates"]] if tooled else []

    def fits(values: list) -> bool:                              # 도구가 낸 값은 경로를 보지 않는다(0안의 후보가 여기서만 빠지지 않게)
        return usable(name, values, known) and not any(names_case_folder(value, case_paths) for value in values if value not in known)

    if status == "confirmed" and name != "db_candidates":
        value = item.get("value")
        values = value if name in SET_FIELDS else [value]
        proof = _proof(given, _shown(name, [value], seen, locks))
        return field(status, value, proof) if proof and valid_value(name, value) and fits(values) else None
    if status not in ("confirmed", "candidate"):
        return None
    listed = item.get("candidates")
    if status == "confirmed" and not listed and isinstance(item.get("value"), list):     # DB를 `value`에 적은 답도 `candidates`로 옮긴다(1안과 같게)
        listed = [{"value": found} for found in item["value"]]
    options = []
    for option in listed if isinstance(listed, list) else ():
        if not isinstance(option, dict):
            continue
        value = option_value(name, option)
        lines = _proof(option.get("evidence", given), _shown(name, [value], seen, locks))
        if lines and fits([value]):
            options.append({**(value if name == "start_command" else {"value": value}), "evidence": lines})
    if not options:
        return None
    proof = _proof(given, _shown(name, [option.get("value") for option in options], seen, locks))
    return field(status, candidates=options, evidence=proof or [line for option in options for line in option["evidence"]])


def _proof(given: Any, seen: Lines) -> list[dict[str, Any]]:
    """인정하는 근거만 남긴다. 구간은 모든 줄을 보았을 때만 인정한다."""
    kept = []
    for entry in given if isinstance(given, list) else ():
        if not isinstance(entry, dict) or not isinstance(entry.get("path"), str):
            continue
        start, end, lines = entry.get("line_start"), entry.get("line_end"), seen.get(entry["path"], set())
        if type(start) is int and type(end) is int and 0 <= end - start < len(lines) and lines.issuperset(range(start, end + 1)):
            kept.append({"path": entry["path"], "line_start": start, "line_end": end})
    return kept
