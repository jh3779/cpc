"""작업 기록과 운영 변경 알림을 공용 DB에 적기, 옮기기, 비교. SQLite는 늘, MySQL은 `SERVER_GUARD_TEST_MYSQL_URL`이 있으면 돈다."""
import inspect
import json
import os
import sqlite3
import subprocess
import sys
import threading
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

import pytest

import test_ops_bot_windows as bot_tests
import test_ops_connect as connect_tests
import test_ops_watch as watch_tests
from server_guard import ops_watch as ow, web_auth as wa, web_history as wh
from server_guard.db import Database, Duplicate
from server_guard.db_migrate import add_plans, add_records, compare, main, migrate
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

    def respond(self, watch_id, notice_id, action, reason, user_id):
        return super().respond(watch_id, notice_id, action, reason, f"github:{ALICE}" if user_id in ("u1", "owner") else user_id)

    def _connect(self):
        return _Peek(self._database)


@pytest.fixture
def store(db):  # noqa: F811
    return _Store(database=db)


@pytest.fixture
def ops(store):
    return store


# 위의 저장소로 다시 만들어진다
client, source, connect_web, watch_web = bot_tests.client, connect_tests.source, connect_tests.web, watch_tests.web


@pytest.fixture
def web(request, store):
    return request.getfixturevalue("watch_web" if request.node.name.partition("[")[0].endswith("test_ops_watch") else "connect_web")


# 파일로 하던 시험을 고치지 않고 공용 DB로 한 번 더 돌린다. 파일을 직접 여는 두 시험은 아래에 따로 둔다.
_OPENS_THE_FILE = {"test_a_response_survives_a_reload_and_does_not_move_the_baseline", "test_evidence_lines_are_not_stored"}
globals().update({f"{name}__{module.__name__}": test for module in (watch_tests, connect_tests, bot_tests)
                  for name, test in vars(module).items() if name.startswith("test_") and name not in _OPENS_THE_FILE
                  and {"store", "ops", "client", "web"} & set(inspect.signature(test).parameters)})


def _run(database, statement, params=()):
    with database.transaction() as tx:
        tx.execute(statement, params)


def _all(database, table):
    with database.transaction() as tx:
        return tx.all(f"SELECT * FROM {table}")


def _people(database):
    with database.transaction() as tx:
        for number in (ALICE, BOB):
            tx.insert("users", github_id=number, revoke_epoch=0, link_version=0)


