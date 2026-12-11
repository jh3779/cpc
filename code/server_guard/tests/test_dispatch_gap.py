"""삭제 호출 직전 표시(`dispatching`) — 「호출이 나갔는지 모르는」 삭제를 호출 전 중단으로 닫지 않는다(블랙보드 설계 3-6의 ⓐ′, #298 자동 리뷰).

틈(수정 전): 의도를 선점한 뒤 삭제 호출이 나갔지만 조회에는 대상이 아직 그대로 보이는 상태에서 재시작하면, 복구가 그것을
「호출 전 중단」(`NEW_APPROVAL_REQUIRED`)으로 읽어 의도를 닫는다. 늦게 반영된 삭제에는 실행·재검사 기록이 남지 않고 새 승인이 열린다.

불변식 — ① 표시가 디스크에 있기 전에는 클라우드 삭제를 부르지 않는다 ② 표시가 있는 열린 의도는 대상이 사라진 것이 보이기 전에는 닫히지 않는다
③ 그동안 같은 대상의 다른 승인은 삭제를 부르지 못한다 ④ 표시를 못 썼으면(호출 전) 승인은 그대로 쓸 수 있다 ⑤ 표시 없는 옛 의도는 전과 같다.
모의 환경이며 실제 AWS는 ⬜.
"""
import json

import pytest

from server_guard.audit import FileAuditLog
from datetime import timedelta

from server_guard.executor import DurableIntentLog, EvidenceNotVerified, IntentLog, execute_delete, resolve_unknown_dispatch, resume
from server_guard.gate import Ledger

from conftest import World


@pytest.fixture(autouse=True)
def _instances_are_on_the_allow_list(monkeypatch):
    """이 파일은 해제의 흐름(선점·감사·복구)을 본다 — 「기록 없음」 경로의 허용 목록은 열어 두고, 기본값(빈 목록)은 `test_resolve_provider_records.py`가 본다."""
    from server_guard import executor
    monkeypatch.setattr(executor, "DUPLICATE_DELETE_HARMLESS_KINDS", frozenset({"instance"}))


def _world():
    w = World(); iid, vid = w.instance_with_volume(); w.backup(vid)
    return w, iid


def _deletes(w, rid):
    return [e for e in w.fake.lookup_events(w.clock.now().replace(year=2000))
            if e.resource_id == rid and e.name in ("TerminateInstances", "DeleteVolume")]


def _resolve(w, intents, request_id, audit, **over):
    """사람이 확인해 닫는 호출(증거 종류·참조·기다린 시간을 함께 낸다). 기본값은 충분히 기다린 뒤 호출 기록이 없음을 확인한 경우."""
    kw = dict(cloud=w.cloud, audit=audit, resolved_by="owner", evidence_kind="no_call_record_after_wait",
              evidence_ref="CloudTrail 조회: 이 대상의 삭제 호출 기록 없음", now=w.clock.now() + timedelta(hours=1), min_wait=timedelta(minutes=30))
    kw.update(over)
    return resolve_unknown_dispatch(intents, request_id, **kw)


def _phases(path):
    return [e["phase"] for e in json.loads(path.read_text(encoding="utf-8"))]


class _Died(BaseException):
    """프로세스가 죽은 것을 흉내 낸다(실행기의 어떤 except도 잡지 않는다)."""


def _unknown_outcome(tmp_path):
    """삭제 호출이 실패로 돌아와 UNKNOWN이 된 실행(호출이 닿았는지 모른다) — 의도는 열려 남는다."""
    w, iid = _world()
    ap = w.approval(iid)
    p = tmp_path / "intents.json"
    w.cloud.inject("delete", "fail_before")
    r = execute_delete(cloud=w.cloud, ledger=w.ledger, intents=DurableIntentLog(p), **w.gate(ap, iid))
    assert r.status == "UNKNOWN" and _deletes(w, iid) == []
    return w, iid, ap, p


def test_an_unknown_call_outcome_stays_open_and_blocks_a_second_delete_until_the_target_is_seen_gone(tmp_path):
    w, iid, ap, p = _unknown_outcome(tmp_path)
    audit = FileAuditLog(tmp_path / "audit.jsonl", w.clock.now)
    ledger = Ledger()
    # 재시작: 대상이 아직 그대로 보인다(반영 지연) — 호출 전 중단으로 닫지 않는다
    assert resume(w.cloud, ledger, DurableIntentLog(p), audit=audit) == {ap.request_id: "UNKNOWN_CALL_OUTCOME"}
    assert _phases(p) == ["intent"] and ap.request_id in ledger.spent
    # 그동안 새 승인은 같은 대상의 삭제를 부르지 못한다(감사에는 거부로 남는다)
    new = w.approval(iid, request_id="req-new")
    again = execute_delete(cloud=w.cloud, ledger=ledger, intents=DurableIntentLog(p), audit=audit, **w.gate(new, iid))
    assert (again.status, again.decision.code) == ("DENIED", "call_outcome_unknown") and _deletes(w, iid) == []
    assert ("denied", "req-new", "call_outcome_unknown") in [(e["event"], e["request_id"], e.get("code")) for e in audit.entries]
    assert _phases(p) == ["intent"]                                                 # 막힌 새 승인은 선점 기록을 만들지 않았다
    # 늦게 반영돼 대상이 사라졌다 — 다음 복구가 실행으로 확정하고 재검사를 남긴 뒤 닫는다
    w.fake.delete(iid)
    assert resume(w.cloud, ledger, DurableIntentLog(p), audit=audit) == {ap.request_id: "RECOVERED_EXECUTED"}
    mine = [e["event"] for e in audit.entries if e["request_id"] == ap.request_id]
    assert mine[-2:] == ["resumed", "post_delete_check"] and _phases(p) == ["done"]
    assert len(_deletes(w, iid)) == 1


