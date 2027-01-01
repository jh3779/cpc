"""추가 자원 확인 흐름의 승인 묶음(#309 자동 리뷰): **확인한 때의 종류·ID·전체 태그 지문이 승인 요청에 실려, 승인 대기 중에 태그가 바뀌면 최종 게이트가 거부한다.**
서버 삭제의 `target_started_at`(D-099)과 같은 방식이다 — 파이프라인·LangGraph·MCP 세 경로가 같은 값을 승인에 싣고 게이트가 한 곳에서 대조한다.

또 실제 어댑터는 함수·보안 그룹·인스턴스 프로파일·DB를 **기본 조회에서 빼므로**(요청했을 때만 읽음) 추가 자원 탐지는 종류를 명시해 읽고, 읽지 못한 종류는 조용히 빼지 않고 묻는다.
"""
import threading
from datetime import timedelta

import pytest

from server_guard.audit import AuditLog
from server_guard.backup import BackupVerifier
from server_guard.extra_resources import (EXTRA_KIND_UNREADABLE, EXTRA_SERVER_RUNNING, STATUS_BY_REASON, ExtraDecisions, ExtraResourceProposer, find_extra)
from server_guard.gate import Verdict, evaluate_delete
from server_guard.model import ResourceSpec
from server_guard.pipeline import Pipeline, ScriptedChannel
from server_guard.port import AccessDenied
from server_guard.tag_digest import tag_digest

from conftest import World

OWNER_TAGS = {"env": "test", "owner": "kim"}
CODE = "tags_changed_after_approval"


class ChangingChannel(ScriptedChannel):
    """승인 요청을 받는 순간(= 사람이 읽고 답하는 동안) 자원의 태그를 바꾼다."""

    def __init__(self, clock, script, change):
        super().__init__(clock, script)
        self.change = change

    def ask(self, req):
        super().ask(req)
        self.change()


def setup(w=None, name="/x/a"):
    w = w or World()
    rid = w.fake.add_log_group(name, tags=dict(OWNER_TAGS))
    dec = ExtraDecisions(audit=AuditLog(w.clock.now), approvers=frozenset({"owner"}))
    dec.confirm(next(e for e in find_extra(w.cloud) if e.resource_id == rid), "cleanup", "owner")
    return w, rid, dec


def pipeline(w, dec, change=None, approve=()):
    channel = ChangingChannel(w.clock, {r: (1, "approve", "owner") for r in approve}, change or (lambda: None))
    return Pipeline(cloud=w.cloud, clock=w.clock, channel=channel, audit=AuditLog(w.clock.now), verifier=BackupVerifier(w.cloud, w.clock.now),
                    proposer=ExtraResourceProposer(dec))


def outcomes(p):
    return {r.resource_id: (r.outcome, r.code) for r in p.run()}


def alive(w, rid):
    return rid in {r.id for r in w.fake.list_inventory(["log_group"])}


# ── 게이트: 승인에 묶인 지문 ──

def test_the_digest_is_a_function_of_kind_id_and_every_tag_and_ignores_tag_order():
    w = World()
    a = w.fake.add_log_group("/x/a", tags={"env": "test", "owner": "kim"})
    b = w.fake.add_log_group("/x/b", tags={"owner": "kim", "env": "test"})
    assert tag_digest(w.fake.get(a)) != tag_digest(w.fake.get(b))                                  # ID가 다르면 다르다
    w.fake._resources[b].id = a
    assert tag_digest(w.fake.get(a)) == tag_digest(w.fake.get(a))
    assert tag_digest(w.fake._resources[b]) == tag_digest(w.fake._resources[a])                    # 태그 순서는 무관
    w.fake._resources[b].tags["x"] = "1"
    assert tag_digest(w.fake._resources[b]) != tag_digest(w.fake._resources[a])


def test_an_approval_bound_to_the_current_tags_passes_the_digest_check():
    w, rid, _ = setup()
    d = evaluate_delete(cloud=w.cloud, ledger=w.ledger, **w.gate(w.approval(rid, target_tag_digest=tag_digest(w.fake.get(rid))), rid))
    assert (d.verdict, d.code) == (Verdict.ALLOW, "ok")


