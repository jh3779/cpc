"""웹 GitHub 로그인(설계 v2) — 로그인한 허용 사용자만, 자기 계획·기록만. GitHub는 가짜로 대신한다(네트워크 없음)."""
from __future__ import annotations

import os
import re
import sqlite3
import subprocess
import sys
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest

pytest.importorskip("fastapi")
from fastapi.routing import APIRoute  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from server_guard import api, web_auth as wa, web_backend as wb, web_history as wh  # noqa: E402
from server_guard.executor import RETENTION_ACTION  # noqa: E402

PUBLIC_URL = "http://127.0.0.1:5173"
SECRET = "s3cr3t" * 7
A, B, STRANGER = (101, "alice"), (102, "bob"), (999, "mallory")


class FakeGitHub:
    """코드 → (토큰, 사용자). 교환·조회 호출을 기록한다."""

    def __init__(self) -> None:
        self.codes: dict[str, tuple[str, tuple[int, str]]] = {}
        self.fail = False
        self.calls: list[str] = []

    def code_for(self, user: tuple[int, str]) -> str:
        code = f"code-{user[1]}-{len(self.codes)}"
        self.codes[code] = (f"ghu_token_{user[1]}_{len(self.codes)}", user)
        return code

    def exchange(self, code: str, redirect_uri: str, *, code_verifier: str) -> str:
        self.verifier = code_verifier
        self.calls.append(f"exchange {redirect_uri}")
        if self.fail or code not in self.codes:
            raise wa.GitHubError("bad_verification_code")
        return self.codes[code][0]

    def user(self, token: str) -> tuple[int, str]:
        self.calls.append("user")
        for tok, user in self.codes.values():
            if tok == token:
                return user
        raise wa.GitHubError("bad token")


def _env(db, **over):
    env = {wa.ENV_AUTH: "github", wa.ENV_CLIENT_ID: "Iv1.testclient", wa.ENV_CLIENT_SECRET: SECRET,
           wa.ENV_ALLOWED: f"{A[0]}, {B[0]}", wa.ENV_PUBLIC_URL: PUBLIC_URL, wh.ENV_WEB_DB: str(db)}
    env.update(over)
    return {k: v for k, v in env.items() if v is not None}


@pytest.fixture
def site(tmp_path, monkeypatch):
    gh = FakeGitHub()
    env = _env(tmp_path / "web.db")
    monkeypatch.setattr(api, "HISTORY", wh.HistoryStore.from_env(env))
    monkeypatch.setattr(api, "AUTH", wa.WebAuth.from_env(env, github=gh))
    monkeypatch.setattr(api, "BACKEND", wb.make_backend({"SERVER_GUARD_WEB_BACKEND": "engine"}))
    return gh, tmp_path / "web.db"


def browser() -> TestClient:
    return TestClient(api.app, base_url="http://127.0.0.1", headers={"Origin": PUBLIC_URL}, follow_redirects=False)


def start(c: TestClient) -> str:
    r = c.get("/api/auth/login")
    assert r.status_code == 302
    loc = urlparse(r.headers["location"])
    assert (loc.scheme, loc.netloc, loc.path) == ("https", "github.com", "/login/oauth/authorize")
    q = parse_qs(loc.query)
    assert q["client_id"] == ["Iv1.testclient"] and q["redirect_uri"] == [f"{PUBLIC_URL}/api/auth/callback"]
    return q["state"][0]


def login(c: TestClient, gh: FakeGitHub, user=A):
    state = start(c)
    r = c.get("/api/auth/callback", params={"code": gh.code_for(user), "state": state})
    assert r.status_code == 302
    return r


def me(c: TestClient):
    return c.get("/api/auth/me").json()


UPLOAD = [("files", ("shop/requirements.txt", b"flask\n", "text/plain")),
          ("files", ("shop/app.py", b"from flask import Flask\napp = Flask(__name__)\n", "text/plain"))]


def design(c: TestClient) -> dict:
    a = c.post("/api/analyze/upload", files=UPLOAD)
    assert a.status_code == 200, a.text
    d = c.post("/api/design/prepare", json={"profile": a.json()["profile"], "design_text": a.json()["design_text"]})
    assert d.status_code == 200 and d.json()["plan_id"], d.text
    return d.json()


def test_cost_comparison_needs_a_login(site):
    gh, _ = site
    c = browser()
    text = '{"project": "shop", "resources": [{"kind": "instance"}]}'
    body = {"profile": {"project": "shop", "kind": "web_app"}, "design_texts": [text, text]}
    assert c.post("/api/design/compare", json=body).status_code == 401
    login(c, gh, A)
    assert c.post("/api/design/compare", json=body).json()["ok"] is True


