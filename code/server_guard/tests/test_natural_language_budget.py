"""가짜 시계와 임시 파일의 자연어 예산 예약 시험."""
import json
import stat
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta, timezone
from decimal import Decimal
from fractions import Fraction
from threading import Barrier

import pytest

from server_guard import natural_language_budget as budgets

MODEL = "test-model"
# 가짜 단가로 입력 $0.025와 출력 $0.025를 합쳐 호출당 $0.05로 잡는다.
POLICY = budgets.ModelBudget(250, 100, Decimal("100"), Decimal("250"))


@pytest.fixture
def clock():
    current = [datetime(2026, 12, 13, 23, 59, tzinfo=UTC)]

    def now():
        return current[0]

    return now, current


@pytest.fixture
def ledger_path(tmp_path):
    return tmp_path / "natural-language-budget.json"


def make_budget(path, clock, policy=POLICY):
    return budgets.NaturalLanguageBudget(path, {MODEL: policy}, now=clock[0])


def test_cost_uses_each_model_token_cap_and_exact_decimal_rate():
    policy = budgets.ModelBudget(1, 2, Decimal("0.10"), Decimal("0.50"))
    assert policy.maximum_cost_usd() == Fraction(11, 10_000_000)


def test_reserves_until_the_exact_daily_limit_across_models(ledger_path, clock):
    other = budgets.ModelBudget(125, 100, Decimal("200"), Decimal("250"))
    ledger = budgets.NaturalLanguageBudget(ledger_path, {MODEL: POLICY, "other": other}, now=clock[0])
    first = ledger.reserve(request_id="first", model=MODEL)
    second = ledger.reserve(request_id="second", model="other")
    assert first.maximum_cost_usd == second.maximum_cost_usd == Fraction(1, 20)
    assert first.maximum_cost_usd + second.maximum_cost_usd == budgets.DAILY_BUDGET_USD
    assert first.utc_day == date(2026, 12, 13)
    assert json.loads(ledger_path.read_text()) == {"2026-12-13": {"first": "1/20", "second": "1/20"}}

    with pytest.raises(budgets.BudgetDenied, match="^daily_limit$"):
        ledger.reserve(request_id="third", model="other")


def test_a_request_costing_more_than_the_whole_budget_is_refused(ledger_path, clock):
    ledger = make_budget(ledger_path, clock, replace(POLICY, max_input_tokens=1_000))
    with pytest.raises(budgets.BudgetDenied, match="^daily_limit$"):
        ledger.reserve(request_id="too-expensive", model=MODEL)
    assert not ledger_path.exists()


def test_restart_and_new_utc_day_use_the_same_persistent_ledger(ledger_path, clock):
    make_budget(ledger_path, clock).reserve(request_id="before-restart", model=MODEL)
    restarted = make_budget(ledger_path, clock)
    restarted.reserve(request_id="after-restart", model=MODEL)
    with pytest.raises(budgets.BudgetDenied, match="^daily_limit$"):
        restarted.reserve(request_id="blocked", model=MODEL)

    local_zone = timezone(timedelta(hours=9))
    clock[1][0] = datetime(2026, 12, 14, 9, 0, tzinfo=local_zone)
    with pytest.raises(budgets.BudgetDenied, match="^duplicate$"):
        restarted.reserve(request_id="before-restart", model=MODEL)
    reservation = restarted.reserve(request_id="next-day", model=MODEL)
    assert reservation.utc_day == date(2026, 12, 14)
    assert json.loads(ledger_path.read_text()) == {
        "2026-12-13": {"before-restart": "1/20", "after-restart": "1/20"},
        "2026-12-14": {"next-day": "1/20"},
    }


@pytest.mark.parametrize(("request_ids", "expected"), [
    (["same"] * 5, ["accepted"] + ["duplicate"] * 4),
    (["a", "b", "c", "d", "e"], ["accepted"] * 2 + ["daily_limit"] * 3),
])
def test_concurrent_reservations_are_atomic_across_instances(ledger_path, clock, request_ids, expected):
    ready = Barrier(len(request_ids), timeout=5)

    def reserve(request_id):
        ledger = make_budget(ledger_path, clock)
        ready.wait()
        try:
            ledger.reserve(request_id=request_id, model=MODEL)
        except budgets.BudgetDenied as error:
            return error.reason
        return "accepted"

    with ThreadPoolExecutor(max_workers=len(request_ids)) as executor:
        assert sorted(executor.map(reserve, request_ids)) == sorted(expected)

    assert len(json.loads(ledger_path.read_text())["2026-12-13"]) == expected.count("accepted")


