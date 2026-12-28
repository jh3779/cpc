"""파일 도구(`poc_file_tools`)가 모델에 돌려주기 전에 비밀값을 가린다(#417 PoC, 팀 합의 ⬜).

mask_values(text, name) -> str      줄 수는 바뀌지 않는다(근거 줄 번호가 원본과 같아야 한다).

**값만 가리고 환경변수 이름은 남긴다**(#483). 이름까지 가리면 `env_names`를 찾지 못한다. 어림이며 **안전 경계가 아니다** — 이름 없이
적힌 값이나 처음 보는 모양은 놓칠 수 있다. 경계는 부르는 쪽의 「비밀값 없는 합성 사례」 확인이다(D-032).
"""
from __future__ import annotations

import re

from .secret_values import REDACTED, redact_secrets

__all__ = ["mask_values"]

_MAX_LINE = 1000                                                 # 이보다 긴 줄은 정규식이 느려진다
_BARE_LIST = (".py", ".rb")                                  # 괄호 없이 `"A", "B"`로 목록을 만들고 `#`로 주석을 다는 언어. 자바스크립트의 쉼표 뒤는 별도의 식이다
_CODE = (".py", ".js", ".mjs", ".cjs", ".jsx", ".ts", ".tsx", ".java", ".kt", ".kts", ".gradle", ".go", ".rb", ".php", ".rs")
_WORD = r"(?:pass(?:word|wd|phrase|code)|pwd|secret|token|credential|(?:api|access|private|signing|encryption)[_.-]?key|auth)"
_SECRET = re.compile(rf"(?i){_WORD}")
_KEY_BLOCK = re.compile(r"-----BEGIN ([A-Z ]*)PRIVATE KEY-----.*?(?:-----END \1PRIVATE KEY-----|\Z)", re.S)
_USERINFO = re.compile(r"(://[^/\s:@\"']*:)[^\s\"'<>]+(@)")
_SCHEME = re.compile(r"(?i)\b(bearer|basic)(\s+)[^\s\"'`]{6,}")
_DEFAULT = re.compile(rf"(?i)(\$\{{[^{{}}:]*{_WORD}[^{{}}:]*:[-=]?)[^{{}}]+(\}})")
_TAG = re.compile(rf"(?i)(<([\w.:-]*{_WORD}[\w.:-]*)>)[^<]+(<)")
_STRING = re.compile(r"\"(?:\\.|[^\"\\])*\"|'(?:\\.|[^'\\])*'|`(?:\\.|[^`\\])*`")
_PAIR = re.compile(rf"(?i)((?<![\w.-])[\w.-]*{_WORD}[\w.-]*[\"']?(?:\s*=\s*|:\s*)|(?<![\w-])--?[\w-]*{_WORD}[\w-]*\s+)([^\s\"'`,;)}}\]]+)")
_ASSIGN = re.compile(rf"(?i)^(\s*(?:-\s+)?(?:(?:export|ENV|ARG)\s+)?[\w.-]*{_WORD}[\w.-]*\s*[=:]\s*|\s*ENV\s+[\w.-]*{_WORD}[\w.-]*\s+)([^\s\"'`].*)$")
_PLAIN = re.compile(r"(?i)(?:true|false|null|none|[|>][+-]?|[\^~<>=v]*\d+(?:\.[\dx*]+)+[\w.-]*|\$\{[^{}:]+\}|\$\w+|<redacted>|\$\{[^{}]*<redacted>\})")
_NAME = re.compile(r"[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+")
_WORD_NAME = re.compile(r"[A-Z]{2,}")                            # `PORT`처럼 밑줄이 없는 이름
# 문자열 앞이 이렇게 끝나면 그 자리는 값이다: 비밀 이름에 대입, `set_password(…)`의 인자, 명령의 옵션
_VALUE = re.compile(rf"""(?ix)(?:
    (?<![\w.-]) (?![\w.-]*(?:env|name|var)\b) [\w.-]*{_WORD}[\w.-]* ["']?\]? \s* (?: (?::\s*[\w.|\[\] ]+)? = | : ) \s*
  | (?<![a-z0-9]) (?:set|reset|change|update|with|hash) (?!\w*(?:env|name|var)\s*\() \w*{_WORD}\w* \s*\(\s* (?:[\w.]+\s*,\s*)*
  | (?:\bENV\s+[\w.-]*|--?[\w-]*) {_WORD}[\w-]* \s+ )$""")