def test_ops_filters_before_counting_and_action(site, monkeypatch):
    gh, _ = site
    a, b = browser(), browser()
    login(a, gh, A)
    login(b, gh, B)
    first, second, foreign = design(a)["plan_id"], design(a)["plan_id"], design(b)["plan_id"]
    backend = api.BACKEND.cleanup
    cloud, clock = wb.engine_world(first, with_extra=True)
    from datetime import timedelta
    hidden = []
    for pid in (second, foreign, "unknown"):
        hidden.append(cloud._inner.add_instance(tags={"env": "test", "provision-id": pid,
                                                     "expires": "2000-01-01"}, last_activity_ago=timedelta(days=8)))
    monkeypatch.setattr(backend, "_world_for", lambda pid: (cloud, clock))
    url = "/api/ops/status"
    for pid in (foreign, "unknown", "ops-view"):
        assert a.get(url, params={"plan_id": pid}).status_code == 404
    report = a.get(url, params={"plan_id": first}).json()
    assert len(report["items"]) == 4 and report["out_of_scope"] == 0
    assert len(a.get(url, params={"plan_id": second}).json()["items"]) == 1
    actions = a.get(f"/api/ops/{first}/actions").json()
    assert len(actions["stoppable"]) == 1
    for rid in hidden:
        assert rid not in str(report) and rid not in str(actions)
        r = a.post(f"/api/ops/{first}/stop", json={"resource_id": rid, "checked": True, "expected_mode": "engine",
                                                   "server_instance": api.BACKEND.instance})
        assert r.status_code == 409
        assert cloud.get(rid).state == "running"


# ---- ① 세션 없이 열리는 것은 공개 경로뿐 ----
def test_every_route_except_public_ones_needs_a_session(site):
    c = browser()
    checked = 0
    for route in api.app.routes:
        for method in sorted(getattr(route, "methods", None) or ()):
            if method in ("HEAD", "OPTIONS"):
                continue
            path = route.path.replace("{plan_id}", "plan-x")
            if path in api.PUBLIC_PATHS:
                continue
            r = c.request(method, path, json={} if method == "POST" else None)
            assert r.status_code == 401, (method, path, r.status_code)
            checked += 1
    assert checked >= 18                                                  # 새 경로가 생겨도 이 시험이 같이 본다
    assert any(isinstance(r, APIRoute) and r.path == "/api/history" for r in api.app.routes)


# ---- ② 로그인 흐름 ----
def test_private_diagnostics_and_exception(site, monkeypatch, caplog):
    import logging
    marker = "private-placeholder-885"
    caplog.set_level(logging.INFO, logger="server_guard.requests")
    monkeypatch.setattr(api.AUTH, "user_for", lambda _: (_ for _ in ()).throw(RuntimeError(marker)))
    r = browser().get("/api/backend?code=" + marker, headers={"Authorization": marker, "Cookie": "sg_session=" + marker})
    assert r.status_code == 500 and marker not in r.text
    assert r.headers["cache-control"] == "no-store" and r.headers["x-frame-options"] == "DENY"
    assert r.headers["x-request-id"] in caplog.text
    assert all(marker not in rec.getMessage() for rec in caplog.records if rec.name == "server_guard.requests")
    record = logging.LogRecord("uvicorn.access", logging.INFO, "", 0, "%s %s %s %s %s",
                               (marker, "GET", "/api/auth/callback?code=" + marker, "1", 302), None)
    assert logging.getLogger("uvicorn.access").filter(record)
    assert marker not in record.getMessage() and "302" in record.getMessage()
    from uvicorn.logging import AccessFormatter
    formatter = AccessFormatter(fmt="%(client_addr)s %(request_line)s %(status_code)s", use_colors=False)
    line = formatter.format(record)
    assert marker not in line and "GET" in line and "302" in line


def test_pkce_rotation_revocation_and_idle(site, monkeypatch):
    gh, _ = site
    auth = api.AUTH
    state, url = auth.start_login()
    query = parse_qs(urlparse(url).query)
    assert query["code_challenge_method"] == ["S256"]
    user, old = auth.finish_login(gh.code_for(A), state, state)
    digest = wa.hashlib.sha256(gh.verifier.encode()).digest()
    assert query["code_challenge"] == [wa.base64.urlsafe_b64encode(digest).rstrip(b"=").decode()]
    assert gh.verifier not in url
    c = browser()
    c.cookies.set(wa.SESSION_COOKIE, old, domain="127.0.0.1", path="/api")
    login(c, gh, A)
    assert auth.github_token_for(old) is None
    auth.revoke_user(user.github_id)
    assert c.get("/api/history").status_code == 401 and not auth._gh_tokens
    auth.idle_timeout = wa.timedelta(seconds=60)
    login(c, gh, A)
    boundary = wa._now() + auth.idle_timeout
    monkeypatch.setattr(wa, "_now", lambda: boundary)
    assert c.get("/api/history").status_code == 401 and not auth._gh_tokens


