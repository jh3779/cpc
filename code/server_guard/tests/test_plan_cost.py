"""계획별 누적 예상 비용(`plan_cost`)과 그 경로. 기록은 모두 가상이고 클라우드를 부르지 않는다."""
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal as D

import pytest
from fastapi.testclient import TestClient

from server_guard import api, plan_cost_api
from server_guard import plan_cost as pc
from server_guard import usage_cost as uc
from server_guard.plan_cost import PlanCosts
from server_guard.resource_registry import register_resource
from server_guard.usage_cost import ResourceKey
from server_guard.usage_event_store import (AttachedVolume, UsageEventStore, changed, created_server, created_snapshot, created_volume, deleted_storage)
from test_db import db, empty  # noqa: F401 — pytest가 쓰는 fixture
from test_usage_event_store import account
from test_web_auth import A, B, browser, design, login, site  # noqa: F401 — fixture

ACCT, REGION = "acc", "ap-southeast-2"
SERVER, DISK, SNAP = (ResourceKey(ACCT, REGION, k, i) for k, i in ((uc.INSTANCE, "i-1"), (uc.VOLUME, "vol-1"), (uc.SNAPSHOT, "snap-1")))
AUDIT, READ = uc.CLOUD_AUDIT, uc.RESOURCE_READ


def at(hour, minute=0):
    return datetime(2026, 12, 27, hour, minute, tzinfo=timezone.utc)


NOW = at(15)


class World:
    def __init__(self, db):  # noqa: F811
        self.db, self.store, self.until = db, UsageEventStore(db), {(ACCT, REGION): NOW - timedelta(minutes=20)}
        self.began = NOW - timedelta(days=90)
        with db.transaction() as tx:
            tx.insert("institutions", institution_id="org")
            account(tx)
            for plan in ("p1", "p2"):
                tx.insert("plan_owners", plan_id=plan, is_migrated=0)

    def own(self, key, plan="p1"):
        register_resource(self.db, cloud_account_id=key.account, location=key.location, resource_type=key.kind, resource_id=key.resource_id,
                          now=NOW, plan_id=plan)

    def save(self, *records):
        self.store.save(records, collected_at=NOW)

    def life(self, key=SERVER, disk="vol-1"):
        """9시~10시 가동, 11시~12시 가동 뒤 삭제. 디스크는 함께 지워지고 휴지통에 14시까지 있었다."""
        volume = replace(key, kind=uc.VOLUME, resource_id=disk)
        self.save(created_server(key, at(9), AUDIT, instance_type="t3.micro", public_ip=True, volumes=[AttachedVolume(disk, True)]),
                  *(changed(key, what, when, AUDIT) for what, when in ((uc.STARTED, at(9)), (uc.STOPPED, at(10)), (uc.STARTED, at(11)), (uc.DELETED, at(12)))),
                  created_volume(volume, at(9), READ, size_gb=8, volume_type="gp3"), deleted_storage(volume, at(12), READ, kept_until=at(14)))

    def cost(self, plan="p1"):
        return self.source().of(plan)

    def source(self):
        return PlanCosts(self.db, lambda account, region: self.began, lambda account, region: self.until.get((account, region)), now=lambda: NOW)


@pytest.fixture
def world(db):  # noqa: F811
    return World(db)


def test_a_plan_costs_its_server_and_the_disk_that_came_with_it(world):
    world.own(SERVER)
    world.life()
    found = world.cost()
    disk = D("0.096") * 8 / 730
    assert (found.server, found.public_ipv4, found.unconfirmed, found.resources) == (D("0.0264"), D("0.010"), {}, 2)
    assert (round(found.storage, 9), round(found.recycle_bin, 9)) == (round(disk * 5, 9), round(disk * 2, 9))
    assert found.total == found.server + found.public_ipv4 + found.storage
    assert (found.calculated_at, found.collected_until) == (NOW, at(14, 40))


def test_another_plans_resources_are_not_in_the_amount(world):
    other = replace(SERVER, resource_id="i-2")
    world.own(SERVER)
    world.own(other, "p2")
    world.life()
    before = world.cost()
    world.life(other, "vol-2")
    assert world.cost() == before and world.cost("p2").total == before.total


def test_a_disk_registered_to_another_plan_is_counted_only_there(world):
    """다른 계획의 디스크를 막 만든 서버에 붙이면, 수집기는 서버와 함께 생긴 디스크로 적을 수 있다."""
    world.own(SERVER)
    world.own(DISK, "p2")
    world.life()
    mine, other = world.cost(), world.cost("p2")
    assert (mine.storage, mine.resources, other.server, other.resources, other.unconfirmed) == (0, 1, 0, 1, {})
    assert round(other.storage, 9) == round(D("0.096") * 8 / 730 * 5, 9)


