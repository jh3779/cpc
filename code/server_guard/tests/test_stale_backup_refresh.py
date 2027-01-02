"""삭제 흐름이 오래된 백업을 새로 만드는지, 보존 표시가 있는 자원에는 백업도 승인 요청도 만들지 않는지 확인한다.

오래된 백업을 그대로 두면 사람이 승인해도 게이트가 `backup_stale`로 보류하고, 다시 실행해도 같은 결과가 반복된다.
"""
from __future__ import annotations

from datetime import timedelta

import pytest
from conftest import World

from server_guard.audit import AuditLog
from server_guard.backup import BackupStatus, BackupVerifier
from server_guard.executor import IntentLog
from server_guard.gate import Ledger
from server_guard.model import RestoreCheck
from server_guard.pipeline import Item, Pipeline, ScriptedChannel
from server_guard.stop_proof import has_stop_tags, stop_proof_tags

TAGS = {"env": "test"}
MANIFEST = {"rows": 5, "checksum": "x"}


def _volume(w: World, **tags: str) -> str:
    return w.fake.add_volume(tags=TAGS | tags, age=timedelta(days=12), data_manifest=MANIFEST)


def _pipeline(w: World, rid: str, **kwargs) -> tuple[Pipeline, ScriptedChannel]:
    """실행마다 새로 만든 파이프라인 — 요청 번호가 처음부터 다시 시작한다(프로세스를 다시 띄운 것과 같다)."""
    channel = ScriptedChannel(w.clock, {rid: (1, "approve", "owner")})
    return Pipeline(cloud=w.cloud, clock=w.clock, channel=channel, audit=AuditLog(w.clock.now),
                    verifier=BackupVerifier(w.cloud, w.clock.now), ledger=Ledger(), intents=IntentLog(), **kwargs), channel


def _outcome(pipeline: Pipeline, rid: str) -> tuple[str, str]:
    return next((r.outcome, r.code) for r in pipeline.run() if r.resource_id == rid)


def _exists(w: World, rid: str) -> bool:
    return rid in {r.id for r in w.fake.list_inventory(["volume"])}


def test_a_stale_backup_is_replaced_and_the_approved_delete_goes_through():
    w = World()
    vid = _volume(w)
    old = w.fake.seed_snapshot(vid, age=timedelta(hours=25))
    pipeline, channel = _pipeline(w, vid)
    assert _outcome(pipeline, vid) == ("EXECUTED", "ok")
    assert len(channel.sent) == 1 and not _exists(w, vid)
    assert len([s for s in w.fake.list_snapshots(vid) if s.id != old]) == 1


def test_a_backup_inside_the_limit_is_reused():
    w = World()
    vid = _volume(w)
    recent = w.fake.seed_snapshot(vid, age=timedelta(hours=1), tags=TAGS)
    pipeline, _ = _pipeline(w, vid)
    assert _outcome(pipeline, vid) == ("EXECUTED", "ok")
    assert [s.id for s in w.fake.list_snapshots(vid)] == [recent]


def test_a_restarted_run_does_not_take_its_own_old_snapshot_for_the_new_one():
    """첫 실행이 만든 백업이 하루를 넘긴 뒤 다시 실행한다. 요청 번호가 같아도 새 스냅샷을 만들어야 한다."""
    w = World()
    vid = _volume(w)
    first, channel = _pipeline(w, vid)
    channel.script = {vid: (1, "hold", "owner")}
    assert _outcome(first, vid) == ("HELD", "owner_hold")
    before = {s.id for s in w.fake.list_snapshots(vid)}
    w.clock.advance(timedelta(days=2))
    second, _ = _pipeline(w, vid)
    assert _outcome(second, vid) == ("EXECUTED", "ok")
    assert len(before) == 1 and len({s.id for s in w.fake.list_snapshots(vid)} - before) == 1


def test_an_unfinished_replacement_holds_without_a_restore_check_or_an_approval_request():
    w = World()
    vid = _volume(w)
    w.fake.seed_snapshot(vid, age=timedelta(hours=25))
    pipeline, channel = _pipeline(w, vid, backup_max_wait=timedelta(0))
    assert _outcome(pipeline, vid) == ("HELD", "backup_stale")
    assert channel.sent == [] and pipeline.verifier._tasks == {} and _exists(w, vid)


