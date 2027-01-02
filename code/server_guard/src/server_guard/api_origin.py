"""주소에 쓴 변수가 어디서 온 값인지 찾기(#417 B-05). 코드를 실행하지 않는다. 팀 합의 전 초안이다.

follow(source, parts, at) -> (값을 아는 변수를 푼 조각들, 변수마다의 `Origin`)
alternatives(source, start, end) -> 식이 고를 수 있는 값들의 범위. 하나뿐이면 하나다
branches(source, parts, at) -> 변수가 고를 수 있는 값마다 따라간 결과들

약속:
- `value`: 코드에 글자로 적힌 값이다. 주소에 바로 넣는다(`const BASE = "/api"`).
- `env`: 환경변수에서 온다. 이름(`key`)과, 설정이 없을 때 쓰는 예비 주소(`fallback`)를 적는다. 실제 값은 배포할 때 정해지므로 주소의 `${이름}`을 그대로 둔다.
  예비 주소는 그 주소로 연결된다는 근거가 아니다. `.env` 파일은 열지 않는다.
- `import`: 다른 파일에서 가져온 값인데 그 파일에서 찾지 못했다. 파일(`module`)과 그쪽의 이름(`key`)까지만 적는다.
- 가져온 값은 `Source`에 `project`가 있으면 그 파일에서 이어 찾고, 찾은 파일을 `path`에 적는다. `project`가 없으면 같은 파일만 본다.
- `unknown`: 알 수 없다. `reason`은 `parameter`(함수가 받은 값), `reassigned`(값이 바뀔 수 있음), `computed`(계산한 값), `order`(요청보다 먼저 정했는지 알 수 없음), `rewritten`(보내기 직전에 주소를 바꿈), `property`(객체의 속성), `not_found`다.
- 환경변수를 계산에 쓰면(`(env || "").replace(…)`) `env`로 적고 `reason`에 `computed`를 남긴다. 예비 주소는 적지 않는다.
- 이름이 같아도 그 자리에서 보이지 않는 변수나 매개변수에 가려진 변수는 쓰지 않는다.
"""
from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from functools import lru_cache
from typing import Any

from .api_address import Address, Parts, address_of, env_names, parts_in, skip_blank, split
from .secret_values import redact_secrets
from .stack_js import js_around, js_block, js_catches, js_code, js_declaration_commas, js_functions, js_pairs, js_shadowed, js_stored

ENV, VALUE, IMPORT, UNKNOWN = "env", "value", "import", "unknown"
_MAX_DEPTH = 5                                                   # `const a = b`를 이어서 따라가는 깊이
_MAX_STEPS = 50                                                  # 호출 하나에서 찾아보는 변수의 수
MAX_CHOICES = 8                                                  # 호출 하나에 남기는 주소 후보의 수
_MAX_VALUE = 1000                                                # 변수에 담는 식을 읽는 글자 수
_ENV_NAME = re.compile(r"(?:import\.meta|process)\.env\.(\w+)")
_LOADED = re.compile(r"(?:await\s+)?loadEnv\s*\(")                # Vite 설정의 `const env = loadEnv(mode, …)`
_MODE_NAMES = frozenset({"DEV", "PROD", "MODE", "SSR", "NODE_ENV"})      # 어느 환경인지 알려 줄 뿐 주소가 아니다
_TYPE_NOTE = re.compile(r"(?:(?<=[\w$)\]}!\x1f])\s+(?:as|satisfies)\s+[\w$.<>\[\]|\s]+|!)\s*$")      # `env.X as string`, `env.X!`
_IMPORT = re.compile(r"(?<![\w$.])import\s+([^;()\x1f]{1,500}?)\s*\bfrom\b[^\S\x1f]*(?=\x1f)")
_IMPORTED = re.compile(r"(?:type\s+)?([\w$]+|\*)(?:\s+as\s+([\w$]+))?\s*$")
_REQUIRE = re.compile(r"""require\s*\(\s*(["'])([^"'\n]+)\1\s*\)(?:\s*\.\s*default)?\s*""")
_MODULE = re.compile(r"[\w@./~#-]{1,200}")
_GOES_ON = re.compile(r"[-+*/%?:.,&|=<>(\[`]|(?:as|satisfies|in|instanceof)\b")       # 줄이 바뀌어도 앞의 식에 이어지는 것


