"""삭제 뒤 확인과 자동 되살리기(D-149 ⑥). 시계를 옮기며 1시간마다 부르는 운영을 흉내 낸다."""
from __future__ import annotations

import fcntl
import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from botocore.exceptions import ClientError

from server_guard.delete_watch import KEEP_DAYS, DeleteWatchLog, Place, review_deletions
from server_guard.delete_watch_aws import AwsDeleteWatch
from server_guard.executor import PROVIDER_CLOCK_SKEW
from server_guard.model import Event, Volume
from server_guard.port import CloudError, CloudUnavailable, NotPermitted
from server_guard.restore_budget import DurableRecords
from server_guard.safety_nets import recycle_bin_hold

VOL = "vol-1"
COMPARED = datetime(2026, 12, 29, 3, 0, 0, 700_000, tzinfo=timezone.utc)
DELETED = COMPARED + timedelta(minutes=5)
HOUR, DAY = timedelta(hours=1), timedelta(days=1)


class World:
    def __init__(self, path) -> None:
        self.path, self.now = path / "watch.json", DELETED
        self.where, self.attached, self.recorded = "bin", [], True
        self.down, self.deaf, self.restore_fails, self.place_fails = False, False, False, False
        self.reads, self.restored_at, self.mail = [], [], []

    # 포트
    def place(self, volume_id):
        if self.place_fails:
            raise CloudUnavailable("x")
        return Place(self.where, DELETED + 7 * DAY if self.where == "bin" else None)

    def attach_events(self, volume_id, since):
        self.reads.append(self.now - DELETED)
        if self.down:
            raise CloudUnavailable("x")
        return [e for e in self.attached if e.time >= since]

    def delete_calls(self, resource_id, kind, since):
        assert kind == "volume"
        own = Event(DELETED.replace(microsecond=0), "DeleteVolume", VOL, "cpc", None, "req-1")
        return [e for e in ([own] if self.recorded is True else self.recorded or []) if e.time >= since]

    def restore(self, volume_id):
        self.restored_at.append(self.now - DELETED)
        if self.restore_fails:
            raise CloudUnavailable("x")
        self.where = "live"

    # 운영
    def log(self):
        return DeleteWatchLog(self.path)

    def reserve(self, *, request_id="req-1", **kw):
        watch_id = self.log().reserve(VOL, **{"compared_at": COMPARED, "now": DELETED, "approver": "kim", "admins": {"kim", "lee"}} | kw)
        if request_id:
            self.log().deleted(watch_id, request_id)
        return watch_id

    def notify(self, admin, code, volume_id, leaves):
        if self.deaf:
            raise RuntimeError("mail")
        self.mail.append((admin, code, leaves))

    def run(self, until, step=HOUR):
        while self.now - DELETED <= until:
            left = review_deletions(self, self.log(), self.notify, self.now)      # 부를 때마다 새 프로세스
            self.now += step
        return left

    def closed(self):
        with self.log()._rows() as rows:
            return [r["closed"] for r in rows]


@pytest.fixture
def world(tmp_path):
    return World(tmp_path)


def test_an_untouched_volume_is_read_seven_times_and_left_deleted(world):
    world.reserve()
    assert world.run(8 * DAY) == [] and world.closed() == ["unchanged"]
    assert world.reads == [HOUR, *(n * DAY for n in range(1, 7))] and not world.restored_at and not world.mail


@pytest.mark.parametrize("seen_after", [timedelta(0), 3 * DAY - HOUR, 6 * DAY - HOUR])
def test_a_late_attach_record_brings_the_volume_back(world, seen_after):
    world.reserve()
    world.run(seen_after)
    world.attached = [Event(COMPARED.replace(microsecond=0), "AttachVolume", VOL, "admin")]              # 대조와 같은 초
    assert world.run(8 * DAY) == [] and world.closed() == ["restored"]
    assert len(world.restored_at) == 1 and world.restored_at[0] - seen_after <= DAY + HOUR
    assert world.mail == [("kim", "restored", None)]


