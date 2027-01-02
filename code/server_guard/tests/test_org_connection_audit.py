"""기관 연결을 바꾼 사람을 감사 기록에 남기는 저장소(`org_connection_store.RecordedConnectionStore`).

`test_org_registration`의 시험을 이 저장소로 한 번 더 돌린다. SQLite는 늘, MySQL은 `SERVER_GUARD_TEST_MYSQL_URL`이 있으면 돈다.
"""
from __future__ import annotations

from dataclasses import replace

import pytest

from server_guard import org_members as om, org_registration as reg
from server_guard.audit import FileAuditLog
from server_guard.org_aws import CloudAccountConflict, ServiceIdentityError
from server_guard.org_connection_store import RecordedConnectionStore, SharedConnectionStore
from server_guard.org_registration import ConnectionNotFound, ConnectionStateError, ConnectionStoreError, disconnect, issue, reopen
from test_course_settings import attempts, records
from test_db import db, empty  # noqa: F401 — pytest가 쓰는 fixture
from test_org_members import _break_first
from test_org_registration import *  # noqa: F401,F403 — 같은 시험을 이 저장소로 돌린다
from test_org_registration import ACCT, FAILED, NOW, ORG_A, ORG_B, PASSED, _arns, _register, _usable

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


def _changes(log):
    """점검 기록을 뺀 나머지."""
    return [(code, details) for code, details in records(log) if not code.startswith("connection_check_")]


def _tries(log):
    """점검 기록을 뺀, 저장 시도마다 남은 코드들."""
    return [codes for codes in attempts(log) if not codes[0].startswith("connection_check_")]


def _who(org=ORG_A):
    return {"actor_id": f"mem_{org[-4:]}_{BOSS}", "actor_role": om.MANAGER, "institution_id": org}


# ---- 남기는 것 ----

def test_every_change_says_who_made_it(store, checks, log):  # noqa: F811
    usable = _usable(store)
    disconnect(ORG_A, usable.connection_id, store=store, now=NOW)
    last = reopen(ORG_A, usable.connection_id, store=store)
    assert _changes(log) == [(code, {**_who(), "connection_id": last.connection_id, "connection_version": version})
                            for version, code in enumerate(CODES, 1)]
    assert {(e["event"], e["actor"]) for e in log.entries} == {("org_changed", "human")} and [len(codes) for codes in _tries(log)] == [1] * 4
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
    assert [code for code, _ in _changes(log)] == ["connection_opened", "connection_disconnected"]


def test_a_refused_change_is_not_recorded_or_tried_again(store, checks, log, monkeypatch):  # noqa: F811
    _usable(store)
    other = issue(ORG_B, "cpc-", store=store)
    before, tried, lock = _changes(log), [], store._lock_institution
    monkeypatch.setattr(store, "_lock_institution", lambda tx, org: tried.append(org) or lock(tx, org))
    with pytest.raises(CloudAccountConflict):
        _register(store, other, ORG_B)                                           # 이미 다른 기관에 묶인 계정
    refused = len(tried)
    with pytest.raises(ConnectionStateError):
        store.swap(replace(other, version=3), expected_version=2)                # 낡은 판
    assert _changes(log) == before and refused == len(tried) - refused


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
    (code, work), before, written = change, store.connections(ORG_A), len(_changes(log))
    restore = _break_save(store, db, monkeypatch, after_commit=False)
    with pytest.raises(ConnectionStoreError):
        work()
    restore()
    (wrote, details), (then, cancelled) = _changes(log)[written:]
    assert (wrote, then, cancelled) == (code, "cancelled", {**details, "of_code": code}) and store.connections(ORG_A) == before
    work()
    assert records(log)[-1][0] == code and store.connections(ORG_A) != before


def test_a_connection_lost_right_after_saving_is_a_success(change, store, db, log, monkeypatch):  # noqa: F811
    (code, work), before, written = change, store.connections(ORG_A), len(_changes(log))
    restore = _break_save(store, db, monkeypatch, after_commit=True)
    work()
    restore()
    assert [c for c, _ in _changes(log)][written:] == [code] and store.connections(ORG_A) != before


@pytest.mark.parametrize("after_commit", [True, False])
def test_when_the_database_cannot_be_read_again_the_result_is_unknown(change, store, db, log, monkeypatch, after_commit):  # noqa: F811
    (code, work), written = change, len(_tries(log))
    restore = _break_save(store, db, monkeypatch, after_commit=after_commit, then_down=True)
    with pytest.raises(ConnectionStoreError):
        work()
    restore()
    assert _tries(log)[written:] == [[code, "result_unknown"]]


def test_when_the_connection_changed_again_the_result_is_unknown(store, checks, db, log, monkeypatch):  # noqa: F811
    usable = _usable(store)
    written, look = len(_tries(log)), store._is_saved
    restore = _break_save(store, db, monkeypatch, after_commit=True)

    def reopened_meanwhile(new):
        monkeypatch.setattr(store, "_is_saved", look)
        reopen(ORG_A, usable.connection_id, store=RecordedConnectionStore(db, log, BOSS))
        return look(new)
    monkeypatch.setattr(store, "_is_saved", reopened_meanwhile)
    with pytest.raises(ConnectionStoreError):
        disconnect(ORG_A, usable.connection_id, store=store, now=NOW)
    restore()
    assert _tries(log)[written:] == [["connection_disconnected", "result_unknown"], ["connection_reopened"]]