@pytest.mark.parametrize("change", [lambda t: t.update(keep="true"), lambda t: t.update(owner="park"), lambda t: t.pop("owner"), lambda t: t.update(extra="1")])
def test_a_tag_change_after_the_approval_was_bound_is_denied_by_the_final_gate(change):
    w, rid, _ = setup()
    ap = w.approval(rid, target_tag_digest=tag_digest(w.fake.get(rid)))
    change(w.fake._resources[rid].tags)
    d = evaluate_delete(cloud=w.cloud, ledger=w.ledger, **w.gate(ap, rid))
    assert (d.verdict, d.code) == (Verdict.DENY, CODE)


def test_an_approval_without_a_digest_is_unchanged_for_every_other_proposer():
    w, rid, _ = setup()
    ap = w.approval(rid)
    w.fake._resources[rid].tags["keep"] = "true"
    d = evaluate_delete(cloud=w.cloud, ledger=w.ledger, **w.gate(ap, rid))
    assert d.code != CODE


def test_an_empty_digest_is_not_read_as_no_digest():
    """빈 문자열은 「묶지 않음」이 아니다 — 항상 불일치로 거부된다(실패-폐쇄)."""
    w, rid, _ = setup()
    d = evaluate_delete(cloud=w.cloud, ledger=w.ledger, **w.gate(w.approval(rid, target_tag_digest=""), rid))
    assert (d.verdict, d.code) == (Verdict.DENY, CODE)


# ── 파이프라인: 승인 대기 중 변경 (자동 리뷰가 재현한 반례) ──

def test_the_pipeline_deletes_when_the_tags_stay_the_same_through_the_approval_wait():
    w, rid, dec = setup()
    assert outcomes(pipeline(w, dec, approve=[rid]))[rid] == ("EXECUTED", "ok") and not alive(w, rid)


@pytest.mark.parametrize("change", [lambda w, rid: w.fake._resources[rid].tags.update(keep="true"), lambda w, rid: w.fake._resources[rid].tags.update(owner="park"),
                                    lambda w, rid: w.fake._resources[rid].tags.pop("owner")])
def test_a_tag_change_while_the_owner_is_being_asked_never_deletes(change):
    w, rid, dec = setup()
    out = outcomes(pipeline(w, dec, change=lambda: change(w, rid), approve=[rid]))
    assert out[rid] == ("DENIED", CODE) and alive(w, rid)


def test_the_digest_in_the_request_is_the_one_from_the_confirmation_not_a_fresh_one(monkeypatch):
    """승인 요청을 만들 때 다시 읽은 태그로 지문을 새로 만들면 확인 뒤 바뀐 상태가 묶여 버린다 — 지문은 확인한 때의 값이다."""
    w, rid, dec = setup()
    confirmed = dec.get(rid).digest
    seen = []
    p = pipeline(w, dec, approve=[rid])
    orig = p.channel.ask

    def spy(req):
        seen.append(getattr(req, "target_tag_digest", None))
        orig(req)
    monkeypatch.setattr(p.channel, "ask", spy)
    p.run()
    assert seen == [confirmed]


# ── LangGraph·MCP: 같은 값을 싣는다 ──

def test_the_graph_flow_carries_the_digest_through_checkpoints_and_denies_a_change(tmp_path):
    pytest.importorskip("langgraph")
    from server_guard.graph import GuardRuntime, run_to_completion
    for change, expected in ((None, ("EXECUTED", "ok")), (lambda w, rid: w.fake._resources[rid].tags.update(keep="true"), ("DENIED", CODE))):
        w, rid, dec = setup()
        channel = ChangingChannel(w.clock, {rid: (1, "approve", "owner")}, (lambda: change(w, rid)) if change else (lambda: None))
        rt = GuardRuntime(w.cloud, w.clock, channel, proposer=ExtraResourceProposer(dec))
        out = run_to_completion(rt, tmp_path / f"ck-{expected[0]}.pkl", restart_each_interrupt=True)       # 인터럽트마다 새로 시작 — 체크포인트로 직렬화돼도 남는다
        assert [(r["outcome"], r["code"]) for r in out["state"]["results"]] == [expected]
        assert alive(w, rid) == (expected[0] != "EXECUTED")


def test_the_graph_serializers_round_trip_the_digest():
    pytest.importorskip("langgraph")
    from server_guard.graph import item_from_dict, item_to_dict, req_from_dict, req_to_dict
    w, rid, dec = setup()
    [item] = ExtraResourceProposer(dec).propose(w.cloud, w.clock.now(), set())
    assert item.tag_digest and item_from_dict(item_to_dict(item)).tag_digest == item.tag_digest
    p = pipeline(w, dec)
    req = p._request_for(item)
    assert req.target_tag_digest == item.tag_digest and req_from_dict(req_to_dict(req)).target_tag_digest == item.tag_digest


