from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from threading import Event

import pytest

from server_guard.discord_channel import TransportError
from server_guard.discord_notifications import (
    DeliveryState,
    DeliveryStore,
    Destination,
    ExpiryNotice,
    NotificationDelivery,
)

CHANNEL_ID = "123456789012345678"
MESSAGE_ID = "223456789012345678"
SECOND = timedelta(seconds=1)


class SimulatedCrash(Exception):
    pass


class FakeDiscord:
    post_timeout = 4 * SECOND

    def __init__(self, now):
        self.now = now
        self.messages = {}
        self.calls = []
        self.lookups = []
        self.response = (201, {"id": MESSAGE_ID})
        self.history_available = True
        self.crash_after_post = False

    def request(self, method, path, *, body=None, query=None):
        self.calls.append((method, path, body))
        if isinstance(self.response, Exception):
            raise self.response
        code, result = self.response
        if code in (200, 201) and isinstance(result, dict) and "id" in result:
            self.messages[path, body["content"].splitlines()[-1]] = (result["id"], self.now())
        if self.crash_after_post:
            raise SimulatedCrash
        return self.response

    def find(self, channel_id, notice_id, since):
        self.lookups.append((channel_id, notice_id, since))
        if not self.history_available:
            raise TransportError("History unavailable")
        match = self.messages.get((f"/channels/{channel_id}/messages", f"알림 ID: {notice_id}"))
        return match if match is not None and match[1] >= since else None


@pytest.fixture
def setup_delivery(tmp_path):
    clock = [datetime(2026, 12, 23, tzinfo=timezone.utc)]

    def now():
        return clock[0]

    fake = FakeDiscord(now)
    database = tmp_path / "delivery.sqlite3"
    notice = ExpiryNotice(
        "notice-1", "fake-resource", "expiry_day", now().date(), 4,
        "시험 자원이 오늘 만료됩니다.", "https://example.invalid/resources/fake-resource",
    )
    destination = Destination(CHANNEL_ID)

    def build(*, can_view=lambda _: True, lookup=None, lease=5 * SECOND):
        return NotificationDelivery(
            DeliveryStore(database), fake, lookup or fake.find, can_view, now,
            lease=lease, confirmation_delay=2 * SECOND, retry_delay=SECOND,
        )

    return build, fake, notice, destination, clock


@pytest.mark.parametrize("code", [200, 201])
def test_notice_delivered_and_survives_restart(setup_delivery, code):
    build, fake, notice, destination, clock = setup_delivery
    fake.response = (code, {"id": MESSAGE_ID})
    record = build().deliver(notice, destination)
    assert record.state == DeliveryState.DELIVERED
    assert record.message_id == MESSAGE_ID
    assert record.response_code == code
    assert record.sent_at == clock[0]
    reopened = build()
    assert reopened.store.get(notice, destination) == record
    assert reopened.deliver(notice, destination) == record
    assert fake.calls == [("POST", f"/channels/{CHANNEL_ID}/messages", {
        "content": "시험 자원이 오늘 만료됩니다.\n대시보드: https://example.invalid/resources/fake-resource\n알림 ID: notice-1",
        "allowed_mentions": {"parse": []},
    })]


@pytest.mark.parametrize("response", [(429, {}), (403, {}), (404, {})])
def test_definite_failure_can_retry_after_delay(setup_delivery, response):
    build, fake, notice, destination, clock = setup_delivery
    fake.response = response
    first = build().deliver(notice, destination)
    assert first.state == DeliveryState.FAILED
    assert first.response_code == response[0]
    assert first.message_id is None
    assert build().deliver(notice, destination) == first
    assert len(fake.calls) == 1

    clock[0] += SECOND
    fake.response = (201, {"id": MESSAGE_ID})
    retry = build().deliver(replace(notice, notice_id="new-id"), destination)
    assert retry.state == DeliveryState.DELIVERED
    assert retry.notice_id == notice.notice_id
    assert len(fake.calls) == 2
    assert fake.lookups == []


