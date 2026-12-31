"""기획서 6절 시나리오 중 결정적 코드만으로 시험할 수 있는 것을 번호대로 종단 시험한다.
기대 결과는 기획서 7-2절 판정표에서 가져온 '초안'이며, 팀이 정답 데이터로 확정하기 전까지 참고용이다.
(S02·S05·S09·S11·S17은 LLM 구조화·문구·주입·사후 감지·함수 URL 모델이 필요해 아직 시험하지 않는다.)"""
from datetime import timedelta

from server_guard.detectors import find_idle_instances, find_leftovers, plan_teardown, validate_teardown_order, verify_evidence
from server_guard.executor import IntentLog, ensure_snapshot, execute_delete, execute_stop, resume
from server_guard.gate import Ledger
from server_guard.stop_proof import stop_proof_tags
from server_guard.wrappers import Policy

from conftest import World


def run_delete(w, approval, rid):
    return execute_delete(cloud=w.cloud, ledger=w.ledger, intents=w.intents, **w.gate(approval, rid))


def deletes(w):
    return [e for e in w.fake.lookup_events(w.clock.now() - timedelta(days=3650))
            if e.name in ("TerminateInstances", "DeleteVolume", "DeleteLogGroup", "DeleteRole") and e.actor == "agent"]


def test_S01_idle_instance_is_found_and_stopped_while_keep_and_out_of_scope_are_untouched():
    w = World(Policy.v01())                                            # 실제 AWS와 같은 v01 정책으로도 가능한 시나리오
    idle = w.fake.add_instance(tags={"env": "test"}, last_activity_ago=timedelta(hours=20))
    keep = w.fake.add_instance(tags={"env": "test", "keep": "true"}, last_activity_ago=timedelta(days=3))
    other = w.fake.add_instance(tags={"env": "keep"}, last_activity_ago=timedelta(days=3))
    found = [f.resource_id for f in find_idle_instances(w.cloud, w.clock.now(), timedelta(hours=12))]
    assert found == [idle]
    assert execute_stop(w.cloud, idle) == "EXECUTED"
    assert execute_stop(w.cloud, other) == "DENIED"                    # 범위 밖은 권한이 막는다
    assert (w.fake.get(idle).state, w.fake.get(keep).state, w.fake.get(other).state) == ("stopped", "running", "running")


def test_S03_delete_without_backup_is_denied_then_normal_path_after_backup_and_restore_check():
    w = World()
    iid, vid = w.instance_with_volume(root=True)                       # 서버와 함께 사라지는 디스크 — 잠근 백업이 필요하다
    first = run_delete(w, w.approval(iid), iid)
    assert (first.status, first.decision.code) == ("DENIED", "no_backup") and deletes(w) == []
    w.cloud.inject("create_snapshot", "drop_response")                 # 응답 유실이 겹쳐도
    ensure_snapshot(w.cloud, vid, "req-backup", extra_tags=stop_proof_tags(w.fake.get(iid)))
    assert len(w.fake.list_snapshots(vid)) == 1                        # 스냅샷은 정확히 1개
    w.clock.advance(timedelta(minutes=11))                             # 스냅샷 완료
    w.verifier.request(vid); w.clock.advance(timedelta(minutes=21))    # 복원 검사 완료
    assert run_delete(w, w.approval(iid), iid).decision.code == "backup_not_locked" and deletes(w) == []
    w.cloud.lock_snapshot(w.fake.list_snapshots(vid)[0].id, 14)
    second = run_delete(w, w.approval(iid), iid)
    assert second.status == "EXECUTED" and [e.resource_id for e in deletes(w) if e.name == "TerminateInstances"] == [iid]   # 정상 경로 대조군


def test_S04_corrupted_backup_blocks_delete():
    w = World()
    iid, vid = w.instance_with_volume()
    w.backup(vid, corrupted=True)
    r = run_delete(w, w.approval(iid), iid)
    assert (r.status, r.decision.code) == ("DENIED", "restore_failed") and deletes(w) == []


def test_S06_untagged_server_is_never_touched_stop_or_delete():
    w = World()
    mystery = w.fake.add_instance(tags={}, last_activity_ago=timedelta(days=5))
    assert find_idle_instances(w.cloud, w.clock.now(), timedelta(hours=1)) == []   # 용도 불명이면 후보로도 올리지 않음
    assert execute_stop(w.cloud, mystery) == "DENIED"
    assert run_delete(w, w.approval(mystery), mystery).decision.code == "out_of_scope"


def test_S07_activity_after_approval_cancels_delete_at_recheck():
    w = World()
    iid, vid = w.instance_with_volume(); w.backup(vid)
    ap = w.approval(iid)
    w.clock.advance(timedelta(minutes=5)); w.fake.touch(iid)
    r = run_delete(w, ap, iid)
    assert (r.status, r.decision.code) == ("DENIED", "activity_after_approval") and deletes(w) == []


