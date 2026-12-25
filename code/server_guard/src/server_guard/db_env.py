"""③ DB·환경변수 분석 도구(#417 PoC). 저장소 파일만 읽고 실행하지 않는다.

analyze_env_db(project_root) -> {"run_status", "fields": {"env_names", "db_candidates"}, "errors": [{"code", "path"}]}

약속:
- 저장소의 파일은 읽기만 한다. `.env*` 같은 비밀 파일은 열지 않는다. 링크·하드링크 파일도 읽지 않는다(`read_safe_bytes`).
- 서비스 루트 자체가 링크(심볼릭 링크·정션)면 `invalid_root`로 거절한다.
- 파일·폴더 상한에 걸리면 `explore_limit`, 읽지 못한 폴더는 `unreadable`로 남기고 `partial_failure`로 답한다.
- 오류는 `{"code", "path"}`로 남긴다(가리킬 파일이 없으면 `path`는 `None`). 코드 이름은 도구 공통 규칙 초안(#483, 확정 전)을 따른다.
- 환경변수는 **이름만** 돌려준다. 값과 기본값은 결과 어디에도 넣지 않는다.
- DB는 후보와 근거를 모두 남긴다. 드라이버 선언만으로 운영 DB를 확정하지 않는다.
- 탐색이 잘렸거나 환경변수를 볼 폴더·파일을 읽지 못했으면 `env_names`를 확정하지 않는다. 찾은 이름이 있으면 `candidate`, 없으면 `unknown`이고 이유는 `incomplete_scan`이다.
- 신호가 없으면 `unknown`이다. 못 찾은 것이지 없다고 확인한 것이 아니다.
- 응답 모양은 `build_run_mock`(④)과 같고, 결과 기록 형식(docs/02_technical-design/PoC-결과기록-형식-20261224.md)을 따른다.
- `test`·`build`·`dist`·`target` 같은 폴더는 서비스 실행에 쓰는 코드가 아니라고 보고 건너뛴다(②와 같은 목록).
- 확정하지 않는 것: DB 엔진(선언만으로는 후보), `pydantic` 설정 클래스의 환경변수, JS 템플릿 문자열 안의 `process.env`.
"""
from __future__ import annotations

import ast
import json
import os
import re
import stat
import tomllib
from pathlib import Path
from typing import Any

from .analyzer_llm import UnsafeFile, read_safe_bytes
from .analyzer_rules import (
    C_BLOCK_COMMENT, DB_ENGINE_MARKERS, IGNORED_DIR_NAMES, JAVA_DB_ENGINE_MARKERS, JAVA_DEP_FILES, JAVA_NOSQL_MARKERS,
    MAVEN_NON_PROJECT_BLOCKS, MAX_DIRS, MAX_FILES, NODE_ONLY_DB_MARKERS, XML_COMMENT, blank_matches,
    java_runtime_dependencies, list_files, mask_js_noncode, package_name, pep621_dependencies, rel,
)

# `list_files`가 이미 빼는 `.git`·`node_modules`·가상환경 밖에 더 건너뛰는 폴더. #462 `entry_port`의 목록에 맞췄다.
_SKIPPED_DIRS = frozenset({"target", "build", "dist", ".gradle", ".idea", "test", "tests"})
_JS_SUFFIXES = (".js", ".mjs", ".cjs", ".jsx", ".ts", ".tsx")
_JS_ENV = re.compile(r"""process\.env(?:\.([A-Za-z_]\w*)|\[\s*(['"])([A-Za-z_]\w*)\2\s*\])""")
_JS_ENV_DESTRUCTURE = re.compile(r"\{([^{}]*)\}\s*=\s*process\.env(?![\w.\[])")
_JAVA_ENV = re.compile(r'''System\.getenv\(\s*"([A-Za-z_]\w*)"\s*\)''')
_SPRING_CONFIG = re.compile(r"^(?:application|bootstrap)(?:-[\w.-]+)?\.(?:properties|ya?ml)$")
_SPRING_PLACEHOLDER = re.compile(r"\$\{([A-Z_][A-Z0-9_]*)(?=[:}])")     # 점이 있는 이름은 다른 설정 키 참조라 뺀다

_PY_MARKERS = {**{m: e for e, ms in DB_ENGINE_MARKERS.items() for m in ms if m != "mysql2"},
               "redis": "redis", "pymongo": "mongodb", "motor": "mongodb"}
_NODE_MARKERS = {**{m: e for e, ms in NODE_ONLY_DB_MARKERS.items() for m in ms},
                 "mysql": "mysql", "mysql2": "mysql", "redis": "redis", "ioredis": "redis",
                 "mongodb": "mongodb", "mongoose": "mongodb"}

