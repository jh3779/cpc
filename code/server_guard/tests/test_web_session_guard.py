"""세션 가드를 실제 앱 바깥에 건 상태의 HTTP 시험(GitHub는 가짜, 클라우드는 모의)."""
import asyncio
import json
import os
import threading
import time
from contextlib import contextmanager

import pytest

pytest.importorskip("fastapi")
from fastapi.testclient import TestClient  # noqa: E402

from server_guard import api, web_session_guard as wsg  # noqa: E402
from server_guard.web_auth import SESSION_COOKIE  # noqa: E402
from server_guard.web_worker_guard import RequestLimited, WorkerGuard  # noqa: E402
from test_web_auth import A, B, PUBLIC_URL, _env, design, login, site  # noqa: E402,F401

WIDE = {name: {"requests": 100, "seconds": 60, "concurrent": 10, "body_bytes": 10_000_000} for name in ("login", "upload", "github", "approval")}


class Clock:
    def __init__(self):
        self.now = 1_000_000.0

    def __call__(self):
        return self.now


@pytest.fixture
def guarded(site, tmp_path):
    gh, _ = site

    def build(limits=WIDE, max_age=3600):
        clock = Clock()
        guard = WorkerGuard(str(tmp_path / "guard.db"), clock=clock)
        app = wsg.SessionGuard(api.app, auth=api.AUTH, guard=guard, bindings=wsg.Bindings(str(tmp_path / "guard.db")),
                               policy=wsg._policy(json.dumps(limits)), max_age=max_age)

        def client():
            return TestClient(app, base_url="http://127.0.0.1", headers={"Origin": PUBLIC_URL}, follow_redirects=False,
                              raise_server_exceptions=False)
        return client, guard, clock

    return gh, build


def start_revocation(guard, member):
    """운영 명령처럼 다른 스레드에서 회수한다. 세대는 곧바로 올라가고, 진행 중인 요청이 있으면 완료는 그 뒤다."""
    before = guard.epoch(member)
    worker = threading.Thread(target=wsg.revoke, args=(guard, member, lambda _member: None), daemon=True)
    worker.start()
    deadline = time.monotonic() + 5
    while guard.epoch(member) == before and time.monotonic() < deadline:
        time.sleep(0.01)
    worker.join(0.3)
    return worker


def test_a_revocation_does_not_complete_while_a_paid_call_can_still_start(guarded, monkeypatch):
    """불변 조건: 회수 명령이 끝난 뒤에는 회수 전 세션이 외부 호출을 시작하지 않는다."""
    gh, build = guarded
    client, guard, _ = build()
    a = client()
    login(a, gh, A)
    seen, workers = [], []
    real = api.app.state.natural_language_service.interpret

    def paid_call(text, **kwargs):
        workers.append(start_revocation(guard, A[0]))              # 검사를 통과한 뒤, 호출 직전에 회수
        seen.append(workers[0].is_alive())                         # 호출 시점에 회수가 아직 완료 전이어야 한다
        return real(text, **kwargs)
    monkeypatch.setattr(api.app.state.natural_language_service, "interpret", paid_call)
    response = a.post("/api/agent/interpret", json={"text": "서버 올려 줘"})
    assert seen == [True]
    assert response.status_code == 403 and response.content == b""
    workers[0].join(5)
    assert not workers[0].is_alive()                                # 요청이 끝나면 회수가 완료된다
    assert a.post("/api/agent/interpret", json={"text": "서버 올려 줘"}).status_code == 403
    assert seen == [True]


def test_a_revocation_that_completes_before_the_lock_is_taken_stops_the_call(guarded, monkeypatch):
    gh, build = guarded
    client, guard, _ = build()
    a = client()
    login(a, gh, A)
    real, done, seen = wsg._operations, [], []

    @contextmanager
    def operations(path, member, epoch, *, drain=False):
        if not drain and not done:
            done.append(True)
            wsg.revoke(guard, member, lambda _member: None)         # 세대 확인과 잠금 사이에 회수가 끝난다
        with real(path, member, epoch, drain=drain):
            yield
    monkeypatch.setattr(wsg, "_operations", operations)
    monkeypatch.setattr(api.app.state.natural_language_service, "interpret", lambda *args, **kwargs: seen.append(args))
    response = a.post("/api/agent/interpret", json={"text": "서버 올려 줘"})
    assert done and seen == [] and response.status_code == 403


