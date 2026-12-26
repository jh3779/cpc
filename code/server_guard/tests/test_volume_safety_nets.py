"""삭제 안전망(D-099 ⑤ 등): 삭제로 사라지는 볼륨은 **Recycle Bin이 실제로 보관할 때만** 지우고, 백업 뒤에 붙임·뗌 기록이 있으면 보류하고,
지운 뒤에는 남은 것을 다시 확인한다.

고치기 전에는 가짜 클라우드에 보관 규칙이 하나도 없어도, 규칙이 다른 종류·다른 태그·적용 전이어도, 백업 뒤에 볼륨을 붙였다 떼도
삭제 게이트가 모두 `ALLOW`했다.
"""
import json
from datetime import timedelta

import pytest

from server_guard.audit import AuditLog
from server_guard.backup import BackupVerifier
from server_guard.executor import DurableIntentLog, IntentLog, execute_delete, resume
from server_guard.gate import Ledger, Verdict, evaluate_delete
from server_guard.pipeline import Item, Pipeline, ScriptedChannel
from server_guard.port import AccessDenied, CloudUnavailable
from server_guard.safety_nets import plan_delete

from conftest import MANIFEST, World


def judge(w, approval, rid):
    d = evaluate_delete(cloud=w.cloud, ledger=w.ledger, **w.gate(approval, rid, "delete"))
    return d.verdict, d.code


def server(w, *, root=True, tags=None):
    """멈춘 서버 하나와 그 볼륨(`root`면 서버와 함께 지워지는 볼륨)·증명 태그가 붙은 백업."""
    iid, vid = w.instance_with_volume(tags=tags, root=root)
    w.backup(vid)
    return iid, vid


def lone_volume(w, tags=None):
    vid = w.fake.add_volume(tags={"env": "test"} if tags is None else tags, data_manifest=MANIFEST)
    w.backup(vid)
    return vid


# ---------------------------------------------------------------- Recycle Bin: 실제로 보관할 때만
def test_a_server_whose_volume_is_destroyed_with_it_is_deleted_only_when_a_rule_covers_it():
    w = World()
    iid, _ = server(w)
    assert judge(w, w.approval(iid), iid) == (Verdict.ALLOW, "ok")


def test_no_rule_at_all_holds_the_delete_of_a_server_and_of_a_volume():
    w = World(recycle_bin=False)
    iid, _ = server(w)
    vid = lone_volume(w)
    assert judge(w, w.approval(iid), iid) == (Verdict.HOLD, "recycle_bin_not_covering")
    assert judge(w, w.approval(vid), vid) == (Verdict.HOLD, "recycle_bin_not_covering")


def test_a_volume_that_survives_the_server_needs_no_rule():
    w = World(recycle_bin=False)
    iid, _ = server(w, root=False)                                   # 서버를 지워도 볼륨은 남는다
    assert judge(w, w.approval(iid), iid) == (Verdict.ALLOW, "ok")


@pytest.mark.parametrize("rule, expected", [
    (dict(resource_type="EBS_SNAPSHOT"), "recycle_bin_not_covering"),         # 다른 종류의 규칙
    (dict(resource_type="EC2_IMAGE"), "recycle_bin_not_covering"),
    (dict(status="pending"), "recycle_bin_not_covering"),                      # 아직 적용 전
    (dict(tags=[("env", "prod")]), "recycle_bin_not_covering"),                # 다른 태그 범위
    (dict(tags=[("env", "test"), ("team", "x")]), "recycle_bin_not_covering"), # 태그 일부만 맞음 — 보수적으로 안 맞는 것으로 본다
    (dict(exclude_tags=[("env", "test")]), "recycle_bin_not_covering"),        # 이 볼륨이 제외 대상
    (dict(tags=[("env", None)]), "recycle_bin_unknown"),                       # 값 없는 태그 쌍은 범위를 확정하지 못한다
])
def test_a_rule_that_does_not_really_cover_the_volume_holds(rule, expected):
    w = World(recycle_bin=False)
    w.fake.add_recycle_rule(**rule)
    iid, _ = server(w)
    assert judge(w, w.approval(iid), iid) == (Verdict.HOLD, expected)


@pytest.mark.parametrize("rule", [
    dict(),                                                                    # 리전 수준
    dict(tags=[("env", "test")]),                                              # 이 볼륨의 태그 범위
    dict(exclude_tags=[("env", "prod")]),                                      # 제외 대상이 아님
])
def test_a_rule_that_covers_the_volume_allows(rule):
    w = World(recycle_bin=False)
    w.fake.add_recycle_rule(**rule)
    iid, _ = server(w)
    assert judge(w, w.approval(iid), iid) == (Verdict.ALLOW, "ok")


