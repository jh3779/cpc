"""만료 알림 만들기: 만료일 기록·하루 한 번 읽기·보낼 알림 계산. SQLite는 늘, MySQL은 `SERVER_GUARD_TEST_MYSQL_URL`이 있으면 돈다."""
from datetime import datetime, timedelta, timezone

import pytest

from server_guard.discord_delivery_shared import SharedDeliveryStore
from server_guard.discord_notifications import DeliveryState
from server_guard.expiry_alerts import SWEEP_KINDS, ExpiryRecord, due_alerts, record_expiry, sweep_account
from server_guard.expiry_day import KST
from server_guard.model import Resource
from server_guard.port import AccessDenied
from test_db import db, empty  # noqa: F401 — pytest가 쓰는 fixture

NOW = datetime(2027, 1, 8, 11, tzinfo=KST)               # 1월 8일 오전 11시
CHANNEL, DISCORD, SECOND = "123456789012345678", "423456789012345678", "523456789012345678"
URL = "https://cpc.example.com/"
MINUTE = timedelta(minutes=1)


@pytest.fixture
def seeded(db):  # noqa: F811
    with db.transaction() as tx:
        tx.insert("users", github_id=1, revoke_epoch=0, link_version=3)
        tx.insert("account_links", discord_user_id=DISCORD, github_id=1, verified_at=NOW.isoformat())
        tx.insert("institutions", institution_id="org")
        for account in ("acc", "other"):
            tx.insert("cloud_accounts", cloud_account_id=account, institution_id="org", connection_version=1)
        for team, channel in (("t1", CHANNEL), ("t2", SECOND), ("no-channel", None)):
            tx.insert("teams", team_id=team, institution_id="org", admin_generation=0, approver_set_version=0,
                      approver_channel_id=channel)
        tx.insert("plan_owners", plan_id="plan-1", github_id=1, team_id="t1", cloud_account_id="acc", is_migrated=0)
        tx.insert("plan_owners", plan_id="plan-2", github_id=1, team_id="t2", cloud_account_id="acc", is_migrated=0)
        tx.insert("plan_owners", plan_id="plan-other", github_id=1, team_id="t1", cloud_account_id="other", is_migrated=0)
    return db


def _tags(expires="2027-01-08", plan="plan-1", **over):
    return {"env": "test", "expires": expires, "provision-id": plan, **over}


def _record(database, tags=None, *, resource_id="i-1", now=NOW):
    return record_expiry(database, cloud_account_id="acc", location="ap-northeast-2", resource_type="instance",
                         resource_id=resource_id, tags=tags or _tags(), now=now)


def _row(database, number):
    with database.transaction() as tx:
        return tx.one("SELECT * FROM resources WHERE resource_no = ?", (number,))


def _due(database, team="t1", *, now=NOW, **over):
    return due_alerts(database, team, now=now, public_url=URL, **over)


def _finish(database, alert, state, *, now=NOW, available_at=None):
    store = SharedDeliveryStore(database)
    claim = store.claim(alert.notice, alert.destination, now, MINUTE, MINUTE, team_id=alert.team_id,
                        resource_no=alert.resource_no, link_version=alert.link_version, response_gen=alert.response_gen)
    store.finish(alert.notice, alert.destination, claim.token, state, available_at or now, message_id=SECOND, sent_at=now)


class Cloud:
    """종류별 목록만 돌려준다. `denied`의 종류는 읽을 수 없다."""

    def __init__(self, *resources, denied=()):
        self.resources, self.denied = resources, denied

    def list_inventory(self, kinds=None):
        if set(kinds) & set(self.denied):
            raise AccessDenied("denied")
        return [r for r in self.resources if r.kind in kinds]


def _resource(resource_id="i-1", kind="instance", tags=None):
    return Resource(resource_id, tags or _tags(), NOW, kind=kind)


def _sweep(database, *resources, now=NOW, denied=()):
    return sweep_account(database, Cloud(*resources, denied=denied), cloud_account_id="acc", location="ap-northeast-2", now=now)


# ---------- 만료일 기록 ----------
def test_a_created_resource_is_recorded_until_the_end_of_its_day(seeded):
    number, result = _record(seeded)
    row = _row(seeded, number)
    assert result is ExpiryRecord.SAME
    assert (row["plan_id"], row["expires_at"], row["kept_at"]) == ("plan-1", "2027-01-08T15:00:00+00:00", None)


def test_a_kept_resource_has_no_expiry(seeded):
    number, result = _record(seeded, _tags(keep="true"))
    row = _row(seeded, number)
    assert result is ExpiryRecord.SAME and row["expires_at"] is None and row["kept_at"] is not None


