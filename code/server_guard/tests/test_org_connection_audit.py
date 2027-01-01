"""기관 연결을 바꾼 사람을 감사 기록에 남기는 저장소(`org_connection_store.RecordedConnectionStore`).

`test_org_registration`의 시험을 이 저장소로 한 번 더 돌린다. SQLite는 늘, MySQL은 `SERVER_GUARD_TEST_MYSQL_URL`이 있으면 돈다.
"""
from __future__ import annotations

from dataclasses import replace

import pytest

from server_guard import org_members as om
from server_guard.audit import FileAuditLog
from server_guard.org_aws import CloudAccountConflict
from server_guard.org_connection_store import RecordedConnectionStore, SharedConnectionStore
from server_guard.org_registration import ConnectionNotFound, ConnectionStateError, ConnectionStoreError, disconnect, issue, reopen
from test_course_settings import attempts, records
from test_db import db, empty  # noqa: F401 — pytest가 쓰는 fixture
from test_org_members import _break_first
from test_org_registration import *  # noqa: F401,F403 — 같은 시험을 이 저장소로 돌린다
from test_org_registration import ACCT, FAILED, NOW, ORG_A, ORG_B, _arns, _register, _usable

BOSS, STUDENT = 501, 502
CODES = ["connection_opened", "connection_registered", "connection_disconnected", "connection_reopened"]


@pytest.fixture
def log(tmp_path):
    return FileAuditLog(tmp_path / "org_audit.jsonl", lambda: NOW)


@pytest.fixture
def store(db, log):  # noqa: F811
    """담당자 한 사람이 쓰는 저장소. 세 기관을 모두 맡는다."""
    with db.transaction() as tx:
        for github_id in (BOSS, STUDENT):
            tx.insert("users", github_id=github_id, revoke_epoch=0, link_version=0)
        for org in (ORG_A, ORG_B, "org_cccc3333"):
            tx.insert("institutions", institution_id=org)
            for github_id, role in ((BOSS, om.MANAGER), (STUDENT, om.STUDENT)):
                tx.insert("members", member_id=f"mem_{org[-4:]}_{github_id}", institution_id=org, github_id=github_id, role=role,
                          status="active", membership_version=1)
    return RecordedConnectionStore(db, log, BOSS)


def _who(org=ORG_A):
    return {"actor_id": f"mem_{org[-4:]}_{BOSS}", "actor_role": om.MANAGER, "institution_id": org}


# ---- 남기는 것 ----

def test_every_change_says_who_made_it(store, checks, log):  # noqa: F811
    usable = _usable(store)
    disconnect(ORG_A, usable.connection_id, store=store, now=NOW)
    last = reopen(ORG_A, usable.connection_id, store=store)
    assert records(log) == [(code, {**_who(), "connection_id": last.connection_id, "connection_version": version})
                            for version, code in enumerate(CODES, 1)]
    assert {(e["event"], e["actor"]) for e in log.entries} == {("org_changed", "human")} and len({e["request_id"] for e in log.entries}) == 4
    _register(store, last)                                                       # 다시 연 연결을 등록해도 등록으로 남는다
    assert records(log)[-1][0] == "connection_registered" and log.verify() == []


def test_the_record_has_no_external_id_account_or_role(store, checks, log):  # noqa: F811
    first = issue(ORG_A, "cpc-", store=store)
    _register(store, first)
    disconnect(ORG_A, first.connection_id, store=store, now=NOW)
    again = reopen(ORG_A, first.connection_id, store=store)
    written = log.path.read_text(encoding="utf-8")
    assert not [secret for secret in (first.external_id, again.external_id, ACCT, "arn:aws", "github") if secret in written]


def test_what_changed_nothing_is_not_recorded(store, checks, log):  # noqa: F811
    waiting = issue(ORG_A, "cpc-", store=store)
    assert issue(ORG_A, "cpc-", store=store) == waiting
    checks.answer = FAILED
    assert not _register(store, waiting).check.ok
    disconnect(ORG_A, waiting.connection_id, store=store, now=NOW)
    disconnect(ORG_A, waiting.connection_id, store=store, now=NOW)
    store.get(ORG_A, waiting.connection_id), store.connections(ORG_A)
    assert [code for code, _ in records(log)] == ["connection_opened", "connection_disconnected"]


def test_a_refused_change_is_not_recorded_or_tried_again(store, checks, log, monkeypatch):  # noqa: F811
    _usable(store)
    other = issue(ORG_B, "cpc-", store=store)
    before, tried, lock = len(log.entries), [], store._lock_institution
    monkeypatch.setattr(store, "_lock_institution", lambda tx, org: tried.append(org) or lock(tx, org))
    with pytest.raises(CloudAccountConflict):
        _register(store, other, ORG_B)                                           # 이미 다른 기관에 묶인 계정
    refused = len(tried)
    with pytest.raises(ConnectionStateError):
        store.swap(replace(other, version=3), expected_version=2)                # 낡은 판
    assert len(log.entries) == before and refused == len(tried) - refused


# ---- 사람 ----

@pytest.mark.parametrize("change", [
    "UPDATE members SET role = 'student' WHERE member_id = ?", "UPDATE members SET status = 'inactive' WHERE member_id = ?"])
