"""② 진입점·내부 포트 판정(#417 PoC). 저장소 파일만 읽고 실행하지 않는다.

analyze_entry_port(service_root, start_field) -> {"run_status", "fields": {"entry", "port"}, "errors": [{"code", "path"}]}
`errors`가 있으면 run_status는 partial_failure, 서비스 루트가 잘못되면 failure이고 fields는 비어 있다.

④가 판정한 시작 명령을 입력으로 받는다.
- 진입점: Python ASGI·WSGI는 `모듈:객체`, Node·Python 스크립트·Spring Boot는 파일 경로. 파일이 루트 안에 있어야 확정한다.
- Node 실행 파일이 `tsconfig`의 `outDir`(`extends`로 물려받은 것 포함) 안에 있으면 빌드 결과다. 원본이 실제로 빌드되는지는 확인하지
  않으므로 확정하지 않고, 실행 파일과 원본(그 설정에서 하나만 있을 때)을 후보로 둔다(`compiled_output`). 맞는 설정이 여럿이면 모두의
  원본을 후보에 올린다(빌드 명령을 글만 보고 어느 설정이 쓰이는지 가릴 수 없다). 포트는 실행 파일에서 읽는다.
- 포트 우선순위: ① 명령 인자 ② 직접 실행하는 파일의 코드(node·python) ③ Spring 설정 파일(java).
  환경변수 기본값은 candidate(`env_default`), `EXPOSE`만 있으면 unknown(`expose_only`). 프레임워크 기본 포트는 추정하지 않는다.
- 시작 명령이 조건에 따라 갈리면(candidate) 후보마다 판정해 같을 때만 확정한다.
- 확정하지 않는 것: 파일 안에서 두 번 이상 묶일 수 있는 이름의 포트, 다른 설정이 덮을 수 있는 Spring 파일 포트
  (`override_possible`), 컨테이너 안 경로가 저장소 경로와 다를 수 있는 Docker 명령의 파일·코드 판정(`container_path_unverified`).

파일은 `analyzer_llm.read_safe_bytes`로만 읽는다(링크·키 파일·하드링크 거부, 크기 상한).
"""
from __future__ import annotations

import ast
import fnmatch
import itertools
import json
import os
import posixpath
import re
from pathlib import Path
from typing import Any

from .analyzer_llm import UnsafeFile, read_safe_bytes
from .analyzer_rules import is_link_or_reparse_point
from .poc_fields import SKIPPED_DIRS, evidence, field
from .start_command import dockerfile_readings, program_argv

MAX_SOURCE_FILES = 2000
_MODULE_TARGET = re.compile(r"^([A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*):([A-Za-z_]\w*)(?:\(\))?$")
_PYTHON = re.compile(r"^python(3(\.\d+)?)?$")
_NODE_VALUE_OPTIONS = frozenset({"-r", "--require", "--import", "--loader", "--env-file", "--title", "--conditions", "-C"})
_NODE_EVAL = frozenset({"-e", "--eval", "-p", "--print"})
# `tsc -p tsconfig.build.json`, `tsc --project './tsconfig.build.json'`
_PROJECT_OPTION = re.compile(r"""(?:^|\s)(?:-p|--project)(?:\s+|=)(?:"([^"]+)"|'([^']+)'|([^\s"';&|]+))""")
_CHANGE_FOLDER = re.compile(r"\s*cd\s+(\S+)\s*")
_TSC_PROGRAMS = {"tsc", "vue-tsc"}
_JSONC = re.compile(r'("(?:\\.|[^"\\\n])*"?)|//[^\n]*|/\*(?:.*?\*/|.*)|,(?=(?:\s|//[^\n]*\n|/\*.*?\*/)*[}\]])', re.S)   # 주석과 끝 쉼표. 닫히지 않은 것은 한 번에 넘긴다
_TS_SOURCES = {".js": (".ts", ".tsx"), ".mjs": (".mts",), ".cjs": (".cts",)}
_C_NOISE = re.compile(r'//[^\n]*|/\*.*?\*/|"(?:\\.|[^"\\\n])*"|\'(?:\\.|[^\'\\\n])*\'|`(?:\\.|[^`\\])*`', re.S)
_PROFILE_OPTION = re.compile(r"(?:--|-D)spring\.profiles\.(?:active|include)=(.+)")
Finding = tuple[str, int | None, list[dict[str, Any]]]           # (literal|default|env|dynamic, 숫자, 근거)


class _Reader:
    """루트 안의 일반 파일만 읽고, 있는데 읽지 못한 파일은 errors에 한 번 남긴다."""

    def __init__(self, root: Path, errors: list[dict[str, Any]]) -> None:
        self.root, self.errors = root, errors

    def read(self, relative: str) -> str | None:
        if not relative or "\x00" in relative or os.path.isabs(relative):
            return None
        normal = os.path.normpath(relative)
        if normal == ".." or normal.startswith(".." + os.sep):
            return None
        try:
            return read_safe_bytes(self.root / normal, self.root).decode("utf-8-sig", errors="replace")
        except FileNotFoundError:
            return None
        except UnsafeFile as exc:
            self._failed("too_large" if str(exc) == "file_too_large" else "unsafe_file", normal)
        except (OSError, ValueError):
            self._failed("unreadable", normal)
        return None

    def _failed(self, code: str, path: str) -> None:
        item = {"code": code, "path": Path(path).as_posix()}
        if item not in self.errors and os.path.isfile(self.root / path):     # 열 수 없는 이름이어도 예외를 내지 않는다
            self.errors.append(item)

    def walk(self, suffixes: tuple[str, ...]) -> tuple[list[str], bool]:
        """(루트 기준 경로 목록, 상한에 닿았는지). 링크 폴더와 산출물 폴더는 들어가지 않는다."""
        found: list[str] = []
        for current, directories, names in os.walk(self.root, followlinks=False):
            directories[:] = sorted(d for d in directories if d not in SKIPPED_DIRS)
            for name in sorted(names):
                if name.endswith(suffixes):
                    if len(found) >= MAX_SOURCE_FILES:
                        return found, True
                    found.append((Path(current) / name).relative_to(self.root).as_posix())
        return found, False


