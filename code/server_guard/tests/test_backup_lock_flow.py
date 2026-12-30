"""백업 잠금을 정리 흐름과 게이트에 연결한 시험(D-149 ①). 불변 조건: 검사를 통과한 **그** 백업이 7일 이상 더 잠겨 있다고 확인될 때만 원본을 지운다."""
from __future__ import annotations

from dataclasses import replace
from datetime import timedelta
from types import SimpleNamespace

import pytest
from conftest import MANIFEST, World

from server_guard.audit import AuditLog
from server_guard.backup import BackupStatus
from server_guard.backup_lock import LOCK_DAYS, MIN_REMAINING
from server_guard.executor import IntentLog, execute_delete
from server_guard.extra_resources import EXTRA_CONFIRMED, EXTRA_KEPT, EXTRA_UNREADABLE
from server_guard.gate import Verdict, evaluate_delete
from server_guard.gcp_cloud import GCP
from server_guard.model import RestoreCheck, SnapshotLock
from server_guard.ncp_cloud import NCP
from server_guard.pipeline import Item, Pipeline, ScriptedChannel
from server_guard.port import AccessDenied, NotFound
from server_guard.provider_profile import AWS
from server_guard.stop_proof import stop_proof_tags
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
    rid, vid = w.instance_with_volume(root=True) if server else (None, _volume(w))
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
    vols = [w.fake.add_volume(tags={"env": "test"}, data_manifest=MANIFEST, delete_on_termination=True) for _ in range(2)]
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

@pytest.mark.parametrize("check, code", [(RestoreCheck("SUCCEEDED", "content"), None), (RestoreCheck("FAILED", "content"), "restore_failed"),
                                         (RestoreCheck("BUDGET_EXHAUSTED", "content"), "restore_pending"), (RestoreCheck("RUNNING", "content"), "restore_pending"),
                                         (RestoreCheck("SUCCEEDED", "shallow"), "restore_depth_insufficient"), (None, "restore_pending")])
def test_only_a_backup_that_passed_the_content_check_is_locked(check, code):
    w = World()
    vid = _volume(w)
    sid = w.fake.seed_snapshot(vid, age=timedelta(hours=1), tags={"env": "test"})
    pipeline = Pipeline(cloud=w.cloud, clock=w.clock, channel=ScriptedChannel(w.clock, {}), audit=AuditLog(w.clock.now), verifier=w.verifier,
                        ledger=w.ledger, intents=IntentLog())
    w.verifier.status = lambda _vid: BackupStatus(sid, timedelta(hours=1), check)
    assert pipeline._lock_backups(Item(vid, "volume", "cleanup", "delete", "")) == code
    assert w.cloud.calls.get("lock_snapshot", 0) == (1 if code is None else 0)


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


def test_mcp_does_not_open_a_request_before_the_backup_is_ready():
    """백업을 준비하기 전에 승인부터 요청해도 사람에게 가지 않고, 준비한 뒤에는 잠근 백업으로만 묻는다."""
    ms, w, vid, session = _mcp()
    assert ms._tool_request_approval(session, vid) == {"status": "HELD", "code": "no_backup"} and session.requests == {}
    ms._tool_prepare_backup(session, vid)
    assert ms._tool_request_approval(session, vid)["status"] == "PENDING_HUMAN_APPROVAL"
    assert w.cloud.calls["lock_snapshot"] == 1


def test_mcp_keeps_the_request_open_when_the_hold_cannot_be_recorded(monkeypatch):
    ms, w, vid, session = _mcp()
    ms._tool_prepare_backup(session, vid)
    first = ms._tool_request_approval(session, vid)["request_id"]
    w.fake._locks.clear()
    w.cloud.inject("lock_snapshot", "fail_before", times=1)
    append = session.audit.append

    def disk_full(event, *args, **kwargs):
        if event == "held" and kwargs.get("request_id") == first:
            raise OSError("disk full")
        return append(event, *args, **kwargs)
    monkeypatch.setattr(session.audit, "append", disk_full)
    with pytest.raises(OSError):
        ms._tool_request_approval(session, vid)
    assert session.requests[first].status == "pending"


