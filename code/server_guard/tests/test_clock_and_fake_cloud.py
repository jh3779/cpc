from datetime import timedelta

import pytest

from server_guard.clock import SimClock
from server_guard.fake_cloud import FakeCloud
from server_guard.model import ResourceSpec
from server_guard.port import AlreadyExists, NotFound, NotSupported, ResourceInUse

from conftest import MANIFEST


def test_clock_runs_timers_in_order_and_rejects_negative():
    clock, seen = SimClock(), []
    clock.call_after(timedelta(minutes=5), lambda: seen.append("b"))
    clock.call_after(timedelta(minutes=1), lambda: seen.append("a"))
    clock.advance(timedelta(minutes=10))
    assert seen == ["a", "b"]
    with pytest.raises(ValueError):
        clock.advance(timedelta(seconds=-1))


def test_inventory_filter_and_get_returns_copy():
    clock = SimClock(); fake = FakeCloud(clock)
    vid = fake.add_volume(tags={"env": "test"})
    fake.add_log_group("/aws/lambda/fn")
    assert {r.kind for r in fake.list_inventory()} == {"volume", "log_group"}
    assert [r.id for r in fake.list_inventory(["volume"])] == [vid]
    copy_ = fake.get(vid); copy_.tags["env"] = "changed"
    assert fake.get(vid).tags["env"] == "test"          # 복사본이라 원본은 그대로
    with pytest.raises(NotFound):
        fake.get("vol-9999")


def test_stop_start_and_non_instance():
    clock = SimClock(); fake = FakeCloud(clock)
    iid = fake.add_instance(tags={"env": "test"})
    fake.stop(iid); assert fake.get(iid).state == "stopped"
    fake.start(iid); assert fake.get(iid).state == "running"
    with pytest.raises(NotSupported):
        fake.stop(fake.add_volume())


def test_snapshot_is_pending_until_delay_and_copies_manifest():
    clock = SimClock(); fake = FakeCloud(clock)
    vid = fake.add_volume(data_manifest=MANIFEST)
    sid = fake.create_snapshot(vid, {"request-id": "r1"})
    assert fake.list_snapshots(vid)[0].state == "pending"
    clock.advance(timedelta(minutes=9)); assert fake.list_snapshots(vid)[0].state == "pending"
    clock.advance(timedelta(minutes=2))
    snap = fake.list_snapshots(vid)[0]
    assert snap.id == sid and snap.state == "completed" and snap.manifest == MANIFEST


def test_restore_check_running_then_succeeded_then_failed_when_corrupted():
    clock = SimClock(); fake = FakeCloud(clock)
    vid = fake.add_volume(data_manifest=MANIFEST)
    good, bad = fake.seed_snapshot(vid, timedelta(hours=1)), fake.seed_snapshot(vid, timedelta(hours=2), corrupted=True)
    t_good, t_bad = fake.start_restore_check(good), fake.start_restore_check(bad)
    assert fake.restore_check_status(t_good).status == "RUNNING"
    clock.advance(timedelta(minutes=21))
    assert fake.restore_check_status(t_good).status == "SUCCEEDED"
    failed = fake.restore_check_status(t_bad)
    assert (failed.status, failed.reason, failed.level) == ("FAILED", "manifest_mismatch", "content")


def test_restore_check_is_shallow_without_reference_manifest():
    clock = SimClock(); fake = FakeCloud(clock)
    vid = fake.add_volume()          # 기준값 없는 볼륨
    task = fake.start_restore_check(fake.seed_snapshot(vid, timedelta(hours=1)))
    clock.advance(timedelta(minutes=21))
    assert fake.restore_check_status(task).level == "shallow"


def test_delete_semantics_in_use_volume_and_instance_termination():
    clock = SimClock(); fake = FakeCloud(clock)
    root = fake.add_volume(delete_on_termination=True)
    data = fake.add_volume()
    iid = fake.add_instance(volume_ids=[root, data])
    with pytest.raises(ResourceInUse):
        fake.delete(data)
    fake.delete(iid)
    assert [r.id for r in fake.list_inventory(["volume"])] == [data]       # 루트는 같이 삭제, 데이터는 분리
    assert fake.get(data).state == "available"
    with pytest.raises(NotFound):
        fake.delete(iid)