def test_the_dispatch_mark_is_on_disk_before_the_cloud_delete_is_called(tmp_path):
    w, iid = _world()
    ap = w.approval(iid)
    p = tmp_path / "intents.json"
    seen: dict = {}
    real = w.cloud.delete

    def spy(resource_id, kind=None):
        seen["entries"] = json.loads(p.read_text(encoding="utf-8"))            # 호출 순간 디스크의 모습
        return real(resource_id, kind)
    w.cloud.delete = spy
    assert execute_delete(cloud=w.cloud, ledger=w.ledger, intents=DurableIntentLog(p), **w.gate(ap, iid)).status == "EXECUTED"
    assert [(e["request_id"], e["phase"], e.get("dispatching")) for e in seen["entries"]] == [(ap.request_id, "intent", "1")]


def test_if_the_dispatch_mark_cannot_be_saved_the_delete_is_not_called_and_the_same_approval_still_works(tmp_path, monkeypatch):
    w, iid = _world()
    ap = w.approval(iid)
    p = tmp_path / "intents.json"

    def boom(self, request_id, at=""):
        raise OSError("디스크 가득 참")
    monkeypatch.setattr(DurableIntentLog, "dispatching", boom)
    with pytest.raises(OSError):
        execute_delete(cloud=w.cloud, ledger=w.ledger, intents=DurableIntentLog(p), **w.gate(ap, iid))
    monkeypatch.undo()
    assert _deletes(w, iid) == [] and ap.request_id not in w.ledger.spent
    assert DurableIntentLog(p).pending() == []                                  # 호출이 나가지 않았음이 확실하므로 선점을 풀었다
    assert execute_delete(cloud=w.cloud, ledger=w.ledger, intents=DurableIntentLog(p), **w.gate(ap, iid)).status == "EXECUTED"
    assert len(_deletes(w, iid)) == 1


def test_a_process_death_after_the_mark_is_read_as_unknown_not_as_a_call_that_never_left(tmp_path):
    """표시 뒤 호출 전에 죽어도 호출이 나갔는지 구별할 수 없다 — 닫지 않고 사람이 확인할 때까지 열어 둔다(실패-폐쇄의 값)."""
    w, iid = _world()
    ap = w.approval(iid)
    p = tmp_path / "intents.json"

    def die(resource_id, kind=None):
        raise _Died()
    w.cloud.delete = die
    with pytest.raises(_Died):
        execute_delete(cloud=w.cloud, ledger=w.ledger, intents=DurableIntentLog(p), **w.gate(ap, iid))
    assert _deletes(w, iid) == []
    assert resume(w.cloud, Ledger(), DurableIntentLog(p)) == {ap.request_id: "UNKNOWN_CALL_OUTCOME"} and _phases(p) == ["intent"]


def test_a_claim_without_the_mark_is_still_read_as_a_call_that_never_left(tmp_path):
    """선점만 하고 죽은 경우(표시 없음)는 지금과 같다 — 닫고 새 승인을 받는다. 표시 없는 옛 의도 파일도 같다."""
    w, iid = _world()
    ap = w.approval(iid)
    p = tmp_path / "intents.json"
    assert DurableIntentLog(p).claim(ap.request_id, "delete", iid)
    assert resume(w.cloud, Ledger(), DurableIntentLog(p)) == {ap.request_id: "NEW_APPROVAL_REQUIRED"} and _phases(p) == ["closed"]
    old = tmp_path / "old.json"                                                  # 표시 필드가 생기기 전 형식
    old.write_text(json.dumps([{"request_id": "r-old", "action": "delete", "resource_id": iid, "phase": "intent"}]), encoding="utf-8")
    assert resume(w.cloud, Ledger(), DurableIntentLog(old)) == {"r-old": "NEW_APPROVAL_REQUIRED"}


def test_only_the_same_resource_is_blocked(tmp_path):
    w, iid, ap, p = _unknown_outcome(tmp_path)
    ledger = Ledger()
    assert resume(w.cloud, ledger, DurableIntentLog(p)) == {ap.request_id: "UNKNOWN_CALL_OUTCOME"}
    other, ovid = w.instance_with_volume(); w.backup(ovid)
    ap2 = w.approval(other, request_id="req-other")
    assert execute_delete(cloud=w.cloud, ledger=ledger, intents=DurableIntentLog(p), **w.gate(ap2, other)).status == "EXECUTED"


def test_the_owner_can_resolve_an_unknown_call_and_a_new_approval_then_runs_once(tmp_path):
    w, iid, ap, p = _unknown_outcome(tmp_path)
    audit = FileAuditLog(tmp_path / "audit.jsonl", w.clock.now)
    ledger = Ledger()
    assert resume(w.cloud, ledger, DurableIntentLog(p), audit=audit) == {ap.request_id: "UNKNOWN_CALL_OUTCOME"}
    intents = DurableIntentLog(p)
    with pytest.raises(ValueError):
        _resolve(w, intents, ap.request_id, audit, resolved_by="  ")      # 누가 확인했는지 없이는 닫지 않는다
    assert _phases(p) == ["intent"]
    assert _resolve(w, intents, "req-nobody", audit) is False    # 없는 요청
    assert _resolve(w, intents, ap.request_id, audit) is True
    assert _phases(p) == ["closed"]
    last = audit.entries[-1]
    assert (last["event"], last["request_id"], last["code"], last["details"]["resolved_by"]) == (
        "dispatch_resolved", ap.request_id, "owner_confirmed", "owner")                   # 기록을 먼저 남기고 닫았다
    assert _resolve(w, intents, ap.request_id, audit) is False   # 이미 닫힘
    new = w.approval(iid, request_id="req-new")
    assert execute_delete(cloud=w.cloud, ledger=ledger, intents=DurableIntentLog(p), **w.gate(new, iid)).status == "EXECUTED"
    assert len(_deletes(w, iid)) == 1


