"""허가 표 1-b. claim 단독의 특성은 유지하고 실행기에서는 같은 자원에 한 번만 호출한다."""
from __future__ import annotations

import multiprocessing
import threading
from dataclasses import replace
from datetime import timedelta

import pytest

from server_guard.audit import AuditLog, FileAuditLog
from server_guard.executor import DurableIntentLog, IntentLog, execute_delete, execute_permit, resume
from server_guard.gate import Ledger, decide_delete
from server_guard.permit import PermitState
from server_guard.port import AccessDenied, CloudTimeout, NotPermitted, ResourceInUse

from conftest import World


def _world():
    w = World()
    iid, vid = w.instance_with_volume()
    w.backup(vid)
    return w, iid


class _PausedBeforeMark:
    """`dispatching`(호출 직전 표시) **직전에** 멈추는 의도 기록 — 선점은 끝났고 아직 표시는 없는 틈을 시험이 정한 순간에 만든다."""

    def __init__(self) -> None:
        self.reached = threading.Event()
        self.resume = threading.Event()

    def pause(self, request_id: str) -> None:
        if request_id == "req-A":
            self.reached.set()
            assert self.resume.wait(timeout=30), "시험이 재개 신호를 주지 않았다"


class _PausingMemoryLog(IntentLog):
    def __init__(self, hook: _PausedBeforeMark) -> None:
        super().__init__()
        self.hook = hook

    def dispatching(self, request_id, at=""):
        self.hook.pause(request_id)
        return super().dispatching(request_id, at)


class _PausingDurableLog(DurableIntentLog):
    def __init__(self, path, hook: _PausedBeforeMark) -> None:
        self.hook = hook
        super().__init__(path)

    def dispatching(self, request_id, at=""):
        self.hook.pause(request_id)
        return super().dispatching(request_id, at)


def _logs(kind: str, tmp_path, hook):
    if kind == "memory":
        shared = _PausingMemoryLog(hook)
        return shared, shared                                                   # 같은 프로세스 — 한 객체를 함께 쓴다
    p = tmp_path / "intents.json"
    return _PausingDurableLog(p, hook), DurableIntentLog(p)                      # 다른 프로세스 — 같은 파일을 따로 연다


@pytest.mark.parametrize("kind", ["memory", "durable"])
def test_claim_alone_lets_two_approvals_claim_the_same_resource(kind, tmp_path):
    """특성 시험(현재 사실): 표시가 붙기 전에는 서로 다른 요청 ID의 선점이 둘 다 성공한다. 표시가 붙은 뒤에야 세 번째가 막힌다."""
    hook = _PausedBeforeMark()
    hook.resume.set()                                                           # 이 시험은 멈추지 않고 순서대로 부른다
    log_a, log_b = _logs(kind, tmp_path, hook)
    assert log_a.claim("req-A", "delete", "i-1") is True
    assert log_b.claim("req-B", "delete", "i-1") is True                         # 같은 자원인데 둘 다 선점 — 틈
    assert log_b.dispatching("req-A") is True                                   # A에 표시가 붙은 **뒤에야**
    assert log_b.claim("req-C", "delete", "i-1") is False                       # 다른 승인이 막힌다
    assert log_b.unresolved_dispatch("i-1") == ["req-A"]