@pytest.mark.parametrize("changed, expected", [(False, "EXECUTED"), (True, "DENIED")])
def test_the_mcp_flow_carries_the_digest_and_denies_a_change(changed, expected):
    pytest.importorskip("mcp")
    from server_guard.mcp_server import GuardSession, _tool_execute_delete, _tool_request_approval
    w, rid, dec = setup()
    s = GuardSession(world=(w.clock, w.fake, w.cloud, {}))
    s.proposals[rid] = ExtraResourceProposer(dec).propose(w.cloud, w.clock.now(), set())[0]
    asked = _tool_request_approval(s, rid)
    assert asked["status"] == "PENDING_HUMAN_APPROVAL", asked
    rec = s.requests[asked["request_id"]]
    rec.status, rec.approver = "approved", "owner"
    if changed:
        w.fake._resources[rid].tags["keep"] = "true"
    out = _tool_execute_delete(s, rid, asked["request_id"])
    assert out["outcome"] == expected and alive(w, rid) == changed
    if changed:
        assert out["code"] == CODE


# ── 탐지: 실제 어댑터가 기본 조회에서 빼는 종류 ──

def seeded_world():
    w = World()
    fn = w.fake.add_function("fn-a", tags=dict(OWNER_TAGS))
    w.fake.create(ResourceSpec("role", "app-role", dict(OWNER_TAGS), {"trust_service": "ec2.amazonaws.com"}))
    prof = w.fake.create(ResourceSpec("instance_profile", "app", dict(OWNER_TAGS), {"role": "app-role"}))
    sg = w.fake.create(ResourceSpec("security_group", "extra-a", dict(OWNER_TAGS), {}))
    return w, fn, prof, sg


def test_extra_resources_of_the_kinds_the_real_adapter_leaves_out_of_the_default_listing_are_found():
    w, fn, prof, sg = seeded_world()
    assert {r.id for r in w.fake.list_inventory()}.isdisjoint({prof, sg})                          # 모의도 접속용 자원은 기본 조회에서 뺀다
    found = {e.resource_id: e.kind for e in find_extra(w.cloud)}
    assert found[fn] == "function" and found[prof] == "instance_profile" and found[sg] == "security_group"


def test_each_kind_is_read_explicitly_not_through_the_default_listing(monkeypatch):
    """기본 조회가 아무것도 돌려주지 않아도(실제 어댑터처럼) 종류를 명시해 읽어서 찾는다."""
    w, fn, prof, sg = seeded_world()
    real = w.fake.list_inventory
    calls = []

    def only_when_asked(kinds=None):
        calls.append(None if kinds is None else tuple(kinds))
        return [] if kinds is None else real(kinds)
    monkeypatch.setattr(w.fake, "list_inventory", only_when_asked)
    assert {e.resource_id for e in find_extra(w.cloud)} == {fn, prof, sg}
    assert {k for c in calls if c for k in c} >= {"function", "security_group", "instance_profile", "db_instance", "db_snapshot"}


def test_a_kind_that_cannot_be_listed_is_asked_about_not_silently_skipped_and_other_kinds_still_work(monkeypatch):
    w, fn, prof, sg = seeded_world()
    real = w.fake.list_inventory

    def deny_sg(kinds=None):
        if kinds is not None and "security_group" in kinds:
            raise AccessDenied("ec2:DescribeSecurityGroups")
        return real(kinds)
    monkeypatch.setattr(w.fake, "list_inventory", deny_sg)
    dec = ExtraDecisions(audit=AuditLog(w.clock.now), approvers=frozenset({"owner"}))
    got = {i.resource_id: i for i in ExtraResourceProposer(dec).propose(w.cloud, w.clock.now(), set())}
    unread = [i for i in got.values() if i.reason == EXTRA_KIND_UNREADABLE]
    assert [(i.kind, i.label, i.action) for i in unread] == [("security_group", "ask_owner", "none")]
    assert fn in got and prof in got and sg not in got                                              # 읽은 종류는 그대로 묻는다