def test_mcp_puts_an_open_request_on_hold_when_its_backup_is_no_longer_ready():
    ms, w, vid, session = _mcp()
    ms._tool_prepare_backup(session, vid)
    first = ms._tool_request_approval(session, vid)["request_id"]
    assert ms._tool_request_approval(session, vid)["request_id"] == first               # 준비가 그대로면 같은 요청을 다시 쓴다
    w.fake._locks.clear()
    w.cloud.inject("lock_snapshot", "fail_before", times=1)
    assert ms._tool_request_approval(session, vid) == {"status": "HELD", "code": "backup_not_locked"}
    assert session.requests[first].status == "hold" and session.open_requests() == []
    again = ms._tool_request_approval(session, vid)
    assert again["status"] == "PENDING_HUMAN_APPROVAL" and again["request_id"] != first


def _mcp():
    pytest.importorskip("mcp")
    from server_guard import mcp_server as ms
    w = World()
    vid = _volume(w)
    session = ms.GuardSession(world=(w.clock, w.fake, w.cloud, {}))
    ms._tool_propose_cleanup(session, "")
    return ms, w, vid, session


# ---- 웹: 한 대상의 잠금 실패가 다른 대상을 막지 않는다 ----

def _web(refusing=lambda: True):
    """잠금 호출만 거부하는 무대. 제안은 서버 중지·볼륨 삭제·로그 그룹 삭제 셋이다."""
    def world(pid):
        cloud, clock = engine_world(pid)
        lock = cloud._inner.lock_snapshot

        def maybe(*args):
            if refusing():
                raise AccessDenied("ec2:LockSnapshot")
            return lock(*args)
        cloud._inner.lock_snapshot = maybe
        return cloud, clock
    backend = CleanupBackend(world)
    session = backend.session("p1")
    return backend, session, {it.kind: it for it in session.items if it.label == "cleanup"}


def test_the_web_leaves_out_only_the_volume_whose_backup_is_not_locked():
    backend, session, by_kind = _web()
    assert {(k, it.action) for k, it in by_kind.items()} == {("instance", "stop"), ("volume", "delete"), ("log_group", "delete")}
    backend.backup("p1")
    assert session.backup == "done" and "backup_not_locked" in {e["code"] for e in session.pipeline.audit.entries}
    backend.submit("p1", "approve", True, "initial")
    volume = by_kind["volume"].resource_id
    got = {k: (r.outcome, r.code) for k, it in by_kind.items() if (r := session.results.get(it.resource_id))}
    assert got == {"instance": ("EXECUTED", "EXECUTED"), "log_group": ("HELD", "log_data_needs_decision")}   # 로그 그룹은 자기 게이트까지 가서 자기 이유로 판정된다
    assert volume not in session.targets and _row(backend, session, volume) == ("보류 · 실행 안 함", "사유 코드 backup_not_locked")
    assert session.cloud.get(volume).id == volume
    assert not [e for e in session.pipeline.audit.entries if e["resource_id"] == volume and e["event"] in ("owner_asked", "approval_issued")]


def _row(backend, session, resource_id):
    [row] = [r for r in backend.result_rows(session) if resource_id in r["resource"]]
    return row["status"], row["detail"]


def test_a_left_out_volume_never_comes_back_to_the_approval_list():
    """승인 요청에는 어느 목록을 보았는지가 없다. 뺀 볼륨이 목록에 돌아오면 그 볼륨을 보지 못한 옛 화면의 승인이 삭제에 쓰인다."""
    refuse = [True]
    backend, session, by_kind = _web(lambda: refuse[0])
    volume = by_kind["volume"].resource_id
    backend.backup("p1")
    refuse[0] = False
    backend.backup("p1")                                                                # 승인 전에 백업을 다시 눌러도
    backend.submit("p1", "approve", True, "initial")
    with pytest.raises(WebActionError):                                                 # 승인한 뒤의 백업은 거절한다
        backend.backup("p1")
    backend.submit("p1", "approve", True, "retry")
    assert volume not in session.targets and volume not in session.results and session.cloud.get(volume).id == volume