@pytest.mark.parametrize("plan", [None, "p1"])
def test_a_disk_registered_without_a_plan_stays_with_its_server(world, plan):
    world.own(SERVER)
    world.own(DISK, plan)
    world.own(replace(DISK, resource_id="vol-2"), "p2")
    world.life()
    assert (world.cost().resources, world.cost().storage > 0) == (2, True)


def test_a_disk_registered_alone_still_ends_with_its_server(world):
    world.own(DISK)
    world.life()
    found = world.cost()
    assert (found.server, found.resources, found.unconfirmed) == (0, 1, {}) and found.storage > 0


def test_a_disk_with_no_deletion_record_of_its_own_ends_with_its_server(world):
    world.own(DISK)
    world.save(created_server(SERVER, at(9), AUDIT, instance_type="t3.micro", public_ip=True, volumes=[AttachedVolume("vol-1", True)]),
               changed(SERVER, uc.STARTED, at(9), AUDIT), changed(SERVER, uc.DELETED, at(12), AUDIT), created_volume(DISK, at(9), READ, size_gb=8, volume_type="gp3"))
    found = world.cost()
    assert round(found.storage, 9) == round(D("0.096") * 8 * 3 / 730, 9) and found.unconfirmed == {pc.BIN_UNKNOWN: 1}


def test_another_plans_unknowns_are_not_counted_here(world):
    world.own(SERVER)
    world.life()
    world.save(created_server(replace(SERVER, resource_id="i-2"), at(9), AUDIT, instance_type="t3.micro", public_ip=True, volumes=None),
               changed(replace(SERVER, resource_id="i-3"), uc.STARTED, at(9), READ))
    assert world.cost().unconfirmed == {}


def test_a_plan_with_no_resources_is_not_a_confirmed_zero(world):
    assert (world.cost().total, world.cost().unconfirmed, world.cost().collected_until) == (0, {pc.NO_RESOURCES: 1}, None)


def test_a_resource_without_records_is_unconfirmed(world):
    world.own(SERVER)
    assert pc.NO_EVENTS in world.cost().unconfirmed


@pytest.mark.parametrize("kind,counted", [("db_instance", True), ("log_group", True), ("function", True), ("db_snapshot", True),
                                          ("role", False), ("security_group", False), ("instance_profile", False)])
def test_paid_kinds_we_do_not_measure_are_said_so(world, kind, counted):
    world.own(SERVER)
    world.life()
    with world.db.transaction() as tx:
        tx.insert("resources", cloud_account_id=ACCT, location=REGION, resource_type=kind, resource_id="x", plan_id="p1", response_gen=0)
    assert world.cost().unconfirmed == ({pc.NOT_MEASURED: 1} if counted else {})


@pytest.mark.parametrize("until,reason", [(None, uc.NOT_COLLECTED), (NOW - timedelta(minutes=30), None), (NOW - timedelta(minutes=31), uc.RECORDS_STALE)])
def test_records_that_were_not_read_in_time_are_unconfirmed(world, until, reason):
    world.own(SERVER)
    world.save(created_server(SERVER, at(9), AUDIT, instance_type="t3.micro", public_ip=True, volumes=[]), changed(SERVER, uc.STARTED, at(9), AUDIT))
    world.until[ACCT, REGION] = until
    found = world.cost()
    assert found.collected_until == until and found.unconfirmed == ({reason: 1} if reason else {}) and found.server > 0


def test_one_unread_place_leaves_the_read_time_unknown(world):
    elsewhere = replace(SERVER, location="us-east-1")
    world.own(SERVER)
    world.own(elsewhere)
    world.life()
    assert world.cost().collected_until is None and world.cost().unconfirmed[uc.NOT_COLLECTED] == 1


def test_a_server_whose_making_was_never_seen_is_unconfirmed(world):
    world.own(SERVER)
    world.save(changed(SERVER, uc.STARTED, at(9), READ))
    assert world.cost().unconfirmed[uc.CREATE_MISSING] == 1


def test_a_server_whose_disks_were_never_seen_is_unconfirmed(world):
    world.own(SERVER)
    world.save(created_server(SERVER, at(9), AUDIT, instance_type="t3.micro", public_ip=True, volumes=None), changed(SERVER, uc.STARTED, at(9), AUDIT))
    assert world.cost().unconfirmed == {pc.DISKS_UNKNOWN: 1}


