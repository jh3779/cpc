"""모델이 DB를 확정하며 댄 줄이 **그 DB의 연결 코드나 접속 설정**인지 본다(#417 PoC, 팀 합의 ⬜).

connects(engine, path, text, lines, *, alone=False) -> bool

- `text`는 파일 전체, `lines`는 근거로 댄 줄 번호다. 드라이버를 부르는 이름과 줄을 감싼 호출은 파일 전체에서 찾고, 판정은 댄 줄에서 시작하는 것만 한다.
- **연결에 쓰인 자리만 인정한다.** DB 이름이나 주소가 줄에 있는 것만으로는 부족하다.
  - 드라이버에서 가져온 이름으로 연결을 만드는 호출
  - 값 전체가 접속 주소(`postgres://…`·`jdbc:mysql:…`)이고, 변수·설정에 넣거나 연결 함수·환경변수 기본값의 인수로 쓴 것
  - DB 이름이 든 접속 설정(`REDIS_URL`·`spring.data.mongodb.uri`)에 값을 넣거나 환경변수에서 읽는 것
  - 연결 도구에 적은 DB 종류(`provider = "postgresql"`)
- 그래서 불러오기 줄, 의존성 선언 파일, 컨테이너 이미지, 주석, 로그·오류 문구, 시험·빌드 폴더, 다른 DB의 연결은 인정하지 않는다. 주석 규칙을 모르는 파일도 인정하지 않는다.
- **설정 파일은 한 줄이 「이름 하나와 값 하나」로 끝까지 읽힐 때만 본다.** 여러 값을 한 줄에 쓴 JSON, 값 안에 적힌 설정 모양(`tip: value=postgres://…`),
  여러 줄 글 안의 줄은 인정하지 않는다. 이름이 무엇이든 값 전체가 접속 주소이면 접속 설정으로 본다.
  XML·JSON·TOML·INI는 표준 파서로도 읽어 **그 이름과 값이 실제 항목일 때만** 인정하고, 해석되지 않는 파일은 인정하지 않는다. 같은 이름과 값이 예시와 실제 설정에 함께 있으면 댄 줄이 어느 쪽인지 가린다. YAML은 들여쓰기로 묶음을 따라간다.
- 안내용 이름(`help`·`label`·`placeholder`)에 넣은 값, `example`·`help` 아래에 적은 설정, 접속 설정 이름에 넣은 문장(공백이 든 글)은 인정하지 않는다.
  **값을 받는 이름은 줄의 글자 배치가 아니라 구조로 찾는다.** `name="url" value="…"`처럼 이름과 값을 나란히 적으면 `url`이 그 이름이다.
- 주소에 공백이나 따옴표가 있으면 값을 끼워 넣는 자리(Python `f"{…}"`, JavaScript `` `${…}` ``) 안일 때만 받는다.
- DB 이름이 없는 연결(`create_engine(url)`·`spring.datasource.url=${DB_URL}`)은 저장소가 선언한 SQL DB가 그 하나뿐이고(`alone`),
  **주석을 뺀 그 파일 어디에도 다른 SQL DB의 이름이 없을 때만** 인정한다. 호출의 첫 줄만 대도 다음 줄의 주소를 놓치지 않는다.
- 글자 모양으로 보는 어림이다. 그 줄이 실제로 실행되는지는 보지 않고, 직접 만든 연결 함수나 표에 없는 드라이버의 호출은 놓칠 수 있다.
  놓치면 확정이 후보로 내려갈 뿐이다.
"""
from __future__ import annotations

import configparser
import io
import json
import re
import secrets
import tokenize
import tomllib
from bisect import bisect_right
from collections.abc import Collection, Iterator, Mapping
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Any, NamedTuple
from xml.parsers import expat

from .analyzer_rules import JAVA_DEP_FILES
from .poc_fields import SKIPPED_DIRS


class _Engine(NamedTuple):
    names: str                                                   # 주소·설정에 적는 이름(정규식)
    modules: frozenset[str] = frozenset()                        # 불러오는 드라이버의 최상위 이름
    calls: str = r"(?!)"                                         # 불러오기와 상관없이 이름만으로 그 DB인 호출(Java)


_ENGINES = {
    "postgres": _Engine(r"postgres(?:ql)?|(?<![A-Za-z])pg", frozenset({"psycopg", "psycopg2", "psycopg_pool", "asyncpg", "aiopg", "pg", "pg-pool", "pg-promise", "postgres"})),
    "mysql": _Engine(r"mysql|mariadb", frozenset({"pymysql", "MySQLdb", "aiomysql", "mysql", "mysql2", "mariadb"})),
    "mongodb": _Engine(r"mongo(?:db|ose)?", frozenset({"pymongo", "motor", "mongodb", "mongoose"}), r"\bMongoClients\s{0,9}\.\s{0,9}create\s{0,9}\("),
    "redis": _Engine(r"rediss?", frozenset({"redis", "aioredis", "ioredis"}), r"\b(?:Jedis(?:Pool|Pooled|Cluster)?|RedisStandaloneConfiguration|RedisClient\s{0,9}\.\s{0,9}create)\s{0,9}\("),
    "sqlite": _Engine(r"sqlite3?", frozenset({"sqlite3", "aiosqlite", "better-sqlite3"})),
    "h2": _Engine(r"(?<![A-Za-z\d])h2"),
    "oracle": _Engine(r"oracle", frozenset({"oracledb", "cx_Oracle"})),
    "sqlserver": _Engine(r"sqlserver|mssql", frozenset({"pymssql", "mssql"})),
}
SQL_ENGINES = frozenset({"postgres", "mysql", "sqlite", "h2", "oracle", "sqlserver"})
_PLACE = r"(?:url|uri|dsn|host(?!_auth)|hostname|addr|address|endpoint|connection_?string)(?![A-Za-z])"
_KIND = r"(?:adapter|provider|dialect|client|type|engine|driver|connection)"
_UNNAMED = rf"(?:datasource|database|(?<![A-Za-z])db)[\w.-]{{0,40}}?{_PLACE}"                # DB 이름이 없는 SQL 접속 설정
_UNNAMED_CALL = re.compile(r"\b(?:create_(?:async_)?engine|DriverManager\s{0,9}\.\s{0,9}getConnection|new\s{1,9}Sequelize)\s{0,9}\(")
_MAKERS = frozenset({
    "connect", "create_pool", "createPool", "createPoolCluster", "create_connection", "createConnection", "createClient", "createCluster", "from_url",
    "Pool", "Client", "Connection", "ConnectionPool", "AsyncConnectionPool", "Redis", "StrictRedis", "RedisCluster", "Cluster",
    "MongoClient", "AsyncMongoClient", "AsyncIOMotorClient", "Database"})
