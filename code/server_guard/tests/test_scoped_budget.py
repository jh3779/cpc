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


def test_unknown_is_durable_before_dispatch_without_response(tmp_path):
    from contextlib import closing
    import sqlite3
    client = service(tmp_path, fixtures(tmp_path))

    class Crash(BaseException):
        pass

    def stop():
        with closing(sqlite3.connect(client.path)) as db:
            assert db.execute("SELECT state FROM budget_jobs").fetchone() == ("unknown",)
        raise Crash()

    with pytest.raises(Crash):
        client.submit("lost", "a", "x", model="mock", send=stop)
    fresh = service(tmp_path, fixtures(tmp_path))
    assert not fresh.reconcile("lost")
    assert not fresh.submit("lost", "a", "x", model="mock", send=lambda: pytest.fail())


def test_partial_usage_recovers_only_the_missing_ledgers(tmp_path, monkeypatch):
    from unittest.mock import Mock

    ledgers = fixtures(tmp_path)
    client = service(tmp_path, ledgers)
    send = Mock(return_value=(2, 3))
    recorded = Mock(wraps=ledgers["org-x"].record_usage)
    monkeypatch.setattr(ledgers["org-x"], "record_usage", recorded)
    with monkeypatch.context() as m:
        m.setattr(ledgers["total"], "record_usage", Mock(side_effect=OSError("interrupted")))
        assert not client.submit("j", "a", "x", model="mock", send=send)
        assert not client.submit("another", "a", "x", model="mock", send=send)
    fresh = service(tmp_path, ledgers)
    assert fresh.reconcile("j")
    assert not fresh.reconcile("j")
    assert send.call_count == recorded.call_count == 1
    assert not fresh.submit("j", "a", "x", model="mock", send=send)
    assert fresh.submit("another", "a", "x", model="mock", send=send)
    assert send.call_count == 2


def test_partial_reservation_never_sends_or_frees_the_occupied_slot(tmp_path):
    ledgers = fixtures(tmp_path)
    ledgers["org-x"] = NaturalLanguageBudget(None, {})
    assert not service(tmp_path, ledgers).submit("j", "a", "x", model="mock", send=lambda: pytest.fail())
    fresh = service(tmp_path, fixtures(tmp_path))
    assert not fresh.reconcile("j")
    assert not fresh.submit("next", "b", "x", model="mock", send=lambda: pytest.fail())


@pytest.mark.parametrize("fault", ["ok", "scope", "day", "job", "model", "pricing_version", "input_tokens",
                                   "output_tokens", "calculated_cost_usd", "cost", "no_reader", "error"])
def test_restart_between_ledger_and_marker_uses_only_exact_receipt(tmp_path, monkeypatch, fault):
    import json
    from unittest.mock import Mock

    ledgers = fixtures(tmp_path)
    client = service(tmp_path, ledgers)
    send = Mock(return_value=(1, 2))
    original = ledgers["org-x"].record_usage

    class Interrupted(BaseException):
        pass

    def crash(*args, **kwargs):
        original(*args, **kwargs)
        raise Interrupted()

    with monkeypatch.context() as patch:
        patch.setattr(ledgers["org-x"], "record_usage", crash)
        with pytest.raises(Interrupted):
            client.submit("job", "a", "x", model="mock", send=send)

    def read(scope, day, job):
        assert (scope, job) == ("org-x", "job")
        if fault == "error":
            raise OSError()
        row = json.loads((tmp_path / scope).read_text())[day][job]
        if fault == "cost":
            row["cost"] = "0"
        if fault in row["usage"]:
            row["usage"][fault] = True if fault == "input_tokens" else "other"
        return ("org-y" if fault == "scope" else scope, "old" if fault == "day" else day,
                "different" if fault == "job" else job), row

    before = (tmp_path / "org-x").read_bytes()
    fresh = ScopedBudget(client.path, fixtures(tmp_path), client.limits,
                         read_usage=None if fault == "no_reader" else read)
    assert fresh.reconcile("job") is (fault == "ok")
    assert (tmp_path / "org-x").read_bytes() == before
    assert not fresh.submit("job", "a", "x", model="mock", send=send)
    assert send.call_count == 1
    assert fresh.submit("next", "a", "x", model="mock", send=send) is (fault == "ok")
