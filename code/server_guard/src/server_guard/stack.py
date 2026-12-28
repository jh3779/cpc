"""① 서버 여부·언어·버전·프레임워크 판정(#417 PoC). 저장소 파일만 읽고 실행하지 않는다.

analyze_stack(project_root) -> {"run_status", "fields": {"is_server", "language", "version", "framework"}, "errors": [{"code", "path"}]}
`errors`가 있으면 run_status는 partial_failure, 서비스 루트가 잘못되면 failure이고 fields는 비어 있다. `run_arm0(..., inspect_stack=analyze_stack)`에 끼운다.

- 언어: 시작 명령의 프로그램과 루트의 선언 파일로 정한다. 다른 런타임의 신호가 섞이면 네 필드를 모두 확정하지 않는다(`mixed_runtimes`).
  `tsconfig.json`이 있으면 javascript·typescript 후보다(`tsconfig_present`). 소스 파일이 없으면 확정하지 않는다.
- 서버 여부: 시작하는 방법이 **모두** 서버를 띄우는 명령(`uvicorn`·`flask run`)이거나, 가리키는 파일에 서버를 띄우는 코드가 있어야 확정한다.
  `node dist/index.js`처럼 빌드 결과를 실행하면 원본으로 보이는 파일을 근거로 단 후보다. 웹 프레임워크를 가져오기만 하거나 의존성만 있으면 후보다. 서버가 아니라고 확정하지는 않는다.
  컨테이너의 그 자리에 다른 파일이 복사될 수 있거나, 명령 앞의 `이름=값`이나 Node가 먼저 읽는 파일(`-r`·`--env-file`)이 있어도 후보다.
- 프레임워크: 진입 파일이 가져오는 것, 없으면 실행 의존성 하나. 개발 의존성만 있거나 둘 이상이면 후보다.
- 버전: 저장소가 선언한 값을 적힌 대로 낸다. 고정한 값과 그것을 받는 범위가 함께 있으면 고정한 값이고, 서로 어긋나면
  후보다. Docker 이미지 태그의 자릿수가 모자라 선언과 맞는지 모르거나(`docker_tag_unverified`) 태그만 있으면 후보다
  (`docker_base_image`, 선언 버전으로 볼지 팀 확정 전 ⬜).

시작 명령은 `start_command`, 진입 파일은 `entry_port`의 판정을 쓴다. 파일은 `read_service_text`로만 읽는다(링크·키 파일 거부, 크기 상한).
"""
from __future__ import annotations

import ast
import json
import os
import re
import unicodedata
import tomllib
from collections import Counter, deque
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from functools import lru_cache
from itertools import islice
from pathlib import Path
from typing import Any

from .analyzer_rules import (C_BLOCK_COMMENT, NODE_WEB_ENTRY_CODE, PY_WEB_MODULES, PY_WEB_SUBMODULES, SPRING_WEB_SERVER_COORDS,
                             XML_COMMENT, ProjectProfile, analyze_rules, blank_matches, is_link_or_reparse_point,
                             java_runtime_dependencies, package_name)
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
MAX_THEN_FILES = 50                                              # `then`을 직접 정의했는지 살피는 파일 수
MAX_FOLLOWED_FILES = 10                                          # 가져온 파일을 이어서 따라가는 깊이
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
# 그 자체가 서버를 띄우는 명령: (프로그램, 하위 명령) → 있어야 하는 프레임워크
_SERVER_COMMANDS = {("flask", "run"): "flask", ("fastapi", "run"): "fastapi", ("manage.py", "runserver"): "django", ("next", "start"): "next",
                    ("streamlit", "run"): "streamlit"}
_RUNNERS = (["uv", "run"], ["poetry", "run"], ["pipenv", "run"], ["npx"])
_FLASK_VALUE_OPTIONS = frozenset({"--app", "-A", "--env-file", "-e"})
_HTTP_MODULES = frozenset({"http", "https", "http2", "node:http", "node:https", "node:http2"})
_JS_IMPORT = re.compile(r"""\b(?:require\s*\(\s*|from\s*|import\s*\(?\s*)["']([^"'\n]+)["']""")
_OUT_DIR = re.compile(r'^(?:(?!//|/\*).)*?"outDir"\s*:\s*"(?:\./)?([A-Za-z0-9_.-]+)/?"', re.M)
_JS_NAME = r"(?<![\w$])(?:[^\W\d]|\$)[\w$]*"                    # 한글 이름도 통째로 읽는다. `서버start`에서 `start`만 읽지 않는다
_JS_GLOBALS = ("globalThis", "global", "window", "self")
_JS_GLOBAL = re.compile(rf"(?<![\w$])(?<!(?<!\.\.)\.)(?:{'|'.join(_JS_GLOBALS)})(?![\w$])")
_JS_BINDING = re.compile(rf"""\b(?:const|let|var)\s+({_JS_NAME}|\{{[^{{}}]*\}})\s*=\s*require\s*\(\s*["']([^"'\n]+)["']|"""
                         rf"""\bimport\s+([^"';]+?)\s+from\s*["']([^"'\n]+)["']""")
_JS_ASSIGNMENT = re.compile(rf"(?:\b(?:const|let|var)\s+)?(?<![\w$.])({_JS_NAME})\s*=\s*(?:await\s+)?(?:new\s+)?({_JS_NAME})\b")
# 이름을 따라갈 수 없는 값을 담는 자리: `이름 = {…}`(문자열·숫자·괄호도), `const 이름: 형식 =`, `for (const 이름 of …)`, `const { 이름 } = …`
_JS_OTHER_VALUE = re.compile(rf"(?<![\w$.])({_JS_NAME})\s*=(?![=>])(?!\s*(?:[^\W\d]|\$))|\b(?:const|let|var)\s+({_JS_NAME})\s*(?::[^=;]*=|(?:of|in)\b)")
_JS_PARAMETERS_END = re.compile(r"\s*(?::[\w$\s.<>\[\]|,]*)?(?:=>\s*)?")
# 첫 인자로 받은 함수를 부른다고 언어나 Node가 정해 둔 것
_JS_RUNNER = re.compile(r"(?:\.\s*(then|finally)|(?<![\w$.])(setTimeout|setImmediate|queueMicrotask)|(?<![\w$.])(process)\s*\.\s*nextTick)\s*(?:<[^<>()]*>\s*)?$")
# `then`·`finally`를 직접 정의한 것: `then(f) {`, `then: f`, `x.then = f`, `{ then }`, `"then"`(원문에서 찾는다)
_JS_OWN_THEN = re.compile(r"(?<![\w$.])(?:then|finally)\s*[(:=]|\.\s*(?:then|finally)\s*=(?![=>])|[{,]\s*(?:then|finally)\s*[,}]")
_JS_QUOTED_THEN = re.compile(r"""(["'`])(?:then|finally)\1""")
_JS_LITERAL = re.compile(r"""("(?:\\.|[^"\\\n])*"|'(?:\\.|[^'\\\n])*'|`(?:\\.|[^`\\])*`)|//[^\n]*|/\*.*?\*/""", re.S)
# 다른 파일을 가져오는 자리. `require`를 부르지 않고 넘기는 것도 무엇을 가져올지 알 수 없어 함께 본다
_JS_LOAD = re.compile(r"""(?<![\w$.])(?:(?:require|import)\s*\(|(?:from|import)(?=\s*["'`])|require\b(?!\s*\.))\s*|(?<=\.)require\s*\(\s*""")
_JS_REGEX = re.compile(r"/(?![/*])(?:\\.|\[(?:\\.|[^\]\\\n])*\]|[^/\\\n\[])+/[a-z]*")
_JS_HOLE = "\0("                                                # `_js_code`가 템플릿의 `${`를 적는 표시. 소스에는 없는 글자라 원래 코드와 섞이지 않는다
_JS_MARK = re.compile(r"//|/\*|[/'\"`(){}\[\]]")
_JS_STRING = re.compile(r"""(?s)"(?:\\.|[^"\\\n])*"?|'(?:\\.|[^'\\\n])*'?""")      # 줄이 바뀌면 끝난 것으로 본다
_JS_TEMPLATE_END = re.compile(r"(?s)(?:\\.|[^\\`$]|\$(?!\{))*(`|\$\{)")
_JS_FIXED = re.compile(r"""(["'`])([^"'`\n$\\]+)\1\s*""")
_NODE_BUILTINS = frozenset("""assert async_hooks buffer child_process cluster console constants crypto dgram diagnostics_channel dns domain events fs http
    http2 https inspector module net os path perf_hooks process punycode querystring readline repl stream string_decoder timers tls trace_events tty url util
    v8 vm wasi worker_threads zlib""".split())
_JS_ONE_PARAMETER = re.compile(rf"(?<![\w$.])({_JS_NAME})\s*=>\s*")
_JS_REQUIRED = re.compile(r"""\s*\(\s*["']([^"'\n]+)["']\s*\)""")
_JS_CLASS = re.compile(rf"(?<![\w$.#])class\b(?=\s*[\w${{])(?:\s+(?!extends\b)({_JS_NAME}))?(?:\s+extends\s+({_JS_NAME})(?!\s*[.(\[]))?")
_JS_NEW = re.compile(rf"\s*new\s+({_JS_NAME})(?![\w$])(?!\s*[.\[])(?:\s*<[^<>()]*>)?(?:\s*(?=\())?")
_JS_NOT_RUN = re.compile(rf"\*\s*(?:{_JS_NAME}|\[[^\[\]]*\])?\s*(?:<[^<>()]*>)?\s*$|(?<![\w$.#])set\s+(?:{_JS_NAME}|\[[^\[\]]*\])\s*$")      # `function* f()`·`*f()`는 불러도 본문이 바로 돌지 않고, `set f(값)`은 부르는 것이 아니다
_JS_STORES = r"(?:&&|\|\||\?\?|\*\*|>>>?|[-+*/&|^])="             # `a ||= b`, `a += b`
_JS_BEFORE_STEP = r"(?:(?:\+\+|--)[^\S\n]*|(?:(?<![^\n])|(?<=[^\w$)\]\s])|(?<=return)|(?<=void)|(?<=typeof))[^\S\n]*(?:\+\+|--)\s*)"      # `++a`. `i++`의 다음 줄에 오는 `a`는 아니다
_JS_INDEX = r"\[(?:[^\[\]]|\[[^\[\]]*\])*\]"                       # `[key]`, `[keys[0]]`
_JS_FROM_REQUIRE = re.compile(r"\s*=\s*require\s*\(")
_JS_TYPED = (".ts", ".tsx", ".mts", ".cts")
_JS_VALUE_END = re.compile(r"\s*(?:[;,}]|$)|[^\S\n]*\n\s*(?!in\b|instanceof\b)[\w$@{]")      # 값이 여기서 끝난다. `.x`나 `|| b`가 이어지지 않는다
_JS_QUOTED = "\x1f"                                             # 가린 문자열의 자리. 정규식의 `\s`에 맞지만 주석을 가린 빈칸과 다르다
_JS_CASE = re.compile(r"(?<![\w$.])case\b([^;{}]*)$")
_JS_LABEL = re.compile(rf"(?:^|[;{{}}])\s*{_JS_NAME}\s*:$")       # `a ?\n b : {{…}}`의 `b:`는 아니다
_JS_RARE_BREAK = re.compile(r"\r(?!\n)|[\u2028\u2029]")        # 자바스크립트에서는 줄바꿈이지만 여기서는 줄로 세지 않는 글자
_JS_COMMENT = re.compile(r"/\*.*?\*/|//[^\n]*", re.S)
_JS_STEP = re.compile(rf"\s*(?:\.\s*({_JS_NAME})|([(\[]))")
_JS_CALL = re.compile(r"\s*(?:<[\w$\s,.|\[\]]*>\s*)?\(")
_JS_DECLARE = re.compile(r"(?<![\w$.])(?:const|let|var)\b")
_JS_FUNCTION = re.compile(rf"\bfunction\s+({_JS_NAME})\s*\([^()]*\)[^{{}};]*\{{|\b({_JS_NAME})\s*=\s*(?:async\s*)?\([^()]*\)[^{{}};=]*=>\s*\{{")
_JS_EXPORT_DEFAULT = re.compile(rf"(?:\bmodule\.exports\s*=|\bexport\s+default\b)\s*(?:new\s+)?({_JS_NAME})")
_JS_EXPORT_NAME = re.compile(rf"\bexports\.({_JS_NAME})\s*=\s*(?:new\s+)?({_JS_NAME})")
_JS_EXPORT_WHOLE = re.compile(r"(?<![\w$.])module\.exports\s*=(?![=>])")
_JS_EXPORT_KEY = re.compile(rf"(?<![\w$.])(module\.)?exports\.({_JS_NAME})\s*=(?![=>])\s*(?P<empty>(?:exports\.{_JS_NAME}\s*=\s*)*(?:void\s+0|undefined)\b)?")
_JS_EXPORTS = re.compile(r"(?<![\w$.])(module\s*\.\s*)?exports(?![\w$])")
_JS_EXPORT_LIST = re.compile(r"\bexport\s*\{([^{}]*)\}(?!\s*from\b)|\bmodule\.exports\s*=\s*\{([^{}]*)\}")
_JS_EXPORT_DECLARATION = re.compile(rf"\bexport\s+(?:async\s+)?(?:const|let|var|function)\s+({_JS_NAME})")
_PRELOAD = re.compile(r"(?:^|[\s\"'=])(?:-r|--require|--import|--loader|--experimental-loader|--env-file|--env-file-if-exists)(?=$|[\s=])")
_ENV_PAIR = re.compile(r"""([^\s"'=]+)=((?:"(?:\\.|[^"\\])*"|'[^']*'|\\.|[^\s"'\\])*)""", re.S)
# 웹 객체에서 꺼내도 웹 객체인 것. 그 밖의 속성·메서드(`app.worker`, `app.get("worker")`)는 무엇이 들었는지 모른다
_JS_WEB_MEMBERS = frozenset({"createServer", "createSecureServer", "Server", "default", "NestFactory", "Router"})
_JS_WEB_CALLS = _JS_WEB_MEMBERS | {"server", "create", "use", "enable", "disable", "engine", "all", "route", "register", "addHook", "withTypeProvider",
                                   "basePath", "onError", "notFound", "listen", "on", "once"}
