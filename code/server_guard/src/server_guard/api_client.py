"""axios의 공통 주소(`baseURL`)와, 요청을 보내는 객체가 무엇인지 찾기(#417 B-05). 팀 합의 전 초안이다.

client_of(source, name, at) -> `name`이 요청을 보내는 객체이면 `Client`, 아니면 None
own_names(source) -> 이 파일에서 만든 axios의 이름들. `api("/a")`처럼 바로 부르는 것을 찾을 때 쓴다
joined(base, url) -> 공통 주소를 붙인 조각들

약속:
- `axios.create(…)`로 만든 객체와, `import http from "axios"`처럼 이름을 바꾼 axios를 안다.
- 다른 파일에서 가져온 객체는 `Source`에 `project`가 있으면 그 파일에서 이어 찾는다.
- 찾지 못한 객체(`IMPORTED`)는 axios인지 알 수 없다. 공통 주소도 모르므로 주소 앞에 `${api.baseURL}`을 붙여, 같은 출처로 가는 것처럼 보이지 않게 한다.
- **확실하지 않은 공통 주소는 모르는 것으로 둔다.** `create`의 설정과, 같은 파일에서 요청보다 먼저 조건 없이 한 번 쓴 `api.defaults.baseURL = …`만 쓴다.
  요청의 설정을 변수로 주었는데 내용을 모를 때도 모르는 것이다.
- 보내기 직전에 주소를 바꾸는 코드(`api.interceptors.request.use(…)`)가 있으면 `rewritten`이다. 호출에 적힌 주소가 다 있어도 확정하지 않는다.
- 요청 주소가 `https://…`나 `//…`이면 공통 주소를 붙이지 않는다. 요청 주소의 앞부분을 모르면 붙는지 알 수 없어 붙이지 않는다.
- 놓치는 모양: 매개변수로 받은 객체, `this.api.get(…)`, 다른 함수가 만들어 준 객체(`const api = makeApi()`). 가져온 것을 바로 부르는 `http("/a")`는
  그 파일에서 axios로 만든 것을 확인했을 때만 안다.
- 다른 파일에서 `axios.defaults.baseURL`을 정하면 언제 실행되는지 몰라 공통 주소를 모르는 것으로 두고, 정한 자리들을 출처에 적는다.
  이 파일에서 정한 바로 다음에 함수 밖에서 요청할 때만 이 파일의 것을 쓴다.
- 가져온 객체의 `defaults`를 또 다른 파일에서 바꾸는 것과, 객체를 함수에 넘겨(`setup(api)`) 그 안에서 바꾸는 것은 알지 못한다.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, replace
from functools import lru_cache

from .api_address import Parts, setting, skip_blank, split
from .api_origin import IMPORT, UNKNOWN, VALUE, Origin, Source, bare, declaration, follow, line_of, local_origin, object_at, runs_once, spreads, value_end, value_of
from .stack_js import js_catches, js_functions, js_pairs, js_shadowed

AXIOS, INSTANCE, IMPORTED, UNSURE, OTHER = "axios", "instance", "imported", "unsure", "other"
_MAX_DEPTH = 5
_MAX_CLUES = 5                                                   # 출처에 적는 다른 자리의 수
_WITHOUT_BODY = (None, "get", "delete", "head", "options")        # 설정이 둘째 값인 것. 나머지는 둘째가 보낼 데이터이고 셋째가 설정이다
_NOT_CLIENT = re.compile(r"new\s+(?:Map|Set|WeakMap|URLSearchParams|Headers|FormData)(?![\w$])|(?:express|fastify|Router|express\s*\.\s*Router)\s*\(")
_TOUCHES_AXIOS = re.compile(r"(?<![\w$.])([\w$]+)\s*\.\s*(?:defaults|interceptors)(?![\w$])")
_CREATE = re.compile(r"([\w$]+)\s*\.\s*create\s*(?:<[^()]*>\s*)?(?=\()")
_MADE = re.compile(r"(?<![\w$.])([\w$]+)\s*(?::[^=;(){}]*)?=\s*[\w$]+\s*\.\s*create\s*[(<]")
_RENAMED = re.compile(r"""(?<![\w$.])(?:import\s+([\w$]+)[^;"'()]{0,300}?from\s*["']axios["']|([\w$]+)\s*=\s*require\s*\(\s*["']axios["'])""")
_ABSOLUTE = re.compile(r"(?:[a-z][a-z0-9+.-]*:)?//", re.I)


@dataclass(frozen=True)
class Client:
    kind: str                                                    # AXIOS · INSTANCE · IMPORTED · UNSURE(만든 자리는 있지만 바뀔 수 있음) · OTHER(요청을 보내지 않는 것이 분명함)
    base: Parts | None = None                                    # 공통 주소. 없으면 None
    rewritten: bool = False                                      # 보내기 직전에 주소를 바꾸는 코드가 있는지
    origins: tuple[Origin, ...] = ()                             # 객체와 공통 주소가 어디서 왔는지


def own_names(source: Source) -> frozenset[str]:
    return _own_names(source.code, source.text)


@lru_cache(maxsize=64)
def _own_names(code: str, text: str) -> frozenset[str]:
    return frozenset([match.group(1) for match in _MADE.finditer(code)]
                     + [match.group(1) or match.group(2) for match in _RENAMED.finditer(text)]) - {"axios", "fetch"}


def client_of(source: Source, name: str, at: int, depth: int = 0, done: bool = False) -> Client | None:
    """`done`은 다른 파일에서 가져다 쓰는 것이라 이 파일이 이미 다 실행되었는지다."""
    known = Client(AXIOS) if name == "axios" else None           # 이 이름은 달리 알 수 없어도 axios로 본다
    if js_shadowed(source.code, name, at):                       # 매개변수로 받은 것은 이름이 axios여도 무엇인지 모른다
        return Client(UNSURE, _unknown(name)) if known else None
    if depth > _MAX_DEPTH:
        return known
    origin, _, _ = local_origin(source, name, at)
    if origin.kind == IMPORT:
        if origin.module == "axios":
            return _axios(source, name, at, done) if origin.key in (None, "default") else None
        return _from_file(source, name, origin, at, depth, done) or Client(IMPORTED, _unknown(name), origins=(origin,))
    place, settled = declaration(source.code, name, at)
    if place is None:
        return _axios(source, name, at, done) if known else None
    if not settled:
        made = any(match.group(1) == name for match in _MADE.finditer(source.code))
        return Client(UNSURE, _unknown(name), origins=(origin,)) if made or known else None
    opened = re.compile(rf"(?:(?:const|let|var)\s+)?{re.escape(name)}\s*(?::[^=;(){{}}]*)?=(?![=>])").match(source.code, place)
    if opened is None:
        return known
    return _made_by(source, name, place, *bare(source, opened.end(), value_end(source, opened.end())), at, depth, done) or (
        Client(UNSURE, _unknown(name), origins=(origin,)) if known else None)


def _made_by(source: Source, name: str, place: int, start: int, end: int, at: int, depth: int, done: bool) -> Client | None:
    """식 `start`~`end`가 만드는 객체."""
    if _NOT_CLIENT.match(source.code, start, end):
        return Client(OTHER)
    made = _CREATE.match(source.code, start)
    parent = client_of(source, made.group(1), place, depth + 1) if made and made.group(1) != name else None
    if parent is None or parent.kind == OTHER or source.pairs.get(made.end()) is None:
        return None
    base, origins = _created(source, name, made.end())
    if changed := _defaults(source, name, at, done):
        base, origins = changed
    elif base is None and not origins:
        base, origins = parent.base, parent.origins              # 만들 때 정하지 않으면 axios의 기본값을 물려받는다
    kind = parent.kind if parent.kind in (IMPORTED, UNSURE) else INSTANCE
    hooks = _hook_origins(source, name)                          # axios에 건 것은 `create`로 만든 객체에 이어지지 않는다
    return Client(kind, base, bool(hooks), (Origin(name, VALUE, line_of(source, place)), *(item for item in origins if item.reason != "rewritten"), *hooks))


def _from_file(source: Source, name: str, origin: Origin, at: int, depth: int, done: bool) -> Client | None:
    """가져온 파일에서 찾은 객체. 찾지 못했거나 무엇인지 알 수 없으면 None이다."""
    if source.project is None or origin.module is None or origin.reason is not None:
        return None
    found = source.project.find(source.path, origin.module, origin.key, depth + 1)
    if found is None:
        return None
    client = (client_of(found.source, found.name, found.at, found.hops, True) if found.name is not None
              else _made_by(found.source, name, found.at, *found.span, found.at, found.hops, True))
    if client is None or client.kind == OTHER:
        return client
    hooks = _hook_origins(source, name)
    client = replace(client, rewritten=client.rewritten or bool(hooks))
    origins = (*(replace(item, path=item.path or found.source.path) for item in client.origins), *hooks)
    if changed := _defaults(source, name, at, done):             # 가져다 쓰는 파일에서 공통 주소를 바꿨다
        return replace(client, base=changed[0], origins=(origin, *origins, *changed[1]))
    return replace(client, origins=(origin, *origins))


def _axios(source: Source, name: str, at: int, done: bool) -> Client:
    """axios 자신. 다른 파일에서도 공통 주소를 정하면 언제 실행되는지 모르므로, 이 파일에서 방금 정한 것이 아니면 정하지 않는다."""
    own, hooks = _defaults(source, name, at, done), _hook_origins(source, name)
    elsewhere = [(other, alias) for other, alias in _axios_elsewhere(source) if other.path != source.path]
    hooks += tuple(replace(hook, path=other.path) for other, alias in elsewhere for hook in _hook_origins(other, alias))
    label, others = f"{name}.baseURL", [(other, change) for other, alias in elsewhere for change in _changes(other.code, alias)]
    base, origins = own or (None, ())
    if others and not (own and not done and _right_before(source.code, _changes(source.code, name)[-1], at)):
        base = _unknown(name)
        origins += tuple(Origin(label, UNKNOWN, line_of(other, change.start()), reason="order", path=other.path) for other, change in others[:_MAX_CLUES])
    return Client(AXIOS, base, bool(hooks), (*origins, *hooks))


def _axios_elsewhere(source: Source) -> list[tuple[Source, str]]:
    """프로젝트에서 axios의 설정을 건드리는 (파일, 그 파일에서의 axios 이름)들. 한 번만 살핀다."""
    if source.project is None:
        return []
    if "axios" not in source.project.memo:
        found = {}
        for other in {item.path: item for word in (".defaults", ".interceptors") for item in source.project.mentioning(word)}.values():
            for match in _TOUCHES_AXIOS.finditer(other.code):
                origin = local_origin(other, match.group(1), match.start())[0]
                if match.group(1) == "axios" and origin.kind != IMPORT or origin.kind == IMPORT and origin.module == "axios":
                    found[other.path, match.group(1)] = other, match.group(1)
        source.project.memo["axios"] = list(found.values())
    return source.project.memo["axios"]


def _hook_origins(source: Source, name: str) -> tuple[Origin, ...]:
    return tuple(Origin(f"{name}.interceptors", UNKNOWN, line_of(source, at), reason="rewritten") for at in _hooks(source.code, name)[:_MAX_CLUES])


@lru_cache(maxsize=256)
def _hooks(code: str, name: str) -> tuple[int, ...]:
    """요청을 가로채 `baseURL`이나 `url`을 만지는 코드의 자리들. 가로채는 함수를 이름으로 주면 무엇을 하는지 몰라 함께 센다."""
    return tuple(hook.start() for hook in re.finditer(rf"(?<![\w$.]){re.escape(name)}\s*\.\s*interceptors\s*\.\s*request\s*\.\s*use\s*(?=\()", code)
                 if "{" not in (given := code[hook.end():js_pairs(code).get(hook.end(), len(code))]) or re.search(r"(?<![\w$])(?:baseURL|url)(?![\w$])", given))


def request_base(source: Source, opened: int, method: str | None, label: str) -> tuple[Parts | None, tuple[Origin, ...]]:
    """요청마다 따로 준 `baseURL`: `axios.get("/a", { baseURL })`. 설정이 들어가는 자리만 본다. `axios.post`의 둘째 값은 보낼 데이터다."""
    close = source.pairs.get(opened)
    if close is None:
        return None, ()
    given = list(split(source.code, opened + 1, close, ","))
    first = skip_blank(source.text, *given[0])
    place = 0 if method == "request" or method is None and source.code.startswith("{", first) else 1 if method in _WITHOUT_BODY else 2
    if place >= len(given):
        return None, ()
    unclear = len(list(split(source.code, opened + 1, close, "<"))) > 1      # `make<A, B>()`의 쉼표 때문에 몇 번째 값인지 모른다
    if not unclear and re.fullmatch(r"(?:undefined|null)?", source.text[slice(*bare(source, *given[place]))]):
        return None, ()
    config = None if unclear else object_at(source, *given[place], own_names(source) | {"axios", label.partition(".")[0]})
    if config is None:
        return [(label, False)], (Origin(label, UNKNOWN, line_of(source, skip_blank(source.text, *given[place])), reason="computed"),)
    return _in_config(source, config[0], config[1] + 1, label)


def joined(base: Parts | None, url: Parts | None) -> Parts | None:
    """axios와 같게 잇는다: 사이의 `/`는 하나만 남긴다."""
    if not base or not any(part or not known for part, known in base):
        return url
    if url is None:
        return None
    head = "".join(part if known else "\0" for part, known in url)
    if not head:
        return base
    if head.startswith("\0") or _ABSOLUTE.match(head):
        return url
    front = [*base[:-1], (base[-1][0].rstrip("/"), True)] if base[-1][1] else list(base)
    return [*front, ("/" + url[0][0].lstrip("/"), True), *url[1:]]


def _unknown(name: str) -> Parts:
    return [(f"{name}.baseURL", False)]


def _created(source: Source, name: str, opened: int) -> tuple[Parts | None, tuple[Origin, ...]]:
    """`create(…)`에 준 공통 주소."""
    start, end = bare(source, *next(split(source.code, opened + 1, source.pairs[opened], ",")))
    if start == end:
        return None, ()
    if not source.code.startswith("{", start):                   # 설정을 변수로 주었다
        return _unknown(name), (Origin(f"{name}.baseURL", "unknown", line_of(source, start), reason="computed"),)
    return _in_config(source, start, end, f"{name}.baseURL")


def _in_config(source: Source, start: int, end: int, label: str) -> tuple[Parts | None, tuple[Origin, ...]]:
    """설정 객체 `{…}`의 `baseURL`."""
    place = setting(source.text, source.code, start, end, "baseURL")
    if place is not None:
        return read_value(source, label, *place)
    if spreads(source, start, end - 1):
        return [(label, False)], (Origin(label, UNKNOWN, line_of(source, start), reason="computed"),)
    return None, ()


def _defaults(source: Source, name: str, at: int, done: bool) -> tuple[Parts | None, tuple[Origin, ...]] | tuple[()]:
    """`name.defaults.baseURL = …`로 정한 공통 주소. 바꾸는 코드가 없으면 빈 튜플이고, 확실하지 않으면 모르는 주소다."""
    code, label, places = source.code, f"{name}.baseURL", _changes(source.code, name)
    if not places:
        return ()
    first = places[0]
    if len(places) == 1 and first.group(2) == "=" and runs_once(code, first.start()) and (done or _before(code, first.start(), at)):
        return read_value(source, label, first.end(), value_end(source, first.end()))
    return [(label, False)], (Origin(label, UNKNOWN, line_of(source, first.start()), reason="order" if len(places) == 1 else "reassigned"),)


@lru_cache(maxsize=256)
def _changes(code: str, name: str) -> tuple[re.Match[str], ...]:
    """`name`의 공통 주소를 바꾸거나 바꿀 수 있는 자리들. 요청마다 파일을 다시 훑지 않게 기억해 둔다."""
    word = re.escape(name)
    places = [place for place in re.finditer(rf"(?<![\w$.]){word}\s*\.\s*defaults(?![\w$])(?:\s*\.\s*([\w$]+)\s*([-+*/&|?]*=(?![=>]))?)?", code)
              if place.group(1) is None or place.group(1) == "baseURL" and place.group(2)]
    return tuple(places)


def _right_before(code: str, change: re.Match[str], at: int) -> bool:
    """함수 밖에서, 공통 주소를 정한 다음 다른 함수를 부르지 않고 바로 요청하는지."""
    return (runs_once(code, change.start()) and change.end() <= at and "(" not in code[change.end():at]
            and not any(item.start <= at <= item.end for item in js_functions(code)))


def _before(code: str, place: int, at: int) -> bool:
    """`place`의 문장이 `at`의 요청보다 먼저 실행되는지. 뒤에 적힌 `function load()`라도 앞에서 부르면 먼저 실행된다."""
    if at < place:
        return False
    around = min((item for item in js_functions(code) if item.start <= at <= item.end and not js_catches(code, item)), key=lambda item: item.start, default=None)
    named = around and re.search(r"(?<![\w$.])function\b\s*\*?\s*([\w$]+)\s*$", code[:around.start])
    return not named or re.search(rf"(?<![\w$.]){re.escape(named.group(1))}(?![\w$])", code[:place]) is None


def read_value(source: Source, label: str, start: int, end: int) -> tuple[Parts, tuple[Origin, ...]]:
    """설정에 적힌 값을 읽어 (조각들, 출처들)로 돌려준다. 읽지 못하면 `label`이라는 모르는 자리로 둔다."""
    start = skip_blank(source.text, start, end)
    origin, parts = value_of(source, label, "", start, *bare(source, start, end))
    if parts is None:
        return [(label, False)], (origin,)
    parts, origins = follow(source, parts, start)
    return parts, (origin, *origins)
