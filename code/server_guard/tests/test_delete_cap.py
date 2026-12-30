"""24시간 삭제 상한(D-149 ③). 불변 조건: 어떤 순서·동시 실행·재시작·기록 유실에서도 최근 24시간의 삭제 호출이 상한을 넘지 않는다."""
from __future__ import annotations

import json
import threading
from datetime import timedelta

import pytest

from conftest import World
from permit_helpers import HOUR, T0, gate_permit, make_store, reach
from server_guard.audit import AuditLog
from server_guard.executor import DurableIntentLog, IntentLog, execute_delete, resume
from server_guard.gate import Ledger
from server_guard.permit import DELETE_CAP, PermitCode, PermitState
from server_guard.port import AccessDenied, CloudTimeout

DAY = timedelta(hours=24)
SPENT = [PermitState.CONFIRMED, PermitState.DONE, PermitState.UNKNOWN, PermitState.ABORTED_BEFORE_CALL]


def _fill(store, count, state=PermitState.DONE, *, tmp_path=None, start=0, **over):
    for n in range(start, start + count):
        reach(store, gate_permit(f"old-{n}", f"r-{n}", **over), state, tmp_path=tmp_path)


def _issue(store, permit_id="new", **over):
    permit = gate_permit(permit_id, f"i-{permit_id}", **over)
    assert store.issue_or_get(permit).ok
    return permit


@pytest.fixture(params=["memory", "durable"])
def store(request, tmp_path):
    return make_store(request.param, tmp_path)


@pytest.mark.parametrize("state", SPENT)
def test_the_delete_after_the_cap_is_refused_and_its_permit_stays_issued(store, state):
    _fill(store, DELETE_CAP, state)
    _issue(store)
    result = store.confirm("new", T0)
    assert (result.ok, result.code) == (False, PermitCode.DELETE_CAP_REACHED)
    assert store.get("new").state is PermitState.ISSUED


def test_the_last_delete_under_the_cap_is_allowed(store):
    _fill(store, DELETE_CAP - 1)
    _issue(store)
    assert store.confirm("new", T0).ok


@pytest.mark.parametrize("state", [PermitState.ISSUED, PermitState.EXPIRED])
def test_a_permit_that_never_deleted_is_not_counted(store, state):
    _fill(store, DELETE_CAP * 2, state)
    _issue(store)
    assert store.confirm("new", T0).ok


def test_a_delete_the_cloud_refused_gives_its_place_back(store):
    _fill(store, DELETE_CAP - 1)
    _issue(store, "refused")
    assert store.confirm("refused", T0).ok and store.mark_retry("refused").ok and store.revert("refused").ok
    _issue(store)
    assert store.confirm("new", T0).ok


def test_a_delete_confirmed_just_before_its_permit_expired_counts_for_the_whole_day(store):
    """확정 시각은 저장되지 않는다. 발급 시각으로 세면 이 삭제를 일찍 놓친다."""
    last = T0 + 3 * HOUR - timedelta(seconds=1)
    for n in range(DELETE_CAP):
        store.issue_or_get(gate_permit(f"late-{n}", f"r-{n}", expires_at=T0 + 3 * HOUR))
        assert store.confirm(f"late-{n}", last).ok
    now = last + DAY - timedelta(seconds=1)
    _issue(store, issued_at=now, expires_at=now + HOUR)
    assert store.confirm("new", now).code is PermitCode.DELETE_CAP_REACHED


def test_places_open_again_after_the_window(store):
    _fill(store, DELETE_CAP)                                  # 만료 시각 T0+1시간
    now = T0 + HOUR + DAY
    _issue(store, issued_at=now, expires_at=now + HOUR)
    assert store.confirm("new", now).ok


def test_the_cap_can_only_be_lowered(store):
    _fill(store, 2)
    _issue(store)
    assert store.confirm("new", T0, delete_cap=2).code is PermitCode.DELETE_CAP_REACHED
    for bad in (0, -1, DELETE_CAP + 1, True, "3", None):
        with pytest.raises(ValueError):
            store.confirm("new", T0, delete_cap=bad)
    assert store.confirm("new", T0, delete_cap=3).ok


