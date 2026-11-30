"""①-A 규칙 분석기 — 프로젝트 폴더를 파일 이름·내용으로 분석해 ProjectProfile을 만든다.

LLM은 쓰지 않는다. 결정적 규칙만으로 판단하고, 모르면 unknown으로 남긴다(추측 금지).
S0(docs/01_canonical/S0-시작-구현-인터페이스-성공기준-20261125.md) 2·4·5절의 계약을 따른다.
"""
from __future__ import annotations

import fnmatch
import json
import re
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path

from .provision import slug

MAX_FILES = 200
MAX_FILE_BYTES = 20_000  # 20KB, S0 2절 규칙 ⑤
MAX_DIRS = 2000          # 방문하는 폴더 수 상한 — 파일이 하나도 없는 프로젝트에서는 파일 상한(200)이 작동하지 않는다(자동 리뷰 #72)
# 내용은 읽지 않고 존재만 기록(S0 2절 규칙 ⑥). 목록은 docs/01_canonical/보안.md의 "올리지 않는 것" + id_rsa(#43 리뷰).
_SECRET_FILE_PATTERNS = (".env*", "*.pem", "id_rsa", "credentials*.json", "*accesskeys*.csv")
_IGNORED_DIR_NAMES = {".git", "node_modules", "venv", ".venv", "__pycache__"}
_PACKAGE_NAME_BOUNDARY = re.compile(r"[\s=<>!~\[;]")

_PY_DEP_FILES = ("requirements.txt", "pyproject.toml", "pipfile")
_NODE_DEP_FILES = ("package.json",)
_ENTRY_FILES = {"python": ("app.py", "main.py", "manage.py", "wsgi.py"), "node": ("server.js", "index.js", "app.js")}
_FUNCTION_FILES = ("lambda_function.py", "handler.py", "serverless.yml", "serverless.yaml")
_STATIC_EXT = (".html", ".css")

# 결정 3(S0 0절): python·node, 프레임워크 4개 안팎. 이 범위를 넘는 신호는 unknown으로 둔다(추측 금지).
_FRAMEWORK_MARKERS = {"flask": "flask", "django": "django", "fastapi": "fastapi", "express": "express"}
# 결정 4(S0 0절): DB는 postgres·mysql만 엔진으로 인식한다.
_DB_ENGINE_MARKERS = {
    "postgres": ("psycopg2-binary", "psycopg2", "psycopg", "asyncpg"),
    "mysql": ("pymysql", "mysqlclient", "mysql-connector-python", "mysql2", "mysql"),
}
_NOSQL_MARKERS = ("pymongo", "redis", "mongoose")
# Node 전용 DB 드라이버(package.json에서만 본다). **위 `_DB_ENGINE_MARKERS`는 ①-B 검증기(analyzer.py)가 공유하므로 건드리지 않는다** — requirements.txt의 `pg`를 Postgres로 추측하지 않기 위해서이기도 하다.
_NODE_ONLY_DB_MARKERS = {"postgres": ("pg", "pg-promise")}
# Node 람다: 웹 신호가 없을 때 이 파일 이름들에서 핸들러 내보내기를 본다. 줄 맨 앞(공백만 허용)에서 시작해야 하므로 주석·문자열 속 문구는 맞지 않는다. `handlerFoo` 같은 이름은 `\b`로 거른다.
_NODE_FUNCTION_FILES = ("index.js", "index.mjs", "handler.js", "handler.mjs")
_NODE_HANDLER_EXPORT = re.compile(r"^[ \t]*(?:exports\.handler|module\.exports\.handler|export[ \t]+(?:const|async[ \t]+function|function)[ \t]+handler)\b[^\n]*", re.MULTILINE)
_SERVERLESS_RUNTIME = re.compile(r"^[ \t]*runtime:[ \t]*([^\s#]+)[^\n]*", re.MULTILINE)      # 주석(`# runtime:`)은 줄 맨 앞이 `#`이라 맞지 않는다


@dataclass(frozen=True)
class Evidence:
    field: str
    path: str
    value: str
    source: str = "rule"


