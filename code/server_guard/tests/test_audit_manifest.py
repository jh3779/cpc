from datetime import timedelta

from server_guard.audit import AuditLog, scrub
from server_guard.executor import execute_delete
from server_guard.manifest import build_manifest, compare_manifest

from conftest import World


def test_audit_chain_detects_tamper_deletion_and_insertion():
    w = World()
    log = AuditLog(w.clock.now)
    for i in range(4):
        log.append("proposed", request_id=f"r{i}", resource_id=f"i-{i}", code="idle")
    assert log.verify() == []
    lines = log.to_lines()
    restored = AuditLog.from_lines(w.clock.now, lines)
    assert restored.verify() == []                                                  # 저장·복원 뒤에도 유효
    tampered = AuditLog.from_lines(w.clock.now, lines)
    tampered.entries[1]["code"] = "changed"
    assert any("내용 변조" in p for p in tampered.verify())
    dropped = AuditLog.from_lines(w.clock.now, lines)
    del dropped.entries[1]
    assert dropped.verify()                                                         # 중간 삭제도 잡는다(번호·이전 해시)
    swapped = AuditLog.from_lines(w.clock.now, lines)
    swapped.entries[1], swapped.entries[2] = swapped.entries[2], swapped.entries[1]
    assert swapped.verify()                                                         # 순서 바꿔치기도 잡는다


def test_audit_scrubs_secret_keys_and_key_shaped_values():
    # 키 모양 시험값은 저장소 키 검사에 걸리지 않도록 조각으로 이어 만든다
    w = World()
    log = AuditLog(w.clock.now)
    e = log.append("proposed", details={"api_key": "abc", "note": "AKI" + "AABCDEFGHIJKLMNOP", "nested": {"Password": "x", "ok": "fine"},
                                        "list": ["sk-" + "a" * 30, "plain"]})
    assert e["details"] == {"api_key": "<redacted>", "note": "<redacted>", "nested": {"Password": "<redacted>", "ok": "fine"},
                            "list": ["<redacted>", "plain"]}
    assert scrub({"a": 1}) == {"a": 1}


def test_executor_writes_gate_decision_and_outcome_to_audit_log():
    w = World()
    iid, vid = w.instance_with_volume(); w.backup(vid)
    log = AuditLog(w.clock.now)
    denied = execute_delete(cloud=w.cloud, ledger=w.ledger, intents=w.intents, audit=log, **w.gate(None, iid))
    assert denied.status == "DENIED"
    ap = w.approval(iid)
    ok = execute_delete(cloud=w.cloud, ledger=w.ledger, intents=w.intents, audit=log, **w.gate(ap, iid))
    assert ok.status == "EXECUTED"
    assert [(e["event"], e["code"]) for e in log.entries] == [("gate_decision", "no_approval"), ("gate_decision", "ok"), ("executed", "ok"), ("post_delete_check", "clean")]
    assert [e["event"] for e in log.for_request(ap.request_id)] == ["gate_decision", "executed", "post_delete_check"] and log.verify() == []


def test_manifest_compare_never_claims_content_verification_without_a_reference():
    files = [("/data/a.csv", 100, "h1"), ("/data/b.csv", 200, "h2")]
    ref = build_manifest(files)
    assert ref == build_manifest(reversed(files))                                   # 순서와 무관
    assert compare_manifest(ref, build_manifest(files)) == ("SUCCEEDED", "")
    assert compare_manifest(ref, build_manifest(files[:1])) == ("FAILED", "manifest_mismatch:files")
    assert compare_manifest(ref, build_manifest([files[0], ("/data/b.csv", 200, "XX")])) == ("FAILED", "manifest_mismatch:checksum")
    assert compare_manifest(None, ref) == ("SHALLOW_ONLY", "no_reference_manifest")  # 기준값 없으면 내용 검증을 주장하지 않는다
    assert compare_manifest(ref, None) == ("FAILED", "restore_missing")
