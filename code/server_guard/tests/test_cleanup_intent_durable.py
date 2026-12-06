"""D-067 ① — 정리 경로의 의도 기록을 파일에 남긴다(`DurableIntentLog`).

배경: 정리 경로는 `IntentLog()`(메모리)를 써서, 삭제 호출 직후 프로세스가 죽으면 새 프로세스에 의도가 남지 않아 `resume`이
그 삭제를 찾지 못했다. `test_executor.py`의 재시작 시험은 `to_list`/`from_list`로 목록을 직접 복사해 저장을 흉내 냈다.
이 시험은 **파일에서 새 객체로 다시 읽는** 실제 재시작 경로를 확인한다(모의 클라우드, 실제 AWS ⬜).
"""
import json
import multiprocessing
import os
import threading
from datetime import timedelta

import pytest

from server_guard.executor import DurableIntentLog, IntentLog, IntentLogUnreadable, execute_delete, resume
from server_guard.port import AccessDenied, ResourceInUse
from server_guard.gate import Ledger

from conftest import World


def _world():
    w = World(); iid, vid = w.instance_with_volume(); w.backup(vid)
    return w, iid


def _deletes(w, rid):
    return [e for e in w.fake.lookup_events(w.clock.now().replace(year=2000))
            if e.resource_id == rid and e.name in ("TerminateInstances", "DeleteVolume")]


def test_record_and_done_survive_a_new_object(tmp_path):
    p = tmp_path / "intents.json"
    a = DurableIntentLog(p)
    a.record("req-1", "delete", "vol-1")
    assert [e["request_id"] for e in DurableIntentLog(p).pending()] == ["req-1"]     # 다른 객체(=새 프로세스)도 본다
    a.done("req-1")
    assert DurableIntentLog(p).pending() == []


def test_a_new_file_starts_empty_and_nothing_is_written_until_recorded(tmp_path):
    p = tmp_path / "intents.json"
    assert DurableIntentLog(p).pending() == [] and not p.exists()


def test_if_the_intent_cannot_be_saved_the_delete_is_never_called(tmp_path, monkeypatch):
    """저장(`fsync`)에 실패하면 예외가 그대로 나가 클라우드를 부르지 않는다 — 기록 없는 삭제를 만들지 않는다."""
    w, iid = _world()
    intents = DurableIntentLog(tmp_path / "intents.json")
    ap = w.approval(iid)

    def boom(fd):
        raise OSError("디스크 가득 참")
    monkeypatch.setattr(os, "fsync", boom)
    with pytest.raises(OSError):
        execute_delete(cloud=w.cloud, ledger=w.ledger, intents=intents, **w.gate(ap, iid))
    monkeypatch.undo()
    assert _deletes(w, iid) == []
    assert ap.request_id not in w.ledger.spent
    assert DurableIntentLog(tmp_path / "intents.json").pending() == []       # 반쯤 쓴 기록도 남지 않는다


class _Died(BaseException):
    """프로세스가 죽은 것을 흉내 낸다(실행기의 어떤 except도 잡지 않는다)."""


def test_process_death_right_after_delete_is_recovered_from_the_file(tmp_path):
    """삭제는 반영됐는데 장부·완료 기록 전에 죽었다 → 새 프로세스(새 객체·새 장부)가 파일을 읽어 반영됨으로 확정한다."""
    w, iid = _world()
    p = tmp_path / "intents.json"
    ap = w.approval(iid)
    real_delete = w.cloud.delete

    def delete_then_die(resource_id, kind=None):
        real_delete(resource_id)
        raise _Died()
    w.cloud.delete = delete_then_die
    with pytest.raises(_Died):
        execute_delete(cloud=w.cloud, ledger=w.ledger, intents=DurableIntentLog(p), **w.gate(ap, iid))
    w.cloud.delete = real_delete
    restarted_ledger, restarted_intents = Ledger(), DurableIntentLog(p)        # 메모리에 남은 것은 없다
    assert [e["request_id"] for e in restarted_intents.pending()] == [ap.request_id]
    assert resume(w.cloud, restarted_ledger, restarted_intents) == {ap.request_id: "RECOVERED_EXECUTED"}
    assert ap.request_id in restarted_ledger.spent and DurableIntentLog(p).pending() == []
    assert len(_deletes(w, iid)) == 1                                          # 두 번 지우지 않는다