# 접속 주소를 인수로 받는 호출: 연결을 만드는 것, `setJdbcUrl(…)`처럼 주소를 넣는 것, 기본값을 받는 환경변수 읽기
_TAKES_ADDRESS = re.compile(rf"(?:{'|'.join(sorted(_MAKERS))}|create_(?:async_)?engine|getConnection|Sequelize|Open|Field|(?:set\w*|make_?|jdbc)?(?:url|uri|dsn))", re.IGNORECASE)
_READS_SETTING = re.compile(r"(?:getenv|get_?env|lookup_?env|environ\.get|env\.get|config\.get|get_?property|env|var|Value)", re.IGNORECASE)
_SAYS = re.compile(r"(?:^|\.)(?:print\w*|\w*log(?:ger|ging)?|console|debug|info|warn(?:ing)?|error|critical|fatal|exception|trace|f?printf|sprintf|puts|echo|write(?:ln)?"
                   r"|panic|abort|exit|assert\w*|expect|\w+(?:Error|Exception))(?=\.|$)", re.IGNORECASE)          # 안내·오류 문구를 받는 호출

_LABELS = frozenset({"help", "desc", "description", "example", "examples", "sample", "placeholder", "title", "label", "text", "tip", "tips", "hint", "note", "notes", "usage",
                     "message", "messages", "msg", "error", "errors", "doc", "docs", "comment"})                 # 안내용 이름의 마지막 낱말
_SHOWN = frozenset({"help", "description", "example", "examples", "sample", "placeholder", "tip", "tips", "hint", "usage"})     # 그 아래에 적은 설정까지 예시인 이름
_VALUE_OF = frozenset({"value", "default", "defaultvalue", "content"})   # 나란히 적은 `name`·`key`가 진짜 이름인 자리
_NAMED = re.compile(r"(?<![\w$-])([\w$-]{1,200})['\"`]?\]?[?!]?\s{0,9}:?[:=](?![=>:])")                      # 값을 받는 이름
_CONTROL = re.compile(r"\s{0,99}(?:if|elif|else|case|default|while|for|with|try|except|finally)\b[^:\n]{0,200}:(?=\s)")
_NEXT_ATTRIBUTE = re.compile(r"(?:[\"'`}]|<[A-Za-z][\w.:-]{0,99})\s{1,99}(?=[\w:-]{1,99}=(?:[\"'`{]|$))")          # JSX는 속성을 공백으로 가른다
_SIBLING_NAME = re.compile(r"(?<![\w$-])['\"]?(?:name|key)['\"]?\s{0,9}[:=]\s{0,9}['\"`]([^'\"`\n]{1,200})['\"`]")

_CALL = re.compile(r"(?<![\w$.])([A-Za-z_$][\w$]*)((?:\s{0,9}\.\s{0,9}[\w$]+){0,9})\s{0,9}\(")
_PLAIN = r"[^\s\"'`]*"                                             # 주소의 나머지
_INSERTED = r"(?:[^{}\n]|\{[^{}\n]*\})*\}"                          # 끼워 넣은 값. 안에는 따옴표와 공백이 올 수 있다(`{os.getenv('DB_HOST')}`)
_IN_F_STRING = rf"(?:[^\s\"'`{{]|\{{(?!\{{){_INSERTED})*"
_IN_TEMPLATE = rf"(?:[^\s\"'`$\\]|\\\S|\$(?!\{{)|\$\{{{_INSERTED})*"
_PREFIX = re.compile(r"(?<![\w$])[A-Za-z]{1,2}$")                      # `f"…"`의 `f`
_IMPORT_LINE = re.compile(r"^[ \t]*(?:import|from)\b[^\n]*", re.MULTILINE)
_PY_IMPORT = re.compile(r"^[ \t]*import[ \t]+([^\n]+)", re.MULTILINE)
_PY_FROM = re.compile(r"^[ \t]*from[ \t]+([\w.]+)[ \t]+import[ \t]+(\([^)]{0,2000}\)|[^\n]+)", re.MULTILINE)
_JS_REQUIRE = re.compile(r"(\{[^{}]{0,2000}\}|(?<![\w$])[A-Za-z_$][\w$]*)\s{0,9}=\s{0,9}require\s{0,9}\(\s{0,9}['\"]([^'\"\n]+)['\"]")
_JS_IMPORT = re.compile(r"^[ \t]*import\s([^'\";]{1,500}?)\sfrom\s{0,9}['\"]([^'\"\n]+)['\"]", re.MULTILINE)

