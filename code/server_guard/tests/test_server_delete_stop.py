"""서버 삭제는 「승인할 때와 실행할 때 모두 멈춰 있고, 그 사이에 켠 적이 없고, 멈춘 것을 확인한 뒤에 뜬 백업이 있을 때」만 허용한다(D-099 ①~④).

고치기 전에는 가짜 클라우드에서 아래 상황(승인 뒤 켰다 끔 · 지표가 늦은 사용 · 승인 뒤 접속 · 백업 뒤의 사용)이 모두 삭제 허용됐다.
백업이 「멈춘 뒤」임은 CloudTrail의 중지 기록과 스냅샷 태그 **둘 다**로 증명한다(2026-12-06(일) 소유자 선택).
"""
from datetime import timedelta

import pytest

from server_guard.audit import AuditLog
from server_guard.backup import BackupVerifier
from server_guard.executor import IntentLog, execute_delete
from server_guard.gate import Verdict, evaluate_delete
from server_guard.pipeline import Item, Pipeline, ScriptedChannel
from server_guard.port import AccessDenied
from server_guard.provision_expiry import ExpiryProposer
from server_guard.stop_proof import STARTED_TAG, stop_proof_tags

from conftest import MANIFEST, World


def stopped_world(**over):
    w = World()
    iid, vid = w.instance_with_volume(**over)
    w.backup(vid)
    return w, iid, vid


def judge(w, approval, rid):
    d = evaluate_delete(cloud=w.cloud, ledger=w.ledger, **w.gate(approval, rid, "delete"))
    return d.verdict, d.code


def test_a_server_stopped_throughout_with_a_proven_backup_is_allowed():
    w, iid, _ = stopped_world()
    assert judge(w, w.approval(iid), iid) == (Verdict.ALLOW, "ok")


@pytest.mark.parametrize("state", ["running", "pending", "stopping", ""])
def test_a_server_that_is_not_stopped_is_held(state):
    w, iid, _ = stopped_world()
    ap = w.approval(iid)
    w.fake._resources[iid].state = state
    assert judge(w, ap, iid) == (Verdict.HOLD, "server_not_stopped")


def test_an_approval_made_while_the_server_ran_never_deletes_it():
    w = World()
    iid, vid = w.instance_with_volume(stopped_ago=None)
    ap = w.approval(iid)                                            # 실행 중에 받은 승인
    w.fake.stop(iid)
    w.backup(vid)
    assert judge(w, ap, iid) == (Verdict.DENY, "not_stopped_at_approval")


def test_a_server_started_and_stopped_again_after_approval_is_denied():
    w, iid, _ = stopped_world()
    ap = w.approval(iid)
    w.clock.advance(timedelta(minutes=5)); w.fake.start(iid)
    w.clock.advance(timedelta(minutes=20)); w.fake.stop(iid)
    w.fake._resources[iid].last_activity_at = None                  # 실제 AWS 어댑터는 멈춘 서버의 활동 시각을 비운다
    assert judge(w, ap, iid) == (Verdict.DENY, "activity_after_approval")


def test_a_server_whose_start_time_is_unknown_is_held():
    w, iid, _ = stopped_world()
    ap = w.approval(iid)
    w.fake._resources[iid].last_started_at = None
    assert judge(w, ap, iid) == (Verdict.HOLD, "start_time_unknown")


def test_access_after_approval_is_denied_and_an_unreadable_record_holds(monkeypatch):
    w, iid, _ = stopped_world()
    ap = w.approval(iid)
    w.clock.advance(timedelta(minutes=5)); w.fake._event("StartSession", iid, "someone")
    assert judge(w, ap, iid) == (Verdict.DENY, "activity_after_approval")
    w2, iid2, _ = stopped_world()
    def denied(*a, **k):
        raise AccessDenied("no")
    monkeypatch.setattr(w2.fake, "access_events", denied)
    assert judge(w2, w2.approval(iid2), iid2) == (Verdict.HOLD, "activity_unknown")


def test_a_shutdown_without_a_stop_record_is_held():
    w, iid, _ = stopped_world()
    w.fake._events[:] = [e for e in w.fake._events if e.name != "StopInstances"]      # 서버 안에서 끈 경우
    assert judge(w, w.approval(iid), iid) == (Verdict.HOLD, "stop_record_missing")


