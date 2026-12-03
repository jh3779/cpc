"""되돌리기(다시 시작) 경로 — 운영 화면 조치(D-089)의 안전 핵심 쪽 시험(중지 기록의 근거 규칙은 `test_stopped_by_us.py`).

1. 다시 시작은 **이 감사 기록이 실제로 중지를 호출해 멈춘 서버**만 한다(`l2_idle.StopRecorder`와 같은 원칙). 남이 멈춘 서버,
   우리가 이미 다시 시작한(또는 결과를 모르는 시작을 한) 서버는 대상이 아니다.
2. 시작 직전에 승인자·대상·조치·만료·허용 범위·지금 상태를 다시 본다(`start_denial`, 중지의 `stop_denial`과 같은 모양).
3. 시작은 멱등하고 응답 유실은 다시 읽어 확정한다. 결과를 모르면 성공으로 세지 않는다.
4. 파이프라인의 시작 경로는 승인 요청(되돌릴 수 있음) → 승인 → 재확인 → 시작 → 감사 기록 순서다.
"""
from __future__ import annotations

from datetime import timedelta

import pytest

from server_guard.audit import EVENTS, AuditLog
from server_guard.backup import BackupVerifier
from server_guard.clock import SimClock
from server_guard.executor import START_AUDIT_EVENTS, PowerMark, execute_start, power_marks, start_denial, start_target_denial
from server_guard.fake_cloud import FakeCloud
from server_guard.pipeline import Item, Pipeline, ScriptedChannel
from server_guard.wrappers import FaultInjectingCloud, Policy, PolicyEnforcedCloud

SCOPE = ("env", "test")


def _world():
    clock = SimClock()
    fake = FakeCloud(clock)
    return clock, fake, FaultInjectingCloud(PolicyEnforcedCloud(fake, Policy.sandbox()))


def _stopped(rid, called=True, code="EXECUTED"):
    return {"event": "stopped", "resource_id": rid, "code": code, "details": {"stop_called": called}}


def _stopped_instance(fake, tags):
    iid = fake.add_instance(tags=tags)
    fake.stop(iid)
    return iid


def _ours(*rids):
    return power_marks([_stopped(r) for r in rids])


# ---------------------------------------------------------------- 1. 「우리가 중지했다」의 근거와 시작 기록
def test_the_latest_power_record_wins():
    started = {"event": "started", "resource_id": "i-a", "code": "EXECUTED", "details": {}}
    unknown = {"event": "start_unknown", "resource_id": "i-b", "code": "UNKNOWN", "details": {}}
    denied = {"event": "denied", "resource_id": "i-c", "code": "not_stopped", "details": {}}
    marks = power_marks([_stopped("i-a"), started, _stopped("i-b"), unknown, _stopped("i-c"), denied, _stopped("i-d"), _stopped("i-d", called=False)])
    assert marks["i-a"] is PowerMark.STARTED                               # 우리가 다시 시작한 뒤에는 대상이 아니다
    assert marks["i-b"] is PowerMark.STARTED                               # 결과를 모르는 시작도 「그 뒤 상태는 우리 것이 아닐 수 있다」로 본다
    assert marks["i-c"] is PowerMark.STOPPED_BY_US                         # 거부된 시작은 아무것도 바꾸지 않았다
    assert marks["i-d"] is not PowerMark.STOPPED_BY_US                     # 마지막 중지를 우리가 부르지 않았다


def test_the_start_audit_events_are_allowed_audit_events():
    assert set(START_AUDIT_EVENTS) == {"EXECUTED", "UNKNOWN", "DENIED"}
    assert set(START_AUDIT_EVENTS.values()) <= set(EVENTS)


# ---------------------------------------------------------------- 2. 시작 직전 재확인
def _start_args(clock, iid, entries):
    now = clock.now()
    return dict(resource_id=iid, approver="owner", approvers=frozenset({"owner"}), req_resource_id=iid, req_action="start",
                expires_at=now + timedelta(hours=1), now=now, audit_entries=entries, scope=SCOPE)


def test_start_denial_checks_every_binding():
    clock, fake, cloud = _world()
    iid = fake.add_instance(tags={"env": "test"})
    fake.stop(iid)
    base = _start_args(clock, iid, [_stopped(iid)])
    assert start_denial(cloud, **base) is None
    assert start_denial(cloud, **{**base, "approver": "mallory"}) == "unauthorized_approver"
    assert start_denial(cloud, **{**base, "req_resource_id": "i-other"}) == "resource_mismatch"
    assert start_denial(cloud, **{**base, "req_action": "stop"}) == "action_mismatch"
    assert start_denial(cloud, **{**base, "now": base["expires_at"]}) == "approval_expired"                # 만료 시각 그 자체도 만료
    assert start_denial(cloud, **{**base, "now": base["expires_at"] - timedelta(seconds=1)}) is None
    assert start_denial(cloud, **{**base, "audit_entries": []}) == "not_stopped_by_us"


def test_a_server_stopped_by_someone_else_is_never_ours_to_start():
    clock, fake, cloud = _world()
    iid = fake.add_instance(tags={"env": "test"})
    fake.stop(iid)                                                        # 사람이 콘솔에서 멈췄다(감사 기록 없음)
    assert start_target_denial(cloud, iid, {}, scope=SCOPE) == "not_stopped_by_us"
    assert start_target_denial(cloud, iid, power_marks([_stopped(iid, called=False)]), scope=SCOPE) == "not_stopped_by_us"
    assert cloud.calls.get("start", 0) == 0 and cloud.calls.get("get", 0) == 0     # 근거가 없으면 클라우드도 읽지 않는다


