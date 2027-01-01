"""지금 보낼 만료 알림 고르기. SQLite는 늘, MySQL은 `SERVER_GUARD_TEST_MYSQL_URL`이 있으면 돈다."""
from datetime import datetime, timedelta, timezone

import pytest

from server_guard.discord_delivery_shared import SharedDeliveryStore
from server_guard.discord_channel import TransportError
from server_guard.discord_notifications import DeliveryState, Destination, NotificationDelivery
from server_guard.discord_responses_shared import SharedResponseStore
from server_guard.expiry_alerts import NoAlertChannel, due_alerts
from server_guard.expiry_day import KST
from server_guard.expiry_sweep import record_expiry, sweep_account
from server_guard.model import Resource
from server_guard.org_connection_store import PASSED
from test_db import db, empty  # noqa: F401 — pytest가 쓰는 fixture

NOW = datetime(2027, 1, 8, 11, tzinfo=KST)               # 1월 8일 오전 11시
CHANNEL, DISCORD, SECOND = "123456789012345678", "423456789012345678", "523456789012345678"
TEAM_CHANNEL, NEW_CHANNEL, BOSS = "223456789012345678", "323456789012345678", "623456789012345678"
ICON = "<:cpc_server:723456789012345678>"
URL = "https://cpc.example.com/"
MINUTE = timedelta(minutes=1)


@pytest.fixture
def seeded(db):  # noqa: F811
    with db.transaction() as tx:
        tx.insert("users", github_id=1, login="minji-dev", revoke_epoch=0, link_version=3)
        tx.insert("account_links", discord_user_id=DISCORD, github_id=1, verified_at=NOW.isoformat())
        tx.insert("institutions", institution_id="org", name="교육기관 A", mode="academy")
        tx.insert("courses", course_id="c3", institution_id="org", name="3기")
        for account in ("acc", "other"):
            tx.insert("cloud_accounts", cloud_account_id=account, institution_id="org", connection_version=1, provider="aws",
                      external_id=account, account_ref={"acc": "000000001234", "other": "000000005678"}[account])
        for team, channel in (("t1", CHANNEL), ("t2", SECOND), ("no-channel", None)):
            tx.insert("teams", team_id=team, institution_id="org", admin_generation=0, approver_set_version=0,
                      approver_channel_id=channel, name="2팀", course_id="c3")
        tx.insert("plan_owners", plan_id="plan-1", github_id=1, team_id="t1", cloud_account_id="acc", is_migrated=0)
        tx.insert("plan_owners", plan_id="plan-2", github_id=1, team_id="t2", cloud_account_id="acc", is_migrated=0)
        tx.insert("plan_owners", plan_id="plan-other", github_id=1, team_id="t1", cloud_account_id="other", is_migrated=0)
    return db


def _tags(expires="2027-01-08", plan="plan-1", **over):
    return {"env": "test", "expires": expires, "provision-id": plan, **over}


def _record(database, tags=None, *, resource_id="i-1", now=NOW, kind="instance"):
    return record_expiry(database, cloud_account_id="acc", location="ap-northeast-2", resource_type=kind,
                         resource_id=resource_id, tags=tags or _tags(), now=now)


def _due(database, team="t1", *, now=NOW, **over):
    return due_alerts(database, team, now=now, public_url=URL, **over)


def _finish(database, alert, state, *, now=NOW, available_at=None):
    store = SharedDeliveryStore(database)
    claim = store.claim(alert.notice, alert.destination, now, MINUTE, MINUTE, team_id=alert.team_id,
                        resource_no=alert.resource_no, link_version=alert.link_version, response_gen=alert.response_gen)
    store.finish(alert.notice, alert.destination, claim.token, state, available_at or now,
                 **({"message_id": SECOND, "sent_at": now} if state == DeliveryState.DELIVERED else {}))


@pytest.mark.parametrize("expires,kind", [
    ("2027-01-11", None), ("2027-01-10", "expiry_2d"), ("2027-01-09", "expiry_2d"), ("2027-01-08", "expiry_day"),
])
def test_the_days_left_pick_the_alert(seeded, expires, kind):
    _record(seeded, _tags(expires))
    assert [a.notice.kind for a in _due(seeded)] == ([kind] if kind else [])


def test_a_server_made_after_ten_and_expiring_today_is_alerted_the_same_day(seeded):
    assert _due(seeded) == ()
    _record(seeded, now=NOW + MINUTE)
    alert, = _due(seeded, now=NOW + timedelta(hours=1))
    assert alert.notice.kind == "expiry_day"


def test_grace_alerts_come_on_their_days_when_each_one_is_delivered(seeded):
    _record(seeded)
    sent = {}
    for days in range(25):
        now = NOW + timedelta(days=days)
        for alert in _due(seeded, now=now):
            sent[days] = alert.notice.kind
            assert days == 0 or f"만료일이 {days}일 지났습니다" in alert.notice.text and "알리지 못해" not in alert.notice.text
            _finish(seeded, alert, DeliveryState.DELIVERED, now=now)
    assert sent == {0: "expiry_day", 1: "grace_1", 2: "grace_2", 3: "grace_3", 10: "grace_10", 17: "grace_17", 24: "grace_24"}


# ---------- 놓친 2일 전 알림과 만료 뒤 알림 ----------
def test_a_missed_two_day_alert_goes_out_the_next_day(seeded):
    _record(seeded)
    alert, = _due(seeded, now=NOW - timedelta(days=1))
    assert alert.notice.kind == "expiry_2d" and alert.notice.text.startswith("### 📅 만료 1일 전입니다\n**사용 범위:**")
    assert "\n1월 8일(금)까지 쓸 수 있습니다. 더 쓰려면 그 전에 연장해 주세요.\n" in alert.notice.text
    _finish(seeded, alert, DeliveryState.DELIVERED, now=NOW - timedelta(days=1))
    assert _due(seeded, now=NOW - timedelta(hours=23)) == ()
    assert [a.notice.kind for a in _due(seeded)] == ["expiry_day"]


def test_a_delivered_two_day_alert_is_not_repeated_the_next_day(seeded):
    _record(seeded)
    _finish(seeded, _due(seeded, now=NOW - timedelta(days=2))[0], DeliveryState.DELIVERED, now=NOW - timedelta(days=2))
    assert _due(seeded, now=NOW - timedelta(days=1)) == ()


