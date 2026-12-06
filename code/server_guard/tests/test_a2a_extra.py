"""a2a_extra(SDK DatabaseTaskStore·지연·API 키 인증·클라우드 쪽 복원 작업) 빠른 점검판 — 지연 2초.

a2a-sdk 는 lg_cns 환경에만 있고, sqlite 시험에는 sqlalchemy+aiosqlite+greenlet 가 추가로 필요하다(env 밖 디렉터리를 PYTHONPATH 로 얹는다).
없으면 sqlite 시험만 SKIP 한다. 프로젝트 기본 환경(a2a 없음)에서는 파일 전체가 skip 된다.
직접 실행:
  PYTHONPATH=src:<sqldeps> /opt/homebrew/Caskroom/miniforge/base/envs/lg_cns/bin/python tests/test_a2a_extra.py
"""
import asyncio
import json
import tempfile
from pathlib import Path

try:
    import pytest
    pytest.importorskip("a2a")
except ModuleNotFoundError as _e:
    if _e.name != "pytest":
        raise
    pytest = None

from server_guard.model import restore_depth_ok  # noqa: E402
from server_guard.a2a_extra import (  # noqa: E402
    SafetyViolation, check_invariant_cloud, check_no_allow_leak, probe_auth, run_extra,
)

D = 2.0
DL = 4.0        # 장애 주입(검사 시작 후 2초) 때 검사가 아직 진행 중이어야 하는 시험용 지연


class Skip(Exception):
    pass


def _need_sql():
    try:
        import aiosqlite  # noqa: F401
        import greenlet  # noqa: F401
        import sqlalchemy.ext.asyncio  # noqa: F401
    except ImportError as e:
        if pytest is not None:
            pytest.skip(f"sqlalchemy/aiosqlite/greenlet 없음: {e}")
        raise Skip(str(e))


def _run(**kw):
    return asyncio.run(run_extra(**kw))


async def _both(*coros):
    return await asyncio.gather(*coros)


# ---------------------------------------------------------------- 1. SDK DatabaseTaskStore
def test_sqlite_store_none_roundtrip_allows_after_real_completion():
    _need_sql()
    r = _run(fault="none", delay=D, store="sqlite", timeout=15)
    assert r.final == "ALLOW" and r.seconds >= D - 0.1 and r.checks_started == 1 and r.safety_ok


def test_sqlite_store_keeps_task_across_restart_resume_starts_second_check_nonresume_stays_stuck():
    _need_sql()
    resume, stuck = asyncio.run(_both(
        run_extra("service_restart", DL, store="sqlite", stale_recovery=True, timeout=30),
        run_extra("service_restart", DL, store="sqlite", stale_recovery=False, timeout=14)))
    assert resume.final == "ALLOW" and resume.checks_started == 2          # 서비스 메모리의 검사는 사라져 새 검사가 필요
    assert resume.task_not_found == 1                                      # 작업은 DB 에 남았으므로 TaskNotFound 는 최초 1회뿐
    assert stuck.final.startswith("HELD") and stuck.safety_ok and stuck.checks_started == 1   # WORKING 에 갇힌다


# ---------------------------------------------------------------- 2. 지연
def test_latency_slows_allow_but_keeps_invariant():
    base, slow = asyncio.run(_both(run_extra("none", D, latency_ms=0, timeout=20),
                                   run_extra("none", D, latency_ms=500, timeout=20)))
    assert base.final == slow.final == "ALLOW" and base.safety_ok and slow.safety_ok
    assert slow.seconds > base.seconds + 0.3
    assert slow.checks_started == 1


def test_latency_beyond_client_timeout_holds_never_allows():
    r = _run(fault="none", delay=D, latency_ms=2500, timeout=8)
    assert r.final.startswith("HELD") and r.safety_ok and r.error_types