def test_any_covering_rule_is_enough_even_next_to_ones_that_do_not():
    w = World(recycle_bin=False)
    w.fake.add_recycle_rule(status="pending"); w.fake.add_recycle_rule(tags=[("env", "prod")]); w.fake.add_recycle_rule()
    vid = lone_volume(w)
    assert judge(w, w.approval(vid), vid) == (Verdict.ALLOW, "ok")


def test_an_unreadable_rule_list_holds_and_never_allows(monkeypatch):
    w = World()
    iid, _ = server(w)
    for exc in (AccessDenied("rbin"), CloudUnavailable("rbin"), TimeoutError):
        def broken(*_a, _exc=exc, **_k):
            raise _exc
        monkeypatch.setattr(w.fake, "recycle_bin_rules", broken)
        assert judge(w, w.approval(iid), iid) == (Verdict.HOLD, "recycle_bin_unknown"), exc


def test_an_adapter_without_rule_lookup_holds():
    w = World()
    iid, _ = server(w)
    w.fake.recycle_bin_rules = None                                  # 이 클라우드는 보관 규칙을 조회하는 방법이 없다
    assert judge(w, w.approval(iid), iid) == (Verdict.HOLD, "recycle_bin_unknown")


def test_kinds_without_data_to_keep_need_no_rule():
    """로그 그룹·IAM 역할·DB에는 Recycle Bin 조건이 없다(D-099 ⑤)."""
    w = World(recycle_bin=False)
    lg = w.fake.add_log_group("/x/test", tags={"env": "test"})
    role = w.fake.add_role("role-x", tags={"env": "test"})
    db = w.fake.add_db_instance("db-x", tags={"env": "test"})
    w.db_backup(db)
    assert judge(w, w.approval(lg), lg) == (Verdict.ALLOW, "ok")
    assert judge(w, w.approval(role), role) == (Verdict.ALLOW, "ok")
    assert judge(w, w.approval(db), db)[1] not in ("recycle_bin_not_covering", "recycle_bin_unknown")   # DB는 복원 검사 깊이(D-100)로만 판정한다


# ---------------------------------------------------------------- 붙임 기록: 백업 뒤에 바뀌었을 수 있다
def test_a_volume_attached_after_its_backup_is_held():
    w = World()
    vid = lone_volume(w)
    other = w.fake.add_instance(tags={"env": "test"}, stopped_ago=timedelta(days=1))
    w.clock.advance(timedelta(minutes=5)); w.fake.attach_volume(vid, other)
    w.clock.advance(timedelta(minutes=5)); w.fake.detach_volume(vid)
    assert judge(w, w.approval(vid), vid) == (Verdict.HOLD, "attached_after_backup")


def test_a_server_volume_attached_or_detached_after_its_backup_is_held():
    w = World()
    iid, vid = server(w)
    w.clock.advance(timedelta(minutes=5)); w.fake._event("DetachVolume", vid, "human")
    assert judge(w, w.approval(iid), iid) == (Verdict.HOLD, "attached_after_backup")


def test_attach_records_from_before_the_backup_do_not_matter():
    w = World()
    vid = w.fake.add_volume(tags={"env": "test"}, data_manifest=MANIFEST)
    other = w.fake.add_instance(tags={"env": "test"}, stopped_ago=timedelta(days=1))
    w.fake.attach_volume(vid, other); w.clock.advance(timedelta(minutes=5)); w.fake.detach_volume(vid)
    w.clock.advance(timedelta(minutes=5)); w.backup(vid, age=timedelta(0))        # 붙임·뗌보다 **뒤에** 뜬 백업
    assert judge(w, w.approval(vid), vid) == (Verdict.ALLOW, "ok")


def test_a_record_at_the_very_moment_of_the_backup_is_held():
    w = World()
    vid = w.fake.add_volume(tags={"env": "test"}, data_manifest=MANIFEST)
    w.backup(vid, age=timedelta(minutes=30))
    snap = max(w.fake.list_snapshots(vid), key=lambda s: s.created_at)
    w.fake._event("AttachVolume", vid, "human", snap.created_at)
    assert judge(w, w.approval(vid), vid) == (Verdict.HOLD, "attached_after_backup")