_JS_ROUTES = frozenset({"set", "get", "post", "put", "patch", "delete", "options", "head"})      # 인자가 하나면 저장한 값을 꺼낼 수 있다
_JS_ENDS = (".js", ".ts", ".mjs", ".cjs", ".jsx", ".tsx", ".mts", ".cts")
_PY_THREADS = frozenset({"threading", "multiprocessing"})
_PY_WEB_MEMBERS = frozenset({"web", "app", "applications", "application", "httpserver", "default_app", "create_app", "get_app"})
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
        self.depth, self.cut = 0, False                          # cut: 끝까지 따라가지 못한 파일이 있었는지
        self.web_names: dict[str, tuple[set[str], int]] = {}                 # 파일 → 밖에서 가져다 쓸 수 있는 웹 객체의 이름

    def failed(self, code: str, path: str) -> None:
        if {"code": code, "path": path} not in self.errors:
            self.errors.append({"code": code, "path": path})

    def text(self, name: str) -> str | None:
        if name not in self._texts:
            self._texts[name], problem = read_service_text(self.root, name)
            if problem:
                self.failed(problem, name)
        return self._texts[name]

    def follow(self, path: str, find: Any) -> set[str]:
        """가져온 파일이 내보내는 웹 객체의 이름. 서로 가져오거나 너무 길게 이어지면 거기서 멈추고 없는 것으로 본다."""
        names, known = self.web_names.get(path, (set(), MAX_FOLLOWED_FILES))
        if known <= self.depth:                                  # 끝까지 본 결과(-1)이거나, 더 얕은 자리에서 봐도 마찬가지다
            self.cut = self.cut or known >= 0
            return names
        outer, self.cut = self.cut, False
        self.web_names[path] = (set(), 0)
        self.depth += 1
        try:
            names = find(self, path)
        finally:
            self.depth -= 1
            self.web_names[path] = (names, self.depth if self.cut else -1)
            self.cut = self.cut or outer
        return names

    def first(self, *names: str) -> str | None:
        """실제로 있는 첫 파일. 이름이 너무 길거나 읽을 수 없는 자리는 없는 것으로 본다."""
        for name in names:
            try:
                if (self.root / name).is_file():
                    return name
            except (OSError, ValueError):
                continue
        return None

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
        self.commands = _commands(start["field"])
        # 무엇을 띄우는지 모르는 시작 방식이 따로 있거나, 명령 앞의 `이름=값`이 동작을 바꿀 수 있으면 확정하지 않는다
        self.settled = not start["errors"] and (start["field"]["status"] == "confirmed"
                                                or start["field"]["reason"] == "execution_condition_not_selected")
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
            hint = files.first("tsconfig.json")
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


def _imported(files: _Files, runtime: str | None, entries: list[str]) -> tuple[Found, Found]:
    """(진입 파일이 가져온 것, 가져왔는지 확실하지 않은 것)."""
    found: Found = {}
    unsure: Found = {}
    for path in entries:
        text = files.text(path) or ""
        if runtime == "python" and path.endswith(".py"):
            for module, line in _python_imports(text):
                if module.split(".", 1)[0] in PY_WEB_MODULES:
                    _add(found, module.split(".", 1)[0], evidence(path, line))
        elif runtime == "node":
            for target, modules in zip((found, unsure), _js_imports(text)):
                for module, line in modules:
                    if module in _NODE_FRAMEWORKS:
                        _add(target, _NODE_FRAMEWORKS[module], evidence(path, line))
    return found, unsure


def _without_underlying(found: Found) -> Found:
    """진입 파일이 함께 가져왔으면 프레임워크가 안에서 쓰는 것은 따로 세지 않는다(FastAPI의 Starlette, NestJS의 Express·Fastify)."""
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
    imported, unsure = _imported(files, runtime, entries)
    if "nestjs" in declared and "nestjs" not in imported and set(imported) & {"express", "fastify"}:
        return _candidates({**{name: declared.get(name, []) + proof for name, proof in imported.items()}, "nestjs": declared["nestjs"]},
                           "multiple_frameworks")                # NestJS가 안에서 쓰는 것인지, 옛 의존성이 남은 것인지 모른다
    found = {name: declared.get(name, []) + proof for name, proof in _without_underlying(imported).items()} or declared
    if found:                                                    # 확실하지 않은 가져오기가 다른 것을 가리키면 하나로 확정하지 않는다
        others = {name: declared.get(name, []) + proof for name, proof in unsure.items()
                  if name not in found and ("nestjs" not in imported or name not in ("express", "fastify"))}
        return _pick({**found, **others}, "multiple_frameworks")
    if development:
        return _candidates(development, "dev_dependency_only")
    return field("unknown", reason="no_framework_evidence")


# ---- 서버 여부 ----
class _Way:
    """시작하는 방법 하나: 명령과 그 명령이 띄우는 파일."""

    def __init__(self, argv: list[str], proof: Proof, entry: dict[str, Any]) -> None:
        self.argv, self.proof = argv, list(proof)
        sure = entry["status"] == "confirmed"
        self.replaced = entry["reason"] == "container_path_unverified"      # 컨테이너의 그 자리에 다른 파일이 있을 수 있다
        self.module = entry["status"] != "unknown" and any(":" in item["value"] for item in [entry, *entry["candidates"]] if item["value"])
        self.sure_module = sure and self.module
        self.path = entry["value"] if sure and not self.module else None
        used = entry if sure else (entry["candidates"] or [entry])[0]
        self.module_path = used["evidence"][-1]["path"] if self.sure_module else None
        self.lines = [item for item in used["evidence"] if item not in self.proof]


def _python_file(files: _Files, base: str, module: str) -> str | None:
    stem = (Path(base) / Path(*module.split("."))).as_posix()
    return files.first(f"{stem}.py", f"{stem}/__init__.py")


def _is_web(module: str) -> bool:
    return module.split(".", 1)[0] in PY_WEB_MODULES or any(module == name or module.startswith(name + ".") for name in PY_WEB_SUBMODULES)


def _own_nodes(function: ast.AST) -> list[ast.AST]:
    """함수 안의 노드. 안쪽 함수·클래스의 것은 뺀다."""
    out, waiting = [], list(ast.iter_child_nodes(function))
    while waiting:
        node = waiting.pop()
        out.append(node)
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)):
            waiting += ast.iter_child_nodes(node)
    return out


def _in_order(nodes: Any) -> list[Any]:
    return sorted((node for node in nodes if hasattr(node, "lineno")), key=lambda node: (node.lineno, node.col_offset))


def _assigned(node: ast.AST, web: set[str]) -> set[str]:
    """대입 하나를 지난 뒤의 웹 이름."""
    if isinstance(node, (ast.Assign, ast.AnnAssign)) and node.value is not None:
        targets = node.targets if isinstance(node, ast.Assign) else [node.target]
        names = {target.id for target in targets if isinstance(target, ast.Name)}
        return _held(web, names, _web_value(node.value, web), isinstance(node.value, ast.Constant))
    return web


def _held(web: set[str], names: set[str], is_web: bool, empty: bool) -> set[str]:
    """이름에 새 값을 담은 뒤의 웹 이름. 다른 객체를 한 번이라도 담은 이름(`!이름`으로 표시)은 조건에 따라 달라질 수 있어 세지 않는다."""
    if is_web:
        return web | {name for name in names if "!" + name not in web}
    return web - names | (set() if empty else {"!" + name for name in names})


def _python_web(files: _Files, path: str) -> tuple[list[Any], set[str]]:
    """(코드 순서의 노드, 웹 프레임워크에서 온 이름). 저장소의 다른 파일에서 가져온 이름은 그 파일에서도 웹 객체일 때만 센다."""
    try:
        tree = ast.parse(files.text(path) or "")
    except (SyntaxError, ValueError, RecursionError):
        return [], set()
    nodes, base = _in_order(ast.walk(tree)), Path(path).parent.as_posix()
    web: set[str] = set()
    for node in nodes:
        if isinstance(node, ast.Import):
            web |= {alias.asname or alias.name.split(".", 1)[0] for alias in node.names if _is_web(alias.name)}
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            local = _python_file(files, base, node.module) or _python_file(files, ".", node.module)
            theirs = files.follow(local, _python_web_names) if local else set()
            web |= {alias.asname or alias.name for alias in node.names if (alias.name in theirs if local else _is_web(f"{node.module}.{alias.name}"))}
    top = set(web)
    for node in _in_order(_own_nodes(tree)):
        top = _assigned(node, top)
    for function in (node for node in nodes if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))):
        inside, returned = set(top), []
        for node in _in_order(_own_nodes(function)):
            inside = _assigned(node, inside)
            if isinstance(node, ast.Return) and node.value is not None:
                returned.append(_web_value(node.value, inside))
        if returned and all(returned):                           # `create_app()`처럼 웹 객체를 돌려주는 함수
            web.add(function.name)
            top.add(function.name)
    return nodes, web


def _python_web_names(files: _Files, path: str) -> set[str]:
    nodes, web = _python_web(files, path)
    inner = {id(item) for node in nodes if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) for item in _own_nodes(node)}
    for node in nodes:
        if id(node) not in inner:
            web = _assigned(node, web)
    return web


def _python_reached(nodes: list[Any]) -> Callable[[ast.AST], bool]:
    """받은 줄을 품은 함수가 모두 이 파일에서 불리는지 답하는 함수. `def main(): app.run()`만 있고 `main`을 부르지 않으면 서버가 뜨지 않는다.

    `register(main)`처럼 넘기기만 한 함수는 부르는지 알 수 없다. 표준 라이브러리의 `Thread(target=main)`은 `.start()`가 있으면 부르는 것으로 본다."""
    functions = {id(item): item for item in nodes if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef))}
    holders: dict[int, list[Any]] = {}
    for function in functions.values():
        for inner in ast.walk(function):
            if inner is not function:
                holders.setdefault(id(inner), []).append(function)
    uses: dict[str, list[ast.AST]] = {}
    target = _python_threads(nodes)
    for node in nodes:
        used = _python_called(node, target) if isinstance(node, ast.Call) else None
        if used is not None:
            uses.setdefault(used, []).append(node)
    reached: set[int] = set()                                    # 불리는 함수. 더 늘지 않을 때까지 넓힌다
    while True:
        more = {key for key, function in functions.items() if key not in reached and (
            function.name.startswith("__") or any(
                all(id(holder) in reached for holder in holders.get(id(use), ())) for use in uses.get(function.name, ())))}
        if not more:
            return lambda call: all(id(holder) in reached for holder in holders.get(id(call), ()))
        reached |= more


def _python_threads(nodes: list[Any]) -> Callable[[ast.expr], ast.expr | None]:
    """`.start()` 앞의 식이 표준 라이브러리의 `Thread`·`Process`면 거기 넘긴 `target`을 답하는 함수.

    변수는 같은 함수 안(또는 파일 바깥쪽)에서 `.start()`보다 앞서 대입했고, 그 이름이 파일에서 한 번만 정해질 때 따라간다."""
    modules, makers = set(), set()
    names = Counter(node.arg if isinstance(node, ast.arg) else node.id if isinstance(node, ast.Name) else node.name for node in nodes
                    if isinstance(node, (ast.arg, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
                    or isinstance(node, ast.Name) and not isinstance(node.ctx, ast.Load))
    names.update(item.asname or item.name.split(".")[0] for node in nodes if isinstance(node, (ast.Import, ast.ImportFrom)) for item in node.names
                 if not (item.name in _PY_THREADS if isinstance(node, ast.Import) else node.module in _PY_THREADS and not node.level))
    scopes: dict[int, list[int]] = {}
    for node in nodes:
        for inner in ast.walk(node) if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)) else ():
            scopes.setdefault(id(inner), []).append(id(node))
    for node in nodes:
        if isinstance(node, ast.Import):
            modules |= {item.asname or item.name for item in node.names if item.name in _PY_THREADS and not names[item.asname or item.name]}
        elif isinstance(node, ast.ImportFrom) and node.module in _PY_THREADS and not node.level:
            makers |= {item.asname or item.name for item in node.names if item.name in ("Thread", "Process") and not names[item.asname or item.name]}

    def made(value: ast.expr | None) -> ast.expr | None:
        if not isinstance(value, ast.Call):
            return None
        maker = value.func
        if not (isinstance(maker, ast.Name) and maker.id in makers or isinstance(maker, ast.Attribute) and maker.attr in ("Thread", "Process")
                and isinstance(maker.value, ast.Name) and maker.value.id in modules):
            return None
        return next((item.value for item in value.keywords if item.arg == "target"), None)

    held = {}
    for node in nodes:
        if isinstance(node, (ast.Assign, ast.AnnAssign)):
            place = node.targets[0] if isinstance(node, ast.Assign) and len(node.targets) == 1 else getattr(node, "target", None)
            if isinstance(place, ast.Name) and names[place.id] == 1:
                held[place.id] = (node.lineno, scopes.get(id(place)), made(node.value))

    def target(value: ast.expr) -> ast.expr | None:
        if not isinstance(value, ast.Name):
            return made(value)
        line, scope, given = held.get(value.id, (0, None, None))
        return given if line < value.lineno and scope == scopes.get(id(value)) else None

    return target


def _python_called(call: ast.Call, thread: Callable[[ast.expr], ast.expr | None]) -> str | None:
    """이 호출이 부르는 함수의 이름. `Thread(target=main).start()`면 `main`이다."""
    target: ast.expr = call.func
    if isinstance(target, ast.Attribute) and target.attr == "start":
        target = thread(target.value) or target
    return target.id if isinstance(target, ast.Name) else target.attr if isinstance(target, ast.Attribute) else None


def _python_serve_line(files: _Files, path: str) -> tuple[int | None, bool]:
    """(줄, 확실한지). 서버를 띄우는 호출의 줄: `uvicorn.run()`·`web.run_app()`·`….serve_forever()`, 그리고 웹 프레임워크에서 온 객체의 `run()`·`listen()`.

    터미널·데스크톱 화면 앱이나 일회성 작업도 `run()`을 쓰므로, 객체가 웹 프레임워크에서 왔는지 본다."""
    nodes, web = _python_web(files, path)
    lines: list[tuple[int, bool]] = []
    reached = None                                               # 함수 관계는 파일마다 한 번만 계산한다
    for node in nodes:
        web = _assigned(node, web)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            owner, name = _root_name(node.func.value), node.func.attr
            if (name in ("serve_forever", "run_app", "run_simple") or name in ("run", "listen") and _web_value(node.func.value, web)
                    or (owner, name) in (("uvicorn", "run"), ("waitress", "serve"), ("socketio", "run"))):
                reached = reached or _python_reached(nodes)
                lines.append((node.lineno, reached(node)))
    return min((item for item in lines if item[1]), default=min(lines, default=(None, False)))


