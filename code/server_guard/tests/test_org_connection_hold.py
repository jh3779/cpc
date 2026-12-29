"""삭제하는 동안 연결을 붙잡기(`SharedConnectionStore.binding`·`hold`). SQLite는 늘, MySQL은 `SERVER_GUARD_TEST_MYSQL_URL`이 있으면 돈다."""
from __future__ import annotations

import threading
import time
from contextlib import closing
from dataclasses import replace

import pytest

from server_guard.org_connection_store import SharedConnectionStore
from server_guard.org_registration import disconnect, reopen
from server_guard.permit_db import PermitStoreUnavailable, SharedPermitStore
from server_guard.port import AccessDenied, CloudUnavailable, NotPermitted
from server_guard.shared_claims import connector
from test_db import db, empty  # noqa: F401 — pytest가 쓰는 fixture
from test_org_registration import NOW, _register, checks  # noqa: F401 — fixture 포함
from test_org_session import ACCT, MINE, OTHER_ACCT, PLAN, REGION, THEIRS, Org

ORG, MEMBER = MINE.org, MINE.member
CONNECTION, OTHER = "a" * 32, "b" * 32


def _run(database, statement, *params):
    with database.transaction() as tx:
        return tx.execute(statement, params)


def _add(tx, binding, connection_id):
    account = binding.account
    tx.insert("institutions", institution_id=binding.org, tag_prefix=account.tag_prefix)
    tx.insert("cloud_accounts", cloud_account_id=connection_id, institution_id=binding.org, provider="aws", account_ref=account.account_id,
              external_id=account.external_id, template_version=binding.template, region=REGION, connection_version=1,
              read_role_ref=account.read_role_arn, delete_role_ref=account.delete_role_arn, tag_role_ref=account.tag_role_arn,
              checked_at="2026-12-27T00:00:00+00:00", check_result="passed")


@pytest.fixture
def store(db):  # noqa: F811
    with db.transaction() as tx:
        _add(tx, MINE, CONNECTION)
        _add(tx, THEIRS, OTHER)
        for member, org in ((MEMBER, ORG), ("member-9", THEIRS.org)):
            tx.insert("members", member_id=member, institution_id=org, status="active", membership_version=1)
        tx.insert("plan_owners", plan_id=PLAN, cloud_account_id=CONNECTION, is_migrated=0)
        tx.insert("plan_owners", plan_id="plan-old", is_migrated=1)
    return SharedConnectionStore(db)


def _disconnect(database):
    disconnect(ORG, CONNECTION, store=SharedConnectionStore(database), now=NOW)


REVOKE = "UPDATE members SET status = 'inactive', membership_version = 2 WHERE member_id = 'member-1'"
MOVE_PLAN = f"UPDATE plan_owners SET cloud_account_id = '{OTHER}' WHERE plan_id = '{PLAN}'"
CHANGES = {
    "연결 해제": _disconnect,
    "소속 회수": lambda database: _run(database, REVOKE),
    "계획의 연결 변경": lambda database: _run(database, MOVE_PLAN),
}


class Change:
    """다른 요청이 하는 변경. 저장이 끝나면 `done`에 남긴다."""

    def __init__(self, work, database):
        self.done, self.error = threading.Event(), None

        def run():
            try:
                work(database)
            except Exception as error:  # noqa: BLE001
                self.error = error
            self.done.set()
        self.thread = threading.Thread(target=run)
        self.thread.start()

    def waits(self):
        return not self.done.wait(0.3)

    def finish(self):
        self.thread.join(10)
        assert self.done.is_set() and self.error is None, self.error


# ---- 요청 한 건의 소속·연결·계획 ----

def test_the_binding_is_read_from_the_membership_the_connection_and_the_plan(store):
    assert store.binding(MEMBER, ORG, ACCT, PLAN) == MINE
    assert store.binding(MEMBER, ORG, None, PLAN) == MINE              # 처음 묶을 때는 계정을 아직 모른다


@pytest.mark.parametrize("asked", [
    ("member-9", ORG, ACCT, PLAN), (MEMBER, THEIRS.org, ACCT, PLAN), ("member-9", THEIRS.org, OTHER_ACCT, PLAN),
    (MEMBER, ORG, OTHER_ACCT, PLAN), (MEMBER, ORG, ACCT, "plan-none"), (MEMBER, ORG, ACCT, "plan-old"),
    (MEMBER + " ", ORG, ACCT, PLAN), (MEMBER, ORG + " ", ACCT, PLAN), (MEMBER, ORG, ACCT, PLAN + " "), (MEMBER, ORG, ACCT + " ", PLAN),
])
def test_someone_elses_connection_or_plan_has_no_binding(store, asked):
    with pytest.raises(PermissionError) as error:
        store.binding(*asked)
    assert ACCT not in str(error.value) and OTHER_ACCT not in str(error.value)


