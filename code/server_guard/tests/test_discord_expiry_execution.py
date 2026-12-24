"""Exercise the real gate and executor with local ledgers and a fake provider."""
from functools import partial
import os
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import timedelta
from threading import Barrier

import pytest

from server_guard.audit import FileAuditLog
from server_guard.discord_expiry_execution import (
    execute_expiry_deletion, recover_expiry_reservation, resolve_expiry_unknown_dispatch,
)
from server_guard.discord_notifications import DeliveryState, ExpiryNotice
from server_guard.discord_responses import LinkedAccount, ResponseStore
from server_guard.executor import (
    DurableIntentLog, EvidenceNotVerified, IntentLog, resolve_unknown_dispatch, resume,
)
from server_guard.port import AccessDenied, CloudTimeout, CloudUnavailable, NotPermitted, ResourceInUse

from test_discord_d120_policy import APPROVER_CHANNEL, reminder_delivery
from test_discord_integration_local import A, Clock, Discord
_PlainResponseStore = ResponseStore  # 전환 전 기본값(버튼 없음) 시험용
ResponseStore = partial(ResponseStore, buttons_enabled=True)  # 전환 뒤(HTTP 수신) 버튼 동작을 시험한다


@pytest.fixture
def flow(world, tmp_path):
    resource, volume = world.instance_with_volume()
    world.backup(volume)
    now = world.clock.now()
    expired_at = now - timedelta(hours=72)
    clock = Clock(expired_at)
    database = tmp_path / "responses.db"
    intents_path = tmp_path / "intents.json"
    execution_audit_path = tmp_path / "execution-audit.jsonl"

    def open_store():
        return ResponseStore(
            database, account_of=lambda user: LinkedAccount("approver", 1) if user == A else None,
            is_approver=lambda account: account == "approver", now=clock,
        )

    store = open_store()
    store.add_resource(resource, "creator", 1, expired_at)
    notice = ExpiryNotice("due", resource, "expiry_due", expired_at.date(), 1, "Expiry", "https://example.invalid/")
    assert reminder_delivery(clock, database, Discord()).deliver(notice, APPROVER_CHANNEL).state == DeliveryState.DELIVERED
    clock.value = now
    approval = world.approval(resource)

    def run(*, response_store=store, intents=None, delete_approval=approval, ledger=None, audit=None):
        gate = world.gate(delete_approval, resource)
        for name in ("approval", "resource_id", "action", "now"):
            del gate[name]
        return execute_expiry_deletion(
            store=response_store, resource_id=resource, assignment=1, generation=0,
            approver_channel=APPROVER_CHANNEL, approval=delete_approval,
            cloud=world.cloud, ledger=world.ledger if ledger is None else ledger,
            intents=DurableIntentLog(intents_path) if intents is None else intents,
            audit=FileAuditLog(execution_audit_path, world.clock.now) if audit is None else audit, **gate,
        )

    return run, store, open_store, clock, resource, intents_path


@pytest.mark.parametrize("blocked_by", ["deadline", "delivery", "approval", "backup"])
def test_expiry_execution_blocks_provider_calls(world, flow, blocked_by):
    run, store, _, clock, resource, _ = flow
    if blocked_by == "deadline":
        clock.value -= timedelta(seconds=1)
        result = run()
    elif blocked_by == "delivery":
        with store._connect() as db:
            db.execute("UPDATE notification_delivery SET state='failed'")
        result = run()
    elif blocked_by == "approval":
        result = run(delete_approval=None)
    else:
        world.max_backup_age = timedelta(0)
        result = run()
    assert result.status in ("DENIED", "HELD")
    assert result.decision.code == {
        "deadline": "expiry_not_ready", "delivery": "expiry_not_ready",
        "approval": "no_approval", "backup": "backup_stale",
    }[blocked_by]
    assert world.cloud.calls.get("delete", 0) == 0
    assert world.fake.get(resource).id == resource