@pytest.mark.parametrize("skew", [timedelta(seconds=20), PROVIDER_CLOCK_SKEW])
def test_our_delete_record_from_a_slower_aws_clock_is_still_ours(world, skew):
    """예약 시각은 CPC 시계, 기록의 시각은 AWS 시계다. CPC 시계가 빠르다고 정상 삭제를 되살리지 않는다."""
    world.recorded = [Event((DELETED - skew).replace(microsecond=0), "DeleteVolume", VOL, "cpc", None, "req-1")]
    world.reserve()
    assert world.run(8 * DAY) == [] and world.closed() == ["unchanged"] and not world.restored_at


@pytest.mark.parametrize("skew", [timedelta(seconds=30), PROVIDER_CLOCK_SKEW - timedelta(seconds=1)])
def test_a_change_after_the_comparison_is_seen_through_a_slower_aws_clock(world, skew):
    """대조 5초 뒤에 붙이고 25초 뒤에 뗐는데, AWS 시계로는 대조보다 이르게 적혔다."""
    world.attached = [Event(COMPARED - skew + timedelta(seconds=s), name, VOL, "admin") for s, name in ((5, "AttachVolume"), (25, "DetachVolume"))]
    world.reserve()
    assert world.run(8 * DAY) == [] and world.closed() == ["restored"] and world.restored_at == [HOUR]


def test_an_attach_from_before_the_clock_margin_is_not_a_change(world):
    world.attached = [Event(COMPARED - PROVIDER_CLOCK_SKEW - timedelta(seconds=1), "DetachVolume", VOL, "admin")]
    world.reserve()
    assert world.run(8 * DAY) == [] and world.closed() == ["unchanged"] and not world.restored_at


def test_unreadable_history_at_one_hour_is_retried_not_restored(world):
    world.reserve()
    world.down = True
    world.run(23 * HOUR)
    assert not world.restored_at and len(world.reads) == 23


def test_unreadable_history_at_24_hours_restores_at_once(world):
    world.reserve()
    world.down = True
    world.run(2 * DAY)
    assert world.restored_at == [DAY] and world.closed() == ["restored"]


def test_a_later_daily_read_may_take_up_to_a_day(world):
    world.reserve()
    world.run(2 * DAY + 0 * HOUR - HOUR)
    world.down = True
    world.run(3 * DAY - HOUR)
    assert not world.restored_at
    world.run(3 * DAY)
    assert world.restored_at == [3 * DAY]


def test_the_sixth_day_does_not_wait(world):
    world.reserve()
    world.run(6 * DAY - HOUR)
    world.down = True
    world.run(6 * DAY)
    assert world.restored_at == [6 * DAY]


@pytest.mark.parametrize("recorded", [None, [Event(DELETED, "DeleteVolume", VOL, "cpc", "UnauthorizedOperation", "req-1")],
                                      [Event(DELETED, "DeleteVolume", VOL, "admin", None, "req-9")], [Event(DELETED, "DeleteVolume", VOL, "admin")]],
                         ids=["none", "failed-call", "someone-else", "no-id"])
def test_no_successful_delete_record_by_day_six_means_the_history_is_not_complete(world, recorded):
    world.recorded = recorded
    world.reserve()
    world.run(6 * DAY)
    assert world.restored_at == [6 * DAY]


def test_a_deletion_whose_request_id_was_not_kept_is_undone_on_day_six(world):
    world.reserve(request_id=None)
    world.recorded = [Event(DELETED, "DeleteVolume", VOL, "admin")]                # 양쪽 모두 ID가 없다고 같은 호출이 되지 않는다
    world.run(6 * DAY)
    assert world.restored_at == [6 * DAY]


def test_a_service_that_was_down_for_days_still_checks_everything(world):
    world.reserve()
    world.now = DELETED + 6 * DAY + 5 * HOUR
    world.attached = [Event(COMPARED + HOUR / 60, "AttachVolume", VOL, "a")]
    world.run(6 * DAY + 5 * HOUR)
    assert len(world.restored_at) == 1


