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
from .poc_fields import SET_FIELDS, STATUSES, field
from .secret_values import SECRET_VALUE
from .start_command import analyze_start_command, has_secret_sign

BUILD_FIELDS = ("build_tool", "build_command")
_CODE = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
__all__ = ["BUILD_FIELDS", "TOOL", "analyze_build_run", "run_part"]


_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_.+-]{0,99}")
# 선언된 버전: `3.12`, `21-ea`, `>=3.11,<3.13`, `~=3.12`, `^20 || ^22`, `lts/iron`. 닫힌 글자 집합과 길이로만 받는다.
_VERSION = re.compile(r"[0-9A-Za-z^~<>=!*][0-9A-Za-z.+_^~<>=!*,|/ -]{0,31}")
_VERSION_PATH = re.compile(r"(?<![0-9A-Za-z])/|/(?![0-9A-Za-z*])")   # `/`는 `lts/iron`처럼 글자 사이에만. `~/…`는 경로다
# 절대 경로·홈 경로·드라이브 경로. 옵션 이름에 바로 붙인 경로(`-I/opt/include`, `-isystem/opt/sdk`)와,
# 다른 기호 바로 뒤의 사용자·시스템 폴더(`x@/Users/…`)도 잡는다.
# 상대 경로 안의 폴더 이름(`apps/home/vite.config.ts`의 `home`)은 로컬 경로가 아니다.
_LOCAL_PATH = re.compile(
    r"(?:^|[=\s\"':,(;|&<>])(?:/|~|\\|[A-Za-z]:[\\/])"            # 인자 맨 앞이나 구분 글자 뒤의 경로
    r"|(?:^|\s)-{1,2}[A-Za-z][A-Za-z-]*/"                          # 옵션 이름에 붙인 절대 경로
    r"|(?<![A-Za-z0-9_.-])/(?:Users|home|root|private|var/folders)/"  # 경로 이름 글자가 아닌 것 뒤의 사용자·시스템 폴더
    r"|[A-Za-z]:\\")
_MAX_ITEMS = 100
_TASK_NAME = re.compile(r":?[A-Za-z0-9_][A-Za-z0-9_-]*(?::[A-Za-z0-9_-]+)*")
_BARE_FLAG = re.compile(r"--(?:[A-Za-z][A-Za-z-]*)?")          # 값을 품지 않는 긴 옵션과 `--`


def _relative(path: Any) -> str | None:
    if not isinstance(path, str) or os.path.isabs(path) or path.startswith(("~", "\\")) or _LOCAL_PATH.search(path) or ".." in Path(path).parts:
        return None
    return path


def _name(value: Any) -> bool:
    return isinstance(value, str) and _NAME.fullmatch(value) is not None and not SECRET_VALUE.search(value)


# 값을 받지 않는 Gradle 플래그. 이 밖의 플래그 바로 뒤 토큰은 그 플래그의 값일 수 있어 태스크 이름으로 보지 않는다(`-x`의 값은 태스크 이름).
_GRADLE_SWITCHES = frozenset({
    "-x", "-q", "-w", "-i", "-d", "-s", "-S", "-a", "-m", "-t", "--quiet", "--warn", "--info", "--debug", "--stacktrace",
    "--full-stacktrace", "--daemon", "--no-daemon", "--parallel", "--no-parallel", "--offline", "--refresh-dependencies",
    "--continue", "--build-cache", "--no-build-cache", "--configuration-cache", "--no-configuration-cache", "--scan",
    "--no-scan", "--rerun-tasks", "--profile", "--dry-run"})


def _gradle_task(tokens: list[str], i: int) -> bool:
    previous = tokens[i - 1]
    return bool(":" in tokens[i] and _TASK_NAME.fullmatch(tokens[i])) and (not previous.startswith("-") or previous in _GRADLE_SWITCHES)