@pytest.mark.parametrize("change", ["response", "assignment"])
def test_late_change_before_dispatch_blocks_delete(world, flow, monkeypatch, change):
    run, store, _, clock, resource, intents_path = flow
    intents = DurableIntentLog(intents_path)
    original_claim = intents.claim
    button = store.issue_button(resource, "approver", 1, "keep", expires=clock() + timedelta(minutes=1))

    def claim(*args):
        assert original_claim(*args)
        if change == "response":
            assert store.press(button, A, clock.interaction()).status == "applied"
        else:
            assert store.change_owner(resource, "new-creator", 1)
        return True

    monkeypatch.setattr(intents, "claim", claim)
    result = run(intents=intents)
    assert result.status == "HELD" and result.decision.code == "expiry_changed"
    assert world.cloud.calls.get("delete", 0) == 0
    assert not DurableIntentLog(intents_path).unresolved_dispatch(resource)


@pytest.mark.parametrize("interrupted", [False, True], ids=["completed", "interrupted-after-delete"])
def test_expiry_execution_does_not_repeat_after_restart(world, flow, monkeypatch, interrupted):
    run, _, open_store, _, resource, intents_path = flow
    if interrupted:
        original_delete = world.cloud.delete

        def delete_and_interrupt(resource_id):
            original_delete(resource_id)
            raise RuntimeError("worker interrupted after provider accepted deletion")

        with monkeypatch.context() as context:
            context.setattr(world.cloud, "delete", delete_and_interrupt)
            with pytest.raises(RuntimeError, match="worker interrupted"):
                run()
        assert DurableIntentLog(intents_path).unresolved_dispatch(resource)
    else:
        assert run().status == "EXECUTED"

    assert world.cloud.calls["delete"] == 1
    fresh_approval = world.approval(resource, request_id="new-approval")
    result = run(response_store=open_store(), delete_approval=fresh_approval, ledger=type(world.ledger)())
    assert result.status == "HELD" and result.decision.code == "expiry_not_ready"
    assert world.cloud.calls["delete"] == 1


def test_expiry_execution_requires_durable_intents(world, flow):
    run, *_ = flow
    with pytest.raises(ValueError, match="durable intent log"):
        run(intents=IntentLog())
    assert world.cloud.calls.get("delete", 0) == 0


def interrupt_before_provider(world, flow, *, flagged=False):
    """Exit the worker without letting the executor unwind its intent."""
    run, _, _, _, resource, intents_path = flow
    child = os.fork()
    if child == 0:
        intents = DurableIntentLog(intents_path)
        mark = intents.dispatching

        def stop(request_id, at):
            if flagged and not mark(request_id, at):
                os._exit(32)
            os._exit(31)

        intents.dispatching = stop
        world.cloud.delete = lambda *_: os._exit(33)
        try:
            run(intents=intents)
        finally:
            os._exit(34)

    _, status = os.waitpid(child, 0)
    assert os.waitstatus_to_exitcode(status) == 31
    entry, = DurableIntentLog(intents_path).pending()
    assert entry["resource_id"] == resource
    assert bool(entry.get("dispatching")) == flagged
    return entry["request_id"]


@pytest.mark.parametrize("change", ["none", "response", "assignment"])
def test_recover_unflagged_expiry_then_recheck(world, flow, change):
    run, _, open_store, clock, resource, path = flow
    request_id = interrupt_before_provider(world, flow)
    reopened = open_store()
    intents = DurableIntentLog(path)
    assert recover_expiry_reservation(store=reopened, resource_id=resource, intents=intents)
    assert intents.entry(request_id)["phase"] == "closed"
    assert reopened.automatic_deletion_reservation(resource) is None
    if change == "response":
        button = reopened.issue_button(resource, "approver", 1, "keep", expires=clock() + timedelta(minutes=1))
        assert reopened.press(button, A, clock.interaction()).status == "applied"
    elif change == "assignment":
        assert reopened.change_owner(resource, "new-creator", 1)
    result = run(response_store=reopened, delete_approval=world.approval(resource, request_id="retry"))
    assert result.status == ("EXECUTED" if change == "none" else "HELD")
    assert world.cloud.calls.get("delete", 0) == int(change == "none")


def test_recovery_holds_flagged_expiry_even_if_provider_was_not_called(world, flow):
    run, _, open_store, _, resource, path = flow
    request_id = interrupt_before_provider(world, flow, flagged=True)
    reopened = open_store()
    intents = DurableIntentLog(path)
    assert not recover_expiry_reservation(store=reopened, resource_id=resource, intents=intents)
    assert intents.unresolved_dispatch(resource) == [request_id]
    result = run(response_store=reopened, delete_approval=world.approval(resource, request_id="retry"))
    assert result.status == "HELD"
    assert world.cloud.calls.get("delete", 0) == 0