def test_a_refusal_after_the_mark_still_releases_the_claim(tmp_path):
    """권한 거부처럼 삭제가 일어나지 않았음이 확실한 거부는 표시가 있어도 선점을 푼다(D-071) — 같은 승인으로 다시 할 수 있다."""
    from server_guard.port import AccessDenied
    w, iid = _world()
    ap = w.approval(iid)
    p = tmp_path / "intents.json"
    real = w.cloud.delete

    def deny(resource_id, kind=None):
        raise AccessDenied("정책이 막음")
    w.cloud.delete = deny
    assert execute_delete(cloud=w.cloud, ledger=w.ledger, intents=DurableIntentLog(p), **w.gate(ap, iid)).decision.code == "access_denied"
    assert DurableIntentLog(p).pending() == []
    w.cloud.delete = real
    assert execute_delete(cloud=w.cloud, ledger=w.ledger, intents=DurableIntentLog(p), **w.gate(ap, iid)).status == "EXECUTED"


def test_the_in_memory_log_behaves_the_same():
    w, iid = _world()
    ap = w.approval(iid)
    intents = IntentLog()
    w.cloud.inject("delete", "fail_before")
    assert execute_delete(cloud=w.cloud, ledger=w.ledger, intents=intents, **w.gate(ap, iid)).status == "UNKNOWN"
    restarted = IntentLog.from_list(intents.to_list())
    assert resume(w.cloud, Ledger(), restarted) == {ap.request_id: "UNKNOWN_CALL_OUTCOME"}
    new = w.approval(iid, request_id="req-new")
    assert execute_delete(cloud=w.cloud, ledger=Ledger(), intents=restarted, **w.gate(new, iid)).decision.code == "call_outcome_unknown"


def test_the_owner_cannot_close_an_unknown_call_when_the_target_is_gone_or_unreadable(tmp_path):
    """확인 없이 닫으면 이미 일어난 삭제의 기록이 사라진다 — 대상이 사라졌거나 사라지는 중이거나 읽지 못하면 닫지 않고, 다음 복구가 실행으로 확정한다."""
    from server_guard.port import CloudUnavailable
    w, iid, ap, p = _unknown_outcome(tmp_path)
    audit = FileAuditLog(tmp_path / "audit.jsonl", w.clock.now)
    assert resume(w.cloud, Ledger(), DurableIntentLog(p), audit=audit) == {ap.request_id: "UNKNOWN_CALL_OUTCOME"}
    intents = DurableIntentLog(p)
    real_get = w.cloud.get

    def unreadable(resource_id, kind=None):
        raise CloudUnavailable("조회 실패")
    w.cloud.get = unreadable
    assert _resolve(w, intents, ap.request_id, audit) is False
    w.cloud.get = real_get
    w.fake.delete(iid)                                                           # 늦게 반영돼 사라졌다
    assert _resolve(w, intents, ap.request_id, audit) is False
    assert _phases(p) == ["intent"] and "dispatch_resolved" not in [e["event"] for e in audit.entries]
    assert resume(w.cloud, Ledger(), DurableIntentLog(p), audit=audit) == {ap.request_id: "RECOVERED_EXECUTED"} and _phases(p) == ["done"]


class _Proxy:
    """조회 순간에 끼어들기 위한 얇은 클라우드 껍데기."""
    def __init__(self, inner, on_get):
        self._inner, self._on_get = inner, on_get

    def get(self, resource_id, kind=None):
        res = self._inner.get(resource_id, kind)
        self._on_get()
        return res

    def __getattr__(self, name):
        return getattr(self._inner, name)


def test_a_recovery_that_closes_the_claim_before_the_mark_stops_the_delete(tmp_path, monkeypatch):
    """#300 자동 리뷰(상): 선점과 표시 사이에 다른 프로세스의 복구가 표시 없는 의도를 닫으면, 실행 쪽은 표시를 저장하지 못한 것으로 알고 **호출하지 않는다**."""
    w, iid = _world()
    ap = w.approval(iid)
    p = tmp_path / "intents.json"
    orig = DurableIntentLog.dispatching
    state = {"done": False}

    def hooked(self, request_id, at=""):
        if not state["done"]:
            state["done"] = True                                                  # 선점은 저장됐고 아직 표시 전 — 다른 프로세스의 복구가 먼저 온다
            assert resume(w.cloud, Ledger(), DurableIntentLog(p)) == {request_id: "NEW_APPROVAL_REQUIRED"}
        return orig(self, request_id, at)
    monkeypatch.setattr(DurableIntentLog, "dispatching", hooked)
    r = execute_delete(cloud=w.cloud, ledger=w.ledger, intents=DurableIntentLog(p), **w.gate(ap, iid))
    assert (r.status, r.decision.code) == ("DENIED", "approval_reused") and _deletes(w, iid) == []
    assert _phases(p) == ["closed"]


def test_a_mark_saved_while_a_recovery_is_reading_keeps_the_intent_open(tmp_path):
    """같은 경쟁의 반대 순서: 복구가 대상을 읽는 동안 실행 쪽이 표시를 저장하면, 복구는 닫기 직전에 최신 항목을 다시 보고 **닫지 않는다**."""
    w, iid = _world()
    ap = w.approval(iid)
    p = tmp_path / "intents.json"
    assert DurableIntentLog(p).claim(ap.request_id, "delete", iid)
    proxy = _Proxy(w.cloud, lambda: DurableIntentLog(p).dispatching(ap.request_id, "2026-11-24T09:00:00+00:00"))
    assert resume(proxy, Ledger(), DurableIntentLog(p)) == {ap.request_id: "UNKNOWN_CALL_OUTCOME"}
    assert _phases(p) == ["intent"]


