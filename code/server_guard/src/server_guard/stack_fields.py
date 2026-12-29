"""① 판정의 네 필드. 찾은 근거로 확정·후보·미확인을 정한다. 언어 이름은 모르고 `stack_base._Language`의 자리만 부른다.

- `_is_server`: 시작하는 방법이 모두 서버를 띄울 때만 확정한다. 시작 명령이 아예 없으면 흔한 이름의 진입 파일로 확정하고, 해석하지 못한 명령이 있으면 후보다.
- `_language`: 시작 명령과 선언 파일이 가리키는 언어.
- `_version_field`: 선언한 값끼리, 그리고 Docker 이미지 태그와 맞는지.
- `_framework`: 진입 파일이 가져온 것, 없으면 실행 의존성 하나.
"""
from __future__ import annotations

import re
from typing import Any

from .build_run import valid_version
from .poc_fields import evidence, field
from .stack_base import Found, Proof, _Files, _Language, _Way, _add, _candidates, _pick
from .stack_runtime import LANGUAGES, _Runtime
from .start_command import dockerfile_readings, program_argv

# ---- is_server ----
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
        if line and runtime.no_command:
            return field("confirmed", True, [line])
        proofs = [line] if line else []                          # 해석하지 못한 명령이 이 파일을 띄우는지는 모른다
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


# ---- language ----


def _language(files: _Files, runtime: _Runtime) -> dict[str, Any]:
    found: Found = {}
    reason = runtime.lowered
    for name in runtime.names:
        proof, language = runtime.proofs.get(name, []), LANGUAGES.get(name)
        values, unsure = language.dialects(files, runtime.sources, proof) if language and language.dialects else ({name: proof}, None)
        found.update(values)
        reason = reason or unsure
    if not runtime.from_function and not runtime.has_source:
        reason = reason or "source_not_found"
    return _candidates(found, reason) if reason else _pick(found, "")


# ---- version ----
_IMAGE_VERSION = re.compile(r"\d+(?:\.\d+)*(?=$|[-_+])")
_PLAIN_VERSION = re.compile(r"\d+(?:\.\d+)*")
_CONSTRAINT = re.compile(r"(|=|==|>=|<=|>|<|\^|~|~=)v?(\d+(?:\.\d+)*)(?:\.[xX*])*")


def _declared_versions(files: _Files, language: _Language) -> tuple[Found, bool]:
    """({선언한 값: 근거}, 값의 모양을 알아보지 못한 선언이 있었는지)."""
    found: Found = {}
    odd = False
    for value, path, line in language.versions(files):
        text = " ".join(value.split()) if isinstance(value, str) else ""
        text = re.sub(r"^[vV](?=\d)", "", text)
        if text in ("", "*") or "$" in text:                     # 값이 아니거나 다른 자리의 값을 가리킨다
            continue
        if valid_version(text):
            _add(found, text, evidence(path, line))
        else:
            odd = True
    return found, odd


def _runs_on(language: _Language, declared: str, image: str) -> bool | None:
    """Docker 이미지의 버전에서 선언한 버전을 쓸 수 있는지."""
    if language.newer_runs and _PLAIN_VERSION.fullmatch(declared):
        return language.newer_runs(declared, image)
    return _allows(declared, image)


def _image_version(files: _Files, language: _Language) -> Found:
    readings = dockerfile_readings(files.text("Dockerfile") or "")
    return {version: proof for instructions in readings for version, proof in _stage_image(instructions, language).items()}


def _stage_image(instructions: list[tuple[str, str, int, int]], language: _Language) -> Found:
    """Dockerfile 마지막 단계의 베이스 이미지 태그. 앞 단계를 `FROM <이름>`으로 이으면 그 단계의 이미지다."""
    stages: dict[str, tuple[str, int, int]] = {}
    last: tuple[str, int, int] | None = None
    for name, args, start, end in instructions:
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
    if image.lower() not in language.images or match is None or not valid_version(match.group()):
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


def _version_field(files: _Files, language: _Language) -> dict[str, Any]:
    declared, odd = _declared_versions(files, language)
    image = _image_version(files, language)
    if not declared and not odd:
        return _candidates(image, "docker_base_image") if image else field("unknown", reason="not_declared")
    if any(_runs_on(language, value, tag) is False for value in declared for tag in image):       # 합치기 전의 선언과 하나씩 대조한다
        return _candidates({**image, **declared}, "conflicting_evidence")
    declared = _settled(declared)
    if odd:
        return _candidates(declared, "unsupported_version_format") if declared else field("unknown", reason="unsupported_version_format")
    if len(declared) == 1 and any(_runs_on(language, value, tag) is None for value in declared for tag in image):
        return _candidates({**image, **declared}, "docker_tag_unverified")       # `node:20`이 `20.11.x`인지 태그로는 모른다
    return _pick(declared, "conflicting_evidence")


# ---- framework ----


def _without_underlying(found: Found) -> Found:
    """진입 파일이 함께 가져왔으면 프레임워크가 안에서 쓰는 것은 따로 세지 않는다(FastAPI의 Starlette, NestJS의 Express·Fastify)."""
    hidden = {name for top, below in (("fastapi", ("starlette",)), ("nestjs", ("express", "fastify"))) if top in found for name in below}
    return {name: proof for name, proof in found.items() if name not in hidden}


def _framework(files: _Files, language: _Language, entries: list[str]) -> dict[str, Any]:
    declared, development = language.dependencies(files)
    imported, unsure = language.imports(files, entries)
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