def test_concurrent_expiry_recovery_and_retry_execute_once(world, flow):
    run, _, open_store, _, resource, path = flow
    interrupt_before_provider(world, flow)
    start = Barrier(2)
    approvals = [world.approval(resource, request_id=f"retry-{i}") for i in range(2)]

    def recover_and_retry(approval):
        store = open_store()
        intents = DurableIntentLog(path)
        start.wait(timeout=5)
        recovered = recover_expiry_reservation(store=store, resource_id=resource, intents=intents)
        result = run(response_store=store, intents=intents, delete_approval=approval, ledger=type(world.ledger)())
        return recovered, result.status

    with ThreadPoolExecutor(2) as workers:
        results = list(workers.map(recover_and_retry, approvals))
    assert sum(recovered for recovered, _ in results) == 1
    assert sorted(status for _, status in results) == ["EXECUTED", "HELD"]
    assert world.cloud.calls["delete"] == 1


@pytest.fixture
def unknown_flow(world, flow, monkeypatch, tmp_path):
    run, _, open_store, clock, resource, path = flow
    original_delete = world.cloud.delete
    provider_id = None
    sent_at = world.clock.now()

    def refuse_with_request_id(resource_id):
        nonlocal provider_id
        world.fake.protect(resource_id, termination_protection=True)
        try:
            original_delete(resource_id)
        except NotPermitted:
            record, = world.fake.delete_calls(resource_id, "instance", sent_at)
            provider_id = record.request_id
            assert provider_id
            error = CloudUnavailable("fake provider returned a final refusal")
            error.request_id = provider_id
            raise error
        finally:
            world.fake.protect(resource_id, termination_protection=False)
        pytest.fail("fake provider did not refuse deletion")

    with monkeypatch.context() as context:
        context.setattr(world.cloud, "delete", refuse_with_request_id)
        assert run().status == "UNKNOWN"
    clock.value += timedelta(minutes=30)
    world.clock.advance(timedelta(minutes=30))
    audit_path = tmp_path / "audit.jsonl"
    request_id = world.approval(resource).request_id
    assert DurableIntentLog(path).entry(request_id)["provider_request_id"] == provider_id

    def resolve(*, operator="reviewer", cloud=None):
        return resolve_expiry_unknown_dispatch(
            store=open_store(), resource_id=resource, request_id=request_id, intents=DurableIntentLog(path),
            cloud=world.cloud if cloud is None else cloud, audit=FileAuditLog(audit_path, world.clock.now),
            operator=operator, authorized_operators=frozenset({"reviewer"}), evidence_ref=provider_id,
            min_wait=timedelta(minutes=30),
        )

    return resolve, request_id, audit_path


def test_unknown_expiry_with_deleted_target_is_completed_without_another_call(world, flow, tmp_path):
    run, _, open_store, _, resource, path = flow
    world.cloud.inject("delete", "drop_response")
    # The executor may detect an already-removed target immediately. Force only its
    # post-timeout read to fail, so the recovery sees the target disappear.
    def unavailable(_):
        raise CloudUnavailable("read lost")

    with pytest.MonkeyPatch.context() as patch:
        delete = world.cloud.delete

        def delete_then_hide_result(resource_id):
            try:
                delete(resource_id)
            except CloudTimeout:
                patch.setattr(world.cloud, "get", unavailable)
                raise

        patch.setattr(world.cloud, "delete", delete_then_hide_result)
        assert run().status == "UNKNOWN"
    intents = DurableIntentLog(path)
    audit = FileAuditLog(tmp_path / "completion.jsonl", world.clock.now)
    request_id = world.approval(resource).request_id
    assert resume(world.cloud, type(world.ledger)(), intents, audit) == {request_id: "RECOVERED_EXECUTED"}
    assert intents.entry(request_id)["phase"] == "done"
    assert resume(world.cloud, type(world.ledger)(), intents, audit) == {}
    assert run(response_store=open_store(), delete_approval=world.approval(resource, request_id="retry")).status == "HELD"
    assert world.cloud.calls["delete"] == 1