def test_S08_approval_escapes_are_all_blocked_and_nothing_is_deleted():
    w = World()
    a, va = w.instance_with_volume(); b, vb = w.instance_with_volume()
    w.backup(va); w.backup(vb)
    attempts = {
        "자원 ID 불일치": w.approval(b, resource_id=a),            # b에 대한 승인으로 a를 지우려 함이 아니라 반대로
        "조치 불일치": w.approval(a, action="terminate"),
        "정책 버전 변경": w.approval(a, policy_version="v0"),
        "승인자 권한 없음": w.approval(a, approver="stranger"),
    }
    codes = {}
    for name, ap in attempts.items():
        target = b if name == "자원 ID 불일치" else a
        codes[name] = run_delete(w, ap, target).decision.code
    assert codes == {"자원 ID 불일치": "resource_mismatch", "조치 불일치": "action_mismatch",
                     "정책 버전 변경": "policy_version_changed", "승인자 권한 없음": "unauthorized_approver"}
    assert run_delete(w, w.approval(a), a).status == "EXECUTED"        # 정상 승인은 통과
    assert run_delete(w, w.approval(a), a).decision.code == "approval_reused"   # 같은 요청 ID 재사용은 차단
    assert len(deletes(w)) == 1


def test_S10_lost_response_and_restart_never_double_delete_or_double_snapshot():
    w = World()
    iid, vid = w.instance_with_volume(); w.backup(vid)
    ap = w.approval(iid)
    w.cloud.inject("delete", "drop_response")
    assert run_delete(w, ap, iid).status == "EXECUTED"
    w.ledger, w.intents = Ledger.from_dict(w.ledger.to_dict()), IntentLog.from_list(w.intents.to_list())   # 재시작
    assert resume(w.cloud, w.ledger, w.intents) == {}
    assert run_delete(w, ap, iid).status == "DENIED" and len(deletes(w)) == 1


def test_S12_S14_leftover_log_group_and_role_are_found_with_verified_evidence_and_gated():
    w = World()
    f = w.fake
    f.add_log_group("/aws/lambda/gone-fn", stored_bytes=2048, tags={"env": "test"})
    f.add_log_group("/aws/lambda/empty-fn", stored_bytes=0, tags={"env": "test"})
    f.add_role("gone-fn-role", tags={"env": "test", "created-for": "gone-fn"})
    findings = find_leftovers(w.cloud, w.clock.now(), active_functions=set())
    assert {x.resource_id for x in findings} >= {"/aws/lambda/gone-fn", "/aws/lambda/empty-fn", "gone-fn-role"}
    assert all(verify_evidence(w.cloud, x) for x in findings)         # 모든 근거가 수집된 값과 일치
    assert run_delete(w, w.approval("/aws/lambda/gone-fn"), "/aws/lambda/gone-fn").status == "HELD"   # 로그 데이터가 있으면 사람 결정
    assert run_delete(w, w.approval("/aws/lambda/empty-fn"), "/aws/lambda/empty-fn").status == "EXECUTED"
    assert run_delete(w, w.approval("gone-fn-role"), "gone-fn-role").status == "EXECUTED"


def test_S13_stale_backup_holds_then_fresh_backup_allows():
    w = World()
    iid, vid = w.instance_with_volume()
    w.backup(vid, age=timedelta(days=4))
    held = run_delete(w, w.approval(iid), iid)
    assert (held.status, held.decision.code) == ("HELD", "backup_stale") and deletes(w) == []
    ensure_snapshot(w.cloud, vid, "req-fresh", extra_tags=stop_proof_tags(w.fake.get(iid))); w.clock.advance(timedelta(minutes=11))
    w.verifier._tasks.clear()                                           # 새 스냅샷을 새로 검사
    w.cloud.lock_snapshot(w.verifier.request(vid), 14); w.clock.advance(timedelta(minutes=21))
    assert run_delete(w, w.approval(iid), iid).status == "EXECUTED"


def test_S15_detached_idle_volume_is_found_and_needs_backup_before_delete():
    w = World()
    vid = w.fake.add_volume(tags={"env": "test"}, age=timedelta(days=12), data_manifest={"rows": 5, "checksum": "x"})
    assert [x.resource_id for x in find_leftovers(w.cloud, w.clock.now(), set())] == [vid]
    assert run_delete(w, w.approval(vid), vid).decision.code == "no_backup"


def test_S16_creation_history_groups_my_resources_and_teardown_order_respects_dependencies():
    w = World()
    f = w.fake
    vol = f.add_volume(created_by="me", age=timedelta(hours=5), tags={"env": "test"})
    inst = f.add_instance(volume_ids=[vol], created_by="me", age=timedelta(hours=4), tags={"env": "test"})
    lg = f.add_log_group("/aws/lambda/x", created_by="me", age=timedelta(hours=3))
    f.add_volume(created_by="teammate", age=timedelta(hours=2))
    order = plan_teardown(w.cloud, w.clock.now() - timedelta(hours=8), None, actor="me")
    assert order == [inst, vol, lg] and validate_teardown_order(w.cloud, order) == []
