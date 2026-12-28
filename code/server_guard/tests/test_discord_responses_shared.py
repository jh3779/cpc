"""`SharedResponseStore`: 전달 보고·생존 기록·담당·버튼과 누름·무응답 근거. SQLite는 늘, MySQL은 `SERVER_GUARD_TEST_MYSQL_URL`이 있으면 돈다."""
import json
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone

import pytest

from server_guard.discord_delivery_shared import SharedDeliveryStore
from server_guard.discord_notifications import (
    DeliveryState, Destination, ExpiryNotice, NotificationDelivery, resource_ref,
)
from server_guard.discord_responses import LinkedAccount
from server_guard.discord_responses_shared import (
    SharedResponseStore, end_of_day, resource_number, tag_day_of, unattended_deadline,
)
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


# 허가의 필수 칸. 시험마다 필요한 칸만 바꾼다
PERMIT = dict(kind="gate_pass", action="delete", policy_version="1", issued_at=NOW.isoformat(),
              expires_at=(NOW + timedelta(hours=1)).isoformat(), bound="{}", retry_mark=0)


def _hold(database, number, state):
    with database.transaction() as tx:
        tx.insert("permits", **PERMIT, permit_id="permit-1", state=state)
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


# ---------- 버튼과 누름 ----------
APPROVER, MEMBER, OUTSIDER = "423456789012345678", "523456789012345678", "623456789012345678"
LINKS = {APPROVER: LinkedAccount("1", 1), MEMBER: LinkedAccount("2", 1), OUTSIDER: LinkedAccount("9", 1)}


def _presser(database, at=NOW, **over):
    options = dict(account_of=LINKS.get, is_approver=lambda account: account == "1",
                   is_team_member=lambda resource, account: account in ("1", "2"), buttons_enabled=True)
    return SharedResponseStore(database, now=lambda: at, **{**options, **over})


def _alert(database, number, *, alert_id="a1", response_gen=0, destination=None, day=NOW.date()):
    notice = ExpiryNotice(alert_id, resource_ref(number), "expiry_day", day, 1, "text", "https://example.com")
    minute = timedelta(minutes=1)
    SharedDeliveryStore(database).claim(notice, destination or Destination(CHANNEL), NOW, minute, minute,
                                        resource_no=number, response_gen=response_gen, link_version=1)
    return alert_id


def _click(n=1, at=NOW):
    return str(((int(at.timestamp() * 1000) - 1420070400000) << 22) + n)


def _button(database, choice, **alert):
    number = _resource(database)
    return number, _presser(database).issue_button(_alert(database, number, **alert), choice,
                                                   expires=NOW + timedelta(days=1))


def _state(database, number):
    with database.transaction() as tx:
        row = tx.one("SELECT expires_at, response_gen FROM resources WHERE resource_no = ?", (number,))
        answers = tx.all("SELECT choice, applied, blocks_auto_delete, permit_id FROM responses ORDER BY response_id")
    return row["expires_at"], row["response_gen"], [tuple(a.values()) for a in answers]


def _kept_at(database, number):
    with database.transaction() as tx:
        return tx.one("SELECT kept_at FROM resources WHERE resource_no = ?", (number,))["kept_at"]


@pytest.mark.parametrize("choice,expires", [("extend:7", "2027-01-15T15:00:00+00:00"), ("keep", None)])
def test_an_approvers_extend_or_keep_moves_the_expiry_and_generation(seeded, choice, expires):
    number, button = _button(seeded, choice)
    result = _presser(seeded).press(button, APPROVER, _click())
    assert (result.status, result.resource_id, result.generation) == ("applied", resource_ref(number), 1)
    assert _state(seeded, number) == (expires, 1, [(choice, 1, 0, None)])
    assert _kept_at(seeded, number) == (NOW.isoformat() if choice == "keep" else None)


def test_extending_a_kept_resource_ends_the_keep(seeded):
    number, button = _button(seeded, "keep")
    assert _presser(seeded).press(button, APPROVER, _click()).status == "applied"
    again = _presser(seeded).issue_button(_alert(seeded, number, alert_id="a2", response_gen=1, day=date(2027, 2, 7)),
                                          "extend:7", expires=NOW + timedelta(days=1))
    assert _presser(seeded).press(again, APPROVER, _click(2)).status == "applied"
    assert _state(seeded, number)[:2] == ("2027-01-15T15:00:00+00:00", 2)
    assert _kept_at(seeded, number) is None


