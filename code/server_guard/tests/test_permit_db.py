"""공용 DB의 허가 저장소와 D-123 ⑩ ㉠·㉡. SQLite는 늘, MySQL은 `SERVER_GUARD_TEST_MYSQL_URL`이 있으면 돈다.

㉠ 같은 허가를 동시에 갱신해도 하나만 성공하고 삭제 호출이 1회를 넘지 않는다.
㉡ 오래된 백업을 복원해도 끝난 허가가 되살아나지 않고 삭제 호출이 0회다(허가 표 범위. 연장·연결 변경은 다루지 않는다).
"""
import os
import sqlite3
import stat
import threading
import time
from datetime import timedelta
from urllib.parse import urlsplit

import pytest

from conftest import World
from permit_helpers import T0, gate_permit
from server_guard import permit_db
from server_guard.audit import AuditLog
from server_guard.db import Database, Transaction
from server_guard.executor import DurableIntentLog, IntentLog, execute_delete, resume
from server_guard.gate import decide_delete
from server_guard.permit import DELETE_CAP, PermitCode, PermitState
from server_guard.permit_db import (
    PermitStoreBusy, RestoreNotFrozen, SharedPermitStore, load_intent_log_id, void_restored_permits,
)
from server_guard.recovery_barrier import Record
from server_guard.shared_claims import ClaimingCloud, SharedClaims
from test_db import MYSQL, db, empty  # noqa: F401 — pytest가 쓰는 fixture

RESTORED = T0 - timedelta(days=30)                       # 승인 시각과 상관없는 시험에서 쓰는 복원 시각
SCOPE = {"cloud_account_id": "acc", "location": "r1"}


def _seed(db, *resource_ids):
    with db.transaction() as tx:
        tx.insert("users", github_id=1, revoke_epoch=0, link_version=0)
        tx.insert("institutions", institution_id="org")
        tx.insert("cloud_accounts", cloud_account_id="acc", institution_id="org", connection_version=1)
        for resource_id in resource_ids:
            tx.insert("resources", cloud_account_id="acc", location="r1", resource_type="instance",
                      resource_id=resource_id, response_gen=0)


def _store(db, server="a"):
    return SharedPermitStore(db, **SCOPE, intent_log_id=server)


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


def test_a_resource_with_an_unknown_outcome_stays_held_until_it_is_resolved(db):
    """결과 불명이면 `active_resource_no`를 비우지 않는다. DB가 강제하지 못하는 규칙이다(ERD 9-4, #564 리뷰)."""
    _seed(db, "i-1")
    for permit_id in ("p1", "p2"):
        _store(db).issue_or_get(_permit(permit_id=permit_id, request_id=permit_id))
    assert _store(db).confirm("p1", T0).ok
    held = _active(db)
    assert held[0] is not None and held[1] is None
    assert _store(db).settle("p1", PermitState.UNKNOWN).ok
    assert _active(db) == held
    refused = _store(db).confirm("p2", T0)
    assert (refused.code, refused.blocked_by) == (PermitCode.RESOURCE_BUSY, ("p1",))
    assert _active(db) == held
    assert _store(db).resolve("p1").ok                    # 사람이 결과를 확인한 뒤에야 풀린다
    assert _store(db).confirm("p2", T0).ok
    assert _active(db) == [None, held[0]]


@pytest.mark.parametrize("over", [{"approver": "owner"}, {"requester": "kim"}, {"request_id": "other"}, {"resource_ids": ("i-unknown",)}])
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

    def run(permit_id, server):
        store = _store(db, server)
        start.wait(30)
        results.append(store.confirm(permit_id, T0).code)

    workers = [threading.Thread(target=run, args=(permit_id, server)) for permit_id, server in zip(ids, "ab")]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join(60)
    late = PermitCode.NOT_ISSUED if len(set(ids)) == 1 else PermitCode.RESOURCE_BUSY
    assert sorted(results) == sorted([PermitCode.OK, late])
    assert sum(held is not None for held in _active(db)) == 1


