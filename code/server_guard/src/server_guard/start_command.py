"""④ 시작 명령 판정(#417 PoC). 저장소 파일만 읽고 명령은 실행하지 않는다.

돌려주는 모양: {"field": {"status", "value", "candidates", "evidence", "reason"}, "errors": [{"code", "path"}]}
value·candidates의 명령은 {"argv": [...], "condition": "docker" | "package_script"}이다.

판정 규칙
- 서비스 루트의 `Dockerfile` 마지막 단계의 ENTRYPOINT + CMD(앞 단계를 `FROM <이름>`으로 이으면 물려받는다)와 `package.json`의 `scripts.start`를 본다.
- Docker 명령이 `npm start`면 `scripts.start`를 한 번만 따라가 **따라간 명령**을 적고 근거를 두 곳 남긴다.
- 명령이 하나거나 같으면 confirmed, 서로 다르면 candidate(`execution_condition_not_selected`).
- 셸 연산자·환경변수·셸 스크립트·다른 스크립트 호출·`prestart`가 있으면 확정하지 않는다(`dynamic_or_multi_step`).
- 근거가 없으면 unknown(`no_run_command`). 파일 하나를 읽지 못하면 errors에 남기고 나머지로 판정한다.

파일은 `analyzer_llm.read_safe_bytes`로만 읽는다(링크·키 파일·하드링크 거부, 크기 상한). 비밀값 모양의 인자는 가려서 돌려준다.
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
_SHELL_OPERATORS = re.compile(r"&|\||;|<|>|\$|`|\*|\n|(?:^|\s)#")
_HEREDOC = re.compile(r"<<-?\s*([\"']?)([A-Za-z_][A-Za-z0-9_]*)\1")
# 인자·설정의 이름에 이 조각이 있으면 비밀값이 뒤따른다고 본다. 긴 조각은 어디에 있어도, 짧은 조각(pass·auth·key·sig)은
# 단어의 시작(`--key`, `KEY=`)이나 낙타 표기의 새 단어(`signingKey`)일 때만 — `monkey`·`keyboard`·`author`는 건드리지 않는다.
SECRET_NAME_PATTERN = (r"(?:(?i:secret|token|passw|passphrase|pwd|api[_-]?key|access[_-]?key|account[_-]?key|credential|requirepass|masterauth"
                       r"|authorization|private[_-]?key|signature|cookie)"
                       r"|(?<![A-Za-z])(?i:pass|auth|key|sig)(?![a-z])"
                       r"|(?<=[a-z0-9])(?:Key|Pass|Auth|Sig)(?![a-z]))")
_SECRET_NAME = re.compile(SECRET_NAME_PATTERN)
_AUTH_SCHEME = re.compile(r"(?i)(?:^|[\s=:\"'])(?:bearer|basic)\s+\S")
_VALUE_FOLLOWS = re.compile(r"(?i)\s*[\"']?(?:bearer|basic|(?:proxy-)?authorization)[\"']?\s*:?\s*")
_SECRET_SEPARATOR = re.compile(r"[=:]")
_URL_PASSWORD = re.compile(r"(://[^/\s:@]*:)\S+(@)")             # 비밀번호 속 `@`까지 가리려고 마지막 `@`까지 잡는다
_URL_USER = re.compile(r"(://)[^/\s:@]+(@)")                        # `https://<토큰>@host`


@dataclass(frozen=True)
class _Found:
    argv: list[str] | None          # None이면 읽었지만 정적으로 확정할 수 없다
    evidence: tuple[dict[str, Any], ...]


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


def _instructions(text: str) -> list[tuple[str, str, int, int]]:
    """Dockerfile의 (명령, 인자, 시작 줄, 끝 줄). 주석·heredoc 본문은 명령으로 읽지 않는다."""
    out: list[tuple[str, str, int, int]] = []
    buffer, start, waiting = "", 0, []
    for number, line in enumerate(text.split("\n"), 1):
        if waiting:                                             # heredoc 본문 — 끝 표시까지 건너뛴다
            if line.strip() == waiting[0]:
                waiting.pop(0)
            continue
        stripped = line.strip()
        if stripped.startswith("#") or (not stripped and not buffer):
            continue
        if not buffer:
            start = number
        if stripped.endswith("\\"):
            buffer += line.rstrip()[:-1] + " "
            continue
        buffer += line
        parts = buffer.split(None, 1)
        buffer = ""
        if not parts:
            continue
        name, args = parts[0].upper(), parts[1].strip() if len(parts) > 1 else ""
        out.append((name, args, start, number))
        if name in ("RUN", "COPY", "ADD"):
            waiting = [match.group(2) for match in _HEREDOC.finditer(args)]
    return out


def _final_stage(text: str) -> tuple[tuple[str, int, int] | None, tuple[str, int, int] | None]:
    """마지막 단계에서 실제로 쓰이는 (ENTRYPOINT, CMD)."""
    stages: dict[str, tuple[Any, Any]] = {}
    entrypoint = command = None
    alias, own_command = None, False
    for name, args, start, end in _instructions(text):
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
    return (tokens[1:] if tokens[:1] == ["exec"] else tokens) or None


def _program(argv: list[str]) -> list[str]:
    """앞의 init 래퍼(`tini --`)와 `이름=값` 대입을 뺀 명령."""
    index = 0
    if argv and argv[0].rsplit("/", 1)[-1] in _INIT_WRAPPERS and "--" in argv:
        index = argv.index("--") + 1
    while index < len(argv) and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*=.*", argv[index], re.S):
        index += 1
    return argv[index:]


def _base(argv: list[str]) -> str:
    program = _program(argv)
    return program[0].rsplit("/", 1)[-1].lower() if program else ""


def _is_static(argv: list[str]) -> bool:
    program = _program(argv)
    if not program or program[0].startswith("-") or any("$" in token or "`" in token for token in argv):
        return False
    base = _base(argv)
    if base in _SHELLS or "entrypoint" in base:
        return False
    return not any(token.endswith(".sh") for token in program)


def _docker_argv(entrypoint: tuple[str, int, int] | None, command: tuple[str, int, int] | None) -> _Found | None:
    used = [item for item in (entrypoint, command) if item is not None]
    if not used:
        return None
    lines = tuple(evidence("Dockerfile", start, end) for _, start, end in used)
    argv: list[str] | None = None
    if entrypoint is not None and entrypoint[0] not in ("", "[]"):
        head = _exec_form(entrypoint[0])
        if head is None:                                        # shell 형식 ENTRYPOINT는 CMD를 무시한다
            return _Found(_split_shell(entrypoint[0]), (evidence("Dockerfile", entrypoint[1], entrypoint[2]),))
        tail = [] if command is None else _exec_form(command[0])
        argv = None if tail is None else head + tail            # exec ENTRYPOINT + shell CMD는 `/bin/sh -c`가 인자로 붙는다
    elif command is not None:
        exec_form = _exec_form(command[0])
        if exec_form == []:
            return None
        argv = exec_form if exec_form is not None else _split_shell(command[0])
    else:
        return None
    return _Found(argv, lines)


def _script_line(text: str) -> int:
    scripts = text.find('"scripts"')
    match = re.compile(r'"start"\s*:').search(text, max(scripts, 0))
    return text.count("\n", 0, match.start()) + 1 if match else 1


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
    argv = _split_shell(start)
    if argv is not None and (_base(argv) in _PACKAGE_RUNNERS or "prestart" in scripts or "poststart" in scripts):
        argv = None                                             # 다른 스크립트를 함께 부른다(다단계)
    return _Found(argv, (evidence("package.json", _script_line(text)),))


def _expects_value(token: str) -> bool:
    """값이 다음 인자에 오는 모양인지: 비밀 이름의 플래그(`--password`·`--Jwt:Secret`), `이름=`·`이름:`, `Bearer`·`Authorization`."""
    if _VALUE_FOLLOWS.fullmatch(token):
        return True
    name = _SECRET_NAME.search(token)
    if not name:
        return False
    if token.endswith(("=", ":")):
        return True
    return token.startswith("-") and "=" not in token[name.end():]      # `:`는 이름의 일부일 수 있다


def _mask(argv: list[str]) -> list[str]:
    """비밀값 모양이거나 비밀 이름과 함께 있는 값을 가린다. 이름은 인자 어디에 있어도 본다(URL 질의·연결 문자열·헤더).

    이름과 모양으로 어림하는 것이라 모든 비밀값을 잡지는 못한다. 이름이 드러나지 않는 값(`-p <값>` 같은 한 글자 옵션,
    위치 인자)은 그대로 남으므로 결과 기록은 비밀값이 없는 저장소를 전제로 다룬다.
    """
    masked: list[str] = []
    hide_next = False
    for token in argv:
        if hide_next:                                           # 값이 `-`로 시작해도 가린다
            masked.append("***")
        elif SECRET_VALUE.search(token) or _AUTH_SCHEME.search(token):
            masked.append("***")
        else:
            shown = _URL_USER.sub(r"\1***\2", _URL_PASSWORD.sub(r"\1***\2", token))
            name = _SECRET_NAME.search(shown)
            if name:
                separator = _SECRET_SEPARATOR.search(shown, name.end())
                if any(c.isspace() for c in shown):             # 값이 이름 앞뒤 어디든 있을 수 있어 통째로 가린다
                    shown = "***"
                elif separator and separator.end() < len(shown):
                    shown = shown[:separator.end()] + "***"
            masked.append(shown)
        hide_next = _expects_value(token)
    return masked


def _command(found: _Found, condition: str) -> dict[str, Any]:
    return {"argv": _mask(found.argv or []), "condition": condition}


def _decide(docker: _Found | None, script: _Found | None, errors: list[dict[str, Any]]) -> dict[str, Any]:
    present = [(item, condition) for item, condition in ((docker, "docker"), (script, "package_script")) if item is not None]
    if not present:
        return field("unknown", reason=errors[0]["code"] if errors else "no_run_command")
    confirmed = [(item, condition) for item, condition in present if item.argv is not None and _is_static(item.argv)]
    every_evidence = [entry for item, _ in present for entry in item.evidence]
    candidates = [{**_command(item, condition), "evidence": list(item.evidence)} for item, condition in confirmed]
    if len(confirmed) != len(present):
        return field("candidate" if candidates else "unknown", candidates=candidates,
                     evidence=[] if candidates else every_evidence, reason="dynamic_or_multi_step")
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
    docker = None if text is None else _docker_argv(*_final_stage(text))

    if docker is not None and docker.argv is not None:
        if _program(docker.argv) in _FOLLOWED_STARTS:
            if script is None:                                  # 따라갈 스크립트가 없으면 무엇이 뜨는지 알 수 없다
                reason = "parse_error" if any(e["path"] == "package.json" for e in errors) else "no_start_script"
                return {"field": field("unknown", evidence=list(docker.evidence), reason=reason), "errors": errors}
            docker, script = _Found(script.argv, docker.evidence + script.evidence), None
        elif _base(docker.argv) in _PACKAGE_RUNNERS:
            docker = _Found(None, docker.evidence)              # `npm run serve`처럼 다른 스크립트를 부른다

    return {"field": _decide(docker, script, errors), "errors": errors}
