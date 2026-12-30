"""LangGraph 판 흐름(`graph.py`)도 `Pipeline`처럼 **게이트가 보류할 것이 확실한 복원 검사 결과는 사람에게 승인을 묻지 않고 보류한다**(WBS 3.1 후속, #373 자동 리뷰 낮은 위험).

성공도 실패도 아닌 상태(상한 도달·모르는 이름)를 게이트는 `restore_pending` 보류로 읽는다(`gate.py`의 「모르는 상태」 경로). `Pipeline._handle`은 이 경우 승인을 먼저 묻지 않는데
(`pipeline.py`의 `_restore_unreadable`), 그래프의 `_prepare_backup_node`에는 같은 처리가 없어 승인을 묻고 나서 게이트가 보류했다(막힘 쪽이라 삭제는 일어나지 않았다).

langgraph가 없는 환경에서는 이 파일 전체가 건너뛰어진다(SDK 환경 전용, `requirements-sdk.txt`).
"""
from __future__ import annotations

import tempfile
from datetime import timedelta
from pathlib import Path

import pytest

pytest.importorskip("langgraph")

from conftest import World  # noqa: E402

from server_guard import graph  # noqa: E402
from server_guard.backup import BackupStatus, BackupVerifier  # noqa: E402
from server_guard.graph import GuardRuntime, run_to_completion  # noqa: E402
from server_guard.manifest import build_manifest  # noqa: E402
from server_guard.pipeline import ScriptedChannel  # noqa: E402
from server_guard.port import RestoreCheck  # noqa: E402
from server_guard.provision_expiry import ExpiryProposer  # noqa: E402

ENTRIES = [("/a", 10, "aa")]


def _verifier_returning(status: str):
    """복원 검사 결과의 상태 이름만 바꾸는 검증기(나머지는 기본 `BackupVerifier`와 같다)."""
    class Fixed(BackupVerifier):
        def status(self, volume_id):
            base = super().status(volume_id)
            return None if base is None else BackupStatus(base.snapshot_id, base.age, RestoreCheck(status, "content", "시험"))
    return Fixed


def _run(monkeypatch, status):
    monkeypatch.setattr(graph, "BackupVerifier", _verifier_returning(status))
    w = World()
    vid = w.fake.add_volume(tags={"env": "test", "expires": "2000-01-01"}, age=timedelta(days=12), data_manifest=build_manifest(ENTRIES))
    w.fake.seed_snapshot(vid, age=timedelta(hours=1), corrupted=False, tags={"env": "test"})
    rt = GuardRuntime(w.cloud, w.clock, ScriptedChannel(w.clock, {vid: (1, "approve", "owner")}), proposer=ExpiryProposer())
    with tempfile.TemporaryDirectory() as d:
        out = run_to_completion(rt, Path(d) / "ck.pkl")
    results = {r["resource_id"]: (r["outcome"], r["code"]) for r in out["state"]["results"]}
    return w, vid, out, results


@pytest.mark.parametrize("status", ["BUDGET_EXHAUSTED", "INCONCLUSIVE", "SOMETHING_NEW"])
def test_a_restore_result_that_is_neither_success_nor_failure_is_held_without_asking_a_human(monkeypatch, status):
    w, vid, out, results = _run(monkeypatch, status)
    assert results[vid] == ("HELD", "restore_pending"), results
    assert out["payloads"] == [], "게이트가 보류할 것이 확실하면 사람에게 묻지 않는다"
    assert vid in {r.id for r in w.fake.list_inventory(["volume"])}


def test_control_a_successful_restore_still_asks_and_deletes(monkeypatch):
    """대조군: 상태 이름만 `SUCCEEDED`로 바꾸면 같은 세계에서 승인을 묻고 삭제한다 — 위 시험이 흐름 전체를 막아서 통과한 것이 아님을 보인다."""
    w, vid, out, results = _run(monkeypatch, "SUCCEEDED")
    assert results[vid] == ("EXECUTED", "ok"), results
    assert len(out["payloads"]) == 1
