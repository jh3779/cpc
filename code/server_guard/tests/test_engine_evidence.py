"""engine 원본 수집은 스냅샷보다 먼저다. 검사 후 근거가 바뀌면 삭제를 보류한다."""
from contextlib import closing
from datetime import timedelta
import sqlite3

import pytest

from server_guard.engine_evidence import EVIDENCE_FILE
from server_guard.port import CloudUnavailable
from server_guard.web_backend import make_backend
from test_web_engine_state import Ports, approve, backup, env, executed, volumes


def setup_engine(tmp_path):
    ports = Ports()
    backend = make_backend(env(tmp_path, check="content"), restore_port_factory=ports)
    return backend, ports, tmp_path / "state" / EVIDENCE_FILE


def test_ledger_is_written_before_snapshot_and_bound_once(tmp_path, monkeypatch):
    backend, ports, path = setup_engine(tmp_path)
    session = backend.cleanup.session("p")
    create, seen = session.cloud.create_snapshot, []

    def observe(volume, *args, **kwargs):
        with closing(sqlite3.connect(path)) as db:
            row, = db.execute("SELECT snapshot,request,files FROM source_evidence WHERE volume=?", (volume,))
        assert row[:2] == (None, None) and row[2] > 0
        seen.append(volume)
        return create(volume, *args, **kwargs)

    monkeypatch.setattr(session.cloud, "create_snapshot", observe)
    backup(backend)
    assert session.backup == "done" and seen
    with closing(sqlite3.connect(path)) as db:
        rows = db.execute("SELECT volume,snapshot,request FROM source_evidence").fetchall()
    count = len(ports.creations())
    assert len(rows) == count == len(seen)
    for volume, snapshot, request in rows:
        assert request and session.pipeline.verifier.request(volume, request, snapshot) == snapshot
        assert session.pipeline.verifier.request(volume, "other", snapshot) is None
    assert len(ports.creations()) == count


@pytest.mark.parametrize("change", ["missing", "generation", "plan", "checksum", "request", "snapshot",
                                     "original", "expiry", "unreadable"])
def test_changed_source_never_authorizes_a_delete(tmp_path, change):
    backend, ports, path = setup_engine(tmp_path)
    backup(backend)
    session = backend.cleanup.session("p")
    targets = set(volumes(session))
    assert targets and session.backup == "done"
    original_calls = len(ports.creations())
    if change == "unreadable":
        path.rename(path.with_suffix(".saved"))
    elif change == "original":
        for volume in targets:
            source = session.cloud._inner._resources[volume]
            source.data_manifest = dict(source.data_manifest, checksum="0" * 64)
    elif change == "expiry":
        session.pipeline.clock.advance(timedelta(hours=24))
    else:
        with closing(sqlite3.connect(path)) as db, db:
            if change == "missing":
                db.execute("DELETE FROM source_evidence")
            elif change == "generation":
                db.execute("UPDATE source_evidence SET generation=generation+100")
            else:
                db.execute(f"UPDATE source_evidence SET {change}='changed-' || {change}")
    for volume in targets:
        assert session.pipeline.verifier.status(volume).check.status == "INCONCLUSIVE"
    if change == "unreadable":
        assert not path.exists()
        path.with_suffix(".saved").rename(path)
        assert all(session.pipeline.verifier.status(v).check.status == "INCONCLUSIVE" for v in targets)
    approve(backend, "p")
    assert not targets.intersection(executed(session))
    assert all(session.cloud.get(v) for v in targets)
    assert len(ports.creations()) == original_calls


def test_capture_failure_cannot_launch_restore(tmp_path, monkeypatch):
    backend, ports, path = setup_engine(tmp_path)
    session = backend.cleanup.session("p")
    path.rename(path.with_suffix(".saved"))
    called = []
    monkeypatch.setattr(session.cloud, "create_snapshot", lambda *a, **kw: called.append(True))
    backup(backend)
    assert session.backup == "failed"
    assert not called and not ports.creations()


def test_same_ids_on_another_plan_or_restart_are_independent(tmp_path):
    backend, ports, path = setup_engine(tmp_path)
    backup(backend, "p")
    backup(backend, "other")
    for plan in ("p", "other"):
        assert backend.cleanup.session(plan).backup == "done"
    fresh, _, _ = setup_engine(tmp_path)
    backup(fresh, "p")
    assert fresh.cleanup.session("p").backup == "done"
    with closing(sqlite3.connect(path)) as db:
        rows = db.execute("SELECT DISTINCT instance,plan FROM source_evidence").fetchall()
    assert len(rows) == 3 and len({server for server, plan in rows}) == 2
    reader = fresh.cleanup.session("p").pipeline.verifier.source_ledger
    with pytest.raises(CloudUnavailable):
        reader.bind("unknown", "absent", "request")


def test_ledger_row_lost_before_restore_records_hold_not_execution(tmp_path, monkeypatch):
    backend, ports, path = setup_engine(tmp_path)
    session = backend.cleanup.session("p")
    source = session.pipeline.verifier.source_ledger
    complete = source.complete

    def interrupt(capture, snapshot):
        complete(capture, snapshot)
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("DELETE FROM source_evidence WHERE snapshot=?", (snapshot,))

    monkeypatch.setattr(source, "complete", interrupt)
    backup(backend)
    assert session.backup == "failed" and not ports.creations()
    entries = session.pipeline.audit.entries
    assert any(e["event"] == "held" and e.get("code") == "backup_source_unavailable" for e in entries)
    assert not any(e["event"] == "executed" and e.get("code") == "backup_restore_check" for e in entries)
    assert not session.pipeline.audit.verify()
    assert not backend.cleanup._backup_intents().pending()


@pytest.mark.parametrize("advance_on, event, code", [
    ("stop", "held", "restore_pending"),
    ("delete", "gate_decision", "approval_expired"),
])
def test_expiry_before_or_after_volume_approval(tmp_path, monkeypatch, advance_on, event, code):
    backend, _, _ = setup_engine(tmp_path)
    backup(backend)
    session = backend.cleanup.session("p")
    answer = session.channel.answer
    targets = set(volumes(session))
    assert targets
    advanced = []

    def expire(request_id):
        result = answer(request_id)
        req = session.channel.asked[-1]
        if result[0] == "approve" and req.action == advance_on and not advanced:
            if advance_on == "stop" or req.resource_id in targets:
                advanced.append(req.resource_id)
                session.pipeline.clock.advance(timedelta(days=3))
        return result

    monkeypatch.setattr(session.channel, "answer", expire)
    approve(backend, "p")
    assert advanced and not targets.intersection(executed(session))
    for vid in targets:
        assert session.cloud.get(vid)
        rows = [e for e in session.pipeline.audit.entries if e.get("resource_id") == vid]
        assert any(e["event"] == event and e.get("code") == code for e in rows)
        assert any(e["event"] == "approval_issued" for e in rows) == (advance_on == "delete")
    assert not session.pipeline.audit.verify()