def test_the_web_waits_for_a_replacement_backup_before_taking_an_approval():
    """교체 백업이 대기 시간 안에 끝나지 않으면 다른 백업이 늦을 때처럼 승인을 받지 않고, 다시 누르면 그 백업의 검사부터 이어 간다."""
    backend, session, by_kind = _web(lambda: False)
    fake, volume, clock = session.cloud._inner, by_kind["volume"].resource_id, session.pipeline.clock
    _web_short_lock(session, volume)
    backend._backup_max_wait, delay = timedelta(minutes=25), fake.snapshot_delay
    fake.snapshot_delay = timedelta(minutes=60)
    backend.backup("p1")
    assert session.backup == "failed" and session.backup_holds == {} and len(fake.list_snapshots(volume)) == 2
    with pytest.raises(WebActionError):
        backend.submit("p1", "approve", True, "initial")
    fake.snapshot_delay = delay
    clock.advance(timedelta(minutes=60))
    backend.backup("p1")
    backend.submit("p1", "approve", True, "initial")
    assert session.results[volume].outcome == "EXECUTED" and len(fake.list_snapshots(volume)) == 2


def test_the_web_still_reports_the_left_out_volume_and_its_backup():
    backend, session, by_kind = _web()
    session.items = [by_kind["instance"], by_kind["volume"]]
    backend.backup("p1")
    backend.submit("p1", "approve", True, "initial")
    [snapshot] = session.cloud._inner.list_snapshots(by_kind["volume"].resource_id)
    assert backend.snapshot_ids(session) == [snapshot.id]
    left, kept = backend.remaining_lines(session)
    assert "1개가 남아" in left and "스냅샷 1개" in kept


def test_the_approval_screen_and_history_leave_out_the_held_volume(monkeypatch):
    from server_guard import api
    backend, session, by_kind = _web()
    volume = by_kind["volume"].resource_id
    monkeypatch.setattr(api, "BACKEND", SimpleNamespace(cleanup=backend, mode="engine"))
    monkeypatch.setattr(api, "_cleanup_session", lambda _: session)
    backend.backup("p1")
    for approve in (False, True):
        if approve:
            backend.submit("p1", "approve", True, "initial")
        section = {line.label: line.value for line in api._engine_approval_out("p1", "initial").deleteSection}
        assert volume not in str(section["삭제"])
        [held] = [name for name in section["실행하지 않음(사람 확인·유지)"] if volume in name]
        assert "잠그지 못" in held


def test_reading_extra_resources_again_does_not_bring_a_held_volume_back(monkeypatch):
    backend, session, by_kind = _web()
    backend.backup("p1")
    monkeypatch.setattr(backend, "_assess_raw", lambda _: SimpleNamespace(items=()))
    backend._refresh_extras(session)
    assert by_kind["volume"].resource_id not in {it.resource_id for it in backend.deletes(session)} and session.backup == "done"


def test_the_web_takes_no_approval_when_only_unlocked_volumes_are_left():
    backend, session, by_kind = _web()
    session.items = [by_kind["volume"]]
    backend.backup("p1")
    with pytest.raises(WebActionError) as refused:
        backend.submit("p1", "approve", True, "initial")
    assert refused.value.status == 409 and session.approval == "pending" and session.results == {}


