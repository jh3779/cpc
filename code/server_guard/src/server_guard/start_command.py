"""④ 시작 명령 판정(#417 PoC). 저장소 파일만 읽고 명령은 실행하지 않는다.

돌려주는 모양: {"field": {"status", "value", "candidates", "evidence", "reason"}, "errors": [{"code", "path"}]}
value·candidates의 명령은 {"argv": [...], "condition": "docker" | "package_script"}이다.

판정 규칙
- 서비스 루트의 `Dockerfile` 마지막 단계의 ENTRYPOINT + CMD(앞 단계를 `FROM <이름>`으로 이으면 물려받는다)와 `package.json`의 `scripts.start`를 본다.
- Docker 명령이 `npm start`면 `scripts.start`를 한 번만 따라가 **따라간 명령**을 적고 근거를 두 곳 남긴다.
- 명령이 하나거나 같으면 confirmed, 서로 다르면 candidate(`execution_condition_not_selected`).
- 셸 연산자·환경변수 치환·셸 스크립트·다른 스크립트 호출·`prestart`가 있거나, Docker 버전에 따라 시작 명령이 다르게 읽히면 확정하지 않는다(`dynamic_or_multi_step`).
- 셸 명령 맨 앞에 `이름=값` 대입이 있으면 대입을 뺀 인자 목록을 candidate로만 낸다(`environment_assignment`). 배열형이나
  init 래퍼 뒤의 `이름=값`은 실행 파일 이름이라 띄울 수 없는 명령으로 보고 내지 않는다.
- 근거가 없으면 unknown(`no_run_command`). 파일 하나를 읽지 못하면 errors에 남기고 나머지로 판정한다.

파일은 `analyzer_llm.read_safe_bytes`로만 읽는다(링크·키 파일·하드링크 거부, 크기 상한). 인자에 비밀값의 흔적이 있으면
명령을 내보내지 않고 `secret_like_argument`로 남긴다(근거 줄은 남으므로 사람이 파일에서 확인한다).
"""
from __future__ import annotations

import json
import re
import shlex
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .analyzer_llm import UnsafeFile, read_safe_bytes
from .analyzer_rules import is_link_or_reparse_point
from .poc_fields import evidence, field
from .secret_values import SECRET_VALUE

_SHELLS = frozenset({"sh", "bash", "dash", "ash", "zsh", "ksh", "pwsh", "powershell", "cmd"})
_PACKAGE_RUNNERS = frozenset({"npm", "yarn", "pnpm", "bun"})
_FOLLOWED_STARTS = (["npm", "start"], ["npm", "run", "start"], ["yarn", "start"], ["pnpm", "start"])
_INIT_WRAPPERS = frozenset({"tini", "dumb-init"})
# 셸 명령의 프로그램 자리에 오면 그 단어가 띄우는 것이 아닌 말(내장 명령·예약어).
_NOT_A_PROGRAM = frozenset({"exec", "!", "time", "command", "builtin", "eval", "cd", "export", "source", ".", "set", "unset",
                            "umask", "ulimit", "trap", "if", "for", "while", "until", "case", "{", "}",
                            "read", "readonly", "wait", "exit", "return", "break", "continue", "shift", "getopts", "local",
                            "alias", "unalias", "hash", "type", "pwd", "times", "kill", "jobs", "fg", "bg", "let", "declare",
                            "typeset", "shopt", "enable", "logout", ":", "true", "false", "echo", "printf", "test", "[", "[[",
                            "then", "else", "elif", "fi", "do", "done", "esac", "select", "function", "coproc", "in"})
