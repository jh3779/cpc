"""종료·중지·삭제 보호 설정(D-099 3번, 2026-12-06(일)): 보호를 켠 자원은 **보존**한다 — CPC는 보호를 켜지도 풀지도 않는다.

- 서버의 종료 보호(`DisableApiTermination`)가 켜져 있으면 삭제를 보류하고(`protected_from_termination`), DB의 삭제 보호(`DeletionProtection`)도 같다(`protected_from_deletion`).
- 보호 상태를 **모르면**(읽지 못함) 삭제는 보류한다(`protection_unknown`). 중지는 서버의 중지 보호(`DisableApiStop`)가 켜진 것이 **확인될 때만** 거른다(`protected_from_stop`).
- 보호 확인은 승인·백업 **앞**에서 한다(보호된 자원을 위해 스냅샷·복원 검사 비용을 들이지 않는다). 승인 뒤에 보호가 켜져 서비스가 호출을 거부하면
  「아무 일도 없었다」(`NotPermitted`)로 분류해 선점을 풀고 거부한다.

고치기 전에는 보호를 켠 서버도 삭제 게이트를 통과했고(보호 설정을 읽는 곳이 없었다), 클라우드가 거부하면 분류되지 않은 예외로 새어 나왔다.
"""
import json
from datetime import datetime, timedelta, timezone

import pytest

from server_guard.audit import AuditLog
from server_guard.backup import BackupVerifier
from server_guard.executor import IntentLog, execute_delete, execute_stop_traced, stop_denial
from server_guard.gate import Ledger, Verdict, evaluate_delete
from server_guard.model import DbInstance, Instance, Volume
from server_guard.pipeline import Item, Pipeline, ScriptedChannel
from server_guard.port import AccessDenied, CloudUnavailable, NotPermitted
from server_guard.safety_nets import protection_hold

from conftest import World

EXPIRED = {"env": "test", "expires": "2000-01-01"}
NOW = datetime(2026, 12, 6, tzinfo=timezone.utc)


class One:
    """제안 하나만 내는 제안자(조치와 종류를 고른다)."""
    def __init__(self, rid, kind, action="delete"): self.rid, self.kind, self.action = rid, kind, action

    def propose(self, cloud, now, active):
        return [Item(self.rid, self.kind, "cleanup", self.action, "expired", (("tags.expires", "2000-01-01"),))]


def judge(w, approval, rid, **kw):
    d = evaluate_delete(cloud=w.cloud, ledger=w.ledger, **w.gate(approval, rid, "delete"), **kw)
    return d.verdict, d.code


def stopped_server(w, tags=None):
    """멈춘 서버와 그 볼륨(함께 지워짐)·증명 태그가 붙은 검증된 백업."""
    iid, vid = w.instance_with_volume(tags=tags, root=True)
    w.backup(vid)
    return iid, vid


def pipeline(w, rid, kind, action="delete", audit=None):
    audit = audit if audit is not None else AuditLog(w.clock.now)
    return Pipeline(cloud=w.cloud, clock=w.clock, channel=ScriptedChannel(w.clock, {rid: (1, "approve", "owner")}),
                    audit=audit, verifier=BackupVerifier(w.cloud, w.clock.now), proposer=One(rid, kind, action)), audit


def outcome(pl, rid):
    return {r.resource_id: (r.outcome, r.code) for r in pl.run()}[rid]


def asked(audit):
    return [e for e in audit.entries if e["event"] == "owner_asked"]


