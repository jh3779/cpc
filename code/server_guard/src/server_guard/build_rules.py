"""④ 빌드 도구·빌드 명령 판정(#417 PoC, 기준은 #483 초안). 저장소 파일만 읽고 명령은 실행하지 않는다.

detect_build(root) -> {"run_status", "fields": {"build_tool", "build_command"}, "errors": [{"code", "path"}]}
`root`는 서비스 루트이고 근거 경로도 이 폴더 기준이다. build_command의 값은 한 줄 문자열이다.

- 빌드 도구: 잠금 파일·Gradle/Maven 설정 파일의 존재와 Dockerfile `RUN`의 명령을 본다. 서로 다르면 candidate.
  `package.json`·`requirements.txt`만으로는 확정하지 않는다.
- 빌드 명령: Dockerfile `RUN`의 빌드 명령과 `package.json`의 `scripts.build`를 본다. 하나면 confirmed, 다르면 candidate.
  설치 명령은 빌드 명령이 아니다. 무엇을 하는지 모르는 단계가 하나라도 있으면 찾은 명령도 고르지 않고 unknown이다.
- 하위 명령 앞의 옵션이 값을 받는지 모르면 다음 낱말이 값인지 명령인지 알 수 없으므로 모르는 단계로 본다.
- not_applicable은 빌드 명령이 없고, 모르는 명령도 없고, 시작 명령이 소스를 바로 실행할 때만 낸다. 그 밖에는 unknown이다.
- 파일을 읽지 못하면 errors에 남긴다. `package.json`을 읽지 못하면 빌드 명령은 unknown이고, 그 밖의 파일이면 다른 파일에서
  찾은 빌드 명령을 candidate로 낮춘다. 빌드 도구는 읽은 근거만으로 판정한다.
- 절대 경로·비밀값의 흔적이 있는 명령은 내보내지 않는다(근거 줄만 남긴다).
"""
from __future__ import annotations

import json
import re
import shlex
import stat
import tomllib
from dataclasses import dataclass, field as dataclass_field
from pathlib import Path
from typing import Any

from .analyzer_rules import is_link_or_reparse_point
from .poc_fields import evidence, field
from .secret_values import SECRET_VALUE
from .start_command import analyze_start_command, has_secret_sign, read_service_text

# 존재 자체가 근거인 파일. 잠금 파일은 읽기 상한(20KB)을 넘기 쉬워 내용은 읽지 않는다.
_MARKERS = (("package-lock.json", "npm"), ("npm-shrinkwrap.json", "npm"), ("yarn.lock", "yarn"), ("pnpm-lock.yaml", "pnpm"),
            ("poetry.lock", "poetry"), ("uv.lock", "uv"), ("build.gradle", "gradle"), ("build.gradle.kts", "gradle"),
            ("pom.xml", "maven"))
_NODE_TOOLS = ("npm", "yarn", "pnpm")
_ASSIGNMENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*=.*", re.S)
_LOCAL_PATH = re.compile(r"(?:^|[=:,\s\"'])(?:/|~|\\|[A-Za-z]:[\\/])|^-[A-Za-z]/")
_BOOTSTRAP = frozenset({"pip", "setuptools", "wheel", "poetry", "uv", "pipenv", "npm", "yarn", "pnpm", "corepack"})
_OTHER_FOLDER = ("--prefix", "--cwd", "--dir", "-C", "--filter", "-F", "--workspace", "-w", "--workspaces", "--recursive", "-r")
_JAVA_OTHER_FOLDER = ("-p", "--project-dir", "-b", "--build-file", "-f", "--file")
# 빌드 결과를 만들지 않는다고 아는 프로그램. 여기 없는 것이 있으면 「빌드 불필요」로 보지 않는다.
_HARMLESS = frozenset({"apt-get", "apt", "apk", "yum", "dnf", "chmod", "chown", "mkdir", "rm", "cp", "mv", "ln", "touch", "echo",
                       "cd", "set", "export", "true", ":", "adduser", "addgroup", "useradd", "groupadd", "corepack"})
_BUNDLERS = {"vite": "build", "next": "build", "nest": "build", "nuxt": "build", "tsc": None, "webpack": None}
_GRADLE_BUILD = frozenset({"build", "assemble", "bootjar", "bootwar", "jar", "war", "shadowjar", "installdist"})
_MAVEN_BUILD = frozenset({"compile", "package", "verify", "install"})
_PYTHON_SERVERS = frozenset({"uvicorn", "gunicorn", "hypercorn", "daphne", "flask", "fastapi"})
_OUTPUT_FOLDERS = frozenset({"dist", "build", "out", "target", ".next", ".output"})
_MAX_COMMAND = 200
# 도구별 (값을 받지 않는 옵션, 다음 인자를 값으로 받는 옵션). 어느 쪽에도 없는 옵션 뒤의 낱말은 값인지 명령인지 모른다.
_PYTHON_FOLDER = ("--directory", "--project", "-C", "-P")
_NPX_OPTIONS = (frozenset({"-y", "--yes", "--no", "--no-install", "-q", "--quiet"}), frozenset({"-p", "--package"}))
_NODE_OPTIONS = (
    frozenset({"-s", "--silent", "-q", "--quiet", "--verbose", "--if-present", "--no-audit", "--no-fund", "--no-progress", "--frozen-lockfile",
               "--non-interactive", "--ignore-scripts", "--legacy-peer-deps", "--force", "--offline", "--prefer-offline",
               "-g", "--global", "--production", "--prod"}),
    frozenset({"--loglevel", "--registry", "--cache", "--userconfig", "--network-timeout", "--cache-folder"}))