def test_a_new_session_does_not_hold_up_the_revocation_of_the_old_one(guarded):
    gh, build = guarded
    client, guard, _ = build()
    a = client()
    login(a, gh, A)
    with wsg._operations(guard.path, A[0], 1):                      # 다음 세대의 요청이 실행 중
        worker = threading.Thread(target=wsg.revoke, args=(guard, A[0], lambda _member: None), daemon=True)
        worker.start()
        worker.join(5)
        assert not worker.is_alive()


def test_a_signed_in_user_works_and_the_answer_is_not_cached(guarded):
    gh, build = guarded
    client, _, _ = build()
    a = client()
    login(a, gh, A)
    plan = design(a)["plan_id"]
    response = a.get(f"/api/cleanup/{plan}")
    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "no-store" and response.headers["x-request-id"]


def test_anonymous_and_public_requests_keep_the_old_contract(guarded):
    _, build = guarded
    client, _, _ = build()
    anonymous = client()
    assert anonymous.get("/api/health").status_code == 200
    assert anonymous.get("/api/history").status_code == 401
    anonymous.cookies.set(SESSION_COOKIE, "forged", path="/api")
    assert anonymous.get("/api/history").status_code == 401
    assert anonymous.get("/api/auth/me").status_code == 200


def test_a_session_made_without_the_guard_must_sign_in_again(guarded):
    gh, build = guarded
    plain = TestClient(api.app, base_url="http://127.0.0.1", headers={"Origin": PUBLIC_URL}, follow_redirects=False)
    login(plain, gh, A)
    client, _, _ = build()
    later = client()
    later.cookies.set(SESSION_COOKIE, plain.cookies.get(SESSION_COOKIE), path="/api")
    response = later.get("/api/history")
    assert response.status_code == 401 and "다시 로그인" in response.json()["detail"]
    assert response.headers["x-request-id"] and response.headers["cache-control"] == "no-store"


def test_revocation_ends_the_member_sessions_only(guarded):
    gh, build = guarded
    client, guard, _ = build()
    a, b = client(), client()
    login(a, gh, A)
    login(b, gh, B)
    token = a.cookies.get(SESSION_COOKIE)
    assert a.get("/api/history").status_code == 200
    guard.revoke(A[0], api.AUTH.revoke_user)
    assert a.get("/api/history").status_code == 401
    assert b.get("/api/history").status_code == 200
    again = client()
    login(again, gh, A)
    assert again.get("/api/history").status_code == 200
    again.cookies.clear()
    again.cookies.set(SESSION_COOKIE, token, path="/api")
    assert again.get("/api/history").status_code == 401


def test_a_session_that_survives_a_failed_deletion_is_still_refused(guarded):
    gh, build = guarded
    client, guard, _ = build()
    a = client()
    login(a, gh, A)
    guard.revoke(A[0], lambda _member: None)                        # 세션 삭제가 실패한 경우
    assert a.get("/api/history").status_code == 403


@pytest.mark.parametrize("prefix", ["x; ", "a b; ", '"; ', "=; "])
def test_a_malformed_cookie_header_cannot_slip_past_the_guard(guarded, prefix):
    """앱과 가드가 쿠키를 다르게 읽으면, 가드는 「익명」으로 넘기고 앱은 로그인으로 처리한다."""
    gh, build = guarded
    client, guard, _ = build()
    a = client()
    login(a, gh, A)
    token = a.cookies.get(SESSION_COOKIE)
    a.cookies.clear()
    header = {"Cookie": f"{prefix}{SESSION_COOKIE}={token}"}
    guard.revoke(A[0], lambda _member: None)
    response = a.get("/api/history", headers=header)
    assert response.status_code in (401, 403), response.text
    assert response.headers["x-request-id"]


