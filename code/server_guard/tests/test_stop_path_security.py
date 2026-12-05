"""보안-2(D-070 ②) — 중지 경로의 세 가지 보완.

1. 무응답 자동 중지(사전 동의)는 **규칙 제안에만** 적용한다. LLM 제안은 무응답이면 보류한다.
2. LLM 중지 제안은 근거 대조만으로는 부족하다 — 규칙 자신도 「실행 중·env=test」처럼 누구에게나 맞는 사실을 인용하므로,
   LLM이 같은 사실로 **활동 중인** 서버를 방치라 해도 대조는 통과한다. 결정적 방치 탐지기가 같은 서버를 방치로 볼 때만 묻는다.
3. 중지는 삭제 게이트를 거치지 않으므로 실행 직전에 승인자·대상·조치·만료·허용 범위·승인 뒤 활동을 다시 본다.
"""
from __future__ import annotations

from datetime import timedelta

import pytest

from server_guard.audit import AuditLog
from server_guard.backup import BackupVerifier
from server_guard.clock import SimClock
from server_guard.executor import stop_denial
from server_guard.fake_cloud import FakeCloud
from server_guard.pipeline import Item, Pipeline, ScriptedChannel
from server_guard.wrappers import FaultInjectingCloud, Policy, PolicyEnforcedCloud

TRIVIAL = (("state", "running"), ("tags.env", "test"))                          # 규칙도 쓰는, 누구에게나 맞는 근거


class _Fixed:
    def __init__(self, items):
        self.items = items

    def propose(self, cloud, now, active):
        return self.items


def _world():
    clock = SimClock()
    fake = FakeCloud(clock)
    cloud = FaultInjectingCloud(PolicyEnforcedCloud(fake, Policy.sandbox()))
    return clock, fake, cloud


def _run(clock, fake, cloud, items, script, auto_stop=True, channel=None):
    chan = channel or ScriptedChannel(clock, script)
    pl = Pipeline(cloud=cloud, clock=clock, channel=chan, audit=AuditLog(clock.now), verifier=BackupVerifier(cloud, clock.now),
                  proposer=_Fixed(items), active_functions=set(), auto_stop_on_timeout=auto_stop)
    return {r.resource_id: (r.outcome, r.code) for r in pl.run()}, pl


def _stop(rid, proposer="gpt-test"):
    return Item(rid, "instance", "cleanup", "stop", "idle", TRIVIAL, proposer)


def test_no_response_auto_stop_applies_to_rule_proposals_only():
    clock, fake, cloud = _world()
    idle = fake.add_instance(tags={"env": "test"}, last_activity_ago=timedelta(days=3))
    res, _ = _run(clock, fake, cloud, [_stop(idle, "gpt-test")], {}, auto_stop=True)  # 아무도 답하지 않음
    assert res[idle] == ("NO_RESPONSE_HELD", "no_response") and fake.get(idle).state == "running"
    clock2, fake2, cloud2 = _world()
    idle2 = fake2.add_instance(tags={"env": "test"}, last_activity_ago=timedelta(days=3))
    res2, _ = _run(clock2, fake2, cloud2, [_stop(idle2, "rule")], {}, auto_stop=True)
    assert res2[idle2][0] == "EXECUTED" and fake2.get(idle2).state == "stopped"   # 규칙 제안은 기존대로(사전 동의를 켠 경우)


def test_llm_stop_on_an_active_server_citing_trivial_facts_is_not_asked():
    clock, fake, cloud = _world()
    active = fake.add_instance(tags={"env": "test"}, last_activity_ago=timedelta(minutes=10))
    res, pl = _run(clock, fake, cloud, [_stop(active)], {active: (5, "approve", "owner")})
    assert res[active] == ("EVIDENCE_MISMATCH", "stop_not_corroborated") and fake.get(active).state == "running"
    assert not [e for e in pl.audit.entries if e["event"] == "owner_asked"]       # 사람에게 묻지도 않았다


def test_llm_stop_on_a_really_idle_server_is_asked_and_runs_after_approval():
    clock, fake, cloud = _world()
    idle = fake.add_instance(tags={"env": "test"}, last_activity_ago=timedelta(days=3))
    res, _ = _run(clock, fake, cloud, [_stop(idle)], {idle: (5, "approve", "owner")})
    assert res[idle][0] == "EXECUTED" and fake.get(idle).state == "stopped"


class _Mutating(ScriptedChannel):
    """사람이 답하기 전에 세계가 바뀌는 상황(활동 재개·태그 변경)을 만든다."""

    def __init__(self, clock, script, fake, change):
        super().__init__(clock, script)
        self.fake, self.change = fake, change

    def ask(self, req):
        super().ask(req)
        self.change(self.fake, req.resource_id)


