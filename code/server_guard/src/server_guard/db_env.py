"""③ DB·환경변수 분석 도구(#417 PoC). 저장소 파일만 읽고 실행하지 않는다.

analyze_env_db(project_root) -> {"run_status", "fields": {"env_names", "db_candidates"}, "errors": [{"code", "path"}]}

약속:
- 저장소의 파일은 읽기만 한다. `.env*` 같은 비밀 파일은 열지 않는다. 링크·하드링크 파일도 읽지 않는다(`read_safe_bytes`).
- 서비스 루트 자체가 링크(심볼릭 링크·정션)면 `invalid_root`로 거절한다.
- 루트가 허용 범위 안인지(상위 폴더의 링크 포함)는 부르는 쪽이 확인한다. 여기서는 마지막 폴더만 본다.
- 파일·폴더 상한에 걸리면 `explore_limit`, 읽지 못한 폴더는 `unreadable`로 남기고 `partial_failure`로 답한다.
- 오류는 `{"code", "path"}`로 남긴다(가리킬 파일이 없으면 `path`는 `None`). 코드 이름은 도구 공통 규칙 초안(#483, 확정 전)을 따른다.
- 환경변수는 **이름만** 돌려준다. 값과 기본값은 결과 어디에도 넣지 않는다.
- DB는 후보와 근거를 모두 남긴다. 드라이버 선언만으로 운영 DB를 확정하지 않는다.
- 탐색이 잘렸거나 환경변수를 볼 폴더·파일을 읽지 못했으면 `env_names`를 확정하지 않는다. 찾은 이름이 있으면 `candidate`, 없으면 `unknown`이고 이유는 `incomplete_scan`이다.
- 이름을 읽을 수 없는 접근(`os.getenv(f"P_{x}")`, `process.env[key]`)이 있으면 `env_names`를 확정하지 않는다. 이유는 `dynamic_name`이다.
- Spring의 `${이름}`은 설정 파일이 값을 줄 수도 있다. 같은 이름이 설정 파일의 `${…}` 밖에도 나오고 코드가 환경변수로 직접 읽지도 않으면 `env_names`를 확정하지 않는다. 이유는 `config_key`다. `application`·`bootstrap`이 아닌 설정 파일이 주는 값은 가리지 못한다.
- YAML 설정에 여러 줄 글(`|`·`>`)이나 한 줄에서 짝이 맞지 않는 따옴표가 있으면 `#` 뒤가 글인지 주석인지 가리지 않는다. `#` 뒤에만 나오는 `${이름}`이 있으면 `env_names`를 확정하지 않는다. 이유는 `dynamic_name`이다. 설정 파일이 값을 주는 이름인지도 `#` 뒤까지 보고 정한다.
- 신호가 없으면 `unknown`이다. 못 찾은 것이지 없다고 확인한 것이 아니다.
- `pydantic` 설정 클래스(`BaseSettings`와 그것을 물려받은 클래스)가 있으면 `env_names`를 확정하지 않는다. 필드 이름은 찾지 않으므로 이유만 `settings_class`로 알린다.
- 찾은 이름이 없고 `.kt` 파일이 있으면 이유가 `unread_kotlin`이다. `.kt`는 읽지 않아 없다고 볼 수 없다. 찾은 이름이 있을 때는 `.kt`가 있어도 확정을 막지 않는다.
- 응답 모양은 `build_run_mock`(④)과 같고, 결과 기록 형식(docs/02_technical-design/PoC-결과기록-형식-20261224.md)을 따른다.
- `test`·`build`·`dist`·`target` 같은 폴더는 서비스 실행에 쓰는 코드가 아니라고 보고 건너뛴다(②와 같은 목록).
- 탐색 상한은 이 도구가 읽는 파일 2,000개와 폴더 2,000개다. 이미지·문서와 건너뛰는 폴더는 세지 않는다.
- 확정하지 않는 것: DB 엔진(선언만으로는 후보), JS 템플릿 문자열 안의 `process.env`.
- 놓치는 모양: `import os as o`의 `o.getenv`, `"X" in os.environ`, `process?.env?.X`, `import.meta.env.X`, `globalThis.process.env.X`(앞에 점이 붙은 `process`는 자체 설정 객체일 수 있어 읽지 않는다).
- Java에서는 `environment.getProperty("X")`와, 설정 파일에 없이 환경변수로만 주는 점 있는 키(`@Value("${a.b}")`)도 놓친다.
- 환경 전체를 읽는 `os.environ.items()`·`dict(os.environ)`·`Object.keys(process.env)`는 이름을 알 수 없는데도 확정을 막지 않는다.
- 덜 확정하는 모양: 여러 줄 글이나 짝이 맞지 않는 따옴표가 있는 YAML에서 다른 줄의 따옴표 안에 `# ${이름}`이 있으면 `env_names`가 `candidate`로 내려가고, 그 이름은 후보에서도 빠진다.
- 덜 확정하는 모양: YAML의 작은따옴표 안에 `\\u0041`처럼 적은 설정 이름을 `A`로 바꿔 읽어 `env_names`가 `candidate`로 내려갈 수 있다.
"""
from __future__ import annotations

