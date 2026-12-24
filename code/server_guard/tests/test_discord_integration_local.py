"""S2~S5 연결 모형 시험. 외부 서비스·실제 HTTP 인증은 사용하지 않는다."""
import json
from functools import partial
from datetime import timedelta

from fastapi import FastAPI
from fastapi.testclient import TestClient

from server_guard.discord_account_link import (
    AuthenticatedLinkFlow, LinkStore, MockableLinkOAuth, NoticeEvidence,
)
from server_guard.discord_bot_api import BotPrincipal, bot_router
from server_guard.discord_interactions import ServiceInteractionEntry
from server_guard.discord_notifications import DeliveryState, DeliveryStore, Destination, ExpiryNotice, NotificationDelivery
from server_guard.discord_responses import ResponseStore
from server_guard.discord_watchdog import (
    WatchStore, collect_watch_status, deliver_watch_notice, plan_watch_notices, prepare_snooze_button,
)
from server_guard.web_auth import WebAuth
ResponseStore = partial(ResponseStore, buttons_enabled=True)  # 전환 뒤(HTTP 수신) 버튼 동작을 시험한다
WatchStore = partial(WatchStore, buttons_enabled=True)

A = "700000000000000011"
B = "700000000000000012"
CHANNEL = "700000000000000021"
MESSAGE = "700000000000000022"


class Clock:
    def __init__(self, now):
        self.value = now

    def __call__(self):
        return self.value

    def interaction(self):
        return str((int(self.value.timestamp() * 1000) - 1420070400000) << 22)


class GitHub:
    def exchange(self, code, redirect_uri, *, code_verifier=None):
        return "fake-token"

    def user(self, token):
        return 101, "alice"


class Discord:
    post_timeout = timedelta(seconds=1)

    def __init__(self):
        self.posts = []

    def request(self, method, path, *, body=None, query=None):
        self.posts.append((method, path, body))
        return 201, {"id": MESSAGE}


def link(flow, oauth, clock, session, new, *, old=None):
    attempt = flow.start(session, new, kind="add" if old else "first", old_id=old)
    if old:
        assert flow.store.confirm_dm(attempt.buttons["old"], old, clock.interaction()) == "waiting"
    assert flow.store.confirm_dm(attempt.buttons["new"], new, clock.interaction()) == "confirmed"
    state, _ = oauth.start(attempt.attempt_id, session)
    assert oauth.callback(code="fake", state=state, cookie_state=state, session=session) == "linked"