def _run_gap_scenario(kind: str, tmp_path) -> tuple[list[str], str, object]:
    """A가 선점 뒤 표시 직전에 멈춘 사이 B가 같은 자원의 삭제를 시도한다. (삭제 호출 목록, B의 결과, A의 결과)를 돌려준다."""
    w, iid = _world()
    hook = _PausedBeforeMark()
    log_a, log_b = _logs(kind, tmp_path, hook)
    calls: list[str] = []
    real = w.cloud.delete

    def counting(resource_id, kind=None):
        calls.append(resource_id)
        return real(resource_id)
    w.cloud.delete = counting
    outcome: dict[str, object] = {}

    def run_a():
        try:
            outcome["a"] = execute_delete(cloud=w.cloud, ledger=w.ledger, intents=log_a, **w.gate(w.approval(iid, request_id="req-A"), iid)).status
        except BaseException as exc:                                            # noqa: BLE001 — 두 번째 삭제는 「없음」으로 끝나 예외가 날 수 있다. 호출 횟수만 본다
            outcome["a"] = f"raised {type(exc).__name__}"

    t = threading.Thread(target=run_a)
    t.start()
    assert hook.reached.wait(timeout=30), "A가 선점 뒤 표시 직전까지 가지 못했다"
    b = execute_delete(cloud=w.cloud, ledger=w.ledger, intents=log_b, **w.gate(w.approval(iid, request_id="req-B"), iid))   # A가 멈춘 사이 B가 끝까지 간다
    hook.resume.set()
    t.join(timeout=30)
    assert not t.is_alive()
    return calls, b.status, outcome.get("a")


@pytest.mark.parametrize("kind", ["memory", "durable"])
def test_the_gap_scenario_runs_to_the_end_and_calls_the_cloud_at_least_once(kind, tmp_path):
    """장면이 실제로 돌았는지 확인한다(1-b 전후 모두 참) — 모두 거부하면 실패한다."""
    calls, b_status, a_status = _run_gap_scenario(kind, tmp_path)
    assert 1 <= len(calls) <= 2 and b_status in ("EXECUTED", "DENIED") and a_status is not None


@pytest.mark.parametrize("kind", ["memory", "durable"])
def test_two_approvals_for_one_resource_call_the_cloud_once(kind, tmp_path):
    calls, b_status, a_status = _run_gap_scenario(kind, tmp_path)
    assert len(calls) == 1, f"같은 자원에 삭제 호출이 {len(calls)}회 나갔다(B: {b_status}, A: {a_status})"
    assert (a_status, b_status) == ("EXECUTED", "DENIED")


def _worker(path, request_id, ready, proceed, out):
    w, iid = _world()
    log = DurableIntentLog(path)
    if request_id == "first":
        mark = log.dispatching

        def pause(*args):
            ready.set()
            assert proceed.wait(20)
            return mark(*args)

        log.dispatching = pause
    else:
        assert ready.wait(20)
    audit = FileAuditLog(path.parent / "audit.jsonl", w.clock.now)
    result = execute_delete(cloud=w.cloud, ledger=w.ledger, intents=log, audit=audit,
                            **w.gate(w.approval(iid, request_id=request_id), iid))
    out.put((result.status, w.cloud.calls.get("delete", 0)))
    proceed.set()


def test_two_processes_share_the_claim_gap_and_audit(tmp_path):
    ctx = multiprocessing.get_context("spawn")
    ready, proceed, out = ctx.Event(), ctx.Event(), ctx.Queue()
    path = tmp_path / "intents.json"
    procs = [ctx.Process(target=_worker, args=(path, key, ready, proceed, out)) for key in ("first", "second")]
    for proc in procs:
        proc.start()
    for proc in procs:
        proc.join(30)
        assert proc.exitcode == 0
    assert sorted(out.get(timeout=5) for _ in procs) == [("DENIED", 0), ("EXECUTED", 1)]
    audit = FileAuditLog(tmp_path / "audit.jsonl", World().clock.now)
    assert audit.verify() == []
    assert [(e["event"], e["code"]) for e in audit.entries] == [
        ("gate_decision", "ok"), ("gate_decision", "ok"), ("denied", "resource_busy"),
        ("executed", "ok"), ("post_delete_check", "clean"),
    ]


@pytest.fixture(params=["memory", "durable"])
def log(request, tmp_path):
    return IntentLog() if request.param == "memory" else DurableIntentLog(tmp_path / "intents.json")


def _issued(w, iid, log):
    args = dict(cloud=w.cloud, ledger=w.ledger, **w.gate(w.approval(iid), iid))
    decision, permit = decide_delete(store=log.permits, **args)
    assert decision.code == "ok" and permit.requester is None
    return permit, args