def test_a_deleted_server_whose_disks_were_never_seen_is_counted_once(world):
    world.own(SERVER)
    world.save(created_server(SERVER, at(9), AUDIT, instance_type="t3.micro", public_ip=True, volumes=None), changed(SERVER, uc.STARTED, at(9), AUDIT),
               changed(SERVER, uc.DELETED, at(12), AUDIT))
    assert world.cost().unconfirmed == {pc.DISKS_UNKNOWN: 1}


def test_a_disk_that_may_have_outlived_its_server_still_belongs_to_the_plan(world):
    """「서버와 함께 삭제」가 기록끼리 달랐던 디스크. 디스크 자체의 삭제 기록이 올 때까지 이어서 세고 미확정으로 둔다."""
    world.own(SERVER)
    world.save(*(created_server(SERVER, at(9), AUDIT, instance_type="t3.micro", public_ip=True, volumes=[AttachedVolume("vol-1", gone)]) for gone in (True, False)),
               changed(SERVER, uc.STARTED, at(9), AUDIT), changed(SERVER, uc.DELETED, at(12), AUDIT), created_volume(DISK, at(9), READ, size_gb=8, volume_type="gp3"))
    found, hourly = world.cost(), D("0.096") * 8 / 730
    assert (round(found.storage, 9), found.unconfirmed, found.resources) == (round(hourly * 6, 9), {pc.DISK_END_UNKNOWN: 1}, 2)
    world.save(deleted_storage(DISK, at(13), AUDIT, kept_until=at(13)))
    assert (round(world.cost().storage, 9), world.cost().unconfirmed) == (round(hourly * 4, 9), {})


def test_a_deleted_disk_that_may_be_in_the_bin_is_unconfirmed(world):
    world.own(DISK)
    world.save(created_volume(DISK, at(9), READ, size_gb=8, volume_type="gp3"), changed(DISK, uc.DELETED, at(10), AUDIT))
    assert world.cost().unconfirmed == {pc.BIN_UNKNOWN: 1}


def test_each_reason_counts_resources_not_intervals(world):
    world.own(SNAP)
    world.own(replace(SNAP, resource_id="snap-2"))
    world.save(*(created_snapshot(k, at(9), READ, size_gb=None) for k in (SNAP, replace(SNAP, resource_id="snap-2"))))
    assert world.cost().unconfirmed == {"bad_size": 2}


def test_a_backup_is_a_confirmed_upper_estimate_told_apart_from_the_disks(world):
    """디스크 8GB와 그 스냅샷 둘. 스냅샷도 하나마다 디스크 전체 크기로 센다."""
    second = replace(SNAP, resource_id="snap-2")
    for key in (DISK, SNAP, second):
        world.own(key)
    world.save(created_volume(DISK, at(9), READ, size_gb=8, volume_type="gp3"), created_snapshot(SNAP, at(10), READ, size_gb=8),
               created_snapshot(second, at(13), READ, size_gb=8))
    found, disk, snapshot = world.cost(), D("0.096") * 8 / 730 * 6, D("0.055") * 8 / 730 * 7
    assert (round(found.snapshot, 9), round(found.storage, 9)) == (round(snapshot, 9), round(disk + snapshot, 9))
    assert (found.total, found.unconfirmed) == (found.storage, {})


@pytest.mark.parametrize("volume_type, reason", [("gp2", "no_price"), (None, "disk_type_unknown")])
def test_a_disk_of_another_or_unknown_type_is_left_out_and_said_so(world, volume_type, reason):
    world.own(DISK)
    world.save(created_volume(DISK, at(9), READ, size_gb=8, volume_type=volume_type))
    assert (world.cost().storage, world.cost().unconfirmed) == (0, {reason: 1})


def test_every_reason_has_words_for_the_screen():
    calculator = {uc.NOT_COLLECTED, uc.RECORDS_STALE, uc.NO_EVENTS, uc.START_MISSING, uc.CREATE_MISSING, uc.STOP_MISSING, uc.DELETE_MISSING,
                  uc.WEAK_SOURCE, uc.ORDER_UNKNOWN, uc.DISKS_UNKNOWN, uc.DISK_END_UNKNOWN, "price_table_unreadable", "region_mismatch",
                  "no_price", "public_ip_unknown", "bad_size", "disk_type_unknown"}
    ours = {pc.NO_RESOURCES, pc.NOT_MEASURED, pc.BIN_UNKNOWN, pc.UNVERIFIED_PRICE}
    assert pc.REASONS.keys() == calculator | ours


