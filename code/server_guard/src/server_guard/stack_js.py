"""① 판정이 쓰는 JavaScript·TypeScript 코드 읽기: 문자열·주석 가리기, 괄호·함수·클래스의 범위, 어느 코드가 실행되는지.

파일 하나의 글자만 본다. 어느 객체가 웹 서버인지는 `stack_js_web`이 정한다."""
from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable
from dataclasses import dataclass
from functools import lru_cache
from itertools import islice


_JS_IMPORT = re.compile(r"""\b(?:require\s*\(\s*|from\s*|import\s*\(?\s*)["']([^"'\n]+)["']""")
_JS_NAME = r"(?<![\w$])(?:[^\W\d]|\$)[\w$]*"                    # 한글 이름도 통째로 읽는다. `서버start`에서 `start`만 읽지 않는다
_JS_PARAMETERS_END = re.compile(r"\s*(?::[\w$\s.<>\[\]|,]*)?(?:=>\s*)?")
# 첫 인자로 받은 함수를 부른다고 언어나 Node가 정해 둔 것
_JS_RUNNER = re.compile(r"(?:\.\s*(then|finally)|(?<![\w$.])(setTimeout|setImmediate|queueMicrotask)|(?<![\w$.])(process)\s*\.\s*nextTick)\s*(?:<[^<>()]*>\s*)?$")
_JS_REGEX = re.compile(r"/(?![/*])(?:\\.|\[(?:\\.|[^\]\\\n])*\]|[^/\\\n\[])+/[a-z]*")
_JS_HOLE = "\0("                                                # `_js_code`가 템플릿의 `${`를 적는 표시. 소스에는 없는 글자라 원래 코드와 섞이지 않는다
_JS_MARK = re.compile(r"//|/\*|[/'\"`(){}\[\]]")
_JS_STRING = re.compile(r"""(?s)"(?:\\.|[^"\\\n])*"?|'(?:\\.|[^'\\\n])*'?""")      # 줄이 바뀌면 끝난 것으로 본다
_JS_TEMPLATE_END = re.compile(r"(?s)(?:\\.|[^\\`$]|\$(?!\{))*(`|\$\{)")
_JS_ONE_PARAMETER = re.compile(rf"(?<![\w$.])({_JS_NAME})\s*=>\s*")
_JS_CLASS = re.compile(rf"(?<![\w$.#])class\b(?=\s*[\w${{])(?:\s+(?!extends\b)({_JS_NAME}))?(?:\s+extends\s+({_JS_NAME})(?!\s*[.(\[]))?")
_JS_NEW = re.compile(rf"\s*new\s+({_JS_NAME})(?![\w$])(?!\s*[.\[])(?:\s*<[^<>()]*>)?(?:\s*(?=\())?")
_JS_NOT_RUN = re.compile(rf"\*\s*(?:{_JS_NAME}|\[[^\[\]]*\])?\s*(?:<[^<>()]*>)?\s*$|(?<![\w$.#])set\s+(?:{_JS_NAME}|\[[^\[\]]*\])\s*$")      # `function* f()`·`*f()`는 불러도 본문이 바로 돌지 않고, `set f(값)`은 부르는 것이 아니다
_JS_STORES = r"(?:&&|\|\||\?\?|\*\*|>>>?|[-+*/&|^])="             # `a ||= b`, `a += b`
_JS_BEFORE_STEP = r"(?:(?:\+\+|--)[^\S\n]*|(?:(?<![^\n])|(?<=[^\w$)\]\s])|(?<=return)|(?<=void)|(?<=typeof))[^\S\n]*(?:\+\+|--)\s*)"      # `++a`. `i++`의 다음 줄에 오는 `a`는 아니다
_JS_VALUE_END = re.compile(r"\s*(?:[;,}]|$)|[^\S\n]*\n\s*(?!in\b|instanceof\b)[\w$@{]")      # 값이 여기서 끝난다. `.x`나 `|| b`가 이어지지 않는다
_JS_QUOTED = "\x1f"                                             # 가린 문자열의 자리. 정규식의 `\s`에 맞지만 주석을 가린 빈칸과 다르다
_JS_CASE = re.compile(r"(?<![\w$.])case\b([^;{}]*)$")
_JS_LABEL = re.compile(rf"(?:^|[;{{}}])\s*{_JS_NAME}\s*:$")       # `a ?\n b : {{…}}`의 `b:`는 아니다
_JS_RARE_BREAK = re.compile(r"\r(?!\n)|[\u2028\u2029]")        # 자바스크립트에서는 줄바꿈이지만 여기서는 줄로 세지 않는 글자
_JS_COMMENT = re.compile(r"/\*.*?\*/|//[^\n]*", re.S)
_JS_STEP = re.compile(rf"\s*(?:\.\s*({_JS_NAME})|([(\[]))")
_JS_CALL = re.compile(r"\s*(?:<[\w$\s,.|\[\]]*>\s*)?\(")
_JS_DECLARE = re.compile(r"(?<![\w$.])(?:const|let|var)\b")
_JS_NUMBER_DOT = re.compile(r"(?<![\w$.])(?:0|[1-9][\d_]*|0\d*[89]\d*)\.$")      # `1.`·`08.`의 점은 소수점이라 뒤의 낱말이 속성이 아니다(`07.`은 8진수라 속성)
_JS_WANTS_VALUE = re.compile(r"(?<![\w$])(?:return|typeof|case|else|do|void|delete|throw|in|of|instanceof|new|await|yield|extends|default)$")


def _js_imports(text: str) -> tuple[list[tuple[str, int]], list[tuple[str, int]]]:
    """(가져온 모듈, 줄)의 목록 둘: 확실한 것, 확실히 읽지 못한 자리 뒤에 있어 문자열이나 정규식 속 문구일 수 있는 것. 주석·문자열 안의 문구는 뺀다."""
    raw, masked, doubt = _js_code(text)
    end = len(text) if doubt is None else doubt
    rest = text[end:]
    if "`" not in rest and not re.search(r"\\\s", rest):                 # 줄을 넘는 문자열이 없으니, 줄 앞의 `/*`는 주석을 연다
        rest = re.sub(r"\n[^\S\n]*/\*.*?\*/", lambda match: re.sub(r"[^\n]", " ", match.group()), rest, flags=re.S)
    return ([(match.group(1), text.count("\n", 0, match.start()) + 1) for match in _JS_IMPORT.finditer(raw)
             if match.start() < end and not masked[match.start()].isspace()],
            [(match.group(1), text.count("\n", 0, end + match.start()) + 1) for match in _JS_IMPORT.finditer(rest)
             if not re.match(r"\s*//", re.split(r"[\n\r\u2028\u2029]", rest[:match.start()])[-1])])      # 줄 전체가 `//` 주석이면 뺀다