def _mask_noise(text: str) -> str:
    """C 계열 주석·문자열을 같은 길이의 공백으로 바꾼다(줄 번호와 위치는 그대로)."""
    return _C_NOISE.sub(lambda match: re.sub(r"[^\n]", " ", match.group(0)), text)


def _line_of(text: str, offset: int) -> int:
    return text.count("\n", 0, offset) + 1


def _option(argv: list[str], names: tuple[str, ...]) -> str | None:
    for index, token in enumerate(argv):
        if token in names and index + 1 < len(argv):
            return argv[index + 1]
        for name in names:
            if token.startswith(name + "="):
                return token.split("=", 1)[1]
    return None


def _command_shape(argv: list[str]) -> tuple[str, list[str]]:
    """(종류, 그 뒤 인자). 종류: module · node · python · java · other."""
    program = program_argv(argv)
    if not program:
        return "other", []
    base, rest = program[0].rsplit("/", 1)[-1].lower(), program[1:]
    if _PYTHON.match(base):
        while rest and rest[0] in ("-u", "-B", "-O", "-OO", "-I", "-E"):
            rest = rest[1:]
        if rest[:1] == ["-m"] and rest[1:2] and rest[1] in ("uvicorn", "gunicorn"):
            return "module", rest[1:]
        return ("python", rest) if rest and rest[0].endswith(".py") else ("other", [])
    if base in ("uvicorn", "gunicorn"):
        return "module", [base, *rest]
    if base in ("node", "nodejs"):
        return "node", rest
    if base == "java" and "-jar" in rest:
        return "java", rest
    return "other", []


# ---- 진입점 ----
def _defined_line(text: str, name: str) -> int | None:
    """모듈 최상위(조건·예외 블록 포함)에서 `name`을 만들거나 가져오는 줄."""
    pending = list(ast.parse(text).body)
    while pending:
        node = pending.pop(0)
        if isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            if any(isinstance(t, ast.Name) and t.id == name for t in targets):
                return node.lineno
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == name:
            return node.lineno
        elif isinstance(node, ast.ImportFrom) and any((a.asname or a.name) == name for a in node.names):
            return node.lineno
        elif isinstance(node, ast.If):
            pending += node.body + node.orelse
        elif isinstance(node, ast.Try):
            pending += node.body + [item for handler in node.handlers for item in handler.body]
    return None


def _module_entry(reader: _Reader, rest: list[str], proof: list) -> dict[str, Any]:
    server, arguments = rest[0], rest[1:]
    target = next((match for match in map(_MODULE_TARGET.match, arguments) if match), None)
    if target is None:
        return field("unknown", evidence=proof, reason="no_module_target")
    module, name = target.group(1), target.group(2)
    base = _option(arguments, ("--app-dir",) if server == "uvicorn" else ("--chdir",)) or "."
    stem = os.path.join(base, *module.split("."))
    for relative in (stem + ".py", os.path.join(stem, "__init__.py")):
        text = reader.read(relative)
        if text is None:
            continue
        try:
            line = _defined_line(text, name)
        except (SyntaxError, ValueError, RecursionError):
            return field("unknown", evidence=proof, reason="parse_error")
        if line is None:
            return field("unknown", evidence=proof, reason="app_not_found")
        path = Path(os.path.normpath(relative)).as_posix()
        return field("confirmed", f"{module}:{name}", [*proof, evidence(path, line)])
    return field("unknown", evidence=proof, reason="module_not_found")


def _node_target(reader: _Reader, rest: list[str]) -> tuple[str | None, str]:
    index = 0
    while index < len(rest) and rest[index].startswith("-"):
        if rest[index] in _NODE_EVAL:
            return None, "unsupported_command"
        index += 2 if rest[index] in _NODE_VALUE_OPTIONS else 1
    if index >= len(rest):
        return None, "unsupported_command"
    target = rest[index]
    candidates = [target, target + ".js"]
    manifest = reader.read(os.path.join(target, "package.json"))
    main = None
    if manifest is not None:
        try:
            main = json.loads(manifest).get("main")
        except (ValueError, AttributeError, RecursionError):
            return None, "parse_error"
    candidates.append(os.path.join(target, main if isinstance(main, str) and main else "index.js"))
    for candidate in candidates:
        if reader.read(candidate) is not None:
            return Path(os.path.normpath(candidate)).as_posix(), ""
    return None, "module_not_found"