def test_two_servers_confirming_different_resources_never_pass_the_delete_cap(db):
    """저장은 자기 허가 행만 대조한다. 계정 행을 잠그지 않으면 두 서버가 같은 수를 읽고 함께 상한을 넘는다(D-149 ③)."""
    total = DELETE_CAP + 6
    _seed(db, *(f"i-{n}" for n in range(total)))
    for n in range(total):
        assert _store(db).issue_or_get(_permit(permit_id=f"p{n}", request_id=f"p{n}", resource_ids=(f"i-{n}",))).ok
    start, codes = threading.Barrier(total), []

    def run(n):
        store = _store(_patient(db) if db.mysql else db, f"server-{n}")
        start.wait(30)
        codes.append(store.confirm(f"p{n}", T0).code)

    workers = [threading.Thread(target=run, args=(n,)) for n in range(total)]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join(60)
    assert codes.count(PermitCode.OK) == DELETE_CAP and codes.count(PermitCode.DELETE_CAP_REACHED) == 6


def test_the_delete_cap_is_counted_per_account_and_region(db):
    """상한의 범위는 저장소의 범위와 같은 계정·리전이다(D-149 ③의 설계). 다른 리전의 삭제는 따로 센다."""
    _seed(db, "i-1", "i-2")
    with db.transaction() as tx:
        tx.insert("resources", cloud_account_id="acc", location="r2", resource_type="instance", resource_id="i-3", response_gen=0)
    other = SharedPermitStore(db, cloud_account_id="acc", location="r2", intent_log_id="a")
    for store, name in ((_store(db), "i-1"), (_store(db), "i-2"), (other, "i-3")):
        assert store.issue_or_get(_permit(permit_id=name, request_id=name, resource_ids=(name,))).ok
    assert _store(db).confirm("i-1", T0, delete_cap=1).ok
    assert _store(db).confirm("i-2", T0, delete_cap=1).code is PermitCode.DELETE_CAP_REACHED
    assert other.confirm("i-3", T0, delete_cap=1).ok


def test_a_restored_permit_does_not_hide_a_delete_that_was_sent(db):
    """삭제 뒤에 백업(그때 `발급됨`)으로 되돌리면 허가는 `만료됨`으로 닫힌다. 나간 삭제는 의도 기록으로 계속 센다."""
    _seed(db, "i-1")
    assert _store(db).issue_or_get(_permit()).ok
    _epoch(db, ready=0)
    void_restored_permits(db, now=T0)
    log = IntentLog([{"request_id": "p1", "action": "delete", "resource_id": "i-1", "phase": "done", "dispatching": "1", "dispatched_at": T0.isoformat()}])
    log.permits = _store(db)
    assert log.permits.get("p1").state is PermitState.EXPIRED
    assert log.deletes_without_permit(T0) == 1


def _world(db):
    world = World()
    instance, volume = world.instance_with_volume()
    world.backup(volume)
    world.approvers = frozenset({"github:1"})
    _seed(db, instance)
    calls, real = [], world.cloud.delete
    world.cloud.delete = lambda resource_id, kind=None: (calls.append(resource_id), real(resource_id))[1]
    return world, instance, calls


def _server(db, server="a"):
    log = IntentLog()
    log.permits = _store(db, server)
    return log


def test_two_servers_with_one_approval_call_delete_once(db):
    world, instance, calls = _world(db)
    approval = world.approval(instance, approver="github:1")
    together, outcomes = threading.Barrier(2), []

    def run(server):
        log = _server(db, server)
        confirm = log.permits.confirm

        def wait_then_confirm(*args, **kwargs):
            together.wait(30)
            return confirm(*args, **kwargs)
        log.permits.confirm = wait_then_confirm
        outcomes.append(execute_delete(cloud=world.cloud, ledger=world.ledger, intents=log,
                                       **world.gate(approval, instance)).status)

    workers = [threading.Thread(target=run, args=(server,)) for server in "ab"]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join(60)
    assert calls == [instance] and sorted(outcomes) == ["DENIED", "EXECUTED"]


def _row(db):
    with db.transaction() as tx:
        return tx.one("SELECT p.*, pr.active_resource_no FROM permits p JOIN permit_resources pr ON pr.permit_id = p.permit_id")