_QUOTED = r'"(?:\\.|[^"\\\n])*"|\'(?:\\.|[^\'\\\n])*\''
_TRIPLE = r'"""(?:.*?"""|.*)|\'\'\'(?:.*?\'\'\'|.*)'
_PY_TOKEN = re.compile(rf"(?P<drop>{_TRIPLE}|#[^\n]*)|{_QUOTED}", re.DOTALL)              # 세 따옴표 글은 설명문이 많아 함께 지운다
_PY_COMMENT = re.compile(rf"(?P<drop>#[^\n]*)|{_TRIPLE}|{_QUOTED}", re.DOTALL)            # 다른 DB의 이름을 찾을 때는 세 따옴표 글도 본다
_TOML_LONG = r'"""(?:[^"\\]|\\.?|"{1,2}(?!"))*(?:"{3,5}|\Z)' r"|'''(?:[^']|'{1,2}(?!'))*(?:'{3,5}|\Z)"          # 끝의 따옴표 두 개까지는 글에 든 것이다
_TOML_TOKEN = re.compile(rf"(?P<drop>#[^\n]*)|(?P<long>{_TOML_LONG})|\"(?:\\.|[^\"\\\n])*\"|'[^'\n]*'", re.DOTALL)       # 작은따옴표 글에서는 `\`가 보통 글자다
_C_TOKEN = re.compile(rf"(?P<drop>//[^\n]*|/\*(?:.*?\*/|.*))|{_QUOTED}|`(?:\\.|[^`\\])*`", re.DOTALL)
_XML_TOKEN = re.compile(r"(?P<drop><!--(?:.*?-->|.*))", re.DOTALL)
_HASH_TOKEN = re.compile(r"(?P<drop>(?<!\S)#[^\n]*)")
_LINE_TOKEN = re.compile(r"(?P<drop>^[ \t]*[#!;][^\n]*)", re.MULTILINE)
_JS = (".js", ".mjs", ".cjs", ".jsx", ".ts", ".mts", ".cts", ".tsx")
_SOURCE = {".py": _PY_TOKEN, **dict.fromkeys((*_JS, ".java", ".kt", ".kts", ".go", ".rs", ".cs", ".scala", ".groovy", ".prisma"), _C_TOKEN)}
_CONFIG = {".properties": _LINE_TOKEN, ".ini": _LINE_TOKEN, ".cfg": _LINE_TOKEN, ".xml": _XML_TOKEN, ".json": None,
           ".yml": _HASH_TOKEN, ".yaml": _HASH_TOKEN, ".toml": _TOML_TOKEN}
_KEY = r"(?!jdbc:)(?P<quote>['\"]?)(?P<key>[\w.-]{1,200})(?P=quote)"                          # `jdbc:…`만 적은 줄은 이름이 아니라 주소다
_COLON_OR_EQUALS = re.compile(rf"{_KEY}\s{{0,9}}[:=](?P<value>.*)")
_YAML, _INI = (".yml", ".yaml"), (".ini", ".cfg")
_PAIR = {                                                        # YAML 말고는 파일마다 한 줄에 이름과 값을 적는 모양. 줄 전체가 맞아야 한다
    ".json": re.compile(r'"(?P<key>[\w.-]{1,200})"\s{0,9}:\s{0,9}(?P<value>"(?:[^"\\]|\\.)*"),?'),
    ".properties": re.compile(rf"{_KEY}(?:\s{{0,9}}[:=]|\s)(?P<value>.*)"),
    ".ini": _COLON_OR_EQUALS, ".cfg": _COLON_OR_EQUALS,
    ".toml": re.compile(rf"{_KEY}\s{{0,9}}=(?P<value>.*)"),
}
_YAML_ITEM = re.compile(r"-\s{1,9}(?P<quote>['\"]?)(?P<key>[\w.-]{1,200})=(?P<value>[^'\"]*)(?P=quote)")   # compose의 `- REDIS_URL=…`
_DOCKER_PAIR = re.compile(rf"(?:ENV|ARG)\s{{1,9}}{_KEY}(?:=|\s)(?P<value>.*)", re.IGNORECASE)
_XML_TAG = re.compile(r"<[^\s/>]{1,200}")
_XML_ATTRIBUTE = re.compile(r"\s{0,99}(?P<key>[\w:.-]{1,200})\s{0,9}=\s{0,9}(?P<value>\"[^\"<]*\"|'[^'<]*')")
_WHOLE_QUOTED = re.compile(r"(['\"])((?:(?!\1)[^\\]|\\.)*)\1,?")
_YAML_BLOCK = re.compile(r"(?:[!&]\S{1,200}\s{1,9}){0,2}[|>][-+\d]{0,2}")
_YAML_DASHES = re.compile(r" *(?:- +)*")
_YAML_KEY = re.compile(r"(?P<quote>['\"]?)(?P<key>[\w.-]{1,200})(?P=quote)\s{0,9}:(?=\s|$)")
_YAML_DOCUMENT = re.compile(r"(?:---|\.\.\.)(?:\s|$)")
_YAML_COMMENT = re.compile(r"(?:^|\s)#")
_REST_OF_QUOTED = {'"': re.compile(r'(?:[^"\\]|\\.)*"'), "'": re.compile(r"(?:[^']|'')*'(?!')")}
_JSON_COMMA = re.compile(r'("(?:\\.|[^"\\])*")|,(?=\s{0,999}[}\]])')      # 설정 파일의 JSON은 주석과 마지막 쉼표를 허용하기도 한다
_DOCKER_SHELL = re.compile(r"(?:RUN|COPY|ADD)\s", re.IGNORECASE)
_HEREDOC = re.compile(r"\"(?:\\.|[^\"\\])*\"|'[^']*'|(?<!\S)\d?<<-?(['\"]?)(?P<ending>\w{1,99})\1(?!\S)")
_MANIFESTS = frozenset({"package.json", "package-lock.json", "pyproject.toml", "pipfile", "setup.py", "setup.cfg", *(name.lower() for name in JAVA_DEP_FILES)})
Binding = tuple[str, str | None]                                 # (이 파일에서 쓰는 이름, 드라이버 안의 이름. 드라이버 자체면 None)


