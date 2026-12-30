"""실행기 — 게이트 통과 뒤 실제 호출. 응답 유실·재시작에도 중복 없이 이어지도록 의도 기록과 재조회를 쓴다."""
from __future__ import annotations

import contextlib
import hashlib
import json
import os
import tempfile
import threading
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from enum import Enum, StrEnum
from pathlib import Path
from typing import Any, Callable, Iterable, Iterator, Literal, Mapping

try:
    import fcntl
except ImportError:                                               # pragma: no cover — 파일 잠금이 없는 환경(Windows)
    fcntl = None  # type: ignore[assignment]

from .detectors import function_of_log_group
from .gate import Approval, Decision, Ledger, Verdict, decide_delete, delete_permit, evaluate_delete, in_scope
from .model import LogGroup, OldestLogEvent
from .permit import DELETE_CAP, DELETE_CAP_WINDOW, DELETE_SPENT_STATES, DurablePermitStore, MemoryPermitStore, Permit, PermitCode, PermitKind, PermitRecord, PermitState, PermitStore, ReconcileAction, reconcile_action
from .port import AccessDenied, ClaimingDeletePort, CloudError, CloudTimeout, CloudUnavailable, NotFound, NotPermitted, NotSupported, ResourceInUse
from .provider_profile import AWS, ProviderProfile
from .safety_nets import DeletePlan, is_going_away, is_pending_check, plan_delete, protection_hold, recheck_after_delete


_IN_MEMORY_RESOLVE_LOCK = threading.Lock()                          # 메모리 의도 기록(`IntentLog`)의 해제를 한 번에 하나만 돌린다(`IntentLog.exclusive_resolve`)


UNRESOLVED_RESULTS = frozenset({"UNKNOWN", "UNKNOWN_CALL_OUTCOME"})   # `resume`이 결과를 확정하지 못한 의도 — 적용됐는지 모른다(소비처가 같은 집합을 쓴다)


@dataclass
class IntentLog:
    """외부 호출 전에 의도를 먼저 적는다(재시작 뒤 복구용). 영속화는 to_list/from_list로."""
    entries: list[dict[str, str]] = field(default_factory=list)

    permits: PermitStore = field(default_factory=MemoryPermitStore, init=False, repr=False, compare=False)
    _mutex: Any = field(default_factory=threading.Lock, init=False, repr=False, compare=False)
    _retry_lock: Any = field(default_factory=threading.Lock, init=False, repr=False, compare=False)

    _dispatches: set[str] = field(default_factory=set, init=False, repr=False, compare=False)

    @contextlib.contextmanager
    def dispatch_lease(self, request_id: str) -> Iterator[bool]:
        """호출 표시 저장부터 결과 기록까지 요청별로 차지한다. 복구는 기다리지 않는다."""
        with self._mutex:
            acquired = request_id not in self._dispatches
            if acquired:
                self._dispatches.add(request_id)
        try:
            yield acquired
        finally:
            if acquired:
                with self._mutex:
                    self._dispatches.remove(request_id)

    def exclusive_retry(self) -> Any:
        """되돌림 표시를 본 복구가 다음 시도의 의도를 지우지 않도록 표시→해제→되돌림을 직렬화한다."""
        return self._retry_lock

    def record(self, request_id: str, action: str, resource_id: str, *, track_creation: bool = False) -> None:
        self.entries.append(dict(request_id=request_id, action=action, resource_id=resource_id, phase="intent", **({"dispatching": "not_started"} if track_creation else {})))

    def done(self, request_id: str) -> None:
        for e in self.entries:
            if e["request_id"] == request_id:
                e["phase"] = "done"

    def pending(self) -> list[dict[str, str]]:
        return [e for e in self.entries if e["phase"] in ("intent", "closing", "resolving", "recovering")]     # 닫는 중·해제 중·확정 중(`recovering`)도 끝나지 않은 미완료다

    # ---- 호출 직전 표시(`dispatching`) -----------------------------------------------------------------
    # 의도를 선점한 뒤 **클라우드 삭제를 부르기 직전에** 이 표시를 남긴다. 표시가 있는 열린 의도는 「호출이 나갔을 수 있다」는 뜻이라,
    # 재시작 때 대상이 그대로 보여도 「호출 전 중단」으로 닫지 않는다(반영 지연일 수 있다). 표시가 없으면 호출이 나가지 않았음이 확실하다.
    # 표시 필드가 없는 옛 기록은 표시 없음으로 읽는다(전과 같은 동작).
    def dispatching(self, request_id: str, at: str = "") -> bool:
        """열린 의도에 표시(와 호출 시각 `at`)를 남긴다. **이미 닫혔거나 없으면 False** — 다른 프로세스의 복구가 먼저 닫았다는 뜻이라 실행은 호출하지 않는다(#300 자동 리뷰)."""
        with self._mutex:
            for e in self.entries:
                if e["request_id"] == request_id and e["phase"] == "intent":
                    e["dispatching"] = "1"
                    if at:
                        e["dispatched_at"] = at
                    return True
            return False

    def note_provider_request_id(self, request_id: str, provider_request_id: str) -> bool:
        """호출 때 공급자가 오류 응답과 함께 돌려준 **요청 ID**를 열린 삭제 의도에 남긴다 — 나중에 `provider_call_failed` 해제가 공급자의 실패한 호출 기록이 **이 호출의 것인지** 대조하는 근거다.
        열린 의도가 아니거나 이미 있으면 False(덮어쓰지 않는다)."""
        for e in self.entries:
            if e["request_id"] == request_id and e["phase"] == "intent" and e["action"] == "delete" and "provider_request_id" not in e:
                e["provider_request_id"] = provider_request_id
                return True
        return False

    def begin_close_unflagged(self, request_id: str) -> bool:
        """복구의 「호출 전 중단」 닫기 **1단계**: 호출 표시가 **없는** 열린 의도를 「닫는 중」(`closing`)으로 바꾼다. 표시가 있거나 이미 열려 있지 않으면 False — 판단과 저장을 같은 잠금 안에서 한다.
        이 순간부터 실행 쪽의 호출 표시는 거부되고(`dispatching`은 열린 의도에만 된다), 다음 시작의 복구가 감사 기록을 마치고 닫는다(#300 3차 자동 리뷰)."""
        with self._mutex:
            for e in self.entries:
                if e["request_id"] == request_id and e["phase"] == "intent":
                    if e.get("dispatching"):
                        return False
                    e["phase"] = "closing"
                    return True
            return False

    def finish_close(self, request_id: str) -> None:
        """`closing` 의도를 `closed`로 마무리한다(감사 기록 저장 뒤)."""
        for e in self.entries:
            if e["request_id"] == request_id and e["phase"] == "closing":
                _finish_permit(self, e)
                e["phase"] = "closed"

    @contextlib.contextmanager
    def exclusive_resolve(self) -> Iterator[None]:
        """사람 해제(`resolve_unknown_dispatch`) 전체를 한 번에 하나만 돌리는 잠금 — 한쪽이 해제 기록을 저장한 뒤 다른 쪽이 의도를 열린 쪽으로 되돌리는 경쟁을 없앤다(#305 4차 자동 리뷰).
        메모리 기록은 프로세스 안 잠금이고, `DurableIntentLog`는 의도 파일 옆의 전용 파일 잠금으로 프로세스 사이도 막는다."""
        with _IN_MEMORY_RESOLVE_LOCK:
            yield

    # ---- 사람 해제(`resolve_unknown_dispatch`)의 3단계 전이: begin(선점) → 대상 재확인·감사 기록 → finish(닫음) ----------------------
    # 해제도 먼저 `resolving`으로 선점해 둬야, 해제가 대상을 읽는 사이 다른 복구가 같은 의도를 「실행됨」으로 확정하는 일이 없다(#300 5차 자동 리뷰). 복구는 `resolving`을 건드리지 않는다.
    def begin_resolve(self, request_id: str) -> bool:
        for e in self.entries:
            if e["request_id"] == request_id and e["action"] == "delete" and e.get("dispatching"):
                if e["phase"] == "intent":
                    e["phase"] = "resolving"
                    return True
                return e["phase"] == "resolving"                    # 멈췄던 같은 해제를 다시 실행하는 경우 — 이어서 한다
        return False

    # ---- 복구의 「실행으로 확정」도 같은 방식으로 조건부 선점한다(#300 6차 자동 리뷰): 복구가 목록을 먼저 읽고 조회하는 사이 해제가 `resolving`을 선점했다면 복구는 확정하지 못한다 --------------------
    def begin_recover(self, request_id: str) -> bool:
        """표시 있는 삭제 의도를 `intent`에서 `recovering`으로 **조건부** 바꾼다(저장 시점의 최신 단계가 `intent`일 때만). 이미 `recovering`이면(멈췄다 이어 받는 경우) True, 그 밖이면 False."""
        for e in self.entries:
            if e["request_id"] == request_id and e["action"] == "delete" and e.get("dispatching"):
                if e["phase"] == "intent":
                    e["phase"] = "recovering"
                    return True
                return e["phase"] == "recovering"
        return False

    def abort_recover(self, request_id: str) -> None:
        for e in self.entries:
            if e["request_id"] == request_id and e["phase"] == "recovering":
                e["phase"] = "intent"

    def abort_resolve(self, request_id: str) -> None:
        """대상이 사라졌거나 읽지 못해 해제하지 않는다 — 열린 의도로 되돌린다."""
        for e in self.entries:
            if e["request_id"] == request_id and e["phase"] == "resolving":
                e["phase"] = "intent"

    def finish_resolve(self, request_id: str) -> None:
        for e in self.entries:
            if e["request_id"] == request_id and e["phase"] == "resolving":
                e["phase"] = "closed"

    def entry(self, request_id: str) -> dict[str, str] | None:
        return next((dict(e) for e in self.entries if e["request_id"] == request_id), None)

    def unresolved_dispatch(self, resource_id: str) -> list[str]:
        """이 대상에 대해 호출이 나갔을 수 있는데 결과를 아직 모르는(열린) 삭제 요청 ID들."""
        return [e["request_id"] for e in self.entries
                if e["phase"] in ("intent", "resolving", "recovering") and e["action"] == "delete" and e.get("dispatching") and e["resource_id"] == resource_id]   # 해제·확정 중인 것도 대상을 계속 막는다

    def deletes_without_permit(self, now: datetime) -> int:
        """호출이 나갔을 수 있는데 허가 저장소가 삭제로 세지 않는 최근 삭제 수 — 허가 파일을 잃었거나 백업으로 되돌려 허가가 `발급됨`·`만료됨`일 때도 상한이 이어진다(D-149 ③).
        호출 시각을 읽을 수 없으면 계속 센다."""
        def recent(entry: dict[str, str]) -> bool:
            try:
                return datetime.fromisoformat(entry["dispatched_at"]) > now - DELETE_CAP_WINDOW
            except (KeyError, TypeError, ValueError):
                return True

        sent = [e for e in self.to_list() if e["action"] == "delete" and e.get("dispatching") and recent(e)]
        if not sent:
            return 0
        counted = {r.permit.permit_id for r in self.permits.records() if r.state in DELETE_SPENT_STATES}
        return sum(e["request_id"] not in counted for e in sent)

    # ---- 승인 선점(D-067 ①) ----------------------------------------------------------------------------
    # 「이 승인이 아직 쓰이지 않았는지 확인 + 선점 저장」을 한 번에 한다. 같은 요청 ID의 항목이 이미 있으면(진행 중 intent·
    # 실행 끝 done·결과 불명으로 닫힘 closed) 선점하지 못한다 → 실행기는 approval_reused로 거부한다.
    # 선점을 푸는(release) 것은 **삭제가 일어나지 않았음이 확실할 때뿐**이다(권한 거부·사용 중 거부 — D-071). 결과를 모른 채
    # 남은 선점은 재시작 복구(resume)가 클라우드를 읽어 확정하고, 대상이 아직 있으면 닫는다(closed — 그 승인은 끝, 새 승인 필요).
    def claim(self, request_id: str, action: str, resource_id: str, plan: str | None = None) -> bool:
        """`plan`(삭제의 재검사 계획 JSON)을 주면 의도와 **같은 저장**에 담는다 — 삭제 호출 전에 디스크에 있어야 중단 뒤 복구가 재검사할 수 있다."""
        with self._mutex:
            if any(e["request_id"] == request_id for e in self.entries):
                return False
            if action == "delete" and IntentLog.unresolved_dispatch(self, resource_id):   # 하위 클래스의 다시 읽는 조회를 부르지 않는다(이미 잠금 안). 같은 대상에 결과 불명의 호출이 열려 있으면 다른 승인도 선점하지 못한다(같은 잠금 안에서 본다)
                return False
            IntentLog.record(self, request_id, action, resource_id)          # 하위 클래스의 잠금 있는 record를 다시 부르지 않는다(이미 잠금 안)
            if plan is not None:
                self.entries[-1]["plan"] = plan
            return True

    def release(self, request_id: str) -> None:
        with self._mutex:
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
        self.permits = DurablePermitStore(str(self.path) + ".permits")

    @contextlib.contextmanager
    def dispatch_lease(self, request_id: str) -> Iterator[bool]:
        # 파일명에 요청 원문을 쓰지 않는다. 잠금 파일은 남기고 프로세스 종료 시 OS가 잠금을 푼다.
        key = hashlib.sha256(request_id.encode()).hexdigest()
        fd = os.open(f"{self.path}.dispatch-{key}.lock", os.O_CREAT | os.O_RDWR, 0o600)
        try:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                yield False
            else:
                yield True
        finally:
            os.close(fd)

    def exclusive_retry(self) -> Any:
        return self._locked(True, retry=True)

    @contextlib.contextmanager
    def _locked(self, exclusive: bool, *, retry: bool = False) -> Iterator[None]:
        fd = os.open(str(self.path) + ".retry.lock" if retry else self._lock_path, os.O_CREAT | os.O_RDWR, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH)
            yield
        finally:
            os.close(fd)                                                        # 닫으면 잠금이 풀린다

    @contextlib.contextmanager
    def exclusive_resolve(self) -> Iterator[None]:
        """의도 파일 옆의 전용 잠금(`<경로>.resolve.lock`, `flock`)을 해제 전체에 걸쳐 쥔다. 상태를 바꿀 때마다 잠깐 쥐는 `<경로>.lock`과는 다른 파일이라 서로 막지 않는다.
        프로세스가 죽으면 OS가 풀어 같은 명령을 다시 실행할 수 있다."""
        fd = os.open(Path(str(self.path) + ".resolve.lock"), os.O_CREAT | os.O_RDWR, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            yield
        finally:
            os.close(fd)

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

    def record(self, request_id: str, action: str, resource_id: str, *, track_creation: bool = False) -> None:
        with self._locked(True):
            self._load()                                                        # 다른 객체가 쓴 최신 내용 위에서 바꾼다
            super().record(request_id, action, resource_id, track_creation=track_creation)
            self._write()

    def done(self, request_id: str) -> None:
        with self._locked(True):
            self._load()
            super().done(request_id)
            self._write()

    def dispatching(self, request_id: str, at: str = "") -> bool:
        """표시를 디스크에 **저장한 뒤에야** 돌아온다 — 저장하지 못하면(`OSError`) 예외가 나가 클라우드를 부르지 않는다. 최신 파일에서 열린 의도가 아니면 False(저장 없음)."""
        with self._locked(True):
            self._load()
            if not super().dispatching(request_id, at):
                return False
            self._write()
            return True

    def note_provider_request_id(self, request_id: str, provider_request_id: str) -> bool:
        with self._locked(True):
            self._load()
            if not super().note_provider_request_id(request_id, provider_request_id):
                return False
            self._write()
            return True

    def begin_close_unflagged(self, request_id: str) -> bool:
        with self._locked(True):
            self._load()
            if not super().begin_close_unflagged(request_id):
                return False
            self._write()
            return True

    def finish_close(self, request_id: str) -> None:
        with self._locked(True):
            self._load()
            super().finish_close(request_id)
            self._write()

    def begin_resolve(self, request_id: str) -> bool:
        with self._locked(True):
            self._load()
            before = [e.get("phase") for e in self.entries]
            ok = super().begin_resolve(request_id)
            if ok and before != [e.get("phase") for e in self.entries]:
                self._write()
            return ok

    def abort_resolve(self, request_id: str) -> None:
        with self._locked(True):
            self._load()
            super().abort_resolve(request_id)
            self._write()

    def begin_recover(self, request_id: str) -> bool:
        with self._locked(True):
            self._load()
            before = [e.get("phase") for e in self.entries]
            ok = super().begin_recover(request_id)
            if ok and before != [e.get("phase") for e in self.entries]:
                self._write()
            return ok

    def abort_recover(self, request_id: str) -> None:
        with self._locked(True):
            self._load()
            super().abort_recover(request_id)
            self._write()

    def finish_resolve(self, request_id: str) -> None:
        with self._locked(True):
            self._load()
            super().finish_resolve(request_id)
            self._write()

    def entry(self, request_id: str) -> dict[str, str] | None:
        self._refresh()
        return super().entry(request_id)

    def unresolved_dispatch(self, resource_id: str) -> list[str]:
        self._refresh()
        return super().unresolved_dispatch(resource_id)

    def claim(self, request_id: str, action: str, resource_id: str, plan: str | None = None) -> bool:
        """확인과 저장을 **같은 배타 잠금 안에서** 한다 — 두 프로세스·스레드가 같은 승인으로 동시에 와도 하나만 선점한다."""
        with self._locked(True):
            self._load()
            if not IntentLog.claim(self, request_id, action, resource_id, plan):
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


def ensure_snapshot(cloud: Any, volume_id: str, request_id: str, max_attempts: int = 3,
                    extra_tags: Mapping[str, str] | None = None) -> str:
    """같은 request_id로는 스냅샷이 정확히 1개만 생기게 한다(응답 유실 뒤에는 태그로 재조회). `extra_tags`는 멈춘 서버의 백업 증명 태그(D-099)처럼
    그 스냅샷에 더 붙일 태그다."""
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
            tags = {**(extra_tags or {}), "env": "test", "cleanup-request-id": request_id}   # 뒤 두 키는 정책 v02·v03이 허용하는 태그 키(증명 태그는 새 정책이 필요하다 ⬜)
            return cloud.create_snapshot(volume_id, tags)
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
                scope: tuple[str, str] = ("env", "test"), expected_plan_id: str | None = None, max_unobserved: timedelta = timedelta(minutes=15)) -> str | None:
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
    if not _power_target_matches(res, scope, expected_plan_id):
        return "out_of_scope"
    if res.tags.get("keep") == "true": return "kept_by_owner"            # 후보를 만든 뒤 소유자가 보존 표시를 붙였다 — 실행 직전에 다시 본다(#374)
    if (code := protection_hold(res, "stop", cloud)) is not None: return code   # 승인 뒤에 중지 보호가 켜졌다 — 보존한다(D-099 3번). 모르면(None) 시도하고 클라우드가 거부하게 둔다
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


