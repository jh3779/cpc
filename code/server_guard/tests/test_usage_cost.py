"""사용 구간 복원과 누적 비용. 기록은 모두 가상이고, 기대 금액은 단가표의 시드니 단가로 손으로 계산했다."""

import itertools
import random
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal as D

import pytest

from server_guard import usage_cost as uc
from server_guard.cost_compare import usage_report
from server_guard.usage_cost import AttachedVolume, Resource, ResourceKey, UsageEvent, rebuild, usage_cost

SYDNEY = "ap-southeast-2"
SCOPE = ("acct", SYDNEY)
SERVER = ResourceKey(*SCOPE, uc.INSTANCE, "i-1")
RESTORED = ResourceKey(*SCOPE, uc.INSTANCE, "i-2")
DISK = ResourceKey(*SCOPE, uc.VOLUME, "vol-1")
SNAP = ResourceKey(*SCOPE, uc.SNAPSHOT, "snap-1")
MICRO = Resource(SYDNEY, instance_type="t3.micro", public_ip=False)
DISK_8 = Resource(SYDNEY, size_gb=8, volume_type="gp3")


def at(hour, minute=0, second=0):
    return datetime(2026, 12, 27, hour, minute, second, tzinfo=timezone.utc)


def ev(kind, when, key=SERVER, source=uc.CLOUD_AUDIT):
    return UsageEvent(key, kind, when, source, volumes=() if (key.kind, kind) == (uc.INSTANCE, uc.CREATED) else None)


def with_disk(when, together=True, key=SERVER, source=uc.CLOUD_AUDIT):
    """디스크 `vol-1`과 함께 만든 서버. `together`: 서버를 지우면 그 디스크도 지워지는가."""
    return UsageEvent(key, uc.CREATED, when, source, volumes=(AttachedVolume("vol-1", together),))


LONG_AGO = datetime(2026, 1, 1, tzinfo=timezone.utc)


def cost(events, resources, now, until="now", began=LONG_AGO, **kw):
    return usage_cost(events, resources, as_of=now, collected_from={SCOPE: began}, collected_until={SCOPE: now if until == "now" else until}, **kw)


def spans(line):
    return [(i.start.hour, i.end.hour if i.end else None) for i in line.intervals]


RUN = [ev("created", at(9)), ev("started", at(9)), ev("stopped", at(10)), ev("started", at(11)), ev("deleted", at(12))]
HOLD = [ev("created", at(9), DISK), ev("deleted", at(12), DISK)]


def test_a_server_runs_two_hours_and_its_disk_is_held_for_three():
    result = cost(RUN + HOLD, {SERVER: MICRO, DISK: DISK_8}, at(15))
    disk, server = (next(r for r in result.resources if r.key == k) for k in (DISK, SERVER))
    assert [i.seconds(at(15)) for i in server.intervals] == [3600, 3600]
    assert [i.seconds(at(15)) for i in disk.intervals] == [10800]
    assert (result.server, result.public_ipv4) == (D("0.0264"), D("0"))        # 0.0132 × 2
    assert result.storage.quantize(D("0.000001")) == D("0.003156")             # 0.096 × 8 × 3 / 730
    assert result.subtotal == sum(r.total for r in result.resources)
    assert result.confirmed


def test_input_order_and_duplicates_do_not_change_the_result():
    expected = cost(RUN, {SERVER: MICRO}, at(15))
    for order in itertools.permutations(RUN):
        assert cost(list(order) + [order[0], order[3]], {SERVER: MICRO}, at(15)) == expected


def test_a_public_address_costs_only_while_the_server_runs():
    result = cost(RUN, {SERVER: Resource(SYDNEY, instance_type="t3.micro", public_ip=True)}, at(15))
    assert (result.server, result.public_ipv4, result.confirmed) == (D("0.0264"), D("0.01"), True)      # 0.005 × 2


def test_while_stopped_the_server_amount_stays_and_storage_keeps_growing():
    events = RUN[:3] + HOLD[:1]
    first, second = (cost(events, {SERVER: MICRO, DISK: DISK_8}, now) for now in (at(10, 30), at(10, 31)))
    assert first.server == second.server == D("0.0132")
    assert second.storage > first.storage
    assert first.confirmed and second.confirmed


def test_after_everything_is_deleted_the_amount_stays_the_same():
    facts = {SERVER: MICRO, DISK: DISK_8}
    assert cost(RUN + HOLD, facts, at(12)).subtotal == cost(RUN + HOLD, facts, at(20)).subtotal


def test_a_restored_server_and_a_snapshot_have_their_own_intervals():
    events = [ev("created", at(9)), ev("started", at(9)), ev("deleted", at(10)),
              ev("created", at(11), RESTORED), ev("started", at(11), RESTORED), ev("deleted", at(12), RESTORED),
              ev("created", at(10), SNAP), ev("deleted", at(13), SNAP)] + HOLD
    result = cost(events, {SERVER: MICRO, RESTORED: MICRO, DISK: DISK_8, SNAP: DISK_8}, at(15))
    seconds = {r.key: sum(i.seconds(at(15)) for i in r.intervals) for r in result.resources}
    assert seconds == {SERVER: 3600, RESTORED: 3600, DISK: 10800, SNAP: 10800}
    assert result.server == D("0.0264")


@pytest.mark.parametrize("region,monthly", [(SYDNEY, "0.055"), ("ap-northeast-2", "0.05")])
def test_a_snapshot_costs_the_whole_size_of_its_disk_until_it_is_deleted(region, monthly):
    snap = replace(SNAP, location=region)
    events = [ev("created", at(10), snap), replace(ev("deleted", at(12), snap), kept_until=at(13))]
    result = usage_cost(events, {snap: Resource(region, size_gb=730)}, as_of=at(15), collected_from={("acct", region): LONG_AGO}, collected_until={("acct", region): at(15)})
    assert (result.storage, result.resources[0].recycle_bin, result.confirmed) == (D(monthly) * 3, D(monthly), True)


def test_a_snapshot_without_a_price_is_left_out_of_the_amount_and_never_confirmed():
    snap = replace(SNAP, location="global")
    result = usage_cost([ev("created", at(10), snap)], {snap: Resource("asia-northeast3", size_gb=8)}, as_of=at(12), collected_from={("acct", "global"): LONG_AGO}, collected_until={("acct", "global"): at(12)})
    assert (result.subtotal, result.confirmed, result.resources[0].uncosted) == (D("0"), False, ("no_price",))


def test_a_short_run_is_charged_for_at_least_one_minute():
    events = [ev("created", at(9)), ev("started", at(9)), ev("stopped", at(9, 0, 10))]
    assert cost(events, {SERVER: MICRO}, at(10)).server == D("0.0132") * 60 / 3600


def test_a_created_server_that_was_never_seen_running_costs_nothing_and_is_not_confirmed():
    result = cost([ev("created", at(9))], {SERVER: MICRO}, at(12))
    assert (result.subtotal, result.resources[0].reasons) == (D("0"), (uc.START_MISSING,))


@pytest.mark.parametrize("events,expected,reason", [
    ([ev("stopped", at(10))], [], uc.START_MISSING),
    ([ev("created", at(9)), ev("stopped", at(10))], [], uc.START_MISSING),
    ([ev("started", at(9)), ev("started", at(11)), ev("stopped", at(12))], [(9, 11), (11, 12)], uc.STOP_MISSING),
    ([ev("started", at(9)), ev("deleted", at(10)), ev("started", at(11)), ev("stopped", at(12))],
     [(9, 10), (11, 12)], uc.CREATE_MISSING),
])
def test_a_gap_in_the_records_is_reported_as_not_confirmed(events, expected, reason):
    line = rebuild(uc.INSTANCE, events, as_of=at(15))
    assert spans(line) == expected
    assert reason in cost(events, {SERVER: MICRO}, at(15)).resources[0].reasons


def test_a_stop_seen_first_does_not_make_the_next_start_look_like_a_deleted_server():
    line = rebuild(uc.INSTANCE, [ev("stopped", at(9)), ev("started", at(10)), ev("stopped", at(11))], as_of=at(12))
    assert (spans(line), line.missing, line.intervals[0].confirmed) == ([(10, 11)], (uc.START_MISSING,), True)


def test_a_same_named_resource_created_again_ends_the_earlier_one_there():
    line = rebuild(uc.VOLUME, [ev("created", at(9), DISK), ev("created", at(11), DISK), ev("deleted", at(12), DISK)], as_of=at(15))
    assert spans(line) == [(9, 11), (11, 12)]
    assert [i.confirmed for i in line.intervals] == [False, True]
    assert line.missing == (uc.DELETE_MISSING,)