@pytest.mark.parametrize("days,kind,then", [(4, "grace_3", 10), (9, "grace_3", 10), (11, "grace_10", 17), (16, "grace_10", 17), (30, "grace_24", 31)])
def test_missed_grace_alerts_are_made_up_for_once(seeded, days, kind, then):
    _record(seeded)
    _finish(seeded, _due(seeded)[0], DeliveryState.DELIVERED)
    late = NOW + timedelta(days=days)
    alert, = _due(seeded, now=late)
    assert alert.notice.kind == kind and f"만료일이 {days}일 지났습니다\n**사용 범위:**" in alert.notice.text
    _finish(seeded, alert, DeliveryState.DELIVERED, now=late)
    quiet = [_due(seeded, now=NOW + timedelta(days=d, hours=1)) for d in range(days, then)]
    assert quiet == [()] * len(quiet)
    assert [a.notice.kind for a in _due(seeded, now=NOW + timedelta(days=then))] == [f"grace_{then}"]


def test_a_late_day_alert_stands_for_the_grace_alerts_before_it(seeded):
    _record(seeded)
    late = NOW + timedelta(days=5)
    _finish(seeded, _due(seeded, now=late)[0], DeliveryState.DELIVERED, now=late)
    assert [_due(seeded, now=NOW + timedelta(days=d, hours=1)) for d in range(5, 10)] == [()] * 5
    assert [a.notice.kind for a in _due(seeded, now=NOW + timedelta(days=10))] == ["grace_10"]


# ---------- 늦은 당일 알림 ----------
def test_a_later_hour_of_the_same_day_is_not_late(seeded):
    _record(seeded)
    alert, = _due(seeded, now=NOW.replace(hour=15))
    assert alert.notice.text.startswith("### ⏰ 오늘이 만료일입니다") and "알리지 못해" not in alert.notice.text


@pytest.mark.parametrize("days", [1, 3, 4, 40])
def test_a_missed_day_alert_is_sent_late_once(seeded, days):
    _record(seeded)
    late = NOW + timedelta(days=days)
    alert, = _due(seeded, now=late)                       # 그날의 유예 알림은 따로 없다
    assert (alert.notice.kind, alert.notice.day.isoformat()) == ("expiry_day", "2027-01-08")
    assert alert.notice.text.startswith(f"### ⚠️ 만료일이 {days}일 지났습니다\n> 만료일(1월 8일)에 알리지 못해 지금 알립니다.\n**사용 범위:**")
    _finish(seeded, alert, DeliveryState.DELIVERED, now=late)
    assert _due(seeded, now=late + timedelta(hours=1)) == ()                  # 같은 날 한 번 더 보내지 않는다
    assert all(a.notice.kind != "expiry_day" for a in _due(seeded, now=late + timedelta(days=1)))


def test_a_day_alert_that_failed_becomes_late_with_the_same_id(seeded):
    _record(seeded)
    alert, = _due(seeded)
    _finish(seeded, alert, DeliveryState.FAILED)
    again, = _due(seeded, now=NOW + timedelta(days=1))
    assert again.notice.notice_id == alert.notice.notice_id and "에 알리지 못해" in again.notice.text


def test_no_grace_alert_goes_out_while_the_day_alert_waits(seeded):
    _record(seeded)
    tomorrow = NOW + timedelta(days=1)
    _finish(seeded, _due(seeded)[0], DeliveryState.FAILED, available_at=tomorrow + 5 * MINUTE)
    assert _due(seeded, now=tomorrow) == ()


def test_a_new_owner_is_told_again_without_saying_it_was_missed(seeded):
    number, _ = _record(seeded)
    _finish(seeded, _due(seeded)[0], DeliveryState.DELIVERED)
    with seeded.transaction() as tx:
        tx.execute("UPDATE resources SET responsibility_seq = 2 WHERE resource_no = ?", (number,))
    alert, = _due(seeded, now=NOW + timedelta(days=1))
    assert alert.notice.kind == "expiry_day" and f"\n> 만든 사람 기록이 <@{DISCORD}> 님으로 바뀌어 다시 알립니다.\n**사용" in alert.notice.text
    assert "알리지 못해" not in alert.notice.text and "새 승인자 채널" not in alert.notice.text


@pytest.mark.parametrize("hour,minute", [(0, 0), (3, 0), (9, 59), (21, 0), (23, 59)])
def test_the_day_alert_is_handed_out_at_any_hour_of_the_korean_day(seeded, hour, minute):
    _record(seeded)
    now = NOW.replace(hour=hour, minute=minute)
    for asked in (now, now.astimezone(timezone.utc)):
        alert, = _due(seeded, now=asked)
        assert alert.notice.kind == "expiry_day" and alert.notice.text.startswith("### ⏰ 오늘이 만료일입니다")


def test_a_missed_day_alert_does_not_wait_for_the_morning(seeded):
    _record(seeded)
    before = NOW.replace(day=7, hour=23, minute=59)
    _finish(seeded, _due(seeded, now=before)[0], DeliveryState.DELIVERED, now=before)     # 1일 전 알림
    assert _due(seeded, now=before) == ()
    alert, = _due(seeded, now=NOW.replace(day=9, hour=3))
    assert alert.notice.kind == "expiry_day" and "에 알리지 못해" in alert.notice.text


def test_the_alert_carries_what_the_delivery_record_needs(seeded):
    number, _ = _record(seeded)
    alert, = _due(seeded)
    assert (alert.destination.channel_id, alert.team_id, alert.resource_no, alert.response_gen, alert.link_version) == \
        (CHANNEL, "t1", number, 0, 3)
    assert alert.notice.creator_discord_id == DISCORD
    assert alert.notice.dashboard_url == "https://cpc.example.com/ops?plan=plan-1&resource=i-1"
    assert "자동으로 지우지 않습니다" in alert.notice.text and "백업" not in alert.notice.text


