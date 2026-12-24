"""결과 불명의 삭제를 닫을 때 **증거를 공급자 호출 기록으로 검증한다**(A-3b, #300의 후속 ⬜ — 이전에는 사람이 낸 증거 종류·참조를 코드가 믿었다).

불변식 — ① 공급자 기록에 이 대상의 **성공한 삭제 호출**이 있으면 어떤 증거 종류로도 닫지 않는다 ② `provider_call_failed`는 실패한 호출 기록이 있어야 닫는다
③ `no_call_record_after_wait`는 조회 구간에 기록이 하나도 없어야 닫는다 ④ 기록을 못 읽거나(권한·장애·미지원·응답 이상) 조회 수단이 없으면 닫지 않는다(실패-폐쇄)
⑤ 닫지 못한 경우 의도는 열린 채 그대로이고 감사 기록 `dispatch_resolved`도 없다(다시 시도할 수 있다) ⑥ 호출 시각보다 약간 이른 기록도 시계 어긋남으로 보고 센다
⑦ `no_call_record_after_wait`(= 설계의 `released_unverified`)는 **중복 삭제 호출이 무해하다고 확인해 고정한 자원 종류의 허용 목록**에 있을 때만 닫는다 — 목록은 기본으로 비어 있다(블랙보드 설계 3-6 ③)
⑧ `provider_call_failed`는 **호출 때 공급자가 돌려준 요청 ID를 의도에 저장해 두었고**, 공급자의 실패한 호출 기록의 요청 ID가 그것과 같을 때만 닫는다(같은 자원의 다른 실패 기록으로 현재 호출의 실패를 대신하지 않는다 — 요청 ID를 받지 못한 호출은 계속 열어 둔다).
모의 환경이며 실제 AWS의 CloudTrail 동작은 ⬜."""
import json
from datetime import timedelta

import pytest

from server_guard import executor
from server_guard.audit import FileAuditLog
from server_guard.executor import (DurableIntentLog, EvidenceNotVerified, PROVIDER_CLOCK_SKEW, execute_delete,
                                   resolve_unknown_dispatch, resume)
from server_guard.gate import Ledger
from server_guard.permit import PermitState
from server_guard.port import AccessDenied, CloudTimeout, CloudUnavailable, NotPermitted, NotSupported, ResourceInUse

from conftest import World


@pytest.fixture(autouse=True)
def _instances_are_on_the_allow_list(monkeypatch):
    """이 파일의 대부분은 해제 검증의 기록 대조를 본다 — 허용 목록이 열려 있다고 두고, 목록 자체는 아래 전용 시험이 기본값(빈 목록)으로 본다."""
    monkeypatch.setattr(executor, "DUPLICATE_DELETE_HARMLESS_KINDS", frozenset({"instance"}))


def _world():
    w = World(); iid, vid = w.instance_with_volume(); w.backup(vid)
    return w, iid


def _unknown(tmp_path):
    """삭제 호출이 공급자에 닿기 전에 실패해(주입) 결과 불명으로 열린 의도 — 공급자 기록은 비어 있다."""
    w, iid = _world()
    ap = w.approval(iid)
    p = tmp_path / "intents.json"
    w.cloud.inject("delete", "fail_before")
    r = execute_delete(cloud=w.cloud, ledger=w.ledger, intents=DurableIntentLog(p), **w.gate(ap, iid))
    assert r.status == "UNKNOWN"
    assert resume(w.cloud, Ledger(), DurableIntentLog(p)) == {ap.request_id: "UNKNOWN_CALL_OUTCOME"}
    return w, iid, ap, p


def _link(p, ap, request_id="req-1"):
    """호출 때 공급자의 오류 응답에서 받은 요청 ID가 의도에 저장된 상태를 만든다(실행기가 결과 불명으로 돌려보낼 때 남기는 값)."""
    DurableIntentLog(p).note_provider_request_id(ap.request_id, request_id)


def _phases(p):
    return [e["phase"] for e in json.loads(p.read_text(encoding="utf-8"))]