_BUNDLER_OPTIONS = (frozenset(), frozenset({"-c", "--config", "-m", "--mode"}))
_PIP_OPTIONS = (
    frozenset({"--no-cache-dir", "-q", "--quiet", "-v", "--verbose", "--disable-pip-version-check", "--no-input", "--isolated",
               "--require-virtualenv", "--no-color"}),
    frozenset({"--log", "--proxy", "--timeout", "--retries", "--cache-dir", "--cert", "--trusted-host", "--python"}))
_PYTHON_OPTIONS = {
    "poetry": (frozenset({"-n", "--no-interaction", "--no-ansi", "-q", "--quiet", "-v", "-vv", "-vvv", "--verbose", "--no-cache",
                          "--no-plugins"}),
               frozenset(_PYTHON_FOLDER)),
    "uv": (frozenset({"-q", "--quiet", "-v", "--verbose", "-n", "--no-cache", "--offline", "--no-progress", "--no-config", "--native-tls"}),
           frozenset({"--directory", "--project", "--cache-dir", "--config-file", "--color"})),
}
_JAVA_OPTIONS = {
    "gradle": (frozenset({"-q", "-w", "-i", "-d", "-s", "-S", "-a", "-m", "-t", "--", "--quiet", "--warn", "--info", "--debug", "--stacktrace",
                          "--full-stacktrace", "--daemon", "--no-daemon", "--parallel", "--no-parallel", "--offline",
                          "--refresh-dependencies", "--continue", "--build-cache", "--no-build-cache", "--configuration-cache",
                          "--no-configuration-cache", "--scan", "--no-scan", "--rerun-tasks", "--profile", "--dry-run", "--no-watch-fs"}),
               frozenset({"-x", "--exclude-task", "-p", "--project-dir", "-b", "--build-file", "-c", "--settings-file", "-I", "--init-script",
                          "-g", "--gradle-user-home", "-D", "--system-prop", "-P", "--project-prop", "--max-workers", "--console",
                          "--warning-mode", "--priority", "--include-build", "--project-cache-dir", "--args", "--tests"})),
    "maven": (frozenset({"-B", "--batch-mode", "-q", "--quiet", "-U", "--update-snapshots", "-o", "--offline", "-e", "--errors", "-X", "--debug",
                         "-ntp", "--no-transfer-progress", "-am", "--also-make", "-amd", "--also-make-dependents", "-C", "--strict-checksums",
                         "-c", "--lax-checksums", "-N", "--non-recursive", "-nsu", "--no-snapshot-updates", "-fae", "--fail-at-end", "-ff",
                         "--fail-fast", "-fn", "--fail-never", "-V", "--show-version"}),
              frozenset({"-s", "--settings", "-gs", "--global-settings", "-t", "--toolchains", "-f", "--file", "-pl", "--projects",
                         "-P", "--activate-profiles", "-T", "--threads", "-D", "--define", "-l", "--log-file", "-rf", "--resume-from",
                         "-b", "--builder"})),
}
_JAVA_ATTACHED = re.compile(r"-[DPT].+", re.S)                  # `-DskipTests`·`-Pprod`·`-T1C`처럼 값이 붙은 옵션
_HEREDOC = re.compile(r"<<(-?)\s*([\"']?)([A-Za-z_][A-Za-z0-9_]*)\2")
_SPECIAL = "&|;<>()#"
_HIDDEN = {char: chr(0xE000 + i) for i, char in enumerate(_SPECIAL)}
_SHOWN = str.maketrans({hidden: char for char, hidden in _HIDDEN.items()})
_JSON_TOKEN = re.compile(r'"(?:[^"\\]|\\.)*"|[{}\[\]:,]')


@dataclass
class _Run:
    """Dockerfile의 `RUN`에서 알아낸 것."""
    tools: list[tuple[str, dict[str, Any]]] = dataclass_field(default_factory=list)
    installs: list[dict[str, Any]] = dataclass_field(default_factory=list)
    builds: list[tuple[list[str], dict[str, Any]]] = dataclass_field(default_factory=list)
    unclear: list[dict[str, Any]] = dataclass_field(default_factory=list)      # 빌드일 수 있으나 값을 정할 수 없다
    unknown: list[dict[str, Any]] = dataclass_field(default_factory=list)      # 무엇을 하는지 모르는 프로그램
    broken: list[dict[str, Any]] = dataclass_field(default_factory=list)       # 셸이 실행하지 못하는 줄


# 아래 함수들은 `start_command`의 비공개 함수와 같은 규칙이다. 그 파일을 고치지 않으려고 여기에 따로 둔다.
def _instructions(text: str) -> list[tuple[str, str, int, int]]:
    """Dockerfile의 (명령, 인자, 시작 줄, 끝 줄). 주석·heredoc 본문은 명령으로 읽지 않는다.

    이어 쓴 줄(`\\`)은 Docker가 읽는 대로 읽는다: 앞뒤를 그대로 붙이고, 사이의 빈 줄·주석은 건너뛰고, 이어 쓴 채 파일이 끝난 명령은 닫는다."""
    out: list[tuple[str, str, int, int]] = []
    buffer, start, end, waiting = "", 0, 0, []
    for number, line in enumerate(text.split("\n"), 1):
        if waiting:                                             # heredoc 본문 — 끝 표시까지 건너뛴다
            tabbed, word = waiting[0]                           # 끝 표시는 줄 전체가 같아야 한다(`<<-`만 앞 탭을 뺀다)
            closing = line.rstrip("\r")
            if (closing.lstrip("\t") if tabbed else closing) == word:
                waiting.pop(0)
            continue
        stripped = line.strip()
        if stripped.startswith("#") or not stripped:
            continue
        if not buffer:
            start = number
        end = number
        if stripped.endswith("\\"):
            buffer += line.rstrip()[:-1]                        # `\`와 줄바꿈만 지운다. 공백을 끼우면 한 낱말이 둘이 된다
            continue
        waiting, buffer = _close(out, buffer + line, start, end), ""
    if buffer:
        _close(out, buffer, start, end)
    return out


