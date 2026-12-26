"""공용 DB 선점이 끝난 뒤에도 실행 전제와 승인 시각이 맞아야 한다. 공급자는 모의다."""
from dataclasses import replace
from datetime import timedelta

import pytest

from server_guard import executor, shared_claims as sc
from server_guard.audit import AuditLog
from server_guard.port import ClaimingDeletePort, CloudTimeout
from test_shared_claims import env


@pytest.mark.parametrize("change", ["ok", "expiry", "rollback", "keep", "scope", "backup", "plan", "clock_missing",
                                    "freeze", "head", "check_timeout",
                                    "freeze_in_recheck", "head_in_recheck", "expiry_in_last_check"])
def test_shared_claim_wait_needs_a_fresh_decision(world, env, tmp_path, monkeypatch, change):
    rid, volume = world.instance_with_volume()
    snapshot = world.backup(volume)
    approval = world.approval(rid)
    audit = AuditLog(world.clock.now)
    intents = executor.DurableIntentLog(tmp_path / "intents")
    claims = sc.open_checked(env)
    cloud = sc.ClaimingCloud(world.cloud, claims, "engine/p1")
    acquire, plan, current = claims.acquire, executor.plan_delete, claims.ensure_current
    tickets, checks, moved = [], [], []

    def cut_over():
        if change == "freeze_in_recheck":
            assert sc.open_checked(env).freeze_for_cutover(1, 0)
        else:
            with open(env[sc.ENV_HEAD], "w") as stream:
                stream.write('{"generation":2,"tail":0}')

    def plan_while_waiting(*a):
        # 선점을 받은 뒤 대상·백업을 다시 읽는 동안 운영자가 동결하거나 원장 머리가 바뀐다.
        if tickets and not moved:
            moved.append(cut_over())
        return plan(*a)

    def checked(*a):
        current(*a)
        checks.append(a)
        if change == "expiry_in_last_check" and len(checks) == 2:      # 마지막 점유 대조(DB 대기)가 끝나는 사이에 승인이 만료된다
            world.clock.advance(timedelta(hours=1))

    if change in ("freeze_in_recheck", "head_in_recheck"):
        monkeypatch.setattr(executor, "plan_delete", plan_while_waiting)
    monkeypatch.setattr(claims, "ensure_current", checked)

    def delayed(key):
        tickets.append(acquire(key))
        if change == "freeze":
            assert sc.open_checked(env).freeze_for_cutover(1, 0)
        elif change == "head":
            with open(env[sc.ENV_HEAD], "w") as stream:
                stream.write('{"generation":2,"tail":0}')
        elif change == "expiry":
            world.clock.advance(timedelta(hours=1))
        elif change == "keep":
            world.fake._resources[rid].tags["keep"] = "true"
        elif change == "scope":
            world.fake._resources[rid].tags.pop("env")
        elif change == "backup":
            world.fake._resources.pop(snapshot)
        elif change == "plan":
            monkeypatch.setattr(executor, "plan_delete", lambda *a: replace(plan(*a), backups={volume: "changed"}))
        return tickets[-1]

    def clock():
        if change == "check_timeout" and tickets:
            raise CloudTimeout("read")
        now = world.clock.now()
        return now - timedelta(seconds=1) if tickets and change == "rollback" else now

    monkeypatch.setattr(claims, "acquire", delayed)
    result = executor.execute_delete(cloud=cloud, ledger=world.ledger, intents=intents, audit=audit,
                                     dispatch_now=None if change == "clock_missing" else clock,
                                     **world.gate(approval, rid))
    state = sc.open_checked(env).status()
    assert world.cloud.calls.get("delete", 0) == int(change == "ok")
    assert not intents.pending() and not state["inflight"] and not audit.verify()
    assert len(tickets) == 1
    if change == "ok":
        assert result.status == "EXECUTED" and state["claims"] == 1
        assert approval.request_id in world.ledger.spent
    else:
        assert result.status in {"HELD", "DENIED"} and state["claims"] == 0
        assert intents.permits.get(approval.request_id).state is executor.PermitState.ISSUED
        assert not world.ledger.spent
        if change in ("freeze", "head", "freeze_in_recheck", "head_in_recheck"):
            assert (result.status, result.decision.code) == ("DENIED", "not_permitted")
        assert audit.entries[-1]["code"] == result.decision.code
        assert not any(e["event"] == "executed" for e in audit.entries)
        if change in ("expiry", "rollback", "expiry_in_last_check"):
            assert result.decision.code == "approval_expired"
        if change == "plan":
            assert result.decision.code == "delete_plan_changed"
        if change == "clock_missing":
            assert result.decision.code == "dispatch_clock_missing"
        if change == "check_timeout":
            assert result.decision.code == "collection_failed"


