"""`SharedResponseStore`: 전달 보고·생존 기록·담당. SQLite는 늘, MySQL은 `SERVER_GUARD_TEST_MYSQL_URL`이 있으면 돈다."""
from datetime import datetime, timedelta, timezone

import pytest

from server_guard.discord_notifications import resource_ref
from server_guard.discord_responses_shared import SharedResponseStore, resource_number
from server_guard.permit import PermitState
from server_guard.resource_registry import register_resource
from test_db import db, empty  # noqa: F401 — pytest가 쓰는 fixture

NOW = datetime(2027, 1, 8, 9, tzinfo=timezone.utc)
CHANNEL, MESSAGE, OTHER = "123456789012345678", "223456789012345678", "323456789012345678"


@pytest.fixture
def seeded(db):  # noqa: F811
    with db.transaction() as tx:
        for github_id in (1, 2):
            tx.insert("users", github_id=github_id, revoke_epoch=0, link_version=0)
        tx.insert("institutions", institution_id="org")
        tx.insert("cloud_accounts", cloud_account_id="acc", institution_id="org", connection_version=1)
        tx.insert("plan_owners", plan_id="p1", github_id=1, cloud_account_id="acc", is_migrated=0)
    return db


def _store(database, at=NOW):
    return SharedResponseStore(database, now=lambda: at)


def _resource(database):
    return register_resource(database, cloud_account_id="acc", location="ap-northeast-2", resource_type="function",
                             resource_id="hello", now=NOW, plan_id="p1")


def _hold(database, number, state):
    with database.transaction() as tx:
        tx.insert("permits", permit_id="permit-1", state=state)
        tx.insert("permit_resources", permit_id="permit-1", resource_no=number, active_resource_no=number)


def test_a_report_is_kept_once_and_a_different_message_conflicts(seeded):
    store = _store(seeded)
    assert store.report_delivery("r1", "n1", CHANNEL, MESSAGE) == "unverified"
    assert store.report_delivery("r1", "n1", CHANNEL, MESSAGE) == "duplicate"
    assert store.report_delivery("r1", "n1", CHANNEL, OTHER) == "conflict"
    with seeded.transaction() as tx:
        assert [r["message_id"] for r in tx.all("SELECT message_id FROM bot_delivery_reports")] == [MESSAGE]
    with pytest.raises(ValueError):
        store.report_delivery("r2", "n1", "not-an-id", MESSAGE)


def test_a_heartbeat_keeps_one_row_per_worker(seeded):
    _store(seeded).heartbeat("bot-1")
    _store(seeded, NOW + timedelta(minutes=1)).heartbeat("bot-1")
    _store(seeded, NOW + timedelta(minutes=1)).heartbeat("bot-1")     # 값이 같아도 실패하지 않는다
    with seeded.transaction() as tx:
        rows = tx.all("SELECT bot_id, last_seen_at FROM bot_heartbeat")
    assert rows == [{"bot_id": "bot-1", "last_seen_at": "2027-01-08T09:01:00+00:00"}]


@pytest.mark.parametrize("reference", ["hello", "resource:", "resource:0", "resource:1x", None])
def test_only_a_resource_number_reference_is_read(reference):
    assert resource_number(reference) is None


def test_the_owner_is_read_and_changed_with_its_number(seeded):
    store, reference = _store(seeded), resource_ref(_resource(seeded))
    assert store.current_owner(reference) == ("1", 1)
    assert store.change_owner(reference, "2", 1) is True
    assert store.current_owner(reference) == ("2", 2)
    assert store.change_owner(reference, "1", 1) is False          # 앞 번호로는 바꾸지 못한다
    assert store.change_owner(reference, None, 2) is True
    assert store.current_owner(reference) is None


def test_an_unknown_resource_or_user_changes_nothing(seeded):
    store, reference = _store(seeded), resource_ref(_resource(seeded))
    assert store.current_owner("resource:999") is None
    assert store.change_owner("resource:999", "2", 1) is False
    for owner in ("github:2", "9"):
        with pytest.raises(ValueError):
            store.change_owner(reference, owner, 1)
    assert store.current_owner(reference) == ("1", 1)


@pytest.mark.parametrize("state,changed", [
    (PermitState.CONFIRMED, True), (PermitState.DELETING, False), (PermitState.UNKNOWN, False),
])
def test_the_owner_cannot_change_once_deletion_has_started(seeded, state, changed):
    number = _resource(seeded)
    _hold(seeded, number, state)
    assert _store(seeded).change_owner(resource_ref(number), "2", 1) is changed