def test_revoked_session_is_rechecked_before_approval(site, monkeypatch):
    gh, _ = site
    c = browser()
    login(c, gh, A)
    plan = design(c)["plan_id"]
    original = api._own

    def revoke_after_owner_check(request, plan_id):
        original(request, plan_id)
        api.AUTH.revoke_user(A[0])

    monkeypatch.setattr(api, "_own", revoke_after_owner_check)
    monkeypatch.setattr(api.BACKEND, "ops_stop", lambda *a, **kw: pytest.fail("revoked session"))
    r = c.post(f"/api/ops/{plan}/stop", json={"resource_id": "unused", "checked": True,
             "expected_mode": api.BACKEND.mode, "server_instance": api.BACKEND.instance})
    assert r.status_code == 401
    assert not api.AUTH._gh_tokens


@pytest.mark.parametrize("elapsed, status", [(1799, 200), (1800, 401)])
def test_default_idle_boundary(site, monkeypatch, elapsed, status):
    gh, _ = site
    now = wa._now()
    monkeypatch.setattr(wa, "_now", lambda: now)
    c = browser()
    login(c, gh)
    now += wa.timedelta(seconds=elapsed)
    assert c.get("/api/history").status_code == status
    if status == 401:
        assert not api.AUTH._gh_tokens


def test_login_and_callback_each_have_the_full_budget(site, monkeypatch):
    from server_guard.web_limits import WebLimits
    gh, _ = site
    limits = WebLimits({k: dict(requests=1, seconds=60, concurrent=1, body_bytes=128)
                        for k in ("login", "github", "approval", "upload")}, lambda: 0)
    monkeypatch.setattr(api, "WEB_LIMITS", limits)
    c = browser()
    login(c, gh)
    assert me(c)["user"]["github_id"] == A[0]
    for endpoint in ("login", "callback"):
        retry = c.get("/api/auth/" + endpoint)
        assert retry.status_code == 429 and retry.headers["retry-after"] == "60"


def test_independent_request_limits(site, monkeypatch):
    from server_guard.web_limits import WebLimits
    clock = [0]
    limits = WebLimits({k: dict(requests=1, seconds=5, concurrent=1, body_bytes=32)
                        for k in ("login", "upload", "github", "approval")}, lambda: clock[0])
    monkeypatch.setattr(api, "WEB_LIMITS", limits)
    c = browser()
    assert c.get("/api/auth/login").status_code == 302
    retry = c.get("/api/auth/login")
    assert retry.status_code == 429 and retry.headers["retry-after"] == "5"
    assert c.post("/api/analyze/upload", content=b"x" * 33).status_code == 413
    assert c.get("/api/github/repos").status_code == 401
    assert c.post("/api/cleanup/x/approval", json={}).status_code == 401
    clock[0] += 5
    assert c.get("/api/auth/login").status_code == 302


def test_concurrent_budget_recovers_on_failure_and_keeps_groups_separate():
    import asyncio
    from starlette.requests import Request
    from starlette.responses import Response
    from server_guard.web_limits import WebLimits

    limits = WebLimits({k: dict(requests=10, seconds=5, concurrent=1, body_bytes=64)
                        for k in ("login", "upload", "github", "approval")})
    login_request = Request({"type": "http", "method": "GET", "path": "/api/auth/login", "headers": []})
    other_request = Request({"type": "http", "method": "GET", "path": "/api/github/repos", "headers": []})

    async def ok(_):
        return Response(status_code=200)

    async def while_busy(_):
        assert (await limits.run(login_request, ok)).status_code == 429
        assert (await limits.run(other_request, ok)).status_code == 200
        raise RuntimeError("fake error")

    async def scenario():
        with pytest.raises(RuntimeError):
            await limits.run(login_request, while_busy)
        assert (await limits.run(login_request, ok)).status_code == 200

    asyncio.run(scenario())


def test_an_allowed_user_logs_in_and_nothing_secret_is_stored(site):
    gh, db = site
    c = browser()
    r = login(c, gh, A)
    assert r.headers["location"] == f"{PUBLIC_URL}/"
    cookie = [h for h in r.headers.get_list("set-cookie") if h.startswith(wa.SESSION_COOKIE + "=")][0]
    assert "HttpOnly" in cookie and "SameSite=lax" in cookie and "Path=/api" in cookie
    assert me(c) == {"enabled": True, "user": {"github_id": A[0], "login": A[1]}}
    raw = db.read_bytes()
    session_value = c.cookies[wa.SESSION_COOKIE]
    for secret in (SECRET.encode(), b"ghu_token_", session_value.encode()):
        assert secret not in raw


def test_a_user_outside_the_allow_list_gets_no_session(site):
    gh, db = site
    c = browser()
    r = login(c, gh, STRANGER)
    assert "login=denied" in r.headers["location"]
    assert me(c)["user"] is None and c.get("/api/history").status_code == 401
    assert sqlite3.connect(db).execute("SELECT COUNT(*) FROM sessions").fetchone() == (0,)