def test_a_stale_backup_with_a_failed_restore_check_on_the_new_one_is_still_refused(monkeypatch):
    """새 백업도 복원 검사를 통과해야 한다 — 새로 만들었다는 것만으로 지우지 않는다."""
    w = World()
    vid = _volume(w)
    w.fake.seed_snapshot(vid, age=timedelta(hours=25))
    start = w.fake.start_restore_check

    def corrupted(snapshot_id, *args, **kwargs):
        w.fake._resources[snapshot_id].manifest = MANIFEST | {"checksum": "corrupted"}
        return start(snapshot_id, *args, **kwargs)

    monkeypatch.setattr(w.fake, "start_restore_check", corrupted)
    pipeline, channel = _pipeline(w, vid)
    assert _outcome(pipeline, vid) == ("DENIED", "restore_failed")
    assert channel.sent == [] and _exists(w, vid)


@pytest.mark.parametrize("keep, asked", [("true", 0), ("false", 1)])
def test_a_kept_volume_gets_no_backup_and_no_approval_request(keep, asked):
    w = World()
    vid = _volume(w, keep=keep)
    pipeline, channel = _pipeline(w, vid)
    pipeline.run()
    assert len(channel.sent) == asked
    assert len(w.fake.list_snapshots(vid)) == asked
    assert _exists(w, vid) is (keep == "true")


def test_mcp_replaces_a_stale_backup_only_when_no_request_is_open():
    """사람에게 보여 준 백업을 요청이 살아 있는 동안 바꾸지 않는다. 요청이 만료된 뒤에는 새로 만든다."""
    pytest.importorskip("mcp")
    from server_guard.mcp_server import (GuardSession, _tool_execute_delete, _tool_prepare_backup, _tool_propose_cleanup,
                                         _tool_request_approval, _tool_submit_approval)
    w = World()
    vid = _volume(w)
    w.fake.seed_snapshot(vid, age=timedelta(hours=23), tags=TAGS)
    session = GuardSession(world=(w.clock, w.fake, w.cloud, {}))
    _tool_propose_cleanup(session, "")
    assert _tool_prepare_backup(session, vid)["status"] == "PREPARED"
    request = _tool_request_approval(session, vid)["request_id"]
    _tool_submit_approval(session, request, "approve", "owner", session.approver_credentials["owner"])
    w.clock.advance(timedelta(hours=2))
    _tool_prepare_backup(session, vid)
    assert len(w.fake.list_snapshots(vid)) == 1
    assert _tool_execute_delete(session, vid, request)["code"] == "backup_stale" and _exists(w, vid)
    w.clock.advance(timedelta(hours=2))
    _tool_prepare_backup(session, vid)
    assert len(w.fake.list_snapshots(vid)) == 2


@pytest.mark.parametrize("old_backup", [True, False], ids=["replacing a stale backup", "first backup"])
def test_a_new_run_waits_for_the_snapshot_already_in_progress(old_backup):
    """실행마다 요청 ID가 달라도, 앞 실행이 만들기 시작한 스냅샷을 기다린다 — 다시 돌릴 때마다 저장 비용이 늘지 않게."""
    w = World()
    vid = _volume(w)
    if old_backup:
        w.fake.seed_snapshot(vid, age=timedelta(hours=25))
    waiting = ("HELD", "backup_stale" if old_backup else "no_backup")
    for run in ("one", "two"):                                             # 스냅샷은 10분 걸리고 2분만 기다린다
        pipeline, channel = _pipeline(w, vid, request_prefix=f"req-{run}", backup_max_wait=timedelta(minutes=2))
        channel.script = {vid: (0, "approve", "owner")}
        assert _outcome(pipeline, vid) == waiting and channel.sent == []   # 백업이 없으면 승인도 묻지 않는다
        assert len([s for s in w.fake.list_snapshots(vid) if s.state == "pending"]) == 1
    w.clock.advance(timedelta(minutes=10))
    last, _ = _pipeline(w, vid, request_prefix="req-three")
    assert _outcome(last, vid) == ("EXECUTED", "ok")
    assert len(w.fake.list_snapshots(vid)) == 1 + old_backup