def _web_value(node: ast.expr, web: set[str]) -> bool:
    """식의 값이 웹 객체인지: 웹 이름, 그것을 부른 결과, 모듈 안의 클래스(`flask.Flask`). `app.worker`는 무엇이 들었는지 모른다."""
    while not isinstance(node, ast.Name):
        if isinstance(node, ast.Call):
            node = node.func
        elif isinstance(node, ast.Attribute) and (node.attr[:1].isupper() or node.attr in _PY_WEB_MEMBERS):
            node = node.value
        else:
            return False
    return node.id in web


def _root_name(node: ast.expr) -> str | None:
    """`http.create(app).run`에서 맨 앞의 이름 `http`."""
    while isinstance(node, (ast.Attribute, ast.Call)):
        node = node.func if isinstance(node, ast.Call) else node.value
    return node.id if isinstance(node, ast.Name) else None


def _js_imports(text: str) -> tuple[list[tuple[str, int]], list[tuple[str, int]]]:
    """(가져온 모듈, 줄)의 목록 둘: 확실한 것, 확실히 읽지 못한 자리 뒤에 있어 문자열이나 정규식 속 문구일 수 있는 것. 주석·문자열 안의 문구는 뺀다."""
    raw, masked, doubt = _js_code(text)
    end = len(text) if doubt is None else doubt
    rest = text[end:]
    if "`" not in rest and not re.search(r"\\\s", rest):                 # 줄을 넘는 문자열이 없으니, 줄 앞의 `/*`는 주석을 연다
        rest = re.sub(r"\n[^\S\n]*/\*.*?\*/", lambda match: re.sub(r"[^\n]", " ", match.group()), rest, flags=re.S)
    return ([(match.group(1), text.count("\n", 0, match.start()) + 1) for match in _JS_IMPORT.finditer(raw)
             if match.start() < end and not masked[match.start()].isspace()],
            [(match.group(1), text.count("\n", 0, end + match.start()) + 1) for match in _JS_IMPORT.finditer(rest)
             if not re.match(r"\s*//", re.split(r"[\n\r\u2028\u2029]", rest[:match.start()])[-1])])      # 줄 전체가 `//` 주석이면 뺀다


def _js_bound(names: str) -> list[tuple[str, str]]:
    """(내보낸 이름, 이 파일에서 쓰는 이름). 통째로 받으면 `default`, `* as 이름`이면 `*`."""
    inside = re.search(r"\{([^{}]*)\}", names)
    out = []
    for part in inside.group(1).split(",") if inside else []:
        match = re.fullmatch(rf"\s*({_JS_NAME})\s*(?:(?::|\bas\b)\s*({_JS_NAME})\s*)?(?:=.*)?", part, re.S)
        if match:                                                # `app: x ? a : b` 같은 식은 무엇인지 모른다
            out.append((match.group(1), match.group(2) or match.group(1)))
    for part in re.sub(r"\{[^{}]*\}", "", names).split(","):
        words = part.split()
        if words:
            out.append(("*" if words[0] == "*" else "default", words[-1]))
    return out


def _js_module_web(files: _Files, base: str, module: str) -> set[str] | None:
    """모듈이 내보내는 웹 객체의 이름. 웹 프레임워크·`http`면 None(모두)."""
    if module in _NODE_FRAMEWORKS or module in _HTTP_MODULES:
        return None
    stem = os.path.normpath(os.path.join(base, module))
    if not module.startswith(".") or stem.startswith(".."):
        return set()
    path = files.first(stem, stem + ".js", stem + ".ts", stem + "/index.js", stem + "/index.ts")
    return files.follow(Path(path).as_posix(), _js_web_names) if path else set()


def _js_maybe_web(files: _Files, base: str, text: str, code: str, name: str, start: int, maybe: set[str]) -> bool:
    """맨 앞의 이름이 웹 객체이거나 웹 객체를 내보내는 모듈에서 온 것인지. 뒤에 이어진 값은 확인하지 않으므로 후보의 근거로만 쓴다."""
    steps = _js_chain(code, start)[0]
    if name == "require":
        match = _JS_REQUIRED.match(text, start)
        theirs = _js_module_web(files, base, match.group(1)) if match else set()
        return theirs is None or "default" in theirs or bool(steps) and steps[0][1] in theirs
    return name in maybe or bool(steps) and f"{name}.{steps[0][1]}" in maybe


@dataclass(frozen=True)
class _JsFunction:
    start: int                                                   # 매개변수의 `(` 자리. `이름 => …`이면 그 이름의 자리
    end: int
    names: frozenset[str]                                        # 매개변수의 이름
    arrow: bool


@lru_cache(maxsize=16)
def _js_functions(code: str) -> list[_JsFunction]:
    """함수·메서드·화살표 함수와 `catch (이름) {…}`. `if (이름) {…}` 같은 블록은 뺀다."""
    pairs, out = _js_pairs(code), []

    def add(start: int, body: int, names: Iterable[str], arrow: bool) -> None:
        end = pairs.get(body, len(code)) if code[body:body + 1] == "{" else _js_expression_end(code, body)
        out.append(_JsFunction(start, end, frozenset(names), arrow))

    for match in _JS_ONE_PARAMETER.finditer(code):
        add(match.start(), match.end(), [match.group(1)], True)
    for opened, close in pairs.items():
        block = re.search(r"\b(?:if|for|while|switch|with)$", code[:_js_back(code, opened)][-20:])
        if code[opened] == "(" and (block is None or _js_body(code, opened) is not None):       # `class A { switch() {…} }`는 메서드다
            after = _JS_PARAMETERS_END.match(code, close + 1)
            arrow = after is not None and "=>" in after.group()
            if after is not None and (arrow or code[after.end():after.end() + 1] == "{" and after.end() not in _js_classes(code)):
                add(opened, after.end(), _js_binds(code, opened + 1, close), arrow)
    return sorted(out, key=lambda item: item.start)


def _js_binds(code: str, start: int, end: int, keyed: bool = False, depth: int = 0) -> set[str]:
    """매개변수나 구조 분해 `start`~`end`가 새로 만드는 이름. `{ A: b = C }`(`keyed`)는 `b`만이고, 기본값 `C`나 형식은 아니다."""
    pairs, out, at = _js_pairs(code), set(), start
    if depth > 20:
        return set(re.findall(_JS_NAME, code[start:end]))
    while at < end:
        value, last, stop = at, at, None                         # 이름이 적힌 [value, last)와 기본값·형식이 시작하는 자리
        while at < end and code[at] != ",":
            if stop is None and code[at] == ":" and keyed and value == start:
                value = at + 1
            elif stop is None and code[at] in ":=":
                stop = at
            at = pairs.get(at, at) + 1
        last, at, start = stop if stop is not None else at, at + 1, at + 1
        value = re.compile(r"\s*(?:\.\.\.\s*)?").match(code, value).end()
        if code[value:value + 1] in ("{", "["):
            out |= _js_binds(code, value + 1, min(pairs.get(value, end), end), code[value] == "{", depth + 1)
        else:
            found = re.search(rf"({_JS_NAME})\s*[?!]?\s*$", code[value:last])      # TypeScript의 `private readonly db?`에서 `db`
            before = _js_back(code, value + found.start()) if found else 0
            ahead = code[max(0, before - 3):before]
            if found and (ahead == "..." or ahead[-1:] not in (".", "#")):      # `[a.b] = c`는 `b`라는 이름을 바꾸지 않는다
                out.add(found.group(1))
            elif found is None and code[value:value + 1] == "(":     # `[(a)] = b`
                out |= set(re.findall(_JS_NAME, code[value:last]))
    return out


@lru_cache(maxsize=16)
def _js_unpacked(code: str) -> list[tuple[int, int, set[str]]]:
    """구조 분해로 값을 담는 `{…}`·`[…]`의 (여는 자리, 닫는 자리, 담는 이름들). 매개변수는 뺀다."""
    out = []

    def takes(start: int, close: int) -> bool:
        """`start`의 `(`가 매개변수의 것인지. `if (…) {`의 것이 아니고 뒤에 본문이 온다."""
        after = _JS_PARAMETERS_END.match(code, close + 1)
        return code[start] == "(" and after is not None and ("=>" in after.group() or code[after.end():after.end() + 1] == "{") and not _js_keyword(code, start, "if|for|while|switch|with")

    def parameter(opened: int) -> bool:
        """`function f([a] = [])`처럼 매개변수 자체인지. `f(b = ([a] = [1]))`처럼 기본값 안의 대입은 아니다."""
        for start, close in sorted(_js_around(code, opened - 1), reverse=True)[:20]:
            if code[_js_back(code, opened) - 1] not in "(,[{:.":
                return False
            if code[start] == "(":
                return takes(start, close)
            opened = start
        return False

    for opened, close in _js_pairs(code).items():
        if code[opened] not in "{[":
            continue
        declared = _js_keyword(code, opened, "const|let|var")
        ahead = _js_back(code, opened)
        if (declared or re.compile(r"\s*=(?![=>])").match(code, close + 1) and not re.search(r"[\w$)\]]", code[ahead - 1:ahead])) \
                and (declared or not parameter(opened)):
            out.append((opened, close, _js_binds(code, opened + 1, close, code[opened] == "{")))
    return out


@lru_cache(maxsize=16)
def _js_classes(code: str) -> dict[int, tuple[frozenset[str], bool]]:
    """클래스 본문을 여는 자리 → (`new`로 만들면 이 클래스의 생성자가 불리는 이름들, 정의한 자리에서 바로 만드는지).

    생성자를 따로 적지 않고 상속한 클래스의 이름도 넣는다. 두 번 이상 정한 이름은 어느 것인지 몰라 뺀다."""
    pairs, out, bases = _js_pairs(code), {}, {}
    for match in _JS_CLASS.finditer(code):
        at = match.end()
        while at < len(code) and code[at] not in ";)]}":
            if code[at] == "{" and code[_js_back(code, at) - 1] not in "<%,&|:=?" and not _js_keyword(code, at, "extends|implements"):
                break
            at = pairs.get(at, at) + 1                           # 상속할 것을 고르는 식의 괄호와 형식의 `{…}`는 건너뛴다
        if code[at:at + 1] != "{":
            continue
        ahead = code[:_js_back(code, match.start())]
        kept = re.search(rf"({_JS_NAME})\s*(?::[^=;(){{}}]*)?=$", ahead[-200:])
        wrapped = re.compile(r"\s*\)").match(code, pairs.get(at, at) + 1) if ahead.endswith("(") else None
        after = re.compile(r"\s*").match(code, wrapped.end() if wrapped else pairs.get(at, at) + 1).end()
        name = kept.group(1) if kept else match.group(1)         # `const A = class B {…}`의 `B`는 밖에서 보이지 않는다
        others = [found for found in _js_declared(code, name) if found != match.start()] if name else []
        out[at] = ({name} if name and len(others) == (kept is not None) else set(),
                   _js_keyword(code, len(ahead) - (wrapped is not None), "new") and code[after:after + 1] not in (".", "["))
        if not _js_own_constructor(code, at):
            bases[at] = match.group(2)
    for _ in out:                                                # 상속한 클래스의 이름을 더 늘지 않을 때까지 옮긴다
        before = sum(len(names) for names, _ in out.values())
        for at, base in bases.items():
            for names, _ in out.values():
                if base in names:
                    names |= out[at][0]
        if before == sum(len(names) for names, _ in out.values()):
            break
    return {at: (frozenset(names), now) for at, (names, now) in out.items()}


@lru_cache(maxsize=1024)
def _js_declared(code: str, name: str) -> list[int]:
    """`name`을 선언하거나 대입하는 자리들. `const name = …`은 한 번이다."""
    known, name = name, re.escape(name)
    return [found.start() for found in re.finditer(
        rf"\b(?:(?:class|const|let|var)\s+|function\b\s*\*?\s*){name}(?![\w$])|(?<![\w$.]){name}(?:\s*(?:(?::[^=;(){{}}]*)?=(?![=>])|{_JS_STORES})|[^\S\n]*(?:\+\+|--))"
        rf"|{_JS_BEFORE_STEP}{name}(?![\w$]|\s*[.\[])|\bfor\s*(?:await\s*)?\(\s*{name}\s+(?:of|in)\b", code)] + [
        opened for opened, _, names in _js_unpacked(code) if known in names]


def _js_stored(code: str, name: str) -> list[int]:
    """변수 `name`을 선언하거나 대입하는 자리들. `class B { a = 1 }`의 `a`는 변수가 아니라 뺀다."""
    return [at for at in _js_declared(code, name) if _js_body(code, at) is None]


@lru_cache(maxsize=1024)
def _js_settled(code: str, name: str) -> bool:
    """`name`에 값을 한 번만 담는지. `const`가 아니면 나머지 자리가 모두 `name.무엇`이어야 한다. `[a] = b`나 `a++`로 바꿀 수 있다."""
    declared, word = _js_stored(code, name), re.escape(name)
    if len(declared) != 1:
        return False
    return re.compile(rf"(?:const|class|function)\s+{word}(?![\w$])").match(code, declared[0]) is not None or all(
        found.start() < declared[0] + 40 and code[declared[0]:found.start()].strip() in ("", "let", "var") or re.compile(r"\s*\??\.").match(code, found.end())
        for found in re.finditer(rf"(?<![\w$.]){word}(?![\w$])", code))


def _js_own_constructor(code: str, body: int) -> bool:
    """이 클래스가 생성자를 따로 적었는지. 이름이 문자열인 메서드는 `"constructor" ()`일 수 있다고 본다."""
    pairs = _js_pairs(code)
    at, close = body + 1, pairs.get(body, len(code))
    while at < close:
        if code[at] == "(" and (after := _JS_PARAMETERS_END.match(code, pairs.get(at, at) + 1)) and code[after.end():after.end() + 1] == "{":
            if _js_constructs(code, at) or _JS_QUOTED in code[_js_back(code, at):at]:
                return True
        at = pairs.get(at, at) + 1
    return False


def _js_constructs(code: str, opened: int) -> bool:
    """클래스 본문의 `이름 (`가 생성자인지. `static constructor()`는 따로 불러야 하는 메서드다."""
    return _js_keyword(code, opened, "constructor") and not _js_keyword(code, opened, "constructor", "static")


