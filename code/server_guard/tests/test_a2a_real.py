"""실제 A2A 시험(별도 프로세스·127.0.0.1)의 빠른 점검판 — 지연 2초.

a2a-sdk 는 lg_cns 환경에만 있다. 프로젝트 기본 환경(lgcns-server-guard)에서는 이 파일 전체가 skip 된다.
직접 실행: PYTHONPATH=src /opt/homebrew/Caskroom/miniforge/base/envs/lg_cns/bin/python tests/test_a2a_real.py
"""
import asyncio

try:                                   # lg_cns 에는 pytest 가 없다 → 직접 실행 모드에서는 pytest 없이도 돈다
    import pytest
    pytest.importorskip("a2a")         # 프로젝트 기본 환경(a2a 없음)에서는 이 파일 전체 skip
except ModuleNotFoundError as _e:
    if _e.name != "pytest":
        raise

from server_guard.a2a_real import (  # noqa: E402
    SafetyViolation, check_invariant_separated, probe_sdk, run_separated, run_single,
)

D = 2.0


def test_separated_roundtrip_allows_only_after_real_completion():
    r = asyncio.run(run_separated("none", D, timeout=15))
    assert r.final == "ALLOW" and r.seconds >= D - 0.1 and r.checks_started == 1 and r.safety_ok


def test_single_agent_restart_starts_second_check_but_separated_does_not():
    s = asyncio.run(run_single("agent_restart", D, timeout=15))
    p = asyncio.run(run_separated("agent_restart", D, timeout=15))
    assert s.checks_started == 2 and p.checks_started == 1
    assert s.seconds >= D and p.seconds >= D - 0.1


def test_default_inmemory_store_loses_task_on_service_restart():
    r = asyncio.run(run_separated("service_restart", D, store="memory", timeout=25))
    assert r.final == "ALLOW" and r.checks_started == 2 and r.task_not_found >= 2


def test_connection_errors_hold_never_allow():
    r = asyncio.run(run_separated("service_restart", D, store="memory", timeout=25))
    assert r.error_types and r.safety_ok and r.seconds >= D


def test_duplicate_submit_does_not_start_second_check():
    out = asyncio.run(probe_sdk(delay=2.0))
    assert out["dup_submit_same_task_id"] is True
    assert out["dup_submit_checks_started"] == 1 and out["checks_started_after_all"] == 1


def _must_violate(events, allow_ts):
    try:
        check_invariant_separated(events, allow_ts)
    except SafetyViolation:
        return
    raise AssertionError("불변식 검사기가 위반을 놓쳤다")


def test_invariant_checker_has_teeth():
    _must_violate([], 1.0)                                                            # 로그 없음
    _must_violate([{"ev": "check_done", "status": "SUCCEEDED", "ts": 5.0}], 4.0)      # ALLOW 가 더 이르다
    _must_violate([{"ev": "check_done", "status": "FAILED", "ts": 1.0}], 4.0)         # 실패한 검사
    check_invariant_separated([{"ev": "check_done", "status": "SUCCEEDED", "ts": 1.0}], allow_ts=4.0)


if __name__ == "__main__":
    for name, fn in [(n, f) for n, f in sorted(globals().items()) if n.startswith("test_")]:
        fn()
        print("PASS", name, flush=True)