@dataclass(frozen=True)
class Origin:
    name: str                                                    # 주소에 적힌 이름
    kind: str                                                    # ENV · VALUE · IMPORT · UNKNOWN
    line: int | None = None                                      # 값을 정한 줄
    key: str | None = None                                       # 환경변수의 이름이나, 가져온 파일에서의 이름
    module: str | None = None                                    # 가져온 파일
    fallback: Address | None = None                              # 환경변수가 없을 때 쓰는 주소
    reason: str | None = None
    path: str | None = None                                      # 다른 파일에서 찾았으면 그 파일. `line`은 그 파일의 줄이다


@dataclass
class Choices:
    """여러 값 중 하나를 고르는 변수에서 무엇을 골라 볼지(`picks`)와, 아직 고르지 않은 것(`open`: 자리와 값의 수)."""
    picks: Mapping[tuple[str, int], int] = field(default_factory=dict)
    open: list[tuple[tuple[str, int], int]] = field(default_factory=list)


@dataclass(frozen=True)
class Source:
    text: str
    code: str                                                    # `text`에서 주석·문자열을 가린 글
    pairs: Mapping[int, int]                                     # `code`의 `(`와 `)`의 짝
    doubt: int | None = None                                     # 판독기가 확실히 읽지 못한 첫 자리
    path: str = ""
    choices: Choices | None = None
    project: Any = None                                          # 다른 파일을 찾아 주는 `api_modules.Project`


def source_of(text: str, path: str = "", project: Any = None) -> Source:
    _, code, doubt = js_code(text, True)                         # `typed`: `fetch<Order>(…)`의 `<`를 남긴다
    return Source(text, code, round_pairs(code), doubt, path, project=project)


def round_pairs(code: str) -> dict[int, int]:
    """여는 `(` 자리 → 짝이 되는 `)` 자리."""
    waiting, out = [], {}
    for mark in re.finditer(r"[()]", code):
        if mark.group() == "(":
            waiting.append(mark.start())
        elif waiting:
            out[waiting.pop()] = mark.start()
    return out


def follow(source: Source, parts: Parts | None, at: int) -> tuple[Parts | None, tuple[Origin, ...]]:
    """`at`에서 쓴 조각들의 변수를 따라간다. 결과에서 버리는 `?` 뒤의 변수는 찾지 않는다."""
    if parts is None:
        return None, ()
    found: dict[tuple[str, str], Origin] = {}
    return _followed(source, parts, at, found, [_MAX_STEPS], (), source.path), tuple(found.values())


def branches(source: Source, parts: Parts, at: int) -> tuple[list[tuple[Parts | None, tuple[Origin, ...]]], bool]:
    """변수에 담긴 `ok ? "/a" : "/b"`를 하나씩 골라 가며 따라간 결과들과, 다 보지 못하고 멈췄는지."""
    out, waiting = [], [{}]
    while waiting and len(out) < MAX_CHOICES:
        choices = Choices(waiting.pop(0))
        result = follow(replace(source, choices=choices), parts, at)
        if choices.open and len(choices.picks) < _MAX_DEPTH:
            place, count = choices.open[0]
            waiting = [{**choices.picks, place: index} for index in range(count)] + waiting
        else:
            out.append(result)
    return out, bool(waiting)


def _followed(source: Source, parts: Parts, at: int, found: dict[tuple[str, str], Origin], left: list[int],
              within: tuple[tuple[str, str], ...], home: str) -> Parts:
    """`within`은 지금 따라가고 있는 변수들이다. 서로를 가리키는 변수에서 맴돌지 않게 한다."""
    out, dropped = [], False
    elsewhere = source.path if source.path != home else None
    for part, known in parts:
        dropped = dropped or known and re.search(r"[?#]", part) is not None
        inner, mine = None, (source.path, part)
        if known or not part or dropped:
            pass
        elif mine in within or len(within) >= _MAX_DEPTH or not left[0]:
            found.setdefault(mine, Origin(part, UNKNOWN, reason="computed", path=elsewhere))
        else:
            left[0] -= 1
            origin, inner, place, where = origin_of(source, part, at)
            origin = replace(origin, path=origin.path or elsewhere)
            if inner is not None:
                before = len(found)
                inner = _followed(where, inner, place, found, left, (*within, mine), home)
                if not any(known and text for text, known in inner) and len(found) > before:
                    inner, origin = None, _renamed(part, list(found.values())[before:], origin)      # `const BASE = OTHER`는 OTHER의 출처를 쓴다
            found.setdefault(mine, origin)
        out += inner if inner is not None else [(part, known)]
    return out