def _without_names(tokens: list[str]) -> list[str]:
    """npm·pnpm·yarn의 스크립트 이름과 Gradle 태스크 이름을 중립 낱말로 바꾼 사본.

    `build:auth`의 `auth`는 이름이지 값이 아니라서 비밀 낱말 판정에서 뺀다. 키 모양의 이름은 바꾸지 않고,
    이름 뒤에 값이 될 수 있는 인자가 하나라도 있으면(`token:set <값>`) 아무것도 바꾸지 않는다.
    """
    head = tokens[0].rsplit("/", 1)[-1] if tokens else ""
    gradle = head in ("gradle", "gradlew")
    if gradle:
        first = next((i for i in range(1, len(tokens)) if _gradle_task(tokens, i)), None)
    elif head in ("npm", "pnpm", "yarn") and "run" in tokens[1:]:
        first = tokens.index("run", 1) + 1
    else:
        first = 1 if head in ("pnpm", "yarn") else None
    if first is None or first >= len(tokens) or not _TASK_NAME.fullmatch(tokens[first]):
        return tokens
    names = [first]
    for i in range(first + 1, len(tokens)):
        if gradle and _gradle_task(tokens, i):
            names.append(i)
        elif not (_BARE_FLAG.fullmatch(tokens[i]) or gradle and (tokens[i] == "-x"                         # `-x` 뒤는 뺄 태스크 이름만
                                                              or tokens[i - 1] == "-x" and _TASK_NAME.fullmatch(tokens[i]))):
            return tokens
    return ["name" if i in names and not SECRET_VALUE.search(token) else token for i, token in enumerate(tokens)]


def _text(value: Any) -> bool:
    return (isinstance(value, str) and 0 < len(value.strip()) <= 200 and value.isprintable()
            and not _LOCAL_PATH.search(value) and not has_secret_sign(_without_names(value.split())))


def _version(value: Any) -> bool:
    return (isinstance(value, str) and _VERSION.fullmatch(value) is not None and value == value.strip()
            and not _VERSION_PATH.search(value) and not SECRET_VALUE.search(value))


def _safe(name: str, value: Any) -> bool:
    """후보 하나의 값이 결과에 실어도 되는 모양인지. 집합 필드의 후보는 이름 하나다."""
    if name == "build_command":
        return _text(value)
    if name == "is_server":
        return type(value) is bool                       # 참·거짓만. `1`·`"true"`는 받지 않는다
    return _version(value) if name == "version" else _name(value)


def _proof(items: Any) -> list[dict[str, Any]]:
    return [{"path": path, "line_start": e["line_start"], "line_end": e["line_end"]}
            for e in items or [] if isinstance(e, dict) and (path := _relative(e.get("path"))) is not None
            and type(e.get("line_start")) is int and type(e.get("line_end")) is int]


def _clean_field(name: str, item: Any) -> dict[str, Any] | None:
    """약속한 키만 새로 만든다. 상태가 모르는 값이거나 값·후보의 모양이 틀리면 None."""
    if not isinstance(item, dict) or item.get("status") not in STATUSES:
        return None
    value, options = item.get("value"), item.get("candidates") or []
    if not isinstance(options, list) or len(options) > _MAX_ITEMS or not all(isinstance(o, dict) and _safe(name, o.get("value")) for o in options):
        return None
    if value is not None:
        if name in SET_FIELDS:
            if not (isinstance(value, list) and len(value) <= _MAX_ITEMS and all(map(_name, value))):
                return None
            value = list(value)
        elif not _safe(name, value):
            return None
    elif item["status"] == "confirmed" and not (name in SET_FIELDS and options):
        return None
    reason = item.get("reason")
    return field(item["status"], value, _proof(item.get("evidence")),
                 [{"value": o["value"], "evidence": _proof(o.get("evidence"))} for o in options],
                 reason if isinstance(reason, str) and _CODE.match(reason) else None)


def run_part(part: Callable[[Path], dict[str, Any]] | None, root: Path, names: tuple[str, ...],
             failure: str) -> tuple[dict[str, dict[str, Any]], list[dict[str, Any]]]:
    """주입한 분석 함수를 불러 `names` 필드만 받는다. 함수가 없으면 `not_implemented`, 실패·틀린 모양은 `failure`."""
    if part is None:
        return {name: field("unknown", reason="not_implemented") for name in names}, []
    try:
        result = part(root)
        fields = {name: _clean_field(name, result["fields"].get(name)) for name in names}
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
