"""실행기 — 게이트 통과 뒤 실제 호출. 응답 유실·재시작에도 중복 없이 이어지도록 의도 기록과 재조회를 쓴다."""
from __future__ import annotations

import contextlib
import json
import os
import tempfile
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from enum import Enum
from pathlib import Path
from typing import Any, Iterable, Iterator, Literal, Mapping

try:
    import fcntl
except ImportError:                                               # pragma: no cover — 파일 잠금이 없는 환경(Windows)
    fcntl = None  # type: ignore[assignment]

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

    # ---- 승인 선점(D-067 ①) ----------------------------------------------------------------------------
    # 「이 승인이 아직 쓰이지 않았는지 확인 + 선점 저장」을 한 번에 한다. 같은 요청 ID의 항목이 이미 있으면(진행 중 intent·
    # 실행 끝 done·결과 불명으로 닫힘 closed) 선점하지 못한다 → 실행기는 approval_reused로 거부한다.
    # 선점을 푸는(release) 것은 **삭제가 일어나지 않았음이 확실할 때뿐**이다(권한 거부·사용 중 거부 — D-071). 결과를 모른 채
    # 남은 선점은 재시작 복구(resume)가 클라우드를 읽어 확정하고, 대상이 아직 있으면 닫는다(closed — 그 승인은 끝, 새 승인 필요).
    def claim(self, request_id: str, action: str, resource_id: str) -> bool:
        if any(e["request_id"] == request_id for e in self.entries):
            return False
        IntentLog.record(self, request_id, action, resource_id)          # 하위 클래스의 잠금 있는 record를 다시 부르지 않는다(이미 잠금 안)
        return True

    def release(self, request_id: str) -> None:
        self.entries = [e for e in self.entries if not (e["request_id"] == request_id and e["phase"] == "intent")]

    def close(self, request_id: str) -> None:
        for e in self.entries:
            if e["request_id"] == request_id and e["phase"] == "intent":
                e["phase"] = "closed"

    def to_list(self) -> list[dict[str, str]]:
        return [dict(e) for e in self.entries]

    @classmethod
    def from_list(cls, data: list[dict[str, str]]) -> "IntentLog":
        return cls([dict(e) for e in data])


class IntentLogUnreadable(ValueError):
    """정리 의도 기록 파일을 읽을 수 없다. 무시하고 새로 시작하면 이전 삭제 의도를 잃으므로 **멈춘다**(사람이 확인한다)."""


class DurableIntentLog(IntentLog):
    """`IntentLog`를 파일에 **바꿀 때마다** 저장한다(D-067 ①). `record`가 돌아오면 의도는 이미 디스크에 있다 — 임시 파일에 쓰고
    `fsync` 뒤 `os.replace`로 바꿔, 쓰다 죽어도 반쯤 쓰인 파일이 남지 않는다. **저장하지 못하면(`OSError`) 예외가 그대로 나가
    `execute_delete`는 클라우드를 부르지 않는다**(기록 없는 삭제를 만들지 않는다).
    여러 객체·프로세스가 같은 파일을 써도 서로 지우지 않도록, 바꿀 때마다 파일 잠금(`<경로>.lock`, `flock`) 안에서 최신 내용을 다시 읽고 바꾼다.
    시작 경로의 `provision_intent.FileIntentLog`와 같은 방식이다. 재시작 뒤에는 같은 경로로 새 객체를 열고 `resume`을 부른다."""

    def __init__(self, path: str | os.PathLike[str]) -> None:
        super().__init__()
        if fcntl is None:
            raise RuntimeError("파일 잠금(fcntl)을 지원하지 않는 환경에서는 DurableIntentLog를 쓸 수 없다")
        self.path = Path(path)
        self._lock_path = Path(str(path) + ".lock")
        self._refresh()

    @contextlib.contextmanager
    def _locked(self, exclusive: bool) -> Iterator[None]:
        fd = os.open(self._lock_path, os.O_CREAT | os.O_RDWR, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH)
            yield
        finally:
            os.close(fd)                                                        # 닫으면 잠금이 풀린다

    def _load(self) -> None:
        if not self.path.exists():
            self.entries = []
            return
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            if not isinstance(data, list) or not all(
                    isinstance(e, dict) and {"request_id", "action", "resource_id", "phase"} <= set(e) for e in data):
                raise ValueError("목록이 아니거나 항목 모양이 다르다")
        except (OSError, ValueError) as exc:
            raise IntentLogUnreadable(f"정리 의도 기록을 읽을 수 없다: {self.path}") from exc
        self.entries = data

    def _refresh(self) -> None:
        with self._locked(False):
            self._load()

    def _write(self) -> None:
        fd, tmp = tempfile.mkstemp(dir=self.path.parent, prefix=self.path.name + ".", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(self.entries, fh, ensure_ascii=False)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp, self.path)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise

    def record(self, request_id: str, action: str, resource_id: str) -> None:
        with self._locked(True):
            self._load()                                                        # 다른 객체가 쓴 최신 내용 위에서 바꾼다
            super().record(request_id, action, resource_id)
            self._write()

    def done(self, request_id: str) -> None:
        with self._locked(True):
            self._load()
            super().done(request_id)
            self._write()

    def claim(self, request_id: str, action: str, resource_id: str) -> bool:
        """확인과 저장을 **같은 배타 잠금 안에서** 한다 — 두 프로세스·스레드가 같은 승인으로 동시에 와도 하나만 선점한다."""
        with self._locked(True):
            self._load()
            if not IntentLog.claim(self, request_id, action, resource_id):
                return False
            self._write()
            return True

    def release(self, request_id: str) -> None:
        with self._locked(True):
            self._load()
            super().release(request_id)
            self._write()

    def close(self, request_id: str) -> None:
        with self._locked(True):
            self._load()
            super().close(request_id)
            self._write()

    def pending(self) -> list[dict[str, str]]:
        self._refresh()
        return super().pending()

    def to_list(self) -> list[dict[str, str]]:
        self._refresh()
        return super().to_list()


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