def test_a_resource_deleted_and_created_again_at_the_same_second_is_two_resources():
    events = [ev("created", at(9), DISK), ev("deleted", at(10), DISK), ev("created", at(10), DISK)]
    for order in itertools.permutations(events):
        line = rebuild(uc.VOLUME, order, as_of=at(12))
        assert (spans(line), line.missing, line.alive) == ([(9, 10), (10, None)], (), True)


def test_the_same_event_from_two_sources_within_five_minutes_is_one_event_at_the_audit_time():
    events = [ev("started", at(9)), ev("started", at(9, 4), source=uc.RESOURCE_READ),
              ev("stopped", at(10, 5)), ev("stopped", at(10), source=uc.CPC_RECORD)]
    line = rebuild(uc.INSTANCE, events, as_of=at(12))
    assert [(i.start, i.end, i.confirmed) for i in line.intervals] == [(at(9), at(10, 5), True)]


@pytest.mark.parametrize("second", [
    ev("started", at(9, 5, 1), source=uc.RESOURCE_READ),       # 5분을 넘음
    ev("started", at(9, 3)),                                   # 같은 출처
])
def test_a_second_start_that_is_not_the_same_event_leaves_a_gap(second):
    line = rebuild(uc.INSTANCE, [ev("started", at(9)), second], as_of=at(10))
    assert line.intervals[0].reasons == (uc.STOP_MISSING,)


def test_a_quick_restart_is_not_merged_into_one_start():
    events = [ev("started", at(9)), ev("stopped", at(9, 1)), ev("started", at(9, 2), source=uc.RESOURCE_READ)]
    line = rebuild(uc.INSTANCE, events, as_of=at(10))
    assert [(i.start, i.end) for i in line.intervals] == [(at(9), at(9, 1)), (at(9, 2), None)]


def test_one_audit_event_does_not_hide_two_starts_from_the_other_source():
    events = [ev("started", at(9, 2)), ev("started", at(9, 1), source=uc.RESOURCE_READ), ev("started", at(9, 4), source=uc.RESOURCE_READ)]
    line = rebuild(uc.INSTANCE, events, as_of=at(10))
    assert [i.confirmed for i in line.intervals] == [False, True]


def test_an_interval_known_only_from_cpc_records_is_not_confirmed():
    line = rebuild(uc.INSTANCE, [ev("started", at(9), source=uc.CPC_RECORD), ev("stopped", at(10))], as_of=at(12))
    assert line.intervals[0].reasons == (uc.WEAK_SOURCE,)


@pytest.mark.parametrize("own_delete", [None, at(12, 1)])
def test_a_disk_deleted_with_its_server_ends_when_the_server_is_deleted(own_delete):
    events = [with_disk(at(9))] + RUN[1:] + HOLD[:1] + ([ev("deleted", own_delete, DISK)] if own_delete else [])
    result = cost(events, {SERVER: MICRO, DISK: DISK_8}, at(15))
    disk = next(r for r in result.resources if r.key == DISK)
    assert [(i.start, i.end) for i in disk.intervals] == [(at(9), at(12))]
    assert result.confirmed


def test_a_disk_that_outlives_its_server_keeps_costing():
    result = cost(RUN + HOLD[:1], {SERVER: MICRO, DISK: DISK_8}, at(15))
    assert next(r for r in result.resources if r.key == DISK).intervals[0].end is None


def test_records_that_could_not_be_read_are_not_taken_as_no_resources():
    nothing = cost([], {}, at(12), until=None)
    assert (nothing.subtotal, nothing.confirmed, nothing.not_collected) == (D("0"), False, (SCOPE,))
    assert not usage_cost([], {}, as_of=at(12), collected_from={}, collected_until={}).confirmed
    assert cost([], {}, at(12)).confirmed                      # 읽었고 정말 없었다
    result = cost(RUN, {SERVER: MICRO}, at(15), until=None)
    assert result.server == D("0.0264") and uc.NOT_COLLECTED in result.resources[0].reasons


def test_a_known_resource_without_any_record_is_shown_as_not_confirmed():
    result = cost([], {DISK: DISK_8}, at(12))
    assert (result.resources[0].reasons, result.confirmed) == ((uc.NO_EVENTS,), False)


@pytest.mark.parametrize("lag,confirmed", [(timedelta(minutes=10), True), (timedelta(minutes=9), False)])
def test_late_records_keep_the_amount_but_not_the_confirmation(lag, confirmed):
    result = cost(RUN[:2], {SERVER: MICRO}, at(10), until=at(9, 50), allowed_lag=lag)
    assert (result.server, result.confirmed) == (D("0.0132"), confirmed)


def test_a_stopped_server_is_not_confirmed_when_records_are_late():
    result = cost(RUN[:3], {SERVER: MICRO}, at(12), until=at(10, 30))
    assert result.resources[0].reasons == (uc.RECORDS_STALE,)


def test_events_after_the_asked_time_are_not_counted_yet():
    assert cost(RUN, {SERVER: MICRO}, at(9, 30)).server == D("0.0066")
    before = cost(RUN, {SERVER: MICRO}, at(8))
    assert (before.subtotal, before.confirmed) == (D("0"), True)


@pytest.mark.parametrize("key,facts,why", [
    (SERVER, Resource(SYDNEY, public_ip=False), "no_price"),
    (ResourceKey("acct", "eu-west-1", uc.INSTANCE, "i-9"), Resource("eu-west-1", instance_type="t3.micro", public_ip=False), "no_price"),
    (SERVER, Resource("ap-northeast-2", instance_type="t3.micro", public_ip=False), "region_mismatch"),
    (SERVER, Resource(SYDNEY, instance_type="t3.micro"), "public_ip_unknown"),
    (DISK, Resource(SYDNEY), "bad_size"),
    (DISK, Resource(SYDNEY, size_gb=0), "bad_size"),
])
def test_missing_facts_are_reported_instead_of_guessed(key, facts, why):
    result = cost([ev("created", at(9), key)], {key: facts}, at(10))
    assert why in result.resources[0].uncosted and not result.confirmed


def test_a_resource_seen_only_in_records_is_kept_as_not_costed():
    assert cost(RUN, {}, at(15)).resources[0].uncosted == ("unknown_resource",)


def test_an_unchecked_price_gives_an_amount_without_confirmation():
    zone = "australia-southeast1-a"
    key = ResourceKey("acct", zone, uc.INSTANCE, "vm")
    facts = Resource("australia-southeast1", instance_type="e2-micro", public_ip=True)
    result = usage_cost([ev(e.event_type, e.occurred_at, key) for e in RUN], {key: facts}, as_of=at(15),
                        collected_from={("acct", zone): LONG_AGO}, collected_until={("acct", zone): at(15)})
    # (0.25 × 0.03095064 + 1 × 0.00414759) × 2, 0.005 × 2
    assert (result.server, result.public_ipv4) == (D("0.0237705"), D("0.01"))
    assert "public_ipv4" in result.resources[0].unverified and not result.confirmed


def test_an_unreadable_price_table_gives_no_amount(monkeypatch):
    def broken():
        raise uc.PriceTableError("empty")
    monkeypatch.setattr(uc, "load_prices", broken)
    result = cost(RUN, {SERVER: MICRO}, at(15))
    assert (result.subtotal, result.confirmed, result.resources[0].uncosted) == (D("0"), False, ("price_table_unreadable",))


def test_bad_inputs_are_rejected():
    for bad in (lambda: ev("started", datetime(2026, 12, 27, 9)), lambda: ev("started", at(9), DISK), lambda: ev("paused", at(9)),
                lambda: ev("started", at(9), source="guess"), lambda: ResourceKey(*SCOPE, "database", "d"),
                lambda: usage_cost([], {}, as_of=datetime(2026, 12, 27), collected_from={}, collected_until={}),
                lambda: cost([], {}, at(9), allowed_lag=timedelta(seconds=-1))):
        with pytest.raises(ValueError):
            bad()


def test_the_amount_and_its_confirmation_feed_the_course_budget_check():
    facts = {SERVER: MICRO, DISK: DISK_8}
    known, late = cost(RUN + HOLD, facts, at(15)), cost(RUN + HOLD, facts, at(15), until=None)
    for result, held in ((known, False), (late, True)):
        report = usage_report(D("0.03"), cloud=result.subtotal, cloud_confirmed=result.confirmed, llm_confirmed=D("0"))
        assert (report.stage, report.actions_held) == ("stop_running", held)      # 0.029556 / 0.03 = 98.5%


def test_each_short_run_has_its_own_one_minute_minimum():
    events = [ev("started", at(9)), ev("stopped", at(9, 0, 10)), ev("started", at(9, 10)), ev("stopped", at(9, 10, 10))]
    assert cost(events, {SERVER: MICRO}, at(10)).server == D("0.0132") * 120 / 3600