@pytest.mark.parametrize("response", [(500, {}), (503, {}), TransportError("Timed out"), TransportError("Disconnected")])
def test_ambiguous_response_requires_verified_history_before_retry(setup_delivery, response):
    build, fake, notice, destination, clock = setup_delivery
    original = clock[0]
    fake.response = response
    first = build().deliver(notice, destination)
    assert first.state == DeliveryState.NEEDS_CHECK
    assert build().deliver(notice, destination) == first
    assert fake.lookups == []

    clock[0] += 2 * SECOND
    fake.history_available = False
    assert build().deliver(notice, destination).state == DeliveryState.NEEDS_CHECK
    assert len(fake.calls) == 1

    clock[0] += 2 * SECOND
    fake.history_available = True
    fake.response = (201, {"id": MESSAGE_ID})
    assert build().deliver(notice, destination).state == DeliveryState.DELIVERED
    assert fake.lookups == [(CHANNEL_ID, notice.notice_id, original)] * 2
    assert len(fake.calls) == 2
    assert fake.calls[0] == fake.calls[1]


def test_team_channel_access_is_checked_before_post(setup_delivery):
    build, fake, notice, destination, _ = setup_delivery
    assert build(can_view=lambda _: False).deliver(notice, destination).state == DeliveryState.FAILED
    assert fake.calls == []


def test_restart_after_claim_before_post(setup_delivery):
    build, fake, notice, destination, clock = setup_delivery
    original = clock[0]
    delivery = build()
    claim = delivery.store.claim(notice, destination, original, delivery.lease, delivery.confirmation_delay)
    assert claim.token is not None

    clock[0] += 5 * SECOND
    assert build().deliver(notice, destination).state == DeliveryState.SENDING
    assert fake.calls == []
    assert fake.lookups == []

    clock[0] += 2 * SECOND
    assert build().deliver(notice, destination).state == DeliveryState.DELIVERED
    assert fake.lookups == [(CHANNEL_ID, notice.notice_id, original)]
    assert len(fake.calls) == 1


def test_restart_after_post_does_not_send_duplicate(setup_delivery):
    build, fake, notice, destination, clock = setup_delivery
    original = clock[0]
    fake.crash_after_post = True
    with pytest.raises(SimulatedCrash):
        build().deliver(notice, destination)

    clock[0] += 7 * SECOND
    resumed = build().deliver(notice, destination)
    assert resumed.state == DeliveryState.DELIVERED
    assert resumed.message_id == MESSAGE_ID
    assert resumed.sent_at == original
    assert len(fake.calls) == 1


@pytest.mark.parametrize("recovering", [False, True])
def test_only_one_worker_claims_delivery(setup_delivery, recovering):
    build, fake, notice, destination, clock = setup_delivery
    entered = Event()
    release = Event()

    def pause():
        entered.set()
        assert release.wait(5)

    def can_view(_):
        pause()
        return True

    def lookup(*args):
        pause()
        return fake.find(*args)

    if recovering:
        delivery = build()
        delivery.store.claim(notice, destination, clock[0], delivery.lease, delivery.confirmation_delay)
        clock[0] += 7 * SECOND
        first = build(lookup=lookup)
    else:
        first = build(can_view=can_view)

    with ThreadPoolExecutor(max_workers=1) as pool:
        sending = pool.submit(first.deliver, notice, destination)
        try:
            assert entered.wait(5)
            assert build().deliver(notice, destination).state == DeliveryState.SENDING
            assert fake.calls == []
        finally:
            release.set()
        assert sending.result(timeout=5).state == DeliveryState.DELIVERED

    assert len(fake.calls) == 1
    assert len(fake.lookups) == int(recovering)