def execute_stop_traced(cloud: Any, instance_id: str, *, expected_plan_id: str | None = None) -> StopCall:
    """멱등한 중지. 응답이 유실돼도 상태를 다시 읽어 확정한다."""
    called = False
    try:
        if _power_state(cloud, instance_id, expected_plan_id) == STATE_STOPPED:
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
    except NotPermitted:
        return StopCall("DENIED", False)     # 서비스가 거부했다(중지 보호 등) — 중지가 일어나지 않았다
    except CloudError:                       # 상태 불일치·대상 없음 등: 성공으로 세지 않고 다시 읽어 확정하도록 보류
        return StopCall("UNKNOWN", called)


def execute_stop(cloud: Any, instance_id: str) -> str:
    """멱등한 중지(`execute_stop_traced`의 결과 코드만)."""
    return execute_stop_traced(cloud, instance_id).outcome


def execute_start(cloud: Any, instance_id: str, *, expected_plan_id: str | None = None) -> PowerOutcome:
    """멱등한 시작(되돌리기). 이미 실행 중이면 부르지 않고 성공, 응답을 잃으면 다시 읽어 확정한다(`execute_stop_traced`와 같은 모양).
    결과를 모르면(반영 전 실패·다시 읽어도 실행 중이 아님) 성공으로 세지 않는다."""
    try:
        if _power_state(cloud, instance_id, expected_plan_id) == STATE_RUNNING:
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