@pytest.mark.parametrize("marked", [False, True], ids=["unmarked", "retry-marked"])
def test_a_restart_of_another_server_changes_nothing_about_a_held_permit(db, marked):
    """K-97. 의도 기록이 빈 다른 서버가 복구를 돌려도 허가 상태와 자원 점유가 그대로고, 확정한 서버가 이어서 끝낸다."""
    _seed(db, "i-1")
    mine = _store(db)
    assert mine.issue_or_get(_permit()).ok and mine.confirm("p1", T0).ok
    if marked:
        assert mine.mark_retry("p1").ok
    before, world = _row(db), World()
    assert before["active_resource_no"] is not None
    other, audit = _server(db, "b"), AuditLog(lambda: T0)
    for _ in range(2):
        assert resume(world.cloud, world.ledger, other, audit) == {}
    assert _row(db) == before
    assert other.to_list() == [] and audit.entries == [] and not world.ledger.spent
    assert (mine.revert("p1") if marked else mine.settle("p1", PermitState.DONE)).ok


@pytest.mark.parametrize("closing", [False, True], ids=["claimed", "closing"])
@pytest.mark.parametrize("owner", ["a", "b"], ids=["another-server", "own"])
def test_an_unsent_intent_is_closed_only_for_a_permit_this_server_holds(db, owner, closing):
    """K-97. 복구가 선점하거나 `닫는 중`까지 저장하고 멈춘 의도다. 다른 서버가 쥔 허가면 「호출 전 중단」을 남기지 않는다."""
    _seed(db, "i-1")
    holder = _store(db, owner)
    assert holder.issue_or_get(_permit()).ok and holder.confirm("p1", T0).ok
    log, audit, world = _server(db, "b"), AuditLog(lambda: T0), World()
    assert log.claim("p1", "delete", "i-1") and (not closing or log.begin_close_unflagged("p1"))
    permit, intents = _row(db), log.to_list()
    outcome = resume(world.cloud, world.ledger, log, audit)
    if owner == "a":
        assert outcome == {} and audit.entries == [] and not world.ledger.spent
        assert _row(db) == permit and log.to_list() == intents
    else:
        assert outcome == {"p1": "NEW_APPROVAL_REQUIRED"}
        assert [(e["event"], e["code"]) for e in audit.entries] == [("resumed", "NEW_APPROVAL_REQUIRED")]
        assert holder.get("p1").state is PermitState.ABORTED_BEFORE_CALL and log.entry("p1")["phase"] == "closed"


def test_a_sent_delete_is_recovered_even_if_the_permit_is_no_longer_ours(db):
    """번호 파일을 잃어 허가가 남의 것으로 보여도, 이 서버의 의도 기록에 호출 표시가 있으면 결과를 확인해 감사에 남긴다."""
    _seed(db, "i-1")
    assert _store(db).issue_or_get(_permit()).ok and _store(db).confirm("p1", T0).ok
    log, audit, world = _server(db, "b"), AuditLog(lambda: T0), World()
    assert log.claim("p1", "delete", "i-1") and log.dispatching("p1", T0.isoformat())
    permit = _row(db)
    assert resume(world.cloud, world.ledger, log, audit) == {"p1": "RECOVERED_EXECUTED"}
    assert audit.entries[0]["code"] == "RECOVERED_EXECUTED" and _row(db) == permit


@pytest.mark.parametrize("marked", [False, True], ids=["unmarked", "retry-marked"])
def test_the_server_that_confirmed_recovers_after_its_own_restart(db, tmp_path, marked):
    _seed(db, "i-1")
    path = tmp_path / "intents.json"

    def started():
        log = DurableIntentLog(path)
        log.permits = _store(db, load_intent_log_id(path))
        return log
    first = started().permits
    assert first.issue_or_get(_permit()).ok and first.confirm("p1", T0).ok
    if marked:
        assert first.mark_retry("p1").ok
    world = World()
    resume(world.cloud, world.ledger, started())
    assert first.get("p1").state is (PermitState.ISSUED if marked else PermitState.ABORTED_BEFORE_CALL)
    assert _active(db) == [None]