TOOL: dict[str, Any] = {
    "name": "analyze_env_db",
    "description": "서비스 루트에서 쓰는 환경변수 이름과 DB 후보를 근거와 함께 돌려준다. 환경변수 값은 읽어도 돌려주지 않는다.",
    "parameters": {  # 인자 이름은 임시다. 도구 공통 인자 규칙이 정해지면 맞춘다.
        "type": "object",
        "properties": {"project_root": {"type": "string", "description": "허용된 범위 안의 서비스 루트"}},
        "required": ["project_root"],
        "additionalProperties": False,
    },
}


def analyze_env_db(project_root: str | Path) -> dict[str, Any]:
    """`env_names`, `db_candidates` 두 필드를 돌려준다. 서비스 루트가 폴더가 아니거나 링크면 필드 없이 실패로 끝낸다."""
    if not _is_plain_dir(Path(project_root)):
        return _response("failure", {}, [{"code": "invalid_root", "path": None}])
    root = Path(project_root).resolve()

    errors: list[dict[str, Any]] = []
    paths = list_files(root)
    truncated, unreadable = _scan_gaps(root)
    if truncated or len(paths) >= MAX_FILES:
        errors.append({"code": "explore_limit", "path": None})
    errors += [{"code": "unreadable", "path": path} for path in unreadable]
    paths = [p for p in paths if not _SKIPPED_DIRS.intersection(p.relative_to(root).parts[:-1])]
    fields = {
        "env_names": _find_env_names(root, paths, errors),
        "db_candidates": _find_db_candidates(root, paths, errors),
    }
    return _response("partial_failure" if errors else "success", fields, errors)


def _is_plain_dir(path: Path) -> bool:
    """링크가 아닌 진짜 폴더인가. `resolve()` 뒤에는 링크였는지 알 수 없어 그 전에 본다."""
    try:
        info = path.lstat()
    except (OSError, ValueError):
        return False
    junction = getattr(info, "st_reparse_tag", 0) == getattr(stat, "IO_REPARSE_TAG_MOUNT_POINT", -1)
    return stat.S_ISDIR(info.st_mode) and not junction


def _scan_gaps(root: Path) -> tuple[bool, list[str]]:
    """`list_files`가 알려 주지 않는 빈틈: 폴더 수 상한에 걸렸는지, 열지 못한 폴더가 있는지 (같은 순회 규칙)."""
    queue, seen, unreadable = [root], 0, []
    while seen < len(queue) and seen < MAX_DIRS:
        current = queue[seen]
        seen += 1
        try:
            with os.scandir(current) as entries:
                children = sorted(entries, key=lambda e: e.name.lower())
        except OSError:
            if not _SKIPPED_DIRS.intersection(current.relative_to(root).parts):
                unreadable.append(rel(root, current))
            continue
        for entry in children:
            child = Path(entry.path)
            if entry.name not in IGNORED_DIR_NAMES and _is_plain_dir(child):
                queue.append(child)
    return len(queue) > seen, unreadable


def _find_env_names(root: Path, paths: list[Path], errors: list[dict[str, Any]]) -> dict[str, Any]:
    """C-02: `os.getenv`·`os.environ`·`process.env`·`System.getenv`·Spring 설정의 `${이름}`에서 이름을 모은다."""
    found: list[tuple[str, str, int]] = []                              # (이름, 파일, 줄)
    for path in paths:
        name = path.name.lower()
        if name.endswith(".py"):
            scan = _python_env
        elif name.endswith(_JS_SUFFIXES):
            scan = _js_env
        elif name.endswith(".java"):
            scan = _java_env
        elif _SPRING_CONFIG.match(name):
            scan = _spring_env
        else:
            continue
        text = _read(path, root, errors)
        if not text:
            continue
        try:
            found += [(env, rel(root, path), line) for env, line in scan(text)]
        except (SyntaxError, ValueError, RecursionError):
            errors.append({"code": "parse_error", "path": rel(root, path)})
    if not found:       # 못 읽은 곳이 있으면 신호가 없는 것이 아니라 다 보지 못한 것이다
        return _field("unknown", reason="incomplete_scan" if errors else "no_signal")
    places = sorted({(path, line) for _, path, line in found})
    names = sorted({env for env, _, _ in found})
    evidence = [_ev(path, line) for path, line in places]
    if errors:      # 여기까지의 오류는 탐색 상한과 env 파일 읽기다. 확정값은 에이전트가 고칠 수 없어 후보로 남긴다
        candidates = [{"value": name, "evidence": [_ev(path, line) for path, line in
                                                   sorted({(p, n) for env, p, n in found if env == name})]}
                      for name in names]
        return _field("candidate", evidence=evidence, candidates=candidates, reason="incomplete_scan")
    return _field("confirmed", names, evidence)


