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


def test_distinct_barriers_share_an_atomic_durable_resource_claim(tmp_path):
    import sqlite3
    from contextlib import closing
    from threading import Barrier

    path = tmp_path / "claims.db"
    with closing(sqlite3.connect(path)) as db, db:
        db.executescript("""
            CREATE TABLE epoch(value INTEGER);
            INSERT INTO epoch VALUES(7);
            CREATE TABLE claims(resource TEXT PRIMARY KEY, request TEXT NOT NULL);
        """)
    contenders = Barrier(2, timeout=10)

    def persist(generation, request, targets):
        with closing(sqlite3.connect(path)) as db:
            contenders.wait()
            try:
                with db:
                    db.execute("BEGIN IMMEDIATE")
                    if db.execute("SELECT value FROM epoch").fetchone() != (generation,):
                        return False
                    db.executemany("INSERT INTO claims VALUES(?,?)", [(key, request) for key in targets])
            except sqlite3.IntegrityError:
                return False
        return True

    rows = [Record(1, "one", "approved", ("a", "shared")), Record(2, "two", "approved", ("b", "shared"))]

    def compete(row):
        barrier = RecoveryBarrier()
        generation = barrier.freeze(7)
        assert restore(barrier, generation, rows)
        return barrier.claim(generation, row.request_id, persist)

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(compete, rows))
    assert sum(results) == 1 and not contenders.broken
    winner = rows[results.index(True)]
    with closing(sqlite3.connect(path)) as db:
        assert set(db.execute("SELECT resource,request FROM claims")) == {
            (key, winner.request_id) for key in winner.resource_ids}