_FALLBACK = re.compile(r"(?:\|\||\?\?|\bor)\s*$")              # `조회 or "값"`. 조회의 첫 인자 안이면 값이 아니라 이름을 고르는 것이다
_LOOKUP = re.compile(r"(?:getenv|getProperty|getOrDefault|\benv(?:iron)?(?:\.get)?)\s*$")
# 결과에 이름이 그대로 남는 가공. 그 밖의 것은 가리는 쪽으로 둔다: `"_".join(…)`의 문자열은 구분자이고, `.map(…)`은 다른 이름을 만든다
_SAME = (r"(?:[lr]?strip|upper|lower|casefold|title|capitalize|swapcase|[lr]just|center|zfill|expandtabs|translate|format(?:_map)?|remove(?:prefix|suffix)"
         r"|trim(?:Start|End|Left|Right)?|to(?:Locale)?(?:Upper|Lower)Case|toString|toWellFormed|valueOf|normalize|concat|pad(?:Start|End)|slice"
         r"|substr(?:ing)?|repeat|replace(?:All)?|r?split|splitlines|r?partition|at)\b")
_STEP = rf"(?:\.\s*{_SAME}\s*\([^()]{{0,80}}\)|\[[^\[\]]{{0,20}}\])"
_OTHER = re.compile(rf"(?:\s*\.\s*{_SAME})*\s*\.\s*(?!{_SAME})\w")       # 괄호와 대괄호를 지운 뒤, 문자열에 이어 부른 것 가운데 그 밖의 것
_CHECKED = re.compile(rf"(?:\s*(?:\)|{_STEP}))*"
                      r"\s*(?:not\s+)?in\s+(?:os\s*\.\s*environ|environ|process\s*\.\s*env)\b"
                      r"(?!\s*(?:\[|\.(?!\s*(?:keys\b|copy\s*\(\s*\)(?!\s*(?:\[|\.(?!\s*keys\b)))))))")   # `"AUTH_TOKEN" in os.environ`. `os.environ.values()`·`os.environ["X"]`는 이름이 아니라 값이다
_CALLED = re.compile(r"(?<!\bor)(?<!\band)(?<!\bif)(?<!\belse)(?<!\bnot)(?<!\bin)(?<!\bstr)(?<!\bString)(?<!\bString\.valueOf)(?<=[\w)\]])\s*$")      # 묶음이 아니라 호출. `str("값")`은 값 그대로라 묶음과 같다
_GROUP = re.compile(r"(?<![\w.)\]])(?:(?:str|String(?:\.valueOf)?)\s*)?\(\s*$")       # 묶음이나 `str(`을 여는 괄호 하나
_INNER = re.compile(r"\([^()]*\)|\[[^\[\]]*\]")
_CHOICE = re.compile(r"\b(?:if|else|in|is|and)\b|&&|[=!]=|[<>:]|(?<!\?)\?(?![.?])")
_ONE_TARGET = re.compile(r"\s*(?:(?:export|const|let|var|final)\s+)*[\w.]+\s*(?::[^=]*)?=\s*")
_SECRET_CALL = re.compile(rf"(?i){_WORD}\w*\s*\(\s*$")
# 문자열 앞이 이렇게 끝나면 그 문자열은 값이 아니라 이름이나 모듈이다
_NAMED = re.compile(r"(?:getenv|environ|environ\.get|\benv|env\.get|getProperty|require|import|\bfrom)\s*[(\[]?\s*$")
_KEY = re.compile(r"\s*\]?\s*:(?!:)")
_PARENT = re.compile(r"(?i)^(\s*)(?:-\s+)?[\"']?[\w.-]*(?:pass(?:word|wd|phrase)|pwd|secret|token|credential|key)[\w.-]*[\"']?\s*:\s*[|>]?[+-]?\s*$")
_NAME_ROW = re.compile(rf"(?i)^\s*(?:-\s+)?[\"']?name[\"']?\s*[:=]\s*[\"']?[\w.-]*{_WORD}|<name>[^<]*{_WORD}")
_VALUE_ROW = re.compile(r"(?i)^(\s*(?:-\s+)?[\"']?value[\"']?\s*[:=]\s*)\S.*$")
_VALUE_TAG = re.compile(r"(?i)(<value>)[^<]+")
_CHILD = re.compile(r"^(\s*(?:-\s+)?[\"']?[\w.-]+[\"']?\s*:\s+)\S.*$")