def test_every_unresolved_result_stops_the_l2_runner_and_is_listed_at_start():
    from server_guard.executor import UNRESOLVED_RESULTS
    from server_guard.l2_leftovers import LeftoversIncompleteError, stop_if_unresolved
    assert UNRESOLVED_RESULTS == frozenset({"UNKNOWN", "UNKNOWN_CALL_OUTCOME"})
    for code in UNRESOLVED_RESULTS:
        with pytest.raises(LeftoversIncompleteError):
            stop_if_unresolved({"req-a": code})
    stop_if_unresolved({"req-a": "RECOVERED_EXECUTED", "req-b": "NEW_APPROVAL_REQUIRED"})      # 확정된 결과는 막지 않는다


def test_resolving_requires_an_audit_record_and_a_durable_one_for_a_durable_log(tmp_path):
    from server_guard.audit import AuditLog
    w, iid, ap, p = _unknown_outcome(tmp_path)
    intents = DurableIntentLog(p)
    assert resume(w.cloud, Ledger(), intents) == {ap.request_id: "UNKNOWN_CALL_OUTCOME"}
    with pytest.raises(ValueError):
        _resolve(w, intents, ap.request_id, None)                                    # 감사 기록 없이는 닫지 않는다
    with pytest.raises(ValueError):
        _resolve(w, intents, ap.request_id, AuditLog(w.clock.now))                   # 영속 의도에는 즉시 저장되는 기록만
    assert _phases(p) == ["intent"]


def test_if_the_resolve_audit_record_cannot_be_saved_the_intent_stays_open(tmp_path, monkeypatch):
    w, iid, ap, p = _unknown_outcome(tmp_path)
    audit = FileAuditLog(tmp_path / "audit.jsonl", w.clock.now)
    intents = DurableIntentLog(p)
    assert resume(w.cloud, Ledger(), intents) == {ap.request_id: "UNKNOWN_CALL_OUTCOME"}

    def boom(*a, **k):
        raise OSError("디스크 가득 참")
    monkeypatch.setattr(FileAuditLog, "_append_locked", boom)       # 감사 파일 저장 자체가 실패한다
    with pytest.raises(OSError):
        _resolve(w, intents, ap.request_id, audit)
    monkeypatch.undo()
    from server_guard import executor                                              # undo가 자동 허용 목록도 되돌렸다 — 다시 연다
    monkeypatch.setattr(executor, "DUPLICATE_DELETE_HARMLESS_KINDS", frozenset({"instance"}))
    assert _phases(p) == ["resolving"]                                             # 해제를 선점한 채 멈췄다 — 새 승인은 계속 막히고 복구도 건드리지 않는다
    assert _resolve(w, intents, ap.request_id, audit) is True and _phases(p) == ["closed"]   # 같은 명령을 다시 실행하면 이어서 닫는다


def test_a_bare_current_state_read_is_not_enough_to_resolve(tmp_path):
    """#300 자동 리뷰: 대상이 잠깐 보였다는 사실만으로는 닫지 못한다 — 증거 종류·참조와 기다린 시간이 필요하고 모두 감사 기록에 남는다."""
    w, iid, ap, p = _unknown_outcome(tmp_path)
    audit = FileAuditLog(tmp_path / "audit.jsonl", w.clock.now)
    intents = DurableIntentLog(p)
    assert resume(w.cloud, Ledger(), intents, audit=audit) == {ap.request_id: "UNKNOWN_CALL_OUTCOME"}
    with pytest.raises(ValueError):
        _resolve(w, intents, ap.request_id, audit, evidence_kind="looked_at_console")           # 알려진 증거 종류만
    with pytest.raises(ValueError):
        _resolve(w, intents, ap.request_id, audit, evidence_ref="  ")                              # 증거 참조 필수
    assert _resolve(w, intents, ap.request_id, audit, now=w.clock.now() + timedelta(minutes=5)) is False   # 기다린 시간이 부족하다
    assert _phases(p) == ["intent"] and "dispatch_resolved" not in [e["event"] for e in audit.entries]
    assert _resolve(w, intents, ap.request_id, audit) is True
    last = audit.entries[-1]
    assert last["event"] == "dispatch_resolved" and last["details"]["evidence_kind"] == "no_call_record_after_wait"
    assert last["details"]["evidence_ref"].startswith("CloudTrail") and last["details"]["min_wait"] == "0:30:00" and last["details"]["dispatched_at"]


def test_an_entry_without_a_dispatch_time_cannot_be_resolved(tmp_path):
    """호출 시각이 없으면 얼마나 기다렸는지 알 수 없다 — 닫지 않는다."""
    w, iid = _world()
    p = tmp_path / "intents.json"
    p.write_text(json.dumps([{"request_id": "r-x", "action": "delete", "resource_id": iid, "phase": "intent", "dispatching": "1"}]), encoding="utf-8")
    audit = FileAuditLog(tmp_path / "audit.jsonl", w.clock.now)
    assert _resolve(w, DurableIntentLog(p), "r-x", audit) is False and _phases(p) == ["intent"]