@pytest.mark.parametrize("changes", [
    {"max_input_tokens": 0},
    {"max_output_tokens": True},
    {"max_output_tokens": -1},
    {"input_usd_per_million": None},
    {"input_usd_per_million": Decimal("NaN")},
    {"output_usd_per_million": Decimal("Infinity")},
    {"output_usd_per_million": Decimal("-0.5")},
    {"output_usd_per_million": 0.5},
])
def test_invalid_caps_and_rates_are_refused_without_touching_the_ledger(ledger_path, clock, changes):
    ledger = make_budget(ledger_path, clock, replace(POLICY, **changes))
    with pytest.raises(budgets.BudgetDenied, match="^invalid_config$"):
        ledger.reserve(request_id="first", model=MODEL)
    assert not list(ledger_path.parent.iterdir())


def test_missing_path_or_model_configuration_refuses_the_reservation(ledger_path, clock):
    for path, models in (
        (None, {MODEL: POLICY}),
        ("", {MODEL: POLICY}),
        (ledger_path, None),
        (ledger_path, {"other": POLICY}),
    ):
        ledger = budgets.NaturalLanguageBudget(path, models, now=clock[0])
        with pytest.raises(budgets.BudgetDenied, match="^invalid_config$"):
            ledger.reserve(request_id="first", model=MODEL)
    assert not list(ledger_path.parent.iterdir())


@pytest.mark.parametrize("contents", [
    b"",
    b"not JSON",
    b"\xff",
    b"[]",
    b'{"2026-12-13": null}',
    b'{"2026-02-31": {}}',
    b'{"2026-12-13": {"old": "-1/20"}}',
    b'{"2026-12-13": {"old": "1/0"}}',
    b'{"2026-12-13": {"old": "1/20", "old": "1/20"}}',
    b'{"2026-12-13": {"old": "1/10", "another": "1/20"}}',
])
def test_bad_ledger_content_is_refused_without_resetting_it(ledger_path, clock, contents):
    ledger_path.write_bytes(contents)
    with pytest.raises(budgets.BudgetDenied, match="^ledger_unavailable$"):
        make_budget(ledger_path, clock).reserve(request_id="first", model=MODEL)
    assert ledger_path.read_bytes() == contents


def test_an_initialized_ledger_that_disappears_is_not_reset(ledger_path, clock):
    make_budget(ledger_path, clock).reserve(request_id="saved", model=MODEL)
    ledger_path.unlink()

    with pytest.raises(budgets.BudgetDenied, match="^ledger_unavailable$"):
        make_budget(ledger_path, clock).reserve(request_id="blocked", model=MODEL)
    assert not ledger_path.exists()


def test_ledger_read_error_refuses_the_reservation(ledger_path, clock, monkeypatch):
    ledger = make_budget(ledger_path, clock)
    ledger.reserve(request_id="saved", model=MODEL)
    original = ledger_path.read_bytes()

    def denied_read(*args, **kwargs):
        raise PermissionError("read denied")

    with monkeypatch.context() as patch:
        patch.setattr(type(ledger_path), "read_text", denied_read)
        with pytest.raises(budgets.BudgetDenied, match="^ledger_unavailable$"):
            ledger.reserve(request_id="blocked", model=MODEL)
    assert ledger_path.read_bytes() == original


def test_lock_failure_prevents_a_reservation(ledger_path, clock, monkeypatch):
    def denied_lock(*args):
        raise OSError("lock failed")

    monkeypatch.setattr(budgets.fcntl, "flock", denied_lock)
    with pytest.raises(budgets.BudgetDenied, match="^ledger_unavailable$"):
        make_budget(ledger_path, clock).reserve(request_id="first", model=MODEL)
    assert not ledger_path.exists()


def test_unavailable_file_locking_prevents_a_reservation(ledger_path, clock, monkeypatch):
    monkeypatch.setattr(budgets, "fcntl", None)
    with pytest.raises(budgets.BudgetDenied, match="^ledger_unavailable$"):
        make_budget(ledger_path, clock).reserve(request_id="first", model=MODEL)
    assert not list(ledger_path.parent.iterdir())


@pytest.mark.parametrize("operation", ["fsync", "replace"])
def test_failed_write_does_not_replace_the_previous_reservations(ledger_path, clock, monkeypatch, operation):
    ledger = make_budget(ledger_path, clock)
    ledger.reserve(request_id="saved", model=MODEL)
    original = ledger_path.read_bytes()

    def failed_write(*args):
        raise OSError("write failed")

    with monkeypatch.context() as patch:
        patch.setattr(budgets.os, operation, failed_write)
        with pytest.raises(budgets.BudgetDenied, match="^ledger_unavailable$"):
            ledger.reserve(request_id="blocked", model=MODEL)

    assert ledger_path.read_bytes() == original
    assert set(ledger_path.parent.iterdir()) == {ledger_path, ledger_path.with_suffix(".json.lock")}
    ledger.reserve(request_id="blocked", model=MODEL)