def _resolve(w, p, ap, tmp_path, kind="no_call_record_after_wait", cloud=None, ref="CloudTrail 조회"):
    audit = FileAuditLog(tmp_path / "audit.jsonl", w.clock.now)
    return resolve_unknown_dispatch(DurableIntentLog(p), ap.request_id, cloud=cloud or w.cloud, audit=audit, resolved_by="owner", evidence_kind=kind,
                                    evidence_ref=ref, now=w.clock.now() + timedelta(hours=1), min_wait=timedelta(minutes=30))


def _resolved_events(tmp_path):
    f = tmp_path / "audit.jsonl"
    return [e for e in FileAuditLog(f, lambda: None).entries if e["event"] == "dispatch_resolved"] if f.exists() else []


def _dispatched_at(p):
    from datetime import datetime
    return datetime.fromisoformat(json.loads(p.read_text(encoding="utf-8"))[0]["dispatched_at"])


# ---- 모의 클라우드의 호출 기록 ----
def test_the_fake_cloud_records_successful_and_refused_delete_calls_but_not_calls_that_never_arrived():
    w, iid = _world()
    since = w.clock.now() - timedelta(minutes=1)
    w.fake.protect(iid, termination_protection=True)
    with pytest.raises(Exception):
        w.fake.delete(iid)                                                       # 보호가 켜져 서비스가 거부했다 — 호출은 닿았다
    w.cloud.inject("delete", "fail_before")
    with pytest.raises(CloudUnavailable):
        w.cloud.delete(iid)                                                       # 공급자에 닿기 전에 실패 — 기록이 없다
    calls = w.fake.delete_calls(iid, "instance", since)
    assert [(c.name, c.error_code) for c in calls] == [("TerminateInstances", "NotPermitted")]
    assert calls[0].request_id                                                       # 실패한 호출 기록은 이벤트 ID를 가진다(해제 증거 참조의 대상)
    w.fake.protect(iid, termination_protection=False)
    w.fake.delete(iid)
    calls = w.fake.delete_calls(iid, "instance", since)
    assert sorted((c.name, c.error_code or "") for c in calls) == [("TerminateInstances", ""), ("TerminateInstances", "NotPermitted")]      # 같은 시각이면 순서는 정해지지 않는다
    assert w.fake.delete_calls("i-other", "instance", since) == [] and w.fake.delete_calls(iid, "instance", w.clock.now() + timedelta(days=1)) == []


def test_refused_delete_calls_do_not_appear_as_deletions_in_the_event_lookup_that_detectors_read():
    """실패한 호출 기록을 별도 목록에 둔다 — 「사람의 직접 삭제 감지」 같은 기존 소비자가 거부된 호출을 삭제로 읽지 않는다."""
    w, iid = _world()
    w.fake.protect(iid, termination_protection=True)
    with pytest.raises(Exception):
        w.fake.delete(iid)
    assert [e for e in w.fake.lookup_events(w.clock.now().replace(year=2000)) if e.name == "TerminateInstances"] == []


# ---- 해제 검증 ----
def test_no_call_record_closes_when_the_provider_shows_no_delete_call_at_all(tmp_path):
    w, iid, ap, p = _unknown(tmp_path)
    assert _resolve(w, p, ap, tmp_path) is True and _phases(p) == ["closed"] and len(_resolved_events(tmp_path)) == 1


@pytest.mark.parametrize("kind", ["no_call_record_after_wait", "provider_call_failed"])
def test_a_successful_delete_call_in_the_provider_record_blocks_every_evidence_kind(tmp_path, kind):
    w, iid, ap, p = _unknown(tmp_path)
    w.fake._event("TerminateInstances", iid, "someone")                               # 공급자 기록에는 성공한 삭제 호출이 있다(대상이 아직 보이더라도)
    with pytest.raises(EvidenceNotVerified) as e:
        _resolve(w, p, ap, tmp_path, kind)
    assert e.value.reason == "provider_shows_successful_delete" and _phases(p) == ["intent"] and _resolved_events(tmp_path) == []


def test_no_call_record_is_refused_when_a_failed_call_record_exists(tmp_path):
    w, iid, ap, p = _unknown(tmp_path)
    w.fake._failed_calls.append(__import__("server_guard.model", fromlist=["Event"]).Event(w.clock.now(), "TerminateInstances", iid, "agent", "NotPermitted", "evt-1"))
    with pytest.raises(EvidenceNotVerified) as e:
        _resolve(w, p, ap, tmp_path, "no_call_record_after_wait")
    assert e.value.reason == "call_records_exist" and _phases(p) == ["intent"]