@pytest.mark.parametrize("change", ["unissued", "target", "action", "policy", "approver", "approval_time",
                                    "tag_digest", "spent", "expired", "clock", "forged"])
def test_permit_and_live_approval_must_agree(log, change):
    w, iid = _world()
    permit, args = _issued(w, iid, log)
    ap = args["approval"]
    if change == "unissued":
        log = IntentLog()
    elif change == "target":
        args["resource_id"] = w.instance_with_volume()[0]
    elif change == "action":
        args["action"] = "stop"
    elif change == "policy":
        args["policy_version"] = "v2"
        args["approval"] = replace(ap, policy_version="v2")
    elif change == "approver":
        args["approvers"] = frozenset({"another"})
        args["approval"] = replace(ap, approver="another")
    elif change == "approval_time":
        args["approval"] = replace(ap, issued_at=ap.issued_at - timedelta(seconds=1))
    elif change == "tag_digest":
        args["approval"] = replace(ap, target_tag_digest="changed")
    elif change == "spent":
        w.ledger.spent.add(ap.request_id)
    elif change == "expired":
        args["now"] = ap.expires_at
    elif change == "clock":
        args["now"] -= timedelta(seconds=1)
    else:
        permit = replace(permit, requester="forged")
        args["requester"] = "forged"
    assert execute_permit(permit=permit, intents=log, **args).status == "DENIED"
    assert not log.pending() and not w.cloud.calls.get("delete")


def test_keep_added_after_claim_stops_dispatch(log, monkeypatch):
    w, iid = _world()
    claim = log.claim

    def claim_then_keep(*args):
        assert claim(*args)
        w.fake.set_tag(iid, "keep", "true")
        return True

    monkeypatch.setattr(log, "claim", claim_then_keep)
    result = execute_delete(cloud=w.cloud, ledger=w.ledger, intents=log, **w.gate(w.approval(iid), iid))
    assert result.decision.code == "kept_by_owner" and not w.cloud.calls.get("delete")
    assert not log.pending() and log.permits.records()[0].state is PermitState.ISSUED


def test_recovery_claims_before_a_late_executor_can_dispatch(tmp_path, monkeypatch):
    w, iid = _world()
    log = DurableIntentLog(tmp_path / "intents.json")
    claim = log.claim
    audit = AuditLog(w.clock.now)

    def delayed(req, *args):
        assert resume(w.cloud, Ledger(), DurableIntentLog(log.path), audit) == {req: "NEW_APPROVAL_REQUIRED"}
        return claim(req, *args)

    monkeypatch.setattr(log, "claim", delayed)
    result = execute_delete(cloud=w.cloud, ledger=w.ledger, intents=log, **w.gate(w.approval(iid), iid))
    assert result.decision.code == "approval_reused" and not w.cloud.calls.get("delete")
    assert log.permits.records()[0].state is PermitState.ABORTED_BEFORE_CALL
    assert log.to_list()[0]["phase"] == "closed" and audit.entries[-1]["code"] == "NEW_APPROVAL_REQUIRED"


@pytest.mark.parametrize("stage", ["confirm", "claim", "dispatching"])
def test_storage_failure_never_dispatches_and_pre_call_retry_works(log, monkeypatch, stage):
    w, iid = _world()
    args = dict(cloud=w.cloud, ledger=w.ledger, intents=log, **w.gate(w.approval(iid), iid))

    def fail(*args, **kwargs):
        raise OSError("write failed")

    with monkeypatch.context() as m:
        m.setattr(log.permits if stage == "confirm" else log, stage, fail)
        with pytest.raises(OSError):
            execute_delete(**args)
    assert not w.cloud.calls.get("delete") and not log.pending()
    assert execute_delete(**args).status == "EXECUTED" and w.cloud.calls["delete"] == 1