def stop_denial(cloud: Any, *, resource_id: str, approver: str, approvers: frozenset[str], req_resource_id: str,
                req_action: str, issued_at: datetime, expires_at: datetime, now: datetime, opt_in: bool = False,
                scope: tuple[str, str] = ("env", "test"), max_unobserved: timedelta = timedelta(minutes=15)) -> str | None:
    """중지 직전 재확인(보안-2, D-070 ②) — 거부 이유의 첫 코드(없으면 None). 중지는 삭제 게이트를 거치지 않으므로 여기서
    승인자·대상·조치·만료·허용 범위·승인 뒤 활동을 다시 본다. 사전 동의 자동 중지(`opt_in`)는 승인자 검사만 건너뛴다."""
    if not opt_in and approver not in approvers:
        return "unauthorized_approver"
    if req_resource_id != resource_id:
        return "resource_mismatch"
    if req_action != "stop":
        return "action_mismatch"
    if now >= expires_at:
        return "approval_expired"
    try:
        res = cloud.get(resource_id)
    except CloudError:
        return "target_unavailable"
    if getattr(res, "kind", None) != "instance" or res.tags.get(scope[0]) != scope[1]:
        return "out_of_scope"
    last = getattr(res, "last_activity_at", None)
    if last is None:                                              # 활동 시각을 읽지 못했다 — "활동 없음"으로 읽지 않는다(보류 쪽, #162 자동 리뷰)
        return "activity_unknown"
    if last > issued_at:
        return "activity_after_approval"
    try:                                                          # 승인 뒤 사람이 접속했다는 직접 신호(#162 자동 리뷰 3차)
        if cloud.access_events(resource_id, issued_at):
            return "activity_after_approval"
    except (CloudError, AttributeError):                          # 조회 실패·지원하지 않는 어댑터 — 「접속 없음」으로 읽지 않는다
        return "activity_unknown"
    # 「승인 뒤 활동 없음」은 신호가 승인 요청 시각부터 지금 가까이까지 빈틈없이 덮을 때만 확정한다(#162 자동 리뷰 2차). 실제 AWS의 CPU 지표는
    # 늦게 반영되고 빠질 수 있어, 덮지 못한 구간의 활동을 「없음」으로 읽으면 다시 쓰기 시작한 서버를 멈출 수 있다. 남는 위험: 마지막
    # `max_unobserved`(기본 15분) 안의 활동은 지표 반영 지연 때문에 보지 못할 수 있다.
    seen = getattr(res, "activity_observed", None)
    if seen is None or seen[0] > issued_at or now - seen[1] > max_unobserved:
        return "activity_unknown"
    # CPU·접속 이벤트는 「안 썼다」를 증명하지 못한다 — 키 페어 SSH·앱 트래픽처럼 기록되지 않는 경로가 없는 서버만 「활동 없음」으로 확정한다.
    if getattr(res, "activity_observable", None) is not True:
        return "activity_unobservable"
    return None