def test_db_instance_seed_defaults_then_create_via_spec_rejects_duplicate_name():
    clock = SimClock(); fake = FakeCloud(clock)
    seeded = fake.add_db_instance("sg-seed-db", engine="mysql")
    seeded_r = fake.get(seeded)
    assert (seeded_r.kind, seeded_r.engine, seeded_r.publicly_accessible, seeded_r.storage_encrypted) == (
        "db_instance", "mysql", False, True)

    created = fake.create(ResourceSpec("db_instance", name="sg-new-db", tags={"env": "test"},
                                       params={"engine": "postgres", "allocated_storage_gb": 30}))
    created_r = fake.get(created)
    assert created_r.engine == "postgres" and created_r.allocated_storage_gb == 30 and created_r.created_by == "agent"

    with pytest.raises(AlreadyExists):
        fake.create(ResourceSpec("db_instance", name="sg-new-db"))


def test_db_instance_delete_records_delete_dbinstance_event():
    clock = SimClock(); fake = FakeCloud(clock)
    did = fake.add_db_instance("sg-del-db")
    fake.delete(did)
    with pytest.raises(NotFound):
        fake.get(did)
    names = {e.name for e in fake.lookup_events(clock.now() - timedelta(hours=1))}
    assert "DeleteDBInstance" in names


def test_db_snapshot_is_pending_until_delay_then_create_rejects_non_db_instance():
    clock = SimClock(); fake = FakeCloud(clock)
    did = fake.add_db_instance("sg-dbsnap-src")
    sid = fake.create_db_snapshot(did, tags={"request-id": "r1"})
    assert fake.list_db_snapshots(did)[0].state == "pending"
    clock.advance(timedelta(minutes=9)); assert fake.list_db_snapshots(did)[0].state == "pending"
    clock.advance(timedelta(minutes=2))
    snap = fake.list_db_snapshots(did)[0]
    assert snap.id == sid and snap.state == "available" and snap.tags["request-id"] == "r1"
    with pytest.raises(NotSupported):
        fake.create_db_snapshot(fake.add_volume())


def test_db_restore_check_running_then_succeeded():
    clock = SimClock(); fake = FakeCloud(clock)
    did = fake.add_db_instance("sg-dbrestore-src")
    sid = fake.seed_db_snapshot(did, timedelta(hours=1))
    task = fake.start_db_restore_check(sid)
    check = fake.db_restore_check_status(task)
    assert (check.status, check.level) == ("RUNNING", "shallow")
    clock.advance(timedelta(minutes=21))
    assert fake.db_restore_check_status(task).status == "SUCCEEDED"


def test_db_snapshot_delete_records_event_and_list_filters_by_db():
    clock = SimClock(); fake = FakeCloud(clock)
    db1, db2 = fake.add_db_instance("sg-dbsnap-a"), fake.add_db_instance("sg-dbsnap-b")
    s1, s2 = fake.seed_db_snapshot(db1, timedelta(hours=1)), fake.seed_db_snapshot(db2, timedelta(hours=1))
    assert {s.id for s in fake.list_db_snapshots(db1)} == {s1}
    assert {s.id for s in fake.list_db_snapshots()} == {s1, s2}
    fake.delete(s1)
    with pytest.raises(NotFound):
        fake.get(s1)
    names = {e.name for e in fake.lookup_events(clock.now() - timedelta(hours=1))}
    assert "DeleteDBSnapshot" in names


def test_lookup_events_by_window_and_name():
    clock = SimClock(); fake = FakeCloud(clock)
    fake.add_volume(created_by="alice", age=timedelta(hours=3))
    fake.add_log_group("/aws/lambda/a", created_by="alice", age=timedelta(hours=1))
    start = clock.now() - timedelta(hours=2)
    names = {e.name for e in fake.lookup_events(start)}
    assert names == {"CreateLogGroup"}                                   # 3시간 전 볼륨은 창 밖
    assert len(fake.lookup_events(start - timedelta(hours=5), names=["CreateVolume"])) == 1