def connects(engine: str, path: str, text: str, lines: Collection[int], *, alone: bool = False) -> bool:
    place = PurePosixPath(path)
    name, suffix = place.name.lower(), place.suffix.lower()
    docker = name == "dockerfile" or suffix == ".dockerfile"
    if name in _MANIFESTS or SKIPPED_DIRS.intersection(place.parts[:-1]) or not (docker or suffix in _SOURCE or suffix in _CONFIG):
        return False
    known = _ENGINES.get(engine) or _Engine(re.escape(engine), frozenset({engine}))
    unnamed = alone and engine in SQL_ENGINES
    if suffix in _SOURCE:
        source = _Source(text, suffix, set(lines))
        shown = source.names(known)
        unnamed = unnamed and not shown and source.unnamed()
        code = _without_python_comments(text) if suffix == ".py" else source.imports
    else:
        code = _uncommented(_HASH_TOKEN if docker else _CONFIG[suffix], text)
        pairs = list(_pairs("dockerfile" if docker else suffix, text, set(lines)))
        shown = any(_is_setting(known.names, key, value) for key, value in pairs)
        unnamed = unnamed and not shown and any(re.fullmatch(rf"[\w.-]{{0,80}}?{_UNNAMED}", key, re.IGNORECASE) for key, _ in pairs)
    return shown or unnamed and not any(re.search(other.names, code, re.IGNORECASE) for key, other in _ENGINES.items() if key in SQL_ENGINES and key != engine)


# ---- 설정 파일: 한 줄에 이름 하나와 값 하나 ----
def _pairs(kind: str, text: str, wanted: Collection[int]) -> Iterator[tuple[str, str]]:
    """댄 줄에 적힌 (값을 받는 이름, 따옴표를 뗀 값). 줄 전체가 그 모양으로 읽히지 않거나 실제 항목이 아니면 내지 않는다."""
    if kind == ".xml":
        yield from _xml_pairs(text, wanted)
        return
    if kind in _YAML:
        settings = _yaml_settings(text.split("\n"))
        yield from (settings[number] for number in sorted(wanted) if number in settings)
        return
    if kind not in (".properties", "dockerfile"):
        yield from _parsed_pairs(kind, _uncommented(_C_TOKEN, text) if kind == ".json" else text, wanted)
        return
    lines = _logical_lines(text.split("\n"), docker=kind == "dockerfile")
    for number in sorted(wanted):
        line = lines[number - 1].strip() if 0 < number <= len(lines) else ""
        found = (_DOCKER_PAIR if kind == "dockerfile" else _PAIR[kind]).fullmatch(line)
        value = _unquoted(found["value"].strip()) if found else ""
        if found and value:
            yield found["key"], value


def _parsed_pairs(kind: str, text: str, wanted: Collection[int]) -> Iterator[tuple[str, str]]:
    """댄 줄의 값을 줄마다 다른 표시로 바꾼 뒤 파일을 읽어, **그 표시가 항목의 값으로 나온 줄만** 낸다. 같은 이름과 값이 다른 곳에 또 있어도 섞이지 않는다."""
    lines, cited, mark = text.split("\n"), {}, secrets.token_hex(16)     # 파일에 미리 적어 둘 수 없는 글자
    for number in sorted(wanted - _inside_long_text(text) if kind == ".toml" else wanted):
        line = lines[number - 1] if 0 < number <= len(lines) else ""
        found = _PAIR[kind].fullmatch(line.rstrip(), len(line) - len(line.lstrip()))
        written = found["value"].strip() if found else ""
        value = _value(kind, written)
        if not found or not value:
            continue
        start, name = line.index(written, found.start("value")), f"{mark}-{number}"
        cited[name] = found["key"], value
        lines[number - 1] = line[:start] + (name if kind in _INI else f'"{name}"') + line[start + len(written):]
    try:
        left: list[Any] = [_parsed(kind, "\n".join(lines))]
    except (ValueError, RecursionError, configparser.Error):
        return
    while left:
        node = left.pop()
        if isinstance(node, list):
            left.extend(node)
        elif isinstance(node, Mapping):
            named = _named({name: value for name, value in node.items() if isinstance(value, str)})
            for name, value in node.items():
                if _shown(name):
                    continue
                if not isinstance(value, str):
                    left.append(value)
                elif value in cited:
                    key, original = cited[value]
                    yield (cited[named][1] if named in cited else named) if named and name.lower() in _VALUE_OF else key, original


