"""① 서버 여부·언어·버전·프레임워크 판정(#417 PoC). 저장소 파일만 읽고 실행하지 않는다.

analyze_stack(project_root) -> {"run_status", "fields": {"is_server", "language", "version", "framework"}, "errors": [{"code", "path"}]}
`errors`가 있으면 run_status는 partial_failure, 서비스 루트가 잘못되면 failure이고 fields는 비어 있다. `run_arm0(..., inspect_stack=analyze_stack)`에 끼운다.

- 언어: 시작 명령의 프로그램과 루트의 선언 파일로 정한다. 다른 런타임의 신호가 섞이면 네 필드를 모두 확정하지 않는다(`mixed_runtimes`).
  `tsconfig.json`이 있으면 javascript·typescript 후보다(`tsconfig_present`). 소스 파일이 없으면 확정하지 않는다.
- 서버 여부: 서버를 띄우는 명령(`uvicorn`·`flask run`)이거나, 시작 명령이 가리키는 파일에 서버를 띄우는 코드가 있어야 확정한다.
  `node dist/index.js`처럼 빌드 결과를 실행하면 `outDir`로 TypeScript 원본을 찾는다. 웹 프레임워크를 가져오기만 하거나 의존성만 있으면 후보다. 서버가 아니라고 확정하지는 않는다.
- 프레임워크: 진입 파일이 가져오는 것, 없으면 실행 의존성 하나. 개발 의존성만 있거나 둘 이상이면 후보다.
- 버전: 저장소가 선언한 값을 적힌 대로 낸다. 고정한 값과 그것을 받는 범위가 함께 있으면 고정한 값이고, 서로 어긋나면
  후보다. Docker 베이스 이미지 태그만 있으면 후보다
  (`docker_base_image`, 선언 버전으로 볼지 팀 확정 전 ⬜).

시작 명령은 `start_command`, 진입 파일은 `entry_port`의 판정을 쓴다. 파일은 `read_service_text`로만 읽는다(링크·키 파일 거부, 크기 상한).
"""
from __future__ import annotations

import ast
import json
import os
import re
import tomllib
from pathlib import Path
from typing import Any

from .analyzer_rules import (C_BLOCK_COMMENT, NODE_WEB_ENTRY_CODE, PY_WEB_MODULES, PY_WEB_SUBMODULES, SPRING_WEB_SERVER_COORDS,
                             XML_COMMENT, ProjectProfile, analyze_rules, blank_matches, is_link_or_reparse_point,
                             java_runtime_dependencies, mask_js_noncode, package_name)
from .build_run import valid_version
from .entry_port import analyze_entry_port
from .poc_fields import SKIPPED_DIRS, evidence, field
from .start_command import JSON_TOKEN, analyze_start_command, dockerfile_instructions, program_argv, read_service_text

__all__ = ["TOOL", "analyze_stack"]

TOOL: dict[str, Any] = {
    "name": "analyze_stack",
    "description": "서비스 루트의 서버 여부·언어·버전·프레임워크를 근거와 함께 돌려준다. 저장소의 명령은 읽기만 한다.",
    "parameters": {
        "type": "object",
        "properties": {"project_root": {"type": "string", "description": "허용된 범위 안의 서비스 루트"}},
        "required": ["project_root"],
        "additionalProperties": False,
    },
}

MAX_WALKED_FILES = 5000
_MANIFESTS = {"package.json": "node", "requirements.txt": "python", "pyproject.toml": "python", "setup.py": "python",
              "Pipfile": "python", "pom.xml": "java", "build.gradle": "java", "build.gradle.kts": "java",
              "go.mod": "go", "Gemfile": "ruby", "composer.json": "php", "Cargo.toml": "rust"}
_SUPPORTED = ("python", "node", "java")
_SOURCES = {".py": "python", ".js": "node", ".mjs": "node", ".cjs": "node", ".jsx": "node", ".ts": "node", ".tsx": "node",
            ".mts": "node", ".cts": "node", ".java": "java", ".kt": "java"}
_PROGRAMS = {**dict.fromkeys(("python", "uvicorn", "gunicorn", "hypercorn", "daphne", "waitress-serve", "flask", "fastapi",
                              "streamlit", "celery", "poetry", "uv", "pipenv"), "python"),
             **dict.fromkeys(("node", "nodejs", "npm", "npx", "yarn", "pnpm", "nodemon", "ts-node", "tsx", "next", "nest",
                              "vite", "pm2", "pm2-runtime"), "node"),
             "java": "java"}
_PYTHON_PROGRAM = re.compile(r"python\d*(\.\d+)?")
_NODE_FRAMEWORKS = {"express": "express", "fastify": "fastify", "koa": "koa", "hono": "hono", "@nestjs/core": "nestjs",
                    "@hapi/hapi": "hapi", "next": "next"}
