"""허가 표 시험 공용 도구(시험 파일이 아니다 — `test_` 접두어가 없어 수집되지 않는다). 시계는 모두 시험이 넣는다."""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from server_guard.permit import DurablePermitStore, MemoryPermitStore, Permit, PermitKind, PermitState

T0 = datetime(2026, 12, 21, 9, 0, tzinfo=timezone.utc)
HOUR = timedelta(hours=1)


def gate_permit(permit_id: str = "p1", resource_id: str = "i-1", **over: Any) -> Permit:
    base: dict[str, Any] = dict(
        permit_id=permit_id, kind=PermitKind.GATE_PASS, resource_ids=(resource_id,), action="delete", request_id=permit_id,
        requester=None, approver="owner", policy_version="v1", issued_at=T0, expires_at=T0 + HOUR, bound={})
    base.update(over)
    return Permit(**base)


def rollback_permit(permit_id: str = "r1", resource_ids: tuple[str, ...] = ("a", "b"), plan_id: str = "plan-1", **over: Any) -> Permit:
    base: dict[str, Any] = dict(
        permit_id=permit_id, kind=PermitKind.ROLLBACK_REVIEW, resource_ids=resource_ids, action="delete", request_id=permit_id,
        requester="alice", approver="owner", policy_version="v1", issued_at=T0, expires_at=T0 + HOUR,
        bound={"plan_id": plan_id, "selected_resource_ids": list(resource_ids)})
    base.update(over)
    return Permit(**base)


def expiry_permit(permit_id: str = "e1", resource_id: str = "i-9", generation: int = 0, **over: Any) -> Permit:
    base: dict[str, Any] = dict(
        permit_id=permit_id, kind=PermitKind.EXPIRY_SILENCE, resource_ids=(resource_id,), action="delete", request_id=permit_id,
        requester=None, approver="owner", policy_version="v1", issued_at=T0, expires_at=T0 + HOUR,
        bound={"expires_tag": "2026-12-20", "notice_record_id": "notice-1", "grace_until": (T0 + HOUR).isoformat(), "generation": generation})
    base.update(over)
    return Permit(**base)


def make_store(kind: str, tmp_path: Path):
    return MemoryPermitStore() if kind == "memory" else DurablePermitStore(tmp_path / "permits.json")


def inject_record_state(path: Path, permit_id: str, state: str) -> None:
    """파일판 허가의 상태를 직접 바꾼다 — 코드로는 닿지 않는 예약 칸(「삭제 시작」)을 시험하는 데만 쓴다."""
    data = json.loads(path.read_text(encoding="utf-8"))
    for rec in data["records"]:
        if rec["permit"]["permit_id"] == permit_id:
            rec["state"] = state
    path.write_text(json.dumps(data), encoding="utf-8")


def reach(store, permit: Permit, state: PermitState, *, marked: bool = False, tmp_path: Path | None = None) -> None:
    """허가를 정해진 상태로 가져간다. 모두 공개 함수의 정상 경로만 쓴다(예약 칸 `DELETING`만 파일판에서 직접 주입)."""
    assert store.issue_or_get(permit).ok
    if state is PermitState.ISSUED:
        return
    if state is PermitState.EXPIRED:
        assert store.expire(permit.permit_id, permit.expires_at).ok
        return
    assert store.confirm(permit.permit_id, permit.issued_at + timedelta(minutes=1),
                         bound_generation=0 if permit.kind.value == "expiry_silence" else None).ok
    if state is PermitState.CONFIRMED:
        if marked:
            assert store.mark_retry(permit.permit_id).ok
        return
    if state is PermitState.DONE:
        assert store.settle(permit.permit_id, PermitState.DONE).ok
    elif state is PermitState.UNKNOWN:
        assert store.settle(permit.permit_id, PermitState.UNKNOWN).ok
    elif state is PermitState.ABORTED_BEFORE_CALL:
        assert store.abort_before_call(permit.permit_id).ok
    elif state is PermitState.DELETING:
        assert tmp_path is not None
        inject_record_state(tmp_path / "permits.json", permit.permit_id, PermitState.DELETING.value)
    else:                                                                       # pragma: no cover
        raise AssertionError(state)


class CallCounter:
    """`cloud.delete`를 흉내 낸다 — 몇 번 불렸는지만 센다."""

    def __init__(self) -> None:
        self.calls: list[str] = []

    def delete(self, resource_id: str) -> None:
        self.calls.append(resource_id)


def run_gate(store, permit: Permit, counter: CallCounter, *, resource_ids: tuple[str, ...] | None = None, action: str = "delete",
             now: datetime | None = None, bound_generation: int | None = None) -> str:
    """⑥이 클라우드를 부르기 **전에** 하는 일(다시 읽어 대조 → `confirm`)을 시험 안에서 되풀이한다. 둘 다 통과한 호출자만 `delete`를 부른다.
    1-b에서 `execute_permit`이 이 순서를 그대로 옮긴다 — 지금은 저장소가 거부하는지만 본다. 돌려주는 값은 거부 사유(통과면 `ok`)."""
    now = now or permit.issued_at + timedelta(minutes=1)
    v = store.verify(permit, resource_ids=resource_ids if resource_ids is not None else permit.resource_ids, action=action, now=now)
    if not v.ok:
        return str(v.code)
    c = store.confirm(permit.permit_id, now, bound_generation=bound_generation)
    if not c.ok:
        return str(c.code)
    for rid in permit.resource_ids:
        counter.delete(rid)
    return "ok"