def test_failed_directory_sync_denies_the_call_and_keeps_a_visible_reservation(ledger_path, clock, monkeypatch):
    real_fsync = budgets.os.fsync

    def fail_directory_sync(fd):
        if stat.S_ISDIR(budgets.os.fstat(fd).st_mode):
            raise OSError("directory sync failed")
        real_fsync(fd)

    ledger = make_budget(ledger_path, clock)
    with monkeypatch.context() as patch:
        patch.setattr(budgets.os, "fsync", fail_directory_sync)
        with pytest.raises(budgets.BudgetDenied, match="^ledger_unavailable$"):
            ledger.reserve(request_id="uncertain", model=MODEL)

    with pytest.raises(budgets.BudgetDenied, match="^duplicate$"):
        make_budget(ledger_path, clock).reserve(request_id="uncertain", model=MODEL)


def _dispatched(ledger_path, clock):
    ledger = make_budget(ledger_path, clock)
    reservation = ledger.reserve(request_id="first", model=MODEL)
    ledger.confirm_dispatch(reservation)
    return ledger, reservation


def test_usage_is_recorded_only_when_the_cost_matches_the_recalculated_cost(ledger_path, clock):
    """호출자가 넘긴 비용이 토큰 수로 다시 계산한 값과 다르면 원장에 쓰지 않는다(상한 안쪽이어도)."""
    ledger, reservation = _dispatched(ledger_path, clock)
    assert POLICY.cost_usd(100, 40) == Fraction(1, 50)
    before = ledger_path.read_bytes()

    # 0보다 크고 예약액(1/20) 이하라서 재계산 대조만이 이 값을 막는다.
    with pytest.raises(budgets.BudgetDenied, match="^invalid_request$"):
        ledger.record_usage(reservation, input_tokens=100, output_tokens=40, calculated_cost_usd=Fraction(1, 40))
    assert ledger_path.read_bytes() == before

    ledger.record_usage(reservation, input_tokens=100, output_tokens=40, calculated_cost_usd=Fraction(1, 50))
    assert json.loads(ledger_path.read_text())["2026-12-13"]["first"] == {
        "cost": "1/20",
        "dispatched": True,
        "usage": {
            "model": MODEL,
            "input_tokens": 100,
            "output_tokens": 40,
            "calculated_cost_usd": "1/50",
            "pricing_version": "unversioned",
        },
    }


def test_a_second_usage_record_for_the_same_reservation_is_refused(ledger_path, clock):
    """같은 예약의 사용량은 한 번만 쓴다. 두 번째 기록이 첫 기록을 덮어쓰지 않는다."""
    ledger, reservation = _dispatched(ledger_path, clock)
    ledger.record_usage(reservation, input_tokens=100, output_tokens=40, calculated_cost_usd=Fraction(1, 50))
    before = ledger_path.read_bytes()

    # 두 번째 값도 그 자체로는 유효하다(재계산과 일치, 상한 안쪽). 중복 검사만이 이것을 막는다.
    assert POLICY.cost_usd(50, 20) == Fraction(1, 100)
    with pytest.raises(budgets.BudgetDenied, match="^duplicate$"):
        ledger.record_usage(reservation, input_tokens=50, output_tokens=20, calculated_cost_usd=Fraction(1, 100))
    assert ledger_path.read_bytes() == before


def _ledger_with_usage_cost(calculated):
    entry = {
        "cost": "1/20",
        "dispatched": True,
        "usage": {
            "model": MODEL,
            "input_tokens": 1,
            "output_tokens": 0,
            "calculated_cost_usd": calculated,
            "pricing_version": "unversioned",
        },
    }
    return json.dumps({"2026-12-13": {"old": entry}}).encode()


def test_a_stored_usage_cost_above_its_reservation_is_refused_on_read(ledger_path, clock):
    """원장에 적힌 사용 비용이 그 예약액보다 크면 원장을 믿지 않고 새 예약을 거절한다(원장은 그대로 둔다)."""
    contents = _ledger_with_usage_cost("1/10")
    ledger_path.write_bytes(contents)
    with pytest.raises(budgets.BudgetDenied, match="^ledger_unavailable$"):
        make_budget(ledger_path, clock).reserve(request_id="first", model=MODEL)
    assert ledger_path.read_bytes() == contents


def test_a_stored_usage_cost_equal_to_its_reservation_is_accepted_on_read(ledger_path, clock):
    """상한은 예약액과 같을 때까지 허용한다(경계)."""
    ledger_path.write_bytes(_ledger_with_usage_cost("1/20"))
    reservation = make_budget(ledger_path, clock).reserve(request_id="first", model=MODEL)
    assert reservation.maximum_cost_usd == Fraction(1, 20)