def test_verified_release_requires_fresh_approval_and_gate(world, flow, unknown_flow):
    run, _, open_store, _, resource, path = flow
    resolve, request_id, audit_path = unknown_flow
    before = world.cloud.calls["delete"]
    assert resolve()
    assert world.cloud.calls["delete"] == before
    assert DurableIntentLog(path).entry(request_id)["phase"] == "closed"
    events = [e for e in FileAuditLog(audit_path, world.clock.now).entries if e["event"] == "dispatch_resolved"]
    assert len(events) == 1 and events[0]["details"]["resolved_by"] == "reviewer"
    assert run(response_store=open_store(), delete_approval=None).decision.code == "no_approval"
    assert run(response_store=open_store()).decision.code == "approval_reused"
    fresh = world.approval(resource, request_id="fresh-approval")
    max_age = world.max_backup_age
    world.max_backup_age = timedelta(0)
    assert run(response_store=open_store(), delete_approval=fresh).decision.code == "backup_stale"
    world.max_backup_age = max_age
    assert world.cloud.calls["delete"] == before
    assert run(response_store=open_store(), delete_approval=fresh).status == "EXECUTED"
    assert world.cloud.calls["delete"] == before + 1


@pytest.mark.parametrize("evidence", ["missing", "mismatched"])
def test_unverified_expiry_release_keeps_both_holds(world, flow, unknown_flow, monkeypatch, evidence):
    _, _, open_store, _, resource, path = flow
    resolve, request_id, audit_path = unknown_flow
    before = world.cloud.calls["delete"]
    records = world.fake.delete_calls(resource, "instance", world.clock.now() - timedelta(hours=1))
    monkeypatch.setattr(world.cloud, "delete_calls", lambda *_: (
        [] if evidence == "missing" else [replace(records[0], request_id="different-request")]
    ))
    with pytest.raises(EvidenceNotVerified):
        resolve()
    assert DurableIntentLog(path).unresolved_dispatch(resource) == [request_id]
    assert open_store().automatic_deletion_reservation(resource) is not None
    assert FileAuditLog(audit_path, world.clock.now).entries == []
    assert world.cloud.calls["delete"] == before


def test_unapproved_operator_cannot_release_expiry(world, flow, unknown_flow):
    _, _, open_store, _, resource, path = flow
    resolve, request_id, audit_path = unknown_flow
    before = world.cloud.calls["delete"]
    with pytest.raises(PermissionError):
        resolve(operator="other-user")
    assert DurableIntentLog(path).unresolved_dispatch(resource) == [request_id]
    assert open_store().automatic_deletion_reservation(resource) is not None
    assert FileAuditLog(audit_path, world.clock.now).entries == []
    assert world.cloud.calls["delete"] == before


def test_concurrent_verified_release_writes_once_without_delete(world, flow, unknown_flow):
    _, _, open_store, _, resource, _ = flow
    resolve, _, audit_path = unknown_flow
    start = Barrier(2)
    before = world.cloud.calls["delete"]

    def attempt():
        start.wait(timeout=5)
        return resolve()

    with ThreadPoolExecutor(2) as workers:
        first = workers.submit(attempt)
        second = workers.submit(attempt)
        assert sorted([first.result(timeout=10), second.result(timeout=10)]) == [False, True]
    assert not resolve()
    assert open_store().automatic_deletion_reservation(resource) is None
    assert [e["event"] for e in FileAuditLog(audit_path, world.clock.now).entries] == ["dispatch_resolved"]
    assert world.cloud.calls["delete"] == before


def test_verified_release_resumes_after_intent_closed_before_sqlite(world, flow, unknown_flow, monkeypatch):
    _, _, open_store, _, resource, path = flow
    resolve, request_id, audit_path = unknown_flow
    before = world.cloud.calls["delete"]

    def interrupt(*args):
        raise RuntimeError("interrupted before reopening SQLite")

    with monkeypatch.context() as context:
        context.setattr(_PlainResponseStore, "release_automatic_deletion", interrupt)
        with pytest.raises(RuntimeError, match="interrupted before reopening"):
            resolve()

    assert DurableIntentLog(path).entry(request_id)["phase"] == "closed"
    assert open_store().automatic_deletion_reservation(resource) is not None
    assert resolve()
    assert open_store().automatic_deletion_reservation(resource) is None
    assert [e["event"] for e in FileAuditLog(audit_path, world.clock.now).entries] == ["dispatch_resolved"]
    assert world.cloud.calls["delete"] == before