def test_provider_call_failed_closes_only_when_the_stored_request_id_matches_a_failed_record(tmp_path):
    from server_guard.model import Event
    w, iid, ap, p = _unknown(tmp_path)
    _link(p, ap, "req-1")
    with pytest.raises(EvidenceNotVerified) as e:                                      # 기록이 하나도 없다 — 「실패했다」는 말을 뒷받침하지 못한다
        _resolve(w, p, ap, tmp_path, "provider_call_failed")
    assert e.value.reason == "no_failed_call_record" and _phases(p) == ["intent"]
    w.fake._failed_calls.append(Event(_dispatched_at(p) + timedelta(seconds=1), "TerminateInstances", iid, "agent", "NotPermitted", "req-1"))
    assert _resolve(w, p, ap, tmp_path, "provider_call_failed") is True and _phases(p) == ["closed"]


@pytest.mark.parametrize("exc", [AccessDenied("x"), CloudUnavailable("x"), NotSupported("x"), CloudTimeout("x")])
def test_an_unreadable_provider_record_never_closes_and_the_same_command_can_be_retried(tmp_path, exc):
    w, iid, ap, p = _unknown(tmp_path)

    class Broken:
        def __init__(self, inner):
            self._inner = inner

        def delete_calls(self, *a, **k):
            raise exc

        def __getattr__(self, name):
            return getattr(self._inner, name)
    with pytest.raises(EvidenceNotVerified) as e:
        _resolve(w, p, ap, tmp_path, cloud=Broken(w.cloud))
    assert e.value.reason == f"lookup_failed:{type(exc).__name__}" and _phases(p) == ["intent"] and _resolved_events(tmp_path) == []
    assert _resolve(w, p, ap, tmp_path) is True                                        # 선점을 풀어 두었으므로 기록이 읽힐 때 같은 명령이 닫는다


def test_a_cloud_without_a_provider_record_lookup_never_closes(tmp_path):
    w, iid, ap, p = _unknown(tmp_path)

    class NoLookup:
        def __init__(self, inner):
            self._inner = inner

        def __getattr__(self, name):
            if name == "delete_calls":
                raise AttributeError(name)
            return getattr(self._inner, name)
    with pytest.raises(EvidenceNotVerified) as e:
        _resolve(w, p, ap, tmp_path, cloud=NoLookup(w.cloud))
    assert e.value.reason == "provider_records_unavailable" and _phases(p) == ["intent"]


def test_a_record_slightly_before_the_dispatch_time_counts_but_an_old_one_does_not(tmp_path):
    """호출 시각은 우리 시계, 기록 시각은 공급자 시계다 — 어긋남 한도(`PROVIDER_CLOCK_SKEW`)만큼 이른 기록은 이 호출의 것일 수 있어 센다."""
    from server_guard.model import Event
    w, iid, ap, p = _unknown(tmp_path)
    at = _dispatched_at(p)
    w.fake._event("TerminateInstances", iid, "x", at - PROVIDER_CLOCK_SKEW - timedelta(seconds=1))        # 한도보다 이르다 — 이 호출의 것이 아니다
    assert _resolve(w, p, ap, tmp_path) is True


def test_a_record_inside_the_skew_window_blocks(tmp_path):
    w, iid, ap, p = _unknown(tmp_path)
    at = _dispatched_at(p)
    w.fake._event("TerminateInstances", iid, "x", at - PROVIDER_CLOCK_SKEW + timedelta(seconds=1))
    with pytest.raises(EvidenceNotVerified):
        _resolve(w, p, ap, tmp_path)


def test_other_resources_records_are_ignored(tmp_path):
    w, iid, ap, p = _unknown(tmp_path)
    w.fake._event("TerminateInstances", "i-9999", "x")
    assert _resolve(w, p, ap, tmp_path) is True


def test_the_cli_prints_the_reason_and_exits_1_when_the_evidence_is_not_verified(tmp_path, capsys):
    from server_guard import l2_resolve
    w, iid, ap, p = _unknown(tmp_path)
    w.fake._event("TerminateInstances", iid, "someone")
    code = l2_resolve.main(["--intents", str(p), "--audit", str(tmp_path / "audit.jsonl"), "--request-id", ap.request_id, "--resolved-by", "owner",
                            "--evidence-kind", "no_call_record_after_wait", "--evidence-ref", "x", "--min-wait-minutes", "30"],
                           cloud=w.cloud, now=w.clock.now() + timedelta(hours=1))
    assert code == 1 and "provider_shows_successful_delete" in capsys.readouterr().out and _phases(p) == ["intent"]


