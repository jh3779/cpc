import pytest

from server_guard.poc_budget import ROLES, Budget, BudgetExceeded


def _budget(max_calls=40, max_tokens=4000, max_cost_usd=4.0, price_in=1.0, price_out=2.0):
    return Budget(max_calls, max_tokens, max_cost_usd, price_in, price_out)


def _usage(tokens_in, tokens_out):
    return {"prompt_tokens": tokens_in, "completion_tokens": tokens_out}


def _stop_reason(target):
    with pytest.raises(BudgetExceeded) as exc:
        target.reserve()
    return exc.value.reason


def test_new_budget_is_empty():
    assert _budget().summary() == {"calls": 0, "input_tokens": 0, "output_tokens": 0, "cost_usd": 0.0,
                                   "unmeasured_calls": 0, "stop_reason": None, "by_role": {}}


def test_counts_calls_tokens_and_cost():
    budget = _budget(price_in=2.0, price_out=10.0, max_tokens=10_000_000, max_cost_usd=100.0)
    budget.reserve()
    budget.record(_usage(1_000_000, 500_000))
    summary = budget.summary()
    assert (summary["calls"], summary["input_tokens"], summary["output_tokens"]) == (1, 1_000_000, 500_000)
    assert summary["cost_usd"] == pytest.approx(7.0)


def test_call_cap_blocks_next_request_without_counting_it():
    budget = _budget(max_calls=2)
    budget.reserve()
    budget.reserve()
    assert _stop_reason(budget) == "calls"
    assert budget.summary()["calls"] == 2
    assert budget.summary()["stop_reason"] == "calls"


@pytest.mark.parametrize("kwargs, usage, reason", [
    ({"max_tokens": 100}, _usage(80, 40), "tokens"),
    ({"max_cost_usd": 0.5, "max_tokens": 10_000_000}, _usage(1_000_000, 0), "cost"),
])
def test_last_request_may_overshoot_then_stops(kwargs, usage, reason):
    budget = _budget(**kwargs)
    budget.reserve()
    budget.record(usage)
    assert _stop_reason(budget) == reason


@pytest.mark.parametrize("usage", [None, {}, {"prompt_tokens": 1}, {"completion_tokens": 1},
                                   {"prompt_tokens": "1", "completion_tokens": 1}])
def test_missing_usage_is_unmeasured_and_call_stays_counted(usage):
    budget = _budget()
    budget.reserve()
    budget.record(usage)
    summary = budget.summary()
    assert (summary["calls"], summary["unmeasured_calls"], summary["input_tokens"]) == (1, 1, 0)


def test_each_role_gets_equal_share_and_remainder_is_dropped():
    budget = _budget(max_calls=41)
    for name in ROLES:
        role = budget.for_role(name)
        for _ in range(10):
            role.reserve()
        assert _stop_reason(role) == "calls"
    assert budget.summary()["calls"] == 40


def test_unused_share_is_not_passed_to_another_role():
    budget = _budget(max_calls=8)
    budget.for_role("language")
    role = budget.for_role("db_env")
    role.reserve()
    role.reserve()
    assert _stop_reason(role) == "calls"
    summary = budget.summary()
    assert summary["by_role"]["db_env"]["stop_reason"] == "calls"
    assert summary["by_role"]["language"]["stop_reason"] is None


def test_role_stop_reason_also_shows_in_total():
    budget = _budget(max_calls=8)
    role = budget.for_role("db_env")
    role.reserve()
    role.reserve()
    assert _stop_reason(role) == "calls"
    summary = budget.summary()
    assert (summary["calls"], summary["stop_reason"]) == (2, "calls")


@pytest.mark.parametrize("kwargs, reason", [({"max_calls": 3}, "calls"), ({"max_tokens": 3}, "tokens")])
def test_limit_below_role_count_blocks_every_role(kwargs, reason):
    budget = _budget(**kwargs)
    for name in ROLES:
        assert _stop_reason(budget.for_role(name)) == reason
    assert budget.summary()["calls"] == 0


def test_zero_prices_leave_only_call_and_token_limits():
    budget = _budget(max_calls=2, max_tokens=10_000_000, price_in=0, price_out=0)
    budget.reserve()
    budget.record(_usage(1_000_000, 1_000_000))
    budget.reserve()
    assert budget.summary()["cost_usd"] == 0.0
    assert _stop_reason(budget) == "calls"


def test_same_role_name_keeps_its_usage():
    budget = _budget(max_calls=4)
    budget.for_role("db_env").reserve()
    assert _stop_reason(budget.for_role("db_env")) == "calls"


def test_role_usage_is_added_to_total():
    budget = _budget()
    role = budget.for_role("entrypoint")
    role.reserve()
    role.record(_usage(10, 5))
    summary = budget.summary()
    assert (summary["calls"], summary["input_tokens"], summary["output_tokens"]) == (1, 10, 5)
    assert summary["by_role"]["entrypoint"]["cost_usd"] == pytest.approx(summary["cost_usd"])


def test_total_cap_stops_a_role_that_still_has_share():
    budget = _budget(max_tokens=400)
    first = budget.for_role("language")
    first.reserve()
    first.record(_usage(400, 0))
    assert _stop_reason(budget.for_role("db_env")) == "tokens"


def test_unknown_role_is_rejected():
    with pytest.raises(ValueError):
        _budget().for_role("database")


@pytest.mark.parametrize("field, value", [
    ("max_calls", 0), ("max_calls", None), ("max_calls", True), ("max_tokens", 0), ("max_tokens", 1.5),
    ("max_cost_usd", 0), ("max_cost_usd", float("inf")), ("price_in", -1), ("price_out", None),
])
def test_invalid_limits_are_rejected(field, value):
    with pytest.raises(ValueError):
        _budget(**{field: value})
