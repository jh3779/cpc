"""다른 파일에서 가져온 이름이 그 파일의 어디에 있는지 찾기(#417 B-05). 파일은 읽기만 한다. 팀 합의 전 초안이다.

Project(files, read) — 서비스 폴더에서 읽은 파일들. `find`가 가져온 이름을 찾는다.

약속:
- `files`에 있는 파일만 본다. 서비스 폴더 밖, 시험용 파일, 비밀 파일, 설치한 패키지는 열지 않는다.
- 줄임 주소(`@/api`)는 서비스 폴더의 `tsconfig.json`·`tsconfig.app.json`·`jsconfig.json`의 `paths`나 Vite가 내보내는 설정의 `resolve.alias`에 적힌 것만 푼다.
  두 설정이 다르게 적었으면 풀지 않는다.
- `export { a } from "./b"`처럼 다시 내보내는 파일은 이어서 따라간다. 따라가는 파일은 모두 합해 `MAX_HOPS`개까지다.
- CommonJS의 `module.exports = …`가 있으면 그 앞에서 `exports.이름`에 담은 것은 쓰지 않는다. 조건에 따라 담거나 여러 번 담으면 정하지 않는다.
- `export *`가 여럿이고 같은 이름이 두 곳에서 나오면 어느 것인지 정하지 않는다.
"""
from __future__ import annotations

import json
import posixpath
import re
from collections.abc import Callable, Collection
from dataclasses import dataclass

from .api_address import setting, skip_blank, split
from .api_origin import Source, bare, source_of, value_end
from .api_vite import ONLY, UNSURE, exported_configs, object_at, spreads
from .stack_js import js_block, js_pairs

MAX_HOPS = 5
_ENDS = (".ts", ".tsx", ".js", ".jsx", ".mts", ".cts", ".mjs", ".cjs")
_COMPILED = re.compile(r"\.([cm]?)jsx?$")                         # TypeScript는 `./api.ts`를 `./api.js`로 가져오기도 한다
ALIAS_FILES = ("tsconfig.json", "tsconfig.app.json", "jsconfig.json")
_JSON_NOISE = re.compile(r'("(?:\\.|[^"\\])*")|//[^\n]*|/\*.*?\*/|,(?=\s*[}\]])', re.S)
_ALIAS_NAME = re.compile(r"""(["'])([^"'\n\\]+)\1|([\w$]+)""")
_ALIAS_PLACE = re.compile(r"""(?:(?:path\s*\.\s*)?(?:resolve|join)\s*\(\s*(?:__dirname|import\.meta\.dirname)\s*,\s*|fileURLToPath\s*\(\s*new\s+URL\s*\(\s*)(["'])([^"'\n\\]+)\1[\s,)]*(?:import\.meta\.url[\s)]*)?""")
_FROM = r"[^\S\x1f]*(?=\x1f)"
_LIST = re.compile(rf"(?<![\w$.])export\s*\{{([^{{}}]*)\}}(?:\s*(from)\b{_FROM})?")
_STAR = re.compile(rf"(?<![\w$.])export\s*\*\s*from\b{_FROM}")
_DEFAULT = re.compile(r"(?<![\w$.])(?:export\s+default\s+|module\s*\.\s*exports\s*=(?![=>]))")
_ITEM = re.compile(r"(?:type\s+)?([\w$]+)(?:\s+as\s+([\w$]+))?$")
_QUOTED = re.compile(r"""(["'])([^"'\n]+)\1""")
_WORD = re.compile(r"[\w$]+")

_Seen = dict[tuple[str, str | None], tuple[int, "Found | None"]]


@dataclass(frozen=True)
class Found:
    source: Source                                               # 이름을 정한 파일
    at: int                                                      # 내보내는 자리
    name: str | None                                             # 그 파일에서의 이름. 이름 없이 식을 내보냈으면 None
    span: tuple[int, int] | None                                 # 내보내는 식의 범위
    hops: int                                                    # 지금까지 따라온 파일 수