@dataclass(frozen=True)
class _JsFunction:
    start: int                                                   # 매개변수의 `(` 자리. `이름 => …`이면 그 이름의 자리
    end: int
    names: frozenset[str]                                        # 매개변수의 이름
    arrow: bool


@lru_cache(maxsize=16)
def _js_functions(code: str) -> list[_JsFunction]:
    """함수·메서드·화살표 함수와 `catch (이름) {…}`. `if (이름) {…}` 같은 블록은 뺀다."""
    pairs, out = _js_pairs(code), []

    def add(start: int, body: int, names: Iterable[str], arrow: bool) -> None:
        end = pairs.get(body, len(code)) if code[body:body + 1] == "{" else _js_expression_end(code, body)
        out.append(_JsFunction(start, end, frozenset(names), arrow))

    for match in _JS_ONE_PARAMETER.finditer(code):
        add(match.start(), match.end(), [match.group(1)], True)
    for opened, close in pairs.items():
        block = re.search(r"\b(?:if|for|while|switch|with)$", code[:_js_back(code, opened)][-20:])
        if code[opened] == "(" and (block is None or _js_body(code, opened) is not None):       # `class A { switch() {…} }`는 메서드다
            after = _JS_PARAMETERS_END.match(code, close + 1)
            arrow = after is not None and "=>" in after.group()
            if after is not None and (arrow or code[after.end():after.end() + 1] == "{" and after.end() not in _js_classes(code)):
                add(opened, after.end(), _js_binds(code, opened + 1, close), arrow)
    return sorted(out, key=lambda item: item.start)


def _js_binds(code: str, start: int, end: int, keyed: bool = False, depth: int = 0) -> set[str]:
    """매개변수나 구조 분해 `start`~`end`가 새로 만드는 이름. `{ A: b = C }`(`keyed`)는 `b`만이고, 기본값 `C`나 형식은 아니다."""
    pairs, out, at = _js_pairs(code), set(), start
    if depth > 20:
        return set(re.findall(_JS_NAME, code[start:end]))
    while at < end:
        value, last, stop = at, at, None                         # 이름이 적힌 [value, last)와 기본값·형식이 시작하는 자리
        while at < end and code[at] != ",":
            if stop is None and code[at] == ":" and keyed and value == start:
                value = at + 1
            elif stop is None and code[at] in ":=":
                stop = at
            at = pairs.get(at, at) + 1
        last, at, start = stop if stop is not None else at, at + 1, at + 1
        value = re.compile(r"\s*(?:\.\.\.\s*)?").match(code, value).end()
        if code[value:value + 1] in ("{", "["):
            out |= _js_binds(code, value + 1, min(pairs.get(value, end), end), code[value] == "{", depth + 1)
        else:
            found = re.search(rf"({_JS_NAME})\s*[?!]?\s*$", code[value:last])      # TypeScript의 `private readonly db?`에서 `db`
            before = _js_back(code, value + found.start()) if found else 0
            ahead = code[max(0, before - 3):before]
            if found and (ahead == "..." or ahead[-1:] not in (".", "#")):      # `[a.b] = c`는 `b`라는 이름을 바꾸지 않는다
                out.add(found.group(1))
            elif found is None and code[value:value + 1] == "(":     # `[(a)] = b`
                out |= set(re.findall(_JS_NAME, code[value:last]))
    return out


@lru_cache(maxsize=16)
def _js_unpacked(code: str) -> list[tuple[int, int, set[str]]]:
    """구조 분해로 값을 담는 `{…}`·`[…]`의 (여는 자리, 닫는 자리, 담는 이름들). 매개변수는 뺀다."""
    out = []

    def takes(start: int, close: int) -> bool:
        """`start`의 `(`가 매개변수의 것인지. `if (…) {`의 것이 아니고 뒤에 본문이 온다."""
        after = _JS_PARAMETERS_END.match(code, close + 1)
        return code[start] == "(" and after is not None and ("=>" in after.group() or code[after.end():after.end() + 1] == "{") and not _js_keyword(code, start, "if|for|while|switch|with")

    def parameter(opened: int) -> bool:
        """`function f([a] = [])`처럼 매개변수 자체인지. `f(b = ([a] = [1]))`처럼 기본값 안의 대입은 아니다."""
        for start, close in sorted(_js_around(code, opened - 1), reverse=True)[:20]:
            if code[_js_back(code, opened) - 1] not in "(,[{:.":
                return False
            if code[start] == "(":
                return takes(start, close)
            opened = start
        return False

    for opened, close in _js_pairs(code).items():
        if code[opened] not in "{[":
            continue
        declared = _js_keyword(code, opened, "const|let|var")
        ahead = _js_back(code, opened)
        if (declared or re.compile(r"\s*=(?![=>])").match(code, close + 1) and not re.search(r"[\w$)\]]", code[ahead - 1:ahead])) \
                and (declared or not parameter(opened)):
            out.append((opened, close, _js_binds(code, opened + 1, close, code[opened] == "{")))
    return out


@lru_cache(maxsize=16)
def _js_classes(code: str) -> dict[int, tuple[frozenset[str], bool]]:
    """클래스 본문을 여는 자리 → (`new`로 만들면 이 클래스의 생성자가 불리는 이름들, 정의한 자리에서 바로 만드는지).

    생성자를 따로 적지 않고 상속한 클래스의 이름도 넣는다. 두 번 이상 정한 이름은 어느 것인지 몰라 뺀다."""
    pairs, out, bases = _js_pairs(code), {}, {}
    for match in _JS_CLASS.finditer(code):
        at = match.end()
        while at < len(code) and code[at] not in ";)]}":
            if code[at] == "{" and code[_js_back(code, at) - 1] not in "<%,&|:=?" and not _js_keyword(code, at, "extends|implements"):
                break
            at = pairs.get(at, at) + 1                           # 상속할 것을 고르는 식의 괄호와 형식의 `{…}`는 건너뛴다
        if code[at:at + 1] != "{":
            continue
        ahead = code[:_js_back(code, match.start())]
        kept = re.search(rf"({_JS_NAME})\s*(?::[^=;(){{}}]*)?=$", ahead[-200:])
        wrapped = re.compile(r"\s*\)").match(code, pairs.get(at, at) + 1) if ahead.endswith("(") else None
        after = re.compile(r"\s*").match(code, wrapped.end() if wrapped else pairs.get(at, at) + 1).end()
        name = kept.group(1) if kept else match.group(1)         # `const A = class B {…}`의 `B`는 밖에서 보이지 않는다
        others = [found for found in _js_declared(code, name) if found != match.start()] if name else []
        out[at] = ({name} if name and len(others) == (kept is not None) else set(),
                   _js_keyword(code, len(ahead) - (wrapped is not None), "new") and code[after:after + 1] not in (".", "["))
        if not _js_own_constructor(code, at):
            bases[at] = match.group(2)
    for _ in out:                                                # 상속한 클래스의 이름을 더 늘지 않을 때까지 옮긴다
        before = sum(len(names) for names, _ in out.values())
        for at, base in bases.items():
            for names, _ in out.values():
                if base in names:
                    names |= out[at][0]
        if before == sum(len(names) for names, _ in out.values()):
            break
    return {at: (frozenset(names), now) for at, (names, now) in out.items()}


