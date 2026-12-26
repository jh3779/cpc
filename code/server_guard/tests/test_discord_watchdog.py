"""S5 로컬 모형 시험. 외부 서비스는 호출하지 않는다."""
from functools import partial
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from threading import Barrier

import pytest

from server_guard.discord_responses import LinkedAccount
from server_guard.discord_watchdog import (
    IDLE_FOR, LEASE_FOR, WatchStore, collect_watch_status, plan_watch_notices,
)
from server_guard.ops_status import collect_ops_status
_PlainWatchStore = WatchStore  # 전환 전 기본값(버튼 없음) 시험용
WatchStore = partial(WatchStore, buttons_enabled=True)  # 전환 뒤 버튼 동작을 시험한다

USER = "700000000000000011"
T0 = datetime(2026, 12, 20, 3, tzinfo=timezone.utc)


class Clock:
    def __init__(self):
        self.value = T0

    def __call__(self):
        return self.value


@pytest.fixture
def store(tmp_path):
    clock = Clock()
    return WatchStore(str(tmp_path / "watch.db"), now=clock), clock


def interaction(clock, offset=0):
    return str((int(clock().timestamp() * 1000) - 1420070400000 + offset) << 22)


def test_idle_boundary_unknown_and_existing_default(world, store):
    s, _ = store
    tags = {"env": "test", "owner": "alice"}
    idle = world.fake.add_instance(tags=tags, last_activity_ago=timedelta(days=3))
    world.fake.add_instance(tags=tags, last_activity_ago=timedelta(days=3, minutes=-1))
    unknown = world.fake.add_instance(tags=tags, last_activity_ago=None)
    world.fake.add_instance(tags={**tags, "keep": "true"}, last_activity_ago=timedelta(days=10))
    report = collect_watch_status(world.cloud, world.clock.now())
    assert report.idle_for == IDLE_FOR
    notices = plan_watch_notices(report, s)
    assert {(n.resource, n.kind, n.has_snooze) for n in notices} == {
        (f"instance:{idle}", "idle_candidate", True),
        (f"instance:{unknown}", "unchecked", False),
    }
    with pytest.raises(ValueError):
        plan_watch_notices(collect_ops_status(world.cloud, world.clock.now()), s)


def test_custom_idle_threshold_must_match(world, store):
    s, _ = store
    world.fake.add_instance(tags={"env": "test"}, last_activity_ago=timedelta(days=2))
    threshold = timedelta(days=2)
    report = collect_watch_status(world.cloud, world.clock.now(), idle_for=threshold)
    with pytest.raises(ValueError):
        plan_watch_notices(report, s)
    assert len(plan_watch_notices(report, s, idle_for=threshold)) == 1
    with pytest.raises(ValueError):
        collect_watch_status(world.cloud, world.clock.now(), idle_for=timedelta(0))


def test_snooze_authorization_persistence_and_boundary(world, store):
    s, clock = store
    iid = world.fake.add_instance(tags={"env": "test", "owner": "alice"}, last_activity_ago=timedelta(days=4))
    resource = f"instance:{iid}"
    button = s.issue_snooze(resource, "alice", 2, 3, clock() + timedelta(days=1))
    other = s.issue_snooze(resource, "alice", 2, 3, clock() + timedelta(days=1))
    auth = dict(account_of=lambda _: LinkedAccount("alice", 3), owner_of=lambda _: ("alice", 2),
                is_approver=lambda account: account == "alice")
    assert s.snooze(button, USER, interaction(clock, -3000), **auth) == "stale"
    assert s.snooze(button, USER, interaction(clock), **{**auth, "account_of": lambda _: None}) == "unlinked"
    assert s.snooze(button, USER, interaction(clock), **{**auth, "owner_of": lambda _: ("alice", 3)}) == "creator_changed"
    assert s.snooze(button, USER, interaction(clock), **{**auth, "is_approver": lambda _: False}) == "not_approver"

    def approver_lookup_down(_):
        raise OSError("unavailable")

    assert s.snooze(button, USER, interaction(clock), **{**auth, "is_approver": approver_lookup_down}) == "verification_unavailable"
    assert s.snooze(button, USER, interaction(clock), **auth) == "snoozed"
    assert s.snooze(button, USER, interaction(clock), **auth) == "duplicate"
    assert s.snooze(other, USER, interaction(clock), **auth) == "already_snoozed"
    reopened = WatchStore(s.database, now=clock)
    assert reopened.snoozed(resource)
    report = collect_watch_status(world.cloud, world.clock.now())
    assert plan_watch_notices(report, reopened) == ()
    clock.value += timedelta(days=7) - timedelta(seconds=1)
    assert reopened.snoozed(resource)
    clock.value += timedelta(seconds=1)
    assert not reopened.snoozed(resource)
    assert len(plan_watch_notices(report, reopened)) == 1
    assert report.items[0].expires is None