def test_the_web_holds_only_the_volume_whose_replacement_backup_is_corrupted():
    """잠글 수 없어 새로 뜬 백업이 손상됐으면 그 볼륨만 빠진다."""
    backend, session, by_kind = _web(lambda: False)
    fake, volume = session.cloud._inner, by_kind["volume"].resource_id
    sid = _web_short_lock(session, volume)
    status = session.pipeline.verifier.status

    def corrupted(volume_id):
        st = status(volume_id)
        return replace(st, check=RestoreCheck("FAILED", "content")) if st and st.check and st.snapshot_id != sid else st
    session.pipeline.verifier.status = corrupted
    backend.backup("p1")
    assert session.backup == "done"
    backend.submit("p1", "approve", True, "initial")
    assert volume not in session.results and _row(backend, session, volume) == ("보류 · 실행 안 함", "사유 코드 restore_failed")
    assert session.results[by_kind["instance"].resource_id].outcome == "EXECUTED" and session.cloud.get(volume).id == volume


@pytest.mark.parametrize("late", [False, True])
def test_a_replacement_backup_too_shallow_to_delete_holds_only_its_volume(late):
    """교체 백업의 검사가 끝났는데 내용까지 보지 못했으면(shallow) 다시 눌러도 결과가 같다. 그 볼륨만 빼고 나머지는 승인할 수 있어야 한다."""
    backend, session, by_kind = _web(lambda: False)
    fake, volume, clock = session.cloud._inner, by_kind["volume"].resource_id, session.pipeline.clock
    _web_short_lock(session, volume)
    fake._resources[volume].data_manifest = None                                        # 새 백업에는 비교할 원본 목록이 없다
    if late:
        backend._backup_max_wait, delay = timedelta(minutes=25), fake.snapshot_delay
        fake.snapshot_delay = timedelta(minutes=60)
        backend.backup("p1")
        assert session.backup == "failed" and session.backup_holds == {}
        fake.snapshot_delay = delay
        clock.advance(timedelta(minutes=60))
    backend.backup("p1")
    assert session.backup == "done" and session.backup_holds[volume][1] == "restore_depth_insufficient"
    backend.submit("p1", "approve", True, "initial")
    assert session.results[by_kind["instance"].resource_id].outcome == "EXECUTED"
    assert volume not in session.results and session.cloud.get(volume).id == volume


def test_a_first_backup_too_shallow_to_delete_still_blocks_the_whole_cleanup():
    """교체가 아닌 첫 백업의 검사가 얕으면 지금까지처럼 승인하지 않는다."""
    backend, session, by_kind = _web(lambda: False)
    session.cloud._inner._resources[by_kind["volume"].resource_id].data_manifest = None
    backend.backup("p1")
    assert session.backup == "failed" and session.backup_holds == {}


def _check_ends_as(session, status_name, *, except_snapshot=None):
    """복원 검사의 결과를 이 상태로 바꾼다(`except_snapshot`의 결과는 그대로)."""
    status = session.pipeline.verifier.status

    def changed(volume_id):
        st = status(volume_id)
        return replace(st, check=RestoreCheck(status_name, "content")) if st and st.check and st.snapshot_id != except_snapshot else st
    session.pipeline.verifier.status = changed


@pytest.mark.parametrize("ended", ["INCONCLUSIVE", "BUDGET_EXHAUSTED"])
def test_a_replacement_backup_checked_without_a_conclusion_holds_only_its_volume(ended):
    """교체 백업의 검사가 결론 없이 끝났으면 같은 스냅샷을 다시 검사하지 않는다. 그 볼륨만 이유와 함께 빼고 나머지는 승인할 수 있어야 한다."""
    backend, session, by_kind = _web(lambda: False)
    volume = by_kind["volume"].resource_id
    _check_ends_as(session, ended, except_snapshot=_web_short_lock(session, volume))
    for _ in range(2):                                                                   # 다시 눌러도 같다
        backend.backup("p1")
        assert session.backup == "done" and session.backup_holds[volume][1] == "restore_pending"
    backend.submit("p1", "approve", True, "initial")
    assert session.results[by_kind["instance"].resource_id].outcome == "EXECUTED"
    assert volume not in session.results and session.cloud.get(volume).id == volume
    assert _row(backend, session, volume) == ("보류 · 실행 안 함", "사유 코드 restore_pending")


