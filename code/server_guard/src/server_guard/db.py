"""SQLite·MySQL 공용 데이터 접근 층(D-131 ①). 표는 `schema/{mysql,sqlite}.sql`이고, 그 원본은 `docs/erd/cpc-db-erd.dbml`이다.

SQL은 `?` 자리표시자로 쓰고 값은 반드시 인자로 넘긴다(문장 안에 `?`·`%` 글자를 넣지 않는다).
기능별 읽기·쓰기 코드는 이 위에 따로 둔다. 시각은 UTC ISO 8601 글자, 금액은 `Decimal`로 다룬다.
"""
import functools
import os
import re
import sqlite3
from contextlib import closing, contextmanager
from datetime import timezone
from decimal import Decimal
from pathlib import Path
from urllib.parse import parse_qsl, unquote, urlsplit

ENV_DB = "SERVER_GUARD_DB"
_SCHEMA = Path(__file__).with_name("schema")
_MYSQL_DUPLICATE, _MYSQL_DEADLOCK = 1062, 1213
_SQLITE_DUPLICATE = ("SQLITE_CONSTRAINT_UNIQUE", "SQLITE_CONSTRAINT_PRIMARYKEY")
_ATTEMPTS = 5
LOOPBACK = ("127.0.0.1", "::1", "localhost")


class Duplicate(Exception):
    """기본 키·고유 제약과 겹쳤다(누가 먼저 잡았다). 다른 제약 위반은 드라이버 예외 그대로 올라온다."""


class DatabaseConfigError(Exception):
    """DB 주소가 올바르지 않거나 드라이버가 없다. 문구에 주소를 싣지 않는다."""


def connector(url, timeout, *, read_only=False):
    """`mysql://사용자:암호@호스트:포트/DB?ssl_ca=/경로 (같은 컴퓨터의 DB만 ?ssl=disabled)` 또는 `sqlite:////절대/경로`. 오류 문구에 주소를 싣지 않는다."""
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:                                              # 파이썬의 오류 문구에는 암호가 든 주소가 들어갈 수 있다
        raise DatabaseConfigError("DB 주소의 호스트나 포트를 읽을 수 없다") from None
    if parts.scheme == "sqlite" and parts.path.startswith("/") and not parts.netloc:
        path = unquote(parts.path[1:]) if parts.path.startswith("//") else unquote(parts.path)
        target = Path(path).resolve().as_uri() + "?mode=ro" if read_only else path    # 읽기만 할 때는 없는 파일을 만들지 않는다
        return (lambda: sqlite3.connect(target, timeout=timeout, isolation_level=None, uri=read_only)), "sqlite"
    if parts.scheme == "mysql" and parts.hostname and parts.username and len(parts.path) > 1:
        try:
            import pymysql
        except ImportError:
            raise DatabaseConfigError("MySQL에는 PyMySQL이 필요하다") from None
        options = dict(host=parts.hostname, port=port or 3306, user=unquote(parts.username),
                       password=unquote(parts.password or ""), database=parts.path[1:], autocommit=False,
                       connect_timeout=timeout, read_timeout=timeout, write_timeout=timeout)
        query = parse_qsl(parts.query, keep_blank_values=True)
        if query == [("ssl", "disabled")] and parts.hostname in LOOPBACK:
            options["ssl_disabled"] = True
        elif len(query) == 1 and query[0][0] == "ssl_ca" and os.path.isfile(query[0][1]):
            options.update(ssl_ca=query[0][1], ssl_verify_cert=True, ssl_verify_identity=True)
        else:                                                       # 지정하지 않으면 거부 — 평문으로 조용히 붙지 않는다
            raise DatabaseConfigError("DB 주소에는 ssl_ca=<파일>을 붙인다(ssl=disabled는 같은 컴퓨터의 DB에만)")
        return (lambda: pymysql.connect(**options)), "mysql"
    raise DatabaseConfigError("DB 주소는 mysql:// 또는 sqlite:/// 주소여야 한다")


def timestamp(value):
    """저장하는 시각 글자(UTC ISO 8601)."""
    return value.astimezone(timezone.utc).isoformat()


def is_deadlock(error):
    """MySQL이 교착한 한쪽을 골라 전부 되돌렸다. 저장된 것이 없어 다시 해도 된다."""
    return error.args[:1] == (_MYSQL_DEADLOCK,)


def retried(method):
    """겹치거나 교착해 저장된 것이 없으면 새 트랜잭션에서 다시 한다. 트랜잭션 하나로 끝나는 함수에만 붙인다."""
    @functools.wraps(method)
    def again(*args, **kwargs):
        for attempt in range(_ATTEMPTS):
            try:
                return method(*args, **kwargs)
            except Exception as error:
                if attempt == _ATTEMPTS - 1 or not (isinstance(error, Duplicate) or is_deadlock(error)):
                    raise
    return again