@pytest.mark.parametrize("make, code", [
    (lambda fake: _stopped_instance(fake, {"env": "prod"}), "out_of_scope"),                 # 범위 밖 서버(멈춰 있어도)
    (lambda fake: fake.add_volume(tags={"env": "test"}), "out_of_scope"),
    (lambda fake: "i-gone", "target_unavailable"),
])
def test_start_target_denial_refuses_what_is_outside_the_scope(make, code):
    clock, fake, cloud = _world()
    rid = make(fake)
    assert start_target_denial(cloud, rid, _ours(rid), scope=SCOPE) == code


def test_a_server_that_is_running_again_is_not_started():
    clock, fake, cloud = _world()
    iid = fake.add_instance(tags={"env": "test"})                        # 우리가 멈춘 뒤 누군가 이미 다시 켰다
    assert start_target_denial(cloud, iid, _ours(iid), scope=SCOPE) == "not_stopped"


# ---------------------------------------------------------------- 3. 멱등한 시작
def test_execute_start_is_idempotent_and_confirms_a_lost_response_by_rereading():
    clock, fake, cloud = _world()
    iid = fake.add_instance(tags={"env": "test"})
    fake.stop(iid)
    cloud.inject("start", "drop_response")
    assert execute_start(cloud, iid) == "EXECUTED" and fake.get(iid).state == "running"
    assert execute_start(cloud, iid) == "EXECUTED"
    assert cloud.calls["start"] == 1                                      # 이미 실행 중이면 다시 부르지 않는다


def test_execute_start_never_reports_an_unconfirmed_start_as_success():
    clock, fake, cloud = _world()
    a = fake.add_instance(tags={"env": "test"})
    b = fake.add_instance(tags={"env": "prod"})
    fake.stop(a)
    fake.stop(b)
    cloud.inject("start", "fail_before")
    assert execute_start(cloud, a) == "UNKNOWN" and fake.get(a).state == "stopped"
    cloud.inject("start", "timeout_before")
    assert execute_start(cloud, a) == "UNKNOWN"                           # 요청이 사라졌고 다시 읽어도 멈춰 있다
    assert execute_start(cloud, b) == "DENIED"                            # 권한 정책 밖


# ---------------------------------------------------------------- 4. 파이프라인의 시작 경로
class _Fixed:
    def __init__(self, items):
        self.items = items

    def propose(self, cloud, now, active):
        return self.items


def _stop_then_pipeline():
    """규칙 제안 하나(방치 서버 중지)를 승인해 실제로 멈춘 뒤의 파이프라인 — 이 파이프라인의 감사 기록이 그 서버를 멈췄다.
    채널은 같은 서버에 대한 다음 요청(다시 시작)도 승인한다(시험마다 대본을 바꿔 다른 응답을 만든다)."""
    clock, fake, cloud = _world()
    iid = fake.add_instance(tags={"env": "test"}, last_activity_ago=timedelta(days=3))
    pl = Pipeline(cloud=cloud, clock=clock, channel=ScriptedChannel(clock, {iid: (1, "approve", "owner")}), audit=AuditLog(clock.now),
                  verifier=BackupVerifier(cloud, clock.now), proposer=_Fixed([Item(iid, "instance", "cleanup", "stop", "idle", (("state", "running"),))]))
    pl.run()
    assert fake.get(iid).state == "stopped"
    return clock, fake, cloud, iid, pl


def test_the_pipeline_restarts_a_server_it_stopped_after_a_reversible_approval():
    clock, fake, cloud, iid, pl = _stop_then_pipeline()
    r = pl.run_start(iid)
    assert (r.action, r.outcome) == ("start", "EXECUTED") and fake.get(iid).state == "running"
    asked = [msg for _, msg in pl.channel.sent if "조치: start" in msg]
    assert len(asked) == 1 and "되돌릴 수 있습니다" in asked[0]                 # 승인 요청에 되돌릴 수 있는 조치로 보인다
    events = [e["event"] for e in pl.audit.entries if e["resource_id"] == iid]
    assert events[-3:] == ["owner_asked", "approval_issued", "started"]
    assert [e["code"] for e in pl.audit.entries if e["event"] == "approval_issued"][-1] == "start"
    assert power_marks(pl.audit.entries)[iid] is PowerMark.STARTED
    again = pl.run_start(iid)                                             # 같은 기록으로 두 번째 되돌리기는 거부된다
    assert (again.outcome, again.code) == ("DENIED", "not_stopped_by_us")


@pytest.mark.parametrize("decision, outcome", [("hold", "HELD"), ("deny", "OWNER_DENIED")])
def test_a_start_that_is_not_approved_does_nothing(decision, outcome):
    clock, fake, cloud, iid, pl = _stop_then_pipeline()
    pl.channel.script[iid] = (1, decision, "owner")
    r = pl.run_start(iid)
    assert r.outcome == outcome and fake.get(iid).state == "stopped" and cloud.calls.get("start", 0) == 0


def test_a_start_nobody_answers_is_held():
    clock, fake, cloud, iid, pl = _stop_then_pipeline()
    pl.channel.script.pop(iid)
    r = pl.run_start(iid)
    assert (r.outcome, r.code) == ("NO_RESPONSE_HELD", "no_response") and fake.get(iid).state == "stopped"


def test_a_start_denied_right_before_execution_is_recorded_and_not_called():
    clock, fake, cloud, iid, pl = _stop_then_pipeline()
    fake.start(iid)                                                       # 승인을 묻는 사이 누군가 켰다
    r = pl.run_start(iid)
    assert (r.outcome, r.code) == ("DENIED", "not_stopped") and cloud.calls.get("start", 0) == 0
    assert [e["event"] for e in pl.audit.entries][-1] == "denied"
