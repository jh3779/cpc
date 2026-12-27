"""`SharedDeliveryStore`가 SQLite 저장소의 시험을 그대로 통과하는지와, 옛 기록 이전(D-131 ④의 (가)(나))."""
import json
import sqlite3
import sys
from contextlib import contextmanager
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from server_guard import db_migrate, web_auth, web_history
from server_guard.db import Database
from server_guard.db_migrate import ALERT_ID_MAX, main, migrate
from server_guard.discord_delivery_shared import SharedDeliveryStore, alert_key, first_link_alert_key
from server_guard.discord_notifications import (
    DeliveryState, DeliveryStore, Destination, ExpiryNotice, NotificationDelivery, resource_ref,
)
from server_guard.resource_registry import register_resource
from test_db import db, empty  # noqa: F401 — pytest가 쓰는 fixture
from test_discord_notifications import (  # noqa: F401 — 아래 setup_delivery를 써서 다시 돈다
    CHANNEL_ID, MESSAGE_ID, SECOND, FakeDiscord, SimulatedCrash,
    test_ambiguous_response_requires_verified_history_before_retry,
    test_creator_seq_day_and_destination_are_part_of_key,
    test_definite_failure_can_retry_after_delay,
    test_expired_worker_cannot_send_after_slow_permission_check,
    test_notice_delivered_and_survives_restart,
    test_only_one_worker_claims_delivery,
    test_restart_after_claim_before_post,
    test_restart_after_post_does_not_send_duplicate,
    test_stale_worker_cannot_replace_recovered_result,
    test_success_without_valid_id_recovers_without_duplicate,
    test_team_channel_access_is_checked_before_post,
)

TEMPLATE = "test_discord_notifications"


def _build(store, fake, now, *, can_view=lambda _: True, lookup=None, lease=5 * SECOND):
    return NotificationDelivery(store, fake, lookup or fake.find, can_view, now,
                                lease=lease, confirmation_delay=2 * SECOND, retry_delay=SECOND)


@pytest.fixture
def setup_delivery(db):
    from test_discord_notifications import datetime, timezone
    clock = [datetime(2026, 12, 23, tzinfo=timezone.utc)]

    def now():
        return clock[0]

    fake = FakeDiscord(now)
    notice = ExpiryNotice("notice-1", "fake-resource", "expiry_day", now().date(), 4,
                          "시험 자원이 오늘 만료됩니다.", "https://example.invalid/resources/fake-resource")
    build = lambda **kwargs: _build(SharedDeliveryStore(db), fake, now, **kwargs)
    return build, fake, notice, Destination(CHANNEL_ID), clock


def test_the_first_link_warning_has_its_own_key_per_team_and_channel():
    other_channel = "323456789012345678"
    keys = [first_link_alert_key(1, 2, "first_link_team_notice", team, channel)
            for team, channel in (("t1", CHANNEL_ID), ("t2", CHANNEL_ID), ("t1", other_channel))]
    assert keys[0] == '[1,2,"first_link_team_notice","t1","123456789012345678"]'
    assert len(set(keys)) == 3                           # 두 팀이 같은 채널을 써도 경고가 따로 남는다(D-145)
    assert type(json.loads(keys[0])[0]) is int and type(json.loads(alert_key("1", "k", "d", 1, "c"))[0]) is str


def test_the_same_alert_id_cannot_name_two_alerts(setup_delivery):
    build, _, notice, destination, _ = setup_delivery
    build().deliver(notice, destination)
    with pytest.raises(ValueError):
        build().deliver(notice, Destination("323456789012345678"))