PowerOutcome = Literal["EXECUTED", "UNKNOWN", "DENIED"]   # 중지·시작 호출의 결과(EXECUTED만 성공)
STATE_STOPPED, STATE_RUNNING = "stopped", "running"


@dataclass(frozen=True)
class StopCall:
    """중지 호출의 결과와, 이 호출이 클라우드에 중지를 **실제로 요청했는지**(`called`). 이미 멈춰 있어 부르지 않았으면 False다 —
    「우리가 멈춘 서버」의 근거(`power_marks`)는 요청한 중지만 센다(`l2_idle.StopRecorder`와 같은 원칙: 남이 멈춘 서버를 켜지 않는다)."""
    outcome: PowerOutcome
    called: bool


def execute_stop_traced(cloud: Any, instance_id: str) -> StopCall:
    """멱등한 중지. 응답이 유실돼도 상태를 다시 읽어 확정한다."""
    called = False
    try:
        if cloud.get(instance_id).state == STATE_STOPPED:
            return StopCall("EXECUTED", called)
        called = True
        cloud.stop(instance_id)
        return StopCall("EXECUTED", called)
    except CloudTimeout:
        try:
            return StopCall("EXECUTED" if cloud.get(instance_id).state == STATE_STOPPED else "UNKNOWN", called)
        except (CloudTimeout, CloudUnavailable):
            return StopCall("UNKNOWN", called)
    except CloudUnavailable:
        return StopCall("UNKNOWN", called)
    except AccessDenied:
        return StopCall("DENIED", False)     # 권한이 막았다 — 중지가 일어나지 않았다
    except CloudError:                       # 상태 불일치·대상 없음 등: 성공으로 세지 않고 다시 읽어 확정하도록 보류
        return StopCall("UNKNOWN", called)


def execute_stop(cloud: Any, instance_id: str) -> str:
    """멱등한 중지(`execute_stop_traced`의 결과 코드만)."""
    return execute_stop_traced(cloud, instance_id).outcome


def execute_start(cloud: Any, instance_id: str) -> PowerOutcome:
    """멱등한 시작(되돌리기). 이미 실행 중이면 부르지 않고 성공, 응답을 잃으면 다시 읽어 확정한다(`execute_stop_traced`와 같은 모양).
    결과를 모르면(반영 전 실패·다시 읽어도 실행 중이 아님) 성공으로 세지 않는다."""
    try:
        if cloud.get(instance_id).state == STATE_RUNNING:
            return "EXECUTED"
        cloud.start(instance_id)
        return "EXECUTED"
    except CloudTimeout:
        try:
            return "EXECUTED" if cloud.get(instance_id).state == STATE_RUNNING else "UNKNOWN"
        except (CloudTimeout, CloudUnavailable):
            return "UNKNOWN"
    except AccessDenied:
        return "DENIED"
    except CloudError:                       # 반영 전 실패·상태 불일치·대상 없음 등
        return "UNKNOWN"


class PowerMark(Enum):
    """감사 기록으로 본 서버 하나의 마지막 중지·시작 기록."""
    STOPPED_BY_US = "stopped_by_us"          # 이 기록을 남긴 쪽이 중지를 실제로 요청했고 멈춘 것을 확인했다
    STOP_NOT_OURS = "stop_not_ours"          # 중지를 확인했지만 요청하지 않았다(이미 멈춰 있었음) 또는 호출 여부를 남기지 않은 옛 기록
    STARTED = "started"                      # 이 기록이 시작을 요청하려 했다(직전 의도 기록부터) — 그 뒤의 멈춤은 우리 것이라고 할 수 없다