def _inside_long_text(text: str) -> set[int]:
    """TOML에서 앞줄에서 시작한 여러 줄 글이 아직 끝나지 않은 채 시작하는 줄."""
    inside: set[int] = set()
    number, at = 1, 0
    for found in _TOML_TOKEN.finditer(text):
        if found["long"] is not None:
            first = number + text.count("\n", at, found.start())
            number, at = first + found[0].count("\n"), found.end()
            inside.update(range(first + 1, number + 1))
    return inside


def _value(kind: str, written: str) -> str:
    """파일에 적은 글자가 뜻하는 값. 따옴표로 다 감싸지 않은 글이나 숫자·목록이면 빈 글자."""
    if kind in _INI:
        return _unquoted(written)
    if not written.startswith(("'", '"')):
        return ""
    try:
        return json.loads(written) if kind == ".json" else tomllib.loads(f"value = {written}")["value"]
    except ValueError:
        return ""


def _parsed(kind: str, text: str) -> Any:
    if kind == ".json":
        return json.loads(_JSON_COMMA.sub(lambda found: found[1] or "", text))
    if kind == ".toml":
        return tomllib.loads(text)
    parser = configparser.RawConfigParser(strict=False, allow_no_value=True, default_section="")
    parser.optionxform = str                                     # 이름의 대소문자를 그대로 둔다
    try:
        parser.read_string(f"[.]\n{text}")                       # 구역 없이 시작하는 파일도 읽는다
    except AttributeError as exc:                                # Python 3.12까지는 값 없는 이름 다음 줄이 들여쓰기돼 있으면 이 오류가 난다
        raise configparser.Error("값 없는 이름에 이어지는 줄") from exc
    return {section: dict(parser.items(section)) for section in parser.sections()}


def _named(values: Mapping[str, str]) -> str:
    """`value`와 나란히 적은 `name`이나 `key`의 값."""
    return next((value for name, value in values.items() if name.lower() in ("name", "key")), "")


class _Entity(ValueError):
    pass


def _xml_pairs(text: str, wanted: Collection[int]) -> Iterator[tuple[str, str]]:
    """실제 요소의 속성만 읽는다. 글·주석·안내 문자열(`<?…?>`)과 예시 요소 안에 든 것은 파서가 요소로 알리지 않거나 건너뛴다."""
    data = text.encode("utf-8", "replace")
    parser = expat.ParserCreate("utf-8")
    starts, elements, example = [0, *(found.end() for found in re.finditer("\n", text))], [], [False]
    byte = char = 0

    def opened(tag: str, values: dict[str, str]) -> None:
        nonlocal byte, char
        char += len(data[byte:parser.CurrentByteIndex].decode("utf-8", "replace"))
        byte = parser.CurrentByteIndex
        example.append(example[-1] or _shown(tag))
        if not example[-1]:
            elements.append((char, tag, values))

    def declared(*_: Any) -> None:
        raise _Entity                                            # 파일 안에서 정의한 이름을 펼치지 않는다

    parser.StartElementHandler, parser.EndElementHandler, parser.EntityDeclHandler = opened, lambda tag: example.pop(), declared
    try:
        parser.Parse(data, True)
    except (expat.ExpatError, _Entity):
        pass                                                     # 그 앞까지 읽은 요소는 실제 요소다
    for start, tag, values in elements:
        found, at = _XML_TAG.match(text, start), start
        while found:
            at = found.end()
            found = _XML_ATTRIBUTE.match(text, at)
            if found and values.get(found["key"]) and bisect_right(starts, found.start("key")) in wanted:
                yield (_named(values) or tag) if found["key"].lower() in _VALUE_OF else found["key"], values[found["key"]]


def _logical_lines(lines: list[str], *, docker: bool) -> list[str]:
    """앞줄에서 이어진 줄(줄 끝의 `\\`)과 주석, Dockerfile의 `RUN cat <<EOF` 안쪽을 비운다."""
    out: list[str] = []
    endings: list[str] = []
    continued = shell = False
    for line in lines:
        words, skip = line.strip(), continued or bool(endings)
        if endings:
            endings = endings[1:] if words == endings[0] else endings
        elif words.startswith("#" if docker else ("#", "!")) and (docker or not continued) or docker and not words:
            skip = True                                          # Dockerfile에서는 이어 쓰는 중간에도 주석과 빈 줄이 올 수 있다
        else:
            shell = docker and (shell if continued else bool(_DOCKER_SHELL.match(words)))
            endings = [found["ending"] for found in _HEREDOC.finditer(line) if found["ending"]] if shell else []
            whole = line.rstrip() if docker else line
            continued = (len(whole) - len(whole.rstrip("\\"))) % 2 == 1
        out.append("" if skip else line)
    return out


@dataclass
class _Mapping:
    column: int
    example: bool                                                # `example`·`help` 아래인지
    below: bool                                                  # 마지막으로 적은 이름의 아래가 예시인지
    values: dict[str, str]


