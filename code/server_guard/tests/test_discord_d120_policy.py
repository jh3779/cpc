"""D-120 acceptance scenarios for the local Discord model, without service calls."""
from functools import partial
from dataclasses import replace
from datetime import timedelta

import pytest

from server_guard.discord_channel import TransportError
from server_guard.discord_notifications import (
    DeliveryState,
    DeliveryStore,
    Destination,
    ExpiryNotice,
    NotificationDelivery,
)
from server_guard.discord_responses import LinkedAccount, ResponseStore

from test_discord_integration_local import A, B, CHANNEL, MESSAGE, Clock, Discord
ResponseStore = partial(ResponseStore, buttons_enabled=True)  # 전환 뒤(HTTP 수신) 버튼 동작을 시험한다

APPROVER_CHANNEL = Destination(CHANNEL)
TEAM_CHANNEL = Destination("700000000000000023")
RESOURCE = "instance:d120"


class DiscordTransport:
    post_timeout = timedelta(seconds=1)

    def __init__(self, status):
        self.status = status

    def request(self, method, path, *, body=None, query=None):
        return self.status, {"id": MESSAGE} if self.status == 201 else {}


@pytest.fixture
def expiry(world, tmp_path):
    clock = Clock(world.clock.now().replace(hour=0, minute=0, second=0, microsecond=0))
    database = tmp_path / "d120.db"
    accounts = {A: LinkedAccount("member", 1), B: LinkedAccount("approver", 1)}
    responses = ResponseStore(
        database, account_of=accounts.get, is_approver=lambda account: account == "approver",
        now=clock, is_team_member=lambda resource, account: resource == RESOURCE and account in {"member", "approver"},
    )
    responses.add_resource(RESOURCE, "creator", 1, clock())
    return clock, database, responses


def deliver(clock, database, destination, *, assignment=1, status=201, kind="expiry_due"):
    delivery = NotificationDelivery(
        DeliveryStore(database), DiscordTransport(status), lambda *_: None, lambda _: True,
        clock, lease=timedelta(seconds=5), confirmation_delay=timedelta(seconds=2),
        retry_delay=timedelta(seconds=1),
    )
    notice = ExpiryNotice(
        f"{kind}-{assignment}", RESOURCE, kind, clock().date(), assignment,
        "Expiry notice", "https://example.invalid/resource",
    )
    return delivery.deliver(notice, destination)


def test_non_approver_stop_does_not_count_as_expiry_response(expiry):
    clock, database, responses = expiry
    record = deliver(clock, database, APPROVER_CHANNEL)
    assert record.state == DeliveryState.DELIVERED

    button = responses.issue_button(
        RESOURCE, "member", 1, "stop", expires=clock() + timedelta(minutes=5),
    )
    assert responses.press(button, A, clock.interaction()).status == "applied"
    assert responses.press(button, A, clock.interaction()).status == "duplicate"
    clock.value += timedelta(hours=72)
    assert responses.confirm_automatic_deletion(RESOURCE, 1, 0, approver_channel=APPROVER_CHANNEL), (
        "A non-approver's stop must leave the unattended-expiry path eligible"
    )


def test_failed_due_notice_holds_automatic_deletion(expiry):
    clock, database, responses = expiry
    assert deliver(clock, database, APPROVER_CHANNEL, status=403).state == DeliveryState.FAILED
    clock.value += timedelta(hours=96)

    assert not responses.confirm_automatic_deletion(RESOURCE, 1, 0, approver_channel=APPROVER_CHANNEL), (
        "The resource cannot be confirmed for automatic deletion without due-day delivery"
    )


def test_changed_creator_requires_fresh_due_notice_evidence(expiry):
    clock, database, responses = expiry
    assert deliver(clock, database, APPROVER_CHANNEL).state == DeliveryState.DELIVERED
    assert responses.change_owner(RESOURCE, "approver", assignment=1)
    clock.value += timedelta(hours=96)
    assert not responses.confirm_automatic_deletion(RESOURCE, 1, 0, approver_channel=APPROVER_CHANNEL)

    assert not responses.confirm_automatic_deletion(RESOURCE, 2, 0, approver_channel=APPROVER_CHANNEL), (
        "The prior creator's delivery must not authorize the new assignment"
    )

    reissued = deliver(clock, database, APPROVER_CHANNEL, assignment=2, kind="expiry_due_reissued")
    assert reissued.state == DeliveryState.DELIVERED
    clock.value = reissued.sent_at + timedelta(hours=48) - timedelta(seconds=1)
    assert not responses.confirm_automatic_deletion(RESOURCE, 2, 0, approver_channel=APPROVER_CHANNEL)
    clock.value += timedelta(seconds=1)
    assert responses.confirm_automatic_deletion(RESOURCE, 2, 0, approver_channel=APPROVER_CHANNEL)


