"""공통 실행 함수의 모의 응답 (#417 PoC, 팀 합의 ⬜). 모델도 도구도 부르지 않고 정해 둔 값을 돌려준다.

3안 취합을 실제 함수보다 먼저 만들 때 쓴다. 모양은 `docs/02_technical-design/PoC-실행함수-명세-20261225.md`를 따른다."""
from __future__ import annotations

from copy import deepcopy
from typing import Any
from uuid import uuid4

from .poc_fields import FIELD_NAMES, evidence, field
from .poc_role_prompts import ROLE_FIELDS as _PROMPT_FIELDS

ROLE_FIELDS: dict[str, tuple[str, ...]] = {
    "language": ("is_server", "language", "version", "framework"),
    "db_env": ("env_names", "db_candidates"),
    **_PROMPT_FIELDS,
}
ROLE_TOOLS = {"language": "analyze_stack", "entrypoint": "analyze_entry_port",
              "db_env": "analyze_env_db", "build_run": "analyze_build_run"}

SCENARIOS = ("success", "insufficient_evidence", "tool_error", "llm_error", "calls_limit", "tokens_limit",
             "cost_limit", "partial_result", "repeated_calls", "start_rejected", "call_cap", "invalid_answer", "audit_failed",
             "llm_error_first", "candidates")

# 값은 모양을 보이는 가짜 예시다. 본 실험 사례와 무관하다.
_VALUES: dict[str, Any] = {
    "is_server": True, "language": "python", "version": "3.12", "framework": "fastapi", "entry": "app.main:app",
    "port": 9000, "env_names": ["DATABASE_URL"], "db_candidates": "postgres", "build_tool": "pip",
    "build_command": None, "start_command": {"argv": ["uvicorn", "app.main:app", "--port", "9000"], "condition": "docker"},
}

# 답을 받지 못한 종료: (stop_reason, 오류 코드들, LLM 호출 수, 분석 도구 결과가 있는가)
_FAILURES: dict[str, tuple[str, tuple[str, ...], int, bool]] = {
    "llm_error": ("error", ("llm_call_failed",), 2, True),
    "calls_limit": ("calls", (), 3, True),
    "tokens_limit": ("tokens", (), 2, True),
    "cost_limit": ("cost", (), 2, True),
    "repeated_calls": ("error", ("call_limit_reached", "tool_loop_stopped"), 4, True),
    "start_rejected": ("error", ("llm_config_missing",), 0, False),
    "call_cap": ("calls", ("llm_call_cap",), 2, True),
    "invalid_answer": ("error", ("invalid_answer",), 2, True),
    "audit_failed": ("error", ("audit_failed",), 2, True),
    "llm_error_first": ("error", ("llm_call_failed",), 1, False),
}


def _confirmed(name: str) -> dict[str, Any]:
    proof = [evidence("Dockerfile", 3)]
    if name == "build_command":
        return field("not_applicable", evidence=proof, reason="install_only")
    if name == "db_candidates":
        return field("confirmed", candidates=[{"value": _VALUES[name], "evidence": proof}])
    return field("confirmed", deepcopy(_VALUES[name]), proof)


def _candidate(name: str) -> dict[str, Any]:
    proof = [evidence("Dockerfile", 3)]
    value = "python -m build" if name == "build_command" else deepcopy(_VALUES[name])
    # 시작 명령 후보만 `value` 없이 argv·condition을 바로 담는다(#459). 이름 목록의 후보 하나는 이름 하나다.
    values = value if name == "env_names" else [value]
    options = [{**(v if name == "start_command" else {"value": v}), "evidence": deepcopy(proof)} for v in values]
    return field("candidate", candidates=options, evidence=proof, reason="execution_condition_not_selected")


def _unknown(reason: str) -> dict[str, Any]:
    return field("unknown", reason=reason)