def test_a_part_of_a_second_is_counted_as_a_whole_second():
    line = rebuild(uc.INSTANCE, [ev("started", at(9)), ev("stopped", at(9, 5) + timedelta(microseconds=1))], as_of=at(10))
    assert line.intervals[0].seconds(at(10)) == 301


@pytest.mark.parametrize("events,until", [(RUN[:2], at(9, 50)), (RUN[:3], at(9, 50))])      # 진행 중, 수집 뒤에 끝남
def test_an_interval_that_goes_past_the_last_collection_is_not_confirmed(events, until):
    result = cost(events, {SERVER: MICRO}, at(10, 30), until=until)
    assert result.resources[0].intervals[0].reasons == (uc.RECORDS_STALE,)


def test_a_server_first_seen_when_it_stopped_may_have_started_again_since():
    result = cost([ev("stopped", at(9))], {SERVER: MICRO}, at(12), until=at(10))
    assert result.resources[0].reasons == (uc.RECORDS_STALE, uc.START_MISSING)


def test_a_record_after_the_asked_time_does_not_swallow_an_earlier_one():
    seen = [ev("started", at(9), source=uc.RESOURCE_READ)]
    later = seen + [ev("started", at(9, 4))]
    assert cost(seen, {SERVER: MICRO}, at(9, 2)) == cost(later, {SERVER: MICRO}, at(9, 2))
    assert cost(later, {SERVER: MICRO}, at(9, 2)).server == D("0.0132") * 120 / 3600


def test_a_future_server_delete_record_does_not_swallow_the_one_that_already_happened():
    events = [with_disk(at(9)), RUN[1]] + HOLD[:1] + [ev("deleted", at(10), source=uc.RESOURCE_READ), ev("deleted", at(10, 4))]
    result = cost(events, {SERVER: MICRO, DISK: DISK_8}, at(10, 2))
    assert [r.intervals[0].end for r in result.resources] == [at(10), at(10)]


@pytest.mark.parametrize("source,confirmed", [(uc.CPC_RECORD, False), (uc.CLOUD_AUDIT, True)])
def test_deleting_a_stopped_server_needs_more_than_a_cpc_record(source, confirmed):
    result = cost(RUN[:3] + [ev("deleted", at(11), source=source)], {SERVER: MICRO}, at(12))
    assert (result.confirmed, result.resources[0].reasons) == (confirmed, () if confirmed else (uc.WEAK_SOURCE,))


def test_start_and_stop_in_the_same_second_as_a_recreation_are_not_confirmed():
    events = [ev("started", at(9)), ev("deleted", at(10)), ev("created", at(10)), ev("started", at(10)), ev("stopped", at(10))]
    result = cost(events, {SERVER: MICRO}, at(13))
    assert uc.ORDER_UNKNOWN in result.resources[0].reasons and not result.confirmed
    old, new = result.resources[0].intervals
    assert (old.confirmed, new.start, new.end, new.reasons) == (True, at(10), None, (uc.ORDER_UNKNOWN,))


def test_an_unclear_start_stays_unclear_after_it_stops_but_not_for_the_next_run():
    events = [ev("started", at(9)), ev("deleted", at(10)), ev("created", at(10)), ev("started", at(10)),
              ev("stopped", at(11)), ev("started", at(12)), ev("stopped", at(13))]
    assert [i.confirmed for i in rebuild(uc.INSTANCE, events, as_of=at(14)).intervals] == [True, False, True]


def test_a_disk_created_again_after_its_server_was_deleted_is_not_merged_into_the_old_one():
    events = [with_disk(at(9)), RUN[1]] + HOLD[:1] + [ev("deleted", at(9, 2)), ev("created", at(9, 4), DISK, uc.RESOURCE_READ)]
    result = cost(events, {SERVER: MICRO, DISK: DISK_8}, at(11))
    disk = next(r for r in result.resources if r.key == DISK)
    assert [(i.start, i.end) for i in disk.intervals] == [(at(9), at(9, 2)), (at(9, 4), None)]


def made(when, key=DISK, source=uc.CLOUD_AUDIT, **spec):
    return UsageEvent(key, "created", when, source, **{**({"volume_type": "gp3"} if key.kind == uc.VOLUME else {}), **spec})


TWICE = [ev("deleted", at(10), DISK), ev("deleted", at(12), DISK)]


def test_each_disk_of_the_same_name_is_charged_by_its_own_size():
    result = cost([made(at(9), size_gb=10), made(at(11), size_gb=30)] + TWICE, {DISK: Resource(SYDNEY, size_gb=30)}, at(13))
    assert (result.storage, result.confirmed) == (D("0.096") * 40 / 730, True)      # 10GB 1시간 + 30GB 1시간


GCP_DISK = ResourceKey("acct", "asia-northeast3-a", uc.VOLUME, "disk-1")


@pytest.mark.parametrize("key,region,volume_type,expected,uncosted", [
    (DISK, SYDNEY, "gp3", D("0.096"), ()), (DISK, SYDNEY, "gp2", D(0), ("no_price",)), (DISK, SYDNEY, None, D(0), ("disk_type_unknown",)),
    (DISK, SYDNEY, "pd-standard", D(0), ("no_price",)), (GCP_DISK, "asia-northeast3", "pd-standard", D("0.052"), ()),
    (GCP_DISK, "asia-northeast3", "pd-ssd", D(0), ("no_price",))])
def test_a_disk_is_costed_only_at_the_price_of_its_own_type(key, region, volume_type, expected, uncosted):
    """단가표의 디스크 단가는 AWS가 gp3, GCP가 pd-standard다. 다른 종류를 그 단가로 계산하지 않는다."""
    result = usage_cost([made(at(9), key, size_gb=73, volume_type=volume_type)], {key: Resource(region)}, as_of=at(19),
                        collected_from={(key.account, key.location): LONG_AGO}, collected_until={(key.account, key.location): at(19)})
    assert (result.storage, result.resources[0].uncosted) == (expected, uncosted)      # 73GB × 10시간 = 1GB-월
    assert not (uncosted and result.confirmed)


def test_every_missing_fact_about_a_disk_is_told():
    result = cost([made(at(9), volume_type=None)], {DISK: Resource(SYDNEY)}, at(10))
    assert result.resources[0].uncosted == ("bad_size", "disk_type_unknown")


def test_sources_that_disagree_on_the_type_leave_it_unknown():
    events = [made(at(9), size_gb=8), made(at(9, 1), source=uc.RESOURCE_READ, size_gb=8, volume_type="gp2")]
    assert cost(events, {DISK: DISK_8}, at(10)).resources[0].uncosted == ("disk_type_unknown",)


def test_each_disk_of_the_same_name_is_costed_by_its_own_type():
    events = [made(at(9), size_gb=73, volume_type="gp2"), ev("deleted", at(12), DISK), made(at(13), size_gb=73)]
    result = cost(events, {DISK: DISK_8}, at(23))
    assert (result.storage, result.resources[0].uncosted) == (D("0.096"), ("no_price",))      # 앞의 gp2 구간만 빠진다


def test_the_size_of_an_earlier_disk_is_not_guessed():
    result = cost([made(at(9)), made(at(11), size_gb=30)] + TWICE, {DISK: Resource(SYDNEY, size_gb=30)}, at(13))
    assert (result.storage, result.resources[0].uncosted, result.confirmed) == (D("0.096") * 30 / 730, ("bad_size",), False)


def test_each_server_of_the_same_name_keeps_its_own_type_and_address():
    events = [made(at(9), SERVER, instance_type="e2-small", public_ip=True), ev("started", at(9)), ev("deleted", at(10)),
              made(at(11), SERVER, instance_type="e2-micro", public_ip=False), ev("started", at(11)), ev("deleted", at(12))]
    key = ResourceKey("acct", SYDNEY, uc.INSTANCE, "i-1")
    result = cost(events, {key: Resource("australia-southeast1")}, at(13))
    assert result.resources[0].uncosted == ("region_mismatch",)
    zone = ResourceKey("acct", "australia-southeast1-a", uc.INSTANCE, "i-1")
    moved = [UsageEvent(zone, e.event_type, e.occurred_at, e.source, instance_type=e.instance_type, public_ip=e.public_ip) for e in events]
    result = usage_cost(moved, {zone: Resource("australia-southeast1")}, as_of=at(13), collected_from={("acct", zone.location): LONG_AGO}, collected_until={("acct", zone.location): at(13)})
    vcpu, memory = D("0.03095064"), D("0.00414759")
    assert result.server == (D("0.5") * vcpu + 2 * memory) + (D("0.25") * vcpu + memory)
    assert (result.public_ipv4, result.resources[0].uncosted) == (D("0.005"), ())


