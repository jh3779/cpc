"""겹친 MCP 도구 호출 — 「대기 확인 → 원장 기록 → 상태 변경」 사이에 다른 호출이 끼어들어도 원장과 메모리 상태가 어긋나지 않는다.

MCP SDK는 동기 도구 함수를 작업 스레드에서 돌린다(`anyio.to_thread.run_sync`). 그래서 같은 세션에 들어온 두 호출이 실제로 겹칠 수 있다.
여기서는 원장 기록이 저장된 **직후**(첫 호출이 상태를 바꾸기 전)에 다른 스레드에서 두 번째 호출을 넣어 그 틈을 결정적으로 만든다.
세션 잠금이 있으면 두 번째 호출은 첫 호출이 끝날 때까지 기다린다(아래 `_race`의 대기 시간이 지난 뒤 첫 호출이 이어진다).

mcp는 lg_cns 환경에만 있다. 주 환경에서는 이 파일 전체가 건너뛰어진다. lg_cns 환경에는 pytest가 없어 아래 러너로 직접 돌린다:
  PYTHONPATH=src:tests /opt/homebrew/Caskroom/miniforge/base/envs/lg_cns/bin/python tests/test_mcp_concurrent_tools.py
"""
from __future__ import annotations

import sys
import threading
import traceback
from typing import Any, Callable

try:
    import pytest
except ImportError:                      # lg_cns 환경에는 pytest가 없다
    pytest = None
if pytest is not None:
    pytest.importorskip("mcp")

from server_guard import mcp_server as ms  # noqa: E402
from server_guard.executor import INTENT_EVENT  # noqa: E402

from ledger_harness import Trace  # noqa: E402
from test_ledger_write_failure_mcp import _approved, _candidate, _session  # noqa: E402

DECISION_EVENTS = {"approval_issued": "approved", "denied": "deny", "held": "hold"}


def _race(s: ms.GuardSession, first: Callable[[], Any], second: Callable[[], Any], when: str) -> tuple[Any, Any]:
    """`first`를 부르고, 원장에 `when` 기록이 저장된 직후 다른 스레드에서 `second`를 부른다. 두 결과를 돌려준다."""
    out: dict[str, Any] = {}
    started: list[threading.Thread] = []

    def run_second() -> None:
        try:
            out["second"] = second()
        except BaseException as exc:                                          # noqa: BLE001 — 스레드 예외를 시험으로 넘긴다
            out["second_error"] = exc

    def hook(event: str, kw: dict[str, Any]) -> None:
        if event == when and not started:
            t = threading.Thread(target=run_second)
            started.append(t)
            t.start()
            t.join(timeout=0.5)          # 잠금이 없으면 이 안에 끝난다. 있으면 첫 호출이 끝날 때까지 막혀 있다

    s.audit.after_record = hook
    try:
        out["first"] = first()
    finally:
        s.audit.after_record = None
    assert started, f"`{when}` 기록이 남지 않아 겹침을 만들지 못했다"
    started[0].join(timeout=10)
    assert not started[0].is_alive(), "두 번째 호출이 끝나지 않았다(교착)"
    if "second_error" in out:
        raise out["second_error"]
    return out["first"], out["second"]


def _last_decision(s: ms.GuardSession, request_id: str) -> str | None:
    rows = [e for e in s.audit.entries if e.get("request_id") == request_id and e["event"] in DECISION_EVENTS]
    return DECISION_EVENTS[rows[-1]["event"]] if rows else None


def _pending(s: ms.GuardSession, rid: str) -> ms.RequestRecord:
    req = ms._tool_request_approval(s, rid)
    assert req["status"] == "PENDING_HUMAN_APPROVAL", req
    return s.requests[req["request_id"]]


def _decide(s: ms.GuardSession, request_id: str, decision: str) -> Callable[[], dict[str, Any]]:
    return lambda: ms._tool_submit_approval(s, request_id, decision, "owner", s.approver_credentials["owner"])


