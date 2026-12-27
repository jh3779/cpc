"""구성 비교와 예산 판정. 기대값은 구현과 따로 손으로 계산해 둔 값이다."""

from decimal import Decimal

import pytest

from server_guard.cost_compare import (
    BLOCK_NEW, CAUTION, EXCEEDED, NOTICE, REACHED, STOP_RUNNING, UNCONFIRMED, WITHIN,
    Thresholds, check_budget, compare, parse_usd, usage_report,
)
from server_guard.model import ResourceSpec
from server_guard.pricing import CostItem, Estimate, Uncosted, estimate

SYDNEY = "ap-southeast-2"


def D(text):
    return Decimal(text)


def quote(amount, *, uncosted=False, unverified=False, region=SYDNEY, days=30):
    return Estimate(region, days, (CostItem("instance", "서버", D(amount)),),
                    (Uncosted("db_instance", "kind_not_supported"),) if uncosted else (), (), (),
                    ("boot_disk",) if unverified else ())


# ---- 구성 비교 ----

def test_two_real_configurations_are_compared_over_the_same_period():
    small = estimate([ResourceSpec("instance", params={"instance_type": "t3.micro", "public_ip": False})], region=SYDNEY, days=30)
    full = estimate([ResourceSpec("instance", params={"instance_type": "t3.micro", "data_volume_gb": 8, "public_ip": True})],
                    region=SYDNEY, days=30)
    first, second = compare([small, full])
    assert (first.subtotal.quantize(D("0.0001")), second.subtotal.quantize(D("0.0001"))) == (D("10.2615"), D("14.6190"))
    assert first.difference == 0 and second.difference.quantize(D("0.0001")) == D("4.3575")
    assert second.difference_confirmed
    # 같은 한도에서 구성만 바꿔도 판정이 달라진다
    assert check_budget(D("100"), D("86"), small).status == WITHIN
    over = check_budget(D("100"), D("86"), full)
    assert over.status == EXCEEDED and over.over_by.quantize(D("0.01")) == D("0.62") and not over.over_by_is_minimum


def test_a_difference_with_an_incomplete_estimate_is_not_confirmed():
    assert [c.difference_confirmed for c in compare([quote("10"), quote("12", uncosted=True)])] == [True, False]
    assert [c.difference_confirmed for c in compare([quote("10", unverified=True), quote("8")])] == [False, False]
    assert compare([quote("10"), quote("8")])[1].difference == D("-2")


@pytest.mark.parametrize("estimates", [
    [quote("1")], [quote("1")] * 5, [],
    [quote("1"), quote("1", days=31)], [quote("1"), quote("1", region="ap-northeast-2")],
])
def test_only_two_to_four_estimates_of_the_same_period_and_region_are_compared(estimates):
    with pytest.raises(ValueError):
        compare(estimates)


def test_four_estimates_are_accepted():
    assert len(compare([quote("1")] * 4)) == 4


# ---- 한도 판정 ----

@pytest.mark.parametrize("candidate,status,total,remaining,over_by", [
    ("8", WITHIN, "98", "2", None),
    ("10", REACHED, "100", "0", None),
    ("15", EXCEEDED, "105", None, "5"),
])
def test_budget_status_at_a_limit_of_100_with_90_already_expected(candidate, status, total, remaining, over_by):
    result = check_budget(D("100"), D("90"), quote(candidate))
    assert (result.status, result.total) == (status, D(total))
    assert result.remaining == (None if remaining is None else D(remaining))
    assert result.over_by == (None if over_by is None else D(over_by))


def test_an_incomplete_estimate_is_never_shown_as_within_the_limit():
    for candidate in (quote("8", uncosted=True), quote("10", uncosted=True), quote("8", unverified=True)):
        result = check_budget(D("100"), D("90"), candidate)
        assert result.status == UNCONFIRMED and result.remaining is None and result.over_by is None


def test_missing_items_only_add_cost_so_a_known_overrun_is_still_an_overrun():
    result = check_budget(D("100"), D("90"), quote("15", uncosted=True))
    assert (result.status, result.over_by, result.over_by_is_minimum) == (EXCEEDED, D("5"), True)


def test_an_unchecked_price_may_be_lower_so_it_cannot_prove_an_overrun():
    assert check_budget(D("100"), D("90"), quote("15", unverified=True)).status == UNCONFIRMED
    both = check_budget(D("100"), D("90"), quote("15", uncosted=True, unverified=True))
    assert both.status == UNCONFIRMED
    # 기존 금액만으로 이미 넘으면 견적이 어떻든 초과다
    already = check_budget(D("100"), D("101"), quote("15", unverified=True))
    assert (already.status, already.over_by, already.over_by_is_minimum) == (EXCEEDED, D("1"), True)


def test_an_unknown_existing_amount_is_unconfirmed_even_for_a_large_estimate():
    result = check_budget(D("100"), None, quote("500"))
    assert (result.status, result.total, result.over_by) == (UNCONFIRMED, None, None)


