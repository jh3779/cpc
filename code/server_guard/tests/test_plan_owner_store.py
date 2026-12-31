"""계획 주인을 공용 DB에 적기. SQLite는 늘, MySQL은 `SERVER_GUARD_TEST_MYSQL_URL`이 있으면 돈다."""
import sqlite3
import threading
from contextlib import closing
from datetime import datetime, timedelta, timezone

import pytest

from server_guard import web_auth as wa
from server_guard.db import Database, Duplicate
from server_guard.db_migrate import add_plans, main, migrate
from server_guard.plan_owner_store import PlanOwnerRefused, SharedPlanOwners
from test_db import db, empty  # noqa: F401 — pytest가 쓰는 fixture

NOW = datetime(2027, 1, 8, 9, tzinfo=timezone(timedelta(hours=9)))
AT = "2027-01-08T00:00:00+00:00"
ALICE, BOB = 101, 102
MINE = dict(member_id="m-alice", cloud_account_id="acc")


@pytest.fixture
def org(db):  # noqa: F811
    with db.transaction() as tx:
        for github_id in (ALICE, BOB):
            tx.insert("users", github_id=github_id, revoke_epoch=0, link_version=0)
        for name, account in (("org", "acc"), ("other", "acc-other")):
            tx.insert("institutions", institution_id=name)
            tx.insert("cloud_accounts", cloud_account_id=account, institution_id=name, connection_version=1)
            for team in ("t1", "t2"):
                tx.insert("teams", team_id=f"{name}-{team}", institution_id=name, admin_generation=0, approver_set_version=0)
        for member, name, github_id, status in (("m-alice", "org", ALICE, "active"), ("m-bob", "org", BOB, "active"),
                                                ("m-alice-other", "other", ALICE, "active")):
            tx.insert("members", member_id=member, institution_id=name, github_id=github_id, status=status, membership_version=1)
        tx.insert("enrollments", enrollment_id="e-old", member_id="m-alice", team_id="org-t2")               # 끝난 소속
        tx.insert("enrollments", enrollment_id="e-now", member_id="m-alice", team_id="org-t1", active_member_id="m-alice")
    return db


def _set(database, plan_id="p1", github_id=ALICE, login="alice", now=NOW, **org_plan):
    SharedPlanOwners(database).set_owner(plan_id, github_id, login, now, **org_plan)


def _all(database, table="plan_owners"):
    with database.transaction() as tx:
        return tx.all(f"SELECT * FROM {table}")


def _run(database, statement):
    with database.transaction() as tx:
        tx.execute(statement)


def test_a_plan_is_recorded_with_its_person(db):  # noqa: F811
    _set(db)
    assert _all(db) == [dict(plan_id="p1", github_id=ALICE, created_at=AT, member_id=None, team_id=None, cloud_account_id=None, is_migrated=0)]
    user, = _all(db, "users")
    assert (user["github_id"], user["login"], user["first_seen"], user["last_seen"]) == (ALICE, "alice", None, None)   # 로그인 시각은 모른다
    owners = SharedPlanOwners(db)
    assert owners.owns(ALICE, "p1") and not owners.owns(BOB, "p1") and not owners.owns(ALICE, "p2") and not owners.owns(ALICE, "p1 ")


def test_a_known_person_keeps_the_rest_of_the_row(db):  # noqa: F811
    with db.transaction() as tx:
        tx.insert("users", github_id=ALICE, login="old-name", first_seen="2026-01-01", last_seen="2026-01-02", revoke_epoch=3, link_version=4)
    _set(db)
    user, = _all(db, "users")
    assert (user["login"], user["first_seen"], user["last_seen"], user["revoke_epoch"], user["link_version"]) == ("alice", "2026-01-01", "2026-01-02", 3, 4)


def test_an_org_plan_takes_the_team_of_that_moment(org):
    _set(org, **MINE)
    row, = _all(org)
    assert (row["member_id"], row["cloud_account_id"], row["team_id"]) == ("m-alice", "acc", "org-t1")
    _run(org, "UPDATE enrollments SET team_id = 'org-t2' WHERE enrollment_id = 'e-now'")
    _set(org, now=NOW + timedelta(days=1), **MINE)
    assert _all(org) == [row]                            # 팀을 옮겨도 계획의 팀은 그대로다


def test_a_member_without_a_team_leaves_it_empty(org):
    _set(org, github_id=BOB, login="bob", member_id="m-bob", cloud_account_id="acc")
    assert _all(org)[0]["team_id"] is None