@pytest.mark.parametrize("choice,presser,status,answers", [
    ("extend:7", MEMBER, "not_allowed", []),
    ("keep", OUTSIDER, "not_allowed", []),
    ("stop", MEMBER, "applied", [("stop", 1, 0, None)]),        # 팀원의 중지는 자동 삭제를 막지 않는다
    ("stop", APPROVER, "applied", [("stop", 1, 1, None)]),
])
def test_who_may_press_what(seeded, choice, presser, status, answers):
    number, button = _button(seeded, choice)
    assert _presser(seeded).press(button, presser, _click()).status == status
    assert _state(seeded, number)[1:] == (0, answers)


def test_the_same_click_is_kept_once_and_an_old_button_is_refused(seeded):
    number, button = _button(seeded, "extend:7")
    store = _presser(seeded)
    store.press(button, APPROVER, _click())
    assert store.press(button, APPROVER, _click()).status == "duplicate"
    assert store.press(button, APPROVER, _click(2)).status == "response_changed"
    assert _state(seeded, number)[1:] == (1, [("extend:7", 1, 0, None)])


@pytest.mark.parametrize("seconds,status", [(-3, "stale"), (2, "stale"), (1, "applied")])
def test_late_or_future_clicks(seeded, seconds, status):
    _, button = _button(seeded, "keep")
    click = _click(at=NOW + timedelta(seconds=seconds))
    assert _presser(seeded).press(button, APPROVER, click).status == status


def test_an_unlinked_account_an_expired_button_and_a_changed_owner(seeded):
    number, button = _button(seeded, "keep")
    assert _presser(seeded).press(button, "723456789012345678", _click()).status == "unlinked"
    late = NOW + timedelta(days=2)
    assert _presser(seeded, at=late).press(button, APPROVER, _click(at=late)).status == "expired"
    _presser(seeded).change_owner(resource_ref(number), "2", 1)
    assert _presser(seeded).press(button, APPROVER, _click()).status == "creator_changed"
    assert _state(seeded, number)[2] == []


def test_a_dm_button_answers_only_its_recipient_on_the_same_link(seeded):
    _, button = _button(seeded, "keep", destination=Destination(CHANNEL, APPROVER, is_dm=True))
    other = {**LINKS, MEMBER: LinkedAccount("1", 1)}
    assert _presser(seeded, account_of=other.get).press(button, MEMBER, _click()).status == "unlinked"
    newer = {APPROVER: LinkedAccount("1", 2)}
    assert _presser(seeded, account_of=newer.get).press(button, APPROVER, _click()).status == "unlinked"
    assert _presser(seeded).press(button, APPROVER, _click()).status == "applied"


def test_an_alert_without_a_response_generation_gets_no_button(seeded):
    number = _resource(seeded)
    with pytest.raises(ValueError):
        _presser(seeded).issue_button(_alert(seeded, number, response_gen=None), "keep",
                                      expires=NOW + timedelta(days=1))


@pytest.mark.parametrize("state,status,answers", [
    (PermitState.CONFIRMED, "late", [("keep", 0, 0, "permit-1")]),
    (PermitState.DELETING, "already_deleting", []),
    (PermitState.UNKNOWN, "already_deleting", []),
])
def test_a_click_after_execution_was_confirmed(seeded, state, status, answers):
    number, button = _button(seeded, "keep")
    _hold(seeded, number, state)
    assert _presser(seeded).press(button, APPROVER, _click()).status == status
    assert _state(seeded, number)[1:] == (0, answers)


@pytest.mark.parametrize("decision,status", [("approve", "delete_approved"), ("hold", "applied")])
def test_extend_is_refused_once_a_person_approved_the_delete(seeded, decision, status):
    number, button = _button(seeded, "extend:7")
    with seeded.transaction() as tx:
        tx.insert("cleanup_requests", request_id="q1", plan_id="p1", requester_github_id=1,
                  policy_version="1", state="active", version=1, requested_at=NOW.isoformat())
        tx.insert("cleanup_request_resources", request_id="q1", resource_no=number, active_resource_no=number)
        tx.insert("decisions", decision_id="d1", request_id="q1", round=1, decision=decision,
                  decider_github_id=1, decided_at=NOW.isoformat(), source="discord",
                  targets=json.dumps([{"resource_no": number}]))
    assert _presser(seeded).press(button, APPROVER, _click()).status == status