def _old_history(tmp_path, fake, now):
    """옛 저장소에 남는 네 경우: 전달됨 · 확실한 실패 · 보내기 전 중단 · 보낸 뒤 기록 전 중단."""
    path = tmp_path / "delivery.db"
    old = _build(DeliveryStore(path), fake, now)
    base = ExpiryNotice("n", "r", "expiry_day", now().date(), 1, "만료", "https://example.invalid/r")
    notices = {name: replace(base, notice_id=name, resource_id=name)
               for name in ("sent", "failed", "crash-before", "crash-after")}
    destination = Destination(CHANNEL_ID)
    old.deliver(notices["sent"], destination)
    fake.response = (403, {})
    old.deliver(notices["failed"], destination)
    fake.response = (201, {"id": MESSAGE_ID})
    old.store.claim(notices["crash-before"], destination, now(), 5 * SECOND, 2 * SECOND)
    fake.crash_after_post = True
    with pytest.raises(SimulatedCrash):
        old.deliver(notices["crash-after"], destination)
    fake.crash_after_post = False
    return path, notices, destination


def _web(tmp_path):
    path = tmp_path / "web.db"
    web_history.HistoryStore(path)
    with sqlite3.connect(path) as source:
        for statement in web_auth._SCHEMA:
            source.execute(statement)
    return path


def _clock():
    from test_discord_notifications import datetime, timezone
    clock = [datetime(2026, 12, 23, tzinfo=timezone.utc)]
    return clock, lambda: clock[0]


def test_converted_alerts_are_each_sent_exactly_once(db, tmp_path):
    clock, now = _clock()
    fake = FakeDiscord(now)
    path, notices, destination = _old_history(tmp_path, fake, now)
    clock[0] += 60 * SECOND
    report = migrate(db, _web(tmp_path), delivery_path=path, now=now())
    assert report["copied"]["bot_deliveries"] == 4
    new = _build(SharedDeliveryStore(db), fake, now)
    for _ in range(2):
        for notice in notices.values():
            assert new.deliver(notice, destination).state == DeliveryState.DELIVERED
        clock[0] += 60 * SECOND
    sent = [body["content"].splitlines()[-1] for _, _, body in fake.calls]
    # 실패했던 것과 보내기 전에 멈춘 것만 새 저장소가 한 번 보낸다. 전부 합쳐 알림마다 성공 전송은 한 번이다
    assert sorted(sent) == sorted(["알림 ID: sent", "알림 ID: failed", "알림 ID: failed",
                                   "알림 ID: crash-before", "알림 ID: crash-after"])


def test_the_old_database_refuses_new_claims_after_the_move(db, tmp_path):
    clock, now = _clock()
    fake = FakeDiscord(now)
    path, notices, destination = _old_history(tmp_path, fake, now)
    clock[0] += 60 * SECOND
    migrate(db, _web(tmp_path), delivery_path=path, now=now())
    calls = len(fake.calls)
    with pytest.raises(sqlite3.IntegrityError, match="moved"):
        _build(DeliveryStore(path), fake, now).deliver(
            replace(notices["sent"], notice_id="new", resource_id="new"), destination)
    assert len(fake.calls) == calls


def test_a_delivery_in_flight_stops_the_move_and_leaves_the_old_database_usable(db, tmp_path):
    clock, now = _clock()
    fake = FakeDiscord(now)
    path, notices, destination = _old_history(tmp_path, fake, now)    # 임대가 아직 남아 있다
    web = _web(tmp_path)
    with pytest.raises(RuntimeError, match="in flight"):
        migrate(db, web, delivery_path=path, now=now())
    clock[0] += 60 * SECOND
    assert _build(DeliveryStore(path), fake, now).deliver(notices["failed"], destination).state == DeliveryState.DELIVERED


def test_a_failed_copy_unblocks_the_old_database(db, tmp_path):
    clock, now = _clock()
    fake = FakeDiscord(now)
    path, notices, _ = _old_history(tmp_path, fake, now)
    clock[0] += 60 * SECOND
    with db.transaction() as tx:
        tx.insert("institutions", institution_id="already")
    with pytest.raises(RuntimeError, match="already has data"):
        migrate(db, _web(tmp_path), delivery_path=path, now=now())
    with db.transaction() as tx:
        assert tx.all("SELECT * FROM bot_deliveries") == []
    again = _build(DeliveryStore(path), fake, now)
    assert again.deliver(notices["failed"], Destination(CHANNEL_ID)).state == DeliveryState.DELIVERED