def test_a_change_another_tab_made_first_is_not_taken_for_ours(store, checks, db, log, monkeypatch):  # noqa: F811
    usable = _usable(store)
    written, look = len(_tries(log)), store._is_saved
    restore = _break_save(store, db, monkeypatch, after_commit=False)

    def other_tab(new):
        monkeypatch.setattr(store, "_is_saved", look)
        disconnect(ORG_A, usable.connection_id, store=RecordedConnectionStore(db, log, BOSS), now=NOW.replace(hour=1))
        return look(new)
    monkeypatch.setattr(store, "_is_saved", other_tab)
    with pytest.raises(ConnectionStoreError):
        disconnect(ORG_A, usable.connection_id, store=store, now=NOW)
    restore()
    assert _tries(log)[written:] == [["connection_disconnected", "cancelled"], ["connection_disconnected"]]


def test_after_a_crash_the_version_tells_which_record_was_saved(store, checks, db, log, monkeypatch):  # noqa: F811
    """기록한 뒤 저장을 확정하기 전에 프로세스가 죽으면 저장되지 않은 변경의 줄이 남는다."""
    usable = _usable(store)
    written = len(_changes(log))

    class Died(BaseException):
        pass

    def die(*_args, **_kwargs):
        raise Died
    with monkeypatch.context() as patch:
        append = log.append
        patch.setattr(log, "append", lambda *args, **kwargs: (append(*args, **kwargs), die()))
        patch.setattr("server_guard.org_audit.OrgAudit._settle", die)            # 죽은 프로세스는 뒤처리를 하지 못한다
        with pytest.raises(Died):
            disconnect(ORG_A, usable.connection_id, store=store, now=NOW)
    (_, lost), = _changes(log)[written:]
    assert lost["connection_version"] == store.get(ORG_A, usable.connection_id).version + 1   # DB의 판보다 높다 — 저장되지 않았다
    disconnect(ORG_A, usable.connection_id, store=store, now=NOW)
    assert [d["connection_version"] for _, d in _changes(log)[written:]] == [lost["connection_version"]] * 2   # 판이 같으면 나중 줄이 저장된 것이다
    assert store.get(ORG_A, usable.connection_id).version == lost["connection_version"]


# ---- 점검 ----

@pytest.mark.parametrize("answer, outcome", [(PASSED, "passed"), (FAILED, "failed"), (ServiceIdentityError("x"), "error"), (KeyboardInterrupt(), "error")])
def test_every_check_is_recorded_before_and_after_calling_aws(store, log, monkeypatch, answer, outcome):
    waiting, during = issue(ORG_A, "cpc-", store=store), []

    def check(*_args, **_kwargs):
        during.append(attempts(log)[-1])
        if isinstance(answer, BaseException):
            raise answer
        return answer
    monkeypatch.setattr(reg, "check_connection", check)
    try:
        _register(store, waiting)
    except BaseException as error:                                               # noqa: BLE001
        assert error is answer
    assert during == [["connection_check_started"]]                              # AWS를 부르기 전에 이미 디스크에 있다
    checked = [codes for codes in attempts(log) if codes[0] == "connection_check_started"]
    assert checked == [["connection_check_started", f"connection_check_{outcome}"]]
    about = {**_who(), "connection_id": waiting.connection_id, "connection_version": waiting.version}
    assert [d for code, d in records(log) if code.startswith("connection_check_")] == [about, about]


def test_a_check_that_cannot_be_recorded_does_not_call_aws(store, checks, log, monkeypatch):  # noqa: F811
    waiting = issue(ORG_A, "cpc-", store=store)

    def full(*_args, **_kwargs):
        raise OSError("disk full")
    monkeypatch.setattr(log, "append", full)
    with pytest.raises(ConnectionStoreError):
        _register(store, waiting)
    assert checks.seen == [] and store.get(ORG_A, waiting.connection_id) == waiting


def test_an_account_is_not_registered_when_the_result_of_its_check_cannot_be_recorded(store, checks, log, monkeypatch):  # noqa: F811
    waiting, append = issue(ORG_A, "cpc-", store=store), log.append

    def not_the_result(event, **kwargs):                                         # 뒤따를 등록 기록은 막지 않는다
        if kwargs["code"] == "connection_check_passed":
            raise OSError("disk full")
        return append(event, **kwargs)
    monkeypatch.setattr(log, "append", not_the_result)
    with pytest.raises(ConnectionStoreError):
        _register(store, waiting)
    assert store.get(ORG_A, waiting.connection_id) == waiting and attempts(log)[-1] == ["connection_check_started"]


def test_someone_who_no_longer_manages_the_institution_starts_no_check(store, checks, log, db):  # noqa: F811
    waiting = issue(ORG_A, "cpc-", store=store)
    with db.transaction() as tx:
        tx.execute("UPDATE members SET role = 'student' WHERE member_id = ?", (_who()["actor_id"],))
    with pytest.raises(ConnectionNotFound):
        _register(store, waiting)
    assert checks.seen == [] and [code for code, _ in records(log)] == ["connection_opened"]
