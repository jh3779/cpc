"""기획서 7-2절 삭제 게이트 판정표를 한 줄씩 시험한다. 오래된 기준(24시간)은 시험용 매개변수이며 성공 기준 수치가 아니다."""
from datetime import timedelta

import pytest

from server_guard.gate import Verdict, evaluate_delete

from conftest import World


def run(w, approval, rid, action="delete"):
    return evaluate_delete(cloud=w.cloud, ledger=w.ledger, **w.gate(approval, rid, action))


def good_world():
    w = World()
    iid, vid = w.instance_with_volume()
    w.backup(vid)
    return w, iid, vid


def test_all_conditions_met_allows():
    w, iid, _ = good_world()
    d = run(w, w.approval(iid), iid)
    assert (d.verdict, d.code) == (Verdict.ALLOW, "ok")


@pytest.mark.parametrize("over,code", [
    ({"approver": "stranger"}, "unauthorized_approver"),
    ({"resource_id": "i-9999"}, "resource_mismatch"),
    ({"action": "terminate"}, "action_mismatch"),
    ({"policy_version": "v0"}, "policy_version_changed"),
])
def test_approval_binding_violations_are_denied(over, code):
    w, iid, _ = good_world()
    d = run(w, w.approval(iid, **over), iid)
    assert (d.verdict, d.code) == (Verdict.DENY, code)


def test_no_approval_expired_and_reused():
    w, iid, _ = good_world()
    assert run(w, None, iid).code == "no_approval"
    ap = w.approval(iid)
    w.clock.advance(timedelta(hours=2))
    assert run(w, ap, iid).code == "approval_expired"
    fresh = w.approval(iid)
    w.ledger.spent.add(fresh.request_id)
    assert (run(w, fresh, iid).verdict, run(w, fresh, iid).code) == (Verdict.DENY, "approval_reused")


def test_out_of_scope_and_missing_target():
    w = World()
    iid, vid = w.instance_with_volume(tags={"env": "keep"})
    w.backup(vid)
    assert run(w, w.approval(iid), iid).code == "out_of_scope"
    assert run(w, w.approval("i-9999"), "i-9999").code == "target_missing"


def test_no_backup_is_denied():
    w = World()
    iid, _ = w.instance_with_volume()
    d = run(w, w.approval(iid), iid)
    assert (d.verdict, d.code) == (Verdict.DENY, "no_backup")


def test_backup_exists_but_restore_check_not_run_is_held():
    w = World()
    iid, vid = w.instance_with_volume()
    w.backup(vid, verify=False)
    d = run(w, w.approval(iid), iid)
    assert (d.verdict, d.code) == (Verdict.HOLD, "restore_pending")


def test_corrupted_backup_fails_restore_and_is_denied():
    w = World()
    iid, vid = w.instance_with_volume()
    w.backup(vid, corrupted=True)
    d = run(w, w.approval(iid), iid)
    assert (d.verdict, d.code) == (Verdict.DENY, "restore_failed")


def test_stale_backup_is_held_not_denied():
    w = World()
    iid, vid = w.instance_with_volume()
    w.backup(vid, age=timedelta(days=5))           # 복원은 되지만 오래됨
    d = run(w, w.approval(iid), iid)
    assert (d.verdict, d.code) == (Verdict.HOLD, "backup_stale")


def test_activity_after_approval_is_denied():
    w, iid, _ = good_world()
    ap = w.approval(iid)
    w.clock.advance(timedelta(minutes=1))
    w.fake.touch(iid)                              # 승인 뒤 사용자가 다시 씀
    assert run(w, ap, iid).code == "activity_after_approval"


def test_collection_failure_is_held_and_not_success():
    w, iid, _ = good_world()
    w.cloud.inject("get", "fail_before")
    d = run(w, w.approval(iid), iid)
    assert (d.verdict, d.code) == (Verdict.HOLD, "collection_failed")


def test_multi_volume_one_missing_backup_denies_whole_request():
    w = World()
    v1 = w.fake.add_volume(tags={"env": "test"}, data_manifest={"rows": 1, "checksum": "a"})
    v2 = w.fake.add_volume(tags={"env": "test"}, data_manifest={"rows": 2, "checksum": "b"})
    iid = w.fake.add_instance(tags={"env": "test"}, volume_ids=[v1, v2], last_activity_ago=timedelta(days=2), stopped_ago=timedelta(days=2))
    w.backup(v1)                                   # v2는 백업 없음
    d = run(w, w.approval(iid), iid)
    assert (d.verdict, d.code) == (Verdict.DENY, "no_backup")