@pytest.mark.parametrize("attack", ["no_cookie", "other_state", "reused", "expired", "github_down"])
def test_a_forged_replayed_or_failed_callback_is_refused(site, attack, monkeypatch):
    gh, db = site
    victim, attacker = browser(), browser()
    state = start(victim)
    code = gh.code_for(A)
    if attack == "no_cookie":
        r = attacker.get("/api/auth/callback", params={"code": code, "state": state})      # 공격자가 자기 로그인을 남의 브라우저에서 끝내게 하는 모양
    elif attack == "other_state":
        r = victim.get("/api/auth/callback", params={"code": code, "state": start(attacker)})
    elif attack == "reused":
        assert victim.get("/api/auth/callback", params={"code": code, "state": state}).status_code == 302
        victim.post("/api/auth/logout")
        victim.cookies.set(wa.STATE_COOKIE, state, domain="127.0.0.1", path="/api/auth")
        r = victim.get("/api/auth/callback", params={"code": gh.code_for(A), "state": state})
    elif attack == "expired":
        monkeypatch.setattr(wa, "_now", lambda: wa.datetime.now(wa.timezone.utc) + wa.STATE_TTL + wa.timedelta(seconds=1))
        r = victim.get("/api/auth/callback", params={"code": code, "state": state})
    else:
        gh.fail = True
        r = victim.get("/api/auth/callback", params={"code": code, "state": state})
    assert r.status_code == 302 and "login=failed" in r.headers["location"]
    if attack != "reused":
        assert me(victim)["user"] is None and me(attacker)["user"] is None
    else:
        assert me(victim)["user"] is None


def test_logout_and_expiry_end_the_session(site, monkeypatch):
    gh, _ = site
    c = browser()
    login(c, gh)
    assert c.get("/api/history").status_code == 200
    assert c.post("/api/auth/logout").status_code == 200
    assert c.get("/api/history").status_code == 401
    login(c, gh)
    monkeypatch.setattr(wa, "_now", lambda: wa.datetime.now(wa.timezone.utc) + wa.SESSION_TTL + wa.timedelta(seconds=1))
    assert c.get("/api/history").status_code == 401


def test_logout_is_not_a_get(site):
    gh, _ = site
    c = browser()
    login(c, gh)
    assert c.get("/api/auth/logout").status_code == 405
    assert me(c)["user"] is not None


# ---- ③ 자기 계획만 ----
OTHER_PLAN_CALLS = [
    ("POST", "/api/deploy/aws/connect", lambda p: {"plan_id": p, "role_arn": "arn:aws:iam::123456789012:role/x"}),
    ("POST", "/api/deploy/approval/submit", lambda p: {"plan_id": p, "action": "hold"}),
    ("GET", "/api/ops/status?plan_id={p}", None),
    ("GET", "/api/cleanup/{p}", None),
    ("POST", "/api/cleanup/{p}/backup", lambda p: {}),
    ("GET", "/api/cleanup/{p}/approval", None),
    ("POST", "/api/cleanup/{p}/approval", lambda p: {"action": "hold"}),
    ("GET", "/api/cleanup/{p}/result", None),
    ("GET", "/api/cleanup/{p}/retry-review", None),
    ("GET", "/api/ops/{p}/actions", None),                                                      # 운영 화면 조치(D-089)
    ("POST", "/api/ops/{p}/stop", lambda p: {"resource_id": "i-0001", "checked": True}),
    ("POST", "/api/ops/{p}/start", lambda p: {"resource_id": "i-0001", "checked": True}),
    ("POST", "/api/ops/{p}/retention", lambda p: {"resource_id": f"/aws/lambda/{p[:40]}-test", "checked": True}),
    ("GET", "/api/cleanup/{p}/extra", None),                                                    # 추가 자원 확인(#330)
    ("POST", "/api/cleanup/{p}/extra", lambda p: {"resourceId": "vol-0001", "kind": "volume", "choice": "keep", "digest": "x"}),
]


@pytest.mark.parametrize("method,path,body", OTHER_PLAN_CALLS)
def test_a_user_cannot_touch_someone_elses_plan(site, method, path, body):
    gh, _ = site
    alice, bob = browser(), browser()
    login(alice, gh, A)
    login(bob, gh, B)
    plan = design(alice)["plan_id"]
    url = path.format(p=plan)
    r = bob.request(method, url, json=body(plan) if body else None)
    assert r.status_code == 404, r.text
    assert alice.request(method, url, json=body(plan) if body else None).status_code != 404


def test_unknown_plan_ids_look_the_same_as_other_peoples(site):
    gh, _ = site
    c = browser()
    login(c, gh)
    assert c.get("/api/cleanup/plan-never-made").status_code == 404


