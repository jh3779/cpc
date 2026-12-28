"""모델이 DB를 확정하며 댄 줄이 **그 DB의 연결 코드나 접속 설정**인지 본다(#417 PoC, 팀 합의 ⬜).

connects(engine, path, text, lines, *, alone=False) -> bool

- `text`는 파일 전체, `lines`는 근거로 댄 줄 번호다. 드라이버를 어떤 이름으로 불러왔는지는 파일 전체에서 찾고, 판정은 댄 줄로만 한다.
- 인정하는 것: 드라이버로 연결을 만드는 호출, 접속 주소(`postgres://`·`jdbc:mysql:`), DB 이름이 든 접속 설정(`REDIS_URL`·`spring.data.mongodb.uri`),
  연결 도구에 적은 DB 종류(`provider = "postgresql"`).
- 인정하지 않는 것: 불러오기 줄, 의존성 선언 파일, 컨테이너 이미지 이름, 주석, 문서, 시험·빌드 폴더의 파일, 다른 DB의 연결.
- DB 이름이 없는 연결(`create_engine(url)`·`spring.datasource.url=${DB_URL}`)은 저장소가 선언한 SQL DB가 그 하나뿐일 때만(`alone`) 인정한다.
- 글자 모양으로 보는 어림이다. 그 줄이 실제로 실행되는지는 보지 않고, 직접 만든 연결 함수나 표에 없는 드라이버의 호출은 놓칠 수 있다.
  놓치면 확정이 후보로 내려갈 뿐이다.
"""
from __future__ import annotations

import re
from collections.abc import Callable, Collection, Iterator
from functools import lru_cache
from pathlib import PurePosixPath
from typing import NamedTuple

from .analyzer_rules import JAVA_DEP_FILES
from .poc_fields import SKIPPED_DIRS

SQL_ENGINES = frozenset({"postgres", "mysql", "mariadb", "sqlite", "h2", "oracle", "sqlserver"})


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
_PLACE = r"(?:url|uri|dsn|host(?!_auth)|hostname|addr|address|endpoint|connection_?string)(?![A-Za-z])"
_KIND = r"(?:adapter|provider|dialect|client|type|engine|driver|connection)"
_MAKERS = frozenset({
    "connect", "create_pool", "createPool", "createPoolCluster", "create_connection", "createConnection", "createClient", "createCluster", "from_url",
    "Pool", "Client", "Connection", "ConnectionPool", "AsyncConnectionPool", "Redis", "StrictRedis", "RedisCluster", "Cluster",
    "MongoClient", "AsyncMongoClient", "AsyncIOMotorClient", "Database"})
# DB 이름이 없는 SQL 연결
_NEUTRAL = re.compile(rf"\bcreate_(?:async_)?engine\s{{0,9}}\(|\bDriverManager\s{{0,9}}\.\s{{0,9}}getConnection\s{{0,9}}\(|\bnew\s{{1,9}}Sequelize\s{{0,9}}\("
                      rf"|(?:datasource|database|(?<![A-Za-z])db)[\w.-]{{0,40}}?{_PLACE}", re.IGNORECASE)
_CALL = re.compile(r"(?<![\w$.])([A-Za-z_$][\w$]*)((?:\s{0,9}\.\s{0,9}[\w$]+){0,9})\s{0,9}\(")
_IMPORT_LINE = re.compile(r"^[ \t]*(?:import|from)\b[^\n]*", re.MULTILINE)
_PY_IMPORT = re.compile(r"^[ \t]*import[ \t]+([^\n]+)", re.MULTILINE)
_PY_FROM = re.compile(r"^[ \t]*from[ \t]+([\w.]+)[ \t]+import[ \t]+(\([^)]{0,2000}\)|[^\n]+)", re.MULTILINE)
_JS_REQUIRE = re.compile(r"(\{[^{}]{0,2000}\}|(?<![\w$])[A-Za-z_$][\w$]*)\s{0,9}=\s{0,9}require\s{0,9}\(\s{0,9}['\"]([^'\"\n]+)['\"]")
_JS_IMPORT = re.compile(r"^[ \t]*import\s([^'\";]{1,500}?)\sfrom\s{0,9}['\"]([^'\"\n]+)['\"]", re.MULTILINE)

