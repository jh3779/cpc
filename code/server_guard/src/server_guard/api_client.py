"""axios의 공통 주소(`baseURL`)와, 요청을 보내는 객체가 무엇인지 찾기(#417 B-05). 팀 합의 전 초안이다.

client_of(source, name, at) -> `name`이 요청을 보내는 객체이면 `Client`, 아니면 None
own_names(source) -> 이 파일에서 만든 axios의 이름들. `api("/a")`처럼 바로 부르는 것을 찾을 때 쓴다
joined(base, url) -> 공통 주소를 붙인 조각들

약속:
- `axios.create(…)`로 만든 객체와, `import http from "axios"`처럼 이름을 바꾼 axios를 안다.
- 다른 파일에서 가져온 객체는 `Source`에 `project`가 있으면 그 파일에서 이어 찾는다.
- 찾지 못한 객체(`IMPORTED`)는 axios인지 알 수 없다. 공통 주소도 모르므로 주소 앞에 `${api.baseURL}`을 붙여, 같은 출처로 가는 것처럼 보이지 않게 한다.
- 공통 주소는 `create`의 설정, `api.defaults.baseURL = …`, `axios.defaults.baseURL = …`에서 읽는다. 여러 번 정했거나 읽을 수 없으면 모르는 것으로 둔다.
- 요청 주소가 `https://…`나 `//…`이면 공통 주소를 붙이지 않는다. 요청 주소의 앞부분을 모르면 붙는지 알 수 없어 붙이지 않는다.
- 놓치는 모양: 매개변수로 받은 객체, `this.api.get(…)`, 다른 함수가 만들어 준 객체(`const api = makeApi()`). 가져온 것을 바로 부르는 `http("/a")`는
  그 파일에서 axios로 만든 것을 확인했을 때만 안다.
- 다른 파일에서 정한 `axios.defaults.baseURL`은 `project`가 있을 때만 안다. 한 곳에서만 정했으면 그 주소를 쓰고, 여러 곳이면 모르는 것으로 둔다.
  `create`로 만든 객체가 그것을 물려받는지는 실행 순서에 달려 있어 모르는 것으로 둔다.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, replace

from .api_address import Parts, setting, skip_blank, split
from .api_origin import IMPORT, VALUE, Origin, Source, bare, declaration, follow, line_of, local_origin, value_end, value_of
from .stack_js import js_shadowed

AXIOS, INSTANCE, IMPORTED, UNSURE, OTHER = "axios", "instance", "imported", "unsure", "other"
_MAX_DEPTH = 5
_WITHOUT_BODY = (None, "get", "delete", "head", "options")        # 설정이 둘째 값인 것. 나머지는 둘째가 보낼 데이터이고 셋째가 설정이다
_NOT_CLIENT = re.compile(r"new\s+(?:Map|Set|WeakMap|URLSearchParams|Headers|FormData)(?![\w$])|(?:express|fastify|Router|express\s*\.\s*Router)\s*\(")
_SETS_DEFAULT = re.compile(r"(?<![\w$.])([\w$]+)\s*\.\s*defaults\s*\.\s*baseURL\s*=(?![=>])")
_CREATE = re.compile(r"([\w$]+)\s*\.\s*create\s*(?:<[^()]*>\s*)?(?=\()")
_MADE = re.compile(r"(?<![\w$.])([\w$]+)\s*(?::[^=;(){}]*)?=\s*[\w$]+\s*\.\s*create\s*[(<]")
_RENAMED = re.compile(r"""(?<![\w$.])(?:import\s+([\w$]+)[^;"'()]{0,300}?from\s*["']axios["']|([\w$]+)\s*=\s*require\s*\(\s*["']axios["'])""")
_ABSOLUTE = re.compile(r"(?:[a-z][a-z0-9+.-]*:)?//", re.I)


@dataclass(frozen=True)
class Client:
    kind: str                                                    # AXIOS · INSTANCE · IMPORTED · UNSURE(만든 자리는 있지만 바뀔 수 있음) · OTHER(요청을 보내지 않는 것이 분명함)
    base: Parts | None = None                                    # 공통 주소. 없으면 None
    origins: tuple[Origin, ...] = ()                             # 객체와 공통 주소가 어디서 왔는지


def own_names(source: Source) -> frozenset[str]:
    return frozenset([match.group(1) for match in _MADE.finditer(source.code)]
                     + [match.group(1) or match.group(2) for match in _RENAMED.finditer(source.text)]) - {"axios", "fetch"}


def client_of(source: Source, name: str, at: int, depth: int = 0) -> Client | None:
    known = Client(AXIOS) if name == "axios" else None           # 이 이름은 달리 알 수 없어도 axios로 본다
    if js_shadowed(source.code, name, at):                       # 매개변수로 받은 것은 이름이 axios여도 무엇인지 모른다
        return Client(UNSURE, _unknown(name)) if known else None
    if depth > _MAX_DEPTH:
        return known
    origin, _, _ = local_origin(source, name, at)
    if origin.kind == IMPORT:
        if origin.module == "axios":
            return _axios(source, name) if origin.key in (None, "default") else None
        return _from_file(source, name, origin, depth) or Client(IMPORTED, _unknown(name), (origin,))
    place, settled = declaration(source.code, name, at)
    if place is None:
        return _axios(source, name) if known else None
    if not settled:
        made = any(match.group(1) == name for match in _MADE.finditer(source.code))
        return Client(UNSURE, _unknown(name), (origin,)) if made or known else None
    opened = re.compile(rf"(?:(?:const|let|var)\s+)?{re.escape(name)}\s*(?::[^=;(){{}}]*)?=(?![=>])").match(source.code, place)
    if opened is None:
        return known
    return _made_by(source, name, place, *bare(source, opened.end(), value_end(source, opened.end())), depth) or (
        Client(UNSURE, _unknown(name), (origin,)) if known else None)


def _made_by(source: Source, name: str, place: int, start: int, end: int, depth: int) -> Client | None:
    """식 `start`~`end`가 만드는 객체."""
    if _NOT_CLIENT.match(source.code, start, end):
        return Client(OTHER)
    made = _CREATE.match(source.code, start)
    parent = client_of(source, made.group(1), place, depth + 1) if made and made.group(1) != name else None
    if parent is None or parent.kind == OTHER or source.pairs.get(made.end()) is None:
        return None
    base, origins = _created(source, name, made.end())
    if changed := _defaults(source, name):
        base, origins = changed
    elif base is None and not origins:
        base, origins = parent.base, parent.origins              # 만들 때 정하지 않으면 axios의 기본값을 물려받는다
        if any(origin.path for origin in origins):               # 다른 파일의 기본값을 만들기 전에 정했는지 알 수 없다
            base = _unknown(name)
    kind = parent.kind if parent.kind in (IMPORTED, UNSURE) else INSTANCE
    return Client(kind, base, (Origin(name, VALUE, line_of(source, place)), *origins))


def _from_file(source: Source, name: str, origin: Origin, depth: int) -> Client | None:
    """가져온 파일에서 찾은 객체. 찾지 못했거나 무엇인지 알 수 없으면 None이다."""
    if source.project is None or origin.module is None or origin.reason is not None:
        return None
    found = source.project.find(source.path, origin.module, origin.key, depth + 1)
    if found is None:
        return None
    client = (client_of(found.source, found.name, found.at, found.hops) if found.name is not None
              else _made_by(found.source, name, found.at, *found.span, found.hops))
    if client is None or client.kind == OTHER:
        return client
    origins = tuple(replace(item, path=item.path or found.source.path) for item in client.origins)
    if changed := _defaults(source, name):                       # 가져다 쓰는 파일에서 공통 주소를 바꿨다
        return replace(client, base=changed[0], origins=(origin, *origins, *changed[1]))
    return replace(client, origins=(origin, *origins))


def _axios(source: Source, name: str) -> Client:
    """axios 자신. 공통 주소는 이 파일에서 정한 것을 먼저 쓰고, 없으면 프로젝트의 다른 파일에서 찾는다."""
    if own := _defaults(source, name):
        return Client(AXIOS, *own)
    places = [item for item in _project_defaults(source) if item[0].path != source.path]
    if not places:
        return Client(AXIOS)
    label = f"{name}.baseURL"
    if len(places) > 1:
        return Client(AXIOS, _unknown(name), (Origin(label, "unknown", reason="reassigned", path=places[0][0].path),))
    other, start = places[0]
    base, origins = read_value(other, label, start, value_end(other, start))
    return Client(AXIOS, base, tuple(replace(item, path=item.path or other.path) for item in origins))


def _project_defaults(source: Source) -> list[tuple[Source, int]]:
    """프로젝트에서 `axios.defaults.baseURL = …`을 적은 (파일, 값의 자리)들. 한 번만 살핀다."""
    if source.project is None:
        return []
    if "defaults" not in source.project.memo:
        places = []
        for other in source.project.mentioning(".defaults"):
            for match in _SETS_DEFAULT.finditer(other.code):
                origin = local_origin(other, match.group(1), match.start())[0]
                if match.group(1) == "axios" and origin.kind != IMPORT or origin.kind == IMPORT and origin.module == "axios":
                    places.append((other, match.end()))
        source.project.memo["defaults"] = places
    return source.project.memo["defaults"]


def request_base(source: Source, opened: int, method: str | None, label: str) -> tuple[Parts | None, tuple[Origin, ...]]:
    """요청마다 따로 준 `baseURL`: `axios.get("/a", { baseURL })`. 설정이 들어가는 자리의 객체만 본다.

    `axios.post("/a", { baseURL })`의 둘째 값은 설정이 아니라 보낼 데이터다. 설정을 변수로 준 것(`axios.get("/a", config)`)은 알지 못한다.
    """
    close = source.pairs.get(opened)
    if close is None or "baseURL" not in source.text[opened:close]:
        return None, ()
    given = list(split(source.code, opened + 1, close, ","))
    objects = [source.code.startswith("{", skip_blank(source.text, *place)) for place in given]
    place = 0 if method == "request" or method is None and objects[0] else 1 if method in _WITHOUT_BODY else 2
    return _in_config(source, *given[place], label) if place < len(given) and objects[place] else (None, ())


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
    start = skip_blank(source.text, start, end)
    place = setting(source.text, source.code, start, end, "baseURL")
    if place is not None:
        return read_value(source, label, *place)
    close = source.code.rfind("}", start, end)
    if any(source.code.startswith("...", skip_blank(source.text, first, last)) for first, last in split(source.code, start + 1, close, ",")):
        return [(label, False)], (Origin(label, "unknown", line_of(source, start), reason="computed"),)
    return None, ()


def _defaults(source: Source, name: str) -> tuple[Parts | None, tuple[Origin, ...]] | tuple[()]:
    """`name.defaults.baseURL = …`로 정한 공통 주소. 정한 곳이 없으면 빈 튜플이다."""
    places = list(re.finditer(rf"(?<![\w$.]){re.escape(name)}\s*\.\s*defaults\s*\.\s*baseURL\s*=(?![=>])", source.code))
    if not places:
        return ()
    label, place = f"{name}.baseURL", places[0]
    if len(places) > 1:
        return [(label, False)], (Origin(label, "unknown", line_of(source, place.start()), reason="reassigned"),)
    return read_value(source, label, place.end(), value_end(source, place.end()))


def read_value(source: Source, label: str, start: int, end: int) -> tuple[Parts, tuple[Origin, ...]]:
    """설정에 적힌 값을 읽어 (조각들, 출처들)로 돌려준다. 읽지 못하면 `label`이라는 모르는 자리로 둔다."""
    start = skip_blank(source.text, start, end)
    origin, parts = value_of(source, label, "", start, *bare(source, start, end))
    if parts is None:
        return [(label, False)], (origin,)
    parts, origins = follow(source, parts, start)
    return parts, (origin, *origins)