# ---- #305 자동 리뷰 반영: 허용 목록 · 실패 기록과 현재 요청의 연결
def test_the_allow_list_is_empty_by_default_so_no_call_record_cannot_close_anything(tmp_path, monkeypatch):
    """기록이 없다는 것은 호출이 안 나갔다는 증거가 아니다(기록이 늦게 보일 수 있다) — 중복 호출이 무해하다고 확인한 종류만 이 경로로 닫는다(설계 3-6 ③)."""
    monkeypatch.undo()                                                                  # 이 파일의 자동 허용 목록을 되돌려 코드의 기본값을 본다
    assert executor.DUPLICATE_DELETE_HARMLESS_KINDS == frozenset()
    w, iid, ap, p = _unknown(tmp_path)
    with pytest.raises(EvidenceNotVerified) as e:
        _resolve(w, p, ap, tmp_path)
    assert e.value.reason == "duplicate_call_safety_unconfirmed" and _phases(p) == ["intent"] and _resolved_events(tmp_path) == []


def test_an_allow_list_for_another_kind_does_not_open_this_kind(tmp_path, monkeypatch):
    monkeypatch.setattr(executor, "DUPLICATE_DELETE_HARMLESS_KINDS", frozenset({"volume", "db_instance"}))
    w, iid, ap, p = _unknown(tmp_path)
    with pytest.raises(EvidenceNotVerified) as e:
        _resolve(w, p, ap, tmp_path)
    assert e.value.reason == "duplicate_call_safety_unconfirmed"


def test_the_allow_list_does_not_loosen_the_failed_call_path(tmp_path, monkeypatch):
    """허용 목록은 「기록 없음」 경로만 연다 — 실패 증거 경로는 목록과 무관하게 요청 ID 대조가 필요하다."""
    monkeypatch.setattr(executor, "DUPLICATE_DELETE_HARMLESS_KINDS", frozenset())
    from server_guard.model import Event
    w, iid, ap, p = _unknown(tmp_path)
    _link(p, ap, "req-9")
    w.fake._failed_calls.append(Event(_dispatched_at(p) + timedelta(seconds=1), "TerminateInstances", iid, "agent", "NotPermitted", "req-9"))
    assert _resolve(w, p, ap, tmp_path, "provider_call_failed") is True


def test_a_failure_of_another_call_does_not_close_this_one_even_when_this_calls_success_record_is_late(tmp_path):
    """#305 2차 리뷰의 반례: 이 호출은 실제로 성공했지만 성공 기록이 아직 안 보이고, 같은 자원에 **다른 호출**의 실패 기록만 보인다 — 요청 ID가 달라 닫지 않는다."""
    from server_guard.model import Event
    w, iid, ap, p = _unknown(tmp_path)
    _link(p, ap, "req-mine")
    w.fake._failed_calls.append(Event(_dispatched_at(p) + timedelta(seconds=1), "TerminateInstances", iid, "someone-else", "NotPermitted", "req-theirs"))
    with pytest.raises(EvidenceNotVerified) as e:
        _resolve(w, p, ap, tmp_path, "provider_call_failed")
    assert e.value.reason == "failed_record_not_linked_to_this_call" and _phases(p) == ["intent"] and _resolved_events(tmp_path) == []


def test_a_call_whose_request_id_was_never_received_stays_open_for_the_failed_call_path(tmp_path):
    """호출 때 공급자의 요청 ID를 받지 못했다면(응답 유실·시간 초과) 어떤 실패 기록도 이 호출의 것임을 증명하지 못한다 — 계속 열어 둔다."""
    from server_guard.model import Event
    w, iid, ap, p = _unknown(tmp_path)
    w.fake._failed_calls.append(Event(_dispatched_at(p) + timedelta(seconds=1), "TerminateInstances", iid, "agent", "NotPermitted", "req-1"))
    with pytest.raises(EvidenceNotVerified) as e:
        _resolve(w, p, ap, tmp_path, "provider_call_failed")
    assert e.value.reason == "no_provider_request_id" and _phases(p) == ["intent"]


