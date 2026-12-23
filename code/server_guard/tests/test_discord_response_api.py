"""S2·S3 오프라인 시험. 실제 Discord·클라우드·운영 API는 호출하지 않는다."""
from functools import partial
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from threading import Barrier

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from server_guard.discord_bot_api import BotPrincipal, bot_router
from server_guard.discord_responses import LinkedAccount, ResponseStore
_PlainResponseStore = ResponseStore  # 전환 전 기본값(버튼 없음) 시험용
ResponseStore = partial(ResponseStore, buttons_enabled=True)  # 전환 뒤(HTTP 수신) 버튼 동작을 시험한다

NOW = datetime(2026, 12, 20, 3, tzinfo=timezone.utc)
USER = "700000000000000011"
OTHER = "700000000000000012"
CHANNEL = "700000000000000021"
MESSAGE = "700000000000000022"


def interaction(offset_ms=0):
    return str((int(NOW.timestamp() * 1000) - 1420070400000 + offset_ms) << 22)


@pytest.fixture
def setup_store(tmp_path):
    links = {USER: LinkedAccount("alice", 1), OTHER: LinkedAccount("bob", 1)}
    store = ResponseStore(tmp_path / "responses.db", account_of=links.get,
                          is_approver=lambda a: a in {"alice", "bob"}, now=lambda: NOW)
    store.add_resource("r", "alice", 1, NOW + timedelta(days=2))
    return store, links


def button(store, action="extend", days=7):
    return store.issue_button("r", "alice", 1, action, days=days if action == "extend" else None,
                              expires=NOW + timedelta(minutes=5))


def resource(store):
    import sqlite3
    with sqlite3.connect(store.database) as db:
        db.row_factory = sqlite3.Row
        return dict(db.execute("SELECT * FROM response_resources WHERE resource_id='r'").fetchone())


def test_extend_and_replay_persist_once(setup_store):
    store, _ = setup_store
    b = button(store)
    assert store.press(b, USER, interaction()).status == "applied"
    assert store.press(b, USER, interaction()).status == "duplicate"
    r = resource(store)
    assert r["expires"] == (NOW + timedelta(days=9)).timestamp()
    assert r["generation"] == 1
    reopened = ResponseStore(store.database, account_of=lambda _: LinkedAccount("alice", 1),
                             is_approver=lambda a: a == "alice", now=lambda: NOW)
    assert reopened.press(b, USER, interaction()).status == "duplicate"


def test_keep_and_new_extension(setup_store):
    store, _ = setup_store
    assert store.press(button(store, "keep"), USER, interaction()).status == "applied"
    assert resource(store)["expires"] is None
    assert store.press(button(store), USER, interaction(-1)).status == "applied"
    assert resource(store)["expires"] == (NOW + timedelta(days=7)).timestamp()


@pytest.mark.parametrize("days", [0, 31, -1, True, None, "7"])
def test_invalid_extension_days(setup_store, days):
    store, _ = setup_store
    with pytest.raises(ValueError):
        button(store, days=days)


def test_only_service_issued_actions(setup_store):
    store, _ = setup_store
    with pytest.raises(ValueError):
        store.issue_button("r", "alice", 1, "delete", expires=NOW + timedelta(minutes=1))
    with pytest.raises(ValueError):
        store.issue_button("r", "alice", 1, "keep", days=1, expires=NOW + timedelta(minutes=1))
    assert store.press("cpc:expiry:" + "a" * 22, USER, interaction()).status == "unknown_button"
    assert store.press("delete", USER, interaction()).status == "unknown_button"


@pytest.mark.parametrize("offset", [-3000, -10000, 1, 1000])
def test_old_or_future_interaction_rejected(setup_store, offset):
    store, _ = setup_store
    assert store.press(button(store), USER, interaction(offset)).status == "stale"
    assert resource(store)["generation"] == 0