def test_find_extra_raises_when_a_kind_cannot_be_read_and_the_caller_did_not_ask_to_collect_them(monkeypatch):
    w, *_ = seeded_world()
    real = w.fake.list_inventory
    monkeypatch.setattr(w.fake, "list_inventory", lambda kinds=None: (_ for _ in ()).throw(AccessDenied("x")) if kinds and "function" in kinds else real(kinds))
    with pytest.raises(AccessDenied):
        find_extra(w.cloud)


def test_a_resource_listed_by_both_the_default_and_the_explicit_read_is_reported_once():
    w, fn, *_ = seeded_world()
    assert [e.resource_id for e in find_extra(w.cloud)].count(fn) == 1                              # 모의는 함수를 기본 조회에도 넣는다


def _db_world(monkeypatch):
    """실제 어댑터처럼 기본 목록에서 두 DB 종류(인스턴스·스냅샷)를 숨긴다."""
    w = World()
    db = w.fake.add_db_instance("db-a", tags=dict(OWNER_TAGS))
    snap = w.fake.seed_db_snapshot(db, timedelta(days=3), tags=dict(OWNER_TAGS))
    real = w.fake.list_inventory
    monkeypatch.setattr(w.fake, "list_inventory",
                        lambda kinds=None: [r for r in real(kinds) if kinds is not None or r.kind not in ("db_instance", "db_snapshot")])
    return w, db, snap


def test_a_db_snapshot_hidden_from_the_default_listing_is_found_and_even_when_confirmed_is_asked_manually(monkeypatch):
    """#309 7차 자동 리뷰: 기본 목록에서 숨는 `db_snapshot`도 종류별로 읽는다. 삭제 게이트가 다루지 않는 종류라 정리로 확인해도 사람에게 묻는다."""
    w, db, snap = _db_world(monkeypatch)
    assert {e.resource_id for e in find_extra(w.cloud)} >= {db, snap}
    dec = ExtraDecisions(audit=AuditLog(w.clock.now), approvers=frozenset({"owner"}))
    prop = ExtraResourceProposer(dec)
    first = {i.resource_id: i for i in prop.propose(w.cloud, w.clock.now(), set())}
    assert (first[snap].label, first[snap].reason) == ("ask_owner", "extra_resource_unconfirmed")
    dec.confirm(next(e for e in find_extra(w.cloud) if e.resource_id == snap), "cleanup", "owner")
    again = {i.resource_id: i for i in prop.propose(w.cloud, w.clock.now(), set())}
    assert (again[snap].label, again[snap].action) == ("ask_owner", "none")                        # 삭제 후보가 아니다
    assert again[snap].reason == "extra_db_snapshot_manual"                                        # #309 2차 자동 리뷰(선택): 함수와 사유 코드를 구분한다


def test_a_db_server_is_asked_manually_even_when_confirmed_for_cleanup(monkeypatch):
    """정리 흐름은 삭제 게이트에 DB 백업 검사기를 넘기지 않아 DB 서버 삭제가 늘 거부된다. 정리로 확인해도 삭제 후보로 올리지 않는다."""
    w, db, _ = _db_world(monkeypatch)
    dec = ExtraDecisions(audit=AuditLog(w.clock.now), approvers=frozenset({"owner"}))
    dec.confirm(next(e for e in find_extra(w.cloud) if e.resource_id == db), "cleanup", "owner")
    [item] = [i for i in ExtraResourceProposer(dec).propose(w.cloud, w.clock.now(), set()) if i.resource_id == db]
    assert (item.label, item.action, item.reason) == ("ask_owner", "none", "extra_db_instance_manual")
    assert STATUS_BY_REASON[item.reason] == "manual"


def test_a_volume_snapshot_is_asked_manually_even_when_confirmed_for_cleanup():
    """삭제 게이트는 볼륨 스냅샷도 다루지 않는다. 정리로 확인해도 승인할 수 있는 삭제 후보로 올리지 않는다."""
    w = World()
    vol = w.fake.add_volume(tags=dict(OWNER_TAGS))
    snap = w.fake.seed_snapshot(vol, timedelta(days=3), tags=dict(OWNER_TAGS))
    dec = ExtraDecisions(audit=AuditLog(w.clock.now), approvers=frozenset({"owner"}))
    dec.confirm(next(e for e in find_extra(w.cloud) if e.resource_id == snap), "cleanup", "owner")
    [item] = [i for i in ExtraResourceProposer(dec).propose(w.cloud, w.clock.now(), set()) if i.resource_id == snap]
    assert (item.label, item.action, item.reason) == ("ask_owner", "none", "extra_snapshot_manual")
    assert STATUS_BY_REASON[item.reason] == "manual"