def test_a_failed_record_without_a_request_id_cannot_match(tmp_path):
    from server_guard.model import Event
    w, iid, ap, p = _unknown(tmp_path)
    _link(p, ap, "req-1")
    w.fake._failed_calls.append(Event(_dispatched_at(p) + timedelta(seconds=1), "TerminateInstances", iid, "agent", "NotPermitted"))
    with pytest.raises(EvidenceNotVerified) as e:
        _resolve(w, p, ap, tmp_path, "provider_call_failed")
    assert e.value.reason == "failed_record_not_linked_to_this_call"


def test_a_failed_record_of_another_resource_never_counts(tmp_path):
    from server_guard.model import Event
    w, iid, ap, p = _unknown(tmp_path)
    _link(p, ap, "req-2")
    w.fake._failed_calls.append(Event(_dispatched_at(p) + timedelta(seconds=1), "TerminateInstances", "i-9999", "agent", "NotPermitted", "req-2"))
    with pytest.raises(EvidenceNotVerified) as e:
        _resolve(w, p, ap, tmp_path, "provider_call_failed")
    assert e.value.reason == "no_failed_call_record"


# ---- 호출 때 받은 요청 ID를 의도에 남긴다
class _ErrorWithRequestId(CloudUnavailable):
    request_id = "req-from-error-response"


def test_the_executor_keeps_the_request_id_of_an_error_response_when_the_outcome_stays_unknown(tmp_path):
    w, iid = _world()
    ap = w.approval(iid)
    p = tmp_path / "intents.json"

    def boom(rid, kind=None):
        raise _ErrorWithRequestId("throttled")
    w.fake.delete = boom
    r = execute_delete(cloud=w.cloud, ledger=w.ledger, intents=DurableIntentLog(p), **w.gate(ap, iid))
    assert r.status == "UNKNOWN"
    assert json.loads(p.read_text(encoding="utf-8"))[0]["provider_request_id"] == "req-from-error-response"


def test_no_request_id_is_stored_when_the_error_carries_none(tmp_path):
    w, iid, ap, p = _unknown(tmp_path)
    assert "provider_request_id" not in json.loads(p.read_text(encoding="utf-8"))[0]


def test_the_cli_refuses_no_call_record_by_default_and_says_why(tmp_path, capsys, monkeypatch):
    from server_guard import l2_resolve
    monkeypatch.undo()
    w, iid, ap, p = _unknown(tmp_path)
    code = l2_resolve.main(["--intents", str(p), "--audit", str(tmp_path / "audit.jsonl"), "--request-id", ap.request_id, "--resolved-by", "owner",
                            "--evidence-kind", "no_call_record_after_wait", "--evidence-ref", "x", "--min-wait-minutes", "30"],
                           cloud=w.cloud, now=w.clock.now() + timedelta(hours=1))
    assert code == 1 and "duplicate_call_safety_unconfirmed" in capsys.readouterr().out and _phases(p) == ["intent"]


# ---- ⑨ 해제 기록을 저장한 뒤 닫기에 실패했다가 다시 오는 경우(#305 3차 자동 리뷰) ----
# 불변식: `dispatch_resolved`가 감사 기록에 있는 요청은 의도가 **닫힘**으로 끝난다 — 되돌아가 「열린 의도」로 남거나, 해제 기록과 「실행됨」 확정이 함께 남지 않는다.
# 기록이 있으면 그것이 영수증이다 — 이미 공급자 기록으로 검증을 마쳤으므로 다시 조회하지 않고 닫기만 이어 한다(재조회 때 대상이 사라졌거나 조회가 실패하면 기록과 의도가 어긋난다).

def _saved_but_not_closed(tmp_path, monkeypatch):
    """해제 기록은 저장됐지만 닫기(`finish_resolve`)가 실패해 의도가 `resolving`으로 남은 상태를 만든다."""
    w, iid, ap, p = _unknown(tmp_path)
    real = DurableIntentLog.finish_resolve

    def boom(self, request_id):
        raise OSError("디스크 가득 참")
    monkeypatch.setattr(DurableIntentLog, "finish_resolve", boom)
    with pytest.raises(OSError):
        _resolve(w, p, ap, tmp_path)
    monkeypatch.setattr(DurableIntentLog, "finish_resolve", real)
    assert _phases(p) == ["resolving"] and len(_resolved_events(tmp_path)) == 1          # 전제: 기록은 있고 의도는 열려 있다
    return w, iid, ap, p