def _close(out: list[tuple[str, str, int, int]], logical: str, start: int, end: int) -> list[tuple[bool, str]]:
    """이어 붙인 한 줄을 명령 목록에 넣고, 그 뒤에 와야 할 heredoc 끝 표시들을 돌려준다."""
    parts = logical.split(None, 1)
    if not parts:
        return []
    name, args = parts[0].upper(), parts[1].strip() if len(parts) > 1 else ""
    out.append((name, args, start, end))
    if name not in ("RUN", "COPY", "ADD") or _exec_form(_split_flags(args)[1]) is not None:     # 배열 안의 `<<`는 문자열이다
        return []
    return [(match.group(1) == "-", match.group(3)) for match in _HEREDOC.finditer(args)]


_FLAG = re.compile(r"""(--(?:\\.|"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|[^\s"'\\])*)(?:\s+|$)""")   # `\'`는 따옴표 글자다


def _split_flags(args: str) -> tuple[list[str], str]:
    """(맨 앞의 `--mount=…` 같은 명령 옵션들, 나머지 인자). 나머지가 `--`로 시작하면 옵션의 따옴표가 닫히지 않아 Docker가 받지 않는 줄이다."""
    flags = []
    while match := _FLAG.match(args):
        flags.append(match.group(1))
        args = args[match.end():]
    return flags, args


def _exec_form(args: str) -> list[str] | None:
    if not args.startswith("["):
        return None
    try:
        value = json.loads(args)
    except (ValueError, RecursionError):
        return None
    return value if isinstance(value, list) and all(isinstance(item, str) for item in value) else None


def _script_line(text: str, name: str) -> int:
    """최상위 `scripts.<name>` 키가 있는 줄. 같은 키가 겹치면 JSON 해석과 같이 마지막 것이다."""
    open_keys: list[str | None] = []                    # 열려 있는 객체·배열이 어느 키 아래에 있는지
    key: str | None = None
    position = 0
    tokens = list(_JSON_TOKEN.finditer(text))
    for index, match in enumerate(tokens):
        token = match.group()
        if token in ("{", "["):
            open_keys.append(key)
            key = None
        elif token in ("}", "]"):
            if open_keys:
                open_keys.pop()
        elif token == ",":
            key = None
        elif token.startswith('"') and index + 1 < len(tokens) and tokens[index + 1].group() == ":":
            key = json.loads(token)
            if key == name and open_keys[1:] == ["scripts"]:
                position = match.start()
    return text.count("\n", 0, position) + 1


def _present(root: Path, name: str, errors: list[dict[str, Any]]) -> bool:
    try:
        info = (root / name).lstat()
    except FileNotFoundError:
        return False
    except OSError:
        errors.append({"code": "unreadable", "path": name})
        return False
    if is_link_or_reparse_point(info) or not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        errors.append({"code": "unsafe_file", "path": name})
        return False
    return True


_REDIRECTS = frozenset((">", ">>", "<", "<<<", "<>", ">|", ">&", "<&", "&>", "&>>"))


class _Broken(ValueError):
    """셸이 문법 오류로 실행하지 못하는 줄."""


def _mask(raw: str) -> tuple[str, bool]:
    """따옴표나 `\\`로 감싼 연산자 글자를 자리표시 글자로 바꾼다. 주석은 잘라 내고, 잘랐는지를 함께 돌려준다."""
    out: list[str] = []
    quote, i = "", 0
    boundary = True                                         # 지금 자리에서 새 낱말이 시작하는가
    while i < len(raw):
        char = raw[i]
        following = raw[i + 1:i + 2]
        starts, boundary = boundary, not quote and char in " \t;&|()<>"
        if quote != "'" and char == "\\" and following:
            if quote == "" and following in _SPECIAL:
                out.append(_HIDDEN[following])
                i += 2
                continue
            if quote == "" or following in '"\\$`':
                out += [char, following]
                i += 2
                continue
        if char == quote:
            quote = ""
        elif not quote and char in "\"'":
            quote = char
        elif not quote and char == "#" and starts:
            return "".join(out), True
        elif quote and char in _SPECIAL:
            char = _HIDDEN[char]
        out.append(char)
        i += 1
    return "".join(out), False


_ANSI = re.compile(r"\$'(?:[^\\']|\\.)*'", re.S)
_BACKTICK = re.compile(r"`((?:[^\\`]|\\.)*)`", re.S)