def test_snooze_verification_failure_is_closed(store):
    s, clock = store
    b = s.issue_snooze("instance:x", "alice", 1, 1, clock() + timedelta(minutes=1))

    def fail(_):
        raise OSError("unavailable")

    assert s.snooze(b, USER, interaction(clock), account_of=fail, owner_of=lambda _: None,
                   is_approver=lambda _: True) == "verification_unavailable"
    assert not s.snoozed("instance:x")


def test_lease_renewal_and_takeover_require_connection(store):
    s, clock = store
    assert s.tick("primary", None, discord_connected=False) is None
    first = s.tick("primary", None, discord_connected=True)
    assert first and first.expires == clock() + LEASE_FOR
    clock.value += timedelta(seconds=59)
    assert s.tick("primary", first, discord_connected=True) == first
    clock.value += timedelta(seconds=1)
    renewed = s.tick("primary", first, discord_connected=True)
    assert renewed and renewed.expires == clock() + LEASE_FOR
    assert s.tick("standby", None, discord_connected=True) is None
    clock.value += LEASE_FOR
    assert not s.active(renewed)
    assert s.tick("standby", None, discord_connected=False) is None
    replacement = s.tick("standby", None, discord_connected=True)
    assert replacement and replacement.generation == first.generation + 1
    assert s.renew(renewed, discord_connected=True) is None
    assert not s.active(first) and s.active(replacement)
    reopened = WatchStore(s.database, now=clock)
    assert reopened.active(replacement)
    with pytest.raises(ValueError):
        reopened.tick("primary", replacement, discord_connected=True)


def test_two_workers_cannot_acquire_same_lease(store):
    s, _ = store
    barrier = Barrier(2)

    def acquire(worker):
        barrier.wait()
        return s.acquire(worker, discord_connected=True)

    with ThreadPoolExecutor(max_workers=2) as pool:
        leases = list(pool.map(acquire, ["a", "b"]))
    assert sum(lease is not None for lease in leases) == 1


def test_watch_delivery_uses_existing_dedup_and_stops_after_takeover(store, tmp_path):
    from server_guard.discord_notifications import DeliveryState, DeliveryStore, Destination, NotificationDelivery
    from server_guard.discord_watchdog import WatchNotice, deliver_watch_notice
    s, clock = store

    class Transport:
        post_timeout = timedelta(seconds=1)

        def __init__(self):
            self.posts = []

        def request(self, method, path, *, body=None, query=None):
            self.posts.append((method, path, body))
            return 201, {"id": "700000000000000022"}

    transport = Transport()
    delivery = NotificationDelivery(DeliveryStore(tmp_path / "delivery.db"), transport,
                                    lambda *_: None, lambda _: True, clock,
                                    lease=timedelta(seconds=5), confirmation_delay=timedelta(seconds=2),
                                    retry_delay=timedelta(seconds=1))
    notice = WatchNotice("instance:x", "idle_candidate", clock().date(), 4)
    destination = Destination("700000000000000021")
    lease = s.acquire("a", discord_connected=True)
    args = dict(creator_seq=1, dashboard_url="https://example.invalid/resource")
    first = deliver_watch_notice(s, lease, notice, delivery, destination, **args)
    assert first.state == DeliveryState.DELIVERED
    assert deliver_watch_notice(s, lease, notice, delivery, destination, **args) == first
    assert len(transport.posts) == 1
    clock.value += LEASE_FOR
    assert s.acquire("b", discord_connected=True)
    assert deliver_watch_notice(s, lease, notice, delivery, destination, **args) is None
    assert len(transport.posts) == 1


