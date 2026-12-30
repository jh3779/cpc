"""과금 원본 사건의 저장(`usage_event_store`). 기록은 모두 가상이다. SQLite는 늘, MySQL은 `SERVER_GUARD_TEST_MYSQL_URL`이 있으면 돈다."""
import json
import random
import threading
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from functools import partial

import pytest

from server_guard import usage_cost as uc
from server_guard.usage_cost import Resource, ResourceKey, usage_cost
from server_guard.usage_event_store import (AccountNotConnected, AttachedVolume, Record, UnreadableRecord, UsageEventStore, changed,
                                            created_server, created_snapshot, created_volume, deleted_storage)
from test_db import db, empty  # noqa: F401 — pytest가 쓰는 fixture

ACCT, REGION = "acc", "ap-southeast-2"
SERVER = ResourceKey(ACCT, REGION, uc.INSTANCE, "i-1")
DISK = ResourceKey(ACCT, REGION, uc.VOLUME, "vol-1")
SNAP = ResourceKey(ACCT, REGION, uc.SNAPSHOT, "snap-1")
AUDIT, READ, CPC = uc.CLOUD_AUDIT, uc.RESOURCE_READ, uc.CPC_RECORD
BOOT = (AttachedVolume("vol-1", True),)
NOW = datetime(2026, 12, 27, 15, tzinfo=timezone.utc)
gp3 = partial(created_volume, volume_type="gp3")


def at(hour, minute=0):
    return datetime(2026, 12, 27, hour, minute, tzinfo=timezone.utc)


def server(when=at(9), source=AUDIT, key=SERVER, **spec):
    return created_server(key, when, source, **{"instance_type": "t3.micro", "public_ip": True, "volumes": BOOT, **spec})


def account(tx, name=ACCT, **columns):
    tx.insert("cloud_accounts", **{"cloud_account_id": name, "institution_id": "org", "provider": "aws", "account_ref": name,
                                   "external_id": f"ext-{name}", "connection_version": 1, "check_result": "passed",
                                   "checked_at": "2026-12-27T00:00:00+00:00", **columns})


@pytest.fixture
def store(db):  # noqa: F811
    with db.transaction() as tx:
        tx.insert("institutions", institution_id="org")
        account(tx)
    return UsageEventStore(db)


def rows(db):  # noqa: F811
    with db.transaction() as tx:
        return tx.all("SELECT * FROM usage_events ORDER BY occurred_at, resource_id")


def total(store, now=NOW):
    events = store.load(ACCT)
    return usage_cost(events, {e.key: Resource(REGION) for e in events}, as_of=now, collected_from={(ACCT, REGION): now}, collected_until={(ACCT, REGION): now})


RUN = [server(), changed(SERVER, uc.STARTED, at(9), AUDIT), changed(SERVER, uc.STOPPED, at(10), AUDIT),
       changed(SERVER, uc.STARTED, at(11), AUDIT), gp3(DISK, at(9), AUDIT, size_gb=8),
       changed(SERVER, uc.DELETED, at(12), AUDIT)]


def test_a_stored_life_costs_what_it_should_after_reading_it_back(store):
    assert store.save(RUN, collected_at=NOW) == 6
    result = total(store)
    assert result.confirmed and result.resources and not any(r.uncosted for r in result.resources)
    assert (str(result.server), str(result.public_ipv4)) == ("0.0264", "0.010")          # 2시간 × (0.0132, 0.005)
    assert round(result.storage, 6) == round(uc.Decimal("0.096") * 8 * 3 / 730, 6)       # 서버와 함께 지워진 디스크는 3시간