def test_a_plan_id_the_screen_refuses_gets_the_plain_link(seeded):
    long_plan = "plan-" + "a" * 120
    with seeded.transaction() as tx:
        tx.insert("plan_owners", plan_id=long_plan, github_id=1, team_id="t1", cloud_account_id="acc", is_migrated=0)
    _record(seeded, _tags(plan=long_plan))
    alert, = _due(seeded)
    assert alert.notice.dashboard_url == "https://cpc.example.com/ops"


def test_every_linked_account_of_the_creator_is_mentioned(seeded):
    _record(seeded)
    with seeded.transaction() as tx:
        tx.insert("account_links", discord_user_id=SECOND, github_id=1, verified_at=(NOW + MINUTE).isoformat())
    notice = _due(seeded)[0].notice
    assert f"**만든 사람:** <@{DISCORD}> <@{SECOND}> · " in notice.text
    assert notice.allowed_mentions == {"parse": [], "users": [DISCORD, SECOND]}


def test_a_team_sees_only_its_own_resources(seeded):
    _record(seeded)
    _record(seeded, _tags(plan="plan-2"), resource_id="i-2")
    assert ["i-1" in a.notice.text for a in _due(seeded)] == [True]
    assert ["i-2" in a.notice.text for a in _due(seeded, "t2")] == [True]


@pytest.mark.parametrize("team", ["no-channel", "missing"])
def test_a_team_without_any_channel_is_not_skipped_silently(seeded, team):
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


class _Channel:
    """채널 하나. `posted`는 새로 올린 글의 수다. `history`는 채널에서 찾은 결과이고, None이면 글이 없고 예외면 읽지 못한 것이다."""
    post_timeout = timedelta(seconds=1)

    def __init__(self, history=None):
        self.posted, self.history, self.asked = 0, history, []

    def request(self, method, path, *, body=None, query=None):
        self.body, self.posted = body, self.posted + 1
        return 201, {"id": SECOND}

    def look(self, channel_id, notice_id, since):
        self.asked.append((channel_id, notice_id, since))
        if isinstance(self.history, Exception):
            raise self.history
        return self.history

    def deliver(self, database, alert, now):
        return alert.deliver(NotificationDelivery(
            SharedDeliveryStore(database), self, self.look, lambda _: True, lambda: now,
            lease=timedelta(seconds=5), confirmation_delay=timedelta(seconds=2), retry_delay=timedelta(seconds=1)))


def test_sending_writes_what_the_unattended_basis_reads(seeded):
    number, _ = _record(seeded)
    alert, = _due(seeded)
    channel = _Channel()
    channel.deliver(seeded, alert, NOW)
    assert channel.body == {
        "content": f"{alert.notice.text}\n-# 알림 ID: {alert.notice.notice_id}", "allowed_mentions": {"parse": [], "users": [DISCORD]},
        "components": [{"type": 1, "components": [{"type": 2, "style": 5, "label": "대시보드에서 정리하기", "url": alert.notice.dashboard_url}]}]}
    with seeded.transaction() as tx:
        row, = tx.all("SELECT * FROM bot_deliveries")
    assert (row["state"], row["team_id"], row["resource_no"], row["response_gen"], row["link_version"], row["expires_on"]) == \
        (DeliveryState.DELIVERED, "t1", number, 0, 3, "2027-01-08")
    basis = SharedResponseStore(seeded, now=lambda: NOW + MINUTE).unattended_basis(
        alert.notice.resource_id, 1, 0, approver_channel=alert.destination)
    assert basis.alert_id == alert.notice.notice_id


# ---------- 보냈는지 모르는 알림 ----------
def _unsure(database, alert, now, state=DeliveryState.NEEDS_CHECK):
    """보냈는지 모르는 채로 남긴다. `보내는 중`이면 보내던 프로그램이 꺼진 것이다."""
    if state == DeliveryState.NEEDS_CHECK:
        return _finish(database, alert, state, now=now)
    SharedDeliveryStore(database).claim(alert.notice, alert.destination, now, MINUTE, MINUTE, team_id=alert.team_id,
                                        resource_no=alert.resource_no, response_gen=alert.response_gen)


def _state(database, alert):
    with database.transaction() as tx:
        return tx.one("SELECT state FROM bot_deliveries WHERE alert_id = ?", (alert.notice.notice_id,))["state"]


@pytest.mark.parametrize("state", [DeliveryState.NEEDS_CHECK, DeliveryState.SENDING])
@pytest.mark.parametrize("history,after,posted", [((BOSS, NOW), DeliveryState.DELIVERED, 0), (None, DeliveryState.DELIVERED, 1),
                                                  (TransportError("x"), DeliveryState.NEEDS_CHECK, 0)])
def test_an_unsure_two_day_alert_is_looked_up_before_the_one_day_text(seeded, state, history, after, posted):
    _record(seeded)
    old, = _due(seeded, now=NOW - timedelta(days=2))
    _unsure(seeded, old, NOW - timedelta(days=2), state)
    now = NOW - timedelta(days=1)
    alert, = _due(seeded, now=now)
    assert alert.notice.notice_id == old.notice.notice_id and not alert.look_only and "만료 1일 전입니다" in alert.notice.text
    channel = _Channel(history)
    channel.deliver(seeded, alert, now)
    assert (_state(seeded, old), channel.posted, len(channel.asked)) == (after, posted, 1)


@pytest.mark.parametrize("state", [DeliveryState.NEEDS_CHECK, DeliveryState.SENDING])
@pytest.mark.parametrize("history,after,left", [((BOSS, NOW), DeliveryState.DELIVERED, 0), (None, DeliveryState.FAILED, 0),
                                                (TransportError("x"), DeliveryState.NEEDS_CHECK, 1)])
@pytest.mark.parametrize("sent,asked", [(-2, 0), (2, 3)])
def test_an_alert_whose_day_is_over_is_looked_up_and_never_sent(seeded, sent, asked, state, history, after, left):
    _record(seeded)
    if sent > 0:
        _finish(seeded, _due(seeded)[0], DeliveryState.DELIVERED)
    old, = _due(seeded, now=NOW + timedelta(days=sent))
    _unsure(seeded, old, NOW + timedelta(days=sent), state)
    now = NOW + timedelta(days=asked)
    look, fresh = _due(seeded, now=now)
    assert look.look_only and look.notice.notice_id == old.notice.notice_id and not fresh.look_only and fresh.notice.kind != old.notice.kind
    channel = _Channel(history)
    channel.deliver(seeded, look, now)
    assert (_state(seeded, old), channel.posted) == (after, 0)
    assert channel.asked == [(CHANNEL, old.notice.notice_id, NOW + timedelta(days=sent))]
    later = _due(seeded, now=now + timedelta(hours=1))
    assert [a.look_only for a in later] == [True] * left + [False]


