"""D-120 acceptance scenarios for the local Discord model, without service calls."""
from datetime import timedelta

import pytest

from server_guard.discord_notifications import (
    DeliveryState,
    DeliveryStore,
    Destination,
    ExpiryNotice,
    NotificationDelivery,
)
from server_guard.discord_responses import LinkedAccount, ResponseStore

from test_discord_integration_local import A, B, CHANNEL, MESSAGE, Clock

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