# ---- 로그 그룹 보존 기간 설정(되돌릴 수 없음) ------------------------------------------------------------------------
# 보존 기간을 정하면 AWS가 그보다 오래된 기록을 지운다 — 설정을 되돌려도 지워진 기록은 돌아오지 않는다. 그래서 이 조치는 보존 기간이
# **없고**, 기록을 만드는 **함수가 없고**(함수 삭제 뒤 남은 그룹), 모든 기록이 `RETENTION_SAFE_AGE`보다 새로운 범위 안 로그 그룹에만 쓴다.
# 시험 도구 `l2_leftovers.run_retention`도 이 실행기를 거친다.
# 남는 위험(막지 못하는 경합): ① AWS에는 조건부 쓰기가 없어 재확인과 쓰기 사이에 다른 주체가 보존 기간을 정하면 그 값이 7일로 바뀔 수 있다.
# ② 함수가 없다고 확인한 직후 **같은 이름의 함수가 다시 생기거나**, 로그 쓰기 권한(`logs:PutLogEvents`)이 있는 다른 주체가 과거 시각(최대 14일 전)의
# 기록을 넣으면 그 기록은 7일 정책에 지워질 수 있다. 그래서 「기존 로그를 하나도 지우지 않는다」가 아니라 「생산자가 없고 6일보다 오래된 기록이
# 없을 때만 쓴다」로 말한다.
RETENTION_DAYS = 7
RETENTION_SAFETY_MARGIN = timedelta(days=1)     # 검사와 쓰기 사이에 시간이 흘러도 정책이 적용되는 순간 지워질 기록이 없게 — 정확히 7일 된 기록은 곧 삭제 대상이다
RETENTION_SAFE_AGE = timedelta(days=RETENTION_DAYS) - RETENTION_SAFETY_MARGIN
RETENTION_ACTION = f"set_retention_{RETENTION_DAYS}d"           # 승인은 이 기간에 묶인다 — 다른 기간의 설정에 쓸 수 없다
RETENTION_SUMMARY = (f"기록을 만드는 함수가 없고 {RETENTION_SAFE_AGE.days}일보다 오래된 기록이 없을 때만 실행하는 설정 — 설정 뒤에는 지금 남은 기록도 "
                     f"생긴 지 {RETENTION_DAYS}일이 지나면 지워지고 백업은 없음(되돌릴 수 없음)")   # 실행 조건과 함께 **설정 뒤의 효과**를 말한다(승인자가 「지금 기록은 남는다」고 오해하지 않게)
OLDER_THAN_SAFE_AGE = f"older_than_{RETENTION_SAFE_AGE.days}_days"


class RetentionCode(StrEnum):
    """보존 기간 설정의 판정·결과 코드(감사 기록의 `code`). 시험 도구 `l2_leftovers`와 겹치는 것은 같은 이름을 쓴다."""
    UNAUTHORIZED_APPROVER = "unauthorized_approver"
    RESOURCE_MISMATCH = "resource_mismatch"
    ACTION_MISMATCH = "action_mismatch"
    POLICY_VERSION_CHANGED = "policy_version_changed"
    APPROVAL_EXPIRED = "approval_expired"
    APPROVAL_REUSED = "approval_reused"                         # 같은 요청 ID가 이미 쓰였다(끝났거나 결과 불명) — 삭제 게이트와 같은 코드
    TARGET_MISSING = "target_missing"
    NOT_A_LOG_GROUP = "not_a_log_group"
    OUT_OF_SCOPE = "out_of_scope"
    GUARD_DENIED = "retention_guard_access_denied"              # 재확인에 필요한 읽기가 권한으로 거부됐다
    GUARD_UNKNOWN = "retention_guard_unknown"                   # 재확인에 필요한 읽기가 실패했다(결과 불명)
    ALREADY_SET = "retention_already_set"                       # 다른 값이 이미 있다 — 누군가 정한 값은 바꾸지 않는다(줄이면 그만큼 기록이 지워진다)
    PRODUCER_ACTIVE = "retention_producer_active"               # 이 그룹에 기록을 쓰는 함수가 아직 있다 — 확인 뒤 과거 시각의 기록이 들어올 수 있다
    PRODUCER_UNKNOWN = "retention_producer_unknown"             # 생산자를 확인하지 못했다(함수 그룹 이름 모양이 아님·함수 목록을 못 읽음)
    OLDER_DATA_PROTECTED = "retention_older_data_protected"     # 지워질 수 있는 기록이 있거나 끝까지 확인하지 못했다
    SET = f"retention_{RETENTION_DAYS}d"                        # 설정됨(다시 읽어 확인)
    WRITE_DENIED = "access_denied"                              # 쓰기가 권한으로 거부됐다(쓰이지 않음)
    UNCONFIRMED = "retention_unconfirmed"                       # 썼다는 응답 뒤 다시 읽은 값이 목표와 다르다
    UNKNOWN = "retention_unknown"                               # 쓰기 결과를 모른다(응답 유실 뒤 재확인 실패 등)


def retention_data_risk(oldest: OldestLogEvent, now: datetime) -> str | None:
    """`RETENTION_DAYS`로 정했을 때 지워질 수 있는 기록이 있는지 — 있거나 확인하지 못했으면 그 이유, 없으면 None.
    가장 오래된 기록이 `now − RETENTION_SAFE_AGE`보다 이르면 위험이다(같으면 안전 — 하루 여유가 남는다). 끝까지 확인하지 못했으면
    확인한 범위가 모두 최근이어도 안전하다고 보지 않는다. 오래된 기록을 이미 봤으면 그것을 이유로 든다."""
    if oldest.at is not None and oldest.at < now - RETENTION_SAFE_AGE:
        return OLDER_THAN_SAFE_AGE
    return oldest.incomplete or None


@dataclass(frozen=True)
class _RetentionCheck:
    refusal: Decision | None                  # None = 통과
    at_target: bool = False                   # 이미 목표값 — 쓸 것이 없다
    oldest: OldestLogEvent | None = None      # 통과 판정의 근거(감사 기록용)


def _decision(verdict: Verdict, code: RetentionCode, *detail: str) -> Decision:
    return Decision(verdict, code.value, (code.value, *detail))


def _refuse(verdict: Verdict, code: RetentionCode, *detail: str) -> _RetentionCheck:
    return _RetentionCheck(_decision(verdict, code, *detail))


def _read_refusal(exc: CloudError) -> _RetentionCheck:
    """재확인 읽기의 실패 — 없으면 거부, 권한 거부면 거부, 그 밖(시간 초과·장애·모호함)은 결과를 모르므로 보류. 어느 쪽도 쓰지 않는다."""
    if isinstance(exc, NotFound):
        return _refuse(Verdict.DENY, RetentionCode.TARGET_MISSING)
    if isinstance(exc, AccessDenied):
        return _refuse(Verdict.DENY, RetentionCode.GUARD_DENIED)
    return _refuse(Verdict.HOLD, RetentionCode.GUARD_UNKNOWN, type(exc).__name__)


def _producer_refusal(cloud: Any, group: LogGroup, profile: ProviderProfile) -> _RetentionCheck | None:
    """기록을 만드는 쪽이 없는지 — 함수가 만드는 그룹 이름(`detectors.function_of_log_group`, 잔존물 탐지와 같은 규칙)이고 그 함수가
    **살아 있는 함수 목록에 없을 때만** 통과(None). 목록은 쪽마다 모두 읽어야 하고, 읽지 못하면 「없음」으로 읽지 않는다(보류)."""
    function = function_of_log_group(group.id, profile.leftover_log_prefixes)
    if function is None:
        return _refuse(Verdict.HOLD, RetentionCode.PRODUCER_UNKNOWN, "not_a_function_log_group")
    try:
        live = {f.id for f in cloud.list_inventory(["function"])}
    except CloudError as exc:
        return _refuse(Verdict.HOLD, RetentionCode.PRODUCER_UNKNOWN, type(exc).__name__)
    if function in live:
        return _refuse(Verdict.HOLD, RetentionCode.PRODUCER_ACTIVE, f"function={function}")
    return None


def _check_retention(cloud: Any, *, approval: Approval, resource_id: str, approvers: frozenset[str], now: datetime,
                     policy_version: str, scope: tuple[str, str], scope_prefixes: tuple[str, ...],
                     profile: ProviderProfile, expected_plan_id: str | None) -> _RetentionCheck:
    if approval.approver not in approvers:
        return _refuse(Verdict.DENY, RetentionCode.UNAUTHORIZED_APPROVER)
    if approval.resource_id != resource_id:
        return _refuse(Verdict.DENY, RetentionCode.RESOURCE_MISMATCH)
    if approval.action != RETENTION_ACTION:
        return _refuse(Verdict.DENY, RetentionCode.ACTION_MISMATCH)
    if approval.policy_version != policy_version:
        return _refuse(Verdict.DENY, RetentionCode.POLICY_VERSION_CHANGED)
    if now >= approval.expires_at:
        return _refuse(Verdict.DENY, RetentionCode.APPROVAL_EXPIRED)
    try:
        res = cloud.get(resource_id)
    except CloudError as exc:
        return _read_refusal(exc)
    if not isinstance(res, LogGroup):
        return _refuse(Verdict.DENY, RetentionCode.NOT_A_LOG_GROUP)
    if not in_scope(res, scope, scope_prefixes) or not _matches_plan(res, expected_plan_id):
        return _refuse(Verdict.DENY, RetentionCode.OUT_OF_SCOPE)
    if res.retention_days == RETENTION_DAYS:
        return _RetentionCheck(None, at_target=True)
    if res.retention_days is not None:
        return _refuse(Verdict.HOLD, RetentionCode.ALREADY_SET, f"current_days={res.retention_days}")
    producer = _producer_refusal(cloud, res, profile)                # 기록 나이보다 **먼저** 본다 — 나이를 확인한 뒤에는 새 기록을 넣을 주체가 없어야 한다
    if producer is not None:
        return producer
    try:
        oldest = cloud.oldest_log_event(resource_id)
    except CloudError as exc:
        return _read_refusal(exc)
    risk = retention_data_risk(oldest, now)
    if risk is not None:
        return _refuse(Verdict.HOLD, RetentionCode.OLDER_DATA_PROTECTED, risk)
    return _RetentionCheck(None, oldest=oldest)


def retention_denial(cloud: Any, *, approval: Approval, resource_id: str, approvers: frozenset[str], now: datetime,
                     policy_version: str, scope: tuple[str, str] = ("env", "test"), scope_prefixes: tuple[str, ...] = (),
                     profile: ProviderProfile = AWS, expected_plan_id: str | None = None) -> Decision | None:
    """보존 기간 설정 직전 재확인 — 거부(DENY)·보류(HOLD) 판정, 통과면 None. 쓰지 않는다(미리 보기에도 쓸 수 있다).
    승인(승인자·대상·조치·정책 버전·만료) → 대상(로그 그룹·허용 범위) → 현재 보존 기간이 **없음**(이미 `RETENTION_DAYS`면 통과 —
    쓸 것이 없다) → 기록을 만드는 함수가 **없음** → 가장 오래된 기록이 **알려져 있고** `RETENTION_SAFE_AGE`보다 새로움 순으로 본다.
    읽기에 실패하면 통과시키지 않는다. 범위는 삭제 게이트와 같은 `gate.in_scope`(태그, 또는 로그 그룹만 이름 접두어 `scope_prefixes`)다.
    같은 승인이 이미 쓰였는지(`approval_reused`)는 의도 기록이 있어야 알 수 있어 `execute_set_retention`만 본다."""
    return _check_retention(cloud, approval=approval, resource_id=resource_id, approvers=approvers, now=now, policy_version=policy_version,
                            scope=scope, scope_prefixes=scope_prefixes, profile=profile, expected_plan_id=expected_plan_id).refusal


_RETENTION_DONE = _decision(Verdict.ALLOW, RetentionCode.SET)
_RETENTION_INTENT = Decision(Verdict.ALLOW, RETENTION_ACTION, (RETENTION_ACTION,))