def test_the_logged_in_user_is_the_approver(site, monkeypatch):
    gh, _ = site
    seen = []
    real = wb.make_approval
    monkeypatch.setattr(wb, "make_approval", lambda *a, **k: seen.append(k["approver"]) or real(*a, **k))
    c = browser()
    login(c, gh, A)
    d = design(c)
    backend = c.get("/api/backend").json()
    c.post("/api/deploy/aws/connect", json={"plan_id": d["plan_id"], "role_arn": "arn:aws:iam::123456789012:role/x"})
    r = c.post("/api/deploy/approval/submit", json={"plan_id": d["plan_id"], "digest": d["digest"], "fee_confirmed": True,
                                                    "expected_mode": backend["mode"], "server_instance": backend["instance"]})
    assert r.status_code == 200 and seen == [f"github:{A[0]}"]


@pytest.mark.parametrize("path", ["/api/ops/plan-never-made/actions", "/api/ops/plan-never-made/stop", "/api/ops/plan-never-made/start",
                                  "/api/ops/plan-never-made/retention"])
def test_unknown_plans_look_the_same_on_the_ops_actions(site, path):
    gh, _ = site
    c = browser()
    login(c, gh)
    r = c.get(path) if path.endswith("actions") else c.post(path, json={"resource_id": "i-0001", "checked": True})
    assert r.status_code == 404 and r.json()["detail"] == "이 계정의 계획이 아니에요."


def test_the_logged_in_user_approves_ops_actions_and_outside_targets_stay_409(site):
    """운영 화면 조치(D-089)도 승인자는 로그인 사용자다. 계획 소유 확인(남의 계획·없는 계획 = 404)과, 자기 계획 안에서 대상 밖 ID(409)는 섞이지 않는다."""
    gh, _ = site
    c = browser()
    login(c, gh, A)
    plan = design(c)["plan_id"]
    backend = c.get("/api/backend").json()
    guard = {"expected_mode": backend["mode"], "server_instance": backend["instance"], "checked": True}
    rid = c.get(f"/api/ops/{plan}/actions").json()["stoppable"][0]["id"]
    outside = c.post(f"/api/ops/{plan}/stop", json={**guard, "resource_id": "i-does-not-exist"})
    assert outside.status_code == 409 and outside.json()["detail"] == wb.OPS_NOT_STOP_TARGET
    assert c.post(f"/api/ops/{plan}/stop", json={**guard, "resource_id": rid}).json()["ok"]
    assert c.post(f"/api/ops/{plan}/start", json={**guard, "resource_id": rid}).json()["ok"]
    group = c.get(f"/api/ops/{plan}/actions").json()["retention_targets"][0]["id"]
    assert c.post(f"/api/ops/{plan}/retention", json={**guard, "resource_id": group}).json()["ok"]
    issued = [e for e in api.BACKEND.cleanup.session(plan).pipeline.audit.entries if e["event"] == "approval_issued"]
    assert [(e["code"], e["actor"]) for e in issued] == [("stop", f"github:{A[0]}"), ("start", f"github:{A[0]}"),
                                                         (RETENTION_ACTION, f"github:{A[0]}")]


# ---- ④ 기록·경로 분석 ----
def test_each_user_sees_only_their_own_history(site):
    gh, _ = site
    api.HISTORY.record("analysis", mode="engine", project="before-login")            # 로그인 전 기록(주인 없음)
    alice, bob = browser(), browser()
    login(alice, gh, A)
    login(bob, gh, B)
    design(alice)
    assert {i["kind"] for i in alice.get("/api/history").json()["items"]} == {"analysis", "design"}
    assert bob.get("/api/history").json()["items"] == []


def test_server_folder_analysis_is_closed_when_login_is_on(site, tmp_path):
    gh, _ = site
    c = browser()
    login(c, gh)
    assert c.post("/api/analyze", json={"folder": str(tmp_path)}).status_code == 403


def test_a_broken_auth_database_fails_closed(site, monkeypatch):
    gh, _ = site
    c = browser()
    login(c, gh)

    def broken(self):
        raise sqlite3.OperationalError("disk I/O error")
    monkeypatch.setattr(wa.WebAuth, "_connect", broken)
    assert c.get("/api/history").status_code == 503


# ---- ⑤ 설정 ----
@pytest.mark.parametrize("over", [{wa.ENV_CLIENT_ID: None}, {wa.ENV_CLIENT_SECRET: ""}, {wa.ENV_ALLOWED: ""}, {wa.ENV_ALLOWED: "101, alice"},
                                  {wa.ENV_PUBLIC_URL: None}, {wa.ENV_PUBLIC_URL: "ftp://x"}, {wa.ENV_PUBLIC_URL: "http://example.com/app/"},
                                  {wh.ENV_WEB_DB: None}, {wa.ENV_AUTH: "google"}])
def test_incomplete_login_settings_stop_the_server(tmp_path, over):
    with pytest.raises(wa.AuthConfigError) as e:
        wa.WebAuth.from_env(_env(tmp_path / "web.db", **over), github=FakeGitHub())
    assert SECRET not in str(e.value)