def test_a_failed_restore_is_retried_hourly_and_told_to_both_admins_daily(world):
    world.reserve()
    world.down = world.restore_fails = True
    world.run(3 * DAY)
    assert world.restored_at == [DAY + n * HOUR for n in range(49)]
    leaves = DELETED + 7 * DAY
    assert world.mail == [("kim", "restore_failed", leaves), ("lee", "restore_failed", leaves)] * 3
    world.down = world.restore_fails = False                                       # 기록이 다시 읽혀도 되살리기로 한 것은 끝까지 한다
    assert world.run(3 * DAY + 3 * HOUR) == [] and world.closed() == ["restored"]


@pytest.mark.parametrize("age, where", [(6 * DAY, "bin"), (HOUR, "gone")], ids=["closing", "alerting"])
def test_a_check_already_under_way_does_not_undo_the_admins_decision(world, monkeypatch, age, where):
    wid, real = world.reserve(), world.attach_events
    def give_up_first(*args):
        world.log().give_up(wid, admin="lee", reason="필요 없음")
        return real(*args)
    monkeypatch.setattr(world, "attach_events", give_up_first)
    world.now, world.where = DELETED + age, where
    review_deletions(world, world.log(), world.notify, world.now)
    assert world.closed() == ["given_up"] and not world.mail


def test_undelivered_alerts_are_sent_again_and_keep_the_record_open(world):
    world.reserve()
    world.attached, world.deaf = [Event(DELETED, "AttachVolume", VOL, "a")], True
    assert world.run(3 * HOUR) == [VOL]
    world.deaf = False
    assert world.run(5 * HOUR) == [] and world.mail == [("kim", "restored", None)]


@pytest.mark.parametrize("change, code", [(lambda w: setattr(w, "where", "gone"), "not_in_recycle_bin"),
                                          (lambda w: setattr(w, "place_fails", True), "recycle_bin_unknown")])
def test_a_volume_not_seen_in_the_bin_is_reported_right_after_the_deletion(world, change, code):
    world.reserve()
    change(world)
    world.run(timedelta(0))
    assert world.mail == [("kim", code, None)]


def test_a_volume_still_being_deleted_is_not_reported(world):
    world.reserve()
    world.where = "moving"
    world.run(timedelta(0))
    assert not world.mail


@pytest.mark.parametrize("where, code, closed", [("gone", "not_in_recycle_bin", "not_in_recycle_bin"), ("moving", "recycle_bin_unknown", None), (None, "recycle_bin_unknown", None)])
def test_the_last_check_reports_a_volume_that_is_not_in_the_bin(world, where, code, closed):
    world.reserve()
    world.run(6 * DAY - HOUR)
    world.where, world.place_fails, world.deaf = where, where is None, True
    assert world.run(6 * DAY) == [VOL]                                             # 알리지 못했으면 닫지 않는다
    world.deaf = False
    world.run(6 * DAY + HOUR)
    assert world.mail == [("kim", code, None)] and world.closed() == [closed] and not world.restored_at
    if closed is None:
        world.where, world.place_fails = "bin", False
        assert world.run(6 * DAY + 2 * HOUR) == [] and world.closed() == ["unchanged"]


def _disk_full(*args):
    raise OSError("disk full")


def test_a_live_volume_without_any_evidence_is_left_to_the_admin(world):
    """지운 기록이 없다는 것만으로 「지우지 않음」이라고 하지 않는다. 기록이 늦거나 빠졌을 수 있다."""
    wid = world.reserve(request_id=None)
    world.where, world.recorded = "live", []
    assert world.run(5 * DAY) == [VOL] and not world.mail
    assert world.run(6 * DAY) == [VOL] and world.mail == [("kim", "delete_result_unknown", None)]
    world.log().give_up(wid, admin="kim", reason="볼륨이 그대로 있음")
    assert world.log().open() == []