def execute_set_retention(cloud: Any, *, approval: Approval, resource_id: str, approvers: frozenset[str], now: datetime,
                          policy_version: str, intents: IntentLog, audit: Any, scope: tuple[str, str] = ("env", "test"),
                          scope_prefixes: tuple[str, ...] = (), profile: ProviderProfile = AWS, expected_plan_id: str | None = None) -> ExecResult:
    """로그 그룹 보존 기간을 `RETENTION_DAYS`로 정한다 — `RETENTION_SUMMARY`(실행 조건과 설정 뒤의 효과, 되돌릴 수 없음).
    쓰기 **직전에** `retention_denial`과 같은 재확인을 하고, 통과하면 요청 ID를 `intents`에 **선점**한 뒤(삭제 경로와 같은 `claim` —
    `DurableIntentLog`면 디스크에 즉시 저장된다) **한 번** 쓴다(다시 시도하지 않는다). 이미 쓰인 요청 ID(끝남·결과 불명·닫힘)는 `approval_reused`로 거부한다.
    이미 목표값이면 쓰지 않고 성공이다. 쓴 뒤 다시 읽어 목표값일 때만 EXECUTED, 다르면 UNKNOWN(`retention_unconfirmed`), 쓰기·재확인 결과를 모르면
    UNKNOWN(`retention_unknown`) — 결과를 모르는 의도는 남겨 두고 재시작 복구(`resume`)가 상태만 읽어 확정한다.
    `intents`와 `audit`(`AuditLog`, 실제 AWS에서는 즉시 저장되는 `FileAuditLog`)는 필수다: 거부·보류(`denied`·`held`), 쓰기 전 의도(`intent`),
    성공(`retention_set`), 결과 불명(`unknown`)을 남긴다. 의도 선점이나 의도 기록이 저장되지 않으면(예외) 쓰지 않는다."""
    def note(event: str, decision: Decision, **details: Any) -> None:
        audit.append(event, request_id=approval.request_id, resource_id=resource_id, code=decision.code,
                     details={"reasons": list(decision.reasons), **details})

    def reused() -> ExecResult:
        refusal = _decision(Verdict.DENY, RetentionCode.APPROVAL_REUSED)
        note("denied", refusal)
        return ExecResult("DENIED", refusal)

    if any(e["request_id"] == approval.request_id for e in intents.to_list()):   # 삭제 게이트처럼 재사용을 먼저 본다(지금 상태와 상관없이 같은 답)
        return reused()
    check = _check_retention(cloud, approval=approval, resource_id=resource_id, approvers=approvers, now=now, policy_version=policy_version,
                             scope=scope, scope_prefixes=scope_prefixes, profile=profile, expected_plan_id=expected_plan_id)
    if check.refusal is not None:
        denied = check.refusal.verdict is Verdict.DENY
        note("denied" if denied else "held", check.refusal)
        return ExecResult("DENIED" if denied else "HELD", check.refusal)
    if not intents.claim(approval.request_id, RETENTION_ACTION, resource_id):     # 확인과 선점 저장을 한 번에 — 위 조회 뒤 동시에 온 두 실행 중 하나만 통과한다
        return reused()
    if check.at_target:
        note("retention_set", _RETENTION_DONE, retention_days=RETENTION_DAYS, written=False)
        intents.done(approval.request_id)
        return ExecResult("EXECUTED", _RETENTION_DONE)
    oldest_at = check.oldest.at.isoformat() if check.oldest is not None and check.oldest.at is not None else None
    note("intent", _RETENTION_INTENT, oldest_event_at=oldest_at)
    try:
        cloud.set_log_retention(resource_id, RETENTION_DAYS)
    except (AccessDenied, NotFound) as exc:                       # 쓰이지 않았음이 확실하다 — 선점을 풀어 승인은 쓰지 않은 것으로 둔다(삭제 경로 D-071과 같다)
        intents.release(approval.request_id)
        refusal = _decision(Verdict.DENY, RetentionCode.WRITE_DENIED if isinstance(exc, AccessDenied) else RetentionCode.TARGET_MISSING)
        note("denied", refusal)
        return ExecResult("DENIED", refusal)
    except CloudError as exc:                                     # 반영됐는지 모른다 — 다시 쓰지 않고 읽어서 확정한다
        return _confirm_retention(cloud, resource_id, note, intents, approval.request_id, write_error=type(exc).__name__)
    return _confirm_retention(cloud, resource_id, note, intents, approval.request_id, oldest_event_at=oldest_at)


def _confirm_retention(cloud: Any, resource_id: str, note: Callable[..., None], intents: IntentLog, request_id: str,
                       write_error: str = "", oldest_event_at: str | None = None) -> ExecResult:
    """쓴 뒤(또는 결과를 모르는 쓰기 뒤) 다시 읽어 확정한다. 목표값일 때만 성공이고, 감사 기록을 **먼저** 남긴 뒤 의도를 끝낸다.
    성공이 아니면 의도를 남겨 둔다 — 같은 요청 ID는 다시 쓰지 못하고, 재시작 복구가 상태를 읽어 확정한다."""
    try:
        after = cloud.get(resource_id).retention_days
    except CloudError as exc:
        unknown = _decision(Verdict.HOLD, RetentionCode.UNKNOWN, type(exc).__name__)
        note("unknown", unknown, write_error=write_error)
        return ExecResult("UNKNOWN", unknown)
    if after == RETENTION_DAYS:
        note("retention_set", _RETENTION_DONE, retention_days=after, written=True, oldest_event_at=oldest_event_at, write_error=write_error)
        intents.done(request_id)
        return ExecResult("EXECUTED", _RETENTION_DONE)
    code = RetentionCode.UNKNOWN if write_error else RetentionCode.UNCONFIRMED
    unknown = _decision(Verdict.HOLD, code, *((write_error,) if write_error else ()))
    note("unknown", unknown, after=after, write_error=write_error)
    return ExecResult("UNKNOWN", unknown)


def _resume_retention(cloud: Any, resource_id: str) -> str:
    """재시작 뒤 남은 보존 기간 의도를 **상태만 읽어** 확정한다(쓰지 않는다): 목표값이면 실행된 것, 다른 값이거나 그룹이 없으면 그 승인은 끝
    (새 승인 필요), 읽지 못하면 결과 불명(의도를 남겨 다음 시작에서 다시 본다)."""
    try:
        days = cloud.get(resource_id).retention_days
    except NotFound:
        return "NEW_APPROVAL_REQUIRED"
    except CloudError:
        return "UNKNOWN"
    return "RECOVERED_EXECUTED" if days == RETENTION_DAYS else "NEW_APPROVAL_REQUIRED"


def _resume_delete(cloud: Any, resource_id: str) -> str:
    try:
        res = cloud.get(resource_id)
    except NotFound:
        return "RECOVERED_EXECUTED"
    except (CloudTimeout, CloudUnavailable):
        return "UNKNOWN"
    if is_going_away(res):                                         # 삭제 호출은 받았고 아직 사라지는 중 — 실패로 닫지 않고 의도를 남겨 다음 시작에서 부재를 확인한다
        return "UNKNOWN"
    return "NEW_APPROVAL_REQUIRED"


class PowerMark(Enum):
    """감사 기록으로 본 서버 하나의 마지막 중지·시작 기록."""
    STOPPED_BY_US = "stopped_by_us"          # 이 기록을 남긴 쪽이 중지를 실제로 요청했고 멈춘 것을 확인했다
    STOP_NOT_OURS = "stop_not_ours"          # 중지를 확인했지만 요청하지 않았다(이미 멈춰 있었음) 또는 호출 여부를 남기지 않은 옛 기록
    STARTED = "started"                      # 이 기록이 시작을 요청하려 했다(직전 의도 기록부터) — 그 뒤의 멈춤은 우리 것이라고 할 수 없다


STOPPED_EVENT = "stopped"
INTENT_EVENT, START_INTENT_CODE, STOP_INTENT_CODE, BACKUP_SNAPSHOT_CODE, BACKUP_RESTORE_CHECK_CODE, BACKUP_LOCK_CODE = "intent", "start", "stop", "backup_snapshot", "backup_restore_check", "backup_lock"   # 변경 호출 **직전**의 의도 기록: 시작·중지(승인 발급과 실행이 다른 호출로 나뉘는 MCP 경로)·백업(스냅샷·복원 검사 — 웹 경로 `backup_{종류}`와 같은 이름). `power_marks`는 시작 의도만 본다
STOP_AUDIT_EVENTS: dict[PowerOutcome, str] = {"EXECUTED": STOPPED_EVENT, "UNKNOWN": "unknown", "DENIED": "denied"}   # 중지 결과 → 감사 이벤트. 거부(권한·보호)는 서버 상태를 바꾸지 않았으므로 「결과 불명」이 아니다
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
                        scope: tuple[str, str] = ("env", "test"), expected_plan_id: str | None = None) -> StartDenial | None:
    """다시 시작할 수 있는 서버인가 — 승인과 무관한 대상 조건만 본 거부 이유의 첫 코드(없으면 None). 다시 시작할 수 있는 목록도 이 규칙으로 만든다.
    근거가 먼저다: 감사 기록(`marks`)상 **우리가 마지막으로 멈춘** 서버가 아니면 클라우드도 읽지 않는다(남이 멈춘 서버를 켜지 않는다)."""
    if marks.get(resource_id) is not PowerMark.STOPPED_BY_US:
        return "not_stopped_by_us"
    try:
        res = cloud.get(resource_id)
    except CloudError:
        return "target_unavailable"
    if not _power_target_matches(res, scope, expected_plan_id):
        return "out_of_scope"
    if getattr(res, "state", None) != STATE_STOPPED:                  # 누가 이미 켰거나 멈추는 중이다 — 지금 상태가 우리 중지의 결과라고 볼 수 없다
        return "not_stopped"
    return None


def start_denial(cloud: Any, *, resource_id: str, approver: str, approvers: frozenset[str], req_resource_id: str, req_action: str,
                 expires_at: datetime, now: datetime, audit_entries: Iterable[Mapping[str, Any]],
                 scope: tuple[str, str] = ("env", "test"), expected_plan_id: str | None = None) -> StartDenial | None:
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
    return start_target_denial(cloud, resource_id, power_marks(audit_entries), scope=scope, expected_plan_id=expected_plan_id)


def execute_delete(*, cloud: Any, ledger: Ledger, intents: IntentLog, dispatch_now: Callable[[], datetime] | None = None, **gate: Any) -> ExecResult:
    """기존 호출자는 의도 기록의 수명과 같은 저장소를 공유한다."""
    audit = gate.pop("audit", None)
    decision, permit = decide_delete(store=intents.permits, evaluate=evaluate_delete, cloud=cloud, ledger=ledger, **gate)
    return execute_permit(cloud=cloud, ledger=ledger, intents=intents, permit=permit, audit=audit, decision=decision, dispatch_now=dispatch_now, **gate)