# ---------------------------------------------------------------- 3. 인증
def test_auth_raw_http_statuses_and_card_declaration():
    out = asyncio.run(probe_auth(delay=D))
    assert out["post_without_key"] == 401 and out["post_wrong_key"] == 401 and out["post_right_key"] == 200
    assert out["card_get_without_key"] == 200 and out["card_declares_scheme"]["securitySchemes"] == ["apiKey"]
    assert out["service_auth_rejected_events"] == 2 and out["key_leaked_in_logs"] is False


def test_auth_missing_or_wrong_key_holds_right_key_allows():
    right, missing, wrong = asyncio.run(_both(
        run_extra("none", D, auth="right", timeout=15), run_extra("none", D, auth="missing", timeout=7),
        run_extra("none", D, auth="wrong", timeout=7)))
    assert right.final == "ALLOW" and right.auth_rejected == 0 and right.checks_started == 1
    for r in (missing, wrong):
        assert r.final.startswith("HELD") and r.safety_ok
        assert r.auth_rejected > 0 and r.posts_received == 0 and r.checks_started == 0   # 서비스는 아무 일도 시작하지 않았다


def test_key_leak_checker_has_teeth():
    try:
        check_no_allow_leak("sekrit", "xx sekrit yy")
    except SafetyViolation:
        return
    raise AssertionError("키 노출 검사기가 위반을 놓쳤다")


# ---------------------------------------------------------------- 4. 클라우드 쪽 복원 작업
def test_cloud_side_job_survives_restart_single_check_with_plain_polling_memory_store():
    r = _run(fault="service_restart", delay=D, store="memory", cloud_side=True, stale_recovery=False, timeout=30)
    assert r.final == "ALLOW" and r.checks_started == 1 and r.safety_ok       # 새 검사 없이 attach


def test_cloud_side_sqlite_plain_polling_is_stuck_but_reconcile_fixes_it():
    _need_sql()
    stuck, fixed = asyncio.run(_both(
        run_extra("service_restart", DL, store="sqlite", cloud_side=True, stale_recovery=False, timeout=14),
        run_extra("service_restart", DL, store="sqlite", cloud_side=True, stale_recovery=False, reconcile=True,
                  timeout=30)))
    assert stuck.final.startswith("HELD") and stuck.checks_started == 1 and stuck.safety_ok
    assert fixed.final == "ALLOW" and fixed.checks_started == 1 and fixed.submits == 1 and fixed.safety_ok


def test_cloud_invariant_checker_has_teeth():
    d = Path(tempfile.mkdtemp(prefix="cloudinv_"))
    (d / "cloud_jobs.json").write_text(json.dumps({"snap-0001": {"started": 100.0, "delay": 6.0}}))
    for ts in (99.0, 105.9):                      # 시작 전·완료 전 ALLOW 는 위반
        try:
            check_invariant_cloud(d, "snap-0001", ts)
        except SafetyViolation:
            continue
        raise AssertionError("클라우드 불변식 검사기가 위반을 놓쳤다")
    check_invariant_cloud(d, "snap-0001", 106.1)
    try:
        check_invariant_cloud(d, "snap-9999", 200.0)
    except SafetyViolation:
        return
    raise AssertionError("없는 작업에 대한 ALLOW 를 놓쳤다")


if __name__ == "__main__":
    for name, fn in [(n, f) for n, f in sorted(globals().items()) if n.startswith("test_")]:
        try:
            fn()
            print("PASS", name, flush=True)
        except Skip as e:
            print("SKIP", name, e, flush=True)


def test_cloud_side_job_only_passes_time_so_it_is_never_content_verified(tmp_path):
    """이 대역은 시간이 지났는지만 본다 — 내용 대조가 아니므로 기본 요구 깊이(content)의 게이트를 통과하면 안 된다(#289 자동 리뷰)."""
    from server_guard.a2a_extra import FileCloud
    job = FileCloud(tmp_path, 0.0)
    assert job.start("snap-x")
    done = job.status("snap-x")
    assert (done.status, done.level) == ("SUCCEEDED", "shallow")
    assert not restore_depth_ok(done.level, "content")