def test_an_unreadable_stop_record_is_held(monkeypatch):
    w, iid, _ = stopped_world()
    def denied(*a, **k):
        raise AccessDenied("no")
    monkeypatch.setattr(w.fake, "stop_events", denied)
    assert judge(w, w.approval(iid), iid) == (Verdict.HOLD, "collection_failed")


def test_a_backup_without_the_stop_tags_is_held():
    w = World()
    iid, vid = w.instance_with_volume()
    w.fake.seed_snapshot(vid, age=timedelta(hours=1)); w.verifier.request(vid); w.clock.advance(timedelta(minutes=21))
    assert judge(w, w.approval(iid), iid) == (Verdict.HOLD, "backup_not_after_stop")


def test_a_tagged_backup_taken_before_the_stop_record_is_held():
    w = World()
    iid, vid = w.instance_with_volume(stopped_ago=timedelta(hours=2))
    inst = w.fake._resources[iid]
    w.fake.seed_snapshot(vid, age=timedelta(hours=3), tags=stop_proof_tags(inst))     # 태그가 있어도 중지 기록보다 먼저 뜬 것
    w.verifier.request(vid); w.clock.advance(timedelta(minutes=21))
    assert judge(w, w.approval(iid), iid) == (Verdict.HOLD, "backup_not_after_stop")


def test_a_backup_tagged_for_an_earlier_start_is_held():
    w, iid, vid = stopped_world()
    w.clock.advance(timedelta(minutes=5)); w.fake.start(iid)
    w.clock.advance(timedelta(minutes=20)); w.fake.stop(iid)
    assert judge(w, w.approval(iid), iid) == (Verdict.HOLD, "backup_not_after_stop")   # 새 승인이어도 지난 기동의 백업은 아니다
    snap = max(w.fake.list_snapshots(vid), key=lambda s: s.created_at)
    assert snap.tags[STARTED_TAG] != w.fake._resources[iid].last_started_at.isoformat()


def test_a_held_server_delete_calls_nothing_and_keeps_the_approval():
    w, iid, _ = stopped_world()
    w.fake._events[:] = [e for e in w.fake._events if e.name != "StopInstances"]
    ap, intents = w.approval(iid), IntentLog()
    res = execute_delete(cloud=w.cloud, ledger=w.ledger, intents=intents, **w.gate(ap, iid, "delete"))
    assert res.status == "HELD" and ap.request_id not in w.ledger.spent
    assert iid in {r.id for r in w.fake.list_inventory(["instance"])}


def expired(w, **over):
    iid, vid = w.instance_with_volume(tags={"env": "test", "expires": "2000-01-01"}, **over)
    return iid, vid


def pipeline(w, ids, audit):
    return Pipeline(cloud=w.cloud, clock=w.clock, channel=ScriptedChannel(w.clock, {r: (1, "approve", "owner") for r in ids}),
                    audit=audit, verifier=BackupVerifier(w.cloud, w.clock.now), proposer=ExpiryProposer())


def test_an_expired_running_server_is_stopped_first_and_deleted_on_a_later_run():
    w = World()
    iid, vid = expired(w, stopped_ago=None)
    audit = AuditLog(w.clock.now)
    first = {r.resource_id: (r.action, r.outcome) for r in pipeline(w, [iid, vid], audit).run()}
    assert first[iid] == ("stop", "EXECUTED"), first
    assert w.fake._resources[iid].state == "stopped" and iid in {r.id for r in w.fake.list_inventory(["instance"])}
    w.clock.advance(timedelta(minutes=30))
    second = {r.resource_id: (r.action, r.outcome, r.code) for r in pipeline(w, [iid, vid], audit).run()}
    assert second[iid][:2] == ("delete", "EXECUTED"), second
    assert iid not in {r.id for r in w.fake.list_inventory(["instance"])}


def test_the_pipeline_neither_backs_up_nor_asks_for_a_running_server_delete():
    w = World()
    iid, vid = expired(w, stopped_ago=None)
    audit = AuditLog(w.clock.now)
    pl = pipeline(w, [iid], audit); pl.proposer = OneServerDelete(iid)
    out = {r.resource_id: (r.outcome, r.code) for r in pl.run()}
    assert out[iid] == ("HELD", "server_not_stopped"), out
    assert w.fake.list_snapshots(vid) == [] and [e for e in audit.entries if e["event"] == "owner_asked"] == []