def _renamed(name: str, origins: list[Origin], origin: Origin) -> Origin:
    return replace(origins[0], name=name) if len(origins) == 1 else origin


def origin_of(source: Source, name: str, at: int, hops: int = 0) -> tuple[Origin, Parts | None, int, Source]:
    """(출처, 글자로 적힌 값이면 그 조각들, 그 값이 적힌 자리, 그 자리가 있는 파일). 가져온 값이면 그 파일에서 이어 찾는다."""
    origin, parts, place = local_origin(source, name, at)
    found = None
    if origin.kind == IMPORT and origin.module and source.project is not None and "." not in (origin.key or ""):
        found = source.project.find(source.path, origin.module, origin.key, hops + 1)
    if found is None:
        return origin, parts, place, source
    found = replace(found, source=replace(found.source, choices=source.choices))
    rest = name.partition(".")[2] if origin.reason == "property" else ""
    if found.name is not None:
        other, parts, place, where = origin_of(found.source, found.name + ("." + rest if rest else ""), found.at, found.hops)
    else:
        (other, parts), place, where = value_of(found.source, name, rest, found.at, *found.span), found.at, found.source
    if other.kind == UNKNOWN and other.reason == "not_found":
        return origin, None, at, source
    return replace(other, name=name, path=other.path or where.path), parts, place, where


def local_origin(source: Source, name: str, at: int) -> tuple[Origin, Parts | None, int]:
    """같은 파일만 본 출처."""
    if env := _ENV_NAME.fullmatch(name):
        return Origin(name, ENV, line_of(source, at), env.group(1)), None, at
    root, _, rest = name.partition(".")
    if js_shadowed(source.code, root, at):
        return Origin(name, UNKNOWN, reason="parameter"), None, at
    place, settled = declaration(source.code, root, at)
    if place is None:
        return _imported(source, name, root, rest) or Origin(name, UNKNOWN, reason="property" if root == "this" else "not_found"), None, at
    if not settled:
        return Origin(name, UNKNOWN, line_of(source, place), reason="reassigned"), None, at
    if source.code[place] in "{[":
        return _unpacked(source, name, root, rest, place), None, at
    opened = re.compile(rf"(?:(?:const|let|var)\s+)?{re.escape(root)}\s*(?::[^=;(){{}}]*)?=(?![=>])").match(source.code, place)
    if opened is None:
        return Origin(name, UNKNOWN, line_of(source, place), reason="computed"), None, at          # 함수나 클래스다
    return (*value_of(source, name, rest, place, *bare(source, opened.end(), value_end(source, opened.end()))), place)


def declaration(code: str, name: str, at: int) -> tuple[int | None, bool]:
    """(`at`에서 보이는 `name`의 선언 자리, 값을 한 번만 담는지). 함수마다 같은 이름을 쓰는 일이 흔해 가장 안쪽의 것을 고른다."""
    places = js_stored(code, name)
    unpacked = [(place, _closed(code, place)) for place in places if code[place] in "{["]
    places = [place for place in places if not any(first < place < last for first, last in unpacked)]     # `{ A: name = 1 }`의 `name = 1`
    seen, stored, unsure = [], [], set()
    for place in places:
        kind = re.compile(r"(const|let|var|function|class)\b").match(code, place) or re.search(r"(?<![\w$.])(const|let|var)\s*$", code[max(0, place - 20):place])
        before = len(code[:place].rstrip()) - 1
        if kind is None and before not in js_declaration_commas(code):
            stored.append(place)
            continue
        first, last = js_block(code, place - 1)
        words = [kind.group(1)] if kind else re.findall(r"(?<![\w$.])(const|let|var)\b", code[:place])[-1:]
        if words == ["var"]:                                     # `var`는 둘러싼 함수 전체에서 보인다
            inside = max(((item.start, item.end) for item in js_functions(code) if item.start <= place <= item.end and not js_catches(code, item)),
                         default=(-1, len(code)))
            if last != inside[1]:                                # `if (…) { var a = 1 }`은 값을 담지 않았을 수 있다
                unsure.add(place)
            first, last = inside
        if first < at <= last:
            seen.append((first, last, place))
    if not seen:
        return None, False
    first, last, place = max(seen)
    alone = sum(other[0] == first for other in seen) == 1
    return place, alone and place not in unsure and not any(first < other <= last for other in stored)