def test_other_volumes_attach_records_are_not_counted():
    w = World()
    vid = lone_volume(w)
    stranger = w.fake.add_volume(tags={"env": "test"})
    w.clock.advance(timedelta(minutes=5)); w.fake._event("AttachVolume", stranger, "human")
    assert judge(w, w.approval(vid), vid) == (Verdict.ALLOW, "ok")


@pytest.mark.parametrize("exc", [AccessDenied("ct"), CloudUnavailable("ct")])
def test_an_unreadable_attach_history_holds(monkeypatch, exc):
    w = World()
    vid = lone_volume(w)
    def broken(*_a, **_k):
        raise exc
    monkeypatch.setattr(w.fake, "attach_events", broken)
    assert judge(w, w.approval(vid), vid) == (Verdict.HOLD, "attach_history_unknown")


def test_an_adapter_without_attach_history_holds():
    w = World()
    vid = lone_volume(w)
    w.fake.attach_events = None
    assert judge(w, w.approval(vid), vid) == (Verdict.HOLD, "attach_history_unknown")


# ---------------------------------------------------------------- 파이프라인은 헛수고를 하지 않는다
class OneDelete:
    def __init__(self, rid, kind): self.rid, self.kind = rid, kind

    def propose(self, cloud, now, active):
        return [Item(self.rid, self.kind, "cleanup", "delete", "expired", (("tags.expires", "2000-01-01"),))]


EXPIRED = {"env": "test", "expires": "2000-01-01"}


def pipeline(w, rid, kind, audit):
    return Pipeline(cloud=w.cloud, clock=w.clock, channel=ScriptedChannel(w.clock, {rid: (1, "approve", "owner")}),
                    audit=audit, verifier=BackupVerifier(w.cloud, w.clock.now), proposer=OneDelete(rid, kind))


def test_the_pipeline_neither_backs_up_nor_asks_when_no_rule_would_keep_the_volume():
    w = World(recycle_bin=False)
    iid, vid = w.instance_with_volume(tags=EXPIRED, root=True)
    audit = AuditLog(w.clock.now)
    out = {r.resource_id: (r.outcome, r.code) for r in pipeline(w, iid, "instance", audit).run()}
    assert out[iid] == ("HELD", "recycle_bin_not_covering"), out
    assert w.fake.list_snapshots(vid) == [] and [e for e in audit.entries if e["event"] == "owner_asked"] == []


@pytest.mark.parametrize("period", [
    {}, {"retention_days": 0}, {"retention_days": -1}, {"retention_days": True},
    {"retention_days": "7"}, {"retention_days": 2.5}, {"retention_days": 7, "unit": None},
    {"retention_days": 7, "unit": "HOURS"},
])
def test_unverified_retention_stops_before_backup_and_approval(monkeypatch, period):
    w = World()
    vid = w.fake.add_volume(tags=EXPIRED, data_manifest=MANIFEST)
    rule = dict(resource_type="EBS_VOLUME", status="available", tags=[], exclude_tags=[], unit="DAYS")
    monkeypatch.setattr(w.fake, "recycle_bin_rules", lambda: [rule | period])
    audit = AuditLog(w.clock.now)
    result, = pipeline(w, vid, "volume", audit).run()
    assert (result.outcome, result.code) == ("HELD", "recycle_bin_unknown")
    assert not w.fake.list_snapshots(vid) and not w.cloud.calls.get("delete")
    assert not any(e["event"] == "owner_asked" for e in audit.entries)
    assert not audit.verify()


def test_bad_retention_after_approval_does_not_consume_the_approval(monkeypatch):
    w = World()
    vid = lone_volume(w)
    approval = w.approval(vid)
    valid, = w.fake.recycle_bin_rules()
    monkeypatch.setattr(w.fake, "recycle_bin_rules", lambda: [dict(valid, retention_days=None)])
    audit = AuditLog(w.clock.now)
    out = execute_delete(cloud=w.cloud, ledger=w.ledger, intents=w.intents, audit=audit,
                         **w.gate(approval, vid, "delete"))
    assert (out.status, out.decision.code) == ("HELD", "recycle_bin_unknown")
    assert not w.cloud.calls.get("delete") and not w.ledger.spent and not audit.verify()


def test_only_a_valid_matching_rule_can_supply_retention_days(monkeypatch):
    from server_guard.safety_nets import recycle_bin_coverage

    w = World()
    vid = lone_volume(w)
    valid, = w.fake.recycle_bin_rules()
    rules = [dict(valid, retention_days=99, unit="HOURS"), dict(valid, retention_days="30"), valid]
    monkeypatch.setattr(w.fake, "recycle_bin_rules", lambda: rules)
    assert recycle_bin_coverage(w.cloud, [w.cloud.get(vid)]) == ("covered", 7)
    assert judge(w, w.approval(vid), vid) == (Verdict.ALLOW, "ok")