def test_the_spec_on_a_weaker_source_is_kept_when_records_are_merged():
    events = [made(at(9)), made(at(9, 1), source=uc.RESOURCE_READ, size_gb=8), ev("deleted", at(12), DISK)]
    result = cost(events, {DISK: Resource(SYDNEY)}, at(13))
    assert (result.storage, result.confirmed) == (D("0.096") * 8 * 3 / 730, True)


def test_two_records_that_disagree_on_size_leave_it_unknown():
    events = [made(at(9), size_gb=8), made(at(9, 1), source=uc.RESOURCE_READ, size_gb=10)]
    line = rebuild(uc.VOLUME, events, as_of=at(10))
    assert line.intervals[0].size_gb is None


@pytest.mark.parametrize("third", [None, 8, 10, 30])
@pytest.mark.parametrize("latest", [None, 8])
def test_a_disputed_size_is_never_filled_in(third, latest):
    records = [made(at(9), size_gb=8), made(at(9, 1), source=uc.RESOURCE_READ, size_gb=10), ev("deleted", at(19), DISK)]
    if third is not None:
        records.append(made(at(9, 2), source=uc.CPC_RECORD, size_gb=third))
    for order in itertools.permutations(records):
        result = cost(order, {DISK: Resource(SYDNEY, size_gb=latest)}, at(20))
        assert (result.storage, result.resources[0].uncosted, result.confirmed) == (D(0), ("bad_size",), False)


def test_rows_of_one_source_that_disagree_are_disputed_too():
    records = [made(at(9), size_gb=8), made(at(9), size_gb=10), made(at(9), size_gb=8)]
    assert not cost(records, {DISK: DISK_8}, at(20)).confirmed


def test_a_dispute_does_not_reach_the_next_disk_of_the_same_name():
    records = [made(at(9), size_gb=8), made(at(9, 1), source=uc.RESOURCE_READ, size_gb=10), made(at(11))] + TWICE
    result = cost(records, {DISK: Resource(SYDNEY, size_gb=30)}, at(13))
    assert (result.storage, result.resources[0].uncosted) == (D("0.096") * 30 / 730, ("bad_size",))


@pytest.mark.parametrize("old_size,expected", [(None, D(0)), (10, D("0.096") * 50 / 730)])
def test_asking_about_the_past_does_not_use_the_spec_of_a_later_disk(old_size, expected):
    records = [made(at(9), size_gb=old_size), ev("deleted", at(14), DISK), made(at(15))]
    result = cost(records, {DISK: Resource(SYDNEY, size_gb=30)}, at(14))
    assert (result.storage, result.confirmed) == (expected, old_size is not None)
    after = cost(records, {DISK: Resource(SYDNEY, size_gb=30)}, at(16))
    assert after.storage == expected + D("0.096") * 30 / 730


def test_asking_about_the_past_does_not_use_the_spec_of_a_later_server():
    remade = [ev("created", at(15)), ev("started", at(15))]
    for later in (remade, remade[1:]):                   # 만든 기록 없이 다시 켜진 것만 보아도 새 서버다
        result = cost(RUN + later, {SERVER: MICRO}, at(14))
        assert (result.server, result.resources[0].uncosted) == (D(0), ("no_price", "public_ip_unknown"))


def test_later_records_of_the_same_resource_keep_its_spec():
    late = [made(at(9, 1), source=uc.RESOURCE_READ), ev("deleted", at(12), DISK)]
    result = cost([made(at(9))] + late, {DISK: DISK_8}, at(9, 0, 30))
    assert result.storage > 0 and result.confirmed
    assert cost(RUN, {SERVER: MICRO}, at(10, 30)).server == D("0.0132")


@pytest.mark.parametrize("sources", list(itertools.permutations([uc.CLOUD_AUDIT, uc.RESOURCE_READ, uc.CPC_RECORD])))
def test_records_of_one_creation_on_both_sides_of_the_asked_time_are_one_disk(sources):
    records = [made(at(9, m), source=s) for m, s in enumerate(sources)] + [ev("deleted", at(12), DISK)]
    for minute in range(4):                              # 앞 기록만 있을 때와 금액이 같다
        when = at(9, minute, 30)
        now = cost([r for r in records if r.occurred_at <= when], {DISK: DISK_8}, when)
        assert cost(records, {DISK: DISK_8}, when) == now
        assert now.storage > 0 and not now.resources[0].uncosted


def test_a_remade_disk_seen_twice_is_still_a_later_disk():
    records = [made(at(9)), ev("deleted", at(14), DISK), made(at(15), source=uc.RESOURCE_READ), made(at(15, 1))]
    latest = {DISK: Resource(SYDNEY, size_gb=30)}
    assert (cost(records, latest, at(14)).storage, cost(records, latest, at(14)).confirmed) == (D(0), False)
    between = cost(records, latest, at(15, 0, 30))       # 30초는 새 디스크, 앞의 5시간은 크기를 모른다
    assert (between.storage, between.resources[0].uncosted) == (D("0.096") * 30 / 730 / 120, ("bad_size",))


def test_a_server_started_again_is_one_server_when_its_records_straddle_the_asked_time():
    records = RUN + [ev("started", at(15), source=uc.RESOURCE_READ), ev("started", at(15, 1))]
    result = cost(records, {SERVER: MICRO}, at(15, 0, 30))
    assert result.server == D("0.0132") / 60             # 새 서버 30초(최소 60초로 과금). 앞 서버의 사양은 모른다


@pytest.mark.parametrize("late", [at(9, 4), at(9, 6), at(9, 20)])
def test_a_late_start_record_keeps_the_spec_of_a_server_never_seen_created(late):
    seen = [ev("deleted", at(9)), *(ev("started", at(9, m), source=uc.RESOURCE_READ) for m in (1, 3))]
    now = cost(seen, {SERVER: MICRO}, at(9, 3, 30))
    assert now.server == D("0.0132") * 3 / 60 and not now.confirmed
    assert cost(seen + [ev("started", late)], {SERVER: MICRO}, at(9, 3, 30)) == now


def test_a_server_deleted_again_after_the_asked_time_is_another_server():
    records = [ev("deleted", at(9)), ev("started", at(9, 1)), ev("deleted", at(10)), ev("started", at(10, 1))]
    result = cost(records, {SERVER: MICRO}, at(9, 30))   # 두 서버 모두 만든 기록이 없다
    assert (result.server, result.resources[0].uncosted) == (D(0), ("no_price", "public_ip_unknown"))


def test_a_server_never_seen_created_does_not_take_the_spec_of_the_next_one():
    records = [ev("started", at(9)), ev("deleted", at(12)), ev("started", at(15))]
    result = cost(records, {SERVER: MICRO}, at(14))
    assert (result.server, result.confirmed) == (D(0), False)


def test_a_creation_record_that_moves_to_a_later_disk_does_not_lend_its_spec():
    records = [made(at(9), source=uc.RESOURCE_READ), made(at(9, 4), source=uc.CPC_RECORD), made(at(9, 6))]
    result = cost(records, {DISK: Resource(SYDNEY, size_gb=30)}, at(9, 5))
    assert (result.storage, result.confirmed) == (D(0), False)


def test_a_disk_remade_after_its_server_was_deleted_is_a_later_disk():
    events = [with_disk(at(9)), RUN[1], ev("deleted", at(9, 2)), made(at(9)), made(at(9, 4), source=uc.RESOURCE_READ)]
    result = cost(events, {SERVER: MICRO, DISK: Resource(SYDNEY, size_gb=30)}, at(9, 1))
    disk = next(r for r in result.resources if r.key == DISK)
    assert (disk.storage, disk.uncosted) == (D(0), ("bad_size",))


def test_a_disk_made_exactly_at_the_asked_time_keeps_its_spec():
    result = cost(HOLD, {DISK: DISK_8}, at(9))
    assert (result.storage, result.confirmed) == (D(0), True)


def test_a_stop_in_the_same_second_as_a_recreation_is_reported_even_without_a_start():
    events = [ev("started", at(9)), ev("deleted", at(10)), ev("created", at(10)), ev("stopped", at(10)), ev("started", at(11)), ev("stopped", at(12))]
    assert rebuild(uc.INSTANCE, events, as_of=at(13)).missing == (uc.ORDER_UNKNOWN,)


def test_a_public_address_is_charged_by_the_time_it_ran():
    events = [ev("started", at(9)), ev("stopped", at(9, 30))]
    result = cost(events, {SERVER: Resource(SYDNEY, instance_type="t3.micro", public_ip=True)}, at(12))
    assert result.public_ipv4 == D("0.0025")


