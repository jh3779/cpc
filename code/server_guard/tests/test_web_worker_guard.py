from types import SimpleNamespace

import pytest
from server_guard.web_worker_guard import RequestLimited, WorkerGuard


@pytest.mark.parametrize("category", ["login", "callback", "github", "approval", "upload"])
def test_shared_rate_and_concurrency(tmp_path, category):
    now = 10
    a, b = (WorkerGuard(tmp_path / "shared", clock=lambda: now) for _ in range(2))
    budget = SimpleNamespace(requests=2, concurrent=1, seconds=30)
    with a.slot(category, budget):
        with pytest.raises(RequestLimited):
            with b.slot(category, budget):
                pytest.fail()
    with pytest.raises(RuntimeError):
        with b.slot(category, budget):
            raise RuntimeError()
    with pytest.raises(RequestLimited) as limited:
        with a.slot(category, budget):
            pytest.fail()
    assert limited.value.retry_after == 30
    now += 30
    with a.slot(category, budget):
        pass


def test_revoke_and_periodic_reauthentication_are_independent(tmp_path):
    a, b = (WorkerGuard(tmp_path / "shared", clock=lambda: 20) for _ in range(2))
    previous = a.epoch(7)
    a.require_current(7, previous, issued_at=11, rotate_after=10)
    with pytest.raises(PermissionError):
        a.require_current(7, previous, issued_at=10, rotate_after=10)
    with pytest.raises(OSError):
        b.revoke(7, lambda _: (_ for _ in ()).throw(OSError()))
    with pytest.raises(PermissionError):
        a.require_current(7, previous, issued_at=11, rotate_after=10)
    assert a.epoch(8) == 0