@pytest.mark.parametrize("error, code", [
    (AccessDenied, "access_denied"), (NotPermitted, "not_permitted"), (ResourceInUse, "resource_in_use"),
])
def test_definite_provider_refusal_reopens_the_reservation_for_a_retry(world, flow, monkeypatch, error, code):
    """공급자가 삭제를 확정적으로 거부하면 의도와 함께 만료 예약도 풀려, 같은 승인으로 다시 시도할 수 있다."""
    run, store, _, _, resource, path = flow

    def refuse(_resource_id):
        raise error("provider refused")

    with monkeypatch.context() as context:
        context.setattr(world.cloud, "delete", refuse)
        refused = run()
    assert refused.status == "DENIED" and refused.decision.code == code
    assert store.automatic_deletion_reservation(resource) is None
    assert not DurableIntentLog(path).unresolved_dispatch(resource)
    retried = run()
    assert retried.status == "EXECUTED"
    assert world.cloud.calls["delete"] == 1


def test_dispatch_mark_save_failure_reopens_the_reservation(world, flow):
    """호출 직전 표시를 저장하지 못하면 클라우드를 부르지 않고, 예약도 풀려 다시 시도할 수 있다."""
    run, store, _, _, resource, path = flow
    intents = DurableIntentLog(path)

    def cannot_save(*_args, **_kwargs):
        raise OSError("disk full")

    intents.dispatching = cannot_save
    with pytest.raises(OSError, match="disk full"):
        run(intents=intents)
    assert world.cloud.calls.get("delete", 0) == 0
    assert store.automatic_deletion_reservation(resource) is None
    assert run().status == "EXECUTED"
    assert world.cloud.calls["delete"] == 1


def test_no_approval_is_refused_not_deleted_automatically(world, flow):
    """이 진입점은 무응답 자동 삭제(FR-36)가 아니다 — 사람 승인이 없으면 `no_approval`로 거부한다."""
    run, store, _, _, resource, _ = flow
    result = run(delete_approval=None)
    assert result.status == "DENIED" and result.decision.code == "no_approval"
    assert world.cloud.calls.get("delete", 0) == 0
    assert store.automatic_deletion_reservation(resource) is None


def test_audit_log_write_failure_means_no_cloud_call_and_no_reservation(world, flow):
    """감사 기록을 쓰지 못하면 `cloud.delete`는 0회이고 만료 예약도 잡히지 않아, 기록이 돌아오면 다시 시도할 수 있다."""
    run, store, _, _, resource, path = flow

    class BrokenAudit(FileAuditLog):
        def append(self, *args, **kwargs):
            raise OSError("audit disk full")

    with pytest.raises(OSError, match="audit disk full"):
        run(audit=BrokenAudit(path.parent / "broken-audit.jsonl", world.clock.now))
    assert world.cloud.calls.get("delete", 0) == 0
    assert store.automatic_deletion_reservation(resource) is None
    assert not DurableIntentLog(path).unresolved_dispatch(resource)
    assert run().status == "EXECUTED"
    assert world.cloud.calls["delete"] == 1


def test_expiry_deletion_requires_a_durable_audit_log(world, flow):
    """`audit`는 필수다 — 메모리 기록이나 없음은 거부하고 클라우드를 부르지 않는다."""
    run, store, _, _, resource, _ = flow
    with pytest.raises(ValueError, match="durable audit log"):
        run(audit=object())
    assert world.cloud.calls.get("delete", 0) == 0
    assert store.automatic_deletion_reservation(resource) is None


def test_death_between_reservation_and_intent_release_stays_on_the_safe_side(world, flow, monkeypatch):
    """확정 거부 뒤 예약은 풀렸는데 의도를 풀기 전에 죽으면, 의도가 「호출 표시 있음」으로 남아 새 승인을 막는다(확정 거부 분기가 요청 ID를 남겼으면 사람이 `resolve_unknown_dispatch`의 `provider_call_failed`로 닫고, 요청 ID가 없거나 저장에 실패하면 막힌 채 남는다 — 호출자 없는 모의 경로의 알려진 한계)."""
    run, store, _, _, resource, path = flow

    def refuse(_resource_id):
        raise AccessDenied("provider refused")

    def die_before_releasing_the_intent(self, request_id):
        raise OSError("process died")

    with monkeypatch.context() as context:
        context.setattr(world.cloud, "delete", refuse)
        context.setattr(DurableIntentLog, "release", die_before_releasing_the_intent)
        with pytest.raises(OSError, match="process died"):
            run()
    assert store.automatic_deletion_reservation(resource) is None          # 예약은 먼저 풀렸다
    assert DurableIntentLog(path).unresolved_dispatch(resource)             # 의도는 안전 쪽으로 남았다
    again = run(delete_approval=world.approval(resource, request_id="after-the-crash"))
    assert again.status == "DENIED" and again.decision.code == "call_outcome_unknown"
    assert world.cloud.calls.get("delete", 0) == 0