def build_projects(command: Any) -> list[str]:
    """`build` 명령에서 `tsc`의 `-p`·`--project`가 가리키는 설정 파일(서비스 루트 기준). 폴더를 적었으면 그 안의 `tsconfig.json`이고, `cd`로 옮긴
    폴더를 반영한다. 서비스 폴더 밖은 뺀다."""
    paths, folder = [], "."
    for part in re.split(r"&&|\|\||;", command if isinstance(command, str) else ""):
        if moved := _CHANGE_FOLDER.fullmatch(part):                      # `cd backend && tsc`
            folder = posixpath.join(folder, moved[1].strip("\"'"))
            continue
        compiler = next((word for word in re.finditer(r"\S+", part) if posixpath.basename(word[0].strip("\"'")) in _TSC_PROGRAMS), None)
        if compiler is None:                                              # `mkdir -p`의 `-p`는 설정 경로가 아니다
            continue
        named = [found[1] or found[2] or found[3] for found in _PROJECT_OPTION.finditer(part, compiler.end())]
        if not named and folder != ".":
            named = ["tsconfig.json"]
        for name in named:
            path = posixpath.normpath(posixpath.join(folder, name))
            path = path if path.endswith(".json") else posixpath.normpath(f"{path}/tsconfig.json")
            if not path.startswith(("/", "../")) and "\\" not in path and ":" not in path:
                paths.append(path)
    return list(dict.fromkeys(paths))


def _json_object(text: str | None) -> dict[str, Any]:
    """`tsconfig.json`처럼 주석과 끝 쉼표가 있을 수 있는 글. 객체로 읽지 못하면 빈 객체다."""
    try:
        data = json.loads(_without_comments(text or ""))
    except (ValueError, RecursionError):
        return {}
    return data if isinstance(data, dict) else {}


def _without_comments(text: str) -> str:
    """주석과 끝 쉼표를 같은 길이의 빈칸으로 바꾼다. 줄 번호가 그대로다."""
    return _JSONC.sub(lambda match: match.group(1) or re.sub(r"[^\n]", " ", match[0]), text)


def _tsc_folder(reader: _Reader, config: str, key: str, seen: tuple[str, ...] = ()) -> tuple[str, list[dict[str, Any]]] | None:
    """`config`나 그것이 `extends`한 설정에 적힌 `key` 폴더. (서비스 루트 기준 폴더, 거쳐 간 설정과 적힌 설정의 근거)"""
    if config.startswith(("/", "../")) or config in seen or len(seen) >= 5 or (text := reader.read(config)) is None:
        return None
    clean, data = _without_comments(text), _json_object(text)
    options = data.get("compilerOptions")
    written = options.get(key) if isinstance(options, dict) else None
    if not data:                                                          # 깨진 설정은 주석을 뺀 글에서 단서를 찾는다
        written = next(iter(re.findall(rf'"{key}"\s*:\s*"([^"\\]*)"', clean)), None)
    if isinstance(written, str):
        folder = posixpath.normpath(posixpath.join(posixpath.dirname(config), written))
        return folder, [evidence(config, _line_of(clean, max(clean.find(f'"{key}"'), 0)))]
    parents = data.get("extends")
    for parent in reversed(parents if isinstance(parents, list) else [parents]):
        if isinstance(parent, str) and parent.startswith("."):           # 패키지에서 물려받은 설정은 읽지 않는다
            name = posixpath.normpath(posixpath.join(posixpath.dirname(config), parent))
            if found := _tsc_folder(reader, name if name.endswith(".json") else f"{name}.json", key, (*seen, config)):
                return found[0], [evidence(config, _line_of(clean, named.start() if (named := re.search(rf'"extends"\s*:\s*(?:\[[^\]]*?)?{re.escape(json.dumps(parent, ensure_ascii=False))}', clean)) else 0)), *found[1]]
    return None


def _compiled(reader: _Reader, path: str, proof: list) -> dict[str, Any] | None:
    """실행 파일이 TypeScript 빌드 결과면 `entry` 필드를, 아니면 None. 약속은 파일 맨 위에 있다."""
    stem, suffix = posixpath.splitext(path)
    if suffix not in _TS_SOURCES:
        return None
    scripts = _json_object(reader.read("package.json")).get("scripts")
    build = scripts.get("build") if isinstance(scripts, dict) else None
    matched = []                                                          # 처음 맞은 설정에서 멈추지 않는다
    for config in dict.fromkeys([*build_projects(build), "tsconfig.json"]):
        if (found := _tsc_folder(reader, config, "outDir")) and found[0] != "." and path.startswith(found[0] + "/"):
            matched.append((config, *found))
    if not matched:
        return None
    written = [item for _, _, chain in matched for item in chain]
    values = {path: [*proof, *(item for i, item in enumerate(written) if item not in written[:i])]}
    for config, out, _ in matched:
        base, root_dir = posixpath.dirname(config), _tsc_folder(reader, config, "rootDir")
        folders = [root_dir[0]] if root_dir else [posixpath.join(base, "src"), base]
        names = (posixpath.normpath(posixpath.join(folder, stem[len(out) + 1:])) + end for folder in folders for end in _TS_SOURCES[suffix])
        sources = [name for name in dict.fromkeys(names) if reader.read(name) is not None]
        if len(sources) == 1:
            values.setdefault(sources[0], [evidence(sources[0], 1), *(root_dir[1] if root_dir else [])])
    candidates = [{"value": value, "evidence": proofs} for value, proofs in values.items()]
    return field("candidate", candidates=candidates, reason="compiled_output")