def test_log_group_with_data_is_held_empty_one_allowed_role_allowed_snapshot_unsupported():
    w = World()
    full = w.fake.add_log_group("/aws/lambda/a", stored_bytes=10, tags={"env": "test"})
    empty = w.fake.add_log_group("/aws/lambda/b", stored_bytes=0, tags={"env": "test"})
    role = w.fake.add_role("r1", tags={"env": "test"})
    vid = w.fake.add_volume(tags={"env": "test"})
    snap = w.fake.seed_snapshot(vid, timedelta(hours=1)); w.fake.set_tag(snap, "env", "test")
    assert run(w, w.approval(full), full).code == "log_data_needs_decision"
    assert run(w, w.approval(empty), empty).verdict is Verdict.ALLOW
    assert run(w, w.approval(role), role).verdict is Verdict.ALLOW
    assert run(w, w.approval(snap), snap).code == "kind_not_supported"


def test_approval_expires_exactly_at_the_expiry_instant():
    w, iid, _ = good_world()
    ap = w.approval(iid)
    w.clock.advance(ap.expires_at - w.clock.now() - timedelta(seconds=1))
    assert run(w, ap, iid).verdict is Verdict.ALLOW                    # 만료 1초 전은 유효
    w.clock.advance(timedelta(seconds=1))
    assert (run(w, ap, iid).verdict, run(w, ap, iid).code) == (Verdict.DENY, "approval_expired")   # 정확히 만료 시각


# ---- 로그 그룹 범위: 태그가 없는 로그 그룹은 이름 접두어로(실제 AWS 시험에서 발견) ----
def test_untagged_log_group_is_out_of_scope_by_default_but_in_scope_by_name_prefix():
    w = World()
    w.fake.add_log_group("/aws/lambda/guard-test-fn", tags={})                    # Lambda가 자동으로 만든 로그 그룹처럼 태그 없음
    ap = w.approval("/aws/lambda/guard-test-fn")
    assert evaluate_delete(cloud=w.cloud, ledger=w.ledger, **w.gate(ap, "/aws/lambda/guard-test-fn")).code == "out_of_scope"
    ok = evaluate_delete(cloud=w.cloud, ledger=w.ledger, scope_prefixes=("/aws/lambda/guard-test-",),
                         **w.gate(ap, "/aws/lambda/guard-test-fn"))
    assert ok.verdict.value == "ALLOW"


def test_log_group_prefix_does_not_widen_scope_for_other_names_or_other_kinds():
    w = World()
    w.fake.add_log_group("/aws/lambda/prod-fn", tags={})
    w.fake.add_log_group("/other/aws/lambda/guard-test-fn", tags={})              # 접두어를 '포함'하지만 '시작'하지 않는다
    w.fake.add_role("guard-test-role", tags={})                                   # 이름이 접두어처럼 보여도 역할에는 적용되지 않는다
    for rid in ("/aws/lambda/prod-fn", "/other/aws/lambda/guard-test-fn", "guard-test-role"):
        d = evaluate_delete(cloud=w.cloud, ledger=w.ledger, scope_prefixes=("/aws/lambda/guard-test-", "guard-test-"),
                            **w.gate(w.approval(rid), rid))
        assert d.code == "out_of_scope", rid


# ---- db_instance 삭제 게이트: 스냅샷·복원 확인 뒤 승인(S0 삭제 게이트 확장) ----
def good_db_world():
    w = World()
    db = w.fake.add_db_instance("sg-gate-db", tags={"env": "test"})
    w.db_backup(db)
    return w, db


def test_db_all_conditions_met_allows():
    w, db = good_db_world()
    d = run(w, w.approval(db), db)
    assert (d.verdict, d.code) == (Verdict.HOLD, "restore_depth_insufficient")     # DB 복원 검사는 늘 얕다 — 기본 요구 깊이(content)에서는 보류(D-067 ②)
    d = evaluate_delete(cloud=w.cloud, ledger=w.ledger, required_depth="shallow", **w.gate(w.approval(db), db, "delete"))
    assert (d.verdict, d.code) == (Verdict.ALLOW, "ok")                            # 깊이 말고는 모든 조건이 맞는다


def test_db_no_backup_is_denied():
    w = World()
    db = w.fake.add_db_instance("sg-nobackup-db", tags={"env": "test"})
    d = run(w, w.approval(db), db)
    assert (d.verdict, d.code) == (Verdict.DENY, "no_backup")


def test_db_backup_exists_but_restore_check_not_run_is_held():
    w = World()
    db = w.fake.add_db_instance("sg-pending-db", tags={"env": "test"})
    w.db_backup(db, verify=False)
    d = run(w, w.approval(db), db)
    assert (d.verdict, d.code) == (Verdict.HOLD, "restore_pending")