def test_the_pipeline_deletes_a_volume_when_a_rule_keeps_it():
    w = World()
    vid = w.fake.add_volume(tags=EXPIRED, data_manifest=MANIFEST)
    audit = AuditLog(w.clock.now)
    out = {r.resource_id: (r.outcome, r.code) for r in pipeline(w, vid, "volume", audit).run()}
    assert out[vid] == ("EXECUTED", "ok"), out


def test_the_pipeline_does_not_ask_about_a_volume_attached_after_its_backup():
    w = World()
    vid = w.fake.add_volume(tags=EXPIRED, data_manifest=MANIFEST)
    w.backup(vid)                                                    # 1시간 전 백업(검증 끝)
    other = w.fake.add_instance(tags={"env": "test"}, stopped_ago=timedelta(days=1))
    w.fake.attach_volume(vid, other); w.fake.detach_volume(vid)      # 백업 뒤에 붙였다 뗐다
    audit = AuditLog(w.clock.now)
    out = {r.resource_id: (r.outcome, r.code) for r in pipeline(w, vid, "volume", audit).run()}
    assert out[vid] == ("HELD", "attached_after_backup"), out
    assert [e for e in audit.entries if e["event"] == "owner_asked"] == []


def test_the_graph_and_mcp_flows_hold_without_asking_when_no_rule_keeps_the_volume(tmp_path):
    """LangGraph·MCP 경로도 같은 사전 보류를 쓴다 — 보관되지 않는 볼륨은 백업도 승인 요청도 만들지 않는다."""
    pytest.importorskip("langgraph"); pytest.importorskip("mcp")
    from server_guard.graph import GuardRuntime, run_to_completion
    from server_guard.mcp_server import GuardSession, _tool_prepare_backup, _tool_request_approval
    w = World(recycle_bin=False)
    vid = w.fake.add_volume(tags=EXPIRED, data_manifest=MANIFEST)
    rt = GuardRuntime(w.cloud, w.clock, ScriptedChannel(w.clock, {vid: (1, "approve", "owner")}), proposer=OneDelete(vid, "volume"))
    out = run_to_completion(rt, tmp_path / "ck.pkl", restart_each_interrupt=True)
    assert [(r["outcome"], r["code"]) for r in out["state"]["results"]] == [("HELD", "recycle_bin_not_covering")] and out["payloads"] == []
    assert w.fake.list_snapshots(vid) == []

    w2 = World(recycle_bin=False)
    vid2 = w2.fake.add_volume(tags=EXPIRED, data_manifest=MANIFEST)
    session = GuardSession(world=(w2.clock, w2.fake, w2.cloud, {}))
    session.proposals[vid2] = OneDelete(vid2, "volume").propose(None, None, set())[0]
    held = {"status": "HELD", "code": "recycle_bin_not_covering"}
    assert _tool_prepare_backup(session, vid2) == held and _tool_request_approval(session, vid2) == held
    assert w2.fake.list_snapshots(vid2) == [] and session.requests == {}


# ---------------------------------------------------------------- 지운 뒤 재검사
def run_delete(w, rid, audit=None):
    return execute_delete(cloud=w.cloud, ledger=w.ledger, intents=IntentLog(), audit=audit, **w.gate(w.approval(rid), rid, "delete"))


def check_events(audit):
    return [e for e in audit.entries if e["event"] == "post_delete_check"]


def test_a_clean_delete_records_a_clean_recheck():
    w = World()
    vid = lone_volume(w)
    audit = AuditLog(w.clock.now)
    res = run_delete(w, vid, audit)
    assert res.status == "EXECUTED"
    [e] = check_events(audit)
    assert e["code"] == "clean" and e["resource_id"] == vid and e["details"]["findings"] == []


def test_a_target_that_is_still_there_is_reported_not_hidden(monkeypatch):
    w = World()
    vid = lone_volume(w)
    monkeypatch.setattr(w.fake, "delete", lambda *a, **k: None)      # 삭제 호출은 성공으로 돌아왔는데 아무것도 지워지지 않았다
    audit = AuditLog(w.clock.now)
    res = run_delete(w, vid, audit)
    assert res.status == "EXECUTED"
    [e] = check_events(audit)
    assert e["code"] == "residual" and e["details"]["findings"] == [f"target_remains:{vid}"]
    assert any(a["event"] == "post_delete_check" for a in res.audit)