@pytest.mark.parametrize("owner", ["a", None], ids=["another-server", "unrecorded"])
def test_only_the_server_that_confirmed_can_change_a_held_permit(db, owner):
    _seed(db, "i-1")
    assert _store(db).issue_or_get(_permit()).ok
    assert _store(db).confirm("p1", T0).record.confirmed_by == "a"
    other = _store(db, "b")

    def refused(change):
        with db.transaction() as tx:
            tx.execute("UPDATE permits SET confirmed_by = ?", (owner,))
        before = _row(db)
        assert other.held_elsewhere(other.get("p1"))
        assert change(other).code is PermitCode.BAD_STATE and _row(db) == before
        with db.transaction() as tx:
            tx.execute("UPDATE permits SET confirmed_by = 'a'")
    for outcome in (PermitState.DONE, PermitState.UNKNOWN):
        refused(lambda s: s.settle("p1", outcome))
    refused(lambda s: s.abort_before_call("p1"))
    refused(lambda s: s.mark_retry("p1"))
    assert _store(db).mark_retry("p1").ok
    refused(lambda s: s.revert("p1"))
    assert _store(db).settle("p1", PermitState.UNKNOWN).ok
    refused(lambda s: s.resolve("p1"))


def test_a_reverted_permit_can_be_confirmed_by_another_server(db):
    _seed(db, "i-1")
    mine, other = _store(db), _store(db, "b")
    assert mine.issue_or_get(_permit()).ok
    confirmed = mine.confirm("p1", T0).record
    assert mine.get("p1") == confirmed                   # 실행기는 삭제 직전에 이 둘을 비교한다
    assert mine.mark_retry("p1").ok and mine.revert("p1").ok
    assert _row(db)["confirmed_by"] is None and not other.held_elsewhere(mine.get("p1"))
    assert other.confirm("p1", T0).ok and _row(db)["confirmed_by"] == "b"
    assert mine.get("p1") != confirmed and mine.held_elsewhere(mine.get("p1"))
    assert not mine.settle("p1", PermitState.DONE).ok and other.settle("p1", PermitState.DONE).ok


def test_a_late_update_does_not_touch_the_permit_another_server_confirmed_again(db):
    """읽은 뒤에 되돌림과 다른 서버의 확정이 끼면 상태와 표시는 같아도 확정한 서버가 다르다."""
    if not db.mysql:
        pytest.skip("SQLite는 읽기부터 한 줄로 선다")
    _seed(db, "i-1")
    mine, late = _store(db), _store(db)
    assert mine.issue_or_get(_permit()).ok and mine.confirm("p1", T0).ok
    load, first = late._load, [True]

    def load_then_lose_the_permit(tx):
        records = load(tx)
        if first and first.pop():
            assert mine.mark_retry("p1").ok and mine.revert("p1").ok and _store(db, "b").confirm("p1", T0).ok
        return records
    late._load = load_then_lose_the_permit
    assert late.settle("p1", PermitState.DONE).code is PermitCode.BAD_STATE
    row = _row(db)
    assert (row["state"], row["confirmed_by"]) == (PermitState.CONFIRMED, "b") and row["active_resource_no"] is not None


def test_the_intent_log_id_belongs_to_the_file(tmp_path):
    path, start, seen = tmp_path / "intents.json", threading.Barrier(8), []

    def read():
        start.wait(30)
        seen.append(load_intent_log_id(path))
    workers = [threading.Thread(target=read) for _ in range(8)]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join(30)
    assert len(seen) == 8 and set(seen) == {load_intent_log_id(path)}
    assert load_intent_log_id(tmp_path / "other.json") != seen[0]
    assert sorted(p.name for p in tmp_path.iterdir()) == ["intents.json.id", "other.json.id"]
    (tmp_path / "intents.json.id").write_text("")
    with pytest.raises(ValueError):
        load_intent_log_id(path)