# 그 자체가 서버를 띄우는 명령: (프로그램이나 스크립트, 하위 명령) → 있어야 하는 프레임워크
_SERVER_COMMANDS = {("flask", "run"): "flask", ("fastapi", "run"): "fastapi", ("manage.py", "runserver"): "django", ("next", "start"): "next",
                    ("streamlit", "run"): "streamlit"}
_HTTP_MODULES = frozenset({"http", "https", "http2", "node:http", "node:https", "node:http2"})
_JS_IMPORT = re.compile(r"""\b(?:require\s*\(\s*|from\s*|import\s*\(?\s*)["']([^"'\n]+)["']""")
_OUT_DIR = re.compile(r'^(?:(?!//|/\*).)*?"outDir"\s*:\s*"(?:\./)?([A-Za-z0-9_.-]+)/?"', re.M)
_PATH_KEEPING_BUILDS = re.compile(r"(?:^|&&\s*)(?:tsc|nest build)(?:\s|$)")
_IMAGES = {"python": "python", "node": "node", "eclipse-temurin": "java", "amazoncorretto": "java", "openjdk": "java"}
_IMAGE_VERSION = re.compile(r"\d+(?:\.\d+)*(?=$|[-_+])")
_PLAIN_VERSION = re.compile(r"\d+(?:\.\d+)*")
_CONSTRAINT = re.compile(r"(|=|==|>=|<=|>|<|\^|~|~=)v?(\d+(?:\.\d+)*)(?:\.[xX*])*")
_PIN = re.compile(r"\d[0-9A-Za-z.+-]*|lts/[a-z*]+")
_GRADLE_VERSION = re.compile(r"JavaLanguageVersion\.of\(\s*[\"']?(\d+)|"
                             r"\b(?:source|target)Compatibility\s*=?\s*(?:JavaVersion\.VERSION_)?[\"']?(\d+(?:[._]\d+)?)")
_MAVEN_VERSION = re.compile(r"<(java\.version|maven\.compiler\.(?:release|source|target))>\s*([^<\s]+)\s*</\1>")
Proof = list[dict[str, Any]]
Found = dict[str, Proof]                                         # 값 → 근거 줄


class _Files:
    """루트 안의 파일을 한 번씩 읽고, 있는데 읽지 못한 파일은 errors에 한 번 남긴다."""

    def __init__(self, root: Path, errors: list[dict[str, Any]]) -> None:
        self.root, self.errors = root, errors
        self._texts: dict[str, str | None] = {}

    def failed(self, code: str, path: str) -> None:
        if {"code": code, "path": path} not in self.errors:
            self.errors.append({"code": code, "path": path})

    def text(self, name: str) -> str | None:
        if name not in self._texts:
            self._texts[name], problem = read_service_text(self.root, name)
            if problem:
                self.failed(problem, name)
        return self._texts[name]

    def _data(self, name: str, load: Any) -> dict[str, Any]:
        text = self.text(name)
        if text is None:
            return {}
        try:
            data = load(text)
        except (ValueError, RecursionError):
            self.failed("parse_error", name)
            return {}
        return data if isinstance(data, dict) else {}

    def json(self, name: str) -> dict[str, Any]:
        return self._data(name, json.loads)

    def toml(self, name: str) -> dict[str, Any]:
        return self._data(name, tomllib.loads)


def _table(data: Any, *keys: str) -> dict[str, Any]:
    for key in keys:
        data = data.get(key) if isinstance(data, dict) else None
    return data if isinstance(data, dict) else {}


def _add(found: Found, value: str, proof: dict[str, Any]) -> None:
    if proof not in found.setdefault(value, []):
        found[value].append(proof)


def _pick(found: Found, reason: str) -> dict[str, Any]:
    """값이 하나면 확정, 둘 이상이면 후보."""
    if len(found) == 1:
        (value, proof), = found.items()
        return field("confirmed", value, proof)
    return _candidates(found, reason)


def _candidates(found: dict[Any, Proof], reason: str) -> dict[str, Any]:
    return field("candidate", candidates=[{"value": v, "evidence": list(p)} for v, p in found.items()], reason=reason)


def _first_line(text: str | None) -> int:
    """빈 줄과 주석이 아닌 첫 줄."""
    return next((n for n, line in enumerate((text or "").split("\n"), 1)
                 if line.strip() and not line.lstrip().startswith(("#", "//"))), 1)