def delete_cap() -> int:
    """이 실행의 24시간 삭제 상한. `SG_DELETE_CAP`은 기본값보다 낮출 때만 쓴다 — 그 밖의 값은 ValueError."""
    raw = os.environ.get("SG_DELETE_CAP", "").strip()
    if not raw:
        return DELETE_CAP
    if not (raw.isascii() and raw.isdigit() and 1 <= int(raw) <= DELETE_CAP):
        raise ValueError(f"SG_DELETE_CAP은 1~{DELETE_CAP}의 정수여야 한다")
    return int(raw)


def _held(code: str) -> ExecResult:
    return ExecResult("HELD", Decision(Verdict.HOLD, code, (code,)))


def _denied(code: str) -> ExecResult:
    reason = "approval_claimed" if code == "approval_reused" else code
    return ExecResult("DENIED", Decision(Verdict.DENY, code, (reason,)))


def execute_permit(*, cloud: Any, ledger: Ledger, intents: IntentLog, permit: Permit | None,
                   decision: Decision | None = None, audit: Any = None, requester: str | None = None, dispatch_now: Callable[[], datetime] | None = None, **gate: Any) -> ExecResult:
    """⑥ 저장된 게이트 통과 표 한 장만 실행한다. 다른 종류·묶음 실행은 닫혀 있다."""
    if decision is None:
        decision = evaluate_delete(cloud=cloud, ledger=ledger, **gate)
    approval = gate.get("approval")
    req = approval.request_id if approval else ""
    if audit is not None:
        audit.append("gate_decision", request_id=req, resource_id=gate["resource_id"], code=decision.code,
                     details={"verdict": decision.verdict.value, "reasons": list(decision.reasons)})
    if decision.verdict is not Verdict.ALLOW:
        return ExecResult("HELD" if decision.verdict is Verdict.HOLD else "DENIED", decision)
    if permit is None:
        return _denied("not_issued")
    result = _execute_delete(cloud=cloud, ledger=ledger, intents=intents, permit=permit,
                             alog=audit, requester=requester, dispatch_now=dispatch_now, **gate)
    if audit is not None and result.status != "EXECUTED":
        provider_id = result.audit[0].get("provider_request_id") if result.audit else None
        audit.append(result.status.lower(), request_id=permit.permit_id, resource_id=gate["resource_id"],
                     code=result.decision.code, details={"provider_request_id": provider_id} if provider_id else {})
    return result


def _settle(intents: IntentLog, permit: Permit, audit: Any, state: PermitState) -> None:
    """정산 저장 실패는 호출 결과를 바꾸지 않는다. 남은 확정 표는 resume이 대조한다."""
    try:
        if state is PermitState.ISSUED:
            result = intents.permits.revert(permit.permit_id)
        else:
            result = intents.permits.settle(permit.permit_id, state)
        if result.ok:
            return
    except (OSError, ValueError):
        pass
    if audit is not None:
        audit.append("unknown", request_id=permit.permit_id, resource_id=permit.resource_ids[0], code="permit_settle_failed")


def _retry(intents: IntentLog, permit: Permit, audit: Any, *, claimed: bool) -> None:
    """D-071. 호출 전 실패·확정 거부만 해당한다. 표시 저장에 실패하면 선점을 풀지 않는다."""
    req = permit.permit_id
    with intents.exclusive_retry():
        try:
            if not intents.permits.mark_retry(req).ok:
                return
        except (OSError, ValueError):
            if audit is not None:
                audit.append("unknown", request_id=req, resource_id=permit.resource_ids[0], code="permit_settle_failed")
            return
        if claimed:
            intents.release(req)
        if intents.entry(req) is None:
            _settle(intents, permit, audit, PermitState.ISSUED)


def _execute_delete(*, cloud: Any, ledger: Ledger, intents: IntentLog, permit: Permit,
                    requester: str | None, alog: Any, **gate: Any) -> ExecResult:
    store = intents.permits
    req, rid, now = permit.permit_id, gate["resource_id"], gate["now"]
    approval: Approval | None = gate.get("approval")
    if approval is None:
        return _denied("no_approval")
    if req in ledger.spent:
        return _denied("approval_reused")
    if permit.kind is not PermitKind.GATE_PASS or permit.action != "delete" or gate["action"] != "delete":
        return _denied("action_mismatch")
    if (approval.expires_at != permit.expires_at or approval.issued_at > permit.issued_at
            or permit != delete_permit(approval, requester, permit.issued_at)):
        return _denied("permit_mismatch")
    if approval.policy_version != gate["policy_version"]:
        return _denied("policy_version_changed")
    checked = store.verify(permit, resource_ids=(rid,), action=gate["action"], now=now)
    if not checked.ok:
        if checked.code is PermitCode.EXPIRED:
            store.expire(req, now)
        return _denied("approval_reused" if checked.code is PermitCode.NOT_ISSUED else checked.code.value)
    try:
        cap = delete_cap()
    except ValueError:
        return _held("delete_cap_invalid")
    confirmed = store.confirm(req, now, expected=permit, delete_cap=cap, unrecorded=intents.deletes_without_permit(now))
    if not confirmed.ok:
        if confirmed.code is PermitCode.DELETE_CAP_REACHED:
            return _held(confirmed.code.value)                    # 표는 `발급됨` 그대로다 — 승인이 유효한 동안 다시 할 수 있다
        if confirmed.code is PermitCode.RESOURCE_BUSY:
            return _denied("call_outcome_unknown" if intents.unresolved_dispatch(rid) else "resource_busy")
        return _denied("approval_reused" if confirmed.code is PermitCode.NOT_ISSUED else confirmed.code.value)

    try:
        plan = plan_delete(cloud, rid, gate.get("verifier"))
        claimed = intents.claim(req, "delete", rid, plan.to_json() if plan is not None else None)
    except Exception:
        # 저장 성공 여부가 불명확하면 이미 있는 항목을 지우지 않는다.
        if intents.entry(req) is None:
            _retry(intents, permit, alog, claimed=False)
        raise
    if not claimed:
        if intents.entry(req) is None:
            _retry(intents, permit, alog, claimed=False)
            return _denied("call_outcome_unknown")
        return _denied("approval_reused")

    with intents.dispatch_lease(req) as acquired:
        if not acquired:
            return _denied("resource_busy")
        return _dispatch_delete(cloud, ledger, intents, permit, alog, gate, confirmed.record, plan)


class _DispatchBlocked(NotPermitted):
    """공급자 호출 전에 거절된 경우만 공용 선점을 반납하고 기존 판정 사유를 전달한다."""

    def __init__(self, decision: Decision, *, verified: bool):
        super().__init__(decision.code)
        self.decision = decision
        self.verified = verified


def _dispatch_delete(cloud: Any, ledger: Ledger, intents: IntentLog, permit: Permit, alog: Any,
                     gate: dict[str, Any], confirmed_record: PermitRecord, plan: DeletePlan | None) -> ExecResult:
    req, rid, now = permit.permit_id, gate["resource_id"], gate["now"]
    approval = gate["approval"]
    store = intents.permits
    try:
        clock = gate.pop("dispatch_now", None)
        decision, now = _dispatch_decision(cloud, ledger, gate, plan, clock)
        if decision.verdict is Verdict.ALLOW:
            current = store.get(req)
            if current != confirmed_record:
                return _denied("approval_reused")
            if not intents.dispatching(req, now.isoformat()):
                return _denied("approval_reused")
            # 호출 표시의 잠금과 동기화가 끝나면 대상과 백업을 다시 읽고 마지막에 시각을 확인한다.
            decision, now = _dispatch_decision(cloud, ledger, dict(gate, now=now), plan, clock)
    except BaseException:
        _retry(intents, permit, alog, claimed=True)
        raise
    if decision.verdict is not Verdict.ALLOW:
        _retry(intents, permit, alog, claimed=True)
        return ExecResult("HELD" if decision.verdict is Verdict.HOLD else "DENIED", decision)

    seen: list[Any] = [None]                                           # 선점 뒤 재확인이 통과한 시각(통과 전에는 None)

    def recheck(final: bool = False) -> None:
        # 공용 DB의 선점 대기까지 끝난 시점에 기존 확정 표와 실행 조건을 다시 확인한다.
        if final:
            # 선점 쪽의 마지막 점유·동결 대조(DB 대기)까지 끝난 뒤다. 여기서 허가 파일이나 클라우드를 다시 읽으면
            # 그 대기 동안 동결될 수 있으므로 **시계만** 읽어 승인 만료를 본다 — 이 뒤에는 공급자 호출만 남는다.
            # 확정 표 일치는 바로 앞의 재확인(final=False)이 확인했다. 그 재확인 없이 불리면 보류한다.
            try:
                at = clock() if clock is not None and seen[0] is not None else None
            except Exception:
                at = None
            if at is None:
                raise _DispatchBlocked(Decision(Verdict.HOLD, "collection_failed", ("collection_failed",)), verified=seen[0] is not None)
            if not seen[0] <= at < approval.expires_at:
                raise _DispatchBlocked(Decision(Verdict.DENY, "approval_expired", ("approval_expired",)), verified=True)
            return
        verified = False
        seen[0] = None
        try:
            verified = store.get(req) == confirmed_record
            if not verified:
                latest = Decision(Verdict.DENY, "approval_reused", ("approval_reused",))
            elif clock is None:
                latest = Decision(Verdict.HOLD, "dispatch_clock_missing", ("dispatch_clock_missing",))
            else:
                latest, at = _dispatch_decision(cloud, ledger, dict(gate, now=now), plan, clock)
                seen[0] = at if latest.verdict is Verdict.ALLOW else None
        except Exception:
            # 이 시점은 아직 공급자 호출 전이다. 검사 중 시간 초과를 삭제 응답 유실로 처리하지 않는다.
            latest = Decision(Verdict.HOLD, "collection_failed", ("collection_failed",))
        if latest.verdict is not Verdict.ALLOW:
            raise _DispatchBlocked(latest, verified=verified)

    audit = [{"event": "intent", "request_id": req, "resource_id": rid}]
    try:
        options = {"recheck": recheck} if isinstance(cloud, ClaimingDeletePort) else {}
        cloud.delete(rid, **options)
    except _DispatchBlocked as exc:
        if exc.verified:  # 다른 세대이거나 확정 표를 확인할 수 없으면 의도와 표를 되돌리지 않는다.
            _retry(intents, permit, alog, claimed=True)
        return ExecResult("HELD" if exc.decision.verdict is Verdict.HOLD else "DENIED", exc.decision)
    except (CloudTimeout, CloudUnavailable) as exc:
        _keep_provider_request_id(intents, req, exc)
        gone = False
        if isinstance(exc, CloudTimeout):
            try:
                cloud.get(rid)
            except NotFound:
                gone = True
            except CloudError:
                pass
        if not gone:
            _settle(intents, permit, alog, PermitState.UNKNOWN)
            return ExecResult("UNKNOWN", decision, audit)
    except (AccessDenied, NotPermitted, ResourceInUse) as exc:
        _keep_provider_request_id(intents, req, exc)
        provider_id = getattr(exc, "request_id", None)
        if isinstance(provider_id, str) and provider_id:
            audit[0]["provider_request_id"] = provider_id
        _retry(intents, permit, alog, claimed=True)
        code = "access_denied" if isinstance(exc, AccessDenied) else (
            "not_permitted" if isinstance(exc, NotPermitted) else "resource_in_use")
        return ExecResult("DENIED", Decision(Verdict.DENY, code, (code,)), audit)

    if alog is not None:                                          # 감사 기록을 **먼저** 남기고(즉시 저장되는 기록이면 디스크에) 그다음 의도를 확정한다
        alog.append("executed", request_id=approval.request_id, resource_id=rid, code=decision.code)   # — 사이에서 죽으면 복구가 이 기록을 보고 중복 없이 마무리한다
    code, findings = recheck_after_delete(cloud, plan)           # 삭제는 이미 일어났다 — 재검사는 결과를 바꾸지 않고 남은 것을 기록으로 보인다
    if alog is not None:                                          # 재검사 기록이 **저장된 뒤에만** 의도를 닫는다 — 사이에서 죽거나 저장에 실패하면 의도가 남아 복구(`resume`)가 저장된 계획으로 마무리한다
        alog.append("post_delete_check", request_id=approval.request_id, resource_id=rid, code=code, details={"findings": findings})
    ledger.spent.add(approval.request_id)
    if not is_pending_check(code, findings):                      # 재검사가 끝났을 때만 의도를 닫는다 — 사라지는 중이거나 읽지 못했으면 열어 두고 다음 시작(`resume`)이 다시 확인한다
        intents.done(approval.request_id)
    audit.append({"event": "executed", "request_id": approval.request_id, "resource_id": rid})
    audit.append({"event": "post_delete_check", "request_id": approval.request_id, "resource_id": rid, "code": code, "findings": ",".join(findings)})
    _settle(intents, permit, alog, PermitState.DONE)
    return ExecResult("EXECUTED", decision, audit)