def test_a_retry_after_the_receipt_closes_without_reading_the_target_again(tmp_path, monkeypatch):
    w, iid, ap, p = _saved_but_not_closed(tmp_path, monkeypatch)
    w.fake._resources.pop(iid)                                                           # 다시 올 때까지 대상이 사라졌다(다른 경로의 삭제)
    assert _resolve(w, p, ap, tmp_path) is True
    assert _phases(p) == ["closed"] and len(_resolved_events(tmp_path)) == 1             # 열린 의도로 되돌리지 않는다 — 기록과 의도가 같은 이야기를 한다


def test_a_retry_after_the_receipt_does_not_depend_on_the_provider_records_being_readable_again(tmp_path, monkeypatch):
    w, iid, ap, p = _saved_but_not_closed(tmp_path, monkeypatch)

    class _Down:
        def __getattr__(self, name):
            def call(*a, **k):
                raise CloudUnavailable("cloudtrail down")
            return call
    assert _resolve(w, p, ap, tmp_path, cloud=_Down()) is True
    assert _phases(p) == ["closed"] and len(_resolved_events(tmp_path)) == 1


def test_a_retry_with_a_longer_min_wait_still_closes_what_the_receipt_already_proved(tmp_path, monkeypatch):
    w, iid, ap, p = _saved_but_not_closed(tmp_path, monkeypatch)
    audit = FileAuditLog(tmp_path / "audit.jsonl", w.clock.now)
    assert resolve_unknown_dispatch(DurableIntentLog(p), ap.request_id, cloud=w.cloud, audit=audit, resolved_by="owner",
                                    evidence_kind="no_call_record_after_wait", evidence_ref="다시 확인",
                                    now=w.clock.now() + timedelta(hours=1), min_wait=timedelta(days=7)) is True
    assert _phases(p) == ["closed"]


def test_without_a_receipt_a_resolving_intent_is_still_verified_again(tmp_path):
    """영수증이 없으면(기록 저장 전에 멈춤) 이전처럼 처음부터 검증한다 — 대상이 사라졌으면 닫지 않고 열린 의도로 되돌린다."""
    w, iid, ap, p = _unknown(tmp_path)
    assert DurableIntentLog(p).begin_resolve(ap.request_id) is True                       # 선점만 하고 멈춘 상태
    w.fake._resources.pop(iid)
    assert _resolve(w, p, ap, tmp_path) is False
    assert _phases(p) == ["intent"] and _resolved_events(tmp_path) == []


def test_a_receipt_for_another_request_does_not_close_this_one(tmp_path):
    w, iid, ap, p = _unknown(tmp_path)
    audit = FileAuditLog(tmp_path / "audit.jsonl", w.clock.now)
    audit.append("dispatch_resolved", request_id="some-other-request", resource_id="x", actor="owner", code="owner_confirmed", details={})
    assert DurableIntentLog(p).begin_resolve(ap.request_id) is True
    w.fake._resources.pop(iid)
    assert _resolve(w, p, ap, tmp_path) is False and _phases(p) == ["intent"]


def test_a_stray_receipt_does_not_skip_verification_for_an_intent_that_was_not_resolving(tmp_path, monkeypatch):
    """영수증 지름길은 **이미 `resolving`이던 의도**에만 쓴다 — 열린 의도(`intent`)에 영수증이 우연히 있어도 검증을 건너뛰지 않는다."""
    w, iid, ap, p = _unknown(tmp_path)
    audit = FileAuditLog(tmp_path / "audit.jsonl", w.clock.now)
    audit.append("dispatch_resolved", request_id=ap.request_id, resource_id=iid, actor="owner", code="owner_confirmed", details={})
    monkeypatch.setattr(executor, "DUPLICATE_DELETE_HARMLESS_KINDS", frozenset())         # 검증하면 `duplicate_call_safety_unconfirmed`로 막힌다
    with pytest.raises(EvidenceNotVerified):
        _resolve(w, p, ap, tmp_path)
    assert _phases(p) == ["intent"]