def test_link_notice_response_snooze_and_takeover(world, tmp_path):
    clock = Clock(world.clock.now())
    db = tmp_path / "shared.db"
    auth = WebAuth(enabled=True, db_path=tmp_path / "web.db", client_id="test",
                   allowed=frozenset({101}), public_url="http://127.0.0.1", github=GitHub())
    state, _ = auth.start_login()
    _, session = auth.finish_login("fake", state, state)
    links = LinkStore(db, login_enabled=True, now=clock, can_view_team=lambda _: True,
                      emergency_open=lambda _: False, verify_notice=lambda _: True)
    flow = AuthenticatedLinkFlow(links, auth)
    oauth = MockableLinkOAuth(flow, GitHub())
    link(flow, oauth, clock, session, A)
    assert not links.deletion_ready(101)
    assert links.confirm_first_notice(NoticeEvidence(101, 1, CHANNEL, MESSAGE))

    iid = world.fake.add_instance(tags={"env": "test", "owner": "alice"}, last_activity_ago=timedelta(days=4))
    resource = f"instance:{iid}"
    responses = ResponseStore(db, account_of=links.linked_account, is_approver=lambda account: account == "101", now=clock)
    responses.add_resource(resource, "101", 1, clock() + timedelta(days=2))
    watch = WatchStore(db, now=clock)
    lease = watch.tick("primary", None, discord_connected=True)
    assert watch.tick("standby", None, discord_connected=True) is None
    notice, = plan_watch_notices(collect_watch_status(world.cloud, world.clock.now()), watch)
    assert notice.resource == resource
    transport = Discord()
    delivery = NotificationDelivery(DeliveryStore(db), transport, lambda *_: None, lambda _: True, clock,
                                    lease=timedelta(seconds=5), confirmation_delay=timedelta(seconds=2),
                                    retry_delay=timedelta(seconds=1))
    destination = Destination(CHANNEL, A, True)
    args = dict(assignment=1, dashboard_url="https://example.invalid/resource")
    sent = deliver_watch_notice(watch, lease, notice, delivery, destination, **args)
    assert sent.state == DeliveryState.DELIVERED
    assert deliver_watch_notice(watch, lease, notice, delivery, destination, **args) == sent
    assert len(transport.posts) == 1

    snooze = prepare_snooze_button(watch, notice, expires=clock() + timedelta(minutes=5),
                                   owner_of=responses.current_owner, version_of=links.account_version,
                                   is_approver=responses.is_approver)
    assert snooze
    extend = responses.issue_button(resource, "101", 1, "extend", days=7, expires=clock() + timedelta(minutes=5))
    principals = {"ok": BotPrincipal("primary", frozenset({"presses", "deliveries", "heartbeat"})),
                  "limited": BotPrincipal("standby", frozenset({"heartbeat"}))}
    app = FastAPI()
    app.include_router(bot_router(responses, principals.get, watch=watch, links=links))
    client = TestClient(app)
    report = {"report_id": "r1", "notice_id": sent.notice_id, "channel_id": CHANNEL, "message_id": MESSAGE}
    headers = {"Authorization": "Bearer ok"}
    assert client.post("/bot/deliveries", headers=headers, json=report).json()["status"] == "unverified"
    assert client.post("/bot/deliveries", headers=headers, json=report).json()["status"] == "duplicate"
    assert client.post("/bot/heartbeat", headers=headers).json()["status"] == "recorded"

    def press(button, user=A, token="ok"):
        return client.post("/bot/presses", headers={"Authorization": "Bearer " + token},
                           json={"custom_id": button, "discord_user_id": user, "interaction_id": clock.interaction()})

    # 전환 뒤 알림 응답은 봇 키가 아니라 서명을 검증하는 서비스 진입점에서만 적용한다(설계 7절).
    entry = ServiceInteractionEntry(responses, verify=lambda body, signature, timestamp: signature == "valid", watch=watch)

    def signed(button, user=A, signature="valid"):
        body = json.dumps({"id": clock.interaction(), "data": {"custom_id": button},
                           "member": {"user": {"id": user}}}).encode()
        return entry.handle(body, signature, "1")

    assert press(snooze, token="limited").status_code == 403
    for button in (snooze, extend):   # 봇 창구는 연결 DM 확인만 받는다 — 자격이 있어도 만료·방치 응답은 거절한다
        refused = press(button)
        assert refused.status_code == 403 and refused.json() == {"detail": "press_kind_not_allowed"}
    assert signed(snooze, signature="forged")["status"] == "signature_invalid"   # 서명이 틀리면 아무것도 적용되지 않는다
    assert signed(extend, signature="forged")["status"] == "signature_invalid"
    assert signed(snooze, user=B)["status"] == "unlinked"
    assert signed(snooze)["status"] == "snoozed"
    assert signed(snooze)["status"] == "duplicate"
    assert plan_watch_notices(collect_watch_status(world.cloud, world.clock.now()), watch) == ()
    assert signed(extend)["status"] == "applied"
    assert signed(extend)["status"] == "duplicate"
    reopened_responses = ResponseStore(db, account_of=links.linked_account, is_approver=lambda account: account == "101", now=clock)
    assert reopened_responses.press(extend, A, clock.interaction()).status == "duplicate"
    assert DeliveryStore(db).get(ExpiryNotice(
        sent.notice_id, notice.resource, notice.kind, notice.day, 1, "", ""), destination) == sent
    assert not links.deletion_ready(101)

    # 계정 추가로 연결 버전이 바뀌면 앞서 발급한 버튼은 사용할 수 없다.
    old_button = responses.issue_button(resource, "101", 1, "keep", expires=clock() + timedelta(minutes=5))
    link(flow, oauth, clock, session, B, old=A)
    assert links.linked_account(A).version == 2
    assert links.account_version("101") == 2
    assert signed(old_button)["status"] == "unlinked"

    # 같은 파일을 다시 열어도 기록과 임대 세대가 유지된다.
    reopened = WatchStore(db, now=clock)
    assert reopened.snoozed(resource)
    clock.value += timedelta(minutes=3)
    takeover = reopened.tick("standby", None, discord_connected=True)
    assert takeover.generation > lease.generation
    assert deliver_watch_notice(watch, lease, notice, delivery, destination, **args) is None
    assert len(transport.posts) == 1
    clock.value += timedelta(hours=24)
    assert links.deletion_ready(101)  # 첫 연결 대기 조건만 확인
    assert not responses.mark_deleting(resource)


def test_changed_owner_rejects_idle_and_expiry_buttons(world, tmp_path):
    clock = Clock(world.clock.now())
    db = tmp_path / "shared.db"
    watch = WatchStore(db, now=clock)
    from server_guard.discord_responses import LinkedAccount
    accounts = {A: LinkedAccount("101", 1)}
    responses = ResponseStore(db, account_of=accounts.get, is_approver=lambda _: False, now=clock)
    resource = "instance:example"
    responses.add_resource(resource, "101", 1, clock())
    idle = watch.issue_snooze(resource, "101", 1, 1, clock() + timedelta(minutes=5))
    expiry = responses.issue_button(resource, "101", 1, "keep", expires=clock() + timedelta(minutes=5))
    assert responses.change_owner(resource, "102", 1)
    assert watch.snooze(idle, A, clock.interaction(), account_of=accounts.get,
                        owner_of=responses.current_owner, is_approver=lambda _: True) == "assignment_changed"
    assert responses.press(expiry, A, clock.interaction()).status == "assignment_changed"
    assert not watch.snoozed(resource)