@pytest.mark.parametrize("kind", ["memory", "durable"])
def test_parallel_confirms_never_pass_the_cap(kind, tmp_path):
    shared = make_store(kind, tmp_path)
    for n in range(DELETE_CAP * 2):
        shared.issue_or_get(gate_permit(f"p-{n}", f"r-{n}"))
    start, codes = threading.Barrier(DELETE_CAP * 2), []

    def run(n):
        own = shared if kind == "memory" else make_store(kind, tmp_path)      # 파일판은 프로세스마다 다른 객체다
        start.wait(30)
        codes.append(own.confirm(f"p-{n}", T0).code)

    workers = [threading.Thread(target=run, args=(n,)) for n in range(DELETE_CAP * 2)]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join(60)
    assert codes.count(PermitCode.OK) == DELETE_CAP and codes.count(PermitCode.DELETE_CAP_REACHED) == DELETE_CAP


# ---- 실행기까지: 클라우드가 받은 삭제 호출 수로 본다 ----

class _Runs:
    """백업을 확인한 볼륨을 여러 개 두고 같은 실행기로 지운다."""

    def __init__(self, count):
        self.w = World()
        self.volumes = [self.w.fake.add_volume(tags={"env": "test"}, data_manifest={"rows": 1, "checksum": "c"}) for _ in range(count)]
        for vid in self.volumes:
            self.w.fake.lock_snapshot(self.w.fake.seed_snapshot(vid, age=timedelta(hours=1)), 14)
            self.w.verifier.request(vid)
        self.w.clock.advance(timedelta(minutes=21))
        self.sent, delete = [], self.w.cloud.delete
        self.w.cloud.delete = lambda rid, **kw: (self.sent.append(rid), delete(rid, **kw))[1]

    def delete(self, vid, intents, audit=None, **over):
        gate = self.w.gate(self.w.approval(vid, **over), vid)
        return execute_delete(cloud=self.w.cloud, ledger=Ledger(), intents=intents, audit=audit, dispatch_now=self.w.clock.now, **gate)


def test_the_eleventh_delete_calls_nothing_even_after_a_restart(tmp_path):
    runs, path, audit = _Runs(DELETE_CAP + 1), tmp_path / "intents.json", AuditLog(lambda: T0)
    for vid in runs.volumes[:DELETE_CAP]:
        assert runs.delete(vid, DurableIntentLog(path)).status == "EXECUTED"       # 매번 새 객체 — 재시작과 같다
    held = runs.delete(runs.volumes[-1], DurableIntentLog(path), audit)
    assert (held.status, held.decision.code) == ("HELD", "delete_cap_reached")
    assert runs.sent == runs.volumes[:DELETE_CAP]
    assert audit.entries[-1]["event"] == "held" and audit.entries[-1]["code"] == "delete_cap_reached"


def test_losing_only_the_permit_file_does_not_reset_the_count(tmp_path):
    runs, path = _Runs(DELETE_CAP + 1), tmp_path / "intents.json"
    for vid in runs.volumes[:DELETE_CAP]:
        assert runs.delete(vid, DurableIntentLog(path)).status == "EXECUTED"
    (tmp_path / "intents.json.permits").unlink()
    held = runs.delete(runs.volumes[-1], DurableIntentLog(path))
    assert held.decision.code == "delete_cap_reached" and len(runs.sent) == DELETE_CAP


def test_losing_only_the_intent_file_does_not_reset_the_count(tmp_path):
    """호출이 나간 뒤 확정을 저장하지 못하고 멈췄고 의도 파일까지 잃은 경우. 복구는 허가를 `호출 전 중단`으로 닫지만 삭제는 이미 됐다."""
    runs, path = _Runs(DELETE_CAP + 1), tmp_path / "intents.json"
    for vid in runs.volumes[:DELETE_CAP - 1]:
        assert runs.delete(vid, DurableIntentLog(path)).status == "EXECUTED"

    class Stopped(BaseException):
        pass
    last, delete = runs.volumes[DELETE_CAP - 1], runs.w.cloud.delete

    def delete_then_stop(rid, **kw):
        delete(rid, **kw)
        raise Stopped
    runs.w.cloud.delete = delete_then_stop
    with pytest.raises(Stopped):
        runs.delete(last, DurableIntentLog(path))
    runs.w.cloud.delete = delete
    path.unlink()
    resume(runs.w.cloud, Ledger(), DurableIntentLog(path))
    assert runs.delete(runs.volumes[-1], DurableIntentLog(path)).decision.code == "delete_cap_reached"
    assert runs.sent == runs.volumes[:DELETE_CAP]