def test_team_reminder_does_not_change_the_deletion_deadline(expiry):
    clock, database, responses = expiry
    expired_at = clock()
    clock.value += timedelta(hours=6)
    due = deliver(clock, database, APPROVER_CHANNEL)
    assert due.state == DeliveryState.DELIVERED
    due_deadline = max(expired_at + timedelta(hours=72), due.sent_at + timedelta(hours=48))

    clock.value += timedelta(hours=24)
    reminder = deliver(clock, database, TEAM_CHANNEL, kind="expiry_team_reminder")
    assert reminder.state == DeliveryState.DELIVERED
    assert reminder.sent_at + timedelta(hours=48) > due_deadline
    clock.value = due_deadline - timedelta(seconds=1)
    assert not responses.confirm_automatic_deletion(RESOURCE, 1, 0, approver_channel=APPROVER_CHANNEL), (
        "The original due notice still sets the earliest deletion time"
    )
    clock.value = due_deadline
    assert responses.confirm_automatic_deletion(RESOURCE, 1, 0, approver_channel=APPROVER_CHANNEL), (
        "A later team reminder must not extend the original deadline"
    )


def reminder_delivery(clock, database, transport):
    return NotificationDelivery(
        DeliveryStore(database), transport, lambda *_: None, lambda _: True,
        clock, lease=timedelta(seconds=5), confirmation_delay=timedelta(seconds=2),
        retry_delay=timedelta(seconds=1),
    )


def due_notice_for(clock):
    return ExpiryNotice(
        "d120-due", RESOURCE, "expiry_due", clock().date(), 1,
        "Expiry notice", "https://example.invalid/resource",
    )


def test_due_delivery_schedules_one_team_reminder_across_restart(expiry):
    clock, database, responses = expiry

    original_expiry = clock()
    clock.value += timedelta(hours=6)
    due_notice = due_notice_for(clock)
    first_transport = Discord()
    delivery = reminder_delivery(clock, database, first_transport)
    due = delivery.deliver(due_notice, APPROVER_CHANNEL)
    assert due.state == DeliveryState.DELIVERED
    assert due.sent_at == clock()
    channels = dict(approver_channel=APPROVER_CHANNEL, team_channel=TEAM_CHANNEL)
    clock.value = due.sent_at + timedelta(hours=24) - timedelta(seconds=1)
    assert responses.deliver_team_reminder(due_notice, 0, delivery=delivery, **channels) is None
    assert len(first_transport.posts) == 1

    clock.value += timedelta(seconds=1)
    reminder = responses.deliver_team_reminder(due_notice, 0, delivery=delivery, **channels)
    assert reminder is not None and reminder.state == DeliveryState.DELIVERED
    assert reminder.sent_at == due.sent_at + timedelta(hours=24)
    assert [path for _, path, _ in first_transport.posts] == [
        f"/channels/{APPROVER_CHANNEL.channel_id}/messages",
        f"/channels/{TEAM_CHANNEL.channel_id}/messages",
    ]
    deadline = original_expiry + timedelta(hours=72)
    assert deadline < reminder.sent_at + timedelta(hours=48)
    assert deadline.isoformat(timespec="seconds") in first_transport.posts[-1][2]["content"]

    reopened = ResponseStore(database, account_of=responses.account_of, is_approver=responses.is_approver, now=clock)
    restarted_transport = Discord()
    restarted_delivery = reminder_delivery(clock, database, restarted_transport)
    clock.value += timedelta(days=1)
    assert restarted_delivery.deliver(due_notice, APPROVER_CHANNEL) == due
    assert reopened.deliver_team_reminder(due_notice, 0, delivery=restarted_delivery, **channels) == reminder
    assert restarted_transport.posts == []

    clock.value = deadline - timedelta(seconds=1)
    assert not reopened.confirm_automatic_deletion(RESOURCE, 1, 0, approver_channel=APPROVER_CHANNEL)
    clock.value = deadline
    assert reopened.confirm_automatic_deletion(RESOURCE, 1, 0, approver_channel=APPROVER_CHANNEL)


