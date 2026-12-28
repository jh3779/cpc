"""#417 PoC 3안: 네 역할을 차례로 실행하고 코드로 결과를 모은다(관리자 에이전트 없음).

run_arm3(case_dir, *, case_id, commit, service_root=".", budget, model, synthetic_confirmed, build, inspect_env, inspect_stack, ...) -> record

- 역할 하나는 공통 실행 함수 `agent_run.run_agent`를 한 번 부른다. 역할 몫의 예산, 도구 상한, 답 검사, 역할 실패 처리는 그 함수가 맡는다.
- 인자는 2안(`run_arm2`)과 같다. `build`·`inspect_env`·`inspect_stack`에는 0안(`run_arm0`)에 넘긴 것과 **같은 함수**를 넘긴다.
- ①③의 지시문은 2안의 글, ②④는 `poc_role_prompts`의 글이다. 방식끼리 같은 조건으로 비교하기 위해서다.
- 역할끼리 결과를 보지 않는다.
- 승인받은 전체 호출 상한(`llm_call_cap`)이나 감사 실패(`audit_failed`)가 오면 남은 역할을 부르지 않고 그때까지의 결과를 돌려준다
  (`docs/02_technical-design/PoC-실행함수-명세-20261225.md` 5·6절). 실험을 멈추는 것은 돌려받은 `errors`를 보고 부르는 쪽이 한다.
  부르지 않은 역할의 필드는 `unknown`(`not_run`)이고 `roles`에는 `failure`로 적는다(팀 합의 ⬜).
- 읽을 수 없는 감사 줄은 사례 합계에만 한 번 더한다(명세 3절).
- 결과는 `poc_runner.write_record`로 저장한다. 사례마다 새 프로세스와 새 `budget`으로 부른다.
"""
from __future__ import annotations

import os
from collections.abc import Callable
from pathlib import Path
from typing import Any

from .agent_run import run_agent
from .poc_agent_tools import Part, analysis_tools, file_tools
from .poc_arm2 import ENV_DB_DUTY, STACK_DUTY
from .poc_budget import ROLES
from .poc_fields import field
from .poc_measure import measure
from .poc_role_prompts import ROLE_INSTRUCTIONS, compose_instructions
from .service_root import service_root_in

__all__ = ["INSTRUCTIONS", "ROLE_FIELDS", "ROLE_TOOLS", "run_arm3"]

# 역할 이름은 예산 객체와 같고, 담당 필드는 #483·#499와 같다. 필드 순서는 결과 형식(#459)을 따른다.
ROLE_FIELDS: dict[str, tuple[str, ...]] = {
    "language": ("is_server", "language", "version", "framework"),
    "entrypoint": ("entry", "port"),
    "db_env": ("env_names", "db_candidates"),
    "build_run": ("build_tool", "build_command", "start_command"),
}
ROLE_TOOLS: dict[str, str] = {
    "language": "analyze_stack", "entrypoint": "analyze_entry_port",
    "db_env": "analyze_env_db", "build_run": "analyze_build_run",
}
INSTRUCTIONS: dict[str, str] = {
    "language": compose_instructions(ROLE_TOOLS["language"], STACK_DUTY),
    "db_env": compose_instructions(ROLE_TOOLS["db_env"], ENV_DB_DUTY),
    **ROLE_INSTRUCTIONS,
}
_HALTS = ("llm_call_cap", "audit_failed")          # 이 코드가 오면 남은 역할을 부르지 않는다
_BUDGET_REASONS = ("calls", "tokens", "cost")
_USAGE = ("calls", "input_tokens", "output_tokens", "cost_usd", "unmeasured_calls", "unreadable_audit_lines",
          "tool_calls", "tool_calls_rejected")