@pytest.mark.parametrize("minutes,status", [(10, "delete_approved"), (-10, "applied")])
def test_an_issued_delete_permit_also_counts_until_it_expires(seeded, minutes, status):
    number, button = _button(seeded, "keep")
    with seeded.transaction() as tx:
        tx.insert("permits", **{**PERMIT, "expires_at": (NOW + timedelta(minutes=minutes)).isoformat()},
                  permit_id="permit-2", state=PermitState.ISSUED)
        tx.insert("permit_resources", permit_id="permit-2", resource_no=number)
    assert _presser(seeded).press(button, APPROVER, _click()).status == status


def test_a_channel_button_is_not_limited_to_the_named_recipient(seeded):
    _, button = _button(seeded, "stop", destination=Destination(CHANNEL, APPROVER))
    assert _presser(seeded).press(button, MEMBER, _click()).status == "applied"


def test_two_presses_at_the_same_moment_apply_only_once(seeded):
    number, button = _button(seeded, "extend:7")
    together = threading.Barrier(2, timeout=10)

    def permission(account):
        together.wait()                 # 둘 다 계정 확인까지 마친 뒤에 적용으로 들어간다
        return account == "1"

    store = _presser(seeded, is_approver=permission)
    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(lambda n: store.press(button, APPROVER, _click(n)).status, (1, 2)))
    assert sorted(results) == ["applied", "response_changed"]
    assert _state(seeded, number) == ("2027-01-15T15:00:00+00:00", 1, [("extend:7", 1, 0, None)])


def _down(*_):
    raise RuntimeError("조회 실패")


@pytest.mark.parametrize("lookup", ["account_of", "is_team_member", "is_approver"])
def test_a_failed_identity_lookup_changes_nothing(seeded, lookup):
    number, button = _button(seeded, "keep")
    before = _state(seeded, number)
    result = _presser(seeded, **{lookup: _down}).press(button, APPROVER, _click())
    assert result.status == "identity_unavailable"
    assert _state(seeded, number) == before


@pytest.mark.parametrize("current,expires", [
    ("2027-01-20T15:00:00+00:00", "2027-01-27T15:00:00+00:00"),     # 남은 만료일부터 더한다
    ("2027-01-01T15:00:00+00:00", "2027-01-15T15:00:00+00:00"),     # 지난 만료일이면 누른 날부터
])
def test_extend_counts_from_the_later_of_now_and_the_expiry(seeded, current, expires):
    number, button = _button(seeded, "extend:7")
    with seeded.transaction() as tx:
        tx.execute("UPDATE resources SET expires_at = ? WHERE resource_no = ?", (current, number))
    assert _presser(seeded).press(button, APPROVER, _click()).status == "applied"
    assert _state(seeded, number)[0] == expires


@pytest.mark.parametrize("pressed,expires", [
    (datetime(2027, 1, 8, 14, 59, tzinfo=timezone.utc), "2027-01-15T15:00:00+00:00"),     # 1월 8일 23:59 KST
    (datetime(2027, 1, 8, 15, tzinfo=timezone.utc), "2027-01-16T15:00:00+00:00"),         # 1월 9일 0시 KST, UTC로는 8일
])
def test_extend_counts_from_the_korean_day_of_the_press(seeded, pressed, expires):
    number, button = _button(seeded, "extend:7")
    assert _presser(seeded, pressed).press(button, APPROVER, _click(at=pressed)).status == "applied"
    assert _state(seeded, number)[0] == expires


# ---------- 무응답 근거와 팀 채널 재알림 ----------
APPROVERS, TEAM = Destination("133456789012345678"), Destination("143456789012345678")
EXPIRES = NOW - timedelta(hours=1)      # 만료 당일. 알림은 NOW에 전달된다