import ast
import json
import os
import re
import stat
import tomllib
from pathlib import Path
from typing import Any, NamedTuple

from .analyzer_llm import UnsafeFile, read_safe_bytes
from .analyzer_rules import (
    C_BLOCK_COMMENT, DB_ENGINE_MARKERS, IGNORED_DIR_NAMES, JAVA_DB_ENGINE_MARKERS, JAVA_DEP_FILES, JAVA_NOSQL_MARKERS,
    MAVEN_NON_PROJECT_BLOCKS, MAX_DIRS, NODE_ONLY_DB_MARKERS, XML_COMMENT, blank_matches,
    is_secret_file, java_runtime_dependencies, mask_js_noncode, package_name, pep621_dependencies, rel,
)

MAX_READ_FILES = 2000                                                    # 읽을 파일 수 상한. ②의 `MAX_SOURCE_FILES`에 맞췄다
# `IGNORED_DIR_NAMES`(`.git`·`node_modules`·가상환경) 밖에 더 건너뛰는 폴더. #462 `entry_port`의 목록에 맞췄다.
_SKIPPED_DIRS = frozenset({"target", "build", "dist", ".gradle", ".idea", "test", "tests"})
_JS_SUFFIXES = (".js", ".mjs", ".cjs", ".jsx", ".ts", ".tsx")
_DB_FILES = ("requirements.txt", "pyproject.toml", "pipfile", "package.json", *JAVA_DEP_FILES)
_JS_ENV = re.compile(r"""(?<![\w$])process\s*\.\s*env(?:\s*\.\s*([A-Za-z_]\w*)|\s*\[\s*(['"])([A-Za-z_]\w*)\2\s*\])""")
_JS_ENV_DESTRUCTURE = re.compile(r"\{([^{}]*)\}\s*=\s*process\s*\.\s*env(?![\w$]|\s*[.\[])")
_JS_ENV_INDEX = re.compile(r"(?<![\w$])process\s*\.\s*env\s*\[")
_JS_ENV_HEAD = re.compile(r"process\s*\.\s*env")                    # 주석·문자열 안이 아닌지 가린 글에서 다시 본다
_JAVA_ENV_CALL = re.compile(r"(?<![\w$])System\s*\.\s*getenv\s*\((?!\s*\))")
_JAVA_ENV_HEAD = re.compile(r"System\s*\.\s*getenv")
_JAVA_ENV = re.compile(r'''(?<![\w$])System\s*\.\s*getenv\s*\(\s*"([A-Za-z_]\w*)"\s*\)''')
# Spring의 `@Value(...)`. 괄호가 없거나 `value` 말고 다른 인자만 있는 것(Lombok의 `@Value`)은 뺀다
_JAVA_VALUE = re.compile(r"@(?:org\.springframework\.beans\.factory\.annotation\.)?Value\s*\((?!\s*(?!value\b)\w+\s*=(?!=))\s*(?:value\s*=\s*)?")
_JAVA_VALUE_TEXT = re.compile(r'"((?:[^"\\\n]|\\.)*)"\s*\)')
_SPRING_CONFIG = re.compile(r"^(?:application|bootstrap)(?:-[\w.-]+)?\.(?:properties|ya?ml)$")
_SPRING_NAME = re.compile(r"\b[A-Z_][A-Z0-9_]*\b")
_SPRING_ESCAPE = re.compile(r"\\(?:u([0-9A-Fa-f]{4})|\n[ \t\f]*)?")          # 다음 줄로 이은 자리, `\u0041`, 그 밖의 역슬래시
_YAML_COMMENT = re.compile(r"""^((?:[^"']|"(?:\\.|[^"\\])*"|'[^']*')*?)(?<!\S)#.*""")       # 따옴표 안의 `#`는 주석이 아니다
# 한 줄 안에서 열고 닫은 따옴표 글
_YAML_QUOTED = re.compile(r"""(?<![^\s\[{,:])(?:"(?:\\.|[^"\\])*"|'(?:[^']|'')*')(?=\s*(?:[,\]}:]|$))""")
_YAML_OPEN = re.compile(r"""["']|(?<!\S)[|>][-+\d]*\s*$""")                  # 짝이 맞지 않는 따옴표나 여러 줄 글의 시작
_YAML_ESCAPE = re.compile(r"\\(?:x([0-9A-Fa-f]{2})|u([0-9A-Fa-f]{4})|U(000[0-9A-Fa-f]{5})|\n[ \t]*)")
_SPRING_PLACEHOLDER = re.compile(r"\$\{([A-Z_][A-Z0-9_]*)(?=[:}])")     # 점이 있는 이름은 다른 설정 키 참조라 뺀다