def _names_from_os(tree: ast.AST) -> dict[str, str]:
    """`from os import environ, getenv`로 들여온 이름만 인정한다. 같은 파일에서 다시 정의한 이름은 뺀다(모르면 unknown)."""
    imported: dict[str, str] = {}
    rebound: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module == "os" and not node.level:
            imported.update({a.asname or a.name: a.name for a in node.names if a.name in ("environ", "getenv")})
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            rebound.update((a.asname or a.name).split(".")[0] for a in node.names)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            rebound.add(node.name)
        elif isinstance(node, ast.arg):
            rebound.add(node.arg)
        elif isinstance(node, ast.Name) and not isinstance(node.ctx, ast.Load):
            rebound.add(node.id)
    return {name: origin for name, origin in imported.items() if name not in rebound}


def _python_env(text: str) -> list[tuple[str, int]]:
    """구문 트리로 읽어 주석과 문자열 속 코드는 걸리지 않는다. 환경변수에 **쓰는** 코드는 읽는 것이 아니라 뺀다."""
    tree = ast.parse(text.lstrip("\ufeff"))
    from_os = _names_from_os(tree)

    def is_environ(node: ast.AST) -> bool:
        if isinstance(node, ast.Name):
            return from_os.get(node.id) == "environ"
        return isinstance(node, ast.Attribute) and node.attr == "environ" and getattr(node.value, "id", None) == "os"

    out: list[tuple[str, int]] = []
    for node in ast.walk(tree):
        key = None
        if isinstance(node, ast.Subscript) and isinstance(node.ctx, ast.Load) and is_environ(node.value):
            key = node.slice
        elif isinstance(node, ast.Call) and node.args:
            func = node.func
            getenv = (isinstance(func, ast.Name) and from_os.get(func.id) == "getenv") or (
                isinstance(func, ast.Attribute) and func.attr == "getenv" and getattr(func.value, "id", None) == "os")
            method = isinstance(func, ast.Attribute) and func.attr in ("get", "pop", "setdefault") and is_environ(func.value)
            if getenv or method:
                key = node.args[0]
        if isinstance(key, ast.Constant) and isinstance(key.value, str) and key.value.isidentifier():
            out.append((key.value, node.lineno))
    return out


def _js_env(text: str) -> list[tuple[str, int]]:
    """주석·문자열을 가린 글에서 코드인지 확인하고, 이름은 원문에서 읽는다. 템플릿 문자열 안의 `${process.env.X}`는 놓친다."""
    code = mask_js_noncode(text)
    out: list[tuple[str, int]] = []
    for m in _JS_ENV.finditer(text):
        if code.startswith("process.env", m.start()) and not re.match(r"\s*=(?!=)", text[m.end():]):
            out.append((m.group(1) or m.group(3), _line_of(text, m.start())))
    for m in _JS_ENV_DESTRUCTURE.finditer(code):
        offset = m.start(1)
        for part in m.group(1).split(","):
            name = re.match(r"\s*([A-Za-z_]\w*)", part)
            if name:
                out.append((name.group(1), _line_of(text, offset + name.start(1))))
            offset += len(part) + 1
    return out


def _java_env(text: str) -> list[tuple[str, int]]:
    code = mask_js_noncode(text)                                       # Java의 주석·문자열 표기는 JS와 같다
    return [(m.group(1), _line_of(text, m.start())) for m in _JAVA_ENV.finditer(text) if code.startswith("System", m.start())]


def _spring_env(text: str) -> list[tuple[str, int]]:
    return [(m.group(1), number) for number, line in enumerate(text.split("\n"), 1)
            if not line.lstrip().startswith(("#", "!")) for m in _SPRING_PLACEHOLDER.finditer(line)]


def _find_db_candidates(root: Path, paths: list[Path], errors: list[dict[str, Any]]) -> dict[str, Any]:
    """C-01: 실행 의존성 선언에서 DB 후보를 근거와 함께 모은다. 선언만으로는 확정하지 않는다."""
    found: dict[str, list[dict[str, Any]]] = {}
    for path in paths:
        name = path.name.lower()
        if name not in ("requirements.txt", "pyproject.toml", "pipfile", "package.json", *JAVA_DEP_FILES):
            continue
        text = _read(path, root, errors)
        if not text:
            continue
        try:
            if name == "package.json":
                hits = _node_db(text)
            elif name in JAVA_DEP_FILES:
                hits = _java_db(text, xml=name == "pom.xml")
            else:
                hits = _python_db(text, name)
        except (ValueError, RecursionError):
            errors.append({"code": "parse_error", "path": rel(root, path)})
            continue
        for engine, line in hits:
            evidence = _ev(rel(root, path), line)
            if evidence not in found.setdefault(engine, []):
                found[engine].append(evidence)
    if not found:
        return _field("unknown", reason="no_signal")
    return _field("candidate", candidates=[{"value": engine, "evidence": found[engine]} for engine in sorted(found)],
                  reason="multiple_datastores" if len(found) > 1 else "declared_dependency_only")