_SHELL_OPERATORS = re.compile(r"&|\||;|<|>|\$|`|\*|\n|(?:^|\s)#")
# heredoc은 Docker(BuildKit의 `parser.go`·`lex.go`)와 같게 읽는다: 명령을 낱말로 나눠 `<<`로 **시작하는** 낱말만 본다. 따옴표 안이나 낱말 중간의 `<<`는 글자다
# `<<` 바로 뒤의 공백은 지금 BuildKit이 낱말에 잇고(`<<  EOF`) v0.20까지는 잇지 않았다. 앞의 것이 지금 규칙이다
_PLAIN = r""""(?:\\.|[^"\\])*"|'[^']*'|\\.?|[^\s"'\\]"""
_WORDS = tuple(re.compile(rf"""(?:{piece})+|["']""") for piece in (r"<<\s*|" + _PLAIN, _PLAIN))
_HEREDOC = re.compile(r"\d*<<(?:(-)|(?!-))\s*([^<]+)")
_DIRECTIVE = re.compile(r"(?i)#\s*(syntax|escape|check)\s*=\s*(\S.*)")
_QUOTED = re.compile(r""""((?:\\.|[^"\\])*)"|'([^']*)'|\\(.?)""")
_ASSIGNMENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*=.*", re.S)
_JSON_TOKEN = re.compile(r'"(?:[^"\\]|\\.)*"|[{}\[\]:,]')
# 비밀값은 일부만 가리면 모양마다 새는 자리가 생긴다. 흔적이 하나라도 있으면 그 명령을 통째로 내보내지 않는다.
SENSITIVE_PATTERN = r"(?:secret|token|pass|pwd|key|auth|cred|cookie|session|sig)"
_SENSITIVE = re.compile(SENSITIVE_PATTERN, re.I)
_AUTH_SCHEME = re.compile(r"(?i)(?:^|[\s=:\"'])(?:bearer|basic)(?![a-z])")
_SENSITIVE_WORD = re.compile(r"(?i)[\"']?(?:[a-z0-9]+[-_])*"                  # `Proxy-Authorization`·`X-API-Key`처럼 홀로 선 이름
                             r"(?:authorization|cookie|api[-_]?key|token|secret|password|passwd|pass)[\"']?:?")
_HEADER_OPTIONS = frozenset({"-H", "--header"})
_URL_USERINFO = re.compile(r"://\S*@")
_APP_TARGET = re.compile(r"[A-Za-z_][\w.]*:(?:app|application|api|asgi|wsgi|server|main|create_app)(?:\(\))?")

@dataclass(frozen=True)
class _Found:
    argv: list[str] | None          # None이면 읽었지만 정적으로 확정할 수 없다
    evidence: tuple[dict[str, Any], ...]
    env: bool = False               # 따라가기 전의 명령에 `이름=값` 대입이 있었다


def read_service_text(root: Path, name: str) -> tuple[str | None, str | None]:
    """(본문, 오류 코드). 파일이 없으면 (None, None), 읽지 않은 파일은 (None, 코드)다. `root`는 resolve한 경로여야 한다."""
    path = root / name
    try:
        path.lstat()
    except FileNotFoundError:
        return None, None
    except OSError:
        return None, "unreadable"
    try:
        return read_safe_bytes(path, root).decode("utf-8-sig", errors="replace"), None
    except UnsafeFile as exc:
        return None, "too_large" if str(exc) == "file_too_large" else "unsafe_file"
    except (OSError, ValueError):
        return None, "unreadable"


def _unquoted(match: re.Match[str]) -> str:
    double, single, escaped = match.groups()
    return re.sub(r'\\(["$\\])', r"\1", double) if double is not None else single if single is not None else escaped


def _heredocs(args: str, split: re.Pattern[str]) -> list[tuple[bool, str]]:
    """명령이 연 heredoc의 (탭 제거 여부, 끝 표시). 따옴표가 닫히지 않으면 없다."""
    words = split.findall(args) if "<<" in args else []
    if "'" in words or '"' in words:
        return []
    return [(match.group(1) == "-", name) for word in words
            if (match := _HEREDOC.fullmatch(word)) and (name := _QUOTED.sub(_unquoted, match.group(2)))]


