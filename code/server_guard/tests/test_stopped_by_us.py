"""「이 백엔드가 중지한 서버」의 근거(D-089) — 운영 화면 조치·정리 승인이 함께 쓰는 감사 기록 규칙.

중지 기록은 **우리가 실제로 중지를 요청했는지**(`stop_called`)를 함께 남기고, 근거는 그 기록만 센다(`l2_idle.StopRecorder`와 같은 원칙).
이미 멈춰 있어 중지를 부르지 않은 서버, 호출 여부를 남기지 않은 옛 기록은 우리가 멈춘 서버가 아니다."""
from __future__ import annotations

from datetime import timedelta

from server_guard.audit import AuditLog
from server_guard.backup import BackupVerifier
from server_guard.clock import SimClock
from server_guard.executor import PowerMark, execute_stop, execute_stop_traced, power_marks
from server_guard.fake_cloud import FakeCloud
from server_guard.pipeline import Item, Pipeline, ScriptedChannel
from server_guard.wrappers import FaultInjectingCloud, Policy, PolicyEnforcedCloud


def _world():
    clock = SimClock()
    fake = FakeCloud(clock)
    return clock, fake, FaultInjectingCloud(PolicyEnforcedCloud(fake, Policy.sandbox()))


def _stopped(rid, called=True, code="EXECUTED"):
    return {"event": "stopped", "resource_id": rid, "code": code, "details": {"stop_called": called}}


class _Fixed:
    def __init__(self, items):
        self.items = items

    def propose(self, cloud, now, active):
        return self.items


def test_only_a_stop_this_log_actually_called_marks_the_server_as_ours():
    legacy = {"event": "stopped", "resource_id": "i-c", "code": "EXECUTED", "details": {}}
    marks = power_marks([_stopped("i-a"), _stopped("i-b", called=False), legacy, {"event": "unknown", "resource_id": "i-e", "code": "UNKNOWN"}])
    assert marks["i-a"] is PowerMark.STOPPED_BY_US
    assert marks["i-b"] is PowerMark.STOP_NOT_OURS                       # 이미 멈춰 있어 부르지 않았다
    assert marks["i-c"] is PowerMark.STOP_NOT_OURS                       # 호출 여부를 남기지 않은 옛 기록은 근거가 아니다
    assert "i-e" not in marks and "i-z" not in marks                     # 결과를 모르는 중지·기록에 없는 서버는 우리가 멈춘 서버가 아니다


def test_the_last_stop_record_wins():
    marks = power_marks([_stopped("i-a"), _stopped("i-a", called=False), _stopped("i-b", called=False), _stopped("i-b")])
    assert marks["i-a"] is PowerMark.STOP_NOT_OURS                       # 마지막 중지를 우리가 부르지 않았다(그 사이 누가 켜고 다시 멈췄을 수 있다)
    assert marks["i-b"] is PowerMark.STOPPED_BY_US


def test_execute_stop_traced_says_whether_it_called_stop():
    clock, fake, cloud = _world()
    iid = fake.add_instance(tags={"env": "test"})
    first = execute_stop_traced(cloud, iid)
    assert (first.outcome, first.called) == ("EXECUTED", True)
    again = execute_stop_traced(cloud, iid)
    assert (again.outcome, again.called) == ("EXECUTED", False)          # 이미 멈춰 있었다 — 우리 중지가 아니다
    other = fake.add_instance(tags={"env": "test"})
    cloud.inject("stop", "drop_response")
    lost = execute_stop_traced(cloud, other)
    assert (lost.outcome, lost.called) == ("EXECUTED", True)              # 응답은 잃었지만 우리가 부른 중지가 반영됐다
    refused = execute_stop_traced(cloud, fake.add_instance(tags={"env": "prod"}))
    assert (refused.outcome, refused.called) == ("DENIED", False)          # 권한 정책이 막았다 — 중지가 일어나지 않았다
    assert execute_stop(cloud, fake.add_instance(tags={"env": "test"})) == "EXECUTED"   # 기존 호출부의 반환값은 그대로


def test_the_pipeline_records_whether_its_stop_was_called():
    clock, fake, cloud = _world()
    iid = fake.add_instance(tags={"env": "test"}, last_activity_ago=timedelta(days=3))
    pl = Pipeline(cloud=cloud, clock=clock, channel=ScriptedChannel(clock, {iid: (1, "approve", "owner")}), audit=AuditLog(clock.now),
                  verifier=BackupVerifier(cloud, clock.now), proposer=_Fixed([Item(iid, "instance", "cleanup", "stop", "idle", (("state", "running"),))]))
    pl.run()
    assert fake.get(iid).state == "stopped"
    stopped = [e for e in pl.audit.entries if e["event"] == "stopped" and e["resource_id"] == iid]
    assert [e["details"] for e in stopped] == [{"stop_called": True}]
    assert power_marks(pl.audit.entries)[iid] is PowerMark.STOPPED_BY_US