@lru_cache(maxsize=1024)
def _js_declared(code: str, name: str) -> list[int]:
    """`name`을 선언하거나 대입하는 자리들. `const name = …`은 한 번이다."""
    known, name = name, re.escape(name)
    return [found.start() for found in re.finditer(
        rf"\b(?:(?:class|const|let|var)\s+|function\b\s*\*?\s*){name}(?![\w$])|(?<![\w$.]){name}(?:\s*(?:(?::[^=;(){{}}]*)?=(?![=>])|{_JS_STORES})|[^\S\n]*(?:\+\+|--))"
        rf"|{_JS_BEFORE_STEP}{name}(?![\w$]|\s*[.\[])|\bfor\s*(?:await\s*)?\(\s*{name}\s+(?:of|in)\b", code)] + [
        opened for opened, _, names in _js_unpacked(code) if known in names]


def _js_stored(code: str, name: str) -> list[int]:
    """변수 `name`을 선언하거나 대입하는 자리들. `class B { a = 1 }`의 `a`는 변수가 아니라 뺀다."""
    return [at for at in _js_declared(code, name) if _js_body(code, at) is None]


@lru_cache(maxsize=1024)
def _js_settled(code: str, name: str) -> bool:
    """`name`에 값을 한 번만 담는지. `const`가 아니면 나머지 자리가 모두 `name.무엇`이어야 한다. `[a] = b`나 `a++`로 바꿀 수 있다."""
    declared, word = _js_stored(code, name), re.escape(name)
    if len(declared) != 1:
        return False
    return re.compile(rf"(?:const|class|function)\s+{word}(?![\w$])").match(code, declared[0]) is not None or all(
        found.start() < declared[0] + 40 and code[declared[0]:found.start()].strip() in ("", "let", "var") or re.compile(r"\s*\??\.").match(code, found.end())
        for found in re.finditer(rf"(?<![\w$.]){word}(?![\w$])", code))


def _js_own_constructor(code: str, body: int) -> bool:
    """이 클래스가 생성자를 따로 적었는지. 이름이 문자열인 메서드는 `"constructor" ()`일 수 있다고 본다."""
    pairs = _js_pairs(code)
    at, close = body + 1, pairs.get(body, len(code))
    while at < close:
        if code[at] == "(" and (after := _JS_PARAMETERS_END.match(code, pairs.get(at, at) + 1)) and code[after.end():after.end() + 1] == "{":
            if _js_constructs(code, at) or _JS_QUOTED in code[_js_back(code, at):at]:
                return True
        at = pairs.get(at, at) + 1
    return False


def _js_constructs(code: str, opened: int) -> bool:
    """클래스 본문의 `이름 (`가 생성자인지. `static constructor()`는 따로 불러야 하는 메서드다."""
    return _js_keyword(code, opened, "constructor") and not _js_keyword(code, opened, "constructor", "static")


def _js_labels(ahead: str) -> bool:
    """`:`로 끝나는 이 글이 `case 값:`이나 문장에 붙인 이름인지. `case a ? 1 : 2:`처럼 짝이 있는 `:`는 건너뛴다."""
    found = _JS_CASE.search(ahead)
    if found is None:
        return _JS_LABEL.search(ahead) is not None
    text, depth = re.sub(r"\?\.|\?\?", "  ", found.group(1)), 0
    for at, char in enumerate(text):
        if char == ":" and depth == 0:
            return at == len(text) - 1
        depth += (char == "?") - (char == ":")
    return False


@lru_cache(maxsize=16)
def _js_bodies(code: str) -> frozenset[int]:
    """클래스 본문이나 객체 값을 여는 자리들."""
    pairs, out, around = _js_pairs(code), set(_js_classes(code)), []
    for opened in sorted(pairs):
        while around and pairs[around[-1]] < opened:
            around.pop()
        parent = around[-1] if around else None
        around.append(opened)
        if code[opened] != "{" or opened in out:
            continue
        ahead = _js_before(code, _js_back(code, opened), 300)
        if ahead.endswith(":") and (parent is None or code[parent] == "{" and parent not in out) and _js_labels(ahead):
            continue                                             # `case 1: {…}`는 블록이다
        if re.search(r"(?:[(,:\[?&|+\-*/%!~^<]|(?<![=!<>])=)$", ahead) or _js_keyword(code, opened, "return|default|throw|yield|typeof|await|in|of|void|delete|new|case|instanceof"):
            out.add(opened)
    return frozenset(out)


@lru_cache(maxsize=8192)
def _js_body(code: str, at: int) -> int | None:
    """`at`을 바로 둘러싼 것이 클래스 본문이나 객체 값이면 그것을 여는 자리, 아니면 `None`. 여기서 `이름 (…) {…}`는 메서드다."""
    opened = max((start for start, _ in _js_around(code, at - 1)), default=None)
    return opened if opened in _js_bodies(code) else None


@lru_cache(maxsize=16)
def _js_parameters(code: str) -> dict[str, list[tuple[int, int]]]:
    """매개변수 이름 → 그 이름이 가려지는 [처음, 끝]들. 뒤쪽 매개변수의 기본값(`(app, boot = () => app.listen(1))`)에서도 가려진다."""
    out: dict[str, list[tuple[int, int]]] = {}
    for item in _js_functions(code):
        for name in item.names:
            out.setdefault(name, []).append((item.start, item.end))
    return out