def mask_values(text: str, name: str) -> str:
    text = _KEY_BLOCK.sub(lambda match: REDACTED + "\n" * match.group().count("\n"), text)
    code, bare = name.lower().endswith(_CODE), name.lower().endswith(_BARE_LIST)
    out: list[str] = []
    named, block, quote = False, None, ""                        # 앞줄이 비밀 이름인지, 값이 들어 있는 블록의 들여쓰기, 닫히지 않은 따옴표
    for line in text.split("\n"):
        if len(line) > _MAX_LINE and (quote or _SECRET.search(line) or "://" in line):      # 압축된 줄은 통째로 가린다
            mark = quote or "`"
            quote = mark if (line.count(mark) % 2 == 1) != bool(quote) and code else ""
            out.append(REDACTED)
            continue
        line = redact_secrets(line)[0]
        if quote:                                                # 여러 줄 문자열의 안쪽
            _, mark, rest = line.partition(quote)
            out.append(REDACTED + mark + _line(rest, code, bare) if mark else REDACTED)
            quote = "" if mark else quote
            continue
        indent = len(line) - len(line.lstrip())
        if block is not None and line.strip() and indent <= block:
            block = None
        if block is not None and line.strip():
            child = _CHILD.match(line)
            line = child.group(1) + REDACTED if child else line[:indent] + REDACTED
        if named:
            line = _VALUE_TAG.sub(rf"\1{REDACTED}", _VALUE_ROW.sub(rf"\1{REDACTED}", line))
        named = _NAME_ROW.search(line) is not None or named and not line.strip()
        if block is None and not code and _PARENT.match(line):
            block = indent
        masked = _line(line, code, bare)
        if code and _SECRET.search(line):
            quote = next((mark for mark in ('"""', "'''", "`") if line.count(mark) % 2), "")
            if quote:
                masked = line[:line.rfind(quote) + len(quote)] + REDACTED
        out.append(masked)
    return "\n".join(out)


def _checked(before: str, after: str) -> bool:
    """문자열이 `in os.environ`으로 확인하는 이름인지. 문자열 뒤에서 닫힌 괄호가 묶음일 때만이다.

    `derive(password="값") in os.environ`은 함수가 돌려준 이름을 확인하는 것이라 안쪽 문자열은 이름이 아니다.
    `getenv("TOKEN_NAME", "AUTH_TOKEN") in os.environ`의 기본값은 조회가 그대로 돌려주므로 이름이다."""
    ends = [0]
    for end in _closings(after):
        if not _selected(after[ends[-1]:end]):
            break
        ends.append(end)
    # 묶음 안에서 가공했으면(`("이름" + x) in …`) 묶음을 닫은 뒤를 본다
    return any(_CHECKED.match(after, end) is not None and _grouped(before, closed + _extra(after, end)) for closed, end in enumerate(ends))