def _nested(raw: str, bash: bool = False, spans: list[tuple[int, int]] | None = None) -> tuple[bool, bool]:
    """(`$(…)`·`${…}`·백틱·`$'…'`처럼 안쪽을 따로 읽는 구문이 있는지, 따옴표나 그 구문을 닫지 않고 끝나는지).

    작은따옴표 안과 `\\$`는 그냥 글자다. `"${…}"` 안의 작은따옴표도 글자다.
    백틱 구간은 안쪽 따옴표보다 먼저 정해진다. `\\`가 붙지 않은 다음 백틱에서 끝나고, 그 안을 새 명령으로 다시 읽는다.
    `"$((…))"` 안의 백틱에서 `\\"`를 dash는 `"`로, Bash는 글자 그대로 읽는다(`bash`). `$'…\\'…'`도 Bash만 한 문자열로 읽는다.
    `spans`를 주면 가장 바깥에 있는 그런 구문의 (시작, 끝)을 담는다."""
    spans = [] if spans is None else spans
    outside = 0                                             # 가장 바깥 구문이 시작한 자리
    waiting: list[str] = []                                 # 닫혀야 할 글자. 맨 뒤가 지금 자리다. `$(명령)`은 ")", 계산식이나 묶음은 ") "
    found, i = False, 0
    while i < len(raw):
        char, inside = raw[i], waiting[-1] if waiting else ""
        inside, command = inside[:1], waiting[::-1].index(")") if ")" in waiting else len(waiting)
        if char == "\\":
            i += 2
            continue
        if char == "'" and inside != '"' and not (inside == "}" and '"' in waiting[-2:-1]):      # `"$(…)"` 안의 따옴표는 다시 따옴표다
            close = raw.find("'", i + 1)
            if close < 0:
                return found, True
            i = close
        elif char == inside:
            closed = waiting.pop()
            if closed != '"' and not waiting[1 if waiting[:1] == ['"'] else 0:]:
                spans.append((outside, i + 1))
        elif char == '"':
            waiting.append(char)
        elif char == "`":
            found, whole = True, _BACKTICK.match(raw, i)
            quoted = '"' in waiting[len(waiting) - command:]       # `$(명령)` 안은 바깥 큰따옴표의 영향을 받지 않는다. `$((식))`은 받는다
            quoted = quoted and not (bash and ") " in waiting[len(waiting) - command:])
            if whole is None or _nested(re.sub(r'\\([$`\\"])' if quoted else r"\\([$`\\])", r"\1", whole.group(1)), bash)[1]:
                return True, True
            if waiting in ([], ['"']):
                spans.append((i, whole.end()))
            i = whole.end() - 1
        elif char == "$" and raw[i + 1:i + 2] in ("(", "{"):
            found, outside = True, i if waiting in ([], ['"']) else outside
            waiting.append("}" if raw[i + 1] == "{" else ") " if raw[i + 2:i + 3] == "(" else ")")
            i += 1
        elif char == "$" and raw[i + 1:i + 2] == "'" and inside != '"':
            found, whole = True, _ANSI.match(raw, i) if bash else None      # dash는 `$` 뒤에 보통 작은따옴표가 온 것으로 읽는다
            if bash and whole is None:
                return True, True
            if whole:
                if not waiting:
                    spans.append((i, whole.end()))
                i = whole.end() - 1
        elif char == "(" and inside == ")":
            waiting.append(") ")
        elif char == "#" and not waiting and (i == 0 or raw[i - 1] in " \t;&|()<>"):
            break                                           # 주석
        i += 1
    return found, bool(waiting)


def _check_operators(raw: str, spans: list[tuple[int, int]]) -> None:
    """바깥의 연산자 앞뒤에 명령이 있는지. 없으면 셸이 실행하지 않는 줄이라 `_Broken`이다. `spans` 안은 한 글자로 바꿔 보지 않는다.

    리다이렉션은 지나가고, 묶음(`(…)`)을 만나면 그 뒤는 판단하지 않는다."""
    pieces, at = [], 0
    for start, end in spans:
        pieces += [raw[at:start], "x"]
        at = end
    masked, _ = _mask("".join(pieces) + raw[at:])
    lexer = shlex.shlex(masked, posix=True, punctuation_chars="&|;<>()")
    lexer.whitespace_split, lexer.commenters = True, ""
    try:
        tokens = list(lexer)
    except ValueError as error:
        raise _Broken(str(error)) from None
    words, needed = 0, ""                                   # 지금 명령의 낱말 수, 뒤에 꼭 와야 하는 것이 있는 연산자
    for token in tokens:
        if token == "!" and not words and needed not in _REDIRECTS:
            needed = token                                  # 뒤에 뒤집을 명령이 와야 한다
        elif not token or token.strip("&|;<>()"):
            words, needed = words + 1, ""
        elif "(" in token or ")" in token:
            return
        elif token in _REDIRECTS and needed not in _REDIRECTS:
            needed = token
        elif token in ("&&", "||", ";", "|", "|&", "&") and words and not needed:
            words, needed = 0, "" if token in (";", "&") else token
        elif token.strip("&|;") and needed not in _REDIRECTS:       # `&&>`처럼 붙여 쓴 것은 나누지 않는다
            return
        else:
            raise _Broken(token)
    if needed:
        raise _Broken("command expected")


def _segments(raw: str, shell: str = "sh") -> list[list[str]] | None:
    """셸 줄을 `&&`·`||`·`;`·`|`로 나눈 명령들.

    묶음·리다이렉션·주석이 있으면 None. 따옴표가 깨졌거나 연산자에 필요한 명령이 없으면 `_Broken`을 올린다.
    셸마다 읽는 법이 다르면 dash와 Bash로 모두 읽는다. 둘 다 실패해야 깨진 줄이고, 하나만 실패하면 알 수 없다(None).
    `shell`은 `SHELL`로 정한 셸이다. `bash`면 Bash가 거부하는 줄은 깨진 줄이다. 빈 문자열이면 어떤 셸인지 모른다.
    """
    if any(hidden in raw for hidden in _HIDDEN.values()):
        return None
    nested, failures = False, []
    for bash in ((False, True) if shell != "sh" or "$'" in raw else (False,)):      # `sh`가 Bash인 이미지도 있다
        spans: list[tuple[int, int]] = []
        found, unclosed = _nested(raw, bash, spans)
        nested = nested or found
        try:
            if found and unclosed:
                raise _Broken("unclosed")
            _check_operators(raw, spans)
        except _Broken as error:
            failures.append(error)
        else:
            failures.append(None)
    if all(failures) or shell == "bash" and failures[1]:    # 이 줄을 실행할 셸이 없다
        raise failures[-1]
    if any(failures):
        return None
    masked, commented = _mask(raw)
    lexer = shlex.shlex(masked, posix=True, punctuation_chars="&|;<>()")
    lexer.whitespace_split, lexer.commenters = True, ""
    try:
        tokens = list(lexer)
    except ValueError as error:
        if nested:                                          # 안쪽 따옴표를 따로 읽는 구문 — 셸은 실행할 수 있다
            return None
        raise _Broken(str(error)) from None
    out: list[list[str]] = [[]]
    for token in tokens:
        if token in ("&&", "||", ";", "|"):
            if not out[-1]:                                 # 바깥 검사를 지났으니 안쪽 구문의 글자다
                return None
            out.append([])
        elif token and not token.strip("&|;<>()"):
            return None
        else:
            out[-1].append(token.translate(_SHOWN))
    return None if commented else [item for item in out if item]


