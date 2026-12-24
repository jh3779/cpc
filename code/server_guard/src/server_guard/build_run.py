"""④ 빌드·실행 설정 도구의 실제 연결(#417 PoC). 시작 명령은 `start_command`가, 빌드 도구·빌드 명령은 주입받은 함수가 판정한다.

analyze_build_run(project_root, *, build) -> {"run_status", "fields", "errors"}   (모의 응답과 같은 모양)
build(root) -> {"fields": {"build_tool", "build_command"}, "errors": [{"code", "path"}]}   # 빌드 함수의 모양은 가정이며 확인 전이다.

주입받은 함수가 실패해도 시작 명령은 남긴다. 예외 문구와 절대 경로는 내보내지 않는다.
"""
from __future__ import annotations

import os
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

from .analyzer_rules import is_link_or_reparse_point
from .build_run_mock import TOOL
from .poc_fields import STATUSES, field
from .start_command import analyze_start_command

BUILD_FIELDS = ("build_tool", "build_command")
_CODE = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
__all__ = ["BUILD_FIELDS", "TOOL", "analyze_build_run", "run_part"]


def _relative(path: Any) -> str | None:
    if not isinstance(path, str) or os.path.isabs(path) or re.match(r"^[A-Za-z]:|^\\\\", path) or ".." in Path(path).parts:
        return None
    return path


def _clean_field(item: Any) -> dict[str, Any] | None:
    """약속한 키만 옮긴다. 상태가 모르는 값이면 None."""
    if not isinstance(item, dict) or item.get("status") not in STATUSES:
        return None
    proof = [{"path": path, "line_start": e["line_start"], "line_end": e["line_end"]}
             for e in item.get("evidence") or [] if isinstance(e, dict) and (path := _relative(e.get("path"))) is not None
             and type(e.get("line_start")) is int and type(e.get("line_end")) is int]
    reason = item.get("reason")
    return field(item["status"], item.get("value"), proof, item.get("candidates") or [],
                 reason if isinstance(reason, str) and _CODE.match(reason) else None)


def run_part(part: Callable[[Path], dict[str, Any]] | None, root: Path, names: tuple[str, ...],
             failure: str) -> tuple[dict[str, dict[str, Any]], list[dict[str, Any]]]:
    """주입한 분석 함수를 불러 `names` 필드만 받는다. 함수가 없으면 `not_implemented`, 실패·틀린 모양은 `failure`."""
    if part is None:
        return {name: field("unknown", reason="not_implemented") for name in names}, []
    try:
        result = part(root)
        fields = {name: _clean_field(result["fields"].get(name)) for name in names}
        errors = [{"code": e["code"] if _CODE.match(str(e.get("code", ""))) else failure, "path": _relative(e.get("path"))}
                  for e in result.get("errors") or []]
    except Exception:                                    # 다른 분석의 결과는 남긴다. 예외 문구에는 경로·값이 섞일 수 있어 버린다
        fields, errors = {name: None for name in names}, []
    missing = [name for name, item in fields.items() if item is None]
    if missing:
        errors.append({"code": failure, "path": None})
    return {name: item or field("unknown", reason=failure) for name, item in fields.items()}, errors


def analyze_build_run(project_root: str | Path, *, build: Callable[[Path], dict[str, Any]]) -> dict[str, Any]:
    """도구 `analyze_build_run`의 응답을 만든다. 루트가 허용 범위 안인지는 부르는 쪽이 확인해야 한다."""
    root = Path(project_root)
    if not root.is_dir() or is_link_or_reparse_point(root.lstat()):
        return {"run_status": "failure", "fields": {}, "errors": [{"code": "invalid_root", "path": None}]}
    start = analyze_start_command(root)
    fields, errors = run_part(build, root.resolve(), BUILD_FIELDS, "build_analysis_failed")
    errors = start["errors"] + [e for e in errors if e not in start["errors"]]
    return {"run_status": "partial_failure" if errors else "success",
            "fields": {**fields, "start_command": start["field"]}, "errors": errors}