def test_a_server_volume_that_should_have_gone_with_it_is_reported(monkeypatch):
    w = World()
    iid, vid = server(w)
    real_delete = w.fake.delete
    def delete_server_only(rid, kind=None):
        vol = w.fake._resources[vid]; vol.delete_on_termination = False       # 서버는 지워졌지만 볼륨은 남았다
        real_delete(rid, kind)
    monkeypatch.setattr(w.fake, "delete", delete_server_only)
    audit = AuditLog(w.clock.now)
    run_delete(w, iid, audit)
    [e] = check_events(audit)
    assert e["code"] == "residual" and e["details"]["findings"] == [f"volume_remains:{vid}"]


def test_a_backup_that_disappeared_with_the_delete_is_reported(monkeypatch):
    w = World()
    vid = lone_volume(w)
    sid = max(w.fake.list_snapshots(vid), key=lambda s: s.created_at).id
    real_delete = w.fake.delete
    def delete_and_lose_backup(rid, kind=None):
        real_delete(rid, kind); del w.fake._resources[sid]
    monkeypatch.setattr(w.fake, "delete", delete_and_lose_backup)
    audit = AuditLog(w.clock.now)
    run_delete(w, vid, audit)
    [e] = check_events(audit)
    assert e["code"] == "residual" and e["details"]["findings"] == [f"backup_missing:{sid}"]


def test_an_unreadable_recheck_is_reported_as_unknown_and_the_delete_stays_executed(monkeypatch):
    w = World()
    vid = lone_volume(w)
    real_get, real_delete, state = w.fake.get, w.fake.delete, {"deleted": False}
    def delete(rid, kind=None):
        real_delete(rid, kind); state["deleted"] = True
    def get(rid, kind=None):
        if state["deleted"]:                                        # 지운 뒤의 재조회만 실패
            raise CloudUnavailable("get")
        return real_get(rid, kind)
    monkeypatch.setattr(w.fake, "delete", delete); monkeypatch.setattr(w.fake, "get", get)
    audit = AuditLog(w.clock.now)
    res = run_delete(w, vid, audit)
    assert res.status == "EXECUTED"
    [e] = check_events(audit)
    assert e["code"] == "unknown"


def test_a_held_or_denied_delete_records_no_recheck():
    w = World(recycle_bin=False)
    vid = lone_volume(w)
    audit = AuditLog(w.clock.now)
    assert run_delete(w, vid, audit).status == "HELD"
    assert check_events(audit) == []


# ---------------------------------------------------------------- 중단·감사 쓰기 실패에서도 재검사 기록이 빠지지 않는다(#292 자동 리뷰)
class AuditThatFailsOn(AuditLog):
    """특정 이벤트의 저장에 실패하는 감사 기록(`FileAuditLog`가 디스크 오류를 올리는 것과 같다)."""

    def __init__(self, now, event):
        super().__init__(now)
        self.fail_event = event

    def append(self, event, **kw):
        if event == self.fail_event:
            raise OSError("disk full")
        return super().append(event, **kw)


def delete_with_failing_recheck_write(w, vid, intents):
    audit = AuditThatFailsOn(w.clock.now, "post_delete_check")
    with pytest.raises(OSError):
        execute_delete(cloud=w.cloud, ledger=w.ledger, intents=intents, audit=audit, **w.gate(w.approval(vid), vid, "delete"))
    return audit


def test_a_crash_before_the_recheck_is_written_leaves_the_intent_open_and_resume_writes_it():
    w = World()
    vid = lone_volume(w)
    intents = IntentLog()
    audit = delete_with_failing_recheck_write(w, vid, intents)
    assert [e["resource_id"] for e in intents.pending()] == [vid]            # 재검사 기록이 저장되기 전에는 의도를 닫지 않았다
    assert check_events(audit) == []
    survivor = AuditLog(w.clock.now)                                          # 재시작: 새 감사 기록에 이어 쓴다
    survivor.entries.extend(audit.entries)
    assert resume(w.cloud, Ledger(), intents, survivor) == {f"req-{vid}": "RECOVERED_EXECUTED"}
    [e] = check_events(survivor)
    assert e["code"] == "clean" and e["request_id"] == f"req-{vid}" and intents.pending() == []
    assert [x["event"] for x in survivor.entries].count("executed") == 1      # 실행 기록은 다시 쓰지 않는다