def _program(argv: list[str]) -> list[str]:
    """맨 앞의 `이름=값` 대입을 뺀 명령."""
    start = 0
    while start < len(argv) and _ASSIGNMENT.fullmatch(argv[start]):
        start += 1
    return argv[start:]


def _positions(args: list[str], options: tuple[frozenset[str], frozenset[str]], need: int | None = None) -> list[int] | None:
    """옵션과 그 값을 뺀 인자의 자리. 값을 받는지 모르는 옵션 바로 뒤에 낱말이 오면 None.

    `need`개를 찾은 뒤(하위 명령을 안 뒤)에는 `-`로 시작하는 것만 뺀다.
    """
    switches, takes_value = options
    out: list[int] = []
    i = 0
    while i < len(args):
        arg = args[i]
        if not arg.startswith("-"):
            out.append(i)
        elif need is None or len(out) < need:
            if arg in takes_value:
                i += 1
            elif arg not in switches and "=" not in arg and i + 1 < len(args) and not args[i + 1].startswith("-"):
                return None
        i += 1
    return out


def _words(args: list[str], options: tuple[frozenset[str], frozenset[str]], need: int | None = None) -> list[str] | None:
    found = _positions(args, options, need)
    return None if found is None else [args[i] for i in found]


def _node_words(args: list[str]) -> list[str] | None:
    """npm·yarn·pnpm의 낱말들. `run` 뒤에는 스크립트 이름까지 옵션을 가려 읽는다. `--` 뒤는 스크립트에 넘기는 인자다."""
    args = args[:args.index("--")] if "--" in args else args
    words = _words(args, _NODE_OPTIONS, 1)
    return _words(args, _NODE_OPTIONS, 2) if words and words[0] in ("run", "run-script") else words


def _has_option(args: list[str], names: tuple[str, ...]) -> bool:
    return any(arg.split("=", 1)[0] in names for arg in args)


def _installs_only_tools(packages: list[str]) -> bool:
    """`pip install poetry`·`npm install -g pnpm`은 다른 도구를 준비하는 것이라 그 도구를 쓴다는 근거가 아니다."""
    return bool(packages) and all(re.split(r"[=<>~!@\[]", name, maxsplit=1)[0].lower() in _BOOTSTRAP for name in packages)


def script_name(argv: list[str]) -> str | None:
    """npm·yarn·pnpm 명령이 부르는 `package.json` 스크립트 이름."""
    if not argv or argv[0] not in _NODE_TOOLS:
        return None
    words = _node_words(argv[1:]) or []
    if words[:1] in (["run"], ["run-script"]):
        return words[1] if len(words) > 1 else None
    short = words[0] if words and argv[0] != "npm" else ""       # yarn·pnpm은 `run`을 생략할 수 있다
    return short if short == "build" or short.startswith("build:") else None


def _classify(argv: list[str]) -> tuple[str | None, str]:
    """(도구 이름, 종류). 종류: install · build · unclear(빌드일 수 있음) · harmless · unknown(모르는 프로그램)."""
    program, args = argv[0].rsplit("/", 1)[-1].lower(), argv[1:]
    if re.fullmatch(r"python[\d.]*", program) and args[:1] == ["-m"] and len(args) > 1:
        if args[1] == "build":
            return None, "build"
        program, args = args[1].lower(), args[2:]
        if program not in ("pip", "poetry", "uv"):
            return None, "unknown"
    if re.fullmatch(r"pip[\d.]*", program):
        words = _words(args, _PIP_OPTIONS, 1)
        if words is None:
            return "pip", "unknown"
        if words[:1] == ["install"]:
            return (None, "harmless") if _installs_only_tools(words[1:]) else ("pip", "install")
        return ("pip", "unclear") if words[:1] == ["wheel"] else (None, "harmless")
    if program in ("uv", "poetry"):
        words = _words(args, _PYTHON_OPTIONS[program], 1)
        if words is None:
            return program, "unknown"
        if words[:1] == ["build"]:
            return program, "unclear" if _has_option(args, _PYTHON_FOLDER) else "build"
        installs = ("sync", "pip", "venv", "lock", "add") if program == "uv" else ("install", "lock", "add")
        if words[:1] and words[0] in installs:
            return program, "install"
        return program, "harmless" if words[:1] in (["config"], ["cache"]) else "unknown"
    if program in _NODE_TOOLS:
        words = _node_words(args)
        if words is None:
            return program, "unknown"
        name = script_name([program, *args])
        if name == "build" or (name or "").startswith("build:"):
            return program, "unclear" if _has_option(args, _OTHER_FOLDER) else "build"
        if name is not None:
            return program, "harmless" if name in ("lint", "test") else "unclear"
        if words[:1] in (["install"], ["ci"], ["i"], ["add"]) or (program == "yarn" and not words and "--" not in args):
            return (None, "harmless") if _installs_only_tools(words[1:]) else (program, "install")
        return (None, "harmless") if words[:1] in (["cache"], ["config"], ["set"], ["store"], ["prune"]) else (program, "unknown")
    if program == "npx":
        found = _positions(args, _NPX_OPTIONS, 1)
        if not found:
            return None, "unknown" if found is None else "unclear"
        inner = args[found[0]:]
        kind = "unclear" if inner[0] == "npx" else _classify(inner)[1]
        return None, kind if kind == "build" else "unclear"
    if program in _BUNDLERS:
        needed, words = _BUNDLERS[program], _words(args, _BUNDLER_OPTIONS, 1)
        return None, "build" if needed is None or (words is not None and words[:1] == [needed]) else "unknown"
    if program in ("gradle", "gradlew", "mvn", "mvnw"):
        tool, goals = ("gradle", _GRADLE_BUILD) if program.startswith("gradle") else ("maven", _MAVEN_BUILD)
        tasks = _words([arg for arg in args if not _JAVA_ATTACHED.fullmatch(arg)], _JAVA_OPTIONS[tool])
        if tasks is None:
            return tool, "unknown"
        if any(args[i] in ("-x", "--exclude-task") and args[i + 1] in tasks for i in range(len(args) - 1)):
            return tool, "unclear"                              # 부른 태스크를 스스로 뺀다
        # `:app:bootJar`는 마지막 이름으로 본다.
        if any(task.rsplit(":", 1)[-1].lower() in goals for task in tasks if not task.startswith("dependency:")):
            return tool, "unclear" if _has_option(args, _JAVA_OTHER_FOLDER) else "build"
        prepares = not tasks or all(task.startswith("dependency:") or task == "dependencies" for task in tasks)
        return tool, "install" if prepares and not _has_option(args, _JAVA_OTHER_FOLDER) else "unclear"
    if program in ("make", "sh", "bash", "ant", "bazel") or program.endswith(".sh"):
        return None, "unclear"
    return None, "harmless" if program in _HARMLESS else "unknown"