def test_if_the_resume_audit_record_cannot_be_saved_the_claim_stays_closing_and_the_next_start_finishes_it_once(tmp_path, monkeypatch):
    """#300 2·3차 자동 리뷰: 표시 없는 선점의 닫기는 2단계다 — ① 「닫는 중」(`closing`)을 먼저 저장해 실행 쪽 표시를 막고 ② 감사 기록을 한 번 남기고 ③ `closed`로 마무리한다.
    감사 저장이 실패하면 `closing`으로 남고(표시는 이미 막혔다), 다음 시작이 기록을 정확히 한 번 남기고 닫는다."""
    w, iid = _world()
    ap = w.approval(iid)
    p = tmp_path / "intents.json"
    assert DurableIntentLog(p).claim(ap.request_id, "delete", iid)                    # 선점만 하고 죽음(표시 없음), 대상은 그대로
    audit = FileAuditLog(tmp_path / "audit.jsonl", w.clock.now)

    def boom(*a, **k):
        raise OSError("디스크 가득 참")
    monkeypatch.setattr(FileAuditLog, "_append_locked", boom)       # 감사 파일 저장 자체가 실패한다
    with pytest.raises(OSError):
        resume(w.cloud, Ledger(), DurableIntentLog(p), audit=audit)
    monkeypatch.undo()
    assert _phases(p) == ["closing"] and audit.entries == []
    r = execute_delete(cloud=w.cloud, ledger=Ledger(), intents=DurableIntentLog(p), **w.gate(ap, iid))     # 그 사이 다른 실행이 같은 승인으로 오면 표시를 저장하지 못해 호출하지 않는다
    assert (r.status, r.decision.code) == ("DENIED", "approval_reused") and _deletes(w, iid) == []
    assert resume(w.cloud, Ledger(), DurableIntentLog(p), audit=audit) == {ap.request_id: "NEW_APPROVAL_REQUIRED"}
    assert [(e["event"], e["code"]) for e in audit.entries] == [("resumed", "NEW_APPROVAL_REQUIRED")] and _phases(p) == ["closed"]


def test_if_the_process_dies_after_the_audit_record_the_next_start_does_not_write_it_twice(tmp_path, monkeypatch):
    w, iid = _world()
    ap = w.approval(iid)
    p = tmp_path / "intents.json"
    assert DurableIntentLog(p).claim(ap.request_id, "delete", iid)
    audit = FileAuditLog(tmp_path / "audit.jsonl", w.clock.now)

    def die(self, request_id):
        raise _Died()
    monkeypatch.setattr(DurableIntentLog, "finish_close", die)                        # 감사 기록은 저장됐고 `closed` 저장 전에 죽는다
    with pytest.raises(_Died):
        resume(w.cloud, Ledger(), DurableIntentLog(p), audit=audit)
    monkeypatch.undo()
    assert _phases(p) == ["closing"] and len(audit.entries) == 1
    assert resume(w.cloud, Ledger(), DurableIntentLog(p), audit=audit) == {ap.request_id: "NEW_APPROVAL_REQUIRED"}
    assert len(audit.entries) == 1 and _phases(p) == ["closed"]                       # 같은 사실을 다시 쓰지 않는다


def test_the_l2_stop_message_points_to_the_safe_resolve_command_not_to_editing_the_intent_file():
    from server_guard.l2_leftovers import LeftoversIncompleteError, stop_if_unresolved
    with pytest.raises(LeftoversIncompleteError) as e:
        stop_if_unresolved({"req-a": "UNKNOWN_CALL_OUTCOME"})
    msg = str(e.value)
    assert "l2_resolve" in msg and "의도 파일을 정리" not in msg and "직접" in msg


def test_the_resolve_command_closes_an_unknown_call_with_evidence_and_an_audit_record(tmp_path, capsys):
    from server_guard import l2_resolve
    w, iid, ap, p = _unknown_outcome(tmp_path)
    assert resume(w.cloud, Ledger(), DurableIntentLog(p)) == {ap.request_id: "UNKNOWN_CALL_OUTCOME"}
    audit_path = tmp_path / "resolve_audit.jsonl"
    base = ["--intents", str(p), "--audit", str(audit_path), "--request-id", ap.request_id, "--resolved-by", "owner",
            "--evidence-kind", "no_call_record_after_wait", "--evidence-ref", "CloudTrail 조회: 호출 기록 없음"]
    # 기다린 시간이 부족하면 닫지 않는다(종료 코드 1)
    assert l2_resolve.main(base + ["--min-wait-minutes", "600"], cloud=w.cloud, now=w.clock.now() + timedelta(minutes=5)) == 1
    assert _phases(p) == ["intent"]
    assert l2_resolve.main(base + ["--min-wait-minutes", "30"], cloud=w.cloud, now=w.clock.now() + timedelta(hours=1)) == 0
    assert _phases(p) == ["closed"]
    ev = FileAuditLog(audit_path, w.clock.now).entries
    assert [e["event"] for e in ev] == ["dispatch_resolved"] and ev[0]["details"]["evidence_kind"] == "no_call_record_after_wait"


def test_the_resolve_command_requires_the_wait_and_never_edits_other_entries(tmp_path):
    from server_guard import l2_resolve
    w, iid, ap, p = _unknown_outcome(tmp_path)
    with pytest.raises(SystemExit):                                                   # 기다린 시간(`--min-wait-minutes`)은 필수 — 기본값이 없다
        l2_resolve.main(["--intents", str(p), "--audit", str(tmp_path / "a.jsonl"), "--request-id", ap.request_id, "--resolved-by", "owner",
                         "--evidence-kind", "provider_call_failed", "--evidence-ref", "x"], cloud=w.cloud)


def test_the_real_aws_cleanup_demo_recovers_and_stops_before_creating_anything():
    """#300 3차 자동 리뷰: 결과를 모르는 이전 의도가 있으면 새 볼륨을 만들기 **전에** 멈춘다 — 복구와 중단 검사가 `create_volume`보다 앞이다."""
    import inspect
    from server_guard import l2_demo
    src = inspect.getsource(l2_demo.main)
    assert src.index("resume(") < src.index("stop_if_unresolved(") < src.index("ec2.create_volume(") < src.index("pl.run()")


def test_the_erd_audit_event_count_matches_the_code():
    """문서의 감사 이벤트 수가 코드와 같다 — ERD가 데이터 계약을 설명하므로(#300 2차 자동 리뷰)."""
    from pathlib import Path
    from server_guard.audit import EVENTS
    erd = (Path(__file__).resolve().parents[3] / "docs/02_technical-design/ERD-데이터모델-20261205.md").read_text(encoding="utf-8")
    assert f"event`(정해진 {len(EVENTS)}종)" in erd and f"감사 기록 `event` {len(EVENTS)}종" in erd