def _closed(code: str, opened: int) -> int:
    depth = 0
    for at in range(opened, min(len(code), opened + _MAX_VALUE)):
        depth += (code[at] in "([{") - (code[at] in ")]}")
        if not depth:
            return at
    return opened


def value_of(source: Source, name: str, rest: str, place: int, start: int, end: int) -> tuple[Origin, Parts | None]:
    """변수에 담은 식 `start`~`end`가 말하는 출처."""
    text, code, line = source.text, source.code, line_of(source, place)
    if required := _REQUIRE.fullmatch(text, start, end):
        return Origin(name, IMPORT, line, rest or None, _module(required.group(2))), None
    if rest:
        loaded = "." not in rest and _LOADED.match(code, start) is not None
        return Origin(name, ENV, line, rest) if loaded else Origin(name, UNKNOWN, line, reason="property"), None
    if end - start >= _MAX_VALUE:
        return Origin(name, UNKNOWN, line, reason="computed"), None
    choice = _otherwise(code, start, end)
    first = bare(source, start, choice if choice is not None else end)
    parts = parts_in(text, code, source.pairs, *first)
    key = _env_key(source, parts[0][0], start) if parts and len(parts) == 1 and not parts[0][1] else None
    if key:
        fallback = address_of(parts_in(text, code, source.pairs, *bare(source, choice + 2, end))) if choice is not None else None
        return Origin(name, ENV, line, key, fallback=fallback), None
    if choice is None and parts:
        return Origin(name, VALUE, line), parts
    if source.choices is not None and len(options := alternatives(source, start, end)) > 1:
        picked = source.choices.picks.get((source.path, start))
        if picked is not None:
            return value_of(source, name, rest, place, *options[picked])
        source.choices.open.append(((source.path, start), len(options)))
    names = sorted({env for env in env_names(code, text, start, end)} - _MODE_NAMES)
    if len(names) == 1:
        return Origin(name, ENV, line, names[0], reason="computed"), None
    return Origin(name, UNKNOWN, line, reason="computed"), None


def alternatives(source: Source, start: int, end: int) -> list[tuple[int, int]]:
    """`a ? b : c`이면 b와 c, `a || b`나 `a ?? b`이면 a와 b의 범위."""
    start, end = bare(source, start, end)
    if end - start >= _MAX_VALUE:
        return [(start, end)]
    code, depth, asked, colon = source.code, 0, None, None
    for at in range(start, end):
        if code[at] in "([{":
            depth += 1
        elif code[at] in ")]}":
            depth -= 1
        elif depth:
            continue
        elif code.startswith("=>", at):                          # 고르는 것은 함수 안의 일이다
            return [(start, end)]
        elif code[at] == "?" and code[at + 1:at + 2] not in (".", "?") and code[at - 1] != "?":
            asked = at if asked is None else asked
            colon = (colon or 0) + 1
        elif code[at] == ":" and colon:
            colon -= 1
            if not colon:
                return alternatives(source, asked + 1, at) + alternatives(source, at + 1, end)
    choice = _otherwise(code, start, end) if asked is None else None
    return [(start, end)] if choice is None else alternatives(source, start, choice) + alternatives(source, choice + 2, end)


def _env_key(source: Source, name: str, at: int) -> str | None:
    """`process.env.X`나 `loadEnv`로 읽은 `env.X`이면 그 환경변수의 이름."""
    if env := _ENV_NAME.fullmatch(name):
        return env.group(1)
    if "." not in name:
        return None
    origin = origin_of(source, name, at)[0]
    return origin.key if origin.kind == ENV and origin.reason is None else None