def _close(out: list[tuple[str, str, int, int]], buffer: str, start: int, end: int, split: re.Pattern[str]) -> list[tuple[bool, str]]:
    """모은 줄을 명령 하나로 닫아 `out`에 넣고, 그 명령이 연 heredoc의 (탭 제거 여부, 끝 표시)를 돌려준다."""
    parts = buffer.split(None, 1)
    if not parts:
        return []
    name, args = parts[0].upper(), parts[1].strip() if len(parts) > 1 else ""
    out.append((name, args, start, end))
    inner = args.split(None, 1)[:1] if name == "ONBUILD" else [name]
    return _heredocs(args, split) if inner and inner[0].upper() in ("RUN", "COPY", "ADD") else []


def _escape(lines: list[str]) -> str:
    """줄을 잇는 글자. 맨 앞 지시문에 `# escape=`가 있으면 백틱일 수 있다. 지시문은 아는 이름의 `# 이름=값`이 아닌 첫 줄에서 끝난다."""
    for line in lines:
        directive = _DIRECTIVE.fullmatch(line.strip())
        if directive is None:
            break
        if directive.group(1).lower() == "escape":
            return "`" if directive.group(2) == "`" else "\\"
    return "\\"


def _instructions(text: str, split: re.Pattern[str]) -> list[tuple[str, str, int, int]]:
    """Dockerfile의 (명령, 인자, 시작 줄, 끝 줄). 주석·heredoc 본문은 명령으로 읽지 않는다.

    이어 쓴 줄(끝이 `\\`이나 `# escape=`로 정한 글자 하나)은 Docker가 읽는 대로 읽는다: 앞뒤를 그대로 붙이고, 사이의 빈 줄·주석은 건너뛰고, 이어 쓴 채 파일이 끝난 명령은 닫는다.
    끝 표시가 뒤에 없으면 heredoc으로 보지 않는다. 그런 파일은 Docker도 받지 않으며, 끝까지 건너뛰면 뒤의 명령을 놓친다."""
    out: list[tuple[str, str, int, int]] = []
    buffer, start, end, waiting = "", 0, 0, []
    lines = text.split("\n")
    escape = _escape(lines)
    ends = {(tabbed, line.rstrip("\r").lstrip("\t" if tabbed else "")): number for tabbed in (False, True) for number, line in enumerate(lines, 1)}
    for number, line in enumerate(lines, 1):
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
        body = line.rstrip("\r").rstrip(" \t")
        if body.endswith(escape) and body[-2:-1] != escape:     # 두 개를 겹쳐 쓰면 글자다
            buffer += body[:-1]                                 # `\`와 줄바꿈만 지운다. 공백을 끼우면 `ser\`+`ver.js`가 두 낱말이 된다
            continue
        waiting, buffer = [mark for mark in _close(out, buffer + line, start, end, split) if ends.get(mark, 0) > number], ""
    if buffer:
        _close(out, buffer, start, end, split)
    return out


def dockerfile_readings(text: str) -> list[list[tuple[str, str, int, int]]]:
    """Dockerfile의 명령 목록. heredoc의 범위가 BuildKit 버전에 따라 다르면 둘이다(지금 규칙이 앞). 어느 쪽인지는 알 수 없으니 쓰는 쪽이 모두 본다."""
    now, before = (_instructions(text, split) for split in _WORDS)
    return [now] if now == before else [now, before]


def _final_stage(instructions: list[tuple[str, str, int, int]]) -> tuple[tuple[str, int, int] | None, tuple[str, int, int] | None]:
    """마지막 단계에서 실제로 쓰이는 (ENTRYPOINT, CMD)."""
    stages: dict[str, tuple[Any, Any]] = {}
    entrypoint = command = None
    alias, own_command = None, False
    for name, args, start, end in instructions:
        if name == "FROM":
            if alias:
                stages[alias] = (entrypoint, command)
            tokens = [token for token in args.split() if not token.startswith("--")]
            entrypoint, command = stages.get(tokens[0].lower() if tokens else "", (None, None))
            alias = tokens[2].lower() if len(tokens) >= 3 and tokens[1].upper() == "AS" else None
            own_command = False
        elif name == "ENTRYPOINT":
            entrypoint = (args, start, end)
            if not own_command:                                 # 물려받은 CMD는 새 ENTRYPOINT가 지운다(Docker 동작)
                command = None
        elif name == "CMD":
            command, own_command = (args, start, end), True
    return entrypoint, command