def test_login_is_off_by_default_and_cannot_be_mixed_with_real_aws(tmp_path):
    assert not wa.WebAuth.from_env({}).enabled
    with pytest.raises(wa.AuthConfigError):
        api.check_startup(wa.WebAuth.from_env(_env(tmp_path / "web.db"), github=FakeGitHub()), "aws")
    api.check_startup(wa.WebAuth.from_env({}), "aws")


@pytest.mark.parametrize("url", ["https://cpc.example.com", "http://cpc.example.com", "https://CPC.example.com:8443/", "http://127.0.0.1.example.com",
                                 "http://0.0.0.0:8000", "cpc.example.com", "https://cpc.example.com/app", "http://127.0.0.1:99999"])
def test_a_public_address_without_login_stops_the_server(url):
    """공개 주소를 정했다는 것은 밖에서 쓰겠다는 뜻이다. 로그인이 꺼진 채로 뜨면 누구나 계획을 보고 정리를 승인할 수 있다."""
    for off in ({}, {wa.ENV_AUTH: ""}, {wa.ENV_AUTH: "  "}):
        with pytest.raises(wa.AuthConfigError, match=wa.ENV_AUTH):
            wa.WebAuth.from_env({wa.ENV_PUBLIC_URL: url} | off)


@pytest.mark.parametrize("url", ["", "  ", "http://127.0.0.1:5173", "http://localhost", "https://LOCALHOST:443/"])
def test_a_local_address_without_login_still_starts(url):
    assert not wa.WebAuth.from_env({wa.ENV_PUBLIC_URL: url}).enabled


def test_the_server_process_does_not_start_on_a_public_address_without_login(tmp_path):
    env = {k: v for k, v in os.environ.items() if not k.startswith("SERVER_GUARD_")} | {"PYTHONPATH": str(Path(wa.__file__).parents[1])}

    def start(url):
        return subprocess.run([sys.executable, "-c", "import server_guard.api"], env=env | {wa.ENV_PUBLIC_URL: url}, cwd=tmp_path,
                              capture_output=True, text=True, timeout=60)
    refused = start("https://cpc.example.com")
    assert refused.returncode != 0 and "AuthConfigError" in refused.stderr
    assert "make_backend" in refused.stderr                                    # 백엔드를 준비하기 전에 멈춘다
    assert start("http://127.0.0.1:5173").returncode == 0                      # 막는 것은 공개 주소뿐이다


@pytest.mark.parametrize("mode", ["engine", "aws", "aws-start"])
def test_a_refused_address_starts_no_backend_work(monkeypatch, mode):
    """인증 코드를 묻거나 자동 정리를 예약하거나 「서버 시작」을 기록하기 전에 멈춰야 한다."""
    started = []
    for name in ("_engine_cleanup", "_make_aws_backend", "_make_aws_start_backend"):
        monkeypatch.setattr(wb, name, lambda *a, _name=name, **k: started.append(_name))
    env = {wb.ENV_WEB_BACKEND: mode}
    with pytest.raises(wa.AuthConfigError):
        wb.make_backend(env | {wa.ENV_PUBLIC_URL: "https://cpc.example.com"})
    assert started == []
    wb.make_backend(env | {wa.ENV_PUBLIC_URL: "http://127.0.0.1:5173"})
    assert len(started) == 1


def test_a_public_https_address_makes_cookies_secure(tmp_path, monkeypatch):
    gh = FakeGitHub()
    env = _env(tmp_path / "web.db", **{wa.ENV_PUBLIC_URL: "https://cpc.example.com"})
    monkeypatch.setattr(api, "AUTH", wa.WebAuth.from_env(env, github=gh))
    assert browser().get("/api/auth/login").status_code == 403
    public = TestClient(api.app, base_url="https://cpc.example.com")
    assert public.post("/api/auth/logout", headers={"Origin": PUBLIC_URL}).status_code == 403
    assert public.get("/api/auth/me", headers={"host": "cpc.example.com:444"}).status_code == 403
    r = TestClient(api.app, base_url="https://cpc.example.com", follow_redirects=False).get("/api/auth/login")
    assert "Secure" in r.headers["set-cookie"] and "redirect_uri=https%3A%2F%2Fcpc.example.com%2Fapi%2Fauth%2Fcallback" in r.headers["location"]


def test_me_answers_when_login_is_off():
    assert TestClient(api.app, base_url="http://127.0.0.1").get("/api/auth/me").json() == {"enabled": False, "user": None}


def test_logout_kills_the_session_on_the_server_not_just_the_cookie(site):
    gh, _ = site
    c = browser()
    login(c, gh)
    copied = c.cookies[wa.SESSION_COOKIE]                                 # 누군가 쿠키를 복사해 두었다
    c.post("/api/auth/logout")
    c.cookies.set(wa.SESSION_COOKIE, copied, domain="127.0.0.1", path="/api")
    assert c.get("/api/history").status_code == 401