def _js_labels(ahead: str) -> bool:
    """`:`로 끝나는 이 글이 `case 값:`이나 문장에 붙인 이름인지. `case a ? 1 : 2:`처럼 짝이 있는 `:`는 건너뛴다."""
    found = _JS_CASE.search(ahead)
    if found is None:
        return _JS_LABEL.search(ahead) is not None
    text, depth = re.sub(r"\?\.|\?\?", "  ", found.group(1)), 0
    for at, char in enumerate(text):
        if char == ":" and depth == 0:
            return at == len(text) - 1
        depth += (char == "?") - (char == ":")
    return False


@lru_cache(maxsize=16)
def _js_bodies(code: str) -> frozenset[int]:
    """클래스 본문이나 객체 값을 여는 자리들."""
    pairs, out, around = _js_pairs(code), set(_js_classes(code)), []
    for opened in sorted(pairs):
        while around and pairs[around[-1]] < opened:
            around.pop()
        parent = around[-1] if around else None
        around.append(opened)
        if code[opened] != "{" or opened in out:
            continue
        ahead = _js_before(code, _js_back(code, opened), 300)
        if ahead.endswith(":") and (parent is None or code[parent] == "{" and parent not in out) and _js_labels(ahead):
            continue                                             # `case 1: {…}`는 블록이다
        if re.search(r"(?:[(,:\[?&|+\-*/%!~^<]|(?<![=!<>])=)$", ahead) or _js_keyword(code, opened, "return|default|throw|yield|typeof|await|in|of|void|delete|new|case|instanceof"):
            out.add(opened)
    return frozenset(out)


@lru_cache(maxsize=8192)
def _js_body(code: str, at: int) -> int | None:
    """`at`을 바로 둘러싼 것이 클래스 본문이나 객체 값이면 그것을 여는 자리, 아니면 `None`. 여기서 `이름 (…) {…}`는 메서드다."""
    opened = max((start for start, _ in _js_around(code, at - 1)), default=None)
    return opened if opened in _js_bodies(code) else None


@lru_cache(maxsize=16)
def _js_parameters(code: str) -> dict[str, list[tuple[int, int]]]:
    """매개변수 이름 → 그 이름이 가려지는 [처음, 끝]들. 뒤쪽 매개변수의 기본값(`(app, boot = () => app.listen(1))`)에서도 가려진다."""
    out: dict[str, list[tuple[int, int]]] = {}
    for item in _js_functions(code):
        for name in item.names:
            out.setdefault(name, []).append((item.start, item.end))
    return out


def _js_owner(code: str, item: _JsFunction, fake: frozenset[str]) -> tuple[str | None, bool]:
    """(함수의 이름, 이름 없이도 불리는지). `promise.then(() => …)`처럼 받은 함수를 부르는 곳에 넘긴 함수와 `(() => …)()`다."""
    pairs, before = _js_pairs(code), _js_before(code, item.start, 200)
    if not item.arrow:
        if _JS_NOT_RUN.search(before):
            return None, False
        body = _js_body(code, item.start)
        if body is None and re.search(r"\bcatch\s*$", before):  # `catch (e) {…}`는 함수가 아니다
            return None, True
        if body in _js_classes(code) and _js_constructs(code, item.start):      # 생성자는 `new 클래스`로 불린다
            names, now = _js_classes(code)[body]
            return "new " + "|".join(sorted(names)) if names else None, now
        word = re.search(rf"\bfunction\b\s*\*?\s*({_JS_NAME})?\s*(?:<[^<>()]*>)?\s*$", before)
        if word is None:
            method = re.search(rf"(#?{_JS_NAME})\s*(?:<[^<>()]*>)?\s*$", before)
            return (method.group(1), False) if method else (None, False)
        if word.group(1) and not re.search(r"[(,=:]\s*(?:async\s*)?$", before[:word.start()]):
            return word.group(1), False
        before = before[:word.start()]
    before = re.sub(r"(?:\basync\s*)?(?:<[^<>()]*>\s*)?$", "", before).rstrip()
    after = re.compile(r"\s*\}?\s*").match(code, item.end)
    named = re.search(rf"(#?{_JS_NAME})\s*(?::[^=;(){{}}]*)?=$|({_JS_NAME})\s*:$", before)
    if named:
        return named.group(1) or named.group(2), False
    if not item.arrow and after is not None and code[after.end():after.end() + 1] == "(":
        return None, True                                        # `!function () {…}()`
    if before[-1:] not in ("(", ","):
        return None, False
    start = item.start - 1
    around = max((opened for opened, close in _js_around(code, start) if code[opened] == "("), default=None)
    if around is None or max(opened for opened, _ in _js_around(code, start)) != around:
        return None, False                                       # `[() => …]`, `{…}` 안
    ahead = code[:_js_back(code, around)][-20:]
    if re.search(r"[\w$)\]>]$", ahead) and not re.search(r"\b(?:return|await|void|typeof)$", ahead):
        return None, _js_runs(code, around, fake) and re.fullmatch(r"\s*(?:async\s*)?(?:function\b.*)?", code[around + 1:item.start], re.S) is not None
    return None, re.compile(r"\s*(?:\(|\.\s*(?:call|apply)\b)").match(code, pairs[around] + 1) is not None


@lru_cache(maxsize=64)
def _js_code(text: str, typed: bool = False) -> tuple[str, str, int | None]:
    """(정규식의 내용을 지운 원문, 주석·문자열까지 가린 코드, 확실히 읽지 못한 첫 자리). 길이와 줄은 그대로다. 끝까지 확실하면 `None`이다.

    `mask_js_noncode`와 달리 정규식을 알아보고, 템플릿 문자열의 `${식}`을 실행되는 코드로 남긴다(`_JS_HOLE`로 여는 괄호로 적는다). 이런 템플릿은
    글자 부분을 원문에서도 지운다. 정규식인지 나눗셈인지에 따라 뒤의 문자열이나 주석이 달라지면 확실하지 않다.
    `typed`(TypeScript)가 아니면 `new A < b > (1)`은 비교식이라, 형식 인자로 읽지 않게 코드의 `<`를 `%`로 적는다."""
    raw, code, at, doubts = list(text), list(text), 0, []
    waiting: list[tuple[str, int]] = []                          # 아직 닫히지 않은 괄호. `${`는 "$"로 적는다
    opened: dict[int, int] = {}                                  # 닫는 자리 → 여는 자리
    before = ""                                                  # `at` 앞까지의 가린 코드

    def blank(start: int, end: int, *targets: list[str]) -> None:
        for target in targets:
            target[start:end] = [mark if mark == "\n" else " " for mark in target[start:end]]

    def template(start: int, body: int) -> int:
        """템플릿의 글자 부분. 다음 `${`나 닫는 백틱까지 지우고 그 뒤의 자리를 돌려준다."""
        end = _JS_TEMPLATE_END.match(text, body)
        if end is None:
            doubts.append(start)
            blank(start, len(text), code)
            return len(text)
        whole = text[start] == "`" and body == start + 1 and end.group(1) == "`"
        blank(start, end.end(), *([code] if whole else [code, raw]))
        if end.group(1) != "`":
            for target in (code, raw):
                target[end.end() - 2:end.end()] = _JS_HOLE
            waiting.append(("$", end.end() - 1))
        return end.end()

    if text.startswith("#!"):
        at = (text + "\n").index("\n")
        blank(0, at, code)
    while match := _JS_MARK.search(text, at):
        here, mark = match.start(), match.group()
        at = match.end()
        if mark in ("//", "/*"):
            end = text.find("\n" if mark == "//" else "*/", at)
            if end == -1 and mark == "/*":
                doubts.append(here)
            at = len(text) if end == -1 else end + (0 if mark == "//" else 2)
            if _JS_RARE_BREAK.search(text, here, at):
                doubts.append(here)
            blank(here, at, code)
        elif mark in "'\"":
            at = _JS_STRING.match(text, here).end()
            code[here:at] = [char if char == "\n" else _JS_QUOTED for char in code[here:at]]
        elif mark == "`":
            at = template(here, at)
        elif mark in "([{":
            waiting.append((mark, here))
        elif mark == "/":
            before += "".join(code[len(before):here])
            found = _JS_REGEX.match(text, here)
            if found is None or _js_divides(text, before, here, opened):
                continue
            if _js_starts_value(text, before, here, opened):
                at = found.end()
                for target in (code, raw):
                    target[here + 1:text.rindex("/", here, at)] = "x" * (text.rindex("/", here, at) - here - 1)
            else:                                                # 정규식이면 속의 글자는 코드가 아니다
                doubts.append(here)
        elif waiting and waiting[-1][0] == "$":
            if mark == "}":
                opened[here] = waiting.pop()[1]
                at = template(here, at)
                raw[here] = code[here] = ")"
            else:
                doubts.append(here)
        elif waiting:
            opened[here] = waiting.pop()[1]
    doubts += [start for kind, start in waiting if kind == "$"]
    doubts += [match.start() for match in re.finditer(r"\\|[^\x00-\x7f\w\s]", "".join(code))      # `\u0073tart`나 결합 문자가 든 이름은 통째로 읽지 못한다
               if match.group() == "\\" or match.group() != "\ufeff" and unicodedata.category(match.group()) in ("Mn", "Mc", "Pc", "Cf")][:1]
    if rare := _JS_RARE_BREAK.search("".join(code)):
        doubts.append(rare.start())
    return "".join(raw), "".join(code) if typed else "".join(code).replace("<", "%"), min(doubts, default=None)


def _js_read(files: _Files, path: str) -> tuple[str, str, int | None]:
    return _js_code(files.text(path) or "", path.endswith(_JS_TYPED))


def _js_divides(text: str, code: str, at: int, opened: dict[int, int]) -> bool:
    """`at`의 `/`가 확실히 나눗셈인지. 앞에서 식이 끝났다: 이름·숫자·`]`·문자열, 제어문의 것이 아닌 `)`."""
    end = len(code[:at].rstrip())
    if _JS_COMMENT.sub("", text[end:at]).strip():
        return True
    if code[end - 1:end] == ")":
        return not _js_control(text, code, end - 1, opened)
    if code[end - 2:end] in ("++", "--"):                        # 값과 같은 줄에 붙은 `i++ / 2`
        return "\n" not in code[_js_back(code, end - 2):end - 2] and _js_divides(text, code, end - 2, opened)
    return re.search(r"[\w$\]]$", code[max(0, end - 1):end]) is not None and _JS_WANTS_VALUE.search(code[max(0, end - 20):end]) is None


def _js_starts_value(text: str, code: str, at: int, opened: dict[int, int]) -> bool:
    """`at` 앞에서 식이 끝나지 않아 새 값이 와야 하는 자리인지. 확실할 때만 True다."""
    end = _js_back(code, at)
    if _JS_COMMENT.sub("", text[end:at]).strip():                # 지워진 문자열이 사이에 있다: `"12" / 2`
        return False
    if not end:
        return True
    last, before = code[end - 1], code[max(0, end - 20):end]
    if last == ")":                                              # `if (…) /x/.test(y)`
        return _js_control(text, code, end - 1, opened)
    if last == "}":                                              # `if (…) { … }` 뒤는 새 문장이다. 객체 값 뒤는 나눗셈이다
        start = opened.get(end - 1, 0)
        ahead = code[max(0, start - 200):start].rstrip()
        return (_js_control(text, code, max(0, start - 200) + len(ahead) - 1, opened, block=True) if ahead.endswith(")")
                else _js_keyword(ahead, len(ahead), "else|do|try|finally|catch"))
    if before.endswith("=>"):
        return True
    if last == "!":                                              # TypeScript의 `값! / 2`
        return re.search(r"[\w$)\]!]\s*!$", before) is None
    return last in "=(,:;&|?[{" or _js_keyword(code, end, "return|typeof|case|else|do|void|delete|throw") or _js_keyword(code, end, "default", "export")


def _js_back(code: str, end: int) -> int:
    """`end` 앞의 공백을 건너뛴 자리. 가린 주석도 공백이라 길이를 정해 두고 보면 안 된다."""
    while end and code[end - 1].isspace():
        end -= 1
    return end


def _js_before(code: str, end: int, size: int, first: int = 0) -> str:
    """`end` 앞의 코드 `size`자(`first`보다 앞은 뺀다). 긴 공백은 한 칸으로 줄여, 긴 주석이 앞의 낱말을 밀어내지 않게 한다."""
    near = code[max(first, end - size):end]
    if end - size <= first or re.search(r"\s{16}", near) is None:
        return near
    parts, seen = [], 0
    while end > first and seen < size:
        start = max(first, _js_back(code, end))
        blank = code[start:end]
        parts.append((_JS_QUOTED if _JS_QUOTED in blank else "") + ("\n" if "\n" in blank else " " if blank else ""))
        end = start
        while start > first and end - start < size and not code[start - 1].isspace():
            start -= 1
        parts.append(code[start:end])
        end, seen = start, seen + end - start + 1
    return "".join(reversed(parts))


def _js_keyword(code: str, end: int, words: str, ahead: str | None = None) -> bool:
    """`end` 바로 앞이 이 키워드인지. `ahead`를 주면 그 앞의 낱말도 본다. `config. default`나 `this.#return`처럼 속성 이름으로 쓴 것은 아니다."""
    end = _js_back(code, end)
    match = re.search(rf"(?<![\w$#])(?:{words})$", code[max(0, end - 40):end])
    if match is None:
        return False
    start = _js_back(code, end - len(match.group()))
    return _js_keyword(code, start, ahead) if ahead else code[start - 1:start] != "." or _JS_NUMBER_DOT.search(code, max(0, start - 40), start) is not None


_JS_NUMBER_DOT = re.compile(r"(?<![\w$.])(?:0|[1-9][\d_]*|0\d*[89]\d*)\.$")      # `1.`·`08.`의 점은 소수점이라 뒤의 낱말이 속성이 아니다(`07.`은 8진수라 속성)


def _js_stepped(text: str, code: str, end: int, opened: dict[int, int]) -> bool:
    """`end` 바로 앞의 `++`·`--`가 앞의 값에 붙는지(`i++`). 다음 줄에 오는 이름은 바꾸지 않는다."""
    at = _js_back(code, end - 2)
    if code[end - 2:end] not in ("++", "--") or "\n" in code[at:end] or code[at - 1:at] == "":
        return False
    if code[at - 1] == ")":
        return not _js_control(text, code, at - 1, opened)       # `if (a) ++b`
    return code[at - 1] == "]" or re.match(r"[\w$]", code[at - 1]) is not None and not _js_keyword(
        code, at, "return|typeof|case|else|do|void|delete|throw|in|of|instanceof|new|await|yield")