def _in_progress(w: World, vid: str, *, state: str = "pending", age: timedelta = timedelta(0), tags: dict[str, str] | None = None) -> str:
    sid = w.fake.create_snapshot(vid, tags or {})
    w.fake._resources[sid].state = state
    w.fake._resources[sid].created_at -= age
    return sid


@pytest.mark.parametrize("state, age", [("error", timedelta(0)), ("pending", timedelta(hours=25))], ids=["failed", "started too long ago"])
def test_an_unusable_snapshot_in_progress_does_not_stand_in_for_the_new_backup(state, age):
    w = World()
    vid = _volume(w)
    w.fake.seed_snapshot(vid, age=timedelta(hours=26))
    unusable = _in_progress(w, vid, state=state, age=age, tags=TAGS)
    pipeline, _ = _pipeline(w, vid)
    pipeline.run()
    assert len([s for s in w.fake.list_snapshots(vid) if s.id != unusable]) == 2


def test_a_temporary_comparison_snapshot_in_progress_is_not_waited_for():
    """마지막 대조가 뜨는 중인 스냅샷은 곧 지워진다. 백업으로 기다리지 않고 새 백업을 뜬다."""
    w = World()
    vid = _volume(w)
    w.fake.seed_snapshot(vid, age=timedelta(hours=26))
    temporary = _in_progress(w, vid, age=timedelta(minutes=1), tags={"env": "test", "purpose": "restore-check", "provision-id": "check-of-plan-web-1"})
    pipeline, _ = _pipeline(w, vid)
    pipeline.run()
    assert len([s for s in w.fake.list_snapshots(vid) if s.id != temporary]) == 2


def test_a_failed_snapshot_does_not_hide_the_one_in_progress():
    w = World()
    vid = _volume(w)
    w.fake.seed_snapshot(vid, age=timedelta(hours=26))
    _in_progress(w, vid, age=timedelta(minutes=1))
    _in_progress(w, vid, state="error")
    pipeline, _ = _pipeline(w, vid, backup_max_wait=timedelta(0))
    assert _outcome(pipeline, vid) == ("HELD", "backup_stale")
    assert len(w.fake.list_snapshots(vid)) == 3


def test_a_snapshot_in_progress_without_the_stop_proof_does_not_count_for_a_server():
    """서버 삭제는 지금 멈춘 뒤의 백업만 인정한다(D-099 ④) — 증명 태그가 없는 진행 중 스냅샷은 기다리지 않고 새로 뜬다."""
    w = World()
    iid, vid = w.instance_with_volume()
    _in_progress(w, vid, tags=stop_proof_tags(w.fake.get(iid)), age=timedelta(minutes=1))
    unproven = _in_progress(w, vid)                                          # 증명이 있는 것보다 새것 — 완료되면 검증기는 이쪽을 고른다
    w.clock.advance(timedelta(minutes=1))
    pipeline, _ = _pipeline(w, iid)
    assert pipeline._prepare_backup(Item(iid, "instance", "cleanup", "delete", "시험", ())) is None
    assert len(w.fake.list_snapshots(vid)) == 3
    newest = max(w.fake.list_snapshots(vid), key=lambda s: s.created_at)
    assert pipeline.verifier.status(vid).snapshot_id != unproven and has_stop_tags(newest, w.fake.get(iid))


def test_a_backup_that_goes_stale_during_its_restore_check_is_replaced_before_asking():
    w = World()
    vid = _volume(w)
    w.fake.seed_snapshot(vid, age=timedelta(hours=23, minutes=50))          # 복원 검사는 20분 걸린다
    pipeline, channel = _pipeline(w, vid)
    assert _outcome(pipeline, vid) == ("EXECUTED", "ok")
    assert len(channel.sent) == 1 and len(w.fake.list_snapshots(vid)) == 2