@pytest.mark.parametrize("change, code", [
    (lambda fake, rid: fake.touch(rid), "activity_after_approval"),
    (lambda fake, rid: fake._resources[rid].tags.__setitem__("env", "prod"), "out_of_scope"),
])
def test_stop_is_rechecked_right_before_execution(change, code):
    clock, fake, cloud = _world()
    idle = fake.add_instance(tags={"env": "test"}, last_activity_ago=timedelta(days=3))
    script = {idle: (5, "approve", "owner")}
    chan = _Mutating(clock, script, fake, lambda f, rid: (clock.advance(timedelta(minutes=1)), change(f, rid)))
    res, _ = _run(clock, fake, cloud, [_stop(idle, "rule")], script, channel=chan)
    assert res[idle] == ("DENIED", code) and fake.get(idle).state == "running"


def test_stop_denial_checks_every_binding():
    clock, fake, cloud = _world()
    iid = fake.add_instance(tags={"env": "test"}, last_activity_ago=timedelta(days=3))
    now = clock.now()
    base = dict(resource_id=iid, approver="owner", approvers=frozenset({"owner"}), req_resource_id=iid, req_action="stop",
                issued_at=now, expires_at=now + timedelta(hours=1), now=now)
    assert stop_denial(cloud, **base) is None
    assert stop_denial(cloud, **{**base, "approver": "mallory"}) == "unauthorized_approver"
    assert stop_denial(cloud, **{**base, "approver": "opt-in-policy"}, opt_in=True) is None
    assert stop_denial(cloud, **{**base, "approver": "opt-in-policy"}) == "unauthorized_approver"   # 이름만으로는 사전 동의가 아니다
    assert stop_denial(cloud, **{**base, "req_resource_id": "i-other"}) == "resource_mismatch"
    assert stop_denial(cloud, **{**base, "req_action": "delete"}) == "action_mismatch"
    assert stop_denial(cloud, **{**base, "now": now + timedelta(hours=2)}) == "approval_expired"
    assert stop_denial(cloud, **{**base, "resource_id": "i-missing", "req_resource_id": "i-missing"}) in ("target_unavailable", "out_of_scope")


def test_mcp_stop_is_refused_when_the_server_became_active_after_approval():
    pytest.importorskip("mcp")
    from server_guard.mcp_server import (GuardSession, _tool_execute_stop, _tool_propose_cleanup, _tool_request_approval,
                                         _tool_submit_approval)
    s = GuardSession()
    ids = {v[0]: k for k, v in s.names.items() if k != "_ids"}
    rid = ids["①"]                                                              # 방치된 서버
    _tool_propose_cleanup(s, "정리해 줘")
    req = _tool_request_approval(s, rid)
    assert _tool_submit_approval(s, req["request_id"], "approve", "owner", s.approver_credentials["owner"])["status"] == "approved"
    s.clock.advance(timedelta(minutes=1))
    s.fake.touch(rid)                                                           # 승인 뒤 사용자가 다시 씀
    out = _tool_execute_stop(s, rid, req["request_id"])
    assert out == {"outcome": "DENIED", "code": "activity_after_approval"} and s.fake.get(rid).state == "running"



def test_an_approver_merely_named_opt_in_policy_does_not_skip_the_approver_check():
    """사전 동의 자동 승인은 무응답 분기만 정한다. 승인 채널에서 `opt-in-policy`라는 이름으로 답해도 승인자 검사를 건너뛰지 않는다(#162 자동 리뷰)."""
    clock, fake, cloud = _world()
    idle = fake.add_instance(tags={"env": "test"}, last_activity_ago=timedelta(days=3))
    res, _ = _run(clock, fake, cloud, [_stop(idle, "rule")], {idle: (5, "approve", "opt-in-policy")}, auto_stop=False)
    assert res[idle] == ("DENIED", "unauthorized_approver") and fake.get(idle).state == "running"


def test_a_server_whose_activity_cannot_be_read_is_not_stopped():
    """실행 직전 활동 시각을 읽지 못하면 「활동 없음」으로 보지 않고 중지하지 않는다(#162 자동 리뷰)."""
    clock, fake, cloud = _world()
    unknown = fake.add_instance(tags={"env": "test"}, last_activity_ago=None)
    res, _ = _run(clock, fake, cloud, [_stop(unknown, "rule")], {unknown: (5, "approve", "owner")})
    assert res[unknown] == ("DENIED", "activity_unknown") and fake.get(unknown).state == "running"


def test_stop_denial_requires_the_activity_signal_to_cover_the_time_since_approval():
    """「승인 뒤 활동 없음」은 활동 신호가 승인 요청 시각부터 지금 가까이까지 빈틈없이 덮을 때만 확정한다(#162 자동 리뷰 2차)."""
    from dataclasses import replace

    clock, fake, cloud = _world()
    iid = fake.add_instance(tags={"env": "test"}, age=timedelta(days=4), last_activity_ago=timedelta(days=3))
    now = clock.now()
    inst = fake.get(iid)

    class _One:
        def __init__(self, res):
            self.res = res

        def get(self, rid, kind=None):
            return self.res

        def access_events(self, rid, since):
            return []

    def check(res):
        return stop_denial(_One(res), resource_id=iid, approver="owner", approvers=frozenset({"owner"}), req_resource_id=iid,
                           req_action="stop", issued_at=now - timedelta(minutes=40), expires_at=now + timedelta(hours=1), now=now)

    assert inst.activity_observed == (inst.created_at, now) and check(inst) is None          # L0는 바로 관측한다
    assert check(replace(inst, activity_observed=None)) == "activity_unknown"
    assert check(replace(inst, activity_observed=(now - timedelta(minutes=30), now))) == "activity_unknown"   # 승인 뒤부터만 관측
    assert check(replace(inst, activity_observed=(now - timedelta(hours=3), now - timedelta(minutes=16)))) == "activity_unknown"
    assert check(replace(inst, activity_observed=(now - timedelta(hours=3), now - timedelta(minutes=14)))) is None