def _js_control(text: str, code: str, close: int, opened: dict[int, int], block: bool = False) -> bool:
    """`close`에서 닫힌 괄호가 `if (…)` 같은 제어문의 것인지. `block`이면 뒤에 블록이 오는 선언도 본다."""
    start = opened.get(close, 0)
    return (_js_keyword(code, start, "if|while|for|with") or _js_keyword(code, start, "await", "for")
            or block and _js_keyword(code, start, "switch|catch")
            or block and _js_declares(text, code, start))


_JS_WANTS_VALUE = re.compile(r"(?<![\w$])(?:return|typeof|case|else|do|void|delete|throw|in|of|instanceof|new|await|yield|extends|default)$")


def _js_declares(text: str, code: str, end: int) -> bool:
    """`end` 앞이 문장 자리에서 시작한 함수 선언의 머리(`function 이름`)인지. 확실할 때만 True다."""
    match = re.compile(r"(?<![\w$.])(export\s+(?:default\s+)?)?(?:async\s+)?function\b\s*\*?\s*[\w$]+\s*$").search(code, max(0, end - 200), end)
    if match is None:
        return False
    head = code[:match.start()].rstrip()
    if match.group(1) or not head or head[-1] in ";{}":
        return True
    # 세미콜론을 생략해도, 끝난 식의 다음 줄에 `function`이 오면 자바스크립트가 문장을 나눈다. `=`나 `typeof` 뒤처럼 값이 더 필요하면 함수 값이다
    if "\n" not in code[len(head):match.start()]:
        return False
    if _JS_COMMENT.sub("", text[len(head):match.start()]).strip():       # 지워진 문자열로 끝난 식
        return True
    return re.search(r"[\w$)\]]$", head) is not None and _JS_WANTS_VALUE.search(head[-20:]) is None


def _js_own_then(files: _Files, path: str) -> bool:
    """이 파일이나 여기서 이어지는 저장소 안의 파일이 `then`·`finally`를 직접 정의하는지. 그러면 `x.then(f)`가 `f`를 부르는지 알 수 없다.

    다 살피지 못해도 True다. 외부 패키지가 돌려준 객체는 Promise의 약속(받은 함수를 부른다)을 지킨다고 본다."""
    waiting, seen, package = deque([path]), {path}, files.json("package.json")
    packages = {name for table in ("dependencies", "devDependencies", "peerDependencies", "optionalDependencies") for name, wanted in _table(package, table).items()
                if isinstance(wanted, str) and not re.match(r"(?:file|link|portal|workspace):|[./~]", wanted)}
    while waiting:
        current = waiting.popleft()
        text, problem = read_service_text(files.root, current)   # 서버 판정에 쓰는 파일이 아니라서 못 읽어도 오류로 적지 않는다
        if problem or text is None or len(seen) > MAX_THEN_FILES:
            return True
        text, code, doubt = _js_code(text, current.endswith(_JS_TYPED))
        if doubt is not None:
            return True
        if _JS_OWN_THEN.search(code) or _JS_QUOTED_THEN.search(_JS_LITERAL.sub(lambda match: match.group(1) or " ", text)):
            return True
        for match in _JS_LOAD.finditer(text):
            if code[match.start()].isspace():
                continue
            module = _JS_FIXED.match(text, match.end())
            found = _js_local(files, current, module.group(2), packages) if module else None
            if found is None:
                return True
            if found and found not in seen:
                seen.add(found)
                waiting.append(found)
    return False


def _js_local(files: _Files, current: str, module: str, packages: set[str]) -> str | None:
    """가져온 모듈이 저장소 안의 파일이면 그 경로, 밖에서 온 것이면 빈 문자열. 별칭(`#x`·`@/x`)처럼 어디인지 알 수 없으면 None."""
    if not module.startswith((".", "/")):
        name = "/".join(module.split("/")[:2 if module.startswith("@") else 1])
        return "" if module.startswith("node:") or name in _NODE_BUILTINS or name in packages else None
    stem = os.path.normpath(os.path.join(Path(current).parent.as_posix(), module))
    if module.startswith("/") or stem.startswith(".."):
        return None
    if stem.endswith(".json"):
        return ""
    found = files.first(stem, *(stem + end for end in _JS_ENDS), *(f"{stem}/index{end}" for end in _JS_ENDS),
                        *(re.sub(r"js$", "ts", stem) for _ in range(stem.endswith("js"))))
    return Path(found).as_posix() if found else None


def _js_runs(code: str, opened: int, fake: frozenset[str]) -> bool:
    """`opened` 자리의 호출이 첫 인자로 받은 함수를 부르는지. 다른 함수나 이벤트 등록(`db.on("open", …)`)은 부르는지 알 수 없다."""
    match = _JS_RUNNER.search(code[max(0, opened - 60):opened])
    if match is None:
        return False
    if not match.group(1) and code[_js_back(code, max(0, opened - 60) + match.start()) - 1:][:1] == ".":      # `fake. setTimeout(…)`은 전역 타이머가 아니다
        return False
    return ("then" if match.group(1) else match.group(2) or match.group(3)) not in fake


def _js_fake(files: _Files, path: str, text: str, code: str) -> frozenset[str]:
    """받은 함수를 부른다고 볼 수 없는 이름들. 이 파일이나 저장소가 다시 정했을 수 있는 `then`과 타이머다."""
    fake = {name for name in ("setTimeout", "setImmediate", "queueMicrotask", "process")
            if re.search(rf"(?<![\w$.]){name}\b", code) and _js_changed(text, code, name)}
    if re.search(r"\.\s*(?:then|finally)\b", code) and _js_own_then(files, path):
        fake.add("then")
    return frozenset(fake)


def _js_changed(text: str, code: str, name: str) -> bool:
    """이 파일이 타이머 `name`을 바꿨을 수 있는지. 확실히 아닐 때만 False다."""
    # 부르는 것 말고 다르게 쓴 곳이 있으면 이 파일이 다시 정한 이름일 수 있다(`node:timers/promises`의 `setImmediate`는 받은 함수를 부르지 않는다)
    changed = r"|\bprocess\s*\.\s*nextTick\s*=(?!=)" if name == "process" else ""
    if re.search(rf"(?<![\w$.]){name}\b(?!\s*[(.<])|\bfunction\s+{name}\b{changed}", code):
        return True
    if "\\u" in code:                                          # `set\u0049mmediate`처럼 적으면 이름을 글자로 찾을 수 없다
        return True
    return any(not _js_global_kept(text, code, match, name) for match in _JS_GLOBAL.finditer(code))


def _js_global_kept(text: str, code: str, match: re.Match[str], name: str) -> bool:
    """전역 객체를 쓴 이 자리가 타이머 `name`을 바꿀 수 없는 모양인지.

    다른 이름에 담기·함수에 넘기기(`Object`도 이 파일이 다시 정했을 수 있다)·계산한 속성처럼 따라가야 알 수 있는 쓰임은 따라가지 않고 False다."""
    before = _js_before(code, match.start(), 40).rstrip()
    after = code[match.end():match.end() + 200]
    if re.search(r"(?<![\w$.])typeof$", before) or (before.endswith(("{", ",")) and re.match(r"\s*:", after)):
        return True                                             # `typeof window`, 객체의 키 `{ window: 60 }`
    member = re.match(rf"\s*\??\.\s*({_JS_NAME})", after)
    if member:
        if member.group(1) in (name, *_JS_GLOBALS) or member.group(1).startswith("__"):
            return re.compile(r"\s*\(").match(after, member.end()) is not None and member.group(1) == name
        return True
    if not re.match(r"\s*\[", after):
        return False
    start = code.index("[", match.end()) + 1
    key = _JS_FIXED.match(text, re.compile(r"\s*").match(text, start).end())
    return (key is not None and key.group(2) not in (name, *_JS_GLOBALS) and "\\" not in key.group(2)
            and re.compile(r"\s*\]").match(text, key.end()) is not None)


def _js_around(code: str, at: int) -> list[tuple[int, int]]:
    """`at`을 둘러싼 괄호들의 (여는 자리, 닫는 자리)."""
    return [(opened, close) for opened, close in _js_pairs(code).items() if opened <= at < close]


def _js_shadowed(code: str, name: str, at: int) -> bool:
    return any(first <= at <= last for first, last in _js_parameters(code).get(name, ()))


def _js_catches(code: str, item: _JsFunction) -> bool:
    """`catch (e) {…}`인지. 함수가 아니다."""
    return not item.arrow and _js_keyword(code, item.start, "catch") and _js_body(code, item.start) is None


def _js_block(code: str, at: int) -> tuple[int, int]:
    """`at`을 둘러싼 가장 안쪽 `{…}`. `for (const a of b) …`이면 그 `for`이고, 없으면 파일 전체다."""
    opened, close = max(((opened, close) for opened, close in _js_around(code, at) if code[opened] in "({"), default=(-1, len(code)))
    if code[opened:opened + 1] == "(" and (_js_keyword(code, opened, "for") or _js_keyword(code, opened, "await", "for")):
        body = re.compile(r"\s*").match(code, close + 1).end()
        return opened, _js_pairs(code).get(body, len(code)) if code[body:body + 1] == "{" else _js_expression_end(code, body)
    return max(((opened, close) for opened, close in _js_around(code, at) if code[opened] == "{"), default=(-1, len(code)))


@lru_cache(maxsize=1024)
def _js_hidden(code: str, name: str, start: int) -> tuple[tuple[int, int], ...]:
    """`start`의 함수 말고 같은 이름을 다른 값으로 정한 범위들. 그 안에서 부르면 어느 것인지 모른다.

    선언은 그것을 둘러싼 블록까지다. 선언 없이 `boot = f`로 다시 담으면 그 이름을 선언한 범위, 못 찾으면 파일 전체다."""
    word = re.compile(rf"(?:\b(const|let|var|class)\s+|\b(function)\b\s*\*?\s*)?{re.escape(name)}(?![\w$])")
    others, stored, whole = [], [], (-1, len(code))
    for at in _js_declared(code, name):
        found = word.match(code, at)
        kind = found and (found.group(1) or found.group(2))
        if not kind and (_js_back(code, at) - 1 in _js_declaration_commas(code) or found is None and _js_keyword(code, at, "const|let|var")):
            kind = max(_JS_DECLARE.finditer(code, 0, at), key=re.Match.start).group()      # `var a = 1, boot = f`
        if found and re.fullmatch(r"[^;{}()]*", code[found.end():start]) and at < start:
            continue                                             # 이 함수를 담은 자리다
        if not kind:
            if not _js_shadowed(code, name, at) and _js_body(code, at) is None:      # 매개변수의 기본값과 클래스의 필드는 바깥 이름을 바꾸지 않는다
                stored.append(at)
            continue
        inside = max(((item.start, item.end) for item in _js_functions(code) if item.start <= at <= item.end and not _js_catches(code, item)), default=whole)
        around = inside if kind == "var" else _js_block(code, at - 1)
        empty = found and re.compile(r"\s*(?:[;,]|\n|$)").match(code, found.end())
        if not (empty and around[0] < start < around[1]):        # `let boot;`에 나중에 이 함수를 담았다
            others.append(around)
    for at in stored:
        others.append(max((around for around in others if around[0] < at < around[1]), default=whole))
    return tuple(others)


@lru_cache(maxsize=16)
def _js_fields(code: str) -> list[tuple[int, int, int]]:
    """(처음, 끝, 클래스 본문을 여는 자리): `class A { x = 식 }`의 식. `static`이 아니면 `A`를 만들 때 실행된다."""
    pairs, out = _js_pairs(code), []
    for body in set(_js_classes(code)) & set(pairs):
        at, first, close = body + 1, body + 1, pairs[body]
        while at < close:
            if code[at] == "=" and code[at + 1:at + 2] not in ("=", ">"):
                end = min(max(at + 1, _js_expression_end(code, at + 1, close)), close)
                if re.match(rf"\s*static\b\s*(?:[\w$#\[]|(?<={_JS_QUOTED}))", code[first:at]) is None:      # `static = 1`의 `static`은 이름이다
                    out.append((at, end, body))
                at = first = end
            else:
                if code[at] in ";}" or code[at] == "\n" and re.fullmatch(r"(?:\s*(?:static|accessor|readonly|public|private|protected)\b)*\s*", code[first:at]) is None:
                    first = at + 1
                at = pairs.get(at, at) + 1
                first = at if code[at - 1] == "}" else first
    return out


def _js_place(code: str, item: _JsFunction, name: str) -> tuple[int, frozenset[str], bool | None] | None:
    """점을 찍어 부르는 함수면 (담긴 클래스·객체를 여는 자리(없으면 -1), 담긴 곳의 이름들, 클래스면 `static`인지). `function boot() {…}`처럼 이름만으로 부르면 `None`."""
    body = _js_body(code, item.start)
    if body in _js_classes(code):
        own = re.search(rf"(?<![\w$.#])static\s+(?:(?:async|get|set|override|public|private|protected)\s+)*\*?\s*#?{_JS_NAME}\s*(?:<[^<>()]*>)?\s*$", _js_before(code, item.start, 400, body)) is not None
        return body, _js_classes(code)[body][0], own
    if body is not None:
        kept = re.search(rf"(?<![\w$.])({_JS_NAME})\s*(?::[^=;(){{}}]*)?=$", _js_before(code, _js_back(code, body), 200))
        kept = kept if _JS_VALUE_END.match(code, _js_pairs(code).get(body, len(code)) + 1) else None      # `{ go() {…} }.x`는 이 객체가 아니다
        return body, frozenset([kept.group(1)] if kept and _js_settled(code, kept.group(1)) else ()), None
    ahead = _js_before(code, item.start, 200)
    kept = re.search(rf"(?:(?<![\w$.])({_JS_NAME})(?:\s*\.\s*prototype)?|[\w$)\]])\s*\.\s*{re.escape(name)}\s*=\s*(?:async\s*)?(?:function\b[^(){{}};]*)?$", ahead)
    if kept is None:
        return None
    held = kept.group(1)
    return -1, frozenset([held] if held and (_js_settled(code, held) or not _js_declared(code, held)) else ()), None      # `exports.go = …`의 `exports`는 선언이 없다