def test_an_unsure_alert_can_be_looked_up_when_the_team_has_no_channel_left(seeded):
    _record(seeded)
    _unsure(seeded, _due(seeded)[0], NOW)
    _channels(seeded, None, None)
    now = NOW + timedelta(hours=1)
    with pytest.raises(NoAlertChannel):
        _due(seeded, now=now)
    try:
        _due(seeded, now=now)
    except NoAlertChannel as error:
        look, = error.unsettled
    channel = _Channel((BOSS, NOW))
    channel.deliver(seeded, look, now)
    assert (_state(seeded, look), channel.posted, channel.asked[0][0]) == (DeliveryState.DELIVERED, 0, CHANNEL)
    try:
        _due(seeded, now=now)
    except NoAlertChannel as error:                        # 확인할 것이 끝나도 채널이 없다는 오류는 남는다
        assert error.unsettled == ()
    else:
        raise AssertionError("채널이 없는데 오류가 나지 않았다")


def test_an_unsure_alert_is_looked_up_after_an_extension_or_a_hold(seeded):
    number, _ = _record(seeded)
    _unsure(seeded, _due(seeded)[0], NOW)
    now = NOW + timedelta(hours=1)
    assert [a.look_only for a in _due(seeded, now=now, leave_out={number})] == [True]
    with seeded.transaction() as tx:
        tx.execute("UPDATE resources SET expires_at = ?, response_gen = 1 WHERE resource_no = ?", ("2027-01-20T15:00:00+00:00", number))
    look, = _due(seeded, now=now)
    assert look.look_only
    assert _due(seeded, "t2", now=now) == ()               # 다른 팀의 기록은 보지 않는다


def test_a_look_up_that_lost_the_race_sends_nothing(seeded):
    _record(seeded)
    _unsure(seeded, _due(seeded, now=NOW - timedelta(days=2))[0], NOW - timedelta(days=2))
    look = _due(seeded)[0]
    for _ in range(2):                                     # 둘째는 앞 실행기가 「전달 안 됨」으로 끝낸 뒤에 온다
        channel = _Channel()
        channel.deliver(seeded, look, NOW)
        assert channel.posted == 0 and _state(seeded, look) == DeliveryState.FAILED


def test_an_alert_another_worker_is_sending_is_left_out(seeded):
    _record(seeded)
    alert, = _due(seeded)
    SharedDeliveryStore(seeded).claim(alert.notice, alert.destination, NOW, MINUTE, MINUTE)
    assert _due(seeded, now=NOW + MINUTE) == ()


def test_an_alert_passed_to_an_operator_is_not_handed_out_again(seeded):
    _record(seeded)
    alert, = _due(seeded)
    _finish(seeded, alert, DeliveryState.NEEDS_CHECK)
    with seeded.transaction() as tx:
        tx.execute("UPDATE bot_deliveries SET escalated_at = ?", (NOW.isoformat(),))
    assert _due(seeded, now=NOW + timedelta(hours=1)) == ()
    assert [a.notice.kind for a in _due(seeded, now=NOW + timedelta(days=1))] == ["grace_1"]


def test_an_unverified_link_is_not_mentioned(seeded):
    _record(seeded)
    with seeded.transaction() as tx:
        tx.execute("UPDATE account_links SET verified_at = NULL")
    notice = _due(seeded)[0].notice
    assert notice.creator_discord_id is None and notice.allowed_mentions == {"parse": []}
    assert "**만든 사람:** GitHub 계정 `minji-dev`(Discord 연결 안 됨) · **할 수 있는 일:**" in notice.text
    assert notice.text.endswith("\n만든 사람이 Discord를 연결하지 않아 멘션하지 못했습니다. 아는 분이 이 알림을 전해 주세요.")


def test_an_extension_or_keep_stops_the_alert(seeded):
    number, _ = _record(seeded)
    with seeded.transaction() as tx:
        tx.execute("UPDATE resources SET expires_at = ?, response_gen = 1 WHERE resource_no = ?",
                   ("2027-01-20T15:00:00+00:00", number))
    assert _due(seeded) == ()
    with seeded.transaction() as tx:
        tx.execute("UPDATE resources SET expires_at = NULL, kept_at = ? WHERE resource_no = ?", (NOW.isoformat(), number))
    assert _due(seeded) == ()


def test_a_resource_the_sweep_says_to_leave_out_is_left_out(seeded):
    number, _ = _record(seeded)
    assert _due(seeded, leave_out={number}) == ()


@pytest.mark.parametrize("state,count", [("confirmed", 0), ("deleting", 0), ("unknown", 1)])
def test_a_resource_being_deleted_is_left_out(seeded, state, count):
    number, _ = _record(seeded)
    with seeded.transaction() as tx:
        tx.insert("permits", permit_id="p", kind="gate_pass", state=state, action="delete", policy_version="1",
                  issued_at=NOW.isoformat(), expires_at=NOW.isoformat(), bound="{}", retry_mark=0)
        tx.insert("permit_resources", permit_id="p", resource_no=number, active_resource_no=number)
    assert len(_due(seeded)) == count


# ---------- 글 ----------
HEAD = """**사용 범위:** 교육기관 A · 3기 2팀
**클라우드:** AWS 실습 계정(끝 1234) · 서울 리전
"""
SERVER_COST = "서버가 남아 있는 동안 비용이 듭니다. 중지해 둬도 디스크 비용은 계속 듭니다."
SERVER_RIGHTS = "연장은 승인자만, 중지와 삭제 요청은 팀원 누구나 할 수 있습니다."


def _expected(title, target, choices, *body):
    return "\n".join([title, HEAD + target, "**만료일:** 1월 8일(금) · **자동으로 지우지 않습니다**",
                      f"**만든 사람:** <@{DISCORD}> · **할 수 있는 일:** {choices}", "", *body])


