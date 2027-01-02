"""Vite 설정 파일에서 실제로 내보내는 설정 찾기(#417 B-05). 중계(`api_proxy`)와 줄임 주소(`api_modules`)가 함께 쓴다. 팀 합의 전 초안이다.

exported_configs(source, pairs) -> (설정 객체들의 범위, 그것이 전부인지). 내보내는 것이 없으면 None

약속:
- `export default`와 `module.exports`가 내보내는 것만 본다. 쓰지 않는 변수에 적힌 설정은 세지 않는다.
- `defineConfig(…)`, `mergeConfig(…)`, 같은 파일의 변수, 설정을 돌려주는 함수를 푼다. 
  전부인지는 셋으로 답한다: `ONLY`(모두 함께 쓰임), `ONE_OF`(조건에 따라 그중 하나), `UNSURE`(읽지 못한 것이 있음).
"""
from __future__ import annotations

import re

from .api_address import skip_blank, split
from .api_origin import Source, bare, declaration, value_end
from .stack_js import js_functions, js_shadowed

ONLY, ONE_OF, UNSURE = "only", "one_of", "unsure"
_NAME = re.compile(r"[\w$]+")
_EXPORT = re.compile(r"(?<![\w$.])(?:export\s+default\s+|module\s*\.\s*exports\s*=(?![=>]))")
_WRAPPER = re.compile(r"(?:defineConfig|mergeConfig)\s*(?:<[^()]*>\s*)?(?=\()")
_ARROW = re.compile(r"\s*(?::[^=;{}]*)?=>\s*")
_NAMED_FUNCTION = re.compile(r"(?:async\s+)?function\b[^(]*(?=\()")
_RETURN = re.compile(r"(?<![\w$.])return\b")
_MAX_DEPTH = 5                                                   # `defineConfig(config)`의 `config`처럼 이어서 따라가는 깊이


def exported_configs(source: Source, pairs: dict[int, int]) -> tuple[list[tuple[int, int]], str] | None:
    exported = _EXPORT.search(source.code)
    return None if exported is None else _configs(source, pairs, exported.end(), value_end(source, exported.end(), len(source.code)), 0)


def _configs(source: Source, pairs: dict[int, int], start: int, end: int, depth: int) -> tuple[list[tuple[int, int]], str]:
    """식이 말하는 설정 객체들의 (여는 자리, 닫는 자리)와, 그것뿐인지. `defineConfig(…)`, 변수, 설정을 돌려주는 함수를 푼다."""
    start, end = bare(source, start, end)
    code = source.code
    if depth > _MAX_DEPTH or start >= end:
        return [], UNSURE
    if code[start] == "{" and pairs.get(start) == end - 1:
        return [(start, end - 1)], ONLY
    wrapper = _WRAPPER.match(code, start, end)
    if wrapper and pairs.get(wrapper.end()) == end - 1:
        return _all(source, pairs, [part for part in split(code, wrapper.end() + 1, end - 1, ",") if skip_blank(source.text, *part) < part[1]], depth)
    if _NAME.fullmatch(code, start, end):
        place, settled = declaration(code, code[start:end], start)
        declared = re.compile(rf"(?:(?:const|let|var)\s+)?{re.escape(code[start:end])}\s*(?::[^=;(){{}}]*)?=(?![=>])").match(code, place) if settled else None
        return _configs(source, pairs, declared.end(), value_end(source, declared.end(), len(code)), depth + 1) if declared else ([], UNSURE)
    body = _function_body(code, pairs, start)
    if body is None:
        return [], UNSURE
    if code[body] != "{" or pairs.get(body) != end - 1:
        return _configs(source, pairs, body, end, depth + 1)
    returns = []
    for found in _RETURN.finditer(code, body, end):
        inner = max((item for item in js_functions(code) if item.start <= found.start() <= item.end), key=lambda item: item.start, default=None)
        if inner is not None and inner.end == end - 1:           # 안쪽의 다른 함수가 돌려주는 값은 뺀다
            returns.append((found.end(), value_end(source, found.end(), len(code))))
    configs, whole = _all(source, pairs, returns, depth)
    return configs, ONE_OF if whole == ONLY and len(returns) > 1 else whole      # 돌려주는 곳이 여럿이면 어느 것인지 모른다


def _all(source: Source, pairs: dict[int, int], places: list[tuple[int, int]], depth: int) -> tuple[list[tuple[int, int]], str]:
    found = [_configs(source, pairs, *place, depth + 1) for place in places]
    answers = {whole for _, whole in found} or {UNSURE}
    return [config for configs, _ in found for config in configs], next(answer for answer in (UNSURE, ONE_OF, ONLY) if answer in answers)


def _function_body(code: str, pairs: dict[int, int], start: int) -> int | None:
    """`({ mode }) => …`이나 `function (…) {…}`의 본문이 시작하는 자리."""
    if named := _NAMED_FUNCTION.match(code, start):
        close = pairs.get(named.end())
        body = re.compile(r"\s*(?::[^{}]*)?(?=\{)").match(code, close + 1) if close is not None else None
        return body.end() if body else None
    start = re.compile(r"(?:async\b\s*)?").match(code, start).end()
    name = _NAME.match(code, start)
    close = pairs.get(start) if code.startswith("(", start) else name.end() - 1 if name else None
    arrow = _ARROW.match(code, close + 1) if close is not None else None
    return arrow.end() if arrow else None


def object_at(source: Source, pairs: dict[int, int], start: int, end: int) -> tuple[int, int] | None:
    """`{…}`의 (여는 자리, 닫는 자리). 같은 파일의 `const rules = {…}`를 가리키는 이름이면 그것을 쓴다."""
    start, end = bare(source, start, end)
    name = _NAME.fullmatch(source.code, start, end)
    if name:
        place, settled = declaration(source.code, name.group(), start)
        if place is None or not settled or js_shadowed(source.code, name.group(), start):
            return None
        opened = re.compile(rf"(?:(?:const|let|var)\s+)?{re.escape(name.group())}\s*(?::[^=;(){{}}]*)?=\s*(?=\{{)").match(source.code, place)
        if opened is None:
            return None
        start = opened.end()
        after = pairs.get(start)
        return None if after is None else (start, after)
    return (start, end - 1) if source.code.startswith("{", start) and pairs.get(start) == end - 1 else None


def spreads(source: Source, opened: int, close: int) -> bool:
    return any(source.code.startswith("...", skip_blank(source.text, first, last)) for first, last in split(source.code, opened + 1, close, ","))