def test_a_volume_restored_without_any_record_left_is_not_called_undeleted(world, monkeypatch):
    """요청 ID도, 되살린 이유도, 호출 기록도 없다."""
    world.reserve(request_id=None)
    world.recorded, world.now = [], DELETED + 6 * DAY
    monkeypatch.setattr(DeleteWatchLog, "_save", _disk_full)
    with pytest.raises(CloudUnavailable):
        review_deletions(world, world.log(), world.notify, world.now)
    assert world.where == "live"
    monkeypatch.undo()
    world.now += HOUR
    assert review_deletions(world, world.log(), world.notify, world.now) == [VOL] and world.mail[-1] == ("kim", "delete_result_unknown", None)


@pytest.mark.parametrize("given_up", [True, False])
def test_nothing_is_restored_while_the_log_cannot_be_read(world, monkeypatch, given_up):
    wid, real = world.reserve(), world.attach_events
    def then_unreadable(*args):
        if given_up:
            assert world.log().give_up(wid, admin="lee", reason="필요 없음") is False
        monkeypatch.setattr(DeleteWatchLog, "_load", _disk_full)
        return real(*args)
    world.attached, world.now = [Event(DELETED, "AttachVolume", VOL, "a")], DELETED + HOUR
    monkeypatch.setattr(world, "attach_events", then_unreadable)
    with pytest.raises(CloudUnavailable):
        review_deletions(world, world.log(), world.notify, world.now)
    assert not world.restored_at and world.mail == [(a, "restore_on_hold", DELETED + 7 * DAY) for a in ("kim", "lee")]
    monkeypatch.undo()
    world.now += HOUR
    world.run(3 * HOUR)
    assert bool(world.restored_at) is not given_up


@pytest.mark.parametrize("saved", [True, False])
def test_giving_up_cannot_come_between_the_record_and_the_restore(world, monkeypatch, saved):
    """되살리기를 부르는 동안 기록이 잠겨 있어, 그만두는 결정은 그 앞이나 뒤에만 들어온다."""
    wid, seen = world.reserve(), []
    def restore(volume_id):
        with open(f"{world.path}.lock") as lock, pytest.raises(BlockingIOError):
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        seen.append(next(r for r in json.loads(world.path.read_text()) if r["id"] == wid)["restore_requested_at"])
    world.attached, world.now = [Event(DELETED, "AttachVolume", VOL, "a")], DELETED + HOUR
    monkeypatch.setattr(world, "restore", restore)
    if not saved:
        monkeypatch.setattr(DeleteWatchLog, "_save", _disk_full)
        with pytest.raises(CloudUnavailable):
            review_deletions(world, world.log(), world.notify, world.now)
        assert seen == [None]
    else:
        review_deletions(world, world.log(), world.notify, world.now)
        assert seen == [world.now.isoformat()]                                     # 부르기 전에 이미 저장돼 있다


def test_a_save_that_failed_once_is_tried_again_after_the_restore(world, monkeypatch):
    wid, real = world.reserve(), DeleteWatchLog._save
    def fail_once(log, records):
        monkeypatch.setattr(DeleteWatchLog, "_save", real)
        raise OSError("disk full")
    monkeypatch.setattr(DeleteWatchLog, "_save", fail_once)
    world.log().restore(wid, "attached_before_delete", world.now, lambda: None)
    assert world.log().give_up(wid, admin="lee", reason="필요 없음") is True


def test_an_unrecorded_restore_whose_answer_was_lost_is_not_told_as_a_failure(world, monkeypatch):
    """AWS는 되살렸는데 응답도 기록도 잃었다. 실패했다고만 알리면 관리자가 돌아온 볼륨을 찾지 않는다."""
    world.reserve()
    world.attached, world.now, world.restore_fails = [Event(DELETED, "AttachVolume", VOL, "a")], DELETED + HOUR, True
    monkeypatch.setattr(DeleteWatchLog, "_save", _disk_full)
    with pytest.raises(CloudUnavailable):
        review_deletions(world, world.log(), world.notify, world.now)
    assert [(a, c) for a, c, _ in world.mail] == [("kim", "restore_not_recorded"), ("lee", "restore_not_recorded")]