class Project:
    def __init__(self, files: Collection[str], read: Callable[[str], str | None], vite: Collection[str] = ()) -> None:
        """`files`는 서비스 폴더 기준의 경로들, `vite`는 Vite 설정 파일들이다. `read`는 본문을 돌려주고, 읽지 못하면 None이다."""
        self._files, self._read = frozenset(files), read
        self._sources: dict[str, Source | None] = {}
        self._aliases = self._read_aliases(vite)
        self.memo: dict[str, object] = {}                        # 프로젝트 전체를 한 번만 살피는 결과(`api_client`)

    def source(self, path: str) -> Source | None:
        if path not in self._sources:
            text = self._read(path)
            self._sources[path] = None if text is None else source_of(text, path, self)
        return self._sources[path]

    def mentioning(self, word: str) -> list[Source]:
        """본문에 `word`가 있는 파일들."""
        return [source for path in sorted(self._files) if word in (self._read(path) or "") and (source := self.source(path))]

    def find(self, path: str, module: str, key: str | None, hops: int = 1) -> Found | None:
        """`path`에서 `module`로 가져온 `key`를 정한 자리. `key`가 None이면 `require`한 파일 전체다."""
        target = self.resolve(path, module)
        return None if target is None else self._exported(target, key, hops, {})

    def resolve(self, path: str, module: str) -> str | None:
        """가져온 주소가 가리키는 파일. 설치한 패키지이거나 모르는 줄임 주소이면 None이다."""
        if module.startswith("."):
            return self._file(posixpath.join(posixpath.dirname(path), module))
        for start, end, place in self._aliases:
            if end is None and module == start:
                return self._file(place)
            if end is not None and len(module) >= len(start) + len(end) and module.startswith(start) and module.endswith(end):
                return self._file(place.replace("*", module[len(start):len(module) - len(end)]))      # `*`가 없으면 적힌 파일 하나다
        return None

    def _file(self, place: str) -> str | None:
        place = posixpath.normpath(place)
        names = [place, *(place + end for end in _ENDS), *(posixpath.join(place, "index" + end) for end in _ENDS)]
        if compiled := _COMPILED.search(place):
            names += [place[:compiled.start()] + "." + compiled.group(1) + end for end in ("ts", "tsx")]
        return next((name for name in names if name in self._files), None)

    def _exported(self, path: str, key: str | None, hops: int, seen: _Seen) -> Found | None:
        """`seen`은 이번에 살핀 (파일, 이름) → (몇 번째 파일로 살폈는지, 결과)다. 더 짧은 길로 다시 오면 새로 살핀다."""
        if hops > MAX_HOPS:
            return None
        if (path, key) in seen and seen[path, key][0] <= hops:
            return seen[path, key][1]
        seen[path, key] = hops, None                             # 살피는 도중에 다시 오면 서로를 가리키는 파일이다
        seen[path, key] = hops, self._search(path, key, hops, seen)
        return seen[path, key][1]

    def _search(self, path: str, key: str | None, hops: int, seen: _Seen) -> Found | None:
        source = self.source(path)
        if source is None:
            return None
        found = self._own(source, key, hops, seen)
        if found is None and key not in (None, "default"):
            others = [other for star in _STAR.finditer(source.code) if (module := _module(source, star.end()))
                      and (target := self.resolve(path, module)) and (other := self._exported(target, key, hops + 1, seen))]
            found = others[0] if len({(other.source.path, other.at) for other in others}) == 1 else None
        # 판독기가 확실히 읽지 못한 자리 뒤의 것은 쓰지 않는다
        return None if found is None or found.source.doubt is not None and found.at >= found.source.doubt else found

    def _own(self, source: Source, key: str | None, hops: int, seen: _Seen) -> Found | None:
        code = source.code
        if key not in (None, "default"):
            word = re.escape(key)
            if declared := re.search(rf"(?<![\w$.])export\s+(?:const|let|var|(?:async\s+)?function\s*\*?|class)\s+{word}(?![\w$])", code):
                return Found(source, declared.start(), key, None, hops)
        for listed in _LIST.finditer(code):
            for item in listed.group(1).split(","):
                match = _ITEM.match(item.strip())
                if match is None or (match.group(2) or match.group(1)) != key:
                    continue
                if not listed.group(2):
                    return Found(source, listed.start(), match.group(1), None, hops)
                module = _module(source, listed.end())
                target = self.resolve(source.path, module) if module else None
                return None if target is None else self._exported(target, match.group(1), hops + 1, seen)
        whole = list(_DEFAULT.finditer(code))
        if key not in (None, "default") and (places := self._assigned(source, key, whole)):
            if len(places) != 1 or js_block(code, places[0].start() - 1)[0] != -1:      # 처음에 내보낸 것으로 돌아가면 틀릴 수 있다
                return None
            return self._expression(source, places[0].start(), places[0].end(), hops)
        if len(whole) != 1:
            return None
        found = self._expression(source, whole[0].start(), whole[0].end(), hops)
        common = whole[0].group().startswith("module")
        if common and js_block(code, whole[0].start() - 1)[0] != -1:      # 조건에 따라 내보낸다
            return None
        if key == "default" or key is None and common:
            return found
        return self._member(source, found, key) if common and key is not None else None

    def _assigned(self, source: Source, key: str, whole: list[re.Match[str]]) -> list[re.Match[str]]:
        """`exports.api = …`나 `module.exports.api = …`로 담은 자리들. `module.exports`를 통째로 바꾸면 그 앞에 담은 것과 `exports.api`는 쓰이지 않는다."""
        places = list(re.finditer(rf"(?<![\w$.])(module\s*\.\s*)?exports\s*\.\s*{re.escape(key)}\s*=(?![=>])", source.code))
        if whole and whole[-1].group().startswith("module"):
            places = [place for place in places if place.group(1) and place.start() > whole[-1].start()]
        return places

    def _expression(self, source: Source, at: int, start: int, hops: int) -> Found:
        start, end = bare(source, start, value_end(source, start))
        name = _WORD.fullmatch(source.code, start, end)
        return Found(source, at, name.group() if name else None, (start, end), hops)

    def _member(self, source: Source, whole: Found, key: str) -> Found | None:
        """`module.exports = { api, BASE: "/api" }`의 `key`."""
        start, end = whole.span or (0, 0)
        if not source.code.startswith("{", start):
            return None
        found = None                                             # 같은 이름이 여럿이면 마지막 것이고, 뒤의 `...rest`는 바꿀 수 있다
        for first, last in split(source.code, start + 1, end - 1, ","):
            first = skip_blank(source.text, first, last)
            entry = re.compile(rf"{re.escape(key)}(?![\w$])\s*(:)?").match(source.code, first, last)
            if source.code.startswith("...", first):
                found = None
            elif entry and entry.group(1):
                found = self._expression_in(source, whole, entry.end(), last)
            elif entry and entry.end() == last:
                found = Found(source, whole.at, key, None, whole.hops)
        return found

    def _expression_in(self, source: Source, whole: Found, start: int, end: int) -> Found:
        start, end = bare(source, start, end)
        name = _WORD.fullmatch(source.code, start, end)
        return Found(source, whole.at, name.group() if name else None, (start, end), whole.hops)

    def _read_aliases(self, vite: Collection[str]) -> list[tuple[str, str | None, str]]:
        """(줄임 주소에서 `*`의 앞, `*`의 뒤, 대상). `*`가 없는 규칙은 뒤가 None이고 똑같을 때만 맞는다. 똑같은 것, 앞이 긴 것부터 맞춰 본다."""
        found: dict[tuple[str, str | None], set[str | None]] = {}
        for name in ALIAS_FILES:
            for written, place in _paths(self._read(name) or ""):
                start, star, end = written.partition("*")
                found.setdefault((start, end if star else None), set()).add(posixpath.normpath(place))
        for name in vite:
            source = self.source(name)
            for start, place in _vite_aliases(source) if source is not None else ():
                whole = None if place is None else posixpath.normpath(posixpath.join(posixpath.dirname(name), place))
                found.setdefault((start.rstrip("/"), None), set()).add(whole)
                found.setdefault((start.rstrip("/") + "/", ""), set()).add(None if whole is None else whole + "/*")
        rules = [(start, end, place) for (start, end), places in found.items() if len(places) == 1 and (place := next(iter(places))) is not None]
        return sorted(rules, key=lambda rule: (rule[1] is not None, -len(rule[0]), rule))