def test_stale_worker_cannot_replace_recovered_result(setup_delivery):
    build, fake, notice, destination, clock = setup_delivery
    delivery = build()
    claim = delivery.store.claim(notice, destination, clock[0], delivery.lease, delivery.confirmation_delay)
    clock[0] += 7 * SECOND
    recovered = build().deliver(notice, destination)
    late = delivery.store.finish(
        notice, destination, claim.token, DeliveryState.FAILED, clock[0], response_code=403,
    )
    assert recovered.state == DeliveryState.DELIVERED
    assert late == recovered
    assert len(fake.calls) == 1


def test_assignment_day_and_destination_are_part_of_key(setup_delivery):
    build, fake, notice, destination, clock = setup_delivery
    delivery = build()
    assert delivery.deliver(notice, destination).state == DeliveryState.DELIVERED
    variants = [
        (replace(notice, assignment_number=5, notice_id="notice-2"), destination),
        (replace(notice, day=clock[0].date() + timedelta(days=1), notice_id="notice-3"), destination),
        (replace(notice, notice_id="notice-4"), Destination("323456789012345678")),
    ]
    for changed_notice, changed_destination in variants:
        assert delivery.deliver(changed_notice, changed_destination).notice_id == changed_notice.notice_id
    assert len(fake.calls) == 4

def test_expired_worker_cannot_send_after_slow_permission_check(setup_delivery):
    build, fake, notice, destination, clock = setup_delivery

    def slow_check(_destination):
        clock[0] += 5 * SECOND
        return True

    assert build(can_view=slow_check).deliver(notice, destination).state == DeliveryState.SENDING
    assert fake.calls == []
    clock[0] += 2 * SECOND
    assert build().deliver(notice, destination).state == DeliveryState.DELIVERED
    assert len(fake.calls) == 1


@pytest.mark.parametrize("post_timeout", [None, timedelta(0), 5 * SECOND, 10 * SECOND])
def test_delivery_rejects_missing_or_unsafe_post_timeout(setup_delivery, post_timeout):
    build, fake, _, _, _ = setup_delivery
    fake.post_timeout = post_timeout

    with pytest.raises(ValueError, match="전송 전체 제한 시간"):
        build()

    assert fake.calls == []


def test_slow_post_cannot_be_reclaimed_before_its_deadline(setup_delivery, monkeypatch):
    build, fake, notice, destination, clock = setup_delivery
    fake.post_timeout = 10 * SECOND
    first = build(lease=11 * SECOND)
    second = build(lease=11 * SECOND)
    entered = Event()
    release = Event()
    request = fake.request

    def slow_post(*args, **kwargs):
        entered.set()
        assert release.wait(5)
        return request(*args, **kwargs)

    monkeypatch.setattr(fake, "request", slow_post)
    with ThreadPoolExecutor(max_workers=1) as pool:
        sending = pool.submit(first.deliver, notice, destination)
        try:
            assert entered.wait(5)
            clock[0] += 8 * SECOND
            assert second.deliver(notice, destination).state == DeliveryState.SENDING
            assert fake.lookups == []
        finally:
            release.set()
        assert sending.result(timeout=5).state == DeliveryState.DELIVERED

    assert len(fake.calls) == 1


def test_other_notice_cannot_recover_with_same_channel_marker(setup_delivery):
    build, fake, notice, destination, _ = setup_delivery
    assert build().deliver(notice, destination).state == DeliveryState.DELIVERED

    other = replace(notice, resource_id="another-resource")
    reopened = build()
    with pytest.raises(ValueError, match="같은 채널에서 알림 ID"):
        reopened.deliver(other, destination)

    assert reopened.store.get(other, destination) is None
    assert len(fake.calls) == 1
    assert fake.lookups == []


def test_same_marker_can_be_used_in_a_different_channel(setup_delivery):
    build, fake, notice, destination, _ = setup_delivery
    assert build().deliver(notice, destination).state == DeliveryState.DELIVERED
    other = Destination("323456789012345678")
    assert build().deliver(notice, other).state == DeliveryState.DELIVERED
    assert len(fake.calls) == 2