@pytest.mark.parametrize("at, counted", [(None, 1), ("?", 1), ((T0 - DAY + HOUR).isoformat(), 1), ((T0 - DAY).isoformat(), 0)])
def test_a_sent_delete_without_a_permit_counts_until_its_day_is_over(at, counted):
    entry = {"request_id": "x", "action": "delete", "resource_id": "r", "phase": "done", "dispatching": "1"}
    if at is not None:
        entry["dispatched_at"] = at
    assert IntentLog([entry]).deletes_without_permit(T0) == counted


@pytest.mark.parametrize("state, counted", [(s, 0) for s in SPENT] + [(PermitState.ISSUED, 1), (PermitState.EXPIRED, 1)])
def test_a_sent_delete_counts_exactly_once_whatever_its_permit_says(state, counted):
    """백업에서 되살아난 허가는 `발급됨`·`만료됨`일 수 있다. 상한이 그 상태를 세지 않으므로 의도 기록 쪽에서 세어야 한다."""
    log = IntentLog([{"request_id": "x", "action": "delete", "resource_id": "r", "phase": "done", "dispatching": "1", "dispatched_at": T0.isoformat()}])
    reach(log.permits, gate_permit("x", "r"), state)
    assert log.deletes_without_permit(T0) == counted


def test_an_intent_that_was_never_sent_is_not_counted():
    entries = [{"request_id": "a", "action": "delete", "resource_id": "r", "phase": "closed"},
               {"request_id": "b", "action": "create_snapshot", "resource_id": "r", "phase": "done", "dispatching": "not_started"}]
    assert IntentLog(entries).deletes_without_permit(T0) == 0


def test_an_unreadable_permit_file_calls_nothing(tmp_path):
    runs, path = _Runs(1), tmp_path / "intents.json"
    intents = DurableIntentLog(path)
    (tmp_path / "intents.json.permits").write_text(json.dumps({"version": 1}))
    with pytest.raises(ValueError):
        runs.delete(runs.volumes[0], intents)
    assert runs.sent == []


@pytest.mark.parametrize("raw", ["0", "11", "-1", "ten", "1.5", "１"])
def test_a_wrong_setting_holds_instead_of_using_the_default(raw, monkeypatch):
    monkeypatch.setenv("SG_DELETE_CAP", raw)
    runs = _Runs(1)
    held = runs.delete(runs.volumes[0], IntentLog())
    assert (held.status, held.decision.code) == ("HELD", "delete_cap_invalid") and runs.sent == []


def test_the_setting_lowers_the_cap_and_the_same_approval_works_when_a_place_opens(monkeypatch):
    monkeypatch.setenv("SG_DELETE_CAP", "1")
    runs, intents = _Runs(2), IntentLog()
    first, second = runs.volumes
    assert runs.delete(first, intents).status == "EXECUTED"
    assert runs.delete(second, intents).decision.code == "delete_cap_reached"
    monkeypatch.setenv("SG_DELETE_CAP", "2")
    assert runs.delete(second, intents).status == "EXECUTED" and runs.sent == [first, second]


@pytest.mark.parametrize("error, status, places", [(AccessDenied("no"), "DENIED", 1), (CloudTimeout("?"), "UNKNOWN", 0)])
def test_a_refused_call_is_not_counted_but_an_unknown_one_is(error, status, places, monkeypatch):
    monkeypatch.setenv("SG_DELETE_CAP", "1")
    runs, intents = _Runs(2), IntentLog()
    delete = runs.w.cloud.delete

    def fail(rid, **kw):
        raise error
    runs.w.cloud.delete = fail
    assert runs.delete(runs.volumes[0], intents).status == status
    runs.w.cloud.delete = delete
    assert (runs.delete(runs.volumes[1], intents).status == "EXECUTED") is bool(places)