@pytest.mark.parametrize("refusal", [AccessDenied, NotPermitted, ResourceInUse])
def test_refusal_saves_provider_id_before_release_and_retries_with_original_expiry(log, monkeypatch, refusal):
    w, iid = _world()
    ap = w.approval(iid)
    audit = AuditLog(w.clock.now)
    args = dict(cloud=w.cloud, ledger=w.ledger, intents=log, audit=audit, **w.gate(ap, iid))
    release = log.release

    def refuse(_):
        exc = refusal("refused")
        exc.request_id = "mock-request"
        raise exc

    def checked_release(req):
        assert log.entry(req)["provider_request_id"] == "mock-request"
        assert log.permits.get(req).retry_marked
        release(req)

    with monkeypatch.context() as m:
        m.setattr(w.cloud, "delete", refuse)
        m.setattr(log, "release", checked_release)
        assert execute_delete(**args).status == "DENIED"
    before = log.permits.get(ap.request_id)
    assert before.state is PermitState.ISSUED and not log.pending() and not w.ledger.spent
    assert audit.entries[-1]["event"] == "denied"
    args["now"] += timedelta(minutes=1)
    assert execute_delete(**args).status == "EXECUTED"
    assert log.permits.get(ap.request_id).permit == before.permit
    assert w.cloud.calls["delete"] == 1 and audit.verify() == []


@pytest.mark.parametrize("provider_id", [None, "mock-request"])
def test_lost_response_stays_blocked_after_restart(tmp_path, monkeypatch, provider_id):
    w, iid = _world()
    path = tmp_path / "intents.json"
    audit = FileAuditLog(tmp_path / "audit.jsonl", w.clock.now)
    calls = []

    def lost(rid):
        calls.append(rid)
        exc = CloudTimeout("lost")
        exc.request_id = provider_id
        raise exc

    monkeypatch.setattr(w.cloud, "delete", lost)
    ap = w.approval(iid)
    result = execute_delete(cloud=w.cloud, ledger=w.ledger, intents=DurableIntentLog(path), audit=audit, **w.gate(ap, iid))
    assert result.status == "UNKNOWN" and calls == [iid]
    log = DurableIntentLog(path)
    assert log.entry(ap.request_id).get("provider_request_id") == provider_id
    assert resume(w.cloud, Ledger(), log, audit) == {ap.request_id: "UNKNOWN_CALL_OUTCOME"}
    for approval in (ap, w.approval(iid, request_id="next")):
        retry = execute_delete(cloud=w.cloud, ledger=Ledger(), intents=log, audit=audit, **w.gate(approval, iid))
        assert retry.status == "DENIED"
    assert calls == [iid] and log.permits.get(ap.request_id).state is PermitState.UNKNOWN
    assert audit.verify() == [] and not any(e["event"] == "executed" for e in audit.entries)
    w.fake.delete(iid)  # 모의 공급자에 앞선 호출이 뒤늦게 반영됨
    assert resume(w.cloud, Ledger(), log, audit) == {ap.request_id: "RECOVERED_EXECUTED"}
    assert calls == [iid] and log.permits.get(ap.request_id).state is PermitState.DONE


@pytest.mark.parametrize("stage", ["marked", "released", "unflagged"])
def test_retry_mark_is_recovered_before_resume_can_consume_the_approval(tmp_path, stage):
    w, iid = _world()
    log = DurableIntentLog(tmp_path / "intents.json")
    p, args = _issued(w, iid, log)
    req = p.permit_id
    assert log.permits.confirm(req, p.issued_at).ok
    assert log.claim(req, "delete", iid)
    if stage != "unflagged":
        assert log.dispatching(req)
    assert log.permits.mark_retry(req).ok
    if stage == "released":
        log.release(req)
    restarted = DurableIntentLog(log.path)
    assert resume(w.cloud, w.ledger, restarted) == {}
    assert not restarted.pending() and restarted.permits.get(req).state is PermitState.ISSUED
    assert not w.cloud.calls.get("delete")
    assert execute_delete(intents=restarted, **args).status == "EXECUTED"