def test_the_app_never_sees_a_cookie_the_guard_could_not_resolve(guarded):
    gh, build = guarded
    client, _, _ = build()
    a = client()
    login(a, gh, A)
    seen = []
    real = a.app.app

    async def record(scope, receive, send):
        seen.append(dict(scope["headers"]).get(b"cookie"))
        await real(scope, receive, send)
    a.app.app = record
    anonymous = client()
    anonymous.app.app = record
    assert anonymous.get("/api/history", headers={"Cookie": "other=1"}).status_code == 401
    assert seen == [None]


def _change(name):
    """상태를 바꾸는 경로와 그 본문·백엔드 호출. 로그인을 켠 서버의 승인 화면은 보류만 받는다."""
    client_check = {"expected_mode": api.BACKEND.mode, "server_instance": api.BACKEND.instance}
    return {"backup": ("/api/cleanup/{plan}/backup", client_check, "backup"),
            "submit": ("/api/cleanup/{plan}/approval", {"action": "hold", "checked": False, "context": "initial"}, "submit")}[name]


@pytest.mark.parametrize("name", ["backup", "submit"])
@pytest.mark.parametrize("revoked", [False, True])
def test_a_revocation_before_a_change_stops_the_change(guarded, monkeypatch, name, revoked):
    gh, build = guarded
    client, guard, _ = build()
    a = client()
    login(a, gh, A)
    plan = design(a)["plan_id"]
    path, body, target = _change(name)
    calls = []
    monkeypatch.setattr(api.BACKEND.cleanup, target, lambda *args, **kwargs: calls.append(args))
    real = api.AUTH.owns

    def revoke_after_the_guard_let_it_in(user, plan_id):
        owned = real(user, plan_id)
        if revoked:
            start_revocation(guard, A[0])
        return owned
    monkeypatch.setattr(api.AUTH, "owns", revoke_after_the_guard_let_it_in)
    response = a.post(path.format(plan=plan), json=body)
    if revoked:
        assert response.status_code == 403 and calls == []
    else:
        assert len(calls) == 1                                      # 대조군: 회수가 없으면 호출된다


def test_the_approver_is_checked_again_just_before_it_is_used(guarded, monkeypatch):
    gh, build = guarded
    client, guard, _ = build()
    a = client()
    login(a, gh, A)
    plan = design(a)["plan_id"]
    path, body, target = _change("submit")
    calls = []
    monkeypatch.setattr(api.BACKEND.cleanup, target, lambda *args, **kwargs: calls.append(args))
    real = api._own

    def revoke_after_ownership(request, plan_id):
        real(request, plan_id)
        start_revocation(guard, A[0])
    monkeypatch.setattr(api, "_own", revoke_after_ownership)
    response = a.post(path.format(plan=plan), json=body)
    assert response.status_code == 403 and calls == []


def test_a_revocation_during_the_request_keeps_the_answer_back(guarded, monkeypatch):
    gh, build = guarded
    client, guard, _ = build()
    a = client()
    login(a, gh, A)
    plan = design(a)["plan_id"]
    real = api.BACKEND.cleanup.session

    def revoke_while_working(plan_id):
        session = real(plan_id)
        start_revocation(guard, A[0])                                  # 세션 행은 남아도 세대가 올라간다
        return session
    monkeypatch.setattr(api.BACKEND.cleanup, "session", revoke_while_working)
    response = a.get(f"/api/cleanup/{plan}")
    assert response.status_code == 403 and response.content == b""


def test_an_old_session_must_sign_in_again(guarded):
    gh, build = guarded
    client, _, clock = build(max_age=60)
    a = client()
    login(a, gh, A)
    assert a.get("/api/history").status_code == 200
    clock.now += 61
    response = a.get("/api/history")
    assert response.status_code == 401 and response.json()["detail"] == "다시 로그인해 주세요."
    assert response.headers["cache-control"] == "no-store"
    login(a, gh, A)
    assert a.get("/api/history").status_code == 200