def test_bot_lease_uses_authenticated_worker_and_independent_connection(tmp_path, world):
    clock = Clock(world.clock.now())
    db = tmp_path / "shared.db"
    watch = WatchStore(db, now=clock)
    responses = ResponseStore(db, account_of=lambda _: None, is_approver=lambda _: False, now=clock)
    principals = {
        "a": BotPrincipal("primary", frozenset({"lease", "heartbeat"})),
        "b": BotPrincipal("standby", frozenset({"lease"})),
        "limited": BotPrincipal("other", frozenset({"presses"})),
    }
    connections = {"primary": True, "standby": False}
    app = FastAPI()
    app.include_router(bot_router(responses, principals.get, watch=watch,
                                  connected=lambda worker: connections.get(worker, False)))
    client = TestClient(app)

    def lease(token, generation=None):
        return client.post("/bot/lease", headers={"Authorization": "Bearer " + token},
                           json={"generation": generation})

    assert lease("limited").status_code == 403
    assert lease("b").json()["status"] == "waiting"
    primary = lease("a").json()
    assert primary["status"] == "active"
    generation = primary["generation"]
    clock.value += timedelta(minutes=1)
    renewed = lease("a", generation).json()
    assert renewed["generation"] == generation and renewed["expires"] != primary["expires"]
    clock.value += timedelta(minutes=3)
    assert lease("b").json()["status"] == "waiting"
    connections["standby"] = True
    takeover = lease("b").json()
    assert takeover["generation"] > generation
    assert lease("a", generation).json()["status"] == "stale"
    assert lease("a", takeover["generation"]).json()["status"] == "stale"


def test_bot_lease_connection_check_failure_does_not_renew(tmp_path, world):
    clock = Clock(world.clock.now())
    db = tmp_path / "shared.db"
    watch = WatchStore(db, now=clock)
    responses = ResponseStore(db, account_of=lambda _: None, is_approver=lambda _: False, now=clock)
    lease = watch.acquire("primary", discord_connected=True)

    def unavailable(worker):
        raise OSError("unavailable")

    app = FastAPI()
    app.include_router(bot_router(responses, lambda _: BotPrincipal("primary", frozenset({"lease"})),
                                  watch=watch, connected=unavailable))
    clock.value += timedelta(minutes=1)
    response = TestClient(app).post("/bot/lease", headers={"Authorization": "Bearer test"},
                                    json={"generation": lease.generation})
    assert response.status_code == 503
    clock.value += timedelta(minutes=2)
    assert not watch.active(lease)


def test_unchecked_and_unlinked_notices_never_get_buttons(tmp_path, world):
    from server_guard.discord_watchdog import WatchNotice
    clock = Clock(world.clock.now())
    store = WatchStore(tmp_path / "watch.db", now=clock)
    unchecked = WatchNotice("instance:x", "unchecked", clock().date())
    idle = WatchNotice("instance:x", "idle_candidate", clock().date(), 4)
    args = dict(expires=clock() + timedelta(minutes=5), owner_of=lambda _: ("101", 1), version_of=lambda _: 1,
                is_approver=lambda _: True)
    assert prepare_snooze_button(store, unchecked, **args) is None
    assert prepare_snooze_button(store, idle, **{**args, "version_of": lambda _: None}) is None

    def unavailable(_):
        raise OSError("unavailable")

    assert prepare_snooze_button(store, idle, **{**args, "owner_of": unavailable}) is None


def test_idle_snooze_button_is_only_for_approvers(tmp_path, world):
    """7일 뒤 다시 묻기는 승인자만 — 만든 사람이 승인자가 아니면 발급하지 않고, 조회가 실패해도 거부한다."""
    from server_guard.discord_watchdog import WatchNotice
    clock = Clock(world.clock.now())
    store = WatchStore(tmp_path / "watch.db", now=clock)
    idle = WatchNotice("instance:x", "idle_candidate", clock().date(), 4)
    args = dict(expires=clock() + timedelta(minutes=5), owner_of=lambda _: ("101", 1), version_of=lambda _: 1)

    def unavailable(_):
        raise OSError("unavailable")

    assert prepare_snooze_button(store, idle, is_approver=lambda _: False, **args) is None
    assert prepare_snooze_button(store, idle, is_approver=unavailable, **args) is None
    assert prepare_snooze_button(store, idle, is_approver=lambda account: account == "101", **args)
