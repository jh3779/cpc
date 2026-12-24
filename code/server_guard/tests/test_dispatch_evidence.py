from datetime import timedelta
from dataclasses import replace

import pytest
from server_guard import executor
from server_guard.audit import AuditLog


@pytest.mark.parametrize("fault", ["expiry", "unreadable", "snapshot", "targets", "ok"])
def test_claimed_plan_is_checked_again_before_dispatch(world, tmp_path, monkeypatch, fault):
    rid, volume = world.instance_with_volume()
    world.backup(volume)
    approval = world.approval(rid)
    intents = executor.DurableIntentLog(tmp_path / "intents")
    audit = AuditLog(world.clock.now)
    plan_delete = executor.plan_delete

    def plan(*args):
        result = plan_delete(*args)
        if intents.entry(approval.request_id):
            if fault == "expiry":
                world.clock.advance(timedelta(hours=1))
            if fault == "unreadable":
                return None
            if fault == "snapshot":
                return replace(result, backups={volume: "other"})
            if fault == "targets":
                return replace(result, destroyed=("other",))
        return result

    monkeypatch.setattr(executor, "plan_delete", plan)
    result = executor.execute_delete(cloud=world.cloud, ledger=world.ledger, intents=intents, audit=audit,
                                     dispatch_now=world.clock.now, **world.gate(approval, rid))
    assert world.cloud.calls.get("delete", 0) == int(fault == "ok")
    assert not audit.verify()
    if fault == "ok":
        assert result.status == "EXECUTED"
    else:
        assert result.decision.code == ("approval_expired" if fault == "expiry" else "delete_plan_changed")
        assert not intents.pending() and not world.ledger.spent


@pytest.mark.parametrize("change", ["expired", "rollback", "ok"])
def test_clock_after_dispatch_mark_is_authoritative(world, tmp_path, monkeypatch, change):
    rid, volume = world.instance_with_volume()
    world.backup(volume)
    approval = world.approval(rid)
    intents = executor.DurableIntentLog(tmp_path / "intents")
    audit = AuditLog(world.clock.now)
    mark = intents.dispatching
    marked = []

    def delayed(*args):
        saved = mark(*args)
        marked.append(saved)
        return saved

    def now():
        if marked and change == "expired":
            return approval.expires_at
        if marked and change == "rollback":
            return world.clock.now() - timedelta(seconds=1)
        return world.clock.now()

    monkeypatch.setattr(intents, "dispatching", delayed)
    result = executor.execute_delete(cloud=world.cloud, ledger=world.ledger, intents=intents, audit=audit,
                                     dispatch_now=now, **world.gate(approval, rid))
    assert marked == [True]
    assert world.cloud.calls.get("delete", 0) == int(change == "ok")
    assert not audit.verify()
    if change != "ok":
        assert result.decision.code == "approval_expired"
        assert not intents.pending() and not world.ledger.spent