def test_a_backup_that_goes_stale_again_is_held_without_asking():
    """새 백업도 검사 중에 한도를 넘으면 끝없이 다시 만들지 않고 보류한다."""
    w = World()
    vid = _volume(w)
    w.fake.seed_snapshot(vid, age=timedelta(minutes=5))
    pipeline, channel = _pipeline(w, vid, max_backup_age=timedelta(minutes=15))
    assert _outcome(pipeline, vid) == ("HELD", "backup_stale")
    assert channel.sent == [] and len(w.fake.list_snapshots(vid)) == 2 and _exists(w, vid)


def test_waiting_for_the_replacement_is_not_reported_as_the_old_restore_failure():
    w = World()
    vid = _volume(w)
    w.fake.seed_snapshot(vid, age=timedelta(hours=24), corrupted=True)
    pipeline, channel = _pipeline(w, vid, backup_max_wait=timedelta(minutes=2))
    pipeline.verifier.request(vid)
    w.clock.advance(timedelta(minutes=21))
    assert pipeline.verifier.status(vid).check.status == "FAILED"
    assert _outcome(pipeline, vid) == ("HELD", "backup_stale")
    assert channel.sent == [] and _exists(w, vid)


def test_the_graph_flow_reports_the_wait_the_same_way(monkeypatch, tmp_path):
    pytest.importorskip("langgraph")
    from server_guard import graph

    class FailedCheck(BackupVerifier):
        def status(self, volume_id):
            base = super().status(volume_id)
            return None if base is None else BackupStatus(base.snapshot_id, base.age, RestoreCheck("FAILED", "content"))

    monkeypatch.setattr(graph, "BackupVerifier", FailedCheck)
    w = World()
    w.fake.snapshot_delay = timedelta(hours=3)                               # 기다리는 한도(2시간)보다 길다
    vid = _volume(w)
    w.fake.seed_snapshot(vid, age=timedelta(hours=25))
    out = graph.run_to_completion(graph.GuardRuntime(w.cloud, w.clock, ScriptedChannel(w.clock, {})), tmp_path / "ck.pkl")
    assert [(r["outcome"], r["code"]) for r in out["state"]["results"] if r["resource_id"] == vid] == [("HELD", "backup_stale")]
    assert out["payloads"] == []


def _mcp_session(w: World):
    pytest.importorskip("mcp")
    from server_guard import mcp_server as ms
    session = ms.GuardSession(world=(w.clock, w.fake, w.cloud, {}))
    ms._tool_propose_cleanup(session, "")
    return ms, session


def test_mcp_issues_a_new_request_after_an_unanswered_one_expires():
    w = World()
    vid = _volume(w)
    w.fake.seed_snapshot(vid, age=timedelta(hours=22), tags=TAGS)
    ms, session = _mcp_session(w)
    credential = session.approver_credentials["owner"]
    ms._tool_prepare_backup(session, vid)
    first = ms._tool_request_approval(session, vid)["request_id"]
    assert ms._tool_request_approval(session, vid)["request_id"] == first and [r.req.request_id for r in session.open_requests()] == [first]
    w.clock.advance(session.pl.approval_ttl)
    assert session.open_requests() == []
    for decision in ("approve", "hold", "deny"):
        assert ms._tool_submit_approval(session, first, decision, "owner", credential) == {"status": "REFUSED", "code": "approval_expired"}
    assert session.requests[first].status == "pending"
    assert ms._tool_prepare_backup(session, vid)["status"] == "PREPARED"
    second = ms._tool_request_approval(session, vid)["request_id"]
    assert second != first
    assert ms._tool_submit_approval(session, second, "approve", "owner", credential)["status"] == "approved"
    assert ms._tool_execute_delete(session, vid, second)["outcome"] == "EXECUTED"


def test_mcp_does_not_ask_for_an_approval_on_a_stale_backup():
    w = World()
    vid = _volume(w)
    w.fake.seed_snapshot(vid, age=timedelta(hours=25))
    ms, session = _mcp_session(w)
    assert ms._tool_request_approval(session, vid) == {"status": "HELD", "code": "backup_stale"}
    assert session.requests == {}