def test_a_later_failed_move_keeps_the_block_of_the_first(db, tmp_path):
    clock, now = _clock()
    fake = FakeDiscord(now)
    path, notices, destination = _old_history(tmp_path, fake, now)
    clock[0] += 60 * SECOND
    web = _web(tmp_path)
    migrate(db, web, delivery_path=path, now=now())
    with pytest.raises(RuntimeError, match="already blocked"):
        migrate(db, web, delivery_path=path, now=now())
    with pytest.raises(sqlite3.IntegrityError, match="moved to shared database"):
        _build(DeliveryStore(path), fake, now).deliver(notices["failed"], destination)


def test_one_alert_id_in_two_channels_moves_both_rows(db, tmp_path):
    clock, now = _clock()
    fake = FakeDiscord(now)
    path, notices, destination = _old_history(tmp_path, fake, now)
    other = Destination("923456789012345678")    # 채널 순서가 뒤라 이쪽 행의 내부 ID가 바뀐다
    fake.crash_after_post = True
    with pytest.raises(SimulatedCrash):
        _build(DeliveryStore(path), fake, now).deliver(notices["sent"], other)    # 보낸 뒤 기록 전 중단
    fake.crash_after_post = False
    clock[0] += 60 * SECOND
    report = migrate(db, _web(tmp_path), delivery_path=path, now=now())
    assert report["copied"]["bot_deliveries"] == 5
    store = SharedDeliveryStore(db)
    posts = sum(call[0] == "POST" for call in fake.calls)
    for channel in (destination, other):    # 두 행 모두 원래 알림 ID로 읽히고, 보낸 메시지를 찾아 다시 보내지 않는다
        record = _build(store, fake, now).deliver(notices["sent"], channel)
        assert (record.notice_id, record.channel_id, record.state) == ("sent", channel.channel_id, DeliveryState.DELIVERED)
    assert sum(call[0] == "POST" for call in fake.calls) == posts
    assert (other.channel_id, "sent") in [look[:2] for look in fake.lookups]


def test_an_error_after_the_commit_keeps_the_old_database_blocked(db, tmp_path, monkeypatch):
    clock, now = _clock()
    fake = FakeDiscord(now)
    path, notices, destination = _old_history(tmp_path, fake, now)
    clock[0] += 60 * SECOND
    real = db.transaction

    @contextmanager
    def lost_answer():
        with real() as tx:
            yield tx
        raise ConnectionError("lost")    # 저장은 됐는데 답을 받지 못한 경우

    monkeypatch.setattr(db, "transaction", lost_answer)
    with pytest.raises(RuntimeError, match="알림 원본은 막힌 채"):
        migrate(db, _web(tmp_path), delivery_path=path, now=now())
    with pytest.raises(sqlite3.IntegrityError, match="moved to shared database"):
        _build(DeliveryStore(path), fake, now).deliver(notices["failed"], destination)


def test_a_long_alert_id_in_two_channels_still_fits(db, tmp_path):
    clock, now = _clock()
    fake = FakeDiscord(now)
    path = tmp_path / "delivery.db"
    notice = ExpiryNotice("n" * 200, "r", "expiry_day", now().date(), 1, "만료", "https://example.invalid/r")
    old = _build(DeliveryStore(path), fake, now)
    channels = (Destination(CHANNEL_ID), Destination("923456789012345678"))
    for channel in channels:
        old.deliver(notice, channel)
    clock[0] += 60 * SECOND
    migrate(db, _web(tmp_path), delivery_path=path, now=now())
    for channel in channels:
        assert SharedDeliveryStore(db).get(notice, channel).notice_id == notice.notice_id


