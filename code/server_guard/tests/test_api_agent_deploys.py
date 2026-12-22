"""배포 목록 API는 가짜 기록 저장소로만 시험한다."""
from types import SimpleNamespace

import pytest

pytest.importorskip("fastapi")

from fastapi.testclient import TestClient

from server_guard.web_auth import AuthStoreError, User, WebAuth
from server_guard.web_history import DeploymentEvent, HistoryReadError

ROUTE = "/api/agent/deploys"
NOT_AVAILABLE = "배포 기록을 볼 수 없어요. 아래 버튼으로 바로 시작할 수 있어요."
FIRST = "2026-12-13T01:00:00+00:00"
LATER = "2026-12-13T02:00:00+00:00"


class FakeHistory:
    def __init__(self, rows=(), *, enabled=True, read_error=False):
        self.enabled = enabled
        self.rows = rows
        self.read_error = read_error
        self.calls = []

    def deployment_events(self, *, owner=None, owned_only=False):
        self.calls.append((owner, owned_only))
        if self.read_error:
            raise HistoryReadError("internal storage detail")
        return [row for row_owner, row in self.rows if not owned_only or row_owner == owner]


@pytest.fixture
def site(monkeypatch):
    monkeypatch.setenv("SERVER_GUARD_WEB_BACKEND", "mock")
    monkeypatch.delenv("SERVER_GUARD_WEB_AUTH", raising=False)
    monkeypatch.delenv("SERVER_GUARD_WEB_DB", raising=False)
    from server_guard import api

    store = FakeHistory()
    monkeypatch.setattr(api, "AUTH", WebAuth(enabled=False))
    monkeypatch.setattr(api, "BACKEND", SimpleNamespace(mode="mock"))
    monkeypatch.setattr(api, "HISTORY", store)
    with TestClient(api.app, base_url="http://localhost") as client:
        yield api, client, store


def test_empty_history_returns_the_exact_empty_list_contract(site):
    _, client, store = site
    response = client.get(ROUTE)
    assert response.status_code == 200
    assert response.json() == {"deploys": []}
    assert store.calls == [(None, False)]


@pytest.mark.parametrize("enabled", [False, True])
def test_disabled_or_unreadable_history_returns_fixed_503(site, enabled):
    _, client, store = site
    store.enabled = enabled
    store.read_error = True
    response = client.get(ROUTE)
    assert response.status_code == 503
    assert response.json() == {"detail": NOT_AVAILABLE}
    assert store.calls == ([(None, False)] if enabled else [])


@pytest.mark.parametrize(("teardown", "app_status", "expected"), [
    (None, "app_failed", "deployed"),
    ("teardown_started", None, "removing"),
    ("teardown_done", "app_gone", "removed"),
    ("teardown_left", None, "check_needed"),
    ("teardown_failed", None, "check_needed"),
])
def test_list_groups_history_and_uses_the_latest_lifecycle_status(site, teardown, app_status, expected):
    _, client, store = site
    store.rows = [
        (None, DeploymentEvent("plan-one", FIRST, "project-one", "held", False)),
        (None, DeploymentEvent("plan-one", LATER, "project-one", "created", True)),
    ]
    for status in [teardown, app_status]:
        if status is not None:
            store.rows.append((None, DeploymentEvent("plan-one", LATER, "project-one", status, False)))
    response = client.get(ROUTE)
    assert response.status_code == 200
    assert response.json() == {"deploys": [{
        "plan_id": "plan-one", "project": "project-one", "deployed_at": FIRST, "status": expected,
    }]}


def test_partial_creation_is_visible_and_plans_without_resources_are_excluded(site):
    _, client, store = site
    store.rows = [
        (None, DeploymentEvent("plan-empty", FIRST, "empty", "approved", False)),
        (None, DeploymentEvent("plan-denied", FIRST, "denied", "denied", False)),
        (None, DeploymentEvent("plan-complete", FIRST, "completed", "created", True)),
        (None, DeploymentEvent("plan-partial", LATER, "partial", "failed", True)),
    ]
    response = client.get(ROUTE)
    assert response.status_code == 200
    assert response.json() == {"deploys": [
        {"plan_id": "plan-partial", "project": "partial", "deployed_at": LATER, "status": "check_needed"},
        {"plan_id": "plan-complete", "project": "completed", "deployed_at": FIRST, "status": "deployed"},
    ]}


def test_login_session_scopes_the_list_and_ignores_query_ownership(site, monkeypatch):
    api, client, store = site

    def user_for(cookie):
        if cookie == "unreadable-session":
            raise AuthStoreError("test error")
        return User(1, "test-user") if cookie == "test-session" else None

    monkeypatch.setattr(api, "AUTH", SimpleNamespace(
        enabled=True, public_host="localhost", public_origin="http://localhost", user_for=user_for,
    ))
    store.rows = [
        (1, DeploymentEvent("plan-own", FIRST, "own project", "created", True)),
        (2, DeploymentEvent("plan-other", FIRST, "other project", "created", True)),
        (None, DeploymentEvent("plan-legacy", FIRST, "older project", "created", True)),
    ]

    assert client.get(ROUTE).status_code == 401
    broken = {"Cookie": f"{api.SESSION_COOKIE}=unreadable-session"}
    assert client.get(ROUTE, headers=broken).status_code == 503
    assert not store.calls

    headers = {"Cookie": f"{api.SESSION_COOKIE}=test-session"}
    response = client.get(ROUTE, params={"owner": "2", "owned_only": "false"}, headers=headers)
    assert response.status_code == 200
    assert response.json() == {"deploys": [{
        "plan_id": "plan-own", "project": "own project", "deployed_at": FIRST, "status": "deployed",
    }]}
    assert store.calls == [(1, True)]


def test_host_and_cross_origin_preflight_use_the_existing_checks(site):
    _, client, store = site
    assert client.get(ROUTE, headers={"Host": "external.example"}).status_code == 403

    origin = {"Access-Control-Request-Method": "GET"}
    external = client.options(ROUTE, headers={**origin, "Origin": "http://external.example"})
    local = client.options(ROUTE, headers={**origin, "Origin": "http://localhost:5173"})
    assert external.status_code == 400
    assert local.status_code == 200
    assert "Access-Control-Allow-Origin" not in external.headers
    assert local.headers["Access-Control-Allow-Origin"] == "http://localhost:5173"
    assert not store.calls


def test_api_reads_sqlite_without_changing_deployment_history(site, tmp_path, monkeypatch):
    from server_guard.web_history import HistoryStore

    api, client, _ = site
    path = tmp_path / "history.db"
    history = HistoryStore(path)
    monkeypatch.setattr(api, "HISTORY", history)
    history.record("design", mode="engine", plan_id="plan-shop", project="shop")
    history.record("deploy", mode="engine", plan_id="plan-shop", status="created",
                   detail={"status": "created", "created": ["i-demo"]})
    history.record("deploy", mode="engine", plan_id="plan-shop", status="teardown_done")
    history.record("deploy", mode="engine", plan_id="plan-shop", status="app_ok")
    before = path.read_bytes()
    response = client.get(ROUTE)
    assert response.status_code == 200
    row, = response.json()["deploys"]
    assert (row["plan_id"], row["project"], row["status"]) == ("plan-shop", "shop", "removed")
    assert path.read_bytes() == before