@pytest.mark.parametrize("limit,existing", [
    (D("0"), D("1")), (D("0.0000005"), D("1")), (D("0.009999"), D("1")), (D("-1"), D("1")), (D("NaN"), D("1")), (D("Infinity"), D("1")), (100, D("1")),
    (D("100"), D("-1")), (D("100"), D("NaN")), (D("100"), 1.5),
])
def test_bad_amounts_are_rejected_by_the_budget_check(limit, existing):
    with pytest.raises(ValueError):
        check_budget(limit, existing, quote("1"))


# ---- 금액 입력 ----

@pytest.mark.parametrize("text", ["0", "90", "14.62", "0.00000001", "1000000000"])
def test_plain_decimal_text_is_read(text):
    assert parse_usd(text) == D(text)


@pytest.mark.parametrize("value", [
    "", " 1", "1 ", "-1", "+1", "1e3", "NaN", "Infinity", "1_000", "1,000", "abc", "1.", ".5", "１２", "1\n",
    "0.000000001", "1000000000.01", "99999999999", None, True, 1, 1.5, D("1"),
])
def test_anything_else_is_rejected(value):
    with pytest.raises(ValueError):
        parse_usd(value)


# ---- 사용 현황 ----

def report(cloud, llm="0", *, confirmed=True, limit="100", **kw):
    return usage_report(D(limit), cloud=None if cloud is None else D(cloud), cloud_confirmed=confirmed, llm_confirmed=D(llm), **kw)


def test_usage_adds_cloud_and_llm_and_projects_the_end_of_the_course():
    result = report("32", "5", planned_remaining=D("60"), new_plan=quote("11"))
    assert (result.used, result.rate_percent, result.remaining, result.over_by) == (D("37"), D("37"), D("63"), D("0"))
    assert (result.projected, result.projected_over_by) == (D("108"), D("8"))
    assert result.planned_included and result.projected_confirmed and result.used_confirmed and result.stage is None


def test_without_a_plan_for_the_remaining_period_the_projection_is_not_confirmed():
    result = report("32", "5")
    assert (result.projected, result.planned_included, result.projected_confirmed) == (D("37"), False, False)
    assert not report("32", "5", planned_remaining=D("1"), new_plan=quote("1", uncosted=True)).projected_confirmed


@pytest.mark.parametrize("cloud,stage", [
    ("49.999999", None), ("50", NOTICE), ("69.99", NOTICE), ("70", CAUTION), ("79.99", CAUTION),
    ("80", BLOCK_NEW), ("89.99", BLOCK_NEW), ("90", STOP_RUNNING), ("130", STOP_RUNNING),
])
def test_a_stage_starts_when_its_percentage_is_reached(cloud, stage):
    result = report(cloud)
    assert result.stage == stage and not result.actions_held


def test_overrun_is_reported_with_zero_remaining():
    result = report("130")
    assert (result.remaining, result.over_by, result.rate_percent) == (D("0"), D("30"), D("130"))


def test_unconfirmed_cloud_cost_holds_the_actions_but_still_names_the_stage():
    result = report("82", confirmed=False, planned_remaining=D("0"))
    assert (result.stage, result.actions_held, result.used_confirmed, result.projected_confirmed) == (BLOCK_NEW, True, False, False)


def test_a_failed_cloud_calculation_reports_nothing_and_holds_the_actions():
    result = report(None, "99")
    assert (result.used, result.rate_percent, result.stage, result.projected) == (None, None, None, None)
    assert result.actions_held and not result.used_confirmed


def test_unconfirmed_llm_calls_count_at_their_maximum_and_do_not_hold_actions():
    result = report("70", "5", llm_unconfirmed_max=D("7"), llm_unconfirmed_count=2)
    assert (result.used, result.stage, result.actions_held, result.used_confirmed) == (D("82"), BLOCK_NEW, False, True)
    assert (result.llm_unconfirmed_count, result.llm_unconfirmed_max) == (2, D("7"))


def test_a_reconciled_amount_counts_toward_the_budget_and_the_original_maximum_is_still_shown():
    before = report("76", llm_unconfirmed_max=D("15"), llm_unconfirmed_count=1)
    assert (before.used, before.stage) == (D("91"), STOP_RUNNING)
    after = report("76", llm_unconfirmed_max=D("15"), llm_unconfirmed_count=1, llm_unconfirmed_counted=D("5"),
                   planned_remaining=D("1"))
    assert (after.used, after.stage, after.projected) == (D("81"), BLOCK_NEW, D("82"))
    assert (after.llm_unconfirmed_count, after.llm_unconfirmed_max) == (1, D("15"))


def test_a_reconciled_amount_of_zero_is_used_as_zero():
    result = report("76", llm_unconfirmed_max=D("15"), llm_unconfirmed_count=1, llm_unconfirmed_counted=D("0"))
    assert (result.used, result.stage, result.llm_unconfirmed_max) == (D("76"), CAUTION, D("15"))


