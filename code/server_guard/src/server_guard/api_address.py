"""API 호출의 주소 읽기(#417 B-05). `api_evidence`가 찾은 호출의 괄호 안을 글자로만 읽는다. 팀 합의 전 초안이다.

argument(text, code, pairs, opened, config) -> 호출에서 주소가 적힌 범위. 찾지 못하면 None
parts_in(text, code, pairs, start, end) -> 그 범위에 적힌 주소의 조각들. 읽지 못하면 None
address_of(parts) -> Address

약속:
- 아는 부분만 남기고, 실행해야 정해지는 자리는 `${이름}`으로 적는다(`/api/orders/${id}`). 이름이 없는 식(`${f(x)}`)은 `${…}`이다. 값을 짐작하지 않는다.
- `relative`는 같은 출처로 가는 주소, `absolute`는 서버 이름이 적힌 주소, `unresolved`는 앞부분을 몰라 어디로 가는지 모르는 주소다.
- 비밀값: 로그인 정보(`user:pw@`)와 `?`·`#` 뒤는 버리고, 알려진 토큰 모양은 가린다. 안전하게 떼어 낼 수 없으면 주소를 통째로 적지 않는다(`value`가 None).
  경로에 적힌 처음 보는 모양의 비밀값은 가리지 못한다.
- 변수가 어디서 온 값인지는 `api_origin`이 조각을 받아 찾는다. axios의 `baseURL`은 `api_client`가 찾는다.
- 둘 중 하나를 고르는 식(`a ? "/x" : "/y"`, `a || "/x"`)은 하나로 읽지 않는다. `api_origin.alternatives`가 나눈 것을 하나씩 읽는다.
- 읽지 못하는 모양: `new URL(…)`, `new Request(…)`, 설정 객체를 변수로 준 `axios(config)`,
  `"/x" as string`, `\\u0041` 같은 표기, 1,000자가 넘는 값.
"""
from __future__ import annotations

import re
from collections.abc import Iterator, Mapping
from dataclasses import dataclass

from .secret_values import redact_secrets

RELATIVE, ABSOLUTE, UNRESOLVED = "relative", "absolute", "unresolved"
_MAX_ADDRESS = 500                                               # 이보다 긴 것은 주소가 아니라 데이터로 본다
_MAX_ARGUMENT = 1000                                             # 첫 번째 값을 살피는 글자 수. 호출이 겹겹이 든 파일에서 오래 걸리지 않게 한다
_MARKS = {",": re.compile(r"[()\[\]{},]|(?<=[\w$.])<"), "+": re.compile(r"[()\[\]{}+]")}
_MAX_TYPES = 500                                                 # `make<A, B>()`의 형식 목록을 살피는 글자 수
_CLOSES = {"<": ">", "(": ")", "[": "]", "{": "}"}
_TYPE_MARKS = re.compile(r"=>|>=|<=|&&|\|\||==|[-+*/%!]|[<>()\[\]{}]")      # 뒤의 연산자들은 형식에 나오지 않는다
_AFTER_TYPES = re.compile(r"\s*(?:[(),;:\]}|&\[.?`]|=(?!=)|$)")          # 형식 목록 뒤에 올 수 있는 것. 비교식이면 값이 온다
_STRING = re.compile(r""""((?:\\.|[^"\\\n])*)"|'((?:\\.|[^'\\\n])*)'""")
_PLAIN_ESCAPE = re.compile(r"""\\([/'"`\\$])""")
_VARIABLE = re.compile(r"(?:[^\W\d]|\$)[\w$]*(?:\s*\??\.\s*[\w$]+)*")      # `id`, `config.api.url`, `import.meta.env?.VITE_API_URL`
_ENV = re.compile(r"""(import\s*\.\s*meta|process)\s*\.\s*env\s*(?:\??\.\s*([A-Za-z_]\w*)|(?:\?\.)?\s*\[\s*(["'])([A-Za-z_]\w*)\3\s*\])""")
_KEYS = {key: re.compile(rf"""(["']?){key}\1(?![\w$])\s*(:)?""") for key in ("url", "baseURL", "proxy", "target", "rewrite", "bypass", "server", "preview", "resolve", "alias", "find", "replacement")}
_HOLE = re.compile("\0(\\d+)\0")                                 # 모르는 자리의 표시. 번호로 이름을 찾는다
_SCHEME = re.compile(r"(?:https?:|wss?:)?//", re.I)
_OTHER_SCHEME = re.compile(r"[a-z][a-z0-9+.-]*:", re.I)          # `data:`, `blob:`
_LOCAL = re.compile(r"(?:https?:|wss?:)?//(?:(?:[\w-]+\.)*localhost|127(?:\.\d{1,3}){3}|0\.0\.0\.0|\[::1?\])(?![\w.-])", re.I)
_HOST = re.compile(r"(?:[\w.-]|\0\d+\0)+(?::(?:\d+|\0\d+\0))?|\[[0-9a-f:.]+\](?::\d+)?", re.I)


