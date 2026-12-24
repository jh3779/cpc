from concurrent.futures import ThreadPoolExecutor

import pytest

from server_guard.recovery_barrier import RecoveryBarrier, Record


def restore(b, g, rows, tail=2):
    return b.reconcile(g, rows, verified_tail=tail, identities_restored=True, notifications_restored=True)


@pytest.mark.parametrize("end", ["started", "completed", "cancelled", "extended", "unknown", "link_changed", "admin_changed"])
def test_backup_never_reopens_finished_or_uncertain_request(end):
    b = RecoveryBarrier()
    g = b.freeze(1)
    backup = [Record(1, "req", "approved", ("a",))]
    assert not restore(b, g, backup)
    assert not b.claim(g, "req", lambda *_: True)
    assert restore(b, g, backup + [Record(2, "req", end)])
    assert not b.claim(g, "req", lambda *_: True)


def test_cutover_and_concurrency():
    b = RecoveryBarrier()
    g = b.freeze(1)
    rows = [Record(1, "req", "approved", ("a",))]
    assert restore(b, g, rows, 1)
    next_gen = b.freeze(2)
    assert not b.claim(g, "req", lambda *_: True)
    assert not restore(b, g, rows, 1)
    assert restore(b, next_gen, rows, 1)
    with ThreadPoolExecutor(max_workers=4) as pool:
        assert sum(pool.map(lambda _: b.claim(next_gen, "req", lambda *_: True), range(8))) == 1


def test_ambiguous_write_stays_blocked():
    b = RecoveryBarrier()
    g = b.freeze(1)
    assert restore(b, g, [Record(1, "req", "approved", ("a",))], 1)
    assert not b.claim(g, "req", lambda *_: 1 / 0)
    assert not b.claim(g, "req", lambda *_: True)


def test_two_distinct_approvals_share_the_resource_lock():
    b = RecoveryBarrier()
    g = b.freeze(7)
    rows = [Record(1, "one", "approved", ("a", "b")), Record(2, "two", "approved", ("b", "c"))]
    assert restore(b, g, rows)
    results = []
    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sum(pool.map(lambda rid: b.claim(g, rid, lambda *data: results.append(data) is None), ("one", "two"))) == 1
    assert len(results) == 1 and results[0][0] == g


def test_unknown_prevents_reapproval_for_same_target():
    b = RecoveryBarrier()
    g = b.freeze(3)
    rows = [Record(1, "old", "approved", ("a",)), Record(2, "old", "unknown"),
            Record(3, "new", "approved", ("a",))]
    assert restore(b, g, rows, 3)
    assert not b.claim(g, "new", lambda *_: pytest.fail())
    with pytest.raises(ValueError):
        b.freeze(g)


@pytest.mark.parametrize("rows", [[Record(True, "r", "approved", ("x",))], [Record(1, "r", "approved")],
                                  [Record(1, "r", "approved", ("x", "x"))]])
def test_invalid_record_never_opens_barrier(rows):
    b = RecoveryBarrier()
    assert not restore(b, b.freeze(1), rows, 1)


def test_ambiguous_claim_requires_a_fresh_generation_before_reconciliation():
    b = RecoveryBarrier()
    g = b.freeze(9)
    rows = [Record(1, "r", "approved", ("v",))]
    assert restore(b, g, rows, 1)
    assert not b.claim(g, "r", lambda *_: None)
    assert not restore(b, g, rows, 1)
    assert not b.claim(g, "r", lambda *_: pytest.fail())
    with pytest.raises(ValueError):
        b.freeze(g)
    assert not restore(b, g, rows, 1)
    assert restore(b, b.freeze(10), rows + [Record(2, "r", "unknown")])
    assert not b.claim(10, "r", lambda *_: pytest.fail())
