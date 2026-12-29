"""백업 잠금을 정리 흐름과 게이트에 연결한 시험(D-149 ①). 불변 조건: 검사를 통과한 **그** 백업이 7일 이상 더 잠겨 있다고 확인될 때만 원본을 지운다."""
from __future__ import annotations

from dataclasses import replace
from datetime import timedelta

import pytest
from conftest import MANIFEST, World

from server_guard.audit import AuditLog
from server_guard.backup import BackupStatus
from server_guard.backup_lock import LOCK_DAYS, MIN_REMAINING
from server_guard.executor import IntentLog, execute_delete
from server_guard.gate import Verdict, evaluate_delete
from server_guard.gcp_cloud import GCP
from server_guard.model import RestoreCheck, SnapshotLock
from server_guard.ncp_cloud import NCP
from server_guard.pipeline import Item, Pipeline, ScriptedChannel
from server_guard.port import AccessDenied
from server_guard.provider_profile import AWS
from server_guard.web_backend import CleanupBackend, WebActionError, engine_world


class _Channel(ScriptedChannel):
    """승인을 묻는 순간 `on_ask`를 부른다."""

    def __init__(self, clock, script, on_ask=lambda: None):
        super().__init__(clock, script)
        self.on_ask = on_ask

    def ask(self, req):
        self.on_ask()
        super().ask(req)


def _volume(w: World) -> str:
    return w.fake.add_volume(tags={"env": "test"}, age=timedelta(days=12), data_manifest=MANIFEST)


def _run(w: World, rid: str, on_ask=lambda: None, **over):
    channel = _Channel(w.clock, {rid: (1, "approve", "owner")}, on_ask)
    pipeline = Pipeline(cloud=w.cloud, clock=w.clock, channel=channel, audit=AuditLog(w.clock.now), verifier=w.verifier,
                        ledger=w.ledger, intents=IntentLog(), **over)
    outcome = next((r.outcome, r.code) for r in pipeline.run() if r.resource_id == rid)
    return outcome, channel, pipeline.audit


def _alive(w: World, rid: str) -> bool:
    return rid in {r.id for r in w.fake.list_inventory(["volume", "instance"])}


def test_the_backup_is_locked_before_a_person_is_asked():
    w, seen = World(), []
    vid = _volume(w)
    outcome, _, audit = _run(w, vid, lambda: seen.append([w.fake.snapshot_lock(s.id) for s in w.fake.list_snapshots(vid)]))
    assert outcome == ("EXECUTED", "ok") and not _alive(w, vid)
    [[lock]] = seen
    assert lock.state == "governance" and lock.expires_at - w.clock.now() > timedelta(days=LOCK_DAYS - 1)
    codes = [(e["event"], e["code"]) for e in audit.entries]
    assert codes.index(("intent", "backup_lock")) < codes.index(("owner_asked", "delete"))


@pytest.mark.parametrize("method", ["lock_snapshot", "snapshot_lock"])
def test_when_the_backup_cannot_be_locked_nobody_is_asked(method):
    w = World()
    vid = _volume(w)
    w.cloud.inject(method, "fail_before", times=99)
    outcome, channel, _ = _run(w, vid)
    assert outcome == ("HELD", "backup_not_locked" if method == "lock_snapshot" else "backup_lock_unknown")
    assert channel.sent == [] and _alive(w, vid) and "delete" not in w.cloud.calls


def test_a_lost_answer_to_the_lock_call_does_not_stop_the_flow():
    w = World()
    vid = _volume(w)
    w.cloud.inject("lock_snapshot", "drop_response")
    assert _run(w, vid)[0] == ("EXECUTED", "ok") and w.cloud.calls["lock_snapshot"] == 1


