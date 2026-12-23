"""`/bot/presses`는 연결 DM 확인만 받고, 만료·방치 응답은 서명을 검증하는 서비스 진입점에서만 적용한다(설계 7절).
실제 Discord·서명 검증기·HTTP 수신은 사용하지 않는다(검증기는 주입한 모의)."""
import json
from datetime import datetime, timedelta, timezone
from functools import partial

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from server_guard.discord_account_link import LinkStore
from server_guard.discord_bot_api import LINK_BUTTON_PREFIX, BotPrincipal, bot_router
from server_guard.discord_interactions import MAX_BODY_BYTES, ServiceInteractionEntry
from server_guard.discord_responses import LinkedAccount, ResponseStore

_PlainResponseStore = ResponseStore  # 전환 전 기본값(버튼 없음)
ResponseStore = partial(ResponseStore, buttons_enabled=True)  # 전환 뒤(HTTP 수신) 버튼 동작을 시험한다

NOW = datetime(2026, 12, 22, 3, tzinfo=timezone.utc)
USER = "700000000000000011"
OTHER = "700000000000000012"
FRESH = str((int(NOW.timestamp() * 1000) - 1420070400000) << 22)
BOT = {"Authorization": "Bearer bot"}


def _links(tmp_path):
    return LinkStore(tmp_path / "links.db", login_enabled=True, now=lambda: NOW,
                     can_view_team=lambda _: True, emergency_open=lambda _: False, verify_notice=lambda _: True)


def _client(links, tmp_path, *, with_links=True):
    store = ResponseStore(tmp_path / "responses.db", account_of=lambda _: None, is_approver=lambda _: False, now=lambda: NOW)
    principals = {"bot": BotPrincipal("worker-1", frozenset({"presses"}))}
    app = FastAPI()
    app.include_router(bot_router(store, principals.get, links=links if with_links else None))
    return TestClient(app)


def _press(client, custom_id, user=USER, interaction=FRESH):
    return client.post("/bot/presses", headers=BOT,
                       json={"custom_id": custom_id, "discord_user_id": user, "interaction_id": interaction})


# ---- /bot/presses: 연결 DM 확인만 ----
def test_dm_confirmation_goes_through_the_bot_route(tmp_path):
    links = _links(tmp_path)
    attempt = links.start(1, "session", USER, kind="first")
    client = _client(links, tmp_path)
    response = _press(client, LINK_BUTTON_PREFIX + attempt.buttons["new"])
    assert response.status_code == 200 and response.json() == {"status": "confirmed"}
    assert _press(client, LINK_BUTTON_PREFIX + attempt.buttons["new"]).json() == {"status": "invalid"}   # 한 번 쓴 값
    other = links.start(2, "session", OTHER, kind="first")
    assert _press(client, LINK_BUTTON_PREFIX + other.buttons["new"], user=USER).json() == {"status": "wrong_account"}


@pytest.mark.parametrize("custom_id", ["cpc:expiry:" + "a" * 22, "cpc:idle:" + "a" * 22, "delete", "a" * 43, ""])
def test_everything_but_a_link_confirmation_is_refused(tmp_path, custom_id):
    client = _client(_links(tmp_path), tmp_path)
    response = _press(client, custom_id)
    assert response.status_code == 403 and response.json() == {"detail": "press_kind_not_allowed"}


def test_link_confirmation_needs_the_link_store(tmp_path):
    client = _client(None, tmp_path, with_links=False)
    response = _press(client, LINK_BUTTON_PREFIX + "a" * 43)
    assert response.status_code == 503 and response.json() == {"detail": "link_confirmation_unavailable"}
    # 허용하지 않는 종류는 연결 저장소가 없어도 같은 이유로 거절한다.
    assert _press(client, "cpc:expiry:" + "a" * 22).status_code == 403


# ---- 서비스 진입점: 서명을 검증한 본문만 적용 ----
@pytest.fixture
def world(tmp_path):
    accounts = {USER: LinkedAccount("alice", 1)}
    store = ResponseStore(tmp_path / "shared.db", account_of=accounts.get, is_approver=lambda a: a == "alice", now=lambda: NOW)
    store.add_resource("r", "alice", 1, NOW + timedelta(days=2))
    button = store.issue_button("r", "alice", 1, "extend", days=7, expires=NOW + timedelta(minutes=5))
    return store, button