@pytest.mark.parametrize("cause", ["expired", "made-without-the-guard", "revoked-but-row-survives"])
def test_the_login_state_never_shows_a_user_the_guard_would_refuse(guarded, cause):
    """불변 조건: 보호 API가 거절할 세션을 로그인 상태 조회가 「로그인됨」으로 답하지 않는다(화면의 로그인 버튼이 남아야 한다)."""
    gh, build = guarded
    client, guard, clock = build(max_age=60)
    a = client()
    if cause == "made-without-the-guard":
        plain = TestClient(api.app, base_url="http://127.0.0.1", headers={"Origin": PUBLIC_URL}, follow_redirects=False)
        login(plain, gh, A)
        a.cookies.set(SESSION_COOKIE, plain.cookies.get(SESSION_COOKIE), path="/api")
    else:
        login(a, gh, A)
        assert a.get("/api/auth/me").json()["user"]["login"]
        if cause == "expired":
            clock.now += 61
        else:
            guard.revoke(A[0], lambda _member: None)
    assert a.get("/api/history").status_code != 200
    assert a.get("/api/auth/me").json() == {"enabled": True, "user": None}
    a.cookies.clear()
    login(a, gh, A)
    assert a.get("/api/auth/me").json()["user"]["login"]


def test_approval_limit_answers_429_and_a_failed_request_frees_its_place(guarded, monkeypatch):
    gh, build = guarded
    limits = {**WIDE, "approval": {"requests": 3, "seconds": 60, "concurrent": 1, "body_bytes": 10_000}}
    client, _, _ = build(limits)
    a = client()
    login(a, gh, A)
    plan = design(a)["plan_id"]

    def broken(*args, **kwargs):
        raise RuntimeError("internal detail")
    monkeypatch.setattr(api.BACKEND.cleanup, "submit", broken)
    body = {"action": "hold", "checked": False, "context": "initial"}
    url = f"/api/cleanup/{plan}/approval"
    for _ in range(3):                                              # 동시 1칸이 예외 뒤에도 비워진다
        response = a.post(url, json=body)
        assert response.status_code == 500 and b"internal detail" not in response.content      # #436의 비공개 처리
    limited = a.post(url, json=body)
    assert limited.status_code == 429 and int(limited.headers["retry-after"]) >= 1


def test_an_error_below_the_guard_frees_the_place_too(guarded):
    gh, build = guarded
    limits = {**WIDE, "approval": {"requests": 5, "seconds": 60, "concurrent": 1, "body_bytes": 10_000}}
    client, guard, _ = build(limits)
    a = client()
    login(a, gh, A)

    async def explode(scope, receive, send):
        raise RuntimeError("below")
    real, a.app.guarded.app = a.app.guarded.app, explode
    for _ in range(2):
        assert a.post("/api/cleanup/plan-x/approval", json={"action": "hold"}).status_code == 503
    a.app.guarded.app = real
    assert a.post("/api/cleanup/plan-x/approval", json={"action": "hold"}).status_code == 404


def test_the_setting_is_optional_and_checked(site, tmp_path):
    class Off:
        enabled = False
    assert wsg.install(api.app, auth=api.AUTH, env={}) is False
    path = str(tmp_path / "g.db")
    for auth, env in ((Off(), {wsg.ENV_DB: path, wsg.ENV_LIMITS: json.dumps(WIDE)}),
                      (api.AUTH, {wsg.ENV_DB: path}),
                      (api.AUTH, {wsg.ENV_DB: path, wsg.ENV_LIMITS: "{}"}),
                      (api.AUTH, {wsg.ENV_DB: path, wsg.ENV_LIMITS: json.dumps(WIDE), wsg.ENV_MAX_AGE: "0"}),
                      (api.AUTH, {wsg.ENV_DB: "/nonexistent-dir/g.db", wsg.ENV_LIMITS: json.dumps(WIDE)})):
        with pytest.raises(wsg.SessionGuardConfigError):
            wsg.install(api.app, auth=auth, env=env)
    assert wsg.main(["clear-slots"], {}) == 2
    assert wsg.main(["revoke", "--member", "101"], {wsg.ENV_DB: path}) == 2      # 로그인 설정 없이는 회수하지 않는다
    assert wsg.main(["clear-slots"], {wsg.ENV_DB: path}) == 0