@pytest.mark.parametrize("length, fits", [(236, True), (237, False)])    # 줄바꿈 1자와 채널 번호 18자가 붙는다
def test_an_alert_id_over_the_column_stops_before_anything_changes(db, tmp_path, length, fits):
    clock, now = _clock()
    fake = FakeDiscord(now)
    path = tmp_path / "delivery.db"
    notice = ExpiryNotice("n" * length, "r", "expiry_day", now().date(), 1, "만료", "https://example.invalid/r")
    old = _build(DeliveryStore(path), fake, now)
    for channel in (CHANNEL_ID, "923456789012345678"):
        old.deliver(notice, Destination(channel))
    clock[0] += 60 * SECOND
    web = _web(tmp_path)
    if fits or not db.mysql:    # SQLite 칸에는 길이 제한이 없다
        assert migrate(db, web, delivery_path=path, now=now())["copied"]["bot_deliveries"] == 2
        return
    with pytest.raises(RuntimeError, match="필요한 길이 256자"):
        migrate(db, web, delivery_path=path, now=now())
    old.deliver(replace(notice, notice_id="next", resource_id="next"), Destination(CHANNEL_ID))    # 옛 DB는 막히지 않았다


def test_the_command_checks_alert_ids_before_it_connects_to_mysql(tmp_path, capsys, monkeypatch):
    connects = []    # 드라이버가 없는 환경(GitHub CI)에서도 돌도록 가짜를 쓴다
    monkeypatch.setitem(sys.modules, "pymysql", SimpleNamespace(connect=lambda **values: connects.append(values)))
    _, now = _clock()
    path = tmp_path / "delivery.db"
    notice = ExpiryNotice("n" * 256, "r", "expiry_day", now().date(), 1, "만료", "https://example.invalid/r")
    _build(DeliveryStore(path), FakeDiscord(now), now).deliver(notice, Destination(CHANNEL_ID))
    url = "mysql://u:p@127.0.0.1:1/none?ssl=disabled"
    assert main(["--web", str(_web(tmp_path)), "--delivery", str(path)], {"SERVER_GUARD_DB": url}) == 1
    assert "필요한 길이 256자" in capsys.readouterr().err
    assert connects == []


def test_a_target_with_only_history_counts_as_already_moved(db, tmp_path):
    with db.transaction() as tx:
        tx.insert("history", id=1, at="2026-12-27T00:00:00+00:00", kind="design", mode="mock", status="done", detail="{}")
    with pytest.raises(RuntimeError, match="already has data"):
        migrate(db, _web(tmp_path))


def test_the_length_check_matches_the_mysql_column():
    schema = (Path(db_migrate.__file__).parent / "schema" / "mysql.sql").read_text(encoding="utf-8")
    assert f"alert_id VARCHAR({ALERT_ID_MAX}) NOT NULL PRIMARY KEY" in schema


def test_claim_records_team_and_resource_number_only_when_the_row_is_made(tmp_path):
    database = Database(f"sqlite:///{tmp_path / 'shared.db'}")
    database.initialize_schema()
    with database.transaction() as tx:
        tx.insert("institutions", institution_id="i1", name="i1", mode="team")
        tx.insert("teams", team_id="t1", institution_id="i1", name="t1", admin_generation=1, approver_set_version=1)
    store = SharedDeliveryStore(database)
    notice = ExpiryNotice(notice_id="n1", resource_id="i-1", kind="expiry_due", day=date(2027, 1, 8),
                          creator_seq=1, text="text", dashboard_url="https://example.com")
    now, minute = datetime(2027, 1, 8, tzinfo=timezone.utc), timedelta(minutes=1)
    store.claim(notice, Destination(CHANNEL_ID), now, minute, minute, team_id="t1")
    store.claim(notice, Destination(CHANNEL_ID), now + 3 * minute, minute, minute)   # 다시 잡아도 지우지 않는다
    with database.transaction() as tx:
        row = tx.one("SELECT team_id, resource_no FROM bot_deliveries WHERE alert_id = ?", ("n1",))
    assert (row["team_id"], row["resource_no"]) == ("t1", None)