@dataclass
class Needs:
    db: str = "unknown"
    db_engine: str = "unknown"
    storage: str = "unknown"


@dataclass
class ProjectProfile:
    project: str
    kind: str = "unknown"
    runtime: str = "unknown"
    framework: str = "unknown"
    entry: str = "unknown"
    port: int | str = "unknown"
    needs: Needs = field(default_factory=Needs)
    evidence: list[Evidence] = field(default_factory=list)


def analyze_rules(project_dir: str | Path) -> ProjectProfile:
    """project_dir을 분석해 ProjectProfile을 돌려준다.

    프로젝트 파일 속 문장(README·주석 등)은 데이터로만 읽는다(명령으로 실행하지 않음, S0 2절 규칙 ④).
    """
    root = Path(project_dir)
    profile = ProjectProfile(project=slug(root.name))
    by_name = _index_by_basename(root, _list_files(root))
    _record_secret_files(root, by_name, profile)

    _detect_kind_and_runtime(root, by_name, profile)
    if profile.kind in ("web_app", "function"):
        _detect_framework(root, by_name, profile)
        _detect_port(root, by_name, profile)
        if profile.kind == "function":
            profile.needs.db = "none"
        _detect_db(root, by_name, profile)
    return profile


def _list_files(root: Path) -> list[Path]:
    """상한(파일 200개·폴더 2000개)까지, 얕은 경로부터 넓이 우선으로 모은다(S0 2절 규칙 ⑤).

    `.git`·`node_modules` 같은 폴더는 순회에서 건너뛰고, 상한에 닿으면 바로 멈춘다.
    **링크(심볼릭 링크·정션)로 된 폴더는 따라가지 않는다** — 순환 링크로 끝나지 않거나 분석 루트 밖을 읽는 것을 막는다(DEC-011, 자동 리뷰 #72).
    이미 방문한 실제 경로도 다시 넣지 않는다.
    """
    if not root.is_dir():
        return []
    files: list[Path] = []
    queue: deque[Path] = deque([root])
    visited: set[Path] = set()
    dirs_seen = 0
    while queue and len(files) < MAX_FILES and dirs_seen < MAX_DIRS:
        current = queue.popleft()
        dirs_seen += 1
        try:
            entries = sorted(current.iterdir(), key=lambda p: p.name.lower())
        except OSError:
            continue
        for entry in entries:
            try:
                if entry.is_dir():
                    if entry.is_symlink() or entry.name in _IGNORED_DIR_NAMES:
                        continue                                   # 링크로 된 폴더는 따라가지 않는다
                    real = entry.resolve()
                    if real in visited:
                        continue
                    visited.add(real)
                    queue.append(entry)
                elif entry.is_file():
                    files.append(entry)                            # 링크된 파일은 읽을 때 루트 밖이면 거부한다(`_read_text`)
                    if len(files) >= MAX_FILES:
                        break
            except OSError:
                continue
    return files[:MAX_FILES]


def _index_by_basename(root: Path, paths: list[Path]) -> dict[str, Path]:
    """같은 이름이 여러 번 나오면 가장 얕은(넓이 우선으로 먼저 나온) 경로를 쓴다."""
    index: dict[str, Path] = {}
    for p in paths:
        name = p.name.lower()
        index.setdefault(name, p)
    return index


def _is_secret_file(name: str) -> bool:
    return any(fnmatch.fnmatch(name, pattern) for pattern in _SECRET_FILE_PATTERNS)


def _record_secret_files(root: Path, by_name: dict[str, Path], profile: ProjectProfile) -> None:
    """키 파일은 내용을 읽지 않지만, 존재한다는 사실은 근거로 남긴다(S0 2절 규칙 ⑥)."""
    for name, path in by_name.items():
        if _is_secret_file(name):
            profile.evidence.append(Evidence("secret_file", _rel(root, path), "존재함"))


def _rel(root: Path, path: Path) -> str:
    return str(path.relative_to(root)).replace("\\", "/")