def _exec_form(args: str) -> list[str] | None:
    if not args.startswith("["):
        return None
    try:
        value = json.loads(args)
    except (ValueError, RecursionError):
        return None
    return value if isinstance(value, list) and all(isinstance(item, str) for item in value) else None


def _split_shell(raw: str) -> list[str] | None:
    """셸이 한 번에 실행하는 단순한 명령만 나눈다. 연산자·치환·주석·따옴표 오류·깨진 exec 형식이면 None."""
    if raw.lstrip().startswith("[") or _SHELL_OPERATORS.search(raw):
        return None
    try:
        tokens = shlex.split(raw)
    except ValueError:
        return None
    return tokens or None


def _shell_command(argv: list[str]) -> list[str] | None:
    """셸이 읽는 명령은 「`이름=값`… → `exec`(선택) → 프로그램」 순서만 받는다. `exec`를 뺀 목록을 돌려주고, 그 밖의 모양은 None."""
    end = 0
    while end < len(argv) and _ASSIGNMENT.fullmatch(argv[end]):
        end += 1
    rest = argv[end + 1:] if argv[end:end + 1] == ["exec"] else argv[end:]
    if not rest or rest[0] in _NOT_A_PROGRAM or rest[0].startswith(("(", "{")) or _ASSIGNMENT.fullmatch(rest[0]):
        return None
    if any(token.startswith("~") for token in rest):            # 셸이 홈 경로로 바꾼다
        return None
    return argv[:end] + rest


def _assignments(argv: list[str]) -> tuple[int, int]:
    """(init 래퍼 뒤 첫 자리, 그 자리부터 이어지는 `이름=값` 대입의 끝)."""
    start = 0
    if argv and argv[0].rsplit("/", 1)[-1] in _INIT_WRAPPERS and "--" in argv:
        start = argv.index("--") + 1
    end = start
    while end < len(argv) and _ASSIGNMENT.fullmatch(argv[end]):
        end += 1
    return start, end


def program_argv(argv: list[str]) -> list[str]:
    """앞의 init 래퍼(`tini --`)와 `이름=값` 대입을 뺀 명령."""
    return argv[_assignments(argv)[1]:]


def _has_assignment(argv: list[str]) -> bool:
    start, end = _assignments(argv)
    return end > start


def _without_assignments(argv: list[str]) -> list[str]:
    """실행할 인자 목록: 셸 명령 맨 앞의 `이름=값` 대입을 뺀다."""
    start, end = _assignments(argv)
    return argv if end == start else argv[end:]             # 대입이 남아 있는 명령은 `_runnable`이 맨 앞의 것만 통과시킨다


def _base(argv: list[str]) -> str:
    program = program_argv(argv)
    return program[0].rsplit("/", 1)[-1].lower() if program else ""


def _is_static(argv: list[str]) -> bool:
    program = program_argv(argv)
    if not program or program[0].startswith("-") or any("$" in token or "`" in token for token in argv):
        return False
    base = _base(argv)
    if base in _SHELLS or "entrypoint" in base:
        return False
    return not any(token.endswith(".sh") for token in program)


def _runnable(argv: list[str] | None, shell: bool) -> list[str] | None:
    """`이름=값`은 셸이 읽는 명령의 맨 앞에서만 대입이다. 배열형이나 init 래퍼 뒤에서는 실행 파일 이름이라 띄울 수 없으므로,
    지워서 다른 명령을 만들지 않고 분석 대상에서 뺀다(None). `exec`는 셸 말이라 배열형의 프로그램 자리에 와도 띄울 수 없다."""
    if argv is not None and shell:
        argv = _shell_command(argv)
    if argv is None or program_argv(argv)[:1] == ["exec"]:
        return None
    start, end = _assignments(argv)
    return None if end > start and not (shell and start == 0) else argv