def _json_line(text: str, wanted: list[str]) -> int:
    """최상위부터 `wanted` 순서로 내려간 키가 있는 줄. 같은 키가 겹치면 JSON 해석과 같이 마지막 것이다."""
    opened: list[str | None] = []
    key: str | None = None
    position = 0
    tokens = list(JSON_TOKEN.finditer(text))
    for index, match in enumerate(tokens):
        token = match.group()
        if token in "{[":
            opened.append(key)
            key = None
        elif token in "}]":
            del opened[-1:]
        elif token == ",":
            key = None
        elif token.startswith('"') and index + 1 < len(tokens) and tokens[index + 1].group() == ":":
            try:
                key = json.loads(token)
            except ValueError:                                   # 깨진 파일의 키(잘못된 이스케이프)
                key = None
            if [*opened[1:], key] == wanted:
                position = match.start()
    return text.count("\n", 0, position) + 1


def _toml_line(text: str, table: str, key: str) -> int:
    """`[table]` 아래에서 `key`를 처음 적은 줄. 배열 안의 문자열(`"fastapi>=0.1"`)도 본다. 이름의 `-`·`_`·`.`는 같다."""
    name = re.sub(r"[-_.]+", "[-_.]+", re.escape(key).replace("\\", ""))
    pattern = re.compile(rf"(?:^\s*|[\"']){name}(?![A-Za-z0-9_.-])", re.I)
    current, table_line = "", 1
    in_dependencies = table != "project"
    for number, line in enumerate(text.split("\n"), 1):
        header = re.match(r"\s*\[([^\[\]]+)\]\s*(?:#.*)?$", line)
        if header:
            current = re.sub(r"[\s\"']", "", header.group(1))
            if current == table:
                table_line = number
            continue
        if current != table or line.lstrip().startswith("#"):
            continue
        in_dependencies = in_dependencies or re.match(r"\s*dependencies\s*=", line) is not None
        if (in_dependencies or key == "requires-python") and pattern.search(line):
            return number
    return table_line


# ---- 언어 ----
def _commands(start: dict[str, Any]) -> list[tuple[list[str], str, Proof]]:
    if start["status"] == "confirmed":
        return [(start["value"]["argv"], start["value"]["condition"], start["evidence"])]
    return [(c["argv"], c["condition"], c["evidence"]) for c in start["candidates"]]


def _command_runtime(argv: list[str], condition: str) -> str | None:
    program = program_argv(argv)
    base = program[0].rsplit("/", 1)[-1].lower() if program else ""
    if _PYTHON_PROGRAM.fullmatch(base):
        return "python"
    return _PROGRAMS.get(base) or ("node" if condition == "package_script" else None)


def _walk(root: Path) -> tuple[dict[str, str], dict[str, str], bool]:
    """({선언 파일: 런타임}, {확장자: 처음 나온 소스}, 상한에 닿았는지).

    링크 폴더와 산출물 폴더는 들어가지 않는다."""
    manifests: dict[str, str] = {}
    sources: dict[str, str] = {}
    seen = 0
    for current, directories, names in os.walk(root, followlinks=False):
        directories[:] = sorted(d for d in directories if d not in SKIPPED_DIRS)
        for name in sorted(names):
            seen += 1
            if seen > MAX_WALKED_FILES:
                return manifests, sources, True
            path = (Path(current) / name).relative_to(root).as_posix()
            if name in _MANIFESTS:
                manifests[path] = _MANIFESTS[name]
            suffix = os.path.splitext(name)[1]
            if suffix in _SOURCES and not name.endswith(".d.ts"):
                sources.setdefault(suffix, path)
    return manifests, sources, False


def _profile_proof(files: _Files, profile: ProjectProfile, names: tuple[str, ...]) -> Proof:
    """규칙 분석기의 근거 글이 실제로 있는 줄."""
    out = []
    for item in profile.evidence:
        lines = (files.text(item.path) or "").split("\n") if item.field in names else []
        number = next((n for n, line in enumerate(lines, 1) if item.value and item.value in line), None)
        if number:
            out.append(evidence(item.path, number))
    return out


class _Runtime:
    """시작 명령과 선언 파일이 가리키는 런타임. `lowered`가 있으면 확정하지 않는 까닭이다."""

    def __init__(self, files: _Files, start: dict[str, Any]) -> None:
        self.manifests, self.sources, truncated = _walk(files.root)
        self.commands = _commands(start)
        used = [(_command_runtime(argv, condition), proof) for argv, condition, proof in self.commands]
        at_root = {runtime for path, runtime in self.manifests.items() if "/" not in path}
        by_command = {runtime for runtime, _ in used if runtime}
        nested = set(self.manifests.values())
        choices = by_command or at_root or nested
        self.name = next(iter(choices)) if len(choices) == 1 else None
        self.proofs: Found = {}
        for runtime, proof in used:
            for item in proof if runtime else []:
                _add(self.proofs, runtime, item)
        for path in sorted(self.manifests, key=lambda p: (p.count("/"), p)):
            runtime = self.manifests[path]
            if "/" not in path or runtime not in self.proofs:
                _add(self.proofs, runtime, evidence(path, _first_line(files.text(path) if "/" not in path else None)))
        others = at_root | by_command | (nested if self.name not in at_root else set())
        self.names = [self.name, *sorted(others - {self.name})] if self.name else sorted(others)
        self.lowered = ("mixed_runtimes" if len(self.names) > 1
                        else "start_command_unrecognized" if any(runtime is None for runtime, _ in used)
                        else "too_many_files" if truncated else None)
        self.from_function = False
        if not choices:                                          # 선언 파일이 없는 람다 함수
            profile = analyze_rules(files.root)
            if profile.kind == "function" and profile.runtime in _SUPPORTED:
                self.name, self.names, self.from_function = profile.runtime, [profile.runtime], True
                self.proofs[self.name] = _profile_proof(files, profile, ("runtime",)) or _profile_proof(files, profile, ("kind",))