def _read_text(path: Path, root: Path) -> str:
    """20KB까지만 읽는다. 키 파일(.env 등)은 열지 않는다(S0 2절 규칙 ⑥).

    심볼릭 링크 등으로 분석 루트 밖을 가리키는 경로는 읽지 않는다(외부 입력 경계, DEC-011).
    """
    if _is_secret_file(path.name.lower()):
        return ""
    try:
        if not path.resolve().is_relative_to(root.resolve()):
            return ""
        with path.open("r", encoding="utf-8", errors="ignore") as f:
            return f.read(MAX_FILE_BYTES)
    except OSError:
        return ""


def _find_first(by_name: dict[str, Path], names: tuple[str, ...]) -> Path | None:
    for name in names:
        if name in by_name:
            return by_name[name]
    return None


def _detect_kind_and_runtime(root: Path, by_name: dict[str, Path], profile: ProjectProfile) -> None:
    fn_file = _find_first(by_name, _FUNCTION_FILES)
    py_dep, py_entry = _find_first(by_name, _PY_DEP_FILES), _find_first(by_name, _ENTRY_FILES["python"])
    node_dep, node_entry = _find_first(by_name, _NODE_DEP_FILES), _find_first(by_name, _ENTRY_FILES["node"])
    web_entry = py_entry if (py_dep and py_entry) else (node_entry if (node_dep and node_entry) else None)

    if fn_file and web_entry:
        return  # 웹앱·함수 신호가 함께 있으면 모호 → kind=unknown 유지(추측 금지)

    if fn_file:
        profile.kind, profile.entry = "function", _rel(root, fn_file)
        profile.runtime = "python" if fn_file.suffix == ".py" else "unknown"
        if fn_file.name.lower() in ("serverless.yml", "serverless.yaml"):
            runtime, line = _serverless_runtime(_read_text(fn_file, root))
            profile.runtime = runtime
            if runtime != "unknown":
                profile.evidence.append(Evidence("runtime", _rel(root, fn_file), line))
        value = fn_file.name
        if fn_file.suffix == ".py":
            match = re.search(r"def\s+(lambda_handler|handler)\b[^\n]*", _read_text(fn_file, root))
            if match:
                value = match.group(0).strip()
        profile.evidence.append(Evidence("kind", _rel(root, fn_file), value))
        return

    if web_entry:
        profile.kind, profile.entry = "web_app", _rel(root, web_entry)
        profile.runtime = "python" if py_dep else "node"
        profile.evidence.append(Evidence("kind", _rel(root, web_entry), web_entry.name))
        return

    node_fn = _find_node_handler_file(root, by_name)                # 함수 파일도 웹 진입점도 없을 때만 Node 람다를 본다(웹 신호가 있으면 위에서 이미 끝났다)
    if node_fn is not None:
        path, line = node_fn
        profile.kind, profile.runtime, profile.entry = "function", "node", _rel(root, path)
        profile.evidence.append(Evidence("kind", _rel(root, path), line))
        return

    names = set(by_name)
    if names and all(n.endswith(_STATIC_EXT) or n == "favicon.ico" for n in names):
        profile.kind = "static_site"


def _find_node_handler_file(root: Path, by_name: dict[str, Path]) -> tuple[Path, str] | None:
    """`index.js`·`index.mjs`·`handler.js`·`handler.mjs` 중 핸들러를 내보내는 첫 파일과 그 줄. 없으면 None(추측하지 않는다)."""
    for name in _NODE_FUNCTION_FILES:
        path = by_name.get(name)
        if path is None:
            continue
        match = _NODE_HANDLER_EXPORT.search(_read_text(path, root))
        if match:
            return path, match.group(0).strip()
    return None


def _serverless_runtime(text: str) -> tuple[str, str]:
    """`serverless.yml`의 `runtime:` 줄들로 런타임을 정한다. 줄이 없거나 모르는 값이거나 서로 다른 런타임이 섞이면 unknown(추측하지 않는다)."""
    found = [(m.group(1).lower(), m.group(0).strip()) for m in _SERVERLESS_RUNTIME.finditer(text)]
    kinds = {"node" if v.startswith("nodejs") else "python" if v.startswith("python") else "other" for v, _ in found}
    if len(kinds) == 1 and kinds != {"other"}:
        return kinds.pop(), found[0][1]
    return "unknown", ""


