"""웹 서버를 SQLite 파일 없이 공용 DB로만 켜기. SQLite는 늘, MySQL은 `SERVER_GUARD_TEST_MYSQL_URL`이 있으면 돈다."""
import inspect
import sqlite3
from contextlib import closing
from datetime import datetime, timezone

import pytest

pytest.importorskip("fastapi")
from fastapi import FastAPI  # noqa: E402
import test_web_auth as file_tests  # noqa: E402
from server_guard import api, db_migrate, org_access, web_auth as wa, web_backend as wb, web_history as wh  # noqa: E402
from server_guard.db import Database  # noqa: E402
from server_guard import ops_watch as ow  # noqa: E402
from server_guard.db_migrate import add_plans, add_records, migrate, not_moved  # noqa: E402
from server_guard.login_store import SharedLogins  # noqa: E402
from server_guard.ops_watch_api import store_from_env  # noqa: E402
from server_guard.plan_owner_store import SharedPlanOwners  # noqa: E402
from test_db import db, empty  # noqa: E402,F401 — pytest가 쓰는 fixture
from test_db_migrate import ALICE, _plan_owner, _web  # noqa: E402
from test_login_store import _OPENS_THE_FILE  # noqa: E402
from test_web_auth import A, B, STRANGER, FakeGitHub, _env, browser, design, login, me  # noqa: E402

BOB = 202


@pytest.fixture
def site(tmp_path, monkeypatch, db):  # noqa: F811
    """`test_web_auth.site`와 같은 서버에서 파일 설정을 빼고 공용 DB만 줬다."""
    gh = FakeGitHub()
    for module in (wa, wh):
        monkeypatch.setattr(module, "Database", lambda url: db)
    _start(monkeypatch, gh)
    monkeypatch.setattr(api, "BACKEND", wb.make_backend({"SERVER_GUARD_WEB_BACKEND": "engine"}))
    return gh, tmp_path / "web.db"


def _start(monkeypatch, gh):
    env = _env("", SERVER_GUARD_DB="shared", SERVER_GUARD_WEB_DB=None)
    monkeypatch.setattr(api, "HISTORY", wh.HistoryStore.from_env(env))
    monkeypatch.setattr(api, "AUTH", wa.WebAuth.from_env(env, github=gh))


# 파일로 하던 로그인 시험을 고치지 않고 파일 없이 한 번 더 돌린다. 파일의 표를 직접 여는 시험은 뺀다
_OPENS = _OPENS_THE_FILE | {"test_an_allowed_user_logs_in_and_nothing_secret_is_stored", "test_a_user_outside_the_allow_list_gets_no_session"}
globals().update({name: test for name, test in vars(file_tests).items() if name.startswith("test_")
                  and "site" in inspect.signature(test).parameters and name not in _OPENS})


def _count(database, table):
    with database.transaction() as tx:
        return tx.one(f"SELECT COUNT(*) AS n FROM {table}")["n"]


def test_a_person_works_and_the_server_restarts_without_a_file(site, tmp_path, monkeypatch, db):  # noqa: F811
    gh, web = site
    a, b = browser(), browser()
    login(a, gh), login(b, gh, B)
    plan = design(a)["plan_id"]
    assert [_count(db, table) for table in ("users", "sessions", "plan_owners")] == [2, 2, 1] and _count(db, "history") > 0
    _start(monkeypatch, gh)                                          # 다시 켜도 로그인과 기록이 남는다
    assert me(a)["user"]["login"] == A[1]
    assert any(row["plan_id"] == plan for row in a.get("/api/history").json()["items"])
    assert all(row["plan_id"] != plan for row in b.get("/api/history").json()["items"])
    a.post("/api/auth/logout")
    assert a.get("/api/history").status_code == 401 and b.get("/api/history").status_code == 200
    assert not web.exists()


def test_a_stranger_gets_no_session_without_a_file(site, db):  # noqa: F811
    gh, web = site
    c = browser()
    assert "login=denied" in login(c, gh, STRANGER).headers["location"]
    assert me(c)["user"] is None and _count(db, "sessions") == 0 and not web.exists()