@dataclass(frozen=True)
class Address:
    kind: str                                                    # RELATIVE · ABSOLUTE · UNRESOLVED
    value: str | None                                            # 로그인 정보와 `?` 뒤를 뺀 주소. 읽지 못했으면 None
    complete: bool                                               # 모르는 자리 없이 다 읽었는지

    @property
    def local(self) -> bool:
        """개발하는 컴퓨터 자신을 가리키는 주소인지(`localhost`·`127.0.0.1`). 운영 서버의 주소로 볼 수 없다."""
        return _LOCAL.match(self.value or "") is not None


UNREAD = Address(UNRESOLVED, None, False)
Parts = list[tuple[str, bool]]                                   # (글자, 아는지). 모르는 조각의 글자는 변수 이름이고, 이름이 없으면 빈 글자다


def argument(text: str, code: str, pairs: Mapping[int, int], opened: int, config: bool = False) -> tuple[int, int] | None:
    """`opened`의 `(`로 시작하는 호출의 첫 번째 값이 적힌 범위. `config`는 설정 객체를 받는 호출(`axios(…)`·`axios.request(…)`)이다.

    `code`는 `text`에서 주석·문자열을 가린 글이고 `pairs`는 그 글의 괄호 짝이다.
    """
    if opened not in pairs:
        return None
    limit = opened + 1 + _MAX_ARGUMENT
    start, end = next(split(code, opened + 1, min(pairs[opened], limit), ","))
    if end == limit:
        return None
    start = skip_blank(text, start, end)
    if config and text.startswith("{", start):
        place = setting(text, code, start, end, "url")
        if place is None:
            return None
        start, end = place
    elif config and text[start:start + 1] not in ("'", '"', "`"):
        return None                                              # `axios(config)`의 `config`는 주소가 아니라 설정이다
    return start, end


def split(code: str, start: int, end: int, mark: str) -> Iterator[tuple[int, int]]:
    """`start`~`end`를 괄호 밖의 `mark`에서 나눈 범위들. `make<A, B>()`의 형식 목록 속 쉼표는 세지 않는다."""
    depth, skipped = 0, start
    for found in _MARKS[mark].finditer(code, start, end):
        if found.start() < skipped:
            continue
        if found.group() == "<":
            skipped = _types_end(code, found.start(), end)
        elif found.group() in "([{":
            depth += 1
        elif found.group() in ")]}":
            depth -= 1
        elif not depth:
            yield start, found.start()
            start = found.end()
    yield start, end


def _types_end(code: str, at: int, end: int) -> int:
    """`at`의 `<`로 시작한 형식 목록이 끝난 자리. 형식 목록이 아니면 `at` 그대로다.

    `a<b, { ok: c >= 1 }`처럼 따로 쓴 비교식은 괄호의 짝이 맞지 않거나 형식에 없는 글자가 있어 가려진다.
    """
    waiting: list[str] = []
    for mark in _TYPE_MARKS.finditer(code, at, min(end, at + _MAX_TYPES)):
        sign = mark.group()
        if sign == "=>":                                         # `() => void`
            continue
        if sign in _CLOSES:
            waiting.append(_CLOSES[sign])
        elif not waiting or sign != waiting.pop():
            return at
        if not waiting:
            return mark.end() if _AFTER_TYPES.match(code, mark.end()) else at
    return at


def skip_blank(text: str, at: int, end: int) -> int:
    """공백과 주석을 건너뛴 자리."""
    while at < end:
        if text[at].isspace():
            at += 1
        elif text.startswith(("//", "/*"), at):
            mark = "\n" if text[at + 1] == "/" else "*/"
            close = text.find(mark, at + 2, end)
            at = end if close < 0 else close + len(mark)
        else:
            break
    return at


def setting(text: str, code: str, start: int, end: int, name: str) -> tuple[int, int] | None:
    """설정 객체 `{ url: … }`에서 `name`의 값이 적힌 범위. `{ url }`이면 그 이름의 자리다.

    같은 이름이 여러 번 나오면 마지막 것이 쓰인다. 그 뒤에 `...rest`가 있으면 바뀔 수 있어 없는 것으로 본다.
    """
    close, found = code.rfind("}", start, end), None
    for first, last in split(code, start + 1, close, ","):
        first = skip_blank(text, first, last)
        key = _KEYS[name].match(text, first, last)
        if code.startswith("...", first):
            found = None
        elif key and key.group(2):
            found = key.end(), last
        elif key and not key.group(1) and skip_blank(text, key.end(), last) == last:
            found = first, last
    return found


def parts_in(text: str, code: str, pairs: Mapping[int, int], start: int, end: int) -> Parts | None:
    """`start`~`end`의 식을 `+`로 이은 조각으로 읽는다."""
    if _chooses(code, start, end):
        return None
    out: Parts = []
    for first, last in split(code, start, end, "+"):
        first = skip_blank(text, first, last)
        string = _STRING.match(text, first, last)
        if first == last:
            return None
        if text[first] == "`":
            read = _template(text, code, pairs, first, last)
            out += read if read is not None else [("", False)]
        elif string and skip_blank(text, string.end(), last) == last:
            body = _plain(string.group(1) if string.group(1) is not None else string.group(2))
            out.append((body, True) if body is not None else ("", False))
        else:
            out.append((_name(text, first, last), False))
    return out if any(part for part, _ in out) or all(known for _, known in out) else None