def test_watching_does_not_hold_up_the_other_ledgers():
    assert DeleteWatchLog._thread_lock is not DurableRecords._thread_lock


def test_a_lost_reason_does_not_stop_the_restore(world, monkeypatch):
    world.reserve()
    world.attached = [Event(DELETED, "AttachVolume", VOL, "a")]
    world.now += HOUR
    monkeypatch.setattr(DeleteWatchLog, "_save", _disk_full)
    with pytest.raises(CloudUnavailable):                                          # 되살렸어도 기록하지 못했다는 것은 부른 쪽이 안다
        review_deletions(world, world.log(), world.notify, world.now)
    assert world.where == "live" and world.mail == [(a, "restore_not_recorded", DELETED + 7 * DAY) for a in ("kim", "lee")]
    world.mail.clear()
    monkeypatch.undo()                                                             # 다시 시작하면 저장된 내용만 남는다
    world.now += HOUR
    assert world.run(3 * HOUR) == [] and world.closed() == ["restored"] and world.mail == [("kim", "restored", None)]


def test_a_volume_seen_right_after_the_request_is_not_yet_back(world):
    world.reserve()
    world.where = "live"
    assert world.run(HOUR / 2) == [VOL] and not world.mail


def test_a_live_volume_with_a_lost_request_id_is_closed_by_the_records(world):
    world.reserve(request_id=None)
    world.where = "live"
    world.recorded = [Event(DELETED, "DeleteVolume", VOL, "cpc", None, "req-1")]
    assert world.run(6 * DAY) == [] and world.closed() == ["restored"] and world.mail == [("kim", "restored", None)]


def test_a_live_volume_stays_open_while_the_records_cannot_be_read(world, monkeypatch):
    world.reserve(request_id=None)
    world.where = "live"
    monkeypatch.setattr(world, "delete_calls", lambda *a: (_ for _ in ()).throw(CloudUnavailable("x")))
    assert world.run(6 * DAY) == [VOL] and world.mail == [("kim", "delete_result_unknown", None)]


def test_both_admins_are_told_even_if_the_first_alert_cannot_be_recorded(world, monkeypatch):
    world.reserve()
    world.attached, world.restore_fails = [Event(DELETED, "AttachVolume", VOL, "a")], True
    world.now += HOUR
    monkeypatch.setattr(DeleteWatchLog, "_save", _disk_full)
    with pytest.raises(CloudUnavailable):
        review_deletions(world, world.log(), world.notify, world.now)
    assert [admin for admin, code, _ in world.mail if code == "restore_not_recorded"] == ["kim", "lee"]


@pytest.mark.parametrize("damage", [{"at": "?"}, {"alerts": None}, {"read_at": "?"}])
def test_a_record_with_damaged_values_does_not_stop_the_others(world, damage):
    first = world.reserve()
    world.log().reserve("vol-2", compared_at=COMPARED, now=DELETED, approver="kim", admins={"lee"})
    world.log().update(first, **damage)
    seen, real = [], world.place
    world.place = lambda volume_id: seen.append(volume_id) or real(volume_id)
    world.restore_fails, world.where, world.now = True, "gone", DELETED + HOUR
    with pytest.raises(CloudUnavailable):
        review_deletions(world, world.log(), world.notify, world.now)
    assert "vol-2" in seen and world.closed() == [None, None]


@pytest.mark.parametrize("field", ["restore_reason", "delete_request_id"])
def test_a_deleted_volume_not_yet_confirmed_back_cannot_be_reserved_again(world, field):
    wid = world.reserve(request_id=None)
    world.log().update(wid, **{field: "x"})
    with pytest.raises(NotPermitted):
        world.reserve()
    assert world.closed() == [None]


