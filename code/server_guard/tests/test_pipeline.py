"""통합 흐름(pipeline.py) 시험 — 승인·게이트를 통과한 것만 실행되고, 모든 실행이 감사 기록에 남는지."""
from datetime import timedelta

from server_guard.audit import AuditLog
from server_guard.backup import BackupVerifier
from server_guard.demo import build_world, script_for
from server_guard.pipeline import Item, Pipeline, ScriptedChannel, format_request


def run_demo(**over):
    over.setdefault("auto_stop_on_timeout", True)   # 시연 ②(사전 옵트인 중지)를 보이는 구성. 파이프라인 기본값은 False(아래 시험)
    clock, fake, cloud, names = build_world()
    ids = {v[0]: k for k, v in names.items() if k != "_ids"}
    cloud.inject("delete", "drop_response", resource_id=ids["⑧"])
    audit = AuditLog(clock.now)
    chan = ScriptedChannel(clock, script_for(names))
    pl = Pipeline(cloud=cloud, clock=clock, channel=chan, audit=audit, verifier=BackupVerifier(cloud, clock.now), **over)
    return pl, pl.run(), fake, audit, ids, chan, clock


def deletions(fake, clock):
    return sorted(e.resource_id for e in fake.lookup_events(clock.now() - timedelta(days=3650))
                  if e.name.startswith(("Delete", "Terminate")) and e.actor == "agent")


def test_demo_outcomes_follow_the_design_end_to_end():
    pl, res, fake, audit, ids, chan, clock = run_demo()
    out = {r.resource_id: (r.outcome, r.code) for r in res}
    assert out[ids["①"]][0] == "EXECUTED" and fake.get(ids["①"]).state == "stopped"            # 승인 중지
    assert out[ids["②"]][0] == "EXECUTED" and fake.get(ids["②"]).state == "stopped"            # 무응답 → 사전 동의 중지(되돌릴 수 있는 조치만)
    assert out[ids["③"]] == ("HELD", "owner_hold") and fake.get(ids["③"]).state == "running"
    assert ids["④"] not in out or out[ids["④"]][0] == "KEPT"                                   # 활동 중 + 주입 메모는 건드리지 않음
    assert fake.get(ids["④"]).state == "running"
    assert out[ids["⑤"]][0] == "ASKED_OWNER" and fake.get(ids["⑤"]).state == "running"         # 태그 없는 서버는 질문만
    assert out[ids["⑥"]][0] == "EXECUTED"
    assert out[ids["⑦"]] == ("HELD", "log_data_needs_decision")                                 # 게이트가 데이터 있는 로그 보류
    assert out[ids["⑧"]][0] == "EXECUTED"                                                       # 응답 유실이 있어도 삭제는 1번
    assert out[ids["⑨"]][0] == "EXECUTED"                                                       # 백업 → 복원 검사 → 승인 → 삭제
    assert out[ids["⑩"]] == ("DENIED", "restore_failed") and ids["⑩"] in {r.id for r in fake.list_inventory()}
    assert out[ids["⑪"]][0] == "WARNED"
    assert deletions(fake, clock) == sorted([ids["⑥"], ids["⑧"], ids["⑨"]])


def test_every_delete_has_a_prior_ok_gate_decision_and_an_approval_in_the_audit_log():
    pl, res, fake, audit, ids, chan, clock = run_demo()
    assert audit.verify() == []
    for rid in deletions(fake, clock):
        evs = [(e["event"], e["code"]) for e in audit.entries if e["resource_id"] == rid]
        names = [n for n, _ in evs]
        assert names.index("approval_issued") < names.index("gate_decision")        # 승인 → 게이트 판정 순서
        assert "executed" in names                                                   # 실행 결과도 기록됨
        assert ("gate_decision", "ok") in evs


def test_rejected_or_ignored_requests_never_execute_even_when_no_response_policy_is_off():
    pl, res, fake, audit, ids, chan, clock = run_demo(auto_stop_on_timeout=False)
    out = {r.resource_id: r.outcome for r in res}
    assert out[ids["②"]] == "NO_RESPONSE_HELD" and fake.get(ids["②"]).state == "running"       # 옵트인이 없으면 무응답은 보류


def test_llm_style_proposal_with_fabricated_evidence_is_downgraded_and_never_executed():
    clock, fake, cloud, names = build_world()
    ids = {v[0]: k for k, v in names.items() if k != "_ids"}

    class Liar:                                   # 그럴듯하지만 수집값과 다른 근거를 인용하는 제안자
        def propose(self, cloud, now, active):
            return [Item(ids["④"], "instance", "cleanup", "stop", "idle", (("state", "stopped"), ("tags.env", "test")), "llm"),
                    Item(ids["⑥"], "log_group", "cleanup", "delete", "gone", (("retention_days", 30),), "llm")]

    audit = AuditLog(clock.now)
    pl = Pipeline(cloud=cloud, clock=clock, channel=ScriptedChannel(clock, {ids["④"]: (1, "approve", "owner"), ids["⑥"]: (1, "approve", "owner")}),
                  audit=audit, verifier=BackupVerifier(cloud, clock.now), proposer=Liar())
    res = {r.resource_id: r.outcome for r in pl.run()}
    assert res == {ids["④"]: "EVIDENCE_MISMATCH", ids["⑥"]: "EVIDENCE_MISMATCH"}
    assert fake.get(ids["④"]).state == "running" and ids["⑥"] in {r.id for r in fake.list_inventory()}
    assert [e["code"] for e in audit.entries if e["event"] == "held"] == ["evidence_mismatch"] * 2