@pytest.mark.parametrize("days,title,body", [
    (-2, "### 📅 만료 2일 전입니다", "1월 8일(금)까지 쓸 수 있습니다. 더 쓰려면 그 전에 연장해 주세요."),
    (0, "### ⏰ 오늘이 만료일입니다", SERVER_COST),
    (1, "### ⚠️ 만료일이 1일 지났습니다", SERVER_COST + " 더 쓰려면 연장하고, 다 썼으면 중지나 삭제를 요청해 주세요."),
])
def test_the_server_text_is_the_agreed_one(seeded, days, title, body):
    _record(seeded)
    if days > 0:
        _finish(seeded, _due(seeded)[0], DeliveryState.DELIVERED)
    alert, = _due(seeded, now=NOW + timedelta(days=days), server_icon=ICON)
    assert alert.notice.text == _expected(title, f"{ICON} **대상:** EC2 서버 `i-1`", "연장 / 중지 / 삭제", body, SERVER_RIGHTS)


@pytest.mark.parametrize("kind,target,choices,body", [
    ("volume", "EBS 디스크", "연장 / 삭제", ("디스크가 남아 있는 동안 비용이 듭니다.", "연장은 승인자만, 삭제 요청은 팀원 누구나 할 수 있습니다.")),
    ("snapshot", "EBS 스냅샷", "연장", ("스냅샷이 남아 있는 동안 비용이 듭니다. 연장은 승인자만 할 수 있습니다.",
                                  "CPC는 스냅샷 삭제를 지원하지 않습니다. 다 썼으면 AWS에서 직접 삭제해 주세요.")),
])
def test_disks_and_snapshots_have_their_own_text(seeded, kind, target, choices, body):
    _record(seeded, resource_id="x-1", kind=kind)
    alert, = _due(seeded, server_icon=ICON)               # 서버 그림은 서버에만 넣는다
    assert alert.notice.text == _expected("### ⏰ 오늘이 만료일입니다", f"**대상:** {target} `x-1`", choices, *body)


@pytest.mark.parametrize("kind", ["db_instance", "db_snapshot", "role", "function", "log_group"])
def test_kinds_without_an_agreed_text_are_not_alerted(seeded, kind):
    _record(seeded, kind=kind)
    assert _due(seeded) == ()


def test_gcp_has_its_own_names(seeded):
    with seeded.transaction() as tx:
        tx.execute("UPDATE cloud_accounts SET provider = 'gcp', account_ref = 'cpc-team-ab12' WHERE cloud_account_id = 'acc'")
    number, _ = _record(seeded)
    text = _due(seeded, keep_tagged={number})[0].notice.text
    assert "GCP 실습 프로젝트(끝 ab12)" in text and "Compute Engine 서버 `i-1`" in text and "AWS" not in text
    assert "`keep=true` 라벨이 있습니다" in text and "`keep` 라벨은 GCP에서 지워 주세요" in text


def test_a_personal_team_shows_only_its_name(seeded):
    with seeded.transaction() as tx:
        tx.execute("UPDATE institutions SET mode = 'personal'")
        tx.execute("UPDATE teams SET name = '별똥별 팀', course_id = NULL")
    _record(seeded)
    assert "\n**사용 범위:** 별똥별 팀\n**클라우드:** AWS 계정(끝 1234) · 서울 리전\n" in _due(seeded)[0].notice.text


@pytest.mark.parametrize("change,scope", [
    ("UPDATE institutions SET name = NULL", "3기 2팀"), ("UPDATE teams SET course_id = NULL", "교육기관 A · 2팀"),
    ("UPDATE teams SET name = '2팀\n# @everyone'", "교육기관 A · 3기 2팀 \\# \\@everyone"),
])
def test_missing_or_odd_names_do_not_break_the_line(seeded, change, scope):
    with seeded.transaction() as tx:
        tx.execute(change)
    _record(seeded)
    assert f"\n**사용 범위:** {scope}\n**클라우드:**" in _due(seeded)[0].notice.text


def test_no_name_at_all_is_said_to_be_unknown(seeded):
    with seeded.transaction() as tx:
        tx.execute("UPDATE institutions SET name = NULL")
        tx.execute("UPDATE teams SET name = NULL, course_id = NULL")
    _record(seeded)
    assert "\n**사용 범위:** 확인하지 못함\n" in _due(seeded)[0].notice.text


def test_a_keep_tag_beside_the_date_is_asked_about(seeded):
    number, _ = _record(seeded)
    alert, = _due(seeded, keep_tagged={number})
    assert alert.notice.text.startswith("""### ⏰ 오늘이 만료일입니다
> **확인해 주세요:** 이 서버에는 만료 없이 유지한다는 `keep=true` 태그가 있습니다.
> CPC는 만료일 없는 서버를 지원하지 않아, 만료일에 맞춰 알립니다. `keep` 태그는 AWS에서 지워 주세요.
> 오래 쓸 서버라면 30일씩 연장하는 건 어떠신가요? 만료 2일 전에 CPC Discord 봇이 알려 드리니, 연장할 날짜를 따로 챙기지 않으셔도 됩니다.
**사용 범위:**""")


# ---------- 만든 사람과 채널이 바뀐 경우 ----------
def test_a_cleared_creator_is_told_as_unknown(seeded):
    number, _ = _record(seeded)
    _finish(seeded, _due(seeded)[0], DeliveryState.DELIVERED)
    with seeded.transaction() as tx:
        tx.execute("UPDATE resources SET responsibility_seq = 2, responsible_github_id = NULL WHERE resource_no = ?", (number,))
    alert, = _due(seeded, now=NOW + MINUTE)
    assert "\n> 만든 사람 기록이 지워져 다시 알립니다.\n" in alert.notice.text
    assert "**만든 사람:** 확인하지 못함 · " in alert.notice.text and "Discord를 연결하지 않아" not in alert.notice.text