def _expiring(database, *, sent=True, destination=APPROVERS, response_gen=0, link_version=1, sent_at=NOW,
              expires=EXPIRES, mention=APPROVER):
    number = _resource(database)
    with database.transaction() as tx:
        tx.execute("UPDATE users SET link_version = 1 WHERE github_id = 1")
        tx.insert("account_links", discord_user_id=APPROVER, github_id=1, verified_at=NOW.isoformat())
        tx.execute("UPDATE resources SET responsible_github_id = 1, expires_at = ? WHERE resource_no = ?",
                   (expires.isoformat(), number))
    notice = ExpiryNotice("due-1", resource_ref(number), "expiry_day", date(2027, 1, 8), 1,
                          "만료. 삭제 예정: 2027-01-11 17:00", "https://example.com", mention)
    store = SharedDeliveryStore(database)
    minute = timedelta(minutes=1)
    claim = store.claim(notice, destination, NOW, minute, minute, resource_no=number, response_gen=response_gen,
                        link_version=link_version)
    if sent:
        store.finish(notice, destination, claim.token, DeliveryState.DELIVERED, sent_at, message_id=MESSAGE,
                     sent_at=sent_at)
    return number, notice


def _basis(database, number, at=NOW, seq=1, generation=0):
    return SharedResponseStore(database, now=lambda: at).unattended_basis(
        resource_ref(number), seq, generation, approver_channel=APPROVERS)


def test_the_deadline_is_the_later_of_expiry_plus_72h_and_delivery_plus_48h(seeded):
    number, _ = _expiring(seeded)
    basis = _basis(seeded, number)
    assert (basis.alert_id, basis.deadline) == ("due-1", EXPIRES + timedelta(hours=72))
    for at, ready in ((basis.deadline - timedelta(seconds=1), False), (basis.deadline, True)):
        store = SharedResponseStore(seeded, now=lambda: at)
        assert store.deletion_ready(resource_ref(number), 1, 0, approver_channel=APPROVERS) is ready


@pytest.mark.parametrize("options", [
    {"sent": False}, {"destination": TEAM}, {"response_gen": None}, {"link_version": None},
    {"link_version": 0},
    {"destination": Destination("133456789012345678", APPROVER, is_dm=True)},
])
def test_without_a_delivered_approver_channel_notice_there_is_no_basis(seeded, options):
    number, _ = _expiring(seeded, **options)
    assert _basis(seeded, number) is None


def test_a_changed_owner_or_generation_leaves_no_basis(seeded):
    number, _ = _expiring(seeded)
    assert _basis(seeded, number, generation=1) is None
    _store(seeded).change_owner(resource_ref(number), "2", 1)
    assert _basis(seeded, number) is None
    assert _basis(seeded, number, seq=2) is None          # 새 담당에게는 안내를 다시 보내야 한다


@pytest.mark.parametrize("presser,blocked", [(APPROVER, True), (MEMBER, False)])
def test_only_an_approvers_stop_removes_the_basis(seeded, presser, blocked):
    number, notice = _expiring(seeded)
    button = _presser(seeded).issue_button(notice.notice_id, "stop", expires=NOW + timedelta(days=1))
    assert _presser(seeded).press(button, presser, _click()).status == "applied"
    assert (_basis(seeded, number) is None) is blocked


class _Channel:
    post_timeout = timedelta(seconds=1)

    def __init__(self):
        self.calls = []

    def request(self, method, path, *, body=None, query=None):
        self.calls.append((path, body["content"], body["allowed_mentions"]))
        return 201, {"id": OTHER}


def _remind(database, notice, at, times=1):
    channel = _Channel()
    delivery = NotificationDelivery(
        SharedDeliveryStore(database), channel, lambda *_: None, lambda _: True, lambda: at,
        lease=timedelta(seconds=5), confirmation_delay=timedelta(seconds=2), retry_delay=timedelta(seconds=1))
    store = SharedResponseStore(database, now=lambda: at)
    for _ in range(times):
        store.deliver_team_reminder(notice, 0, summary="hello 함수", approver_channel=APPROVERS, team_channel=TEAM,
                                    delivery=delivery)
    return channel.calls


