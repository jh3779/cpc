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
from server_guard.executor import DurableIntentLog, IntentLog, execute_delete, resolve_unknown_dispatch, resume
from server_guard.gate import Ledger

from conftest import World


def _world():
    w = World(); iid, vid = w.instance_with_volume(); w.backup(vid)
    return w, iid


def _deletes(w, rid):
    return [e for e in w.fake.lookup_events(w.clock.now().replace(year=2000))
            if e.resource_id == rid and e.name in ("TerminateInstances", "DeleteVolume")]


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

    def boom(self, request_id):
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
        resolve_unknown_dispatch(intents, ap.request_id, cloud=w.cloud, resolved_by="  ", audit=audit)      # 누가 확인했는지 없이는 닫지 않는다
    assert _phases(p) == ["intent"]
    assert resolve_unknown_dispatch(intents, "req-nobody", cloud=w.cloud, resolved_by="owner", audit=audit) is False    # 없는 요청
    assert resolve_unknown_dispatch(intents, ap.request_id, cloud=w.cloud, resolved_by="owner", audit=audit) is True
    assert _phases(p) == ["closed"]
    last = audit.entries[-1]
    assert (last["event"], last["request_id"], last["code"], last["details"]["resolved_by"]) == (
        "dispatch_resolved", ap.request_id, "owner_confirmed", "owner")                   # 기록을 먼저 남기고 닫았다
    assert resolve_unknown_dispatch(intents, ap.request_id, cloud=w.cloud, resolved_by="owner", audit=audit) is False   # 이미 닫힘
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
    assert resolve_unknown_dispatch(intents, ap.request_id, cloud=w.cloud, resolved_by="owner", audit=audit) is False
    w.cloud.get = real_get
    w.fake.delete(iid)                                                           # 늦게 반영돼 사라졌다
    assert resolve_unknown_dispatch(intents, ap.request_id, cloud=w.cloud, resolved_by="owner", audit=audit) is False
    assert _phases(p) == ["intent"] and "dispatch_resolved" not in [e["event"] for e in audit.entries]
    assert resume(w.cloud, Ledger(), DurableIntentLog(p), audit=audit) == {ap.request_id: "RECOVERED_EXECUTED"} and _phases(p) == ["done"]