@pytest.mark.parametrize("tags", [
    {"env": "prod", "expires": "2027-01-08"}, {"expires": "2027-01-08"}, {"env": "test"}, {"env": "test", "expires": "soon"},
])
def test_tags_outside_the_rule_record_nothing(seeded, tags):
    assert _record(seeded, tags) is None
    with seeded.transaction() as tx:
        assert tx.all("SELECT * FROM resources") == []


@pytest.mark.parametrize("plan", ["plan-unknown", "plan-other"])
def test_a_plan_the_service_does_not_know_for_that_account_is_not_used(seeded, plan):
    number, _ = _record(seeded, _tags(plan=plan))
    assert _row(seeded, number)["plan_id"] is None


def test_an_unknown_expiry_is_filled_but_a_known_one_is_not_overwritten(seeded):
    number, _ = _record(seeded)
    assert _record(seeded, _tags("2027-02-01")) == (number, ExpiryRecord.DIFFERENT)
    assert _record(seeded, _tags(keep="true")) == (number, ExpiryRecord.DIFFERENT)
    assert _row(seeded, number)["expires_at"] == "2027-01-08T15:00:00+00:00"
    with seeded.transaction() as tx:
        tx.execute("UPDATE resources SET expires_at = NULL WHERE resource_no = ?", (number,))
    assert _record(seeded, _tags("2027-02-01")) == (number, ExpiryRecord.SAME)


def test_an_old_tag_does_not_undo_an_answer(seeded):
    number, _ = _record(seeded)
    with seeded.transaction() as tx:                     # 사람이 「유지」를 골랐다
        tx.execute("UPDATE resources SET expires_at = NULL, kept_at = ?, response_gen = 1 WHERE resource_no = ?",
                   (NOW.isoformat(), number))
    assert _record(seeded) == (number, ExpiryRecord.DIFFERENT)
    assert _row(seeded, number)["expires_at"] is None


# ---------- 하루 한 번 읽기 ----------
def test_the_sweep_finds_a_resource_made_outside_cpc(seeded):
    result = _sweep(seeded, _resource(), _resource("role-1", "role"), _resource("fn", "function"))
    assert (result.unchecked, result.different, result.gone, result.failed, result.without_team) == ((), (), frozenset(), (), ())
    with seeded.transaction() as tx:
        rows = tx.all("SELECT resource_id, location FROM resources ORDER BY resource_id")
    assert {r["resource_id"]: r["location"] for r in rows} == {"i-1": "ap-northeast-2", "role-1": "global", "fn": "ap-northeast-2"}


def test_a_kind_that_cannot_be_read_is_reported_and_not_called_gone(seeded):
    _sweep(seeded, _resource(), _resource("db", "db_instance"))
    result = _sweep(seeded, denied=("db_instance",))
    with seeded.transaction() as tx:
        server = tx.one("SELECT resource_no FROM resources WHERE resource_id = 'i-1'")["resource_no"]
    assert result.unchecked == ("db_instance",) and result.gone == {server}


def test_a_resource_whose_tag_was_removed_is_still_there(seeded):
    _sweep(seeded, _resource())
    assert _sweep(seeded, _resource(tags={"env": "test"})).gone == frozenset()


def test_the_sweep_reports_a_changed_tag_and_a_resource_without_a_team(seeded):
    _sweep(seeded, _resource())
    result = _sweep(seeded, _resource(tags=_tags("2027-02-01")), _resource("i-2", tags=_tags(plan="plan-unknown")))
    assert len(result.different) == 1 and len(result.without_team) == 1
    assert result.different != result.without_team


def test_one_bad_resource_does_not_stop_the_sweep(seeded):
    result = _sweep(seeded, _resource(" i-bad"), _resource("i-2"))
    assert result.failed == ("instance: i-bad",)
    assert [a.notice.text.split("\n")[0] for a in _due(seeded)] == ["오늘이 만료일입니다: 서버 i-2"]


def test_the_sweep_reads_functions_and_databases():
    assert {"function", "db_instance", "db_snapshot"} <= set(SWEEP_KINDS)


# ---------- 보낼 알림 ----------
@pytest.mark.parametrize("expires,kind", [
    ("2027-01-11", None), ("2027-01-10", "expiry_2d"), ("2027-01-09", None), ("2027-01-08", "expiry_day"),
    ("2027-01-07", "grace_1"), ("2027-01-06", "grace_2"), ("2027-01-05", "grace_3"), ("2027-01-04", None),
])
def test_the_days_left_pick_the_alert(seeded, expires, kind):
    _record(seeded, _tags(expires))
    assert [a.notice.kind for a in _due(seeded)] == ([kind] if kind else [])


def test_a_server_made_after_ten_and_expiring_today_is_alerted_the_same_day(seeded):
    assert _due(seeded) == ()
    _record(seeded, now=NOW + MINUTE)
    alert, = _due(seeded, now=NOW + timedelta(hours=1))
    assert alert.notice.kind == "expiry_day"


