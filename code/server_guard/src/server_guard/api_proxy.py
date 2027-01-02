"""Vite 설정의 개발용 중계(`server.proxy`) 읽기(#417 B-05). 설정 파일을 글자로만 읽고 실행하지 않는다. 팀 합의 전 초안이다.

find_proxies(text) -> Proxies

약속:
- 중계는 개발 서버(`dev`)와 미리 보기 서버(`preview`)에서만 쓴다. **운영에서 그 주소로 연결된다는 근거가 아니다.** 그래서 호출의 주소에 반영하지 않고 따로 돌려준다.
- `match`는 중계할 주소의 앞부분이다. `^`로 시작하면 Vite처럼 정규식으로 본다(`pattern`이 True).
- `rewrite`는 넘기기 전에 주소를 고치는 규칙 (찾을 정규식, 바꿀 글자)다. 고치는 것은 있는데 읽지 못하거나 정규식에 `i`·`g` 같은 옵션이 있으면 `notes`에 `rewrite_unread`를 남긴다.
- `bypass`가 있으면 어떤 요청은 중계하지 않을 수 있어 `notes`에 `bypass`를 남긴다.
- 내보내는 설정(`export default`, `module.exports`)에서만 찾는다. 쓰지 않는 변수에 적힌 중계는 세지 않는다.
- 조건에 따라 달라지거나, 다른 파일에서 가져오거나, `...`로 펼친 설정은 짐작하지 않고 `complete`를 False로 둔다.
- `complete`가 True여도 이 글에 적힌 중계를 다 읽었다는 뜻이지, 프로젝트에 다른 중계가 없다는 뜻이 아니다.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from .api_address import Address, address_of, setting, skip_blank, split
from .api_client import read_value
from .api_modules import Project
from .api_origin import Origin, Source, bare, line_of, source_of
from .api_vite import ONLY, exported_configs, object_at, spreads
from .secret_values import redact_secrets
from .stack_js import js_pairs

DEV, PREVIEW = "dev", "preview"
_ENTRY = re.compile(r"""(?:"((?:\\.|[^"\\\n])*)"|'((?:\\.|[^'\\\n])*)'|([\w$]+))\s*:""")
_REPLACE = re.compile(r"""\(?\s*([\w$]+)\s*(?::\s*string\s*)?\)?\s*=>\s*\1\s*\.\s*replace\s*\(\s*(?:/((?:\\.|[^/\\\n])+)/|(["'])([^"'\\\n]*)\3)\s*,\s*(["'])([^"'\\\n]*)\5\s*,?\s*\)""")
_MAX_TEXT = 200


@dataclass(frozen=True)
class ProxyRule:
    match: str                                                   # 중계할 주소의 앞부분이나 정규식
    pattern: bool                                                # `match`가 정규식인지
    target: Address                                              # 넘겨받는 서버
    used_in: str                                                 # DEV · PREVIEW. 운영에서는 쓰지 않는다
    line: int
    rewrite: tuple[str, str] | None = None
    notes: tuple[str, ...] = ()
    origins: tuple[Origin, ...] = ()                             # `target`이 어디서 온 값인지


@dataclass(frozen=True)
class Proxies:
    rules: tuple[ProxyRule, ...]
    complete: bool                                               # 적힌 중계를 모두 읽었는지


def find_proxies(text: str, path: str = "", project: Project | None = None) -> Proxies:
    """`project`를 주면 넘겨받는 서버의 주소를 다른 파일에서 가져왔어도 찾는다."""
    source = source_of(text, path, project)
    code, doubt = source.code, source.doubt
    pairs = js_pairs(code)
    exported = exported_configs(source, pairs)
    if exported is None:
        return Proxies((), doubt is None and "proxy" not in code)
    configs, complete = exported[0], exported[1] == ONLY
    complete, rules = complete and doubt is None, []
    for opened, close in configs:
        complete = complete and not spreads(source, opened, close)
        for name, used_in in (("server", DEV), ("preview", PREVIEW)):
            section = setting(text, code, opened, close + 1, name)
            inside = object_at(source, pairs, *section) if section else None
            if inside is None:
                complete = complete and section is None
                continue
            complete = complete and not spreads(source, *inside)
            place = setting(text, code, inside[0], inside[1] + 1, "proxy")
            block = object_at(source, pairs, *place) if place else None
            if block is None:
                complete = complete and place is None
                continue
            found, whole = _rules(source, pairs, *block, used_in)
            rules += found
            complete = complete and whole
    return Proxies(tuple(rules), complete)