def mock_run_agent(role: str | None, scenario: str = "success") -> dict[str, Any]:
    """`role`이 None이면 2안(11개 필드). 없는 역할·시나리오는 `KeyError`다. 호출마다 새 객체를 돌려준다."""
    if scenario not in SCENARIOS:
        raise KeyError(scenario)
    names = FIELD_NAMES if role is None else ROLE_FIELDS[role]
    tools = [ROLE_TOOLS[r] for r in ([role] if role else ROLE_TOOLS)]
    log = [{"tool": tool, "code": None} for tool in tools]
    fields = {name: _confirmed(name) for name in names}
    run_status, stop_reason, codes, calls = "success", None, (), 2
    file_calls, rejected = 0, 0

    if scenario == "insufficient_evidence":
        fields = {name: _unknown("no_signal") for name in names}
    elif scenario == "tool_error":
        log += [{"tool": "read_file", "code": "not_found"}, {"tool": "list_files", "code": None}]
        codes, file_calls = ("not_found",), 2
    elif scenario == "partial_result":
        codes = ("parse_error",)                 # 도구 오류는 `errors`에만 남고 끝까지 답했으므로 success다(#459)
        log[0]["code"] = "parse_error"
        fields[names[-1]] = _unknown("parse_error")
    elif scenario == "candidates":
        fields = {name: _candidate(name) for name in names}
    elif scenario in _FAILURES:
        stop_reason, codes, calls, analyzed = _FAILURES[scenario]
        empty = _unknown("role_failed" if role else "agent_failed")
        # 분석 도구가 낸 결과는 남기고, 도구 결과가 없던 필드만 비운다(예시에서는 마지막 담당 필드).
        if not analyzed:
            fields, log = {name: deepcopy(empty) for name in names}, []
        elif len(names) > 1:
            fields[names[-1]] = empty
        # 남은 결과가 하나라도 있으면 부분 실패다(#459 합의, 2안·3안 같음).
        run_status = "partial_failure" if any(f["status"] != "unknown" for f in fields.values()) else "failure"
        if scenario == "repeated_calls":
            # 3안 역할의 파일 도구 몫 5회를 다 쓴 뒤 거절 1번 + 다시 2번.
            used = 5 if role else 20
            file_calls, rejected = used, 3
            log += [{"tool": "read_file", "code": None}] * used + [{"tool": "read_file", "code": "call_limit_reached"}] * 3

    # 마지막 요청의 결과를 모르는 상황: 응답을 못 받았거나(llm_error), 받았지만 완료 줄을 못 남겼다(audit_failed).
    lost = {"llm_error": "error", "llm_error_first": "error", "audit_failed": "unknown"}.get(scenario)
    tag = {"role": role} if role else {}
    return {
        "role": role, "run_status": run_status, "stop_reason": stop_reason,
        "errors": [{"code": code, **tag} for code in codes], "fields": fields,
        "usage": _usage(calls, lost is not None, file_calls, rejected),
        "llm_calls": [_llm_call(role, lost if i == calls - 1 else None) for i in range(calls)],
        "tool_log": [dict(entry) for entry in log],
        "modules": [{**tag, "module": "llm", "calls": calls, "elapsed_ms": 90.0 * calls, "cpu_ms": 1.0 * calls}] if calls else [],
        "elapsed_ms": 100 * calls,
    }


def _usage(calls: int, unmeasured: bool, file_calls: int, rejected: int) -> dict[str, Any]:
    # 사용량을 모르는 호출이 있으면 합계는 0이 아니라 null이다(#459).
    total = (lambda each: None) if unmeasured else (lambda each: each * calls)
    return {"calls": calls, "input_tokens": total(1000), "output_tokens": total(100), "cost_usd": total(0.001),
            "unmeasured_calls": 1 if unmeasured else 0, "unreadable_audit_lines": 0, "tool_calls": file_calls, "tool_calls_rejected": rejected}


def _llm_call(role: str | None, lost: str | None) -> dict[str, Any]:
    failed = lost is not None
    # 역할·사례를 합쳐도 겹치지 않게 요청마다 새 식별자를 만든다(#459는 같은 call_id를 한 건으로 합친다).
    return {"call_id": uuid4().hex, "role": role, "status": lost or "ok",
            "billed": None if failed else True, "ts": "2026-12-31T01:00:00+00:00", "model_requested": "mock",
            "model_actual": None if failed else "mock", "prompt_sha256": "0" * 64,
            "usage": None if failed else {"prompt_tokens": 1000, "completion_tokens": 100},
            "elapsed_ms": None if lost == "unknown" else 90}
