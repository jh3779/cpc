"""삭제 흐름이 오래된 백업을 새로 만드는지, 보존 표시가 있는 자원에는 백업도 승인 요청도 만들지 않는지 확인한다.

오래된 백업을 그대로 두면 사람이 승인해도 게이트가 `backup_stale`로 보류하고, 다시 실행해도 같은 결과가 반복된다.
"""
from __future__ import annotations

from datetime import timedelta

import pytest
from conftest import World

from server_guard.audit import AuditLog
from server_guard.backup import BackupVerifier
from server_guard.executor import IntentLog
from server_guard.gate import Ledger
from server_guard.pipeline import Pipeline, ScriptedChannel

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
    recent = w.fake.seed_snapshot(vid, age=timedelta(hours=1))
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
    w.fake.seed_snapshot(vid, age=timedelta(hours=23))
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