def test_a_session_after_approval_blocks_the_stop_even_without_cpu_activity():
    """승인 뒤 Session Manager 접속 기록이 있으면 CPU 신호와 상관없이 중지하지 않는다(#162 자동 리뷰 3차)."""
    clock, fake, cloud = _world()
    idle = fake.add_instance(tags={"env": "test"}, age=timedelta(days=4), last_activity_ago=timedelta(days=3))
    script = {idle: (5, "approve", "owner")}
    chan = _Mutating(clock, script, fake, lambda f, rid: (clock.advance(timedelta(minutes=1)), f._event("StartSession", rid, "alice")))
    res, _ = _run(clock, fake, cloud, [_stop(idle, "rule")], script, channel=chan)
    assert res[idle] == ("DENIED", "activity_after_approval") and fake.get(idle).state == "running"


def test_stop_denial_holds_when_access_or_observability_is_unknown():
    from dataclasses import replace

    from server_guard.port import CloudUnavailable

    clock, fake, cloud = _world()
    iid = fake.add_instance(tags={"env": "test"}, age=timedelta(days=4), last_activity_ago=timedelta(days=3))
    now = clock.now()
    inst = fake.get(iid)

    class _One:
        def __init__(self, res, events=None, fail=False):
            self.res, self.events, self.fail = res, events or [], fail

        def get(self, rid, kind=None):
            return self.res

        def access_events(self, rid, since):
            if self.fail:
                raise CloudUnavailable("ThrottlingException")
            return self.events

    def check(c):
        return stop_denial(c, resource_id=iid, approver="owner", approvers=frozenset({"owner"}), req_resource_id=iid,
                           req_action="stop", issued_at=now - timedelta(minutes=40), expires_at=now + timedelta(hours=1), now=now)

    assert check(_One(inst)) is None
    assert check(_One(inst, fail=True)) == "activity_unknown"
    assert check(_One(replace(inst, activity_observable=False))) == "activity_unobservable"
    assert check(_One(replace(inst, activity_observable=None))) == "activity_unobservable"

    class _NoAccessEvents:
        def get(self, rid, kind=None):
            return inst
    assert check(_NoAccessEvents()) == "activity_unknown"                   # 접속 기록을 볼 수 없는 어댑터


def test_an_unreadable_access_record_is_a_recorded_denial_not_a_crash():
    """접속 기록 조회가 실패해도 실행이 예외로 끊기지 않고, 중지하지 않은 결과와 거부 감사가 남는다(#162 자동 리뷰 4차)."""
    from server_guard.port import CloudUnavailable

    clock, fake, cloud = _world()
    idle = fake.add_instance(tags={"env": "test"}, age=timedelta(days=4), last_activity_ago=timedelta(days=3))

    def broken(rid, since):
        raise CloudUnavailable("EndpointConnectionError")
    fake.access_events = broken
    res, pl = _run(clock, fake, cloud, [_stop(idle, "rule")], {idle: (5, "approve", "owner")})
    assert res[idle] == ("DENIED", "activity_unknown") and fake.get(idle).state == "running"
    assert any(e.get("code") == "activity_unknown" for e in pl.audit.entries if e["resource_id"] == idle)


def test_mcp_stop_records_that_this_call_asked_the_cloud_so_it_can_be_undone():
    """MCP 경로의 중지 기록에도 「실제로 중지를 요청했는지」가 남아야 되돌리기가 우리가 멈춘 서버로 본다(파이프라인과 같은 기록)."""
    pytest.importorskip("mcp")
    from server_guard.executor import PowerMark, power_marks, start_target_denial
    from server_guard.mcp_server import GuardSession, _tool_execute_stop, _tool_propose_cleanup, _tool_request_approval, _tool_submit_approval
    s = GuardSession()
    ids = {v[0]: k for k, v in s.names.items() if k != "_ids"}
    rid = ids["①"]
    _tool_propose_cleanup(s, "정리해 줘")
    req = _tool_request_approval(s, rid)
    assert _tool_submit_approval(s, req["request_id"], "approve", "owner", s.approver_credentials["owner"])["status"] == "approved"
    assert _tool_execute_stop(s, rid, req["request_id"]) == {"outcome": "EXECUTED", "code": "EXECUTED"}
    stopped = [e for e in s.audit.entries if e["event"] == "stopped" and e["resource_id"] == rid]
    assert [e["details"] for e in stopped] == [{"stop_called": True}]
    assert power_marks(s.audit.entries)[rid] is PowerMark.STOPPED_BY_US
    assert start_target_denial(s.fake, rid, power_marks(s.audit.entries)) is None          # 되돌리기 대상으로 인정된다