def test_an_intent_log_opened_through_a_link_keeps_its_id_after_it_is_saved(db, tmp_path):
    """의도 기록은 저장할 때 바로가기를 새 파일로 바꾼다. 그 뒤에 같은 경로로 다시 열어도 자기 허가를 복구한다."""
    _seed(db, "i-1")
    path = tmp_path / "link.json"
    (tmp_path / "intents.json").write_text("[]")
    path.symlink_to(tmp_path / "intents.json")

    def started():
        log = DurableIntentLog(path)
        log.permits = _store(db, load_intent_log_id(path))
        return log
    first = started()
    assert first.permits.issue_or_get(_permit()).ok and first.permits.confirm("p1", T0).ok
    assert first.claim("p1", "delete", "i-1") and not path.is_symlink()
    world = World()
    resume(world.cloud, world.ledger, started())
    assert first.permits.get("p1").state is PermitState.ABORTED_BEFORE_CALL and _active(db) == [None]


def test_an_id_another_process_just_made_is_on_disk_before_it_is_used(tmp_path, monkeypatch):
    """만든 프로세스가 `os.link` 직후 멈췄다. 뒤에 온 프로세스는 디렉터리를 디스크에 남긴 뒤에만 번호를 쓴다."""
    path, link, fsync, saved = tmp_path / "intents.json", os.link, os.fsync, []

    def link_then_stop(*args):
        link(*args)
        raise KeyboardInterrupt
    monkeypatch.setattr(os, "link", link_then_stop)
    with pytest.raises(KeyboardInterrupt):
        load_intent_log_id(path)
    monkeypatch.setattr(os, "fsync", lambda fd: (saved.append(stat.S_ISDIR(os.fstat(fd).st_mode)), fsync(fd)))
    assert load_intent_log_id(path) and saved == [True]

    def fail(fd):
        raise OSError("disk")
    monkeypatch.setattr(os, "fsync", fail)
    with pytest.raises(OSError):
        load_intent_log_id(path)


def test_a_store_without_an_intent_log_id_is_refused(db):
    with pytest.raises(ValueError):
        _store(db, "")


def _epoch(db, *, ready):
    with db.transaction() as tx:
        tx.execute("DELETE FROM guard_epoch")
        tx.insert("guard_epoch", scope=b"s", generation=1, tail=0, ready=ready)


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
        _epoch(db, ready=0)
        assert void_restored_permits(db, now=RESTORED) == {"expired": 1, "unknown": 0}
    result = execute_delete(cloud=world.cloud, ledger=world.ledger, intents=_server(db), **world.gate(approval, instance))
    if void:
        assert calls == [] and result.status == "DENIED"
    else:    # 이 단계를 빼먹으면 되살아난 허가로 삭제가 나간다 — 복원 절차에서 뺄 수 없다
        assert calls == [instance]


@pytest.mark.parametrize("ready", [None, 1, -1], ids=["never-opened", "open", "restoring"])
def test_restored_permits_are_voided_only_while_frozen(db, ready):
    _seed(db, "i-1")
    _store(db).issue_or_get(_permit())
    if ready is not None:
        _epoch(db, ready=ready)
    with pytest.raises(RestoreNotFrozen):
        void_restored_permits(db, now=RESTORED)
    assert _store(db).get("p1").state is PermitState.ISSUED


def test_one_open_scope_is_enough_to_refuse(db):
    _seed(db, "i-1")
    _store(db).issue_or_get(_permit())
    _epoch(db, ready=0)
    with db.transaction() as tx:
        tx.insert("guard_epoch", scope=b"other", generation=1, tail=0, ready=1)
    with pytest.raises(RestoreNotFrozen):
        void_restored_permits(db, now=RESTORED)
    assert _store(db).get("p1").state is PermitState.ISSUED


@pytest.mark.parametrize("state", list(PermitState))
def test_the_restore_transitions_are_exactly_the_two_in_the_design(db, state):
    """허가 표 설계 3-5의 전이표: 발급됨 → 만료됨, 실행 확정 → 결과 불명. 나머지는 그대로다."""
    _seed(db, "i-1")
    _store(db).issue_or_get(_permit())
    with db.transaction() as tx:
        tx.execute("UPDATE permits SET state = ?", (state.value,))
    _epoch(db, ready=0)
    void_restored_permits(db, now=RESTORED)
    expected = {PermitState.ISSUED: PermitState.EXPIRED, PermitState.CONFIRMED: PermitState.UNKNOWN}
    assert _store(db).get("p1").state is expected.get(state, state)