def test_snooze_buttons_are_not_issued_before_http_receive(tmp_path):
    """D-120(2026-12-21 A안): 전환 전 방치 알림에는 동작 버튼을 두지 않는다."""
    store = _PlainWatchStore(str(tmp_path / "watch.db"), now=lambda: datetime(2026, 12, 21, tzinfo=timezone.utc))
    assert store.buttons_enabled is False
    with pytest.raises(ValueError, match="not enabled"):
        store.issue_snooze("r", "alice", 1, 1, datetime(2026, 12, 22, tzinfo=timezone.utc))


def test_watch_notice_mentions_the_creator_only_when_the_ledger_names_one(store, tmp_path):
    """F-6: 연결 원장에서 읽은 만든 사람만 부르고, 읽지 못하면 멘션 없이 올린다(D-120 ③·Discord 봇 설계 4-4절)."""
    import sqlite3

    from server_guard.discord_account_link import LinkStore
    from server_guard.discord_notifications import DeliveryStore, Destination, NotificationDelivery
    from server_guard.discord_watchdog import WatchNotice, deliver_watch_notice
    s, clock = store
    creator = "700000000000000033"
    links = LinkStore(tmp_path / "links.db", login_enabled=True, now=clock, can_view_team=lambda _: True,
                      emergency_open=lambda _: False, verify_notice=lambda _: True)
    with sqlite3.connect(links.database) as db:
        db.execute("INSERT INTO account_links VALUES (?,?,?)", (creator, 7, 1))
    lease = s.acquire("a", discord_connected=True)
    notice = WatchNotice("instance:x", "idle_candidate", clock().date(), 4)
    destination = Destination("700000000000000021")

    def posted(account, name):
        class Transport:
            post_timeout = timedelta(seconds=1)

            def __init__(self):
                self.posts = []

            def request(self, method, path, *, body=None, query=None):
                self.posts.append(body)
                return 201, {"id": "700000000000000022"}

        transport = Transport()
        delivery = NotificationDelivery(DeliveryStore(tmp_path / f"{name}.db"), transport, lambda *_: None,
                                        lambda _: True, clock, lease=timedelta(seconds=5),
                                        confirmation_delay=timedelta(seconds=2), retry_delay=timedelta(seconds=1))
        deliver_watch_notice(s, lease, notice, delivery, destination, creator_seq=1,
                             dashboard_url="https://example.invalid/resource",
                             creator_discord_id=links.creator_discord_id(account))
        assert len(transport.posts) == 1
        return transport.posts[0]

    named = posted("7", "named")
    assert named["allowed_mentions"] == {"parse": [], "users": [creator]}
    assert named["content"].startswith(f"<@{creator}> ")
    for account, name in (("8", "unlinked"), ("not-a-number", "malformed")):
        body = posted(account, name)
        assert body["allowed_mentions"] == {"parse": []}
        assert "<@" not in body["content"]


def test_watch_notice_is_never_sent_by_dm(store, tmp_path):
    """방치·확인 못 함 알림은 팀 채널로만 보낸다(설계 6-2절). DM 목적지는 전송 전에 거부한다."""
    from server_guard.discord_notifications import Destination
    from server_guard.discord_watchdog import WatchNotice, deliver_watch_notice
    s, clock = store
    lease = s.acquire("a", discord_connected=True)
    notice = WatchNotice("instance:x", "idle_candidate", clock().date(), 4)
    destination = Destination("700000000000000021", USER, True)
    with pytest.raises(ValueError, match="team channel"):
        deliver_watch_notice(s, lease, notice, None, destination, creator_seq=1,
                             dashboard_url="https://example.invalid/resource")
