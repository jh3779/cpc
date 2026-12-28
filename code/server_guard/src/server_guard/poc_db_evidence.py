"""모델이 DB를 확정하며 댄 줄이 **그 DB의 연결 코드나 접속 설정**인지 본다(#417 PoC, 팀 합의 ⬜).

connects(engine, path, text, lines, *, alone=False) -> bool

- `text`는 파일 전체, `lines`는 근거로 댄 줄 번호다. 드라이버를 부르는 이름과 줄을 감싼 호출은 파일 전체에서 찾고, 판정은 댄 줄에서 시작하는 것만 한다.
- **연결에 쓰인 자리만 인정한다.** DB 이름이나 주소가 줄에 있는 것만으로는 부족하다.
  - 드라이버에서 가져온 이름으로 연결을 만드는 호출
  - 값 전체가 접속 주소(`postgres://…`·`jdbc:mysql:…`)이고, 변수·설정에 넣거나 연결 함수·환경변수 기본값의 인수로 쓴 것
  - DB 이름이 든 접속 설정(`REDIS_URL`·`spring.data.mongodb.uri`)에 값을 넣거나 환경변수에서 읽는 것
  - 연결 도구에 적은 DB 종류(`provider = "postgresql"`)
- 그래서 불러오기 줄, 의존성 선언 파일, 컨테이너 이미지, 주석, 로그·오류 문구, 시험·빌드 폴더, 다른 DB의 연결은 인정하지 않는다. 주석 규칙을 모르는 파일도 인정하지 않는다.
- 한 줄에 여러 값을 적은 JSON은 인정하지 않는다. 어느 값이 접속 설정인지 줄 모양으로 가를 수 없어 후보로 남긴다.
- DB 이름이 없는 연결(`create_engine(url)`·`spring.datasource.url=${DB_URL}`)은 저장소가 선언한 SQL DB가 그 하나뿐이고(`alone`),
  **주석을 뺀 그 파일 어디에도 다른 SQL DB의 이름이 없을 때만** 인정한다. 호출의 첫 줄만 대도 다음 줄의 주소를 놓치지 않는다.
- 글자 모양으로 보는 어림이다. 그 줄이 실제로 실행되는지는 보지 않고, 직접 만든 연결 함수나 표에 없는 드라이버의 호출은 놓칠 수 있다.
  놓치면 확정이 후보로 내려갈 뿐이다.
"""
from __future__ import annotations

import re
from bisect import bisect_right
from collections.abc import Collection, Iterator
from functools import lru_cache
from pathlib import PurePosixPath
from typing import NamedTuple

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

_CALL = re.compile(r"(?<![\w$.])([A-Za-z_$][\w$]*)((?:\s{0,9}\.\s{0,9}[\w$]+){0,9})\s{0,9}\(")
_REST = r"(?:[^\s\"'`]*|(?:[^\s\"'`{]|\{(?:[^{}\n]|\{[^{}\n]*\})*\})*)"          # 주소의 나머지. 끼워 넣은 값(`{os.getenv('DB_HOST')}`) 안에는 따옴표와 공백이 올 수 있다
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
_C_TOKEN = re.compile(rf"(?P<drop>//[^\n]*|/\*(?:.*?\*/|.*))|{_QUOTED}|`(?:\\.|[^`\\])*`", re.DOTALL)
_XML_TOKEN = re.compile(r"(?P<drop><!--(?:.*?-->|.*))", re.DOTALL)
_HASH_TOKEN = re.compile(r"(?P<drop>(?<!\S)#[^\n]*)")
_LINE_TOKEN = re.compile(r"(?P<drop>^[ \t]*[#!;][^\n]*)", re.MULTILINE)
_SOURCE = {".py": _PY_TOKEN, **dict.fromkeys((".js", ".mjs", ".cjs", ".jsx", ".ts", ".mts", ".cts", ".tsx", ".java", ".kt", ".kts", ".go", ".rs", ".cs", ".scala",
                                              ".groovy", ".prisma"), _C_TOKEN)}
_CONFIG = {".properties": _LINE_TOKEN, ".ini": _LINE_TOKEN, ".cfg": _LINE_TOKEN, ".xml": _XML_TOKEN, ".json": None,
           **dict.fromkeys((".yml", ".yaml", ".toml", ".sh"), _HASH_TOKEN)}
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
        code = _uncommented(_PY_COMMENT, text) if suffix == ".py" else source.imports
    else:
        code = _uncommented(_HASH_TOKEN if docker else _CONFIG[suffix], text)
        wanted = set(lines)
        cited = [line for number, line in enumerate(code.split("\n"), 1) if number in wanted and (not docker or re.match(r"\s*(?:ENV|ARG)\s", line, re.IGNORECASE))]
        spaced = docker or suffix == ".properties"               # 이름과 값을 공백으로도 가른다
        shown = any(_config(known.names, spaced).search(line) for line in cited)
        unnamed = unnamed and not shown and any(_config_key(rf"[\w.-]{{0,80}}?{_UNNAMED}", spaced).search(line) for line in cited)
    return shown or unnamed and not any(re.search(other.names, code, re.IGNORECASE) for key, other in _ENGINES.items() if key in SQL_ENGINES and key != engine)