def test_an_old_result_does_not_leave_out_a_volume_whose_new_backup_is_still_being_made():
    """교체 백업이 결론 없이 끝난 뒤 오래돼 한 번 더 뜨는 중이면, 앞 백업의 결과로 볼륨을 빼지 않고 새 백업을 기다린다."""
    backend, session, by_kind = _web(lambda: False)
    fake, volume, clock = session.cloud._inner, by_kind["volume"].resource_id, session.pipeline.clock
    first = _web_short_lock(session, volume)
    status, delay = session.pipeline.verifier.status, fake.snapshot_delay
    _check_ends_as(session, "INCONCLUSIVE", except_snapshot=first)
    real_hold, backend._hold_items = backend._hold_items, lambda *_: None                 # 다른 대상이 실패해 이번에는 아무것도 빼지 않은 경우
    backend.backup("p1")
    backend._hold_items = real_hold
    clock.advance(timedelta(days=2))
    fake.snapshot_delay = timedelta(days=1)
    for _ in range(2):                                                                   # 만드는 중일 때 다시 눌러도 같다
        backend.backup("p1")
        assert session.backup == "failed" and session.backup_holds == {}
    fake.snapshot_delay, session.pipeline.verifier.status = delay, status
    clock.advance(timedelta(hours=23, minutes=30))
    backend.backup("p1")
    assert session.backup == "done" and volume in {it.resource_id for it in backend.deletes(session)}


def test_the_web_counts_the_backups_of_a_deleted_server(monkeypatch):
    """서버를 지우면 서버에서 볼륨을 읽을 수 없다. 백업할 때 적어 둔 볼륨으로 남은 백업을 센다."""
    backend, session, by_kind = _web(lambda: False)
    fake, volume, server = session.cloud._inner, by_kind["volume"].resource_id, by_kind["instance"].resource_id
    session.items = [replace(by_kind["instance"], action="delete")]
    volumes_of = session.pipeline._volumes_of
    monkeypatch.setattr(session.pipeline, "_volumes_of", lambda rid, kind: [volume] if rid == server else volumes_of(rid, kind))
    backend._backup_item(session, session.items[0])
    made = sorted(s.id for s in fake.list_snapshots(volume))
    assert made and backend.snapshot_ids(session) == made

    def gone(rid, kind):
        raise NotFound(rid)
    for after in (gone, lambda rid, kind: []):                                           # 조회에 없거나, 종료된 서버라 볼륨 목록이 비었다
        monkeypatch.setattr(session.pipeline, "_volumes_of", after)
        assert backend.snapshot_ids(session) == made
        assert f"스냅샷 {len(made)}개" in backend.remaining_lines(session)[-1]


def test_a_replacement_backup_still_being_checked_is_not_left_out():
    """검사가 아직 진행 중이면 결과를 모른다. 볼륨을 빼지 않고 백업 단계를 실패로 끝내 다시 시도하게 한다."""
    backend, session, by_kind = _web(lambda: False)
    _check_ends_as(session, "RUNNING", except_snapshot=_web_short_lock(session, by_kind["volume"].resource_id))
    backend.backup("p1")
    assert session.backup == "failed" and session.backup_holds == {}


@pytest.mark.parametrize("ended", ["INCONCLUSIVE", "BUDGET_EXHAUSTED"])
def test_a_first_backup_checked_without_a_conclusion_still_blocks_the_whole_cleanup(ended):
    backend, session, by_kind = _web(lambda: False)
    _check_ends_as(session, ended)
    backend.backup("p1")
    assert session.backup == "failed" and session.backup_holds == {}


def test_the_web_counts_every_backup_it_made_for_a_volume():
    """교체 백업이 오래돼 한 번 더 뜨면 가운데 백업도 남아 저장 비용이 생긴다."""
    backend, session, by_kind = _web(lambda: False)
    fake, volume, clock = session.cloud._inner, by_kind["volume"].resource_id, session.pipeline.clock
    _web_short_lock(session, volume)
    delay, fake.snapshot_delay = fake.snapshot_delay, timedelta(days=2)
    backend.backup("p1")                                                                 # 교체 백업이 대기 시간 안에 끝나지 않는다
    assert session.backup == "failed"
    fake.snapshot_delay = delay
    clock.advance(timedelta(days=2))                                                     # 끝났을 때는 이미 오래돼 세 번째를 뜬다
    backend.backup("p1")
    made = sorted(s.id for s in fake.list_snapshots(volume))
    assert len(made) == 3 and session.backup == "done" and backend.snapshot_ids(session) == made


