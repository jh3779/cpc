from contextlib import closing
from multiprocessing import get_context
import sqlite3

import pytest

from server_guard.recovery_barrier import Record, RecoveryBarrier
from server_guard.recovery_store import RecoveryStore


ROWS = [Record(1, "left", "approved", ("vol:a", "vol:b")),
        Record(2, "right", "approved", ("vol:b", "vol:c"))]
OK = dict(verified_tail=2, identities_restored=True, notifications_restored=True)


def store(path, head=lambda: (7, 2)):
    return RecoveryStore(lambda: sqlite3.connect(path), "test-scope", dialect="sqlite", verified_head=head)


def contender(path, wait, out, rid):
    gate = RecoveryBarrier()
    assert gate.reconcile(gate.freeze(7), ROWS, **OK)
    wait.wait(timeout=15)
    out.put(gate.claim(7, rid, store(path).persist))


def test_real_processes_compete_for_complete_bundle(tmp_path):
    path = tmp_path / "claims"
    db = store(path)
    db.initialize_test_schema()
    assert db.restore(7, ROWS, **OK)
    ctx = get_context("spawn")
    wait, out = ctx.Barrier(2), ctx.Queue()
    jobs = [ctx.Process(target=contender, args=(path, wait, out, row.request_id)) for row in ROWS]
    for job in jobs:
        job.start()
    for job in jobs:
        job.join(25)
        assert job.exitcode == 0
    assert sorted(out.get(timeout=1) for _ in jobs) == [False, True]
    with closing(sqlite3.connect(path)) as conn:
        assert conn.execute("SELECT count(*) FROM guard_request").fetchone() == (1,)
        assert conn.execute("SELECT count(*),count(distinct request_id) FROM guard_claim").fetchone() == (2, 1)
    newer = store(path, lambda: (8, 2))
    assert newer.restore(8, ROWS, **OK)
    assert not newer.persist(8, "new", ("vol:b",))
    assert not db.persist(7, "old", ("vol:d",))
    assert newer.persist(8, "new", ("vol:d",))


def test_cutover_failure_stays_frozen_and_head_change_rolls_back(tmp_path):
    path = tmp_path / "claims"
    db = store(path)
    db.initialize_test_schema()
    gate = db.restore(7, ROWS, **OK)
    heads = iter([(7, 2), (8, 2)])
    racing = store(path, lambda: next(heads))
    assert not gate.claim(7, "left", racing.persist)
    assert not gate.claim(7, "right", db.persist)
    with closing(sqlite3.connect(path)) as conn:
        assert not conn.execute("SELECT * FROM guard_request").fetchall()
        assert not conn.execute("SELECT * FROM guard_claim").fetchall()
    newer = store(path, lambda: (8, 2))
    assert not newer.restore(8, ROWS[:1], **OK)
    assert not db.persist(7, "left", ("vol:a",))
    assert not newer.persist(8, "left", ("vol:a",))
    assert not newer.restore(8, ROWS, **OK)


def test_duplicate_and_dead_database_never_authorize(tmp_path):
    path = tmp_path / "claims"
    db = store(path)
    db.initialize_test_schema()
    assert db.restore(7, ROWS, **OK)
    assert db.persist(7, "left", ("vol:a",))
    assert not db.persist(7, "left", ("vol:b",))
    assert not db.persist(7, "right", ("vol:a",))
    with pytest.raises(sqlite3.OperationalError):
        store(tmp_path / "empty").persist(7, "other", ("vol:d",))


@pytest.mark.parametrize("committed", [False, True])
def test_lost_commit_confirmation_blocks_old_worker_and_preserves_claim(tmp_path, committed):
    path = tmp_path / "claims"
    db = store(path)
    db.initialize_test_schema()
    gate = db.restore(7, ROWS, **OK)

    class Lost(sqlite3.Connection):
        def commit(self):
            if committed:
                super().commit()
            raise sqlite3.OperationalError("lost commit confirmation")

    broken = RecoveryStore(lambda: sqlite3.connect(path, factory=Lost), "test-scope",
                           dialect="sqlite", verified_head=lambda: (7, 2))
    assert not gate.claim(7, "left", broken.persist)
    assert not gate.claim(7, "right", db.persist)
    with closing(sqlite3.connect(path)) as conn:
        assert conn.execute("SELECT count(*) FROM guard_claim").fetchone() == (2 if committed else 0,)
    # 외부 대조에서 미실행으로 확인한 경우에만 다음 세대에서 재개한다.
    new = store(path, lambda: (8, 2))
    recovered = new.restore(8, ROWS, **OK)
    assert recovered.claim(8, "left", new.persist) is (not committed)
    assert not recovered.claim(8, "right", new.persist)


def test_disjoint_requests_persist_independently(tmp_path):
    db = store(tmp_path / "claims")
    db.initialize_test_schema()
    rows = [ROWS[0], Record(2, "right", "approved", ("vol:c",))]
    gate = db.restore(7, rows, **OK)
    assert all(gate.claim(7, row.request_id, db.persist) for row in rows)


def test_freeze_precedes_external_publication_and_drains_claims(tmp_path):
    path = tmp_path / "claims"
    db = store(path)
    db.initialize_test_schema()
    old = db.restore(7, ROWS, **OK)
    assert not db.freeze_for_cutover(6, 2)
    assert db.freeze_for_cutover(7, 2)
    assert not db.freeze_for_cutover(7, 2)
    assert not old.claim(7, "left", db.persist)
    new = store(path, lambda: (8, 2))
    gate = new.restore(8, ROWS, **OK)
    assert not db.freeze_for_cutover(7, 2)
    assert gate.claim(8, "right", new.persist)


def test_authority_rotates_between_last_check_and_commit(tmp_path):
    from threading import Event, Thread

    path = tmp_path / "claims"
    db = store(path)
    db.initialize_test_schema()
    old = db.restore(7, ROWS, **OK)
    committing, changed = Event(), Event()

    class Delayed(sqlite3.Connection):
        def commit(self):
            committing.set()
            assert changed.wait(5)
            super().commit()

    def publish():
        assert committing.wait(5)
        changed.set()

    racing = RecoveryStore(lambda: sqlite3.connect(path, factory=Delayed), "test-scope",
                           dialect="sqlite", verified_head=lambda: (8 if changed.is_set() else 7, 2))
    worker = Thread(target=publish)
    worker.start()
    assert not old.claim(7, "left", racing.persist)
    worker.join(6)
    assert changed.is_set() and not worker.is_alive()
    with closing(sqlite3.connect(path)) as conn:
        assert conn.execute("SELECT count(*) FROM guard_claim").fetchone() == (2,)
    assert not old.claim(7, "right", db.persist)
    new = store(path, lambda: (8, 2))
    gate = new.restore(8, ROWS, **OK)
    assert not gate.claim(8, "right", new.persist)