def test_a_restored_confirmed_permit_keeps_holding_the_resource(db):
    _seed(db, "i-1")
    _store(db).issue_or_get(_permit())
    assert _store(db).confirm("p1", T0).ok
    _epoch(db, ready=0)
    assert void_restored_permits(db, now=RESTORED) == {"expired": 0, "unknown": 1}
    bound = {"approved_at": T0.isoformat(), "plan_digest": None, "target_started_at": None, "target_tag_digest": None}
    assert _store(db).issue_or_get(_permit(permit_id="p2", request_id="p2", bound=bound)).ok
    assert _store(db).confirm("p2", T0).code is PermitCode.RESOURCE_BUSY and _active(db)[0] is not None


@pytest.mark.parametrize("ledger_knows", [True, False], ids=["unknown-in-ledger", "not-in-ledger"])
def test_after_cutover_a_new_approval_cannot_delete_a_resource_whose_outcome_was_unknown(db, ledger_knows):
    """백업에는 발급됨, 실제로는 결과 불명인 자원. 만료됨은 자원을 놓아주므로 cutover의 점유가 막아야 한다."""
    world, instance, calls = _world(db)
    head = [(1, 0)]
    claims = SharedClaims(db._connect, "s", dialect=db.dialect, verified_head=lambda: head[0])
    opened = dict(identities_restored=True, notifications_restored=True, namespaces=("engine",))
    assert claims.cutover(1, [], verified_tail=0, **opened) == "ready"
    old = world.approval(instance, approver="github:1")
    _, permit = decide_delete(store=_store(db), cloud=world.cloud, ledger=world.ledger, **world.gate(old, instance))
    saved = _backup(db)
    assert _store(db).confirm(permit.permit_id, world.clock.now()).ok
    assert _store(db).settle(permit.permit_id, PermitState.UNKNOWN).ok
    _restore(db, saved)

    assert claims.freeze_for_cutover(1, 0)
    assert void_restored_permits(db, now=RESTORED) == {"expired": 1, "unknown": 0}
    events = [Record(1, "a", "approved", (f"engine/p1/{instance}",)), Record(2, "a", "unknown")] if ledger_knows else []
    head[0] = (2, len(events))
    assert claims.cutover(2, events, verified_tail=len(events), **opened) == "ready"

    fresh = world.approval(instance, approver="github:1", request_id="new-approval")
    result = execute_delete(cloud=ClaimingCloud(world.cloud, claims, "engine/p1"), ledger=world.ledger,
                            intents=_server(db), dispatch_now=world.clock.now, **world.gate(fresh, instance))
    if ledger_knows:
        assert calls == [] and result.status == "DENIED"
    else:                                                # 막은 것이 cutover의 점유임을 보인다
        assert calls == [instance]


def _delete(world, db, approval, instance):
    return execute_delete(cloud=world.cloud, ledger=world.ledger, intents=_server(db), **world.gate(approval, instance))


@pytest.mark.parametrize("void", [True, False], ids=["voided", "not-voided"])
def test_an_approval_from_before_the_restore_cannot_issue_a_lost_permit_again(db, void):
    """백업 → 승인·허가 발급 → 결과 불명(또는 취소) → 복원. 복원한 DB에는 그 허가의 행이 없다."""
    world, instance, calls = _world(db)
    saved = _backup(db)
    lost = world.approval(instance, approver="github:1", expires_at=world.clock.now() + timedelta(hours=2))
    _, permit = decide_delete(store=_store(db), cloud=world.cloud, ledger=world.ledger, **world.gate(lost, instance))
    assert permit is not None
    _restore(db, saved)
    assert _store(db).get(permit.permit_id) is None
    if not void:                                         # 막은 것이 복원 시각임을 보인다
        _delete(world, db, lost, instance)
        assert calls == [instance]
        return
    _epoch(db, ready=0)
    void_restored_permits(db, now=world.clock.now())     # 승인과 같은 시각도 옛 승인이다
    result = _delete(world, db, lost, instance)
    assert calls == [] and (result.status, result.decision.code) == ("DENIED", "approval_reused")
    assert _store(db).records() == []

    world.clock.advance(timedelta(minutes=1))
    fresh = world.approval(instance, approver="github:1", request_id="after-restore")
    assert _delete(world, db, fresh, instance).status == "EXECUTED" and calls == [instance]


