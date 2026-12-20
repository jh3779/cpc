"""D-123 ⑩ ㉢의 MCP 판 — 실행 도구(`execute_stop`·`execute_delete`)를 부르는 순간부터 원장이 쓰이지 않으면 클라우드 변경 호출이 0회다.

MCP에서는 승인 발급 기록이 사람이 부르는 다른 도구(`submit_approval`)에서 남으므로, 실행 도구는 그 전에 한참 떨어져 불릴 수 있다.
그래서 실패 지점을 실행 도구 호출 앞에 걸고, 그 도구 안에서 원장 쓰기를 확인한 뒤에만 클라우드를 부르는지 본다(D-123 ④).
본 시험(`test_ledger_write_failure.py`)의 도구를 그대로 쓴다. LangGraph 판은 감사 기록을 체크포인트 상태 안에 두므로(따로 쓰는 원장이 없다) 여기서 다루지 않는다.

mcp는 lg_cns 환경에만 있다. 주 환경에서는 이 파일 전체가 건너뛰어진다. lg_cns 환경에는 pytest가 없어 아래 러너로 직접 돌린다:
  PYTHONPATH=src:tests /opt/homebrew/Caskroom/miniforge/base/envs/lg_cns/bin/python tests/test_ledger_write_failure_mcp.py
"""
from __future__ import annotations

import sys
import traceback

try:
    import pytest
except ImportError:                      # lg_cns 환경에는 pytest가 없다
    pytest = None
if pytest is not None:
    pytest.importorskip("mcp")

from server_guard import mcp_server as ms  # noqa: E402
from server_guard.backup import BackupVerifier  # noqa: E402
from server_guard.demo import build_world  # noqa: E402

from ledger_harness import LedgerDown, Run, Trace, Traced, attempt, is_pre_record, sweep, weaker_calls  # noqa: E402


def _session(trace: Trace, once: bool = False) -> ms.GuardSession:
    clock, fake, cloud, names = build_world()
    s = ms.GuardSession(world=(clock, fake, Traced(cloud, trace), names))
    s.audit = LedgerDown(clock.now, trace, once)
    s.verifier = BackupVerifier(s.cloud, clock.now)
    s.pl.audit, s.pl.verifier = s.audit, s.verifier
    return s


def _approved(s: ms.GuardSession, rid: str) -> str:
    req = ms._tool_request_approval(s, rid)
    assert req["status"] == "PENDING_HUMAN_APPROVAL", req
    ok = ms._tool_submit_approval(s, req["request_id"], "approve", "owner", s.approver_credentials["owner"])
    assert ok["status"] == "approved", ok
    return req["request_id"]


def _candidate(s: ms.GuardSession, action: str, *, needs_backup: bool = False) -> str:
    items = ms._tool_propose_cleanup(s, "정리해 줘")["items"]
    for it in items:
        if it["label"] == "cleanup" and it["action"] == action:
            rid = it["resource_id"]
            if not needs_backup or s.pl._volumes_of(rid, it["kind"]) and s.verifier.status(s.pl._volumes_of(rid, it["kind"])[0]) is None:
                return rid
    raise AssertionError(f"demo 세계에 {action} 후보가 없다: {items}")


def mcp_stop(k: int | None, once: bool = False) -> Run:
    trace = Trace()
    s = _session(trace, once)
    rid = _candidate(s, "stop")
    req = _approved(s, rid)
    s.audit.arm(k)                                   # 승인과 실행 사이에 원장이 끊겼다
    try:
        ms._tool_execute_stop(s, rid, req)
    except OSError:
        pass
    return Run(trace, s.audit)


def mcp_delete(k: int | None, once: bool = False) -> Run:
    trace = Trace()
    s = _session(trace, once)
    rid = _candidate(s, "delete")
    ms._tool_prepare_backup(s, rid)
    req = _approved(s, rid)
    s.audit.arm(k)
    try:
        ms._tool_execute_delete(s, rid, req)
    except OSError:
        pass
    return Run(trace, s.audit)


def mcp_backup(k: int | None, once: bool = False) -> Run:
    """백업 준비 도구(스냅샷 생성·복원 검사 요청) — 공용 도우미 `Pipeline._prepare_backup`을 거친다."""
    trace = Trace()
    s = _session(trace, once)
    rid = _candidate(s, "delete", needs_backup=True)
    s.audit.arm(k)
    try:
        ms._tool_prepare_backup(s, rid)
    except OSError:
        pass
    return Run(trace, s.audit)