def _rules(source: Source, pairs: dict[int, int], opened: int, close: int, used_in: str) -> tuple[list[ProxyRule], bool]:
    """중계 목록 `{ "/api": … }`의 규칙들과, 빠짐없이 읽었는지."""
    out, whole = [], True
    for first, last in split(source.code, opened + 1, close, ","):
        first = skip_blank(source.text, first, last)
        if first == last:
            continue
        key = _ENTRY.match(source.text, first, last)
        match = next((part for part in key.groups() if part is not None), None) if key else None
        shown = None if match is None or "\\" in match and not match.startswith("^") else _shown(match.replace("\\\\", "\\"))
        if key is None or shown is None:                         # `...shared`, `[PREFIX]: …`
            whole = False
            continue
        target, origins, rewrite, notes = _way(source, pairs, key.end(), last)
        out.append(ProxyRule(shown, shown.startswith("^"), target, used_in, line_of(source, first), rewrite, notes, origins))
    return out, whole


def _way(source: Source, pairs: dict[int, int], start: int, end: int) -> tuple[Address, tuple[Origin, ...], tuple[str, str] | None, tuple[str, ...]]:
    """중계 하나의 (넘겨받는 서버, 그 출처, 주소를 고치는 규칙, 덧붙일 말)."""
    block = object_at(source, pairs, start, end)
    if block is None:                                            # `"/api": "http://localhost:8000"`
        parts, origins = read_value(source, "target", start, end)
        return address_of(parts), origins, None, ()
    opened, close = block
    inside = opened, close + 1
    place, notes, rewrite = setting(source.text, source.code, *inside, "target"), [], None
    parts, origins = read_value(source, "target", *place) if place else ([("target", False)], ())
    if spreads(source, opened, close):
        notes.append("options_unread")
    if _has(source, *inside, "rewrite"):
        rewrite = _rewrite(source, setting(source.text, source.code, *inside, "rewrite"))
        if rewrite is None:
            notes.append("rewrite_unread")
    if _has(source, *inside, "bypass"):
        notes.append("bypass")
    return address_of(parts), origins, rewrite, tuple(notes)


def _has(source: Source, start: int, end: int, name: str) -> bool:
    """`rewrite: …`와 `rewrite(path) {…}`."""
    method = re.compile(rf"(?:async\s+)?{name}\s*\(")
    return setting(source.text, source.code, start, end, name) is not None or any(
        method.match(source.code, skip_blank(source.text, first, last)) for first, last in split(source.code, start + 1, end - 1, ","))


def _rewrite(source: Source, place: tuple[int, int] | None) -> tuple[str, str] | None:
    """`path => path.replace(/^\\/api/, "")`이면 ("^/api", "")."""
    if place is None:
        return None
    start, end = bare(source, *place)
    found = _REPLACE.fullmatch(source.text, start, end)
    if found is None:
        return None
    looked = found.group(2).replace("\\/", "/") if found.group(2) is not None else re.escape(found.group(4))
    texts = _shown(looked), _shown(found.group(6))
    return None if None in texts else texts


def _shown(text: str) -> str | None:
    """결과에 적을 글자. 비밀값 모양은 가리고, 너무 길거나 탭처럼 보이지 않는 글자가 든 것은 적지 않는다."""
    return redact_secrets(text)[0] if len(text) <= _MAX_TEXT and text.isprintable() else None
