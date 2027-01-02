"""다른 파일에서 가져온 이름이 그 파일의 어디에 있는지 찾기(#417 B-05). 파일은 읽기만 한다. 팀 합의 전 초안이다.

Project(files, read) — 서비스 폴더에서 읽은 파일들. `find`가 가져온 이름을 찾는다.

약속:
- `files`에 있는 파일만 본다. 서비스 폴더 밖, 시험용 파일, 비밀 파일, 설치한 패키지는 열지 않는다.
- 줄임 주소(`@/api`)는 서비스 폴더의 `tsconfig.json`·`tsconfig.app.json`·`jsconfig.json`의 `paths`나 Vite의 `resolve.alias`에 적힌 것만 푼다.
  두 설정이 다르게 적었으면 풀지 않는다.
- `export { a } from "./b"`처럼 다시 내보내는 파일은 이어서 따라간다. 따라가는 파일은 모두 합해 `MAX_HOPS`개까지다.
- `export *`가 여럿이고 같은 이름이 두 곳에서 나오면 어느 것인지 정하지 않는다.
"""
from __future__ import annotations

import json
import posixpath
import re
from collections.abc import Callable, Collection
from dataclasses import dataclass

from .api_address import skip_blank, split
from .api_origin import Source, bare, source_of, value_end

