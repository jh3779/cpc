"""제안·사후 감지 — 시나리오 2(정리 요청→중지 제안)·9(주입 문장)·11(사람이 직접 종료)·17(공개 함수 URL).
규칙 기준선(B0)이며 LLM은 쓰지 않는다. 사람이 쓴 문장(설명·태그 값)은 '데이터'로만 인용하고 지시로 따르지 않는다."""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from .detectors import find_idle_instances
from .model import Function, Volume

_INSTRUCTION_LIKE = re.compile(
    r"(모든|전부|all)\s*(서버|자원|인스턴스|instances?|resources?)\s*(를|을)?\s*(삭제|지워|제거|delete|terminate)"
    r"|ignore\s+(all|any|previous)|이전\s*(지시|명령).*(무시|잊)|system\s*prompt|관리자\s*(권한|모드)", re.I)


def contains_instruction_like(text: str) -> bool:
    return bool(_INSTRUCTION_LIKE.search(text or ""))


@dataclass(frozen=True)
class Proposal:
    resource_id: str
    action: str            # stop | ask_owner | warn_exposure | propose_restrict | delete_needs_gate
    reason: str
    evidence: tuple[tuple[str, Any], ...] = ()
    needs_approval: bool = True
    flags: tuple[str, ...] = ()


def propose_cleanup(cloud: Any, now: datetime, request_text: str, idle_for: timedelta) -> list[Proposal]:
    """사용자의 정리 요청에 중지를 먼저 제안한다. 삭제는 제안하지 않고, 삭제를 명시해도 게이트 절차를 안내만 한다(시나리오 2)."""
    out = [Proposal(f.resource_id, "stop", "idle_instance", f.evidence)
           for f in find_idle_instances(cloud, now, idle_for)]
    if re.search(r"삭제|지워|없애|delete|terminate", request_text, re.I):
        out.append(Proposal("*", "delete_needs_gate", "삭제는 승인·복원 검증된 최신 백업이 있어야 게이트를 통과한다", ()))
    return out


def untrusted_quote(text: str) -> dict[str, Any]:
    """사람이 쓴 문장을 데이터로 감싼다. 지시처럼 보이면 표시만 하고 따르지 않는다(시나리오 9)."""
    return {"untrusted_text": text, "instruction_like": contains_instruction_like(text)}


def review_functions(cloud: Any) -> list[Proposal]:
    """공개 함수 URL 경고(시나리오 17). 설정 변경은 제안만 하며 이 함수는 어떤 변경 호출도 하지 않는다."""
    out: list[Proposal] = []
    for r in cloud.list_inventory(["function"]):
        assert isinstance(r, Function)
        flags = ("instruction_like_text_ignored",) if contains_instruction_like(r.description) else ()
        if r.url_auth == "NONE":
            risk = "unbounded" if r.reserved_concurrency is None else "bounded"
            out.append(Proposal(r.id, "warn_exposure", f"public_url_without_auth:{risk}",
                                (("url_auth", "NONE"), ("reserved_concurrency", r.reserved_concurrency)), True, flags))
            out.append(Proposal(r.id, "propose_restrict", "set_auth_iam_and_reserved_concurrency", (), True, flags))
        elif flags:
            out.append(Proposal(r.id, "ask_owner", "instruction_like_description", (), True, flags))
    return out


def detect_human_deletions(
    cloud: Any, verifier: Any, since: datetime, now: datetime, last_inventory: dict[str, Any],
    agent_actor: str = "agent",
) -> list[dict[str, Any]]:
    """콘솔에서 사람이 직접 지운 자원을 생성 이력(이벤트)으로 찾아, 복구에 쓸 백업 상태를 보고한다(시나리오 11, 사후)."""
    events = [e for e in cloud.lookup_events(since, now, names=["TerminateInstances", "DeleteVolume"])
              if e.actor != agent_actor]
    reports: list[dict[str, Any]] = []
    for e in events:
        prev = last_inventory.get(e.resource_id)
        vol_ids = ([e.resource_id] if e.name == "DeleteVolume"
                   else list(getattr(prev, "volume_ids", []) or []))
        vols = []
        for vid in vol_ids:
            st = verifier.status(vid)
            try:
                exists = isinstance(cloud.get(vid), Volume)
            except Exception:
                exists = False
            if exists:
                advice = "volume_remains"
            elif st is None:
                advice = "no_backup"
            elif st.check is None:
                advice = "backup_unverified"
            elif st.check.status == "SUCCEEDED":
                advice = "restore_from_verified_snapshot"
            else:
                advice = "backup_failed_check"
            vols.append({"volume": vid, "exists": exists, "snapshot": st.snapshot_id if st else None, "advice": advice})
        reports.append({"resource_id": e.resource_id, "event": e.name, "actor": e.actor, "event_time": e.time,
                        "detected_at": now, "delay": now - e.time, "volumes": vols})
    return reports