@pytest.mark.parametrize("wrong", [
    dict(member_id="m-bob", cloud_account_id="acc"),                 # 다른 사람의 회원 번호
    dict(member_id="m-alice", cloud_account_id="acc-other"),         # 다른 기관의 계정
    dict(member_id="m-alice-other", cloud_account_id="acc"),         # 본인이지만 다른 기관의 회원 번호
    dict(member_id="nobody", cloud_account_id="acc"),
    dict(member_id="m-alice", cloud_account_id="nothing"),
    dict(member_id="m-alice ", cloud_account_id="acc"),              # MySQL은 끝의 빈칸을 무시하고 찾는다
    dict(member_id="m-alice", cloud_account_id="acc "),
])
def test_a_plan_that_does_not_belong_together_is_not_saved(org, wrong):
    before = _all(org, "users")
    with pytest.raises(PlanOwnerRefused):
        _set(org, **wrong)
    assert _all(org) == [] and _all(org, "users") == before


@pytest.mark.parametrize("status", ["'inactive'", "NULL"])
def test_a_member_who_is_not_active_cannot_record_or_repeat_a_plan(org, status):
    _set(org, **MINE)
    _run(org, f"UPDATE members SET status = {status} WHERE member_id = 'm-alice'")
    for plan_id in ("p1", "p2"):
        with pytest.raises(PlanOwnerRefused):
            _set(org, plan_id, **MINE)
    assert len(_all(org)) == 1


@pytest.mark.parametrize("half", [dict(member_id="m-alice"), dict(cloud_account_id="acc")])
def test_member_and_account_come_together(org, half):
    with pytest.raises(ValueError):
        _set(org, **half)
    assert _all(org) == []


def test_a_recorded_plan_is_never_changed(org):
    with org.transaction() as tx:
        tx.insert("cloud_accounts", cloud_account_id="acc-2", institution_id="org", connection_version=1)
    _set(org, **MINE)
    _set(org, "p2")
    before = _all(org)
    for plan_id, change in (("p1", dict(github_id=BOB, login="bob")), ("p1", {}), ("p1", dict(member_id="m-alice", cloud_account_id="acc-2")),
                            ("p1", dict(github_id=BOB, login="bob", member_id="m-bob", cloud_account_id="acc")), ("p2", MINE)):
        with pytest.raises(PlanOwnerRefused):
            _set(org, plan_id, **change)
    _set(org, "p2", now=NOW + timedelta(days=1))
    assert _all(org) == before


@pytest.mark.parametrize("people", [(ALICE, ALICE), (ALICE, BOB)])
def test_first_plans_at_the_same_time(db, people):  # noqa: F811
    """같은 사람이면 둘 다 성공하고, 다른 사람이면 한 사람만 주인이 된다."""
    gate, results = threading.Barrier(len(people) * 3), []

    def work(github_id):
        gate.wait()
        try:
            _set(db, github_id=github_id, login=str(github_id))
            results.append(github_id)
        except Exception as error:
            results.append(type(error))
    threads = [threading.Thread(target=work, args=(p,)) for p in people * 3]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    row, = _all(db)
    assert results.count(row["github_id"]) == (6 if people[0] == people[1] else 3)
    assert set(results) <= {row["github_id"], PlanOwnerRefused}


class _Failing:
    """처음 몇 번은 정해 둔 오류를 내고, 그 뒤에는 원래 DB를 그대로 쓴다."""

    def __init__(self, database, *errors):
        self._database, self._errors, self.mysql = database, list(errors), database.mysql

    def transaction(self):
        if self._errors:
            raise self._errors.pop(0)
        return self._database.transaction()


def test_a_deadlock_is_tried_again_but_another_error_is_not(db):  # noqa: F811
    _set(_Failing(db, *[RuntimeError(1213, "Deadlock found")] * 2, Duplicate("users")))
    assert len(_all(db)) == 1
    with pytest.raises(RuntimeError, match="gone"):
        _set(_Failing(db, RuntimeError(2006, "gone")), "p2")
    with pytest.raises(RuntimeError, match="Deadlock"):              # 끝없이 되풀이하지 않는다
        _set(_Failing(db, *[RuntimeError(1213, "Deadlock found")] * 9), "p2")
    assert len(_all(db)) == 1