def _js_owner(code: str, item: _JsFunction, fake: frozenset[str]) -> tuple[str | None, bool]:
    """(함수의 이름, 이름 없이도 불리는지). `promise.then(() => …)`처럼 받은 함수를 부르는 곳에 넘긴 함수와 `(() => …)()`다."""
    pairs, before = _js_pairs(code), _js_before(code, item.start, 200)
    if not item.arrow:
        if _JS_NOT_RUN.search(before):
            return None, False
        body = _js_body(code, item.start)
        if body is None and re.search(r"\bcatch\s*$", before):  # `catch (e) {…}`는 함수가 아니다
            return None, True
        if body in _js_classes(code) and _js_constructs(code, item.start):      # 생성자는 `new 클래스`로 불린다
            names, now = _js_classes(code)[body]
            return "new " + "|".join(sorted(names)) if names else None, now
        word = re.search(rf"\bfunction\b\s*\*?\s*({_JS_NAME})?\s*(?:<[^<>()]*>)?\s*$", before)
        if word is None:
            method = re.search(rf"(#?{_JS_NAME})\s*(?:<[^<>()]*>)?\s*$", before)
            return (method.group(1), False) if method else (None, False)
        if word.group(1) and not re.search(r"[(,=:]\s*(?:async\s*)?$", before[:word.start()]):
            return word.group(1), False
        before = before[:word.start()]
    before = re.sub(r"(?:\basync\s*)?(?:<[^<>()]*>\s*)?$", "", before).rstrip()
    after = re.compile(r"\s*\}?\s*").match(code, item.end)
    named = re.search(rf"(#?{_JS_NAME})\s*(?::[^=;(){{}}]*)?=$|({_JS_NAME})\s*:$", before)
    if named:
        return named.group(1) or named.group(2), False
    if not item.arrow and after is not None and code[after.end():after.end() + 1] == "(":
        return None, True                                        # `!function () {…}()`
    if before[-1:] not in ("(", ","):
        return None, False
    start = item.start - 1
    around = max((opened for opened, close in _js_around(code, start) if code[opened] == "("), default=None)
    if around is None or max(opened for opened, _ in _js_around(code, start)) != around:
        return None, False                                       # `[() => …]`, `{…}` 안
    ahead = code[:_js_back(code, around)][-20:]
    if re.search(r"[\w$)\]>]$", ahead) and not re.search(r"\b(?:return|await|void|typeof)$", ahead):
        return None, _js_runs(code, around, fake) and re.fullmatch(r"\s*(?:async\s*)?(?:function\b.*)?", code[around + 1:item.start], re.S) is not None
    return None, re.compile(r"\s*(?:\(|\.\s*(?:call|apply)\b)").match(code, pairs[around] + 1) is not None


@lru_cache(maxsize=64)
def _js_code(text: str, typed: bool = False) -> tuple[str, str, int | None]:
    """(정규식의 내용을 지운 원문, 주석·문자열까지 가린 코드, 확실히 읽지 못한 첫 자리). 길이와 줄은 그대로다. 끝까지 확실하면 `None`이다.

    `mask_js_noncode`와 달리 정규식을 알아보고, 템플릿 문자열의 `${식}`을 실행되는 코드로 남긴다(`_JS_HOLE`로 여는 괄호로 적는다). 이런 템플릿은
    글자 부분을 원문에서도 지운다. 정규식인지 나눗셈인지에 따라 뒤의 문자열이나 주석이 달라지면 확실하지 않다.
    `typed`(TypeScript)가 아니면 `new A < b > (1)`은 비교식이라, 형식 인자로 읽지 않게 코드의 `<`를 `%`로 적는다."""
    raw, code, at, doubts = list(text), list(text), 0, []
    waiting: list[tuple[str, int]] = []                          # 아직 닫히지 않은 괄호. `${`는 "$"로 적는다
    opened: dict[int, int] = {}                                  # 닫는 자리 → 여는 자리
    before = ""                                                  # `at` 앞까지의 가린 코드

    def blank(start: int, end: int, *targets: list[str]) -> None:
        for target in targets:
            target[start:end] = [mark if mark == "\n" else " " for mark in target[start:end]]

    def template(start: int, body: int) -> int:
        """템플릿의 글자 부분. 다음 `${`나 닫는 백틱까지 지우고 그 뒤의 자리를 돌려준다."""
        end = _JS_TEMPLATE_END.match(text, body)
        if end is None:
            doubts.append(start)
            blank(start, len(text), code)
            return len(text)
        whole = text[start] == "`" and body == start + 1 and end.group(1) == "`"
        blank(start, end.end(), *([code] if whole else [code, raw]))
        if end.group(1) != "`":
            for target in (code, raw):
                target[end.end() - 2:end.end()] = _JS_HOLE
            waiting.append(("$", end.end() - 1))
        return end.end()

    if text.startswith("#!"):
        at = (text + "\n").index("\n")
        blank(0, at, code)
    while match := _JS_MARK.search(text, at):
        here, mark = match.start(), match.group()
        at = match.end()
        if mark in ("//", "/*"):
            end = text.find("\n" if mark == "//" else "*/", at)
            if end == -1 and mark == "/*":
                doubts.append(here)
            at = len(text) if end == -1 else end + (0 if mark == "//" else 2)
            if _JS_RARE_BREAK.search(text, here, at):
                doubts.append(here)
            blank(here, at, code)
        elif mark in "'\"":
            at = _JS_STRING.match(text, here).end()
            code[here:at] = [char if char == "\n" else _JS_QUOTED for char in code[here:at]]
        elif mark == "`":
            at = template(here, at)
        elif mark in "([{":
            waiting.append((mark, here))
        elif mark == "/":
            before += "".join(code[len(before):here])
            found = _JS_REGEX.match(text, here)
            if found is None or _js_divides(text, before, here, opened):
                continue
            if _js_starts_value(text, before, here, opened):
                at = found.end()
                for target in (code, raw):
                    target[here + 1:text.rindex("/", here, at)] = "x" * (text.rindex("/", here, at) - here - 1)
            else:                                                # 정규식이면 속의 글자는 코드가 아니다
                doubts.append(here)
        elif waiting and waiting[-1][0] == "$":
            if mark == "}":
                opened[here] = waiting.pop()[1]
                at = template(here, at)
                raw[here] = code[here] = ")"
            else:
                doubts.append(here)
        elif waiting:
            opened[here] = waiting.pop()[1]
    doubts += [start for kind, start in waiting if kind == "$"]
    doubts += [match.start() for match in re.finditer(r"\\|[^\x00-\x7f\w\s]", "".join(code))      # `\u0073tart`나 결합 문자가 든 이름은 통째로 읽지 못한다
               if match.group() == "\\" or match.group() != "\ufeff" and unicodedata.category(match.group()) in ("Mn", "Mc", "Pc", "Cf")][:1]
    if rare := _JS_RARE_BREAK.search("".join(code)):
        doubts.append(rare.start())
    return "".join(raw), "".join(code) if typed else "".join(code).replace("<", "%"), min(doubts, default=None)