def test_team_reminder_mentions_only_the_creator_like_the_due_notice(expiry):
    clock, database, responses = expiry
    clock.value += timedelta(hours=6)
    due_notice = replace(due_notice_for(clock), creator_discord_id="700000000000000099")
    transport = Discord()
    delivery = reminder_delivery(clock, database, transport)
    due = delivery.deliver(due_notice, APPROVER_CHANNEL)
    clock.value = due.sent_at + timedelta(hours=24)
    channels = dict(approver_channel=APPROVER_CHANNEL, team_channel=TEAM_CHANNEL)
    reminder = responses.deliver_team_reminder(due_notice, 0, delivery=delivery, **channels)
    assert reminder is not None and reminder.state == DeliveryState.DELIVERED
    expected = {"parse": [], "users": ["700000000000000099"]}
    for _, path, body in transport.posts:  # 승인자 채널 알림과 팀 채널 재알림 모두
        assert body["content"].startswith("<@700000000000000099> ")
        assert body["allowed_mentions"] == expected
    assert [path for _, path, _ in transport.posts][-1] == f"/channels/{TEAM_CHANNEL.channel_id}/messages"


def test_team_reminder_without_a_recorded_creator_mentions_nobody(expiry):
    clock, database, responses = expiry
    clock.value += timedelta(hours=6)
    due_notice = due_notice_for(clock)
    transport = Discord()
    delivery = reminder_delivery(clock, database, transport)
    due = delivery.deliver(due_notice, APPROVER_CHANNEL)
    clock.value = due.sent_at + timedelta(hours=24)
    channels = dict(approver_channel=APPROVER_CHANNEL, team_channel=TEAM_CHANNEL)
    assert responses.deliver_team_reminder(due_notice, 0, delivery=delivery, **channels) is not None
    assert len(transport.posts) == 2
    for _, _, body in transport.posts:
        assert body["allowed_mentions"] == {"parse": []} and "<@" not in body["content"]


def test_team_reminder_waits_for_verified_due_delivery(expiry):
    clock, database, responses = expiry
    due_notice = due_notice_for(clock)
    delivery = reminder_delivery(clock, database, DiscordTransport(403))
    assert delivery.deliver(due_notice, APPROVER_CHANNEL).state == DeliveryState.FAILED
    clock.value += timedelta(hours=24)
    assert responses.deliver_team_reminder(
        due_notice, 0, approver_channel=APPROVER_CHANNEL, team_channel=TEAM_CHANNEL, delivery=delivery,
    ) is None


def test_approver_stop_suppresses_team_reminder(expiry):
    clock, database, responses = expiry
    due_notice = due_notice_for(clock)
    delivery = reminder_delivery(clock, database, DiscordTransport(201))
    assert delivery.deliver(due_notice, APPROVER_CHANNEL).state == DeliveryState.DELIVERED
    button = responses.issue_button(RESOURCE, "approver", 1, "stop", expires=clock() + timedelta(minutes=5))
    assert responses.press(button, B, clock.interaction()).status == "applied"
    clock.value += timedelta(hours=24)
    assert responses.deliver_team_reminder(
        due_notice, 0, approver_channel=APPROVER_CHANNEL, team_channel=TEAM_CHANNEL, delivery=delivery,
    ) is None