def test_the_web_counts_the_backup_before_and_after_the_replacement():
    """교체해도 앞 백업은 남아 저장 비용이 생긴다. 지워진 뒤에는 세지 않는다."""
    backend, session, by_kind = _web()
    fake, volume = session.cloud._inner, by_kind["volume"].resource_id
    old = _web_short_lock(session, volume)
    backend.backup("p1")
    both = sorted(s.id for s in fake.list_snapshots(volume))
    assert len(both) == 2 and backend.snapshot_ids(session) == both
    assert "스냅샷 2개" in backend.remaining_lines(session)[-1]
    del fake._resources[old]
    assert backend.snapshot_ids(session) == [sid for sid in both if sid != old]


def test_a_held_extra_volume_stays_held_after_one_unreadable_listing(monkeypatch):
    """추가 자원을 한 번 읽지 못해 목록에서 빠졌다가 돌아와도 보류는 그대로다."""
    backend, session, by_kind = _web()
    volume = replace(by_kind["volume"], reason=EXTRA_CONFIRMED)
    session.items = [by_kind["instance"], volume]
    backend.backup("p1")
    assert volume.resource_id in session.backup_holds
    for items in ((Item(volume.resource_id, "volume", "ask_owner", "none", EXTRA_UNREADABLE),), (volume,)):
        monkeypatch.setattr(backend, "_assess_raw", lambda _, items=items: SimpleNamespace(items=items))
        backend._refresh_extras(session)
        assert backend.deletes(session) == []
    assert _row(backend, session, volume.resource_id) == ("보류 · 실행 안 함", "사유 코드 backup_not_locked")
    kept = Item(volume.resource_id, "volume", "keep", "none", EXTRA_KEPT)                # 사람이 보존으로 바꾸면 정리하지 못한 대상으로 세지 않는다
    monkeypatch.setattr(backend, "_assess_raw", lambda _: SimpleNamespace(items=(kept,)))
    backend._refresh_extras(session)
    assert "1개가 남아" in backend.remaining_lines(session)[0]                           # 서버 중지 하나뿐이다
    assert _row(backend, session, volume.resource_id)[0] == "실행 전"


def _web_short_lock(session, volume):
    """3일 뒤 풀리는 잠금이 이미 걸린 백업 — 늘리지 않으므로 새로 떠야 한다."""
    fake = session.cloud._inner
    sid = fake.seed_snapshot(volume, age=timedelta(hours=1), tags={"env": "test"})
    fake._locks[sid] = SnapshotLock("governance", session.pipeline.clock.now() + timedelta(days=3))
    return sid


def test_the_web_still_blocks_everything_when_a_backup_itself_fails():
    """잠금이 아니라 백업·복원 검사가 실패하면 지금까지처럼 승인하지 않는다."""
    backend, session, by_kind = _web(lambda: False)
    session.items = [by_kind["instance"], by_kind["volume"]]                            # 삭제 대상이 그 볼륨 하나뿐이어도 서버 중지만 승인되지 않는다
    session.cloud._inner.create_snapshot = lambda *_: (_ for _ in ()).throw(AccessDenied("ec2:CreateSnapshot"))
    backend.backup("p1")
    assert session.backup == "failed"
    with pytest.raises(WebActionError):
        backend.submit("p1", "approve", True, "initial")