@pytest.mark.parametrize("notice_id", [" ", "notice-1\nnotice-2"])
def test_notification_marker_must_be_one_nonempty_line(setup_delivery, notice_id):
    build, fake, notice, destination, _ = setup_delivery

    with pytest.raises(ValueError, match="알림 ID"):
        build().deliver(replace(notice, notice_id=notice_id), destination)

    assert fake.calls == []


@pytest.mark.parametrize("response", [(200, None), (200, {}), (201, {"id": "bad"}), (201, {"id": 123})])
def test_success_without_valid_id_recovers_without_duplicate(setup_delivery, response):
    build, fake, notice, destination, clock = setup_delivery
    fake.response = response
    first = build().deliver(notice, destination)
    assert first.state == DeliveryState.NEEDS_CHECK
    assert first.response_code == response[0]
    assert first.message_id is None
    # The server created the message even though its response was unusable.
    fake.messages[(f"/channels/{CHANNEL_ID}/messages", f"알림 ID: {notice.notice_id}")] = (MESSAGE_ID, clock[0])
    clock[0] += 2 * SECOND
    recovered = build().deliver(notice, destination)
    assert recovered.state == DeliveryState.DELIVERED
    assert recovered.message_id == MESSAGE_ID
    assert len(fake.calls) == 1
    assert len(fake.lookups) == 1


CREATOR_ID = "345678901234567890"


def test_creator_is_mentioned_and_only_the_creator_can_be_pinged(setup_delivery):
    build, fake, notice, destination, _ = setup_delivery
    fake.response = (200, {"id": MESSAGE_ID})
    mentioned = replace(notice, creator_discord_id=CREATOR_ID)
    assert build().deliver(mentioned, destination).state == DeliveryState.DELIVERED
    _, _, body = fake.calls[0]
    assert body["content"].startswith(f"<@{CREATOR_ID}> 시험 자원이 오늘 만료됩니다.")
    assert body["allowed_mentions"] == {"parse": [], "users": [CREATOR_ID]}


def test_notice_without_a_recorded_creator_mentions_nobody(setup_delivery):
    build, fake, notice, destination, _ = setup_delivery
    fake.response = (200, {"id": MESSAGE_ID})
    # 만든 사람 기록이 없으면 멘션 없이 올린다(설계 3-3절). 본문 속 @everyone도 호출되지 않는다.
    noisy = replace(notice, text="@everyone 시험 자원이 오늘 만료됩니다.")
    build().deliver(noisy, destination)
    _, _, body = fake.calls[0]
    assert "<@" not in body["content"]
    assert body["allowed_mentions"] == {"parse": []}


@pytest.mark.parametrize("bad", ["", "abc", "123", "<@345678901234567890>", "345678901234567890 @everyone"])
def test_creator_id_must_be_a_discord_numeric_id(setup_delivery, bad):
    _, _, notice, _, _ = setup_delivery
    with pytest.raises(ValueError):
        replace(notice, creator_discord_id=bad)


def test_creator_change_is_a_new_assignment_and_mentions_the_new_creator(setup_delivery):
    build, fake, notice, destination, _ = setup_delivery
    fake.response = (200, {"id": MESSAGE_ID})
    other = "456789012345678901"
    first = replace(notice, creator_discord_id=CREATOR_ID)
    second = replace(notice, notice_id="notice-2", assignment_number=notice.assignment_number + 1, creator_discord_id=other)
    delivery = build()
    assert delivery.deliver(first, destination).state == DeliveryState.DELIVERED
    fake.response = (200, {"id": "234567890123456789"})
    assert delivery.deliver(second, destination).state == DeliveryState.DELIVERED
    assert [c[2]["allowed_mentions"]["users"] for c in fake.calls] == [[CREATOR_ID], [other]]