def test_failed_settlement_keeps_result_and_recovers_from_done(tmp_path, monkeypatch):
    w, iid = _world()
    log = DurableIntentLog(tmp_path / "intents.json")
    audit = AuditLog(w.clock.now)

    def fail(*args):
        raise OSError("settlement failed")

    monkeypatch.setattr(log.permits, "settle", fail)
    result = execute_delete(cloud=w.cloud, ledger=w.ledger, intents=log, audit=audit, **w.gate(w.approval(iid), iid))
    assert result.status == "EXECUTED" and audit.entries[-1]["code"] == "permit_settle_failed"
    assert log.permits.records()[0].state is PermitState.CONFIRMED
    assert resume(w.cloud, Ledger(), DurableIntentLog(log.path), audit) == {}
    assert log.permits.records()[0].state is PermitState.DONE and w.cloud.calls["delete"] == 1


def test_generation_change_and_partial_overlap_reject_the_whole_request(log):
    """무응답·묶음은 저장소 계약까지만 확인한다. 게이트 이외의 실행 경로를 열지 않는다."""
    from permit_helpers import T0, CallCounter, expiry_permit, gate_permit, rollback_permit, run_gate

    store, counter = log.permits, CallCounter()
    expiry = expiry_permit(generation=3)
    assert store.issue_or_get(expiry).ok and store.bump_generation(expiry.permit_id).ok
    assert run_gate(store, expiry, counter, bound_generation=3) == "generation_changed"
    other = gate_permit(resource_id="busy")
    assert store.issue_or_get(other).ok and store.confirm(other.permit_id, T0).ok
    batch = rollback_permit(resource_ids=("free", "busy"))
    assert store.issue_or_get(batch).ok
    assert run_gate(store, batch, counter) == "resource_busy"
    assert not counter.calls


def test_confirm_compares_the_verified_permit_under_lock(log):
    w, iid = _world()
    p, args = _issued(w, iid, log)
    assert log.permits.verify(p, resource_ids=(iid,), action="delete", now=args["now"]).ok
    changed = replace(p, policy_version="changed")
    assert log.permits.confirm(p.permit_id, args["now"], expected=changed).code == "permit_mismatch"
    assert log.permits.get(p.permit_id).state is PermitState.ISSUED


def test_failed_directory_sync_after_confirm_blocks_until_recovery(tmp_path, monkeypatch):
    import os
    import stat

    w, iid = _world()
    log = DurableIntentLog(tmp_path / "intents.json")
    p, args = _issued(w, iid, log)
    sync = os.fsync

    def fail_directory(fd):
        if stat.S_ISDIR(os.fstat(fd).st_mode):
            raise OSError("directory sync failed")
        sync(fd)

    with monkeypatch.context() as m:
        m.setattr(os, "fsync", fail_directory)
        with pytest.raises(OSError, match="directory sync"):
            execute_permit(intents=log, permit=p, **args)
    restarted = DurableIntentLog(log.path)
    assert restarted.permits.get(p.permit_id).state is PermitState.CONFIRMED
    assert resume(w.cloud, Ledger(), restarted) == {p.permit_id: "NEW_APPROVAL_REQUIRED"}
    assert restarted.permits.get(p.permit_id).state is PermitState.ABORTED_BEFORE_CALL
    assert not w.cloud.calls.get("delete")


def test_failed_retry_mark_keeps_the_dispatched_intent(tmp_path, monkeypatch):
    w, iid = _world()
    log = DurableIntentLog(tmp_path / "intents.json")
    audit = AuditLog(w.clock.now)

    def fail(req):
        raise OSError("disk full")

    def refuse(rid):
        raise AccessDenied("refused")

    monkeypatch.setattr(log.permits, "mark_retry", fail)
    monkeypatch.setattr(w.cloud, "delete", refuse)
    result = execute_delete(cloud=w.cloud, ledger=w.ledger, intents=log, audit=audit, **w.gate(w.approval(iid), iid))
    assert result.decision.code == "access_denied"
    assert [e["code"] for e in audit.entries][-2:] == ["permit_settle_failed", "access_denied"]
    assert log.unresolved_dispatch(iid)
    resume(w.cloud, Ledger(), DurableIntentLog(log.path), audit)
    assert log.permits.records()[0].state is PermitState.UNKNOWN