@pytest.mark.parametrize("history", ["found", "unavailable", "delayed", "never-found"])
def test_team_reminder_recovers_after_post_before_sqlite_finish(expiry, monkeypatch, history):
    clock, database, responses = expiry
    expired_at = clock()
    clock.value += timedelta(hours=6)
    due_notice = due_notice_for(clock)
    first_transport = Discord()
    first_delivery = reminder_delivery(clock, database, first_transport)
    due = first_delivery.deliver(due_notice, APPROVER_CHANNEL)
    assert due.state == DeliveryState.DELIVERED
    channels = dict(approver_channel=APPROVER_CHANNEL, team_channel=TEAM_CHANNEL)
    clock.value = due.sent_at + timedelta(hours=24)
    posted_at = clock()
    reminder_notice = replace(
        due_notice, notice_id=f"{due_notice.notice_id}-team-reminder", kind="expiry_team_reminder",
    )

    class Interrupted(Exception):
        pass

    def interrupt_before_finish(notice, destination, token, state, available_at, **fields):
        assert destination == TEAM_CHANNEL
        assert state == DeliveryState.DELIVERED
        assert fields["message_id"] == MESSAGE
        raise Interrupted

    monkeypatch.setattr(first_delivery.store, "finish", interrupt_before_finish)
    with pytest.raises(Interrupted):
        responses.deliver_team_reminder(due_notice, 0, delivery=first_delivery, **channels)
    method, path, body = first_transport.posts[-1]
    assert (method, path) == ("POST", f"/channels/{TEAM_CHANNEL.channel_id}/messages")
    assert f"알림 ID: {reminder_notice.notice_id}" in body["content"]
    assert len(first_transport.posts) == 2

    reopened = ResponseStore(database, account_of=responses.account_of, is_approver=responses.is_approver, now=clock)
    retry_transport = Discord()
    restarted = reminder_delivery(clock, database, retry_transport)
    pending = restarted.store.get(reminder_notice, TEAM_CHANNEL)
    assert pending.state == DeliveryState.SENDING
    assert pending.message_id is None and pending.sent_at is None
    lookups = []

    def lookup(channel_id, notice_id, since):
        lookups.append((channel_id, notice_id, since))
        if history == "unavailable":
            raise TransportError("history unavailable")
        if history == "never-found" or (history == "delayed" and len(lookups) == 1):
            return None
        assert f"알림 ID: {notice_id}" in body["content"]
        return MESSAGE, posted_at

    restarted.lookup = lookup
    clock.value = posted_at + timedelta(seconds=6)
    assert reopened.deliver_team_reminder(due_notice, 0, delivery=restarted, **channels) == pending
    assert lookups == [] and retry_transport.posts == []

    clock.value += timedelta(seconds=1)
    result = reopened.deliver_team_reminder(due_notice, 0, delivery=restarted, **channels)
    expected_lookup = (TEAM_CHANNEL.channel_id, reminder_notice.notice_id, posted_at)
    assert lookups == [expected_lookup]
    assert retry_transport.posts == []
    history_available = history == "found"
    expected_state = DeliveryState.DELIVERED if history_available else DeliveryState.NEEDS_CHECK
    assert result.state == expected_state
    assert result.message_id == (MESSAGE if history_available else None)
    assert result.sent_at == (posted_at if history_available else None)
    assert DeliveryStore(database).get(reminder_notice, TEAM_CHANNEL) == result

    if history == "delayed":
        clock.value += timedelta(seconds=1)
        assert reopened.deliver_team_reminder(due_notice, 0, delivery=restarted, **channels) == result
        assert lookups == [expected_lookup]
        clock.value += timedelta(seconds=1)
        result = reopened.deliver_team_reminder(due_notice, 0, delivery=restarted, **channels)
        assert result.state == DeliveryState.DELIVERED
        assert (result.message_id, result.sent_at) == (MESSAGE, posted_at)
        assert DeliveryStore(database).get(reminder_notice, TEAM_CHANNEL) == result
        assert retry_transport.posts == []

    if history == "never-found":
        reopened = ResponseStore(
            database, account_of=responses.account_of, is_approver=responses.is_approver, now=clock,
        )
        retry_transport = Discord()
        restarted = reminder_delivery(clock, database, retry_transport)
        restarted.lookup = lookup
        assert restarted.store.get(reminder_notice, TEAM_CHANNEL) == result

        clock.value = posted_at + timedelta(hours=1)
        assert reopened.deliver_team_reminder(due_notice, 0, delivery=restarted, **channels) == result
        assert lookups == [expected_lookup] * 2
        assert retry_transport.posts == []

    deadline = expired_at + timedelta(hours=72)
    assert deadline < posted_at + timedelta(hours=48)
    clock.value = deadline - timedelta(seconds=1)
    assert reopened.deliver_team_reminder(due_notice, 0, delivery=restarted, **channels) == result
    expected_lookup_count = {"found": 1, "unavailable": 2, "delayed": 2, "never-found": 3}
    assert lookups == [expected_lookup] * expected_lookup_count[history]
    assert retry_transport.posts == []
    assert not reopened.confirm_automatic_deletion(RESOURCE, 1, 0, approver_channel=APPROVER_CHANNEL)
    clock.value = deadline
    assert reopened.confirm_automatic_deletion(RESOURCE, 1, 0, approver_channel=APPROVER_CHANNEL)
    assert DeliveryStore(database).get(reminder_notice, TEAM_CHANNEL) == result