@pytest.mark.parametrize("counted", [D("15.00000001"), D("-1"), D("NaN"), 5])
def test_a_reconciled_amount_can_only_lower_the_maximum(counted):
    with pytest.raises(ValueError):
        report("1", llm_unconfirmed_max=D("15"), llm_unconfirmed_count=1, llm_unconfirmed_counted=counted)


def test_reaching_a_limit_with_real_disk_prices_is_not_lost_to_division_remainders():
    # 0.096 × (18+27+28)GB × 720 ÷ 730 = 정확히 6.912. 디스크마다 나눠 더하면 끝자리가 모자란다
    disks = estimate([ResourceSpec("volume", params={"size_gb": gb}) for gb in (18, 27, 28)], region=SYDNEY, days=30)
    assert disks.subtotal < D("6.912") and disks.complete
    at_limit = check_budget(D("10"), D("3.088"), disks)
    assert (at_limit.status, at_limit.total, at_limit.remaining) == (REACHED, D("10"), D("0"))
    usage = usage_report(D("12.50"), cloud=disks.subtotal, cloud_confirmed=True, llm_confirmed=D("3.088"))
    assert (usage.used, usage.rate_percent, usage.stage, usage.projected) == (D("10"), D("80"), BLOCK_NEW, D("10"))


def test_amounts_are_judged_in_millionths_of_a_dollar():
    # 100만분의 1달러보다 작은 차이는 같은 금액이다(K-94)
    assert report("89.99999999999999996").stage == STOP_RUNNING
    assert check_budget(D("100"), D("99"), quote("1.00000049")).status == REACHED
    # 100만분의 1달러 차이는 남는다
    assert report("89.999999").stage == BLOCK_NEW
    over = check_budget(D("100"), D("99"), quote("1.000001"))
    assert (over.status, over.over_by) == (EXCEEDED, D("0.000001"))


@pytest.mark.parametrize("limit", ["100.00000060", "100.00000040"])
def test_a_total_equal_to_a_limit_with_more_digits_than_the_unit_is_reached(limit):
    result = check_budget(D(limit), D("99"), quote(str(D(limit) - 99)))
    assert (result.status, result.remaining, result.over_by) == (REACHED, D("0"), None)
    usage = usage_report(D(limit), cloud=D(limit), cloud_confirmed=True, llm_confirmed=D("0"))
    assert (usage.stage, usage.remaining, usage.over_by, usage.projected_over_by) == (STOP_RUNNING, 0, 0, 0)


@pytest.mark.parametrize("limit,used", [("100.000006", "90.00000540"), ("100.000004", "90.00000360")])
def test_exactly_ninety_percent_of_a_limit_with_more_digits_stops(limit, used):
    assert report(used, limit=limit).stage == STOP_RUNNING


def test_a_very_large_total_is_judged_without_an_error():
    assert report("1000000000000").stage == STOP_RUNNING
    assert check_budget(D("100"), D("1000000000000"), quote("1")).status == EXCEEDED


def test_thresholds_can_be_changed_by_the_institution():
    changed = Thresholds(notice=10, caution=20, block_new=30, stop_running=40)
    assert report("30", thresholds=changed).stage == BLOCK_NEW
    assert report("30").stage is None


@pytest.mark.parametrize("kw", [
    {"notice": 0}, {"stop_running": 101}, {"caution": 50}, {"block_new": 95}, {"notice": 50.0}, {"notice": True},
])
def test_thresholds_out_of_order_or_range_are_rejected(kw):
    with pytest.raises(ValueError):
        Thresholds(**kw)


@pytest.mark.parametrize("kw", [
    {"llm_unconfirmed_count": -1}, {"llm_unconfirmed_count": True}, {"llm_unconfirmed_max": D("1")},
    {"llm_unconfirmed_max": D("-1")}, {"planned_remaining": D("-1")}, {"planned_remaining": D("NaN")},
])
def test_bad_usage_inputs_are_rejected(kw):
    with pytest.raises(ValueError):
        report("1", **kw)


@pytest.mark.parametrize("kw", [{"cloud": "-1"}, {"cloud": "1", "llm": "-1"}, {"cloud": "1", "limit": "0"}])
def test_bad_amounts_are_rejected_by_the_usage_report(kw):
    with pytest.raises(ValueError):
        report(**kw)


def test_only_a_real_true_confirms_the_cloud_cost():
    assert report("82", confirmed="yes").actions_held


def test_the_smallest_accepted_limit_has_no_stage_before_anything_is_spent():
    result = usage_report(D("0.01"), cloud=D("0"), cloud_confirmed=True, llm_confirmed=D("0"),
                          thresholds=Thresholds(1, 2, 3, 4))
    assert (result.stage, result.remaining) == (None, D("0.01"))


@pytest.mark.parametrize("limit", ["0.0000005", "0.009999"])
def test_a_limit_below_the_minimum_is_rejected_by_the_usage_report(limit):
    with pytest.raises(ValueError):
        usage_report(D(limit), cloud=D("0"), cloud_confirmed=True, llm_confirmed=D("0"))