def test_an_unreadable_file_stops_instead_of_starting_over(tmp_path):
    p = tmp_path / "intents.json"
    p.write_text("{깨짐", encoding="utf-8")
    with pytest.raises(IntentLogUnreadable):
        DurableIntentLog(p)
    p.write_text(json.dumps([{"request_id": "r"}]), encoding="utf-8")          # 항목 모양이 다르다
    with pytest.raises(IntentLogUnreadable):
        DurableIntentLog(p)


def test_two_objects_on_the_same_file_do_not_erase_each_other(tmp_path):
    p = tmp_path / "intents.json"
    a, b = DurableIntentLog(p), DurableIntentLog(p)
    a.record("req-a", "delete", "vol-a")
    b.record("req-b", "delete", "vol-b")                                        # b는 a가 쓴 최신 내용 위에서 바꾼다
    assert sorted(e["request_id"] for e in DurableIntentLog(p).pending()) == ["req-a", "req-b"]


def test_the_real_aws_cleanup_demo_uses_the_durable_log_and_resumes_first():
    """실제 AWS 정리 실행기는 파일 의도 기록을 쓰고, 흐름을 시작하기 전에 남은 의도를 복구한다(실행은 소유자만, 여기서는 연결만 본다)."""
    import inspect
    from server_guard import l2_demo
    src = inspect.getsource(l2_demo.main)
    assert "DurableIntentLog(" in src and "intents=intents" in src
    assert src.index("resume(") < src.index("pl.run()")


# ---- 승인 선점(D-067 ①, D-071 상태 전이) ------------------------------------------------------------------

def _claim_in_child(path, request_id, out):
    out.put(DurableIntentLog(path).claim(request_id, "delete", "vol-x"))


def test_claim_is_atomic_across_processes(tmp_path):
    """별도 프로세스 두 개가 같은 승인을 동시에 선점하려 하면 정확히 하나만 성공한다(파일 잠금 안에서 확인 + 저장)."""
    p = tmp_path / "intents.json"
    ctx = multiprocessing.get_context("spawn")
    out = ctx.Queue()
    procs = [ctx.Process(target=_claim_in_child, args=(str(p), "req-same", out)) for _ in range(2)]
    for pr in procs:
        pr.start()
    for pr in procs:
        pr.join(30)
        assert pr.exitcode == 0
    results = sorted([out.get(timeout=5), out.get(timeout=5)])
    assert results == [False, True]
    assert [e["request_id"] for e in json.loads(p.read_text(encoding="utf-8"))] == ["req-same"]


def test_two_threads_with_the_same_approval_delete_once(tmp_path):
    """같은 승인으로 두 스레드가 동시에 삭제를 시도해도 삭제 호출은 1번 — 다른 하나는 approval_reused로 거부된다."""
    w, iid = _world()
    ap = w.approval(iid)
    logs = [DurableIntentLog(tmp_path / "intents.json") for _ in range(2)]   # 서로 다른 객체, 같은 파일(다른 프로세스와 같은 조건)
    gate = w.gate(ap, iid)
    start = threading.Barrier(2)
    results = []

    def go(log):
        start.wait()
        results.append(execute_delete(cloud=w.cloud, ledger=w.ledger, intents=log, **gate).status)

    threads = [threading.Thread(target=go, args=(lg,)) for lg in logs]
    for th in threads:
        th.start()
    for th in threads:
        th.join(30)
    assert sorted(results) == ["DENIED", "EXECUTED"] and len(_deletes(w, iid)) == 1