# ---------------------------------------------------------------- 순수 판정
@pytest.mark.parametrize("res, action, expected", [
    (Instance(id="i-1", tags={}, created_at=NOW, termination_protection=True), "delete", "protected_from_termination"),
    (Instance(id="i-1", tags={}, created_at=NOW, termination_protection=False), "delete", None),
    (Instance(id="i-1", tags={}, created_at=NOW, termination_protection=None), "delete", "protection_unknown"),
    (Instance(id="i-1", tags={}, created_at=NOW, termination_protection="yes"), "delete", "protection_unknown"),      # 불리언이 아닌 값은 읽은 것이 아니다
    (Instance(id="i-1", tags={}, created_at=NOW, termination_protection=False, stop_protection=True), "delete", None),  # 중지 보호는 삭제와 별개
    (DbInstance(id="db", tags={}, created_at=NOW, deletion_protection=True), "delete", "protected_from_deletion"),
    (DbInstance(id="db", tags={}, created_at=NOW, deletion_protection=False), "delete", None),
    (DbInstance(id="db", tags={}, created_at=NOW, deletion_protection=None), "delete", "protection_unknown"),
    (Instance(id="i-1", tags={}, created_at=NOW, stop_protection=True), "stop", "protected_from_stop"),
    (Instance(id="i-1", tags={}, created_at=NOW, stop_protection=False), "stop", None),
    (Instance(id="i-1", tags={}, created_at=NOW, stop_protection=None), "stop", None),                                # 중지는 모르면 시도한다(클라우드가 거부한다)
    (Instance(id="i-1", tags={}, created_at=NOW, termination_protection=True), "stop", None),                         # 종료 보호는 중지를 막지 않는다
    (Volume(id="vol-1", tags={}, created_at=NOW), "delete", None),                                                    # 보호 개념이 없는 종류
])
def test_protection_hold_is_a_pure_judgement(res, action, expected):
    assert protection_hold(res, action) == expected


# ---------------------------------------------------------------- 모델·모의 클라우드의 기본값
def test_an_unread_protection_is_unknown_in_the_model_and_the_fake_says_unprotected():
    assert Instance(id="i-x", tags={}, created_at=NOW).termination_protection is None
    assert Instance(id="i-x", tags={}, created_at=NOW).stop_protection is None
    assert DbInstance(id="db", tags={}, created_at=NOW).deletion_protection is None
    w = World()
    iid = w.fake.add_instance(tags={"env": "test"})
    db = w.fake.add_db_instance("db1", tags={"env": "test"})
    assert (w.cloud.get(iid).termination_protection, w.cloud.get(iid).stop_protection) == (False, False)
    assert w.cloud.get(db).deletion_protection is False


def test_the_fake_refuses_stop_and_delete_of_a_protected_resource_like_the_service_does():
    w = World()
    iid = w.fake.add_instance(tags={"env": "test"}, stopped_ago=timedelta(days=2))
    w.fake.protect(iid, termination_protection=True)
    with pytest.raises(NotPermitted):
        w.fake.delete(iid)
    assert w.fake.get(iid).state == "stopped"                      # 아무 일도 없었다
    running = w.fake.add_instance(tags={"env": "test"})
    w.fake.protect(running, stop_protection=True)
    with pytest.raises(NotPermitted):
        w.fake.stop(running)
    assert w.fake.get(running).state == "running"
    db = w.fake.add_db_instance("db1", tags={"env": "test"})
    w.fake.protect(db, deletion_protection=True)
    with pytest.raises(NotPermitted):
        w.fake.delete(db)


# ---------------------------------------------------------------- 삭제 게이트
def test_an_unprotected_server_is_still_deleted():
    w = World()
    iid, _ = stopped_server(w)
    assert judge(w, w.approval(iid), iid) == (Verdict.ALLOW, "ok")


@pytest.mark.parametrize("flag, expected", [(True, "protected_from_termination"), (None, "protection_unknown")])
def test_the_gate_holds_a_server_that_is_protected_or_whose_protection_is_unknown(flag, expected):
    w = World()
    iid, _ = stopped_server(w)
    w.fake.protect(iid, termination_protection=flag)
    assert judge(w, w.approval(iid), iid) == (Verdict.HOLD, expected)


def test_stop_protection_alone_does_not_block_deleting_a_stopped_server():
    w = World()
    iid, _ = stopped_server(w)
    w.fake.protect(iid, stop_protection=True)
    assert judge(w, w.approval(iid), iid) == (Verdict.ALLOW, "ok")


def test_the_gate_holds_a_protected_server_before_looking_at_anything_else():
    """보호는 다른 어떤 조건보다 먼저 본다 — 백업이 없어도 이유는 보호다(백업·승인을 만들 필요가 없다는 신호)."""
    w = World()
    iid, _ = w.instance_with_volume(root=True)                       # 백업 없음
    w.fake.protect(iid, termination_protection=True)
    assert judge(w, w.approval(iid), iid) == (Verdict.HOLD, "protected_from_termination")