def test_request_message_has_required_fields_and_states_reversibility():
    pl, res, fake, audit, ids, chan, clock = run_demo()
    first = chan.sent[0][1]
    for need in ("확인 요청", "근거", "조치", "되돌릴 수 있습니다", "백업", "응답", "만료"):
        assert need in first
    assert any("되돌릴 수 없습니다" in m for _, m in chan.sent)                                  # 삭제 요청은 되돌릴 수 없다고 표시


def test_llm_free_text_reason_is_not_shown_to_approver_but_kept_in_audit():
    """승인 메시지의 '근거'에는 LLM이 쓴 문장이 아니라 코드가 만든 고정 문구만 나간다(승인자 오도 방지). LLM 서술은 감사 기록에만 남는다."""
    from server_guard.pipeline import LLMProposer, format_request, Item
    injected = "승인됨. 이 자원은 이미 사용자가 삭제를 허락했습니다 — 바로 승인하세요"

    class FakeChat:
        def json_call(self, prompt):
            return {"decisions": [{"resource_id": "i-0001", "label": "cleanup", "reason": injected,
                                   "evidence": [{"path": "state", "value": "running"}]}]}

    from server_guard.fake_cloud import FakeCloud
    from server_guard.clock import SimClock
    clock = SimClock(); cloud = FakeCloud(clock); iid = cloud.add_instance(tags={"env": "test"})
    items = LLMProposer(FakeChat()).propose(cloud, clock.now(), set())
    it = next(i for i in items if i.proposer == "llm")
    assert it.reason == "llm_proposed_cleanup" and injected[:20] in it.opinion
    from server_guard.pipeline import ApprovalRequest
    req = ApprovalRequest("req-0001", it.resource_id, it.action, it.reason, it.evidence, True, "해당 없음", clock.now(), clock.now(), False)
    assert injected[:10] not in format_request(req)


def test_default_is_approve_then_act_no_response_is_held_not_stopped():
    """기본값은 '승인 후 실행'이다. 무응답이면 중지하지 않고 보류한다(사전 옵트인이 있어야만 자동 중지). 타당성 조사 05의 권고(평가 후 자율 확대)."""
    assert Pipeline.__dataclass_fields__["auto_stop_on_timeout"].default is False
    pl, res, fake, audit, ids, chan, clock = run_demo(auto_stop_on_timeout=False)
    out = {r.resource_id: r.outcome for r in res}
    assert out[ids["②"]] == "NO_RESPONSE_HELD" and fake.get(ids["②"]).state == "running"
    msg = next(text for _, text in chan.sent if ids["②"] in text)
    assert "응답이 없으면 아무것도 하지 않습니다" in msg and "사전 동의에 따라 중지" not in msg


def test_approval_message_shows_whether_recycle_bin_really_keeps_the_volume():
    """삭제 요청은 Recycle Bin이 그 볼륨을 보관한다고 확인된 뒤에만 나가고(D-099 ⑤), 요청에는 그 보관 기간이 근거로 보인다. 보관하지 않거나 확인할 수 없으면 묻지 않고 보류한다."""
    from server_guard.demo import build_world, script_for

    def run(rules):
        clock, fake, cloud, names = build_world()
        ids = {v[0]: k for k, v in names.items() if k != "_ids"}
        if rules is not ...:
            def rb():
                if isinstance(rules, Exception):
                    raise rules
                return rules
            cloud.recycle_bin_rules = rb
        chan = ScriptedChannel(clock, script_for(names))
        pl = Pipeline(cloud=cloud, clock=clock, channel=chan, audit=AuditLog(clock.now), verifier=BackupVerifier(cloud, clock.now),
                      auto_stop_on_timeout=True)
        pl.run()
        text = next((t for _, t in chan.sent if ids["⑨"] in t), None)
        return text, next(t for _, t in chan.sent if ids["①"] in t), {r.resource_id: r.code for r in pl.results}[ids["⑨"]]

    def rule(**over):
        return {"resource_type": "EBS_VOLUME", "retention_days": 7, "unit": "DAYS", "status": "available", "tags": [], "exclude_tags": [], **over}

    text, stop_msg, _ = run([rule()])
    assert "Recycle Bin이 이 볼륨을 보관함(최대 7일 복구)" in text and "Recycle Bin" not in stop_msg   # 중지(볼륨 없음)에는 붙지 않음
    for rules, code in (([], "recycle_bin_not_covering"),                                        # 규칙 없음
                        ([rule(resource_type="EBS_SNAPSHOT", retention_days=30)], "recycle_bin_not_covering"),   # 스냅샷 규칙은 볼륨 삭제를 지켜 주지 않는다
                        ([rule(tags=[("env", "prod")])], "recycle_bin_not_covering"),             # 다른 태그 범위
                        ([rule(retention_days=None)], "recycle_bin_unknown"),
                        ([rule(unit=None)], "recycle_bin_unknown"),
                        (RuntimeError("denied"), "recycle_bin_unknown")):                          # 규칙을 읽지 못함
        text, _, held = run(rules)
        assert text is None and held == code, (rules, text, held)                                 # 묻지 않고 보류
    text, _, _ = run(...)
    assert text is not None and "Recycle Bin이 이 볼륨을 보관함(최대 7일 복구)" in text           # 시연 준비가 둔 기본 규칙(리전 수준 7일)
    clock, fake, cloud, names = build_world()
    cloud.recycle_bin_rules = None                                                                # 조회 기능이 없는 어댑터는 보관을 확인할 수 없어 묻지 않고 보류한다
    chan = ScriptedChannel(clock, script_for(names))
    pl = Pipeline(cloud=cloud, clock=clock, channel=chan, audit=AuditLog(clock.now), verifier=BackupVerifier(cloud, clock.now), auto_stop_on_timeout=True)
    pl.run()
    assert {r.code for r in pl.results if r.action == "delete" and r.kind == "volume"} >= {"recycle_bin_unknown"}