def test_the_operator_command_revokes_a_member(guarded, site, tmp_path, capsys):
    gh, build = guarded
    client, guard, _ = build()
    a = client()
    login(a, gh, A)
    env = {**_env(site[1]), wsg.ENV_DB: guard.path}
    assert wsg.main(["revoke", "--member", str(A[0])], env) == 0, capsys.readouterr().err
    assert guard.epoch(A[0]) == 1 and a.get("/api/history").status_code == 401


def test_the_operator_command_says_when_work_is_still_running(guarded, site, monkeypatch, capsys):
    _, build = guarded
    _, guard, _ = build()
    monkeypatch.setattr(wsg, "DRAIN_SECONDS", 0.2)
    env = {**_env(site[1]), wsg.ENV_DB: guard.path}
    with wsg._operations(guard.path, A[0], 0):
        assert wsg.main(["revoke", "--member", str(A[0])], env) == 3
    assert guard.epoch(A[0]) == 1 and "실행 중" in capsys.readouterr().err


def _call(app, token, messages, *, body_path="/api/agent/interpret"):
    """본문을 원하는 속도로 주는 ASGI 호출. messages는 receive가 차례로 돌려줄 값(코루틴 함수 가능)."""
    scope = {"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "POST", "scheme": "http",
             "path": body_path, "raw_path": body_path.encode(), "root_path": "", "query_string": b"",
             "client": ("127.0.0.1", 1), "server": ("127.0.0.1", 80),
             "headers": [(b"host", b"127.0.0.1"), (b"origin", PUBLIC_URL.encode()), (b"content-type", b"application/json"),
                         (b"cookie", f"{SESSION_COOKIE}={token}".encode())]}
    sent, queue = [], list(messages)

    async def receive():
        item = queue.pop(0) if queue else {"type": "http.disconnect"}
        return await item() if callable(item) else item

    async def send(message):
        sent.append(message)
    return app(scope, receive, send), sent


def _signed_in(build, gh):
    client, guard, _ = build()
    a = client()
    login(a, gh, A)
    return a.app, a.cookies.get(SESSION_COOKIE), guard


def test_a_slow_request_body_does_not_hold_up_the_revocation(guarded, monkeypatch):
    gh, build = guarded
    app, token, guard = _signed_in(build, gh)
    seen = []
    monkeypatch.setattr(api.app.state.natural_language_service, "interpret", lambda *args, **kwargs: seen.append(args))

    async def scenario():
        finish = asyncio.Event()

        async def later():
            await finish.wait()
            return {"type": "http.request", "body": b'text": "x"}', "more_body": False}
        call, sent = _call(app, token, [{"type": "http.request", "body": b'{"', "more_body": True}, later])
        task = asyncio.create_task(call)
        await asyncio.sleep(0.3)
        await asyncio.wait_for(asyncio.to_thread(wsg.revoke, guard, A[0], lambda _member: None), 5)
        finish.set()
        await asyncio.wait_for(task, 5)
        return sent
    sent = asyncio.run(scenario())
    assert sent[0]["status"] == 403 and seen == []