def _spring_entry(reader: _Reader, proof: list) -> dict[str, Any]:
    paths, truncated = reader.walk((".java", ".kt"))
    mains = []
    for path in paths:
        text = reader.read(path)
        match = None if text is None else re.search(r"@SpringBootApplication\b", _mask_noise(text))
        if match:
            mains.append((path, _line_of(text, match.start())))
    if truncated:
        return field("unknown", evidence=proof, reason="too_many_files")
    if len(mains) == 1:
        return field("confirmed", mains[0][0], [*proof, evidence(*mains[0])])
    if mains:
        return field("candidate", candidates=[{"value": p, "evidence": [evidence(p, n)]} for p, n in mains], reason="multiple_entries")
    return field("unknown", evidence=proof, reason="module_not_found")


def _entry(reader: _Reader, argv: list[str], proof: list) -> tuple[dict[str, Any], str]:
    """(entry 필드, 코드에서 포트를 읽을 파일 — 직접 실행할 때만)."""
    kind, rest = _command_shape(argv)
    if kind == "module":
        return _module_entry(reader, rest, proof), ""
    if kind == "java":
        return _spring_entry(reader, proof), ""
    if kind == "node":
        path, reason = _node_target(reader, rest)
    elif kind == "python":
        path, reason = (Path(os.path.normpath(rest[0])).as_posix(), "") if reader.read(rest[0]) is not None else (None, "module_not_found")
    else:
        path, reason = None, "unsupported_command"
    if path is None:
        return field("unknown", evidence=proof, reason=reason), ""
    compiled = _compiled(reader, path, proof) if kind == "node" else None
    return compiled or field("confirmed", path, proof), path


# ---- 컨테이너 경로 ----
_PLAIN_COPY_FLAGS = frozenset({"--from", "--chown", "--chmod", "--link", "--checksum"})   # 내용과 자리를 바꾸지 않는 것
_INLINE_FILE = re.compile(r"\d*<<")
_EXPANDED = re.compile(r"""[$"'\\]""")                                     # 변수·따옴표·이스케이프. Docker가 값으로 바꾼다
_INSTALLED_DIRS = frozenset({"node_modules", ".venv", "venv"})            # 다른 단계에서 가져와도 소스 경로를 바꾸지 않는다


def _copy_arguments(value: str) -> tuple[bool, list[str]]:
    """(다른 단계에서 가져오는지, [원본…, 대상])."""
    flags = []
    while value.startswith("--"):
        flag, _, value = value.partition(" ")
        flags.append(flag)
        value = value.lstrip()
    if value.startswith("["):
        try:
            parts = [item for item in json.loads(value) if isinstance(item, str)]
        except (ValueError, RecursionError):
            parts = []
    else:
        parts = value.split()
    if any(flag.partition("=")[0] not in _PLAIN_COPY_FLAGS for flag in flags):   # `--exclude`·`--parents` 등은 무엇이 들어가는지 바꾼다
        parts = []
    return any(flag.startswith("--from=") for flag in flags), parts


def _within(path: str, base: str) -> bool:
    return path == base or path.startswith(base.rstrip("/") + "/")


def _joined(base: str, path: str) -> str:
    """컨테이너 안의 경로. Docker가 바꾸는 글자가 있으면 `..`을 풀지 않는다. 변수 값에도 `..`이 있을 수 있다."""
    whole = posixpath.join(base, path)
    return whole if _EXPANDED.search(whole) else posixpath.normpath(whole)


def _may_touch(target: str, workdir: str) -> bool:
    """`target`에 복사하면 `workdir` 안이 바뀔 수 있는지. 어디인지 모르는 경로는 닿을 수 있다고 본다."""
    return bool(_EXPANDED.search(target + workdir)) or _within(target, workdir) or _within(workdir, target)


def _covers(root: Path, relative: str, target: str) -> bool:
    """복사 원본 `relative`가 저장소의 파일 `target`을 담는지."""
    if relative == ".":
        return True
    if any(mark in relative for mark in "*?["):
        return posixpath.dirname(relative) == posixpath.dirname(target) and fnmatch.fnmatchcase(
            posixpath.basename(target), posixpath.basename(relative))
    return _within(target, relative) if os.path.isdir(root / relative) else target == relative


def _left_out(reader: _Reader, wanted: str) -> bool:
    """`.dockerignore`가 `wanted`(또는 그 상위 폴더)를 빌드에서 뺄 수 있는지. 규칙을 다 풀지 않고 넓게 본다:
    `*`가 `/`를 넘어서 맞는 것으로 치고, 되살리는 `!` 줄은 보지 않는다. 읽지 못하는 제외 파일도 뺀 것으로 친다."""
    parts = posixpath.normpath(wanted).split("/")
    paths = ["/".join(parts[:end]) for end in range(1, len(parts) + 1)]
    for name in (".dockerignore", "Dockerfile.dockerignore"):
        if not os.path.lexists(reader.root / name):
            continue
        text = reader.read(name)
        if text is None:
            return True
        for line in text.splitlines():
            rule = line.strip()
            if not rule or rule.startswith(("#", "!")):
                continue
            if "\\" in rule:
                return True
            rule = posixpath.normpath(rule).lstrip("/")
            forms = {rule, rule.replace("**/", ""), rule.removesuffix("/**")}
            forms |= {form.replace("**/", "") for form in forms}
            if any(fnmatch.fnmatchcase(path, form) for path in paths for form in forms):
                return True
    return False