def _otherwise(code: str, start: int, end: int) -> int | None:
    """괄호 밖에서 처음 나오는 `??`나 `||`의 자리."""
    depth = 0
    for at in range(start, end):
        if code[at] in "([{":
            depth += 1
        elif code[at] in ")]}":
            depth -= 1
        elif not depth and code[at:at + 2] in ("??", "||"):
            return at
    return None


def bare(source: Source, start: int, end: int) -> tuple[int, int]:
    """식을 둘러싼 괄호와 끝에 붙은 TypeScript의 형식(`as string`, `!`)을 뺀 범위."""
    while True:
        start = skip_blank(source.text, start, end)
        while end > start and source.text[end - 1].isspace():
            end -= 1
        if source.code.startswith("(", start) and source.pairs.get(start) == end - 1:
            start, end = start + 1, end - 1
        elif note := _TYPE_NOTE.search(source.code[start:end]):
            end = start + note.start()
        else:
            return start, end


def value_end(source: Source, start: int, most: int = _MAX_VALUE) -> int:
    """`start`에서 시작한 식이 끝나는 자리. 세미콜론이 없으면 이어지지 않는 줄바꿈에서 끝난다."""
    code, text, depth, last = source.code, source.text, 0, ""
    for at in range(start, min(len(code), start + most)):
        char = code[at]
        if char in "([{":
            depth += 1
        elif char in ")]}":
            depth -= 1
            if depth < 0:
                return at
        elif not depth and (char in ";," or char == "\n" and last and last not in "=+-*/%?:&|<>.("
                            and _GOES_ON.match(text, skip_blank(text, at, len(text))) is None):
            return at
        if char == "\x1f" or not char.isspace() or text[at] == "`":
            last = "x" if char.isspace() else char
    return min(len(code), start + most)


def object_value(source: Source, name: str, at: int, senders: frozenset[str] = frozenset()) -> int | None:
    """`const name = …`의 값이 시작하는 자리. 바뀌지 않는 것이 분명할 때만 답한다.

    `at`에서 쓰는 것 말고는, Vite 설정의 값(`proxy: rules`)이나 `senders`의 요청에 넘기는 것(`axios.get("/a", name)`)으로만 쓰여야 한다.
    """
    code = source.code
    place, settled = declaration(code, name, at)
    opened = re.compile(rf"(?:(?:const|let|var)\s+)?{re.escape(name)}\s*(?::[^=;(){{}}]*)?=(?![=>])").match(code, place) if settled else None
    if opened is None or js_shadowed(code, name, at):
        return None
    risky = [used for used in _risky_uses(code, name, senders) if used != at and not opened.start() <= used < opened.end()]
    return None if risky else opened.end()


@lru_cache(maxsize=256)
def _risky_uses(code: str, name: str, senders: frozenset[str]) -> tuple[int, ...]:
    """`name`의 객체를 바꿀 수 있는 자리들. 선언한 자리도 들어 있다."""
    out = []
    for used in re.finditer(rf"(?<![\w$.]){re.escape(name)}(?![\w$])", code):
        before, after = code[max(0, used.start() - 200):used.start()].rstrip(), code[used.end():used.end() + 50].lstrip()[:1]
        if before[-1:] in ("{", ",") and after == ":":           # 같은 이름의 키다
            continue
        if after in (",", "}", ")") and re.search(r"(?<![\w$.])(?:proxy|server|preview|alias)\s*:$", before):
            continue
        if before.endswith(",") and after in (",", ")"):
            call = max((opened for opened, _ in js_around(code, used.start())), default=0)
            sent = re.search(r"(?<![\w$.])([\w$]+)\s*\.\s*(?:get|post|put|patch|delete|head|options)\s*(?:<[^()]*>\s*)?$", code[max(0, call - 200):call])
            if code[call] == "(" and sent and sent.group(1) in senders:
                continue
        out.append(used.start())
    return tuple(out)


def object_at(source: Source, start: int, end: int, senders: frozenset[str] = frozenset()) -> tuple[int, int] | None:
    """`{…}`의 (여는 자리, 닫는 자리). 같은 파일의 `const rules = {…}`를 가리키는 이름이면 그것을 쓴다."""
    start, end = bare(source, start, end)
    if re.compile(r"[\w$]+").fullmatch(source.code, start, end):
        value = object_value(source, source.code[start:end], start, senders)
        if value is None:
            return None
        start, end = bare(source, value, value_end(source, value, len(source.code)))
    return (start, end - 1) if source.code.startswith("{", start) and js_pairs(source.code).get(start) == end - 1 else None


