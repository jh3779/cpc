"""틈 재현 — 현재 코드에서 **서로 다른 승인 두 건이 같은 자원을 함께 선점**한다(설계 2절 마지막 문단, 불변 조건 8).

`IntentLog.claim`은 같은 자원에 이미 **호출 직전 표시(`dispatching`)가 붙은** 의도가 있을 때만 거부한다(`executor.py` `unresolved_dispatch`/`claim`).
선점과 표시 사이에는 다른 승인이 끼어들 수 있고, 그러면 두 실행이 각자 `cloud.delete`까지 간다.

이 파일의 시험은 **`executor.py`·`gate.py`를 고치지 않는 1-a에서 현재 동작을 그대로 붙잡는다**:
 * `test_claim_alone_*` — `claim` 단독으로는 막지 못한다는 **현재 사실**(특성 시험). 1-b가 `claim`을 고치지 않으므로(설계 3-3: 의도 기록은 그대로 둔다) 계속 참이어야 한다 —
   그래서 막는 층이 `confirm`(허가 표)이어야 하는 이유다.
 * `test_two_approvals_for_one_resource_call_the_cloud_once` — 원하는 성질(삭제 호출 1회). **지금은 실패한다**(호출 2회) — `xfail(strict=True)`로 두었다.
   1-b가 `confirm`을 `execute_delete` 앞에 끼우면 이 시험이 통과(XPASS)하고, strict라 표시를 떼라고 실패로 알려 준다. 떼면 일반 회귀 시험이 된다.
   실패하는 출력은 `--runxfail`로 볼 수 있다. 모의 환경이며 실제 AWS는 부르지 않는다."""
from __future__ import annotations

import threading

import pytest

from server_guard.executor import DurableIntentLog, IntentLog, execute_delete

from conftest import World


def _world():
    w = World()
    iid, vid = w.instance_with_volume()
    w.backup(vid)
    return w, iid


class _PausedBeforeMark:
    """`dispatching`(호출 직전 표시) **직전에** 멈추는 의도 기록 — 선점은 끝났고 아직 표시는 없는 틈을 시험이 정한 순간에 만든다."""

    def __init__(self) -> None:
        self.reached = threading.Event()
        self.resume = threading.Event()

    def pause(self, request_id: str) -> None:
        if request_id == "req-A":
            self.reached.set()
            assert self.resume.wait(timeout=30), "시험이 재개 신호를 주지 않았다"


class _PausingMemoryLog(IntentLog):
    def __init__(self, hook: _PausedBeforeMark) -> None:
        super().__init__()
        self.hook = hook

    def dispatching(self, request_id, at=""):
        self.hook.pause(request_id)
        return super().dispatching(request_id, at)


class _PausingDurableLog(DurableIntentLog):
    def __init__(self, path, hook: _PausedBeforeMark) -> None:
        self.hook = hook
        super().__init__(path)

    def dispatching(self, request_id, at=""):
        self.hook.pause(request_id)
        return super().dispatching(request_id, at)


def _logs(kind: str, tmp_path, hook):
    if kind == "memory":
        shared = _PausingMemoryLog(hook)
        return shared, shared                                                   # 같은 프로세스 — 한 객체를 함께 쓴다
    p = tmp_path / "intents.json"
    return _PausingDurableLog(p, hook), DurableIntentLog(p)                      # 다른 프로세스 — 같은 파일을 따로 연다


@pytest.mark.parametrize("kind", ["memory", "durable"])
def test_claim_alone_lets_two_approvals_claim_the_same_resource(kind, tmp_path):
    """특성 시험(현재 사실): 표시가 붙기 전에는 서로 다른 요청 ID의 선점이 둘 다 성공한다. 표시가 붙은 뒤에야 세 번째가 막힌다."""
    hook = _PausedBeforeMark()
    hook.resume.set()                                                           # 이 시험은 멈추지 않고 순서대로 부른다
    log_a, log_b = _logs(kind, tmp_path, hook)
    assert log_a.claim("req-A", "delete", "i-1") is True
    assert log_b.claim("req-B", "delete", "i-1") is True                         # 같은 자원인데 둘 다 선점 — 틈
    assert log_b.dispatching("req-A") is True                                   # A에 표시가 붙은 **뒤에야**
    assert log_b.claim("req-C", "delete", "i-1") is False                       # 다른 승인이 막힌다
    assert log_b.unresolved_dispatch("i-1") == ["req-A"]


def _run_gap_scenario(kind: str, tmp_path) -> tuple[list[str], str, object]:
    """A가 선점을 끝내고 표시 직전에 멈춘 사이 B가 같은 자원을 끝까지 지운다. (삭제 호출 목록, B의 결과, A의 결과)를 돌려준다."""
    w, iid = _world()
    hook = _PausedBeforeMark()
    log_a, log_b = _logs(kind, tmp_path, hook)
    calls: list[str] = []
    real = w.cloud.delete

    def counting(resource_id, kind=None):
        calls.append(resource_id)
        return real(resource_id)
    w.cloud.delete = counting
    outcome: dict[str, object] = {}

    def run_a():
        try:
            outcome["a"] = execute_delete(cloud=w.cloud, ledger=w.ledger, intents=log_a, **w.gate(w.approval(iid, request_id="req-A"), iid)).status
        except BaseException as exc:                                            # noqa: BLE001 — 두 번째 삭제는 「없음」으로 끝나 예외가 날 수 있다. 호출 횟수만 본다
            outcome["a"] = f"raised {type(exc).__name__}"

    t = threading.Thread(target=run_a)
    t.start()
    assert hook.reached.wait(timeout=30), "A가 선점 뒤 표시 직전까지 가지 못했다"
    b = execute_delete(cloud=w.cloud, ledger=w.ledger, intents=log_b, **w.gate(w.approval(iid, request_id="req-B"), iid))   # A가 멈춘 사이 B가 끝까지 간다
    hook.resume.set()
    t.join(timeout=30)
    assert not t.is_alive()
    return calls, b.status, outcome.get("a")


@pytest.mark.parametrize("kind", ["memory", "durable"])
def test_the_gap_scenario_runs_to_the_end_and_calls_the_cloud_at_least_once(kind, tmp_path):
    """장면이 실제로 돌았는지 확인한다(1-b 전후 모두 참) — 아래 xfail 시험이 장면 고장 때문에 「예상 실패」로 숨지 않게 한다."""
    calls, b_status, a_status = _run_gap_scenario(kind, tmp_path)
    assert 1 <= len(calls) <= 2 and b_status in ("EXECUTED", "DENIED") and a_status is not None


@pytest.mark.xfail(strict=True, reason="1-a 현재 코드의 틈: 같은 자원에 서로 다른 승인 둘이 각자 cloud.delete까지 간다 — 1-b의 confirm이 막는다(설계 3-2의 3번)")
@pytest.mark.parametrize("kind", ["memory", "durable"])
def test_two_approvals_for_one_resource_call_the_cloud_once(kind, tmp_path):
    calls, b_status, a_status = _run_gap_scenario(kind, tmp_path)
    assert len(calls) == 1, f"같은 자원에 삭제 호출이 {len(calls)}회 나갔다(B: {b_status}, A: {a_status})"      # 지금은 2회