def _paths_preserved(reader: _Reader, wanted: str) -> bool:
    """마지막 단계의 작업 폴더에서 본 상대 경로가 저장소의 상대 경로와 같고, 파일 `wanted`를 복사해 넣는 줄이 있는지.
    확인하지 못하는 복사가 있거나 넣는 줄이 없으면(파일이 기반 이미지의 것일 수 있다) 거짓. 읽는 규칙에 따라 명령 목록이 둘이면 둘 다 그래야 한다."""
    text = reader.read("Dockerfile")
    return text is None or all(_copied_in_place(reader, instructions, wanted) for instructions in dockerfile_readings(text))


def _copied_in_place(reader: _Reader, instructions: list[tuple[str, str, int, int]], wanted: str) -> bool:
    workdir, copies = "/__base__", []
    for name, value, *_ in instructions:
        if name == "FROM":
            workdir, copies = "/__base__", []
        elif name == "WORKDIR":
            workdir = _joined(workdir, value.strip("\"'"))
        elif name in ("COPY", "ADD"):
            staged, parts = _copy_arguments(value)
            if len(parts) < 2:
                return False
            target = _joined(workdir, parts[-1])
            directory = parts[-1].endswith("/") or parts[-1] == "."
            copies += [(staged, source, target, directory) for source in parts[:-1]]
    covered = False
    for staged, source, target, directory in copies:
        if not _may_touch(target, workdir):
            continue                                                    # 작업 폴더와 상관없는 곳으로 가는 복사
        if _INLINE_FILE.match(source):                                  # `COPY <<이름`은 저장소에 없는 파일을 만든다. 실행할 파일을 덮을 수 있다
            return False
        if staged:
            if not _EXPANDED.search(target) and posixpath.basename(target) in _INSTALLED_DIRS:
                continue
            return False
        relative = posixpath.normpath(source.lstrip("/") or ".")
        if relative == ".." or relative.startswith("../") or "://" in source or "$" in source + target:
            return False
        def at(part: str) -> str:
            return posixpath.normpath(posixpath.join(workdir, part or "."))
        if relative == ".":
            expected = [workdir]
        elif any(mark in relative for mark in "*?["):
            expected = [at(posixpath.dirname(relative))]
        elif os.path.isdir(reader.root / relative):
            expected = [at(relative)]
        else:
            expected = [at(posixpath.dirname(relative))] if directory else [at(relative)]
        if target not in expected:
            return False
        covered = covered or bool(wanted) and _covers(reader.root, relative, posixpath.normpath(wanted))
    return covered and not _left_out(reader, wanted)


def _unverified(item: dict[str, Any]) -> dict[str, Any]:
    if item["reason"] == "compiled_output":                              # 후보는 두고, 실행하는 파일도 확인하지 못했음을 알린다
        return {**item, "reason": "container_path_unverified"}
    if item["status"] != "confirmed":
        return item
    return field("candidate", candidates=[{"value": item["value"], "evidence": item["evidence"]}], reason="container_path_unverified")


# ---- 포트 ----
def _number(value: str | int, kind: str, proof: list) -> Finding:
    text = str(value).strip()
    if text.isdigit() and 0 < int(text) <= 65535:
        return kind, int(text), proof
    return "dynamic", None, proof


def _argument_ports(argv: list[str], proof: list) -> list[Finding]:
    program = program_argv(argv)
    gunicorn = any(token.rsplit("/", 1)[-1] == "gunicorn" for token in program[:3])
    found: list[Finding] = []
    for index, token in enumerate(program):
        name, separator, value = token.partition("=")
        if name in ("--port", "--server.port", "-Dserver.port"):
            if not separator:
                value = program[index + 1] if index + 1 < len(program) else ""
            found.append(_number(value, "literal", proof))
        elif gunicorn and (name in ("-b", "--bind") or token.startswith("-b") and not token.startswith("--")):
            address = value if separator else token[2:] if name not in ("-b", "--bind") else program[index + 1] if index + 1 < len(program) else ""
            if ":" in address and not address.startswith(("unix:", "fd:")):
                found.append(_number(address.rsplit(":", 1)[1], "literal", proof))
    return found


def _js_value(expression: str, original: str, proof: list) -> Finding:
    """masked 식(`expression`)과 같은 자리의 원문(`original`)으로 숫자를 분류한다."""
    if expression.isdigit():
        return _number(expression, "literal", proof)
    if "process.env" in expression:
        default = re.search(r"process\.env(?:\.\w+|\[[^\]]*\])\s*(?:\)\s*)?(?:\|\||\?\?)\s*[\"']?(\d+)", original)
        return _number(default.group(1), "default", proof) if default else ("env", None, proof)
    return "dynamic", None, proof