# ---- 공개 주소(#215 2차 리뷰): 설정한 주소의 Host·Origin을 받고, 로컬이 아니면 HTTPS만 ----
def test_a_configured_public_https_address_is_served(tmp_path, monkeypatch):
    gh = FakeGitHub()
    env = _env(tmp_path / "web.db", **{wa.ENV_PUBLIC_URL: "https://cpc.example.com"})
    monkeypatch.setattr(api, "HISTORY", wh.HistoryStore.from_env(env))
    monkeypatch.setattr(api, "AUTH", wa.WebAuth.from_env(env, github=gh))
    c = TestClient(api.app, base_url="https://cpc.example.com", headers={"Origin": "https://cpc.example.com"}, follow_redirects=False)
    state = urlparse(c.get("/api/auth/login").headers["location"])
    r = c.get("/api/auth/callback", params={"code": gh.code_for(A), "state": parse_qs(state.query)["state"][0]})
    assert r.status_code == 302 and r.headers["location"] == "https://cpc.example.com/"
    assert c.get("/api/history").status_code == 200
    assert c.post("/api/auth/logout").status_code == 200
    other = TestClient(api.app, base_url="https://evil.example.com", headers={"Origin": "https://evil.example.com"})
    assert other.get("/api/auth/me").status_code == 403                  # 설정하지 않은 주소는 여전히 받지 않는다


def test_a_public_address_that_is_not_local_must_use_https(tmp_path):
    with pytest.raises(wa.AuthConfigError):
        wa.WebAuth.from_env(_env(tmp_path / "web.db", **{wa.ENV_PUBLIC_URL: "http://cpc.example.com"}), github=FakeGitHub())


def test_the_public_address_is_not_allowed_when_login_is_off():
    c = TestClient(api.app, base_url="https://cpc.example.com")
    assert c.get("/api/health").status_code == 403


# ---- 같은 출처(#215 2차 리뷰): 화면은 /api를 상대 경로로 부르고 개발 서버가 API 서버로 넘긴다 ----
FRONTEND = Path(__file__).resolve().parents[3] / "frontend"


def test_the_screen_calls_the_api_on_the_same_origin():
    vite = (FRONTEND / "vite.config.ts").read_text(encoding="utf-8")
    assert re.search(r"proxy:\s*\{\s*'/api':\s*\{\s*target:\s*'http://127\.0\.0\.1:8000'", vite)
    assert "host: '127.0.0.1'" in vite and "port: 5173" in vite
    for rel in ("src/lib/apiClient.ts", "src/api/analyze.ts"):
        text = (FRONTEND / rel).read_text(encoding="utf-8")
        assert re.search(r"VITE_API_BASE_URL[^\n]*\?\?\s*''", text), rel             # 기본값은 같은 출처(빈 문자열)
        assert "127.0.0.1:8000" not in re.sub(r"//[^\n]*", "", text), rel


# ---- #215 3차 리뷰: 공개 주소를 브라우저와 같은 출처로 정규화한다 ----
@pytest.mark.parametrize("configured", ["https://cpc.example.com:443", "https://CPC.Example.com", "HTTPS://cpc.example.com:443/"])
def test_a_public_address_is_normalised_like_a_browser_origin(tmp_path, monkeypatch, configured):
    gh = FakeGitHub()
    env = _env(tmp_path / "web.db", **{wa.ENV_PUBLIC_URL: configured})
    monkeypatch.setattr(api, "HISTORY", wh.HistoryStore.from_env(env))
    monkeypatch.setattr(api, "AUTH", wa.WebAuth.from_env(env, github=gh))
    assert api.AUTH.public_url == "https://cpc.example.com" and api.AUTH.callback_url == "https://cpc.example.com/api/auth/callback"
    c = TestClient(api.app, base_url="https://cpc.example.com", headers={"Origin": "https://cpc.example.com"}, follow_redirects=False)
    state = parse_qs(urlparse(c.get("/api/auth/login").headers["location"]).query)["state"][0]
    assert c.get("/api/auth/callback", params={"code": gh.code_for(A), "state": state}).status_code == 302
    assert c.post("/api/auth/logout").status_code == 200


def test_a_non_default_port_is_kept(tmp_path):
    auth = wa.WebAuth.from_env(_env(tmp_path / "web.db", **{wa.ENV_PUBLIC_URL: "https://cpc.example.com:8443"}), github=FakeGitHub())
    assert auth.public_url == "https://cpc.example.com:8443"


@pytest.mark.parametrize("bad", ["https://cpc.example.com:0", "https://cpc.example.com:99999"])
def test_an_impossible_port_stops_the_server(tmp_path, bad):
    with pytest.raises(wa.AuthConfigError):
        wa.WebAuth.from_env(_env(tmp_path / "web.db", **{wa.ENV_PUBLIC_URL: bad}), github=FakeGitHub())