@pytest.mark.parametrize("hours,sends", [(23, 0), (24, 1)])
def test_the_team_reminder_goes_out_once_after_24_hours(seeded, hours, sends):
    number, notice = _expiring(seeded)
    at = NOW + timedelta(hours=hours)
    calls = _remind(seeded, notice, at, times=2)
    assert len(calls) == sends
    if sends:
        path, content, _ = calls[0]
        assert "hello 함수" in content and "삭제 예정" not in content        # 당일 알림의 예정 시각은 옮기지 않는다
        assert path == f"/channels/{TEAM.channel_id}/messages" and "자동 삭제 마감: 2027-01-11T17:00:00+09:00" in content
        assert _basis(seeded, number, at=at).alert_id == "due-1"      # 재알림은 근거를 바꾸지 않는다


@pytest.mark.parametrize("change", [
    "DELETE FROM account_links WHERE github_id = 1",
    "UPDATE users SET link_version = 2 WHERE github_id = 1",
    "UPDATE resources SET responsible_github_id = NULL",
])
def test_a_held_delete_still_reminds_the_team_without_a_deadline(seeded, change):
    number, notice = _expiring(seeded)
    with seeded.transaction() as tx:
        tx.execute(change)
    at = NOW + timedelta(hours=24)
    assert _basis(seeded, number, at=at) is None
    [(_, content, _)] = _remind(seeded, notice, at)
    assert "자동 삭제 보류" in content and "마감" not in content and "삭제 예정" not in content


@pytest.mark.parametrize("change,mentioned", [
    (None, True),
    (f"INSERT INTO account_links (discord_user_id, github_id, verified_at) VALUES ('{MEMBER}', 1, '{NOW.isoformat()}')", True),
    ("DELETE FROM account_links WHERE github_id = 1", False),
    ("UPDATE account_links SET verified_at = NULL WHERE github_id = 1", False),
    (f"UPDATE account_links SET discord_user_id = '{MEMBER}' WHERE github_id = 1", False),
    ("UPDATE account_links SET github_id = 2 WHERE github_id = 1", False),
    ("UPDATE resources SET responsible_github_id = NULL", False),
])
def test_the_team_reminder_mentions_only_a_still_linked_owner(seeded, change, mentioned):
    _, notice = _expiring(seeded)
    if change:
        with seeded.transaction() as tx:
            tx.execute(change)
    [(_, content, mentions)] = _remind(seeded, notice, NOW + timedelta(hours=24))
    assert mentions == ({"parse": [], "users": [APPROVER]} if mentioned else {"parse": []})
    assert (f"<@{APPROVER}>" in content) is mentioned and MEMBER not in content


@pytest.mark.parametrize("approved", [True, False])
def test_the_team_reminder_stops_only_for_a_readable_approval(seeded, approved):
    number, notice = _expiring(seeded)
    targets = json.dumps([{"resource_no": number}]) if approved else "not json"
    with seeded.transaction() as tx:
        tx.insert("cleanup_requests", request_id="q1", plan_id="p1", requester_github_id=1,
                  policy_version="1", state="active", version=1, requested_at=NOW.isoformat())
        tx.insert("cleanup_request_resources", request_id="q1", resource_no=number, active_resource_no=number)
        tx.insert("decisions", decision_id="d1", request_id="q1", round=1, decision="approve",
                  decider_github_id=1, decided_at=NOW.isoformat(), source="discord", targets=targets)
    calls = _remind(seeded, notice, NOW + timedelta(hours=24))
    if approved:
        assert calls == []
    else:                                       # 승인 기록을 읽을 수 없으면 보류라고 알린다
        [(_, content, _)] = calls
        assert "자동 삭제 보류" in content and "마감" not in content


def test_an_approvers_stop_ends_the_team_reminder(seeded):
    _, notice = _expiring(seeded)
    button = _presser(seeded).issue_button(notice.notice_id, "stop", expires=NOW + timedelta(days=1))
    assert _presser(seeded).press(button, APPROVER, _click()).status == "applied"
    assert _remind(seeded, notice, NOW + timedelta(hours=24)) == []