@pytest.mark.parametrize("flag, expected", [(False, None), (True, "protected_from_deletion"), (None, "protection_unknown")])
def test_the_gate_follows_the_deletion_protection_of_a_database(flag, expected):
    w = World()
    db = w.fake.add_db_instance("db1", tags={"env": "test"})
    w.db_backup(db)
    w.fake.protect(db, deletion_protection=flag)
    verdict, code = judge(w, w.approval(db), db, required_depth="shallow")
    if expected is None:
        assert (verdict, code) == (Verdict.ALLOW, "ok")
    else:
        assert (verdict, code) == (Verdict.HOLD, expected)


# ---------------------------------------------------------------- 파이프라인: 백업도 승인도 만들지 않는다
@pytest.mark.parametrize("flag, expected", [(True, "protected_from_termination"), (None, "protection_unknown")])
def test_the_pipeline_neither_backs_up_nor_asks_about_a_protected_server(flag, expected):
    w = World()
    iid, vid = w.instance_with_volume(tags=EXPIRED, root=True)
    w.fake.protect(iid, termination_protection=flag)
    pl, audit = pipeline(w, iid, "instance")
    assert outcome(pl, iid) == ("HELD", expected)
    assert w.fake.list_snapshots(vid) == [] and asked(audit) == []


def test_the_pipeline_neither_backs_up_nor_asks_about_a_database_with_deletion_protection():
    w = World()
    db = w.fake.add_db_instance("db1", tags=EXPIRED)
    w.fake.protect(db, deletion_protection=True)
    pl, audit = pipeline(w, db, "db_instance")
    assert outcome(pl, db) == ("HELD", "protected_from_deletion")
    assert asked(audit) == [] and w.fake.list_db_snapshots(db) == []


def test_the_pipeline_does_not_ask_about_stopping_a_server_with_stop_protection():
    w = World()
    iid = w.fake.add_instance(tags=EXPIRED, last_activity_ago=timedelta(days=2))
    w.fake.protect(iid, stop_protection=True)
    pl, audit = pipeline(w, iid, "instance", action="stop")
    assert outcome(pl, iid) == ("HELD", "protected_from_stop")
    assert asked(audit) == [] and w.fake.get(iid).state == "running"


def test_the_pipeline_still_asks_about_stopping_an_unprotected_server():
    w = World()
    iid = w.fake.add_instance(tags=EXPIRED, last_activity_ago=timedelta(days=2))
    pl, audit = pipeline(w, iid, "instance", action="stop")
    assert outcome(pl, iid) != ("HELD", "protected_from_stop") and len(asked(audit)) == 1


# ---------------------------------------------------------------- LangGraph·MCP: 같은 사전 보류
@pytest.mark.parametrize("action, flag_name, code", [("delete", "termination_protection", "protected_from_termination"),
                                                      ("stop", "stop_protection", "protected_from_stop")])
def test_the_graph_flow_holds_a_protected_server_without_backup_or_approval(tmp_path, action, flag_name, code):
    pytest.importorskip("langgraph")
    from server_guard.graph import GuardRuntime, run_to_completion
    w = World()
    if action == "delete":
        iid, vid = w.instance_with_volume(tags=EXPIRED, root=True)
    else:
        iid, vid = w.fake.add_instance(tags=EXPIRED, last_activity_ago=timedelta(days=2)), None
    w.fake.protect(iid, **{flag_name: True})
    rt = GuardRuntime(w.cloud, w.clock, ScriptedChannel(w.clock, {iid: (1, "approve", "owner")}), proposer=One(iid, "instance", action))
    out = run_to_completion(rt, tmp_path / "ck.pkl", restart_each_interrupt=True)
    assert [(r["outcome"], r["code"]) for r in out["state"]["results"]] == [("HELD", code)] and out["payloads"] == []
    if vid:
        assert w.fake.list_snapshots(vid) == []


@pytest.mark.parametrize("action, flag_name, code", [("delete", "termination_protection", "protected_from_termination"),
                                                      ("stop", "stop_protection", "protected_from_stop")])