def test_a_lock_removed_after_the_question_holds_the_delete():
    w = World()
    vid = _volume(w)
    outcome, channel, _ = _run(w, vid, on_ask=w.fake._locks.clear)
    assert len(channel.sent) == 1 and outcome == ("HELD", "backup_not_locked")
    assert _alive(w, vid) and "delete" not in w.cloud.calls


def test_a_longer_lock_set_by_the_organization_is_left_alone():
    w = World()
    vid = _volume(w)
    sid = w.fake.seed_snapshot(vid, age=timedelta(hours=1))
    w.fake.lock_snapshot(sid, 300)
    before = w.fake.snapshot_lock(sid)
    assert _run(w, vid)[0] == ("EXECUTED", "ok")
    assert w.fake.snapshot_lock(sid) == before and "lock_snapshot" not in w.cloud.calls


@pytest.mark.parametrize("over", [{"corrupted": True}, {"data": None}])
def test_a_backup_that_failed_or_was_only_read_shallowly_is_not_locked(over):
    """쓸모없는 스냅샷을 14일 동안 지울 수 없게 만들지 않는다."""
    w = World()
    vid = w.fake.add_volume(tags={"env": "test"}, age=timedelta(days=12), data_manifest=over.get("data", MANIFEST))
    w.fake.seed_snapshot(vid, age=timedelta(hours=1), corrupted=over.get("corrupted", False))
    outcome, channel, _ = _run(w, vid)
    assert outcome[0] in ("DENIED", "HELD") and channel.sent == [] and "lock_snapshot" not in w.cloud.calls


# ---- 게이트: 승인이 있어도 잠금을 다시 확인한다 ----

def _gate(w: World, rid: str, **over):
    return evaluate_delete(cloud=w.cloud, ledger=w.ledger, **w.gate(w.approval(rid), rid), **over)


@pytest.mark.parametrize("server", [False, True], ids=["volume", "server"])
@pytest.mark.parametrize("left, code", [(None, "backup_not_locked"), (MIN_REMAINING - timedelta(seconds=1), "backup_not_locked"), (MIN_REMAINING, "ok")])
def test_the_gate_needs_seven_more_days_of_lock(server, left, code):
    w = World()
    rid, vid = w.instance_with_volume() if server else (None, _volume(w))
    sid = w.backup(vid, locked=False)
    if left is not None:
        w.fake._locks[sid] = SnapshotLock("governance", w.clock.now() + left)
    decision = _gate(w, rid or vid)
    assert (decision.code, decision.verdict is Verdict.ALLOW) == (code, code == "ok")


def test_a_lock_on_another_backup_does_not_count():
    w = World()
    vid = _volume(w)
    w.fake.lock_snapshot(w.fake.seed_snapshot(vid, age=timedelta(hours=5)), 14)
    w.backup(vid, locked=False)
    assert _gate(w, vid).code == "backup_not_locked"


def test_every_volume_of_a_server_needs_a_locked_backup():
    w = World()
    vols = [w.fake.add_volume(tags={"env": "test"}, data_manifest=MANIFEST) for _ in range(2)]
    iid = w.fake.add_instance(tags={"env": "test"}, volume_ids=vols, last_activity_ago=timedelta(days=2), stopped_ago=timedelta(days=2))
    w.backup(vols[0])
    w.backup(vols[1], locked=False)
    assert _gate(w, iid).code == "backup_not_locked"


def test_an_unlocked_backup_makes_no_delete_call_and_the_approval_stays_usable():
    w = World()
    vid = _volume(w)
    sid = w.backup(vid, locked=False)
    approval, intents = w.approval(vid), IntentLog()

    def run():
        return execute_delete(cloud=w.cloud, ledger=w.ledger, intents=intents, dispatch_now=w.clock.now, **w.gate(approval, vid))
    held = run()
    assert (held.status, held.decision.code) == ("HELD", "backup_not_locked") and "delete" not in w.cloud.calls
    w.fake.lock_snapshot(sid, LOCK_DAYS)
    assert run().status == "EXECUTED"