def test_a_server_delete_after_the_asked_time_does_not_close_the_disk():
    line = rebuild(uc.VOLUME, HOLD[:1], as_of=at(10), server_ends=[uc.DiskEnd(at(11), uc.CLOUD_AUDIT, at(9), True)])
    assert (spans(line), line.alive) == ([(9, None)], True)


def test_a_server_seen_running_again_without_a_create_record_leaves_the_earlier_spec_unknown():
    events = RUN[:3] + [ev("deleted", at(10, 30)), ev("started", at(11)), ev("stopped", at(12))]
    result = cost(events, {SERVER: MICRO}, at(13))
    assert result.server == D("0.0132") and "no_price" in result.resources[0].uncosted


def disk_of(events, now=at(15)):
    result = cost(events, {SERVER: MICRO, DISK: DISK_8}, now)
    disk = next(r for r in result.resources if r.key == DISK)
    return [(i.start, i.end) for i in disk.intervals], disk.reasons, result.confirmed


KEPT_ON = ([(at(9), None)], (uc.DISK_END_UNKNOWN,), False)       # 끝을 모르면 계속 있는 것으로 세고 「미확정」으로 둔다


@pytest.mark.parametrize("later", [at(9), at(9, 1), at(9, 5), at(10)])
@pytest.mark.parametrize("first", [True, False])
def test_a_disk_the_records_disagree_on_is_not_confirmed_after_its_server_is_deleted(first, later):
    events = [with_disk(at(9), first), with_disk(later, not first, source=uc.RESOURCE_READ), RUN[1], *HOLD[:1]]
    spans_, reasons, confirmed = disk_of(events, at(11))
    assert (spans_, reasons) == ([(at(9), None)], ())             # 서버가 있는 동안은 달라질 것이 없다
    assert disk_of([*events, ev("deleted", at(12))]) == KEPT_ON
    ended = disk_of([*events, ev("deleted", at(12)), ev("deleted", at(12, 1), DISK)])
    assert ended[:2] == ([(at(9), at(12, 1))], ())                # 디스크 자체의 삭제 기록이 있으면 그 시각이다
    assert ended[2] == (later != at(10))                          # 5분 넘게 다른 두 생성 기록은 서버를 미확정으로 만든다


@pytest.mark.parametrize("other", [ev("created", at(9), source=uc.RESOURCE_READ), ev("created", at(9, 1), source=uc.RESOURCE_READ)])
def test_a_disk_only_one_record_lists_is_not_confirmed(other):
    assert disk_of([with_disk(at(9)), other, *HOLD[:1], ev("deleted", at(12))]) == KEPT_ON


def test_a_third_record_does_not_settle_a_disagreement():
    events = [with_disk(at(9)), with_disk(at(9, 1), False, source=uc.RESOURCE_READ), with_disk(at(9, 2), source=uc.CPC_RECORD),
              *HOLD[:1], ev("deleted", at(12))]
    for order in itertools.permutations(events):
        assert disk_of(order) == KEPT_ON


OLD = [with_disk(at(9)), *HOLD[:1], ev("deleted", at(10))]


@pytest.mark.parametrize("together", [True, False])
@pytest.mark.parametrize("server", [SERVER, RESTORED])
def test_reusing_a_disk_name_does_not_change_what_the_earlier_disk_cost(server, together):
    again = [with_disk(at(11), together, server), ev("created", at(11), DISK), ev("deleted", at(13), server)]
    for now in (at(9, 30), at(10), at(10, 30), at(10, 59)):
        assert disk_of(OLD + again, now) == disk_of(OLD, now)
    assert disk_of(OLD, at(10, 30))[0] == [(at(9), at(10))]
    spans_, reasons, _ = disk_of(OLD + again)
    assert (spans_, reasons) == ([(at(9), at(10)), (at(11), at(13) if together else None)], ())


def test_a_disk_made_again_while_the_first_server_still_runs_is_not_that_servers():
    events = [with_disk(at(9)), *HOLD[:1], ev("deleted", at(10), DISK), ev("created", at(11), DISK), ev("deleted", at(12))]
    assert disk_of(events) == ([(at(9), at(10)), (at(11), None)], (), False)      # 서버는 켜진 기록이 없어 미확정


def test_when_it_is_unclear_which_disk_the_server_took_the_disk_is_not_confirmed():
    events = [with_disk(at(9)), *HOLD[:1], ev("deleted", at(9, 2), DISK), ev("created", at(9, 4), DISK), ev("deleted", at(12))]
    assert disk_of(events)[:2] == ([(at(9), at(9, 2)), (at(9, 4), None)], (uc.DISK_END_UNKNOWN,))
    late = [with_disk(at(9)), ev("created", at(9, 6), DISK), ev("deleted", at(12))]
    assert disk_of(late)[:2] == ([(at(9, 6), None)], (uc.DISK_END_UNKNOWN,))


def test_a_disk_older_than_its_server_still_goes_with_it():
    assert disk_of([ev("created", at(7), DISK), with_disk(at(9)), ev("deleted", at(12))])[:2] == ([(at(7), at(12))], ())


def test_a_disk_deleted_before_its_server_ended_at_its_own_time():
    assert disk_of([with_disk(at(9)), *HOLD[:1], ev("deleted", at(11), DISK), ev("deleted", at(12))])[:2] == ([(at(9), at(11))], ())


def test_a_later_deletion_does_not_hide_that_the_disk_may_have_ended_earlier():
    events = [with_disk(at(9), None), *HOLD[:1], ev("deleted", at(10)), with_disk(at(11), True, RESTORED), ev("deleted", at(12), RESTORED)]
    assert disk_of(events)[:2] == ([(at(9), at(12))], (uc.DISK_END_UNKNOWN,))


def test_a_disk_of_a_server_that_was_made_again_without_a_deletion_is_not_confirmed():
    other = UsageEvent(SERVER, uc.CREATED, at(10), uc.CLOUD_AUDIT, volumes=(AttachedVolume("vol-2", True),))
    vol2 = ResourceKey(*SCOPE, uc.VOLUME, "vol-2")
    events = [with_disk(at(9)), *HOLD[:1], other, ev("created", at(10), vol2), ev("deleted", at(12))]
    assert disk_of(events) == KEPT_ON
    ended = next(r for r in cost(events, {SERVER: MICRO, vol2: DISK_8}, at(15)).resources if r.key == vol2)
    assert ([(i.start, i.end) for i in ended.intervals], ended.reasons) == ([(at(10), at(12))], ())


@pytest.mark.parametrize("unknown_at", [at(10), at(8)])
def test_an_unread_disk_list_does_not_erase_a_known_one(unknown_at):
    unread = UsageEvent(SERVER, uc.CREATED, unknown_at, uc.CLOUD_AUDIT)
    assert disk_of([with_disk(at(9)), unread, *HOLD[:1], ev("deleted", at(12))])[:2] == ([(at(9), at(12))], ())


def test_a_deleted_server_whose_disks_are_unknown_is_not_confirmed():
    unread = [UsageEvent(SERVER, uc.CREATED, at(9), uc.CLOUD_AUDIT), *RUN[1:4]]
    assert cost(unread, {SERVER: MICRO}, at(11, 30)).confirmed    # 서버가 있는 동안은 디스크의 끝에 영향이 없다
    result = cost([*unread, RUN[4]], {SERVER: MICRO}, at(15))
    assert (result.confirmed, result.resources[0].reasons, result.server) == (False, (uc.DISKS_UNKNOWN,), D("0.0264"))
    known = [*unread, RUN[4], ev("created", at(9), source=uc.RESOURCE_READ)]
    assert cost(known, {SERVER: MICRO}, at(15)).confirmed


def test_a_doubt_about_the_earlier_disk_does_not_move_to_the_next_one():
    events = [with_disk(at(9), None), *HOLD[:1], ev("deleted", at(10)), ev("created", at(11), DISK)]
    line = uc.timelines(events, as_of=at(12))[DISK]
    assert [(i.start, i.end, i.reasons) for i in line.intervals] == [(at(9), at(11), (uc.DELETE_MISSING,)), (at(11), None, ())]


def test_a_disk_made_twice_within_minutes_of_its_server_is_not_confirmed():
    events = [with_disk(at(9)), *HOLD[:1], ev("created", at(9, 4), DISK), ev("deleted", at(12))]
    line = uc.timelines(events, as_of=at(15))[DISK]
    assert [(i.start, i.end, i.reasons) for i in line.intervals] == [
        (at(9), at(9, 4), (uc.DELETE_MISSING,)), (at(9, 4), None, (uc.DISK_END_UNKNOWN,))]


