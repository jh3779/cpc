"""삭제 게이트는 백업의 복원 검사가 **요구 깊이**(기본 `content`)만큼 통과했을 때만 허용한다(D-067 ②).

고치기 전에는 게이트가 `RestoreCheck.level`을 보지 않아, 임시 볼륨이 만들어지는지만 본 얕은 검사로도 삭제가 허용됐다(정리 사례표 E08).
"""
from datetime import timedelta

import pytest

from server_guard.executor import IntentLog, execute_delete
from server_guard.gate import Verdict, evaluate_delete
from server_guard.model import RESTORE_LEVELS, RestoreCheck, restore_depth_ok
from server_guard.audit import AuditLog
from server_guard.backup import BackupVerifier
from server_guard.pipeline import Pipeline, ScriptedChannel
from server_guard.provision_expiry import ExpiryProposer

from conftest import MANIFEST, World


def world_with_volume(manifest=MANIFEST):
    w = World()
    vid = w.fake.add_volume(tags={"env": "test"}, age=timedelta(days=12), data_manifest=manifest)
    w.backup(vid)
    return w, vid


def judge(w, rid, **over):
    return evaluate_delete(cloud=w.cloud, ledger=w.ledger, **{**w.gate(w.approval(rid), rid, "delete"), **over})


class Stub:
    """복원 검사 결과를 그대로 정해 주는 검증기 — 어댑터가 어떤 값을 돌려줘도 게이트가 어떻게 읽는지 본다."""
    def __init__(self, real, check):
        self.real, self.check = real, check

    def status(self, rid):
        st = self.real.status(rid)
        return type(st)(st.snapshot_id, st.age, self.check)


def test_grades_are_ordered_and_unknown_names_never_satisfy():
    assert RESTORE_LEVELS == ("shallow", "block_integrity", "filesystem_readable", "content")
    assert restore_depth_ok("content", "content") and restore_depth_ok("content", "shallow")
    assert restore_depth_ok("block_integrity", "block_integrity") and not restore_depth_ok("block_integrity", "content")
    assert not restore_depth_ok("shallow", "block_integrity")
    for bad in ("", "Content", "full", None):
        assert not restore_depth_ok(bad, "shallow"), bad
        assert not restore_depth_ok("content", bad), bad


def test_a_check_that_does_not_say_its_depth_is_read_as_the_shallowest():
    assert RestoreCheck("SUCCEEDED").level == "shallow"


def test_content_verified_backup_is_allowed():
    w, vid = world_with_volume()
    assert (judge(w, vid).verdict, judge(w, vid).code) == (Verdict.ALLOW, "ok")


@pytest.mark.parametrize("level", ["shallow", "block_integrity", "", "full"])
def test_a_success_below_the_required_depth_is_held(level):
    w, vid = world_with_volume()
    d = judge(w, vid, verifier=Stub(w.verifier, RestoreCheck("SUCCEEDED", level)))
    assert (d.verdict, d.code) == (Verdict.HOLD, "restore_depth_insufficient")


@pytest.mark.parametrize("status", ["", "UNKNOWN", "Succeeded"])
def test_a_status_other_than_succeeded_is_never_allowed(status):
    w, vid = world_with_volume()
    d = judge(w, vid, verifier=Stub(w.verifier, RestoreCheck(status, "content")))
    assert (d.verdict, d.code) == (Verdict.HOLD, "restore_pending")


def test_required_depth_is_a_setting_and_an_unknown_requirement_holds():
    w, vid = world_with_volume(manifest=None)                       # 기준 목록 없음 → 얕은 검사만 성공
    assert judge(w, vid).code == "restore_depth_insufficient"
    assert judge(w, vid, required_depth="shallow").verdict is Verdict.ALLOW
    assert judge(w, vid, required_depth="Shallow").verdict is Verdict.HOLD


def test_a_stale_and_shallow_backup_reports_both_reasons():
    w, vid = world_with_volume(manifest=None)
    d = judge(w, vid, max_backup_age=timedelta(seconds=1))
    assert (d.verdict, d.code) == (Verdict.HOLD, "backup_stale")
    assert d.reasons == (f"backup_stale:{vid}", f"restore_depth_insufficient:{vid}")


def test_held_delete_calls_nothing_and_keeps_the_approval():
    w, vid = world_with_volume(manifest=None)
    approval, intents = w.approval(vid), IntentLog()
    res = execute_delete(cloud=w.cloud, ledger=w.ledger, intents=intents, **w.gate(approval, vid, "delete"))
    assert (res.status, res.decision.code) == ("HELD", "restore_depth_insufficient")
    assert vid in {r.id for r in w.fake.list_inventory(["volume"])} and approval.request_id not in w.ledger.spent


def test_database_deletes_are_held_because_their_check_is_always_shallow():
    w = World()
    db = w.fake.add_db_instance("sg-depth-db", tags={"env": "test"})
    w.db_backup(db)
    assert judge(w, db).code == "restore_depth_insufficient"


def test_the_pipeline_does_not_ask_a_person_to_approve_a_delete_it_would_hold():
    w = World()
    vid = w.fake.add_volume(tags={"env": "test", "expires": "2000-01-01"}, age=timedelta(days=12))
    audit = AuditLog(w.clock.now)
    pl = Pipeline(cloud=w.cloud, clock=w.clock, channel=ScriptedChannel(w.clock, {vid: (1, "approve", "owner")}), audit=audit,
                  verifier=BackupVerifier(w.cloud, w.clock.now), proposer=ExpiryProposer())
    out = {r.resource_id: (r.outcome, r.code) for r in pl.run()}
    assert out[vid] == ("HELD", "restore_depth_insufficient"), out
    assert [e for e in audit.entries if e["event"] == "owner_asked" and e["resource_id"] == vid] == []
    assert vid in {r.id for r in w.fake.list_inventory(["volume"])}


def test_the_langgraph_path_does_not_ask_a_person_either(tmp_path):
    """LangGraph 판 흐름도 얕은 검사면 승인 interrupt 없이 보류한다."""
    pytest.importorskip("langgraph")
    from server_guard.graph import GuardRuntime, run_to_completion

    w = World()
    vid = w.fake.add_volume(tags={"env": "test", "expires": "2000-01-01"}, age=timedelta(days=12))
    rt = GuardRuntime(w.cloud, w.clock, ScriptedChannel(w.clock, {vid: (5, "approve", "owner")}), proposer=ExpiryProposer(), active_functions=set())
    out = run_to_completion(rt, tmp_path / "ckpt.pkl")
    assert out["payloads"] == []
    assert [(r["resource_id"], r["outcome"], r["code"]) for r in out["state"]["results"]] == [(vid, "HELD", "restore_depth_insufficient")]
    assert vid in {r.id for r in w.fake.list_inventory(["volume"])}