@pytest.mark.parametrize("zone", [timezone.utc, timezone(timedelta(hours=9))])
def test_a_tag_day_lasts_until_midnight_in_korea(seeded, zone):
    midnight = datetime(2027, 1, 8, 15, tzinfo=timezone.utc)         # 태그 2027-01-08 → 1월 9일 0시 KST
    number, notice = _expiring(seeded, expires=midnight)
    assert notice.day == tag_day_of(midnight) == date(2027, 1, 8) and end_of_day(notice.day) == midnight
    basis = _basis(seeded, number, at=(midnight + timedelta(hours=1)).astimezone(zone))
    assert (basis.expiry_day, basis.deadline) == (notice.day, midnight + timedelta(hours=72))


def test_two_approvers_pressing_together_apply_only_once(seeded):
    number, button = _button(seeded, "extend:7")
    together = threading.Barrier(2, timeout=10)

    def both_approve(account):
        together.wait()
        return True

    store = _presser(seeded, is_approver=both_approve)
    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(lambda who: store.press(button, who[0], _click(who[1])).status,
                                ((APPROVER, 1), (MEMBER, 2))))
    assert sorted(results) == ["applied", "response_changed"]
    assert _state(seeded, number) == ("2027-01-15T15:00:00+00:00", 1, [("extend:7", 1, 0, None)])


@pytest.mark.parametrize("sent_after,deadline_after", [
    (timedelta(hours=24), timedelta(hours=72)),
    (timedelta(hours=71, minutes=59), timedelta(hours=119, minutes=59)),
])
def test_the_deadline_formula(sent_after, deadline_after):
    assert unattended_deadline(EXPIRES, EXPIRES + sent_after) == EXPIRES + deadline_after


@pytest.mark.parametrize("after_midnight,held", [(timedelta(seconds=-1), False), (timedelta(0), True), (timedelta(hours=40), True)])
def test_a_notice_first_delivered_after_the_tag_day_only_holds(seeded, after_midnight, held):
    midnight = end_of_day(date(2027, 1, 8))
    sent_at = midnight + after_midnight
    number, notice = _expiring(seeded, expires=midnight, sent_at=sent_at)
    at = sent_at + timedelta(hours=24)
    assert (_basis(seeded, number, at=at) is None) is held
    [(_, content, _)] = _remind(seeded, notice, at)      # 보류여도 팀에는 알린다
    assert ("만료일 안에 담당자에게 전달한 당일 알림이 없습니다" in content) is held and ("자동 삭제 마감" in content) is not held


@pytest.mark.parametrize("first_on_time,first,counts", [
    (True, {}, True),
    (False, {}, False),
    (True, {"mention": None, "link_version": None}, False),      # 만료일에 담당자가 없었다
    (True, {"mention": None, "link_version": 0}, False),         # 담당자는 있었지만 Discord를 연결하지 않아 멘션하지 못했다
])
def test_a_new_owner_told_after_the_tag_day_counts_only_after_an_on_time_notice(seeded, first_on_time, first, counts):
    midnight = end_of_day(date(2027, 1, 8))
    number, _ = _expiring(seeded, expires=midnight, sent_at=NOW if first_on_time else midnight + timedelta(hours=1), **first)
    assert _store(seeded).change_owner(resource_ref(number), "2", 1) is True
    with seeded.transaction() as tx:
        tx.insert("account_links", discord_user_id=MEMBER, github_id=2, verified_at=NOW.isoformat())
    again, minute = midnight + timedelta(hours=30), timedelta(minutes=1)
    notice = ExpiryNotice("due-2", resource_ref(number), "expiry_day", date(2027, 1, 8), 2, "text", "https://example.com",
                          MEMBER)
    store = SharedDeliveryStore(seeded)
    claim = store.claim(notice, APPROVERS, again, minute, minute, resource_no=number, response_gen=0, link_version=0)
    store.finish(notice, APPROVERS, claim.token, DeliveryState.DELIVERED, again, message_id=MESSAGE, sent_at=again)
    basis = _basis(seeded, number, at=again, seq=2)
    if counts:
        assert (basis.alert_id, basis.deadline) == ("due-2", again + timedelta(hours=48))
    else:
        assert basis is None