def _js_divides(text: str, code: str, at: int, opened: dict[int, int]) -> bool:
    """`at`의 `/`가 확실히 나눗셈인지. 앞에서 식이 끝났다: 이름·숫자·`]`·문자열, 제어문의 것이 아닌 `)`."""
    end = len(code[:at].rstrip())
    if _JS_COMMENT.sub("", text[end:at]).strip():
        return True
    if code[end - 1:end] == ")":
        return not _js_control(text, code, end - 1, opened)
    if code[end - 2:end] in ("++", "--"):                        # 값과 같은 줄에 붙은 `i++ / 2`
        return "\n" not in code[_js_back(code, end - 2):end - 2] and _js_divides(text, code, end - 2, opened)
    return re.search(r"[\w$\]]$", code[max(0, end - 1):end]) is not None and _JS_WANTS_VALUE.search(code[max(0, end - 20):end]) is None


def _js_starts_value(text: str, code: str, at: int, opened: dict[int, int]) -> bool:
    """`at` 앞에서 식이 끝나지 않아 새 값이 와야 하는 자리인지. 확실할 때만 True다."""
    end = _js_back(code, at)
    if _JS_COMMENT.sub("", text[end:at]).strip():                # 지워진 문자열이 사이에 있다: `"12" / 2`
        return False
    if not end:
        return True
    last, before = code[end - 1], code[max(0, end - 20):end]
    if last == ")":                                              # `if (…) /x/.test(y)`
        return _js_control(text, code, end - 1, opened)
    if last == "}":                                              # `if (…) { … }` 뒤는 새 문장이다. 객체 값 뒤는 나눗셈이다
        start = opened.get(end - 1, 0)
        ahead = code[max(0, start - 200):start].rstrip()
        return (_js_control(text, code, max(0, start - 200) + len(ahead) - 1, opened, block=True) if ahead.endswith(")")
                else _js_keyword(ahead, len(ahead), "else|do|try|finally|catch"))
    if before.endswith("=>"):
        return True
    if last == "!":                                              # TypeScript의 `값! / 2`
        return re.search(r"[\w$)\]!]\s*!$", before) is None
    return last in "=(,:;&|?[{" or _js_keyword(code, end, "return|typeof|case|else|do|void|delete|throw") or _js_keyword(code, end, "default", "export")


def _js_back(code: str, end: int) -> int:
    """`end` 앞의 공백을 건너뛴 자리. 가린 주석도 공백이라 길이를 정해 두고 보면 안 된다."""
    while end and code[end - 1].isspace():
        end -= 1
    return end


def _js_before(code: str, end: int, size: int, first: int = 0) -> str:
    """`end` 앞의 코드 `size`자(`first`보다 앞은 뺀다). 긴 공백은 한 칸으로 줄여, 긴 주석이 앞의 낱말을 밀어내지 않게 한다."""
    near = code[max(first, end - size):end]
    if end - size <= first or re.search(r"\s{16}", near) is None:
        return near
    parts, seen = [], 0
    while end > first and seen < size:
        start = max(first, _js_back(code, end))
        blank = code[start:end]
        parts.append((_JS_QUOTED if _JS_QUOTED in blank else "") + ("\n" if "\n" in blank else " " if blank else ""))
        end = start
        while start > first and end - start < size and not code[start - 1].isspace():
            start -= 1
        parts.append(code[start:end])
        end, seen = start, seen + end - start + 1
    return "".join(reversed(parts))


def _js_keyword(code: str, end: int, words: str, ahead: str | None = None) -> bool:
    """`end` 바로 앞이 이 키워드인지. `ahead`를 주면 그 앞의 낱말도 본다. `config. default`나 `this.#return`처럼 속성 이름으로 쓴 것은 아니다."""
    end = _js_back(code, end)
    match = re.search(rf"(?<![\w$#])(?:{words})$", code[max(0, end - 40):end])
    if match is None:
        return False
    start = _js_back(code, end - len(match.group()))
    return _js_keyword(code, start, ahead) if ahead else code[start - 1:start] != "." or _JS_NUMBER_DOT.search(code, max(0, start - 40), start) is not None


def _js_stepped(text: str, code: str, end: int, opened: dict[int, int]) -> bool:
    """`end` 바로 앞의 `++`·`--`가 앞의 값에 붙는지(`i++`). 다음 줄에 오는 이름은 바꾸지 않는다."""
    at = _js_back(code, end - 2)
    if code[end - 2:end] not in ("++", "--") or "\n" in code[at:end] or code[at - 1:at] == "":
        return False
    if code[at - 1] == ")":
        return not _js_control(text, code, at - 1, opened)       # `if (a) ++b`
    return code[at - 1] == "]" or re.match(r"[\w$]", code[at - 1]) is not None and not _js_keyword(
        code, at, "return|typeof|case|else|do|void|delete|throw|in|of|instanceof|new|await|yield")


def _js_control(text: str, code: str, close: int, opened: dict[int, int], block: bool = False) -> bool:
    """`close`에서 닫힌 괄호가 `if (…)` 같은 제어문의 것인지. `block`이면 뒤에 블록이 오는 선언도 본다."""
    start = opened.get(close, 0)
    return (_js_keyword(code, start, "if|while|for|with") or _js_keyword(code, start, "await", "for")
            or block and _js_keyword(code, start, "switch|catch")
            or block and _js_declares(text, code, start))


def _js_declares(text: str, code: str, end: int) -> bool:
    """`end` 앞이 문장 자리에서 시작한 함수 선언의 머리(`function 이름`)인지. 확실할 때만 True다."""
    match = re.compile(r"(?<![\w$.])(export\s+(?:default\s+)?)?(?:async\s+)?function\b\s*\*?\s*[\w$]+\s*$").search(code, max(0, end - 200), end)
    if match is None:
        return False
    head = code[:match.start()].rstrip()
    if match.group(1) or not head or head[-1] in ";{}":
        return True
    # 세미콜론을 생략해도, 끝난 식의 다음 줄에 `function`이 오면 자바스크립트가 문장을 나눈다. `=`나 `typeof` 뒤처럼 값이 더 필요하면 함수 값이다
    if "\n" not in code[len(head):match.start()]:
        return False
    if _JS_COMMENT.sub("", text[len(head):match.start()]).strip():       # 지워진 문자열로 끝난 식
        return True
    return re.search(r"[\w$)\]]$", head) is not None and _JS_WANTS_VALUE.search(head[-20:]) is None