def test_the_resolve_audit_record_is_not_duplicated_when_the_close_is_retried(tmp_path, monkeypatch):
    """#300 4차 자동 리뷰: 해제 기록이 저장된 뒤 의도 저장이 실패해도(또는 죽어도) 다시 실행하면 같은 해제 기록이 또 생기지 않는다."""
    w, iid, ap, p = _unknown_outcome(tmp_path)
    audit = FileAuditLog(tmp_path / "audit.jsonl", w.clock.now)
    intents = DurableIntentLog(p)
    assert resume(w.cloud, Ledger(), intents, audit=audit) == {ap.request_id: "UNKNOWN_CALL_OUTCOME"}
    real_finish = DurableIntentLog.finish_resolve

    def boom(self, request_id):
        raise OSError("디스크 가득 참")
    monkeypatch.setattr(DurableIntentLog, "finish_resolve", boom)
    with pytest.raises(OSError):
        _resolve(w, intents, ap.request_id, audit)
    monkeypatch.setattr(DurableIntentLog, "finish_resolve", real_finish)
    assert _phases(p) == ["resolving"] and [e["event"] for e in audit.entries].count("dispatch_resolved") == 1     # 기록은 있고 의도는 아직 열려 있다(안전한 쪽)
    assert _resolve(w, intents, ap.request_id, audit) is True
    assert _phases(p) == ["closed"] and [e["event"] for e in FileAuditLog(tmp_path / "audit.jsonl", w.clock.now).entries].count("dispatch_resolved") == 1


def test_two_recoveries_with_stale_audit_views_record_the_closing_once(tmp_path, monkeypatch):
    """두 복구가 같은 `closing` 항목을 겹쳐 처리해도 `resumed`는 한 번만 남는다 — 확인은 파일 잠금 안에서 최신 파일로 한다(메모리 사본으로 하지 않는다)."""
    w, iid = _world()
    ap = w.approval(iid)
    p = tmp_path / "intents.json"
    assert DurableIntentLog(p).claim(ap.request_id, "delete", iid) and DurableIntentLog(p).begin_close_unflagged(ap.request_id)
    path = tmp_path / "audit.jsonl"
    stale = FileAuditLog(path, w.clock.now)                                           # 다른 프로세스: 아직 아무것도 쓰이기 전에 열었다
    first = FileAuditLog(path, w.clock.now)

    def die(self, request_id):
        raise _Died()
    monkeypatch.setattr(DurableIntentLog, "finish_close", die)                        # 첫 복구는 기록을 남기고 닫기 전에 죽는다
    with pytest.raises(_Died):
        resume(w.cloud, Ledger(), DurableIntentLog(p), audit=first)
    monkeypatch.undo()
    assert stale.entries == []                                                         # 두 번째 복구의 메모리 사본에는 첫 기록이 없다
    assert resume(w.cloud, Ledger(), DurableIntentLog(p), audit=stale) == {ap.request_id: "NEW_APPROVAL_REQUIRED"}
    assert [e["event"] for e in FileAuditLog(path, w.clock.now).entries] == ["resumed"] and _phases(p) == ["closed"]


def test_the_stop_message_prints_the_real_intent_file_and_the_request_id():
    """#300 4차 자동 리뷰: 안내가 현재 승인된 리전(시드니)의 실제 의도 파일과 요청 ID를 담은 명령을 보여 준다."""
    from pathlib import Path
    from server_guard.aws_session import result_suffix
    from server_guard.l2_leftovers import LeftoversIncompleteError, stop_if_unresolved
    path = Path("results") / f"l2_cleanup_intents{result_suffix('ap-southeast-2')}.json"
    with pytest.raises(LeftoversIncompleteError) as e:
        stop_if_unresolved({"req-a": "UNKNOWN_CALL_OUTCOME", "req-b": "UNKNOWN"}, intents_path=path)
    msg = str(e.value)
    assert "l2_cleanup_intents_ap-southeast-2.json" in msg and "--request-id req-a" in msg and "--request-id req-b" not in msg


def test_the_resolve_command_works_on_the_region_suffixed_intent_file(tmp_path):
    from server_guard import l2_resolve
    from server_guard.aws_session import result_suffix
    w, iid = _world()
    ap = w.approval(iid)
    p = tmp_path / f"l2_cleanup_intents{result_suffix('ap-southeast-2')}.json"
    w.cloud.inject("delete", "fail_before")
    assert execute_delete(cloud=w.cloud, ledger=w.ledger, intents=DurableIntentLog(p), **w.gate(ap, iid)).status == "UNKNOWN"
    assert resume(w.cloud, Ledger(), DurableIntentLog(p)) == {ap.request_id: "UNKNOWN_CALL_OUTCOME"}
    args = ["--intents", str(p), "--audit", str(tmp_path / "a.jsonl"), "--request-id", ap.request_id, "--resolved-by", "owner",
            "--evidence-kind", "no_call_record_after_wait", "--evidence-ref", "CloudTrail 조회", "--min-wait-minutes", "30"]
    assert l2_resolve.main(args, cloud=w.cloud, now=w.clock.now() + timedelta(hours=1)) == 0 and _phases(p) == ["closed"]


@pytest.mark.parametrize("module", ["executor", "extra_resources"])
def test_documented_citations_with_a_symbol_point_at_that_symbol(module):
    """#300 4차·#309 7차 자동 리뷰: 문서의 「`<모듈>.py:줄` `심볼`」 인용이 실제 그 심볼이 있는 줄을 가리킨다(`클래스.메서드`는 메서드 이름으로 본다)."""
    import re
    from pathlib import Path
    root = Path(__file__).resolve().parents[3]
    lines = (root / f"code/server_guard/src/server_guard/{module}.py").read_text(encoding="utf-8").split("\n")
    bad, seen = [], 0
    for md in (root / "docs").rglob("*.md"):
        if "99_archive" in md.parts:
            continue
        for n, line in enumerate(md.read_text(encoding="utf-8").split("\n"), 1):
            for m in re.finditer(rf"`{module}\.py:(\d+)` ?\(?`([\w.]+)`", line):
                num, sym = int(m.group(1)), m.group(2).split(".")[-1]
                seen += 1
                if not (1 <= num <= len(lines) and sym in lines[num - 1]):                   # 함수·클래스 정의 줄이거나 그 이름이 쓰인 줄
                    bad.append(f"{md.name}:{n} {module}.py:{num} `{sym}`")
    assert bad == [], bad
    assert seen > 0, "인용이 하나도 없으면 이 시험이 아무것도 검사하지 않는다"