@lru_cache(maxsize=16)
def _js_members(code: str) -> list[str] | None:
    """메서드의 이름들(정의한 만큼). 메서드를 이름으로 찾을 수 없으면 `None`이다: 이름을 읽을 수 없는 메서드(`"go"() {…}`, `[key]() {…}`)나 속성을 바꾸는 코드가 있을 때."""
    if re.search(r"(?<![\w$])(?:assign|definePropert(?:y|ies)|setPrototypeOf|Reflect|Proxy|__proto__|with)\b|(?<![\w$.])(?:this|super)\s*\[|\bprototype\s*(?:\[|=)|(?<![\w$.])delete\s[^;\n]*\bprototype\b|[\w$)\]]\s*\[[^\[\]]*\]\s*=(?![=>])", code):
        return None
    names = []
    for item in _js_functions(code):
        if item.arrow or _js_body(code, item.start) is None:
            continue
        end = _js_back(code, item.start)
        name = re.search(rf"(#?{_JS_NAME})\s*(?:<[^<>()]*>)?$", code[max(0, end - 200):end])
        if name is None or _JS_QUOTED in name.group() + code[end:item.start]:
            return None
        names.append(name.group(1))
    return names


@lru_cache(maxsize=1024)
def _js_only_member(code: str, name: str) -> bool:
    """점을 찍어 부르는 이름 `name`이 이 파일에서 한 번만 정의됐는지."""
    word = re.escape(name)
    members = _js_members(code)
    if members is None:
        return False
    return len(re.findall(rf"(?<![\w$]){word}\s*(?:=(?![=>])|:|[-+*/|&?]+=)", code)) + members.count(name) == 1


def _js_receives(code: str, at: int, name: str, place: tuple[int, frozenset[str], bool | None] | None) -> bool:
    """`at`의 `name`이 `place`에 담긴 함수를 가리키는지. 점 앞이 그 클래스·객체이거나
    그것을 `new`로 만들어 한 번만 담은 이름이어야 한다. 그 밖에는 어느 함수인지 모른다."""
    dot = _js_back(code, at)
    if code[dot - 1:dot] != ".":
        return place is None and not _js_shadowed(code, name, at)
    if place is None:
        return False
    body, names, own = place

    def made(start: int) -> int | None:
        """`start`의 식이 이 클래스를 만드는 `new 이름(…)`이면 그 끝."""
        found = _JS_NEW.match(code, start)
        if found is None or own or found.group(1) not in names or _js_shadowed(code, found.group(1), start):
            return None
        return pairs.get(found.end(), found.end() - 1) + 1 if code[found.end():found.end() + 1] == "(" else found.end()

    pairs, end = _js_pairs(code), _js_back(code, dot - 1 - (code[dot - 2:dot - 1] in ("?", "!")))
    if code[end - 1:end] == ")":                                 # `new A(…).go()`, `(new A()).go()`
        start = next((opened for opened, close in pairs.items() if close == end - 1), 0)
        before = _js_back(code, start)
        used = re.search(rf"(?<![\w$.])new\s+{_JS_NAME}\s*(?:<[^<>()]*>)?$", code[max(0, before - 200):before])
        if used is not None:
            return made(max(0, before - 200) + used.start()) == end
        inside = made(start + 1)
        return inside is not None and _js_back(code, end - 1) == _js_back(code, inside) and re.search(r"[\w$)\]]", code[before - 1:before]) is None
    found = re.search(rf"(?<![\w$#])({_JS_NAME})$", code[max(0, end - 100):end])
    if found is None or code[_js_back(code, end - len(found.group())) - 1:][:1] == ".":
        return False
    held = found.group(1)
    if held == "this":                                           # `this`를 정하는 가장 안쪽 함수가 같은 클래스·객체의 같은 쪽 메서드일 때만
        around = [item for item in _js_functions(code) if not item.arrow and item.start <= at <= item.end
                  and not _js_catches(code, item)]
        inner = max(around, key=lambda item: item.start, default=None)
        return inner is not None and body >= 0 and _js_body(code, inner.start) == body and _js_place(code, inner, "")[2] == own
    if _js_shadowed(code, held, at):
        return False
    if held in names:
        return own is not False                                  # `static`이 아니면 `A.go`에는 없다
    if not _js_settled(code, held):
        return False
    kept = re.compile(rf"(?:(?:const|let|var)\s+)?{re.escape(held)}\s*(?::[^=;(){{}}]*)?=(?![=>])").match(code, _js_stored(code, held)[0])
    last = made(kept.end()) if kept else None
    return last is not None and _JS_VALUE_END.match(code, last) is not None      # 식이 여기서 끝난다


@lru_cache(maxsize=16)
def _js_called(code: str, fake: frozenset[str]) -> frozenset[int]:
    """이 파일에서 불리는 함수의 자리. 불리는 코드에서 부르는 함수를 더 늘지 않을 때까지 넓힌다."""
    functions = _js_functions(code)
    starts, owners = {item.start for item in functions}, {item.start: _js_owner(code, item, fake) for item in functions}
    places = {item.start: _js_place(code, item, owners[item.start][0]) for item in functions if owners[item.start][0]}
    kinds = [(owners[start][0], place) for start, place in places.items()]
    calls: dict[int, list[list[int]]] = {}                       # 함수의 자리 → 부르는 자리마다, 그 자리를 품은 함수들
    for start, place in places.items():
        name, always = owners[start]
        if always or not name.startswith("new ") and kinds.count((name, place)) > 1:      # 같은 곳에 이름이 같은 것이 둘이면 어느 쪽을 부르는지 모른다
            continue
        if place is not None and not name.startswith("new ") and (
                not _js_only_member(code, name) or place[2] is None and "..." in code[place[0]:_js_pairs(code).get(place[0], 0)]):
            continue                                             # 어느 것을 부르는지 모른다. `{ go() {…}, ...다른것 }`도 같다
        if name.startswith("new "):
            for use in islice(re.finditer(rf"(?<![\w$.])new\s+({'|'.join(map(re.escape, name[4:].split('|')))})(?![\w$])(?!\s*[.\[])", code), 200):
                if not _js_in_template(code, use.start()) and not _js_shadowed(code, use.group(1), use.start()):
                    calls.setdefault(start, []).append(_js_holders(code, use.start()))
            continue
        hidden = _js_hidden(code, name, start) if place is None else ()
        for use in islice(re.finditer(rf"(?<![\w$]){re.escape(name)}\s*(?:(?:\?\.\s*)?(?:<[^<>()]*>\s*)?(\()|\.\s*(call|apply)\b|(?=[,)]))", code), 200):
            if _js_in_template(code, use.start()) or not _js_receives(code, use.start(), name, place):
                continue
            if place is not None and ("?." in use.group() or use.group(2)):      # `a.boot?.()`는 없으면 건너뛰고, `a.boot.call(b)`는 `this`를 바꾼다
                continue
            if any(first <= use.start() <= last for first, last in hidden):
                continue
            if use.start(1) not in starts if use.group(1) else use.group(2) or _js_passed(code, use.start(), fake):
                calls.setdefault(start, []).append(_js_holders(code, use.start()))
    called = {start for start, (_, always) in owners.items() if always}
    for body in {body for *_, body in _js_fields(code)}:         # `class A { x = 식 }`의 식은 `A`를 만드는 곳이 불릴 때 실행된다
        names, now = _js_classes(code)[body]
        called |= {body} if now else set()
        for use in islice(re.finditer(rf"(?<![\w$.])new\s+({'|'.join(map(re.escape, sorted(names)))})(?![\w$])(?!\s*[.\[])", code), 200 if names else 0):
            if not _js_in_template(code, use.start()) and not _js_shadowed(code, use.group(1), use.start()):
                calls.setdefault(body, []).append(_js_holders(code, use.start()))
    while True:
        more = {start for start, uses in calls.items() if start not in called and any(called.issuperset(around) for around in uses)}
        if not more:
            return frozenset(called)
        called |= more


def _js_in_template(code: str, at: int) -> bool:
    """`at`이 템플릿의 `${…}`(`_JS_HOLE`로 적은 것) 안인지. `logger?.info(`${…}`)`처럼 건너뛸 수 있어 실행된다고 보지 않는다."""
    return any(code[opened - 1:opened + 1] == _JS_HOLE for opened, _ in _js_around(code, at))


def _js_holders(code: str, at: int) -> list[int]:
    """`at`을 품은 함수들의 자리. 클래스의 필드 안이면 그 클래스 본문의 자리도 넣는다."""
    return [item.start for item in _js_functions(code) if item.start <= at <= item.end] + [body for first, last, body in _js_fields(code) if first <= at < last]


def _js_reached(code: str, at: int, fake: frozenset[str]) -> bool:
    """`at`을 품은 함수가 모두 이 파일에서 불리는지. 만들거나 내보내기만 한 함수 안의 코드는 실행된다고 볼 수 없다."""
    return _js_called(code, fake).issuperset(_js_holders(code, at))


def _js_passed(code: str, at: int, fake: frozenset[str]) -> bool:
    """`at`의 이름을 `promise.then(이름)`처럼 받은 함수를 부르는 곳에 넘기는지."""
    around = max(_js_around(code, at), default=None)
    return (around is not None and code[around[0]] == "(" and _js_runs(code, around[0], fake) and re.fullmatch(r"[\w$.\s]*", code[around[0] + 1:at]) is not None
            and all(item.start != around[0] for item in _js_functions(code)))


def _js_expression_end(code: str, start: int, most: int = 400) -> int:
    """`이름 => 식`의 식이 끝나는 자리. 너무 길면 파일 끝까지로 본다."""
    pairs, index, last = _js_pairs(code), start, ""
    for _ in range(most):
        char = code[index:index + 1]
        if char in ("", *",;)]}") or char == "\n" and last not in ("", *"=+-*/%?:&|<>!.") and re.match(r"\s*[\w$@]", code[index:index + 200]):
            return index
        last = last if char.isspace() else char
        index = pairs.get(index, index) + 1
    return len(code)


def _js_is_web(files: _Files, base: str, text: str, code: str, name: str, start: int, web: set[str], before: int | None = None) -> bool:
    """`name`과 그 뒤 `start`부터 이어지는 `.set(…)`의 값이 웹 객체인지. `before`를 주면 그 자리 앞까지만 본다."""
    steps = [step for step in _js_chain(code, start)[0] if before is None or step[0] < before]
    if any(first <= start <= last for first, last in _js_parameters(code).get(name, ())):
        return False                                             # 바깥의 같은 이름이 아니라 함수가 받은 값이다
    if name == "require":
        match = _JS_REQUIRED.match(text, start)
        theirs = _js_module_web(files, base, match.group(1)) if match else set()
        if theirs is not None and steps and steps[0][1] in theirs:       # 모듈이 그 이름으로 내보낸 웹 객체
            steps = steps[1:]
        elif theirs is not None and "default" not in theirs:
            return False
    elif steps and f"{name}.{steps[0][1]}" in web:               # `import * as h`의 `h.app`
        steps = steps[1:]
    elif name not in web:
        return False
    return all(member in _JS_WEB_MEMBERS or called is not None and (member in _JS_WEB_CALLS or member in _JS_ROUTES and _js_several(text, code, *called))
               for _, member, called in steps)


def _js_parts(code: str, start: int, end: int) -> list[tuple[int, int]]:
    """`start`~`end`를 가장 바깥의 쉼표로 나눈 (처음, 끝)들. 안쪽 괄호의 쉼표에서는 나누지 않는다."""
    pairs, cuts, index = _js_pairs(code), [start], start
    while index < end:
        if code[index] == ",":
            cuts.append(index + 1)
        index = pairs.get(index, index) + 1
    return [(first, last - 1) for first, last in zip(cuts, [*cuts[1:], end + 1])]


def _js_several(text: str, code: str, start: int, end: int) -> bool:
    """괄호 안 `start`~`end`에 인자가 둘 이상 있는지. 안쪽 괄호와 끝의 쉼표, 주석은 세지 않고, `...목록`이 있으면 모른다."""
    parts = [(code[first:last], _JS_COMMENT.sub("", text[first:last])) for first, last in _js_parts(code, start, end)]
    return sum(bool(shown.strip() or raw.strip()) for shown, raw in parts) > 1 and not any(shown.lstrip().startswith("...") for shown, _ in parts)


@lru_cache(maxsize=16)
def _js_pairs(code: str) -> dict[int, int]:
    """여는 괄호의 자리 → 닫는 괄호의 자리."""
    pairs: dict[int, int] = {}
    waiting: list[int] = []
    for index, char in enumerate(code):
        if char in "([{":
            waiting.append(index)
        elif char in ")]}" and waiting:
            pairs[waiting.pop()] = index
    return pairs


def _js_chain(code: str, start: int) -> tuple[list[tuple[int, str, tuple[int, int] | None]], int]:
    """이름 바로 뒤 `start`부터 이어지는 `.set(…).listen(…)`의 ([이름의 자리, 이름, 불렀으면 괄호 안의 처음과 끝], 끝난 자리).

    `["이름"]`으로 꺼낸 것은 이름이 `[`이다. `create<App>(…)`의 형식 인자는 건너뛴다."""
    pairs, steps = _js_pairs(code), []
    while len(steps) < 200:
        after = _JS_STEP.match(code, start)
        if after is None or after.group(2) and after.start(2) not in pairs:
            break
        start = after.end() if after.group(1) else pairs[after.start(2)] + 1
        if after.group(1):
            opened = _JS_CALL.match(code, start)
            close = pairs.get(opened.end() - 1) if opened else None
            steps.append((after.start(1), after.group(1), (opened.end(), close) if opened and close is not None else None))
            start = opened.end() - 1 if opened else start
        elif after.group(2) == "[":
            steps.append((after.start(2), "[", None))
    return steps, start


@lru_cache(maxsize=16)
def _js_declaration_commas(code: str) -> frozenset[int]:
    """`const a = 1, app = express(), b;`에서 변수를 나누는 쉼표의 자리."""
    pairs, out = _js_pairs(code), set()
    for match in _JS_DECLARE.finditer(code):
        index, last = match.end(), ""
        while index < len(code):
            char = code[index]
            if char in ";)]}" or char.isalpha() and _JS_DECLARE.match(code, index):
                break
            if char == "\n" and last not in ("", *",=+-*/%?:&|<>!(") and re.match(r"\s*[\w$@]", code[index:index + 200]):
                break                                            # 세미콜론 없이 끝난 줄
            if char == ",":
                out.add(index)
            if char in "([{":
                index = pairs.get(index, len(code))
                char = ")"
            last = last if char.isspace() else char
            index += 1
    return frozenset(out)


def _js_whole(code: str, start: int) -> bool:
    """이름 바로 뒤 `start`에서 식이 끝나는지. `app ? worker : app`처럼 이어지면(다음 줄이어도) 값이 무엇인지 모른다."""
    return _js_ends(code, _js_chain(code, start)[1])


