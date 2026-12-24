"""D-131 변환기의 수락 조건. SQLite 임시 표만 사용하는 계약 예제다."""
import sqlite3
from contextlib import closing
from concurrent.futures import ThreadPoolExecutor
from threading import Event

from server_guard.recovery_barrier import cutover_notifications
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


class Queue:
    """대역 하나마다 다른 파일을 쓴다. 임대는 트랜잭션 종료 뒤에도 남는다."""

    def __init__(self, path, *, enabled=False, rows=()):
        self.path = path
        with closing(sqlite3.connect(path)) as db, db:
            db.executescript("""
                CREATE TABLE worker(enabled INTEGER);
                CREATE TABLE queue(resource TEXT, kind TEXT, day TEXT, assignment INTEGER, destination TEXT,
                    state TEXT, PRIMARY KEY(resource,kind,day,assignment,destination));
            """)
            db.execute("INSERT INTO worker VALUES(?)", (enabled,))
            db.executemany("INSERT INTO queue VALUES(?,?,?,?,?, 'ready')", rows)

    def freeze(self):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("UPDATE worker SET enabled=0")
        return True

    def drained_snapshot(self):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("BEGIN")
            if db.execute("SELECT enabled FROM worker").fetchone() != (0,):
                return None
            if db.execute("SELECT 1 FROM queue WHERE state='leased'").fetchone():
                return None
            return tuple(db.execute("SELECT * FROM queue ORDER BY rowid"))

    def install_and_enable(self, rows):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            if db.execute("SELECT enabled FROM worker").fetchone() != (0,):
                return False
            db.executemany("INSERT INTO queue VALUES(?,?,?,?,?,?)", rows)
            db.execute("UPDATE worker SET enabled=1")
        return True

    def claim(self, key):
        with closing(sqlite3.connect(self.path)) as db, db:
            return db.execute("""UPDATE queue SET state='leased'
                WHERE (resource,kind,day,assignment,destination)=(?,?,?,?,?) AND state='ready'
                AND EXISTS(SELECT 1 FROM worker WHERE enabled=1)""", key).rowcount == 1

    def finish(self, key):
        with closing(sqlite3.connect(self.path)) as db, db:
            assert db.execute("""UPDATE queue SET state='sent'
                WHERE (resource,kind,day,assignment,destination)=(?,?,?,?,?) AND state='leased'""", key).rowcount == 1


def test_cutover_drains_a_live_worker_before_copying_independent_stores(tmp_path):
    variants = [("r", "expiry", *k) for k in [("d1", 1, "a"), ("d2", 1, "a"), ("d1", 2, "a"), ("d1", 1, "b")]]
    old = Queue(tmp_path / "old.db", enabled=True, rows=variants)
    new = Queue(tmp_path / "new.db")
    sent = []
    leased, resume, copying, commit = (Event() for _ in range(4))

    def previous_worker():
        assert old.claim(variants[0])
        leased.set()
        assert resume.wait(10)
        sent.append(variants[0])
        old.finish(variants[0])

    def history(rows):
        assert [row[:-1] for row in rows if row[-1] == "sent"] == sent
        copying.set()
        assert commit.wait(10)
        return True

    with ThreadPoolExecutor(max_workers=3) as pool:
        worker = pool.submit(previous_worker)
        try:
            assert leased.wait(10)
            assert not cutover_notifications(old, new, verify_history=lambda _: pytest.fail("lease active"))
            assert not old.claim(variants[1]) and not new.claim(variants[0])
            assert new.drained_snapshot() == ()
        finally:
            resume.set()
        worker.result()
        assert not cutover_notifications(old, new, verify_history=lambda _: False)
        assert not new.claim(variants[1])
        transfer = pool.submit(cutover_notifications, old, new, verify_history=history)
        try:
            assert copying.wait(10)
            assert not old.claim(variants[1]) and not new.claim(variants[1])
        finally:
            commit.set()
        assert transfer.result()
        for key in variants:
            assert not old.claim(key)
            winners = sum(pool.map(new.claim, [key, key]))
            assert winners == int(key != variants[0])
            if winners:
                sent.append(key)
                new.finish(key)
    assert sent == variants
    assert not cutover_notifications(old, new, verify_history=lambda _: True)
