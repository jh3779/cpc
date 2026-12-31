"""① 판정의 런타임: 시작 명령과 선언 파일이 어느 언어를 가리키는지, 섞였는지. 지원하는 언어의 목록(`LANGUAGES`)도 여기에 둔다.

언어를 더하려면 `_Language`를 채운 모듈을 만들어 `LANGUAGES`에 넣는다. 시작 파일은 `entry_port`가 찾는다. 그 언어의 시작 명령(`go run main.go`)에서
파일 경로를 찾지 못하면 `_Language.serves`는 불리지 않고, 서버 여부는 다른 근거가 없는 한 확정되지 않는다. 그러니 `entry_port`도 함께 고친다."""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from .analyzer_rules import ProjectProfile, analyze_rules
from .poc_fields import SKIPPED_DIRS, evidence
from .stack_base import Found, Proof, _Files, _add
from .stack_java import JAVA
from .stack_node import NODE
from .stack_python import PYTHON
from .start_command import program_argv

MAX_WALKED_FILES = 5000

LANGUAGES = {language.name: language for language in (PYTHON, NODE, JAVA)}
_MANIFESTS = {**{name: language.name for language in LANGUAGES.values() for name in language.manifests},
              "go.mod": "go", "Gemfile": "ruby", "composer.json": "php", "Cargo.toml": "rust"}      # 아직 판정하지 않지만 섞였는지는 본다
_SOURCES = {suffix: language.name for language in LANGUAGES.values() for suffix in language.suffixes}


def _command_runtime(argv: list[str], condition: str) -> str | None:
    program = program_argv(argv)
    base = program[0].rsplit("/", 1)[-1].lower() if program else ""
    known = next((language.name for language in LANGUAGES.values()
                  if base in language.programs or language.program and language.program.fullmatch(base)), None)
    return known or next((language.name for language in LANGUAGES.values() if condition in language.conditions), None)


def _first_line(text: str | None) -> int:
    """빈 줄과 주석이 아닌 첫 줄."""
    return next((n for n, line in enumerate((text or "").split("\n"), 1)
                 if line.strip() and not line.lstrip().startswith(("#", "//"))), 1)


def _commands(start: dict[str, Any]) -> list[tuple[list[str], str, Proof]]:
    if start["status"] == "confirmed":
        return [(start["value"]["argv"], start["value"]["condition"], start["evidence"])]
    return [(c["argv"], c["condition"], c["evidence"]) for c in start["candidates"]]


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
        self.no_command = start["field"]["reason"] == "no_run_command"      # 명령은 있는데 해석하지 못했거나 파일을 읽지 못한 것과 구분한다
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
            profile = analyze_rules(files.root, skip_dirs=SKIPPED_DIRS)
            if profile.kind == "function" and profile.runtime in LANGUAGES:
                self.name, self.names, self.from_function = profile.runtime, [profile.runtime], True
                self.proofs[self.name] = _profile_proof(files, profile, ("runtime",)) or _profile_proof(files, profile, ("kind",))

    @property
    def has_source(self) -> bool:
        return any(_SOURCES[suffix] == self.name for suffix in self.sources)