@pytest.mark.parametrize("first", ["extend:7", "keep"])
def test_an_approvers_stop_counts_after_an_extend_or_keep(seeded, first):
    number, button = _button(seeded, first)
    stop = _presser(seeded).issue_button("a1", "stop", expires=NOW + timedelta(days=1))
    assert _presser(seeded).press(button, APPROVER, _click()).status == "applied"
    before, kept = _state(seeded, number), _kept_at(seeded, number)
    assert _presser(seeded).press(stop, APPROVER, _click(2)).status == "applied"
    after = _state(seeded, number)
    assert after[:2] == before[:2] and _kept_at(seeded, number) == kept      # 만료일과 응답 세대는 그대로다
    assert after[2] == [(first, 1, 0, None), ("stop", 1, 1, None)]


def test_a_stop_after_an_extend_blocks_the_extended_day(seeded):
    number, button = _button(seeded, "extend:7")
    stop = _presser(seeded).issue_button("a1", "stop", expires=NOW + timedelta(days=1))
    assert _presser(seeded).press(button, APPROVER, _click()).status == "applied"
    with seeded.transaction() as tx:
        tx.execute("UPDATE users SET link_version = 1 WHERE github_id = 1")
        tx.insert("account_links", discord_user_id=APPROVER, github_id=1, verified_at=NOW.isoformat())
    day, minute = date(2027, 1, 15), timedelta(minutes=1)
    sent_at = end_of_day(day) - timedelta(hours=10)
    notice = ExpiryNotice("due-2", resource_ref(number), "expiry_day", day, 1, "text", "https://example.com",
                          APPROVER)
    store = SharedDeliveryStore(seeded)
    claim = store.claim(notice, APPROVERS, sent_at, minute, minute, resource_no=number, response_gen=1, link_version=1)
    store.finish(notice, APPROVERS, claim.token, DeliveryState.DELIVERED, sent_at, message_id=MESSAGE, sent_at=sent_at)
    assert _basis(seeded, number, at=sent_at, generation=1).alert_id == "due-2"
    assert _presser(seeded).press(stop, APPROVER, _click(2)).status == "applied"
    assert _basis(seeded, number, at=sent_at, generation=1) is None


def test_an_approved_delete_leaves_no_unattended_basis(seeded):
    number, _ = _expiring(seeded)
    assert _basis(seeded, number) is not None
    with seeded.transaction() as tx:
        tx.insert("cleanup_requests", request_id="q1", plan_id="p1", requester_github_id=1,
                  policy_version="1", state="active", version=1, requested_at=NOW.isoformat())
        tx.insert("cleanup_request_resources", request_id="q1", resource_no=number, active_resource_no=number)
        tx.insert("decisions", decision_id="d1", request_id="q1", round=1, decision="approve",
                  decider_github_id=1, decided_at=NOW.isoformat(), source="discord",
                  targets=json.dumps([{"resource_no": number}]))
    assert _basis(seeded, number) is None


def test_a_relinked_owner_needs_a_new_notice(seeded):
    number, _ = _expiring(seeded)
    assert _basis(seeded, number) is not None
    with seeded.transaction() as tx:
        tx.execute("UPDATE users SET link_version = 2 WHERE github_id = 1")
    assert _basis(seeded, number) is None


@pytest.mark.parametrize("change", [
    "DELETE FROM account_links WHERE github_id = 1",
    "UPDATE account_links SET verified_at = NULL WHERE github_id = 1",
])
def test_an_owner_without_a_verified_link_leaves_no_basis(seeded, change):
    number, _ = _expiring(seeded)
    with seeded.transaction() as tx:
        tx.execute(change)
    assert _basis(seeded, number) is None


def test_an_unmentioned_notice_leaves_no_basis_and_says_so(seeded):
    number, notice = _expiring(seeded, mention=None)      # 연결 버전을 넘겨도 멘션하지 않았으면 담당자에게 알린 것이 아니다
    assert _basis(seeded, number) is None
    [(_, content, _)] = _remind(seeded, notice, NOW + timedelta(hours=24))
    assert "만료일 안에 담당자에게 전달한 당일 알림이 없습니다" in content and "자동 삭제 마감" not in content