def money(value):
    """금액 칸을 읽은 값. MySQL은 Decimal, SQLite는 글자로 돌려준다. 비어 있으면 None."""
    return None if value is None else Decimal(str(value))


class Transaction:
    def __init__(self, cursor, mysql):
        self._cur, self._mysql = cursor, mysql
        self.for_update = " FOR UPDATE" if mysql else ""    # SQLite는 쓰기 트랜잭션이 DB 전체를 잠근다

    def execute(self, statement, params=()):
        """바뀐 행 수를 돌려준다. MySQL의 UPDATE는 값이 실제로 달라진 행만 센다."""
        self._run(statement, params)
        return self._cur.rowcount

    def insert(self, table, **values):
        """행 하나를 넣고 자동으로 붙은 번호를 돌려준다. 표·칸 이름은 코드에 적힌 것만 넘긴다."""
        marks = ",".join("?" * len(values))
        self._run(f"INSERT INTO {table} ({','.join(values)}) VALUES ({marks})", tuple(values.values()))
        return self._cur.lastrowid

    def one(self, statement, params=()):
        rows = self.all(statement, params)
        if len(rows) > 1:
            raise ValueError("more than one row")
        return rows[0] if rows else None

    def all(self, statement, params=()):
        self._run(statement, params)
        names = [column[0] for column in self._cur.description]
        return [dict(zip(names, row)) for row in self._cur.fetchall()]

    def _run(self, statement, params):
        if not self._mysql:
            params = tuple(str(p) if isinstance(p, Decimal) else p for p in params)
        try:
            self._cur.execute(statement.replace("?", "%s") if self._mysql else statement, tuple(params))
        except Exception as error:
            if _is_duplicate(error):
                raise Duplicate(str(error)) from error
            raise


def _is_duplicate(error):
    if isinstance(error, sqlite3.IntegrityError):
        return error.sqlite_errorname in _SQLITE_DUPLICATE
    return type(error).__name__ == "IntegrityError" and error.args[:1] == (_MYSQL_DUPLICATE,)


class Database:
    """연결은 트랜잭션마다 새로 연다(지금 저장 모듈들과 같다)."""

    def __init__(self, url, *, timeout=5, read_only=False):
        """`read_only`: 읽기만 하는 확인용. SQLite는 파일을 만들거나 쓰기 잠금을 잡지 않는다."""
        self._connect, self.dialect = connector(url, timeout, read_only=read_only)
        self._read_only = read_only
        self.mysql = self.dialect == "mysql"

    @contextmanager
    def transaction(self):
        """블록이 끝나면 커밋, 예외가 나면 되돌린다. SQLite는 시작할 때 쓰기 잠금을 잡는다."""
        with closing(self._connect()) as db, closing(db.cursor()) as cur:
            if self.mysql:
                # 서버 설정이 느슨해도 긴 값을 잘라 저장하지 않는다
                cur.execute("SET SESSION sql_mode = CONCAT(@@sql_mode, ',STRICT_ALL_TABLES')")
                # 서버 기본값이 달라도 같게 한다. 허가 발급과 복원 정리의 순서가 이 수준의 범위 잠금에 기댄다(permit_db)
                cur.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
                cur.execute("START TRANSACTION")
            else:
                cur.execute("PRAGMA foreign_keys = ON")    # 연결마다 꺼진 채로 시작한다
                cur.execute("BEGIN" if self._read_only else "BEGIN IMMEDIATE")
            try:
                yield Transaction(cur, self.mysql)
                db.commit()
            except BaseException:
                db.rollback()
                raise

    def initialize_schema(self):
        """빈 DB에 표를 모두 만든다. 표가 하나라도 있으면 거부한다(기존 DB의 이전은 D-131 ③의 별도 코드).

        MySQL은 표 만들기를 되돌릴 수 없다. 중간에 실패하면 빈 DB를 새로 만들어 다시 한다.
        """
        text = (_SCHEMA / f"{self.dialect}.sql").read_text(encoding="utf-8")
        statements = [s.strip() for s in re.sub(r"--[^\n]*", "", text).split(";") if s.strip()]
        with self.transaction() as tx:
            existing = ("SELECT table_name FROM information_schema.tables WHERE table_schema = DATABASE()"
                        if self.mysql else "SELECT name FROM sqlite_master WHERE type IN ('table', 'view')")
            if tx.all(existing):
                raise RuntimeError("database is not empty")
            for statement in statements:
                tx.execute(statement)
