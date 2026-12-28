"""에이전트의 읽기 전용 파일 도구 세 개(#417 PoC, 팀 합의 ⬜). 규칙은 #483 문서 1절을 따른다.

list_files(root, path=".")                                    -> data {"files": [경로], "skipped_dirs": [경로]}
search_files(root, query, path=".")                           -> data {"matches": [{"path", "line", "text"}]}
read_file(root, path, line_start=1, line_end=None)            -> data {"path", "line_start", "line_end", "total_lines", "content"}
응답은 셋 다 {"run_status", "data", "errors": [{"code", "path"}]}다. FILE_TOOLS는 (모델에 보여 줄 정의, 함수)의 목록이다.

- `root`는 부르는 쪽이 확인한 서비스 루트(`service_root.service_root_in`)다. 받는 경로도 돌려주는 경로도 이 루트 기준이고 구분자는 `/`다.
- 비밀 파일(`.env*` 등)은 목록에 존재만 나오고, 검색과 읽기에서 뺀다. 링크와 하드링크 파일은 셋 다 `unsafe_file`로 거절한다.
- 목록과 검색은 `node_modules`·`test` 같은 폴더를 건너뛴다. `read_file`은 `dist/server.js`처럼 직접 지정하면 읽지만 `.git` 안은 읽지 않는다.
- 돌려주는 내용은 비밀값을 가린 것이고 검색도 가린 내용에서 한다. 가리기는 어림이라 안전 경계가 아니다(`poc_masking`).
- 부르는 횟수의 상한은 세지 않는다(`agent_loop`).
"""
from __future__ import annotations

import os
import stat
from collections import deque
from collections.abc import Callable
from itertools import islice
from pathlib import Path, PurePosixPath
from typing import Any

from .analyzer_llm import MAX_SCAN_ENTRIES, UnsafeFile, read_safe_bytes
from .analyzer_rules import MAX_DIRS, MAX_FILES, is_link_or_reparse_point, is_secret_file
from .poc_fields import SKIPPED_DIRS
from .poc_masking import mask_values
from .secret_values import redact_secrets

__all__ = ["FILE_TOOLS", "MAX_LINES", "MAX_MATCHES", "list_files", "read_file", "search_files"]

MAX_MATCHES = 50
MAX_LINES = 200
_MAX_QUERY = 200
_MAX_SHOWN = 400                                                 # 검색 결과 한 줄의 글자 수. 압축된 한 줄짜리 파일이 대화를 채우지 않게


class _Refused(Exception):
    """요청 자체를 거절한다. 인자는 #483의 오류 코드다."""


def _tool(name: str, description: str, required: list[str], **properties: tuple[str, str]) -> dict[str, Any]:
    known = {"project_root": ("string", '항상 "."'), **properties}
    return {"name": name, "description": description, "parameters": {
        "type": "object", "properties": {key: {"type": kind, "description": about} for key, (kind, about) in known.items()},
        "required": ["project_root", *required], "additionalProperties": False}}


def _error(code: str, path: str | None) -> dict[str, Any]:
    return {"code": code, "path": path}


def _answer(data: dict[str, Any], errors: list[dict[str, Any]]) -> dict[str, Any]:
    return {"run_status": "partial_failure" if errors else "success", "data": data, "errors": errors}


def _refusal(code: str) -> dict[str, Any]:
    """거절한 응답. 모델이 적은 경로는 돌려주지 않는다(로컬 경로가 섞일 수 있고 모델이 이미 안다)."""
    return {"run_status": "failure", "data": {}, "errors": [_error(code, None)]}


def _is_git(part: str) -> bool:
    """대소문자를 가리지 않는 파일 시스템에서는 `.GIT`도 같은 폴더다."""
    return part.lower() == ".git"


def _find(root: Path, path: str) -> Path:
    """`path`가 가리키는 실제 파일이나 폴더. 루트 밖, 비밀 파일, 링크, 없는 경로는 거절한다."""
    wanted = PurePosixPath(path)
    if not path or "\0" in path or "\\" in path:
        raise _Refused("invalid_arguments")
    if ".." in wanted.parts or wanted.is_absolute() or Path(path).anchor or path.startswith("~"):
        raise _Refused("path_outside_root")
    current = root
    for part in wanted.parts:
        if is_secret_file(part.lower()):
            raise _Refused("secret_file")
        if _is_git(part):
            raise _Refused("unsafe_file")
        current = current / part
        try:
            if is_link_or_reparse_point(current.lstat()):
                raise _Refused("unsafe_file" if current.resolve().is_relative_to(root) else "path_outside_root")
        except (FileNotFoundError, NotADirectoryError):
            raise _Refused("not_found") from None
        except (OSError, ValueError, RuntimeError):              # 이름이 너무 길거나, 권한이 없거나, 링크가 돌고 돈다
            raise _Refused("unreadable") from None
    return current


