"""복원 성공 뒤 원본 근거가 달라진 경우 모의 삭제 게이트를 확인한다."""
from dataclasses import replace
from datetime import timedelta

import pytest

from server_guard.gate import Verdict
from test_content_gate import build, creates, judge


@pytest.mark.parametrize("change", ["volume", "time", "checksum", "missing", "boolean"])
def test_same_snapshot_id_cannot_reuse_success_after_reference_change(monkeypatch, change):
    world, volume, port = build()
    assert judge(world, volume).verdict is Verdict.ALLOW
    snap, = world.cloud.list_snapshots(volume)
    altered = {
        "volume": dict(volume_id="different"),
        "time": dict(created_at=snap.created_at - timedelta(minutes=1)),
        "checksum": dict(reference=dict(snap.reference, checksum="0" * 64)),
        "missing": dict(reference=None),
        "boolean": dict(reference=dict(snap.reference, files=True)),
    }
    monkeypatch.setattr(world.cloud, "list_snapshots", lambda _: [replace(snap, **altered[change])])
    assert judge(world, volume).verdict is Verdict.HOLD
    assert len(creates(port)) == 2 and not world.cloud.calls.get("delete")


def bound_verifier(change=None):
    from server_guard.content_check import InMemoryContentLedger
    from server_guard.content_gate import ContentBackupVerifier, RestoreEvidence
    from server_guard.executor import IntentLog
    from test_content_gate import ACCT, REGION

    w, vid, port = build(request=False)
    snap, = w.cloud.list_snapshots(vid)
    ref = snap.reference
    proof = RestoreEvidence("request", 1, ACCT, REGION, vid, snap.id, snap.created_at, w.clock.now(),
                            w.clock.now() + timedelta(minutes=5), "manifest-v1",
                            ref["files"], ref["bytes"], ref["checksum"])
    proof = replace(proof, **(change or {}))
    source = {"request": proof}
    w.verifier = ContentBackupVerifier(w.cloud, w.clock.now, port, InMemoryContentLedger(), IntentLog(),
                                       account=ACCT, region=REGION, evidence=proof, resolve_evidence=source.__getitem__)
    return w, vid, port, source


@pytest.mark.parametrize("change", [
    {"generation": True}, {"generation": 0}, {"volume_id": "other"}, {"snapshot_id": "other"},
    {"account": "wrong"}, {"region": "different"}, {"algorithm": "unknown"},
    {"files": True}, {"size": 0}, {"checksum": "0" * 64}, {"completed_at": None},
])
def test_unverified_source_never_starts_restore(change):
    w, vid, port, _ = bound_verifier(change)
    assert w.verifier.request(vid, "request") is None
    assert judge(w, vid).verdict is Verdict.HOLD
    assert not creates(port)


@pytest.mark.parametrize("fault", ["expired", "rotation", "missing", "ok"])
def test_live_authority_is_checked_at_delivery_without_repeating_restore(fault):
    w, vid, port, source = bound_verifier()
    proof = source["request"]
    assert "request" not in repr(proof) and proof.checksum not in repr(proof)
    assert w.verifier.request(vid, "other") is None
    assert w.verifier.request(vid) is None and not creates(port)
    assert w.verifier.request(vid, "request") == proof.snapshot_id
    assert judge(w, vid).verdict is Verdict.ALLOW
    if fault == "expired":
        w.clock.advance(timedelta(minutes=5))
    if fault == "rotation":
        source["request"] = replace(proof, generation=2)
    if fault == "missing":
        source.clear()
    expected = Verdict.ALLOW if fault == "ok" else Verdict.HOLD
    assert judge(w, vid).verdict is expected
    source["request"] = proof
    assert judge(w, vid).verdict is expected
    assert len(creates(port)) == 2 and not w.cloud.calls.get("delete")


def test_invalidated_by_repeat_request_cannot_be_reused():
    w, vid, port, source = bound_verifier()
    proof = source["request"]
    assert w.verifier.request(vid, "request") == proof.snapshot_id
    source.clear()
    assert w.verifier.request(vid, "request") is None
    source["request"] = proof
    assert w.verifier.request(vid, "request") is None
    assert judge(w, vid).verdict is Verdict.HOLD
    assert len(creates(port)) == 2


def test_unknown_snapshot_time_is_inconclusive(monkeypatch):
    world, volume, port = build()
    snap, = world.cloud.list_snapshots(volume)
    monkeypatch.setattr(world.cloud, "list_snapshots", lambda _: [replace(snap, created_at=None)])
    assert judge(world, volume).verdict is Verdict.HOLD
    assert not world.cloud.calls.get("delete")


@pytest.mark.parametrize("invalid_first", [True, False])
@pytest.mark.parametrize("fault", ["missing", "naive"])
def test_mixed_completed_times_hold_before_selecting_snapshot(monkeypatch, invalid_first, fault):
    from server_guard.port import CloudUnavailable

    world, volume, port = build()
    snap, = world.cloud.list_snapshots(volume)
    invalid = replace(snap, created_at=None if fault == "missing" else snap.created_at.replace(tzinfo=None))
    valid = replace(snap, id="older", created_at=snap.created_at - timedelta(minutes=1))
    mixed = [invalid, valid] if invalid_first else [valid, invalid]
    with monkeypatch.context() as patch:
        patch.setattr(world.cloud, "list_snapshots", lambda _: mixed)
        assert judge(world, volume).verdict is Verdict.HOLD
        with pytest.raises(CloudUnavailable):
            world.verifier.request(volume)
    assert judge(world, volume).verdict is Verdict.HOLD
    assert len(creates(port)) == 2 and not world.cloud.calls.get("delete")
