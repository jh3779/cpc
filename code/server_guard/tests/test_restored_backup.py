"""오래된 백업을 복원한 뒤의 만료 무응답 삭제(D-123 ⑨·⑩ ㉡). SQLite는 늘, MySQL은 `SERVER_GUARD_TEST_MYSQL_URL`이 있으면 돈다.

복원하면 백업 뒤의 연장·응답·Discord 연결 변경이 DB에서 사라진다. 그래도 삭제 근거가 되살아나지 않아야 한다.
"""
from datetime import date, timedelta

import pytest

from server_guard import permit_db
from server_guard.discord_delivery_shared import SharedDeliveryStore
from server_guard.discord_notifications import DeliveryState, ExpiryNotice, resource_ref
from server_guard.permit_db import resume_after_restore, void_restored_permits
from test_db import db, empty  # noqa: F401 — pytest가 쓰는 fixture
from test_discord_responses_shared import (  # noqa: F401
    APPROVER, APPROVERS, MESSAGE, NOW, _alert, _click, _expiring, _presser, _store, seeded,
)

RESTORED, RESUMED = NOW + timedelta(hours=1), NOW + timedelta(hours=2)


def _tables(database, tx):
    if database.mysql:
        return [r["n"] for r in tx.all("SELECT table_name AS n FROM information_schema.tables WHERE table_schema = DATABASE()")]
    return [r["name"] for r in tx.all("SELECT name FROM sqlite_master WHERE type = 'table' AND name != 'sqlite_sequence'")]


def _backup(database):
    with database.transaction() as tx:
        return {table: tx.all(f"SELECT * FROM {table}") for table in _tables(database, tx)}


def _restore(database, saved):
    """DB 전체를 백업으로 되돌리고, 정해진 복원 정리까지 한다."""
    with database.transaction() as tx:
        tx.execute("SET FOREIGN_KEY_CHECKS = 0" if database.mysql else "PRAGMA defer_foreign_keys = ON")
        for table in saved:
            tx.execute(f"DELETE FROM {table}")
        for table, rows in saved.items():
            for row in rows:
                tx.insert(table, **row)
        if database.mysql:
            tx.execute("SET FOREIGN_KEY_CHECKS = 1")
    assert _backup(database) == saved
    with database.transaction() as tx:
        tx.execute("DELETE FROM guard_epoch")
        tx.insert("guard_epoch", scope=b"s", generation=1, tail=0, ready=0)
    void_restored_permits(database, now=RESTORED)


def _ready(database, number):
    return _store(database, NOW + timedelta(days=30)).deletion_ready(
        resource_ref(number), 1, 0, approver_channel=APPROVERS)


def _press(choice):
    def press(database):
        store = _presser(database)
        button = store.issue_button("due-1", choice, expires=NOW + timedelta(days=1))
        assert store.press(button, APPROVER, _click()).status == "applied"
    return press


def _sql(statement):
    def change(database):
        with database.transaction() as tx:
            tx.execute(statement)
    return change


CHANGES = {
    "extend": _press("extend:7"),
    "keep": _press("keep"),
    "stop": _press("stop"),
    "relink": _sql("UPDATE users SET link_version = link_version + 1 WHERE github_id = 1"),
    "unlink": _sql("DELETE FROM account_links WHERE github_id = 1"),
}


@pytest.mark.parametrize("change", CHANGES.values(), ids=CHANGES)
def test_a_change_lost_by_a_restore_does_not_lead_to_deletion(seeded, change):  # noqa: F811
    number, _ = _expiring(seeded)
    assert _ready(seeded, number)
    saved = _backup(seeded)
    change(seeded)
    assert not _ready(seeded, number)
    _restore(seeded, saved)
    assert not _ready(seeded, number)                   # 재개를 확인하기 전
    assert resume_after_restore(seeded, now=RESUMED) == 1
    assert not _ready(seeded, number)                   # 확인한 뒤에도 그 전의 알림은 쓰지 않는다
    with seeded.transaction() as tx:
        tx.execute("DELETE FROM db_restores")
    assert _ready(seeded, number)                       # 막은 것이 복원 기록임을 보인다


def _send(database, number, notice_id, at):
    notice = ExpiryNotice(notice_id, resource_ref(number), "expiry_day", date(2027, 1, 8), 1, "text",
                          "https://example.com", APPROVER)
    ledger, minute = SharedDeliveryStore(database), timedelta(minutes=1)
    claim = ledger.claim(notice, APPROVERS, at, minute, minute, resource_no=number, response_gen=0, link_version=1)
    ledger.finish(notice, APPROVERS, claim.token, DeliveryState.DELIVERED, at, message_id=MESSAGE, sent_at=at)


@pytest.mark.parametrize("sent,ready", [(timedelta(minutes=30), False), (timedelta(hours=1, minutes=30), True)],
                         ids=["before-resume", "after-resume"])
def test_only_a_notice_sent_after_the_resume_counts(seeded, sent, ready):  # noqa: F811
    """복원 뒤에 새로 보낸 알림. 재개를 확인한 뒤에 보낸 것만 답할 기회를 새로 준 것이라 근거가 된다."""
    number, _ = _expiring(seeded, sent=False)
    with seeded.transaction() as tx:
        tx.execute("DELETE FROM bot_deliveries")
    saved = _backup(seeded)
    _restore(seeded, saved)
    _send(seeded, number, "due-2", RESTORED + sent)
    assert not _ready(seeded, number)
    resume_after_restore(seeded, now=RESUMED)
    assert _ready(seeded, number) is ready


def test_a_second_restore_holds_deletion_again(seeded):  # noqa: F811
    number, _ = _expiring(seeded, sent=False)
    saved = _backup(seeded)
    _restore(seeded, saved)
    resume_after_restore(seeded, now=RESUMED)
    with seeded.transaction() as tx:
        tx.insert("db_restores", restored_at=(RESUMED + timedelta(minutes=1)).isoformat())
        tx.execute("DELETE FROM bot_deliveries")
    _send(seeded, number, "due-2", RESUMED + timedelta(hours=1))
    assert not _ready(seeded, number)


def test_resume_confirms_each_restore_once_and_only_after_it(db):  # noqa: F811
    assert resume_after_restore(db, now=RESUMED) == 0
    with db.transaction() as tx:
        tx.insert("db_restores", restored_at=RESTORED.isoformat())
    for wrong in (RESTORED, NOW, RESUMED.replace(tzinfo=None)):
        with pytest.raises(ValueError):
            resume_after_restore(db, now=wrong)
    assert resume_after_restore(db, now=RESUMED) == 1
    assert resume_after_restore(db, now=RESUMED + timedelta(days=1)) == 0
    with db.transaction() as tx:
        assert tx.one("SELECT resumed_at FROM db_restores")["resumed_at"] == RESUMED.isoformat()


def test_the_resume_command_needs_the_shared_db_and_hides_its_address(tmp_path, capsys):
    assert permit_db.main(["resume"], env={}) == 2
    assert permit_db.main(["resume"], env={"SERVER_GUARD_DB": "mysql://user:secret@10.0.0.1/cpc"}) == 1
    assert "secret" not in "".join(capsys.readouterr())
    url = f"sqlite:///{tmp_path / 'cpc.db'}"
    permit_db.Database(url).initialize_schema()
    assert permit_db.main(["resume"], env={"SERVER_GUARD_DB": url}) == 0
    assert "0건" in capsys.readouterr().out