def spreads(source: Source, opened: int, close: int) -> bool:
    return any(source.code.startswith("...", skip_blank(source.text, first, last)) for first, last in split(source.code, opened + 1, close, ","))


@lru_cache(maxsize=1024)
def runs_once(code: str, at: int) -> bool:
    """`at`에서 시작하는 문장이 조건 없이 파일을 읽을 때 한 번 실행되는지. 분명한 모양만 그렇다고 한다."""
    if js_block(code, at - 1)[0] != -1:
        return False
    before = code[:at].rstrip()
    if before.endswith(")"):                                     # `if (ok) a = b`의 `)`인지, 앞 문장의 `)`인지
        opened = next((opened for opened, close in js_pairs(code).items() if close == len(before) - 1), 0)
        return re.search(r"(?<![\w$.])(?:if|for|while|with|await)\s*$", code[:opened]) is None
    return not before or before[-1] in ";}]" or re.search(r"[\w$]$", before) is not None and re.search(r"(?<![\w$.])(?:else|do|return|typeof|void|await)$", before) is None


def _unpacked(source: Source, name: str, root: str, rest: str, opened: int) -> Origin:
    """`const { VITE_API_URL: BASE = "/api" } = import.meta.env`처럼 꺼내 담은 변수."""
    text, code, line = source.text, source.code, line_of(source, opened)
    close = _closed(code, opened)
    after = re.compile(r"\s*=\s*").match(code, close + 1)
    if after is None or rest:
        return Origin(name, UNKNOWN, line, reason="property" if rest else "computed")
    start, end = bare(source, after.end(), value_end(source, after.end()))
    required = _REQUIRE.fullmatch(text, start, end)
    whole = re.fullmatch(r"(?:import\s*\.\s*meta|process)\s*\.\s*env", text[start:end])
    for first, last in split(code, opened + 1, close, ","):
        item = re.compile(r"\s*([\w$]+)\s*(?::\s*([\w$]+)\s*)?(=)?").match(code, first, last)
        if item is None or (item.group(2) or item.group(1)) != root:
            continue
        if required:
            return Origin(name, IMPORT, line, item.group(1), _module(required.group(2)))
        if whole:
            fallback = address_of(parts_in(text, code, source.pairs, *bare(source, item.end(), last))) if item.group(3) else None
            return Origin(name, ENV, line, item.group(1), fallback=fallback)
    return Origin(name, UNKNOWN, line, reason="property")


@lru_cache(maxsize=64)
def _imports(code: str) -> tuple[re.Match[str], ...]:
    return tuple(_IMPORT.finditer(code))


def imported_names(source: Source) -> frozenset[str]:
    """`import`로 가져온 이름들."""
    return frozenset(match.group(2) or match.group(1) for found in _imports(source.code)
                     for item in re.split(r"[{},]", found.group(1)) if (match := _IMPORTED.match(item.strip())))


def _imported(source: Source, name: str, root: str, rest: str) -> Origin | None:
    """`import { API as BASE } from "./config"`에서 온 이름."""
    for found in _imports(source.code):
        module = re.compile(r"""(["'])([^"'\n]+)\1""").match(source.text, found.end())
        whole, _, several = found.group(1).partition("{")
        for listed, default in ((several.partition("}")[0], False), (whole, True)):
            for item in listed.split(","):
                match = _IMPORTED.match(item.strip())
                if match is None or (match.group(2) or match.group(1)) != root:
                    continue
                key = rest or None if match.group(1) == "*" else "default" if default else match.group(1)
                return Origin(name, IMPORT, line_of(source, found.start()), key, _module(module.group(2)) if module else None,
                              reason="property" if rest and match.group(1) != "*" else None)
    return None


def _module(name: str) -> str | None:
    """결과에 적을 수 있는 모듈 경로. 토큰 모양이 든 것은 적지 않는다. 그런 이름의 파일은 읽지 않으므로(`api_scan`) 찾을 것도 없다."""
    return name if _MODULE.fullmatch(name) and not redact_secrets(name)[1] else None


def line_of(source: Source, at: int) -> int:
    return source.text.count("\n", 0, at) + 1