def test_direct_execution_requires_the_persisted_permit_and_prior_audit(log):
    w, iid = _world()
    p, args = _issued(w, iid, log)
    assert execute_permit(intents=log, permit=None, **args).status == "DENIED"

    class BrokenAudit:
        def append(self, *args, **kwargs):
            raise OSError("audit failed")

    with pytest.raises(OSError, match="audit failed"):
        execute_permit(intents=log, permit=p, audit=BrokenAudit(), **args)
    assert log.permits.get(p.permit_id).state is PermitState.ISSUED
    assert not log.pending() and not w.cloud.calls.get("delete")


def test_stale_confirmation_at_dispatch_is_not_executable(log, monkeypatch):
    w, iid = _world()
    p, args = _issued(w, iid, log)
    issued = log.permits.get(p.permit_id)
    monkeypatch.setattr(log.permits, "get", lambda req: issued)
    assert execute_permit(intents=log, permit=p, **args).status == "DENIED"
    assert not w.cloud.calls.get("delete") and not log.unresolved_dispatch(iid)


def _recover_in_peer(path):
    w, _ = _world()
    resume(w.cloud, Ledger(), DurableIntentLog(path))


def test_resume_during_refusal_keeps_original_approval_retryable(log, monkeypatch):
    """공급자 확정 거부가 기록되기 직전에 복구가 겹쳐도 살아 있는 요청은 건드리지 않는다."""
    w, iid = _world()
    ap = w.approval(iid)
    args = dict(cloud=w.cloud, ledger=w.ledger, intents=log, **w.gate(ap, iid))

    def refuse(_):
        if isinstance(log, DurableIntentLog):
            peer = multiprocessing.get_context("spawn").Process(target=_recover_in_peer, args=(log.path,))
            peer.start()
            peer.join(20)
            if peer.is_alive():
                peer.terminate()
                peer.join()
                pytest.fail("실행 중인 삭제와 복구가 서로 기다린다")
            assert peer.exitcode == 0
        else:
            resume(w.cloud, w.ledger, log)
        raise AccessDenied("refused")

    with monkeypatch.context() as patch:
        patch.setattr(w.cloud, "delete", refuse)
        assert execute_delete(**args).status == "DENIED"
    assert log.permits.get(ap.request_id).state is PermitState.ISSUED
    assert not log.pending() and not w.ledger.spent
    assert execute_delete(**args).status == "EXECUTED"
    assert w.cloud.calls["delete"] == 1


def _hold_until_terminated(path, ready, stop):
    log = DurableIntentLog(path)
    with log.dispatch_lease("running") as acquired:
        assert acquired and log.dispatching("running")
        ready.set()
        stop.wait(30)


def test_live_lease_skips_only_its_request_and_process_death_releases_it(tmp_path):
    w, iid = _world()
    path = tmp_path / "intents.json"
    log = DurableIntentLog(path)
    assert log.claim("running", "delete", iid)
    assert log.claim("other", "delete", iid)
    ctx = multiprocessing.get_context("spawn")
    ready, stop = ctx.Event(), ctx.Event()
    peer = ctx.Process(target=_hold_until_terminated, args=(path, ready, stop))
    peer.start()
    try:
        assert ready.wait(20)
        assert resume(w.cloud, Ledger(), log) == {"other": "NEW_APPROVAL_REQUIRED"}
    finally:
        peer.terminate()
        peer.join(20)
    assert not peer.is_alive()
    assert resume(w.cloud, Ledger(), log) == {"running": "UNKNOWN_CALL_OUTCOME"}
    assert not w.cloud.calls.get("delete")