def _language(files: _Files, runtime: _Runtime) -> dict[str, Any]:
    found: Found = {}
    reason = runtime.lowered
    for name in runtime.names:
        proof = runtime.proofs.get(name, [])
        if name == "node":
            typed = next((path for suffix, path in runtime.sources.items() if suffix in (".ts", ".tsx", ".mts", ".cts")), None)
            package = files.json("package.json")
            section = next((s for s in ("dependencies", "devDependencies") if "typescript" in _table(package, s)), None)
            hint = ("tsconfig.json" if (files.root / "tsconfig.json").is_file() else None)
            if hint or typed or section:
                line = (evidence(hint or typed or "", 1) if hint or typed
                        else evidence("package.json", _json_line(files.text("package.json") or "", [section or "", "typescript"])))
                found["javascript"], found["typescript"] = proof, [line]
                reason = reason or ("tsconfig_present" if hint else "typescript_present")
            else:
                found["javascript"] = proof
        else:
            found[name] = proof
            if name == "java" and ".kt" in runtime.sources:
                found["kotlin"] = [evidence(runtime.sources[".kt"], 1)]
                reason = reason or "kotlin_present"
    if not runtime.from_function and not any(_SOURCES[suffix] == runtime.name for suffix in runtime.sources):
        reason = reason or "source_not_found"
    return _candidates(found, reason) if reason else _pick(found, "")


# ---- 프레임워크 ----
def _python_dependencies(files: _Files) -> Found:
    found: Found = {}

    def add(spec: Any, path: str, line: int) -> None:
        name = package_name(spec.split("@", 1)[0]) if isinstance(spec, str) else None          # `flask@git+https://…`
        if name:
            _add(found, re.sub(r"[-_.]+", "-", name), evidence(path, line))

    for number, line in enumerate((files.text("requirements.txt") or "").split("\n"), 1):
        add(line, "requirements.txt", number)
    pyproject, text = files.toml("pyproject.toml"), files.text("pyproject.toml") or ""
    listed = _table(pyproject, "project").get("dependencies")
    for spec in listed if isinstance(listed, list) else []:
        add(spec, "pyproject.toml", _toml_line(text, "project", (package_name(spec) if isinstance(spec, str) else "") or "-"))
    for key, wanted in _table(pyproject, "tool", "poetry", "dependencies").items():
        if isinstance(wanted, dict) and wanted.get("optional") is True:
            continue
        add(key, "pyproject.toml", _toml_line(text, "tool.poetry.dependencies", key))
    for key in _table(files.toml("Pipfile"), "packages"):
        add(key, "Pipfile", _toml_line(files.text("Pipfile") or "", "packages", key))
    return found


def _node_dependencies(files: _Files, section: str) -> Found:
    package, text = files.json("package.json"), files.text("package.json") or ""
    return {_NODE_FRAMEWORKS[name]: [evidence("package.json", _json_line(text, [section, name]))]
            for name in _table(package, section) if name in _NODE_FRAMEWORKS}


def _java_dependencies(files: _Files) -> list[tuple[str, str, dict[str, Any]]]:
    out = []
    for path in ("build.gradle", "build.gradle.kts", "pom.xml"):
        text = files.text(path)
        if text is None:
            continue
        lines = [line.strip() for line in text.split("\n")]
        out += [(group, artifact, evidence(path, lines.index(line) + 1))
                for group, artifact, line in java_runtime_dependencies(text, xml=path == "pom.xml")]
    return out