def test_a_server_started_again_after_its_deletion_does_not_keep_the_earlier_disks():
    events = [with_disk(at(9)), *HOLD[:1], ev("deleted", at(10)), ev("started", at(11)), ev("created", at(11), DISK), ev("deleted", at(12))]
    lines = uc.timelines(events, as_of=at(15))
    assert (spans(lines[DISK]), lines[SERVER].missing) == ([(9, 10), (11, None)], (uc.START_MISSING,))
    assert [e.at for e in lines[SERVER].server_ends] == [at(10)]


@pytest.mark.parametrize("own_delete", [[], [ev("deleted", at(10), DISK)]])
def test_a_replacement_in_the_same_second_is_two_disks(own_delete):
    events = [with_disk(at(9)), *HOLD[:1], *own_delete, ev("deleted", at(10)), with_disk(at(10), key=RESTORED), ev("created", at(10), DISK),
              ev("deleted", at(12), RESTORED)]
    assert disk_of(events)[:2] == ([(at(9), at(10)), (at(10), at(12))], ())


def test_the_best_source_says_when_the_server_was_made():
    """자원 조회는 서버를 09:00에, 감사 로그는 09:04에 만들었다고 적음. 09:02에 끝난 디스크는 이 서버 전의 것이다."""
    events = [ev("created", at(8), DISK), ev("deleted", at(9, 2), DISK), with_disk(at(9), source=uc.RESOURCE_READ), with_disk(at(9, 4)),
              ev("created", at(9, 4), DISK), ev("deleted", at(12))]
    assert disk_of(events)[:2] == ([(at(8), at(9, 2)), (at(9, 4), at(12))], ())


def test_a_quick_replacement_with_the_same_names_is_two_disks():
    """10:00에 지우고 바로 같은 이름으로 다시 만듦. 앞 디스크의 삭제 기록이 늦어도 새 디스크를 의심하지 않는다."""
    events = [with_disk(at(9)), *HOLD[:1], ev("deleted", at(10)), ev("deleted", at(10, 0, 20), DISK), with_disk(at(10, 0, 10)),
              ev("created", at(10, 0, 30), DISK), ev("deleted", at(12))]
    assert disk_of(events)[:2] == ([(at(9), at(10)), (at(10, 0, 30), at(12))], ())


def test_two_servers_deleted_at_the_same_instant_give_one_answer_in_any_order():
    """리뷰에서 찾은 경우(#580): A의 기록끼리는 디스크도 지워지는지 다르고, 같은 이름의 새 디스크는 B의 것이 확실하다."""
    events = [with_disk(at(9)), with_disk(at(9), False, source=uc.RESOURCE_READ), ev("deleted", at(12)),
              with_disk(at(9, 2), key=RESTORED), ev("deleted", at(12), RESTORED)]
    disks = [ev("created", at(9), DISK), ev("deleted", at(9, 1), DISK), ev("created", at(9, 2), DISK)]
    expected = ([(at(9), at(9, 1)), (at(9, 2), at(12))], ())
    for order in itertools.permutations(events):
        assert disk_of([*order, *disks])[:2] == expected


@pytest.mark.parametrize("sources", [(uc.CLOUD_AUDIT, uc.RESOURCE_READ), (uc.RESOURCE_READ, uc.CLOUD_AUDIT)])
@pytest.mark.parametrize("together", [None, True])
def test_only_a_deletion_that_took_the_disk_splits_its_creation_records(sources, together):
    """리뷰에서 찾은 경우(#580): 09:02의 서버 삭제가 디스크도 지웠는지 모르면 09:00과 09:04의 생성 기록은 한 디스크다."""
    events = [with_disk(at(9), together), RUN[1], ev("deleted", at(9, 2)), made(at(9), source=sources[0], size_gb=8),
              made(at(9, 4), source=sources[1]), ev("deleted", at(12), DISK)]
    disk = next(r for r in cost(events, {SERVER: MICRO, DISK: Resource(SYDNEY)}, at(15)).resources if r.key == DISK)
    start = at(9) if sources[0] == uc.CLOUD_AUDIT else at(9, 4)
    if together:
        assert [(i.start, i.end) for i in disk.intervals] == [(at(9), at(9, 2)), (at(9, 4), at(12))]
    else:
        assert ([(i.start, i.end) for i in disk.intervals], disk.reasons, disk.uncosted) == ([(start, at(12))], (), ())
    still = disk_of(events[:-1])
    assert still[1] == (() if together else (uc.DISK_END_UNKNOWN,))


def test_the_server_of_an_earlier_disk_raises_no_doubt_between_two_creation_records():
    events = [with_disk(at(8)), ev("created", at(8), DISK), ev("deleted", at(8, 30), DISK), ev("deleted", at(9, 2)),
              made(at(9), source=uc.RESOURCE_READ), made(at(9, 4))]
    assert disk_of(events)[:2] == ([(at(8), at(8, 30)), (at(9, 4), None)], ())


@pytest.mark.parametrize("gone", [at(9), at(9, 2), at(9, 4)])
def test_a_server_deleted_between_two_creation_records_leaves_a_doubt(gone):
    events = [with_disk(at(8, 58), None), ev("deleted", gone), made(at(9), source=uc.RESOURCE_READ), made(at(9, 4))]
    assert disk_of(events)[:2] == ([(at(9, 4), None)], (uc.DISK_END_UNKNOWN,))


def test_an_earlier_doubt_survives_a_sure_deletion_at_the_same_instant_as_another_doubt():
    third = ResourceKey(*SCOPE, uc.INSTANCE, "i-3")
    servers = [with_disk(at(9), None), ev("deleted", at(11, 59)), with_disk(at(9), None, RESTORED), ev("deleted", at(12), RESTORED),
               with_disk(at(9), True, third), ev("deleted", at(12), third)]
    for order in itertools.permutations(servers):
        assert disk_of([*order, *HOLD[:1]])[:2] == ([(at(9), at(12))], (uc.DISK_END_UNKNOWN,))


def test_a_deletion_that_may_be_another_disks_does_not_split_the_creation_records():
    events = [with_disk(at(9)), ev("deleted", at(9, 3)), *HOLD[:1], ev("deleted", at(9, 1), DISK),
              made(at(9, 2), size_gb=8), made(at(9, 4), source=uc.RESOURCE_READ), ev("deleted", at(12), DISK)]
    line = uc.timelines(events, as_of=at(15))[DISK]
    assert [(i.start, i.end, i.size_gb, i.reasons) for i in line.intervals] == [(at(9), at(9, 1), None, ()), (at(9, 2), at(12), 8, ())]


@pytest.mark.parametrize("own,end,reasons", [(at(11, 59), at(11, 59), ()), (at(12, 5), at(12), ())])
def test_when_the_server_surely_took_the_disk_the_earlier_time_ends_it(own, end, reasons):
    assert disk_of([with_disk(at(9)), *HOLD[:1], ev("deleted", at(12)), ev("deleted", own, DISK)])[:2] == ([(at(9), end)], reasons)


def test_a_deletion_well_after_the_server_took_the_disk_is_costed_up_to_it():
    assert disk_of([with_disk(at(9)), *HOLD[:1], ev("deleted", at(12)), ev("deleted", at(12, 6), DISK)])[:2] == (
        [(at(9), at(12)), (at(12), at(12, 6))], (uc.CREATE_MISSING,))


@pytest.mark.parametrize("sources", [(uc.RESOURCE_READ, uc.CLOUD_AUDIT, uc.CPC_RECORD), (uc.CLOUD_AUDIT, uc.CPC_RECORD, uc.RESOURCE_READ)])
def test_a_deletion_found_on_the_second_look_still_starts_a_new_disk(sources):
    """리뷰에서 찾은 경우(#580): 09:01의 서버 삭제는 앞 디스크의 것이고, 09:03의 삭제는 09:00과 09:02를 한 디스크로 합친 뒤에야 확실해진다."""
    first = [with_disk(at(8)), ev("created", at(8), DISK), ev("deleted", at(8, 50), DISK), ev("deleted", at(9, 1))]
    second = [with_disk(at(9), key=RESTORED), ev("deleted", at(9, 3), RESTORED)]
    disks = [made(at(9, m), source=s) for m, s in zip((0, 2, 4), sources)]
    start = at(9, 2) if sources[1] == uc.CLOUD_AUDIT else at(9)
    seen_again = sources[2] == uc.CPC_RECORD                       # 같은 디스크가 다시 보인 것이라 그 사이에도 있었다
    assert disk_of([*first, *second, *disks], at(10))[:2] == (
        [(at(8), at(8, 50)), (start, at(9, 3)), *([(at(9, 3), at(9, 4))] if seen_again else []), (at(9, 4), None)],
        (uc.WEAK_SOURCE,) if seen_again else ())