# ---- ⑩ 두 해제 명령이 겹치는 경우(#305 4차 자동 리뷰) ----
# 불변식: 한 요청의 해제는 **한 번에 하나만** 돈다 — 한쪽이 해제 기록을 저장한 뒤 다른 쪽이 의도를 열린 쪽으로 되돌리지 못한다(최종 상태는 항상 「닫힘」이고 해제 기록은 한 번).
# 의도 파일 옆의 전용 잠금(`<경로>.resolve.lock`)을 `resolve_unknown_dispatch` 전체에 걸쳐 쥔다 — 프로세스가 죽으면 OS가 풀어 다시 시도할 수 있다.

class _Proxy:
    def __init__(self, inner):
        self._inner = inner

    def __getattr__(self, name):
        return getattr(self._inner, name)


def test_two_overlapping_resolves_are_serialized_so_a_failed_lookup_cannot_reopen_a_saved_receipt(tmp_path):
    import threading
    w, iid, ap, p = _unknown(tmp_path)
    a_inside, release_a, b_touched = threading.Event(), threading.Event(), threading.Event()

    class _SlowProviderRecords(_Proxy):
        def delete_calls(self, *a, **k):
            a_inside.set()
            assert release_a.wait(10)
            return self._inner.delete_calls(*a, **k)

    class _LookupFails(_Proxy):
        def get(self, *a, **k):
            b_touched.set()
            raise CloudUnavailable("일시적 조회 실패")
    out = {}

    def run(name, cloud):
        out[name] = _resolve(w, p, ap, tmp_path, cloud=cloud)
    ta = threading.Thread(target=run, args=("a", _SlowProviderRecords(w.cloud)))
    tb = threading.Thread(target=run, args=("b", _LookupFails(w.cloud)))
    ta.start()
    assert a_inside.wait(10)                                                             # A가 공급자 기록을 읽는 도중이다(해제 선점은 끝났다)
    tb.start()
    assert not b_touched.wait(0.5), "B가 A의 해제가 끝나기 전에 대상을 읽었다 — 해제가 직렬화되지 않았다"
    release_a.set()
    ta.join(10); tb.join(10)
    assert out == {"a": True, "b": False}                                                # B는 A가 끝낸 뒤 열린 해제가 없어 아무것도 하지 않는다
    assert _phases(p) == ["closed"] and len(_resolved_events(tmp_path)) == 1


def test_a_resolve_waiting_behind_a_crashed_one_can_still_proceed(tmp_path):
    """해제 잠금은 쥔 프로세스가 죽으면 풀린다 — 죽은 해제가 남긴 `resolving`은 같은 명령을 다시 실행하면 이어진다."""
    w, iid, ap, p = _unknown(tmp_path)

    class _Died(BaseException):
        pass

    class _Crash(_Proxy):
        def delete_calls(self, *a, **k):
            raise _Died()
    with pytest.raises(_Died):
        _resolve(w, p, ap, tmp_path, cloud=_Crash(w.cloud))
    assert _resolve(w, p, ap, tmp_path) is True and _phases(p) == ["closed"]


# ---- 확정 거부(권한·보호·사용 중)에서도 풀기 **전에** 요청 ID를 남긴다(#413) ----
# 만료 삭제 진입점처럼 의도 기록을 감싸 `release()`에서 다른 저장(예약 해제)을 먼저 하는 호출자가 그 사이에 멈추면, 의도는 「호출 표시 있음」으로 남는다.
# 허가 표 1-b에서 되돌림 표시가 저장됐으면 복구가 선점을 푼다(Y1). 표시 저장 전 중단이면(Y4)
# 사람이 `provider_call_failed`로 닫을 수 있도록 그보다 먼저 공급자 요청 ID를 의도에 기록한다.
class _StoppedDuringRelease(BaseException):
    """풀기 도중 프로세스가 멈춘 것을 흉내 낸다(실행기의 `except Exception`에 잡히지 않는다)."""


class _DiesOnRelease(DurableIntentLog):
    def release(self, request_id):
        raise _StoppedDuringRelease()


def _refuse_with(w, exc_type):
    def refuse(resource_id, res):
        raise exc_type(resource_id)
    w.fake._delete_checked = refuse