def test_the_latest_restore_decides(db):
    _seed(db, "i-1")
    for days in (0, 3):                                  # 두 번 복원했다
        _epoch(db, ready=0)
        void_restored_permits(db, now=T0 + timedelta(days=days))
    def issue(permit_id, approved_at):
        bound = {"approved_at": approved_at, "plan_digest": None, "target_started_at": None, "target_tag_digest": None}
        return _store(db).issue_or_get(_permit(permit_id=permit_id, request_id=permit_id, bound=bound))
    assert issue("a", (T0 + timedelta(days=1)).isoformat()).code is PermitCode.PERMIT_ID_CONFLICT
    assert issue("b", None).code is PermitCode.PERMIT_ID_CONFLICT    # 승인 시각을 모르면 발급하지 않는다
    assert issue("c", (T0 + timedelta(days=3, seconds=1)).isoformat()).ok


def test_a_restore_time_without_a_zone_is_refused(db):
    _epoch(db, ready=0)
    with pytest.raises(ValueError):
        void_restored_permits(db, now=T0.replace(tzinfo=None))


def _patient(db):
    """같은 MySQL DB에 응답을 60초까지 기다리는 연결. 기본 5초로는 아래에서 30초까지 지켜보는 동안 막힌 정리가 끊긴다."""
    with db.transaction() as tx:
        name = tx.one("SELECT DATABASE() AS name")["name"]
    return Database(f"mysql://{urlsplit(MYSQL).netloc}/{name}?ssl=disabled", timeout=60)


def _cleanup_is_blocked(db, finished):
    """복원 정리가 발급의 잠금에 막힌 것을 MySQL에서 확인한다. 막히지 않고 끝났거나 30초 안에 보이지 않으면 False."""
    deadline = time.monotonic() + 30
    while not finished.is_set() and time.monotonic() < deadline:
        with db.transaction() as tx:
            if tx.all("SELECT t.trx_id FROM information_schema.innodb_trx t JOIN information_schema.processlist p "
                      "ON p.id = t.trx_mysql_thread_id WHERE p.db = DATABASE() AND t.trx_state = 'LOCK WAIT' "
                      "AND t.trx_query LIKE ?", ("INSERT INTO db_restores%",)):
                return True
        time.sleep(0.15)                                 # innodb_trx는 0.1초 안에 다시 읽으면 앞의 결과를 준다
    return False


def _clean_up_during(db, issuing, reached, finished):
    """발급이 `reached`에서 멈춘 동안 복원 정리를 돌린다. 발급은 정리가 막힌 것을 본 뒤에 이어 간다."""
    issuing.start()
    assert reached.wait(30)
    try:
        void_restored_permits(db, now=T0)
    finally:
        finished.set()
        issuing.join(40)


def test_a_permit_issued_while_the_restore_is_being_cleaned_up_does_not_stay_issued(db):
    if not db.mysql:
        pytest.skip("SQLite는 쓰기가 한 줄로 선다")
    db = _patient(db)
    _seed(db, "i-1")
    _epoch(db, ready=0)
    store, inserted, finished, results, blocked = _store(db), threading.Event(), threading.Event(), [], []
    real = store._insert

    def slow_insert(tx, record):
        real(tx, record)
        inserted.set()
        blocked.append(_cleanup_is_blocked(db, finished))    # 발급이 아직 커밋되지 않은 동안 복원 정리가 시작된다
    store._insert = slow_insert
    bound = {"approved_at": T0.isoformat(), "plan_digest": None, "target_started_at": None, "target_tag_digest": None}
    issuing = threading.Thread(target=lambda: results.append(store.issue_or_get(_permit(bound=bound))))
    _clean_up_during(db, issuing, inserted, finished)
    record = _store(db).get("p1")
    assert blocked[:1] == [True] and results and (record is None or record.state is PermitState.EXPIRED)