@pytest.mark.parametrize("early_deadline", [False, True], ids=["30-minute-review", "deadline-first"])
def test_team_reminder_review_schedule_survives_restarts(expiry, early_deadline):
    clock, database, responses = expiry
    deadline = clock() + timedelta(hours=72)
    due_notice = due_notice_for(clock)
    first_transport = Discord()
    assert reminder_delivery(clock, database, first_transport).deliver(
        due_notice, APPROVER_CHANNEL,
    ).state == DeliveryState.DELIVERED
    clock.value = deadline - timedelta(minutes=10) if early_deadline else clock() + timedelta(hours=24)
    started = clock()
    channels = dict(approver_channel=APPROVER_CHANNEL, team_channel=TEAM_CHANNEL)
    reminder_notice = replace(
        due_notice, notice_id=f"{due_notice.notice_id}-team-reminder", kind="expiry_team_reminder",
    )

    class AmbiguousDiscord(Discord):
        def request(self, method, path, *, body=None, query=None):
            super().request(method, path, body=body, query=query)
            return 201, {}

    ambiguous_transport = AmbiguousDiscord()
    first = reminder_delivery(clock, database, ambiguous_transport)
    waiting = responses.deliver_team_reminder(due_notice, 0, delivery=first, schedule_review=True, **channels)
    assert waiting.state == DeliveryState.NEEDS_CHECK
    assert len(ambiguous_transport.posts) == 1
    review_key = (TEAM_CHANNEL.channel_id, reminder_notice.notice_id)
    assert first.store.operator_review_at(*review_key) is None
    lookups = []

    def lookup(channel_id, notice_id, since):
        assert (channel_id, notice_id) == review_key
        assert since == started
        lookups.append(clock())
        return None

    def poll_after_restart(at):
        clock.value = at
        reopened = ResponseStore(database, account_of=responses.account_of, is_approver=responses.is_approver, now=clock)
        transport = Discord()
        delivery = reminder_delivery(clock, database, transport)
        delivery.lookup = lookup
        record = reopened.deliver_team_reminder(due_notice, 0, delivery=delivery, schedule_review=True, **channels)
        assert record.state == DeliveryState.NEEDS_CHECK
        assert record.message_id is None and record.sent_at is None
        assert delivery.store.get(reminder_notice, TEAM_CHANNEL) == record
        assert transport.posts == []
        return delivery.store.operator_review_at(*review_key)

    offsets = (5,) if early_deadline else (5, 15, 30)
    attempts = []
    for minutes in offsets:
        at = started + timedelta(minutes=minutes)
        assert poll_after_restart(at - timedelta(seconds=1)) is None
        assert lookups == attempts
        attempts.append(at)
        assert poll_after_restart(at) == (at if minutes == 30 else None)
        assert lookups == attempts

    handoff = deadline if early_deadline else started + timedelta(minutes=30)
    if early_deadline:
        assert poll_after_restart(deadline - timedelta(seconds=1)) is None
        assert not responses.confirm_automatic_deletion(RESOURCE, 1, 0, approver_channel=APPROVER_CHANNEL)
    assert poll_after_restart(handoff) == handoff
    assert lookups == attempts

    if not early_deadline:
        assert poll_after_restart(deadline - timedelta(seconds=1)) == handoff
        assert not responses.confirm_automatic_deletion(RESOURCE, 1, 0, approver_channel=APPROVER_CHANNEL)
    clock.value = deadline
    assert responses.confirm_automatic_deletion(RESOURCE, 1, 0, approver_channel=APPROVER_CHANNEL)
    assert DeliveryStore(database).operator_review_at(*review_key) == handoff
    assert lookups == attempts