def test_a_change_two_days_before_is_explained_too(seeded):
    number, _ = _record(seeded, _tags("2027-01-10"))
    _finish(seeded, _due(seeded)[0], DeliveryState.DELIVERED)
    with seeded.transaction() as tx:
        tx.execute("UPDATE resources SET responsibility_seq = 2 WHERE resource_no = ?", (number,))
    alert, = _due(seeded, now=NOW + MINUTE)
    assert alert.notice.kind == "expiry_2d" and "님으로 바뀌어 다시 알립니다." in alert.notice.text


def test_a_new_approver_channel_is_told_again(seeded):
    _record(seeded)
    _finish(seeded, _due(seeded)[0], DeliveryState.DELIVERED)
    with seeded.transaction() as tx:
        tx.execute("UPDATE teams SET approver_channel_id = ? WHERE team_id = 't1'", (NEW_CHANNEL,))
    alert, = _due(seeded, now=NOW + timedelta(days=1))
    assert alert.destination.channel_id == NEW_CHANNEL and alert.notice.kind == "expiry_day"
    assert "지났습니다\n> 이 채널이 새 승인자 채널로 등록되어 다시 알립니다.\n**사용" in alert.notice.text


# ---------- 승인자 채널이 없을 때 ----------
def _team_channel(database, approver):
    with database.transaction() as tx:
        tx.execute("UPDATE teams SET approver_channel_id = ?, team_channel_id = ?, admin_enrollment_id = NULL WHERE team_id = 't1'",
                   (approver, TEAM_CHANNEL))
        tx.insert("users", github_id=2, login="hyunwoo", revoke_epoch=0, link_version=1)
        tx.insert("account_links", discord_user_id=BOSS, github_id=2, verified_at=NOW.isoformat())
        for number, role in ((1, "approver"), (2, None)):
            tx.insert("members", member_id=f"m{number}", institution_id="org", github_id=number, status="active", membership_version=1)
            tx.insert("enrollments", enrollment_id=f"e{number}", member_id=f"m{number}", team_id="t1", team_role=role, active_member_id=f"m{number}")
        tx.execute("UPDATE teams SET admin_enrollment_id = 'e2' WHERE team_id = 't1'")


@pytest.mark.parametrize("approver,found", [(None, True), (CHANNEL, False)])
def test_the_team_channel_stands_in_for_a_missing_approver_channel(seeded, approver, found):
    _team_channel(seeded, approver)
    _record(seeded)
    alert, = _due(seeded, approver_channel_found=found)
    assert alert.destination.channel_id == TEAM_CHANNEL
    assert alert.notice.text.startswith("### ⏰ 오늘이 만료일입니다\n> 승인자 채널을 찾을 수 없어 팀 채널로 보냅니다.\n"
                                        f"> **승인자:** <@{DISCORD}> · **관리자:** <@{BOSS}>\n**사용 범위:**")
    assert alert.notice.text.endswith("\n승인자 채널을 다시 등록하면 그 뒤의 알림은 승인자 채널로 갑니다.")
    assert alert.notice.allowed_mentions["users"] == [DISCORD, BOSS]


def test_too_many_approvers_are_counted_instead_of_losing_the_alert(seeded):
    _team_channel(seeded, None)
    with seeded.transaction() as tx:
        for number in range(3, 103):
            tx.insert("users", github_id=number, login=f"u{number}", revoke_epoch=0, link_version=1)
            tx.insert("account_links", discord_user_id=str(800000000000000000 + number), github_id=number, verified_at=NOW.isoformat())
            tx.insert("members", member_id=f"m{number}", institution_id="org", github_id=number, status="active", membership_version=1)
            tx.insert("enrollments", enrollment_id=f"e{number:03}", member_id=f"m{number}", team_id="t1", team_role="approver",
                      active_member_id=f"m{number}")
    _record(seeded)
    alert, = _due(seeded)
    content = alert.notice.render(alert.notice.notice_id)             # 한도를 넘으면 여기서 ValueError다
    named = content.count("<@8")
    assert 0 < named < 100 and f" 외 {101 - named}명 · **관리자:** <@{BOSS}>" in content
    users = alert.notice.allowed_mentions["users"]
    assert len(users) == named + 2 and all(f"<@{user}>" in content for user in users)


def _channels(database, approver, team):
    with database.transaction() as tx:
        tx.execute("UPDATE teams SET approver_channel_id = ?, team_channel_id = ? WHERE team_id = 't1'", (approver, team))


def test_the_approver_channel_gets_the_alert_once_it_is_registered(seeded):
    _team_channel(seeded, None)
    _record(seeded)
    _finish(seeded, _due(seeded)[0], DeliveryState.DELIVERED)
    _channels(seeded, CHANNEL, TEAM_CHANNEL)
    alert, = _due(seeded, now=NOW + MINUTE)
    assert alert.destination == Destination(CHANNEL) and alert.notice.kind == "expiry_day"
    assert "\n> 이 채널이 새 승인자 채널로 등록되어 다시 알립니다.\n" in alert.notice.text
    _finish(seeded, alert, DeliveryState.DELIVERED, now=NOW + MINUTE)
    assert _due(seeded, now=NOW + timedelta(hours=1)) == ()
    assert [a.notice.kind for a in _due(seeded, now=NOW + timedelta(days=1))] == ["grace_1"]


def test_a_team_channel_made_the_approver_channel_gets_the_alert_again_the_next_day(seeded):
    _team_channel(seeded, None)
    _record(seeded)
    _finish(seeded, _due(seeded)[0], DeliveryState.DELIVERED)
    _channels(seeded, TEAM_CHANNEL, NEW_CHANNEL)
    assert _due(seeded, now=NOW + timedelta(hours=12)) == ()    # 같은 채널에 하루 두 번 보내지 않는다
    alert, = _due(seeded, now=NOW + timedelta(days=1))
    assert alert.destination == Destination(TEAM_CHANNEL) and alert.notice.kind == "expiry_day"
    assert "### ⚠️ 만료일이 1일 지났습니다\n> 이 채널이 새 승인자 채널로 등록되어 다시 알립니다.\n" in alert.notice.text
    _finish(seeded, alert, DeliveryState.DELIVERED, now=NOW + timedelta(days=1))
    assert [[a.notice.kind for a in _due(seeded, now=NOW + timedelta(days=d, hours=1))] for d in (1, 2)] == [[], ["grace_2"]]