def test_the_pipeline_takes_a_proven_backup_of_a_stopped_server_before_asking():
    w = World()
    iid, vid = expired(w)
    audit = AuditLog(w.clock.now)
    out = {r.resource_id: (r.outcome, r.code) for r in pipeline(w, [iid], audit).run()}
    assert out[iid] == ("EXECUTED", "ok"), out
    snap = max(w.fake.list_snapshots(vid), key=lambda s: s.created_at)
    assert STARTED_TAG in snap.tags


# ---------------------------------------------------------------- 흐름의 반례
def test_prior_consent_never_stops_an_expired_server_without_an_answer():
    """만료 서버의 중지는 삭제로 가는 첫 단계라 명시 승인을 받는다 — 무응답 자동 중지(사전 동의)를 쓰지 않는다."""
    w = World()
    iid, vid = expired(w, stopped_ago=None)
    pl = pipeline(w, [], AuditLog(w.clock.now)); pl.auto_stop_on_timeout = True
    out = {r.resource_id: (r.outcome, r.code) for r in pl.run()}
    assert out[iid] == ("NO_RESPONSE_HELD", "no_response"), out
    assert w.fake._resources[iid].state == "running"


def test_a_server_without_a_stop_record_gets_no_backup_and_no_question():
    w = World()
    iid, vid = expired(w)
    w.fake._events[:] = [e for e in w.fake._events if e.name != "StopInstances"]
    audit = AuditLog(w.clock.now)
    pl = pipeline(w, [iid], audit); pl.proposer = OneServerDelete(iid)          # 붙은 볼륨의 만료 제안은 따로라 서버 항목만 본다
    out = {r.resource_id: (r.outcome, r.code) for r in pl.run()}
    assert out[iid] == ("HELD", "stop_record_missing"), out
    assert w.fake.list_snapshots(vid) == [] and [e for e in audit.entries if e["resource_id"] == iid and e["event"] == "owner_asked"] == []


@pytest.mark.parametrize("old_request_id", ["earlier-run", "bk-1"])      # 두 번째는 메모리 접두어로 돈 지난 실행의 ID와 겹치는 경우
def test_an_older_unproven_backup_is_replaced_by_one_taken_after_the_stop(old_request_id):
    w = World()
    iid, vid = expired(w)
    old = w.fake.seed_snapshot(vid, age=timedelta(days=3), tags={"env": "test", "cleanup-request-id": old_request_id})
    out = {r.resource_id: (r.outcome, r.code) for r in pipeline(w, [iid], AuditLog(w.clock.now)).run()}
    assert out[iid] == ("EXECUTED", "ok"), out
    new = [s for s in w.fake.list_snapshots(vid) if s.id != old]
    assert len(new) == 1 and STARTED_TAG in new[0].tags


def test_a_server_started_while_its_backup_is_checked_is_not_asked_about(monkeypatch):
    w = World()
    iid, vid = expired(w)
    real = w.fake.start_restore_check
    def start_then_check(snapshot_id):
        w.fake.start(iid)
        return real(snapshot_id)
    monkeypatch.setattr(w.fake, "start_restore_check", start_then_check)
    audit = AuditLog(w.clock.now)
    out = {r.resource_id: (r.outcome, r.code) for r in pipeline(w, [iid], audit).run()}
    assert out[iid] == ("HELD", "server_not_stopped"), out
    assert [e for e in audit.entries if e["resource_id"] == iid and e["event"] == "owner_asked"] == []


def test_a_server_that_disappears_while_expiry_is_proposed_is_asked_about(monkeypatch):
    w = World()
    iid, vid = expired(w)
    from server_guard.port import NotFound
    real = w.fake.get
    def gone(rid, *a, **k):
        if rid == iid:
            raise NotFound(rid)
        return real(rid, *a, **k)
    monkeypatch.setattr(w.fake, "get", gone)
    items = {i.resource_id: (i.label, i.action, i.reason) for i in ExpiryProposer().propose(w.cloud, w.clock.now(), set())}
    assert items[iid] == ("ask_owner", "none", "expired_server_state_unsettled"), items


class OneServerDelete:
    def __init__(self, rid): self.rid = rid

    def propose(self, cloud, now, active):
        return [Item(self.rid, "instance", "cleanup", "delete", "expired", (("tags.expires", "2000-01-01"),))]