def _js_runs(code: str, opened: int, fake: frozenset[str]) -> bool:
    """`opened` 자리의 호출이 첫 인자로 받은 함수를 부르는지. 다른 함수나 이벤트 등록(`db.on("open", …)`)은 부르는지 알 수 없다."""
    match = _JS_RUNNER.search(code[max(0, opened - 60):opened])
    if match is None:
        return False
    if not match.group(1) and code[_js_back(code, max(0, opened - 60) + match.start()) - 1:][:1] == ".":      # `fake. setTimeout(…)`은 전역 타이머가 아니다
        return False
    return ("then" if match.group(1) else match.group(2) or match.group(3)) not in fake


def _js_around(code: str, at: int) -> list[tuple[int, int]]:
    """`at`을 둘러싼 괄호들의 (여는 자리, 닫는 자리)."""
    return [(opened, close) for opened, close in _js_pairs(code).items() if opened <= at < close]


def _js_shadowed(code: str, name: str, at: int) -> bool:
    return any(first <= at <= last for first, last in _js_parameters(code).get(name, ()))


def _js_catches(code: str, item: _JsFunction) -> bool:
    """`catch (e) {…}`인지. 함수가 아니다."""
    return not item.arrow and _js_keyword(code, item.start, "catch") and _js_body(code, item.start) is None


def _js_block(code: str, at: int) -> tuple[int, int]:
    """`at`을 둘러싼 가장 안쪽 `{…}`. `for (const a of b) …`이면 그 `for`이고, 없으면 파일 전체다."""
    opened, close = max(((opened, close) for opened, close in _js_around(code, at) if code[opened] in "({"), default=(-1, len(code)))
    if code[opened:opened + 1] == "(" and (_js_keyword(code, opened, "for") or _js_keyword(code, opened, "await", "for")):
        body = re.compile(r"\s*").match(code, close + 1).end()
        return opened, _js_pairs(code).get(body, len(code)) if code[body:body + 1] == "{" else _js_expression_end(code, body)
    return max(((opened, close) for opened, close in _js_around(code, at) if code[opened] == "{"), default=(-1, len(code)))


@lru_cache(maxsize=1024)
def _js_hidden(code: str, name: str, start: int) -> tuple[tuple[int, int], ...]:
    """`start`의 함수 말고 같은 이름을 다른 값으로 정한 범위들. 그 안에서 부르면 어느 것인지 모른다.

    선언은 그것을 둘러싼 블록까지다. 선언 없이 `boot = f`로 다시 담으면 그 이름을 선언한 범위, 못 찾으면 파일 전체다."""
    word = re.compile(rf"(?:\b(const|let|var|class)\s+|\b(function)\b\s*\*?\s*)?{re.escape(name)}(?![\w$])")
    others, stored, whole = [], [], (-1, len(code))
    for at in _js_declared(code, name):
        found = word.match(code, at)
        kind = found and (found.group(1) or found.group(2))
        if not kind and (_js_back(code, at) - 1 in _js_declaration_commas(code) or found is None and _js_keyword(code, at, "const|let|var")):
            kind = max(_JS_DECLARE.finditer(code, 0, at), key=re.Match.start).group()      # `var a = 1, boot = f`
        if found and re.fullmatch(r"[^;{}()]*", code[found.end():start]) and at < start:
            continue                                             # 이 함수를 담은 자리다
        if not kind:
            if not _js_shadowed(code, name, at) and _js_body(code, at) is None:      # 매개변수의 기본값과 클래스의 필드는 바깥 이름을 바꾸지 않는다
                stored.append(at)
            continue
        inside = max(((item.start, item.end) for item in _js_functions(code) if item.start <= at <= item.end and not _js_catches(code, item)), default=whole)
        around = inside if kind == "var" else _js_block(code, at - 1)
        empty = found and re.compile(r"\s*(?:[;,]|\n|$)").match(code, found.end())
        if not (empty and around[0] < start < around[1]):        # `let boot;`에 나중에 이 함수를 담았다
            others.append(around)
    for at in stored:
        others.append(max((around for around in others if around[0] < at < around[1]), default=whole))
    return tuple(others)


@lru_cache(maxsize=16)
def _js_fields(code: str) -> list[tuple[int, int, int]]:
    """(처음, 끝, 클래스 본문을 여는 자리): `class A { x = 식 }`의 식. `static`이 아니면 `A`를 만들 때 실행된다."""
    pairs, out = _js_pairs(code), []
    for body in set(_js_classes(code)) & set(pairs):
        at, first, close = body + 1, body + 1, pairs[body]
        while at < close:
            if code[at] == "=" and code[at + 1:at + 2] not in ("=", ">"):
                end = min(max(at + 1, _js_expression_end(code, at + 1, close)), close)
                if re.match(rf"\s*static\b\s*(?:[\w$#\[]|(?<={_JS_QUOTED}))", code[first:at]) is None:      # `static = 1`의 `static`은 이름이다
                    out.append((at, end, body))
                at = first = end
            else:
                if code[at] in ";}" or code[at] == "\n" and re.fullmatch(r"(?:\s*(?:static|accessor|readonly|public|private|protected)\b)*\s*", code[first:at]) is None:
                    first = at + 1
                at = pairs.get(at, at) + 1
                first = at if code[at - 1] == "}" else first
    return out


def _js_place(code: str, item: _JsFunction, name: str) -> tuple[int, frozenset[str], bool | None] | None:
    """점을 찍어 부르는 함수면 (담긴 클래스·객체를 여는 자리(없으면 -1), 담긴 곳의 이름들, 클래스면 `static`인지). `function boot() {…}`처럼 이름만으로 부르면 `None`."""
    body = _js_body(code, item.start)
    if body in _js_classes(code):
        own = re.search(rf"(?<![\w$.#])static\s+(?:(?:async|get|set|override|public|private|protected)\s+)*\*?\s*#?{_JS_NAME}\s*(?:<[^<>()]*>)?\s*$", _js_before(code, item.start, 400, body)) is not None
        return body, _js_classes(code)[body][0], own
    if body is not None:
        kept = re.search(rf"(?<![\w$.])({_JS_NAME})\s*(?::[^=;(){{}}]*)?=$", _js_before(code, _js_back(code, body), 200))
        kept = kept if _JS_VALUE_END.match(code, _js_pairs(code).get(body, len(code)) + 1) else None      # `{ go() {…} }.x`는 이 객체가 아니다
        return body, frozenset([kept.group(1)] if kept and _js_settled(code, kept.group(1)) else ()), None
    ahead = _js_before(code, item.start, 200)
    kept = re.search(rf"(?:(?<![\w$.])({_JS_NAME})(?:\s*\.\s*prototype)?|[\w$)\]])\s*\.\s*{re.escape(name)}\s*=\s*(?:async\s*)?(?:function\b[^(){{}};]*)?$", ahead)
    if kept is None:
        return None
    held = kept.group(1)
    return -1, frozenset([held] if held and (_js_settled(code, held) or not _js_declared(code, held)) else ()), None      # `exports.go = …`의 `exports`는 선언이 없다


