"""작업 기록과 운영 변경 알림을 공용 DB에 적기, 옮기기, 비교. SQLite는 늘, MySQL은 `SERVER_GUARD_TEST_MYSQL_URL`이 있으면 돈다."""
import inspect
import json
import sqlite3
import threading
from contextlib import closing
from datetime import datetime, timedelta, timezone

import pytest

import test_ops_bot_windows as bot_tests
import test_ops_connect as connect_tests
import test_ops_watch as watch_tests
from server_guard import ops_watch as ow, web_auth as wa, web_history as wh
from server_guard.db import Database
from server_guard.db_migrate import compare, main, migrate
from server_guard.plan_owner_store import SharedPlanOwners
from test_db import db, empty  # noqa: F401 — pytest가 쓰는 fixture
from test_ops_change import f, record

NOW = datetime(2027, 1, 8, tzinfo=timezone.utc)
ALICE, BOB = 101, 102
A, B = "a" * 40, "b" * 40


class _Row(dict):
    def __getitem__(self, key):
        return list(self.values())[key] if isinstance(key, int) else super().__getitem__(key)


class _Peek:
    """시험이 표를 직접 열 때 쓰는 연결(`with store._connect() as db, db:`)."""

    def __init__(self, database):
        self._transaction, self._depth = database.transaction(), 0

    def __enter__(self):
        if not self._depth:
            self._tx = self._transaction.__enter__()
        self._depth += 1
        return self

    def __exit__(self, *error):
        self._depth -= 1
        return self._transaction.__exit__(*error) if not self._depth else None

    def execute(self, statement, params=()):
        found = ow._Shared(self._tx).execute(statement, params)
        return ow._Found(_Row(row) for row in found)


class _Store(ow.OpsWatchStore):
    """시험은 계획의 주인을 만들지 않고 등록하므로 여기서 먼저 적는다."""

    def register(self, *, plan_id, **values):
        SharedPlanOwners(self._database).set_owner(plan_id, ALICE, "alice", NOW)
        return super().register(plan_id=plan_id, **values)

    def _connect(self):
        return _Peek(self._database)


@pytest.fixture
def store(db):  # noqa: F811
    return _Store(database=db)


@pytest.fixture
def ops(store):
    return store


client, source, web = bot_tests.client, connect_tests.source, connect_tests.web    # 위의 저장소로 다시 만들어진다

# 파일로 하던 시험을 고치지 않고 공용 DB로 한 번 더 돌린다.
globals().update({f"{name}__{module.__name__}": test for module in (watch_tests, connect_tests, bot_tests)
                  for name, test in vars(module).items() if name.startswith("test_")
                  and {"store", "ops", "client", "web"} & set(inspect.signature(test).parameters)})