def test_one_broken_record_does_not_stop_the_others(world):
    first, second = world.reserve(), world.log().reserve("vol-2", compared_at=COMPARED, now=DELETED, approver="kim", admins={"lee"})
    assert first != second
    world.attached, world.now, real = [Event(DELETED, "AttachVolume", VOL, "a")], DELETED + HOUR, DeleteWatchLog.update
    calls = []
    def update(log, watch_id, **kw):
        calls.append(watch_id)
        if watch_id == first:
            raise CloudUnavailable("disk")
        real(log, watch_id, **kw)
    DeleteWatchLog.update = update
    try:
        world.where = "gone"
        world.restore = lambda volume_id: None
        world.attached = []
        with pytest.raises(CloudUnavailable):
            review_deletions(world, world.log(), world.notify, world.now)
    finally:
        DeleteWatchLog.update = real
    assert second in calls


@pytest.mark.parametrize("kw", [{"admins": {"kim"}}, {"admins": {"kim", ""}}, {"approver": ""}])
def test_without_another_admin_nothing_is_reserved(world, kw):
    with pytest.raises(NotPermitted):
        world.reserve(**kw)
    assert not world.path.exists() or world.log().open() == []


def test_a_damaged_log_is_an_error_not_an_empty_list(world):
    world.reserve()
    world.path.write_text("[{}]")
    with pytest.raises(CloudError):
        world.log().open()
    with pytest.raises(CloudError):
        world.reserve()


def test_a_retry_after_a_lost_response_keeps_watching_the_first_deletion(world):
    """첫 삭제의 응답을 잃었지만 지워졌고, 다시 시도한 삭제는 「없음」으로 거절됐다."""
    world.reserve(request_id=None)
    second = world.reserve(request_id=None)
    world.log().not_deleted(second)
    assert world.closed() == [None, "not_deleted"]
    world.run(6 * DAY)
    assert world.restored_at


def test_a_late_response_to_the_first_deletion_is_still_recorded(world):
    first, second = world.reserve(request_id=None), world.reserve(request_id=None)
    world.log().not_deleted(second)
    world.log().deleted(first, "req-1")
    world.run(6 * DAY)
    assert world.closed() == ["unchanged", "not_deleted"] and world.restored_at == []


def test_a_successful_retry_ends_the_reservation_whose_deletion_never_happened(world):
    """앞 예약을 열어 두면 요청 ID가 없어 6일째에 제대로 지운 볼륨을 되살린다."""
    world.reserve(request_id=None)
    world.reserve()
    assert world.closed() == ["not_deleted", None]
    world.run(6 * DAY)
    assert world.closed() == ["not_deleted", "unchanged"] and world.restored_at == []


def test_an_accepted_deletion_reopens_a_reservation_closed_as_not_deleted(world):
    first, _ = world.reserve(request_id=None), world.reserve(request_id="req-2")
    assert world.closed() == ["not_deleted", None]
    world.log().deleted(first, "req-1")
    assert world.closed() == [None, None]


def test_an_accepted_deletion_does_not_undo_the_admins_decision(world):
    wid = world.reserve(request_id=None)
    world.log().give_up(wid, admin="lee", reason="필요 없음")
    world.log().deleted(wid, "req-1")
    assert world.closed() == ["given_up"]


def test_a_restore_under_way_is_not_ended_by_a_later_deletion(world):
    first, second = world.reserve(request_id=None), world.reserve(request_id=None)
    world.log().restore(first, "attached_before_delete", world.now, lambda: None)
    world.log().deleted(second, "req-1")
    assert world.closed() == [None, None]


def test_a_successful_deletion_leaves_other_volumes_alone(world):
    world.log().reserve("vol-2", compared_at=COMPARED, now=DELETED, approver="kim", admins={"lee"})
    world.reserve()
    assert world.closed() == [None, None]


def test_giving_up_needs_a_named_admin_and_a_reason(world):
    wid = world.reserve()
    for admin, reason in (("park", "x"), ("lee", " ")):
        with pytest.raises(NotPermitted):
            world.log().give_up(wid, admin=admin, reason=reason)
    assert world.log().give_up(wid, admin="lee", reason="필요 없음") is False
    assert world.closed() == ["given_up"]
    with pytest.raises(NotPermitted):                                              # 닫힌 기록의 이유를 덮어쓰지 않는다
        world.log().give_up(wid, admin="kim", reason="다른 이유")


