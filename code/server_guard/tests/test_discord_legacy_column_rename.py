"""이름 변경(`assignment` → `creator_seq`) 전에 만든 DB 파일을 새 코드가 제자리에서 옮기는지 본다. 실제 Discord·클라우드는 호출하지 않는다."""
import sqlite3
import threading
from datetime import datetime, timezone

import pytest

from server_guard.discord_notifications import DeliveryStore, rename_legacy_column
from server_guard.discord_responses import ResponseStore
from server_guard.discord_watchdog import WatchStore

NOW = datetime(2026, 12, 24, 3, tzinfo=timezone.utc)

# 이름을 바꾸기 전 코드가 만들던 표 그대로(열 이름만 옛것).
_OLD_SHARED = """
CREATE TABLE notification_delivery (
    resource_id TEXT NOT NULL, kind TEXT NOT NULL, day TEXT NOT NULL,
    assignment_number INTEGER NOT NULL, destination TEXT NOT NULL, notice_id TEXT NOT NULL,
    channel_id TEXT NOT NULL, state TEXT NOT NULL, token TEXT, search_from REAL,
    available_at REAL NOT NULL, message_id TEXT, response_code INTEGER, sent_at REAL,
    PRIMARY KEY (resource_id, kind, day, assignment_number, destination)
);
CREATE TABLE response_resources (
    resource_id TEXT PRIMARY KEY, owner TEXT, assignment INTEGER NOT NULL,
    expires REAL, generation INTEGER NOT NULL DEFAULT 0,
    phase TEXT NOT NULL DEFAULT 'open', late INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE response_buttons (
    button TEXT PRIMARY KEY, resource_id TEXT NOT NULL,
    account TEXT NOT NULL, link_version INTEGER NOT NULL,
    assignment INTEGER NOT NULL, generation INTEGER NOT NULL,
    action TEXT NOT NULL, days INTEGER, expires REAL NOT NULL
);
CREATE TABLE expiry_approver_stops (
    resource_id TEXT NOT NULL, assignment INTEGER NOT NULL,
    PRIMARY KEY (resource_id, assignment)
);
INSERT INTO notification_delivery(resource_id,kind,day,assignment_number,destination,notice_id,channel_id,state,available_at)
    VALUES ('r1','expiry_day','2026-12-24',3,'ch:1','n1','c1','delivered',0.0);
INSERT INTO response_resources(resource_id,owner,assignment,phase) VALUES ('r1','alice',3,'hold_assignment');
INSERT INTO response_resources(resource_id,owner,assignment,phase) VALUES ('r2','bob',5,'open');
INSERT INTO response_buttons VALUES ('b1','r1','alice',1,3,0,'extend',7,9999999999.0);
INSERT INTO expiry_approver_stops VALUES ('r1',3);
"""
_OLD_WATCH = """
CREATE TABLE idle_button (
    button TEXT PRIMARY KEY, resource TEXT NOT NULL, account TEXT NOT NULL,
    assignment INTEGER NOT NULL, link_version INTEGER NOT NULL,
    expires REAL NOT NULL, used INTEGER NOT NULL DEFAULT 0
);
INSERT INTO idle_button(button,resource,account,assignment,link_version,expires) VALUES ('w1','r1','alice',4,1,9999999999.0);
"""


def _columns(path, table):
    with sqlite3.connect(path) as db:
        return [row[1] for row in db.execute(f"PRAGMA table_info({table})")]


def _old_shared_db(tmp_path):
    path = tmp_path / "shared.db"
    with sqlite3.connect(path) as db:
        db.executescript(_OLD_SHARED)
    return path


def _open_shared(path):
    DeliveryStore(path)
    return ResponseStore(path, account_of=lambda _: None, is_approver=lambda _: True, now=lambda: NOW)


def test_a_database_made_before_the_rename_keeps_its_rows_under_the_new_names(tmp_path):
    path = _old_shared_db(tmp_path)
    _open_shared(path)
    for table, old in (("notification_delivery", "assignment_number"), ("response_resources", "assignment"),
                       ("response_buttons", "assignment"), ("expiry_approver_stops", "assignment")):
        columns = _columns(path, table)
        assert "creator_seq" in columns and old not in columns, table
    with sqlite3.connect(path) as db:
        assert db.execute("SELECT resource_id, creator_seq, phase FROM response_resources ORDER BY resource_id").fetchall() == [
            ("r1", 3, "hold_creator_change"), ("r2", 5, "open")]  # 저장된 값 'hold_assignment'도 새 값으로
        assert db.execute("SELECT creator_seq FROM response_buttons").fetchall() == [(3,)]
        assert db.execute("SELECT creator_seq FROM expiry_approver_stops").fetchall() == [(3,)]
        assert db.execute("SELECT creator_seq FROM notification_delivery").fetchall() == [(3,)]


