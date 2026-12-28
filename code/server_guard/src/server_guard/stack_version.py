"""① 판정의 `version` 필드: 선언한 값끼리, 그리고 Docker 이미지 태그와 맞는지."""
from __future__ import annotations

import re
from typing import Any

from .build_run import valid_version
from .poc_fields import evidence, field
from .stack_base import Found, _Files, _Language, _add, _candidates, _pick
from .start_command import dockerfile_instructions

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