def _destructured(code: str, word: str) -> bool:
    """`({port} = c)`·`[port] = a`·`for ({port} of x)`처럼 묶음 모양의 왼쪽에 이름이 있는지. `a[port] =`(원소 쓰기)는 아니다."""
    for close in re.finditer(r"[}\]]\s*(?:=(?![=>])|(?:of|in)(?![\w$]))", code):
        depth, start = 0, close.start()
        while start >= 0:
            depth += {"}": 1, "]": 1, "{": -1, "[": -1}.get(code[start], 0)
            if depth == 0:
                break
            start -= 1
        if start < 0 or (code[start] == "[" and start and (code[start - 1].isalnum() or code[start - 1] in "_$)]")):
            continue
        if re.search(word, code[start:close.start() + 1]):
            return True
    return False


def _js_declaration(code: str, name: str, used_at: int) -> re.Match | None:
    """`name`이 파일에서 선언 한 번으로만 묶이고 그 선언이 쓰는 자리에서 보일 때만 그 선언. 애매하면 None."""
    escaped = re.escape(name)
    word = rf"(?<![\w$.]){escaped}(?![\w$])"
    declarations = list(re.finditer(rf"\b(?:const|let|var)\s+{escaped}(?![\w$])\s*=(?![=>])\s*([^;\n]+)", code))
    writes = re.findall(rf"{word}\s*(?:\*\*|<<|>>>?|&&|\|\||\?\?|[-+*/%&|^])?=(?![=>])", code)
    other_bindings = (
        rf"(?:\+\+|--)\s*{word}", rf"{word}\s*(?:\+\+|--)", rf"{word}\s*=>", rf"\([^()]*{word}[^()]*\)\s*=>",
        rf"\bfunction\b[^(]*\([^)]*{word}", rf"\bfor\s*\([^)]*{word}\s+(?:of|in)\b", rf"\bimport\s+{word}",
        rf"\b(?:const|let|var|import)\s*[\{{\[][^=;]*{word}", rf"\b(?:const|let|var)\b[^=;\n]*,\s*{word}",
    )
    if len(declarations) != 1 or len(writes) != 1 or _destructured(code, word) or any(re.search(pattern, code) for pattern in other_bindings):
        return None
    for call in re.finditer(rf"(?<![\w$])([A-Za-z_$][\w$]*)\s*\(([^()]*{word}[^()]*)\)\s*\{{", code):   # 메서드·catch의 매개변수
        if call.group(1) not in ("if", "while", "switch", "for"):
            return None
    declared, depth = declarations[0], 0
    if declared.start() > used_at:
        return None
    for character in code[declared.start():used_at]:
        depth += {"{": 1, "}": -1}.get(character, 0)
        if depth < 0:                                   # 선언이 있던 블록이 쓰기 전에 끝났다
            return None
    return declared


def _js_ports(text: str, path: str) -> list[Finding]:
    code, found = _mask_noise(text), []
    for call in re.finditer(r"\.listen\s*\(", code):
        depth, end = 0, call.end()
        while end < len(code) and not (depth == 0 and code[end] in ",)"):
            depth += {"(": 1, "[": 1, "{": 1, ")": -1, "]": -1, "}": -1}.get(code[end], 0)
            end += 1
        start = call.end() + len(code[call.end():end]) - len(code[call.end():end].lstrip())
        expression = code[start:end].strip()
        if not expression or "=>" in expression or expression.startswith(("function", "(")):
            continue
        member = re.search(r"\bport\s*:\s*([^,}\n]+)", expression) if expression.startswith("{") else None
        if expression.startswith("{"):
            if member is None:
                continue
            start += member.start(1)
            expression = member.group(1).strip()
        line = _line_of(text, start)
        if re.fullmatch(r"[A-Za-z_$][\w$]*", expression):
            declared = _js_declaration(code, expression, call.start())
            if declared:
                start, line = declared.start(1), _line_of(text, declared.start(1))
                expression = declared.group(1).strip()
        found.append(_js_value(expression, text[start:start + len(expression)], [evidence(path, line)]))
    return found


def _is_environment(node: ast.expr) -> tuple[bool, ast.expr | None]:
    """(환경변수 읽기인지, 기본값 식)."""
    if isinstance(node, ast.Subscript):
        return ast.unparse(node.value) in ("os.environ", "environ"), None
    if isinstance(node, ast.Call) and ast.unparse(node.func) in ("os.getenv", "getenv", "os.environ.get", "environ.get"):
        return True, node.args[1] if len(node.args) > 1 else None
    return False, None


def _python_value(node: ast.expr, assigned: dict[str, ast.expr], proof: list, depth: int = 0) -> Finding:
    if isinstance(node, ast.Call) and ast.unparse(node.func) == "int" and node.args:
        return _python_value(node.args[0], assigned, proof, depth)
    if isinstance(node, ast.Constant) and type(node.value) in (int, str):
        return _number(node.value, "literal", proof)
    environment, default = _is_environment(node)
    if not environment and isinstance(node, ast.BoolOp) and isinstance(node.op, ast.Or):
        environment, default = _is_environment(node.values[0])[0], node.values[-1]
    if environment:
        if isinstance(default, ast.Constant) and type(default.value) in (int, str):
            return _number(default.value, "default", proof)
        return "env", None, proof
    if isinstance(node, ast.Name) and depth == 0 and node.id in assigned:
        return _python_value(assigned[node.id], assigned, proof, 1)
    return "dynamic", None, proof


