"""D-131 변환기의 수락 조건. SQLite 임시 표만 사용하는 계약 예제다."""
import sqlite3
from contextlib import closing
from concurrent.futures import ThreadPoolExecutor
import pytest


@pytest.mark.parametrize("active", [(True, True), (False, True), (True,)])
def test_no_legacy_plan_is_assigned_using_membership_only(active):
    with closing(sqlite3.connect(":memory:")) as db:
        db.executescript("""
        CREATE TABLE old_plan(plan TEXT, github_id INTEGER);
        CREATE TABLE member(org TEXT, github_id INTEGER, active INTEGER);
        CREATE TABLE new_plan(plan TEXT, github_id INTEGER, member_id INTEGER, legacy INTEGER);
        INSERT INTO old_plan VALUES('p', 41);
        """)
        db.executemany("INSERT INTO member VALUES(?, 41, ?)", [(str(i), flag) for i, flag in enumerate(active)])
        db.execute("INSERT INTO new_plan SELECT plan, github_id, NULL, 1 FROM old_plan")
        assert db.execute("SELECT * FROM new_plan").fetchall() == [("p", 41, None, 1)]


def test_cutover_carries_all_delivery_dimensions_and_prevents_old_claims(tmp_path):
    path = tmp_path / "contract.db"
    variants = [("d1", 1, "a"), ("d2", 1, "a"), ("d1", 2, "a"), ("d1", 1, "b")]
    with closing(sqlite3.connect(path)) as db, db:
        db.executescript("""
        CREATE TABLE worker(store TEXT PRIMARY KEY, enabled INTEGER);
        INSERT INTO worker VALUES ('old',1),('new',0);
        CREATE TABLE source(day TEXT, assignment INTEGER, destination TEXT);
        CREATE TABLE queue(resource TEXT, kind TEXT, day TEXT, assignment INTEGER, destination TEXT,
                           sent INTEGER DEFAULT 0, UNIQUE(resource,kind,day,assignment,destination));
        """)
        db.executemany("INSERT INTO source VALUES(?,?,?)", variants)
        db.execute("UPDATE worker SET enabled=0 WHERE store='old'")
        db.execute("INSERT INTO queue SELECT 'r','expiry',day,assignment,destination,0 FROM source")
        db.execute("UPDATE worker SET enabled=1 WHERE store='new'")

    def claim(item):
        store, key = item
        with closing(sqlite3.connect(path)) as db, db:
            return db.execute("""UPDATE queue SET sent=1 WHERE sent=0 AND day=? AND assignment=?
                AND destination=? AND EXISTS(SELECT 1 FROM worker WHERE store=? AND enabled=1)""",
                              (*key, store)).rowcount

    jobs = [(store, key) for key in variants for store in ("old", "new", "new")]
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(claim, jobs))
    assert not any(results[::3])
    assert all(sum(results[i:i+3]) == 1 for i in range(0, len(results), 3))


def test_new_and_old_workers_cannot_both_claim_during_cutover(tmp_path):
    path = tmp_path / "lease.db"
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("CREATE TABLE worker (epoch INTEGER, leased INTEGER, verified INTEGER)")
        db.execute("INSERT INTO worker VALUES (1,1,0)")
        switch = "UPDATE worker SET epoch=2 WHERE epoch=1 AND leased=0 AND verified=1"
        assert db.execute(switch).rowcount == 0
        db.execute("UPDATE worker SET leased=0")
        assert db.execute(switch).rowcount == 0
        db.execute("UPDATE worker SET verified=1")
        assert db.execute(switch).rowcount == 1
        assert db.execute(switch).rowcount == 0
    with closing(sqlite3.connect(path)) as reopened:
        assert reopened.execute("SELECT epoch FROM worker").fetchone() == (2,)