def _python_imports(text: str) -> list[tuple[str, int]]:
    """(가져온 모듈, 줄). 상대 가져오기와 문법 오류는 근거가 아니다."""
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError, RecursionError):
        return []
    out: list[tuple[str, int]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            out += [(alias.name, node.lineno) for alias in node.names]
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            out += [(node.module, node.lineno)] + [(f"{node.module}.{alias.name}", node.lineno) for alias in node.names]
    return out


def _imported(files: _Files, runtime: str | None, entries: list[str]) -> Found:
    found: Found = {}
    for path in entries:
        text = files.text(path) or ""
        if runtime == "python" and path.endswith(".py"):
            for module, line in _python_imports(text):
                if module.split(".", 1)[0] in PY_WEB_MODULES:
                    _add(found, module.split(".", 1)[0], evidence(path, line))
        elif runtime == "node":
            for module, line in _js_imports(text):
                if module in _NODE_FRAMEWORKS:
                    _add(found, _NODE_FRAMEWORKS[module], evidence(path, line))
    return found


def _without_underlying(found: Found) -> Found:
    """프레임워크가 안에서 쓰는 것은 따로 세지 않는다(FastAPI의 Starlette, NestJS의 Express·Fastify)."""
    hidden = {name for top, below in (("fastapi", ("starlette",)), ("nestjs", ("express", "fastify"))) if top in found for name in below}
    return {name: proof for name, proof in found.items() if name not in hidden}


def _framework(files: _Files, runtime: str | None, entries: list[str]) -> dict[str, Any]:
    development: Found = {}
    if runtime == "python":
        declared = {name: proof for name, proof in _python_dependencies(files).items() if name in PY_WEB_MODULES}
    elif runtime == "node":
        declared, development = _node_dependencies(files, "dependencies"), _node_dependencies(files, "devDependencies")
    elif runtime == "java":
        spring = [proof for group, artifact, proof in _java_dependencies(files)
                  if group == "org.springframework.boot" and artifact.startswith("spring-boot-starter")]
        declared = {"spring": spring[:1]} if spring else {}
    else:
        declared = {}
    imported = _imported(files, runtime, entries)
    if "nestjs" in declared and set(imported) <= {"nestjs", "express", "fastify"}:
        imported = {}                                            # NestJS 앱은 `@nestjs/core`를 진입 파일 밖에서 가져오기도 한다
    if imported:
        return _pick({name: declared.get(name, []) + proof for name, proof in _without_underlying(imported).items()}, "multiple_frameworks")
    if declared:
        return _pick(_without_underlying(declared), "multiple_frameworks")
    if development:
        return _candidates(_without_underlying(development), "dev_dependency_only")
    return field("unknown", reason="no_framework_evidence")


# ---- 서버 여부 ----
def _entries(entry: dict[str, Any]) -> tuple[list[tuple[str, bool, Proof]], bool]:
    """([(파일, 서버 프로그램이 부르는 모듈인지, 근거)], 모든 시작 명령의 진입 파일을 찾았는지). 컨테이너 경로를 확인하지 못해 후보인 것도
    저장소에 있는 파일이다."""
    items = [entry] if entry["status"] == "confirmed" else entry["candidates"]
    out = []
    for item in items:
        value, proof = item["value"], item["evidence"]
        module = ":" in value
        out.append((proof[-1]["path"] if module else value, module, proof))
    return out, entry["status"] == "confirmed" or entry["reason"] in ("container_path_unverified", "execution_condition_not_selected")


def _built_from(files: _Files, argv: list[str]) -> tuple[str, Proof] | None:
    """`node dist/index.js`가 가리키는 TypeScript 원본과 근거 줄. 경로를 바꾸지 않는 컴파일러(`tsc`·`nest build`)가 `tsconfig.json`의
    `outDir`에 만든 파일이고, 원본이 하나로 정해질 때만 돌려준다."""
    program = program_argv(argv)
    build = _table(files.json("package.json"), "scripts").get("build")
    config = files.text("tsconfig.json") or ""
    folder = _OUT_DIR.search(config)
    if (folder is None or not isinstance(build, str) or _PATH_KEEPING_BUILDS.search(build) is None
            or len(program) < 2 or program[0].rsplit("/", 1)[-1] not in ("node", "nodejs")):
        return None
    match = re.search(rf"(?:^|/){re.escape(folder.group(1))}/(.+)$", program[1])
    if match is None or ".." in match.group(1):
        return None
    stem = re.sub(r"\.js$", "", match.group(1))
    found = [path for path in dict.fromkeys((f"src/{stem}.ts", f"{stem}.ts")) if (files.root / path).is_file()]
    if len(found) != 1:
        return None
    return found[0], [evidence("package.json", _json_line(files.text("package.json") or "", ["scripts", "build"])),
                      evidence("tsconfig.json", config.count("\n", 0, folder.start(1)) + 1)]


def _python_serve_line(text: str, web: bool) -> int | None:
    """서버를 띄우는 호출(`app.run()`·`uvicorn.run()`·`web.run_app()`·`….serve_forever()`)의 줄. 가져오기만 한 것은 아니다.

    `app.run()`은 웹 프레임워크가 있을 때만 센다(`web`). 터미널·데스크톱 화면 앱도 같은 이름을 쓴다."""
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError, RecursionError):
        return None
    lines = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Attribute):
            continue
        owner, name = node.func.value, node.func.attr
        owned = owner.id if isinstance(owner, ast.Name) else owner.attr if isinstance(owner, ast.Attribute) else ""
        if (name in ("serve_forever", "run_app", "run_simple") or web and name in ("run", "listen") and owned.lower().endswith("app")
                or (owned, name) in (("uvicorn", "run"), ("waitress", "serve"), ("socketio", "run"))):
            lines.append(node.lineno)
    return min(lines, default=None)