def test_only_the_snapshot_that_was_checked_is_locked():
    """검사 결과를 읽은 직후 새 백업이 완료돼도, 검사하지 않은 그 백업을 잠그지 않는다."""
    w = World()
    vid = _volume(w)
    checked = w.fake.seed_snapshot(vid, age=timedelta(hours=1), tags={"env": "test"})
    w.verifier.request(vid)
    w.clock.advance(timedelta(minutes=21))                                              # 복원 검사 지연보다 길게
    pipeline = Pipeline(cloud=w.cloud, clock=w.clock, channel=ScriptedChannel(w.clock, {}), audit=AuditLog(w.clock.now), verifier=w.verifier,
                        ledger=w.ledger, intents=IntentLog())
    status, newer = w.verifier.status, []

    def then_another_finishes(volume_id):
        st = status(volume_id)
        if not newer:
            newer.append(w.fake.seed_snapshot(vid, age=timedelta(0), tags={"env": "test"}))
        return st
    w.verifier.status = then_another_finishes
    assert pipeline._lock_backups(Item(vid, "volume", "cleanup", "delete", "")) is None
    assert set(w.fake._locks) == {checked} and newer[0] != checked


# ---- 잠금 범위: 삭제로 사라지는 볼륨만 ----

def _server(w: World, *, data_disk_backup_locked: bool):
    """함께 지워지는 디스크 하나와 서버를 지워도 남는 디스크 하나가 붙은 서버."""
    root, data = (w.fake.add_volume(tags={"env": "test"}, data_manifest=MANIFEST, delete_on_termination=gone) for gone in (True, False))
    iid = w.fake.add_instance(tags={"env": "test"}, volume_ids=[root, data], last_activity_ago=timedelta(days=2), stopped_ago=timedelta(days=2))
    sids = []
    for vid in (root, data):
        sids.append(w.fake.seed_snapshot(vid, age=timedelta(hours=1), tags={**stop_proof_tags(w.fake.get(iid)), "env": "test"}))
        w.verifier.request(vid)
    w.clock.advance(timedelta(minutes=21))                                              # 복원 검사 지연보다 길게
    for sid in sids if data_disk_backup_locked else sids[:1]:
        w.fake.lock_snapshot(sid, LOCK_DAYS)
    return iid, *sids


def test_the_gate_needs_no_lock_on_a_disk_that_survives_the_server():
    w = World()
    iid, _, _ = _server(w, data_disk_backup_locked=False)
    assert _gate(w, iid).code == "ok"


def test_the_flow_does_not_lock_the_backup_of_a_disk_that_survives_the_server():
    w = World()
    iid, going, kept = _server(w, data_disk_backup_locked=False)
    w.fake._locks.clear()
    pipeline = Pipeline(cloud=w.cloud, clock=w.clock, channel=ScriptedChannel(w.clock, {}), audit=AuditLog(w.clock.now), verifier=w.verifier,
                        ledger=w.ledger, intents=IntentLog())
    assert pipeline._lock_backups(Item(iid, "instance", "cleanup", "delete", "")) is None
    assert set(w.fake._locks) == {going} and kept != going


def test_the_gate_holds_when_it_cannot_tell_which_disks_go_away(monkeypatch):
    from server_guard import gate

    def unreadable(*_):
        raise AccessDenied("ec2:DescribeVolumes")
    w = World()
    iid, _, _ = _server(w, data_disk_backup_locked=True)
    monkeypatch.setattr(gate, "destroyed_volumes", unreadable)
    assert _gate(w, iid).code == "backup_lock_unknown"


# ---- 잠글 수 없는 백업은 한 번 새로 뜬다 ----

def _short_lock(w, vid):
    sid = w.fake.seed_snapshot(vid, age=timedelta(hours=1), tags={"env": "test"})
    w.fake._locks[sid] = SnapshotLock("governance", w.clock.now() + timedelta(days=3))


def _out_of_scope(w, vid):
    """사람이 만들어 태그가 없는 백업 — 내용 검사는 통과하지만 CPC의 권한으로 잠글 수 없다."""
    sid, lock = w.fake.seed_snapshot(vid, age=timedelta(hours=1)), w.fake.lock_snapshot

    def only_ours(snapshot_id, days):
        if snapshot_id == sid:
            raise AccessDenied("ec2:LockSnapshot")
        lock(snapshot_id, days)
    w.fake.lock_snapshot = only_ours