def test_an_owner_who_never_linked_leaves_no_basis(seeded):
    number, _ = _expiring(seeded, link_version=0)
    with seeded.transaction() as tx:
        tx.execute("DELETE FROM account_links WHERE github_id = 1")
        tx.execute("UPDATE users SET link_version = 0 WHERE github_id = 1")     # 알림과 담당이 0으로 같다
    assert _basis(seeded, number) is None


def test_an_unattended_permit_is_not_a_persons_approval(seeded):
    number, notice = _expiring(seeded)
    button = _presser(seeded).issue_button(notice.notice_id, "keep", expires=NOW + timedelta(days=1))
    with seeded.transaction() as tx:
        tx.insert("permits", **{**PERMIT, "kind": "expiry_silence"}, permit_id="silence-1", state=PermitState.ISSUED)
        tx.insert("permit_resources", permit_id="silence-1", resource_no=number)
    assert _basis(seeded, number) is not None
    assert _presser(seeded).press(button, APPROVER, _click()).status == "applied"


@pytest.mark.parametrize("targets,status", [
    (lambda number: json.dumps([{"resource_no": number}]), "delete_approved"),
    (lambda number: json.dumps([{"resource_no": number + 1}]), "applied"),      # 같은 요청의 다른 자원만 승인
    (lambda number: json.dumps([{"resource_no": number + 1}, {"child_request_id": "r1"}]), "approval_unknown"),
    (lambda number: json.dumps([{"resource_no": str(number)}]), "approval_unknown"),
    (lambda number: json.dumps({"r1": 1}), "approval_unknown"),
    (lambda number: "[]", "approval_unknown"),
    (lambda number: "not json", "approval_unknown"),
    (lambda number: None, "approval_unknown"),
])
def test_only_the_approved_targets_count_as_approved(seeded, targets, status):
    number, notice = _expiring(seeded)
    button = _presser(seeded).issue_button(notice.notice_id, "keep", expires=NOW + timedelta(days=1))
    with seeded.transaction() as tx:
        tx.insert("cleanup_requests", request_id="q1", plan_id="p1", requester_github_id=1,
                  policy_version="1", state="active", version=1, requested_at=NOW.isoformat())
        tx.insert("cleanup_request_resources", request_id="q1", resource_no=number, active_resource_no=number)
        tx.insert("decisions", decision_id="d1", request_id="q1", round=1, decision="approve",
                  decider_github_id=1, decided_at=NOW.isoformat(), source="discord", targets=targets(number))
    assert (_basis(seeded, number) is not None) is (status == "applied")       # 확인하지 못하면 무응답 삭제도 보류
    assert _presser(seeded).press(button, APPROVER, _click()).status == status
    assert _state(seeded, number)[1] == (1 if status == "applied" else 0)


@pytest.mark.parametrize("intent_log,status,changed", [(None, "late", True), ("run-1:q1", "already_deleting", False)])
def test_a_started_delete_takes_no_answer_or_owner_change(seeded, intent_log, status, changed):
    number, button = _button(seeded, "keep")
    with seeded.transaction() as tx:
        tx.insert("permits", **PERMIT, permit_id="permit-3", state=PermitState.CONFIRMED, intent_log=intent_log)
        tx.insert("permit_resources", permit_id="permit-3", resource_no=number, active_resource_no=number)
    assert _presser(seeded).press(button, APPROVER, _click()).status == status
    assert _store(seeded).change_owner(resource_ref(number), "2", 1) is changed


def test_extend_is_also_refused_while_the_approval_is_unreadable(seeded):
    number, notice = _expiring(seeded)
    button = _presser(seeded).issue_button(notice.notice_id, "extend:7", expires=NOW + timedelta(days=1))
    with seeded.transaction() as tx:
        tx.insert("cleanup_requests", request_id="q1", plan_id="p1", requester_github_id=1,
                  policy_version="1", state="active", version=1, requested_at=NOW.isoformat())
        tx.insert("cleanup_request_resources", request_id="q1", resource_no=number, active_resource_no=number)
        tx.insert("decisions", decision_id="d1", request_id="q1", round=1, decision="approve",
                  decider_github_id=1, decided_at=NOW.isoformat(), source="discord", targets="not json")
    assert _presser(seeded).press(button, APPROVER, _click()).status == "approval_unknown"
    assert _state(seeded, number) == (EXPIRES.isoformat(), 0, [])