def _keep_provider_request_id(intents: Any, request_id: str, exc: BaseException) -> None:
    """공급자의 오류 응답이 돌려준 요청 ID가 있으면 의도에 남긴다. 남기지 못해도(없음·저장 실패) 결과(「불명」·확정 거부)는 바뀌지 않는다 — 요청 ID가 없으면 실패 해제가 닫히지 않을 뿐이다(실패-폐쇄)."""
    rid = getattr(exc, "request_id", None)
    if isinstance(rid, str) and rid:
        try:
            intents.note_provider_request_id(request_id, rid)
        except Exception:                                           # noqa: BLE001
            pass


def _records_success(entry: Mapping[str, Any]) -> bool:
    """이 감사 기록이 실행 성공을 이미 적었는가. 복구 기록(`resumed`)은 성공 코드일 때만 — 결과 불명(`UNKNOWN`)을 성공으로 읽으면
    다음 재시작의 성공을 적지 않고 의도를 닫아 최종 결과가 감사 기록에서 사라진다(#220 자동 리뷰)."""
    event = entry.get("event")
    return event in ("executed", "retention_set") or (event == "resumed" and entry.get("code") == "RECOVERED_EXECUTED")


def _resume_recheck(cloud: Any, audit: Any, entry: dict[str, str]) -> None:
    """복구가 확정한 삭제의 정리 뒤 재검사를 감사 기록에 남긴다(이미 있으면 다시 쓰지 않는다). 계획이 없는 옛 의도는 `unknown`이다 — 「깨끗함」으로 쓰지 않는다."""
    rid = entry["request_id"]
    if any(x.get("request_id") == rid and x.get("event") == "post_delete_check"
           and not is_pending_check(x.get("code", ""), list((x.get("details") or {}).get("findings", []))) for x in getattr(audit, "entries", [])):
        return                                                     # 끝난 재검사가 이미 있다. 끝나지 않은 것(`unknown`·사라지는 중)은 부재를 확인한 지금 다시 한다
    code, findings = recheck_after_delete(cloud, DeletePlan.from_json(entry.get("plan")))
    _audit_once(audit, "post_delete_check", request_id=rid, resource_id=entry["resource_id"], code=code, details={"findings": findings})    # 같은 결과의 재검사 기록은 복구 둘이 겹쳐도 한 번만


# 「호출 기록 없음」만으로 결과 불명의 삭제를 닫아도 되는 자원 종류의 **허용 목록**(블랙보드 설계 3-6 ③ `released_unverified`). 기록이 없다는 것은 호출이 안 나갔다는 증거가 아니다 —
# 늦게 보이는 것일 수 있어, 같은 대상의 중복 삭제 호출이 무해하게 거절·무시된다고 **실제 공급자 동작으로 확인한 종류만** 넣는다. 확인한 종류가 없으므로 비어 있다
# (이 경로는 꺼져 있다). 채우는 일은 소유자가 작업별 승인(DEC-006) 아래 확인한 뒤의 결정이다 ⬜.
DUPLICATE_DELETE_HARMLESS_KINDS: frozenset[str] = frozenset()

RESOLVE_EVIDENCE_KINDS = ("provider_call_failed", "no_call_record_after_wait")    # 공급자 쪽 호출의 최종 실패 기록 / 기다린 뒤에도 호출 기록이 없음
# 공급자 기록(CloudTrail)의 시각은 공급자 시계, 호출 시각(`dispatched_at`)은 우리 시계다 — 이 한도만큼 이른 기록까지 이 호출의 것일 수 있어 센다(값은 에이전트가 정한 보수적 초안 ⬜, 소유자 확인).
PROVIDER_CLOCK_SKEW = timedelta(minutes=2)


