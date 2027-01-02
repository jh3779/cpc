"""화면 코드의 API 호출 근거(#417 B-05). 소스는 글자로만 읽고 실행하지 않는다. 팀 합의 전 초안이다.

find_api_calls(text) -> [ApiCall]: JavaScript·TypeScript 글에서 `fetch`·`axios` 호출이 있는 줄, 그 주소, 주소에 쓴 변수가 어디서 온 값인지

약속:
- 판정은 둘이다. `call`은 판독기가 코드로 읽은 호출이고, `suspected`는 호출처럼 생겼지만 확실하지 않은 것이다. 뒤의 단계(AI)가 그 줄을 보고 정한다.
- 호출 모양의 글자는 버리지 않는다. 빠뜨린 호출은 뒤에서 되찾을 수 없지만 가짜는 걸러낼 수 있기 때문이다. 그래서 주석이나 문자열 속의 것도 `suspected`로 남긴다.
- 호출이 아닌 것이 분명한 모양만 뺀다: `client.fetch(…)`(다른 객체의 메서드), `function fetch(…)`(함수 선언), `axios.create(…)`처럼 요청을 보내지 않는 것, 이 파일에서 axios가 아닌 것으로 만든 객체의 `cache.get(…)`.
- 주소가 여럿 중 하나이면 하나를 고르지 않고 `candidates`에 모두 남긴다(8개까지, 더 있으면 끝에 읽지 못한 주소를 하나 둔다). axios의 공통 주소가 여럿 중 하나인 것은 나누지 않는다.
- 빈 목록은 못 찾았다는 뜻이지 호출이 없다는 뜻이 아니다.
- 소스에서 결과로 나가는 글자는 비밀값을 뗀 주소(`api_address`)와 변수·환경변수·모듈의 이름(`api_origin`)뿐이다.
- 다른 파일에서 가져온 객체의 `api.get("/a")`는 요청인지 알 수 없어 `suspected`(`imported_client`)로 남긴다. `cache.get(key)`까지 세지 않도록 주소에 `/`가 있을 때만이다.
- 놓치는 모양: `const f = fetch`, `axios["get"](…)`, `window["fetch"](…)`, 그리고 `api_client`에 적은 것.
- 잘못 `call`로 적는 모양: 화면 글에서 줄의 맨 앞이나 문장 부호 바로 뒤에 온 `fetch(…)`.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, replace

from .api_address import UNREAD, UNRESOLVED, Address, Parts, address_of, argument, parts_in
from .api_client import IMPORTED, OTHER, UNSURE, client_of, joined, own_names, request_base
from .api_modules import Project
from .api_origin import IMPORT, MAX_CHOICES, Choices, Origin, Source, alternatives, branches, declaration, follow, imported_names, line_of, local_origin, source_of
from .stack_js import js_shadowed

CALL, SUSPECTED = "call", "suspected"
_METHOD = r"\s*(?:\?\.|\.)\s*(get|post|put|patch|delete|head|options|request|postForm|putForm|patchForm)(?![\w$])"
_REQUEST_METHOD = re.compile(_METHOD)
_MEMBER = re.compile(rf"(?<![\w$])([\w$]+)(?={_METHOD})")          # `api.get`의 `api`
_GLOBAL_OBJECT = re.compile(r"(?<![\w$.])(?:window|globalThis|self|global)\s*\??\.$")
_FETCH_PACKAGES = frozenset({"node-fetch", "cross-fetch", "isomorphic-fetch", "undici", "whatwg-fetch"})
_LAST_WORD = re.compile(r"[\w$]+$")
# 이 낱말 바로 뒤에는 값이 올 수 있다. 다른 낱말 뒤에 `fetch`가 오면 코드가 아니라 글이다(`please call fetch(…)`)
_BEFORE_VALUE = frozenset({"return", "await", "yield", "void", "typeof", "delete", "throw", "case", "else", "do", "in", "of", "instanceof", "default"})
_BODY = re.compile(r"\s*(?::\s*[\w$][^;(){}=]*)?\{")                 # 닫는 괄호 뒤의 `{` 또는 `: 형식 {`. 함수의 본문이다
_TYPED = re.compile(r"\s*:")
_MAX_HIDDEN = 1000                                                # 가려진 호출의 주소를 읽으려고 다시 보는 글자 수
_MAX_TYPE = 500                                                  # `fetch<…>(`의 형식 인자를 살피는 글자 수


@dataclass(frozen=True)
class ApiCall:
    client: str                                                  # "fetch" · "axios" · "unknown"(다른 파일에서 가져와 무엇인지 모르는 객체)
    method: str | None                                           # `axios.get`의 "get". 이름만으로 모르면 None
    line: int                                                    # 1부터 센다
    line_end: int                                                # 호출이 끝나는 줄. 닫는 괄호를 모르면 `line`과 같다
    certainty: str                                               # CALL · SUSPECTED
    address: Address
    origins: tuple[Origin, ...] = ()                             # 주소에 쓴 변수들이 어디서 온 값인지
    reason: str | None = None                                    # SUSPECTED인 이유
    candidates: tuple[Address, ...] = ()                         # `ok ? "/a" : "/b"`처럼 여럿 중 하나일 때의 주소들. 하나뿐이면 비어 있다


def find_api_calls(text: str, path: str = "", project: Project | None = None) -> list[ApiCall]:
    """호출이 있는 자리를 앞에서부터 돌려준다.

    원문과, 주석·문자열을 가린 글에서 각각 찾는다. 두 글은 길이가 같아 자리를 그대로 견줄 수 있다.
    `project`를 주면 다른 파일에서 가져온 값도 찾는다. `path`는 그 안에서 이 파일의 경로다.
    """
    source = source_of(text, path, project)
    code, doubt = source.code, source.doubt
    names = own_names(source) | {"fetch", "axios"} | (imported_names(source) if project else frozenset())
    visible, written = _calls_in(code, names), _calls_in(text, names)
    found, clients = [], {}
    for at in sorted(visible.keys() | written.keys()):
        name, method, opened = visible.get(at) or written[at]
        shown = at in visible
        if _other_objects(code if shown else text, at) or _last_word(code if shown else text, at) == "function":
            continue
        client = None
        if name != "fetch":
            # 같은 선언을 가리키면 같은 객체다. 공통 주소를 나중에 정하는 파일에서는 요청의 자리에 따라 다르다
            same = name, js_shadowed(code, name, at), declaration(code, name, at), at if "defaults" in code else None
            if same not in clients:
                clients[same] = client_of(source, name, at)
            client = clients[same]
        if name != "fetch" and (client is None or client.kind == OTHER):
            continue                                             # axios가 아닌 것이 분명한 객체다
        imported = client is not None and client.kind == IMPORTED and name != "axios"
        if imported and method is None:                          # `useState("/a")`. 가져온 함수를 부른 것일 뿐이다
            continue
        url, origins, options, cut = _url(source, at, opened, client is not None and method in (None, "request"), shown)
        if imported and not any("/" in (address_of(parts).value or "") for parts in [url, *options]):
            continue
        base = None
        if client is not None:
            base, more = request_base(source, opened, method, f"{name}.baseURL") if shown else (None, ())
            hooks = tuple(origin for origin in client.origins if origin.reason == "rewritten")
            base, more = (base, (*more, *hooks)) if base is not None else (client.base, client.origins)
            url, origins = joined(base, url), (*origins, *more)
        candidates = tuple(dict.fromkeys(address_of(joined(base, parts)) for parts in options))
        if cut or len(candidates) > MAX_CHOICES:                 # 같은 주소를 합친 뒤에도 보지 못한 것이 있었다는 것을 남긴다
            candidates = (*(one for one in candidates[:MAX_CHOICES] if one != UNREAD), UNREAD)
        address = address_of(url)
        if client is not None and client.rewritten:              # 적힌 주소는 단서로 남기되, 그리로 간다고 하지 않는다
            address, candidates = _unsettled(address), tuple(map(_unsettled, candidates))
        # 원문에는 있는데 판독기가 주석이나 문자열로 보고 가렸으면 `hidden_text`다
        reason = _why_unsure(code, at, source.pairs.get(opened), doubt) if shown else "hidden_text"
        if reason is None and client is not None and (imported or client.kind == UNSURE):
            reason = "imported_client" if imported else "unsure_client"
        if reason is None and client is None and shown and _own_fetch(source, at):
            reason = "unsure_client"
        kind = "fetch" if client is None else "unknown" if imported else "axios"
        line, closed = line_of(source, at), source.pairs.get(opened) if shown else None
        found.append(ApiCall(kind, method, line, line if closed is None else line_of(source, closed), SUSPECTED if reason else CALL, address, origins, reason, candidates))
    return found


def _unsettled(address: Address) -> Address:
    return replace(address, kind=UNRESOLVED, complete=False)


def _url(source: Source, at: int, opened: int, config: bool, shown: bool) -> tuple[Parts | None, tuple[Origin, ...], list[Parts | None], bool]:
    """(호출에 적힌 주소, 그 변수들의 출처, 여럿 중 하나일 때의 주소들, 그중 보지 못한 것이 있는지). 공통 주소는 붙이기 전이다."""
    written, place = source, None
    if shown:
        place = argument(source.text, source.code, source.pairs, opened, config)
    else:                                                        # 호출의 첫 글자부터 새로 읽으면 앞의 따옴표나 `//`에 속지 않는다
        written = source_of(source.text[at:at + _MAX_HIDDEN])
        place = argument(written.text, written.code, written.pairs, opened - at, config)
    if place is None:
        return None, (), [], False
    options = [parts_in(written.text, written.code, written.pairs, *one) for one in alternatives(written, *place)]
    if len(options) == 1:
        choices = Choices()
        url, origins = follow(replace(source, choices=choices), options[0], at)
        if not choices.open or options[0] is None:
            return url, origins, [], False
    else:
        url, origins = None, ()
    tried = [branches(source, parts, at) if parts is not None else ([(None, ())], False) for parts in options[:MAX_CHOICES]]
    runs, cut = [run for found, _ in tried for run in found], len(options) > MAX_CHOICES or any(more for _, more in tried)
    known = {(origin.name, origin.path) for origin in origins}
    for _, more in runs:
        origins += tuple(origin for origin in more if (origin.name, origin.path) not in known)
        known |= {(origin.name, origin.path) for origin in more}
    return url, origins, [parts for parts, _ in runs], cut


def _calls_in(source: str, names: frozenset[str]) -> dict[int, tuple[str, str | None, int]]:
    """호출처럼 생긴 것의 시작 자리 → (이름, 메서드, 여는 괄호 자리). `names`는 바로 부를 수 있는 이름이다."""
    out = {}
    direct = re.compile(rf"(?<![\w$])({'|'.join(map(re.escape, sorted(names)))})(?![\w$])")
    for name in [*direct.finditer(source), *_MEMBER.finditer(source)]:
        method = _REQUEST_METHOD.match(source, name.end()) if name.group(1) != "fetch" else None
        opened = _opening(source, method.end() if method else name.end())
        if opened is not None:
            out[name.start()] = (name.group(1), method.group(1) if method else None, opened)
    return out


def _opening(source: str, at: int) -> int | None:
    """`at` 뒤에서 호출을 여는 `(`의 자리. 사이에는 공백, `?.`, 형식 인자 `<…>`만 올 수 있다."""
    at = _skip_space(source, at)
    if source.startswith("?.", at):
        at = _skip_space(source, at + 2)
    if source.startswith("<", at):
        depth, end = 0, min(len(source), at + _MAX_TYPE)
        while at < end:
            if source[at] == "<":
                depth += 1
            elif source[at] == ">" and source[at - 1] != "=":    # `() => void`의 `>`는 닫는 것이 아니다
                depth -= 1
            at += 1
            if not depth:
                break
        if depth:
            return None
        at = _skip_space(source, at)
    return at if source.startswith("(", at) else None


def _skip_space(source: str, at: int) -> int:
    while at < len(source) and source[at].isspace():
        at += 1
    return at


def _other_objects(code: str, at: int) -> bool:
    """`client.fetch(…)`처럼 다른 객체의 메서드인지. `window.fetch`와 값을 펼치는 `...fetch`는 아니다."""
    before = code[:at].rstrip()
    return before.endswith(".") and not before.endswith("...") and _GLOBAL_OBJECT.search(before[-40:]) is None


def _own_fetch(source: Source, at: int) -> bool:
    """브라우저의 `fetch`가 아니라 이 프로젝트가 만들거나 받은 `fetch`일 수 있는지. `window.fetch`와 널리 쓰는 패키지는 아니다."""
    if source.code[:at].rstrip().endswith("."):
        return False
    origin, _, _ = local_origin(source, "fetch", at)
    return origin.module not in _FETCH_PACKAGES if origin.kind == IMPORT else origin.reason != "not_found"


def _last_word(code: str, at: int) -> str | None:
    """같은 줄에서 `at` 바로 앞에 있는 낱말."""
    word = _LAST_WORD.search(code[max(code.rfind("\n", 0, at) + 1, at - 200):at].rstrip(" \t"))
    return word.group() if word else None


def _why_unsure(code: str, at: int, closed: int | None, doubt: int | None) -> str | None:
    """코드로 읽혔지만 호출이라고 하기에 확실하지 않은 이유. 확실하면 None이다. `closed`는 호출의 닫는 괄호 자리다."""
    if doubt is not None and at >= doubt:
        return "unsure_reading"                                  # 판독기가 이 앞에서부터 확실히 읽지 못했다
    if closed is None:
        return "unclosed"
    word, before = _last_word(code, at), code[:at].rstrip()
    if _BODY.match(code, closed + 1) or before[-1:] in ("{", ";", ",") and _TYPED.match(code, closed + 1):
        return "looks_like_definition"                           # `{ async fetch(request) {…} }`, `interface A { fetch(url): B }`
    if word is not None and word not in _BEFORE_VALUE or before.endswith(">") and not before.endswith("=>"):
        return "looks_like_text"                                 # `<p>call fetch(…)</p>`, `<p>fetch(…)</p>`
    return None