def _js_imports(text: str) -> list[tuple[str, int]]:
    """(가져온 모듈, 줄). 주석·문자열 안의 문구는 뺀다."""
    masked = mask_js_noncode(text)
    return [(match.group(1), text.count("\n", 0, match.start()) + 1) for match in _JS_IMPORT.finditer(text)
            if not masked[match.start()].isspace()]


def _server_command(argv: list[str], framework: str | None) -> bool:
    words = [word.rsplit("/", 1)[-1] for word in program_argv(argv)]
    return any(_SERVER_COMMANDS.get(pair) == framework for pair in zip(words, words[1:]) if pair in _SERVER_COMMANDS)


def _server_line(files: _Files, runtime: str | None, path: str, *, started: bool, web: bool) -> dict[str, Any] | None:
    """진입 파일에서 서버를 띄우는 코드의 줄. `started`는 시작 명령이 이 파일을 직접 실행하는지, `web`은 웹 프레임워크를 찾았는지다.

    직접 실행하는 Python 파일은 서버를 띄우는 호출이 있어야 한다. 시작 명령을 모를 때는 D-132와 같이 웹 프레임워크를 가져오는지만 본다."""
    text = files.text(path) or ""
    if runtime == "python" and started:
        line = _python_serve_line(text, web)
        return evidence(path, line) if line else None
    if runtime == "python":
        line = next((line for module, line in _python_imports(text) if module.split(".", 1)[0] in PY_WEB_MODULES
                     or any(module == name or module.startswith(name + ".") for name in PY_WEB_SUBMODULES)), None)
        return evidence(path, line) if line else None
    if runtime == "node":
        code = mask_js_noncode(text)
        http = web or any(module in _HTTP_MODULES for module, _ in _js_imports(text))      # `redis.listen()`은 웹 서버가 아니다
        match = NODE_WEB_ENTRY_CODE.search(code) if http else None
        return evidence(path, text.count("\n", 0, match.start()) + 1) if match else None
    if runtime == "java":
        return next((proof for group, artifact, proof in _java_dependencies(files) if (group, artifact) in SPRING_WEB_SERVER_COORDS), None)
    return None


def _is_server(files: _Files, runtime: _Runtime, entries: list[tuple[str, bool, Proof]], complete: bool,
               framework: dict[str, Any], static: str | None) -> dict[str, Any]:
    if runtime.commands and all(_server_command(argv, framework["value"]) for argv, _, _ in runtime.commands):
        return field("confirmed", True, [item for _, _, proof in runtime.commands for item in proof])
    proofs: Proof = []
    shown = 0
    for path, module, proof in entries:
        line = None if module else _server_line(files, runtime.name, path, started=bool(runtime.commands), web=framework["status"] != "unknown")
        if module or line:
            shown += 1
            proofs += [item for item in [*proof, *([line] if line else [])] if item not in proofs]
    if shown and shown == len(entries) and complete:
        return field("confirmed", True, proofs)
    hints = proofs or [item for c in ([framework] if framework["status"] == "confirmed" else framework["candidates"]) for item in c["evidence"]]
    if hints:
        return _candidates({True: hints}, "server_code_unverified")
    if static:
        return _candidates({False: [evidence(static, 1)]}, "static_site")
    return field("unknown", reason="no_server_evidence")


