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
# 문자열 앞이 이렇게 끝나면 그 자리는 값이다: 비밀 이름에 대입, 환경변수 조회의 기본값, `set_password(…)`의 인자, 명령의 옵션
_VALUE = re.compile(rf"""(?ix)(?:
    (?<![\w.-]) (?![\w.-]*(?:env|name|var)\b) [\w.-]*{_WORD}[\w.-]* ["']?\]? \s* (?: (?::\s*[\w.|\[\] ]+)? = | : ) \s*
  | (?:getenv|environ\.get|env\.get|getProperty|getOrDefault) \s*\( (?:[^()\[\],]|\([^()]*\)|\[[^\[\]]*\])+ ,\s*
  | (?:\|\||\?\?|\bor) \s*
  | (?<![a-z0-9]) (?:set|reset|change|update|with|hash) \w*{_WORD}\w* \s*\(\s* (?:[\w.]+\s*,\s*)*
  | (?:\bENV\s+[\w.-]*|--?[\w-]*) {_WORD}[\w-]* \s+ )$""")
# 환경변수 조회의 첫 인자 안. `getenv(name or "AUTH_TOKEN")`의 문자열은 값이 아니라 이름이다
_LOOKUP = re.compile(r"(?:getenv|getProperty|\benv(?:iron)?(?:\.get)?)\s*[(\[](?:[^()\[\],]|\([^()]*\)|\[[^\[\]]*\])*$")
_CHECKED = re.compile(r"\s*(?:not\s+)?in\s+(?:os\s*\.\s*environ|environ|process\s*\.\s*env)\b")      # `"AUTH_TOKEN" in os.environ`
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
    code = name.lower().endswith(_CODE)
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
            out.append(REDACTED + mark + _line(rest, code) if mark else REDACTED)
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
        masked = _line(line, code)
        if code and _SECRET.search(line):
            quote = next((mark for mark in ('"""', "'''", "`") if line.count(mark) % 2), "")
            if quote:
                masked = line[:line.rfind(quote) + len(quote)] + REDACTED
        out.append(masked)
    return "\n".join(out)


def _line(line: str, code: bool) -> str:
    line = _SCHEME.sub(rf"\1\2{REDACTED}", _USERINFO.sub(rf"\1{REDACTED}\2", line))
    if not _SECRET.search(line):
        return line
    line = _TAG.sub(rf"\1{REDACTED}\3", _DEFAULT.sub(rf"\1{REDACTED}\2", line))

    def string(match: re.Match[str]) -> str:
        inside, before, after = match.group()[1:-1], line[:match.start()], line[match.end():]
        near = before[-200:]
        name = _NAME.fullmatch(inside) or _WORD_NAME.fullmatch(inside) and not _SECRET_CALL.search(near)
        keep = (not inside or _PLAIN.fullmatch(inside) or name and (_LOOKUP.search(near) or _CHECKED.match(after) or not _VALUE.search(near)) or _KEY.match(after)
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