def _stage_references(name: str, args: str) -> list[str]:
    """명령이 가리키는 다른 단계나 이미지: `COPY --from=단계`, `RUN --mount=type=bind,from=단계`. 라벨 값이나 `RUN` 본문의 같은 글자는 아니다."""
    if name == "ONBUILD":
        name, _, args = args.partition(" ")
        name, args = name.upper(), args.lstrip()
    if name in ("COPY", "RUN") and _split_flags(args)[1].startswith("--"):      # 옵션을 다 읽지 못했으니 어느 단계인지 모른다
        return ["$"]
    option = {"COPY": "--from", "RUN": "--mount"}.get(name)
    values = [value for key, _, value in (re.sub(r"[\"']", "", flag.lower()).partition("=") for flag in _split_flags(args)[0]) if key == option]
    if name == "COPY":
        return values
    return [item.strip()[5:] for value in values for item in value.split(",") if item.strip().startswith("from=")]


class _Stages:
    """Dockerfile의 단계들과, 단계마다 쓰는 앞 단계."""

    def __init__(self) -> None:
        self.names: dict[str, int] = {}
        self.uses: list[set[int]] = [set()]                      # 맨 앞은 첫 `FROM` 전이다
        self.at: dict[int, int] = {}                             # 명령의 줄 → 단계

    def add(self, name: str, args: str, start: int) -> None:
        now = len(self.uses) - 1
        if name == "FROM":
            words = [word.lower() for word in args.split() if not word.startswith("--")]
            base = words[0] if words else ""
            self.uses.append(set(range(now + 1)) if "$" in base else {self.names[base]} if base in self.names else set())
            now += 1
            if len(words) > 2 and words[1] == "as":
                self.names[words[2]] = now
        else:
            numbers = {str(i): i + 1 for i in range(now - 1)}    # `--from=0`은 첫 단계다. 긴 숫자를 정수로 바꾸지 않는다
            for used in _stage_references(name, args):
                if "$" in used:                                  # 어느 단계인지 모르면 모두 쓰는 것으로 본다
                    self.uses[now] |= set(range(now))
                elif used in self.names:
                    self.uses[now].add(self.names[used])
                elif (number := used.lstrip("0") or used[:1]) in numbers:
                    self.uses[now].add(numbers[number])
        self.at[start] = now

    def needed(self, stage: int) -> set[int]:
        seen, waiting = {stage}, [stage]
        while waiting:
            more = self.uses[waiting.pop()] - seen
            seen |= more
            waiting += more
        return seen


def _forgive_unused(run: _Run, stages: _Stages) -> None:
    """최종 이미지가 쓰지 않는 단계의 깨진 줄은 다른 단계의 빌드 명령을 숨기지 않는다. 그 단계에서는 이미지를 만들 수 없으니 그 안의 빌드 명령과 모르는 명령은 뺀다."""
    if not run.broken:
        return
    broken, last = {stages.at[line["line_start"]] for line in run.broken}, stages.needed(len(stages.uses) - 1)
    if broken & last:
        run.broken = [line for line in run.broken if stages.at[line["line_start"]] in last]
        return
    run.unclear += run.broken                                    # 셸을 어림으로 읽으므로 확정까지는 하지 않는다
    run.broken = []
    works = [not broken & stages.needed(stage) for stage in range(len(stages.uses))]
    run.builds = [(argv, line) for argv, line in run.builds if works[stages.at[line["line_start"]]]]
    run.unknown = [line for line in run.unknown if works[stages.at[line["line_start"]]]]