def test_a_cloud_without_snapshot_locks_is_not_asked_for_one():
    w = World()
    vid = _volume(w)
    w.backup(vid, locked=False)
    assert _gate(w, vid, profile=replace(AWS, backup_lock=False)).code == "ok"
    assert "snapshot_lock" not in w.cloud.calls


# ---- 다른 경로도 같은 규칙을 지난다 ----

@pytest.mark.parametrize("check, locks", [(RestoreCheck("SUCCEEDED", "content"), 1), (RestoreCheck("FAILED", "content"), 0),
                                          (RestoreCheck("BUDGET_EXHAUSTED", "content"), 0), (RestoreCheck("SUCCEEDED", "shallow"), 0), (None, 0)])
def test_only_a_backup_that_passed_the_content_check_is_locked(check, locks):
    w = World()
    vid = _volume(w)
    sid = w.fake.seed_snapshot(vid, age=timedelta(hours=1), tags={"env": "test"})
    pipeline = Pipeline(cloud=w.cloud, clock=w.clock, channel=ScriptedChannel(w.clock, {}), audit=AuditLog(w.clock.now), verifier=w.verifier,
                        ledger=w.ledger, intents=IntentLog())
    w.verifier.status = lambda _vid: BackupStatus(sid, timedelta(hours=1), check)
    assert pipeline._lock_backups(Item(vid, "volume", "cleanup", "delete", "")) is None
    assert w.cloud.calls.get("lock_snapshot", 0) == locks


def test_the_graph_flow_does_not_ask_when_the_backup_cannot_be_locked(tmp_path):
    pytest.importorskip("langgraph")
    from server_guard import graph
    w = World()
    vid = _volume(w)
    w.cloud.inject("lock_snapshot", "fail_before", times=99)
    out = graph.run_to_completion(graph.GuardRuntime(w.cloud, w.clock, ScriptedChannel(w.clock, {})), tmp_path / "ck.pkl")
    assert [(r["outcome"], r["code"]) for r in out["state"]["results"] if r["resource_id"] == vid] == [("HELD", "backup_not_locked")]
    assert out["payloads"] == [] and _alive(w, vid)


def test_mcp_does_not_open_a_request_when_the_backup_cannot_be_locked():
    pytest.importorskip("mcp")
    from server_guard import mcp_server as ms
    w = World()
    vid = _volume(w)
    session = ms.GuardSession(world=(w.clock, w.fake, w.cloud, {}))
    ms._tool_propose_cleanup(session, "")
    ms._tool_prepare_backup(session, vid)
    w.cloud.inject("lock_snapshot", "fail_before", times=99)
    assert ms._tool_request_approval(session, vid) == {"status": "HELD", "code": "backup_not_locked"} and session.requests == {}


def test_the_web_backup_step_fails_when_the_backup_cannot_be_locked():
    def world(pid):
        cloud, clock = engine_world(pid)

        def refuse(*_):
            raise AccessDenied("ec2:LockSnapshot")
        cloud._inner.lock_snapshot = refuse
        return cloud, clock
    backend = CleanupBackend(world)
    backend.backup("p1")
    session = backend.session("p1")
    assert backend.deletes(session) and session.backup == "failed"
    assert "backup_not_locked" in {e["code"] for e in session.pipeline.audit.entries}
    with pytest.raises(WebActionError):
        backend.submit("p1", "approve", True, "initial")


def test_clouds_without_ebs_snapshot_locks_are_switched_off():
    assert AWS.backup_lock and not GCP.backup_lock and not NCP.backup_lock


def test_the_flow_does_not_lock_on_a_cloud_that_is_switched_off():
    w = World()
    vid = _volume(w)
    assert _run(w, vid, profile=replace(AWS, backup_lock=False))[0] == ("EXECUTED", "ok")
    assert not {"lock_snapshot", "snapshot_lock"} & set(w.cloud.calls)