def _yaml_settings(lines: list[str]) -> dict[int, tuple[str, str]]:
    """줄 번호마다 (값을 받는 이름, 값). 여러 줄 글의 안쪽과 예시로 적은 부분은 넣지 않는다."""
    found: dict[int, tuple[dict[str, str], str, str]] = {}
    opened: list[_Mapping] = []
    block, quote = None, ""                                      # 여러 줄 글이 달린 자리의 들여쓰기, 닫히지 않은 따옴표
    for number, line in enumerate(lines, 1):
        indent = len(line) - len(line.lstrip(" "))
        if quote:
            quote = "" if _REST_OF_QUOTED[quote].match(line) else quote
            continue
        if not line.strip() or block is not None and indent > block or line.startswith(("#", "{{"), indent):
            continue
        if _YAML_DOCUMENT.match(line):
            opened, block = [], None
            continue
        column = _YAML_DASHES.match(line).end()                  # `- note: |`에서 글이 달린 자리는 `-`가 아니라 `note`다
        key = _YAML_KEY.match(line, column)
        value, quote = _yaml_value(line[key.end() if key else column:].strip())
        block = (column if key else line.rfind("-", 0, column)) if _YAML_BLOCK.fullmatch(value) else None
        value = "" if block is not None or value.lower() in ("~", "null") else value
        while opened and opened[-1].column > indent:
            opened.pop()
        inside = opened[-1] if opened else None
        if not key:
            item = _YAML_ITEM.fullmatch(f"- {value}") if column > indent else None
            if item and not (inside and inside.below):
                found[number] = {}, item["key"], item["value"]
            continue
        if inside is None or inside.column != column:
            example = inside is not None and inside.below
            inside = _Mapping(column, example, example, {})
            opened.append(inside)
        inside.below = inside.example or _shown(key["key"])
        if value[:1] in _REST_OF_QUOTED:
            value = value[1:-1]
        if value and not inside.below:
            inside.values[key["key"]] = value
            found[number] = inside.values, key["key"], value
    return {number: (_named(values) or name if name.lower() in _VALUE_OF else name, value) for number, (values, name, value) in found.items()}


def _yaml_value(text: str) -> tuple[str, str]:
    """(주석을 뗀 값, 이 줄에서 닫히지 않은 따옴표)."""
    if text[:1] not in _REST_OF_QUOTED:
        return _YAML_COMMENT.split(text, maxsplit=1)[0].strip(), ""
    shut = _REST_OF_QUOTED[text[0]].match(text, 1)
    if not shut:
        return "", text[0]
    after = text[shut.end():]
    return (text[:shut.end()] if not after or after[0].isspace() and after.lstrip().startswith("#") else ""), ""


def _unquoted(value: str) -> str:
    """따옴표로 감싼 값의 안쪽. 따옴표가 값 전체를 감싸지 않으면 빈 글자."""
    if not value.startswith(("'", '"')):
        return value
    whole = _WHOLE_QUOTED.fullmatch(value)
    return whole[2] if whole else ""


def _is_setting(names: str, key: str, value: str) -> bool:
    if _is_label(key) or _shown(key):
        return False
    setting = rf"[\w.-]{{0,80}}?(?:{names})[\w.-]{{0,40}}?{_PLACE}"
    default = r"[:?-][^{}]*(?:\{[^{}]*\}[^{}]*)*"               # `${REDIS_URL:-redis://cache}`의 기본값
    return bool(re.fullmatch(setting, key, re.IGNORECASE) and not re.search(r"\s", value)
                or re.fullmatch(rf"{_address(names)}{_PLAIN}|\$\{{{setting}(?:{default})?\}}{_PLAIN}", value, re.IGNORECASE)
                or re.fullmatch(rf"(?:.*\.)?{_KIND}", key, re.IGNORECASE) and re.fullmatch(names, value, re.IGNORECASE))


def _last_word(name: str) -> str:
    words = re.findall(r"[A-Z]?[a-z]+|[A-Z]+", name)
    return words[-1].lower() if words else ""


def _is_label(name: str) -> bool:
    return _last_word(name) in _LABELS


def _shown(path: str) -> bool:
    return any(_last_word(part) in _SHOWN for part in path.split("."))


def _address(names: str) -> str:
    return rf"(?:jdbc:(?:{names}):|(?:{names})(?:\+\w{{1,40}}){{0,3}}://)"


# ---- 코드: 글자가 어느 호출의 인수인지, 어디에 넣는 값인지 본다 ----
class _Frame(NamedTuple):
    outer: _Frame | None
    bracket: str
    callee: str                                                  # `(`가 아니거나 묶음 괄호면 빈 글자
    holder: str                                                  # 이 괄호를 값으로 받는 이름
    start: int
    block: bool                                                  # 함수·조건의 몸통. 그 안의 글자는 바깥 호출의 인수가 아니다