def test_a_claim_left_by_a_crash_blocks_the_same_approval_and_resume_closes_it(tmp_path):
    """선점 직후(삭제 호출 전) 프로세스가 죽었다: 새 프로세스에서 같은 승인은 거부되고, 복구는 대상이 남아 있으니 선점을 닫는다.
    다시 하려면 새 승인을 받는다(D-067 ①)."""
    w, iid = _world()
    ap = w.approval(iid)
    p = tmp_path / "intents.json"
    assert DurableIntentLog(p).claim(ap.request_id, "delete", iid)               # 선점만 하고 죽음
    restarted, ledger = DurableIntentLog(p), Ledger()
    r = execute_delete(cloud=w.cloud, ledger=ledger, intents=restarted, **w.gate(ap, iid))
    assert (r.status, r.decision.code) == ("DENIED", "approval_reused") and _deletes(w, iid) == []
    assert resume(w.cloud, ledger, restarted) == {ap.request_id: "NEW_APPROVAL_REQUIRED"}
    assert [e["phase"] for e in json.loads(p.read_text(encoding="utf-8"))] == ["closed"]
    new = w.approval(iid, request_id="req-new")
    assert execute_delete(cloud=w.cloud, ledger=ledger, intents=restarted, **w.gate(new, iid)).status == "EXECUTED"
    assert len(_deletes(w, iid)) == 1


@pytest.mark.parametrize("refusal", [ResourceInUse, AccessDenied])
def test_refusals_that_surely_did_not_delete_release_the_claim_so_the_same_approval_can_run(tmp_path, refusal):
    """삭제가 일어나지 않았음이 확실한 거부(사용 중·권한 거부)는 선점을 푼다(D-071 ⓐ) — 원인을 없앤 뒤 같은 승인 객체로 다시 실행된다."""
    w, iid = _world()
    ap = w.approval(iid)
    log = DurableIntentLog(tmp_path / "intents.json")
    original = w.cloud.delete

    def refuse(resource_id, kind=None):
        raise refusal(resource_id)

    w.cloud.delete = refuse
    first = execute_delete(cloud=w.cloud, ledger=w.ledger, intents=log, **w.gate(ap, iid))
    assert first.status == "DENIED" and not log.pending() and ap.request_id not in w.ledger.spent
    w.cloud.delete = original
    w.clock.advance(timedelta(minutes=5))
    assert execute_delete(cloud=w.cloud, ledger=w.ledger, intents=log, **w.gate(ap, iid)).status == "EXECUTED"
    assert len(_deletes(w, iid)) == 1


def test_memory_intent_log_claim_rejects_a_known_request():
    log = IntentLog()
    assert log.claim("r1", "delete", "v") and not log.claim("r1", "delete", "v")
    log.release("r1")
    assert log.claim("r1", "delete", "v")


# ---- #161 자동 리뷰: 실행 사이 요청 ID 충돌·복구의 감사 기록 ------------------------------------------------

def _demo_run(intents, prefix):
    from server_guard.audit import AuditLog
    from server_guard.backup import BackupVerifier
    from server_guard.demo import build_world, script_for
    from server_guard.pipeline import Pipeline, ScriptedChannel
    clock, fake, cloud, names = build_world()
    ids = {v[0]: k for k, v in names.items() if k != "_ids"}
    pl = Pipeline(cloud=cloud, clock=clock, channel=ScriptedChannel(clock, script_for(names)), audit=AuditLog(clock.now),
                  verifier=BackupVerifier(cloud, clock.now), ledger=Ledger(), intents=intents, active_functions=set(),
                  request_prefix=prefix)
    return {r.resource_id: (r.outcome, r.code) for r in pl.run()}, ids


def test_runs_sharing_an_intents_file_need_distinct_request_ids(tmp_path):
    """의도 파일을 이어 쓰는 두 번째 실행이 같은 요청 번호(req-0001…)를 쓰면 지난 실행의 완료 기록과 겹쳐 정상 삭제가 막힌다.
    실행마다 다른 앞부분(`request_prefix`)을 주면 두 실행 모두 삭제된다(실제 AWS `l2_demo`·MCP `--intents`가 이렇게 한다)."""
    p = tmp_path / "intents.json"
    first, ids = _demo_run(DurableIntentLog(p), "req-run1")
    second, ids2 = _demo_run(DurableIntentLog(p), "req-run2")
    assert first[ids["⑥"]][0] == "EXECUTED" and second[ids2["⑥"]][0] == "EXECUTED"
    clash, ids3 = _demo_run(DurableIntentLog(p), "req-run1")                    # 같은 앞부분을 다시 쓰면 — 막힌다(원인 재현)
    assert clash[ids3["⑥"]] == ("DENIED", "approval_reused")


