"""공용 DB의 연결 저장(`org_connection_store`). `test_org_registration`의 시험을 이 저장소로 한 번 더 돌리고, DB에서만 생기는 일을 더 본다.

SQLite는 늘, MySQL은 `SERVER_GUARD_TEST_MYSQL_URL`이 있으면 돈다.
"""
from __future__ import annotations

import threading
from dataclasses import replace

import pytest

import test_org_aws_check as aws
from server_guard.org_aws import TEMPLATE_VERSIONS, CloudAccountConflict, OrgAwsError, new_external_id
from server_guard.org_connection_store import SharedConnectionStore
from server_guard.org_registration import ConnectionNotFound, ConnectionStateError, disconnect, issue, reopen, template_parameters
from test_db import db, empty  # noqa: F401 — pytest가 쓰는 fixture
from test_org_registration import *  # noqa: F401,F403 — 같은 시험을 이 저장소로 돌린다
from test_org_registration import ACCT, ACCT_2, NOW, ORG_A, ORG_B, _register, _usable


@pytest.fixture
def store(db):  # noqa: F811
    with db.transaction() as tx:
        for org in (ORG_A, ORG_B, "org_cccc3333"):
            tx.insert("institutions", institution_id=org)
    return SharedConnectionStore(db)


def _rows(database, table="cloud_accounts"):
    with database.transaction() as tx:
        return tx.all(f"SELECT * FROM {table}")


def _set(database, statement, *params):
    with database.transaction() as tx:
        return tx.execute(statement, params)


def test_every_state_survives_a_new_store_on_the_same_database(store, checks, db):
    def reread(connection):
        assert SharedConnectionStore(db).get(ORG_A, connection.connection_id) == connection
        return connection
    waiting = reread(issue(ORG_A, "cpc-", store=store))
    usable = reread(_register(store, waiting).connection)
    reread(disconnect(ORG_A, usable.connection_id, store=store, now=NOW))
    reread(reopen(ORG_A, usable.connection_id, store=store))


def test_an_unknown_institution_gets_no_connection(store, db):
    with pytest.raises(ConnectionNotFound):
        issue("org_nobody00", "cpc-", store=store)
    assert _rows(db) == []


def test_a_prefix_set_elsewhere_is_kept(store, db):
    _set(db, "UPDATE institutions SET tag_prefix = ? WHERE institution_id = ?", "abc-", ORG_A)
    with pytest.raises(ConnectionStateError):
        issue(ORG_A, "cpc-", store=store)
    assert issue(ORG_A, "abc-", store=store).tag_prefix == "abc-"


def test_a_refused_connection_does_not_leave_its_prefix_behind(store, db):
    taken = issue(ORG_A, "cpc-", store=store)
    with pytest.raises(CloudAccountConflict):
        store.open_pending(replace(taken, connection_id="c" * 32, org_ref=ORG_B, tag_prefix="abc-"))
    assert {r["institution_id"]: r["tag_prefix"] for r in _rows(db, "institutions")}[ORG_B] is None


def test_connections_to_other_clouds_are_left_alone(store, db):
    with db.transaction() as tx:
        tx.insert("cloud_accounts", cloud_account_id="gcp1", institution_id=ORG_A, provider="gcp", connection_version=1)
    waiting = issue(ORG_A, "cpc-", store=store)
    assert waiting.connection_id != "gcp1" and store.connections(ORG_A) == [waiting]
    for work in (lambda: store.get(ORG_A, "gcp1"), lambda: store.swap(replace(waiting, connection_id="gcp1", version=2), expected_version=1)):
        with pytest.raises(ConnectionNotFound):
            work()


@pytest.mark.parametrize("change", [
    ("UPDATE cloud_accounts SET template_version = ?", "org-setup-v01"), ("UPDATE institutions SET tag_prefix = ?", "abc-"),
    ("UPDATE cloud_accounts SET read_role_ref = ?", None), ("UPDATE cloud_accounts SET check_result = ?", None),
    ("UPDATE cloud_accounts SET check_result = ?", "unverified"), ("UPDATE cloud_accounts SET checked_at = ?", None),
])
def test_a_row_that_no_longer_fits_is_not_usable_but_can_be_closed_and_reopened(store, checks, db, change):
    done = _usable(store)
    _set(db, *change)
    seen = store.get(ORG_A, done.connection_id)
    assert seen.state == "pending" and seen.account_id == ACCT and store.connections(ORG_A) == [seen]
    with pytest.raises(OrgAwsError):
        store.resolve(ORG_A, ACCT)
    disconnect(ORG_A, done.connection_id, store=store, now=NOW)
    again = reopen(ORG_A, done.connection_id, store=store)
    assert again.state == "pending" and again.external_id != done.external_id


@pytest.mark.parametrize("registered", [False, True])
def test_a_v07_row_left_in_the_database_gives_no_stack_parameters_until_reopened(store, checks, db, registered):
    """v07 서버에서 연결만 열었거나 등록까지 마친 기관 — v08 서버는 그 External ID로 스택을 만들게 하지 않는다."""
    old = _usable(store) if registered else issue(ORG_A, "cpc-", store=store)
    _set(db, "UPDATE cloud_accounts SET template_version = ?", "org-setup-v07")
    with pytest.raises(ConnectionStateError, match="끊고 다시"):
        template_parameters(store.get(ORG_A, old.connection_id), aws.BROKER)
    if not registered:                                   # 등록을 마친 기관은 새 연결을 따로 열 수 있다
        with pytest.raises(ConnectionStateError, match="끊고 다시"):
            issue(ORG_A, "cpc-", store=store)
    disconnect(ORG_A, old.connection_id, store=store, now=NOW)
    again = reopen(ORG_A, old.connection_id, store=store)
    assert template_parameters(again, aws.BROKER)["ExternalId"] not in (None, old.external_id)
    assert _register(store, again).connection.state == "usable"