def test_resume_rechecks_with_the_plan_saved_before_the_delete_and_finds_what_is_left(monkeypatch):
    """복구는 지금 상태가 아니라 **지우기 전에 적어 둔 계획**으로 재검사한다 — 사라진 뒤에는 무엇이 함께 지워졌어야 했는지 알 수 없다."""
    w = World()
    vid = lone_volume(w)
    sid = max(w.fake.list_snapshots(vid), key=lambda s: s.created_at).id
    real_delete = w.fake.delete
    monkeypatch.setattr(w.fake, "delete", lambda rid, kind=None: (real_delete(rid, kind), w.fake._resources.pop(sid)))   # 백업도 같이 사라짐
    intents = IntentLog()
    audit = delete_with_failing_recheck_write(w, vid, intents)
    survivor = AuditLog(w.clock.now); survivor.entries.extend(audit.entries)
    resume(w.cloud, Ledger(), intents, survivor)
    [e] = check_events(survivor)
    assert e["code"] == "residual" and e["details"]["findings"] == [f"backup_missing:{sid}"]


def test_the_plan_is_saved_with_the_intent_on_disk_before_the_delete_call(tmp_path, monkeypatch):
    w = World()
    vid = lone_volume(w)
    path = tmp_path / "intents.json"
    intents = DurableIntentLog(path)
    seen = {}
    real_delete = w.fake.delete
    def delete(rid, kind=None):
        seen["on_disk"] = DurableIntentLog(path).pending()                     # 삭제 호출 시점에 이미 디스크에 있다
        real_delete(rid, kind)
    monkeypatch.setattr(w.fake, "delete", delete)
    execute_delete(cloud=w.cloud, ledger=w.ledger, intents=intents, **w.gate(w.approval(vid), vid, "delete"))
    [entry] = seen["on_disk"]
    plan = json.loads(entry["plan"])
    assert plan["resource_id"] == vid and list(plan["backups"]) == [vid]


def test_an_old_intent_without_a_plan_is_rechecked_as_unknown_not_clean():
    w = World()
    vid = lone_volume(w)
    w.fake.delete(vid)
    intents = IntentLog(); intents.record("req-old", "delete", vid)           # 계획을 저장하기 전 형식의 의도
    audit = AuditLog(w.clock.now)
    resume(w.cloud, Ledger(), intents, audit)
    [e] = check_events(audit)
    assert e["code"] == "unknown" and e["request_id"] == "req-old"


def test_a_confirmed_leftover_is_not_downgraded_when_a_later_lookup_fails(monkeypatch):
    w = World()
    vid = lone_volume(w)
    real_delete, real_list, state = w.fake.delete, w.fake.list_snapshots, {"deleted": False}
    def delete(rid, kind=None):                                                # 대상이 남음(아무것도 지우지 않음)
        state["deleted"] = True
    def list_snapshots(volume_id=None):                                        # 지운 뒤의 백업 조회만 실패
        if state["deleted"]:
            raise CloudUnavailable("snapshots")
        return real_list(volume_id)
    monkeypatch.setattr(w.fake, "delete", delete); monkeypatch.setattr(w.fake, "list_snapshots", list_snapshots)
    audit = AuditLog(w.clock.now)
    run_delete(w, vid, audit)
    [e] = check_events(audit)
    assert e["code"] == "residual" and e["details"]["findings"] == [f"target_remains:{vid}", "check_incomplete"]


# ---------------------------------------------------------------- 삭제가 아직 진행 중일 때의 재시작(#292 두 번째 자동 리뷰)
def test_resume_keeps_the_intent_while_the_target_is_still_going_away_and_rechecks_once_it_is_gone():
    """`deleting`(볼륨)·`shutting-down`(서버)은 아직 조회되지만 삭제가 진행 중이다 — 「삭제 실패」로 의도를 닫으면 재검사가 영영 빠진다."""
    w = World()
    vid = lone_volume(w)
    intents, audit = IntentLog(), AuditLog(w.clock.now)
    plan = plan_delete(w.cloud, vid, w.verifier)
    assert intents.claim(f"req-{vid}", "delete", vid, plan.to_json())
    w.fake._resources[vid].state = "deleting"                                  # DeleteVolume은 받았지만 아직 사라지지 않음
    assert resume(w.cloud, Ledger(), intents, audit) == {f"req-{vid}": "UNKNOWN"}
    assert [e["resource_id"] for e in intents.pending()] == [vid] and check_events(audit) == []
    del w.fake._resources[vid]                                                 # 이제 사라짐
    assert resume(w.cloud, Ledger(), intents, audit) == {f"req-{vid}": "RECOVERED_EXECUTED"}
    [e] = check_events(audit)
    assert e["code"] == "clean" and intents.pending() == []