def test_a_leaver_is_not_recorded_while_leaving(org):
    """소속 회수가 저장되기 전에 온 요청은 회수가 끝난 뒤의 값으로 거절된다(MySQL). SQLite는 쓰기가 한 줄로 선다."""
    if not org.mysql:
        pytest.skip("행 잠금은 MySQL에서만 본다")
    results = []

    def work():
        try:
            _set(org, **MINE)
        except Exception as error:
            results.append(type(error))
    with org.transaction() as tx:
        tx.execute("UPDATE members SET status = 'inactive' WHERE member_id = 'm-alice'")
        thread = threading.Thread(target=work)
        thread.start()
        thread.join(1)
        assert thread.is_alive()
    thread.join()
    assert results == [PlanOwnerRefused] and _all(org) == []


# ---- 웹 로그인과 잇기 ----
def _auth(tmp_path, database, **options):
    return wa.WebAuth(enabled=True, db_path=tmp_path / "web.db", plans=SharedPlanOwners(database), **options)


def _web_plans(tmp_path):
    with closing(sqlite3.connect(tmp_path / "web.db")) as source:
        return source.execute("SELECT plan_id, github_id FROM plan_owners").fetchall()


def test_web_login_uses_only_the_shared_table(tmp_path, org):
    auth, alice, bob = _auth(tmp_path, org), wa.User(ALICE, "alice"), wa.User(BOB, "bob")
    auth.set_owner("p1", alice)
    auth.set_owner("p2", alice, **MINE)
    assert auth.owns(alice, "p1") and auth.owns(alice, "p2") and not auth.owns(bob, "p1")
    with pytest.raises(wa.AuthStoreError):
        auth.set_owner("p1", bob)
    with pytest.raises(ValueError):
        auth.set_owner("p3", alice, member_id="m-alice")
    assert {row["plan_id"]: row["team_id"] for row in _all(org)} == {"p1": None, "p2": "org-t1"} and _web_plans(tmp_path) == []


def test_without_the_shared_db_an_org_plan_is_refused(tmp_path):
    auth = wa.WebAuth(enabled=True, db_path=tmp_path / "web.db")
    with pytest.raises(ValueError):
        auth.set_owner("p1", wa.User(ALICE, "alice"), **MINE)
    assert _web_plans(tmp_path) == []


def test_a_database_error_hides_the_address(tmp_path, db):  # noqa: F811
    auth = _auth(tmp_path, db)

    def broken():
        raise RuntimeError("mysql://root:secret@db")
    db._connect = broken
    for call in (lambda: auth.owns(wa.User(ALICE, "alice"), "p1"), lambda: auth.set_owner("p1", wa.User(ALICE, "alice"))):
        with pytest.raises(wa.AuthStoreError) as refused:
            call()
        assert str(refused.value) == "RuntimeError"


def test_the_server_starts_only_after_the_old_plans_are_moved(tmp_path, db):  # noqa: F811
    from server_guard.web_history import HistoryStore
    HistoryStore(tmp_path / "web.db")
    wa.WebAuth(enabled=True, db_path=tmp_path / "web.db").set_owner("p-old", wa.User(ALICE, "alice"))
    with pytest.raises(wa.AuthConfigError, match="1개"):
        _auth(tmp_path, db)
    migrate(db, tmp_path / "web.db")
    auth = _auth(tmp_path, db)
    auth.set_owner("p-new", wa.User(BOB, "bob"))
    assert auth.owns(wa.User(ALICE, "alice"), "p-old")
    _auth(tmp_path, db)                                  # 새 계획이 생긴 뒤에도 다시 켜진다


def _turned_off_and_on(tmp_path, database):
    """공용 DB를 켜서 쓰다가(p-old·p-shared), 설정을 뺀 동안 옛 파일에 계획(p-local)이 생긴 상태."""
    from server_guard.web_history import HistoryStore
    HistoryStore(tmp_path / "web.db")
    local = wa.WebAuth(enabled=True, db_path=tmp_path / "web.db")
    local.set_owner("p-old", wa.User(ALICE, "alice"))
    migrate(database, tmp_path / "web.db")
    _auth(tmp_path, database).set_owner("p-shared", wa.User(ALICE, "alice"))
    local._run(lambda source: source.execute("INSERT INTO users VALUES (?, 'bob', '2027-01-01', '2027-01-02')", (BOB,)))
    local.set_owner("p-local", wa.User(BOB, "bob"))