def test_expiry_and_identity_are_checked_on_click(setup_store):
    store, links = setup_store
    b = button(store)
    assert store.press(b, OTHER, interaction()).status == "unlinked"
    links[USER] = LinkedAccount("alice", 2)
    assert store.press(b, USER, interaction()).status == "unlinked"
    links[USER] = LinkedAccount("alice", 1)
    store.now = lambda: NOW + timedelta(minutes=5)
    assert store.press(b, USER, str((int(store.now().timestamp() * 1000) - 1420070400000) << 22)).status == "expired"


def test_identity_lookup_failure_closes(setup_store):
    store, _ = setup_store
    b = button(store)

    def unavailable(_):
        raise RuntimeError("offline")

    store.account_of = unavailable
    assert store.press(b, USER, interaction()).status == "identity_unavailable"
    assert resource(store)["generation"] == 0


def test_unowned_requires_current_approver(setup_store):
    store, _ = setup_store
    store.add_resource("unowned", None, 1, NOW)
    b = store.issue_button("unowned", "bob", 1, "keep", expires=NOW + timedelta(minutes=1))
    store.is_approver = lambda _: False
    assert store.press(b, OTHER, interaction()).status == "not_allowed"
    store.is_approver = lambda a: a == "bob"
    assert store.press(b, OTHER, interaction()).status == "applied"


def test_owner_change_invalidates_old_button(setup_store):
    store, _ = setup_store
    b = button(store)
    assert store.change_owner("r", "bob", 1)
    assert store.press(b, USER, interaction()).status == "assignment_changed"
    assert not store.confirm_execution("r", 1, 0)


def test_response_first_blocks_execution(setup_store):
    store, _ = setup_store
    assert store.press(button(store), USER, interaction()).status == "applied"
    assert not store.confirm_execution("r", 1, 0)


def test_execution_first_records_late_and_blocks_deletion(setup_store):
    store, _ = setup_store
    b = button(store)
    assert store.confirm_execution("r", 1, 0)
    assert store.press(b, USER, interaction()).status == "late"
    assert resource(store)["generation"] == 0
    assert not store.mark_deleting("r")


def test_deletion_first_rejects_response(setup_store):
    store, _ = setup_store
    b = button(store)
    assert store.confirm_execution("r", 1, 0)
    assert store.mark_deleting("r")
    assert store.press(b, USER, interaction()).status == "already_deleting"


def test_two_overlapping_responses_do_not_silently_apply(setup_store):
    store, _ = setup_store
    a, b = button(store), button(store, "keep")
    assert store.press(a, USER, interaction()).status == "applied"
    assert store.press(b, USER, interaction(-1)).status == "response_changed"
    assert resource(store)["generation"] == 1


def test_response_and_execution_race_use_one_store(setup_store):
    store, _ = setup_store
    b = button(store)
    barrier = Barrier(2)

    def respond():
        barrier.wait()
        return store.press(b, USER, interaction()).status

    def confirm():
        barrier.wait()
        return store.confirm_execution("r", 1, 0)

    with ThreadPoolExecutor(max_workers=2) as pool:
        p, c = pool.submit(respond), pool.submit(confirm)
        status, confirmed = p.result(), c.result()
    assert (status, confirmed) in (("applied", False), ("late", True))
    if confirmed:
        assert not store.mark_deleting("r")


@pytest.fixture
def client(setup_store):
    store, _ = setup_store
    principals = {
        "test-bot": BotPrincipal("worker-1", frozenset({"presses", "deliveries", "heartbeat"})),
        "test-reader": BotPrincipal("worker-2", frozenset()),
    }
    app = FastAPI()
    app.include_router(bot_router(store, principals.get))
    return TestClient(app)


def auth(token="test-bot"):
    return {"Authorization": "Bearer " + token}


def test_api_authentication_and_scope(client):
    assert client.post("/bot/heartbeat").status_code == 401
    assert client.post("/bot/heartbeat", headers=auth("wrong")).status_code == 401
    assert client.post("/bot/heartbeat", headers=auth("test-reader")).status_code == 403
    assert client.post("/bot/heartbeat", headers=auth()).json() == {"status": "recorded"}