class _Source:
    def __init__(self, text: str, suffix: str, wanted: Collection[int]) -> None:
        self.suffix, self.wanted = suffix, wanted
        token = _SOURCE[suffix]
        self.imports = _uncommented(token, text)
        self.code = _IMPORT_LINE.sub(lambda found: " " * len(found[0]), self.imports)
        self.blank = token.sub(lambda found: '"' + re.sub(r"[^\n]", " ", found[0][1:-1]) + '"', self.code)       # 문자열의 내용만 비운다. 자리는 그대로다
        self.strings = {found.start(): found.end() for found in token.finditer(self.code) if found["drop"] is None}
        self.starts = [0] + [found.end() for found in re.finditer("\n", self.code)]
        self.offsets, self.frames, self.slots = self._brackets()

    def _brackets(self) -> tuple[list[int], list[_Frame | None], list[int]]:
        """괄호와 가름표마다 (자리, 그 뒤를 감싼 괄호, 그 뒤의 값이 시작하는 자리)."""
        offsets, frames, now = [-1], [None], None
        slots, outer = [0], []
        for found in re.finditer(r"[()\[\]{},;\n]", self.blank):
            at, mark, slot = found.start(), found[0], slots[-1]
            if mark in ")]}":
                now, slot = (now.outer, outer.pop()) if now else (None, at + 1)
                if mark == "}" and frames[-1] and frames[-1].block:
                    slot = at + 1                                # 몸통이 끝나면 새 문장이다
            elif mark in "([{":
                before = self.blank[max(0, at - 120):at].rstrip()
                callee = re.search(r"[\w$]+(?:\s?\??\.\s?[\w$]+){0,9}$", before) if mark == "(" else None
                block = mark == "{" and re.search(r"(?:\)|=>|\w)$", before[-2:]) and not re.search(r"\breturn$", before)
                name = re.sub(r"\s", "", callee[0]) if callee else ""
                holder = "" if name else self._holder(slot, at) or (now.holder if now and now.bracket != "{" else "")
                now = _Frame(now, mark, name, holder, at, bool(block))
                outer.append(slot)
                slot = at + 1
            elif mark != "\n" or (now is None or now.block) and not self._goes_on(at):
                slot = at + 1
            offsets.append(at)
            frames.append(now)
            slots.append(slot)
        return offsets, frames, slots

    def _goes_on(self, at: int) -> bool:
        """줄이 바뀌어도 같은 문장인지."""
        return bool(re.search(r"(?:[=:|?+\\]|\b(?:or|else))$", self.blank[max(0, at - 40):at].rstrip()) or re.match(r"\s{0,40}[|?:+]", self.blank[at:at + 42]))

    def _holder(self, slot: int, at: int) -> str:
        """`slot`에서 시작해 `at`에서 끝나는 값을 받는 이름. `help = given or …`에서는 `help`다."""
        text = _PREFIX.sub("", self.code[max(slot, at - 400):at])
        begin = max((found.end() for found in _NEXT_ATTRIBUTE.finditer(text)), default=0)
        control = _CONTROL.match(text, begin)
        found = _NAMED.search(text, control.end() if control else begin)
        return found[1] if found else ""

    def _cited(self, at: int) -> bool:
        return bisect_right(self.starts, at) in self.wanted

    def _around(self, at: int) -> tuple[_Frame | None, str, bool]:
        """(바로 안쪽 괄호, 그 자리를 감싼 가장 가까운 호출, 안내·오류 문구를 받는 호출이나 예시 안인지)."""
        inside = frame = self.frames[bisect_right(self.offsets, at - 1) - 1]
        nearest, depth = "", 0
        while frame is not None and not frame.block:
            nearest = nearest or frame.callee
            depth += 1
            if _SAYS.search(frame.callee) or frame.bracket != "(" and _shown(frame.holder) or depth > 50:     # 너무 깊으면 알 수 없는 것으로 본다
                return inside, nearest, True
            frame = frame.outer
        return inside, nearest, False

    def _received(self, at: int, end: int, inside: _Frame | None) -> str:
        """`at`에서 시작하는 문자열을 받는 이름. 목록이나 묶음 괄호에 바로 넣었으면 그 괄호를 받는 이름이다."""
        name = self._holder(self.slots[bisect_right(self.offsets, at - 1) - 1], at)
        if not name and inside is not None and not inside.block:
            return inside.holder
        if name.lower() not in _VALUE_OF or inside is None or inside.bracket != "{":
            return name
        before = re.split(r"[{}]", self.code[max(inside.start + 1, at - 200):at])[-1]
        found = _SIBLING_NAME.search(before) or _SIBLING_NAME.search(re.split(r"[{}]", self.code[end:end + 200])[0])
        return found[1] if found else name

    def names(self, known: _Engine) -> bool:
        return self._calls(known) or self._addresses(known.names) or self._settings(known.names) or self._kinds(known.names)

    def unnamed(self) -> bool:
        return any(self._cited(found.start()) for found in _UNNAMED_CALL.finditer(self.blank)) or self._settings(_UNNAMED, place="")

    def _calls(self, known: _Engine) -> bool:
        if any(self._cited(found.start()) for found in re.finditer(known.calls, self.blank)):
            return True
        bound = dict(_bindings(self.imports, known.modules, self.suffix))
        for call in _CALL.finditer(self.blank) if bound else ():
            if call[1] not in bound or not self._cited(call.start()):
                continue
            rest = re.findall(r"[\w$]+", call[2])
            made = rest[-1] if rest else bound[call[1]]
            if made in _MAKERS or (made is None and self.suffix != ".py"):    # JS는 드라이버 자체를 부른다(`postgres(url)`·`new Redis()`)
                return True
        return False

    def _addresses(self, names: str) -> bool:
        for at, end in self.strings.items():                     # 문자열 전체가 주소여야 한다. 더 큰 문구 안에 적힌 주소는 값이 아니다
            if not self._cited(at) or not re.compile(rf"{_address(names)}(?:{_PLAIN}|{self._inserts(at)})", re.IGNORECASE).fullmatch(self.code, at + 1, end - 1):
                continue
            inside, callee, says = self._around(at)
            name = self._received(at, end, inside)
            if says or _is_label(name):
                continue
            put = re.search(r"(?:(?<![=!<>])=|:|\|\||\?\?|\b(?:or|else))[\s(]{0,99}$", _PREFIX.sub("", self.blank[max(0, at - 120):at]))
            last = callee.rsplit(".", 1)[-1]
            if _TAKES_ADDRESS.fullmatch(last) or _reads(callee) or put and (not callee or re.search(rf"{_PLACE}$", name, re.IGNORECASE)):
                return True
        return False

    def _inserts(self, at: int) -> str:
        """이 문자열이 값을 끼워 넣는 문법이면 그 모양. 아니면 보통 문자열과 같다."""
        prefix = _PREFIX.search(self.code, max(0, at - 3), at)
        if self.suffix == ".py" and prefix and "f" in prefix[0].lower():
            return _IN_F_STRING
        return _IN_TEMPLATE if self.suffix in _JS and self.code[at] == "`" else _PLAIN

    def _settings(self, names: str, place: str = _PLACE) -> bool:
        setting = rf"(?:{names})[\w.-]{{0,40}}?{place}" if place else names
        for found in re.finditer(rf"(?<![\w$])[\w$.-]{{0,80}}?{setting}[\w$]{{0,40}}", self.code, re.IGNORECASE):
            if not self._cited(found.start()) or _is_label(found[0]):
                continue
            inside, callee, says = self._around(found.start())
            before, after = self.code[max(0, found.start() - 40):found.start()], self.code[found.end():found.end() + 80]
            opening = re.search(r"[\"'`](?:\$\{)?$", before)
            closing = re.match(r"(?::[^\"'`}\n]*)?\}?[\"'`]", after)
            quoted = opening and closing and self.strings.get(found.start() - len(opening[0])) == found.end() + closing.end()
            if quoted:
                read = _reads(callee) or re.search(r"env\w*\s?\[\s?[\"'`]$", before, re.IGNORECASE)
                put = re.match(r"[\"'`]\s?(?::|\]\s?=(?!=))", after)
            else:
                if self.blank[found.start()] == " ":             # 문장 속에 적힌 이름
                    continue
                read = re.search(r"\benv\.[\w$]+$", found[0])
                put = re.match(r"\s{0,9}(?::[^=\n(){}]{1,60})?=(?![=>])", after) or (inside is None or inside.bracket != "(") and re.match(r"\s{0,9}:(?!:)", after)
            if not says and (read or put and not self._sentence(found.end() + put.end())):
                return True
        return False

    def _sentence(self, at: int) -> bool:
        """이 자리에서 시작하는 값이 공백이 든 글인지. 끼워 넣은 값 안의 공백은 세지 않는다."""
        found = re.compile(r"\s{0,9}[A-Za-z]{0,2}(?=[\"'`])").match(self.code, at)
        end = self.strings.get(found.end()) if found else None
        return end is not None and not re.compile(rf"{_PLAIN}|{self._inserts(found.end())}").fullmatch(self.code, found.end() + 1, end - 1)

    def _kinds(self, names: str) -> bool:
        kind = rf"(?:\b{_KIND}['\"]?\s{{0,9}}[:=]|\bsql\.Open\()\s{{0,9}}(?P<value>['\"](?:django\.db\.backends\.)?(?:{names})x?['\"])"
        return any(self._cited(found.start()) and self.strings.get(found.start("value")) == found.end() and not self._around(found.start())[2]
                   for found in re.finditer(kind, self.code, re.IGNORECASE))


