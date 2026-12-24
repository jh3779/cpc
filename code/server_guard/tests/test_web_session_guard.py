"""세션 가드를 실제 앱 바깥에 건 상태의 HTTP 시험(GitHub는 가짜, 클라우드는 모의)."""
import json

import pytest

pytest.importorskip("fastapi")
from fastapi.testclient import TestClient  # noqa: E402

from server_guard import api, web_session_guard as wsg  # noqa: E402
from server_guard.web_auth import SESSION_COOKIE  # noqa: E402
from server_guard.web_worker_guard import WorkerGuard  # noqa: E402
from test_web_auth import A, B, PUBLIC_URL, design, login, site  # noqa: E402,F401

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


def test_a_revocation_during_the_request_keeps_the_answer_back(guarded, monkeypatch):
    gh, build = guarded
    client, guard, _ = build()
    a = client()
    login(a, gh, A)
    plan = design(a)["plan_id"]
    real = api.BACKEND.cleanup.session

    def revoke_while_working(plan_id):
        session = real(plan_id)
        guard.revoke(A[0], lambda _member: None)                    # 세션 행은 남아도 세대가 올라간다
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
    assert a.get("/api/history").status_code == 403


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