def _read_runs(text: str) -> _Run:
    run, order = _Run(), _Stages()
    folder, moved_stage = None, False
    shell, stage, stages = "sh", None, {}                       # 이 단계의 셸(모르면 빈 문자열), 앞 단계의 이름별 값
    for name, args, start, end in _instructions(text):
        order.add(name, args, start)
        if name == "FROM":
            folder, moved_stage = None, False
            words = [word.lower() for word in args.split() if not word.startswith("--")]
            shell = stages.get(words[0], "" if "$" in words[0] else "sh") if words else "sh"                                # `FROM 앞단계`는 그 단계의 `SHELL`을 이어받는다
            stage = words[2] if len(words) > 2 and words[1] == "as" else None
            stages[stage] = shell
        elif name == "SHELL":
            program = (_exec_form(args) or [""])[0].rsplit("/", 1)[-1]
            shell = "sh" if program in ("sh", "dash", "ash") else "bash" if program == "bash" else ""
            stages[stage] = shell
        elif name == "WORKDIR":                                 # 한 단계 안에서 폴더를 옮기면 다른 패키지의 빌드일 수 있다
            moved_stage = moved_stage or (folder is not None and args.rstrip("/") != folder)
            folder = folder if folder is not None else args.rstrip("/")
        if name != "RUN":
            continue
        line = evidence("Dockerfile", start, end)
        args = _split_flags(args)[1]
        if args.startswith("--"):
            run.broken.append(line)
            continue
        exec_form = _exec_form(args)
        try:
            commands = [exec_form] if exec_form else None if args.startswith("[") or "<<" in args else _segments(args, shell)
        except _Broken:
            run.broken.append(line)
            continue
        if commands is None:
            run.unclear.append(line)
            continue
        moved = moved_stage                                     # `cd client && npm run build`는 다른 폴더의 빌드다
        for argv in commands:
            program = _program(argv)
            if not program:
                continue
            if program[0] == "cd":
                target = program[1].rstrip("/") if len(program) == 2 else ""
                moved = moved or not (target == "." or (target.startswith("/") and folder in (None, target)))
                continue
            tool, kind = _classify(program)
            if tool:
                run.tools.append((tool, line))
            if kind == "install":
                run.installs.append(line)
            elif kind == "unclear" or (kind == "build" and (moved or any("$" in t or "`" in t or "*" in t for t in argv))):
                run.unclear.append(line)
            elif kind == "build":
                run.builds.append((argv, line))
            elif kind == "unknown":
                run.unknown.append(line)
    _forgive_unused(run, order)
    return run