def test_the_approver_channel_is_looked_for_each_time(seeded):
    _team_channel(seeded, None)
    _record(seeded)
    places = []
    for days, approver in ((0, None), (1, CHANNEL), (2, None), (3, CHANNEL)):
        _channels(seeded, approver, TEAM_CHANNEL)
        now = NOW + timedelta(days=days)
        alert, = _due(seeded, now=now)
        places.append(alert.destination)
        _finish(seeded, alert, DeliveryState.DELIVERED, now=now)
    team = Destination(TEAM_CHANNEL, stand_in=True)
    assert places == [team, Destination(CHANNEL), team, Destination(CHANNEL)]


@pytest.mark.parametrize("stand_in", [True, False])
def test_a_stand_in_alert_is_no_basis_for_an_unattended_delete(seeded, stand_in):
    """팀 채널로 대신 보낸 뒤 그 채널을 승인자 채널로 등록해도, 승인자 채널에 알린 것으로 세지 않는다."""
    _team_channel(seeded, None if stand_in else TEAM_CHANNEL)
    _record(seeded)
    alert, = _due(seeded)
    _Channel().deliver(seeded, alert, NOW)
    _channels(seeded, TEAM_CHANNEL, NEW_CHANNEL)
    basis = SharedResponseStore(seeded, now=lambda: NOW + MINUTE).unattended_basis(
        alert.notice.resource_id, 1, 0, approver_channel=Destination(TEAM_CHANNEL))
    assert (basis is None) == stand_in


def test_a_channel_that_was_told_as_the_approver_channel_is_not_told_again_as_the_team_channel(seeded):
    _team_channel(seeded, CHANNEL)
    _record(seeded)
    _finish(seeded, _due(seeded)[0], DeliveryState.DELIVERED)
    _channels(seeded, None, CHANNEL)
    assert _due(seeded, now=NOW + MINUTE) == ()


@pytest.mark.parametrize("first,second", [("a", "b"), ("b", "a")])
def test_the_latest_delivery_counts_when_the_channel_changed_roles_twice(seeded, first, second):
    """팀 채널 → 승인자 채널 → 다시 팀 채널. 기록을 읽는 순서는 DB마다 달라 두 순서를 모두 본다."""
    _team_channel(seeded, None)
    _record(seeded)
    tomorrow = NOW + timedelta(days=1)
    for name, approver, team, now in ((first, None, TEAM_CHANNEL, NOW), (second, TEAM_CHANNEL, NEW_CHANNEL, tomorrow)):
        _channels(seeded, approver, team)
        alert, = _due(seeded, now=now)
        assert alert.notice.kind == "expiry_day"
        _finish(seeded, alert, DeliveryState.DELIVERED, now=now)
        with seeded.transaction() as tx:                   # MySQL은 알림 ID 순으로 읽는다
            tx.execute("UPDATE bot_deliveries SET alert_id = ? WHERE alert_id = ?", (name, alert.notice.notice_id))
    _channels(seeded, None, TEAM_CHANNEL)
    assert _due(seeded, now=tomorrow + timedelta(hours=1)) == ()
    assert [a.notice.kind for a in _due(seeded, now=tomorrow + timedelta(days=1))] == ["grace_2"]


@pytest.mark.parametrize("unsure", [False, True])
def test_a_grace_alert_in_the_channel_also_counts_as_the_one_of_that_day(seeded, unsure):
    _team_channel(seeded, None)
    _record(seeded)
    _finish(seeded, _due(seeded)[0], DeliveryState.DELIVERED)
    tomorrow = NOW + timedelta(days=1)
    grace, = _due(seeded, now=tomorrow)
    assert grace.notice.kind == "grace_1"
    (_unsure if unsure else lambda d, a, n: _finish(d, a, DeliveryState.DELIVERED, now=n))(seeded, grace, tomorrow)
    _channels(seeded, TEAM_CHANNEL, NEW_CHANNEL)
    assert [a.look_only for a in _due(seeded, now=tomorrow + timedelta(hours=1))] == [True] * unsure
    alert = _due(seeded, now=tomorrow + timedelta(days=1))[-1]
    assert alert.destination == Destination(TEAM_CHANNEL) and alert.notice.kind == "expiry_day" and not alert.look_only


@pytest.mark.parametrize("history,hours", [((BOSS, NOW), 24), (None, 2)])
def test_an_unsure_stand_in_alert_is_looked_up_before_the_same_channel_is_told_again(seeded, history, hours):
    _team_channel(seeded, None)
    _record(seeded)
    _unsure(seeded, _due(seeded)[0], NOW)
    _channels(seeded, TEAM_CHANNEL, NEW_CHANNEL)
    look, = _due(seeded, now=NOW + timedelta(hours=1))
    assert look.look_only and look.destination == Destination(TEAM_CHANNEL, stand_in=True)
    _Channel(history).deliver(seeded, look, NOW + timedelta(hours=1))
    assert len(_due(seeded, now=NOW + timedelta(hours=2))) == (hours == 2)      # 찾았으면 다음 날, 없었으면 바로 보낸다
    assert [a.destination for a in _due(seeded, now=NOW + timedelta(hours=hours))] == [Destination(TEAM_CHANNEL)]


@pytest.mark.parametrize("history", [(SECOND, NOW + timedelta(days=4)), None, TransportError("읽지 못함")])
def test_a_retry_the_next_day_counts_as_that_day_in_the_same_channel(seeded, history):
    """실패한 알림을 다음 날 다시 보내다 응답이 끊겼다. 처음 시도한 날이 아니라 마지막으로 보내려 한 날로 센다."""
    _team_channel(seeded, None)
    _record(seeded)
    for now, state in ((NOW, DeliveryState.DELIVERED), (NOW + timedelta(days=3), DeliveryState.FAILED), (NOW + timedelta(days=4), DeliveryState.NEEDS_CHECK)):
        alert, = _due(seeded, now=now)
        _finish(seeded, alert, state, now=now)
    assert alert.notice.kind == "grace_3"
    _channels(seeded, TEAM_CHANNEL, NEW_CHANNEL)
    later = NOW + timedelta(days=4, hours=1)
    look, = _due(seeded, now=later)                      # 찾을 알림만 있고, 같은 채널에 새로 보낼 알림은 없다
    assert look.look_only
    _Channel(history).deliver(seeded, look, later)
    sends = lambda now: [a.destination for a in _due(seeded, now=now) if not a.look_only]
    assert len(sends(later + timedelta(hours=1))) == (history is None)           # 가지 않은 것을 확인했으면 바로 보낸다
    assert sends(later + timedelta(days=1)) == [Destination(TEAM_CHANNEL)]       # 계속 읽지 못해도 다음 날 알림은 막지 않는다