def test_the_change_notices_are_kept_without_a_file(site, monkeypatch, db):  # noqa: F811
    for name, value in _env("", SERVER_GUARD_DB="shared").items():
        monkeypatch.setenv(name, value)
    monkeypatch.delenv("SERVER_GUARD_WEB_DB")
    assert store_from_env()._database is db


def test_one_of_the_two_places_is_required(tmp_path):
    with pytest.raises(wa.AuthConfigError, match="SERVER_GUARD_WEB_DB.*SERVER_GUARD_DB"):
        wa.WebAuth.from_env(_env("", SERVER_GUARD_WEB_DB=None))
    assert wa.WebAuth.from_env(_env(tmp_path / "web.db")).path == tmp_path / "web.db"          # 공용 DB 설정이 없으면 지금처럼 파일


def test_a_shared_db_without_tables_stops_the_server(tmp_path):
    with pytest.raises(wa.AuthConfigError, match="SERVER_GUARD_DB") as refused:
        wa.WebAuth.from_env(_env("", SERVER_GUARD_WEB_DB=None, SERVER_GUARD_DB=f"sqlite:///{tmp_path / 'none.db'}"))
    assert str(tmp_path) not in str(refused.value)


def test_the_org_file_does_not_need_a_login_file(site, tmp_path):
    with closing(sqlite3.connect(tmp_path / "org.db")) as source, source:
        source.executescript(org_access._SCHEMA)
    assert org_access.install(FastAPI(), auth=api.AUTH, mode="engine", rows_for=None, env={org_access.ENV_DB: str(tmp_path / "org.db")})


# ── 서버를 멈추기 전에 옮기지 않은 것 확인하기(`--check`) ──
def _history(number):
    return ("history", (number, "2026-07-29T00:00:00+00:00", "analyze", "mock", "p", "plan-1", "done", "", ALICE))


def test_the_check_counts_only_what_would_disappear(db, tmp_path):  # noqa: F811
    web = _web(tmp_path, [_plan_owner(), _history(1), _history(2)])
    none = dict.fromkeys(("plan_owners", "history", "ops_watches", "ops_notices", "ops_history"), 0)
    assert not_moved(db, web) == {**none, "plan_owners": 1, "history": 2}
    migrate(db, web)
    assert not_moved(db, web) == none
    now = datetime(2027, 1, 8, tzinfo=timezone.utc)
    SharedPlanOwners(db).set_owner("plan-2", ALICE, "alice", now)   # 옮긴 뒤 공용 DB에 새로 생긴 것은 세지 않는다
    assert not_moved(db, web) == none
    with closing(sqlite3.connect(web)) as source, source:            # 파일로 되돌린 동안 생긴 것
        source.execute("INSERT INTO plan_owners VALUES ('plan-3', ?, '2027-01-08')", (ALICE,))
    assert not_moved(db, web)["plan_owners"] == 1
    add_plans(db, web)
    assert not_moved(db, web) == none
    with db.transaction() as tx:                                     # 주인이 다르면 웹 DB의 주인은 열지 못한다
        tx.insert("users", github_id=BOB, revoke_epoch=0, link_version=0)
        tx.execute("UPDATE plan_owners SET github_id = ? WHERE plan_id = 'plan-1'", (BOB,))
    assert not_moved(db, web)["plan_owners"] == 1


def test_the_check_counts_a_record_made_under_the_same_number(db, tmp_path):  # noqa: F811
    """파일로 되돌린 동안 생긴 작업 기록은 그사이 공용 DB에 생긴 기록과 번호가 겹칠 수 있다."""
    web = _web(tmp_path, [_plan_owner(), _history(1)])
    migrate(db, web)
    with closing(sqlite3.connect(web)) as source, source:
        source.execute("UPDATE history SET project = 'other' WHERE id = 1")
    assert not_moved(db, web)["history"] == 1