def _unique(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return list({(e["path"], e["line_start"], e["line_end"]): e for e in items}.values())


def _package(root: Path, errors: list[dict[str, Any]]) -> tuple[dict[str, Any], str]:
    """(`scripts`, 본문). 읽지 못하면 errors에 남기고 빈 값을 돌려준다."""
    text, problem = read_service_text(root, "package.json")
    if problem:
        errors.append({"code": problem, "path": "package.json"})
    if text is None:
        return {}, ""
    try:
        data = json.loads(text)
    except (ValueError, RecursionError):
        errors.append({"code": "parse_error", "path": "package.json"})
        return {}, ""
    scripts = data.get("scripts") if isinstance(data, dict) else None
    return (scripts if isinstance(scripts, dict) else {}), text


def _pyproject_tools(root: Path, errors: list[dict[str, Any]]) -> list[str]:
    text, problem = read_service_text(root, "pyproject.toml")
    if problem:
        errors.append({"code": problem, "path": "pyproject.toml"})
    if text is None:
        return []
    try:
        tables = tomllib.loads(text).get("tool")
    except (ValueError, RecursionError):
        errors.append({"code": "parse_error", "path": "pyproject.toml"})
        return []
    return [name for name in ("poetry", "uv") if isinstance(tables, dict) and name in tables]


def _decide_tool(found: list[tuple[str, dict[str, Any]]], declared: list[str], errors: list[dict[str, Any]]) -> dict[str, Any]:
    proofs: dict[str, list[dict[str, Any]]] = {}
    for tool, line in found:
        proofs.setdefault(tool, []).append(line)
    if len(proofs) == 1:
        tool, lines = next(iter(proofs.items()))
        return field("confirmed", tool, _unique(lines))
    if proofs:
        return field("candidate", candidates=[{"value": tool, "evidence": _unique(lines)} for tool, lines in proofs.items()],
                     reason="conflicting_evidence")
    if declared:                                                # 설정 표만 있고 잠금 파일·명령이 없다
        return field("candidate", candidates=[{"value": tool, "evidence": [evidence("pyproject.toml", 1)]} for tool in declared],
                     reason="no_package_manager_evidence")
    return field("unknown", reason=errors[0]["code"] if errors else "no_package_manager_evidence")


# 스크립트·태스크 이름을 비밀값 검사에서 빼는 규칙. #462 `build_run`의 비공개 함수와 같다(병합 뒤 하나로 합칠지 정한다).
_TASK_NAME = re.compile(r":?[A-Za-z0-9_][A-Za-z0-9_-]*(?::[A-Za-z0-9_-]+)*")
_BARE_FLAG = re.compile(r"--(?:[A-Za-z][A-Za-z-]*)?")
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


def _problem(argv: list[str], text: str) -> str | None:
    """결과에 싣지 않을 명령이면 그 이유."""
    if has_secret_sign(_without_names(argv)):
        return "secret_like_argument"
    if any(_LOCAL_PATH.search(token) for token in argv):
        return "local_path"
    return None if len(text) <= _MAX_COMMAND and text.isprintable() else "dynamic_or_multi_step"


def _runs_source(root: Path, argv: list[str]) -> bool:
    """소스 파일을 빌드 없이 바로 실행하는 명령인지. 모르면 거짓이다."""
    if not argv:
        return False
    program, args = argv[0].rsplit("/", 1)[-1].lower(), argv[1:]
    if program in _PYTHON_SERVERS:
        return True
    if re.fullmatch(r"python[\d.]*", program):
        if args[:1] == ["-m"]:
            return len(args) > 1 and args[1] in _PYTHON_SERVERS
        suffixes: tuple[str, ...] = (".py",)
    elif program == "node":
        suffixes = (".js", ".mjs", ".cjs")
    else:
        return False
    if not args or not args[0].endswith(suffixes):
        return False
    path = Path(args[0])
    if path.is_absolute() or ".." in path.parts or _OUTPUT_FOLDERS & set(path.parts):
        return False
    try:                                                        # 저장소에 없으면 빌드가 만드는 파일일 수 있다
        info = (root / path).lstat()
        # 풀어 본 경로가 적힌 경로와 다르면 중간 폴더나 파일이 링크다(`root`는 이미 풀어 둔 경로)
        return stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and (root / path).resolve() == root / path
    except (OSError, ValueError):                               # 운영체제가 열 수 없는 이름도 없는 파일로 본다
        return False


def _without_build(root: Path, run: _Run, errors: list[dict[str, Any]]) -> dict[str, Any]:
    """빌드 명령을 찾지 못했을 때: 빌드가 필요 없는 것인지, 확인하지 못한 것인지 가른다."""
    if errors:
        return field("unknown", reason=errors[0]["code"])
    if run.unclear:
        return field("unknown", evidence=_unique(run.unclear), reason="dynamic_or_multi_step")
    start = analyze_start_command(root)["field"]
    options = [start] if start["status"] == "confirmed" else start["candidates"]
    known = start["reason"] in (None, "execution_condition_not_selected", "environment_assignment")
    commands = [start["value"]["argv"]] if start["status"] == "confirmed" else [item["argv"] for item in options]
    if run.unknown or not known or not commands or not all(_runs_source(root, argv) for argv in commands):
        return field("unknown", evidence=_unique(run.unknown), reason="no_build_command")
    if run.installs:
        return field("not_applicable", evidence=_unique(run.installs), reason="install_only")
    return field("not_applicable", evidence=_unique([e for item in options for e in item["evidence"]]), reason="runs_source_directly")


def _decide_command(root: Path, run: _Run, scripts: dict[str, Any], package_text: str, tool: dict[str, Any],
                    errors: list[dict[str, Any]]) -> dict[str, Any]:
    def script(name: str) -> bool:
        return isinstance(scripts.get(name), str) and bool(scripts[name].strip())

    if run.broken:                                              # 이미지를 만들 수 없는 Dockerfile이라 어떤 명령도 고르지 않는다
        return field("unknown", evidence=_unique(run.broken), reason=errors[0]["code"] if errors else "dynamic_or_multi_step")

    found: dict[str, list[dict[str, Any]]] = {}
    held: list[tuple[str, dict[str, Any]]] = []                 # 내보내지 않는 명령의 (이유, 근거)
    reason = None
    called = set()
    for argv, line in run.builds:
        name, text = script_name(_program(argv)), shlex.join(argv)
        proof = [line]
        if name is not None:
            called.add(name)
            if script(name):
                proof.insert(0, evidence("package.json", _script_line(package_text, name)))
            else:
                reason = "conflicting_evidence"                 # 부르는 스크립트가 서비스 루트에 없다
        if problem := _problem(argv, text):
            held.append((problem, line))
        else:
            found.setdefault(text, []).extend(proof)
    broken = next((e["code"] for e in errors if e["path"] == "package.json"), None)
    if broken:                                                  # 스크립트를 확인할 수 없으니 다른 파일의 명령도 고르지 않는다
        return field("unknown", evidence=_unique([line for _, line in run.builds]), reason=broken)
    docker_count = len(found)
    # Dockerfile이 부른 명령을 내보내지 못하면, 부르지 않은 `scripts.build`를 대신 후보로 내지 않는다
    if script("build") and "build" not in called and not held:
        known = tool["status"] == "confirmed" and tool["value"] in _NODE_TOOLS
        found.setdefault(f"{tool['value'] if known else 'npm'} run build", []).append(
            evidence("package.json", _script_line(package_text, "build")))
        reason = reason or (None if known else "no_package_manager_evidence")
    if not found and not held:
        return _without_build(root, run, errors)
    if run.unknown:                                             # 모르는 단계가 빌드의 일부이거나 다른 폴더의 빌드일 수 있다
        lines = [e for items in found.values() for e in items] + [line for _, line in held] + run.unknown
        return field("unknown", evidence=_unique(lines),
                     reason=errors[0]["code"] if errors else held[0][0] if held else "dynamic_or_multi_step")
    if len(found) + len(held) > 1:
        reason = "conflicting_evidence" if docker_count + len(held) > 1 else "execution_condition_not_selected"
    if run.unclear:
        reason = "dynamic_or_multi_step"
    if held:
        reason = held[0][0]
    if errors:
        reason = errors[0]["code"]
    if not found:
        return field("unknown", evidence=_unique([line for _, line in held]), reason=reason)
    if reason is None:
        text, lines = next(iter(found.items()))
        return field("confirmed", text, _unique(lines))
    return field("candidate", candidates=[{"value": text, "evidence": _unique(lines)} for text, lines in found.items()], reason=reason)


def detect_build(root: str | Path) -> dict[str, Any]:
    """서비스 루트의 빌드 도구와 빌드 명령을 판정한다. 루트가 허용 범위 안인지는 부르는 쪽이 확인해야 한다."""
    root = Path(root)
    try:
        usable = root.is_dir() and not is_link_or_reparse_point(root.lstat())
    except OSError:                                         # 이름이 너무 긴 경로 등
        usable = False
    if not usable:
        return {"run_status": "failure", "fields": {}, "errors": [{"code": "invalid_root", "path": None}]}
    root = root.resolve()
    errors: list[dict[str, Any]] = []
    docker, problem = read_service_text(root, "Dockerfile")
    if problem:
        errors.append({"code": problem, "path": "Dockerfile"})
    run = _read_runs(docker or "")
    scripts, package_text = _package(root, errors)
    declared = _pyproject_tools(root, errors)
    markers = [(tool, evidence(name, 1)) for name, tool in _MARKERS if _present(root, name, errors)]
    tool = _decide_tool(markers + run.tools, declared, errors)
    command = _decide_command(root, run, scripts, package_text, tool, errors)
    return {"run_status": "partial_failure" if errors else "success", "fields": {"build_tool": tool, "build_command": command},
            "errors": errors}