def test_plans_made_while_the_shared_db_was_off_are_added(tmp_path, db):  # noqa: F811
    _turned_off_and_on(tmp_path, db)
    with pytest.raises(wa.AuthConfigError, match="1개.*--add-plans"):
        _auth(tmp_path, db)
    before = {row["plan_id"]: row for row in _all(db)}
    assert add_plans(db, tmp_path / "web.db") == {"added_plans": 1, "already_there": 1}
    after = {row["plan_id"]: row for row in _all(db)}
    added = after.pop("p-local")
    assert after == before and (added["github_id"], added["is_migrated"], added["member_id"]) == (BOB, 1, None)
    bob, = [row for row in _all(db, "users") if row["github_id"] == BOB]
    assert (bob["login"], bob["first_seen"], bob["last_seen"]) == ("bob", "2027-01-01", "2027-01-02")
    auth = _auth(tmp_path, db)
    assert auth.owns(wa.User(BOB, "bob"), "p-local") and auth.owns(wa.User(ALICE, "alice"), "p-shared")
    assert add_plans(db, tmp_path / "web.db") == {"added_plans": 0, "already_there": 2}      # 다시 실행해도 같다


def test_nothing_is_added_when_an_owner_differs(tmp_path, db):  # noqa: F811
    _turned_off_and_on(tmp_path, db)
    _set(db, "p-bob", BOB, "bob")
    _run(db, f"UPDATE plan_owners SET github_id = {BOB} WHERE plan_id = 'p-old'")
    before = _all(db)
    with pytest.raises(RuntimeError, match="1개의 주인이"):
        add_plans(db, tmp_path / "web.db")
    assert _all(db) == before
    with pytest.raises(wa.AuthConfigError, match="2개"):
        _auth(tmp_path, db)


def test_an_empty_first_move_can_be_turned_off_and_on(tmp_path, capsys):
    """옮길 것이 없던 서버: 첫 이전은 표만 만들고, 첫 계획은 설정을 뺀 동안 생긴다."""
    from server_guard.web_history import HistoryStore
    HistoryStore(tmp_path / "web.db")
    local = wa.WebAuth(enabled=True, db_path=tmp_path / "web.db")
    env, web = {"SERVER_GUARD_DB": f"sqlite:///{tmp_path / 'cpc.db'}"}, ["--web", str(tmp_path / "web.db")]
    shared = Database(env["SERVER_GUARD_DB"])
    assert main([*web, "--add-plans"], env) == 1             # 아직 표가 없다
    assert main(web, env) == 0 and _all(shared) == []
    _auth(tmp_path, shared)
    local.set_owner("p1", wa.User(ALICE, "alice"))
    with pytest.raises(wa.AuthConfigError, match="1개"):
        _auth(tmp_path, shared)
    capsys.readouterr()
    assert main([*web, "--add-plans"], env) == 0
    out = capsys.readouterr().out
    assert '"added_plans": 1' in out and '"sessions_cleared": true' in out
    assert _auth(tmp_path, shared).owns(wa.User(ALICE, "alice"), "p1")
    with pytest.raises(SystemExit):
        main([*web, "--add-plans", "--org", "x"], env)


@pytest.mark.parametrize("url", ["postgres://root:secret@db/x", "sqlite:///{tmp}/no-tables.db"])
def test_a_wrong_address_stops_the_server_without_showing_it(tmp_path, url):
    from test_web_auth import _env
    with pytest.raises(wa.AuthConfigError) as refused:
        wa.WebAuth.from_env(_env(tmp_path / "web.db", SERVER_GUARD_DB=url.format(tmp=tmp_path)))
    assert "SERVER_GUARD_DB" in str(refused.value) and "secret" not in str(refused.value) and str(tmp_path) not in str(refused.value)


def test_a_signed_in_person_designs_and_opens_only_their_plan(tmp_path, monkeypatch):
    pytest.importorskip("fastapi")
    from server_guard import api, web_backend as wb, web_history as wh
    from test_web_auth import A, B, FakeGitHub, _env, browser, design, login
    shared = Database(f"sqlite:///{tmp_path / 'cpc.db'}")
    shared.initialize_schema()
    gh, env = FakeGitHub(), _env(tmp_path / "web.db", SERVER_GUARD_DB=f"sqlite:///{tmp_path / 'cpc.db'}")
    monkeypatch.setattr(api, "HISTORY", wh.HistoryStore.from_env(env))
    monkeypatch.setattr(api, "AUTH", wa.WebAuth.from_env(env, github=gh))
    monkeypatch.setattr(api, "BACKEND", wb.make_backend({"SERVER_GUARD_WEB_BACKEND": "engine"}))
    a, b = browser(), browser()
    login(a, gh, A)
    login(b, gh, B)
    plan_id = design(a)["plan_id"]
    assert [(row["plan_id"], row["github_id"]) for row in _all(shared)] == [(plan_id, A[0])]
    url = f"/api/cleanup/{plan_id}"
    assert a.get(url).status_code == 200 and b.get(url).status_code == 404