def test_the_check_counts_watches_whose_owner_is_only_in_the_shared_db(db, tmp_path):  # noqa: F811
    """#633을 쓰던 서버: 계획의 주인은 공용 DB에, 감시 대상과 이력은 웹 DB에 남는다. 번호가 겹친 다른 이력도 센다."""
    web = _web(tmp_path, [])
    ow.OpsWatchStore(web)
    SharedPlanOwners(db).set_owner("plan-1", ALICE, "alice", datetime(2027, 1, 8, tzinfo=timezone.utc))
    with closing(sqlite3.connect(web)) as source, source:
        columns = ["user_id", *db_migrate._COLUMNS["ops_watches"].split()]
        values = dict(watch_id="w1", plan_id="plan-1", user_id=f"github:{ALICE}", repo="o/r", branch="main", state="active", is_public=1, last_seen_sha="a" * 40,
                      deployed_sha="a" * 40, baseline_sha="a" * 40, baseline_result="{}", revision=0)
        source.execute(f"INSERT INTO ops_watches ({', '.join(columns)}) VALUES ({','.join('?' * len(columns))})",
                       [values.get(name) for name in columns])
        source.execute("INSERT INTO ops_history VALUES (1, 'w1', ?, ?, '2027-01-08', '{}')", ("a" * 40, "b" * 40))
    left = not_moved(db, web)
    assert (left["ops_watches"], left["ops_history"]) == (1, 1)
    add_records(db, web)
    assert not any(not_moved(db, web).values())
    with closing(sqlite3.connect(web)) as source, source:
        source.execute("UPDATE ops_history SET sha = ?", ("c" * 40,))
    assert not_moved(db, web)["ops_history"] == 1


def test_the_check_does_not_create_or_lock_the_target(tmp_path, capsys):
    web, target = _web(tmp_path, []), tmp_path / "cpc.db"
    env, args = {"SERVER_GUARD_DB": f"sqlite:///{target}"}, ["--web", str(web), "--check"]
    assert db_migrate.main(args, env) == 1 and not target.exists()               # 주소를 잘못 적어도 빈 파일이 생기지 않는다
    Database(env["SERVER_GUARD_DB"]).initialize_schema()
    with closing(sqlite3.connect(target, isolation_level=None)) as running:
        running.execute("BEGIN IMMEDIATE")                                       # 서버가 쓰는 중이어도 기다리지 않고 읽는다
        capsys.readouterr()
        assert db_migrate.main(args, env) == 0


def test_the_check_command_changes_nothing(tmp_path, capsys):
    web, target = _web(tmp_path, [_plan_owner()]), tmp_path / "cpc.db"
    env, args = {"SERVER_GUARD_DB": f"sqlite:///{target}"}, ["--web", str(web), "--check"]
    assert db_migrate.main(args, env) == 1 and "이전 실패" in capsys.readouterr().err       # 공용 DB에 표가 없다
    shared = Database(env["SERVER_GUARD_DB"])
    shared.initialize_schema()
    with shared.transaction() as tx:
        tx.insert("users", github_id=ALICE, login="alice", revoke_epoch=0, link_version=0)
    now = datetime.now(timezone.utc)
    SharedLogins(shared).save("token", "", ALICE, "alice", now, now.replace(year=now.year + 1))
    before = web.read_bytes(), target.read_bytes()
    assert db_migrate.main(args, env) == 1
    assert "옮기지 않은 행 1개" in capsys.readouterr().err
    assert (web.read_bytes(), target.read_bytes()) == before and _count(shared, "sessions") == 1
    with pytest.raises(SystemExit):
        db_migrate.main([*args, "--add-plans"], env)


def test_a_file_made_while_using_the_shared_db_can_be_checked(db, tmp_path):  # noqa: F811
    """처음부터 공용 DB를 쓴 서버의 파일에는 로그인 표만 있고 작업 기록 표가 없다."""
    wa.WebAuth(enabled=True, db_path=tmp_path / "web.db", plans=SharedPlanOwners(db), logins=SharedLogins(db))
    assert not any(not_moved(db, tmp_path / "web.db").values())
