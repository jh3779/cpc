"""복구 보조 — 쓰기 전 기록(`resume:started`·`confirm_not_created:requested`)은 있는데 끝 기록이 없는 계획을 찾는다(`audit_incomplete*`).

`provision.py`에서 분리한 부분(동작 불변). 감사 기록(`AuditLog`)만 읽고 시험이 바꿔 끼우는 이름과 얽히지 않는다. `provision.py`가 같은 이름으로 다시 내보낸다. 이 모듈은 `provision`을 import하지 않는다.
"""
from __future__ import annotations

from .audit import AuditLog

RESUME_STARTED = "resume:started"
CONFIRM_REQUESTED = "confirm_not_created:requested"
_AUDIT_PAIRS = ((RESUME_STARTED, "resume:"), (CONFIRM_REQUESTED, "confirm_not_created"))     # (쓰기 전 기록 코드, 끝 기록 코드의 접두어)


def audit_incomplete_detail(audit: AuditLog) -> dict[str, dict[str, int]]:
    """쓰기 전 기록(`resume:started`·`confirm_not_created:requested`)은 있는데 **끝 기록이 없는** 계획 ID와, 그 계획에서 **끝나지 않은 시작 기록의 종류별 개수** — 상태를 바꾼 뒤(또는 바꾸는 중)
    감사 기록 단계에서 죽은 것이다. 사람의 확인(`--acknowledge-audit-gap`)이 종류마다 알맞은 끝 기록을 남기려면 종류와 개수를 알아야 한다(자동 리뷰 #77 2차)."""
    pending: dict[tuple[str, str], int] = {}
    for e in audit.entries:
        if e["event"] != "resumed":
            continue
        for start, done_prefix in _AUDIT_PAIRS:
            key = (start, e["resource_id"])
            if e["code"] == start:
                pending[key] = pending.get(key, 0) + 1
            elif e["code"].startswith(done_prefix) and e["code"] != start and pending.get(key, 0) > 0 and (start != CONFIRM_REQUESTED or e["code"] == "confirm_not_created"):
                pending[key] -= 1
    out: dict[str, dict[str, int]] = {}
    for (start, rid), n in sorted(pending.items()):
        if n > 0:
            out.setdefault(rid, {})[start] = n
    return out


def audit_incomplete(audit: AuditLog) -> list[str]:
    """쓰기 전 기록(`resume:started`·`confirm_not_created:requested`)은 있는데 **끝 기록이 없는** 계획 ID — 상태를 바꾼 뒤(또는 바꾸는 중) 감사 기록 단계에서 죽은 것이다.
    시작할 때 부르면 "누가·언제 확정했는지 체인에 없는" 확정을 찾아 사람이 다시 확인할 수 있다. **이전 실행의 불일치를 보려면 `audit.FileAuditLog`(append마다 디스크에 저장)를 쓴다** — 메모리 `AuditLog`는 프로세스가 죽으면 시작 기록도 사라져 이 함수가 아무것도 찾지 못한다(자동 리뷰 #53 15차)."""
    return sorted(audit_incomplete_detail(audit))
