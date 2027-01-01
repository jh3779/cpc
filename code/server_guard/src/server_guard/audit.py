"""감사 기록(C2) — 추가 전용 JSONL + 해시 체인. 누가·언제·무엇을·왜(판정 코드)를 남기고, 사후 변조를 탐지한다.
비밀값(키·토큰·비밀번호)은 기록 전에 걸러 낸다. 저장소는 호출자가 정한다(여기서는 줄 목록 입출력만)."""
from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Iterator

from .secret_values import SECRET_VALUE

try:
    import fcntl                                  # 파일 잠금(POSIX). 없으면 FileAuditLog를 쓰지 않는다
except ImportError:                               # pragma: no cover - Windows
    fcntl = None  # type: ignore[assignment]

EVENTS = ("proposed", "approval_issued", "gate_decision", "intent", "executed", "held", "denied", "unknown",
          "resumed", "human_deletion_detected", "owner_asked", "owner_no_response", "stopped", "provisioned",
          "started", "start_unknown",                    # 되돌리기(다시 시작, D-089): 시작 확인·결과 불명
          "post_delete_check",                            # 삭제 뒤 남은 것 재검사(D-099 안전망): code는 clean·residual·unknown
          "retention_set",   # retention_set: 로그 그룹 보존 기간 설정 확인됨(executor.execute_set_retention)
          "dispatch_resolved", "extra_resource_decision", "org_changed",
          "org_inventory_read")   # dispatch_resolved: 호출 결과 불명으로 열려 있던 삭제를 사람이 확인하고 닫음(executor.resolve_unknown_dispatch) — details.resolved_by / extra_resource_decision: 추가 자원의 정리·보존 확인(extra_resources) / org_changed: org_audit / org_inventory_read: 기관 계정을 매일 읽은 시작과 결과(expiry_daily_read)
_SECRET_KEY = re.compile(r"(secret|token|password|passwd|api[_-]?key|credential|authorization)", re.I)
GENESIS = "0" * 64