def _python_scopes(tree: ast.AST) -> dict[ast.AST, ast.AST | None]:
    """노드마다 가장 가까운 함수·클래스(없으면 None = 모듈)."""
    scopes: dict[ast.AST, ast.AST | None] = {}
    pending: list[tuple[ast.AST, ast.AST | None]] = [(tree, None)]
    while pending:
        node, scope = pending.pop()
        scopes[node] = scope
        inner = node if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)) else scope
        pending += [(child, inner) for child in ast.iter_child_nodes(node)]
    return scopes


def _bound_names(node: ast.AST) -> list[str]:
    if isinstance(node, ast.Name):
        return [] if isinstance(node.ctx, ast.Load) else [node.id]
    if isinstance(node, ast.arg):
        return [node.arg]
    if isinstance(node, ast.alias):
        return [(node.asname or node.name).split(".")[0]]
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.ExceptHandler, ast.MatchAs, ast.MatchStar)):
        return [node.name] if node.name else []
    if isinstance(node, (ast.Global, ast.Nonlocal)):
        return list(node.names)
    return []


def _single_assignments(tree: ast.AST, scopes: dict[ast.AST, ast.AST | None]) -> dict[str, tuple[ast.expr, ast.AST | None]]:
    """파일 전체에서 단순 대입 한 번으로만 묶이는 이름 → (값 식, 그 대입의 범위)."""
    counts: dict[str, int] = {}
    for node in scopes:
        for name in _bound_names(node):
            counts[name] = counts.get(name, 0) + 1
    if "*" in counts:                                   # `from x import *`는 무엇을 묶는지 모른다
        return {}
    return {target.id: (node.value, scopes[node]) for node in scopes if isinstance(node, ast.Assign)
            for target in node.targets if isinstance(target, ast.Name) and counts[target.id] == 1}


def _python_ports(text: str, path: str) -> list[Finding]:
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError, RecursionError):
        return []
    scopes = _python_scopes(tree)
    single = _single_assignments(tree, scopes)
    found = []
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "run"):
            continue
        owner = ast.unparse(node.func.value)
        value = next((k.value for k in node.keywords if k.arg == "port"), None)
        if value is not None and (owner == "uvicorn" or owner.endswith("app")):
            visible = {name: bound for name, (bound, scope) in single.items() if scope is None or scope is scopes[node]}
            found.append(_python_value(value, visible, [evidence(path, value.lineno)]))
    return found


def _setting_value(raw: str, proof: list) -> Finding:
    value = raw.strip().strip("\"'")
    placeholder = re.fullmatch(r"\$\{[^:}]+(?::(.*))?\}", value)
    if placeholder:
        return _number(placeholder.group(1), "default", proof) if placeholder.group(1) else ("env", None, proof)
    return _number(value, "literal", proof) if value != "0" else ("dynamic", None, proof)


def _file_ports(text: str, path: str) -> list[Finding]:
    found, server_indent = [], None
    yaml = path.endswith((".yml", ".yaml"))
    for number, line in enumerate(text.split("\n"), 1):
        stripped = line.strip()
        if not stripped or stripped.startswith(("#", "!")):
            continue
        flat = re.match(r"server\.port\s*[=:]\s*(.+?)(?:\s+#.*)?$" if yaml else r"server\.port\s*[=:]?\s*(.+)$", stripped)
        indent = len(line) - len(line.lstrip(" "))
        if flat:
            found.append(_setting_value(flat.group(1), [evidence(path, number)]))
        elif yaml and indent == 0:
            server_indent = -1 if re.match(r"server\s*:\s*(#.*)?$", stripped) else None
        elif yaml and server_indent is not None:
            server_indent = indent if server_indent < 0 else server_indent
            child = re.match(r"port\s*:\s*(.+?)(?:\s+#.*)?$", stripped)
            if child and indent == server_indent:
                found.append(_setting_value(child.group(1), [evidence(path, number)]))
    return found


def _spring_configs(reader: _Reader) -> list[str]:
    paths, _ = reader.walk((".properties", ".yml", ".yaml"))
    return [p for p in paths if Path(p).name.startswith("application") and Path(p).parent.name in ("resources", "config", "")]


def _spring_override(reader: _Reader, argv: list[str]) -> bool:
    """설정 파일의 포트를 다른 곳이 덮을 수 있는 신호. 무엇이 이기는지 풀지 않고 신호가 있으면 참."""
    if any(re.search(r"spring\.(config|application\.json)", token, re.I) for token in argv):
        return True
    for name, value, *_ in itertools.chain.from_iterable(dockerfile_readings(reader.read("Dockerfile") or "")):
        if name in ("ENV", "ARG") and (re.search(r"\bSERVER_PORT\b|\bSPRING_", value)
                                       or re.search(r"(?:-D|--)(?:server|spring)\.", value)):
            return True
    for path in _spring_configs(reader):
        text = reader.read(path) or ""
        if re.search(r"spring\.(profiles\.(active|include|group)|config\.)|^[#!]---", text, re.M):
            return True
        if path.endswith((".yml", ".yaml")) and (re.search(r"^\s*(profiles|config|on-profile)\s*:", text, re.M)
                                                 or re.search(r"\S[\s\S]*^---", text, re.M)):
            return True
    return False


def _spring_ports(reader: _Reader, argv: list[str]) -> list[Finding]:
    configs = _spring_configs(reader)
    profiles = [name.strip() for token in argv for match in [_PROFILE_OPTION.fullmatch(token)] if match for name in match.group(1).split(",")]
    for names in ([f"application-{p}" for p in profiles], ["application"]):
        found = [item for p in configs if Path(p).stem in names for text in [reader.read(p)] if text is not None for item in _file_ports(text, p)]
        if found:
            return found
    return []