@pytest.mark.parametrize("change", [None, ("UPDATE cloud_accounts SET template_version = ?", "org-setup-v01"),
                                    ("UPDATE institutions SET tag_prefix = ?", "abc-"), ("UPDATE cloud_accounts SET read_role_ref = ?", None),
                                    ("UPDATE cloud_accounts SET check_result = ?", "unverified"),
                                    ("UPDATE cloud_accounts SET checked_at = ?", None)])
def test_closing_keeps_what_was_checked_and_only_reopening_clears_it(store, checks, db, change):
    """지금 규칙으로 읽지 못하는 행도 끊을 때는 그대로 둔다 — 언제 어떤 역할을 점검했는지는 다시 열 때 지운다."""
    done = _usable(store)
    if change:
        _set(db, *change)
    before = _rows(db)[0]
    disconnect(ORG_A, done.connection_id, store=store, now=NOW)
    closed = _rows(db)[0]
    assert {name for name in before if before[name] != closed[name]} == {"disconnected_at", "connection_version"}
    reopen(ORG_A, done.connection_id, store=store)
    again = _rows(db)[0]
    assert not any(again[name] for name in ("checked_at", "check_result", "read_role_ref", "delete_role_ref", "tag_role_ref", "disconnected_at"))
    assert again["account_ref"] == ACCT and again["external_id"] != before["external_id"]


def test_a_change_made_while_closing_is_still_stored(store, checks):
    done = _usable(store)
    changed = replace(done, version=done.version + 1, disconnected_at=NOW, account=None, checked_at=None, external_id=new_external_id())
    store.swap(changed, expected_version=done.version)
    assert store.get(ORG_A, done.connection_id) == changed


def test_a_connection_copied_from_the_old_database_is_used_only_after_a_new_check(store, checks, db):
    with db.transaction() as tx:                         # `db_migrate`가 적는 칸만 채운다 — 역할 ARN과 점검 기록은 옛 DB에 없다
        tx.execute("UPDATE institutions SET tag_prefix = 'cpc-' WHERE institution_id = ?", (ORG_A,))
        tx.insert("cloud_accounts", cloud_account_id="old1", institution_id=ORG_A, provider="aws", account_ref=ACCT, region="ap-southeast-2",
                  external_id=new_external_id(), template_version=max(TEMPLATE_VERSIONS), connection_version=3)
    copied = store.get(ORG_A, "old1")
    assert copied.state == "pending" and copied.account_id == ACCT
    with pytest.raises(OrgAwsError):
        store.resolve(ORG_A, ACCT)
    assert _register(store, copied).connection.version == 4
    assert store.resolve(ORG_A, ACCT).account_id == ACCT


def test_closing_a_connection_is_not_blocked_by_one_that_waits(store):
    dropped = disconnect(ORG_A, issue(ORG_A, "cpc-", store=store).connection_id, store=store, now=NOW)
    issue(ORG_A, "cpc-", store=store)
    store.swap(replace(dropped, version=dropped.version + 1), expected_version=dropped.version)
    assert store.get(ORG_A, dropped.connection_id).state == "disconnected"


def test_a_conflict_does_not_show_the_account_number(store, checks):
    _usable(store, ORG_A)
    with pytest.raises(CloudAccountConflict) as error:
        _usable(store, ORG_B)
    assert ACCT not in str(error.value) and error.value.__cause__ is None and error.value.__suppress_context__


def _together(*works):
    """모두 같은 순간에 시작한다. 결과나 예외를 돌려준다."""
    start, results = threading.Barrier(len(works)), [None] * len(works)

    def run(index, work):
        start.wait(10)
        try:
            results[index] = work()
        except Exception as error:  # noqa: BLE001
            results[index] = error
    threads = [threading.Thread(target=run, args=pair) for pair in enumerate(works)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(30)
    return results


def test_asking_at_the_same_time_makes_one_waiting_connection(store, db):
    results = _together(*[lambda: issue(ORG_A, "cpc-", store=SharedConnectionStore(db))] * 6)
    assert len({r.connection_id for r in results}) == 1 and len(_rows(db)) == 1


def test_two_organizations_binding_one_account_at_the_same_time_leave_one(store, checks, db):
    waiting = {org: issue(org, "cpc-", store=store) for org in (ORG_A, ORG_B)}
    results = _together(*[lambda org=org: _register(SharedConnectionStore(db), waiting[org], org) for org in waiting])
    assert sorted(type(r).__name__ for r in results) == ["CloudAccountConflict", "Registration"]
    assert [r["account_ref"] for r in _rows(db)].count(ACCT) == 1


def test_changing_one_connection_at_the_same_time_applies_once(store, checks, db):
    done = _usable(store)
    works = [lambda: disconnect(ORG_A, done.connection_id, store=SharedConnectionStore(db), now=NOW)] * 4
    _together(*works)
    assert store.get(ORG_A, done.connection_id).version == done.version + 1


def test_only_one_of_two_dropped_connections_is_reopened_at_the_same_time(store, db):
    dropped = []
    for _ in range(2):
        dropped.append(issue(ORG_A, "cpc-", store=store))
        disconnect(ORG_A, dropped[-1].connection_id, store=store, now=NOW)
    results = _together(*[lambda c=c: reopen(ORG_A, c.connection_id, store=SharedConnectionStore(db)) for c in dropped])
    assert sorted(type(r).__name__ for r in results) == ["Connection", "ConnectionStateError"]
    assert ACCT_2 not in str(results)