def _js_ends(code: str, end: int) -> bool:
    """`end`에서 식이 끝나는지."""
    after = end + len(re.compile(r"\s*").match(code, end).group())      # type: ignore[union-attr]
    following = code[after:after + 1]
    return (following in ("", ";", "}") or following == "," and after in _js_declaration_commas(code)
            or "\n" in code[end:after] and re.match(r"[\w$@]", following) is not None)


def _js_returns_web(files: _Files, base: str, text: str, code: str, start: int, web: set[str]) -> bool:
    """`{` 다음 자리 `start`부터의 함수 본문이 웹 객체만 돌려주는지. `if` 같은 블록의 `return`도 보고, 안쪽 함수의 것은 뺀다."""
    opened, parens, last, own = [True], [], 0, []                # opened: 이 함수의 코드인지. last: 방금 닫힌 `(`의 자리
    for index in range(start, len(code)):
        char = code[index]
        if char == "(":
            parens.append(index)
        elif char == ")":
            last = parens.pop() if parens else 0
        elif char == "{":
            before = code[max(start, index - 40):index].rstrip()
            control = not before.endswith(")") or re.search(r"\b(?:if|for|while|switch|catch|with|await)\s*$", code[max(start, last - 40):last])
            opened.append(opened[-1] and not before.endswith("=>") and bool(control))
        elif char == "}":
            opened.pop()
            if not opened:
                break
        own.append(char if opened[-1] else " ")
    returned = list(re.finditer(rf"\breturn\b\s*(?:await\s+)?(?:new\s+)?({_JS_NAME})?", "".join(own)))
    return bool(returned) and all(match.group(1) and _js_is_web(files, base, text, code, match.group(1), start + match.end(), web)
                                  and _js_whole(code, start + match.end()) for match in returned)


def _js_web(files: _Files, path: str) -> tuple[str, str, set[str], set[str]]:
    """(본문, 주석·문자열을 가린 본문, 웹 프레임워크나 `http`에서 온 이름, 그런 것과 이어져 있지만 확인하지 못한 이름까지).

    `h.app`처럼 점이 든 이름은 모듈 `h`에서 꺼낸 `app`이다."""
    text, code, _ = _js_read(files, path)
    base = Path(path).parent.as_posix()
    web: set[str] = set()
    maybe: set[str] = set()
    other: set[str] = set()
    whole, unused = code, (char for char in map(chr, range(0xDC00 - 0x800 - 1, 0xAC00, -1)) if char.isidentifier() and char not in text)
    for match in _JS_BINDING.finditer(text):
        closed = re.compile(r"\s*\)").match(whole, match.end()) if match.group(1) else None
        entire = match.group(3) or closed and _js_chain(whole, closed.end())[1] == closed.end() and _js_whole(whole, closed.end())
        if entire and not whole[match.start()].isspace():          # `require("./h").worker`에서 꺼낸 것은 모듈이 내보낸 이름이 아니다
            theirs = _js_module_web(files, base, match.group(2) or match.group(4))
            for name, local in _js_bound(match.group(1) or match.group(3)):
                if theirs is None or name in theirs:
                    web.add(local)
                elif name not in ("*", "default"):               # 웹 객체를 담은 바깥의 같은 이름을 가릴 수 있다
                    around = _js_block(whole, match.start())
                    if around[0] >= 0 and re.match(r"\s*(?:const|let)\b", match.group()):
                        renamed = next(unused) + local[1:]       # 그 블록에서만 쓰는, 길이가 같은 다른 이름으로 바꿔 바깥 이름과 섞이지 않게 한다
                        for use in re.compile(rf"(?<![\w$]){re.escape(local)}(?![\w$])").finditer(code, *around):
                            ahead = code[_js_back(code, use.start()) - 1]
                            if ahead not in ".#" and not (ahead in "{," and re.compile(r"\s*:").match(code, use.end())):      # 속성 이름은 그대로 둔다
                                code = code[:use.start()] + renamed + code[use.end():]
                        maybe.add(renamed)
                    else:
                        other.add(local)
                else:                                            # 통째로 받은 것. `export`한 이름은 `* as h`의 `h.이름`과 같다
                    web |= {f"{local}.{shown[2:]}" for shown in theirs if name == "*" and shown.startswith("*.")}
                    maybe |= {f"{local}.{shown}" for shown in theirs if not shown.startswith("*.")}
    maybe |= web
    other |= {match.group(1) or match.group(2) for match in _JS_OTHER_VALUE.finditer(code)}
    other |= {name for name in re.findall(rf"(?<![\w$.#])class\s+({_JS_NAME})|(?<![\w$.])({_JS_NAME})(?:\s*{_JS_STORES}|[^\S\n]*(?:\+\+|--))|{_JS_BEFORE_STEP}({_JS_NAME})(?!\s*[.\[])|\bfor\s*(?:await\s*)?\(\s*({_JS_NAME})\s+(?:of|in)\b", code) for name in name if name}
    for opened, close, names in _js_unpacked(code):
        required = _js_keyword(code, opened, "const|let|var") and _JS_FROM_REQUIRE.match(code, close + 1)
        other |= names - web if required else names
    for _ in range(2):                                           # 함수가 돌려준 객체를 다시 이름에 담는 것까지
        web = _held({name for name in web if not name.startswith("!") and name.split(".")[0] not in other}, other, False, False)
        for match in _JS_ASSIGNMENT.finditer(code):
            source = _js_is_web(files, base, text, code, match.group(2), match.end(), web) and _js_whole(code, match.end())
            web = {name for name in web if not name.startswith(match.group(1) + ".")}
            web = _held(web, {match.group(1)}, source, match.group(2) in ("null", "undefined"))
            if source or _js_maybe_web(files, base, text, code, match.group(2), match.end(), maybe):
                maybe.add(match.group(1))
        for match in _JS_FUNCTION.finditer(code):
            if _js_returns_web(files, base, text, code, match.end(), web):
                web.add(match.group(1) or match.group(2))
                maybe.add(match.group(1) or match.group(2))
    return text, code, web, maybe


def _js_rewired(code: str, web: set[str]) -> bool:
    """웹 객체의 `listen`을 바꿀 수 있는 코드가 있는지: `app.listen = …`, `app[이름] = …`, `Object.assign(app, …)`."""
    word = "|".join(re.escape(name) for name in sorted(web) if "." not in name and not name.startswith("!")) or "(?!)"
    return re.search(rf"\.\s*(?:listen|createServer)\s*=(?![=>])|(?<![\w$.])(?:{word})\s*{_JS_INDEX}\s*=(?![=>])"
                     rf"|(?<![\w$])(?:assign|definePropert(?:y|ies)|setPrototypeOf)\s*\(\s*(?:{word})\s*,", code) is not None


def _js_surely(text: str, code: str, start: int) -> bool:
    """`start`의 `module.exports… = …`이 파일을 읽을 때 반드시 실행되는 문장인지. 블록·조건·`&&` 안이거나 앞에 함수 밖의 `return`·`throw`가 있으면 모른다."""
    start -= len(re.search(r"(?:(?<![\w$.])exports\s*=\s*)?$", code[max(0, start - 200):start]).group())      # type: ignore[union-attr]
    before = _js_back(code, start)
    ended = code[:before][-1:] in ("", ";", "}")
    if not ended and "\n" in code[before:start]:                 # 세미콜론 없이 줄로 끝난 문장
        opened = {close: first for first, close in _js_pairs(code).items()}
        if _JS_QUOTED in code[before:start]:                     # 문자열로 끝난 줄
            ended = "\n" in code[before:start].rpartition(_JS_QUOTED)[2]
        elif any(match.group(1) and "\n" in code[before + match.end():start] for match in re.finditer(r"//[^\n]*|/\*.*?\*/|(`(?:\\.|[^`\\])*`)", text[before:start], re.S)):
            ended = True                                         # 백틱 문자열로 끝난 줄
        elif code[before - 1] == ")":
            ended = not _js_control(text, code, before - 1, opened)
        else:
            ended = _js_stepped(text, code, before, opened) or _JS_NUMBER_DOT.search(code, max(0, before - 40), before) is not None or re.match(
                r"[\w$\]]", code[before - 1]) is not None and not _js_keyword(code, before, "else|do|typeof|void|delete|new|await|yield|throw|case|in|of|instanceof")
    if not ended or any(_js_around(code, start)):
        return False
    functions = [item for item in _js_functions(code) if not _js_catches(code, item)]      # `catch (e) { throw e; }`는 파일을 읽을 때 실행된다
    leaves = re.finditer(r"(?<![\w$.#])(?:return|throw)(?![\w$])(?!\s*:)", code[:start])     # `{ throw: false }`는 속성 이름이다
    return all(any(item.start <= match.start() <= item.end for item in functions) for match in leaves)


def _js_exports_moved(text: str, code: str) -> set[str] | None:
    """CommonJS로 내보내는 값 가운데 따로 바꾼 이름들. 어느 이름을 바꿨는지 모르면 `None`이다.

    `exports`가 나오는 자리를 모두 보고 아는 모양만 인정한다: `module.exports = 값` 한 번, `exports.이름 = 값`, 읽기만 하는 것, TypeScript가 만드는 것.
    괄호로 감싸거나 `this`로 적어도 같은 자리로 본다."""
    moved: set[str] = set()
    pairs, stores = _js_pairs(code), re.compile(rf"\s*(?:=(?![=>])|{_JS_STORES})|[^\S\n]*(?:\+\+|--)")
    if len(_JS_EXPORT_WHOLE.findall(code)) > 1 or re.search(r"(?<![\w$.])module\s*\[|(?<![=!])=\s*module(?![\w$]|\s*\.)|[(,]\s*module\s*[,)]", code):
        return None
    opening = {close: opened for opened, close in pairs.items()}
    for match in re.finditer(r"(?<![\w$.])this(?![\w$])|" + _JS_EXPORTS.pattern, code):
        bare = match.group() == "this"                           # 함수 밖의 `this`는 `exports`다
        if bare and not (all(item.arrow or _js_catches(code, item) for item in _js_functions(code) if item.start <= match.start() <= item.end)
                         and not any(opened in _js_classes(code) for opened, _ in _js_around(code, match.start()))):
            continue
        after = re.compile(r"\s*").match(code, match.end()).end()
        key = re.compile(rf"\.\s*({_JS_NAME})").match(code, after)
        first, last = match.start(), key.end() if key else pairs.get(after, after) + 1 if code[after:after + 1] == "[" else match.end()
        wrapped = False                                          # `(exports.app)`처럼 감싼 괄호까지가 한 자리다
        while (closed := re.compile(r"\s*\)").match(code, last)) and opening.get(closed.end() - 1) == _js_back(code, first) - 1:
            first, last, wrapped = opening[closed.end() - 1], closed.end(), True
        ahead = _js_before(code, _js_back(code, first), 200)
        if match.group(1) not in (None, "module.") or re.search(
                r"(?:(?<![\w$.])delete|(?<![\w$.])for\s*(?:await\s*)?\()$", ahead) or ahead.endswith(("++", "--")) and not _js_stepped(text, code, _js_back(code, first), opening) or any(
                opened < match.start() < close and not _js_keyword(code, opened, "const|let|var") for opened, close, _ in _js_unpacked(code)):
            return None
        if key or code[after:after + 1] == "[":
            stored = stores.match(code, last)
            if stored and (bare or wrapped or key is None or stored.group().strip() != "=" or key.group() != "." + key.group(1)) or re.search(
                    r"(?<![\w$])(?:assign|definePropert(?:y|ies)|setPrototypeOf|set|deleteProperty)\s*\($", ahead):
                return None
        elif bare:
            if not re.compile(r"\s*&&").match(code, last):       # TypeScript의 `(this && this.__importDefault) || …`
                return None
        elif code[after:after + 1] == "=" and code[after + 1:after + 2] not in ("=", ">"):
            if match.group(1) is None and not re.compile(r"=\s*module\.exports(?![\w$]|\s*[.\[])").match(code, after) and not re.search(r"(?<![\w$.])module\.exports\s*=$", ahead):
                return None
        elif call := re.compile(r"""\s*,\s*["']([\w$]+)["']\s*,""").match(text, match.end()):      # `Object.defineProperty(exports, "__esModule", …)`는 그 이름만 바꾼다
            moved.add(call.group(1))
        elif re.search(r"(?<![\w$.])(?:module\.)?exports\s*=$", ahead):
            if not _js_whole(code, match.end()):                 # `module.exports = exports || {}`
                return None
        elif not re.search(r"(?<![\w$.])(?:typeof|__exportStar\s*\(\s*require\s*\([^()]*\)\s*,)$", ahead):
            return None
    return moved


