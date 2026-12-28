"""SQLite·MySQL 공용 데이터 접근 층(D-131 ①). 표는 `schema/{mysql,sqlite}.sql`이고, 그 원본은 `docs/erd/cpc-db-erd.dbml`이다.

SQL은 `?` 자리표시자로 쓰고 값은 반드시 인자로 넘긴다(문장 안에 `?`·`%` 글자를 넣지 않는다).
기능별 읽기·쓰기 코드는 이 위에 따로 둔다. 시각은 UTC ISO 8601 글자, 금액은 `Decimal`로 다룬다.
"""
import re
import sqlite3
from contextlib import closing, contextmanager
from decimal import Decimal
from pathlib import Path

from .shared_claims import connector

ENV_DB = "SERVER_GUARD_DB"
_SCHEMA = Path(__file__).with_name("schema")
_MYSQL_DUPLICATE = 1062
_SQLITE_DUPLICATE = ("SQLITE_CONSTRAINT_UNIQUE", "SQLITE_CONSTRAINT_PRIMARYKEY")


class Duplicate(Exception):
    """기본 키·고유 제약과 겹쳤다(누가 먼저 잡았다). 다른 제약 위반은 드라이버 예외 그대로 올라온다."""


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

    def __init__(self, url, *, timeout=5):
        self._connect, self.dialect = connector(url, timeout)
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
                cur.execute("BEGIN IMMEDIATE")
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
