"""l2_idle의 되돌리기(restore_stopped) 시험 — 가짜 EC2·가짜 클라우드만 쓴다.
자동 리뷰: 방치 시험이 여러 서버를 중지해도 첫 번째만 다시 시작하던 문제."""
from __future__ import annotations

import inspect

import pytest

from server_guard import l2_idle
from server_guard.audit import AuditLog
from server_guard.l2_idle import IdleIncompleteError, restore_stopped


class Ec2:
    """서버마다 조회 순서대로 상태를 돌려주는 가짜. 마지막 값은 계속 유지된다."""
    def __init__(self, states):
        self.states = {k: list(v) for k, v in states.items()}

    def describe_instances(self, InstanceIds):
        s = self.states[InstanceIds[0]]
        name = s.pop(0) if len(s) > 1 else s[0]
        if isinstance(name, Exception):
            raise name
        return {"Reservations": [{"Instances": [{"State": {"Name": name}}]}]}


class Cloud:
    def __init__(self, fail=()):
        self.started, self.fail = [], set(fail)

    def start(self, iid):
        if iid in self.fail:
            raise RuntimeError("start failed")
        self.started.append(iid)


def run(ids, states, fail=()):
    audit, notes, cloud = AuditLog(lambda: __import__("datetime").datetime(2026, 11, 26)), [], Cloud(fail)
    problems = restore_stopped(Ec2(states), cloud, ids, audit, notes.append, sleep=lambda s: None)
    return problems, cloud, audit, notes


def test_every_stopped_server_is_started_again_not_only_the_first():
    problems, cloud, audit, _ = run(["i-1", "i-2", "i-3"], {i: ["stopping", "stopped", "pending", "running"] for i in ("i-1", "i-2", "i-3")})
    assert problems == [] and cloud.started == ["i-1", "i-2", "i-3"]
    assert [e["resource_id"] for e in audit.entries if e["event"] == "resumed"] == ["i-1", "i-2", "i-3"]


def test_a_server_that_never_stopped_is_reported_and_not_started():
    problems, cloud, _, notes = run(["i-1", "i-2"], {"i-1": ["running"], "i-2": ["stopped", "running"]})
    assert cloud.started == ["i-2"] and problems == ["i-1 중지 미확인(running)"]              # 한 대가 막혀도 나머지는 계속 복구한다
    assert any("사후 확인: i-1 state=running" in n for n in notes)


def test_a_failing_start_is_reported_and_the_next_server_is_still_restored():
    problems, cloud, _, _ = run(["i-1", "i-2"], {"i-1": ["stopped"], "i-2": ["stopped", "running"]}, fail=["i-1"])
    assert cloud.started == ["i-2"] and problems == ["i-1 재시작 실패(RuntimeError)"]


def test_a_server_that_does_not_reach_running_is_reported():
    problems, cloud, audit, _ = run(["i-1"], {"i-1": ["stopped", "pending"]})
    assert cloud.started == ["i-1"] and problems == ["i-1 재시작 미확인(pending)"]
    assert audit.entries[-1]["details"]["state"] == "pending"                                      # 기록에는 실제 상태가 남는다


def test_lookup_errors_are_reported_instead_of_raising():
    problems, cloud, _, _ = run(["i-1"], {"i-1": [RuntimeError("boom")]})
    assert cloud.started == [] and problems and "조회 오류(RuntimeError)" in problems[0]


def test_the_idle_step_raises_after_writing_its_record_so_the_runner_does_not_call_it_done():
    src = inspect.getsource(l2_idle.main)
    assert src.index("l2_idle{result_suffix(region)}.md\").write_text") < src.index("raise IdleIncompleteError") or src.index(".write_text") < src.index("raise IdleIncompleteError")
    assert "targets[0]" not in src                                                                 # 첫 번째 서버만 다루던 옛 코드가 남아 있지 않다
    assert issubclass(IdleIncompleteError, RuntimeError) and not issubclass(IdleIncompleteError, SystemExit)
    assert 'r.outcome != "EXECUTED"' in src                                                       # 중지 보류 등 비정상 결과도 문제로 본다


# ---- 자동 리뷰: 재시작을 확인하지 못했는데 복구 성공으로 기록하던 문제 ----
def _events(audit):
    return [(e["event"], e["code"], e["resource_id"]) for e in audit.entries]


def test_a_confirmed_restart_is_recorded_as_resumed_and_only_then():
    problems, _, audit, _ = run(["i-1"], {"i-1": ["stopped", "running"]})
    assert problems == [] and _events(audit) == [("resumed", "restarted_by_agent_after_test", "i-1")]


def test_an_unconfirmed_restart_is_a_held_record_not_a_resumed_one():
    problems, _, audit, _ = run(["i-1"], {"i-1": ["stopped", "pending"]})
    assert problems == ["i-1 재시작 미확인(pending)"]
    assert _events(audit) == [("held", "restart_unconfirmed", "i-1")]
    assert audit.entries[-1]["details"]["state"] == "pending" and all(e["event"] != "resumed" for e in audit.entries)


def test_a_failed_restart_and_an_unconfirmed_stop_are_held_records_too():
    problems, _, audit, _ = run(["i-1", "i-2"], {"i-1": ["stopped"], "i-2": ["running"]}, fail=["i-1"])
    assert _events(audit) == [("held", "restart_failed", "i-1"), ("held", "stop_unconfirmed", "i-2")]
    assert len(problems) == 2


def test_the_result_document_does_not_claim_recovery_when_something_is_unconfirmed():
    import inspect
    src = inspect.getsource(l2_idle.main)
    assert "정리 대기 (정상으로 끝나지 않음)" in src and "복구는 확인되지 않았다" in src
    assert "if not problems else" in src                                                        # 복구 문장은 문제가 없을 때만 쓴다