def test_nothing_is_handed_out_before_ten_in_korea(seeded):
    _record(seeded)
    assert _due(seeded, now=NOW.replace(hour=9, minute=59)) == ()
    assert len(_due(seeded, now=NOW.replace(hour=10))) == 1
    assert len(_due(seeded, now=NOW.replace(hour=10).astimezone(timezone.utc))) == 1


def test_the_alert_carries_what_the_delivery_record_needs(seeded):
    number, _ = _record(seeded)
    alert, = _due(seeded)
    assert (alert.destination.channel_id, alert.team_id, alert.resource_no, alert.response_gen, alert.link_version) == \
        (CHANNEL, "t1", number, 0, 3)
    assert alert.notice.creator_discord_id == DISCORD
    assert alert.notice.dashboard_url == "https://cpc.example.com/ops?plan=plan-1&resource=i-1"
    assert "자동으로 지우지 않습니다" in alert.notice.text and "되살릴 수 없습니다" in alert.notice.text


def test_a_plan_id_the_screen_refuses_gets_the_plain_link(seeded):
    long_plan = "plan-" + "a" * 120
    with seeded.transaction() as tx:
        tx.insert("plan_owners", plan_id=long_plan, github_id=1, team_id="t1", cloud_account_id="acc", is_migrated=0)
    _record(seeded, _tags(plan=long_plan))
    alert, = _due(seeded)
    assert alert.notice.dashboard_url == "https://cpc.example.com/ops" and "바로 갈 수 없습니다" in alert.notice.text


def test_nobody_is_mentioned_when_two_links_are_possible(seeded):
    _record(seeded)
    with seeded.transaction() as tx:
        tx.insert("account_links", discord_user_id=SECOND, github_id=1, verified_at=NOW.isoformat())
    assert _due(seeded)[0].notice.creator_discord_id is None


def test_a_team_sees_only_its_own_resources(seeded):
    _record(seeded)
    _record(seeded, _tags(plan="plan-2"), resource_id="i-2")
    assert ["i-1" in a.notice.text for a in _due(seeded)] == [True]
    assert ["i-2" in a.notice.text for a in _due(seeded, "t2")] == [True]


@pytest.mark.parametrize("team", ["no-channel", "missing"])
def test_a_team_without_a_channel_is_not_skipped_silently(seeded, team):
    with pytest.raises(LookupError):
        _due(seeded, team)


def test_a_delivered_alert_is_not_handed_out_again(seeded):
    _record(seeded)
    alert, = _due(seeded)
    _finish(seeded, alert, DeliveryState.DELIVERED)
    assert _due(seeded, now=NOW + timedelta(hours=1)) == ()
    tomorrow, = _due(seeded, now=NOW + timedelta(days=1))
    assert tomorrow.notice.kind == "grace_1"


def test_a_failed_alert_is_handed_out_again_with_the_same_id(seeded):
    _record(seeded)
    alert, = _due(seeded)
    _finish(seeded, alert, DeliveryState.FAILED, available_at=NOW + 5 * MINUTE)
    assert _due(seeded, now=NOW + MINUTE) == ()           # 다시 보내도 되는 때가 아직 아니다
    again, = _due(seeded, now=NOW + timedelta(hours=1))
    assert again.notice.notice_id == alert.notice.notice_id


def test_an_extension_or_keep_stops_the_alert(seeded):
    number, _ = _record(seeded)
    with seeded.transaction() as tx:
        tx.execute("UPDATE resources SET expires_at = ?, response_gen = 1 WHERE resource_no = ?",
                   ("2027-01-20T15:00:00+00:00", number))
    assert _due(seeded) == ()
    with seeded.transaction() as tx:
        tx.execute("UPDATE resources SET expires_at = NULL, kept_at = ? WHERE resource_no = ?", (NOW.isoformat(), number))
    assert _due(seeded) == ()


def test_a_resource_the_sweep_did_not_find_is_left_out(seeded):
    _record(seeded)
    assert _due(seeded, gone=_sweep(seeded).gone) == ()


@pytest.mark.parametrize("state,count", [("confirmed", 0), ("deleting", 0), ("unknown", 1)])
def test_a_resource_being_deleted_is_left_out(seeded, state, count):
    number, _ = _record(seeded)
    with seeded.transaction() as tx:
        tx.insert("permits", permit_id="p", kind="gate_pass", state=state, action="delete", policy_version="1",
                  issued_at=NOW.isoformat(), expires_at=NOW.isoformat(), bound="{}", retry_mark=0)
        tx.insert("permit_resources", permit_id="p", resource_no=number, active_resource_no=number)
    assert len(_due(seeded)) == count