def test_api_press_rejects_client_chosen_action(client, setup_store):
    store, _ = setup_store
    body = {"custom_id": button(store), "discord_user_id": USER, "interaction_id": interaction()}
    assert client.post("/bot/presses", json={**body, "action": "delete"}, headers=auth()).status_code == 422
    before = resource(store)
    # 만료 버튼 응답은 봇 창구로 받지 않는다(설계 7절). 적용은 서명을 검증하는 서비스 진입점에서만 한다.
    response = client.post("/bot/presses", json=body, headers=auth())
    assert response.status_code == 403 and response.json() == {"detail": "press_kind_not_allowed"}
    assert resource(store) == before


def test_delivery_is_unverified_and_idempotent(client):
    body = {"report_id": "report-1", "notice_id": "notice-1", "channel_id": CHANNEL, "message_id": MESSAGE}
    assert client.post("/bot/deliveries", json=body, headers=auth()).json()["status"] == "unverified"
    assert client.post("/bot/deliveries", json=body, headers=auth()).json()["status"] == "duplicate"
    assert client.post("/bot/deliveries", json={**body, "message_id": OTHER}, headers=auth()).status_code == 409
    assert client.post("/bot/deliveries", json={**body, "message_id": "bad"}, headers=auth()).status_code == 422

def test_owner_change_after_confirmation_holds_deletion(setup_store):
    store, _ = setup_store
    b = button(store)
    assert store.confirm_execution("r", 1, 0)
    assert store.change_owner("r", "bob", 1)
    assert resource(store)["phase"] == "hold_assignment"
    assert not store.mark_deleting("r")
    assert store.press(b, USER, interaction()).status == "assignment_changed"


def test_owner_cannot_change_after_deletion_starts(setup_store):
    store, _ = setup_store
    assert store.confirm_execution("r", 1, 0)
    assert store.mark_deleting("r")
    assert not store.change_owner("r", "bob", 1)


def test_revoked_approver_cannot_use_a_service_issued_button(setup_store):
    store, _ = setup_store
    b = store.issue_button("r", "bob", 1, "keep", expires=NOW + timedelta(minutes=1))
    store.is_approver = lambda a: a == "alice"
    assert store.press(b, OTHER, interaction()).status == "not_allowed"
    assert resource(store)["generation"] == 0


@pytest.mark.parametrize("action", ["extend", "keep"])
@pytest.mark.parametrize("account,user,expected", [
    ("alice", USER, "not_allowed"),
    ("bob", OTHER, "applied"),
])
def test_d120_creator_and_approver(setup_store, action, account, user, expected):
    # Every case starts from the same resource, owner, expiry and assignment.
    store, _ = setup_store
    store.is_approver = lambda a: a == "bob"
    before = resource(store)
    issued = store.issue_button("r", account, 1, action,
                                days=7 if action == "extend" else None,
                                expires=NOW + timedelta(minutes=5))
    result = store.press(issued, user, interaction())
    after = resource(store)
    assert (result.status, after["generation"]) == (
        expected, before["generation"] + int(expected == "applied"),
    )
    if expected == "not_allowed":
        assert after == before
    else:
        assert after["expires"] == ((NOW + timedelta(days=9)).timestamp() if action == "extend" else None)


def test_expiry_buttons_are_not_issued_before_http_receive(tmp_path):
    """D-120(2026-12-21 A안): 전환 전 만료 알림에는 연장·유지 버튼도 두지 않는다(대시보드 링크만)."""
    store = _PlainResponseStore(tmp_path / "plain.db", account_of=lambda _: LinkedAccount("alice", 1),
                                is_approver=lambda a: a == "alice", now=lambda: NOW)
    store.add_resource("r", "alice", 1, NOW + timedelta(days=2))
    assert store.buttons_enabled is False
    with pytest.raises(ValueError, match="not enabled"):
        store.issue_button("r", "alice", 1, "keep", expires=NOW + timedelta(minutes=1))
