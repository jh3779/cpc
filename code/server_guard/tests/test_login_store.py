"""로그인과 세션을 공용 DB에 적기. SQLite는 늘, MySQL은 `SERVER_GUARD_TEST_MYSQL_URL`이 있으면 돈다."""
import inspect
import json
import sqlite3
import threading
from contextlib import closing
from datetime import datetime, timedelta, timezone

import pytest

pytest.importorskip("fastapi")
import test_web_auth as file_tests  # noqa: E402
from server_guard import api, web_auth as wa, web_backend as wb, web_history as wh  # noqa: E402
from server_guard.db import Duplicate, timestamp  # noqa: E402
from server_guard.db_migrate import add_plans  # noqa: E402
from server_guard.login_store import SharedLogins  # noqa: E402
from server_guard.plan_owner_store import SharedPlanOwners  # noqa: E402
from test_db import db, empty  # noqa: E402,F401 — pytest가 쓰는 fixture
from test_web_auth import A, B, FakeGitHub, _env, browser, login  # noqa: E402

NOW = datetime(2027, 1, 8, tzinfo=timezone.utc)
HOUR = timedelta(hours=1)


@pytest.fixture
def site(tmp_path, monkeypatch, db):  # noqa: F811
    """`test_web_auth.site`와 같은 서버에 공용 DB만 더했다."""
    gh, env = FakeGitHub(), _env(tmp_path / "web.db", SERVER_GUARD_DB="shared")
    for module in (wa, wh):
        monkeypatch.setattr(module, "Database", lambda url: db)
    monkeypatch.setattr(api, "HISTORY", wh.HistoryStore.from_env(env))
    monkeypatch.setattr(api, "AUTH", wa.WebAuth.from_env(env, github=gh))
    monkeypatch.setattr(api, "BACKEND", wb.make_backend({"SERVER_GUARD_WEB_BACKEND": "engine"}))
    return gh, tmp_path / "web.db"


# 파일로 하던 로그인 시험을 고치지 않고 공용 DB로 한 번 더 돌린다. 파일의 표를 직접 여는 시험은 아래에 따로 둔다.
_OPENS_THE_FILE = {"test_a_broken_auth_database_fails_closed", "test_a_refused_request_does_not_keep_the_session_alive",
                   "test_a_session_that_is_no_longer_valid_uses_the_shared_budget"}
globals().update({name: test for name, test in vars(file_tests).items() if name.startswith("test_")
                  and "site" in inspect.signature(test).parameters and name not in _OPENS_THE_FILE})


def _all(database, table="sessions"):
    with database.transaction() as tx:
        return tx.all(f"SELECT * FROM {table}")


def _run(database, statement, params=()):
    with database.transaction() as tx:
        tx.execute(statement, params)


def _save(logins, token="t1", previous="", github_id=A[0], name="alice", now=NOW):
    logins.save(token, previous, github_id, name, now, now + 12 * HOUR)


def _use(logins, token="t1", valid=lambda *_: True, now=NOW):
    return logins.use(token, valid, lambda: now)