def _docker_argv(entrypoint: tuple[str, int, int] | None, command: tuple[str, int, int] | None) -> _Found | None:
    used = [item for item in (entrypoint, command) if item is not None]
    if not used:
        return None
    lines = tuple(evidence("Dockerfile", start, end) for _, start, end in used)
    argv: list[str] | None = None
    if entrypoint is not None and entrypoint[0] not in ("", "[]"):
        head = _exec_form(entrypoint[0])
        if head is None:                                        # shell 형식 ENTRYPOINT는 CMD를 무시한다
            return _Found(_runnable(_split_shell(entrypoint[0]), True), (evidence("Dockerfile", entrypoint[1], entrypoint[2]),))
        tail = [] if command is None else _exec_form(command[0])
        argv = None if tail is None else _runnable(head + tail, False)   # exec ENTRYPOINT + shell CMD는 `/bin/sh -c`가 인자로 붙는다
    elif command is not None:
        exec_form = _exec_form(command[0])
        if exec_form == []:
            return None
        argv = _runnable(exec_form, False) if exec_form is not None else _runnable(_split_shell(command[0]), True)
    else:
        return None
    return _Found(argv, lines)


def _docker_start(text: str) -> _Found | None:
    """Dockerfile의 시작 명령. 읽는 규칙에 따라 실행할 명령이 달라지면 해석하지 못한 것으로 둔다."""
    every = [_docker_argv(*_final_stage(instructions)) for instructions in dockerfile_readings(text)]
    found = [item for item in every if item is not None]
    if not found:
        return None
    same = len(found) == len(every) and all(item.argv == found[0].argv for item in found)
    lines = {line["line_start"]: line for item in found for line in item.evidence}
    return _Found(found[0].argv if same else None, tuple(lines[number] for number in sorted(lines)))


def _script_line(text: str, name: str = "start") -> int:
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


def _package_script(root: Path, errors: list[dict[str, Any]]) -> _Found | None:
    text, problem = read_service_text(root, "package.json")
    if problem:
        errors.append({"code": problem, "path": "package.json"})
    if text is None:
        return None
    try:
        data = json.loads(text)
    except (ValueError, RecursionError):
        errors.append({"code": "parse_error", "path": "package.json"})
        return None
    scripts = data.get("scripts") if isinstance(data, dict) else None
    start = scripts.get("start") if isinstance(scripts, dict) else None
    if not isinstance(start, str) or not start.strip():
        return None
    argv = _runnable(_split_shell(start), True)
    if argv is not None and (_base(argv) in _PACKAGE_RUNNERS or "prestart" in scripts or "poststart" in scripts):
        argv = None                                             # 다른 스크립트를 함께 부른다(다단계)
    return _Found(argv, (evidence("package.json", _script_line(text)),))


def has_secret_sign(argv: list[str]) -> bool:
    """인자에 비밀값의 흔적(값 모양·URL 사용자 정보·인증 방식·비밀 이름이 붙은 플래그·대입·헤더)이 있는지.

    이름 없는 값(`-p <값>` 같은 한 글자 옵션, 위치 인자)은 알아볼 수 없다.
    """
    for previous, token in zip(["", *argv], argv):
        if previous in _HEADER_OPTIONS and _SENSITIVE.search(token):
            return True
        if SECRET_VALUE.search(token) or _URL_USERINFO.search(token) or _AUTH_SCHEME.search(token) or _SENSITIVE_WORD.fullmatch(token):
            return True
        marked = token.startswith("-") or any(c in "=:" or c.isspace() for c in token)
        if marked and not _APP_TARGET.fullmatch(token) and _SENSITIVE.search(token):
            return True
    return False


def _command(found: _Found, condition: str) -> dict[str, Any]:
    return {"argv": _without_assignments(found.argv or []), "condition": condition}