# ---- 설정 파일: 한 줄에 이름과 값이 있다 ----
@lru_cache(maxsize=64)
def _config(names: str, spaced: bool) -> re.Pattern[str]:
    setting = rf"[\w.-]{{0,80}}?(?:{names})[\w.-]{{0,40}}?{_PLACE}"
    any_key = _config_key(r"[\w.-]{1,80}", spaced).pattern
    value = rf"(?:{any_key}|\bvalue=)\s{{0,9}}['\"]?(?:{_address(names)}\S*\s*$|\$\{{{setting})"
    kind = rf"(?<![\w-]){_KIND}['\"]?\s{{0,9}}[:=]\s{{0,9}}['\"]?(?:{names})['\"]?,?\s*$"
    return re.compile(rf"{_config_key(setting, spaced).pattern}|{value}|{kind}", re.IGNORECASE)


@lru_cache(maxsize=64)
def _config_key(setting: str, spaced: bool) -> re.Pattern[str]:
    between = r"(?:\s{0,9}[:=]|[ \t]+(?=\S))" if spaced else r"\s{0,9}[:=]"
    return re.compile(rf"^\s*(?:-\s+|(?:ENV|ARG|export)\s+)?['\"]?(?:{setting})['\"]?{between}", re.IGNORECASE)


def _address(names: str) -> str:
    return rf"(?:jdbc:(?:{names}):|(?:{names})(?:\+\w{{1,40}}){{0,3}}://)"


# ---- 코드: 글자가 어느 호출의 인수인지, 어디에 넣는 값인지 본다 ----
class _Frame(NamedTuple):
    outer: _Frame | None
    bracket: str
    callee: str                                                  # `(`가 아니거나 묶음 괄호면 빈 글자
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
        self.offsets, self.frames = self._brackets()

    def _brackets(self) -> tuple[list[int], list[_Frame | None]]:
        offsets, frames, now = [-1], [None], None
        for found in re.finditer(r"[()\[\]{}]", self.blank):
            at, mark = found.start(), found[0]
            if mark in ")]}":
                now = now.outer if now else None
            else:
                before = self.blank[max(0, at - 120):at].rstrip()
                callee = re.search(r"[\w$]+(?:\s?\??\.\s?[\w$]+){0,9}$", before) if mark == "(" else None
                block = mark == "{" and re.search(r"(?:\)|=>|\w)$", before) and not re.search(r"\breturn$", before)
                now = _Frame(now, mark, re.sub(r"\s", "", callee[0]) if callee else "", bool(block))
            offsets.append(at)
            frames.append(now)
        return offsets, frames

    def _cited(self, at: int) -> bool:
        return bisect_right(self.starts, at) in self.wanted

    def _around(self, at: int) -> tuple[str, str, bool]:
        """(바로 안쪽 괄호, 그 자리를 감싼 가장 가까운 호출, 안내·오류 문구를 받는 호출 안인지)."""
        frame = self.frames[bisect_right(self.offsets, at - 1) - 1]
        bracket, nearest, depth = frame.bracket if frame else "", "", 0
        while frame is not None and not frame.block:
            nearest = nearest or frame.callee
            depth += 1
            if _SAYS.search(frame.callee) or depth > 50:         # 너무 깊으면 알 수 없는 것으로 본다
                return bracket, nearest, True
            frame = frame.outer
        return bracket, nearest, False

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
        whole = re.compile(_address(names) + _REST, re.IGNORECASE)
        for at, end in self.strings.items():                     # 문자열 전체가 주소여야 한다. 더 큰 문구 안에 적힌 주소는 값이 아니다
            if not self._cited(at) or not whole.fullmatch(self.code, at + 1, end - 1):
                continue
            _, callee, says = self._around(at)
            start = max(0, at - 120)
            before = _PREFIX.sub("", self.blank[start:at]).rstrip()
            put = re.search(r"(?:(?<![=!<>])=|:|\|\||\?\?|\b(?:or|else))(?:\s*\()?$", before)
            named = re.search(rf"{_PLACE}['\"]?\s{{0,9}}[:=]$", _PREFIX.sub("", self.code[start:at]).rstrip(), re.IGNORECASE)
            last = callee.rsplit(".", 1)[-1]
            if not says and (_TAKES_ADDRESS.fullmatch(last) or _reads(callee) or named or (not callee and put)):
                return True
        return False

    def _settings(self, names: str, place: str = _PLACE) -> bool:
        setting = rf"(?:{names})[\w.-]{{0,40}}?{place}" if place else names
        for found in re.finditer(rf"(?<![\w$])[\w$.-]{{0,80}}?{setting}[\w$]{{0,40}}", self.code, re.IGNORECASE):
            if not self._cited(found.start()):
                continue
            bracket, callee, says = self._around(found.start())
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
                put = re.match(r"\s{0,9}(?::[^=\n(){}]{1,60})?=(?![=>])", after) or bracket != "(" and re.match(r"\s{0,9}:(?!:)", after)
            if not says and (read or put):
                return True
        return False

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


def _uncommented(token: re.Pattern[str] | None, text: str) -> str:
    """주석을 지운다. 줄 수는 그대로다. `token`은 주석(`drop`)과, 그 안의 주석 기호를 주석으로 보지 않을 문자열을 함께 찾는다."""
    if token is None:
        return text
    return token.sub(lambda found: found[0] if found["drop"] is None else "\n" * found[0].count("\n"), text)