def _at_once(count, work):
    gate, results = threading.Barrier(count), []

    def run(number):
        gate.wait()
        try:
            results.append(work(number))
        except Exception as error:
            results.append(type(error))
    threads = [threading.Thread(target=run, args=(number,)) for number in range(count)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    return results


# ---- 웹 로그인 ----
def test_login_is_written_only_to_the_shared_db(site, db):  # noqa: F811
    gh, path = site
    c = browser()
    login(c, gh)
    token = c.cookies.get(wa.SESSION_COOKIE)
    row, = _all(db)
    user, = _all(db, "users")
    assert (row["token_hash"], row["github_id"], row["member_id"], row["revoke_epoch"]) == (wa._hash(token), A[0], None, 0)
    assert row["issued_at"] == user["first_seen"] == user["last_seen"] <= row["last_seen_at"]
    assert datetime.fromisoformat(row["expires_at"]) - datetime.fromisoformat(row["issued_at"]) == wa.SESSION_TTL
    saved = json.dumps([_all(db, table) for table in ("users", "sessions", "oauth_states")])
    assert token not in saved and "ghu_token" not in saved and _all(db, "oauth_states") == []
    file_tests.start(browser())
    assert len(_all(db, "oauth_states")) == 1
    with closing(sqlite3.connect(path)) as source:
        assert all(source.execute(f"SELECT COUNT(*) FROM {table}").fetchone() == (0,)
                   for table in ("users", "sessions", "session_activity", "oauth_states"))
    assert c.post("/api/auth/logout").status_code == 200 and _all(db) == []


def test_a_session_from_the_file_must_sign_in_again(site, tmp_path):
    gh, path = site
    old = wa.WebAuth.from_env(_env(path), github=gh)
    state, _ = old.start_login()
    _, token = old.finish_login(gh.code_for(A), state, state)
    assert old.user_for(token) and api.AUTH.user_for(token) is None and api.AUTH.session_member(token) is None


def _sign_in(auth, gh, user=A):
    state, _ = auth.start_login()
    return auth.finish_login(gh.code_for(user), state, state)[1]


@pytest.mark.parametrize("first", ["file", "shared"])
def test_switching_the_store_and_back_does_not_revive_a_session(site, first):
    """그사이 회수한 사람의 세션도, 아무도 회수하지 않은 세션도 되살아나지 않는다. 같은 설정으로 다시 켜면 그대로 쓴다."""
    gh, path = site
    env = {"file": _env(path), "shared": _env(path, SERVER_GUARD_DB="shared")}
    second = "shared" if first == "file" else "file"

    def server(store):
        return wa.WebAuth.from_env(env[store], github=gh)
    auth = server(first)
    alice, bob = _sign_in(auth, gh), _sign_in(auth, gh, B)
    assert server(first).user_for(alice)
    other = server(second)
    assert other.user_for(alice) is None
    other.revoke_user(A[0])                                          # 다른 쪽에는 회수할 세션이 없다
    back = server(first)
    assert back.user_for(alice) is None and back.user_for(bob) is None
    assert server(first).user_for(_sign_in(back, gh))


def test_a_refused_start_keeps_the_sessions_of_the_file(site, db):  # noqa: F811
    gh, path = site
    old = wa.WebAuth.from_env(_env(path), github=gh)
    token = _sign_in(old, gh)
    old.set_owner("p-not-moved", wa.User(*A))
    with pytest.raises(wa.AuthConfigError, match="1개"):
        wa.WebAuth.from_env(_env(path, SERVER_GUARD_DB="shared"), github=gh)
    with sqlite3.connect(path) as file:
        file.execute("DELETE FROM plan_owners")
    with pytest.raises(wa.AuthConfigError, match="idle"):
        wa.WebAuth.from_env(_env(path, SERVER_GUARD_DB="shared", SERVER_GUARD_IDLE_SECONDS="0"), github=gh)
    assert wa.WebAuth.from_env(_env(path), github=gh).user_for(token)


def test_only_loading_the_server_does_not_clear_the_sessions(site):
    """로그인 다음에 읽는 설정(요청 한도 등)이 틀려 시작하지 못하거나, 설치 전에 새 판을 불러와 보기만 한 경우다."""
    gh, path = site
    shared = _env(path, SERVER_GUARD_DB="shared")
    kept = _sign_in(wa.WebAuth.from_env(shared, github=gh), gh)
    wa.WebAuth.from_env(_env(path), github=gh)
    assert wa.WebAuth.from_env(shared, github=gh).user_for(kept)
    token = _sign_in(wa.WebAuth.from_env(_env(path), github=gh), gh)
    wa.WebAuth.from_env(shared, github=gh)
    assert wa.WebAuth.from_env(_env(path), github=gh).user_for(token)


def test_nobody_is_let_in_until_the_old_sessions_are_cleared(site, monkeypatch):
    gh, path = site
    shared = _env(path, SERVER_GUARD_DB="shared")
    token = _sign_in(wa.WebAuth.from_env(shared, github=gh), gh)
    wa.WebAuth.from_env(_env(path), github=gh).revoke_user(A[0])
    back = wa.WebAuth.from_env(shared, github=gh)
    with monkeypatch.context() as broken:
        broken.setattr(SharedLogins, "clear", lambda self: 1 / 0)
        for _ in range(2):
            with pytest.raises(wa.AuthStoreError):
                back.user_for(token)
    assert back.user_for(token) is None


def test_coming_back_from_an_older_version_does_not_revive_a_session(site, db):  # noqa: F811
    """이전 버전의 서버는 파일에 흔적을 남기지 않는다. 다시 켜기 전에 실행하는 `--add-plans`가 옛 세션을 지운다."""
    gh, path = site
    shared = _env(path, SERVER_GUARD_DB="shared")
    token = _sign_in(wa.WebAuth.from_env(shared, github=gh), gh)
    wh.HistoryStore.from_env(_env(path))
    wa.WebAuth.from_env(_env(path), github=gh).revoke_user(A[0])
    with sqlite3.connect(path) as file:
        file.execute("PRAGMA user_version = 0")                      # 이전 버전으로 돌린 것과 같다
    add_plans(db, path)
    assert wa.WebAuth.from_env(shared, github=gh).user_for(token) is None


@pytest.mark.parametrize("extra", ["none", "limits", "guard"])
def test_other_requests_are_answered_while_the_session_lookup_waits(site, monkeypatch, tmp_path, extra):
    """세션을 찾는 DB가 느려도 DB가 필요 없는 요청은 먼저 끝난다."""
    import asyncio

    import httpx

    from server_guard import web_session_guard as wsg
    from server_guard.web_worker_guard import WorkerGuard
    from test_web_session_guard import WIDE
    gh, _ = site
    app = api.app
    if extra == "limits":
        from server_guard.web_limits import WebLimits
        monkeypatch.setattr(api, "WEB_LIMITS", WebLimits(WIDE))
    if extra == "guard":
        app = wsg.SessionGuard(app, auth=api.AUTH, guard=WorkerGuard(str(tmp_path / "guard.db")), bindings=wsg.Bindings(str(tmp_path / "guard.db")),
                               policy=wsg._policy(json.dumps(WIDE)), max_age=3600)
    waiting, answer, asked = threading.Event(), threading.Event(), []
    names = ("user_for", "session_member")

    def slow(real):
        def lookup(token):
            asked.append(threading.current_thread())
            waiting.set()
            assert answer.wait(10)
            return real(token)
        return lookup
    c = browser()
    login(c, gh)
    for name in names:
        monkeypatch.setattr(api.AUTH, name, slow(getattr(api.AUTH, name)))

    async def scenario():
        cookies = {wa.SESSION_COOKIE: c.cookies.get(wa.SESSION_COOKIE)}
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1", cookies=cookies) as client:
            slow_request = asyncio.create_task(client.get("/api/github/repos"))
            try:
                while not waiting.is_set():
                    await asyncio.sleep(0.01)
                health = await asyncio.wait_for(client.get("/api/health"), 5)
                assert health.status_code == 200 and not slow_request.done()
            finally:
                answer.set()
            await slow_request
    asyncio.run(scenario())
    assert threading.main_thread() not in asked


def test_two_servers_share_one_login(site, tmp_path):
    """서버마다 파일은 따로여도 세션은 함께 쓴다. 한쪽에서 로그아웃하면 다른 쪽에서도 끝난다."""
    gh, _ = site
    other = wa.WebAuth.from_env(_env(tmp_path / "other.db", SERVER_GUARD_DB="shared"), github=gh)
    c = browser()
    login(c, gh)
    token = c.cookies.get(wa.SESSION_COOKIE)
    assert other.user_for(token) == wa.User(*A)
    other.logout(token)
    assert c.get("/api/history").status_code == 401


def test_nothing_falls_back_to_the_file_when_the_shared_db_is_down(site, db, monkeypatch):  # noqa: F811
    gh, path = site
    signed_in, waiting, late = browser(), browser(), browser()
    login(signed_in, gh)
    state = file_tests.start(waiting)
    with monkeypatch.context() as down:
        def broken():
            raise RuntimeError("mysql://root:secret@db")
        down.setattr(db, "_connect", broken)
        refused = [signed_in.get("/api/history"), signed_in.get("/api/auth/me"), signed_in.post("/api/auth/logout"), late.get("/api/auth/login")]
        assert [r.status_code for r in refused] == [503] * 4 and not any("secret" in r.text for r in refused)
        back = waiting.get("/api/auth/callback", params={"code": gh.code_for(B), "state": state})
        assert back.headers["location"].endswith("/?login=failed") and wa.SESSION_COOKIE not in waiting.cookies
        with pytest.raises(wa.AuthStoreError, match="^RuntimeError$"):
            api.AUTH.revoke_user(A[0])
        with pytest.raises(wa.AuthConfigError) as stopped:           # 이때 다시 켜는 서버도 파일로 뜨지 않는다
            wa.WebAuth.from_env(_env(path, SERVER_GUARD_DB="shared"), github=gh)
        assert "secret" not in str(stopped.value)
    with closing(sqlite3.connect(path)) as source:
        assert source.execute("SELECT (SELECT COUNT(*) FROM sessions) + (SELECT COUNT(*) FROM oauth_states)").fetchone() == (0,)
    assert [(row["github_id"]) for row in _all(db)] == [A[0]]


def test_a_refused_request_does_not_change_the_last_use(site, db, monkeypatch):  # noqa: F811
    gh, _ = site
    alice = browser()
    login(alice, gh)
    file_tests._one_request_budget(monkeypatch)
    assert alice.get("/api/github/repos").status_code != 429
    before = _all(db)
    assert alice.get("/api/github/repos").status_code == 429 and _all(db) == before
    assert alice.get("/api/auth/me").status_code == 200 and _all(db) != before


@pytest.mark.parametrize("change", ["last_seen_at = '2000-01-01T00:00:00+00:00'", "last_seen_at = NULL",
                                    "expires_at = '2000-01-01T00:00:00+00:00'", "revoke_epoch = 7", "revoke_epoch = NULL"])
def test_both_checks_refuse_the_same_sessions(site, db, change):  # noqa: F811
    gh, _ = site
    c = browser()
    login(c, gh)
    token = c.cookies.get(wa.SESSION_COOKIE)
    assert api.AUTH.session_member(token) == A[0]
    _run(db, f"UPDATE sessions SET {change}")
    assert api.AUTH.session_member(token) is None and len(_all(db)) == 1      # 읽기만 한다
    assert api.AUTH.user_for(token) is None and _all(db) == []


# ---- 저장 ----
def test_a_known_person_keeps_the_rest_of_the_row(db):  # noqa: F811
    SharedPlanOwners(db).set_owner("p1", A[0], "old-name", NOW)               # 로그인 시각은 비어 있다
    with db.transaction() as tx:
        tx.insert("users", github_id=B[0], login="bob", first_seen="2026-01-01", last_seen="2026-01-02", revoke_epoch=3, link_version=4)
    logins = SharedLogins(db)
    _save(logins)
    _save(logins, "t2", github_id=B[0], name="bobby")
    alice, bob = _all(db, "users")
    assert (alice["login"], alice["first_seen"], alice["last_seen"]) == ("alice", timestamp(NOW), timestamp(NOW))
    assert (bob["login"], bob["first_seen"], bob["last_seen"], bob["revoke_epoch"], bob["link_version"]) == ("bobby", "2026-01-01", timestamp(NOW), 3, 4)
    assert _use(logins, "t2") == (B[0], "bobby")                              # 지금 회수 세대로 발급한다


def test_signing_in_clears_only_finished_sessions(db):  # noqa: F811
    logins = SharedLogins(db)
    _save(logins, "finished", now=NOW - 12 * HOUR)
    _save(logins, "before", now=NOW - HOUR)
    _save(logins, "elsewhere", now=NOW - HOUR)
    _save(logins, "new", previous="before")
    assert {row["token_hash"] for row in _all(db)} == {"elsewhere", "new"}
    logins.add_state("old", NOW, NOW - HOUR)
    logins.add_state("open", NOW + HOUR, NOW)
    assert [row["state_hash"] for row in _all(db, "oauth_states")] == ["open"]


def test_revoking_ends_every_earlier_session_of_that_person(db):  # noqa: F811
    logins = SharedLogins(db)
    _save(logins, "a1")
    _save(logins, "a2")
    _save(logins, "b1", github_id=B[0], name="bob")
    logins.revoke(A[0])
    assert [_use(logins, token) for token in ("a1", "a2", "b1")] == [None, None, (B[0], "bob")]
    _save(logins, "a3")
    assert _use(logins, "a3") == (A[0], "alice")
    _run(db, "UPDATE users SET revoke_epoch = revoke_epoch + 1 WHERE github_id = ?", (A[0],))     # 행이 남아 있어도 끝난다
    assert logins.peek("a3") is None and _use(logins, "a3") is None
    logins.revoke(999)                                                         # 모르는 사람은 만들지 않는다
    assert len(_all(db, "users")) == 2


def test_a_state_is_taken_once_even_at_the_same_time(db):  # noqa: F811
    logins = SharedLogins(db)
    logins.add_state("s", NOW + HOUR, NOW)
    results = _at_once(6, lambda _: logins.take_state("s"))
    assert sorted(results, key=str) == [timestamp(NOW + HOUR)] + [None] * 5 and logins.take_state("s") is None


def test_logins_at_the_same_time_all_succeed(db):  # noqa: F811
    logins = SharedLogins(db)
    _save(logins, "finished", github_id=B[0], name="bob", now=NOW - 12 * HOUR)

    def work(number):
        logins.add_state(f"s{number}", NOW + HOUR, NOW)
        _save(logins, f"t{number}")
        return _use(logins, f"t{number}")
    assert _at_once(6, work) == [(A[0], "alice")] * 6
    assert {row["token_hash"] for row in _all(db)} == {f"t{number}" for number in range(6)}


def test_a_request_during_a_revocation_waits_and_is_refused(db):  # noqa: F811
    if not db.mysql:
        pytest.skip("행 잠금은 MySQL에서만 본다")
    logins, results = SharedLogins(db), []
    _save(logins)
    with db.transaction() as tx:
        tx.execute("UPDATE users SET revoke_epoch = revoke_epoch + 1 WHERE github_id = ?", (A[0],))
        tx.execute("DELETE FROM sessions WHERE github_id = ?", (A[0],))
        thread = threading.Thread(target=lambda: results.append(_use(logins)))
        thread.start()
        thread.join(1)
        assert thread.is_alive()
    thread.join()
    assert results == [None]


def test_a_deadlock_is_tried_again_but_another_error_is_not(db):  # noqa: F811
    from test_plan_owner_store import _Failing
    _save(SharedLogins(_Failing(db, *[RuntimeError(1213, "Deadlock found")] * 2, Duplicate("users"))))
    assert len(_all(db)) == 1
    for errors in ([RuntimeError(2006, "gone")], [RuntimeError(1213, "Deadlock found")] * 9):
        with pytest.raises(RuntimeError):
            _save(SharedLogins(_Failing(db, *errors)), "t2")
    assert len(_all(db)) == 1