# ---- 버전 ----
def _declared_versions(files: _Files, runtime: str) -> tuple[Found, bool]:
    """({선언한 값: 근거}, 값의 모양을 알아보지 못한 선언이 있었는지)."""
    found: Found = {}
    odd = False

    def add(value: Any, path: str, line: int) -> None:
        nonlocal odd
        text = " ".join(value.split()) if isinstance(value, str) else ""
        text = re.sub(r"^[vV](?=\d)", "", text)
        if text in ("", "*") or "$" in text:                     # 값이 아니거나 다른 자리의 값을 가리킨다
            return
        if valid_version(text):
            _add(found, text, evidence(path, line))
        else:
            odd = True

    def pin(path: str, prefix: str = "") -> None:
        for number, line in enumerate((files.text(path) or "").split("\n"), 1):
            value = line.split("#", 1)[0].strip()
            if value:
                value = value.removeprefix(prefix) if value.startswith(prefix) else ""
                value = re.sub(r"^[vV](?=\d)", "", value)
                if _PIN.fullmatch(value):                        # 가상환경 이름(`myenv`)은 버전이 아니다
                    add(value, path, number)
                return

    if runtime == "python":
        pin(".python-version")
        pin("runtime.txt", "python-")
        pyproject, text = files.toml("pyproject.toml"), files.text("pyproject.toml") or ""
        add(_table(pyproject, "project").get("requires-python"), "pyproject.toml", _toml_line(text, "project", "requires-python"))
        poetry = _table(pyproject, "tool", "poetry", "dependencies").get("python")
        add(poetry, "pyproject.toml", _toml_line(text, "tool.poetry.dependencies", "python"))
        requires = _table(files.toml("Pipfile"), "requires")
        for key in ("python_full_version", "python_version"):
            if key in requires:
                add(requires[key], "Pipfile", _toml_line(files.text("Pipfile") or "", "requires", key))
                break
    elif runtime == "node":
        pin(".nvmrc")
        pin(".node-version")
        add(_table(files.json("package.json"), "engines").get("node"), "package.json",
            _json_line(files.text("package.json") or "", ["engines", "node"]))
    elif runtime == "java":
        pin(".java-version")
        for path, comment, pattern in (("build.gradle", C_BLOCK_COMMENT, _GRADLE_VERSION),
                                       ("build.gradle.kts", C_BLOCK_COMMENT, _GRADLE_VERSION),
                                       ("pom.xml", XML_COMMENT, _MAVEN_VERSION)):
            visible = blank_matches(files.text(path) or "", comment)
            for number, line in enumerate(visible.split("\n"), 1):
                if line.lstrip().startswith("//"):
                    continue
                for match in pattern.finditer(line):
                    value = match.group(2) if path == "pom.xml" else (match.group(1) or match.group(2)).replace("_", ".")
                    add(value, path, number)
    return found, odd


def _image_version(files: _Files, runtime: str) -> Found:
    """Dockerfile 마지막 단계의 베이스 이미지 태그. 앞 단계를 `FROM <이름>`으로 이으면 그 단계의 이미지다."""
    stages: dict[str, tuple[str, int, int]] = {}
    last: tuple[str, int, int] | None = None
    for name, args, start, end in dockerfile_instructions(files.text("Dockerfile") or ""):
        if name != "FROM":
            continue
        tokens = [token for token in args.split() if not token.startswith("--")]
        if not tokens:
            continue
        last = stages.get(tokens[0].lower(), (tokens[0], start, end))
        if len(tokens) >= 3 and tokens[1].upper() == "AS":
            stages[tokens[2].lower()] = last
    if last is None:
        return {}
    image, _, tag = last[0].split("@", 1)[0].rsplit("/", 1)[-1].partition(":")
    match = _IMAGE_VERSION.match(tag)
    if _IMAGES.get(image.lower()) != runtime or match is None or not valid_version(match.group()):
        return {}
    return {match.group(): [evidence("Dockerfile", last[1], last[2])]}


def _allows(declared: str, version: str) -> bool | None:
    """선언한 값(숫자 또는 범위)이 숫자 버전 `version`을 받는지. 모르는 모양이거나 자릿수가 모자라 알 수 없으면 None."""
    if not _PLAIN_VERSION.fullmatch(version):
        return None
    actual = [int(part) for part in version.split(".")]
    if "||" in declared:
        answers = [_allows(part.strip(), version) for part in declared.split("||")]
        return True if True in answers else None if None in answers else False
    answers = []
    parts = [part for part in re.split(r"[,\s]+", re.sub(r"([<>=~^!])\s+(?=[\dv])", r"\1", declared)) if part]
    for part in parts:
        match = _CONSTRAINT.fullmatch(part)
        if match is None:
            return None
        sign, wanted = match.group(1), [int(piece) for piece in match.group(2).split(".")]
        size = min(len(wanted), len(actual))
        same = wanted[:size] == actual[:size]
        if sign == "":
            answers.append(same)
        elif sign in ("=", "=="):
            answers.append(None if same and len(actual) != len(wanted) else same)
        elif sign in ("^", "~", "~="):                            # 뒤 자리는 더 커도 되고, 앞자리는 같아야 한다
            fixed = 1 if sign == "^" else max(1, len(wanted) - 1) if sign == "~=" else min(2, len(wanted))
            if sign == "^" and wanted[0] == 0:
                return None
            if wanted[:fixed][:size] != actual[:fixed][:size]:
                answers.append(False)
            else:
                answers.append(True if actual[:size] > wanted[:size] or same and len(actual) >= len(wanted) else None if same else False)
        elif same:                                                # 적힌 자리까지 같다: 뒤 자리를 모르면 알 수 없다
            exact = len(actual) == len(wanted) >= 3
            answers.append(None if len(actual) < len(wanted) else True if sign == ">=" else False if sign == "<" else
                           (sign == "<=") if exact else None)
        else:
            answers.append(actual[:size] > wanted[:size] if sign in (">", ">=") else actual[:size] < wanted[:size])
    return False if False in answers else None if None in answers or not answers else True