@pytest.mark.parametrize("case, status", [("over", 413), ("declared", 413), ("never", 503)])
def test_the_body_is_bounded_in_size_and_time(guarded, monkeypatch, case, status):
    gh, build = guarded
    app, token, guard = _signed_in(build, gh)
    monkeypatch.setattr(wsg, "BODY_BYTES", 16)
    monkeypatch.setattr(wsg, "BODY_SECONDS", 0.3)
    seen = []
    monkeypatch.setattr(api.app.state.natural_language_service, "interpret", lambda *args, **kwargs: seen.append(args))

    async def never():
        await asyncio.sleep(30)
    messages = {"over": [{"type": "http.request", "body": b"x" * 10, "more_body": True},
                         {"type": "http.request", "body": b"x" * 10, "more_body": False}],
                "declared": [], "never": [never]}[case]
    call, sent = _call(app, token, messages)
    if case == "declared":
        call.close()
        real_call, sent = _call(app, token, [never])
        real_call.close()
        a = TestClient(app, base_url="http://127.0.0.1", headers={"Origin": PUBLIC_URL}, raise_server_exceptions=False)
        response = a.post("/api/agent/interpret", content=b"x" * 100, headers={"Cookie": f"{SESSION_COOKIE}={token}"})
        assert response.status_code == 413
    else:
        asyncio.run(asyncio.wait_for(call, 5))
        assert sent[0]["status"] == status
    assert seen == []
    with wsg._operations(guard.path, A[0], 0, drain=True):          # 잠금이 남지 않았다
        pass


def test_a_client_that_does_not_read_cannot_hold_the_publication(guarded, monkeypatch):
    gh, build = guarded
    app, token, guard = _signed_in(build, gh)
    monkeypatch.setattr(wsg, "SEND_SECONDS", 0.3)

    async def scenario():
        scope_call, _ = _call(app, token, [])
        scope_call.close()

        async def receive():
            return {"type": "http.request", "body": b"", "more_body": False}

        async def stuck(message):
            await asyncio.sleep(30)
        scope = {"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "GET", "scheme": "http",
                 "path": "/api/history", "raw_path": b"/api/history", "root_path": "", "query_string": b"",
                 "client": ("127.0.0.1", 1), "server": ("127.0.0.1", 80),
                 "headers": [(b"host", b"127.0.0.1"), (b"cookie", f"{SESSION_COOKIE}={token}".encode())]}
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(app(scope, receive, stuck), 10)
    started = time.monotonic()
    asyncio.run(scenario())
    assert time.monotonic() - started < 5
    wsg.revoke(guard, A[0], lambda _member: None)


def test_the_deadline_covers_the_publication_wait_too(guarded, site, monkeypatch, capsys):
    """응답 공개 대기와 실행 중 조치 대기가 마감 하나를 함께 쓴다."""
    _, build = guarded
    _, guard, _ = build()
    monkeypatch.setattr(wsg, "DRAIN_SECONDS", 0.4)
    env = {**_env(site[1]), wsg.ENV_DB: guard.path}
    codes = []
    with guard.publication(A[0]), wsg._operations(guard.path, A[0], 0):
        started = time.monotonic()
        worker = threading.Thread(target=lambda: codes.append(wsg.main(["revoke", "--member", str(A[0])], env)), daemon=True)
        worker.start()
        worker.join(5)
        waited = time.monotonic() - started
    assert codes == [3] and waited < 2, (codes, waited)
    assert guard.epoch(A[0]) == 1 and "실행 중" in capsys.readouterr().err
    assert wsg.main(["revoke", "--member", str(A[0])], env) == 0       # 끝난 뒤 다시 실행하면 완료된다


# ---- 요청 한도는 사용자마다 따로 센다 ----
ONE = {name: {"requests": 1, "seconds": 60, "concurrent": 1, "body_bytes": 10_000_000} for name in ("login", "upload", "github", "approval")}


def _hold(client):
    return client.post("/api/cleanup/unknown/approval", json={"action": "hold"}).status_code


def test_one_member_cannot_use_up_another_members_shared_budget(guarded):
    gh, build = guarded
    sign_in, _, _ = build()
    a, a_again, b = sign_in(), sign_in(), sign_in()
    login(a, gh, A)
    login(a_again, gh, A)
    login(b, gh, B)
    client, _, _ = build(ONE)
    first, second, other = client(), client(), client()
    for limited, signed in ((first, a), (second, a_again), (other, b)):
        limited.cookies.set(SESSION_COOKIE, signed.cookies.get(SESSION_COOKIE), path="/api")
    assert _hold(first) == 404
    assert _hold(second) == 429                                     # 같은 사람의 다른 브라우저는 한 칸을 함께 쓴다
    assert _hold(other) == 404