def test_someone_who_no_longer_manages_the_institution_changes_nothing(store, checks, log, db, change):  # noqa: F811
    usable = _usable(store)
    before = len(log.entries)
    with db.transaction() as tx:
        tx.execute(change, (_who()["actor_id"],))
    for work in (lambda: issue(ORG_A, "cpc-", store=store), lambda: disconnect(ORG_A, usable.connection_id, store=store, now=NOW)):
        with pytest.raises(ConnectionNotFound):
            work()
    assert SharedConnectionStore(db).connections(ORG_A) == [usable] and len(log.entries) == before


@pytest.mark.parametrize("github_id", [STUDENT, 999])
def test_others_change_nothing(store, log, db, github_id):  # noqa: F811
    with pytest.raises(ConnectionNotFound):
        issue(ORG_A, "cpc-", store=RecordedConnectionStore(db, log, github_id))
    assert store.connections(ORG_A) == [] and log.entries == []


# ---- 저장과 기록이 어긋날 때 ----

@pytest.fixture(params=CODES)
def change(request, store, checks):  # noqa: F811
    """(무엇을 바꾸는지, 바꾸는 함수). 그 앞 단계까지는 해 둔다."""
    code = request.param
    if code == CODES[0]:
        return code, lambda: issue(ORG_A, "cpc-", store=store)
    waiting = issue(ORG_A, "cpc-", store=store)
    if code == CODES[1]:
        return code, lambda: _register(store, waiting)
    _register(store, waiting)
    if code == CODES[2]:
        return code, lambda: disconnect(ORG_A, waiting.connection_id, store=store, now=NOW)
    disconnect(ORG_A, waiting.connection_id, store=store, now=NOW)
    return code, lambda: reopen(ORG_A, waiting.connection_id, store=store)


def _break_save(store, db, monkeypatch, **how):
    """바꾸기 전에 읽는 것은 두고 저장하는 트랜잭션부터 깨뜨린다."""
    real, undo = store._change, []

    def change(*args):
        undo.append(_break_first(db, monkeypatch, **how))
        return real(*args)
    monkeypatch.setattr(store, "_change", change)

    def restore():
        undo[0]()
        monkeypatch.setattr(store, "_change", real)
    return restore


def test_what_cannot_be_recorded_is_not_saved(change, store, log, monkeypatch):
    before = store.connections(ORG_A)

    def full(*_args, **_kwargs):
        raise OSError("disk full")
    monkeypatch.setattr(log, "append", full)
    with pytest.raises(ConnectionStoreError):
        change[1]()
    assert store.connections(ORG_A) == before


def test_a_record_of_a_change_that_was_not_saved_is_cancelled(change, store, db, log, monkeypatch):  # noqa: F811
    (code, work), before, written = change, store.connections(ORG_A), len(log.entries)
    restore = _break_save(store, db, monkeypatch, after_commit=False)
    with pytest.raises(ConnectionStoreError):
        work()
    restore()
    (wrote, details), (then, cancelled) = records(log)[written:]
    assert (wrote, then, cancelled) == (code, "cancelled", {**details, "of_code": code}) and store.connections(ORG_A) == before
    work()
    assert records(log)[-1][0] == code and store.connections(ORG_A) != before


def test_a_connection_lost_right_after_saving_is_a_success(change, store, db, log, monkeypatch):  # noqa: F811
    (code, work), before, written = change, store.connections(ORG_A), len(log.entries)
    restore = _break_save(store, db, monkeypatch, after_commit=True)
    work()
    restore()
    assert [c for c, _ in records(log)][written:] == [code] and store.connections(ORG_A) != before


@pytest.mark.parametrize("after_commit", [True, False])
def test_when_the_database_cannot_be_read_again_the_result_is_unknown(change, store, db, log, monkeypatch, after_commit):  # noqa: F811
    (code, work), written = change, len(log.entries)
    restore = _break_save(store, db, monkeypatch, after_commit=after_commit, then_down=True)
    with pytest.raises(ConnectionStoreError):
        work()
    restore()
    assert attempts(log)[written:] == [[code, "result_unknown"]]


def test_when_the_connection_changed_again_the_result_is_unknown(store, checks, db, log, monkeypatch):  # noqa: F811
    usable = _usable(store)
    written, look = len(log.entries), store._is_saved
    restore = _break_save(store, db, monkeypatch, after_commit=True)

    def reopened_meanwhile(new):
        monkeypatch.setattr(store, "_is_saved", look)
        reopen(ORG_A, usable.connection_id, store=RecordedConnectionStore(db, log, BOSS))
        return look(new)
    monkeypatch.setattr(store, "_is_saved", reopened_meanwhile)
    with pytest.raises(ConnectionStoreError):
        disconnect(ORG_A, usable.connection_id, store=store, now=NOW)
    restore()
    assert attempts(log)[written:] == [["connection_disconnected", "result_unknown"], ["connection_reopened"]]


def test_a_change_another_tab_made_first_is_not_taken_for_ours(store, checks, db, log, monkeypatch):  # noqa: F811
    usable = _usable(store)
    written, look = len(log.entries), store._is_saved
    restore = _break_save(store, db, monkeypatch, after_commit=False)

    def other_tab(new):
        monkeypatch.setattr(store, "_is_saved", look)
        disconnect(ORG_A, usable.connection_id, store=RecordedConnectionStore(db, log, BOSS), now=NOW.replace(hour=1))
        return look(new)
    monkeypatch.setattr(store, "_is_saved", other_tab)
    with pytest.raises(ConnectionStoreError):
        disconnect(ORG_A, usable.connection_id, store=store, now=NOW)
    restore()
    assert attempts(log)[written:] == [["connection_disconnected", "cancelled"], ["connection_disconnected"]]