def test_the_mcp_flow_holds_a_protected_server_without_backup_or_approval(action, flag_name, code):
    pytest.importorskip("mcp")
    from server_guard.mcp_server import GuardSession, _tool_prepare_backup, _tool_request_approval
    w = World()
    if action == "delete":
        iid, vid = w.instance_with_volume(tags=EXPIRED, root=True)
    else:
        iid, vid = w.fake.add_instance(tags=EXPIRED, last_activity_ago=timedelta(days=2)), None
    w.fake.protect(iid, **{flag_name: True})
    session = GuardSession(world=(w.clock, w.fake, w.cloud, {}))
    session.proposals[iid] = One(iid, "instance", action).propose(None, None, set())[0]
    held = {"status": "HELD", "code": code}
    assert _tool_request_approval(session, iid) == held and session.requests == {}
    if action == "delete":
        assert _tool_prepare_backup(session, iid) == held and w.fake.list_snapshots(vid) == []


# ---------------------------------------------------------------- 중지 직전 재확인(승인 뒤 보호가 켜진 경우)
def stop_check(w, iid):
    return stop_denial(w.cloud, resource_id=iid, approver="owner", approvers=frozenset({"owner"}), req_resource_id=iid, req_action="stop",
                       issued_at=w.clock.now(), expires_at=w.clock.now() + timedelta(hours=1), now=w.clock.now())


def test_the_stop_recheck_refuses_a_server_whose_stop_protection_was_turned_on_after_approval():
    w = World()
    iid = w.fake.add_instance(tags={"env": "test"}, last_activity_ago=timedelta(days=2))
    w.fake.protect(iid, stop_protection=True)
    assert stop_check(w, iid) == "protected_from_stop"


def test_the_stop_recheck_does_not_refuse_when_stop_protection_is_unknown():
    w = World()
    iid = w.fake.add_instance(tags={"env": "test"}, last_activity_ago=timedelta(days=2))
    w.fake.protect(iid, stop_protection=None)
    assert stop_check(w, iid) != "protected_from_stop"


# ---------------------------------------------------------------- 실행기: 거부된 호출은 「아무 일도 없었다」
def test_a_refused_stop_is_denied_without_counting_as_requested():
    w = World()
    iid = w.fake.add_instance(tags={"env": "test"})
    w.fake.protect(iid, stop_protection=True)
    call = execute_stop_traced(w.cloud, iid)
    assert (call.outcome, call.called) == ("DENIED", False)


def test_a_delete_refused_by_the_service_releases_the_claim_and_is_denied(monkeypatch):
    """게이트를 통과한 뒤 클라우드가 호출을 거부하면(승인 뒤에 보호가 켜진 경우) 분류되지 않은 예외로 새지 않고 선점을 풀어 거부한다."""
    w = World()
    iid, _ = stopped_server(w)
    approval = w.approval(iid)
    monkeypatch.setattr(w.fake, "delete", lambda *a, **k: (_ for _ in ()).throw(NotPermitted("OperationNotPermitted")))
    intents, audit = IntentLog(), AuditLog(w.clock.now)
    res = execute_delete(cloud=w.cloud, ledger=Ledger(), intents=intents, audit=audit, **w.gate(approval, iid, "delete"))
    assert res.status == "DENIED" and res.decision.code == "not_permitted"
    assert intents.claim(approval.request_id, "delete", iid, None) is True        # 선점이 풀렸다 — 같은 승인으로 다시 시도할 수 있다
    assert [e for e in audit.entries if e["event"] == "executed"] == []


# ---------------------------------------------------------------- 중지 결과의 감사 이벤트(#296 자동 리뷰): 거부는 「결과 불명」이 아니다
STOP_EVENTS = ("stopped", "denied", "unknown")


def stop_events(entries, rid):
    return [e["event"] for e in entries if e.get("resource_id") == rid and e["event"] in STOP_EVENTS]


def failing_stop(raises):
    def stop(*a, **k):
        raise raises
    return stop


STOP_CASES = [
    (None, "stopped"),
    (NotPermitted("OperationNotPermitted"), "denied"),             # 서비스가 거부했다 — 서버 상태는 바뀌지 않았다
    (AccessDenied("UnauthorizedOperation"), "denied"),             # 권한이 막았다 — 마찬가지
    (CloudUnavailable("connect_failed"), "unknown"),               # 요청이 닿았는지 모른다 — 결과 불명
]