def _vite_aliases(source: Source) -> list[tuple[str, str | None]]:
    """Vite가 내보내는 설정의 (줄임 주소, 폴더나 파일). 무엇을 가리키는지 정할 수 없으면 None이다.

    설정이 조건에 따라 달라지면 모든 설정이 똑같이 적은 것만 정한다.
    """
    pairs = js_pairs(source.code)
    configs, answer = exported_configs(source, pairs) or ([], UNSURE)
    each = [_aliases_in(source, pairs, *config) for config in configs]
    return [(name, place if answer == ONLY or answer != UNSURE and all((name, place) in other for other in each) else None)
            for aliases in each for name, place in aliases]


def _aliases_in(source: Source, pairs: dict[int, int], opened: int, close: int) -> list[tuple[str, str | None]]:
    """설정 객체 하나의 별칭들."""
    text, code = source.text, source.code
    out: list[tuple[str, str | None]] = []
    resolve = setting(text, code, opened, close + 1, "resolve")
    inside = object_at(source, pairs, *resolve) if resolve else None
    place = setting(text, code, inside[0], inside[1] + 1, "alias") if inside else None
    if place is None:
        return out
    start, end = bare(source, *place)
    if code.startswith("[", start) and pairs.get(start) == end - 1:      # `[{ find: "@", replacement: … }]`
        for part in split(code, start + 1, end - 1, ","):
            item = object_at(source, pairs, *part)
            find, to = (setting(text, code, item[0], item[1] + 1, key) if item else None for key in ("find", "replacement"))
            name = _ALIAS_NAME.fullmatch(text, *bare(source, *find)) if find else None
            if name and name.group(2):
                out.append((name.group(2), _alias_place(source, to)))
    elif block := object_at(source, pairs, start, end):
        for first, last in split(code, block[0] + 1, block[1], ","):
            name = _ALIAS_NAME.match(text, skip_blank(text, first, last), last)
            colon = skip_blank(text, name.end(), last) if name else last
            if name and text.startswith(":", colon):
                out.append((name.group(2) or name.group(3), None if spreads(source, *block) else _alias_place(source, (colon + 1, last))))
    return out


def _alias_place(source: Source, place: tuple[int, int] | None) -> str | None:
    found = _ALIAS_PLACE.fullmatch(source.text, *bare(source, *place)) if place else None
    return found.group(2) if found else None


def is_broken(text: str) -> bool:
    """`tsconfig.json`을 읽었지만 JSON으로 풀지 못하는지."""
    try:
        json.loads(_JSON_NOISE.sub(lambda match: match.group(1) or " ", text))
    except (ValueError, RecursionError):
        return bool(text.strip())
    return False


def _paths(text: str) -> list[tuple[str, str]]:
    """`tsconfig.json`의 `paths`. 주석과 끝의 쉼표가 있어도 읽고, 깨졌으면 없는 것으로 본다."""
    try:
        options = json.loads(_JSON_NOISE.sub(lambda match: match.group(1) or " ", text))["compilerOptions"]
        base = options.get("baseUrl", ".")
        return [(start, posixpath.join(base, places[0])) for start, places in options["paths"].items() if len(places) == 1 and isinstance(places[0], str)]
    except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
        return []


def _module(source: Source, at: int) -> str | None:
    quoted = _QUOTED.match(source.text, at)
    return quoted.group(2) if quoted else None
