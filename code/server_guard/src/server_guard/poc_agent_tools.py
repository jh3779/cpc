"""2안·3안의 에이전트가 쓰는 도구 목록(#417 PoC, 팀 합의 ⬜).

analysis_tools(*, build, inspect_env, inspect_stack) -> {도구 이름: Tool}     분석 도구 ①~④. 3안은 역할의 도구 하나만 고른다.
file_tools() -> [Tool]                                                       파일 도구 세 개

- 받는 함수는 `poc_runner.run_arm0`의 같은 이름 인자와 같다. **0안과 같은 함수를 넘겨야** 도구가 확정한 값이 0안과 같다.
- 도구의 결과도 0안과 같은 방법(`build_run.run_part`, `without_other_languages`)으로 정리해 모델에 보여 준다. 1안의 모델이 보는 규칙 결과와 같다. 넘기지 않은 자리는 `not_implemented`로 답한다.
"""
from __future__ import annotations

from collections.abc import Callable
from functools import partial
from pathlib import Path
from typing import Any

from .agent_loop import Tool
from .build_run import analyze_build_run, run_part
from .build_run_mock import TOOL as BUILD_TOOL
from .entry_port_tool import TOOL as ENTRY_TOOL, analyze_entry_port_tool
from .poc_file_tools import FILE_TOOLS
from .poc_runner import ENV_FIELDS, STACK_FIELDS, without_other_languages

__all__ = ["analysis_tools", "file_tools"]

Part = Callable[[Path], dict[str, Any]]


def analysis_tools(*, build: Part | None = None, inspect_env: Part | None = None, inspect_stack: Part | None = None) -> dict[str, Tool]:
    def fields_tool(part: Part | None, names: tuple[str, ...], failure: str, root: Path) -> dict[str, Any]:
        fields, errors = run_part(part, root, names, failure)
        fields = {name: without_other_languages(name, item) for name, item in fields.items()}
        return {"run_status": "partial_failure" if errors else "success", "fields": fields, "errors": errors}

    tools = (
        Tool(_spec("analyze_stack", "서비스 루트의 서버 여부·언어·버전·프레임워크를 근거와 함께 돌려준다. 저장소의 명령은 읽기만 한다."),
             partial(_call, partial(fields_tool, inspect_stack, STACK_FIELDS, "stack_analysis_failed")), analysis=True),
        Tool(ENTRY_TOOL, partial(_call, analyze_entry_port_tool), analysis=True),
        Tool(_spec("analyze_env_db", "서비스 루트에서 쓰는 환경변수 이름과 DB 후보를 근거와 함께 돌려준다. 환경변수 값은 읽어도 돌려주지 않는다."),
             partial(_call, partial(fields_tool, inspect_env, ENV_FIELDS, "env_analysis_failed")), analysis=True),
        # `build`가 없어도 시작 명령은 판정한다(`run_part`가 None을 받는다)
        Tool(BUILD_TOOL, partial(_call, partial(analyze_build_run, build=build)), analysis=True),      # type: ignore[arg-type]
    )
    return {tool.name: tool for tool in tools}


def file_tools() -> list[Tool]:
    return [Tool(spec, call) for spec, call in FILE_TOOLS]


def _call(part: Callable[[Path], dict[str, Any]], root: Path) -> dict[str, Any]:
    return part(root)


def _spec(name: str, description: str) -> dict[str, Any]:
    return {**ENTRY_TOOL, "name": name, "description": description}