STOPPED_EVENT = "stopped"
INTENT_EVENT, START_INTENT_CODE = "intent", "start"   # 시작 호출 **직전**의 의도 기록(다른 과금·삭제 호출 전 기록과 같은 이벤트 이름)
START_AUDIT_EVENTS: dict[PowerOutcome, str] = {"EXECUTED": "started", "UNKNOWN": "start_unknown", "DENIED": "denied"}   # 시작 결과 → 감사 이벤트
_START_ATTEMPTS = frozenset({START_AUDIT_EVENTS["EXECUTED"], START_AUDIT_EVENTS["UNKNOWN"]})   # 서버 상태를 바꿨을 수 있는 시작(거부는 아무것도 바꾸지 않았다)


def _is_start_attempt(e: Mapping[str, Any]) -> bool:
    """이 기록 뒤로는 서버가 켜졌을 수 있다: 시작 직전 의도 기록부터 센다 — 시작 뒤 결과 기록을 저장하지 못해도 「우리가 멈춘 서버」로 남지 않게(#222 자동 리뷰 ①)."""
    return e.get("event") in _START_ATTEMPTS or (e.get("event") == INTENT_EVENT and e.get("code") == START_INTENT_CODE)


def power_marks(entries: Iterable[Mapping[str, Any]]) -> dict[str, PowerMark]:
    """감사 기록을 처음부터 읽어 서버별 **마지막** 중지·시작 기록을 돌려준다. 기록에 없는 서버는 빠진다(= 우리가 멈추지 않았다)."""
    marks: dict[str, PowerMark] = {}
    for e in entries:
        event = e.get("event")
        if event == STOPPED_EVENT:
            ours = e.get("code") == "EXECUTED" and (e.get("details") or {}).get("stop_called") is True
            marks[e["resource_id"]] = PowerMark.STOPPED_BY_US if ours else PowerMark.STOP_NOT_OURS
        elif _is_start_attempt(e):
            marks[e["resource_id"]] = PowerMark.STARTED
    return marks


StartDenial = Literal["unauthorized_approver", "resource_mismatch", "action_mismatch", "approval_expired",
                      "not_stopped_by_us", "target_unavailable", "out_of_scope", "not_stopped"]


def start_target_denial(cloud: Any, resource_id: str, marks: Mapping[str, PowerMark], *,
                        scope: tuple[str, str] = ("env", "test")) -> StartDenial | None:
    """다시 시작할 수 있는 서버인가 — 승인과 무관한 대상 조건만 본 거부 이유의 첫 코드(없으면 None). 다시 시작할 수 있는 목록도 이 규칙으로 만든다.
    근거가 먼저다: 감사 기록(`marks`)상 **우리가 마지막으로 멈춘** 서버가 아니면 클라우드도 읽지 않는다(남이 멈춘 서버를 켜지 않는다)."""
    if marks.get(resource_id) is not PowerMark.STOPPED_BY_US:
        return "not_stopped_by_us"
    try:
        res = cloud.get(resource_id)
    except CloudError:
        return "target_unavailable"
    if getattr(res, "kind", None) != "instance" or res.tags.get(scope[0]) != scope[1]:
        return "out_of_scope"
    if getattr(res, "state", None) != STATE_STOPPED:                  # 누가 이미 켰거나 멈추는 중이다 — 지금 상태가 우리 중지의 결과라고 볼 수 없다
        return "not_stopped"
    return None


def start_denial(cloud: Any, *, resource_id: str, approver: str, approvers: frozenset[str], req_resource_id: str, req_action: str,
                 expires_at: datetime, now: datetime, audit_entries: Iterable[Mapping[str, Any]],
                 scope: tuple[str, str] = ("env", "test")) -> StartDenial | None:
    """시작 직전 재확인(D-089, `stop_denial`과 같은 모양) — 거부 이유의 첫 코드(없으면 None). 승인자·대상·조치·만료를 본 뒤
    대상 조건(`start_target_denial`: 이 감사 기록이 멈춘 서버·허용 범위·지금 멈춰 있음)을 본다. 사전 동의 자동 시작은 없다."""
    if approver not in approvers:
        return "unauthorized_approver"
    if req_resource_id != resource_id:
        return "resource_mismatch"
    if req_action != "start":
        return "action_mismatch"
    if now >= expires_at:
        return "approval_expired"
    return start_target_denial(cloud, resource_id, power_marks(audit_entries), scope=scope)


