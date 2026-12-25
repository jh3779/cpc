"""② 진입점·포트 도구(#417 PoC). 에이전트는 서비스 루트만 넘기고, 시작 명령 판정은 도구 안에서 부른다.

analyze_entry_port_tool(project_root) -> {"run_status", "fields": {"entry", "port"}, "errors": [{"code", "path"}]}

시작 명령을 에이전트에게서 받지 않는 이유는, 모델이 고친 명령으로 판정하지 않게 하기 위해서다.
시작 명령을 읽다 난 오류(깨진 `package.json` 등)도 함께 돌려준다. 루트가 허용 범위 안인지는 부르는 쪽이 확인해야 한다.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

from .analyzer_rules import is_link_or_reparse_point
from .entry_port import analyze_entry_port
from .start_command import analyze_start_command

__all__ = ["TOOL", "analyze_entry_port_tool"]

TOOL: dict[str, Any] = {
    "name": "analyze_entry_port",
    "description": "서비스 루트의 진입점과 내부 포트를 근거와 함께 돌려준다. 저장소의 명령은 읽기만 한다.",
    "parameters": {
        "type": "object",
        "properties": {"project_root": {"type": "string", "description": "허용된 범위 안의 서비스 루트"}},
        "required": ["project_root"],
        "additionalProperties": False,
    },
}


def analyze_entry_port_tool(project_root: str | Path) -> dict[str, Any]:
    """도구 `analyze_entry_port`의 응답을 만든다."""
    root = Path(project_root)
    if not root.is_dir() or is_link_or_reparse_point(root.lstat()):
        return {"run_status": "failure", "fields": {}, "errors": [{"code": "invalid_root", "path": None}]}
    start = analyze_start_command(root)
    result = analyze_entry_port(root, start["field"])
    errors = start["errors"] + [error for error in result["errors"] if error not in start["errors"]]
    return {"run_status": "partial_failure" if errors else "success", "fields": result["fields"], "errors": errors}