def _detect_framework(root: Path, by_name: dict[str, Path], profile: ProjectProfile) -> None:
    """프레임워크 마커가 둘 이상 매칭되면 kind와 같은 원칙으로 unknown을 유지한다(추측 금지)."""
    dep_file = _find_first(by_name, _PY_DEP_FILES + _NODE_DEP_FILES)
    if dep_file is None:
        return
    text = _read_text(dep_file, root)
    matches = []
    for framework, marker in _FRAMEWORK_MARKERS.items():
        line = _find_line(text, marker)
        if line is not None:
            matches.append((framework, line))
    if len(matches) == 1:
        framework, line = matches[0]
        profile.framework = framework
        profile.evidence.append(Evidence("framework", _rel(root, dep_file), line))


def _detect_port(root: Path, by_name: dict[str, Path], profile: ProjectProfile) -> None:
    if profile.entry != "unknown":
        text = _read_text(root / profile.entry, root)
        match = re.search(r"app\.run\([^)]*port\s*=\s*(\d+)[^)]*\)", text) or re.search(r"\.listen\(\s*(\d+)", text)
        if match:
            profile.port = int(match.group(1))
            profile.evidence.append(Evidence("port", profile.entry, match.group(0)))
            return

    dockerfile = by_name.get("dockerfile")
    if dockerfile is None:
        return
    match = re.search(r"^\s*EXPOSE\s+(\d+)", _read_text(dockerfile, root), re.MULTILINE | re.IGNORECASE)
    if match:
        profile.port = int(match.group(1))
        profile.evidence.append(Evidence("port", _rel(root, dockerfile), match.group(0).strip()))


def _detect_db(root: Path, by_name: dict[str, Path], profile: ProjectProfile) -> None:
    dep_file = _find_first(by_name, _PY_DEP_FILES + _NODE_DEP_FILES)
    if dep_file is None:
        return
    text = _read_text(dep_file, root)
    node_only = _NODE_ONLY_DB_MARKERS if dep_file.name.lower() in _NODE_DEP_FILES else {}
    for engine, markers in _DB_ENGINE_MARKERS.items():
        for marker in markers + node_only.get(engine, ()):
            line = _find_line(text, marker)
            if line is not None:
                profile.needs.db, profile.needs.db_engine = "sql", engine
                profile.evidence.append(Evidence("needs.db", _rel(root, dep_file), line))
                profile.evidence.append(Evidence("needs.db_engine", _rel(root, dep_file), line))
                return
    for marker in _NOSQL_MARKERS:
        line = _find_line(text, marker)
        if line is not None:
            profile.needs.db = "nosql"
            profile.evidence.append(Evidence("needs.db", _rel(root, dep_file), line))
            return


def _find_line(text: str, marker: str) -> str | None:
    """package.json은 JSON으로, 그 외는 줄 단위로 찾아 원문 그대로 근거 값을 돌려준다."""
    try:
        data = json.loads(text)
    except (json.JSONDecodeError, ValueError):
        data = None
    if isinstance(data, dict):
        for section in ("dependencies", "devDependencies"):
            deps = data.get(section) or {}
            if marker in deps:
                return f'"{marker}": "{deps[marker]}"'
        return None
    for line in text.splitlines():
        if _package_name(line) == marker.lower():
            return line.strip()
    return None


def _package_name(line: str) -> str | None:
    """requirements.txt·pyproject.toml·Pipfile 줄에서 패키지 이름만 뽑는다.

    빈 줄·주석(`#`)은 제외하고, `==`·`>=`·`[extras]`·공백 앞부분만 이름으로 본다.
    주석이나 부분 문자열 일치로 DB·프레임워크를 오판하지 않기 위함(S0 2절, DEC-011).
    """
    stripped = line.strip()
    if not stripped or stripped.startswith("#"):
        return None
    boundary = _PACKAGE_NAME_BOUNDARY.search(stripped)
    name = stripped[: boundary.start()] if boundary else stripped
    return name.lower() or None