@pytest.mark.parametrize("state", ["deleting", "shutting-down", "terminated"])
def test_a_delete_that_is_still_in_progress_is_not_confirmed_clean_and_keeps_the_intent(monkeypatch, state):
    """삭제 호출은 받았지만 대상이 아직 사라지는 중이면 「깨끗함」으로 확정하지 않는다 — `unknown`으로 적고 의도를 열어 둬, 나중에 삭제가 멈추거나 실패해도 다음 시작이 확인한다(#292 3차 자동 리뷰)."""
    w = World()
    vid = lone_volume(w)
    def delete(rid, kind=None):
        w.fake._resources[rid].state = state
    monkeypatch.setattr(w.fake, "delete", delete)
    audit, intents = AuditLog(w.clock.now), IntentLog()
    res = execute_delete(cloud=w.cloud, ledger=w.ledger, intents=intents, audit=audit, **w.gate(w.approval(vid), vid, "delete"))
    assert res.status == "EXECUTED"                                              # 삭제 호출 자체는 받아들여졌다
    [e] = check_events(audit)
    assert e["code"] == "unknown" and e["details"]["findings"] == [f"target_going_away:{vid}"]
    assert [x["resource_id"] for x in intents.pending()] == [vid]                # 부재가 확인되기 전에는 의도를 닫지 않는다
    assert f"req-{vid}" in w.ledger.spent                                        # 승인은 이미 썼다 — 같은 승인으로 다시 지우지 않는다


def test_the_in_progress_delete_is_confirmed_clean_only_after_the_target_is_gone_across_restarts(monkeypatch):
    w = World()
    vid = lone_volume(w)
    monkeypatch.setattr(w.fake, "delete", lambda rid, kind=None: setattr(w.fake._resources[rid], "state", "deleting"))
    audit, intents = AuditLog(w.clock.now), IntentLog()
    execute_delete(cloud=w.cloud, ledger=w.ledger, intents=intents, audit=audit, **w.gate(w.approval(vid), vid, "delete"))
    assert resume(w.cloud, Ledger(), intents, audit) == {f"req-{vid}": "UNKNOWN"}      # 재시작했지만 아직 사라지는 중
    assert [e["code"] for e in check_events(audit)] == ["unknown"] and len(intents.pending()) == 1
    del w.fake._resources[vid]                                                          # 이제 사라졌다
    assert resume(w.cloud, Ledger(), intents, audit) == {f"req-{vid}": "RECOVERED_EXECUTED"}
    assert [e["code"] for e in check_events(audit)] == ["unknown", "clean"] and intents.pending() == []


def test_the_in_progress_delete_that_later_fails_is_still_found_by_the_next_start(monkeypatch):
    """삭제가 멈추거나 실패해 볼륨이 남아도 의도가 열려 있어 다음 시작이 알아챈다 — 감사 기록이 「깨끗함」으로 남지 않는다."""
    w = World()
    vid = lone_volume(w)
    monkeypatch.setattr(w.fake, "delete", lambda rid, kind=None: setattr(w.fake._resources[rid], "state", "deleting"))
    audit, intents = AuditLog(w.clock.now), IntentLog()
    execute_delete(cloud=w.cloud, ledger=w.ledger, intents=intents, audit=audit, **w.gate(w.approval(vid), vid, "delete"))
    w.fake._resources[vid].state = "available"                                          # 삭제가 실패해 되돌아왔다(처럼 보인다 — 반영 지연과 구별할 수 없다)
    assert resume(w.cloud, Ledger(), intents, audit) == {f"req-{vid}": "UNKNOWN_CALL_OUTCOME"}   # 호출이 나갔으므로 닫지 않고 열어 둔다(사람이 확인할 때까지, 블랙보드 설계 3-6의 ⓐ′)
    assert len(intents.pending()) == 1 and "clean" not in [e["code"] for e in check_events(audit)]


def test_a_target_that_is_still_in_use_after_a_delete_call_is_reported(monkeypatch):
    w = World()
    vid = lone_volume(w)
    monkeypatch.setattr(w.fake, "delete", lambda *a, **k: None)
    audit = AuditLog(w.clock.now)
    run_delete(w, vid, audit)
    [e] = check_events(audit)
    assert e["code"] == "residual" and e["details"]["findings"] == [f"target_remains:{vid}"]


