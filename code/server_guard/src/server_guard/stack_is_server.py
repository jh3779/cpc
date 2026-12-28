"""① 판정의 `is_server` 필드: 시작하는 방법이 모두 서버를 띄울 때만 확정한다."""
from __future__ import annotations

from typing import Any

from .poc_fields import evidence, field
from .stack_base import Proof, _Files, _Language, _Way, _candidates
from .stack_languages import LANGUAGES
from .stack_runtime import _Runtime
from .start_command import program_argv

_SERVER_COMMANDS = {command: framework for language in LANGUAGES.values() for command, framework in language.server_commands.items()}
_RUNNERS = [runner for language in LANGUAGES.values() for runner in language.runners]


def _server_command(argv: list[str], framework: str | None) -> bool:
    """실행하는 프로그램 바로 뒤의 하위 명령만 본다. 스크립트에 넘긴 인자(`python job.py flask run`)는 명령이 아니다."""
    words = program_argv(argv)
    for runner in _RUNNERS:
        if words[:len(runner)] == runner:
            words = words[len(runner):]
    for language in LANGUAGES.values():
        words = language.command_words(words)
    return len(words) > 1 and framework is not None and _SERVER_COMMANDS.get((words[0].rsplit("/", 1)[-1], words[1])) == framework


def _serves(files: _Files, language: _Language, way: _Way, framework: str | None) -> tuple[Proof, bool]:
    """(이 방법으로 시작하면 서버가 뜬다는 근거 줄, 확실한지)."""
    if way.module:                                               # `uvicorn 모듈:객체`는 그 자체가 서버다
        return way.proof + way.lines, way.sure_module
    sure = not way.replaced and not language.preloads(files, way)
    if _server_command(way.argv, framework):
        return way.proof, sure
    if way.path is None:
        return [], False
    line, known = language.serves(files, way.path)
    return (way.proof + way.lines + [line], sure and known) if line else ([], False)


def _is_server(files: _Files, runtime: _Runtime, language: _Language, ways: list[_Way], guessed: str | None,
               framework: dict[str, Any], static: str | None) -> dict[str, Any]:
    """시작하는 방법이 모두 서버를 띄울 때만 확정한다."""
    if ways:
        shown = [_serves(files, language, way, framework["value"]) for way in ways]
        proofs = [item for proof, _ in shown for item in proof]
        if runtime.settled and all(sure for _, sure in shown):
            return field("confirmed", True, _unique(proofs))
    else:
        line = language.guessed(files, guessed) if guessed else None
        if line:
            return field("confirmed", True, [line])
        proofs = []
    compiled = [item for way in ways if (lines := language.compiled_source(files, way.argv)) for item in way.proof + lines]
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