def test_the_response_store_alone_also_moves_the_delivery_column_it_reads(tmp_path):
    path = _old_shared_db(tmp_path)
    ResponseStore(path, account_of=lambda _: None, is_approver=lambda _: True, now=lambda: NOW)  # 전달 저장소를 먼저 열지 않아도
    assert "creator_seq" in _columns(path, "notification_delivery")


def test_the_watch_store_moves_the_idle_button_column(tmp_path):
    path = tmp_path / "watch.db"
    with sqlite3.connect(path) as db:
        db.executescript(_OLD_WATCH)
    WatchStore(str(path), now=lambda: NOW)
    columns = _columns(path, "idle_button")
    assert "creator_seq" in columns and "assignment" not in columns
    with sqlite3.connect(path) as db:
        assert db.execute("SELECT button, creator_seq FROM idle_button").fetchall() == [("w1", 4)]


def test_opening_a_moved_database_again_changes_nothing(tmp_path):
    path = _old_shared_db(tmp_path)
    _open_shared(path)
    with sqlite3.connect(path) as db:
        first = db.execute("SELECT * FROM response_resources ORDER BY resource_id").fetchall()
    _open_shared(path)
    with sqlite3.connect(path) as db:
        assert db.execute("SELECT * FROM response_resources ORDER BY resource_id").fetchall() == first


def test_a_new_database_is_created_with_the_new_names(tmp_path):
    path = tmp_path / "fresh.db"
    _open_shared(path)
    assert "creator_seq" in _columns(path, "response_resources")
    assert "creator_seq" in _columns(path, "notification_delivery")
    assert "assignment" not in _columns(path, "response_resources")


def test_renaming_a_column_of_a_table_that_does_not_exist_yet_does_nothing(tmp_path):
    with sqlite3.connect(tmp_path / "empty.db") as db:
        rename_legacy_column(db, "no_such_table", "assignment", "creator_seq")


def test_two_workers_opening_the_same_old_database_at_once_both_start(tmp_path):
    """열 확인과 이름 변경이 한 잠금 안에 있지 않으면, 둘 다 옛 이름을 본 뒤 한쪽이 `no such column`으로 시작에 실패한다."""
    workers = 6
    for round_ in range(5):
        folder = tmp_path / f"r{round_}"
        folder.mkdir()
        path = _old_shared_db(folder)
        barrier = threading.Barrier(workers)
        errors = []

        def open_store():
            try:
                barrier.wait()
                DeliveryStore(path)
            except Exception as error:  # noqa: BLE001 — 어떤 실패든 모아서 한 번에 보인다
                errors.append(f"{type(error).__name__}: {error}")

        threads = [threading.Thread(target=open_store) for _ in range(workers)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        assert errors == [], errors
        columns = _columns(path, "notification_delivery")
        assert "creator_seq" in columns and "assignment_number" not in columns
        with sqlite3.connect(path) as db:
            assert db.execute("SELECT creator_seq FROM notification_delivery").fetchall() == [(3,)]  # 행은 한 번만 옮겨졌다


def test_inside_a_transaction_the_rename_is_refused_and_the_callers_transaction_is_left_alone(tmp_path):
    path = tmp_path / "joined.db"
    with sqlite3.connect(path) as db:
        db.execute("CREATE TABLE t (a INTEGER, assignment INTEGER)")
    db = sqlite3.connect(path)
    try:
        db.execute("BEGIN")  # 쓰기 잠금을 아직 잡지 않는 일반 트랜잭션: 합류하면 동시 보호가 사라지므로 거부한다
        with pytest.raises(RuntimeError):
            rename_legacy_column(db, "t", "assignment", "creator_seq")
        assert db.in_transaction  # 호출한 쪽의 트랜잭션은 그대로다
        db.rollback()
    finally:
        db.close()
    assert _columns(path, "t") == ["a", "assignment"]  # 이름은 바뀌지 않았다


@pytest.mark.parametrize("table, old, new", [
    ("t; DROP TABLE x", "a", "b"), ("t", "a b", "b"), ("t", "a", "b); --"), ("", "a", "b"),
])
def test_odd_table_or_column_names_are_refused(tmp_path, table, old, new):
    with sqlite3.connect(tmp_path / "x.db") as db:
        with pytest.raises(ValueError):
            rename_legacy_column(db, table, old, new)
