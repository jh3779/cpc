import pytest

from server_guard.executor import ExecResult, IntentLog, ensure_snapshot, execute_delete, execute_stop, resolve_unknown_dispatch, resume
from server_guard.gate import Ledger
from datetime import timedelta

from server_guard.audit import AuditLog
from server_guard.port import AccessDenied, CloudUnavailable, ResourceInUse
from server_guard.wrappers import Policy

from conftest import World


@pytest.fixture(autouse=True)
def _instances_are_on_the_allow_list(monkeypatch):
    """이 파일은 해제의 흐름(선점·감사·복구)을 본다 — 「기록 없음」 경로의 허용 목록은 열어 두고, 기본값(빈 목록)은 `test_resolve_provider_records.py`가 본다."""
    from server_guard import executor
    monkeypatch.setattr(executor, "DUPLICATE_DELETE_HARMLESS_KINDS", frozenset({"instance"}))


def run_delete(w, approval, rid):
    return execute_delete(cloud=w.cloud, ledger=w.ledger, intents=w.intents, **w.gate(approval, rid))


def delete_events(w, rid):
    return [e for e in w.fake.lookup_events(w.clock.now().replace(year=2000)) if e.resource_id == rid
            and e.name in ("TerminateInstances", "DeleteVolume")]


def good_world():
    w = World(); iid, vid = w.instance_with_volume(); w.backup(vid)
    return w, iid


def test_ensure_snapshot_creates_exactly_one_even_if_response_is_lost(world):
    vid = world.fake.add_volume(tags={"env": "test"})
    world.cloud.inject("create_snapshot", "drop_response")             # 만들어졌지만 응답 유실
    sid = ensure_snapshot(world.cloud, vid, "req-1")
    assert len(world.fake.list_snapshots(vid)) == 1 and world.fake.list_snapshots(vid)[0].id == sid
    assert ensure_snapshot(world.cloud, vid, "req-1") == sid           # 같은 요청 ID는 재사용
    assert len(world.fake.list_snapshots(vid)) == 1


def test_ensure_snapshot_retries_after_failure_before_apply_and_gives_up_eventually(world):
    vid = world.fake.add_volume(tags={"env": "test"})
    world.cloud.inject("create_snapshot", "fail_before", times=2)
    ensure_snapshot(world.cloud, vid, "req-2")
    assert len(world.fake.list_snapshots(vid)) == 1
    world.cloud.inject("create_snapshot", "fail_before", times=5)
    with pytest.raises(CloudUnavailable):
        ensure_snapshot(world.cloud, vid, "req-3", max_attempts=2)
    assert len(world.fake.list_snapshots(vid)) == 1                    # 중복 생성 없음


def test_execute_stop_is_idempotent_and_handles_lost_response(world):
    iid = world.fake.add_instance(tags={"env": "test"})
    world.cloud.inject("stop", "drop_response")
    assert execute_stop(world.cloud, iid) == "EXECUTED"
    assert execute_stop(world.cloud, iid) == "EXECUTED"
    assert world.cloud.calls["stop"] == 1                              # 이미 멈춘 걸 알고 다시 호출 안 함


def test_execute_stop_unknown_on_failure_and_denied_out_of_scope(world):
    a = world.fake.add_instance(tags={"env": "test"}); b = world.fake.add_instance(tags={"env": "keep"})
    world.cloud.inject("stop", "fail_before")
    assert execute_stop(world.cloud, a) == "UNKNOWN"
    assert execute_stop(world.cloud, b) == "DENIED"


def test_happy_path_executes_once_spends_approval_and_blocks_reuse():
    w, iid = good_world()
    ap = w.approval(iid)
    r = run_delete(w, ap, iid)
    assert r.status == "EXECUTED" and ap.request_id in w.ledger.spent and not w.intents.pending()
    assert len(delete_events(w, iid)) == 1
    again = run_delete(w, ap, iid)
    assert (again.status, again.decision.code) == ("DENIED", "approval_reused")
    assert len(delete_events(w, iid)) == 1


def test_lost_response_on_delete_is_confirmed_by_rereading_state():
    w, iid = good_world()
    w.cloud.inject("delete", "drop_response")
    r = run_delete(w, w.approval(iid), iid)
    assert r.status == "EXECUTED" and len(delete_events(w, iid)) == 1


def test_failure_before_apply_is_unknown_not_success_then_the_owner_resolves_and_a_new_approval_runs_once():
    """결과를 모르는 채 선점이 남으면(D-067 ①·D-071 ⓒ) 그 승인은 끝이다 — 같은 승인은 다시 쓸 수 없고 **새 승인**으로 게이트를 처음부터
    통과해야 한다. 호출이 닿았는지 모르는 채 대상이 그대로 보이면 복구는 의도를 **열어 두고**(새 승인도 막힘), 사람이 확인해 닫은 뒤에야
    새 승인이 실행된다(블랙보드 설계 3-6의 ⓐ′). (12-01 전에는 같은 승인으로 재실행했고, 이 변경 전에는 복구가 의도를 닫았다.)"""
    w, iid = good_world()
    ap = w.approval(iid)
    w.cloud.inject("delete", "fail_before")
    r = run_delete(w, ap, iid)
    assert r.status == "UNKNOWN" and ap.request_id not in w.ledger.spent
    again = run_delete(w, ap, iid)                                       # 복구 전 같은 승인: 선점이 남아 있어 거부
    assert (again.status, again.decision.code) == ("DENIED", "approval_reused")
    # 호출이 나갔을 수 있는데(실패로 돌아왔어도 닿았는지 모른다) 대상이 그대로 보인다 — 호출 전 중단으로 닫지 않고 열어 둔다(`dispatching`, 블랙보드 설계 3-6의 ⓐ′)
    assert resume(w.cloud, w.ledger, w.intents) == {ap.request_id: "UNKNOWN_CALL_OUTCOME"} and ap.request_id in w.ledger.spent
    assert run_delete(w, ap, iid).decision.code == "approval_reused"     # 복구 뒤에도 같은 승인은 끝
    new = w.approval(iid, request_id="req-new")
    assert run_delete(w, new, iid).decision.code == "call_outcome_unknown"   # 열려 있는 동안 새 승인도 같은 대상의 삭제를 부르지 못한다
    assert resolve_unknown_dispatch(w.intents, ap.request_id, cloud=w.cloud, audit=AuditLog(w.clock.now), resolved_by="owner",
                                    evidence_kind="no_call_record_after_wait", evidence_ref="CloudTrail 조회: 공급자에 닿기 전에 실패한 호출 — 삭제 호출 기록 없음",
                                    now=w.clock.now() + timedelta(hours=1), min_wait=timedelta(minutes=30))      # 사람이 확인해 닫는다(증거·기다린 시간·감사 기록)
    assert run_delete(w, new, iid).status == "EXECUTED"
    assert len(delete_events(w, iid)) == 1