def test_a_disk_made_again_right_after_its_server_was_deleted_keeps_its_cost(store):
    """리뷰에서 찾은 경우(#580). 두 출처가 09:00과 09:02로 적은 디스크가 09:03에 서버와 함께 지워지고 09:04에 다시 생겼다."""
    other = replace(SERVER, resource_id="i-2")
    store.save([server(at(8)), gp3(DISK, at(8), AUDIT, size_gb=8), changed(DISK, uc.DELETED, at(8, 50), AUDIT),
                changed(SERVER, uc.DELETED, at(9, 1), AUDIT), server(at(9), key=other), changed(other, uc.DELETED, at(9, 3), AUDIT),
                *(gp3(DISK, at(9, m), s, size_gb=8) for m, s in ((0, READ), (2, AUDIT), (4, CPC)))], collected_at=NOW)
    disk = next(r for r in total(store, at(10)).resources if r.key == DISK)
    assert [i.seconds(at(10)) // 60 for i in disk.intervals] == [50, 1, 1, 56]      # 09:04는 CPC가 다시 본 때라 그 사이 1분도 있었다


def test_a_disk_keeps_its_cost_when_the_disk_before_it_is_hard_to_judge(store):
    """리뷰에서 찾은 경우(#580). 09:20에 지워진 디스크의 판단이 뒤집혀도, 09:31과 09:34로 적힌 새 디스크는 하나이고 크기도 안다."""
    other = replace(SERVER, resource_id="i-2")
    store.save([server(at(9)), gp3(DISK, at(9), AUDIT, size_gb=8), gp3(DISK, at(9, 6), CPC, size_gb=None),
                changed(SERVER, uc.DELETED, at(9, 8), AUDIT), gp3(DISK, at(9, 11), READ, size_gb=8),
                changed(DISK, uc.DELETED, at(9, 20), AUDIT),
                server(at(9, 31), key=other), server(at(9, 31), READ, other, volumes=(AttachedVolume("vol-1", False),)),
                changed(other, uc.DELETED, at(9, 32), AUDIT),       # 두 출처가 달라 함께 지워졌는지 모른다
                gp3(DISK, at(9, 31), READ, size_gb=8), gp3(DISK, at(9, 34), AUDIT, size_gb=None),
                changed(DISK, uc.DELETED, at(9, 55), AUDIT)], collected_at=NOW)
    disk = next(r for r in total(store, at(10)).resources if r.key == DISK)
    assert [(i.start, i.end, i.size_gb) for i in disk.intervals if i.start >= at(9, 30)] == [(at(9, 34), at(9, 55), 8)]


def test_the_order_and_repeats_of_collection_change_nothing(store, db):  # noqa: F811
    store.save(RUN, collected_at=NOW)
    before = rows(db)
    shuffled = RUN * 2
    random.Random(1).shuffle(shuffled)
    assert store.save(shuffled, collected_at=NOW + timedelta(minutes=10)) == 0
    assert rows(db) == before


def test_the_row_is_written_the_way_the_decision_says(store, db):  # noqa: F811
    seoul = timezone(timedelta(hours=9))
    store.save([server(datetime(2026, 12, 27, 18, 0, 0, 120000, tzinfo=seoul)),
                changed(SERVER, uc.STOPPED, at(10), READ)], collected_at=NOW)
    made, stopped = rows(db)
    assert made["occurred_at"] == "2026-12-27T09:00:00.120000Z"
    assert (made["resource_kind"], made["event_type"], made["event_source"]) == ("instance", "created", "cloud_audit")
    assert json.loads(made["details"]) == {"v": 1, "instance_type": "t3.micro", "public_ip": True,
                                           "volumes": [{"id": "vol-1", "deleted_with_server": True}]}
    assert stopped["occurred_at"] == "2026-12-27T10:00:00.000000Z" and stopped["details"] is None


@pytest.mark.parametrize("first", [0, 1])
def test_two_sources_at_the_same_instant_fill_each_others_gaps(store, db, first):  # noqa: F811
    pair = [server(public_ip=None, volumes=None), server(source=READ, instance_type=None)]
    for record in (pair[first], pair[1 - first]):
        store.save([record], collected_at=NOW)
    (row,) = rows(db)
    assert row["event_source"] == AUDIT
    assert json.loads(row["details"])["other_sources"] == [READ]
    assert {(e.source, e.instance_type, e.public_ip, e.volumes) for e in store.load(ACCT)} == {
        (AUDIT, "t3.micro", True, BOOT), (READ, "t3.micro", True, BOOT)}


@pytest.mark.parametrize("name,values", [("instance_type", ("t3.micro", "t3.small")), ("public_ip", (True, False))])
def test_a_value_the_sources_disagree_on_stays_unknown(store, db, name, values):  # noqa: F811
    for value in (*values, values[0], None):
        store.save([server(source=READ, **{name: value})], collected_at=NOW)
    (row,) = rows(db)
    assert json.loads(row["details"])[name] is None and json.loads(row["details"])["disputed"] == [name]
    assert store.load(ACCT)[0].disputed == {name}


@pytest.mark.parametrize("values", [(BOOT, (AttachedVolume("vol-1", False),)), (BOOT, ())])
def test_only_the_disk_the_records_disagree_on_becomes_unknown(store, db, values):  # noqa: F811
    sure = AttachedVolume("vol-0", True)
    for value in (*values, values[0], None):
        store.save([server(source=READ, volumes=None if value is None else [*value, sure])], collected_at=NOW)
    (row,) = rows(db)
    details = json.loads(row["details"])
    assert details["volumes"] == [{"id": "vol-0", "deleted_with_server": True}, {"id": "vol-1", "deleted_with_server": None}]
    assert "disputed" not in details
    assert store.load(ACCT)[0].volumes == (sure, AttachedVolume("vol-1", None))


@pytest.mark.parametrize("second", [at(9), at(9, 1)])
def test_a_disk_the_records_disagree_on_is_not_confirmed(store, second):
    """리뷰에서 찾은 경우(#580): 같은 시각이면 6시간, 1분 다르면 3시간으로 확정됐다."""
    store.save([server(), server(second, READ, volumes=[AttachedVolume("vol-1", False)]), *RUN[1:]], collected_at=NOW)
    result = total(store)
    disk = next(r for r in result.resources if r.key == DISK)
    assert (disk.reasons, result.confirmed) == ((uc.DISK_END_UNKNOWN,), False)
    store.save([changed(DISK, uc.DELETED, at(12, 1), AUDIT)], collected_at=NOW)
    assert total(store).confirmed


def test_reusing_a_disk_name_does_not_change_the_past(store):
    """리뷰에서 찾은 경우(#580): 서버 B가 같은 이름의 디스크를 만들자 10:30 기준의 앞 디스크가 1시간에서 1시간 30분이 됐다."""
    other = replace(SERVER, resource_id="i-2")
    store.save([server(), gp3(DISK, at(9), AUDIT, size_gb=8), changed(SERVER, uc.DELETED, at(10), AUDIT)], collected_at=NOW)

    def disk(now):
        return next(r for r in total(store, now).resources if r.key == DISK)
    before = disk(at(10, 30))
    assert [i.seconds(at(10, 30)) for i in before.intervals] == [3600]
    store.save([server(at(11), key=other), gp3(DISK, at(11), AUDIT, size_gb=8)], collected_at=NOW)
    assert disk(at(10, 30)) == before
    assert [i.seconds(at(12)) for i in disk(at(12)).intervals] == [3600, 3600] and not disk(at(12)).reasons


def test_a_disk_that_outlives_its_server_keeps_costing(store):
    store.save([server(volumes=[AttachedVolume("vol-1", False)]), *RUN[1:]], collected_at=NOW)
    disk = next(r for r in total(store).resources if r.key == DISK)
    assert [i.seconds(NOW) for i in disk.intervals] == [6 * 3600]


def test_a_resized_disk_is_not_costed_at_its_old_size(store):
    store.save([gp3(DISK, at(9), READ, size_gb=8)], collected_at=at(10))
    store.save([gp3(DISK, at(9), READ, size_gb=20)], collected_at=at(11))
    (disk,) = total(store).resources
    assert (disk.storage, disk.uncosted) == (0, ("bad_size",))


def test_a_restart_seen_by_the_second_source_is_not_swallowed(store):
    """10:00 시작을 두 출처가 함께 봤으면, 10:02의 시작은 새 시작이고 그 사이의 중지 기록이 빠진 것이다."""
    records = [server(), changed(SERVER, uc.STARTED, at(10), AUDIT), changed(SERVER, uc.STARTED, at(10), READ),
               changed(SERVER, uc.STARTED, at(10, 2), READ)]
    store.save(records, collected_at=NOW)
    (result,) = (r for r in total(store).resources if r.key == SERVER)
    assert uc.STOP_MISSING in result.reasons


def test_storing_never_changes_what_the_calculator_says(store, db):  # noqa: F811
    """무작위 기록: 저장했다 읽은 계산과 바로 한 계산이 같다."""
    rnd = random.Random(20261227)
    for n in range(120):
        key, disk = replace(SERVER, resource_id=f"i-{n}"), replace(DISK, resource_id=f"vol-{n}")
        records = [gp3(disk, at(9, m), AUDIT, size_gb=8) for m in rnd.sample(range(60), rnd.randint(0, 3))]
        listed = [None, (), *([AttachedVolume(disk.resource_id, together)] for together in (True, True, False))]
        for minute in rnd.sample(range(0, 60, 2), rnd.randint(1, 7)):
            kind = rnd.choice([uc.CREATED, uc.STARTED, uc.STOPPED, uc.DELETED])
            for source in rnd.sample([AUDIT, READ, CPC], rnd.randint(1, 3)):
                records.append(changed(key, kind, at(9, minute), source) if kind != uc.CREATED else server(
                    at(9, minute), source, key, instance_type=rnd.choice(["t3.micro", None, "t3.small"]),
                    volumes=rnd.choice(listed),
                    public_ip=rnd.choice([True, None, False])))
        rnd.shuffle(records)
        store.save(records, collected_at=NOW)
        loaded = [e for e in store.load(ACCT) if e.key in (key, disk)]

        def cost(events):
            facts = {key: Resource(REGION, instance_type="t3.micro", public_ip=False), disk: Resource(REGION)}
            return usage_cost(events, facts, as_of=NOW, collected_from={(ACCT, REGION): NOW}, collected_until={(ACCT, REGION): NOW})
        assert cost(loaded) == cost([r.event for r in records]), records


@pytest.mark.parametrize("columns", [{"check_result": None}, {"check_result": "failed"}, {"checked_at": None}, {"account_ref": None},
                                     {"disconnected_at": "2026-12-27T01:00:00+00:00"}])
def test_an_account_that_is_not_connected_stores_nothing(store, db, columns):  # noqa: F811
    with db.transaction() as tx:
        account(tx, "bad", **columns)
    with pytest.raises(AccountNotConnected):
        store.save([RUN[0], changed(replace(SERVER, account="bad"), uc.STARTED, at(9), AUDIT)], collected_at=NOW)
    with pytest.raises(AccountNotConnected):
        store.save([changed(replace(SERVER, account="nobody"), uc.STARTED, at(9), AUDIT)], collected_at=NOW)
    assert rows(db) == []


def test_records_stay_readable_after_the_account_is_disconnected(store, db):  # noqa: F811
    store.save(RUN, collected_at=NOW)
    with db.transaction() as tx:
        tx.execute("UPDATE cloud_accounts SET disconnected_at = ?", ("2026-12-27T14:00:00+00:00",))
    assert total(store).confirmed


def test_only_the_asked_account_is_read(store, db):  # noqa: F811
    with db.transaction() as tx:
        account(tx, "other")
    store.save([RUN[0], server(key=replace(SERVER, account="other"))], collected_at=NOW)
    assert {e.key.account for e in store.load("other")} == {"other"}


GOOD = {"v": 1, "instance_type": "t3.micro", "public_ip": None, "volumes": None}


def test_a_disk_row_carries_its_type_and_a_snapshot_row_does_not(store, db):  # noqa: F811
    store.save([gp3(DISK, at(9), AUDIT, size_gb=8), created_snapshot(SNAP, at(10), AUDIT, size_gb=8)], collected_at=NOW)
    assert [json.loads(r["details"]) for r in rows(db)] == [{"v": 1, "size_gb": 8, "volume_type": "gp3"}, {"v": 1, "size_gb": 8}]
    assert [(e.size_gb, e.volume_type) for e in store.load(ACCT)] == [(8, "gp3"), (8, None)]


@pytest.mark.parametrize("key,details", [(DISK, {"v": 1, "size_gb": 8}), (DISK, {"v": 1, "size_gb": 8, "volume_type": ""}),
                                         (SNAP, {"v": 1, "size_gb": 8, "volume_type": "gp3"})])
def test_a_storage_row_without_its_promised_names_is_not_read(store, db, key, details):  # noqa: F811
    store.save([gp3(key, at(9), AUDIT, size_gb=8) if key == DISK else created_snapshot(key, at(9), AUDIT, size_gb=8)], collected_at=NOW)
    with db.transaction() as tx:
        tx.execute("UPDATE usage_events SET details = ?", (json.dumps(details),))
    with pytest.raises(UnreadableRecord):
        store.load(ACCT)


@pytest.mark.parametrize("details", [
    None, "", "[]", "{", {**GOOD, "v": 2}, {k: v for k, v in GOOD.items() if k != "v"},
    *({k: v for k, v in GOOD.items() if k != name} for name in ("instance_type", "public_ip", "volumes")),
    {**GOOD, "public_ip": 1}, {**GOOD, "instance_type": ""}, {**GOOD, "size_gb": 8}, {**GOOD, "volumes": [{"id": "vol-1"}]},
    *({**GOOD, "volumes": v} for v in ("", {}, 0, False, "vol-1", [{"id": "vol-1", "deleted_with_server": 1}])), {**GOOD, "disputed": ["volumes"]},
    {**GOOD, "disputed": ["instance_type"]}, {**GOOD, "disputed": ["size_gb"]}, {**GOOD, "other_sources": ["cloud_audit"]},
    {**GOOD, "other_sources": ["guess"]}, {**GOOD, "disputed": 1}])
def test_a_row_that_is_not_as_promised_stops_the_calculation(store, db, details):  # noqa: F811
    store.save([server()], collected_at=NOW)
    with db.transaction() as tx:
        tx.execute("UPDATE usage_events SET details = ?", (json.dumps(details) if isinstance(details, dict) else details,))
    with pytest.raises(UnreadableRecord) as caught:
        store.load(ACCT)
    assert "i-1" not in str(caught.value) and caught.value.__cause__ is None


def test_leaving_out_a_specification_is_refused():
    with pytest.raises(TypeError):
        created_server(SERVER, at(9), AUDIT, instance_type="t3.micro", public_ip=True)
    with pytest.raises(TypeError):
        gp3(DISK, at(9), AUDIT)
    with pytest.raises(TypeError):
        created_volume(DISK, at(9), AUDIT, size_gb=8)


@pytest.mark.parametrize("make", [
    lambda: server(public_ip=1), lambda: server(instance_type=""), lambda: server(instance_type=3), lambda: server(key=DISK),
    lambda: server(volumes=(*BOOT, AttachedVolume("vol-1", False))), lambda: server(volumes=[AttachedVolume("vol-1", None)]),
    lambda: server(volumes=[AttachedVolume("", True)]), lambda: server(when=datetime(2026, 12, 27, 9)),
    lambda: gp3(DISK, at(9), AUDIT, size_gb=0), lambda: gp3(DISK, at(9), AUDIT, size_gb=True),
    lambda: gp3(DISK, at(9), AUDIT, size_gb=8.0), lambda: gp3(SERVER, at(9), AUDIT, size_gb=8),
    lambda: created_volume(SNAP, at(9), AUDIT, size_gb=8, volume_type=None),
    lambda: gp3(SNAP, at(9), AUDIT, size_gb=8), lambda: created_snapshot(DISK, at(9), AUDIT, size_gb=8),
    lambda: created_volume(DISK, at(9), AUDIT, size_gb=8, volume_type=" gp3"), lambda: created_volume(DISK, at(9), AUDIT, size_gb=8, volume_type=3),
    lambda: changed(SERVER, uc.CREATED, at(9), AUDIT), lambda: changed(SNAP, uc.STOPPED, at(9), AUDIT),
    lambda: changed(SERVER, uc.STARTED, at(9), "guess"), lambda: changed(replace(SERVER, resource_id=" i-1"), uc.STARTED, at(9), AUDIT),
    lambda: changed(replace(SERVER, location=""), uc.STARTED, at(9), AUDIT)])
def test_a_record_that_makes_no_sense_is_refused(make):
    with pytest.raises(ValueError):
        make()


def test_a_hand_made_record_is_checked_too(store, db):  # noqa: F811
    for spec in ({"instance_type": "t3.micro"}, {"volume_type": "gp3"}, {"volumes": ()}):
        with pytest.raises(ValueError):
            store.save([RUN[0], Record(replace(RUN[1].event, **spec))], collected_at=NOW)
    with pytest.raises(ValueError):
        store.save(RUN, collected_at=datetime(2026, 12, 27))
    assert rows(db) == []


def test_two_collectors_at_once_leave_one_row_with_both_halves(store, db):  # noqa: F811
    halves = [server(public_ip=None, volumes=None), server(source=READ, instance_type=None)]
    barrier, errors = threading.Barrier(2), []

    def run(record):
        try:
            barrier.wait()
            store.save([record], collected_at=NOW)
        except Exception as error:  # noqa: BLE001
            errors.append(error)
    threads = [threading.Thread(target=run, args=(h,)) for h in halves]
    [t.start() for t in threads]
    [t.join() for t in threads]
    (row,) = rows(db)
    assert errors == []
    assert {k: v for k, v in json.loads(row["details"]).items() if k != "volumes"} == {
        "v": 1, "instance_type": "t3.micro", "public_ip": True, "other_sources": [READ]}


def test_the_time_a_deleted_disk_leaves_the_bin_is_kept(store, db):  # noqa: F811
    store.save([gp3(DISK, at(9), READ, size_gb=8), changed(DISK, uc.DELETED, at(10), AUDIT)], collected_at=NOW)
    assert total(store).resources[0].bin_unknown and rows(db)[1]["details"] is None
    store.save([deleted_storage(DISK, at(10), READ, kept_until=at(14))], collected_at=NOW)
    assert json.loads(rows(db)[1]["details"]) == {"v": 1, "kept_until": "2026-12-27T14:00:00.000000Z", "other_sources": [READ]}
    (disk,) = total(store).resources
    assert not disk.bin_unknown and [(i.seconds(NOW), i.in_bin) for i in disk.intervals] == [(3600, False), (4 * 3600, True)]
    assert disk.recycle_bin * 5 == disk.storage * 4


@pytest.mark.parametrize("make", [
    lambda: deleted_storage(DISK, at(10), READ, kept_until=at(9)), lambda: deleted_storage(SERVER, at(10), READ, kept_until=at(11)),
    lambda: deleted_storage(DISK, at(10), READ, kept_until=datetime(2026, 12, 28))])
def test_a_bin_time_that_makes_no_sense_is_refused(make):
    with pytest.raises(ValueError):
        make()