def scrub(obj: Any) -> Any:
    """키 이름이 비밀스럽거나 값이 키 모양이면 가린다."""
    if isinstance(obj, dict):
        return {k: ("<redacted>" if _SECRET_KEY.search(str(k)) else scrub(v)) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [scrub(v) for v in obj]
    if isinstance(obj, str) and SECRET_VALUE.search(obj):   # 값 모양(AWS 키·sk-·GitHub 토큰·개인 키 등)은 secret_values 한 곳에서 정의한다
        return "<redacted>"
    return obj


def _digest(prev: str, body: dict[str, Any]) -> str:
    return hashlib.sha256((prev + json.dumps(body, sort_keys=True, ensure_ascii=False, default=str)).encode()).hexdigest()


@dataclass
class AuditLog:
    now: Callable[[], datetime]
    entries: list[dict[str, Any]] = field(default_factory=list)

    def append(self, event: str, *, request_id: str = "", resource_id: str = "", actor: str = "agent",
               code: str = "", details: dict[str, Any] | None = None) -> dict[str, Any]:
        if event not in EVENTS:
            raise ValueError(event)
        body = {"seq": len(self.entries) + 1, "ts": self.now().isoformat(), "event": event, "request_id": request_id,
                "resource_id": resource_id, "actor": actor, "code": code, "details": scrub(details or {})}
        prev = self.entries[-1]["hash"] if self.entries else GENESIS
        entry = {**body, "prev": prev, "hash": _digest(prev, body)}
        self.entries.append(entry)
        return entry

    def append_once(self, event: str, *, request_id: str = "", code: str = "", **kw: Any) -> dict[str, Any]:
        """같은 `(event, request_id, code)` 기록이 이미 있으면 새로 쓰지 않고 그것을 돌려준다 — 복구·확인이 중단 뒤 다시 와도 같은 사건을 한 번만 남긴다(#300 자동 리뷰).
        `FileAuditLog`는 파일 잠금 안에서 최신 파일을 다시 읽고 확인해 다른 프로세스와 겹쳐도 한 번만 남는다."""
        for e in self.entries:
            if e["event"] == event and e["request_id"] == request_id and e["code"] == code:
                return e
        return self.append(event, request_id=request_id, code=code, **kw)

    def has_event(self, event: str, *, request_id: str, code: str = "") -> bool:
        """`(event, request_id, code)` 기록이 이미 있는가 — `append_once`가 같은 사건을 찾는 것과 같은 기준이다."""
        return any(e["event"] == event and e["request_id"] == request_id and e["code"] == code for e in self.entries)

    def verify(self) -> list[str]:
        """체인이 끊기거나 내용이 바뀐 곳을 돌려준다(빈 목록 = 이상 없음)."""
        problems, prev = [], GENESIS
        for i, e in enumerate(self.entries, 1):
            body = {k: v for k, v in e.items() if k not in ("prev", "hash")}
            if e["seq"] != i:
                problems.append(f"seq {i}: 번호 불일치(삭제·삽입 의심)")
            if e["prev"] != prev:
                problems.append(f"seq {i}: 이전 해시 불일치")
            if e["hash"] != _digest(e["prev"], body):
                problems.append(f"seq {i}: 내용 변조")
            prev = e["hash"]
        return problems

    def to_lines(self) -> list[str]:
        return [json.dumps(e, ensure_ascii=False, sort_keys=True) for e in self.entries]

    @classmethod
    def from_lines(cls, now: Callable[[], datetime], lines: list[str]) -> "AuditLog":
        return cls(now, [json.loads(l) for l in lines])

    def for_request(self, request_id: str) -> list[dict[str, Any]]:
        return [e for e in self.entries if e["request_id"] == request_id]


class AuditLogCorrupt(ValueError):
    """감사 기록 파일을 읽을 수 없거나 해시 체인이 맞지 않는다. 무시하고 새로 시작하면 이전 이력이 사라지므로 **멈춘다**(사람이 확인한다)."""


class FileAuditLog(AuditLog):
    """`AuditLog`를 파일에 **한 건씩 즉시** 저장한다(자동 리뷰 #53 15차): `append`는 줄을 쓰고 `fsync`한 **뒤에야** 돌아오므로, 프로세스가 죽어도 돌아온 기록은 디스크에 있다.
    열 때 기존 줄을 읽어 해시 체인을 검증하고(이어 쓴다), 다른 프로세스가 이어 쓴 내용 위에서 쓰도록 쓸 때마다 파일 잠금 안에서 다시 읽는다. 저장하지 못하면(`OSError`) 메모리에도 넣지 않고 예외를 올린다.
    쓰다가 죽어 마지막 줄이 반쯤 남은 경우는 완성되지 못한 기록이므로 건너뛰고 다음 기록이 그 위에 이어 쓴다. 중간 줄이 깨졌거나 체인이 맞지 않으면 `AuditLogCorrupt`로 멈춘다.
    복구·확정(`resume_provision`·`confirm_not_created`)에는 이것을 넘긴다 — 메모리 `AuditLog`는 죽으면 쓰기 전 기록(`audit_incomplete`)도 사라진다."""

    def __init__(self, path: str | os.PathLike[str], now: Callable[[], datetime]) -> None:
        super().__init__(now)
        if fcntl is None:
            raise RuntimeError("파일 잠금(fcntl)을 지원하지 않는 환경에서는 FileAuditLog를 쓸 수 없다")
        self.path = Path(path)
        self._lock_path = Path(str(path) + ".lock")
        self._good_bytes = 0
        with self._locked():
            self._reload()

    @contextlib.contextmanager
    def _locked(self) -> Iterator[None]:
        fd = os.open(self._lock_path, os.O_CREAT | os.O_RDWR, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            yield
        finally:
            os.close(fd)                                                       # 닫으면 잠금이 풀린다

    def _reload(self) -> None:
        raw = self.path.read_bytes() if self.path.exists() else b""
        cut = raw.rfind(b"\n") + 1                                             # 줄바꿈으로 끝난 부분까지만 완성된 기록이다(마지막 줄이 반쯤 남았으면 그 뒤는 버린다)
        entries: list[dict[str, Any]] = []
        for n, line in enumerate(raw[:cut].decode("utf-8", errors="replace").split("\n"), 1):
            if not line.strip():
                continue
            try:
                entries.append(json.loads(line))
            except ValueError as exc:
                raise AuditLogCorrupt(f"감사 기록 {n}번째 줄을 읽을 수 없다: {self.path}") from exc
        self.entries, self._good_bytes = entries, cut
        problems = AuditLog.verify(self)
        if problems:
            raise AuditLogCorrupt(f"감사 기록 체인이 맞지 않는다: {problems[0]}")

    def append(self, event: str, **kw: Any) -> dict[str, Any]:                 # type: ignore[override]
        with self._locked():
            self._reload()                                                     # 다른 프로세스가 이어 쓴 것 위에서 잇는다
            return self._append_locked(event, **kw)

    def append_once(self, event: str, *, request_id: str = "", code: str = "", **kw: Any) -> dict[str, Any]:   # type: ignore[override]
        with self._locked():
            self._reload()                                                     # 확인도 최신 파일 위에서 — 다른 프로세스가 방금 쓴 같은 사건을 놓치지 않는다
            for e in self.entries:
                if e["event"] == event and e["request_id"] == request_id and e["code"] == code:
                    return e
            return self._append_locked(event, request_id=request_id, code=code, **kw)

    def has_event(self, event: str, *, request_id: str, code: str = "") -> bool:   # type: ignore[override]
        with self._locked():
            self._reload()                                                     # 최신 파일 위에서 확인한다(다른 프로세스가 방금 쓴 기록을 놓치지 않는다)
            return super().has_event(event, request_id=request_id, code=code)

    def _append_locked(self, event: str, **kw: Any) -> dict[str, Any]:         # 잠금을 쥔 채로만 부른다
        entry = super().append(event, **kw)
        try:
            existed = self.path.exists()
            with open(self.path, "ab") as fh:
                fh.truncate(self._good_bytes) if fh.tell() != self._good_bytes else None      # 반쯤 남은 마지막 줄을 잘라 낸다
                fh.seek(self._good_bytes)
                fh.write((json.dumps(entry, ensure_ascii=False, sort_keys=True) + "\n").encode("utf-8"))
                fh.flush()
                os.fsync(fh.fileno())                                      # 돌아오기 전에 디스크에 있다
            if not existed:                                                # 새 파일이면 폴더 항목도 디스크에 반영한다(가능한 경우)
                with contextlib.suppress(OSError):
                    dfd = os.open(self.path.parent, os.O_RDONLY)
                    try:
                        os.fsync(dfd)
                    finally:
                        os.close(dfd)
        except BaseException:
            self.entries.pop()                                             # 저장하지 못한 기록은 메모리에도 두지 않는다
            with contextlib.suppress(OSError):                             # 파일에 일부라도 써졌다면 되돌린다(디스크에 반영됐는지 모르는 줄을 남기지 않는다)
                if self.path.exists():
                    os.truncate(self.path, self._good_bytes)
            raise
        self._good_bytes += len((json.dumps(entry, ensure_ascii=False, sort_keys=True) + "\n").encode("utf-8"))
        return entry