def _at_once(count, work):
    gate, results = threading.Barrier(count), []

    def run(number):
        gate.wait()
        try:
            results.append(work(number))
        except Exception as error:
            results.append(type(error).__name__)
    threads = [threading.Thread(target=run, args=(number,)) for number in range(count)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    return results


# --- 작업 기록 ---

def test_history_is_kept_per_person(db):  # noqa: F811
    _people(db)
    history = wh.HistoryStore(database=db)
    history.record("design", mode="mock", project="쇼핑몰", plan_id="p1", status="ready", detail={"a": 1}, github_id=ALICE)
    history.record("design", mode="mock", project="남의 것", plan_id="p2", github_id=BOB)
    history.record("analysis", mode="mock", project="주인 없음")
    mine = wh.HistoryStore(database=db).recent(owner=ALICE, owned_only=True)
    assert [(row["project"], row["plan_id"], row["detail"]) for row in mine] == [("쇼핑몰", "p1", {"a": 1})]
    assert [row["project"] for row in history.recent()] == ["주인 없음", "남의 것", "쇼핑몰"]
    assert not history.last_error


@pytest.mark.parametrize("who", [ALICE, None])
def test_the_same_result_is_recorded_once_even_at_the_same_time(db, who):  # noqa: F811
    _people(db)
    history = wh.HistoryStore(database=db)

    def write(status="done"):
        history.record("cleanup_result", mode="mock", plan_id="p1", status=status, once=True, github_id=who)
    if who:
        _at_once(6, lambda _: write())
    else:
        write(), write()
    assert len(_all(db, "history")) == 1 and not history.last_error
    write("failed"), write()
    assert [row["status"] for row in history.recent()] == ["done", "failed", "done"]


def test_the_same_result_of_another_person_is_still_recorded(db):  # noqa: F811
    _people(db)
    history = wh.HistoryStore(database=db)
    for who in (ALICE, BOB, None):
        history.record("cleanup_result", mode="mock", plan_id="p1", status="done", once=True, github_id=who)
    assert [row["github_id"] for row in _all(db, "history")] == [ALICE, BOB, None]


def test_deployments_are_named_by_the_owners_own_design(db):  # noqa: F811
    _people(db)
    history = wh.HistoryStore(database=db)
    for who, name in ((ALICE, "앨리스"), (BOB, "밥"), (None, "주인 없음")):
        history.record("design", mode="mock", project=name, plan_id="p1", github_id=who)
        history.record("deploy", mode="mock", plan_id="p1", status="created", detail={"created": ["i-1"]}, github_id=who)
    assert [event.project for event in history.deployment_events()] == ["앨리스", "밥", "주인 없음"]
    assert [event.project for event in history.deployment_events(owner=BOB, owned_only=True)] == ["밥"]


def test_a_lost_database_does_not_stop_the_work_or_show_the_address(db, monkeypatch, capsys):  # noqa: F811
    history = wh.HistoryStore(database=db)

    def lost(*_a, **_k):
        raise RuntimeError("mysql://cpc:secret@db.example/cpc")
    monkeypatch.setattr(db, "transaction", lost)
    history.record("design", mode="mock", plan_id="p1")
    assert history.recent() == [] and history.missed_writes == 1
    with pytest.raises(wh.HistoryReadError) as unread:
        history.deployment_events()
    with pytest.raises(wh.HistoryConfigError) as refused:
        wh.HistoryStore(database=db)
    shown = history.last_error + str(unread.value) + str(refused.value) + "".join(capsys.readouterr())
    assert "RuntimeError" in shown and "secret" not in shown and "db.example" not in shown


def test_a_server_without_the_tables_does_not_start(empty):  # noqa: F811
    with pytest.raises(wh.HistoryConfigError):
        wh.HistoryStore(database=empty)


def test_only_a_server_with_login_uses_the_shared_database(db, tmp_path, monkeypatch):  # noqa: F811
    from server_guard import ops_watch_api
    path = tmp_path / "web.db"
    env = {wh.ENV_WEB_DB: str(path), "SERVER_GUARD_DB": "shared"}
    monkeypatch.setattr(wh, "Database", lambda url: db)
    monkeypatch.delenv(wa.ENV_AUTH, raising=False)
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    alone = wh.HistoryStore.from_env(env)
    alone.record("design", mode="mock", plan_id="p1")
    assert ops_watch_api.store_from_env()._database is None and not _all(db, "history") and len(alone.recent()) == 1
    monkeypatch.setenv(wa.ENV_AUTH, "github")
    shared = wh.HistoryStore.from_env({**env, wa.ENV_AUTH: "github"})
    assert ops_watch_api.store_from_env()._database is db and shared.recent() == []
    shared.record("design", mode="mock", plan_id="p2")
    assert len(alone.recent()) == 1 and len(_all(db, "history")) == 1


# --- 운영 변경 알림 ---

def port(value):
    return record(port=f("confirmed", value))


def _notice(store, plan="plan-1"):
    watch = watch_tests.register(store, plan)
    store.apply_analysis(watch, B, port(9000))
    return watch, store.view(plan)["notices"][0]["notice_id"]


def test_a_response_is_kept_with_the_number_of_the_person(store, db):  # noqa: F811
    watch, notice = _notice(store)
    SharedPlanOwners(db).set_owner("plan-2", BOB, "bob", NOW)
    store.respond(watch, notice, "hold", "다음 주에", f"github:{BOB}")
    again = ow.OpsWatchStore(database=db).view("plan-1")
    assert (again["notices"][0]["response"], again["notices"][0]["reason"], again["watch"]["baseline_sha"]) == ("hold", "다음 주에", A)
    assert [row["responded_by_github_id"] for row in _all(db, "ops_notices")] == [BOB]


def test_evidence_lines_do_not_reach_the_shared_database(store, db):  # noqa: F811
    watch_tests.register(store, result=record(port=f("confirmed", 8000, evidence=[{"path": "secret/place.py", "line_start": 1, "line_end": 1}])))
    assert "secret/place.py" not in str(_all(db, "ops_watches"))


def test_the_same_plan_registered_at_the_same_time_makes_one_watch(store, db):  # noqa: F811
    SharedPlanOwners(db).set_owner("plan-1", ALICE, "alice", NOW)

    def register(_):
        return ow.OpsWatchStore(database=db).register(plan_id="plan-1", user_id="", repo="owner/name", branch="main", baseline_sha=A, result=record())
    ids = _at_once(6, register)
    assert len(set(ids)) == 1 and [row["watch_id"] for row in _all(db, "ops_watches")] == ids[:1]


def test_the_same_analysis_at_the_same_time_makes_one_notice(store, db):  # noqa: F811
    watch = watch_tests.register(store)
    assert _at_once(6, lambda _: store.apply_analysis(watch, B, port(9000))) == [None] * 6
    assert [row["status"] for row in _all(db, "ops_notices")] == ["open"] and len(_all(db, "ops_history")) == 1


def test_a_confirm_and_a_new_analysis_at_the_same_time_do_not_lose_the_change(store):
    """「확인」이 새 분석보다 늦게 저장되면 거부되고, 먼저 저장되면 새 분석을 새 기준과 비교한다."""
    for number in range(8):
        plan = f"plan-{number}"
        watch, _ = _notice(store, plan)
        seen = store.view(plan)["watch"]["revision"]
        results = _at_once(2, lambda n: store.acknowledge(watch, B, seen) if n else store.apply_analysis(watch, "c" * 40, port(9001)))
        view = store.view(plan)
        assert view["watch"]["baseline_sha"] == (A if "Conflict" in results else B)
        assert len(view["notices"]) == 1 and view["watch"]["latest_sha"] == "c" * 40


# --- 옮기기와 비교 ---

def _old_file(tmp_path, *, owner=True):
    """로그인을 켜고 파일을 쓰던 서버가 남긴 파일."""
    path = tmp_path / "web.db"
    history = wh.HistoryStore(path)
    with closing(sqlite3.connect(path)) as source, source:
        source.executescript(";".join(wa._SCHEMA))
        source.execute("INSERT INTO users VALUES (?, 'alice', ?, ?)", (ALICE, NOW.isoformat(), NOW.isoformat()))
        if owner:
            source.execute("INSERT INTO plan_owners VALUES ('plan-1', ?, ?)", (ALICE, NOW.isoformat()))
    history.record("design", mode="mock", project="쇼핑몰", plan_id="plan-1", github_id=ALICE)
    old = ow.OpsWatchStore(path)
    watch, notice = _notice(old)
    old.respond(watch, notice, "hold", "다음 주에", f"github:{ALICE}")
    return path, old


def test_watches_notices_and_changes_are_moved_and_compared(db, tmp_path):  # noqa: F811
    path, old = _old_file(tmp_path)
    report = migrate(db, path)
    assert report["copied"] == {"users": 1, "plan_owners": 1, "history": 1, "ops_watches": 1, "ops_notices": 1, "ops_history": 1}
    moved = ow.OpsWatchStore(database=db)
    assert moved.view("plan-1") == old.view("plan-1")
    assert _all(db, "ops_notices")[0]["responded_by_github_id"] == ALICE
    assert all(not any(counts[name] for name in ("missing", "different", "extra")) for counts in compare(db, path).values())
    watch = moved.view("plan-1")["watch"]["watch_id"]
    moved.apply_analysis(watch, "c" * 40, port(9001))                 # 옮긴 번호 뒤에 새 행이 이어진다
    assert len(moved.view("plan-1")["history"]) == 2


@pytest.mark.parametrize(("statement", "table", "kind"), [
    ("UPDATE history SET status = 'x'", "history", "different"),
    ("UPDATE ops_notices SET reason = 'x'", "ops_notices", "different"),
    ("UPDATE ops_notices SET responded_by_github_id = NULL", "ops_notices", "different"),
    ("DELETE FROM ops_history", "ops_history", "missing"),
    ("INSERT INTO oauth_states (state_hash, expires_at) VALUES ('new', 'x')", "oauth_states", "extra"),
])
def test_the_comparison_finds_one_wrong_row(db, tmp_path, statement, table, kind):  # noqa: F811
    path, _ = _old_file(tmp_path)
    migrate(db, path)
    _run(db, statement)
    wrong = {(name, what): count for name, counts in compare(db, path).items() for what, count in counts.items() if what != "source" and count}
    assert wrong == {(table, kind): 1}


def test_the_compare_command_says_whether_the_rows_match(tmp_path, capsys):
    path, _ = _old_file(tmp_path)
    env = {"SERVER_GUARD_DB": f"sqlite:///{tmp_path / 'new.db'}"}
    assert main(["--web", str(path)], env) == 0
    assert main(["--web", str(path), "--compare"], env) == 0
    _run(Database(env["SERVER_GUARD_DB"]), "UPDATE history SET project = 'x'")
    capsys.readouterr()
    assert main(["--web", str(path), "--compare"], env) == 1
    out = capsys.readouterr()
    assert json.loads(out.out)["history"]["different"] == 1 and "쇼핑몰" not in out.out + out.err


def test_a_watch_without_a_plan_owner_stays_in_the_file_and_is_reported(db, tmp_path):  # noqa: F811
    path, _ = _old_file(tmp_path, owner=False)
    report = migrate(db, path)
    assert report["ops_plans_without_owner_row"] == ["plan-1"] and not _all(db, "ops_watches") and not _all(db, "ops_notices")
    assert not any(counts["missing"] for counts in compare(db, path).values())


def test_a_watch_without_the_first_deployed_commit_stops_the_move(db, tmp_path):  # noqa: F811
    path, _ = _old_file(tmp_path)
    with closing(sqlite3.connect(path)) as source, source:            # 이 칸이 생기기 전에 만든 파일을 새 서버가 한 번 연 모양
        source.execute("ALTER TABLE ops_watches DROP COLUMN deployed_sha")
    ow.OpsWatchStore(path)
    with pytest.raises(RuntimeError, match="deployed_sha"):
        migrate(db, path)
    assert not _all(db, "users")
    assert add_plans(db, path)["added_plans"] == 1                    # 계획만 더하는 일은 막지 않는다


def test_a_history_without_an_owner_must_stay_without_one(db, tmp_path):  # noqa: F811
    """로그인 전에 만든 파일에는 주인 칸이 없다. 옮긴 뒤 주인이 붙었으면 그 사람의 화면에 보인다."""
    path, _ = _old_file(tmp_path)
    with closing(sqlite3.connect(path)) as source, source:
        source.execute("ALTER TABLE history DROP COLUMN github_id")
    migrate(db, path)
    assert compare(db, path)["history"] == {"source": 1, "missing": 0, "different": 0, "extra": 0}
    _run(db, "UPDATE history SET github_id = ?", (ALICE,))
    assert compare(db, path)["history"]["different"] == 1


def test_an_old_watch_table_does_not_stop_adding_plans(tmp_path):
    path, _ = _old_file(tmp_path)
    env = {"SERVER_GUARD_DB": f"sqlite:///{tmp_path / 'new.db'}"}
    assert main(["--web", str(path)], env) == 0
    with closing(sqlite3.connect(path)) as source, source:            # 이전 버전으로 돌린 서버의 파일. 새 서버가 아직 열지 않았다
        source.execute("ALTER TABLE ops_watches DROP COLUMN deployed_sha")
        source.execute("INSERT INTO plan_owners VALUES ('plan-2', ?, ?)", (ALICE, NOW.isoformat()))
    assert main(["--web", str(path), "--add-plans"], env) == 0
    assert {row["plan_id"] for row in _all(Database(env["SERVER_GUARD_DB"]), "plan_owners")} == {"plan-1", "plan-2"}
    assert main(["--web", str(path), "--compare"], env) == 1


def _upgraded_from_633(db, tmp_path):
    """#633으로 옮긴 뒤 계속 쓴 모양: 새 계획은 공용 DB에만, 작업 기록과 감시 대상은 파일에만 쌓였다."""
    path, old = _old_file(tmp_path)
    migrate(db, path)
    for table in ("ops_history", "ops_notices", "ops_watches"):
        _run(db, f"DELETE FROM {table}")
    SharedPlanOwners(db).set_owner("plan-2", BOB, "bob", NOW)
    wh.HistoryStore(path).record("deploy", mode="mock", project="쇼핑몰", plan_id="plan-2", github_id=BOB)
    watch_tests.register(old, "plan-2")
    return path, old


def test_records_left_in_the_file_are_added_when_upgrading(db, tmp_path):  # noqa: F811
    path, old = _upgraded_from_633(db, tmp_path)
    assert add_records(db, path) == {"added": {"history": 1, "ops_watches": 2, "ops_notices": 1, "ops_history": 1},
                                     "already_there": {"history": 1, "ops_watches": 0, "ops_notices": 0, "ops_history": 0},
                                     "ops_plans_without_owner_row": []}
    moved = ow.OpsWatchStore(database=db)
    assert [moved.view(plan) for plan in ("plan-1", "plan-2")] == [old.view(plan) for plan in ("plan-1", "plan-2")]
    assert [row["plan_id"] for row in wh.HistoryStore(database=db).recent(owner=BOB, owned_only=True)] == ["plan-2"]
    assert not any(add_records(db, path)["added"].values())           # 다시 실행해도 같다


@pytest.mark.parametrize(("statement", "message"), [
    ("UPDATE history SET status = 'x'", "history"), ("DELETE FROM plan_owners WHERE plan_id = 'plan-1'", "--add-plans"),
])
def test_nothing_is_added_when_the_shared_database_differs(db, tmp_path, statement, message):  # noqa: F811
    path, _ = _upgraded_from_633(db, tmp_path)
    _run(db, statement)
    with pytest.raises(RuntimeError, match=message):
        add_records(db, path)
    assert not _all(db, "ops_watches") and len(_all(db, "history")) == 1


def test_the_upgrade_allows_only_one_watch_for_a_plan(db, tmp_path):  # noqa: F811
    """#633까지의 표에는 이 조건이 없다."""
    path, _ = _upgraded_from_633(db, tmp_path)
    if db.mysql:
        _run(db, "CREATE INDEX plain ON ops_watches (plan_id)")       # 외래 키에 색인이 있어야 조건을 뗄 수 있다
        _run(db, "ALTER TABLE ops_watches DROP INDEX uq_ops_watches_plan_id")
    else:
        with db.transaction() as tx:
            made = tx.one("SELECT sql FROM sqlite_master WHERE name = 'ops_watches'")["sql"]
            old = made.replace("CONSTRAINT uq_ops_watches_plan_id UNIQUE (plan_id),", "")
            assert old != made
            tx.execute("DROP TABLE ops_watches")
            tx.execute(old)
    add_records(db, path)
    add_records(db, path)
    copy = {**_all(db, "ops_watches")[0], "watch_id": "another"}
    with pytest.raises(Duplicate), db.transaction() as tx:
        tx.insert("ops_watches", **copy)


def test_loading_the_server_does_not_stop_the_watches(tmp_path):
    """설치 전에 새 판을 불러와 보기만 할 때(`deploy/oci/install.sh`) 떠 있는 서버의 감시가 멈추면 안 된다. 켜면 멈춘다."""
    url = f"sqlite:///{tmp_path / 'shared.db'}"
    database = Database(url)
    database.initialize_schema()
    _Store(database=database).register(plan_id="plan-1", user_id="u1", repo="o/r", branch="main", baseline_sha=A, result=port(8000), backend="engine")
    env = {**os.environ, "PYTHONPATH": str(Path(ow.__file__).parents[1]), "SERVER_GUARD_DB": url, "SERVER_GUARD_WEB_DB": str(tmp_path / "check.db"), "SERVER_GUARD_WEB_BACKEND": "engine",
           "SERVER_GUARD_WEB_AUTH": "github", "SERVER_GUARD_WEB_PUBLIC_URL": "https://cpc.example.com", "SERVER_GUARD_GITHUB_CLIENT_ID": "x",
           "SERVER_GUARD_GITHUB_CLIENT_SECRET": "x", "SERVER_GUARD_ALLOWED_GITHUB_IDS": "1"}

    def state_after(code):
        subprocess.run([sys.executable, "-c", code], env=env, check=True, capture_output=True, timeout=60)
        return _all(database, "ops_watches")[0]["state"]
    load = "from server_guard import api; assert api.AUTH.enabled"
    assert state_after(load) == "active"
    assert state_after(load + "\nfrom fastapi.testclient import TestClient\nwith TestClient(api.app): pass") == "closed"