@pytest.mark.parametrize("nth", [1, 2, 3])
def test_no_delete_follows_a_freeze_during_a_permit_read(world, env, tmp_path, monkeypatch, nth):
    """선점 뒤 확정 표(허가 파일)를 읽는 어느 시점에 동결돼도 그 뒤에 삭제가 나가지 않는다."""
    rid, volume = world.instance_with_volume()
    world.backup(volume)
    approval = world.approval(rid)
    audit = AuditLog(world.clock.now)
    intents = executor.DurableIntentLog(tmp_path / "intents")
    claims = sc.open_checked(env)
    cloud = sc.ClaimingCloud(world.cloud, claims, "engine/p1")
    acquire, read = claims.acquire, intents.permits.get
    tickets, reads, frozen = [], [], []

    def delayed(key):
        tickets.append(acquire(key))
        return tickets[-1]

    def waiting(req):
        # 다른 요청이 허가 파일을 쓰는 동안 기다린 것처럼, 읽기가 끝나기 전에 운영자가 동결을 마친다.
        if tickets:
            reads.append(req)
            if len(reads) == nth:
                frozen.append(sc.open_checked(env).freeze_for_cutover(1, 0))
        return read(req)

    monkeypatch.setattr(claims, "acquire", delayed)
    monkeypatch.setattr(intents.permits, "get", waiting)
    result = executor.execute_delete(cloud=cloud, ledger=world.ledger, intents=intents, audit=audit,
                                     dispatch_now=world.clock.now, **world.gate(approval, rid))
    assert reads and (frozen or nth > 1)                               # 선점 뒤 확정 표를 적어도 한 번은 읽는다
    if frozen:
        assert frozen == [True] and not world.cloud.calls.get("delete", 0)
        assert (result.status, result.decision.code) == ("DENIED", "not_permitted")
        assert not sc.open_checked(env).status()["inflight"]
    else:                                                              # 그 차례의 읽기가 없으면 동결도 없었다
        assert result.status == "EXECUTED" and world.cloud.calls.get("delete", 0) == 1


def test_only_the_clock_is_read_between_the_last_claim_check_and_the_delete(world, env, tmp_path, monkeypatch):
    """마지막 점유·동결 대조 뒤에 다시 기다릴 수 있는 읽기(허가 파일·클라우드·공용 DB)가 없어야 그 대조가 유효하다."""
    rid, volume = world.instance_with_volume()
    world.backup(volume)
    approval = world.approval(rid)
    audit = AuditLog(world.clock.now)
    intents = executor.DurableIntentLog(tmp_path / "intents")
    claims = sc.open_checked(env)
    cloud = sc.ClaimingCloud(world.cloud, claims, "engine/p1")
    current, read, delete = claims.ensure_current, intents.permits.get, world.cloud.delete
    log = []

    def checked(*a):
        current(*a)
        log.append(("claim", dict(world.cloud.calls)))

    def permit(req):
        log.append(("permit", None))
        return read(req)

    def now():
        log.append(("clock", None))
        return world.clock.now()

    def deleting(*a, **k):
        log.append(("delete", dict(world.cloud.calls)))
        return delete(*a, **k)

    monkeypatch.setattr(claims, "ensure_current", checked)
    monkeypatch.setattr(intents.permits, "get", permit)
    monkeypatch.setattr(world.cloud, "delete", deleting)
    result = executor.execute_delete(cloud=cloud, ledger=world.ledger, intents=intents, audit=audit,
                                     dispatch_now=now, **world.gate(approval, rid))
    assert result.status == "EXECUTED"
    kinds = [k for k, _ in log]
    last = len(kinds) - 1 - kinds[::-1].index("claim")
    end = kinds.index("delete")
    assert last < end and set(kinds[last + 1:end]) == {"clock"}        # 시계는 읽되(만료 확인), 다른 읽기는 없다
    assert log[last][1] == log[end][1]                                 # 그 사이 클라우드 호출 0회