def _selected(part: str) -> bool:
    """묶음 안에서 문자열 뒤의 `part`까지 지나도 그 문자열이 묶음의 값이 될 수 있는지. 조건으로만 쓰였거나(`… if "값" == x else …`)
    다른 문자열을 만드는 데 쓰였으면(`"값".join(…)`) 거짓이다."""
    while part != (part := _INNER.sub("", part)):
        pass
    if _OTHER.match(part):
        return False
    first = _CHOICE.search(part)
    return first is None or first.group() in ("if", ":")


def _extra(after: str, end: int) -> int:
    """`end`부터 `in os.environ`까지 더 닫힌 괄호 수. `.strip()`의 괄호는 빼고 센다."""
    checked = _CHECKED.match(after, end).group()
    return checked.count(")") - checked.count("(")


def _grouped(before: str, left: int) -> bool:
    """문자열을 품은 괄호 `left`개가 모두 묶음이나 환경변수 조회인지. 다른 함수의 호출이면 거짓이다."""
    depth = 0
    for at in range(len(before) - 1, -1, -1):
        if not left:
            break
        if before[at] in ")]}":
            depth += 1
        elif before[at] in "([{" and depth:
            depth -= 1
        elif before[at] in "([{":
            ahead = before[max(0, at - 40):at]
            if _CALLED.search(ahead) and not _LOOKUP.search(ahead):
                return False
            left -= 1
    return not left


def _closings(after: str) -> list[int]:
    """문자열을 품은 묶음 가운데 쉼표로 항목을 나열하지 않은 것이 닫힌 뒤의 자리들. `(("이름"),)`도 `("값".strip())`도 하나다."""
    depth, ends = 0, []
    for at, char in enumerate(after[:200]):
        if char in "([{":
            depth += 1
        elif char in ")]}" and depth:
            depth -= 1
        elif char == ")":
            ends.append(at + 1)
        elif char in ",;]}" and not depth:
            break
    return ends


def _listed(before: str, rest: str, raw: str) -> bool:
    """`SECRET_KEYS = "A_TOKEN", "B_TOKEN"`처럼 이름 하나에 문자열을 괄호 없이 나열했는지. `rest`는 문자열을 지운 뒷부분, `raw`는 그 원문이다."""
    if not _ONE_TARGET.fullmatch(before):
        return False
    depth = 0
    for at, char in enumerate(rest[:200]):
        if char in "([{":
            depth += 1
        elif char in ")]}":
            depth -= 1
        elif depth <= 0 and char == ";":
            return False
        elif depth <= 0 and char == ",":
            return re.match(r"[\s(]*[\"']", raw[at + 1:at + 40]) is not None
    return False


def _ternary(before: str) -> bool:
    """맨 뒤의 `:`가 `조건 ? customToken : "이름"`의 것인지. 그러면 값을 지정하는 `:`가 아니다. 중첩된 조건식은 `?`와 `:`의 짝을 맞춘다."""
    depth, pairs, at = 0, 0, len(before.rstrip()) - 1
    if at < 0 or before[at] != ":":
        return False
    while (at := at - 1) >= 0:
        char = before[at]
        if char in ")]}":
            depth += 1
        elif char in "([{":
            if not depth:
                return False
            depth -= 1
        elif depth:
            continue
        elif char == ":":
            pairs += 1
        elif char == "?" and before[at - 1:at] == "?":           # `??`
            at -= 1
        elif char == "?" and not re.match(r"\?\.(?!\d)", before[at:at + 3]):      # `config?.token`의 `?`는 조건식이 아니다
            if not pairs:
                return True
            pairs -= 1
    return False


