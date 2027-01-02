"""#417 `start_script`: 서비스가 시작할 때 도는 셸 스크립트 하나. 저장소 파일만 읽고 실행하지 않는다.

find_start_script(root, start_field) -> {"field": {"status", "value", "candidates", "evidence", "reason"}, "errors": [{"code", "path"}]}

- `Dockerfile`이 띄우는 스크립트는 `start_scripts.find_start_scripts`의 판정을 그대로 쓴다. 여기서는 어느 `COPY`가 그 파일을 넣었는지만 더 찾는다.
- Docker가 `npm start`를 부르면, 그 `CMD`를 `scripts.start`의 명령으로 바꿔 이미지에 그 스크립트가 있는지 따로 본다. `.dockerignore`가 뺄 수 있는 파일은 확정하지 않는다.
- 시작 명령이 직접 실행하는 파일에 실행 권한이 있는지 확인하지 못하면 후보(`exec_permission_unverified`)다(`script_permission`).
- `package.json`의 `scripts.start`는 서비스 폴더에서 도는 셸 명령이므로, 폴더를 통째로 넣은 컨테이너의 `CMD`로 바꿔 같은 판정에 넘긴다.
- 확정은 시작 방법이 모두 같은 스크립트 하나를 분명히 실행할 때뿐이다. Docker와 `npm start`가 다르면 후보(`execution_condition_not_selected`)다.
- 시작 명령을 확정했고 스크립트를 띄우지 않으면 `not_applicable`, 이름은 나왔지만 저장소의 어느 파일인지 모르면 `unknown`(`script_not_found`)이다.
"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field as attribute
from pathlib import Path
from typing import Any

from .entry_port import may_be_left_out
from .poc_fields import evidence, field
from .script_permission import may_be_refused
from .start_command import dockerfile_final_stage, dockerfile_readings, follows_package_script, read_package, read_service_text, script_line
from .start_scripts import StartScript, find_start_scripts

Item = dict[str, Any]
_Read = Callable[[Path], str]


@dataclass(frozen=True)
class _Way:
    """시작하는 방법 하나(Docker나 `npm start`)가 띄우는 스크립트들."""
    scripts: list[StartScript]
    proof_of: Callable[[StartScript], list[Item]]
    left_out: frozenset[Path] = attribute(default_factory=frozenset)          # 이미지에서 빠질 수 있는 스크립트
    refused: frozenset[Path] = attribute(default_factory=frozenset)           # 실행 권한이 없을 수 있는 스크립트


def find_start_script(root: Path, start: Item) -> dict[str, Any]:
    """`root`는 확인하고 푼 서비스 폴더, `start`는 `analyze_start_command`가 낸 칸이다."""
    if start["reason"] == "no_run_command":
        return {"field": field("unknown", reason="no_run_command"), "errors": []}
    errors: list[Item] = []
    ways = [way for way in (_docker_way(root, errors), _package_way(root, errors)) if way is not None]
    return {"field": _decide(root, start, ways), "errors": errors}


def _decide(root: Path, start: Item, ways: list[_Way]) -> Item:
    settled = start["status"] == "confirmed"
    used = [[script for script in way.scripts if script.runs or not settled] for way in ways]     # 확정한 명령의 인자로 나온 `.sh`는 시작 스크립트가 아니다
    if settled and not any(used):
        return field("not_applicable", reason="not_a_script")
    found: dict[str, list[Item]] = {}
    lost: list[Item] = []
    for way, scripts in zip(ways, used, strict=True):
        for script in scripts:
            proofs = found.setdefault(script.path.relative_to(root).as_posix(), []) if script.path is not None else lost
            proofs += way.proof_of(script)
    if not found:
        commands = [*start["evidence"], *(proof for option in start["candidates"] for proof in option["evidence"])]
        # 근거가 없으면 시작 명령이 적힐 파일을 읽지 못한 것이다
        return field("unknown", evidence=lost or commands, reason="script_not_found" if lost else "start_command_unresolved" if commands else start["reason"])
    left_out = any(script.path in way.left_out for way, scripts in zip(ways, used, strict=True) for script in scripts)
    if len(found) == 1 and not lost and all(len(scripts) == 1 and scripts[0].runs for scripts in used):
        path, proofs = next(iter(found.items()))
        doubt = "container_path_unverified" if left_out else "exec_permission_unverified" if any(script.path in way.refused for way in ways for script in way.scripts) else None
        return field("candidate", candidates=[{"value": path, "evidence": proofs}], reason=doubt) if doubt else field("confirmed", path, proofs)
    if lost or not all(script.runs for scripts in used for script in scripts):
        reason = "start_command_unresolved"
    else:
        reason = "multiple_scripts" if any(len(scripts) > 1 for scripts in used) else "execution_condition_not_selected"
    return field("candidate", candidates=[{"value": path, "evidence": proofs} for path, proofs in found.items()], reason=reason)


# ---- 시작하는 방법 ----

def _docker_way(root: Path, errors: list[Item]) -> _Way | None:
    """`Dockerfile`에 시작 명령이 없으면 None이다."""
    text = _text(root, "Dockerfile", errors)
    starts = sorted({used[1:] for instructions in dockerfile_readings(text) for used in dockerfile_final_stage(instructions) if used})
    if not starts:
        return None
    follows = follows_package_script(text)
    if follows:
        command = _package_start(read_package(root, errors)[0])
        if command is None:
            return None
        text = _started_by(text, command)
    given = {"Dockerfile": text}
    scripts = find_start_scripts(root, _reader(root, errors, given), peek=_reader(root, None, given))
    left_out = frozenset(script.path for script in scripts if script.path is not None and may_be_left_out(root, script.path.relative_to(root).as_posix(), errors))

    def proof_of(script: StartScript) -> list[Item]:
        return [*_copied_by(root, text, script), *([evidence("Dockerfile", *lines) for lines in starts] if follows else [evidence(*script.pointed_by)])]
    return _Way(scripts, proof_of, left_out, _refused(root, text, scripts, in_image=True))


def _refused(root: Path, text: str, scripts: list[StartScript], *, in_image: bool) -> frozenset[Path]:
    return frozenset(script.path for script in scripts if script.path is not None and may_be_refused(root, text, script.path, in_image=in_image))


def _started_by(text: str, command: str) -> str:
    """`Dockerfile`의 시작 명령을 모두 지우고 `command`로 시작하게 한 글. 옮길 수 없는 명령이면 시작 명령이 없는 글이다. 줄 번호는 그대로다."""
    lines = text.split("\n")
    for instructions in dockerfile_readings(text):
        for name, _, start, end in instructions:
            if name in ("CMD", "ENTRYPOINT"):
                lines[start - 1:end] = [""] * (end - start + 1)
    return "\n".join([*lines, f"CMD {command}" if _is_plain(command) else "", ""])


def _package_start(package: Item) -> str | None:
    scripts = package.get("scripts")
    command = scripts.get("start") if isinstance(scripts, dict) else None
    return command if isinstance(command, str) and command.strip() else None


def _is_plain(command: str) -> bool:
    """`CMD`에 옮겨도 뜻이 같은 명령인지. 여러 줄이거나 배열·heredoc으로 읽힐 글은 달라진다."""
    return "\n" not in command and "\r" not in command and "<<" not in command and not command.rstrip().endswith("\\") and not command.lstrip().startswith("[")


def _package_way(root: Path, errors: list[Item]) -> _Way | None:
    package, text = read_package(root, errors)
    command = _package_start(package)
    if command is None:
        return None
    line = evidence("package.json", script_line(text, "start"))
    dockerfile = f"FROM scratch\nWORKDIR /service\nCOPY . .\nCMD {command}\n"
    found = find_start_scripts(root, _reader(root, errors, {"package.json": dockerfile}), "package.json", _reader(root, None)) if _is_plain(command) else []
    return _Way(found, lambda _script: [line], refused=_refused(root, dockerfile, found, in_image=False))


def _copied_by(root: Path, text: str, script: StartScript) -> list[Item]:
    """그 파일을 이미지에 넣은 `COPY`·`ADD`. 뒤에서부터 지워 보며, 지우면 그 파일을 찾지 못하게 되는 줄을 고른다."""
    lines = text.split("\n")
    copies = [item for item in dockerfile_readings(text)[0] if item[0] in ("COPY", "ADD")]

    def found_without(last: int) -> bool:
        kept = list(lines)
        for _, _, start, end in copies[len(copies) - last:]:
            kept[start - 1:end] = [""] * (end - start + 1)
        read = _reader(root, None, {"Dockerfile": "\n".join(kept)})
        return any(other.path == script.path for other in find_start_scripts(root, read))

    if script.path is None or not copies or found_without(len(copies)):
        return []
    kept, removed = 0, len(copies)                       # `kept`줄을 지워도 찾고, `removed`줄을 지우면 찾지 못한다
    while removed - kept > 1:
        middle = (kept + removed) // 2
        kept, removed = (middle, removed) if found_without(middle) else (kept, middle)
    _, _, start, end = copies[len(copies) - removed]
    return [evidence("Dockerfile", start, end)]


# ---- 읽기 ----

def _text(root: Path, name: str, errors: list[Item] | None) -> str:
    text, problem = read_service_text(root, name)
    if problem and errors is not None and {"code": problem, "path": name} not in errors:
        errors.append({"code": problem, "path": name})
    return text or ""


def _reader(root: Path, errors: list[Item] | None, given: dict[str, str] | None = None) -> _Read:
    """`find_start_scripts`에 넘길 읽기 함수. `errors`가 None이면 읽지 못해도 적지 않고, `given`의 파일은 그 글로 대신한다."""
    def read(path: Path) -> str:
        name = path.relative_to(root).as_posix()
        return given[name] if given and name in given else _text(root, name, errors)
    return read