class EvidenceNotVerified(Exception):
    """사람이 낸 증거를 공급자 호출 기록으로 확인하지 못해 닫지 않았다. 의도는 열린 채 그대로이고 감사 기록도 없다 — 이유(`reason`)를 보고 다시 시도한다."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def resolve_unknown_dispatch(intents: IntentLog, request_id: str, *, cloud: Any, audit: Any, resolved_by: str,
                             evidence_kind: str, evidence_ref: str, now: datetime, min_wait: timedelta,
                             duplicate_delete_harmless_kinds: frozenset[str] | None = None) -> bool:
    """결과 불명으로 열려 있는 삭제 호출(`UNKNOWN_CALL_OUTCOME`)을 **사람이 확인한 뒤** 닫는다 — 삭제가 일어나지 않았음을 공급자 쪽 기록으로 확인했을 때만 쓴다.
    - 입력이 비면 닫지 않는다(`ValueError`): 확인자(`resolved_by`), 증거 종류(`RESOLVE_EVIDENCE_KINDS` 중 하나)와 참조(요청 ID·조회 설명 등, 비면 안 됨), **감사 기록(`audit`, 필수 —
      영속 의도에는 즉시 저장되는 `FileAuditLog`만)**.
    - 열린 표시 있는 삭제 의도가 아니거나, 호출 시각이 없거나, 호출 뒤 `min_wait`만큼 기다리지 않았으면 False(`min_wait`은 소유자가 정한다 ⬜ — 기본값이 없다).
    - 대상이 **지금도 그대로** 있음을 `cloud`로 다시 읽어 확인한다 — 사라졌거나 사라지는 중이거나 읽지 못하면 False(이미 일어난 삭제의 기록을 지우지 않는다: 다음 복구가 실행으로 확정한다).
    **현재 상태 조회만으로는 늦게 끝날 호출을 배제하지 못한다** — 그래서 증거(종류·참조)와 기다린 시간을 **감사 기록에 함께 남기고**(`dispatch_resolved`, 기록을 **먼저** 남긴 뒤 닫는다), 증거가 사실인지는
    **증거 종류는 공급자 호출 기록(`cloud.delete_calls`)으로 검증한다**(A-3b): 이 대상의 성공한 삭제 호출이 있으면 어떤 종류로도 닫지 않는다. `provider_call_failed`는 **호출 때 공급자의 오류 응답이 돌려준 요청 ID를 의도에 저장해 두었고**, 이 대상의
    실패한 호출 기록의 요청 ID가 그것과 같을 때만 닫는다(같은 자원의 다른 호출의 실패 기록으로 대신하지 않는다 — 요청 ID를 받지 못한 호출은 이 경로로 닫지 못한다). `no_call_record_after_wait`(= 설계의 `released_unverified`)는 기록이 하나도 없어야 하고, 그에 더해
    **자원 종류가 허용 목록(`duplicate_delete_harmless_kinds`, 없으면 `DUPLICATE_DELETE_HARMLESS_KINDS` — 지금은 비어 있다)에 있어야** 닫는다 — 기록이 없다는 것은 호출이 안 나갔다는 증거가 아니다.
    기록을 읽지 못하거나 조회 수단이 없으면 `EvidenceNotVerified`(닫지 않음). 닫으면 같은 대상의 **새 승인**으로 게이트를 처음부터 다시 통과할 수 있다(옛 승인은 이미 쓰인 것이다).
    남는 한계: 오류 응답의 요청 ID가 CloudTrail `requestID`와 같은 값인지는 실제 AWS에서 확인하지 못했고 ⬜, 기록의 행위자(누가 불렀나)는 대조하지 않는다."""
    from .audit import FileAuditLog                                  # 순환 import를 피한다
    if not resolved_by.strip():
        raise ValueError("resolved_by가 비었다 — 누가 확인했는지 없이는 닫지 않는다")
    if evidence_kind not in RESOLVE_EVIDENCE_KINDS:
        raise ValueError(f"evidence_kind는 {RESOLVE_EVIDENCE_KINDS} 중 하나여야 한다")
    if not evidence_ref.strip():
        raise ValueError("evidence_ref가 비었다 — 무엇을 보고 확인했는지 없이는 닫지 않는다")
    if audit is None:
        raise ValueError("audit이 없다 — 사람 확인으로 닫는 일은 감사 기록 없이 하지 않는다")
    if isinstance(intents, DurableIntentLog) and not isinstance(audit, FileAuditLog):
        raise ValueError("영속 의도는 즉시 저장되는 감사 기록(FileAuditLog)과 함께만 닫는다")
    with intents.exclusive_resolve():                                 # 한 요청의 해제는 한 번에 하나만 — 한쪽이 해제 기록을 저장한 뒤 다른 쪽의 조회 실패가 의도를 되돌리지 못한다(#305 4차 자동 리뷰)
        entry = next((e for e in intents.pending() if e["request_id"] == request_id and e["action"] == "delete" and e.get("dispatching")), None)
        if entry is None:
            return False
        if entry.get("phase") == "resolving" and _resolve_receipt_exists(audit, request_id):
            # 이전 실행이 증거 검증을 마치고 해제 기록(`dispatch_resolved`)까지 저장한 뒤 닫기만 못 했다 — 그 기록이 영수증이다. 공급자·대상을 다시 조회하면(그 사이 대상이 사라졌거나 조회가 실패하면)
            # 의도를 열린 쪽으로 되돌려 기록(「소유자가 해제를 확인했다」)과 의도가 어긋나므로, 다시 확인하지 않고 닫기만 이어 한다(#305 3차 자동 리뷰). 기다린 시간·입력 값도 이미 통과한 것이다.
            intents.finish_resolve(request_id)
            _finish_permit(intents, entry)
            return True
        try:
            dispatched = datetime.fromisoformat(entry["dispatched_at"])
        except (KeyError, ValueError):
            return False                                                  # 호출 시각을 모르면 얼마나 기다렸는지 알 수 없다
        if now - dispatched < min_wait:
            return False
        if not intents.begin_resolve(request_id):                         # 1단계: 해제를 먼저 선점한다 — 다른 복구가 이 의도를 「실행됨」으로 확정하려는 것을 막는다(이미 확정됐으면 False, 아무것도 쓰지 않는다)
            return False
        try:
            res = cloud.get(entry["resource_id"])
        except (NotFound, CloudTimeout, CloudUnavailable):
            intents.abort_resolve(request_id)
            return False                                                  # 사라졌거나 읽지 못했다 — 닫지 않는다(열린 의도로 되돌린다)
        except BaseException:
            intents.abort_resolve(request_id)
            raise
        if is_going_away(res):
            intents.abort_resolve(request_id)
            return False
        try:
            _verify_against_provider_records(cloud, res, dispatched, evidence_kind, entry.get("provider_request_id"),
                                             DUPLICATE_DELETE_HARMLESS_KINDS if duplicate_delete_harmless_kinds is None else duplicate_delete_harmless_kinds)
        except BaseException:
            intents.abort_resolve(request_id)                              # 검증하지 못했다 — 열린 의도로 되돌린다(같은 명령을 다시 쓸 수 있다)
            raise
        _audit_once(audit, "dispatch_resolved", request_id=request_id, resource_id=entry["resource_id"], actor="owner", code="owner_confirmed",
                          details={"resolved_by": resolved_by.strip(), "evidence_kind": evidence_kind, "evidence_ref": evidence_ref.strip(),
                                   "dispatched_at": entry["dispatched_at"], "min_wait": str(min_wait)})   # 2단계: 기록이 이미 있으면(저장 뒤 닫기 전에 멈췄다 다시 온 경우) 다시 쓰지 않고 닫기만 이어 한다
        intents.finish_resolve(request_id)                                # 3단계: 닫는다 — 기록 저장이 실패하면 `resolving`으로 남아 새 승인을 계속 막고 같은 명령을 다시 실행하면 이어진다
        _finish_permit(intents, entry)
        return True


def _resolve_receipt_exists(audit: Any, request_id: str) -> bool:
    """이 요청의 해제 기록(`dispatch_resolved`, 코드 `owner_confirmed`)이 이미 저장돼 있는가. 조회 수단이 없는 단순한 기록 객체는 「없음」으로 본다(처음부터 다시 검증한다 — 안전한 쪽)."""
    has = getattr(audit, "has_event", None)
    return bool(has("dispatch_resolved", request_id=request_id, code="owner_confirmed")) if has is not None else False


def _verify_against_provider_records(cloud: Any, res: Any, dispatched: datetime, evidence_kind: str, provider_request_id: str | None,
                                     harmless_kinds: frozenset[str]) -> None:
    """공급자 호출 기록으로 해제 증거를 확인한다. 확인하지 못하면 `EvidenceNotVerified` — 「기록을 못 읽음」은 「기록 없음」이 아니다(실패-폐쇄)."""
    if evidence_kind == "no_call_record_after_wait" and res.kind not in harmless_kinds:
        raise EvidenceNotVerified("duplicate_call_safety_unconfirmed")      # 기록 없음은 호출이 안 나갔다는 증거가 아니다 — 중복 호출 무해성을 확인한 종류만(지금은 없다)
    lookup = getattr(cloud, "delete_calls", None)
    if lookup is None:
        raise EvidenceNotVerified("provider_records_unavailable")
    try:
        calls = lookup(res.id, res.kind, dispatched - PROVIDER_CLOCK_SKEW)
    except (AccessDenied, CloudUnavailable, NotSupported, CloudTimeout) as exc:
        raise EvidenceNotVerified(f"lookup_failed:{type(exc).__name__}") from exc
    if any(not c.error_code for c in calls):
        raise EvidenceNotVerified("provider_shows_successful_delete")        # 호출이 닿아 성공했다 — 대상이 아직 보여도 사라지는 중일 수 있다
    if evidence_kind == "provider_call_failed":
        if not provider_request_id:
            raise EvidenceNotVerified("no_provider_request_id")              # 호출 때 공급자의 요청 ID를 받지 못했다 — 어떤 실패 기록도 이 호출의 것임을 증명하지 못한다
        if not calls:
            raise EvidenceNotVerified("no_failed_call_record")
        if not any(c.request_id == provider_request_id for c in calls):
            raise EvidenceNotVerified("failed_record_not_linked_to_this_call")   # 같은 자원의 다른 호출의 실패 기록으로 이 호출을 닫지 않는다
    if evidence_kind == "no_call_record_after_wait" and calls:
        raise EvidenceNotVerified("call_records_exist")


def _audit_once(audit: Any, event: str, **kw: Any) -> Any:
    """`append_once`가 있는 감사 기록(`AuditLog`·`FileAuditLog`)은 한 번만 남기고, 없는 단순한 기록 객체는 `append`로 대신한다."""
    once = getattr(audit, "append_once", None)
    return once(event, **kw) if once is not None else audit.append(event, **kw)


def _record_closed_before_dispatch(audit: Any, request_id: str, resource_id: str) -> None:
    """「호출 전 중단」으로 닫는 복구 기록(`resumed` · `NEW_APPROVAL_REQUIRED`)을 **한 번만** 남긴다 — 닫는 도중 멈춘 뒤 이어 받아도 중복하지 않는다."""
    if audit is None:
        return
    _audit_once(audit, "resumed", request_id=request_id, resource_id=resource_id, code="NEW_APPROVAL_REQUIRED")      # 확인과 저장을 파일 잠금 안에서 — 복구 둘이 겹쳐도 한 번만 남는다(#300 자동 리뷰)


def _finish_permit(intents: IntentLog, entry: dict[str, str]) -> None:
    """호출 전 닫기 또는 증거로 확인한 사람 해제. 별도 예약 경로도 이 전이를 쓴다."""
    req = entry["request_id"]
    rec = intents.permits.get(req)
    if rec is None or rec.permit.resource_ids != (entry["resource_id"],) or entry["action"] != "delete":
        return
    if not entry.get("dispatching"):
        intents.permits.abort_before_call(req)
    elif rec.state is PermitState.UNKNOWN:
        intents.permits.resolve(req)
    elif rec.state is PermitState.CONFIRMED:
        intents.permits.settle(req, PermitState.DONE)


def _defer_dispatch(intents: IntentLog, entry: dict[str, str] | None) -> bool:
    """표시 전에는 복구가 먼저 닫을 수 있다. 표시 후에는 실행 중이거나 이미 바뀐 항목을 건너뛴다."""
    if not entry or entry["action"] != "delete" or not entry.get("dispatching"):
        return False
    req = entry["request_id"]
    with intents.dispatch_lease(req) as acquired:
        if not acquired or intents.entry(req) != entry:
            return True
        record = intents.permits.get(req)
        return bool(record and record.retry_marked)


def _reconcile(intents: IntentLog, ledger: Ledger, audit: Any, outcome: dict[str, str], *, marked: bool) -> None:
    """설계 3-5. 저장소 사이에서 중단된 경우에도 의도 선점 없이 허가만 풀지 않는다."""
    store = intents.permits
    for rec in store.records():
        if rec.state not in (PermitState.CONFIRMED, PermitState.UNKNOWN) or rec.retry_marked != marked or store.held_elsewhere(rec):
            continue
        p = rec.permit
        if p.kind is not PermitKind.GATE_PASS:
            continue
        req, rid = p.permit_id, p.resource_ids[0]
        entry = intents.entry(req)
        if not marked and _defer_dispatch(intents, entry):
            continue
        action = reconcile_action(rec.state, retry_marked=marked, intent_phase=entry["phase"] if entry else None,
                                  dispatched=bool(entry and entry.get("dispatching")))
        if (p.request_id != req or p.action != "delete"
                or entry and (entry["action"] != p.action or entry["resource_id"] != rid)):
            action = ReconcileAction.INCONSISTENT
        if action is ReconcileAction.INCONSISTENT:
            if audit is not None:
                _audit_once(audit, "resumed", request_id=req, resource_id=rid, code="permit_inconsistent")
            outcome[req] = "UNKNOWN"
        elif action in (ReconcileAction.REVERT, ReconcileAction.RELEASE_THEN_REVERT):
            if action is ReconcileAction.RELEASE_THEN_REVERT:
                intents.release(req)
            if intents.entry(req) is None:
                store.revert(req)
        elif action in (ReconcileAction.CLAIM_THEN_ABORT, ReconcileAction.CLOSE_THEN_ABORT):
            if action is ReconcileAction.CLAIM_THEN_ABORT and not intents.claim(req, "delete", rid):
                continue  # 늦은 실행기가 먼저 선점했다. 허가는 그대로 둔다.
            if intents.begin_close_unflagged(req):
                _record_closed_before_dispatch(audit, req, rid)
                ledger.spent.add(req)
                intents.finish_close(req)
                outcome[req] = "NEW_APPROVAL_REQUIRED"
        elif action is ReconcileAction.ABORT:
            store.abort_before_call(req)
        elif action is ReconcileAction.MARK_UNKNOWN:
            store.settle(req, PermitState.UNKNOWN)
        elif action is ReconcileAction.SETTLE_DONE:
            store.settle(req, PermitState.DONE)
        elif action is ReconcileAction.RESOLVE_DONE:
            store.resolve(req)


def resume(cloud: Any, ledger: Ledger, intents: IntentLog, audit: Any = None) -> dict[str, str]:
    """재시작 뒤: 의도(선점)만 남은 요청은 실제 상태를 읽어 확정한다. 사라졌으면 실행된 것으로 확정하고, 아직 남아 있으면 삭제 의도는 **호출 표시(`dispatching`)에 따라 갈린다** —
    표시가 **없으면** 호출이 나가지 않았음이 확실해 **선점을 닫는다**(그 승인은 끝 — 같은 승인으로 다시 실행하지 않고 새 승인을 받는다, D-067 ①), 표시가 **있으면** 호출이 나갔을 수 있어
    **닫지 않고** `UNKNOWN_CALL_OUTCOME`으로 열어 둔다(같은 대상의 새 승인도 막힌다, 사람이 `resolve_unknown_dispatch`로 닫는다).
    보존 기간 설정 의도(`RETENTION_ACTION`)는 값을 읽어 목표값이면 실행된 것, 아니면 선점을 닫는다(`_resume_retention`, 다시 쓰지 않는다).
    표시 없는 삭제 의도의 닫기는 **2단계**다: 먼저 「닫는 중」(`closing`)을 저장해 실행 쪽 표시를 막고, 기록을 한 번 남긴 뒤 `closed`로 마무리한다(중간에 멈추면 다음 시작이 이어 받는다).
    `audit`(선택)을 주면 결과마다 `resumed`를 **먼저** 남기고, 기록이 저장된 뒤에만 의도를 확정한다(#161 자동 리뷰) —
    `FileAuditLog`처럼 저장에 실패하면 예외를 올리는 기록을 주면, 저장하지 못한 복구는 의도로 남아 다음 시작에서 다시 확정된다."""
    outcome: dict[str, str] = {}
    with intents.exclusive_retry():
        _reconcile(intents, ledger, audit, outcome, marked=True)
    _resume_intents(cloud, ledger, intents, audit, outcome)
    with intents.exclusive_retry():
        _reconcile(intents, ledger, audit, outcome, marked=False)
    return outcome


def _resume_intents(cloud: Any, ledger: Ledger, intents: IntentLog, audit: Any, outcome: dict[str, str]) -> None:
    for e in (x for x in intents.pending() if x["action"] not in ("content_check", "source_compare")):   # 이 둘은 삭제가 아니다 — 임시 자원과 차단 태그를 정리한 뒤 각자의 복구가 닫는다
        if _defer_dispatch(intents, e):
            continue
        rid = e["request_id"]
        permit = intents.permits.get(rid) if e["action"] == "delete" and not e.get("dispatching") else None
        if permit is not None and intents.permits.held_elsewhere(permit):
            continue                                               # 다른 서버가 처리 중일 수 있다 — 「호출 전 중단」이라고 적지 않는다(K-97)
        if e["phase"] == "closing":                                # 앞선 복구가 「호출 전 중단」으로 닫는 도중 멈췄다 — 실행 쪽 표시는 이미 막혔으니 기록(이미 있으면 다시 쓰지 않음)을 마치고 닫는다
            _record_closed_before_dispatch(audit, rid, e["resource_id"])
            ledger.spent.add(rid)
            intents.finish_close(rid)
            outcome[rid] = "NEW_APPROVAL_REQUIRED"
            continue
        if e["phase"] == "resolving":                              # 사람이 해제하는 도중이다 — 건드리지 않는다(실행으로 확정하지도 닫지도 않는다). 멈췄다면 같은 해제 명령을 다시 실행한다
            ledger.spent.add(rid)
            if audit is not None:
                audit.append("resumed", request_id=rid, resource_id=e["resource_id"], code="UNKNOWN_CALL_OUTCOME")
            outcome[rid] = "UNKNOWN_CALL_OUTCOME"
            continue
        confirm = _resume_retention if e["action"] == RETENTION_ACTION else _resume_delete   # 보존 기간 의도는 「사라졌는가」가 아니라 「값이 목표인가」로 본다
        # 1-b 표와 함께 남은 표시 없는 의도는 삭제가 나간 적이 없다. 옛 의도의 복구 계약은 유지한다.
        if permit is not None:
            result = "NEW_APPROVAL_REQUIRED"
        else:
            result = confirm(cloud, e["resource_id"])
        if e["phase"] == "recovering" and result != "RECOVERED_EXECUTED":
            intents.abort_recover(rid)                             # 앞선 복구가 선점한 채 멈췄는데 이번에는 대상이 사라졌다고 보이지 않는다 — 열린 의도로 되돌려 아래에서 다시 판단한다
        if result == "RECOVERED_EXECUTED" and e["action"] == "delete" and e.get("dispatching"):
            if not intents.begin_recover(rid):                     # 확정 전에 최신 단계가 `intent`일 때만 선점한다 — 복구가 목록을 먼저 읽는 사이 해제가 `resolving`을 선점했다면 실패한다
                fresh = intents.entry(rid)
                ledger.spent.add(rid)
                if fresh is not None and fresh["phase"] == "resolving":
                    if audit is not None:
                        audit.append("resumed", request_id=rid, resource_id=e["resource_id"], code="UNKNOWN_CALL_OUTCOME")
                    outcome[rid] = "UNKNOWN_CALL_OUTCOME"          # 해제 중이다 — 실행으로 확정하지 않는다(해제를 마치면 같은 대상은 사라진 것이 다음 시작에서 다시 보인다)
                else:
                    outcome[rid] = "RECOVERED_EXECUTED" if fresh is not None and fresh["phase"] == "done" else (result if fresh is None else "NEW_APPROVAL_REQUIRED")
                continue                                           # 다른 쪽이 이미 마무리했다 — 다시 쓰지 않는다
        if result == "NEW_APPROVAL_REQUIRED" and e["action"] == "delete":
            if e.get("dispatching"):
                result = "UNKNOWN_CALL_OUTCOME"                    # 호출이 나갔을 수 있는데 대상이 그대로 보인다 — 호출 전 중단으로 닫지 않는다(반영 지연일 수 있다). 사라진 것이 보일 때까지 열어 둔다
            elif intents.begin_close_unflagged(rid):               # 읽고 조회하는 사이 실행 쪽이 표시를 저장했을 수 있다 — 1단계: 최신 항목에서 표시가 없을 때만 「닫는 중」으로 저장(이 순간부터 표시가 막힌다)
                _record_closed_before_dispatch(audit, rid, e["resource_id"])   # 2단계: 기록을 한 번 저장하고(실패하면 `closing`으로 남아 다음 시작이 이어 받는다)
                ledger.spent.add(rid)
                intents.finish_close(rid)                          # 3단계: 닫는다
                outcome[rid] = result
                continue
            else:
                now_e = intents.entry(rid)
                if _defer_dispatch(intents, now_e):
                    continue
                if now_e is not None and now_e["phase"] == "intent" and now_e.get("dispatching"):
                    result = "UNKNOWN_CALL_OUTCOME"                # 방금 표시가 저장됐다 — 열어 둔다
                else:
                    ledger.spent.add(rid)                          # 다른 복구가 먼저 마무리했다 — 다시 쓰지 않는다
                    outcome[rid] = result
                    continue
        already = audit is not None and result == "RECOVERED_EXECUTED" and any(
            x.get("request_id") == rid and _records_success(x) for x in getattr(audit, "entries", []))
        if audit is not None and not already:                     # 실행 기록을 남긴 뒤 의도 확정 전에 죽었으면 같은 사실을 다시 쓰지 않는다
            if result == "RECOVERED_EXECUTED":
                _audit_once(audit, "resumed", request_id=rid, resource_id=e["resource_id"], code=result)   # 복구 둘이 같은 `recovering`을 처리해도 한 번만 — 확인과 저장을 파일 잠금 안에서(#300 7차 자동 리뷰)
            else:
                audit.append("resumed", request_id=rid, resource_id=e["resource_id"], code=result)
        if result == "RECOVERED_EXECUTED":
            if audit is not None and e["action"] == "delete":      # 삭제 뒤 재검사 기록이 빠졌으면(중단·저장 실패) 삭제 전에 저장한 계획으로 지금 마무리한다 — 기록이 저장된 뒤에만 의도를 닫는다
                _resume_recheck(cloud, audit, e)
            ledger.spent.add(rid)
            intents.done(rid)
        elif result == "NEW_APPROVAL_REQUIRED":                    # 보존 기간 설정 의도(삭제 의도의 표시 없음 닫기는 위에서 처리했다)
            ledger.spent.add(rid)
            intents.close(rid)
        elif result == "UNKNOWN_CALL_OUTCOME":
            ledger.spent.add(rid)                                  # 그 승인은 끝이다 — 의도는 열어 두고 같은 대상의 새 승인도 막는다(`resolve_unknown_dispatch`로 사람이 닫는다)
        outcome[rid] = result


def _dispatch_decision(cloud, ledger, gate, plan, clock):
    """선점 대기 후 판정과 선기록한 파괴 대상·복원 근거가 함께 유효해야 한다."""
    now = clock() if clock is not None else gate["now"]
    decision = evaluate_delete(cloud=cloud, ledger=ledger, **dict(gate, now=now))
    if decision.verdict is not Verdict.ALLOW:
        return decision, now
    if plan is None or plan != plan_delete(cloud, gate["resource_id"], gate.get("verifier")):
        return Decision(Verdict.HOLD, "delete_plan_changed", ("delete_plan_changed",)), now
    final = clock() if clock is not None else now
    if final < now or now < gate["now"] or final >= gate["approval"].expires_at:
        return Decision(Verdict.DENY, "approval_expired", ("approval_expired",)), final
    return decision, final


def _power_target_matches(resource: Any, scope: tuple[str, str], expected_plan_id: str | None) -> bool:
    """중지·시작 직전에 읽은 서버가 실행 범위와 선택 계획에 속하는지 확인한다."""
    if getattr(resource, "kind", None) != "instance" or resource.tags.get(scope[0]) != scope[1]:
        return False
    return _matches_plan(resource, expected_plan_id)


def _matches_plan(resource: Any, expected_plan_id: str | None) -> bool:
    """계획을 지정한 웹 조치는 마지막 조회에서도 같은 계획 태그가 있어야 한다."""
    return expected_plan_id is None or (bool(expected_plan_id) and resource.tags.get("provision-id") == expected_plan_id)


def _power_state(cloud: Any, instance_id: str, plan_id: str | None) -> str:
    resource = cloud.get(instance_id)
    if plan_id is not None and not _power_target_matches(resource, ("env", "test"), plan_id):
        raise AccessDenied("out_of_scope")
    return resource.state


def rollback_targets_match(cloud: Any, permit: Permit, plan_id: str, selected: tuple[str, ...]) -> bool:
    """1-c의 실행 직전 읽기 검사. 검토 표 자체에는 삭제 실행 권한이 없다.

    건네받은 `permit`을 그대로 믿는다 — 저장소의 기록·만료·상태는 다시 읽지 않는다. 4단계에서 실행에 연결할 때는 `permit_id`로
    저장소를 다시 읽어 대조하는 검사가 따로 필요하며, 이 함수만으로는 충분하지 않다."""
    if (permit.kind is not PermitKind.ROLLBACK_REVIEW or permit.action != "delete"
            or permit.bound["plan_id"] != plan_id or sorted(selected) != sorted(permit.resource_ids)):
        return False
    try:
        for rid in selected:
            resource = cloud.get(rid)
            if resource.id != rid or not resource.tags or resource.tags.get("provision-id") != plan_id:
                return False
    except CloudError:
        return False
    return True