def test_giving_up_after_a_restore_request_says_the_volume_may_still_come_back(world):
    wid = world.reserve()
    world.attached, world.restore_fails = [Event(DELETED, "AttachVolume", VOL, "a")], True
    world.run(HOUR)
    assert world.log().give_up(wid, admin="lee", reason="필요 없음") is True


@pytest.mark.parametrize("attached", [True, False])
@pytest.mark.parametrize("during", ["place", "attach_events"])
def test_giving_up_during_a_check_is_final(world, monkeypatch, during, attached):
    wid, real = world.reserve(), getattr(world, during)
    world.attached = [Event(DELETED, "AttachVolume", VOL, "a")] if attached else []
    def give_up_first(*args):
        monkeypatch.setattr(world, during, real)
        world.log().give_up(wid, admin="lee", reason="필요 없음")
        return real(*args)
    world.now += HOUR
    monkeypatch.setattr(world, during, give_up_first)
    review_deletions(world, world.log(), world.notify, world.now)
    assert not world.restored_at and not world.mail and world.closed() == ["given_up"]


@pytest.mark.parametrize("days, code", [(KEEP_DAYS, None), (KEEP_DAYS - 1, "recycle_bin_too_short")])
def test_the_bin_must_keep_it_long_enough(days, code):
    rule = {"resource_type": "EBS_VOLUME", "status": "available", "tags": [], "exclude_tags": [], "retention_days": days, "unit": "DAYS"}
    cloud, volume = SimpleNamespace(recycle_bin_rules=lambda: [rule]), SimpleNamespace(id=VOL, tags={}, spec=Volume)
    assert recycle_bin_hold(cloud, [volume], keep_days=KEEP_DAYS) == code and recycle_bin_hold(cloud, [volume]) is None


# ---- AWS 호출 ----
def _missing(**kw):
    raise ClientError({"Error": {"Code": "InvalidVolume.NotFound", "Message": ""}, "ResponseMetadata": {"HTTPStatusCode": 400}}, "op")


def _aws(**ec2):
    return AwsDeleteWatch(SimpleNamespace(ec2=SimpleNamespace(**ec2), attach_events=None, delete_calls=None))


@pytest.mark.parametrize("state, where", [("available", "live"), ("in-use", "live"), ("deleting", "moving"), ("error", "moving")])
def test_a_listed_volume(state, where):
    assert _aws(describe_volumes=lambda **kw: {"Volumes": [{"State": state}]}).place(VOL).where == where


def test_a_volume_in_the_bin_or_nowhere():
    entry = {"VolumeId": VOL, "RecycleBinExitTime": DELETED}
    assert _aws(describe_volumes=_missing, list_volumes_in_recycle_bin=lambda VolumeIds: {"Volumes": [entry]}).place(VOL) == Place("bin", DELETED)
    for listing in (_missing, lambda VolumeIds: {"Volumes": []}, lambda VolumeIds: {"Volumes": [{**entry, "VolumeId": "vol-9"}]}):
        assert _aws(describe_volumes=_missing, list_volumes_in_recycle_bin=listing).place(VOL) == Place("gone")
    for unclear in ({}, {"Volumes": [], "NextToken": "more"}):                     # 다 읽지 못한 목록은 「없음」이 아니다
        with pytest.raises(CloudError):
            _aws(describe_volumes=_missing, list_volumes_in_recycle_bin=lambda VolumeIds, a=unclear: a).place(VOL)


def test_only_an_accepted_restore_counts():
    _aws(restore_volume_from_recycle_bin=lambda VolumeId: {"Return": True}).restore(VOL)
    for answer in ({"Return": False}, {}):
        with pytest.raises(CloudError):
            _aws(restore_volume_from_recycle_bin=lambda VolumeId, a=answer: a).restore(VOL)