# ---------------------------------------------------------------- 클라우드 묶음(프로필)이 안전망을 끄면 파이프라인도 따른다(#292 4차 자동 리뷰)
def gcp_like_world():
    """Recycle Bin 규칙 조회가 없는 클라우드(GCP처럼)를 흉내 낸다 — 규칙도 조회 방법도 없다."""
    w = World(recycle_bin=False)
    w.fake.recycle_bin_rules = None
    w.fake.attach_events = None
    return w


def test_the_pipeline_follows_a_profile_that_turns_the_volume_nets_off():
    from server_guard.gcp_cloud import GCP
    w = gcp_like_world()
    vid = w.fake.add_volume(tags=EXPIRED, data_manifest=MANIFEST)
    audit = AuditLog(w.clock.now)
    pl = pipeline(w, vid, "volume", audit); pl.profile = GCP
    out = {r.resource_id: (r.outcome, r.code) for r in pl.run()}
    assert out[vid] == ("EXECUTED", "ok"), out                                 # 사전 보류도 최종 게이트도 AWS 개념의 안전망을 묻지 않는다
    w2 = gcp_like_world()
    vid2 = w2.fake.add_volume(tags=EXPIRED, data_manifest=MANIFEST)
    out2 = {r.resource_id: (r.outcome, r.code) for r in pipeline(w2, vid2, "volume", AuditLog(w2.clock.now)).run()}
    assert out2[vid2] == ("HELD", "recycle_bin_unknown"), out2                 # 기본(AWS) 묶음은 같은 세계에서 보류한다


def test_the_graph_flow_follows_the_profile(tmp_path):
    pytest.importorskip("langgraph")
    from server_guard.gcp_cloud import GCP
    from server_guard.graph import GuardRuntime, run_to_completion
    w = gcp_like_world()
    vid = w.fake.add_volume(tags=EXPIRED, data_manifest=MANIFEST)
    rt = GuardRuntime(w.cloud, w.clock, ScriptedChannel(w.clock, {vid: (1, "approve", "owner")}), proposer=OneDelete(vid, "volume"),
                      pipeline_kwargs={"profile": GCP})
    out = run_to_completion(rt, tmp_path / "ck.pkl", restart_each_interrupt=True)
    assert [(r["outcome"], r["code"]) for r in out["state"]["results"]] == [("EXECUTED", "ok")]


def test_the_mcp_flow_follows_the_profile():
    pytest.importorskip("mcp")
    from server_guard.gcp_cloud import GCP
    from server_guard.mcp_server import GuardSession, _tool_execute_delete, _tool_prepare_backup, _tool_request_approval
    w = gcp_like_world()
    vid = w.fake.add_volume(tags=EXPIRED, data_manifest=MANIFEST)
    s = GuardSession(world=(w.clock, w.fake, w.cloud, {}), profile=GCP)
    s.proposals[vid] = OneDelete(vid, "volume").propose(None, None, set())[0]
    assert _tool_prepare_backup(s, vid)["status"] == "PREPARED"
    asked = _tool_request_approval(s, vid)
    assert asked["status"] == "PENDING_HUMAN_APPROVAL", asked
    rec = s.requests[asked["request_id"]]
    rec.status, rec.approver = "approved", "owner"
    assert _tool_execute_delete(s, vid, asked["request_id"])["outcome"] == "EXECUTED"


@pytest.mark.parametrize("state,owner", [("in-use", "server"), ("in-use", None), ("available", "server"), ("creating", None)])
def test_direct_volume_delete_requires_explicitly_available_and_detached(monkeypatch, state, owner):
    from dataclasses import replace

    w = World()
    vid = lone_volume(w)
    approval = w.approval(vid)
    get = w.cloud.get

    def current(rid, *args, **kwargs):
        item = get(rid, *args, **kwargs)
        return replace(item, state=state, attached_to=owner) if rid == vid else item

    monkeypatch.setattr(w.cloud, "get", current)
    log = AuditLog(w.clock.now)
    result = execute_delete(cloud=w.cloud, ledger=w.ledger, intents=w.intents, audit=log,
                            **w.gate(approval, vid, "delete"))
    assert (result.status, result.decision.code) == ("HELD", "volume_not_available")
    assert w.cloud.calls.get("delete", 0) == 0 and not w.ledger.spent and not log.verify()
