"""삭제 뒤 확인과 자동 되살리기(D-149 ⑥). 시계를 옮기며 1시간마다 부르는 운영을 흉내 낸다."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from botocore.exceptions import ClientError

from server_guard.delete_watch import KEEP_DAYS, DeleteWatchLog, Place, review_deletions
from server_guard.delete_watch_aws import AwsDeleteWatch
from server_guard.model import Event, Volume
from server_guard.port import CloudError, CloudUnavailable, NotPermitted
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
        own = Event(DELETED.replace(microsecond=0), "DeleteVolume", VOL, "cpc")
        return [e for e in ([own] if self.recorded is True else self.recorded or []) if e.time >= since]

    def restore(self, volume_id):
        self.restored_at.append(self.now - DELETED)
        if self.restore_fails:
            raise CloudUnavailable("x")
        self.where = "live"

    # 운영
    def log(self):
        return DeleteWatchLog(self.path)

    def reserve(self, **kw):
        return self.log().reserve(VOL, **{"compared_at": COMPARED, "now": DELETED, "approver": "kim", "admins": {"kim", "lee"}} | kw)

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


@pytest.mark.parametrize("recorded", [None, [Event(DELETED, "DeleteVolume", VOL, "x", "UnauthorizedOperation")]], ids=["none", "failed-call"])
def test_no_successful_delete_record_by_day_six_means_the_history_is_not_complete(world, recorded):
    world.recorded = recorded
    world.reserve()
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


def test_a_volume_that_was_never_deleted_is_only_closed_at_the_end(world):
    world.reserve()
    world.where = "live"
    assert world.run(6 * DAY - HOUR) == [VOL]
    assert world.run(6 * DAY) == [] and world.closed() == ["not_deleted"] and not world.restored_at


def test_a_lost_reason_does_not_stop_the_restore(world, monkeypatch):
    world.reserve()
    world.attached = [Event(DELETED, "AttachVolume", VOL, "a")]
    world.now += HOUR
    monkeypatch.setattr(DeleteWatchLog, "update", lambda *a, **k: (_ for _ in ()).throw(CloudUnavailable("disk")))
    with pytest.raises(CloudUnavailable):                                          # 되살렸어도 기록하지 못했다는 것은 부른 쪽이 안다
        review_deletions(world, world.log(), world.notify, world.now)
    assert world.where == "live"


def test_both_admins_are_told_even_if_the_first_alert_cannot_be_recorded(world, monkeypatch):
    world.reserve()
    world.attached, world.restore_fails = [Event(DELETED, "AttachVolume", VOL, "a")], True
    world.now += HOUR
    monkeypatch.setattr(DeleteWatchLog, "update", lambda *a, **k: (_ for _ in ()).throw(CloudUnavailable("disk")))
    with pytest.raises(CloudUnavailable):
        review_deletions(world, world.log(), world.notify, world.now)
    assert [admin for admin, code, _ in world.mail if code == "restore_failed"] == ["kim", "lee"]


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


def test_a_volume_waiting_to_be_restored_cannot_be_reserved_again(world):
    wid = world.reserve()
    world.log().update(wid, restore_reason="attached_before_delete")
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


def test_reserving_again_replaces_the_unused_reservation(world):
    world.reserve()
    world.reserve()
    assert world.closed() == ["not_deleted", None]


def test_giving_up_needs_a_named_admin_and_a_reason(world):
    wid = world.reserve()
    for admin, reason in (("park", "x"), ("lee", " ")):
        with pytest.raises(NotPermitted):
            world.log().give_up(wid, admin=admin, reason=reason)
    world.log().give_up(wid, admin="lee", reason="필요 없음")
    assert world.closed() == ["given_up"]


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
