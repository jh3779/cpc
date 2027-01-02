"""② 진입점·내부 포트 판정(#417 PoC). 저장소 파일만 읽고 실행하지 않는다.

analyze_entry_port(service_root, start_field) -> {"run_status", "fields": {"entry", "port"}, "errors": [{"code", "path"}]}
`errors`가 있으면 run_status는 partial_failure, 서비스 루트가 잘못되면 failure이고 fields는 비어 있다.

④가 판정한 시작 명령을 입력으로 받는다.
- 진입점: Python ASGI·WSGI는 `모듈:객체`, Node·Python 스크립트·Spring Boot는 파일 경로. 파일이 루트 안에 있어야 확정한다.
- 포트 우선순위: ① 명령 인자 ② 직접 실행하는 파일의 코드(node·python) ③ Spring 설정 파일(java).
  `node server.js --port 4000`처럼 프로그램에 넘긴 인자는 포트까지 이어지는지 확인하지 않으므로 후보로만 두고, 코드가 숫자나 환경변수만으로 포트를 정하면 쓰지 않는다.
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
_C_NOISE = re.compile(r'//[^\n]*|/\*.*?\*/|"(?:\\.|[^"\\\n])*"|\'(?:\\.|[^\'\\\n])*\'|`(?:\\.|[^`\\])*`', re.S)
_PROFILE_OPTION = re.compile(r"(?:--|-D)spring\.profiles\.(?:active|include)=(.+)")
_ONLY_ENVIRONMENT = re.compile(r"""(?:(?:Number|parseInt)\(\s*|\+)?process\.env(?:\.\w+|\[\s*["'`]\w+["'`]\s*\])\s*(?:(?:,\s*10\s*)?\))?(?:\s*(?:\|\||\?\?)\s*(?:\d+|"\d+"|'\d+'))?\s*(?:,\s*10\s*)?\)?""")
_JS_GOES_ON = re.compile(r"\s*(?:\+(?!\+)|-(?!-)|!=|[|&?:.*/%<>=^(\[]|(?:in|instanceof)\b)")          # 다음 줄이 이것으로 시작하면 앞 줄에 이어진다. `++n`은 새 문장이다
_JS_NOT_DONE = re.compile(r"(?:(?<!\+)\+|(?<!-)-|[|&?:.*/%<>=!~^(,]|\b(?:typeof|new|await|void|in|instanceof))\s*$")   # 앞 줄이 이것으로 끝나도 이어진다
_JS_DEFAULT = re.compile(r"""process\.env(?:\.\w+|\[[^\]]*\])\s*(?:(?:,\s*10\s*)?\)\s*)?(?:\|\||\?\?)\s*(?:(\d+)|"(\d+)"|'(\d+)')(?=[\s,)]|$)""")
_JS_CALCULATES = re.compile(r"[-*/%?:<>=&!^~|,]|[\w$)\]\"'`]\s*\+")              # 기본값의 앞에 있으면 그 숫자가 그대로 포트가 되지 않는다
_JS_CONDITION = re.compile(r"(?<!\?)\?(?![?.])")                              # `a ? b : c`의 물음표. `??`와 `?.`은 아니다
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


def _mask_quoted(text: str) -> str:
    """`_mask_noise`와 같지만 따옴표는 남긴다. 그래야 문자열로 끝난 식을 덜 끝난 것으로 읽지 않는다."""
    return _C_NOISE.sub(lambda match: re.sub(r"[^\n]", " ", match.group(0)) if match.group(0).startswith("/") else match.group(0)[0] + re.sub(r"[^\n]", " ", match.group(0)[1:-1]) + match.group(0)[-1], text)


def _without_comments(text: str) -> str:
    """C 계열 주석만 같은 길이의 공백으로 바꾼다. 문자열은 그대로 둔다."""
    return _C_NOISE.sub(lambda match: re.sub(r"[^\n]", " ", match.group(0)) if match.group(0).startswith("/") else match.group(0), text)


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
def _definition(text: str, name: str) -> ast.stmt | None:
    """모듈 최상위(조건·예외 블록 포함)에서 `name`을 만들거나 가져오는 문장."""
    pending = list(ast.parse(text).body)
    while pending:
        node = pending.pop(0)
        if isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            if any(isinstance(t, ast.Name) and t.id == name for t in targets):
                return node
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == name:
            return node
        elif isinstance(node, ast.ImportFrom) and any((a.asname or a.name) == name for a in node.names):
            return node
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
            defined = _definition(text, name)
        except (SyntaxError, ValueError, RecursionError):
            return field("unknown", evidence=proof, reason="parse_error")
        if defined is None:
            return field("unknown", evidence=proof, reason="app_not_found")
        path = Path(os.path.normpath(relative)).as_posix()
        return field("confirmed", f"{module}:{name}", [*proof, evidence(path, defined.lineno)])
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
    return field("confirmed", path, proof), path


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


def _js_default_stays(rest: str) -> bool:
    """기본값 뒤에 남은 식(`rest`)이 그 숫자를 바꾸지 않는지. 숫자가 이미 있으면 뒤의 `|| 다른 값`은 쓰이지 않는다."""
    while True:
        rest = re.sub(r"^[\s)]*(?:,\s*10\s*(?=\)))?[\s)]*", "", rest)
        if not rest.startswith(("||", "??")):
            return not rest
        depth, at = 0, 2
        while at < len(rest) and not (depth == 0 and rest[at] in "),"):        # 다른 값 하나가 끝나는 자리까지
            if depth == 0 and _JS_CONDITION.match(rest, at):
                return False                                                   # `조건 ? 값 : 값`의 조건이었다
            depth += {"(": 1, "[": 1, "{": 1, ")": -1, "]": -1, "}": -1}.get(rest[at], 0)
            at += 1
        rest = rest[at:]


def _js_value(expression: str, original: str, proof: list) -> Finding:
    """masked 식(`expression`)과 같은 자리의 원문(`original`)으로 숫자를 분류한다."""
    if expression.isdigit():
        return _number(expression, "literal", proof)
    if "process.env" in expression:
        default = _JS_DEFAULT.search(original)
        if default and not _JS_CALCULATES.search(re.sub(r"\|\||\?\?", "", expression[:default.start()])) and _js_default_stays(expression[default.end():]):
            return _number(default.group(1) or default.group(2) or default.group(3), "default", proof)
        return "env", None, proof                           # 계산이 섞였으면 그 안의 숫자를 기본값으로 내지 않는다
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


def _js_value_end(code: str, start: int) -> int:
    """선언한 값의 식이 끝나는 자리. 괄호 안이거나 앞뒤에 연산자가 있으면 다음 줄까지 이어진다."""
    depth = 0
    for at in range(start, len(code)):
        character = code[at]
        depth += {"(": 1, "[": 1, "{": 1, ")": -1, "]": -1, "}": -1}.get(character, 0)
        if depth < 0 or depth == 0 and character in ";,":
            return at
        if character == "\n" and depth == 0 and not _JS_NOT_DONE.search(code[start:at]) and not _JS_GOES_ON.match(code, at):
            return at
    return len(code)


def _js_ports(text: str, path: str) -> list[Finding]:
    return [_js_value(expression, original, [evidence(path, line)]) for expression, original, line in _js_sites(text)]


def _js_sites(text: str) -> list[tuple[str, str, int]]:
    """`.listen(…)`에 준 포트 식의 (주석과 문자열의 내용을 가린 식, 주석만 가린 식, 줄)."""
    code, plain, found = _mask_quoted(text), _without_comments(text), []
    for call in re.finditer(r"\.listen\s*\(", code):
        depth, end = 0, call.end()
        while end < len(code) and not (depth == 0 and code[end] in ",)"):
            depth += {"(": 1, "[": 1, "{": 1, ")": -1, "]": -1, "}": -1}.get(code[end], 0)
            end += 1
        start = call.end() + len(code[call.end():end]) - len(code[call.end():end].lstrip())
        expression = code[start:end].strip()
        if not expression.strip("\"'` ") or "=>" in expression or expression.startswith(("function", "(")):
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
                expression = code[start:_js_value_end(code, start)].strip()
        found.append((expression, plain[start:start + len(expression)], line))
    return found


def _given(call: ast.Call, position: int, name: str) -> ast.expr | None:
    """함수에 넘긴 값. 순서로 적었든 이름(`name=`)으로 적었든 같다."""
    if len(call.args) > position:
        return call.args[position]
    return next((given.value for given in call.keywords if given.arg == name), None)


def _is_environment(node: ast.expr) -> tuple[bool, ast.expr | None]:
    """(환경변수 읽기인지, 기본값 식)."""
    if isinstance(node, ast.Subscript):
        return ast.unparse(node.value) in ("os.environ", "environ"), None
    if isinstance(node, ast.Call) and ast.unparse(node.func) in ("os.getenv", "getenv", "os.environ.get", "environ.get"):
        return True, _given(node, 1, "default")
    return False, None


def _inside_int(node: ast.expr) -> ast.expr:
    return node.args[0] if isinstance(node, ast.Call) and ast.unparse(node.func) == "int" and node.args else node


def _first_or_later(first: ast.expr, later: ast.expr) -> tuple[bool, ast.expr | None]:
    """`first or later`에서 (환경변수 읽기인지, 환경변수가 없을 때 쓰는 값)."""
    read = _inside_int(first)
    environment, default = _is_environment(read)
    if isinstance(read, ast.Subscript) or read is not first and default is None:
        return environment, None                                   # 환경변수가 없으면 오류가 나서 뒤의 값까지 가지 않는다
    used = isinstance(default, ast.Constant) and bool(default.value) and (read is first or str(default.value).strip("0 ") != "")
    return environment, default if used else later                 # 앞의 기본값이 비었거나 0이면 뒤의 값을 쓴다


def _python_value(node: ast.expr, assigned: dict[str, ast.expr], proof: list, depth: int = 0) -> Finding:
    if isinstance(node, ast.Call) and ast.unparse(node.func) == "int" and node.args:
        return _python_value(node.args[0], assigned, proof, depth)
    if isinstance(node, ast.Constant) and type(node.value) in (int, str):
        return _number(node.value, "literal", proof)
    environment, default = _is_environment(node)
    if not environment and isinstance(node, ast.BoolOp) and isinstance(node.op, ast.Or):
        environment, default = _first_or_later(node.values[0], node.values[-1])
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
    return [_python_value(value, visible, [evidence(path, value.lineno)]) for value, visible in _python_sites(text)]


def _python_sites(text: str) -> list[tuple[ast.expr, dict[str, ast.expr]]]:
    """`uvicorn.run(…)`·`app.run(…)`에 준 `port` 식과, 그 자리에서 보이는 한 번만 대입한 이름들."""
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
            found.append((value, visible))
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


def _ignores_arguments(text: str, source: str) -> bool:
    """포트를 정하는 식이 모두 숫자이거나 환경변수(와 그 기본값)뿐인지. 다른 것이 섞인 식은 명령의 인자를 쓸 수 있다."""
    if source.endswith(".py"):
        return all(_only_environment(value, visible) for value, visible in _python_sites(text))
    return all(expression.isdigit() or _ONLY_ENVIRONMENT.fullmatch(original.strip()) is not None for expression, original, _ in _js_sites(text))


def _only_environment(node: ast.expr, assigned: dict[str, ast.expr], depth: int = 0) -> bool:
    """숫자·문자열, 환경변수 읽기와 그것들을 잇는 `or`·`int()`만으로 된 식인지. 모르는 것이 하나라도 있으면 거짓이다."""
    if isinstance(node, ast.Name):
        return depth == 0 and node.id in assigned and _only_environment(assigned[node.id], assigned, 1)
    if isinstance(node, ast.BoolOp):
        parts = node.values
    elif isinstance(node, ast.Call) and (ast.unparse(node.func) == "int" or _is_environment(node)[0]):
        parts = [*node.args, *(given.value for given in node.keywords)]
    elif isinstance(node, ast.Subscript) and _is_environment(node)[0]:
        parts = [node.slice]
    else:
        return isinstance(node, ast.Constant)
    return all(_only_environment(part, assigned, depth) for part in parts)


def _port(reader: _Reader, argv: list[str], proof: list, source: str, remapped: bool) -> dict[str, Any]:
    arguments = _argument_ports(argv, proof)
    overridable = False
    code: list[Finding] = []
    if source:
        text = reader.read(source) or ""
        code = _python_ports(text, source) if source.endswith(".py") else _js_ports(text, source)
    if source and arguments and code and _ignores_arguments(text, source):
        arguments = []                                      # 프로그램에 넘긴 인자인데, 코드는 다른 것으로 포트를 정한다
    passed = bool(source and arguments)                     # 프로그램이 그 인자를 포트로 쓰는지는 확인하지 않는다
    found = arguments + code
    if not found:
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
    if literal and not overridable and not passed:
        result = field("confirmed", values[0], all_evidence)
        return _unverified(result) if remapped and not arguments else result      # 명령 인자의 포트는 경로와 무관하다
    reason = ("dynamic_value" if passed else "override_possible" if literal else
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
    candidates = [{"value": v, "evidence": [e for r in confirmed if r["value"] == v for e in r["evidence"]]
                   + [e for r in results for c in r["candidates"] if c["value"] == v for e in c["evidence"]]} for v in values]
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


# ---- 분석 결과 형식(`analysis_execution`)이 쓰는 것. 위의 판정은 바꾸지 않는다. ----
command_shape = _command_shape
mask_noise = _mask_noise
_JS_ENVIRONMENT = re.compile(r"""process\.env(?:\.(\w+)|\[\s*["'`](\w+)["'`]\s*\])""")
_PLACEHOLDER = re.compile(r"[=:]\s*[\"']?\$\{([^:}]+)(?::.*)?\}")


def makes_server(text: str, name: str) -> bool:
    """`name`을 정하는 문장이 서버를 직접 만드는지(`app = FastAPI()`). 가져온 것, 함수, 다른 함수가 돌려준 것(`create_app()`)은 아니다."""
    try:
        node = _definition(text, name)
    except (SyntaxError, ValueError, RecursionError):
        return False
    made = node.value if isinstance(node, (ast.Assign, ast.AnnAssign)) else None
    return isinstance(made, ast.Call) and ast.unparse(made.func).rpartition(".")[2][:1].isupper()          # 클래스 이름은 대문자로 시작한다


def may_be_left_out(root: Path, path: str, errors: list[dict[str, Any]]) -> bool:
    """`.dockerignore`가 `path`를 이미지에서 뺄 수 있는지."""
    return _left_out(_Reader(root, errors), path)


def port_sources(text: str, path: str, line: int, number: int | None = None) -> list[tuple[str | None, int] | None]:
    """포트의 근거 줄(`line`)에서 포트를 정하는 것들. 환경변수면 (그 이름, 환경변수를 읽는 줄)이고 이름을 모르면 이름이 None이다. 직접 적은 숫자면 통째로 None이다.

    한 줄에 포트가 여러 개일 수 있어, `number`를 주면 그 숫자를 낸 식만 본다."""
    found: list[tuple[str | None, int] | None] = []
    if path.endswith((".properties", ".yml", ".yaml")):
        setting = _PLACEHOLDER.search(text.split("\n")[line - 1])
        found = [(setting.group(1).strip(), line) if setting else None]
    elif path.endswith(".py"):
        for value, visible in _python_sites(text):
            if value.lineno == line and number in (None, _python_value(value, visible, [])[1]):
                read = _environment_read(value, visible)
                name = _given(read, 0, "key") if isinstance(read, ast.Call) else read.slice if read is not None else None
                found.append(None if read is None else (name.value if isinstance(name, ast.Constant) and isinstance(name.value, str) else None, read.lineno))
    else:
        for expression, original, at in _js_sites(text):
            if at == line and number in (None, _js_value(expression, original, [])[1]):
                named = _JS_ENVIRONMENT.search(original)
                found.append(((named.group(1) or named.group(2)) if named else None, line) if "process.env" in expression else None)
    return list(dict.fromkeys(found)) or [None]


def _environment_read(node: ast.expr, assigned: dict[str, ast.expr], depth: int = 0) -> ast.Call | ast.Subscript | None:
    """`_python_value`와 같은 순서로 풀어, 환경변수를 읽는 식을 찾는다."""
    if isinstance(node, ast.Call) and ast.unparse(node.func) == "int" and node.args:
        return _environment_read(node.args[0], assigned, depth)
    if isinstance(node, ast.BoolOp) and isinstance(node.op, ast.Or):
        node = _inside_int(node.values[0])
    if _is_environment(node)[0] and (isinstance(node, ast.Subscript) or _given(node, 0, "key")):
        return node
    return _environment_read(assigned[node.id], assigned, 1) if isinstance(node, ast.Name) and depth == 0 and node.id in assigned else None