def test_crash_after_delete_before_ledger_is_recovered_without_second_delete():
    w, iid = good_world()
    ap = w.approval(iid)
    w.intents.record(ap.request_id, "delete", iid)                     # 의도 기록 후
    w.fake.delete(iid)                                                 # 삭제는 됐는데 장부 기록 전에 죽음
    restored_ledger, restored_log = Ledger.from_dict(w.ledger.to_dict()), IntentLog.from_list(w.intents.to_list())
    assert resume(w.cloud, restored_ledger, restored_log) == {ap.request_id: "RECOVERED_EXECUTED"}
    assert ap.request_id in restored_ledger.spent and not restored_log.pending()
    assert len(delete_events(w, iid)) == 1


def test_restart_with_persisted_state_does_not_execute_twice():
    w, iid = good_world()
    ap = w.approval(iid)
    assert run_delete(w, ap, iid).status == "EXECUTED"
    w.ledger, w.intents = Ledger.from_dict(w.ledger.to_dict()), IntentLog.from_list(w.intents.to_list())  # 재시작
    assert run_delete(w, ap, iid).status == "DENIED"
    assert len(delete_events(w, iid)) == 1


def test_policy_without_delete_right_denies_real_delete_even_after_gate_allows():
    w = World(Policy(allow_snapshot=True, allow_delete=False))         # 스냅샷은 되고 삭제는 안 되는 정책
    iid, vid = w.instance_with_volume()
    w.backup(vid)
    r = run_delete(w, w.approval(iid), iid)
    assert (r.status, r.decision.code) == ("DENIED", "access_denied")
    assert w.fake.get(iid).state == "stopped"                          # 실제 삭제는 일어나지 않음


def test_v01_policy_cannot_start_restore_checks_so_the_gate_can_never_allow():
    """발견: 시험 C의 v01 정책에는 스냅샷 권한이 없어 복원 검사를 시작할 수 없다 → 정책 v02(스냅샷·복원 권한)가 필요하다."""
    w = World(Policy.v01())
    iid, vid = w.instance_with_volume()
    w.fake.seed_snapshot(vid, timedelta(hours=1))
    with pytest.raises(AccessDenied):
        w.verifier.request(vid)


def test_request_lost_before_apply_is_unknown_never_success_for_delete_and_stop():
    w, iid = good_world()
    ap = w.approval(iid)
    w.cloud.inject("delete", "timeout_before")
    r = run_delete(w, ap, iid)
    assert r.status == "UNKNOWN" and ap.request_id not in w.ledger.spent       # 삭제가 안 됐는데 성공으로 세지 않는다
    assert w.fake.get(iid).state == "stopped" and delete_events(w, iid) == []
    w2 = World(); other = w2.fake.add_instance(tags={"env": "test"})
    w2.cloud.inject("stop", "timeout_before")
    assert execute_stop(w2.cloud, other) == "UNKNOWN" and w2.fake.get(other).state == "running"


def _refuse_in_use(resource_id, kind=None):
    raise ResourceInUse(resource_id)


def test_delete_refused_as_in_use_is_denied_and_the_approval_is_not_spent():
    """게이트가 허용해도 클라우드가 「아직 쓰는 중」으로 삭제를 거부하면(ResourceInUse — 예: 프로파일이 담은 역할, 붙어 있는 볼륨)
    예외를 밖으로 흘리지 않고 거부로 돌려준다. 삭제는 일어나지 않았으므로 승인은 쓰지 않고 의도는 닫는다."""
    w, iid = good_world()
    ap = w.approval(iid)
    w.cloud.delete = _refuse_in_use
    r = run_delete(w, ap, iid)
    assert (r.status, r.decision.code) == ("DENIED", "resource_in_use")
    assert ap.request_id not in w.ledger.spent and not w.intents.pending()
    assert delete_events(w, iid) == []


def test_in_use_refusal_is_recorded_in_the_audit_log():
    w, iid = good_world()
    ap = w.approval(iid)
    log = AuditLog(w.clock.now)
    w.cloud.delete = _refuse_in_use
    execute_delete(cloud=w.cloud, ledger=w.ledger, intents=w.intents, audit=log, **w.gate(ap, iid))
    assert [(e["event"], e.get("code")) for e in log.entries][-1] == ("denied", "resource_in_use")
    assert log.verify() == []