MAX_HOPS = 5
_ENDS = (".ts", ".tsx", ".js", ".jsx", ".mts", ".cts", ".mjs", ".cjs")
_COMPILED = re.compile(r"\.([cm]?)jsx?$")                         # TypeScript는 `./api.ts`를 `./api.js`로 가져오기도 한다
_TSCONFIGS = ("tsconfig.json", "tsconfig.app.json", "jsconfig.json")
_JSON_NOISE = re.compile(r'("(?:\\.|[^"\\])*")|//[^\n]*|/\*.*?\*/|,(?=\s*[}\]])', re.S)
_VITE_ALIAS = re.compile(r"""(?:(["'])([@~#$\w/-]+)\1|([\w$]+))\s*:\s*(?:(?:path\s*\.\s*)?(?:resolve|join)\s*\(\s*(?:__dirname|import\.meta\.dirname)\s*,\s*|fileURLToPath\s*\(\s*new\s+URL\s*\(\s*)(["'])([^"'\n]+)\4""")
_FROM = r"[^\S\x1f]*(?=\x1f)"
_LIST = re.compile(rf"(?<![\w$.])export\s*\{{([^{{}}]*)\}}(?:\s*(from)\b{_FROM})?")
_STAR = re.compile(rf"(?<![\w$.])export\s*\*\s*from\b{_FROM}")
_DEFAULT = re.compile(r"(?<![\w$.])(?:export\s+default\s+|module\s*\.\s*exports\s*=(?![=>]))")
_ITEM = re.compile(r"(?:type\s+)?([\w$]+)(?:\s+as\s+([\w$]+))?$")
_QUOTED = re.compile(r"""(["'])([^"'\n]+)\1""")
_WORD = re.compile(r"[\w$]+")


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
        return None if target is None else self._exported(target, key, hops, set())

    def resolve(self, path: str, module: str) -> str | None:
        """가져온 주소가 가리키는 파일. 설치한 패키지이거나 모르는 줄임 주소이면 None이다."""
        if module.startswith("."):
            return self._file(posixpath.join(posixpath.dirname(path), module))
        for start, exact, place in self._aliases:
            if module == start and exact:
                return self._file(place)
            if not exact and module.startswith(start):
                return self._file(posixpath.join(place, module[len(start):]))
        return None

    def _file(self, place: str) -> str | None:
        place = posixpath.normpath(place)
        names = [place, *(place + end for end in _ENDS), *(posixpath.join(place, "index" + end) for end in _ENDS)]
        if compiled := _COMPILED.search(place):
            names += [place[:compiled.start()] + "." + compiled.group(1) + end for end in ("ts", "tsx")]
        return next((name for name in names if name in self._files), None)

    def _exported(self, path: str, key: str | None, hops: int, seen: set[tuple[str, str | None]]) -> Found | None:
        source = self.source(path) if hops <= MAX_HOPS and (path, key) not in seen else None
        seen.add((path, key))
        if source is None:
            return None
        found = self._own(source, key, hops, seen)
        if found is None and key not in (None, "default"):
            others = [other for star in _STAR.finditer(source.code) if (module := _module(source, star.end()))
                      and (target := self.resolve(path, module)) and (other := self._exported(target, key, hops + 1, seen))]
            found = others[0] if len({(other.source.path, other.at) for other in others}) == 1 else None
        # 판독기가 확실히 읽지 못한 자리 뒤의 것은 쓰지 않는다
        return None if found is None or found.source.doubt is not None and found.at >= found.source.doubt else found

    def _own(self, source: Source, key: str | None, hops: int, seen: set[tuple[str, str | None]]) -> Found | None:
        code = source.code
        if key not in (None, "default"):
            word = re.escape(key)
            if declared := re.search(rf"(?<![\w$.])export\s+(?:const|let|var|(?:async\s+)?function\s*\*?|class)\s+{word}(?![\w$])", code):
                return Found(source, declared.start(), key, None, hops)
            if assigned := re.search(rf"(?<![\w$.])(?:module\s*\.\s*)?exports\s*\.\s*{word}\s*=(?![=>])", code):
                return self._expression(source, assigned.start(), assigned.end(), hops)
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
        if len(whole) != 1:
            return None
        found = self._expression(source, whole[0].start(), whole[0].end(), hops)
        common = whole[0].group().startswith("module")
        if key == "default" or key is None and common:
            return found
        return self._member(source, found, key) if common and key is not None else None

    def _expression(self, source: Source, at: int, start: int, hops: int) -> Found:
        start, end = bare(source, start, value_end(source, start))
        name = _WORD.fullmatch(source.code, start, end)
        return Found(source, at, name.group() if name else None, (start, end), hops)

    def _member(self, source: Source, whole: Found, key: str) -> Found | None:
        """`module.exports = { api, BASE: "/api" }`의 `key`."""
        start, end = whole.span or (0, 0)
        if not source.code.startswith("{", start):
            return None
        for first, last in split(source.code, start + 1, end - 1, ","):
            first = skip_blank(source.text, first, last)
            entry = re.compile(rf"{re.escape(key)}(?![\w$])\s*(:)?").match(source.code, first, last)
            if entry and entry.group(1):
                return self._expression_in(source, whole, entry.end(), last)
            if entry and entry.end() == last:
                return Found(source, whole.at, key, None, whole.hops)
        return None

    def _expression_in(self, source: Source, whole: Found, start: int, end: int) -> Found:
        start, end = bare(source, start, end)
        name = _WORD.fullmatch(source.code, start, end)
        return Found(source, whole.at, name.group() if name else None, (start, end), whole.hops)

    def _read_aliases(self, vite: Collection[str]) -> list[tuple[str, bool, str]]:
        """(줄임 주소의 앞부분, 똑같을 때만인지, 폴더나 파일). 긴 것부터 맞춰 본다."""
        found: dict[tuple[str, bool], set[str]] = {}
        for name in _TSCONFIGS:
            for start, place in _paths(self._read(name) or ""):
                exact = not start.endswith("*")
                found.setdefault((start.removesuffix("*"), exact), set()).add(posixpath.normpath(place.removesuffix("*")))
        for name in vite:
            text = self._read(name) or ""
            for alias in _VITE_ALIAS.finditer(text) if "alias" in text else ():
                start, place = alias.group(2) or alias.group(3), posixpath.normpath(posixpath.join(posixpath.dirname(name), alias.group(5)))
                found.setdefault((start.rstrip("/") + "/", False), set()).add(place)
                found.setdefault((start.rstrip("/"), True), set()).add(place)
        return sorted(((start, exact, next(iter(places))) for (start, exact), places in found.items() if len(places) == 1 and start),
                      key=lambda item: (-len(item[0]), item))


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