def _settled(declared: Found) -> Found:
    """고정한 버전 하나와 그것을 받는 범위가 함께 있으면 고정한 버전만 남긴다(`.python-version` 3.12와 `>=3.11`)."""
    pins = [value for value in declared if _PLAIN_VERSION.fullmatch(value)]
    if len(pins) != 1 or not all(_allows(value, pins[0]) for value in declared):
        return declared
    return {pins[0]: [item for proof in declared.values() for item in proof]}


def _runs_on(runtime: str, declared: str, image: str) -> bool | None:
    """Docker 이미지의 버전에서 선언한 버전을 쓸 수 있는지. Java는 더 높은 버전이 낮은 버전의 코드를 실행한다(`1.8`은 8이다)."""
    if runtime == "java" and _PLAIN_VERSION.fullmatch(declared):
        return int(declared.removeprefix("1.").split(".")[0]) <= int(image.removeprefix("1.").split(".")[0])
    return _allows(declared, image)


def _version_field(files: _Files, runtime: str) -> dict[str, Any]:
    declared, odd = _declared_versions(files, runtime)
    image = _image_version(files, runtime)
    if not declared and not odd:
        return _candidates(image, "docker_base_image") if image else field("unknown", reason="not_declared")
    declared = _settled(declared)
    if any(_runs_on(runtime, value, tag) is False for value in declared for tag in image):
        return _candidates({**image, **declared}, "conflicting_evidence")
    if odd:
        return _candidates(declared, "unsupported_version_format") if declared else field("unknown", reason="unsupported_version_format")
    return _pick(declared, "conflicting_evidence")


def _lower(item: dict[str, Any], reason: str) -> dict[str, Any]:
    return item if item["status"] != "confirmed" else _candidates({item["value"]: item["evidence"]}, reason)


def analyze_stack(project_root: str | Path) -> dict[str, Any]:
    """도구 `analyze_stack`의 응답. 루트가 허용 범위 안인지는 부르는 쪽이 확인해야 한다."""
    root = Path(project_root)
    if not root.is_dir() or is_link_or_reparse_point(root.lstat()):
        return {"run_status": "failure", "fields": {}, "errors": [{"code": "invalid_root", "path": None}]}
    root = root.resolve()
    start = analyze_start_command(root)
    entry_port = analyze_entry_port(root, start["field"])
    errors = start["errors"] + [e for e in entry_port["errors"] if e not in start["errors"]]
    files = _Files(root, errors)
    runtime = _Runtime(files, start["field"])

    if runtime.name not in _SUPPORTED:
        names = [name for name in runtime.names if name in _SUPPORTED]
        reason = "mixed_runtimes" if names else "unsupported_runtime" if runtime.names else "no_runtime_evidence"
        fields = {name: field("unknown", reason=reason) for name in ("is_server", "language", "version", "framework")}
        if names:
            fields["language"] = _language(files, runtime)
        return {"run_status": "partial_failure" if errors else "success", "fields": fields, "errors": errors}

    entries, complete = _entries(entry_port["fields"]["entry"])
    static = None
    built = [_built_from(files, argv) for argv, _, _ in runtime.commands] if runtime.name == "node" and not entries else []
    if built and None not in built:
        entries = [(source, False, [*proof, *lines]) for (source, lines), (_, _, proof) in zip(built, runtime.commands)]
        complete = True
    if not entries:
        profile = analyze_rules(root, read_pep621=True)          # 시작 명령을 모를 때만 흔한 진입 파일 이름으로 찾는다
        if profile.kind == "web_app" and profile.runtime == runtime.name:
            kind = [evidence(profile.entry, 1)] if runtime.name == "java" else []
            entries, complete = [(profile.entry, False, kind)], not runtime.commands
        elif profile.kind == "static_site":
            static = profile.entry if profile.entry != "unknown" else None
    framework = _framework(files, runtime.name, [path for path, _, _ in entries])
    fields = {
        "is_server": _is_server(files, runtime, entries, complete, framework, static),
        "language": _language(files, runtime),
        "version": _version_field(files, runtime.name),
        "framework": framework,
    }
    if runtime.lowered:
        fields = {name: _lower(item, runtime.lowered) for name, item in fields.items()}
    return {"run_status": "partial_failure" if errors else "success", "fields": fields, "errors": errors}
