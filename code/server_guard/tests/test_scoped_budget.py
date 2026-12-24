"""범위별 예약과 재시작 대역 시험."""
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from threading import Event

import pytest

from server_guard.natural_language_budget import BudgetDenied, ModelBudget, NaturalLanguageBudget


from server_guard.scoped_budget import ScopedBudget


def service(tmp_path, stores):
    return ScopedBudget(tmp_path / "claims", stores, {s: 1 for s in stores})


def fixtures(path):
    model = ModelBudget(8, 8, Decimal("1"), Decimal("1"))
    return {scope: NaturalLanguageBudget(path / scope, {"mock": model})
            for scope in ("total", "org-x", "user-a", "user-b")}


@pytest.mark.parametrize("scope", ["total", "org-x", "user-a"])
def test_invalid_ledger_or_budget_never_dispatches(tmp_path, scope):
    stores = fixtures(tmp_path)
    calls = []
    stores[scope] = NaturalLanguageBudget(None, {})
    assert not service(tmp_path, stores).submit("r", "a", "x", model="mock", send=lambda: calls.append(1))
    stores[scope] = NaturalLanguageBudget(tmp_path / "over", {"mock": ModelBudget(1, 1, Decimal("1000000"), Decimal("1"))})
    assert not service(tmp_path, stores).submit("r2", "a", "x", model="mock", send=lambda: calls.append(1))
    assert not calls


def test_in_flight_and_restart(tmp_path):
    client = service(tmp_path, fixtures(tmp_path))
    started, release = Event(), Event()
    calls = []

    def send():
        calls.append(1)
        started.set()
        assert release.wait(5)
        return 1, 1

    with ThreadPoolExecutor(max_workers=1) as pool:
        result = pool.submit(client.submit, "r", "a", "x", model="mock", send=send)
        assert started.wait(5)
        try:
            assert not client.submit("s", "b", "x", model="mock", send=send)
        finally:
            release.set()
        assert result.result()
    assert not service(tmp_path, fixtures(tmp_path)).submit("r", "a", "x", model="mock", send=send)
    assert calls == [1]


def test_response_loss_across_workers(tmp_path):
    first = service(tmp_path, fixtures(tmp_path))
    second = service(tmp_path, fixtures(tmp_path))

    def lost():
        raise TimeoutError()

    with pytest.raises(TimeoutError):
        first.submit("lost", "a", "x", model="mock", send=lost)
    for job in ("lost", "new"):
        assert not second.submit(job, "a", "x", model="mock", send=lambda: pytest.fail("repeat"))


def test_missing_scope_performs_no_call(tmp_path):
    stores = fixtures(tmp_path)
    assert not service(tmp_path, stores).submit("bad", "absent", "x", model="mock", send=lambda: pytest.fail())