def test_a_judgement_that_keeps_flipping_is_unconfirmed_and_drops_no_time():
    """09:08의 서버 삭제로 09:06과 09:11을 나누면 그 삭제가 디스크를 끝내지 않고, 나누지 않으면 끝낸다."""
    events = [with_disk(at(9)), made(at(9)), made(at(9, 6), source=uc.CPC_RECORD), ev("deleted", at(9, 8)), made(at(9, 11), source=uc.RESOURCE_READ)]
    line = uc.timelines(events, as_of=at(10))[DISK]
    assert [(i.start, i.end) for i in line.intervals] == [(at(9), at(9, 6)), (at(9, 6), at(9, 11)), (at(9, 11), None)]
    assert line.missing == (uc.DELETE_MISSING, uc.DISK_END_UNKNOWN)


@pytest.mark.parametrize("before", [[], [with_disk(at(9), key=RESTORED), ev("deleted", at(9, 3), RESTORED)]], ids=["one server", "another before it"])
def test_a_disk_made_the_moment_its_server_was_deleted_is_not_dropped(before):
    """두 출처가 디스크 생성을 서버 삭제와 같은 09:08로 적었다. 어느 쪽이 먼저인지 모르니 끝난 것으로 치지 않고 미확정으로 계속 센다."""
    events = before + [with_disk(at(9, 6)), made(at(9, 8)), made(at(9, 8), source=uc.RESOURCE_READ), ev("deleted", at(9, 8))]
    line = uc.timelines(events, as_of=at(10))[DISK]
    assert (line.intervals[-1].end, line.intervals[-1].reasons) == (None, (uc.DISK_END_UNKNOWN,))


def test_an_earlier_disk_never_changes_the_time_or_size_of_a_later_one():
    """무작위: 09:20에 끝난 앞 디스크의 판단이 뒤집혀도, 같은 이름으로 만든 뒤 디스크의 구간과 크기는 그대로다."""
    rnd = random.Random(580)
    flipping = [with_disk(at(9)), made(at(9), size_gb=8), made(at(9, 6), source=uc.CPC_RECORD), ev("deleted", at(9, 8)),
                made(at(9, 11), source=uc.RESOURCE_READ, size_gb=8), ev("deleted", at(9, 20), DISK)]
    for _ in range(400):
        later = [made(at(9, 31), source=uc.RESOURCE_READ, size_gb=8)]
        for _ in range(rnd.randint(2, 8)):
            when, source = at(9, rnd.randint(31, 45)), rnd.choice([uc.CLOUD_AUDIT, uc.RESOURCE_READ, uc.CPC_RECORD])
            key = rnd.choice([RESTORED, DISK])
            later.append(ev("deleted", when, key, source) if rnd.random() < 0.35 else made(when, source=source, size_gb=rnd.choice([None, 8]))
                         if key == DISK else with_disk(when, rnd.choice([True, False, None]), key, source))
        both, alone = ([(i.start, i.end, i.size_gb, i.reasons) for i in uc.timelines(events, as_of=at(10))[DISK].intervals if i.start >= at(9, 31)]
                       for events in (flipping + later, later))
        assert both == alone, later


def test_records_that_can_be_read_only_once_give_the_same_answer():
    records, ends = [made(at(9)), ev("deleted", at(9, 20), DISK)], [uc.DiskEnd(at(9, 2), uc.CLOUD_AUDIT, at(9), None)]
    expected = rebuild(uc.VOLUME, records, as_of=at(10), server_ends=ends)
    assert rebuild(uc.VOLUME, iter(records), as_of=at(10), server_ends=iter(ends)) == expected and len(expected.intervals) == 1


def test_neither_the_order_of_records_nor_later_records_change_the_answer():
    """무작위: 서버 둘이 같은 이름의 디스크를 만들고 지운다."""
    rnd = random.Random(580)
    for _ in range(400):
        events = []
        for _ in range(rnd.randint(3, 10)):
            when, source = at(9, rnd.randint(0, 12)), rnd.choice([uc.CLOUD_AUDIT, uc.RESOURCE_READ, uc.CPC_RECORD])
            key = rnd.choice([SERVER, RESTORED, DISK])
            events.append(ev("deleted", when, key, source) if rnd.random() < 0.4 else made(when, source=source, size_gb=rnd.choice([None, 8]))
                          if key == DISK else with_disk(when, rnd.choice([True, True, False, None]), key, source))
        now = at(9, rnd.randint(0, 14))
        expected = uc.timelines([e for e in events if e.occurred_at <= now], as_of=now)
        rnd.shuffle(events)
        found = uc.timelines(events, as_of=now)
        assert {key: found[key] for key in expected} == expected, events


def test_a_time_before_the_records_begin_is_not_known_to_be_free():
    """처음 연결한 계정은 90일 전부터만 읽는다. 그 앞을 물으면 자원이 하나도 없어도 0원으로 확정하지 않는다."""
    before, exact = cost([], {}, at(12), began=at(13)), cost([], {}, at(13), began=at(13))
    assert (before.confirmed, before.not_collected, exact.confirmed) == (False, (SCOPE,), True)
    held = cost([ev("created", at(9), DISK)], {DISK: DISK_8}, at(12), began=at(13)).resources[0]
    assert uc.NOT_COLLECTED in held.reasons and held.storage > 0
    assert not cost([], {}, at(12), began=None).confirmed


@pytest.mark.parametrize("kind,ending", [(SERVER, "stopped"), (SERVER, "deleted"), (DISK, "deleted")])
def test_a_cloud_record_replaces_the_later_time_cpc_first_saw_the_end(kind, ending):
    start = [ev("created", at(9), kind), *([ev("started", at(9))] if kind == SERVER else [])]
    ended = [ev(ending, at(10), kind), ev(ending, at(12), kind, source=uc.CPC_RECORD)]
    line = rebuild(kind.kind, start + ended, as_of=at(15))
    assert [(i.start, i.end, i.reasons) for i in line.intervals] == [(at(9), at(10), ())] and line.missing == ()
    alone = rebuild(kind.kind, start + ended[1:], as_of=at(15))
    assert [(i.end, i.reasons) for i in alone.intervals] == [(at(12), (uc.WEAK_SOURCE,))]


@pytest.mark.parametrize("between", ["started", "created"])
def test_an_end_cpc_saw_after_a_restart_is_another_end(between):
    line = rebuild(uc.INSTANCE, [ev("created", at(9)), ev("started", at(9)), ev("stopped", at(10)), ev(between, at(11)),
                                 ev("stopped", at(12), source=uc.CPC_RECORD), ev("started", at(13))], as_of=at(15))
    if between == "started":
        assert spans(line) == [(9, 10), (11, 12), (13, None)] and line.intervals[1].reasons == (uc.WEAK_SOURCE,)
    else:
        assert spans(line) == [(9, 10), (13, None)] and uc.START_MISSING in line.missing


def test_only_an_end_cpc_saw_is_joined_beyond_the_window():
    line = rebuild(uc.INSTANCE, [ev("created", at(9)), ev("started", at(9)), ev("stopped", at(10)),
                                 ev("stopped", at(12), source=uc.RESOURCE_READ)], as_of=at(15))
    assert line.missing == (uc.START_MISSING,)


def test_a_cloud_record_after_the_time_cpc_saw_the_end_is_not_the_same_end():
    line = rebuild(uc.INSTANCE, [ev("created", at(9)), ev("started", at(9)), ev("stopped", at(10), source=uc.CPC_RECORD),
                                 ev("stopped", at(12))], as_of=at(15))
    assert spans(line) == [(9, 10)] and line.missing == (uc.START_MISSING,)


def test_a_server_made_and_deleted_in_one_second_is_not_the_one_started_later():
    """생성과 삭제가 같은 시각이면 시각만 견주어서는 뒤에 켜진 자원과 가릴 수 없다. 뒤 자원의 사양을 앞 자원에 쓰면 안 된다."""
    events = [ev("created", at(9)), ev("started", at(9)), ev("deleted", at(9)), ev("started", at(10))]
    (server,) = cost(events, {SERVER: MICRO}, at(9, 30)).resources
    assert server.uncosted == ("no_price", "public_ip_unknown")


def binned(when, until, key=DISK, source=uc.RESOURCE_READ):
    return UsageEvent(key, "deleted", when, source, kept_until=until)


@pytest.mark.parametrize("now,expected", [(at(12), [(9, 10), (10, None)]), (at(14), [(9, 10), (10, 14)]), (at(20), [(9, 10), (10, 14)])])
def test_a_deleted_disk_is_held_until_it_leaves_the_bin(now, expected):
    line = rebuild(uc.VOLUME, [ev("created", at(9), DISK), ev("deleted", at(10), DISK), binned(at(10, 0, 2), at(14))], as_of=now)
    assert spans(line) == expected and [i.in_bin for i in line.intervals] == [False, True] and not line.bin_unknown