@lru_cache(maxsize=16)
def _js_members(code: str) -> list[str] | None:
    """메서드의 이름들(정의한 만큼). 메서드를 이름으로 찾을 수 없으면 `None`이다: 이름을 읽을 수 없는 메서드(`"go"() {…}`, `[key]() {…}`)나 속성을 바꾸는 코드가 있을 때."""
    if re.search(r"(?<![\w$])(?:assign|definePropert(?:y|ies)|setPrototypeOf|Reflect|Proxy|__proto__|with)\b|(?<![\w$.])(?:this|super)\s*\[|\bprototype\s*(?:\[|=)|(?<![\w$.])delete\s[^;\n]*\bprototype\b|[\w$)\]]\s*\[[^\[\]]*\]\s*=(?![=>])", code):
        return None
    names = []
    for item in _js_functions(code):
        if item.arrow or _js_body(code, item.start) is None:
            continue
        end = _js_back(code, item.start)
        name = re.search(rf"(#?{_JS_NAME})\s*(?:<[^<>()]*>)?$", code[max(0, end - 200):end])
        if name is None or _JS_QUOTED in name.group() + code[end:item.start]:
            return None
        names.append(name.group(1))
    return names


@lru_cache(maxsize=1024)
def _js_only_member(code: str, name: str) -> bool:
    """점을 찍어 부르는 이름 `name`이 이 파일에서 한 번만 정의됐는지."""
    word = re.escape(name)
    members = _js_members(code)
    if members is None:
        return False
    return len(re.findall(rf"(?<![\w$]){word}\s*(?:=(?![=>])|:|[-+*/|&?]+=)", code)) + members.count(name) == 1


def _js_receives(code: str, at: int, name: str, place: tuple[int, frozenset[str], bool | None] | None) -> bool:
    """`at`의 `name`이 `place`에 담긴 함수를 가리키는지. 점 앞이 그 클래스·객체이거나
    그것을 `new`로 만들어 한 번만 담은 이름이어야 한다. 그 밖에는 어느 함수인지 모른다."""
    dot = _js_back(code, at)
    if code[dot - 1:dot] != ".":
        return place is None and not _js_shadowed(code, name, at)
    if place is None:
        return False
    body, names, own = place

    def made(start: int) -> int | None:
        """`start`의 식이 이 클래스를 만드는 `new 이름(…)`이면 그 끝."""
        found = _JS_NEW.match(code, start)
        if found is None or own or found.group(1) not in names or _js_shadowed(code, found.group(1), start):
            return None
        return pairs.get(found.end(), found.end() - 1) + 1 if code[found.end():found.end() + 1] == "(" else found.end()

    pairs, end = _js_pairs(code), _js_back(code, dot - 1 - (code[dot - 2:dot - 1] in ("?", "!")))
    if code[end - 1:end] == ")":                                 # `new A(…).go()`, `(new A()).go()`
        start = next((opened for opened, close in pairs.items() if close == end - 1), 0)
        before = _js_back(code, start)
        used = re.search(rf"(?<![\w$.])new\s+{_JS_NAME}\s*(?:<[^<>()]*>)?$", code[max(0, before - 200):before])
        if used is not None:
            return made(max(0, before - 200) + used.start()) == end
        inside = made(start + 1)
        return inside is not None and _js_back(code, end - 1) == _js_back(code, inside) and re.search(r"[\w$)\]]", code[before - 1:before]) is None
    found = re.search(rf"(?<![\w$#])({_JS_NAME})$", code[max(0, end - 100):end])
    if found is None or code[_js_back(code, end - len(found.group())) - 1:][:1] == ".":
        return False
    held = found.group(1)
    if held == "this":                                           # `this`를 정하는 가장 안쪽 함수가 같은 클래스·객체의 같은 쪽 메서드일 때만
        around = [item for item in _js_functions(code) if not item.arrow and item.start <= at <= item.end
                  and not _js_catches(code, item)]
        inner = max(around, key=lambda item: item.start, default=None)
        return inner is not None and body >= 0 and _js_body(code, inner.start) == body and _js_place(code, inner, "")[2] == own
    if _js_shadowed(code, held, at):
        return False
    if held in names:
        return own is not False                                  # `static`이 아니면 `A.go`에는 없다
    if not _js_settled(code, held):
        return False
    kept = re.compile(rf"(?:(?:const|let|var)\s+)?{re.escape(held)}\s*(?::[^=;(){{}}]*)?=(?![=>])").match(code, _js_stored(code, held)[0])
    last = made(kept.end()) if kept else None
    return last is not None and _JS_VALUE_END.match(code, last) is not None      # 식이 여기서 끝난다