def _reads(callee: str) -> bool:
    return any(_READS_SETTING.fullmatch(".".join(callee.split(".")[-count:])) for count in (1, 2))


def _bindings(code: str, modules: Collection[str], suffix: str) -> Iterator[Binding]:
    """이 파일이 `modules`에서 불러온 이름."""
    if suffix == ".py":
        for found in _PY_IMPORT.finditer(code):
            for part in found[1].split(","):
                words = part.split()
                if words and words[0].split(".")[0] in modules:
                    yield (words[2] if len(words) == 3 else words[0].split(".")[0]), None
        for found in _PY_FROM.finditer(code):
            if found[1].split(".")[0] in modules:
                yield from _listed(found[2].strip("()"), " as ")
        return
    for found in (*_JS_REQUIRE.finditer(code), *_JS_IMPORT.finditer(code)):
        if found[2].split("/")[0] not in modules:
            continue
        clause, opened, inside = found[1].partition("{")
        yield from ((name.split()[-1], None) for name in clause.split(",") if name.split())
        if opened:
            yield from _listed(inside.partition("}")[0].replace(":", " as "), " as ")


def _listed(names: str, renamed: str) -> Iterator[Binding]:
    for part in names.split(","):
        original, _, local = " ".join(part.split()).partition(renamed)
        if original:
            yield local or original, original


def without_comments(place: str, text: str) -> str:
    """주석을 지운 글. 줄 수는 그대로다. 파일의 종류를 모르면 그대로 돌려준다."""
    suffix = PurePosixPath(place).suffix.lower()
    if suffix == ".py":
        return _without_python_comments(text)
    return _uncommented(_SOURCE.get(suffix) or _CONFIG.get(suffix), text)


def _without_python_comments(text: str) -> str:
    """파이썬이 주석으로 읽는 것만 지운다. 파이썬으로 읽지 못하는 글은 글자 모양으로 가린다."""
    lines = text.split("\n")
    try:
        starts = [token.start for token in tokenize.generate_tokens(io.StringIO(text).readline) if token.type == tokenize.COMMENT]
    except (tokenize.TokenError, SyntaxError):
        return _uncommented(_PY_COMMENT, text)
    for row, column in starts:                                    # 주석은 늘 줄 끝까지다
        lines[row - 1] = lines[row - 1][:column]
    return "\n".join(lines)


def _uncommented(token: re.Pattern[str] | None, text: str) -> str:
    """주석을 지운다. 줄 수는 그대로다. `token`은 주석(`drop`)과, 그 안의 주석 기호를 주석으로 보지 않을 문자열을 함께 찾는다."""
    if token is None:
        return text
    return token.sub(lambda found: found[0] if found["drop"] is None else "\n" * found[0].count("\n"), text)