def test_the_bin_of_a_disk_that_went_with_its_server_is_counted():
    line = rebuild(uc.VOLUME, [ev("created", at(9), DISK), binned(at(10, 1), at(14))], as_of=at(15),
                   server_ends=[uc.DiskEnd(at(10), uc.CLOUD_AUDIT, at(9), True)])
    assert (spans(line), line.missing, line.bin_unknown) == ([(9, 10), (10, 14)], (), False)


def test_a_disk_that_was_not_kept_has_no_bin_interval():
    line = rebuild(uc.VOLUME, [ev("created", at(9), DISK), ev("deleted", at(10), DISK), binned(at(10), at(10))], as_of=at(15))
    assert (spans(line), line.bin_unknown) == ([(9, 10)], False)


def test_a_disk_restored_from_the_bin_is_not_counted_twice():
    line = rebuild(uc.VOLUME, [ev("created", at(9), DISK), binned(at(10), at(20)), ev("created", at(12), DISK)], as_of=at(15))
    assert spans(line) == [(9, 10), (10, 12), (12, None)] and not line.bin_unknown


@pytest.mark.parametrize("kept,expected,unknown", [(at(14), [(9, 10), (10, 12), (12, 14)], False), (None, [(9, 10), (10, 12)], True)])
def test_a_disk_deleted_twice_was_in_the_bin_only_until_the_second(kept, expected, unknown):
    """되살린 기록이 없다. 요금은 둘째 삭제까지 이어지고, 그 뒤는 둘째 삭제의 휴지통을 따른다."""
    line = rebuild(uc.VOLUME, [ev("created", at(9), DISK), binned(at(10), at(20)), binned(at(12), kept, source=uc.CLOUD_AUDIT)], as_of=at(15))
    assert (spans(line), line.bin_unknown, line.missing) == (expected, unknown, (uc.CREATE_MISSING,))


@pytest.mark.parametrize("again", [binned(at(10, 4), None, source=uc.CLOUD_AUDIT), binned(at(12), None, source=uc.CPC_RECORD)])
def test_the_same_deletion_seen_twice_does_not_cut_the_bin(again):
    line = rebuild(uc.VOLUME, [ev("created", at(9), DISK), binned(at(10), at(14)), again], as_of=at(15))
    assert (spans(line), line.missing, line.bin_unknown) == ([(9, 10), (10, 14)], (), False)


@pytest.mark.parametrize("kept", [at(10), None])
def test_two_records_from_one_source_are_two_deletions_however_close(kept):
    """한 출처의 두 삭제 사이에는 되살린 일이 있었다. 앞 삭제의 휴지통을 못 봤거나 「남지 않음」으로 적어 뒀어도 둘째 삭제까지는 있었다."""
    first = replace(ev("deleted", at(10), DISK), kept_until=kept)
    line = rebuild(uc.VOLUME, [ev("created", at(9), DISK), first, binned(at(10, 3), at(10, 3), source=uc.CLOUD_AUDIT)], as_of=at(15))
    assert [(i.start, i.end) for i in line.intervals] == [(at(9), at(10)), (at(10), at(10, 3))]
    assert (line.bin_unknown, line.missing) == (False, (uc.CREATE_MISSING,))


@pytest.mark.parametrize("second", [at(10, 3), at(11, 30)])
def test_the_time_between_two_deletions_is_costed_even_if_the_first_bin_was_never_read(second):
    line = rebuild(uc.VOLUME, [ev("created", at(9), DISK), ev("deleted", at(10), DISK), binned(second, at(14), source=uc.CLOUD_AUDIT)], as_of=at(15))
    assert [(i.start, i.end, i.in_bin) for i in line.intervals] == [(at(9), at(10), False), (at(10), second, True), (second, at(14), True)]
    assert (line.bin_unknown, line.missing) == (False, (uc.CREATE_MISSING,))


@pytest.mark.parametrize("source, there", [(uc.CPC_RECORD, True), (uc.RESOURCE_READ, False)])
def test_a_disk_cpc_saw_again_was_kept_until_then(source, there):
    """CPC가 적은 생성은 같은 디스크가 다시 보인 것이다. 만든 시각이 새로 있는 생성은 같은 이름의 다른 디스크일 수 있어 그 사이를 모른다."""
    line = rebuild(uc.VOLUME, [ev("created", at(9), DISK), ev("deleted", at(10), DISK), ev("created", at(12), DISK, source)], as_of=at(15))
    assert (spans(line), line.bin_unknown) == ([(9, 10), *([(10, 12)] if there else []), (12, None)], not there)


def test_the_bin_after_the_last_deletion_stays_unknown_when_it_was_never_read():
    line = rebuild(uc.VOLUME, [ev("created", at(9), DISK), ev("deleted", at(10), DISK), ev("deleted", at(12), DISK)], as_of=at(15))
    assert (spans(line), line.bin_unknown) == ([(9, 10), (10, 12)], True)


@pytest.mark.parametrize("first_kept", [at(20), None])
def test_a_disk_that_went_with_its_server_is_split_only_by_its_own_second_deletion(first_kept):
    """10시 1분의 기록은 서버와 함께 지워진 그 일이고, 10시 3분의 기록은 되살린 뒤 다시 지운 것이다. 되살린 기록이 없어 미확정이다."""
    events = [ev("created", at(9), DISK), binned(at(10, 1), first_kept), binned(at(10, 3), at(12))]
    line = rebuild(uc.VOLUME, events, as_of=at(15), server_ends=[uc.DiskEnd(at(10), uc.CLOUD_AUDIT, at(9), True)])
    assert [i.end for i in line.intervals] == [at(10), at(10, 3), at(12)] and not line.bin_unknown
    assert line.missing == (uc.CREATE_MISSING,)


def test_a_deletion_long_after_its_server_took_the_disk_is_another_one():
    """서버와 함께 지워진 뒤 두 시간이 지나 또 지운 기록이 왔다. 그때까지는 휴지통에 있었든 되살려 썼든 있었던 것이다."""
    line = rebuild(uc.VOLUME, [ev("created", at(9), DISK), binned(at(12), at(14))], as_of=at(15),
                   server_ends=[uc.DiskEnd(at(10), uc.CLOUD_AUDIT, at(9), True)])
    assert (spans(line), line.bin_unknown, line.missing) == ([(9, 10), (10, 12), (12, 14)], False, (uc.CREATE_MISSING,))


def test_a_restored_disk_that_went_with_a_server_was_deleted_once():
    """앞서 따로 지운 적이 있어도, 서버와 함께 지워진 직후의 기록은 그 일이다."""
    events = [ev("created", at(9), DISK), binned(at(10), at(20)), ev("created", at(11), DISK), binned(at(12, 1), at(14))]
    line = rebuild(uc.VOLUME, events, as_of=at(15), server_ends=[uc.DiskEnd(at(12), uc.CLOUD_AUDIT, at(11), True)])
    assert [(i.start, i.end) for i in line.intervals] == [(at(9), at(10)), (at(10), at(11)), (at(11), at(12)), (at(12), at(14))]


def test_not_knowing_about_the_bin_is_said_only_for_deleted_storage():
    def unknown(kind, *events):
        return rebuild(kind, events, as_of=at(15)).bin_unknown
    made, gone = ev("created", at(9), DISK), ev("deleted", at(10), DISK)
    assert unknown(uc.VOLUME, made, gone) and unknown(uc.VOLUME, made, gone, ev("created", at(12), DISK))
    assert not unknown(uc.VOLUME, made) and not unknown(uc.INSTANCE, *RUN)


@pytest.mark.parametrize("event", [("created", DISK), ("deleted", SERVER)])
def test_only_a_deleted_disk_or_snapshot_can_be_in_the_bin(event):
    with pytest.raises(ValueError):
        UsageEvent(event[1], event[0], at(9), uc.RESOURCE_READ, kept_until=at(10))


def test_the_gap_between_two_sources_is_measured_against_the_nearest_record():
    events = [ev("started", at(9)), ev("started", at(11)), ev("started", at(9, 7), source=uc.RESOURCE_READ), ev("stopped", at(9, 30)),
              ev("started", at(10, 59), source=uc.RESOURCE_READ), ev("started", at(14), source=uc.RESOURCE_READ),
              ev("started", at(9, 1), source=uc.CPC_RECORD), ev("created", at(9), DISK, uc.RESOURCE_READ)]
    assert uc.source_gaps(events) == [("instance", "started", timedelta(minutes=7)), ("instance", "started", timedelta(minutes=1))]