# ---- 자동 리뷰: 이번 실행이 중지하지 않은 서버는 다시 시작하지 않는다 ----
from types import SimpleNamespace as NS

from server_guard.l2_idle import StopRecorder, classify_stops


class Inner:
    def __init__(self, fail=()):
        self.fail, self.calls, self.extra = set(fail), [], "value"

    def stop(self, iid):
        self.calls.append(iid)
        if iid in self.fail:
            raise RuntimeError("stop failed")
        return "ok"


def test_the_recorder_remembers_only_stop_calls_that_succeeded_and_passes_everything_else_through():
    inner = Inner(fail=["i-2"])
    rec = StopRecorder(inner)
    assert rec.stop("i-1") == "ok" and rec.extra == "value"
    with pytest.raises(RuntimeError):
        rec.stop("i-2")
    assert rec.stopped == ["i-1"] and inner.calls == ["i-1", "i-2"]


def test_a_server_someone_else_stopped_is_not_restarted_by_this_run():
    """실행기는 이미 중지된 서버에 대해 중지 호출 없이 EXECUTED를 돌려준다 — 그 서버를 이번 실행이 켜면 안 된다."""
    audit, notes = AuditLog(lambda: __import__("datetime").datetime(2026, 11, 26)), []
    results = [NS(resource_id="i-1", outcome="EXECUTED", code="ok"), NS(resource_id="i-2", outcome="EXECUTED", code="ok")]
    mine, problems = classify_stops(["i-1", "i-2"], results, ["i-1"], [], audit, notes.append)      # i-2는 이미 중지돼 있어 stop 호출이 없었다
    assert mine == ["i-1"] and problems == []
    assert [(e["event"], e["code"], e["resource_id"]) for e in audit.entries] == [("held", "not_stopped_by_this_run", "i-2")]
    assert any("i-2" in n and "다시 시작하지 않는다" in n for n in notes)
    cloud = Cloud()
    restore_stopped(Ec2({"i-1": ["stopped", "running"]}), cloud, mine, audit, notes.append, sleep=lambda s: None)
    assert cloud.started == ["i-1"]                                                                 # i-2는 시작하지 않는다


def test_when_this_run_stopped_nothing_the_test_is_reported_as_not_established():
    audit = AuditLog(lambda: __import__("datetime").datetime(2026, 11, 26))
    mine, problems = classify_stops(["i-1"], [NS(resource_id="i-1", outcome="EXECUTED", code="ok")], [], [], audit, lambda m: None)
    assert mine == [] and problems and "시험이 성립하지 않았다" in problems[0]
    mine, problems = classify_stops(["i-1"], [NS(resource_id="i-1", outcome="HELD", code="x")], [], ["i-1 → HELD(x)"], audit, lambda m: None)
    assert mine == [] and problems == []                                                            # 이미 파이프라인 문제로 보고되면 중복해서 적지 않는다


def test_the_idle_main_uses_the_recorder_and_restores_only_what_it_stopped():
    src = inspect.getsource(l2_idle.main)
    assert "StopRecorder(cloud)" in src and "Pipeline(cloud=recorder" in src and "restore_stopped(ec2, cloud, mine" in src
    assert "for t in targets]" not in src.split("restore_stopped(")[1][:60]                         # 최초 대상 전체를 복구 대상으로 넘기지 않는다


# ---- 자동 리뷰: 중지 응답이 유실돼도 이 실행이 멈춘 서버는 복구 대상에 남는다 ----
from server_guard.port import AccessDenied, CloudTimeout, CloudUnavailable, NotSupported


class FailingInner:
    def __init__(self, error):
        self.error = error

    def stop(self, iid):
        raise self.error


@pytest.mark.parametrize("error", [CloudTimeout("응답 유실"), CloudUnavailable("연결 끊김")])
def test_a_stop_whose_outcome_is_unknown_is_still_tracked_for_recovery(error):
    rec = StopRecorder(FailingInner(error))
    with pytest.raises(type(error)):
        rec.stop("i-1")
    assert rec.stopped == ["i-1"]                                                                    # 요청이 반영돼 서버가 멈췄을 수 있다


@pytest.mark.parametrize("error", [AccessDenied("denied"), NotSupported("no")])
def test_a_stop_that_clearly_did_not_happen_is_not_tracked(error):
    rec = StopRecorder(FailingInner(error))
    with pytest.raises(type(error)):
        rec.stop("i-1")
    assert rec.stopped == []


def test_a_server_whose_stop_response_was_lost_but_did_stop_is_started_again_and_one_that_did_not_stop_is_reported():
    audit, notes = AuditLog(lambda: __import__("datetime").datetime(2026, 11, 26)), []
    # 응답이 유실된 요청 두 건: i-1은 실제로 멈췄고(stopped → running), i-2는 멈추지 않았다(계속 running)
    mine, extra = classify_stops(["i-1", "i-2"], [NS(resource_id="i-1", outcome="UNKNOWN", code="x"), NS(resource_id="i-2", outcome="UNKNOWN", code="x")],
                                 ["i-1", "i-2"], ["i-1 → UNKNOWN(x)", "i-2 → UNKNOWN(x)"], audit, notes.append)
    assert mine == ["i-1", "i-2"]
    cloud = Cloud()
    problems = restore_stopped(Ec2({"i-1": ["stopped", "running"], "i-2": ["running"]}), cloud, mine, audit, notes.append, sleep=lambda s: None)
    assert cloud.started == ["i-1"] and problems == ["i-2 중지 미확인(running)"]                    # 멈추지 않은 서버는 시작하지 않고 문제로 남긴다