def test_refusal_keeps_the_provider_request_id_so_a_person_can_close_a_death_between_the_two_releases(
    world, flow, monkeypatch, tmp_path,
):
    """#414 뒤: 확정 거부 직후 예약만 풀고 의도를 풀기 전에 죽어도, 감싸개를 거쳐 공급자 요청 ID가 의도에 남는다.

    그래서 사람이 `resolve_unknown_dispatch`를 `provider_call_failed`로 써서 남은 의도를 닫을 수 있고,
    닫은 뒤에는 새 승인이 통과한다. 닫기 전에는 새 승인이 계속 막힌다(안전한 쪽).
    """
    run, store, open_store, clock, resource, path = flow
    request_id = world.approval(resource).request_id
    sent_at = world.clock.now()

    def die_before_releasing_the_intent(self, request_id):
        raise OSError("process died")

    original_delete = world.cloud.delete

    def refused_by_the_service(resource_id):
        # 호출이 닿은 순간에만 보호를 켜 서비스가 실제로 거부하게 한다(게이트는 보호 상태를 미리 보고 막는다).
        # 가짜 공급자가 실패 호출 기록과 요청 ID를 남기고 그 ID를 예외에 싣는다.
        world.fake.protect(resource_id, termination_protection=True)
        try:
            original_delete(resource_id)
        finally:
            world.fake.protect(resource_id, termination_protection=False)

    with monkeypatch.context() as context:
        context.setattr(world.cloud, "delete", refused_by_the_service)
        context.setattr(DurableIntentLog, "release", die_before_releasing_the_intent)
        with pytest.raises(OSError, match="process died"):
            run()
    record, = world.fake.delete_calls(resource, "instance", sent_at)
    provider_id = record.request_id
    assert provider_id

    assert store.automatic_deletion_reservation(resource) is None            # 예약은 먼저 풀렸다
    assert DurableIntentLog(path).entry(request_id)["provider_request_id"] == provider_id   # 요청 ID가 감싸개를 거쳐 남았다
    assert DurableIntentLog(path).unresolved_dispatch(resource)              # 의도는 안전 쪽으로 남았다
    blocked = run(delete_approval=world.approval(resource, request_id="after-the-crash"))
    assert blocked.status == "DENIED" and blocked.decision.code == "call_outcome_unknown"

    clock.value += timedelta(minutes=30)
    world.clock.advance(timedelta(minutes=30))
    before = world.cloud.calls.get("delete", 0)
    audit_path = tmp_path / "resolve-audit.jsonl"
    resolve_unknown_dispatch(
        DurableIntentLog(path), request_id, cloud=world.cloud, audit=FileAuditLog(audit_path, world.clock.now),
        resolved_by="reviewer", evidence_kind="provider_call_failed", evidence_ref=provider_id,
        now=world.clock.now(), min_wait=timedelta(minutes=30),
    )
    assert world.cloud.calls.get("delete", 0) == before                      # 닫기는 클라우드를 부르지 않는다
    assert DurableIntentLog(path).entry(request_id)["phase"] == "closed"
    assert not DurableIntentLog(path).unresolved_dispatch(resource)
    resolved = [e for e in FileAuditLog(audit_path, world.clock.now).entries if e["event"] == "dispatch_resolved"]
    assert len(resolved) == 1 and resolved[0]["details"]["evidence_kind"] == "provider_call_failed"

    fresh = world.approval(resource, request_id="after-the-resolution")
    assert run(response_store=open_store(), delete_approval=fresh).status == "EXECUTED"
    assert world.cloud.calls.get("delete", 0) == before + 1