def _port(reader: _Reader, argv: list[str], proof: list, source: str, remapped: bool) -> dict[str, Any]:
    arguments = _argument_ports(argv, proof)
    overridable = False
    code: list[Finding] = []
    if source:
        text = reader.read(source) or ""
        code = _python_ports(text, source) if source.endswith(".py") else _js_ports(text, source)
    if arguments:
        given = {value for _, value, _ in arguments}
        found = arguments + [item for item in code if item[0] == "literal" and item[1] not in given]   # 코드 숫자가 다르면 확정하지 않는다
    elif code:
        found = code
    else:
        found = _spring_ports(reader, argv) if _command_shape(argv)[0] == "java" else []
        overridable = bool(found) and _spring_override(reader, argv)
    if not found:
        docker = reader.read("Dockerfile") or ""
        exposed = re.search(r"^\s*EXPOSE\s+\S", docker, re.M | re.I)
        return field("unknown", reason="expose_only" if exposed else "port_not_declared")

    values = list(dict.fromkeys(value for _, value, _ in found if value is not None))
    all_evidence = list({(e["path"], e["line_start"]): e for _, _, items in found for e in items}.values())
    if not values:
        kinds = {kind for kind, _, _ in found}
        return field("unknown", evidence=all_evidence, reason="env_dynamic" if "env" in kinds else "dynamic_value")
    literal = len(values) == 1 and all(kind == "literal" for kind, _, _ in found)
    if literal and not overridable:
        result = field("confirmed", values[0], all_evidence)
        return _unverified(result) if remapped and not arguments else result      # 명령 인자의 포트는 경로와 무관하다
    reason = ("override_possible" if literal else
              "env_default" if len(values) == 1 and {kind for kind, _, _ in found} == {"default"} else "conflicting_values")
    return field("candidate", candidates=[{"value": v, "evidence": [e for _, value, items in found if value == v for e in items]}
                                          for v in values], reason=reason)


def _merge(results: list[dict[str, Any]], settled: bool) -> dict[str, Any]:
    """시작 후보마다 낸 결과를 합친다. `settled`가 거짓이면(확정하지 못한 명령이 더 있음) 확정하지 않는다."""
    confirmed = [r for r in results if r["status"] == "confirmed"]
    proof = list({(e["path"], e["line_start"]): e for r in confirmed for e in r["evidence"]}.values())
    values = list(dict.fromkeys(r["value"] for r in confirmed))
    if settled and len(confirmed) == len(results) and len(values) == 1:
        return field("confirmed", values[0], proof)
    candidates = [{"value": v, "evidence": [e for r in confirmed if r["value"] == v for e in r["evidence"]]} for v in values]
    candidates += [c for r in results for c in r["candidates"] if c["value"] not in values]
    if candidates:
        return field("candidate", candidates=candidates, reason="execution_condition_not_selected")
    return field("unknown", reason=results[0]["reason"] if results else "no_start_command")


def _response(entry: dict[str, Any], port: dict[str, Any], errors: list[dict[str, Any]]) -> dict[str, Any]:
    return {"run_status": "partial_failure" if errors else "success", "fields": {"entry": entry, "port": port}, "errors": errors}


def analyze_entry_port(service_root: str | Path, start_field: dict[str, Any]) -> dict[str, Any]:
    """시작 명령 필드로 진입점과 포트를 판정한다."""
    errors: list[dict[str, Any]] = []
    root = Path(service_root)
    if not root.is_dir() or is_link_or_reparse_point(root.lstat()):
        return {"run_status": "failure", "fields": {}, "errors": [{"code": "invalid_root", "path": None}]}
    reader = _Reader(root.resolve(), errors)

    if start_field["status"] == "confirmed":
        commands, settled = [(start_field["value"]["argv"], start_field["evidence"])], True
    else:
        commands = [(c["argv"], c.get("evidence", [])) for c in start_field["candidates"] if "argv" in c]
        settled = start_field["reason"] == "execution_condition_not_selected"
    if not commands:
        unknown = field("unknown", reason="no_start_command")
        return _response(unknown, dict(unknown), errors)

    conditions = ([start_field["value"].get("condition")] if start_field["status"] == "confirmed"
                  else [c.get("condition") for c in start_field["candidates"] if "argv" in c])
    entries, ports = [], []
    for (argv, proof), condition in zip(commands, conditions):
        entry, source = _entry(reader, argv, list(proof))
        in_container = condition == "docker" or any(item["path"].endswith("Dockerfile") for item in proof)
        wanted = source or (entry["evidence"][-1]["path"] if entry["status"] == "confirmed" else "")   # 모듈 진입점은 마지막 근거가 그 파일이다
        remapped = in_container and _command_shape(argv)[0] != "java" and not _paths_preserved(reader, wanted)   # Spring 진입점은 경로로 찾지 않는다
        entries.append(_unverified(entry) if remapped else entry)
        ports.append(_port(reader, argv, list(proof), source, remapped))
    if len(commands) == 1 and settled:
        return _response(entries[0], ports[0], errors)
    return _response(_merge(entries, settled), _merge(ports, settled), errors)
