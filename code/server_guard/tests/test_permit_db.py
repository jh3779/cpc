"""공용 DB의 허가 저장소와 D-123 ⑩ ㉠·㉡. SQLite는 늘, MySQL은 `SERVER_GUARD_TEST_MYSQL_URL`이 있으면 돈다.

㉠ 같은 허가를 동시에 갱신해도 하나만 성공하고 삭제 호출이 1회를 넘지 않는다.
㉡ 오래된 백업을 복원해도 끝난 허가가 되살아나지 않고 삭제 호출이 0회다(허가 표 범위. 연장·연결 변경은 다루지 않는다).
"""
import threading
from datetime import timedelta

import pytest

from conftest import World
from permit_helpers import T0, gate_permit
from server_guard.executor import IntentLog, execute_delete
from server_guard.gate import decide_delete
from server_guard.permit import PermitCode, PermitState
from server_guard.permit_db import SharedPermitStore, void_restored_permits
from test_db import db, empty  # noqa: F401 — pytest가 쓰는 fixture

SCOPE = {"cloud_account_id": "acc", "location": "r1"}


def _seed(db, *resource_ids):
    with db.transaction() as tx:
        tx.insert("users", github_id=1, revoke_epoch=0, link_version=0)
        tx.insert("institutions", institution_id="org")
        tx.insert("cloud_accounts", cloud_account_id="acc", institution_id="org", connection_version=1)
        for resource_id in resource_ids:
            tx.insert("resources", cloud_account_id="acc", location="r1", resource_type="instance",
                      resource_id=resource_id, response_gen=0)


def _store(db):
    return SharedPermitStore(db, **SCOPE)


def _permit(**over):
    values = dict(permit_id="p1", request_id="p1", resource_ids=("i-1",), approver="github:1", requester=None)
    values.update(over)
    return gate_permit(**values)


def _active(db):
    with db.transaction() as tx:
        return [r["active_resource_no"] for r in tx.all("SELECT active_resource_no FROM permit_resources ORDER BY permit_id")]


def test_a_permit_survives_the_round_trip_and_every_transition_is_stored(db):
    _seed(db, "i-1")
    permit = _permit()
    assert _store(db).issue_or_get(permit).ok
    assert _store(db).issue_or_get(permit).ok and _store(db).get("p1").permit == permit
    assert _active(db) == [None]
    with db.transaction() as tx:                         # 만료 삭제가 아닌 허가는 두 칸을 비운다(D-144 ⑭)
        row = tx.one("SELECT expiry_alert_id, expiry_response_gen FROM permits")
    assert (row["expiry_alert_id"], row["expiry_response_gen"]) == (None, None)
    for step, state, held in (
        (lambda s: s.confirm("p1", T0, expected=permit), PermitState.CONFIRMED, True),
        (lambda s: s.mark_retry("p1"), PermitState.CONFIRMED, True),
        (lambda s: s.revert("p1"), PermitState.ISSUED, False),
        (lambda s: s.confirm("p1", T0), PermitState.CONFIRMED, True),
        (lambda s: s.settle("p1", PermitState.UNKNOWN), PermitState.UNKNOWN, True),
        (lambda s: s.resolve("p1"), PermitState.DONE, False),
    ):
        assert step(_store(db)).ok
        assert _store(db).get("p1").state is state
        assert (_active(db)[0] is not None) is held
    assert _store(db).confirm("p1", T0).code is PermitCode.NOT_ISSUED


def test_a_second_permit_for_a_held_resource_is_refused(db):
    _seed(db, "i-1")
    for permit_id in ("p1", "p2"):
        _store(db).issue_or_get(_permit(permit_id=permit_id, request_id=permit_id))
    assert _store(db).confirm("p1", T0).ok
    refused = _store(db).confirm("p2", T0)
    assert (refused.code, refused.blocked_by) == (PermitCode.RESOURCE_BUSY, ("p1",))


@pytest.mark.parametrize("over", [{"approver": "owner"}, {"requester": "kim"}, {"resource_ids": ("i-unknown",)}])
def test_what_cannot_be_stored_is_refused_and_leaves_nothing(db, over):
    _seed(db, "i-1")
    with pytest.raises(ValueError):
        _store(db).issue_or_get(_permit(**over))
    with db.transaction() as tx:
        assert tx.all("SELECT * FROM permits") == []