def _js_web_names(files: _Files, path: str) -> set[str]:
    """다른 파일이 가져다 쓸 수 있는 웹 객체의 이름. `module.exports = 이름`·`export default 이름`은 `default`.
    ES 모듈의 `export`로 내보낸 것은 `*.이름`으로도 적는다(`import * as h`로 받아도 같은 객체다)."""
    text, code, web, _ = _js_web(files, path)
    if _js_read(files, path)[2] is not None or _js_rewired(code, web):      # 내보내는 줄이 코드인지 확실하지 않다
        return set()
    base, out, named, lost = Path(path).parent.as_posix(), set(), set(), set()

    def is_web(match: re.Match[str], name: str) -> bool:
        return _js_is_web(files, base, text, code, name, match.end(), web) and _js_whole(code, match.end())

    for match in _JS_EXPORT_DEFAULT.finditer(code):
        if is_web(match, match.group(1)):
            out |= {"default", "*.default"} if match.group().startswith("export") else {"default"}
    same = re.search(r"(?<![\w$.])module\.exports\s*=\s*exports(?![\w$]|\s*[.\[=])", code)      # 두 이름이 처음부터 같은 객체다
    whole = [match.end() for match in _JS_EXPORT_WHOLE.finditer(code) if not same]
    joined = [match.end() for match in re.finditer(r"(?<![\w$.])exports\s*=(?![=>])", code)]
    apart = whole and not joined                                 # `module.exports = …`가 있으면 `exports.app = …`은 내보내지 않는 객체에 담는다
    surely = whole and _js_surely(text, code, next(match.start() for match in _JS_EXPORT_WHOLE.finditer(code)))
    fresh = apart and surely and re.compile(r"\s*(?:[{\[]|(?:new|function|class)(?![\w$]))").match(code, whole[-1])      # 새로 만든 객체다. `exports.me`에서 꺼낸 값은 원래 객체일 수 있다
    runs = _js_functions(code) if whole else []
    first = re.compile(r"\s*(?=\{)").match(code, whole[-1]) if whole else None      # `{ app }`처럼 이름이 다 적힌 객체인지. 아니면 다른 `app`이 이미 들어 있을 수 있다
    plain = first and "..." not in (body := code[first.end():_js_pairs(code).get(first.end(), first.end()) + 1]) and "[" not in body and _js_ends(code, first.end() + len(body))
    for match in _JS_EXPORT_NAME.finditer(code):
        short = code[match.start() - 1:match.start()] != "."
        if is_web(match, match.group(2)) and not (short and apart) and match.start() > max(whole + (joined if short and whole else []), default=-1) and (      # 통째로 바꾸기 전에 담은 것은 버려진다
                not whole or plain or _js_surely(text, code, match.start() if short else match.start() - len("module."))):
            out.add(match.group(1))
            named.add(match.start())
    for match in _JS_EXPORT_LIST.finditer(code):
        es_module = match.group(1) is not None
        if es_module:
            out |= {shown for local, name in _js_bound("{" + match.group(1) + "}") if local in web for shown in (name, "*." + name)}
            continue
        if not _js_ends(code, match.end()):                      # `module.exports = { app } && other`, `{ app }.saved`
            continue
        listed: dict[str, bool] = {}                             # 적힌 순서대로. 같은 이름은 뒤의 것이다
        for first, last in _js_parts(code, match.start(2), match.end(2)):
            part = re.fullmatch(rf"\s*({_JS_NAME})\s*(?::\s*({_JS_NAME})\s*|(:).*)?", code[first:last], re.S)
            if part and _JS_QUOTED not in code[first:last].partition(":")[0]:
                listed[part.group(1)] = part.group(3) is None and (part.group(2) or part.group(1)) in web
            elif code[first:last].strip():                       # `...other`나 `[key]: 값`은 앞의 이름을 바꿀 수 있다
                listed = dict.fromkeys(listed, False)
        out |= {name for name, is_server in listed.items() if is_server}
        lost |= {name for name, is_server in listed.items() if not is_server}
    for match in _JS_EXPORT_DECLARATION.finditer(code):
        if match.group(1) in web:
            out |= {match.group(1), "*." + match.group(1)}
    moved = _js_exports_moved(text, code)                        # CommonJS는 내보내는 값을 나중에 바꿀 수 있다
    lost |= moved or set()
    for match in _JS_EXPORT_KEY.finditer(code):
        dropped = surely and match.start() < whole[-1] and not any(item.start <= match.start() <= item.end for item in runs)      # 통째로 바꾸기 전에 끝난 대입
        if match.group("empty") is None and not dropped and not (fresh and match.group(1) is None) and match.start() + len(match.group(1) or "") not in named:
            lost.add(match.group(2))
    return {name for name in out if name.startswith("*.") or "*." + name in out or moved is not None and name not in lost}


def _node_serve_line(files: _Files, path: str) -> tuple[int | None, bool]:
    """(`.listen(`·`createServer(`를 부르는 줄, 확실한지). 부르는 객체가 웹 프레임워크나 `http`에서 와야 한다.

    `server.setTimeout(1).listen(1)`처럼 그런 객체에서 시작했지만 값을 확인하지 못한 줄은 후보의 근거로 돌려준다.
    `if (0)`·`a || b()`·`throw` 뒤처럼 실행 흐름을 계산해야 아는 것은 보지 않는다. 그런 자리의 줄도 실행된다고 본다."""
    text, code, web, maybe = _js_web(files, path)
    unsure, fake = None, _js_fake(files, path, text, code)
    base, opening = Path(path).parent.as_posix(), {close: start for start, close in _js_pairs(code).items()}
    for match in NODE_WEB_ENTRY_CODE.finditer(code):
        start = match.start()
        while start > 0 and code[start - 1] not in ";{}=" and not (code[start - 1] == "\n" and not re.match(r"\s*\.", code[start:match.end()])):
            start = opening[start - 1] if code[start - 1] in ")]" and start - 1 in opening else start - 1
        head = re.match(rf">?\s*(?:(?:await|return|void|new)\s+)*({_JS_NAME})", code[start:match.end()])
        if head is None:
            continue
        after = start + head.end()
        own = head.group(1) == "createServer" or any(at in (match.start(), match.start() + 1) for at, *_ in _js_chain(code, after)[0])
        if not own:                                              # `app && worker.listen()`은 다른 객체다
            continue
        line = text.count("\n", 0, match.start()) + 1
        if _js_is_web(files, base, text, code, head.group(1), after, web, before=match.start()) and _js_reached(code, match.start(), fake) and not _js_in_template(code, match.start()):
            return line, _js_read(files, path)[2] is None and not _js_rewired(code, web)      # 부르지 않는 함수 안의 줄은 아래에서 후보로 남는다
        if unsure is None and _js_maybe_web(files, base, text, code, head.group(1), after, maybe):
            unsure = line
    return unsure, False


def _node_options(files: _Files) -> str:
    """Dockerfile 마지막 단계에 적용되는 `NODE_OPTIONS`. `FROM <앞 단계>`면 그 값을 물려받고, 다시 적으면 나중 것이다."""
    stages: dict[str, str] = {}
    name, value = "", ""
    for instruction, args, _, _ in dockerfile_instructions(files.text("Dockerfile") or ""):
        if instruction == "FROM":
            tokens = [token.lower() for token in args.split() if not token.startswith("--")]
            value = stages.get(tokens[0], "") if tokens else ""
            name = tokens[2] if len(tokens) >= 3 and tokens[1] == "as" else ""
        elif instruction == "ENV":
            first, *rest = args.split(None, 1) or [""]
            pairs = _ENV_PAIR.findall(args) if "=" in first else [(first, "".join(rest))]      # `ENV 이름 값`은 줄 끝까지가 값이다
            value = next((re.sub(r"[\"'\\]", "", given) for key, given in reversed(pairs) if key == "NODE_OPTIONS"), value)
        stages[name] = value
    return value


def _preloads(files: _Files, way: _Way) -> bool:
    """Node가 시작 파일보다 먼저 읽는 파일이 있을 수 있는지(`node -r ./x.js`, `--env-file`, `ENV NODE_OPTIONS=--require=./x.js`)."""
    words = program_argv(way.argv)[1:]
    script = next((n for n, word in enumerate(words) if not word.startswith("-") and (n == 0 or not words[n - 1].startswith("-") or "=" in words[n - 1])),
                  len(words))
    docker = _node_options(files) if any(item["path"] == "Dockerfile" for item in way.proof) else ""
    return "$" in docker or any(_PRELOAD.search(item) for item in [*words[:script], docker])


def _server_command(argv: list[str], framework: str | None) -> bool:
    """실행하는 프로그램 바로 뒤의 하위 명령만 본다. 스크립트에 넘긴 인자(`python job.py flask run`)는 명령이 아니다."""
    words = program_argv(argv)
    for runner in _RUNNERS:
        if words[:len(runner)] == runner:
            words = words[len(runner):]
    if words and _PYTHON_PROGRAM.fullmatch(words[0].rsplit("/", 1)[-1]):
        words = words[1:]
        while words[:1] and words[0] in ("-u", "-B", "-O", "-OO", "-I", "-E"):
            words = words[1:]
        if words[:1] == ["-m"]:
            words = words[1:]
        elif not words or words[0].rsplit("/", 1)[-1] != "manage.py":
            return False
    if not words:
        return False
    program, rest = words[0].rsplit("/", 1)[-1], words[1:]
    while program == "flask" and rest and rest[0].startswith("-"):
        rest = rest[2:] if rest[0] in _FLASK_VALUE_OPTIONS else rest[1:]
    return bool(rest) and framework is not None and _SERVER_COMMANDS.get((program, rest[0])) == framework


def _guessed_server_line(files: _Files, runtime: str, path: str) -> dict[str, Any] | None:
    """시작 명령을 모를 때 진입 파일로 짐작한 것의 근거. D-132와 같은 기준이다."""
    text = files.text(path) or ""
    if runtime == "python":
        line = next((line for module, line in _python_imports(text) if _is_web(module)), None)
        return evidence(path, line) if line else None
    if runtime == "node":
        match = NODE_WEB_ENTRY_CODE.search(_js_code(text)[1])
        return evidence(path, text.count("\n", 0, match.start()) + 1) if match else None
    return _spring_web(files)


def _spring_web(files: _Files) -> dict[str, Any] | None:
    return next((proof for group, artifact, proof in _java_dependencies(files) if (group, artifact) in SPRING_WEB_SERVER_COORDS), None)


def _serves(files: _Files, runtime: str, way: _Way, framework: str | None) -> tuple[Proof, bool]:
    """(이 방법으로 시작하면 서버가 뜬다는 근거 줄, 확실한지)."""
    if way.module:                                               # `uvicorn 모듈:객체`는 그 자체가 서버다
        return way.proof + way.lines, way.sure_module
    sure = not way.replaced and not (runtime == "node" and _preloads(files, way))
    if _server_command(way.argv, framework):
        return way.proof, sure
    if way.path is None:
        return [], False
    if runtime == "java":
        web = _spring_web(files)
        return (way.proof + way.lines + [web], True) if web else ([], False)
    line, known = _python_serve_line(files, way.path) if runtime == "python" else _node_serve_line(files, way.path)
    return (way.proof + way.lines + [evidence(way.path, line)], sure and known) if line else ([], False)


def _compiled_source(files: _Files, argv: list[str]) -> Proof:
    """`node dist/index.js`를 만든 TypeScript 원본으로 보이는 파일의 서버 코드 줄. 빌드가 어느 설정과 원본을 썼는지는 파일만으로
    확정할 수 없어, 에이전트가 볼 자리로만 쓴다."""
    program, config = program_argv(argv), files.text("tsconfig.json") or ""
    folder = _OUT_DIR.search(config)
    if folder is None or len(program) < 2 or program[0].rsplit("/", 1)[-1] not in ("node", "nodejs"):
        return []
    match = re.search(rf"(?:^|/){re.escape(folder.group(1))}/(.+)$", program[1])
    if match is None or ".." in match.group(1):
        return []
    stem = re.sub(r"\.js$", "", match.group(1))
    found = [path for path in dict.fromkeys((f"src/{stem}.ts", f"{stem}.ts")) if files.first(path)]
    line = _node_serve_line(files, found[0])[0] if len(found) == 1 else None
    return [evidence("tsconfig.json", config.count("\n", 0, folder.start(1)) + 1), evidence(found[0], line)] if line else []


def _is_server(files: _Files, runtime: _Runtime, ways: list[_Way], guessed: str | None, framework: dict[str, Any],
               static: str | None) -> dict[str, Any]:
    """시작하는 방법이 모두 서버를 띄울 때만 확정한다."""
    name = runtime.name or ""
    if ways:
        shown = [_serves(files, name, way, framework["value"]) for way in ways]
        proofs = [item for proof, _ in shown for item in proof]
        if runtime.settled and all(sure for _, sure in shown):
            return field("confirmed", True, _unique(proofs))
    else:
        line = _guessed_server_line(files, name, guessed) if guessed else None
        if line:
            return field("confirmed", True, [line])
        proofs = []
    compiled = [item for way in ways if (lines := _compiled_source(files, way.argv)) for item in way.proof + lines] if name == "node" else []
    if compiled and not proofs:                                  # 확인할 자리가 빌드 원본뿐이다
        return _candidates({True: _unique(compiled)}, "compiled_entry_unverified")
    hints = proofs + compiled or [item for c in ([framework] if framework["status"] == "confirmed" else framework["candidates"]) for item in c["evidence"]]
    if hints:
        return _candidates({True: _unique(hints)}, "server_code_unverified")
    if static:
        return _candidates({False: [evidence(static, 1)]}, "static_site")
    return field("unknown", reason="no_server_evidence")


def _unique(proofs: Proof) -> Proof:
    return [item for index, item in enumerate(proofs) if item not in proofs[:index]]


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
            answers.append(None if same and len(actual) < len(wanted) else same)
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
    if any(_runs_on(runtime, value, tag) is False for value in declared for tag in image):       # 합치기 전의 선언과 하나씩 대조한다
        return _candidates({**image, **declared}, "conflicting_evidence")
    declared = _settled(declared)
    if odd:
        return _candidates(declared, "unsupported_version_format") if declared else field("unknown", reason="unsupported_version_format")
    if len(declared) == 1 and any(_runs_on(runtime, value, tag) is None for value in declared for tag in image):
        return _candidates({**image, **declared}, "docker_tag_unverified")       # `node:20`이 `20.11.x`인지 태그로는 모른다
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
    errors = list(start["errors"])
    files = _Files(root, errors)
    runtime = _Runtime(files, start)

    if runtime.name not in _SUPPORTED:
        names = [name for name in runtime.names if name in _SUPPORTED]
        reason = "mixed_runtimes" if names else "unsupported_runtime" if runtime.names else "no_runtime_evidence"
        fields = {name: field("unknown", reason=reason) for name in ("is_server", "language", "version", "framework")}
        if names:
            fields["language"] = _language(files, runtime)
        return {"run_status": "partial_failure" if errors else "success", "fields": fields, "errors": errors}

    ways: list[_Way] = []
    for argv, condition, proof in runtime.commands:              # 방법마다 따로 묻는다. 합친 결과에는 진입점을 못 찾은 명령이 드러나지 않는다
        result = analyze_entry_port(root, field("confirmed", {"argv": argv, "condition": condition}, proof))
        errors += [item for item in result["errors"] if item not in errors]
        ways.append(_Way(argv, proof, result["fields"]["entry"]))
    guessed = static = None
    profile = analyze_rules(root, read_pep621=True)              # 시작 명령을 모를 때만 흔한 진입 파일 이름으로 찾는다
    if not ways and profile.kind == "web_app" and profile.runtime == runtime.name:
        guessed = profile.entry
    elif profile.kind == "static_site" and profile.entry != "unknown":
        static = profile.entry
    sources = [path for way in ways for path in (way.path or way.module_path,) if path] or ([guessed] if guessed else [])
    framework = _framework(files, runtime.name, sources)
    fields = {
        "is_server": _is_server(files, runtime, ways, guessed, framework, static),
        "language": _language(files, runtime),
        "version": _version_field(files, runtime.name),
        "framework": framework,
    }
    if runtime.lowered:
        fields = {name: _lower(item, runtime.lowered) for name, item in fields.items()}
    return {"run_status": "partial_failure" if errors else "success", "fields": fields, "errors": errors}