def _walk(root: Path, start: Path, errors: list[dict[str, Any]]) -> tuple[list[tuple[Path, str]], list[str]]:
    """(읽을 수 있는 파일과 비밀 파일의 (실제 경로, 상대 경로), 건너뛴 폴더). 얕은 폴더부터 이름순으로 본다. 상한을 넘으면 `explore_limit`를 남긴다."""
    files: list[tuple[Path, str]] = []
    skipped: list[str] = []
    waiting, folders, seen, scanned = deque([start]), 0, 0, 0
    while waiting:
        if folders >= MAX_DIRS:
            errors.append(_error("explore_limit", None))
            break
        folder = waiting.popleft()
        folders += 1
        shown = folder.relative_to(root).as_posix()
        parts = folder.relative_to(root).parts
        if SKIPPED_DIRS.intersection(parts) or any(map(_is_git, parts)):
            skipped.append(shown)
            continue
        try:
            with os.scandir(folder) as entries:
                children = list(islice(entries, MAX_SCAN_ENTRIES - scanned + 1))
        except OSError:
            errors.append(_error("unreadable", shown))
            continue
        scanned += len(children)
        if scanned > MAX_SCAN_ENTRIES:                           # 덜 읽은 폴더는 버린다. 일부만 쓰면 결과가 읽은 순서에 따라 달라진다
            errors.append(_error("explore_limit", None))
            break
        for child in sorted(children, key=lambda item: (item.name.lower(), item.name)):
            path = folder / child.name
            shown = path.relative_to(root).as_posix()
            if not shown.isprintable() or redact_secrets(shown)[1]:      # 글자로 옮길 수 없거나 비밀값이 든 이름
                errors.append(_error("unreadable", None))
                continue
            try:
                info = path.lstat()
            except OSError:
                errors.append(_error("unreadable", shown))
                continue
            if stat.S_ISDIR(info.st_mode) and not is_link_or_reparse_point(info):
                waiting.append(path)
                continue
            if seen >= MAX_FILES:
                errors.append(_error("explore_limit", None))
                return files, skipped
            seen += 1
            if is_link_or_reparse_point(info) or not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                errors.append(_error("unsafe_file", shown))
            else:
                files.append((path, shown))
    return files, skipped


def _text(root: Path, path: Path) -> str:
    """비밀값을 가린 본문. 읽지 못하면 `_Refused`다."""
    try:
        text = read_safe_bytes(path, root).decode("utf-8-sig", errors="replace")
    except UnsafeFile as exc:
        raise _Refused({"file_too_large": "too_large", "secret_file": "secret_file"}.get(str(exc), "unsafe_file")) from None
    except (OSError, ValueError):
        raise _Refused("unreadable") from None
    if "\0" in text:                                             # 글자 파일이 아니다
        raise _Refused("unreadable")
    return mask_values(text, path.name)


def list_files(root: Path, path: str = ".") -> dict[str, Any]:
    errors: list[dict[str, Any]] = []
    try:
        start = _find(root, path)
        if not start.is_dir():
            raise _Refused("invalid_arguments")
    except _Refused as exc:
        return _refusal(str(exc))
    files, skipped = _walk(root, start, errors)
    return _answer({"files": [shown for _, shown in files], "skipped_dirs": skipped}, errors)


def search_files(root: Path, query: str, path: str = ".") -> dict[str, Any]:
    """`query`가 그대로 들어 있는 줄(대소문자 구분, 정규식 아님). `path`는 폴더나 파일이다."""
    errors: list[dict[str, Any]] = []
    try:
        if not query.strip() or "\n" in query or len(query) > _MAX_QUERY:
            raise _Refused("invalid_arguments")
        start = _find(root, path)
        files = _walk(root, start, errors)[0] if start.is_dir() else [(start, start.relative_to(root).as_posix())]
    except _Refused as exc:
        return _refusal(str(exc))
    matches: list[dict[str, Any]] = []
    for file, shown in files:
        if is_secret_file(file.name.lower()):
            continue
        try:
            lines = _text(root, file).split("\n")
        except _Refused as exc:
            errors.append(_error(str(exc), shown))
            continue
        for number, line in enumerate(lines, 1):
            if query not in line:
                continue
            if len(matches) >= MAX_MATCHES:
                errors.append(_error("explore_limit", None))
                return _answer({"matches": matches}, errors)
            at = max(0, line.index(query) - _MAX_SHOWN // 2)
            matches.append({"path": shown, "line": number, "text": line[at:at + _MAX_SHOWN]})
    return _answer({"matches": matches}, errors)


def read_file(root: Path, path: str, line_start: int = 1, line_end: int | None = None) -> dict[str, Any]:
    """`줄 번호: 내용`으로 적은 구간. 한 번에 200줄까지이고, 더 있으면 `line_end`가 `total_lines`보다 작다."""
    try:
        file = _find(root, path)
        if not file.is_file():
            raise _Refused("invalid_arguments" if file.is_dir() else "unsafe_file")
        lines = _text(root, file).split("\n")
        last = len(lines) if line_end is None else min(line_end, len(lines))
        if not 1 <= line_start <= last:
            raise _Refused("invalid_arguments")
    except _Refused as exc:
        return _refusal(str(exc))
    last = min(last, line_start + MAX_LINES - 1)
    content = "\n".join(f"{number}: {lines[number - 1]}" for number in range(line_start, last + 1))
    return _answer({"path": file.relative_to(root).as_posix(), "line_start": line_start, "line_end": last, "total_lines": len(lines),
                    "content": content}, [])


FILE_TOOLS: tuple[tuple[dict[str, Any], Callable[..., dict[str, Any]]], ...] = (
    (_tool("list_files", "폴더 아래의 파일 경로를 돌려준다. node_modules·test 같은 폴더는 이름만 알려 준다.", [],
           path=("string", '서비스 루트 기준 폴더. 없으면 "."')), list_files),
    (_tool("search_files", "글자가 그대로 들어 있는 줄을 찾는다. 정규식이 아니고 대소문자를 구분한다.", ["query"],
           query=("string", "찾을 글자(한 줄)"), path=("string", '서비스 루트 기준 폴더나 파일. 없으면 "."')), search_files),
    (_tool("read_file", "파일의 내용을 줄 번호와 함께 돌려준다. 한 번에 200줄까지이고 20KB가 넘는 파일은 읽지 않는다.", ["path"],
           path=("string", "서비스 루트 기준 파일 경로"), line_start=("integer", "첫 줄(1부터). 없으면 1"),
           line_end=("integer", "끝 줄(포함). 없으면 끝까지")), read_file),
)