@pytest.mark.parametrize("stopped_ago, outcome, asked", [(timedelta(days=2), ("EXECUTED", "ok"), 1), (None, ("HELD", "server_not_stopped"), 0)])
def test_the_graph_flow_applies_the_same_server_conditions(tmp_path, stopped_ago, outcome, asked):
    """LangGraph 경로: 승인에 묶인 기동 시각이 체크포인트를 거쳐도 남고, 실행 중 서버는 묻지 않는다."""
    pytest.importorskip("langgraph")
    from server_guard.graph import GuardRuntime, run_to_completion
    w = World()
    iid, vid = expired(w, stopped_ago=stopped_ago)
    rt = GuardRuntime(w.cloud, w.clock, ScriptedChannel(w.clock, {iid: (1, "approve", "owner")}), proposer=OneServerDelete(iid))
    out = run_to_completion(rt, tmp_path / "ck.pkl", restart_each_interrupt=True)
    assert [(r["outcome"], r["code"]) for r in out["state"]["results"]] == [outcome]
    assert len(out["payloads"]) == asked


@pytest.mark.parametrize("stopped_ago", [timedelta(days=2), None])
def test_the_mcp_flow_applies_the_same_server_conditions(stopped_ago):
    pytest.importorskip("mcp")
    from server_guard.mcp_server import GuardSession, _tool_execute_delete, _tool_prepare_backup, _tool_request_approval
    w = World()
    iid, vid = expired(w, stopped_ago=stopped_ago)
    s = GuardSession(world=(w.clock, w.fake, w.cloud, {}))
    s.proposals[iid] = OneServerDelete(iid).propose(None, None, set())[0]
    prepared = _tool_prepare_backup(s, iid)
    asked = _tool_request_approval(s, iid)
    if stopped_ago is None:
        assert prepared == asked == {"status": "HELD", "code": "server_not_stopped"}
        assert w.fake.list_snapshots(vid) == [] and s.requests == {}
        return
    assert prepared["status"] == "PREPARED" and asked["status"] == "PENDING_HUMAN_APPROVAL", (prepared, asked)
    rec = s.requests[asked["request_id"]]
    rec.status, rec.approver = "approved", "owner"                        # 사람의 승인(자격 검사는 test_mcp_langgraph)
    assert _tool_execute_delete(s, iid, asked["request_id"])["outcome"] == "EXECUTED"


# ---------------------------------------------------------------- 백업 증명의 경계(#291 자동 리뷰)
def test_a_server_with_no_volume_to_back_up_is_never_deleted():
    """볼륨이 하나도 보이지 않으면 백업 검사가 돌 대상이 없다 — 「검사 통과」가 아니라 「백업 없음」이다."""
    w = World()
    iid = w.fake.add_instance(tags={"env": "test", "expires": "2000-01-01"}, last_activity_ago=timedelta(days=2),
                              stopped_ago=timedelta(days=2))
    res = execute_delete(cloud=w.cloud, ledger=w.ledger, intents=IntentLog(), **w.gate(w.approval(iid), iid, "delete"))
    assert (res.status, res.decision.code) == ("DENIED", "no_backup")
    assert iid in {r.id for r in w.fake.list_inventory(["instance"])}
    audit = AuditLog(w.clock.now)
    out = {r.resource_id: (r.outcome, r.code) for r in pipeline(w, [iid], audit).run()}
    assert out[iid] == ("HELD", "no_backup"), out
    assert [e for e in audit.entries if e["resource_id"] == iid and e["event"] == "owner_asked"] == []


def test_a_backup_started_at_the_same_instant_as_the_stop_record_is_held():
    """두 시각이 같으면 「중지 뒤」라고 증명되지 않는다."""
    w = World()
    iid, vid = w.instance_with_volume(stopped_ago=timedelta(hours=2))
    stop = w.fake.stop_events(iid, w.fake._resources[iid].last_started_at)[0]
    sid = w.fake.seed_snapshot(vid, age=timedelta(hours=2), tags=stop_proof_tags(w.fake._resources[iid]))
    w.fake._resources[sid].created_at = stop.time
    w.verifier.request(vid); w.clock.advance(timedelta(minutes=21))
    assert judge(w, w.approval(iid), iid) == (Verdict.HOLD, "backup_not_after_stop")
