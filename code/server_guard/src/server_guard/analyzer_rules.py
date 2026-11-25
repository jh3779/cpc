"""①-A 규칙 분석기 — 프로젝트 폴더를 파일 이름·내용으로 분석해 ProjectProfile을 만든다.

LLM은 쓰지 않는다. 결정적 규칙만으로 판단하고, 모르면 unknown으로 남긴다(추측 금지).
S0(docs/alternatives/S0-시작-구현-인터페이스-성공기준-20261125.md) 2·4·5절의 계약을 따른다.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path

from .provision import slug

MAX_FILES = 200
MAX_FILE_BYTES = 20_000  # 20KB, S0 2절 규칙 ⑤
_SECRET_FILE_PREFIXES = (".env",)  # 내용은 읽지 않고 존재만 기록(S0 2절 규칙 ⑥)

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

    _detect_kind_and_runtime(root, by_name, profile)
    if profile.kind in ("web_app", "function"):
        _detect_framework(root, by_name, profile)
        _detect_port(root, by_name, profile)
        _detect_db(root, by_name, profile)
    return profile


def _list_files(root: Path) -> list[Path]:
    """상한(파일 200개)을 적용해 읽을 파일만 추린다(S0 2절 규칙 ⑤)."""
    if not root.is_dir():
        return []
    return sorted(p for p in root.rglob("*") if p.is_file())[:MAX_FILES]


def _index_by_basename(root: Path, paths: list[Path]) -> dict[str, Path]:
    """같은 이름이 여러 번 나오면 가장 얕은(정렬상 먼저인) 경로를 쓴다."""
    index: dict[str, Path] = {}
    for p in paths:
        name = p.name.lower()
        index.setdefault(name, p)
    return index


def _rel(root: Path, path: Path) -> str:
    return str(path.relative_to(root)).replace("\\", "/")


def _read_text(path: Path) -> str:
    """20KB까지만 읽는다. 키 파일(.env 등)은 열지 않고 존재만 기록한다(S0 2절 규칙 ⑥)."""
    if path.name.lower().startswith(_SECRET_FILE_PREFIXES):
        return ""
    try:
        return path.read_text(encoding="utf-8", errors="ignore")[:MAX_FILE_BYTES]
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
        value = fn_file.name
        if fn_file.suffix == ".py":
            match = re.search(r"def\s+(lambda_handler|handler)\b[^\n]*", _read_text(fn_file))
            if match:
                value = match.group(0).strip()
        profile.evidence.append(Evidence("kind", _rel(root, fn_file), value))
        return

    if web_entry:
        profile.kind, profile.entry = "web_app", _rel(root, web_entry)
        profile.runtime = "python" if py_dep else "node"
        profile.evidence.append(Evidence("kind", _rel(root, web_entry), web_entry.name))
        return

    names = set(by_name)
    if names and all(n.endswith(_STATIC_EXT) or n == "favicon.ico" for n in names):
        profile.kind = "static_site"


def _detect_framework(root: Path, by_name: dict[str, Path], profile: ProjectProfile) -> None:
    dep_file = _find_first(by_name, _PY_DEP_FILES + _NODE_DEP_FILES)
    if dep_file is None:
        return
    text = _read_text(dep_file)
    for framework, marker in _FRAMEWORK_MARKERS.items():
        line = _find_line(text, marker)
        if line is not None:
            profile.framework = framework
            profile.evidence.append(Evidence("framework", _rel(root, dep_file), line))
            return


def _detect_port(root: Path, by_name: dict[str, Path], profile: ProjectProfile) -> None:
    if profile.entry != "unknown":
        text = _read_text(root / profile.entry)
        match = re.search(r"app\.run\([^)]*port\s*=\s*(\d+)[^)]*\)", text) or re.search(r"\.listen\(\s*(\d+)", text)
        if match:
            profile.port = int(match.group(1))
            profile.evidence.append(Evidence("port", profile.entry, match.group(0)))
            return

    dockerfile = by_name.get("dockerfile")
    if dockerfile is None:
        return
    match = re.search(r"^\s*EXPOSE\s+(\d+)", _read_text(dockerfile), re.MULTILINE | re.IGNORECASE)
    if match:
        profile.port = int(match.group(1))
        profile.evidence.append(Evidence("port", _rel(root, dockerfile), match.group(0).strip()))


def _detect_db(root: Path, by_name: dict[str, Path], profile: ProjectProfile) -> None:
    dep_file = _find_first(by_name, _PY_DEP_FILES + _NODE_DEP_FILES)
    if dep_file is None:
        return
    text = _read_text(dep_file)
    for engine, markers in _DB_ENGINE_MARKERS.items():
        for marker in markers:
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
        if marker in line.lower():
            return line.strip()
    return None