def check_decision_race(first: str, second: str) -> None:
    s = _session(Trace())
    rec = _pending(s, _candidate(s, "stop"))
    rid = rec.req.request_id
    when = {"approve": "approval_issued", "deny": "denied", "hold": "held"}[first]
    a, b = _race(s, _decide(s, rid, first), _decide(s, rid, second), when)
    won = [r for r in (a, b) if r["status"] != "REFUSED"]
    lost = [r for r in (a, b) if r["status"] == "REFUSED"]
    assert len(won) == 1 and len(lost) == 1 and lost[0]["code"] == "already_decided", (a, b)
    assert rec.status == won[0]["status"] == _last_decision(s, rid), (rec.status, _last_decision(s, rid), a, b)
    assert sum(1 for e in s.audit.entries if e.get("request_id") == rid and e["event"] in DECISION_EVENTS) == 1, \
        "결정 기록이 둘 남았다 — 원장만 보면 어느 결정이 유효한지 알 수 없다"


def check_stop_twice() -> None:
    trace = Trace()
    s = _session(trace)
    rid = _candidate(s, "stop")
    req = _approved(s, rid)
    since = len(trace.rows)
    run = lambda: ms._tool_execute_stop(s, rid, req)                         # noqa: E731
    a, b = _race(s, run, run, INTENT_EVENT)
    assert sorted(r["outcome"] for r in (a, b)) == ["DENIED", "EXECUTED"], (a, b)
    assert [r for r in (a, b) if r["outcome"] == "DENIED"][0]["code"] == "approval_reused", (a, b)
    assert trace.calls(since) == [("stop", rid)], trace.calls(since)


def check_delete_twice() -> None:
    trace = Trace()
    s = _session(trace)
    rid = _candidate(s, "delete")
    ms._tool_prepare_backup(s, rid)
    req = _approved(s, rid)
    since = len(trace.rows)
    run = lambda: ms._tool_execute_delete(s, rid, req)                       # noqa: E731
    a, b = _race(s, run, run, "gate_decision")
    assert sorted(r["outcome"] for r in (a, b)) == ["DENIED", "EXECUTED"], (a, b)
    assert [m for m, t in trace.calls(since) if t == rid] == ["delete"], trace.calls(since)


def check_request_approval_twice() -> None:
    s = _session(Trace())
    rid = _candidate(s, "stop")
    run = lambda: ms._tool_request_approval(s, rid)                          # noqa: E731
    a, b = _race(s, run, run, "owner_asked")
    assert a["request_id"] == b["request_id"], (a, b)
    assert [r.req.request_id for r in s.requests.values() if r.req.resource_id == rid and r.status == "pending"] == [a["request_id"]]


DECISION_PAIRS = [("approve", "deny"), ("deny", "approve"), ("approve", "hold"), ("hold", "approve"), ("approve", "approve")]
CHECKS: list[tuple[str, Callable[[], None]]] = [
    *((f"decision_{x}_then_{y}", (lambda x=x, y=y: check_decision_race(x, y))) for x, y in DECISION_PAIRS),
    ("stop_twice", check_stop_twice),
    ("delete_twice", check_delete_twice),
    ("request_approval_twice", check_request_approval_twice),
]


if pytest is not None:
    @pytest.mark.parametrize("name,check", CHECKS, ids=[n for n, _ in CHECKS])
    def test_overlapping_mcp_tool_calls_keep_the_ledger_and_the_session_state_in_step(name, check):
        check()


if __name__ == "__main__":
    failed = 0
    for name, check in CHECKS:
        try:
            check()
            print("ok  ", name)
        except Exception:                                                     # noqa: BLE001 — 러너는 실패를 모아 보고한다
            failed += 1
            print("FAIL", name)
            traceback.print_exc(limit=1)
    sys.exit(1 if failed else 0)