def _chooses(code: str, start: int, end: int) -> bool:
    """`a ? b : c`나 `a || b`처럼 값이 여럿일 수 있는 식인지. 하나만 골라 적으면 틀릴 수 있어 읽지 않는다."""
    depth = 0
    for at in range(start, end):
        if code[at] in "([{":
            depth += 1
        elif code[at] in ")]}":
            depth -= 1
        elif not depth and (code[at] == "?" and code[at + 1:at + 2] != "." or code[at] in "|&="):
            return True
    return False


def _template(text: str, code: str, pairs: Mapping[int, int], start: int, end: int) -> Parts | None:
    """템플릿 문자열. 판독기는 `${식}`의 `{`를 `(`로, `}`를 `)`로 적어 두므로 괄호 짝으로 식의 끝을 안다."""
    out: Parts = []
    at = since = start + 1
    while at < end:
        hole = text.startswith("${", at)
        if hole or text[at] == "`":
            body = _plain(text[since:at])
            out.append((body, True) if body is not None else ("", False))
        if text[at] == "`":
            return out if skip_blank(text, at + 1, end) == end else None
        if hole:
            close = pairs.get(at + 1)
            if close is None:
                return None
            out.append((_name(text, skip_blank(text, at + 2, close), close), False))
            at = since = close + 1
        else:
            at += 2 if text[at] == "\\" else 1
    return None


def _plain(body: str) -> str | None:
    """따옴표 안의 글자. `\\u0041`처럼 풀어야 하는 표기가 있으면 None이다."""
    body = body.replace("\0", "")
    return _PLAIN_ESCAPE.sub(r"\1", body) if "\\" not in _PLAIN_ESCAPE.sub("", body) else None


def _name(text: str, start: int, end: int) -> str:
    """식이 변수 하나이면 그 이름, `f(x)`처럼 이름이 없으면 빈 글자. 환경변수는 어떻게 적었든 `import.meta.env.이름` 모양으로 맞춘다."""
    env = _ENV.match(text, start, end)
    if env and skip_blank(text, env.end(), end) == end:
        return ("process" if env.group(1) == "process" else "import.meta") + ".env." + (env.group(2) or env.group(4))
    name = _VARIABLE.match(text, start, end)
    return re.sub(r"\s", "", name.group()).replace("?.", ".") if name and skip_blank(text, name.end(), end) == end else ""


def env_names(code: str, text: str, start: int, end: int) -> list[str]:
    """식 안에서 읽는 환경변수의 이름. 주석과 문자열 속의 것은 뺀다."""
    return [env.group(2) or env.group(4) for env in _ENV.finditer(text, start, end) if code.startswith(env.group(1)[:6], env.start())]


def address_of(parts: Parts | None) -> Address:
    """조각을 이어 비밀값이 있을 수 있는 자리를 떼고 종류를 정한다."""
    if parts is None:
        return UNREAD
    names = [part for part, known in parts if not known]
    numbers = iter(range(len(names)))
    whole = re.sub(r"[\t\r\n]", "", "".join(part if known else f"\0{next(numbers)}\0" for part, known in parts)).strip(" ")
    scheme = _SCHEME.match(whole)
    if scheme:
        kind, head = ABSOLUTE, scheme.group()
    elif whole.startswith("\0") or "://" in whole.partition("?")[0]:
        kind, head = UNRESOLVED, whole[:whole.index("://") + 3] if "://" in whole.partition("?")[0] else ""
    elif _OTHER_SCHEME.match(whole):
        return UNREAD
    else:
        kind, head = RELATIVE, ""
    if "@" in head:
        return UNREAD
    server, slash, path = whole[len(head):].partition("/")
    if head:
        server = server.rpartition("@")[2] if not re.search(r"[?#].*@", server) else ""
        cut = re.split(r"[?#]", server, maxsplit=1)
        if not _HOST.fullmatch(cut[0]):
            return UNREAD                                        # 로그인 정보가 섞였을 수 있는 모양이다
        rest = "" if len(cut) > 1 else slash + path
        server = cut[0]
    elif "@" in re.split(r"[?#]", server, maxsplit=1)[0]:
        return UNREAD                                            # `${PROTOCOL}user:pw@host`
    else:
        server, rest = "", server + slash + path
    kept = head + server + re.split(r"[?#]", rest, maxsplit=1)[0]
    value, hidden = redact_secrets(_HOLE.sub(lambda hole: "${" + (names[int(hole.group(1))] or "…") + "}", kept))
    return Address(kind, value, not hidden and _HOLE.search(kept) is None) if len(value) <= _MAX_ADDRESS else UNREAD