def test_the_shared_budget_of_a_member_is_the_same_in_every_process(tmp_path):
    first, second = (WorkerGuard(str(tmp_path / "guard.db"), clock=lambda: 10) for _ in range(2))
    budget = wsg.Budget(**ONE["approval"])
    with first.slot("approval", budget, subject="1"):
        with second.slot("approval", budget, subject="2"):
            pass
        with pytest.raises(RequestLimited):
            with second.slot("approval", budget, subject="1"):
                pytest.fail()


def test_a_finished_slot_of_an_absent_member_is_cleaned_up_by_others(tmp_path):
    now = [10]
    guard = WorkerGuard(str(tmp_path / "guard.db"), clock=lambda: now[0])
    budget = wsg.Budget(**ONE["approval"])
    with guard.slot("approval", budget, subject="1"):
        pass
    now[0] += 60
    with guard.slot("approval", budget, subject="2"):
        pass
    with guard.transaction() as db:
        assert db.execute("SELECT count(*) FROM web_slots").fetchone() == (1,)


_OLD_TABLE = "CREATE TABLE web_slots(token TEXT PRIMARY KEY, category TEXT NOT NULL, issued REAL NOT NULL, active INTEGER NOT NULL)"


def _old_file(tmp_path, category, *, active):
    """회원을 구분하지 않던 판이 남긴 파일. 기록이 누구의 것인지 알 수 없다."""
    path = str(tmp_path / "guard.db")
    with wsg.closing(wsg.sqlite3.connect(path)) as db, db:
        db.execute(_OLD_TABLE)
        db.execute("INSERT INTO web_slots VALUES ('old', ?, 10, ?)", (category, active))
    return path


@pytest.mark.parametrize("category,subject", [("login", ""), ("approval", "1"), ("approval", "2")])
def test_a_record_without_a_member_counts_against_everyone_until_it_expires(tmp_path, category, subject):
    now = [10]
    guard = WorkerGuard(_old_file(tmp_path, category, active=0), clock=lambda: now[0])
    budget = wsg.Budget(**ONE[category])
    with pytest.raises(RequestLimited):                          # 판을 올리는 순간에 한도가 다시 채워지지 않는다
        with guard.slot(category, budget, subject):
            pytest.fail()
    now[0] += 60
    with guard.slot(category, budget, subject):
        pass


def test_a_slot_an_old_version_left_active_still_holds_the_concurrency(tmp_path):
    guard = WorkerGuard(_old_file(tmp_path, "approval", active=1), clock=lambda: 1000)
    with pytest.raises(RequestLimited):
        with guard.slot("approval", wsg.Budget(**ONE["approval"]), "1"):
            pytest.fail()


def test_the_previous_version_can_use_the_file_again(tmp_path):
    """되돌리기: 옛 판의 문장 그대로 새 파일에 쓰고 센다. 옛 판은 회원을 구분하지 않으므로 새 기록도 모두 센다."""
    path = str(tmp_path / "guard.db")
    budget = wsg.Budget(**ONE["approval"])
    with WorkerGuard(path, clock=lambda: 10).slot("approval", budget, "1"):
        with wsg.closing(wsg.sqlite3.connect(path)) as db, db:
            assert db.execute("SELECT count(*) FROM web_slots WHERE category='approval' AND active=1").fetchone() == (1,)
            db.execute("INSERT INTO web_slots VALUES (?,?,?,1)", ("old", "approval", 10))


def test_a_member_id_that_ends_like_another_is_a_different_member(tmp_path):
    guard = WorkerGuard(str(tmp_path / "guard.db"), clock=lambda: 10)
    budget = wsg.Budget(**ONE["approval"])
    for subject in ("23", "3", "123", ""):
        with guard.slot("approval", budget, subject):
            pass