_QUOTED = r'"(?:\\.|[^"\\\n])*"|\'(?:\\.|[^\'\\\n])*\''
_PY_NOISE = re.compile(rf'"""(?:.*?"""|.*)|\'\'\'(?:.*?\'\'\'|.*)|{_QUOTED}|#[^\n]*', re.DOTALL)
_C_NOISE = re.compile(rf"//[^\n]*|/\*(?:.*?\*/|.*)|{_QUOTED}|`(?:\\.|[^`\\])*`", re.DOTALL)
_STRING = re.compile(rf"{_QUOTED}|`[^`\n]*`")
_HASH_NOISE = re.compile(r"(?<!\S)#[^\n]*")
_C_SUFFIXES = frozenset({".js", ".mjs", ".cjs", ".jsx", ".ts", ".tsx", ".java", ".kt", ".go", ".rs", ".cs", ".php", ".scala", ".prisma"})
_NOT_CODE = frozenset({".md", ".rst", ".txt", ".adoc", ".lock"})
_MANIFESTS = frozenset({"package.json", "pyproject.toml", "pipfile", "setup.py", "setup.cfg", *(name.lower() for name in JAVA_DEP_FILES)})
Binding = tuple[str, str | None]                                 # (이 파일에서 쓰는 이름, 드라이버 안의 이름. 드라이버 자체면 None)


def connects(engine: str, path: str, text: str, lines: Collection[int], *, alone: bool = False) -> bool:
    place = PurePosixPath(path)
    if place.suffix.lower() in _NOT_CODE or place.name.lower() in _MANIFESTS or SKIPPED_DIRS.intersection(place.parts[:-1]):
        return False
    code = _without_comments(place.suffix.lower(), text)
    wanted = set(lines)
    cited = "\n".join(line for number, line in enumerate(code.split("\n"), 1) if number in wanted)
    if _names_engine(engine, code, cited, place.suffix.lower()):
        return True
    return (alone and engine in SQL_ENGINES and _NEUTRAL.search(_IMPORT_LINE.sub("", cited)) is not None
            and not any(_names_engine(other, code, cited, place.suffix.lower()) for other in _ENGINES if other != engine))


def _names_engine(engine: str, code: str, cited: str, suffix: str) -> bool:
    known = _ENGINES.get(engine) or _Engine(re.escape(engine), frozenset({engine}))
    if _setting(known).search(_IMPORT_LINE.sub("", cited)):
        return True
    bound = dict(_bindings(code, known.modules, suffix))
    for call in _CALL.finditer(_STRING.sub('""', cited)):              # 글자로만 적은 호출은 세지 않는다
        root, rest = call[1], re.findall(r"[\w$]+", call[2])
        if root not in bound:
            continue
        made = rest[-1] if rest else bound[root]
        if made in _MAKERS or (made is None and suffix != ".py"):    # JS는 드라이버 자체를 부른다(`postgres(url)`·`new Redis()`)
            return True
    return False


@lru_cache(maxsize=64)
def _setting(known: _Engine) -> re.Pattern[str]:
    name = known.names
    return re.compile(rf"jdbc:(?:{name}):|(?:{name})(?:\+\w{{1,40}}){{0,3}}://"
                      rf"|(?:{name})[\w.-]{{0,40}}?{_PLACE}"
                      rf"|\b{_KIND}['\"]?\s{{0,9}}[:=]\s{{0,9}}['\"]?(?:django\.db\.backends\.)?(?:{name})(?![\w:/.-])"
                      rf"|\bsql\.Open\(\s{{0,9}}\"(?:{name})x?\"|{known.calls}", re.IGNORECASE)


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


def _without_comments(suffix: str, text: str) -> str:
    """주석을 지운다. 줄 수는 그대로다. Python의 세 따옴표 글은 설명문이 많아 함께 지운다."""
    if suffix == ".py":
        return _PY_NOISE.sub(_blank_unless(lambda found: found[0] in "\"'" and found[:3] not in ('"""', "'''")), text)
    if suffix in _C_SUFFIXES:
        return _C_NOISE.sub(_blank_unless(lambda found: found[0] != "/"), text)
    if suffix in (".xml", ".html"):
        return re.sub(r"<!--(?:.*?-->|.*)", lambda found: "\n" * found[0].count("\n"), text, flags=re.DOTALL)
    return _HASH_NOISE.sub("", text)


def _blank_unless(keep: Callable[[str], bool]) -> Callable[[re.Match[str]], str]:
    return lambda found: found[0] if keep(found[0]) else "\n" * found[0].count("\n")
