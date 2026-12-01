"""실행기 — 게이트 통과 뒤 실제 호출. 응답 유실·재시작에도 중복 없이 이어지도록 의도 기록과 재조회를 쓴다."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from .gate import Approval, Decision, Ledger, Verdict, evaluate_delete
from .port import AccessDenied, CloudError, CloudTimeout, CloudUnavailable, NotFound, ResourceInUse


@dataclass
class IntentLog:
    """외부 호출 전에 의도를 먼저 적는다(재시작 뒤 복구용). 영속화는 to_list/from_list로."""
    entries: list[dict[str, str]] = field(default_factory=list)

    def record(self, request_id: str, action: str, resource_id: str) -> None:
        self.entries.append({"request_id": request_id, "action": action, "resource_id": resource_id, "phase": "intent"})

    def done(self, request_id: str) -> None:
        for e in self.entries:
            if e["request_id"] == request_id:
                e["phase"] = "done"

    def pending(self) -> list[dict[str, str]]:
        return [e for e in self.entries if e["phase"] == "intent"]

    def to_list(self) -> list[dict[str, str]]:
        return [dict(e) for e in self.entries]

    @classmethod
    def from_list(cls, data: list[dict[str, str]]) -> "IntentLog":
        return cls([dict(e) for e in data])


@dataclass
class ExecResult:
    status: str  # EXECUTED | DENIED | HELD | UNKNOWN
    decision: Decision | None = None
    audit: list[dict[str, str]] = field(default_factory=list)


def ensure_snapshot(cloud: Any, volume_id: str, request_id: str, max_attempts: int = 3) -> str:
    """같은 request_id로는 스냅샷이 정확히 1개만 생기게 한다(응답 유실 뒤에는 태그로 재조회)."""
    def existing() -> str | None:
        for s in cloud.list_snapshots(volume_id):
            if s.tags.get("cleanup-request-id") == request_id:
                return s.id
        return None

    last: Exception | None = None
    for _ in range(max_attempts):
        found = existing()
        if found:
            return found
        try:
            return cloud.create_snapshot(volume_id, {"env": "test", "cleanup-request-id": request_id})   # 정책 v02·v03이 허용하는 태그 키
        except CloudTimeout as exc:   # 반영됐는지 모름 → 다음 바퀴에서 재조회
            last = exc
        except CloudUnavailable as exc:  # 반영 안 됨 → 재시도
            last = exc
    found = existing()
    if found:
        return found
    raise last or CloudUnavailable("ensure_snapshot")


def execute_stop(cloud: Any, instance_id: str) -> str:
    """멱등한 중지. 응답이 유실돼도 상태를 다시 읽어 확정한다."""
    try:
        if cloud.get(instance_id).state == "stopped":
            return "EXECUTED"
        cloud.stop(instance_id)
        return "EXECUTED"
    except CloudTimeout:
        try:
            return "EXECUTED" if cloud.get(instance_id).state == "stopped" else "UNKNOWN"
        except (CloudTimeout, CloudUnavailable):
            return "UNKNOWN"
    except CloudUnavailable:
        return "UNKNOWN"
    except AccessDenied:
        return "DENIED"
    except CloudError:                       # 상태 불일치·대상 없음 등: 성공으로 세지 않고 다시 읽어 확정하도록 보류
        return "UNKNOWN"


def execute_delete(*, cloud: Any, ledger: Ledger, intents: IntentLog, **gate: Any) -> ExecResult:
    alog = gate.get("audit")
    result = _execute_delete(cloud=cloud, ledger=ledger, intents=intents, **gate)
    notable = result.status in ("EXECUTED", "UNKNOWN") or (
        result.status == "DENIED" and result.decision is not None and result.decision.code in ("access_denied", "resource_in_use"))
    if alog is not None and notable:   # 게이트 판정 자체는 _execute_delete가 이미 기록했다
        ap = gate.get("approval")
        alog.append({"EXECUTED": "executed", "UNKNOWN": "unknown", "DENIED": "denied"}[result.status],
                    request_id=ap.request_id if ap else "", resource_id=gate["resource_id"],
                    code=result.decision.code if result.decision else "")
    return result


def _execute_delete(*, cloud: Any, ledger: Ledger, intents: IntentLog, **gate: Any) -> ExecResult:
    alog = gate.pop("audit", None)   # 선택: AuditLog. 있으면 판정·실행을 기록한다
    approval: Approval | None = gate.get("approval")
    rid0 = gate["resource_id"]
    req = approval.request_id if approval else ""
    decision = evaluate_delete(cloud=cloud, ledger=ledger, **gate)
    if alog is not None:
        alog.append("gate_decision", request_id=req, resource_id=rid0, code=decision.code,
                     details={"verdict": decision.verdict.value, "reasons": list(decision.reasons)})
    if decision.verdict is Verdict.DENY:
        return ExecResult("DENIED", decision)
    if decision.verdict is Verdict.HOLD:
        return ExecResult("HELD", decision)

    assert approval is not None
    rid = gate["resource_id"]
    intents.record(approval.request_id, "delete", rid)           # 호출 전에 의도 기록
    audit = [{"event": "intent", "request_id": approval.request_id, "resource_id": rid}]
    try:
        cloud.delete(rid)
    except CloudTimeout:                                          # 반영 여부 불명 → 재조회
        try:
            cloud.get(rid)
        except NotFound:
            pass                                                  # 이미 사라짐 = 반영됨
        except (CloudTimeout, CloudUnavailable):
            return ExecResult("UNKNOWN", decision, audit)         # 성공으로 세지 않고 보류
        else:
            return ExecResult("UNKNOWN", decision, audit)         # 아직 있음 → 재게이트 뒤 다시
    except CloudUnavailable:
        return ExecResult("UNKNOWN", decision, audit)
    except AccessDenied:
        return ExecResult("DENIED", Decision(Verdict.DENY, "access_denied", ("access_denied",)), audit)
    except ResourceInUse:                                         # 클라우드가 「아직 쓰는 중」이라 거부(예: 프로파일이 담은 역할, 붙어 있는 볼륨)
        intents.done(approval.request_id)                         # 삭제가 일어나지 않았음이 확실하다 — 재시작 뒤 복구할 것이 없다. 승인은 쓰지 않는다
        return ExecResult("DENIED", Decision(Verdict.DENY, "resource_in_use", ("resource_in_use",)), audit)

    ledger.spent.add(approval.request_id)
    intents.done(approval.request_id)
    audit.append({"event": "executed", "request_id": approval.request_id, "resource_id": rid})
    return ExecResult("EXECUTED", decision, audit)


def resume(cloud: Any, ledger: Ledger, intents: IntentLog) -> dict[str, str]:
    """재시작 뒤: 의도만 남은 요청은 실제 상태를 읽어 확정하고, 아직 남아 있으면 재게이트를 요구한다."""
    outcome: dict[str, str] = {}
    for e in intents.pending():
        try:
            cloud.get(e["resource_id"])
        except NotFound:
            ledger.spent.add(e["request_id"])
            intents.done(e["request_id"])
            outcome[e["request_id"]] = "RECOVERED_EXECUTED"
        except (CloudTimeout, CloudUnavailable):
            outcome[e["request_id"]] = "UNKNOWN"
        else:
            outcome[e["request_id"]] = "REGATE_REQUIRED"
    return outcome