def test_the_last_check_alone_does_not_allow_a_delete(world, tmp_path):
    """마지막 확인(시계만 읽음)은 바로 앞의 재확인이 통과했을 때만 뜻이 있다. 그 재확인 없이 불리면 보류한다."""
    class OnlyLast(ClaimingDeletePort):
        def __init__(self, inner):
            self._inner = inner

        def __getattr__(self, name):
            return getattr(self._inner, name)

        def delete(self, resource_id, *args, recheck=None, **kwargs):
            recheck(final=True)
            self._inner.delete(resource_id, *args, **kwargs)

    rid, volume = world.instance_with_volume()
    world.backup(volume)
    approval = world.approval(rid)
    audit = AuditLog(world.clock.now)
    intents = executor.DurableIntentLog(tmp_path / "intents")
    result = executor.execute_delete(cloud=OnlyLast(world.cloud), ledger=world.ledger, intents=intents, audit=audit,
                                     dispatch_now=world.clock.now, **world.gate(approval, rid))
    assert (result.status, result.decision.code) == ("HELD", "collection_failed")
    assert not world.cloud.calls.get("delete", 0) and not world.ledger.spent and not audit.verify()


@pytest.mark.parametrize("fault, status, code", [
    ("missing", "DENIED", "approval_reused"),
    ("read_error", "HELD", "collection_failed"),
])
def test_unverified_permit_is_not_reverted_after_a_wait(world, env, tmp_path, monkeypatch, fault, status, code):
    rid, volume = world.instance_with_volume()
    world.backup(volume)
    approval = world.approval(rid)
    audit = AuditLog(world.clock.now)
    intents = executor.DurableIntentLog(tmp_path / "intents")
    claims = sc.open_checked(env)
    cloud = sc.ClaimingCloud(world.cloud, claims, "engine/p1")
    acquire, read = claims.acquire, intents.permits.get

    def unverified(_):
        if fault == "read_error":
            raise OSError("permit unavailable")
        return None

    def delayed(key):
        ticket = acquire(key)
        monkeypatch.setattr(intents.permits, "get", unverified)
        return ticket

    monkeypatch.setattr(claims, "acquire", delayed)
    result = executor.execute_delete(cloud=cloud, ledger=world.ledger, intents=intents, audit=audit,
                                     dispatch_now=world.clock.now, **world.gate(approval, rid))
    assert (result.status, result.decision.code) == (status, code)
    assert not world.cloud.calls.get("delete", 0) and not audit.verify()
    assert read(approval.request_id).state is executor.PermitState.CONFIRMED
    assert intents.pending() and not world.ledger.spent
    state = claims.status()
    assert state["claims"] == 0 and state["inflight"] == []
    assert intents.entry(approval.request_id)["dispatching"] == "1"

    # 재시작한 실행기는 호출 표시만으로 미호출을 확정할 수 없다.
    reopened = executor.DurableIntentLog(tmp_path / "intents")
    outcome = executor.resume(cloud, world.ledger, reopened, audit=audit)
    assert outcome == {approval.request_id: "UNKNOWN_CALL_OUTCOME"}
    assert reopened.pending() and approval.request_id in world.ledger.spent
    assert reopened.permits.get(approval.request_id).state is executor.PermitState.UNKNOWN
    assert not world.cloud.calls.get("delete", 0) and not audit.verify()


@pytest.mark.parametrize("when", ["during_call", "before_call"])
def test_unknown_result_keeps_shared_claim_across_restart(world, env, tmp_path, monkeypatch, when):
    rid, volume = world.instance_with_volume()
    world.backup(volume)
    path = tmp_path / "intents"
    calls = []

    def timeout(resource_id):
        calls.append(resource_id)
        raise CloudTimeout("lost reply")

    monkeypatch.setattr(world.cloud, "delete", timeout)
    claims = sc.open_checked(env)
    acquire = claims.acquire

    def uncertain(key):
        ticket = acquire(key)
        claims.unknown(ticket)
        return ticket

    if when == "before_call":
        monkeypatch.setattr(claims, "acquire", uncertain)
    for i in range(2):
        approval = world.approval(rid, request_id=f"request-{i}")
        cloud = sc.ClaimingCloud(world.cloud, claims if i == 0 else sc.open_checked(env), "engine/p1")
        audit = AuditLog(world.clock.now)
        result = executor.execute_delete(cloud=cloud, ledger=world.ledger, intents=executor.DurableIntentLog(path),
                                         audit=audit, dispatch_now=world.clock.now, **world.gate(approval, rid))
        assert result.status == ("UNKNOWN" if not i else "DENIED")
        if i == 0:
            saved = executor.DurableIntentLog(path)
            assert saved.permits.get(approval.request_id).state is executor.PermitState.UNKNOWN
            assert saved.entry(approval.request_id)["dispatching"] == "1"
        assert not audit.verify()
    state = sc.open_checked(env).status()
    assert calls == ([rid] if when == "during_call" else [])
    assert state["claims"] == 1
    assert [row["state"] for row in state["inflight"]] == ["unknown"]