def test_resume_writes_the_audit_record_before_finishing_the_intent(tmp_path):
    """복구는 `resumed`를 즉시 저장되는 감사 기록(`FileAuditLog`)에 **먼저** 남긴 뒤에만 의도를 확정한다 — 정확히 한 번."""
    from server_guard.audit import FileAuditLog
    w, iid = _world()
    ap = w.approval(iid)
    p = tmp_path / "intents.json"
    assert DurableIntentLog(p).claim(ap.request_id, "delete", iid)
    w.fake.delete(iid)                                                           # 삭제는 됐는데 기록 전에 죽었다
    log = FileAuditLog(tmp_path / "recovery.jsonl", w.clock.now)
    assert resume(w.cloud, Ledger(), DurableIntentLog(p), audit=log) == {ap.request_id: "RECOVERED_EXECUTED"}
    again = FileAuditLog(tmp_path / "recovery.jsonl", w.clock.now)               # 새 프로세스에서 다시 읽는다
    # 재검사 계획 없이 남은 옛 형식의 의도 — 복구는 재검사 기록을 `unknown`으로 남긴다(「깨끗함」으로 쓰지 않는다, D-099)
    assert [(e["event"], e["request_id"], e["code"]) for e in again.entries] == [
        ("resumed", ap.request_id, "RECOVERED_EXECUTED"), ("post_delete_check", ap.request_id, "unknown")]
    assert resume(w.cloud, Ledger(), DurableIntentLog(p), audit=again) == {}      # 두 번째 복구는 남길 것이 없다
    assert len(again.entries) == 2


def test_resume_keeps_the_intent_when_the_audit_record_cannot_be_saved(tmp_path):
    w, iid = _world()
    ap = w.approval(iid)
    p = tmp_path / "intents.json"
    DurableIntentLog(p).claim(ap.request_id, "delete", iid)
    w.fake.delete(iid)

    class Broken:
        def append(self, *a, **k):
            raise OSError("disk full")

    with pytest.raises(OSError):
        resume(w.cloud, Ledger(), DurableIntentLog(p), audit=Broken())
    assert [e["phase"] for e in json.loads(p.read_text(encoding="utf-8"))] == ["intent"]   # 확정하지 않았다 — 다음 시작에서 다시 한다



def test_executed_is_audited_before_the_intent_is_finished_and_not_duplicated_on_recovery(tmp_path):
    """삭제 성공 뒤 감사 기록(`executed`)을 **먼저** 저장하고 그다음 의도를 확정한다. 그 사이에 죽어도(의도는 아직 intent)
    복구가 감사 기록의 `executed`를 보고 같은 사실을 다시 쓰지 않고 의도만 마무리한다(#161 자동 리뷰)."""
    from server_guard.audit import FileAuditLog
    w, iid = _world()
    ap = w.approval(iid)
    p = tmp_path / "intents.json"
    log = DurableIntentLog(p)
    audit = FileAuditLog(tmp_path / "audit.jsonl", w.clock.now)

    def crash(request_id):
        raise OSError("죽음: 의도 확정 직전")

    log.done = crash                                                             # 감사 기록 뒤, 의도 확정 전에 죽는다
    with pytest.raises(OSError):
        execute_delete(cloud=w.cloud, ledger=w.ledger, intents=log, audit=audit, **w.gate(ap, iid))
    assert len(_deletes(w, iid)) == 1
    assert [e["event"] for e in FileAuditLog(tmp_path / "audit.jsonl", w.clock.now).entries][-2:] == ["executed", "post_delete_check"]   # 재검사 기록도 의도를 닫기 전에 저장된다(D-099)
    restarted_audit = FileAuditLog(tmp_path / "audit.jsonl", w.clock.now)
    before = len(restarted_audit.entries)
    assert resume(w.cloud, Ledger(), DurableIntentLog(p), audit=restarted_audit) == {ap.request_id: "RECOVERED_EXECUTED"}
    assert len(FileAuditLog(tmp_path / "audit.jsonl", w.clock.now).entries) == before     # 중복 기록 없음
    assert DurableIntentLog(p).pending() == []