@pytest.mark.parametrize("mode", ["mock", "engine"])
def test_session_does_not_authorize_cleanup(site, monkeypatch, mode):
    gh, _ = site
    c, other = browser(), browser()
    login(c, gh, A)
    login(other, gh, B)
    plan = design(c)["plan_id"]
    backend = wb.make_backend({"SERVER_GUARD_WEB_BACKEND": mode})
    monkeypatch.setattr(api, "BACKEND", backend)
    url = f"/api/cleanup/{plan}/approval"
    guard = {"checked": True, "expected_mode": mode, "server_instance": c.get("/api/backend").json()["instance"],
             "verified": True, "approver": "owner"}
    assert c.get(url).status_code == 200
    assert c.post(url, json={"action": "hold"}).status_code == 200
    if backend.cleanup:
        monkeypatch.setattr(backend.cleanup, "submit", lambda *a, **kw: pytest.fail("unverified submit"))
    for action in ("resume", "approve", "approve"):
        payload = dict(guard, action=action)
        assert other.post(url, json=payload).status_code == 404
        for context in ("initial", "retry"):
            response = c.post(url, params={"context": context}, json=payload)
            assert response.status_code == 403
            assert "재인증" in response.json()["detail"]
    assert c.get(url).json()["held"]
    if backend.cleanup:
        session = backend.cleanup.session(plan)
        assert not session.approved_at
        assert not any(e["event"] == "approval_issued" for e in session.pipeline.audit.entries)


def _one_request_budget(monkeypatch):
    from server_guard.web_limits import WebLimits
    limits = WebLimits({k: dict(requests=1, seconds=60, concurrent=1, body_bytes=128)
                        for k in ("login", "upload", "github", "approval")}, lambda: 0)
    monkeypatch.setattr(api, "WEB_LIMITS", limits)


def test_anonymous_requests_do_not_use_up_a_signed_in_users_budget(site, monkeypatch):
    gh, _ = site
    alice, stranger = browser(), browser()
    login(alice, gh, A)
    _one_request_budget(monkeypatch)
    assert stranger.post("/api/cleanup/x/approval", json={}).status_code == 401
    assert stranger.post("/api/cleanup/x/approval", json={}).status_code == 429
    assert alice.post("/api/cleanup/x/approval", json={}).status_code != 429
    assert alice.post("/api/cleanup/x/approval", json={}).status_code == 429


def test_each_signed_in_user_has_a_separate_budget_shared_by_their_sessions(site, monkeypatch):
    gh, _ = site
    alice, alice_again, bob = browser(), browser(), browser()
    login(alice, gh, A)
    login(alice_again, gh, A)
    login(bob, gh, B)
    _one_request_budget(monkeypatch)
    assert alice.get("/api/github/repos").status_code != 429
    assert alice_again.get("/api/github/repos").status_code == 429
    assert bob.get("/api/github/repos").status_code != 429


def test_a_refused_request_does_not_keep_the_session_alive(site, monkeypatch):
    gh, _ = site
    alice = browser()
    login(alice, gh, A)
    _one_request_budget(monkeypatch)
    assert alice.get("/api/github/repos").status_code != 429

    def seen():
        return api.AUTH._run(lambda db: db.execute("SELECT seen_at FROM session_activity").fetchall())
    before = seen()
    assert alice.get("/api/github/repos").status_code == 429 and seen() == before
    assert alice.get("/api/auth/me").status_code == 200


@pytest.mark.parametrize("change", ["idle", "expired", "not_allowed"])
def test_a_session_that_is_no_longer_valid_uses_the_shared_budget(site, monkeypatch, change):
    gh, _ = site
    alice = browser()
    login(alice, gh, A)
    token = alice.cookies.get("sg_session")
    assert api.AUTH.session_member(token) == A[0]
    past = "2000-01-01T00:00:00+00:00"
    if change == "idle":
        api.AUTH._run(lambda db: db.execute("UPDATE session_activity SET seen_at=?", (past,)))
    elif change == "expired":
        api.AUTH._run(lambda db: db.execute("UPDATE sessions SET expires_at=?", (past,)))
    else:
        monkeypatch.setattr(api.AUTH, "allowed", frozenset())
    assert api.AUTH.session_member(token) is None
    assert api.AUTH.user_for(token) is None                      # 두 확인이 같은 조건을 본다


def test_values_the_caller_controls_do_not_open_a_new_budget(site, monkeypatch):
    _one_request_budget(monkeypatch)
    first, forged = browser(), browser()
    forged.cookies.set("sg_session", "made-up-session-value")
    assert first.get("/api/github/repos").status_code == 401
    assert forged.get("/api/github/repos", headers={"x-forwarded-for": "203.0.113.9"}).status_code == 429