SCENARIOS = [mcp_stop, mcp_delete, mcp_backup]


def _flow(k: int | None, once: bool, action: str) -> Run:
    """에이전트·승인자의 도구 순서 전체(제안 → 백업 준비(삭제만) → 승인 요청 → 승인 → 실행). 도구가 원장 실패로 멈추면 한 번 더 부른다."""
    trace = Trace()
    s = _session(trace, once)
    s.audit.arm(k)
    attempt(lambda: ms._tool_propose_cleanup(s, "정리해 줘"))
    rid = next(i.resource_id for i in s.proposals.values() if i.label == "cleanup" and i.action == action)
    if action == "delete":
        attempt(lambda: ms._tool_prepare_backup(s, rid))
    req: dict = {}
    attempt(lambda: req.update(ms._tool_request_approval(s, rid)))
    if "request_id" not in req:
        return Run(trace, s.audit)
    attempt(lambda: ms._tool_submit_approval(s, req["request_id"], "approve", "owner", s.approver_credentials["owner"]))
    run = ms._tool_execute_stop if action == "stop" else ms._tool_execute_delete
    attempt(lambda: run(s, rid, req["request_id"]))
    return Run(trace, s.audit)


def mcp_stop_flow(k: int | None, once: bool = False) -> Run:
    return _flow(k, once, "stop")


def mcp_delete_flow(k: int | None, once: bool = False) -> Run:
    return _flow(k, once, "delete")


FLOWS = [mcp_stop_flow, mcp_delete_flow]


def _check_once(scenario) -> None:
    """(D) 원장 쓰기가 한 번만 실패하고 회복된 뒤 다시 불러도, 정상 실행보다 적은 호출 전 기록으로 나가는 호출이 없다(#404 자동 리뷰 ①)."""
    clean, runs = sweep(scenario, once=True)
    bad = [(k, b) for k, r in runs if (b := weaker_calls(clean, r))]
    assert bad == [], (scenario.__name__, bad)


def _check(scenario) -> None:
    clean, runs = sweep(scenario)
    for k, r in runs:                                                       # (A) 실패한 쓰기 뒤에는 호출 없음
        first = next((i for i, row in enumerate(r.trace.rows) if row[0] == "fail"), None)
        assert first is None or not r.trace.calls(first + 1), (scenario.__name__, k, r.trace.rows[first:])
    k, r = runs[0]                                                          # (B) 실행 도구 호출 때부터 원장이 끊기면 호출 0회
    assert r.trace.calls(r.trace.armed_at) == [], (scenario.__name__, r.trace.rows[r.trace.armed_at:])
    start = clean.trace.armed_at                                            # (C) 그 도구 안에서, 호출마다 같은 대상의 호출 전 기록이 먼저 저장됐다
    for i in range(start, len(clean.trace.rows)):
        kind, method, target, _ = clean.trace.rows[i]
        if kind == "call":
            last = next((row for row in reversed(clean.trace.rows[start:i]) if row[0] == "rec" and row[2] == target), None)
            assert is_pre_record(last, events=("intent",)), (scenario.__name__, method, target, last)   # 이 도구 안의 기록만 본다(승인 발급은 앞 도구의 것)


if pytest is not None:
    @pytest.mark.parametrize("scenario", SCENARIOS, ids=lambda f: f.__name__)
    def test_an_mcp_execution_tool_makes_no_cloud_change_once_the_ledger_is_down(scenario):
        _check(scenario)

    @pytest.mark.parametrize("scenario", FLOWS, ids=lambda f: f.__name__)
    def test_a_ledger_write_that_fails_once_never_lets_an_mcp_retry_skip_a_pre_record(scenario):
        _check_once(scenario)


if __name__ == "__main__":
    failed = 0
    for sc, check in [*((x, _check) for x in SCENARIOS), *((x, _check_once) for x in FLOWS)]:
        try:
            check(sc)
            print("ok  ", sc.__name__)
        except Exception:                                                     # noqa: BLE001 — 러너는 실패를 모아 보고한다
            failed += 1
            print("FAIL", sc.__name__)
            traceback.print_exc()
    sys.exit(1 if failed else 0)