def _lookup(before: str) -> str | None:
    """이 자리를 품은 환경변수 조회에서 `name`(첫 인자나 대괄호 안)인지 `default`(그 뒤의 인자)인지. 조회 안이 아니면 None.
    첫 인자라도 다른 함수의 인자나 객체 안이면 `inside`다.

    `getenv((name or "AUTH_TOKEN"), other or "값")`처럼 괄호가 겹쳐도 바깥쪽으로 나가며 찾는다.
    `getenv(default="값", key="AUTH_TOKEN")`처럼 인자 이름을 붙였으면 순서가 아니라 그 이름을 따른다.
    기본값은 그 자리에 바로 적힌 것만이다. `getenv("A_TOKEN", get_secret("B_TOKEN"))`의 안쪽 문자열은 다른 함수의 인자라 None이다."""
    depth, comma, inner, braces = 0, None, False, False          # comma: 이 자리와 같은 깊이의 가장 가까운 쉼표
    for at in range(len(before) - 1, -1, -1):
        char = before[at]
        if char in ")]}":
            depth += 1
        elif char in "([{" and depth:
            depth -= 1
        elif char in "([{":
            if char != "{" and _LOOKUP.search(before[max(0, at - 40):at]):
                given = re.match(r"\s*(key|default)\s*=(?!=)", before[at + 1 if comma is None else comma + 1:])
                if given.group(1) == "key" if given else comma is None:
                    return "inside" if inner or braces else "name"
                return None if inner else "default"
            braces = braces or char == "{"
            inner, comma = inner or _CALLED.search(before[max(0, at - 40):at]) is not None, None
        elif char == "," and not depth and comma is None:
            comma = at
    return None


def _line(line: str, code: bool, bare: bool) -> str:
    line = _SCHEME.sub(rf"\1\2{REDACTED}", _USERINFO.sub(rf"\1{REDACTED}\2", line))
    if not _SECRET.search(line):
        return line
    line = _TAG.sub(rf"\1{REDACTED}\3", _DEFAULT.sub(rf"\1{REDACTED}\2", line))

    blank = _STRING.sub(lambda match: "x" * len(match.group()), line)        # 문자열 속 괄호와 쉼표는 세지 않는다

    def string(match: re.Match[str]) -> str:
        inside, before, after = match.group()[1:-1], line[:match.start()], line[match.end():]
        near = before[-200:]
        name = _NAME.fullmatch(inside) or _WORD_NAME.fullmatch(inside) and not _SECRET_CALL.search(near)
        shape, rest = blank[:match.start()][-200:], blank[match.end():]
        if bare and "#" not in blank[:match.start()]:
            rest = rest.partition("#")[0]                        # 주석 속 쉼표와 괄호는 세지 않는다
        lookup = _lookup(shape)
        end = len(shape)                                         # `password=("값")`은 괄호를 벗기고도 본다. `(("이름"),)`의 바깥 괄호는 남긴다
        for _ in _closings(rest):
            if not (group := _GROUP.search(shape[:end])):
                break
            end = group.start()
        given = ((_VALUE.search(near) or _VALUE.search(near[:end])) and not (lookup == "name" and _ternary(shape[:end]))
                 and not (bare and match.start() <= 200 and _listed(shape[:end], rest, after)))
        value = not _checked(shape, rest) and (given or lookup == "default" or lookup is None and _FALLBACK.search(near[:end]))
        keep = (not inside or _PLAIN.fullmatch(inside) or name and not value or _KEY.match(after)
                or _NAMED.search(before) or re.fullmatch(r"\.{0,2}/[\w/.:-]{0,60}", inside) and before.rstrip().endswith("("))
        return match.group() if keep else match.group()[0] + REDACTED + match.group()[-1]

    line = _STRING.sub(string, line)
    if code:
        return line
    whole = _ASSIGN.match(line)
    if whole and _PLAIN.fullmatch(whole.group(2).strip()):
        return line
    if whole and "=" not in whole.group(2):
        return whole.group(1) + REDACTED                         # `password: 띄어 쓴 값`도 끝까지 가린다
    return _PAIR.sub(lambda match: match.group() if _PLAIN.fullmatch(match.group(2)) else match.group(1) + REDACTED, line)