def test_documented_executor_citations_do_not_use_an_abbreviated_line_tail():
    """#305 5차 자동 리뷰: `executor.py:줄` 인용 뒤에 파일 이름 없이 `:줄`만 잇는 줄임 표기(「`executor.py:818` … `:802`줄」)는 위치 검사가 닿지 않아
    코드가 움직여도 낡은 채 남는다 — 다음 다른 파일 인용 전까지 같은 줄의 줄임 꼬리를 금지하고 전체 인용(`executor.py:줄`)만 허용한다."""
    import re
    from pathlib import Path
    root = Path(__file__).resolve().parents[3]
    other_file = re.compile(r"[\w/-]+\.(?:py|ts|json|sh|md)(?:::|:)\d")
    bare_tail = re.compile(r"(?<![\w./-])`:\d")
    bad = []
    for md in (root / "docs").rglob("*.md"):
        if "99_archive" in md.parts:
            continue
        for n, line in enumerate(md.read_text(encoding="utf-8").split("\n"), 1):
            for m in re.finditer(r"executor\.py:\d", line):
                rest = line[m.end():]
                nxt = next((o for o in other_file.finditer(rest) if not rest[o.start():].startswith("executor.py")), None)
                segment = rest[:nxt.start()] if nxt else rest
                if bare_tail.search(segment):
                    bad.append(f"{md.name}:{n} {line[m.start():m.end() + 40]}")
    assert bad == [], bad


def test_a_recovery_that_sees_the_target_gone_while_a_resolve_is_in_progress_cannot_leave_two_opposite_records(tmp_path):
    """#300 5차 자동 리뷰: 해제 명령이 대상을 「있음」으로 읽은 직후 다른 복구가 「없음」을 읽어도, 한 요청에 「실행됨」과 「일어나지 않았다고 확인함」이 함께 남지 않는다 —
    해제는 먼저 `resolving`으로 선점하고, 복구는 그 상태를 건드리지 않는다(결과 불명으로 보고만 한다)."""
    w, iid, ap, p = _unknown_outcome(tmp_path)
    audit = FileAuditLog(tmp_path / "audit.jsonl", w.clock.now)
    assert resume(w.cloud, Ledger(), DurableIntentLog(p), audit=audit) == {ap.request_id: "UNKNOWN_CALL_OUTCOME"}
    seen = {}

    def concurrent_recovery():                                                        # 해제가 대상을 읽는 바로 그 순간에, 대상이 사라졌고 다른 프로세스의 복구가 돈다
        w.fake.delete(iid)
        seen["out"] = resume(w.cloud, Ledger(), DurableIntentLog(p), audit=FileAuditLog(tmp_path / "audit.jsonl", w.clock.now))
    proxy = _Proxy(w.cloud, concurrent_recovery)
    with pytest.raises(EvidenceNotVerified) as refused:                                # 대상을 읽은 뒤 공급자 호출 기록을 확인하는 시점에는 그 삭제가 기록에 있다 — 닫지 않는다(A-3b)
        resolve_unknown_dispatch(DurableIntentLog(p), ap.request_id, cloud=proxy, audit=audit, resolved_by="owner", evidence_kind="no_call_record_after_wait",
                                 evidence_ref="x", now=w.clock.now() + timedelta(hours=1), min_wait=timedelta(minutes=30))
    assert refused.value.reason == "provider_shows_successful_delete"
    assert seen["out"] == {ap.request_id: "UNKNOWN_CALL_OUTCOME"}                      # 복구는 해제 중인 의도를 실행으로 확정하지 않는다
    events = [e["event"] for e in FileAuditLog(tmp_path / "audit.jsonl", w.clock.now).entries if e["request_id"] == ap.request_id]
    assert _phases(p) == ["intent"] and "dispatch_resolved" not in events              # 해제를 풀어 열린 의도로 되돌렸다 — 「일어나지 않았다」 기록은 어디에도 없다
    assert resume(w.cloud, Ledger(), DurableIntentLog(p), audit=audit) == {ap.request_id: "RECOVERED_EXECUTED"}    # 다음 복구가 실행으로 확정한다


def test_a_resolve_that_starts_after_the_recovery_confirmed_the_execution_writes_nothing(tmp_path):
    w, iid, ap, p = _unknown_outcome(tmp_path)
    audit = FileAuditLog(tmp_path / "audit.jsonl", w.clock.now)
    assert resume(w.cloud, Ledger(), DurableIntentLog(p), audit=audit) == {ap.request_id: "UNKNOWN_CALL_OUTCOME"}
    w.fake.delete(iid)
    assert resume(w.cloud, Ledger(), DurableIntentLog(p), audit=audit) == {ap.request_id: "RECOVERED_EXECUTED"}     # 복구가 먼저 실행으로 확정했다
    assert _resolve(w, DurableIntentLog(p), ap.request_id, audit) is False
    assert "dispatch_resolved" not in [e["event"] for e in FileAuditLog(tmp_path / "audit.jsonl", w.clock.now).entries] and _phases(p) == ["done"]


