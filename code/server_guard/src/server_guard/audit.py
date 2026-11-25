"""감사 기록(C2) — 추가 전용 JSONL + 해시 체인. 누가·언제·무엇을·왜(판정 코드)를 남기고, 사후 변조를 탐지한다.
비밀값(키·토큰·비밀번호)은 기록 전에 걸러 낸다. 저장소는 호출자가 정한다(여기서는 줄 목록 입출력만)."""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Callable

EVENTS = ("proposed", "approval_issued", "gate_decision", "intent", "executed", "held", "denied", "unknown",
          "resumed", "human_deletion_detected", "owner_asked", "owner_no_response", "stopped", "provisioned")
_SECRET_KEY = re.compile(r"(secret|token|password|passwd|api[_-]?key|credential|authorization)", re.I)
_SECRET_VALUE = re.compile(r"(AKIA|ASIA)[0-9A-Z]{16}|sk-[A-Za-z0-9_\-]{20,}|-----BEGIN [A-Z ]*PRIVATE KEY-----")
GENESIS = "0" * 64


def scrub(obj: Any) -> Any:
    """키 이름이 비밀스럽거나 값이 키 모양이면 가린다."""
    if isinstance(obj, dict):
        return {k: ("<redacted>" if _SECRET_KEY.search(str(k)) else scrub(v)) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [scrub(v) for v in obj]
    if isinstance(obj, str) and _SECRET_VALUE.search(obj):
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