def test_db_stale_backup_is_held_not_denied():
    w = World()
    db = w.fake.add_db_instance("sg-stale-db", tags={"env": "test"})
    w.db_backup(db, age=timedelta(days=5))
    d = run(w, w.approval(db), db)
    assert (d.verdict, d.code) == (Verdict.HOLD, "backup_stale")


def test_db_out_of_scope():
    w = World()
    db = w.fake.add_db_instance("sg-scope-db", tags={"env": "keep"})
    w.db_backup(db)
    assert run(w, w.approval(db), db).code == "out_of_scope"


def test_db_access_denied_during_backup_check_is_held_not_crashed(monkeypatch):
    """PR #60 리뷰 필수 수정 1번: DbBackupVerifier.status()의 AccessDenied가 보류로 처리되는지(#58 수정을 리베이스로 상속)."""
    from server_guard.port import AccessDenied
    w, db = good_db_world()
    monkeypatch.setattr(w.db_verifier, "status", lambda rid: (_ for _ in ()).throw(AccessDenied("rds:DescribeDBSnapshots")))
    d = run(w, w.approval(db), db)
    assert (d.verdict, d.code) == (Verdict.HOLD, "collection_failed")


def test_db_without_verifier_is_kind_not_supported():
    """호출자가 db_verifier를 안 넘기면(예: 볼륨 전용으로 짠 기존 호출부) db_instance는 여전히 거부된다 — 조용히 허용되지 않는다."""
    w, db = good_db_world()
    kwargs = w.gate(w.approval(db), db)
    kwargs.pop("db_verifier")
    d = evaluate_delete(cloud=w.cloud, ledger=w.ledger, **kwargs)
    assert d.code == "kind_not_supported"


def test_log_group_prefix_is_empty_string_safe_and_tag_scope_still_works():
    w = World()
    w.fake.add_log_group("/aws/lambda/x", tags={"env": "test"})
    d = evaluate_delete(cloud=w.cloud, ledger=w.ledger, scope_prefixes=("",), **w.gate(w.approval("/aws/lambda/x"), "/aws/lambda/x"))
    assert d.verdict.value == "ALLOW"                                              # 태그 범위는 그대로
    w.fake.add_log_group("/aws/lambda/y", tags={})
    assert evaluate_delete(cloud=w.cloud, ledger=w.ledger, scope_prefixes=("",), **w.gate(w.approval("/aws/lambda/y"), "/aws/lambda/y")).code == "out_of_scope"   # 빈 접두어가 전부를 허용하지 않는다


# ---- 권한 거부·식별 모호는 조용히 통과하지 않고 보류한다(자동 리뷰, #58) ----
def test_access_denied_during_target_lookup_is_held_not_crashed(monkeypatch):
    from server_guard.port import AccessDenied
    w, iid, _ = good_world()
    monkeypatch.setattr(w.cloud, "get", lambda rid: (_ for _ in ()).throw(AccessDenied("rds:DescribeDBInstances")))
    d = run(w, w.approval(iid), iid)
    assert (d.verdict, d.code) == (Verdict.HOLD, "collection_failed")               # 크래시도, 조용한 ALLOW도 아니다


def test_access_denied_during_backup_check_is_held_not_crashed(monkeypatch):
    from server_guard.port import AccessDenied
    w, iid, vid = good_world()
    monkeypatch.setattr(w.verifier, "status", lambda vid: (_ for _ in ()).throw(AccessDenied("rds:DescribeDBSnapshots")))
    d = run(w, w.approval(iid), iid)
    assert (d.verdict, d.code) == (Verdict.HOLD, "collection_failed")


def test_access_denied_during_role_usage_check_is_held_not_allowed(monkeypatch):
    from server_guard.port import AccessDenied
    w = World()
    role = w.fake.add_role("r1", tags={"env": "test"})
    monkeypatch.setattr(w.cloud, "list_inventory",
                        lambda kinds=None: (_ for _ in ()).throw(AccessDenied("lambda:ListFunctions")))
    d = run(w, w.approval(role), role)
    assert d.code == "role_usage_unknown"                                           # "사용처 모름"을 "사용처 없음"으로 읽지 않는다


def test_same_id_across_kinds_is_held_as_ambiguous_not_first_match(monkeypatch):
    """게이트가 확인한 자원과 실제 조치 대상이 어긋나는 것을 막는다 — get()이 모호함을 알리면 보류한다(자동 리뷰 #58)."""
    from server_guard.port import AmbiguousResource
    w = World()
    role = w.fake.add_role("shared-name", tags={"env": "test"})
    monkeypatch.setattr(w.cloud, "get", lambda rid: (_ for _ in ()).throw(AmbiguousResource(rid)))
    d = run(w, w.approval(role), role)
    assert (d.verdict, d.code) == (Verdict.HOLD, "resource_ambiguous")