@pytest.mark.parametrize("exc_type", [AccessDenied, NotPermitted, ResourceInUse])
def test_a_definite_refusal_keeps_the_request_id_before_releasing(tmp_path, exc_type):
    w, iid = _world()
    ap = w.approval(iid)
    p = tmp_path / "intents.json"
    _refuse_with(w, exc_type)
    with pytest.raises(_StoppedDuringRelease):
        execute_delete(cloud=w.cloud, ledger=w.ledger, intents=_DiesOnRelease(p), **w.gate(ap, iid))
    [entry] = json.loads(p.read_text(encoding="utf-8"))
    assert entry["phase"] == "intent" and entry["dispatching"] and entry["provider_request_id"] == "fake-req-1"
    # Y1. 확정 거부를 저장한 후 release 도중 중단되면 같은 승인과 원래 만료 시각을 복원한다.
    restarted = DurableIntentLog(p)
    assert restarted.permits.get(ap.request_id).retry_marked
    ledger = Ledger()
    assert resume(w.cloud, ledger, restarted) == {}
    record = restarted.permits.get(ap.request_id)
    assert not restarted.pending() and not ledger.spent
    assert record.state is PermitState.ISSUED and not record.retry_marked
    assert record.permit.expires_at == ap.expires_at
    assert w.cloud.calls.get("delete", 0) == 1


@pytest.mark.parametrize("exc_type", [AccessDenied, NotPermitted, ResourceInUse])
def test_refusal_interrupted_before_retry_mark_requires_provider_evidence(tmp_path, monkeypatch, exc_type):
    # Y4. 호출 표시만 있고 확정 거부의 되돌림 표시가 없으면 복구가 자동으로 풀어서는 안 된다.
    w, iid = _world()
    ap = w.approval(iid)
    p = tmp_path / "intents.json"
    log = DurableIntentLog(p)
    _refuse_with(w, exc_type)

    def crash_before_mark(request_id):
        assert log.entry(request_id)["provider_request_id"] == "fake-req-1"
        raise _StoppedDuringRelease()

    monkeypatch.setattr(log.permits, "mark_retry", crash_before_mark)
    with pytest.raises(_StoppedDuringRelease):
        execute_delete(cloud=w.cloud, ledger=w.ledger, intents=log, **w.gate(ap, iid))
    assert not DurableIntentLog(p).permits.get(ap.request_id).retry_marked
    assert resume(w.cloud, Ledger(), DurableIntentLog(p)) == {ap.request_id: "UNKNOWN_CALL_OUTCOME"}
    assert _resolve(w, p, ap, tmp_path, "provider_call_failed") is True
    assert _phases(p) == ["closed"] and _resolved_events(tmp_path)[0]["details"]["evidence_kind"] == "provider_call_failed"
    assert w.cloud.calls.get("delete", 0) == 1


@pytest.mark.parametrize("exc_type, code", [(AccessDenied, "access_denied"), (NotPermitted, "not_permitted"), (ResourceInUse, "resource_in_use")])
def test_without_a_stop_the_refusal_still_frees_the_approval(tmp_path, exc_type, code):
    w, iid = _world()
    ap = w.approval(iid)
    p = tmp_path / "intents.json"
    _refuse_with(w, exc_type)
    r = execute_delete(cloud=w.cloud, ledger=w.ledger, intents=DurableIntentLog(p), **w.gate(ap, iid))
    assert r.status == "DENIED" and r.decision.code == code
    assert json.loads(p.read_text(encoding="utf-8")) == []          # 선점이 풀려 같은 승인을 다시 쓸 수 있다(D-071)


def test_a_refusal_without_a_request_id_is_still_released(tmp_path):
    """요청 ID가 없는 거부(응답 메타데이터 없음)도 전처럼 풀린다 — 남길 값이 없을 뿐이다."""
    w, iid = _world()
    ap = w.approval(iid)
    p = tmp_path / "intents.json"

    def refuse(rid, kind=None):
        raise AccessDenied("no metadata")
    w.fake.delete = refuse
    r = execute_delete(cloud=w.cloud, ledger=w.ledger, intents=DurableIntentLog(p), **w.gate(ap, iid))
    assert r.status == "DENIED" and r.decision.code == "access_denied"
    assert json.loads(p.read_text(encoding="utf-8")) == []