@pytest.mark.parametrize("restored_before", [False, True], ids=["first-restore", "second-restore"])
def test_an_issue_paused_after_reading_the_restore_time_does_not_survive_the_cleanup(db, monkeypatch, restored_before):
    """복원 시각을 읽고 허가를 넣기 전에 멈춘 발급. 서버 기본 격리 수준이 READ COMMITTED여도 남지 않아야 한다."""
    if not db.mysql:
        pytest.skip("SQLite는 쓰기가 한 줄로 선다")
    db = _patient(db)
    connect = db._connect

    def read_committed():
        connection = connect()
        with connection.cursor() as cur:
            cur.execute("SET SESSION TRANSACTION ISOLATION LEVEL READ COMMITTED")
        return connection
    monkeypatch.setattr(db, "_connect", read_committed)
    _seed(db, "i-1")
    _epoch(db, ready=0)
    if restored_before:
        void_restored_permits(db, now=RESTORED)
    paused, finished, results, blocked, insert = threading.Event(), threading.Event(), [], [], Transaction.insert

    def slow_insert(tx, table, **values):
        if table == "permits":
            paused.set()
            blocked.append(_cleanup_is_blocked(db, finished))
        return insert(tx, table, **values)
    monkeypatch.setattr(Transaction, "insert", slow_insert)
    bound = {"approved_at": T0.isoformat(), "plan_digest": None, "target_started_at": None, "target_tag_digest": None}
    issuing = threading.Thread(target=lambda: results.append(_store(db).issue_or_get(_permit(bound=bound))))
    _clean_up_during(db, issuing, paused, finished)
    record = _store(db).get("p1")
    assert blocked[:1] == [True] and results and (record is None or record.state is PermitState.EXPIRED)


def test_a_lost_database_after_the_delete_keeps_the_result_and_records_the_failure(db, monkeypatch):
    world, instance, calls = _world(db)
    audit, delete, connect = AuditLog(world.clock.now), world.cloud.delete, db._connect
    if db.mysql:
        import pymysql
        lost = pymysql.err.OperationalError(2003, "lost")
    else:
        lost = sqlite3.OperationalError("lost")

    def fail():
        raise lost

    def delete_then_lose_the_database(*args, **kwargs):
        answer = delete(*args, **kwargs)
        monkeypatch.setattr(db, "_connect", fail)
        return answer
    world.cloud.delete = delete_then_lose_the_database
    result = execute_delete(cloud=world.cloud, ledger=world.ledger, intents=_server(db), audit=audit,
                            **world.gate(world.approval(instance, approver="github:1"), instance))
    assert result.status == "EXECUTED" and calls == [instance]
    assert audit.entries[-1]["code"] == "permit_settle_failed"
    monkeypatch.setattr(db, "_connect", connect)
    assert _store(db).records()[0].state is PermitState.CONFIRMED and _active(db)[0] is not None    # 자원은 계속 막혀 있다


def test_a_lost_database_before_the_delete_calls_nothing(db, monkeypatch):
    world, instance, calls = _world(db)
    gate = world.gate(world.approval(instance, approver="github:1"), instance)

    def fail():
        raise sqlite3.OperationalError("lost")
    monkeypatch.setattr(db, "_connect", fail)
    with pytest.raises(OSError):
        execute_delete(cloud=world.cloud, ledger=world.ledger, intents=_server(db), **gate)
    assert calls == []


def test_running_out_of_retries_is_a_store_failure(db, monkeypatch):
    _seed(db, "i-1")
    store = _store(db)
    store.issue_or_get(_permit())

    def always_changed(*args):
        raise permit_db._Changed
    monkeypatch.setattr(store, "_save", always_changed)
    with pytest.raises(PermitStoreBusy) as caught:
        store.confirm("p1", T0)
    assert isinstance(caught.value, OSError) and _store(db).get("p1").state is PermitState.ISSUED