def _registered(database):
    with database.transaction() as tx:
        tx.insert("institutions", institution_id="i1", name="i1", mode="team")
        tx.insert("teams", team_id="t1", institution_id="i1", name="t1", admin_generation=1, approver_set_version=1)
        tx.insert("cloud_accounts", cloud_account_id="acc", institution_id="i1", connection_version=1)
    return register_resource(database, cloud_account_id="acc", location="ap-northeast-2", resource_type="function",
                             resource_id="hello", now=datetime(2026, 12, 23, tzinfo=timezone.utc))


def test_delivery_records_what_the_sender_knows_about_the_resource(db, setup_delivery):  # noqa: F811
    build, _, notice, destination, _ = setup_delivery
    number = _registered(db)
    notice = replace(notice, resource_id=resource_ref(number), creator_discord_id="123456789012345678")
    build().deliver(notice, destination, team_id="t1", resource_no=number, link_version=2, response_gen=0)
    with db.transaction() as tx:
        row = tx.one("SELECT * FROM bot_deliveries WHERE alert_id = ?", (notice.notice_id,))
    assert (row["team_id"], row["resource_no"], row["link_version"], row["response_gen"]) == ("t1", number, 2, 0)
    assert json.loads(row["alert_key"])[0] == f"resource:{number}"
    assert row["state"] == DeliveryState.DELIVERED


def test_a_registered_resource_must_be_named_by_its_number(db, setup_delivery):  # noqa: F811
    build, fake, notice, destination, _ = setup_delivery
    number = _registered(db)
    with pytest.raises(ValueError):
        build().deliver(notice, destination, resource_no=number)      # resource_id가 클라우드 ID 그대로
    with db.transaction() as tx:
        assert tx.all("SELECT alert_id FROM bot_deliveries") == []
    assert fake.calls == []


def _deliver_twice(setup, first_response, mention_first, mention_again, *, crash=False):
    """연결 버전 2로 보내다 실패한 뒤 버전 3으로 다시 부른다."""
    build, fake, notice, destination, clock = setup
    first, second = (replace(notice, creator_discord_id="123456789012345678" if mention else None)
                     for mention in (mention_first, mention_again))
    fake.response, fake.crash_after_post = first_response, crash
    if crash:
        with pytest.raises(SimulatedCrash):
            build().deliver(first, destination, link_version=2, response_gen=0)
    else:
        assert build().deliver(first, destination, link_version=2, response_gen=0).state != DeliveryState.DELIVERED
    clock[0] += 7 * SECOND
    fake.response, fake.crash_after_post = (201, {"id": MESSAGE_ID}), False
    assert build().deliver(second, destination, link_version=3, response_gen=1).state == DeliveryState.DELIVERED
    return fake


def _versions(db):
    with db.transaction() as tx:
        row = tx.one("SELECT link_version, response_gen FROM bot_deliveries WHERE alert_id = 'notice-1'")
    return row["link_version"], row["response_gen"]


@pytest.mark.parametrize("refused", [(403, {}), (500, {})])          # 분명한 거절, 결과를 몰라 기록에서 찾았지만 없음
@pytest.mark.parametrize("mention_first,mention_again,kept", [
    (True, True, 3), (True, False, None), (False, True, 3), (False, False, None)])
def test_a_new_message_records_the_link_version_it_was_sent_with(
        setup_delivery, db, refused, mention_first, mention_again, kept):  # noqa: F811
    fake = _deliver_twice(setup_delivery, refused, mention_first, mention_again)
    assert len(fake.calls) == 2
    assert _versions(db) == (kept, 0)                     # 응답 세대는 처음 값 그대로다


@pytest.mark.parametrize("mention_first,mention_again,kept", [
    (True, True, 2), (True, False, 2), (False, True, None), (False, False, None)])
def test_a_recovered_message_keeps_the_link_version_it_was_sent_with(
        setup_delivery, db, mention_first, mention_again, kept):  # noqa: F811
    fake = _deliver_twice(setup_delivery, (201, {"id": MESSAGE_ID}), mention_first, mention_again, crash=True)
    assert len(fake.calls) == 1                           # 새로 보내지 않고 앞선 메시지를 찾았다
    assert _versions(db) == (kept, 0)