def test_only_the_owner_of_a_plan_sees_its_cost(world, site, monkeypatch):  # noqa: F811
    gh, _ = site
    a, b, stranger = browser(), browser(), browser()
    login(a, gh, A)
    login(b, gh, B)
    plan = design(a)["plan_id"]
    path = f"/api/ops/{plan}/cost"
    assert stranger.get(path).status_code == 401
    assert a.get(path).status_code == 409                          # 아직 연결하지 않은 서버
    with world.db.transaction() as tx:
        tx.insert("plan_owners", plan_id=plan, is_migrated=0)
    world.own(SERVER, plan)
    world.life()
    monkeypatch.setattr(api, "PLAN_COSTS", world.source())
    assert a.get(path).json()["total_usd"] == "0.041660"
    assert b.get(path).status_code == a.get("/api/ops/nobody/cost").status_code == 404


def test_the_answer_says_what_the_amount_is(world, monkeypatch):
    world.own(DISK)
    world.save(created_volume(DISK, at(9), READ, size_gb=8, volume_type="gp2"))
    monkeypatch.setattr(api, "PLAN_COSTS", world.source())
    body = TestClient(api.app, base_url="http://127.0.0.1").get("/api/ops/p1/cost").json()
    assert body == {
        "plan_id": "p1", "calculated_at": "2026-12-27T15:00:00+00:00", "collected_until": "2026-12-27T14:40:00+00:00", "confirmed": False,
        "total_usd": "0.000000", "server_usd": "0.000000", "public_ipv4_usd": "0.000000", "storage_usd": "0.000000", "recycle_bin_usd": "0.000000",
        "snapshot_usd": "0.000000", "resources": 1, "unconfirmed": [{"reason": "no_price", "resources": 1, "message": pc.REASONS["no_price"]}], "note": plan_cost_api.NOTE}


def test_the_amount_and_the_note_of_snapshots_do_not_take_in_the_disks(world, monkeypatch):
    world.own(DISK)
    world.save(created_volume(DISK, at(9), READ, size_gb=8, volume_type="gp3"))
    monkeypatch.setattr(api, "PLAN_COSTS", world.source())
    client = TestClient(api.app, base_url="http://127.0.0.1")
    body = client.get("/api/ops/p1/cost").json()
    assert (body["snapshot_usd"], body["storage_usd"], body["note"]) == ("0.000000", "0.006312", plan_cost_api.NOTE)
    world.own(SNAP)
    world.save(created_snapshot(SNAP, at(9), READ, size_gb=8))
    body = client.get("/api/ops/p1/cost").json()
    assert (body["snapshot_usd"], body["storage_usd"]) == ("0.003616", "0.009929")


def test_a_snapshot_amount_is_said_to_be_the_most_it_can_be(world, monkeypatch):
    world.own(SNAP)
    world.save(created_snapshot(SNAP, at(9), READ, size_gb=8))
    monkeypatch.setattr(api, "PLAN_COSTS", world.source())
    body = TestClient(api.app, base_url="http://127.0.0.1").get("/api/ops/p1/cost").json()
    assert (body["snapshot_usd"], body["storage_usd"], body["confirmed"]) == ("0.003616", "0.003616", True)
    assert body["note"] == "사용 기록에 공개 단가를 곱한 예상 비용이에요. 실제 청구 금액과 다를 수 있어요. 계획에 연결되지 않은 자원의 비용은 들어 있지 않아요. 스냅샷은 원본 디스크 전체 크기로 계산한 최대 추정이에요."


def test_a_time_before_the_first_read_is_not_collected(world):
    world.own(SERVER)
    world.life()
    world.began = NOW + timedelta(minutes=1)
    assert world.cost().unconfirmed[uc.NOT_COLLECTED] == 2
    world.began = None
    assert world.cost().unconfirmed[uc.NOT_COLLECTED] == 2


def test_a_failure_to_read_is_not_an_amount(world, monkeypatch, caplog):
    world.own(SERVER)
    world.life()
    with world.db.transaction() as tx:
        tx.execute("UPDATE usage_events SET details = ? WHERE event_type = 'created'", ("{",))
    monkeypatch.setattr(api, "PLAN_COSTS", world.source())
    answer = TestClient(api.app, base_url="http://127.0.0.1").get("/api/ops/p1/cost")
    assert answer.status_code == 503 and "i-1" not in answer.text and "i-1" not in caplog.text