@pytest.mark.parametrize("change", [
    REVOKE, MOVE_PLAN, "UPDATE members SET status = NULL", "UPDATE cloud_accounts SET disconnected_at = '2026-12-28T00:00:00+00:00'",
    "UPDATE cloud_accounts SET check_result = NULL", "UPDATE cloud_accounts SET template_version = 'org-setup-v01'",
    "UPDATE cloud_accounts SET region = NULL", "UPDATE cloud_accounts SET provider = 'gcp'",
])
def test_a_connection_that_cannot_be_used_is_neither_bound_nor_held(store, db, change):
    _run(db, change)
    with pytest.raises(PermissionError):
        store.binding(MEMBER, ORG, ACCT, PLAN)
    with pytest.raises(PermissionError):
        with store.hold(MINE, PLAN):
            pytest.fail("쓸 수 없는 연결을 붙잡았다")


# ---- 붙잡기 ----

@pytest.mark.parametrize("change", CHANGES.values(), ids=CHANGES)
def test_a_change_waits_until_the_connection_is_let_go(store, db, change):
    with store.hold(MINE, PLAN):
        other = Change(change, db)
        assert other.waits()
    other.finish()
    with pytest.raises(PermissionError):
        store.binding(MEMBER, ORG, ACCT, PLAN)


def test_the_connection_can_be_read_while_it_is_held(store):
    with store.hold(MINE, PLAN):
        assert store.binding(MEMBER, ORG, ACCT, PLAN) == MINE


def test_permits_in_the_same_database_can_be_read_while_it_is_held_only_on_mysql(store, db):
    """실행기는 붙잡은 동안 허가를 다시 읽는다. SQLite에서는 그 읽기가 실패해 삭제하지 않는 쪽으로 끝난다."""
    if not db.mysql:
        db._connect = connector(f"sqlite:///{_file(db)}", 0.1)[0]       # 기다리는 시간만 줄인다
    permits = SharedPermitStore(db, cloud_account_id=CONNECTION, location=REGION, intent_log_id="this-server")
    with store.hold(MINE, PLAN):
        if db.mysql:
            assert permits.get("req-1") is None
        else:
            with pytest.raises(PermitStoreUnavailable):
                permits.get("req-1")


def _file(database):
    with closing(database._connect()) as raw:
        return raw.execute("PRAGMA database_list").fetchone()[2]


def test_two_deletes_hold_the_same_connection_together(store, db):
    with store.hold(MINE, PLAN):
        with SharedConnectionStore(db).hold(MINE, PLAN):
            other = Change(_disconnect, db)
            assert other.waits()
        assert other.waits()                                           # 하나가 놓아도 다른 하나가 붙잡고 있다
    other.finish()


@pytest.mark.parametrize("changed", [
    lambda s, d: _run(d, "UPDATE members SET membership_version = 2 WHERE member_id = 'member-1'"),
    lambda s, d: _run(d, "UPDATE cloud_accounts SET region = 'us-east-1'"),
    lambda s, d: (_disconnect(d), _register(s, reopen(ORG, CONNECTION, store=s), ORG, MINE_ARNS)),
], ids=["소속 세대", "리전", "다시 연결"])
def test_a_binding_from_before_a_change_is_not_held(store, checks, db, changed):  # noqa: F811
    changed(store, db)
    assert store.binding(MEMBER, ORG, ACCT, PLAN) != MINE              # 지금도 쓸 수 있는 연결이지만 승인할 때의 것이 아니다
    with pytest.raises(PermissionError):
        with store.hold(MINE, PLAN):
            pytest.fail("바뀐 연결을 붙잡았다")


MINE_ARNS = {p: MINE.account.role_arn(p) for p in ("read", "delete", "tag")}


@pytest.mark.parametrize("expected", [replace(MINE, connection_version=2), THEIRS])
def test_a_refused_hold_leaves_nothing_locked(store, db, expected):
    with pytest.raises(PermissionError):
        with store.hold(expected, PLAN):
            pytest.fail("다른 연결을 붙잡았다")
    Change(_disconnect, db).finish()