@pytest.mark.parametrize("ids", [("p1", "p1"), ("p1", "p2")], ids=["same-permit", "two-permits-one-resource"])
def test_only_one_of_two_servers_confirms(db, ids):
    _seed(db, "i-1")
    for permit_id in set(ids):
        _store(db).issue_or_get(_permit(permit_id=permit_id, request_id=permit_id))
    start, results = threading.Barrier(2), []
    both_read = threading.Barrier(2)

    def run(permit_id):
        store = _store(db)
        if db.mysql:    # 둘 다 「발급됨」을 읽은 뒤에 쓰게 해 조건부 갱신을 시험한다(SQLite는 읽기부터 한 줄로 선다)
            load, first = store._load, [True]

            def load_then_wait(tx):
                records = load(tx)
                if first and first.pop():
                    both_read.wait(30)
                return records
            store._load = load_then_wait
        start.wait(30)
        results.append(store.confirm(permit_id, T0).ok)

    workers = [threading.Thread(target=run, args=(permit_id,)) for permit_id in ids]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join(60)
    assert sorted(results) == [False, True]


def _world(db):
    world = World()
    instance, volume = world.instance_with_volume()
    world.backup(volume)
    world.approvers = frozenset({"github:1"})
    _seed(db, instance)
    calls, real = [], world.cloud.delete
    world.cloud.delete = lambda resource_id, kind=None: (calls.append(resource_id), real(resource_id))[1]
    return world, instance, calls


def _server(db):
    log = IntentLog()
    log.permits = _store(db)
    return log


def test_two_servers_with_one_approval_call_delete_once(db):
    world, instance, calls = _world(db)
    approval = world.approval(instance, approver="github:1")
    together, outcomes = threading.Barrier(2), []

    def run():
        log = _server(db)
        confirm = log.permits.confirm

        def wait_then_confirm(*args, **kwargs):
            together.wait(30)
            return confirm(*args, **kwargs)
        log.permits.confirm = wait_then_confirm
        outcomes.append(execute_delete(cloud=world.cloud, ledger=world.ledger, intents=log,
                                       **world.gate(approval, instance)).status)

    workers = [threading.Thread(target=run) for _ in range(2)]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join(60)
    assert calls == [instance] and sorted(outcomes) == ["DENIED", "EXECUTED"]


def _backup(db):
    with db.transaction() as tx:
        return {table: tx.all(f"SELECT * FROM {table}") for table in ("permits", "permit_resources")}


def _restore(db, saved):
    with db.transaction() as tx:
        tx.execute("DELETE FROM permit_resources")
        tx.execute("DELETE FROM permits")
        for table, rows in saved.items():
            for row in rows:
                tx.insert(table, **row)


@pytest.mark.parametrize("void", [True, False], ids=["voided", "not-voided"])
def test_a_restored_backup_does_not_revive_a_finished_permit(db, void):
    world, instance, calls = _world(db)
    approval = world.approval(instance, approver="github:1", expires_at=world.clock.now() + timedelta(hours=2))
    store = _store(db)
    decision, permit = decide_delete(store=store, cloud=world.cloud, ledger=world.ledger, **world.gate(approval, instance))
    assert permit is not None, decision
    saved = _backup(db)                                        # 백업 시점: 발급됨
    assert store.confirm(permit.permit_id, world.clock.now()).ok
    assert store.settle(permit.permit_id, PermitState.DONE).ok    # 백업 뒤에 끝났다
    _restore(db, saved)
    assert store.get(permit.permit_id).state is PermitState.ISSUED    # 되살아났다
    if void:
        assert void_restored_permits(db) == {"expired": 1, "unknown": 0}
    result = execute_delete(cloud=world.cloud, ledger=world.ledger, intents=_server(db), **world.gate(approval, instance))
    if void:
        assert calls == [] and result.status == "DENIED"
    else:    # 이 단계를 빼먹으면 되살아난 허가로 삭제가 나간다 — 복원 절차에서 뺄 수 없다
        assert calls == [instance]
