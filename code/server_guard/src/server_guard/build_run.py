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
VERSION_PATH = re.compile(r"(?<![0-9A-Za-z])/|/(?![0-9A-Za-z*])")   # `/`는 `lts/iron`처럼 글자 사이에만. `~/…`는 경로다
# 절대 경로·홈 경로·드라이브 경로. 한 글자 옵션에 바로 붙인 절대 경로(`-I/opt/include`, `"-I/opt/include"`, `CFLAGS=-I/opt`)도 잡는다.
# 여러 글자 옵션(`--out-dir/dist`)과 옵션에 붙인 상대 경로(`-Isrc/include`)는 저장소 안 경로일 수 있어 여기서 막지 않는다.
_LOCAL_PATH = re.compile(
    r"(?:^|[=\s\"':,(;|&<>])(?:/|~|\\|[A-Za-z]:[\\/])"            # 인자 맨 앞이나 구분 글자 뒤의 경로
    r"|(?:^|[\s\"'=])-[A-Za-z]/"                                   # 한 글자 옵션에 붙인 절대 경로(따옴표·대입 뒤의 옵션 포함)
    r"|[A-Za-z]:\\")
# 사용자·시스템 폴더는 어디에 있든 로컬 경로로 본다. 하나만 예외다: 저장소 안 상대 경로의 한 마디일 때
# (`apps/home/vite.config.ts`). 상대 경로는 맨 앞이나 공백·따옴표·`=` 바로 뒤에서 이름 글자로 시작해 거기까지 이어진 것만 인정한다.
# `-I/home/…`, `"-I/home/…"`, `$P/Users/…`, `x@/home/…`는 그렇게 시작하지 않으므로 전처럼 막는다.
_HOME_LIKE = re.compile(r"(?=/(?:Users|home|root|private|var/folders)/)")
# 폴더 이름은 `@`로 시작할 수 있다(npm 범위 이름 `packages/@workspace/home`). 이름 중간·끝의 `@`와 `@`뿐인 이름은 아니다(`x@/Users/…`).
_RELATIVE_HEAD = re.compile(r"(?:^|[\s\"'=])@?[A-Za-z0-9_.][A-Za-z0-9_.-]*(?:/@?[A-Za-z0-9_.-]+)*$")
_MAX_ITEMS = 100
_TASK_NAME = re.compile(r":?[A-Za-z0-9_][A-Za-z0-9_-]*(?::[A-Za-z0-9_-]+)*")
_BARE_FLAG = re.compile(r"--(?:[A-Za-z][A-Za-z-]*)?")          # 값을 품지 않는 긴 옵션과 `--`


def _relative(path: Any) -> str | None:
    if not isinstance(path, str) or os.path.isabs(path) or path.startswith(("~", "\\")) or has_local_path(path) or ".." in Path(path).parts:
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


def has_local_path(text: str) -> bool:
    """절대 경로·홈 경로·드라이브 경로가 들어 있는가."""
    return _LOCAL_PATH.search(text) is not None or any(
        _RELATIVE_HEAD.search(text, 0, found.start()) is None for found in _HOME_LIKE.finditer(text))


def _text(value: Any) -> bool:
    return (isinstance(value, str) and 0 < len(value.strip()) <= 200 and value.isprintable()
            and not has_local_path(value) and not has_secret_sign(_without_names(value.split())))


def _version(value: Any) -> bool:
    return (isinstance(value, str) and _VERSION.fullmatch(value) is not None and value == value.strip()
            and not VERSION_PATH.search(value) and not SECRET_VALUE.search(value))


def _safe(name: str, value: Any) -> bool:
    """후보 하나의 값이 결과에 실어도 되는 모양인지. 집합 필드의 후보는 이름 하나다."""
    if name == "build_command":
        return _text(value)
    if name == "is_server":
        return type(value) is bool                       # 참·거짓만. `1`·`"true"`는 받지 않는다
    return _version(value) if name == "version" else _name(value)


def _listed(items: Any) -> bool:
    """근거 자리는 목록이거나 비어 있어야 한다. 다른 모양을 「근거 없음」으로 읽지 않는다."""
    return items is None or isinstance(items, list)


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
    if not all(_listed(holder.get("evidence")) for holder in (item, *options)):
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


def _clean_or_none(name: str, take: Callable[[str], Any]) -> dict[str, Any] | None:
    """한 필드의 틀린 모양은 그 필드에서 끝난다. 필드를 꺼내는 순간부터 검사를 마칠 때까지 어디서 예외가 나든
    다른 필드의 판정을 버리지 않는다."""
    try:
        return _clean_field(name, take(name))
    except Exception:
        return None


def _clean_errors(result: Any, failure: str) -> list[dict[str, Any]]:
    """오류 목록을 읽지 못하면 실패 한 건, 항목 하나를 읽지 못하면 그 항목만 실패 한 건으로 적는다.
    멀쩡한 앞뒤 항목과 필드 판정은 건드리지 않는다."""
    lost = {"code": failure, "path": None}
    try:
        items = result.get("errors")
        entries = [] if items is None else list(items) if isinstance(items, list) else None
    except Exception:
        entries = None
    if entries is None:
        return [lost]
    out: list[dict[str, Any]] = []
    for e in entries:
        try:
            code = e.get("code") if isinstance(e, dict) else None
            known = isinstance(code, str) and _CODE.match(code) is not None
            entry = {"code": code if known else failure, "path": _relative(e.get("path")) if isinstance(e, dict) else None}
        except Exception:
            known, entry = False, dict(lost)
        if known or entry not in out:
            out.append(entry)
    return out


def run_part(part: Callable[[Path], dict[str, Any]] | None, root: Path, names: tuple[str, ...],
             failure: str) -> tuple[dict[str, dict[str, Any]], list[dict[str, Any]]]:
    """주입한 분석 함수를 불러 `names` 필드만 받는다. 함수가 없으면 `not_implemented`, 실패·틀린 모양은 `failure`.

    함수의 결과를 읽는 도중의 예외는 밖으로 내보내지 않는다 — 부르는 쪽이 이미 계산한 다른 분석 결과를 잃지 않게 한다."""
    if part is None:
        return {name: field("unknown", reason="not_implemented") for name in names}, []
    lost = {"code": failure, "path": None}
    try:
        result = part(root)
        take = result["fields"].get
    except Exception:                                    # 다른 분석의 결과는 남긴다. 예외 문구에는 경로·값이 섞일 수 있어 버린다
        return {name: field("unknown", reason=failure) for name in names}, [lost]
    fields = {name: _clean_or_none(name, take) for name in names}
    errors = _clean_errors(result, failure)
    if None in fields.values() and lost not in errors:
        errors.append(lost)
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


# ---- 다른 모듈(`stack`)이 같은 규칙을 쓰기 위한 공개 이름. 동작은 위와 같다. ----
valid_version = _version