def _decide(docker: _Found | None, script: _Found | None, errors: list[dict[str, Any]]) -> dict[str, Any]:
    present = [(item, condition) for item, condition in ((docker, "docker"), (script, "package_script")) if item is not None]
    if not present:
        return field("unknown", reason=errors[0]["code"] if errors else "no_run_command")
    secret = any(item.argv is not None and has_secret_sign(item.argv) for item, _ in present)
    confirmed = [(item, condition) for item, condition in present
                 if item.argv is not None and _is_static(item.argv) and not has_secret_sign(item.argv)]
    every_evidence = [entry for item, _ in present for entry in item.evidence]
    candidates = [{**_command(item, condition), "evidence": list(item.evidence)} for item, condition in confirmed]
    if len(confirmed) != len(present):
        return field("candidate" if candidates else "unknown", candidates=candidates,
                     evidence=[] if candidates else every_evidence,
                     reason="secret_like_argument" if secret else "dynamic_or_multi_step")
    if any(item.env or _has_assignment(item.argv or []) for item, _ in confirmed):
        return field("candidate", candidates=candidates, reason="environment_assignment")     # 값이 동작을 바꾼다
    if len({tuple(item.argv or []) for item, _ in confirmed}) == 1:
        first, condition = confirmed[0]
        merged = list({(e["path"], e["line_start"]): e for e in every_evidence}.values())
        return field("confirmed", _command(first, condition), merged)
    return field("candidate", candidates=candidates, reason="execution_condition_not_selected")


def analyze_start_command(service_root: str | Path) -> dict[str, Any]:
    """서비스 루트의 시작 명령 하나를 판정한다.

    서비스 루트 자체가 링크면 읽지 않는다. 루트가 저장소 안에 있는지(중간 경로의 링크 포함)는 부르는 쪽이 확인해야 한다.
    """
    errors: list[dict[str, Any]] = []
    root = Path(service_root)
    if not root.is_dir() or is_link_or_reparse_point(root.lstat()):
        return {"field": field("unknown", reason="invalid_root"), "errors": [{"code": "invalid_root", "path": None}]}
    root = root.resolve()

    script = _package_script(root, errors)
    text, problem = read_service_text(root, "Dockerfile")
    if problem:
        errors.append({"code": problem, "path": "Dockerfile"})
    docker = None if text is None else _docker_start(text)

    if docker is not None and docker.argv is not None:
        if program_argv(docker.argv) in _FOLLOWED_STARTS:
            if script is None:                                  # 따라갈 스크립트가 없으면 무엇이 뜨는지 알 수 없다
                reason = "parse_error" if any(e["path"] == "package.json" for e in errors) else "no_start_script"
                return {"field": field("unknown", evidence=list(docker.evidence), reason=reason), "errors": errors}
            docker, script = _Found(script.argv, docker.evidence + script.evidence, _has_assignment(docker.argv)), None
        elif _base(docker.argv) in _PACKAGE_RUNNERS:
            docker = _Found(None, docker.evidence)              # `npm run serve`처럼 다른 스크립트를 부른다

    return {"field": _decide(docker, script, errors), "errors": errors}


# ---- 다른 모듈(`stack`·`start_scripts`)이 같은 규칙을 쓰기 위한 공개 이름. 동작은 위와 같다. ----
JSON_TOKEN = _JSON_TOKEN
dockerfile_final_stage = _final_stage
dockerfile_exec_form = _exec_form


def follows_package_script(text: str) -> bool:
    """`Dockerfile`의 시작 명령이 `npm start`처럼 `scripts.start`를 따라가는 것인지."""
    found = _docker_start(text)
    return found is not None and found.argv is not None and program_argv(found.argv) in _FOLLOWED_STARTS


def read_package(root: Path, errors: list[dict[str, Any]]) -> tuple[dict[str, Any], str]:
    """(`package.json`의 내용, 본문). 파일이 없거나 읽지 못하면 빈 값이고, 읽지 못한 이유는 `errors`에 남긴다."""
    text, problem = read_service_text(root, "package.json")
    if problem:
        errors.append({"code": problem, "path": "package.json"})
    try:
        data = json.loads(text or "{}")
    except (ValueError, RecursionError):
        errors.append({"code": "parse_error", "path": "package.json"})
        data = {}
    return (data if isinstance(data, dict) else {}), text or ""


script_line = _script_line