def test_sending_again_after_a_look_up_counts_as_that_day(seeded):
    """어제 보낸 결과를 몰라 오늘 채널에서 찾았지만 없었고, 다시 보내다 또 응답이 끊겼다. 오늘 보내려 한 것으로 센다."""
    class Cut(_Channel):
        def request(self, method, path, *, body=None, query=None):
            super().request(method, path, body=body)
            raise TransportError("응답이 끊김")
    _team_channel(seeded, None)
    _record(seeded)
    for now in (NOW, NOW + timedelta(days=3), NOW + timedelta(days=4)):
        alert, = _due(seeded, now=now)
        channel = _Channel() if now == NOW else Cut()
        channel.deliver(seeded, alert, now)
        assert channel.posted == 1
    assert alert.notice.kind == "grace_3" and _state(seeded, alert) == DeliveryState.NEEDS_CHECK
    _channels(seeded, TEAM_CHANNEL, NEW_CHANNEL)
    assert [a.look_only for a in _due(seeded, now=NOW + timedelta(days=4, hours=1))] == [True]


@pytest.mark.parametrize("state", [DeliveryState.NEEDS_CHECK, DeliveryState.SENDING, DeliveryState.DELIVERED])
def test_removing_the_approver_channel_does_not_add_a_second_post_that_day(seeded, state):
    """승인자 채널 이름으로 보낸 결과를 모르는 채 그날 등록이 해제되면, 팀 채널 이름의 다음 알림을 그 채널에 또 올리지 않는다."""
    _team_channel(seeded, None)
    _record(seeded)
    alert, = _due(seeded)
    _finish(seeded, alert, DeliveryState.DELIVERED)       # 8일, 팀 채널로 당일 알림
    _channels(seeded, TEAM_CHANNEL, TEAM_CHANNEL)
    later = NOW + timedelta(days=3)
    alert, = _due(seeded, now=later)                      # 11일, 같은 채널이 승인자 채널이 되어 다시 보냄
    if state == DeliveryState.SENDING:
        SharedDeliveryStore(seeded).claim(alert.notice, alert.destination, later, MINUTE, MINUTE, team_id=alert.team_id,
                                          resource_no=alert.resource_no, link_version=alert.link_version, response_gen=alert.response_gen)
    else:
        _finish(seeded, alert, state, now=later)
    _channels(seeded, None, TEAM_CHANNEL)
    assert [a for a in _due(seeded, now=later + timedelta(hours=4)) if not a.look_only] == []
    next_time = [a for a in _due(seeded, now=later + timedelta(days=7)) if not a.look_only]     # 18일, 10일 뒤 알림
    assert [(a.notice.kind, a.destination.stand_in) for a in next_time] == [("grace_10", True)]


# ---------- 읽지 못한 종류 ----------
class _Cloud:
    def __init__(self, tags, fails):
        self.tags, self.fails = tags, fails

    def list_inventory(self, kinds=None):
        if self.fails and "instance" in kinds:
            raise RuntimeError("AccessDenied")
        return [Resource("i-1", self.tags, NOW, kind="instance")] if "instance" in kinds else []


@pytest.mark.parametrize("fails,connection,count", [(False, 1, 1), (True, 1, 0), (False, 2, 0)])     # 읽음, 조회 거부, 결과를 버림
def test_a_server_that_was_not_read_is_not_alerted_by_its_old_date(seeded, fails, connection, count):
    with seeded.transaction() as tx:
        tx.execute("UPDATE cloud_accounts SET check_result = ?, checked_at = ? WHERE cloud_account_id = 'acc'", (PASSED, NOW.isoformat()))
    _record(seeded)
    sweep = sweep_account(seeded, _Cloud(_tags(), fails), cloud_account_id="acc", location="ap-northeast-2", now=NOW,
                          connection_version=connection)
    assert (bool(sweep.unchecked), sweep.discarded) == (fails, connection == 2)
    assert len(_due(seeded, leave_out=sweep.leave_out)) == count


# ---------- 답이 있을 때 ----------
@pytest.mark.parametrize("blocks,count", [(1, 0), (0, 1)])
def test_an_approver_stop_ends_the_alerts_after_the_day(seeded, blocks, count):
    number, _ = _record(seeded)
    _finish(seeded, _due(seeded)[0], DeliveryState.DELIVERED)
    with seeded.transaction() as tx:                     # 0이면 승인자가 아닌 팀원의 중지다
        tx.insert("responses", choice="stop", applied=1, responded_at=NOW.isoformat(), resource_no=number, github_id=1,
                  blocks_auto_delete=blocks, responsibility_seq=1)
    assert len(_due(seeded, now=NOW + timedelta(days=1))) == count


@pytest.mark.parametrize("state,active,count", [("active", True, 0), ("closed", False, 1)])
def test_an_open_delete_request_ends_the_alerts_after_the_day(seeded, state, active, count):
    number, _ = _record(seeded)
    _finish(seeded, _due(seeded)[0], DeliveryState.DELIVERED)
    with seeded.transaction() as tx:
        tx.insert("cleanup_requests", request_id="r", plan_id="plan-1", requester_github_id=1, policy_version="1", state=state,
                  version=1, requested_at=NOW.isoformat())
        tx.insert("cleanup_request_resources", request_id="r", resource_no=number, active_resource_no=number if active else None)
    assert len(_due(seeded, now=NOW + timedelta(days=1))) == count


@pytest.mark.parametrize("icon", ["cpc_server", "<:x:1>", "@everyone"])
def test_a_wrong_icon_is_refused(seeded, icon):
    with pytest.raises(ValueError):
        _due(seeded, server_icon=icon)