def _body(custom_id, *, user=None, member=None, interaction=FRESH):
    data = {"id": interaction, "data": {"custom_id": custom_id}}
    if member is not None:
        data["member"] = {"user": {"id": member}}
    if user is not None:
        data["user"] = {"id": user}
    return json.dumps(data).encode()


def test_only_a_verified_body_is_applied(world):
    store, button = world
    seen = []

    def verify(body, signature, timestamp):
        seen.append((body, signature, timestamp))
        return signature == "good"

    entry = ServiceInteractionEntry(store, verify=verify)
    body = _body(button, member=USER)
    assert entry.handle(body, "forged", "1")["status"] == "signature_invalid"
    assert entry.handle(body, "good", "1")["status"] == "applied"
    assert entry.handle(body, "good", "1")["status"] == "duplicate"
    assert [s for _, s, _ in seen] == ["forged", "good", "good"]
    assert all(b == body for b, _, _ in seen)   # 검증기는 받은 본문 그대로를 본다


def test_the_body_is_not_read_before_it_is_verified(world):
    store, _ = world
    entry = ServiceInteractionEntry(store, verify=lambda *_: False)
    assert entry.handle(b"{not json", "x", "1")["status"] == "signature_invalid"   # 해석 오류가 아니라 서명 오류


def test_verifier_failure_applies_nothing(world):
    store, button = world

    def broken(*_):
        raise RuntimeError("verifier down")

    assert ServiceInteractionEntry(store, verify=broken).handle(_body(button, member=USER), "g", "1")["status"] == "verification_unavailable"
    assert ServiceInteractionEntry(store, verify=lambda *_: "yes").handle(_body(button, member=USER), "g", "1")["status"] == "signature_invalid"   # True만 통과


@pytest.mark.parametrize("body", [
    b"{not json", b"[]", b"null", json.dumps({"id": FRESH}).encode(),
    json.dumps({"id": FRESH, "data": {"custom_id": ""}, "user": {"id": USER}}).encode(),
    json.dumps({"id": FRESH, "data": {"custom_id": "cpc:expiry:" + "a" * 22}}).encode(),   # 누른 사람 없음
    json.dumps({"id": 7, "data": {"custom_id": "cpc:expiry:" + "a" * 22}, "user": {"id": USER}}).encode(),
])
def test_a_verified_but_malformed_body_is_invalid(world, body):
    store, _ = world
    assert ServiceInteractionEntry(store, verify=lambda *_: True).handle(body, "g", "1")["status"] == "invalid"


def test_oversized_or_wrong_typed_input_is_invalid(world):
    store, button = world
    called = []
    entry = ServiceInteractionEntry(store, verify=lambda *a: called.append(a) or True)
    assert entry.handle(b"x" * (MAX_BODY_BYTES + 1), "g", "1")["status"] == "invalid"
    assert entry.handle(_body(button, member=USER).decode(), "g", "1")["status"] == "invalid"   # bytes가 아님
    assert entry.handle(_body(button, member=USER), None, "1")["status"] == "invalid"
    assert called == []   # 검증기까지 가지 않는다


def test_a_direct_message_user_field_is_accepted(world):
    store, button = world
    entry = ServiceInteractionEntry(store, verify=lambda *_: True)
    assert entry.handle(_body(button, user=USER), "g", "1")["status"] == "applied"   # DM에서는 member 대신 user


def test_unknown_and_link_values_are_not_applied_here(world):
    store, _ = world
    entry = ServiceInteractionEntry(store, verify=lambda *_: True)
    for custom_id in ("delete", LINK_BUTTON_PREFIX + "a" * 43, "cpc:expiry:" + "z" * 22):
        assert entry.handle(_body(custom_id, member=USER), "g", "1")["status"] == "unknown_button"
    assert entry.handle(_body("cpc:idle:" + "z" * 22, member=USER), "g", "1")["status"] == "unknown_button"   # watch 없음


def test_before_the_transition_no_button_exists_to_apply(tmp_path):
    plain = _PlainResponseStore(tmp_path / "plain.db", account_of=lambda _: None, is_approver=lambda _: False, now=lambda: NOW)
    plain.add_resource("r", "alice", 1, NOW + timedelta(days=2))
    with pytest.raises(ValueError):   # 전환 전에는 발급하지 않는다(D-120)
        plain.issue_button("r", "alice", 1, "extend", days=7, expires=NOW + timedelta(minutes=5))
    entry = ServiceInteractionEntry(plain, verify=lambda *_: True)
    assert entry.handle(_body("cpc:expiry:" + "a" * 22, member=USER), "g", "1")["status"] == "unknown_button"