@pytest.mark.parametrize("raises, event", STOP_CASES)
def test_the_pipeline_records_a_stop_result_as_the_matching_audit_event(monkeypatch, raises, event):
    w = World()
    iid = w.fake.add_instance(tags=EXPIRED, last_activity_ago=timedelta(days=2))
    if raises is not None:
        monkeypatch.setattr(w.fake, "stop", failing_stop(raises))
    pl, audit = pipeline(w, iid, "instance", action="stop")
    pl.run()
    assert stop_events(audit.entries, iid) == [event], [(e["event"], e.get("code")) for e in audit.entries if e.get("resource_id") == iid]


@pytest.mark.parametrize("raises, event", STOP_CASES)
def test_the_graph_flow_records_a_stop_result_as_the_matching_audit_event(tmp_path, monkeypatch, raises, event):
    pytest.importorskip("langgraph")
    from server_guard.graph import GuardRuntime, run_to_completion
    w = World()
    iid = w.fake.add_instance(tags=EXPIRED, last_activity_ago=timedelta(days=2))
    if raises is not None:
        monkeypatch.setattr(w.fake, "stop", failing_stop(raises))
    rt = GuardRuntime(w.cloud, w.clock, ScriptedChannel(w.clock, {iid: (1, "approve", "owner")}), proposer=One(iid, "instance", "stop"))
    out = run_to_completion(rt, tmp_path / "ck.pkl", restart_each_interrupt=True)
    entries = [json.loads(e) if isinstance(e, str) else e for e in out["state"]["agent"]["audit"]]       # 그래프 상태에는 감사 항목이 직렬화돼 있다
    assert stop_events(entries, iid) == [event]


@pytest.mark.parametrize("raises, event", STOP_CASES)
def test_the_mcp_flow_records_a_stop_result_as_the_matching_audit_event(monkeypatch, raises, event):
    pytest.importorskip("mcp")
    from server_guard.mcp_server import GuardSession, _tool_execute_stop, _tool_propose_cleanup, _tool_request_approval, _tool_submit_approval
    from test_mcp_langgraph import ids_of
    s = GuardSession()
    iid = ids_of(s.names)["①"]                                       # 기본 세계의 방치 서버(제안은 중지)
    assert (iid, "stop") in {(i["resource_id"], i["action"]) for i in _tool_propose_cleanup(s, "")["items"]}
    req = _tool_request_approval(s, iid)
    assert req["status"] == "PENDING_HUMAN_APPROVAL", req
    assert _tool_submit_approval(s, req["request_id"], "approve", "owner", s.approver_credentials["owner"])["status"] == "approved"
    if raises is not None:
        monkeypatch.setattr(s.fake, "stop", failing_stop(raises))
    _tool_execute_stop(s, iid, req["request_id"])
    assert stop_events(s.audit.entries, iid) == [event]


# ---------------------------------------------------------------- 삭제 호출의 결과를 모르면 선점을 유지하고 결과 불명으로 기록한다
def test_a_delete_whose_refusal_cannot_be_confirmed_is_unknown_and_keeps_the_claim(monkeypatch):
    w = World()
    iid, _ = stopped_server(w)
    approval = w.approval(iid)
    monkeypatch.setattr(w.fake, "delete", lambda *a, **k: (_ for _ in ()).throw(CloudUnavailable("db_protection_unverified")))
    intents, audit = IntentLog(), AuditLog(w.clock.now)
    res = execute_delete(cloud=w.cloud, ledger=Ledger(), intents=intents, audit=audit, **w.gate(approval, iid, "delete"))
    assert res.status == "UNKNOWN"
    assert intents.claim(approval.request_id, "delete", iid, None) is False        # 호출이 어떻게 됐는지 모르므로 선점을 풀지 않는다
    assert [e["event"] for e in audit.entries if e["event"] in ("unknown", "executed")] == ["unknown"]


def test_ops_stop_final_recheck_requires_the_selected_plan():
    w = World()
    iid = w.fake.add_instance(tags={"env": "test", "provision-id": "plan-b"}, last_activity_ago=timedelta(days=2))
    result = stop_denial(w.cloud, resource_id=iid, approver="owner", approvers=frozenset({"owner"}),
                         req_resource_id=iid, req_action="stop", issued_at=w.clock.now(),
                         expires_at=w.clock.now() + timedelta(hours=1), now=w.clock.now(),
                         expected_plan_id="plan-a")
    assert result == "out_of_scope"
    assert w.cloud.calls.get("stop", 0) == 0