def test_a_confirmed_function_keeps_its_own_manual_reason_code():
    w = World()
    fn = w.fake.add_function("fn-a", tags=dict(OWNER_TAGS))
    dec = ExtraDecisions(audit=AuditLog(w.clock.now), approvers=frozenset({"owner"}))
    dec.confirm(next(e for e in find_extra(w.cloud) if e.resource_id == fn), "cleanup", "owner")
    [item] = [i for i in ExtraResourceProposer(dec).propose(w.cloud, w.clock.now(), set()) if i.resource_id == fn]
    assert item.reason == "extra_function_manual"


def test_the_on_request_kinds_reuse_the_adapters_db_kinds():
    """#309 2차 자동 리뷰(선택): DB 종류 목록을 따로 적지 않고 `port.DB_KINDS`를 쓴다(새 DB 종류가 생기면 함께 따라온다)."""
    from server_guard.extra_resources import ON_REQUEST_KINDS
    from server_guard.port import DB_KINDS
    assert set(DB_KINDS) <= set(ON_REQUEST_KINDS)


def test_an_unreadable_db_snapshot_listing_is_asked_about(monkeypatch):
    w, db, snap = _db_world(monkeypatch)
    real = w.fake.list_inventory

    def deny(kinds=None):
        if kinds is not None and "db_snapshot" in kinds:
            raise AccessDenied("rds:DescribeDBSnapshots")
        return real(kinds)
    monkeypatch.setattr(w.fake, "list_inventory", deny)
    dec = ExtraDecisions(audit=AuditLog(w.clock.now), approvers=frozenset({"owner"}))
    items = ExtraResourceProposer(dec).propose(w.cloud, w.clock.now(), set())
    assert [(i.kind, i.label) for i in items if i.reason == EXTRA_KIND_UNREADABLE] == [("db_snapshot", "ask_owner")]


# ── 실행 중인 추가 서버: 중지를 제안하지 않는다 ──

def test_a_confirmed_running_extra_server_is_asked_about_not_stopped_automatically():
    w = World()
    iid, _ = w.instance_with_volume(tags=dict(OWNER_TAGS), stopped_ago=None)
    dec = ExtraDecisions(audit=AuditLog(w.clock.now), approvers=frozenset({"owner"}))
    dec.confirm(next(e for e in find_extra(w.cloud) if e.resource_id == iid), "cleanup", "owner")
    item = next(i for i in ExtraResourceProposer(dec).propose(w.cloud, w.clock.now(), set()) if i.resource_id == iid)
    assert (item.label, item.action, item.reason) == ("ask_owner", "none", EXTRA_SERVER_RUNNING)


# ── 동시에 들어온 확인: 감사의 마지막 결정과 메모리의 결정이 같다 ──

def test_concurrent_confirmations_leave_the_audit_trail_and_the_stored_decision_in_the_same_order():
    w, rid, _ = setup()
    audit = AuditLog(w.clock.now)
    dec = ExtraDecisions(audit=audit, approvers=frozenset({"owner"}))
    extra = next(e for e in find_extra(w.cloud) if e.resource_id == rid)
    entered, release, real_append = threading.Event(), threading.Event(), audit.append

    def slow_append(event, **kw):
        if kw.get("code") == "cleanup" and not entered.is_set():
            entered.set()
            release.wait(5)                                                                         # 정리 확인이 감사 기록을 쓴 직후 멈춘다
        return real_append(event, **kw)
    audit.append = slow_append
    a = threading.Thread(target=lambda: dec.confirm(extra, "cleanup", "owner"))
    a.start()
    assert entered.wait(5)
    b = threading.Thread(target=lambda: dec.confirm(extra, "keep", "owner"))
    b.start()
    b.join(0.3)
    assert b.is_alive()                                                                             # 보존 확인은 정리 확인이 끝날 때까지 기다린다(한 임계 구역)
    release.set()
    a.join(5), b.join(5)
    order = [e["code"] for e in audit.entries if e["event"] == "extra_resource_decision"]
    assert order == ["cleanup", "keep"] and dec.get(rid).choice == order[-1]                        # 마지막 감사 기록 = 저장된 결정