def _node_db(text: str) -> list[tuple[str, int]]:
    data = json.loads(text.lstrip("\ufeff"))
    deps = data.get("dependencies") if isinstance(data, dict) else None
    out: list[tuple[str, int]] = []
    for package in deps if isinstance(deps, dict) else {}:
        if package in _NODE_MARKERS:
            at = re.search(rf'"{re.escape(package)}"\s*:', text)
            out.append((_NODE_MARKERS[package], _line_of(text, at.start()) if at else 1))
    return out


def _python_db(text: str, name: str) -> list[tuple[str, int]]:
    """requirements.txt는 모든 줄을, Pipfile·pyproject.toml은 실행 의존성 구역만 본다(개발 의존성은 근거가 아니다)."""
    lines = text.lstrip("\ufeff").split("\n")
    wanted = {"requirements.txt": None, "pipfile": "packages", "pyproject.toml": "tool.poetry.dependencies"}[name]
    out: list[tuple[str, int]] = []
    if name != "requirements.txt":
        tomllib.loads(text.lstrip("\ufeff"))                                # 깨진 파일은 오류로 남긴다
    section = None
    for number, line in enumerate(lines, 1):
        if wanted and line.strip().startswith("["):
            section = line.strip().strip("[]").strip()
            continue
        if section == wanted and (engine := _PY_MARKERS.get(package_name(line) or "")):
            out.append((engine, number))
    if name == "pyproject.toml":
        for spec in pep621_dependencies(text):
            if engine := _PY_MARKERS.get(package_name(spec) or ""):
                out.append((engine, next((n for n, line in enumerate(lines, 1) if spec in line), 1)))
    return out


def _java_db(text: str, *, xml: bool) -> list[tuple[str, int]]:
    markers = {coord: engine for engine, coords in JAVA_DB_ENGINE_MARKERS.items() for coord in coords}
    for group, artifact in JAVA_NOSQL_MARKERS:
        markers[(group, artifact)] = "mongodb" if "mongo" in artifact else "redis"
    visible = blank_matches(text, XML_COMMENT if xml else C_BLOCK_COMMENT)   # 근거 줄은 주석 밖에서 찾는다
    if xml:
        visible = blank_matches(visible, MAVEN_NON_PROJECT_BLOCKS)
    numbered = [line.strip() for line in visible.split("\n")]
    return [(markers[(group, artifact)], next((n for n, seen in enumerate(numbered, 1) if seen == line), 1))
            for group, artifact, line in java_runtime_dependencies(text, xml=xml) if (group, artifact) in markers]


def _read(path: Path, root: Path, errors: list[dict[str, Any]]) -> str:
    """안전 읽기 함수로 읽는다. 읽지 않은 파일은 이유를 남기되, 비밀 이름의 파일은 처음부터 대상이 아니라 조용히 건너뛴다."""
    try:
        return read_safe_bytes(path, root).decode("utf-8-sig", errors="replace")
    except UnsafeFile as exc:
        reason = str(exc)
        if reason == "secret_file":
            return ""
        code = {"file_too_large": "too_large", "file_changed": "unreadable"}.get(reason, "unsafe_file")
    except OSError:
        code = "unreadable"
    error = {"code": code, "path": rel(root, path)}
    if error not in errors:
        errors.append(error)
    return ""


def _line_of(text: str, position: int) -> int:
    return text.count("\n", 0, position) + 1


def _ev(path: str, line: int) -> dict[str, Any]:
    return {"path": path, "line_start": line, "line_end": line}


def _field(status: str, value: Any = None, evidence: tuple | list = (), candidates: tuple | list = (),
           reason: str | None = None) -> dict[str, Any]:
    return {"status": status, "value": value, "candidates": list(candidates),
            "evidence": list(evidence), "reason": reason}


def _response(run_status: str, fields: dict[str, Any], errors: tuple | list = ()) -> dict[str, Any]:
    return {"run_status": run_status, "fields": fields, "errors": list(errors)}