@lru_cache(maxsize=16)
def _js_called(code: str, fake: frozenset[str]) -> frozenset[int]:
    """이 파일에서 불리는 함수의 자리. 불리는 코드에서 부르는 함수를 더 늘지 않을 때까지 넓힌다."""
    functions = _js_functions(code)
    starts, owners = {item.start for item in functions}, {item.start: _js_owner(code, item, fake) for item in functions}
    places = {item.start: _js_place(code, item, owners[item.start][0]) for item in functions if owners[item.start][0]}
    kinds = [(owners[start][0], place) for start, place in places.items()]
    calls: dict[int, list[list[int]]] = {}                       # 함수의 자리 → 부르는 자리마다, 그 자리를 품은 함수들
    for start, place in places.items():
        name, always = owners[start]
        if always or not name.startswith("new ") and kinds.count((name, place)) > 1:      # 같은 곳에 이름이 같은 것이 둘이면 어느 쪽을 부르는지 모른다
            continue
        if place is not None and not name.startswith("new ") and (
                not _js_only_member(code, name) or place[2] is None and "..." in code[place[0]:_js_pairs(code).get(place[0], 0)]):
            continue                                             # 어느 것을 부르는지 모른다. `{ go() {…}, ...다른것 }`도 같다
        if name.startswith("new "):
            for use in islice(re.finditer(rf"(?<![\w$.])new\s+({'|'.join(map(re.escape, name[4:].split('|')))})(?![\w$])(?!\s*[.\[])", code), 200):
                if not _js_in_template(code, use.start()) and not _js_shadowed(code, use.group(1), use.start()):
                    calls.setdefault(start, []).append(_js_holders(code, use.start()))
            continue
        hidden = _js_hidden(code, name, start) if place is None else ()
        for use in islice(re.finditer(rf"(?<![\w$]){re.escape(name)}\s*(?:(?:\?\.\s*)?(?:<[^<>()]*>\s*)?(\()|\.\s*(call|apply)\b|(?=[,)]))", code), 200):
            if _js_in_template(code, use.start()) or not _js_receives(code, use.start(), name, place):
                continue
            if place is not None and ("?." in use.group() or use.group(2)):      # `a.boot?.()`는 없으면 건너뛰고, `a.boot.call(b)`는 `this`를 바꾼다
                continue
            if any(first <= use.start() <= last for first, last in hidden):
                continue
            if use.start(1) not in starts if use.group(1) else use.group(2) or _js_passed(code, use.start(), fake):
                calls.setdefault(start, []).append(_js_holders(code, use.start()))
    called = {start for start, (_, always) in owners.items() if always}
    for body in {body for *_, body in _js_fields(code)}:         # `class A { x = 식 }`의 식은 `A`를 만드는 곳이 불릴 때 실행된다
        names, now = _js_classes(code)[body]
        called |= {body} if now else set()
        for use in islice(re.finditer(rf"(?<![\w$.])new\s+({'|'.join(map(re.escape, sorted(names)))})(?![\w$])(?!\s*[.\[])", code), 200 if names else 0):
            if not _js_in_template(code, use.start()) and not _js_shadowed(code, use.group(1), use.start()):
                calls.setdefault(body, []).append(_js_holders(code, use.start()))
    while True:
        more = {start for start, uses in calls.items() if start not in called and any(called.issuperset(around) for around in uses)}
        if not more:
            return frozenset(called)
        called |= more


def _js_in_template(code: str, at: int) -> bool:
    """`at`이 템플릿의 `${…}`(`_JS_HOLE`로 적은 것) 안인지. `logger?.info(`${…}`)`처럼 건너뛸 수 있어 실행된다고 보지 않는다."""
    return any(code[opened - 1:opened + 1] == _JS_HOLE for opened, _ in _js_around(code, at))


def _js_holders(code: str, at: int) -> list[int]:
    """`at`을 품은 함수들의 자리. 클래스의 필드 안이면 그 클래스 본문의 자리도 넣는다."""
    return [item.start for item in _js_functions(code) if item.start <= at <= item.end] + [body for first, last, body in _js_fields(code) if first <= at < last]


def _js_reached(code: str, at: int, fake: frozenset[str]) -> bool:
    """`at`을 품은 함수가 모두 이 파일에서 불리는지. 만들거나 내보내기만 한 함수 안의 코드는 실행된다고 볼 수 없다."""
    return _js_called(code, fake).issuperset(_js_holders(code, at))


def _js_passed(code: str, at: int, fake: frozenset[str]) -> bool:
    """`at`의 이름을 `promise.then(이름)`처럼 받은 함수를 부르는 곳에 넘기는지."""
    around = max(_js_around(code, at), default=None)
    return (around is not None and code[around[0]] == "(" and _js_runs(code, around[0], fake) and re.fullmatch(r"[\w$.\s]*", code[around[0] + 1:at]) is not None
            and all(item.start != around[0] for item in _js_functions(code)))


def _js_expression_end(code: str, start: int, most: int = 400) -> int:
    """`이름 => 식`의 식이 끝나는 자리. 너무 길면 파일 끝까지로 본다."""
    pairs, index, last = _js_pairs(code), start, ""
    for _ in range(most):
        char = code[index:index + 1]
        if char in ("", *",;)]}") or char == "\n" and last not in ("", *"=+-*/%?:&|<>!.") and re.match(r"\s*[\w$@]", code[index:index + 200]):
            return index
        last = last if char.isspace() else char
        index = pairs.get(index, index) + 1
    return len(code)


@lru_cache(maxsize=16)
def _js_pairs(code: str) -> dict[int, int]:
    """여는 괄호의 자리 → 닫는 괄호의 자리."""
    pairs: dict[int, int] = {}
    waiting: list[int] = []
    for index, char in enumerate(code):
        if char in "([{":
            waiting.append(index)
        elif char in ")]}" and waiting:
            pairs[waiting.pop()] = index
    return pairs


def _js_chain(code: str, start: int) -> tuple[list[tuple[int, str, tuple[int, int] | None]], int]:
    """이름 바로 뒤 `start`부터 이어지는 `.set(…).listen(…)`의 ([이름의 자리, 이름, 불렀으면 괄호 안의 처음과 끝], 끝난 자리).

    `["이름"]`으로 꺼낸 것은 이름이 `[`이다. `create<App>(…)`의 형식 인자는 건너뛴다."""
    pairs, steps = _js_pairs(code), []
    while len(steps) < 200:
        after = _JS_STEP.match(code, start)
        if after is None or after.group(2) and after.start(2) not in pairs:
            break
        start = after.end() if after.group(1) else pairs[after.start(2)] + 1
        if after.group(1):
            opened = _JS_CALL.match(code, start)
            close = pairs.get(opened.end() - 1) if opened else None
            steps.append((after.start(1), after.group(1), (opened.end(), close) if opened and close is not None else None))
            start = opened.end() - 1 if opened else start
        elif after.group(2) == "[":
            steps.append((after.start(2), "[", None))
    return steps, start


@lru_cache(maxsize=16)
def _js_declaration_commas(code: str) -> frozenset[int]:
    """`const a = 1, app = express(), b;`에서 변수를 나누는 쉼표의 자리."""
    pairs, out = _js_pairs(code), set()
    for match in _JS_DECLARE.finditer(code):
        index, last = match.end(), ""
        while index < len(code):
            char = code[index]
            if char in ";)]}" or char.isalpha() and _JS_DECLARE.match(code, index):
                break
            if char == "\n" and last not in ("", *",=+-*/%?:&|<>!(") and re.match(r"\s*[\w$@]", code[index:index + 200]):
                break                                            # 세미콜론 없이 끝난 줄
            if char == ",":
                out.add(index)
            if char in "([{":
                index = pairs.get(index, len(code))
                char = ")"
            last = last if char.isspace() else char
            index += 1
    return frozenset(out)


# ---- `stack` 밖의 모듈(`api_*`)이 같은 판독기를 쓰기 위한 공개 이름. 동작은 위와 같다. ----
js_around = _js_around
js_block = _js_block
js_code = _js_code
js_functions = _js_functions
js_catches = _js_catches
js_declaration_commas = _js_declaration_commas
js_pairs = _js_pairs
js_shadowed = _js_shadowed
js_stored = _js_stored