def _own_short_lock(w, vid):
    """CPC가 만든 백업이라도 걸린 잠금이 모자라면(누가 줄였거나 나이 기준을 늘린 경우) 새로 떠야 한다."""
    _short_lock(w, vid)
    w.fake._resources[w.fake.list_snapshots(vid)[0].id].tags["cleanup-request-id"] = "bk-old"


@pytest.mark.parametrize("seed", [_short_lock, _own_short_lock, _out_of_scope])
def test_a_backup_that_cannot_be_locked_is_replaced_once(seed):
    w = World()
    vid = _volume(w)
    seed(w, vid)
    [old] = w.fake.list_snapshots(vid)
    before = w.fake.snapshot_lock(old.id)
    outcome, channel, audit = _run(w, vid)
    assert outcome == ("EXECUTED", "ok") and len(channel.sent) == 1
    new = [s for s in w.fake.list_snapshots(vid) if s.id != old.id]
    assert len(new) == 1 and w.fake.snapshot_lock(new[0].id) is not None and w.fake.snapshot_lock(old.id) == before
    assert [e["code"] for e in audit.entries if e["event"] == "intent"].count("backup_snapshot") == 1


def test_mcp_replaces_a_backup_that_cannot_be_locked_when_asked_to_prepare_again():
    ms, w, vid, session = _mcp()
    _short_lock(w, vid)
    assert ms._tool_request_approval(session, vid)["code"] == "restore_pending"
    ms._tool_prepare_backup(session, vid)
    assert ms._tool_request_approval(session, vid)["status"] == "PENDING_HUMAN_APPROVAL" and len(w.fake.list_snapshots(vid)) == 2


def test_the_web_replaces_a_backup_that_cannot_be_locked_before_approval():
    backend, session, by_kind = _web(lambda: False)
    fake, volume = session.cloud._inner, by_kind["volume"].resource_id
    sid = fake.seed_snapshot(volume, age=timedelta(hours=1), tags={"env": "test"})
    fake._locks[sid] = SnapshotLock("governance", session.pipeline.clock.now() + timedelta(days=3))
    backend.backup("p1")
    assert session.backup == "done" and len(fake.list_snapshots(volume)) == 2
    backend.submit("p1", "approve", True, "initial")
    assert session.results[volume].outcome == "EXECUTED" and len(fake.list_snapshots(volume)) == 2     # 승인 뒤에는 새로 뜨지 않는다


@pytest.mark.parametrize("method", ["lock_snapshot", "snapshot_lock"])
def test_retrying_does_not_pile_up_snapshots_when_locking_is_impossible(method):
    """권한이 아예 없거나 상태를 읽지 못하면 새로 떠도 소용없다 — 다시 실행해도 스냅샷이 늘지 않는다."""
    w = World()
    vid = _volume(w)
    w.fake.seed_snapshot(vid, age=timedelta(hours=1), tags={"env": "test"})
    w.cloud.inject(method, "fail_before", times=99)
    counts = []
    for _ in range(3):
        assert _run(w, vid)[0][0] == "HELD"
        counts.append(len(w.fake.list_snapshots(vid)))
    assert counts == ([2, 2, 2] if method == "lock_snapshot" else [1, 1, 1])             # 사람이 만든 백업이면 한 번만 새로 떠 본다


def test_clouds_without_ebs_snapshot_locks_are_switched_off():
    assert AWS.backup_lock and not GCP.backup_lock and not NCP.backup_lock


def test_the_flow_does_not_lock_on_a_cloud_that_is_switched_off():
    w = World()
    vid = _volume(w)
    assert _run(w, vid, profile=replace(AWS, backup_lock=False))[0] == ("EXECUTED", "ok")
    assert not {"lock_snapshot", "snapshot_lock"} & set(w.cloud.calls)