def test_the_stop_message_command_has_the_pythonpath_prefix():
    from pathlib import Path
    from server_guard.l2_leftovers import LeftoversIncompleteError, stop_if_unresolved
    with pytest.raises(LeftoversIncompleteError) as e:
        stop_if_unresolved({"req-a": "UNKNOWN_CALL_OUTCOME"}, intents_path=Path("results/x.json"))
    assert "PYTHONPATH=src python -m server_guard.l2_resolve" in str(e.value)


def test_a_recovery_that_listed_the_intent_first_cannot_confirm_the_execution_after_a_resolve_claimed_it(tmp_path):
    """#300 6차 자동 리뷰: 복구가 의도 목록을 **먼저** 읽은 뒤 해제가 `resolving`으로 선점하고, 그다음 복구가 대상을 「없음」으로 읽어도 복구는 실행으로 확정하지 못한다 —
    복구도 확정 전에 의도를 조건부로 선점(`recovering`)해야 하고, 해제가 이미 선점했으면 선점에 실패한다."""
    w, iid, ap, p = _unknown_outcome(tmp_path)
    path = tmp_path / "audit.jsonl"
    assert resume(w.cloud, Ledger(), DurableIntentLog(p), audit=FileAuditLog(path, w.clock.now)) == {ap.request_id: "UNKNOWN_CALL_OUTCOME"}

    class _Racing(_Proxy):
        """복구가 대상을 읽기 **직전**: 그 사이 해제가 선점했고 삭제도 반영됐다(조회는 반영된 뒤 상태를 본다)."""
        def get(self, resource_id, kind=None):
            self._on_get()
            return self._inner.get(resource_id, kind)
    state = {"first": True}

    def interleave():
        if state["first"]:
            state["first"] = False
            assert DurableIntentLog(p).begin_resolve(ap.request_id)                  # 해제가 먼저 `resolving`을 저장했다
            w.fake.delete(iid)                                                       # 삭제가 반영돼 복구의 조회는 「없음」을 돌려준다
    out = resume(_Racing(w.cloud, interleave), Ledger(), DurableIntentLog(p), audit=FileAuditLog(path, w.clock.now))
    assert out == {ap.request_id: "UNKNOWN_CALL_OUTCOME"} and _phases(p) == ["resolving"]
    events = [(e["event"], e["code"]) for e in FileAuditLog(path, w.clock.now).entries if e["request_id"] == ap.request_id]
    assert ("resumed", "RECOVERED_EXECUTED") not in events and ("resumed", "UNKNOWN_CALL_OUTCOME") in events


def test_a_recovery_that_claimed_the_intent_blocks_a_resolve_and_the_next_start_finishes_it(tmp_path):
    """반대 순서: 복구가 먼저 `recovering`을 선점하면 해제는 선점하지 못하고 아무것도 쓰지 않는다. 복구가 멈췄다면 다음 시작이 이어서 실행으로 확정한다."""
    w, iid, ap, p = _unknown_outcome(tmp_path)
    audit = FileAuditLog(tmp_path / "audit.jsonl", w.clock.now)
    assert resume(w.cloud, Ledger(), DurableIntentLog(p), audit=audit) == {ap.request_id: "UNKNOWN_CALL_OUTCOME"}
    w.fake.delete(iid)
    assert DurableIntentLog(p).begin_recover(ap.request_id)                          # 복구가 선점했다가 멈췄다
    assert DurableIntentLog(p).begin_resolve(ap.request_id) is False                  # 해제는 선점하지 못한다
    assert _resolve(w, DurableIntentLog(p), ap.request_id, audit) is False and "dispatch_resolved" not in [e["event"] for e in audit.entries]
    assert resume(w.cloud, Ledger(), DurableIntentLog(p), audit=audit) == {ap.request_id: "RECOVERED_EXECUTED"} and _phases(p) == ["done"]


def test_two_recoveries_of_the_same_recovering_intent_record_the_execution_and_the_recheck_once(tmp_path, monkeypatch):
    """#300 7차 자동 리뷰: 복구 둘이 같은 `recovering` 항목을 처리하고 각자 오래된 감사 사본으로 중복을 검사해도, 실행 확정 `resumed`와 재검사 `post_delete_check`는 한 번씩만 남는다 —
    확인과 저장을 파일 잠금 안의 `append_once`로 한다."""
    w, iid, ap, p = _unknown_outcome(tmp_path)
    path = tmp_path / "audit.jsonl"
    assert resume(w.cloud, Ledger(), DurableIntentLog(p), audit=FileAuditLog(path, w.clock.now)) == {ap.request_id: "UNKNOWN_CALL_OUTCOME"}
    w.fake.delete(iid)                                                               # 삭제가 반영됐다
    stale = FileAuditLog(path, w.clock.now)                                          # 두 번째 복구: 첫 복구가 쓰기 전에 열어 둔 오래된 사본
    first = FileAuditLog(path, w.clock.now)

    def die(self, request_id):
        raise _Died()
    monkeypatch.setattr(DurableIntentLog, "done", die)                               # 첫 복구는 기록과 재검사를 남기고 `done` 전에 죽는다(`recovering`으로 남음)
    with pytest.raises(_Died):
        resume(w.cloud, Ledger(), DurableIntentLog(p), audit=first)
    monkeypatch.undo()
    assert _phases(p) == ["recovering"] and not any(e["code"] == "RECOVERED_EXECUTED" for e in stale.entries)      # 오래된 사본에는 첫 복구의 확정 기록이 없다
    assert resume(w.cloud, Ledger(), DurableIntentLog(p), audit=stale) == {ap.request_id: "RECOVERED_EXECUTED"}
    mine = [(e["event"], e["code"]) for e in FileAuditLog(path, w.clock.now).entries if e["request_id"] == ap.request_id and e["event"] in ("resumed", "post_delete_check")]
    assert mine.count(("resumed", "RECOVERED_EXECUTED")) == 1 and [m for m in mine if m[0] == "post_delete_check"].__len__() == 1 and _phases(p) == ["done"]