_PY_MARKERS = {**{m: e for e, ms in DB_ENGINE_MARKERS.items() for m in ms if m != "mysql2"},
               "redis": "redis", "pymongo": "mongodb", "motor": "mongodb"}
_NODE_MARKERS = {**{m: e for e, ms in NODE_ONLY_DB_MARKERS.items() for m in ms},
                 "mysql": "mysql", "mysql2": "mysql", "redis": "redis", "ioredis": "redis",
                 "mongodb": "mongodb", "mongoose": "mongodb"}

TOOL: dict[str, Any] = {
    "name": "analyze_env_db",
    "description": "서비스 루트에서 쓰는 환경변수 이름과 DB 후보를 근거와 함께 돌려준다. 환경변수 값은 읽어도 돌려주지 않는다.",
    "parameters": {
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
    paths, truncated, unreadable, kotlin = _collect(root)
    if truncated:
        errors.append({"code": "explore_limit", "path": None})
    errors += [{"code": "unreadable", "path": path} for path in unreadable]
    fields = {
        "env_names": _find_env_names(root, paths, errors, kotlin),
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


def _is_wanted(name: str) -> bool:
    """이 도구가 읽는 파일인가(소문자 파일 이름). 탐색 상한은 이 파일들만 센다. 비밀 이름(`.env.local.py`)은 열지 않으므로 뺀다."""
    if is_secret_file(name):
        return False
    return name.endswith((".py", ".java", *_JS_SUFFIXES)) or name in _DB_FILES or _SPRING_CONFIG.match(name) is not None


def _collect(root: Path) -> tuple[list[Path], bool, list[str], bool]:
    """(읽을 파일, 상한에 걸렸는지, 열지 못한 폴더, `.kt` 파일이 있는지). 얕은 폴더부터 보고, 링크 폴더와 건너뛸 폴더에는 들어가지 않는다."""
    found: list[Path] = []
    unreadable: list[str] = []
    queue, seen, kotlin = [root], 0, False
    while seen < len(queue):
        if seen >= MAX_DIRS:
            return found, True, unreadable, kotlin
        current = queue[seen]
        seen += 1
        try:
            with os.scandir(current) as entries:
                children = sorted(entries, key=lambda e: e.name.lower())
        except OSError:
            unreadable.append(rel(root, current))
            continue
        for entry in children:
            child = Path(entry.path)
            if _is_plain_dir(child):
                if entry.name not in IGNORED_DIR_NAMES and entry.name not in _SKIPPED_DIRS:
                    queue.append(child)
            elif _is_wanted(entry.name.lower()) and _is_file(entry):
                if len(found) >= MAX_READ_FILES:
                    return found, True, unreadable, kotlin
                found.append(child)
            kotlin = kotlin or entry.name.lower().endswith(".kt")
    return found, False, unreadable, kotlin


def _is_file(entry: os.DirEntry[str]) -> bool:
    """파일인가. 링크된 파일도 넣는다(`read_safe_bytes`가 거절하고 이유를 남긴다)."""
    try:
        return entry.is_file()
    except OSError:
        return False


def _find_env_names(root: Path, paths: list[Path], errors: list[dict[str, Any]], kotlin: bool) -> dict[str, Any]:
    """C-02: `os.getenv`·`os.environ`·`process.env`·`System.getenv`·Java `@Value`와 Spring 설정의 `${이름}`에서 이름을 모은다."""
    found: list[tuple[str, str, int]] = []                              # (이름, 파일, 줄)
    unnamed = False                                                      # 이름을 읽지 못한 접근이 있었나
    direct: set[str] = set()                                             # 코드가 환경변수로 직접 읽는 이름
    supplied: set[str] = set()                                           # Spring 설정 파일의 `${…}` 밖에 나오는 이름
    classes: list[_Class] = []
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
        if scan is _spring_env:
            text, whole = _spring_texts(name, text)
        try:
            hits = scan(text)
            if scan is _python_env:
                classes += _classes(rel(root, path), text)
            if scan is _spring_env:
                supplied |= _spring_names(text) | _spring_names(whole)
                if set(_SPRING_PLACEHOLDER.findall(whole)) - {env for env, _ in hits}:
                    unnamed = True                                       # 나눠 쓴 이름이거나, 주석인지 가릴 수 없는 줄의 이름이다
            else:
                direct |= {env for env, _ in hits if env is not None}
            if scan is _java_env:
                hits += _java_value(text)
            unnamed = unnamed or any(env is None for env, _ in hits)
            found += [(env, rel(root, path), line) for env, line in hits if env is not None]
        except (SyntaxError, ValueError, RecursionError):
            errors.append({"code": "parse_error", "path": rel(root, path)})
    settings = bool(_settings(classes))
    if not found:       # 못 읽은 곳이 있으면 신호가 없는 것이 아니라 다 보지 못한 것이다
        return _field("unknown", reason="incomplete_scan" if errors else "dynamic_name" if unnamed else "settings_class" if settings
                      else "unread_kotlin" if kotlin else "no_signal")
    places = sorted({(path, line) for _, path, line in found})
    names = sorted({env for env, _, _ in found})
    evidence = [_ev(path, line) for path, line in places]
    from_config = bool(supplied.difference(direct).intersection(names))   # 환경변수인지 설정 파일의 값인지 알 수 없는 이름
    if errors or unnamed or from_config or settings:      # 다 보지 못했거나 가릴 수 없다. 확정값은 에이전트가 고칠 수 없어 후보로 남긴다
        candidates = [{"value": name, "evidence": [_ev(path, line) for path, line in
                                                   sorted({(p, n) for env, p, n in found if env == name})]}
                      for name in names]
        return _field("candidate", evidence=evidence, candidates=candidates,
                      reason="incomplete_scan" if errors else "dynamic_name" if unnamed else "config_key" if from_config else "settings_class")
    return _field("confirmed", names, evidence)


_PYDANTIC = "pydantic.BaseSettings"


class _Class(NamedTuple):
    """파이썬 클래스 하나. `parents`는 `import … as`를 되돌린 부모 이름이고, `fields`는 형을 적은 필드가 있는지다."""
    path: str
    name: str
    parents: tuple[str, ...]
    fields: bool


def _classes(path: str, text: str) -> list[_Class]:
    if "class" not in text:
        return []
    nodes = list(ast.walk(ast.parse(text.lstrip("\ufeff"))))
    original: dict[str, str] = {}                                        # 가져온 이름 → 원래 이름. `pydantic`에서 온 것은 구분해 둔다
    for node in nodes:
        if isinstance(node, ast.ImportFrom):
            ours = not node.level and (node.module or "").startswith("pydantic")
            original.update({a.asname or a.name: _PYDANTIC if ours and a.name == "BaseSettings" else a.name for a in node.names})

    def parent(node: ast.expr) -> str:
        if isinstance(node, ast.Subscript):                              # `Base[T]`
            node = node.value
        if isinstance(node, ast.Attribute):
            return _PYDANTIC if node.attr == "BaseSettings" and ast.unparse(node.value).startswith("pydantic") else node.attr
        return original.get(node.id, node.id) if isinstance(node, ast.Name) else ""

    def is_field(node: ast.stmt) -> bool:
        return (isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name) and not node.target.id.startswith("_")
                and node.target.id != "model_config" and "ClassVar" not in ast.unparse(node.annotation))

    return [_Class(path, node.name, tuple(map(parent, node.bases)), any(map(is_field, node.body))) for node in nodes if isinstance(node, ast.ClassDef)]


def _settings(classes: list[_Class]) -> list[_Class]:
    """설정 클래스. 부모를 이름으로만 따라가므로, 이름이 같은 다른 클래스를 물려받은 것도 들어올 수 있다(확정을 덜 하는 쪽이다)."""
    names = {_PYDANTIC} if any(c.name == "BaseSettings" for c in classes) else {_PYDANTIC, "BaseSettings"}      # 저장소가 직접 만든 같은 이름의 클래스는 다른 것이다
    found: list[_Class] = []
    while more := [c for c in classes if c not in found and names.intersection(c.parents)]:
        found += more
        names |= {c.name for c in more}
    return found


def settings_files(root: Path) -> list[str]:
    """설정 클래스가 있는 파일. 필드가 있는 파일과 그 부모 클래스의 파일(접두사가 적혀 있을 수 있다)을 앞에 둔다."""
    classes: list[_Class] = []
    for path in _collect(root)[0]:
        if path.name.lower().endswith(".py"):
            try:
                classes += _classes(rel(root, path), _read(path, root, []))
            except (SyntaxError, ValueError, RecursionError):
                continue
    found = _settings(classes)
    order: list[_Class] = []
    for start in sorted(found, key=lambda c: not c.fields):
        line = [start]
        for item in line:                                                # 부모를 차례로 덧붙이며 위로 올라간다
            line += [c for c in found if c.name in item.parents and c not in line]
        order += line
    return list(dict.fromkeys(item.path for item in order))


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


def _python_env(text: str) -> list[tuple[str | None, int]]:
    """구문 트리로 읽어 주석과 문자열 속 코드는 걸리지 않는다. 환경변수에 **쓰는** 코드는 읽는 것이 아니라 뺀다.

    이름을 읽을 수 없는 접근은 이름 자리에 None을 넣는다(`_js_env`·`_java_env`도 같다).
    """
    tree = ast.parse(text.lstrip("\ufeff"))
    from_os = _names_from_os(tree)

    def is_environ(node: ast.AST) -> bool:
        if isinstance(node, ast.Name):
            return from_os.get(node.id) == "environ"
        return isinstance(node, ast.Attribute) and node.attr == "environ" and getattr(node.value, "id", None) == "os"

    out: list[tuple[str | None, int]] = []
    for node in ast.walk(tree):
        key = None
        if isinstance(node, ast.Subscript) and isinstance(node.ctx, ast.Load) and is_environ(node.value):
            key = node.slice
        elif isinstance(node, ast.Call):
            func = node.func
            getenv = (isinstance(func, ast.Name) and from_os.get(func.id) == "getenv") or (
                isinstance(func, ast.Attribute) and func.attr == "getenv" and getattr(func.value, "id", None) == "os")
            method = isinstance(func, ast.Attribute) and func.attr in ("get", "pop", "setdefault") and is_environ(func.value)
            if getenv or method:
                key = node.args[0] if node.args else next((k.value for k in node.keywords if k.arg == "key"), None)
        if key is not None:
            named = isinstance(key, ast.Constant) and isinstance(key.value, str) and key.value.isidentifier()
            out.append((key.value if named else None, node.lineno))
    return out


def _js_env(text: str) -> list[tuple[str | None, int]]:
    """주석·문자열을 가린 글에서 코드인지 확인하고, 이름은 원문에서 읽는다. 템플릿 문자열 안의 `${process.env.X}`는 놓친다."""
    code = mask_js_noncode(text)
    out: list[tuple[str | None, int]] = []
    for m in _JS_ENV_INDEX.finditer(code):
        if _is_member(code, m.start()):
            continue
        if not _JS_ENV.match(text, m.start()) and not _assigned_after_bracket(code, m.end()):
            out.append((None, _line_of(text, m.start())))
    for m in _JS_ENV.finditer(text):
        if _is_member(code, m.start()):
            continue
        if _JS_ENV_HEAD.match(code, m.start()) and not re.match(r"\s*=(?!=)", text[m.end():]):
            out.append((m.group(1) or m.group(3), _line_of(text, m.start())))
    for m in _JS_ENV_DESTRUCTURE.finditer(code):
        offset = m.start(1)
        for part in m.group(1).split(","):
            name = re.match(r"\s*([A-Za-z_]\w*)", part)
            if name:
                out.append((name.group(1), _line_of(text, offset + name.start(1))))
            offset += len(part) + 1
    return out


def _is_member(code: str, start: int) -> bool:
    """`settings.process.env`처럼 앞의 점(사이에 공백·줄바꿈이 있어도)에 붙은 `process`는 Node의 `process`가 아니다. 값을 펼치는 `...process.env`는 Node의 것이다."""
    before = code[:start].rstrip()
    return before.endswith(".") and not before.endswith("...")


def _assigned_after_bracket(code: str, start: int) -> bool:
    """`[` 다음 위치에서 짝이 되는 `]`를 찾아, 그 뒤가 대입(`=`)인지 본다."""
    depth = 1
    for position in range(start, len(code)):
        depth += {"[": 1, "]": -1}.get(code[position], 0)
        if not depth:
            return bool(re.match(r"\s*=(?!=)", code[position + 1:position + 80]))
    return False


def _java_env(text: str) -> list[tuple[str | None, int]]:
    code = mask_js_noncode(text)                                       # Java의 주석·문자열 표기는 JS와 같다
    out: list[tuple[str | None, int]] = []
    for m in _JAVA_ENV_CALL.finditer(text):
        if _JAVA_ENV_HEAD.match(code, m.start()):
            named = _JAVA_ENV.match(text, m.start())
            out.append((named.group(1) if named else None, _line_of(text, m.start())))
    return out


def _java_value(text: str) -> list[tuple[str | None, int]]:
    code = mask_js_noncode(text)
    out: list[tuple[str | None, int]] = []
    for m in _JAVA_VALUE.finditer(text):
        if not code.startswith("@", m.start()):                        # 주석·문자열 안
            continue
        literal = _JAVA_VALUE_TEXT.match(text, m.end())
        if literal is None or "systemEnvironment" in literal.group(1):  # 상수·이어 붙인 글·SpEL은 이름을 읽지 못한다
            out.append((None, _line_of(text, m.start())))
        else:                                                          # 이름 규칙은 설정 파일과 같다. 기본값은 담지 않는다
            out += [(name.group(1), _line_of(text, m.start())) for name in _SPRING_PLACEHOLDER.finditer(literal.group(1))]
    return out


def _spring_texts(name: str, text: str) -> tuple[str, str]:
    """(주석이 아닌 것이 분명한 글, 빠뜨린 이름이 없는지 볼 글). 앞의 것만 줄 번호가 원문과 같아 근거로 쓴다.

    뒤의 것은 이은 줄을 붙이고 `\\u0041` 같은 표기를 글자로 바꾼 것이다. `.properties`는 `#`·`!`로 시작하는 줄이 주석이다.
    YAML은 `#`부터 줄 끝까지가 주석이지만 여러 줄에 걸친 글 안에서는 아니다. 그런 글이 있으면 가리지 않고 `#` 뒤도 뒤의 글에 남긴다.
    """
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    lines = text.split("\n")
    if name.endswith(".properties"):
        sure = "\n".join("" if line.lstrip().startswith(("#", "!")) else line for line in lines)
        return sure, _SPRING_ESCAPE.sub(_escaped_char, sure)
    kept = [_YAML_COMMENT.sub(r"\1", line) for line in lines]
    if any(_YAML_OPEN.search(_YAML_QUOTED.sub("", line)) for line in kept):
        return "\n".join(re.sub(r"(?<!\S)#.*", "", line) for line in lines), _YAML_ESCAPE.sub(_escaped_char, text)
    sure = "\n".join(kept)
    return sure, _YAML_ESCAPE.sub(_escaped_char, sure)


def _escaped_char(m: re.Match[str]) -> str:
    code = next(filter(None, m.groups()), None)
    return chr(int(code, 16)) if code else ""


def _spring_env(text: str) -> list[tuple[str | None, int]]:
    return [(m.group(1), number) for number, line in enumerate(text.split("\n"), 1) for m in _SPRING_PLACEHOLDER.finditer(line)]


def _spring_names(text: str) -> set[str]:
    """`${…}` 밖에 나오는 대문자 이름. 값을 주는 모양(`A=x`·`A x`·`{A: x}`)이 여럿이라 가리지 않고 나오는지만 본다."""
    return set(_SPRING_NAME.findall(_SPRING_PLACEHOLDER.sub(" ", text)))


def _find_db_candidates(root: Path, paths: list[Path], errors: list[dict[str, Any]]) -> dict[str, Any]:
    """C-01: 실행 의존성 선언에서 DB 후보를 근거와 함께 모은다. 선언만으로는 확정하지 않는다."""
    found: dict[str, list[dict[str, Any]]] = {}
    for path in paths:
        name = path.name.lower()
        if name not in _DB_FILES:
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
            places = found.setdefault(engine, [])
            if line is not None and (evidence := _ev(rel(root, path), line)) not in places:   # 줄을 못 찾으면 근거를 만들지 않는다
                places.append(evidence)
    if not found:
        return _field("unknown", reason="no_signal")
    return _field("candidate", candidates=[{"value": engine, "evidence": found[engine]} for engine in sorted(found)],
                  reason="multiple_datastores" if len(found) > 1 else "declared_dependency_only")


def _dependency_positions(text: str) -> dict[str, int]:
    """최상위 `dependencies` 안의 키 위치. `scripts`처럼 다른 구역의 같은 이름은 근거가 아니다."""
    depth, section, out = 0, None, {}
    for m in re.finditer(r'"(?:\\.|[^"\\])*"(\s*:)?|[{}\[\]]', text):
        token = m.group(0)
        if token in ("{", "["):
            depth += 1
        elif token in ("}", "]"):
            depth -= 1
        elif m.group(1):
            name = json.loads(token[:m.start(1) - m.start()])
            if depth == 1:
                section = name
            elif depth == 2 and section == "dependencies":
                out[name] = m.start()
    return out


def _node_db(text: str) -> list[tuple[str, int | None]]:
    data = json.loads(text.lstrip("\ufeff"))
    deps = data.get("dependencies") if isinstance(data, dict) else None
    out: list[tuple[str, int | None]] = []
    at = _dependency_positions(text)
    for package in deps if isinstance(deps, dict) else {}:
        if package in _NODE_MARKERS:
            out.append((_NODE_MARKERS[package], _line_of(text, at[package]) if package in at else None))
    return out


def _python_db(text: str, name: str) -> list[tuple[str, int | None]]:
    """requirements.txt는 모든 줄을, Pipfile·pyproject.toml은 실행 의존성 구역만 본다(개발 의존성은 근거가 아니다)."""
    lines = text.lstrip("\ufeff").split("\n")
    wanted = {"requirements.txt": None, "pipfile": "packages", "pyproject.toml": "tool.poetry.dependencies"}[name]
    out: list[tuple[str, int | None]] = []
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
                out.append((engine, next((n for n, line in enumerate(lines, 1) if spec in line), None)))
    return out


def _java_db(text: str, *, xml: bool) -> list[tuple[str, int | None]]:
    markers = {coord: engine for engine, coords in JAVA_DB_ENGINE_MARKERS.items() for coord in coords}
    for group, artifact in JAVA_NOSQL_MARKERS:
        markers[(group, artifact)] = "mongodb" if "mongo" in artifact else "redis"
    visible = blank_matches(text, XML_COMMENT if xml else C_BLOCK_COMMENT)   # 근거 줄은 주석 밖에서 찾는다
    if xml:
        visible = blank_matches(visible, MAVEN_NON_PROJECT_BLOCKS)
    numbered = [line.strip() for line in visible.split("\n")]
    return [(markers[(group, artifact)], next((n for n, seen in enumerate(numbered, 1) if seen == line), None))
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