def run_arm3(case_dir: str | Path, *, case_id: str, commit: str, budget: Any, model: str, synthetic_confirmed: bool,
             service_root: str | Path = ".", build: Part | None = None, inspect_env: Part | None = None,
             inspect_stack: Part | None = None, max_calls: int | None = None, audit_path: str | None = None,
             max_output_tokens: int | None = None, agent: Callable[..., dict[str, Any]] = run_agent) -> dict[str, Any]:
    """사례 하나를 3안으로 실행해 결과 기록(#459)을 돌려준다. `agent`는 시험에서 모의 응답으로 바꿔 끼우는 자리다."""
    analysis = analysis_tools(build=build, inspect_env=inspect_env, inspect_stack=inspect_stack)
    given = {"service_root": service_root, "case_dir": case_dir, "budget": budget, "model": model,
             "synthetic_confirmed": synthetic_confirmed, "max_calls": max_calls, "audit_path": audit_path,
             "max_output_tokens": max_output_tokens}

    def run_roles() -> tuple[dict[str, Any], str | None]:
        results: dict[str, Any] = {}
        for role in ROLES:
            results[role] = agent(role, instructions=INSTRUCTIONS[role], fields=ROLE_FIELDS[role],
                                  tools=[analysis[ROLE_TOOLS[role]], *file_tools()], **given)
            if any(error["code"] in _HALTS for error in results[role]["errors"]):
                return results, results[role]["stop_reason"]
        return results, None

    (results, halted), measurements = measure(run_roles)
    fields: dict[str, Any] = {}
    roles: dict[str, Any] = {}
    errors: list[dict[str, Any]] = []
    llm_calls: list[dict[str, Any]] = []
    for role in ROLES:
        result = results.get(role)
        if result is None:
            fields.update({name: field("unknown", reason="not_run") for name in ROLE_FIELDS[role]})
            roles[role] = {"run_status": "failure", "stop_reason": halted, "calls": 0, "input_tokens": 0,
                           "output_tokens": 0, "elapsed_ms": 0, "tool_calls": 0, "tool_calls_rejected": 0}
            continue
        fields.update(result["fields"])
        errors += [error for error in result["errors"] if error not in errors]
        llm_calls += result["llm_calls"]
        usage = result["usage"]
        roles[role] = {"run_status": result["run_status"], "stop_reason": result["stop_reason"],
                       "calls": usage["calls"], "input_tokens": usage["input_tokens"],
                       "output_tokens": usage["output_tokens"], "elapsed_ms": result["elapsed_ms"],
                       "tool_calls": usage["tool_calls"], "tool_calls_rejected": usage["tool_calls_rejected"]}

    if all(role["run_status"] == "success" for role in roles.values()):
        run_status = "success"
    else:
        run_status = "partial_failure" if any(f["status"] != "unknown" for f in fields.values()) else "failure"
    # 전체를 멈춘 이유가 먼저고, 다음이 예산 상한이다. 예산과 무관하게 네 역할이 모두 중단되면 `error`, 일부만이면 `roles`에만 남긴다(#517에서 합의).
    stops = [role["stop_reason"] for role in roles.values()]
    stop_reason = halted or next((stop for stop in stops if stop in _BUDGET_REASONS), "error" if all(stops) else None)
    root = service_root_in(case_dir, service_root)
    return {"schema_version": "draft-1", "case_id": case_id, "arm": 3, "commit": commit,
            # 거절된 폴더는 0안·1안처럼 null이다. 받은 글자는 사례 밖의 경로일 수 있어 남기지 않는다
            "service_root": None if root is None else root.relative_to(os.path.realpath(case_dir)).as_posix(),
            "rule_version": commit, "model_config": model, "run_status": run_status, "stop_reason": stop_reason,
            "errors": errors, "roles": roles, "fields": {name: fields[name] for names in ROLE_FIELDS.values() for name in names},
            "measurements": {**measurements, "github_api_calls": 0,     # 로컬 폴더만 읽는다
                             "modules": [row for result in results.values() for row in result["modules"]],
                             "parallel_estimate_ms": max((r["elapsed_ms"] for r in roles.values()), default=0)},
            "usage": _case_usage([result["usage"] for result in results.values()]), "llm_calls": llm_calls}


def _case_usage(usages: list[dict[str, Any]]) -> dict[str, Any]:
    """역할 사용량의 합. 모르는 값이 하나라도 있으면 그 합계는 null이다. 읽을 수 없는 감사 줄은 여기서 한 번만 더한다."""
    total = {key: None if any(u[key] is None for u in usages) else sum(u[key] for u in usages) for key in _USAGE}
    if total["cost_usd"] is not None:
        total["cost_usd"] = round(total["cost_usd"], 10)
    bad_lines = total.pop("unreadable_audit_lines")
    if bad_lines and total["calls"] is not None:
        total.update(calls=total["calls"] + bad_lines, unmeasured_calls=total["unmeasured_calls"] + bad_lines,
                     input_tokens=None, output_tokens=None, cost_usd=None)
    return total