def test_a_hold_that_meets_a_disconnect_halfway_waits_for_it(store, db):
    """해제는 기관 행을 잠근 뒤 연결 행을 바꾼다. 붙잡는 쪽이 거꾸로 잠그면 둘이 서로를 기다린다."""
    if not db.mysql:
        pytest.skip("SQLite에는 행 잠금이 없다")

    def hold_once(_):
        with store.hold(MINE, PLAN):
            pass
    with db.transaction() as tx:
        tx.one("SELECT tag_prefix FROM institutions WHERE institution_id = ? FOR UPDATE", (ORG,))
        holding = Change(hold_once, db)
        assert holding.waits()
        tx.execute("UPDATE cloud_accounts SET connection_version = 2 WHERE cloud_account_id = ?", (CONNECTION,))
    holding.thread.join(10)
    assert isinstance(holding.error, PermissionError)                  # 기다린 뒤 바뀐 연결을 보고 거부한다


def test_a_failure_inside_lets_go_of_the_connection(store, db):
    with pytest.raises(RuntimeError):
        with store.hold(MINE, PLAN):
            raise RuntimeError("stopped")
    Change(_disconnect, db).finish()


def test_a_sqlite_file_that_lets_writers_pass_readers_is_refused(store, db):
    if db.mysql:
        pytest.skip("SQLite의 저장 방식 이야기다")
    with closing(db._connect()) as raw:
        raw.execute("PRAGMA journal_mode = WAL")                       # 이 방식에서는 읽는 중에도 해제가 저장된다
    with pytest.raises(PermissionError):
        with store.hold(MINE, PLAN):
            pytest.fail("해제를 막지 못하는데 붙잡았다")


# ---- 기관 세션과 함께 ----

def test_disconnecting_during_a_delete_is_stored_only_after_the_delete(store, db):
    o, seen = Org(), []
    cloud = o.connect(resolve_plan=store.binding, hold_connection=store.hold)

    def disconnect_now():
        seen.append(Change(_disconnect, db))
        assert seen[0].waits()
    o.hooks["delete"] = disconnect_now
    assert o.execute(cloud=cloud).status == "EXECUTED" and len(o.deletes) == 1
    seen[0].finish()
    with pytest.raises(AccessDenied):
        cloud.get(o.rid)


def test_losing_the_lock_after_the_last_permission_check_deletes_nothing(store, db):
    """잠금을 쥔 DB 접속만 끊기고 그 틈에 해제가 저장된다. 권한은 이미 다시 읽었으므로 잠금을 직접 확인해야 안다."""
    if not db.mysql:
        pytest.skip("SQLite에는 끊길 서버 접속이 없다")
    o, asked, prepared = Org(), [], []
    cloud = o.connect(resolve_plan=store.binding, hold_connection=store.hold)

    def recheck(final=False):
        asked.append(final)
        cloud.get(o.rid)
        if len(asked) == 2:                                            # 붙잡은 뒤의 재확인이 끝났다
            _kill_the_lock(db)
            prepared.append("잠금 접속 종료")
            _disconnect(db)
            assert store.get(ORG, CONNECTION).disconnected_at is not None
            prepared.append("해제 저장")
    with pytest.raises((AccessDenied, NotPermitted, CloudUnavailable)):
        cloud.delete(o.rid, recheck=recheck)
    assert prepared == ["잠금 접속 종료", "해제 저장"]                  # 준비가 실패해도 삭제는 0회라, 따로 확인한다
    assert asked == [False, False] and o.deletes == []


def _kill_the_lock(database):
    others = "SELECT id AS id FROM information_schema.processlist WHERE db = DATABASE() AND id <> CONNECTION_ID()"
    with database.transaction() as tx:
        [lock] = tx.all(others)
        tx.execute(f"KILL {lock['id']}")
        until = time.monotonic() + 5
        while tx.all(others):                                          # 종료는 요청한 뒤에 일어난다
            assert time.monotonic() < until, "잠금 접속이 끊기지 않았다"
            time.sleep(0.01)


def test_disconnecting_before_the_connection_is_held_deletes_nothing(store, db):
    o = Org()
    o.sts.on_delete = lambda: _disconnect(db)                          # 삭제 역할을 맡는 도중 — 붙잡기 전의 마지막 틈
    assert o.execute(cloud=o.connect(resolve_plan=store.binding, hold_connection=store.hold)).status != "EXECUTED"
    o.assert_nothing_deleted(assumed=1)