def execute_delete(*, cloud: Any, ledger: Ledger, intents: IntentLog, **gate: Any) -> ExecResult:
    alog = gate.get("audit")
    result = _execute_delete(cloud=cloud, ledger=ledger, intents=intents, **gate)
    notable = result.status == "UNKNOWN" or (                    # EXECUTED는 _execute_delete가 의도를 확정하기 **전에** 이미 남겼다
        result.status == "DENIED" and result.decision is not None and result.decision.code in ("access_denied", "resource_in_use")
        and "approval_claimed" not in result.decision.reasons) or (
        result.status == "DENIED" and result.decision is not None and "approval_claimed" in result.decision.reasons)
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
    if not intents.claim(approval.request_id, "delete", rid):     # 호출 전에 승인 선점 + 의도 기록(한 번에, D-067 ①)
        return ExecResult("DENIED", Decision(Verdict.DENY, "approval_reused", ("approval_claimed",)))  # 다른 실행이 먼저 썼거나 진행 중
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
        intents.release(approval.request_id)                      # 권한이 막아 삭제가 일어나지 않았음이 확실하다 — 선점을 푼다(승인은 쓰지 않음)
        return ExecResult("DENIED", Decision(Verdict.DENY, "access_denied", ("access_denied",)), audit)
    except ResourceInUse:                                         # 클라우드가 「아직 쓰는 중」이라 거부(예: 프로파일이 담은 역할, 붙어 있는 볼륨)
        intents.release(approval.request_id)                      # 삭제가 일어나지 않았음이 확실하다 — 선점을 풀어 승인은 쓰지 않는다(D-071, 같은 승인 재실행 가능)
        return ExecResult("DENIED", Decision(Verdict.DENY, "resource_in_use", ("resource_in_use",)), audit)

    if alog is not None:                                          # 감사 기록을 **먼저** 남기고(즉시 저장되는 기록이면 디스크에) 그다음 의도를 확정한다
        alog.append("executed", request_id=approval.request_id, resource_id=rid, code=decision.code)   # — 사이에서 죽으면 복구가 이 기록을 보고 중복 없이 마무리한다
    ledger.spent.add(approval.request_id)
    intents.done(approval.request_id)
    audit.append({"event": "executed", "request_id": approval.request_id, "resource_id": rid})
    return ExecResult("EXECUTED", decision, audit)


def resume(cloud: Any, ledger: Ledger, intents: IntentLog, audit: Any = None) -> dict[str, str]:
    """재시작 뒤: 의도(선점)만 남은 요청은 실제 상태를 읽어 확정한다. 사라졌으면 실행된 것으로 확정하고, 아직 남아 있으면
    **선점을 닫는다**(그 승인은 끝 — 삭제가 진행 중이었는지 알 수 없으므로 같은 승인으로 다시 실행하지 않고 새 승인을 받는다, D-067 ①).
    `audit`(선택)을 주면 결과마다 `resumed`를 **먼저** 남기고, 기록이 저장된 뒤에만 의도를 확정한다(#161 자동 리뷰) —
    `FileAuditLog`처럼 저장에 실패하면 예외를 올리는 기록을 주면, 저장하지 못한 복구는 의도로 남아 다음 시작에서 다시 확정된다."""
    outcome: dict[str, str] = {}
    for e in intents.pending():
        rid = e["request_id"]
        try:
            cloud.get(e["resource_id"])
        except NotFound:
            result = "RECOVERED_EXECUTED"
        except (CloudTimeout, CloudUnavailable):
            result = "UNKNOWN"
        else:
            result = "NEW_APPROVAL_REQUIRED"
        already = audit is not None and result == "RECOVERED_EXECUTED" and any(
            x.get("request_id") == rid and x.get("event") in ("executed", "resumed") for x in getattr(audit, "entries", []))
        if audit is not None and not already:                     # 실행 기록을 남긴 뒤 의도 확정 전에 죽었으면 같은 사실을 다시 쓰지 않는다
            audit.append("resumed", request_id=rid, resource_id=e["resource_id"], code=result)
        if result == "RECOVERED_EXECUTED":
            ledger.spent.add(rid)
            intents.done(rid)
        elif result == "NEW_APPROVAL_REQUIRED":
            ledger.spent.add(rid)
            intents.close(rid)
        outcome[rid] = result
    return outcome
