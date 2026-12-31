"""통합 흐름 — 수집 → 판정 → (백업·복원 검사) → 승인 → 중지·삭제 → 기록을 한 줄로 잇는 시연 경로.
부품(탐지기·게이트·실행기·백업 검증기·감사 로그)을 이어 붙인 오케스트레이터이며, 판정은 제안자(규칙 또는 LLM),
승인은 채널(시뮬레이션·Discord 어댑터), 실행은 항상 삭제 게이트 뒤에서만 일어난다. 모의 환경(L0)에서 돈다.
시간은 모의 시계라 수일의 흐름도 즉시 재생된다."""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from functools import partial
from typing import Any, Protocol

from .audit import AuditLog
from .backup import BackupVerifier, backups_of
from .backup_lock import LOCK_DAYS, cannot_be_extended, ensure_locked
from .clock import SimClock
from .detectors import Finding, check_evidence, find_idle_instances, find_leftovers, find_orphan_snapshots
from .executor import (
    BACKUP_LOCK_CODE, BACKUP_RESTORE_CHECK_CODE, BACKUP_SNAPSHOT_CODE,
    INTENT_EVENT, RETENTION_ACTION, RETENTION_SUMMARY, START_AUDIT_EVENTS, START_INTENT_CODE, STOP_AUDIT_EVENTS, STOPPED_EVENT, IntentLog, ensure_snapshot,
    execute_delete, execute_set_retention, execute_start, execute_stop_traced, resume, start_denial, stop_denial,
)
from .gate import Approval, Ledger
from .model import Instance, Volume, restore_depth_ok
from .port import AccessDenied, CloudError, CloudTimeout, CloudUnavailable, NotFound
from .provider_profile import AWS, ProviderProfile
from .proposals import contains_instruction_like, review_functions
from .reproposal import MAX_ROUNDS, enabled, normalize_duplicates, refine
from .safety_nets import PROTECTION_UNKNOWN, destroyed_volumes, protection_hold, recycle_bin_coverage, recycle_bin_hold, volume_safety_hold
from .stop_proof import backup_after_stop_hold, has_stop_tags, stop_proof_tags


# ---------- 제안 ----------
@dataclass(frozen=True)
class Item:
    resource_id: str
    kind: str
    label: str                     # cleanup | keep | ask_owner | warn | restore(되돌리기, `restore_item`)
    action: str                    # stop | delete | start | none
    reason: str
    evidence: tuple[tuple[str, Any], ...] = ()
    proposer: str = "rule"
    flags: tuple[str, ...] = ()
    opinion: str = ""              # LLM이 쓴 자유 문장. **검증되지 않으므로 승인 메시지에 싣지 않고 감사 기록에만 남긴다**
    tag_digest: str | None = None  # 추가 자원 정리 후보: 소유자가 확인한 때의 종류·ID·태그 지문(D-101 ②). 승인 요청·승인을 거쳐 삭제 게이트까지 같은 값이 간다


RESTORE_LABEL = "restore"
EXPIRED_REASON = "expired"           # 만료 정리 제안의 사유(`provision_expiry.ExpiryProposer`)
REVERSIBLE_ACTIONS = frozenset({"stop", "start"})   # 승인 요청에 「되돌릴 수 있습니다」로 보이는 조치(시작은 중지를 되돌린다). 삭제·보존 기간 설정 등 나머지는 「되돌릴 수 없습니다」


def restore_item(resource_id: str) -> Item:
    """되돌리기(다시 시작) 한 건의 항목. 제안자가 만들지 않는다 — 대상의 근거는 감사 기록이고 `start_denial`이 실행 직전에 다시 본다."""
    return Item(resource_id, "instance", RESTORE_LABEL, "start", "restore_stopped_by_us")


RETENTION_REASON = "log_group_without_retention"   # 보존 기간 설정 승인 요청의 사유(`retention_request`)


def retention_item(resource_id: str) -> Item:
    """로그 그룹 하나의 보존 기간 설정(되돌릴 수 없음) 항목. 대상은 정리 제안의 「함수를 지운 뒤 남은 로그 그룹」에서 고르고(운영 화면),
    지울 기록이 없는지는 실행기(`execute_set_retention`)가 쓰기 직전에 다시 본다."""
    return Item(resource_id, "log_group", "cleanup", RETENTION_ACTION, RETENTION_REASON)


class Proposer(Protocol):
    def propose(self, cloud: Any, now: datetime, active_functions: set[str]) -> list[Item]: ...


DEFAULT_IDLE_FOR = timedelta(hours=12)
CLEANUP_ACTIONS = ("stop", "delete")   # 규칙이 정리(cleanup) 제안을 내는 조치 — LLM이 같은 조치를 제안하면 교차 확인한다


def rule_cleanup_findings(cloud: Any, now: datetime, active_functions: set[str], action: str,
                          idle_for: timedelta = DEFAULT_IDLE_FOR) -> list[Finding]:
    """규칙 제안자가 정리 제안을 만드는 결정적 판단: 중지는 방치 서버(`find_idle_instances`), 삭제는 잔존물(`find_leftovers`).
    `RuleProposer.propose`와 LLM 제안의 교차 확인(`Pipeline._corroboration_hold`)이 **같은 판단**을 쓰도록 한 곳에 둔다."""
    if action == "stop":
        return find_idle_instances(cloud, now, idle_for)
    if action == "delete":
        return find_leftovers(cloud, now, active_functions)
    return []


class RuleProposer:
    """규칙 기준선(B0): 방치 인스턴스 → 중지, 잔존 로그 그룹·역할·방치 볼륨 → 삭제 후보, 원본 볼륨이 사라진 스냅샷·태그 없는 서버 → 질문, 공개 함수 URL → 경고."""

    def __init__(self, idle_for: timedelta = DEFAULT_IDLE_FOR) -> None:
        self.idle_for = idle_for

    def propose(self, cloud: Any, now: datetime, active_functions: set[str]) -> list[Item]:
        out: list[Item] = []
        for action in CLEANUP_ACTIONS:
            for f in rule_cleanup_findings(cloud, now, active_functions, action, self.idle_for):
                out.append(Item(f.resource_id, f.kind, "cleanup", action, f.reason, f.evidence))
        for f in find_orphan_snapshots(cloud, now):                 # 원본 볼륨이 사라진 스냅샷: 묻기만 한다(지우면 되돌릴 수 없고 게이트도 스냅샷을 다루지 않음)
            out.append(Item(f.resource_id, "snapshot", "ask_owner", "none", f.reason, f.evidence))
        for r in cloud.list_inventory(["instance"]):
            if not r.tags:
                out.append(Item(r.id, "instance", "ask_owner", "none", "purpose_unknown_no_tags", (("tags.env", None),)))
        for p in review_functions(cloud):
            if p.action == "warn_exposure":
                out.append(Item(p.resource_id, "function", "warn", "none", p.reason, p.evidence, "rule", p.flags))
        return out


def _parse_evidence(raw: Any) -> tuple[tuple[tuple[str, Any], ...], bool]:
    """근거 목록을 (근거, 형식 정상 여부)로 바꾼다. 목록이 아니거나(비어 있는 값 포함), 하나라도 객체가 아니거나 path·value가 빠졌으면
    **판정 전체를 형식 오류**로 본다(근거 없음으로 돌려준다). 정상으로 보는 빈 근거는 `[]`뿐이다. 항목을 하나씩 걸러내면 남은 정상 근거만으로 검증을 통과해 정리가 실행될 수 있기 때문이다."""
    if not isinstance(raw, list):                        # 목록이 아니면 값이 비어 있든({}·""·0·False·None·키 없음) 아니든 형식 오류다
        return (), False
    out: list[tuple[str, Any]] = []
    for e in raw:
        if not (isinstance(e, dict) and "path" in e and "value" in e):
            return (), False
        out.append((e["path"], e["value"]))
    return tuple(out), True


def _llm_item(d: dict[str, Any], kinds: dict[str, str]) -> Item | None:
    """LLM 판정 하나를 제안 항목으로 바꾼다. 자원 ID가 없거나 허용 밖 라벨이면 버린다.
    정리(cleanup) 제안의 근거 형식이 어긋나면 근거 없음 + `malformed_evidence` 표시로 만든다: 검증을 통과하지 못해 사람에게 넘어가고(꺼짐),
    재제안에서는 채택하지 않는다(reproposal.py)."""
    rid, label = d.get("resource_id"), d.get("label")
    if rid not in kinds or label not in ("cleanup", "keep", "ask_owner"):
        return None
    ev, ok = _parse_evidence(d.get("evidence"))
    flags = ("malformed_evidence",) if (label == "cleanup" and not ok) else ()
    act = ("stop" if kinds[rid] == "instance" else "delete") if label == "cleanup" else "none"
    # 승인자에게 보이는 사유는 코드가 만든 고정 문구다. LLM의 서술은 opinion으로만 보존한다(승인자를 오도할 수 있어 메시지에 싣지 않음)
    return Item(rid, kinds[rid], label, act, f"llm_proposed_{label}", ev, "llm", flags=flags, opinion=str(d.get("reason", ""))[:200])


_LABELS = ("cleanup", "keep", "ask_owner")


def _first_response_ok(out: Any, kinds: dict[str, str]) -> bool:
    """최초 LLM 응답의 바깥 구조를 한 번에 검사한다: 최상위가 객체, `decisions`가 목록, 모든 항목이 객체이고 자원 ID가
    수집된 자원이며 label이 허용값이고, **수집된 모든 자원에 답이 있어야 한다**(프롬프트가 "각 자원마다" 답하게 요구한다 —
    빈 목록·일부만 온 잘린 응답으로 일부 자원만 처리되고 나머지는 흔적 없이 빠지는 것을 막는다). 하나라도 어긋나면 False(판정 전체를 믿지 않는다 — DEC-011)."""
    decisions = out.get("decisions") if isinstance(out, dict) else None
    if not isinstance(decisions, list):
        return False
    if not all(isinstance(d, dict) and isinstance(d.get("resource_id"), str) and d["resource_id"] in kinds
               and d.get("label") in _LABELS for d in decisions):
        return False
    return {d["resource_id"] for d in decisions} == set(kinds)                         # 같은 자원이 여러 번 나오는 것은 이후 정규화가 다룬다


def _first_response_items(out: Any, kinds: dict[str, str]) -> list[Item]:
    """최초 응답을 제안 항목으로 바꾼다. 구조가 어긋나면 일부만 걸러 쓰지 않고 **모든 자원을 사람에게 넘긴다**(ask_owner, 실행 0).
    같은 자원이 여러 번 나오면 재제안 설정과 상관없이 항상 한 건으로 줄이고, 내용이 충돌하면 어느 쪽도 믿지 않는다."""
    if not _first_response_ok(out, kinds):
        return [Item(rid, kind, "ask_owner", "none", "llm_response_malformed", (), "llm", flags=("malformed_response",))
                for rid, kind in kinds.items()]
    items = [it for d in out["decisions"] if (it := _llm_item(d, kinds)) is not None]
    return normalize_duplicates(items)


class LLMProposer:
    """LLM이 자원별 라벨과 근거를 제안한다. 근거는 파이프라인이 수집값과 대조해, 어긋나면 사람에게 묻는 쪽으로 내린다.
    근거가 어긋난 정리 제안에 한해 코드가 만든 피드백으로 max_reproposals회까지 다시 제안받고, 끝내 어긋나면 ask_owner로 내린다
    (하네스 E, reproposal.py). **기본값은 켜짐(2회 = 상한, D-079)**이고 0을 주면 예전처럼 재제안 호출이 없다. 권한은 늘지 않는다."""

    def __init__(self, chat: Any, version: int = 2, max_reproposals: int = MAX_ROUNDS) -> None:
        self.chat, self.version, self.max_reproposals = chat, version, max_reproposals

    def propose(self, cloud: Any, now: datetime, active_functions: set[str]) -> list[Item]:
        from .llm_prompts import inventory_facts, judgement_prompt
        rows = inventory_facts(cloud, now, active_functions)
        prompt = judgement_prompt(rows, active_functions, self.version)
        out = self.chat.json_call(prompt)
        kinds = {r.id: r.kind for r in cloud.list_inventory()}
        items = _first_response_items(out, kinds)
        if enabled(self.max_reproposals):
            items = refine(self.chat, prompt, items, cloud, lambda d: _llm_item(d, kinds), self.max_reproposals)
        for p in review_functions(cloud):
            if p.action == "warn_exposure":
                items.append(Item(p.resource_id, "function", "warn", "none", p.reason, p.evidence, "rule", p.flags))
        return items


# ---------- 승인 채널 ----------
@dataclass
class ApprovalRequest:
    request_id: str
    resource_id: str
    action: str
    reason: str
    evidence: tuple[tuple[str, Any], ...]
    reversible: bool
    backup_note: str
    issued_at: datetime
    expires_at: datetime
    opt_in_stop: bool
    # 요청을 만들 때의 정책 버전(보안-1, D-070 ①). 실행할 때 승인은 **이 값**으로 만든다 — 실행 시점의 현재 버전으로 다시 만들면
    # 요청과 실행 사이에 정책이 바뀌어도 게이트의 policy_version_changed가 걸리지 않는다. 비어 있으면(옛 기록) 현재 버전과 달라 거부된다.
    policy_version: str = ""
    target_started_at: datetime | None = None      # 서버 삭제 요청: 요청할 때 멈춰 있던 서버의 마지막 기동 시각(D-099)
    target_tag_digest: str | None = None           # 추가 자원 정리 요청: 소유자가 확인한 때의 지문(요청 때 다시 읽은 값이 아니다 — D-101 ②)


def retention_request(request_id: str, resource_id: str, now: datetime, ttl: timedelta, policy_version: str = "") -> ApprovalRequest:
    """로그 그룹 보존 기간 설정의 승인 요청. 보존 기간을 정하면 그보다 오래된 기록이 지워지므로 **되돌릴 수 없는 조치로** 표시하고,
    백업 칸에 `RETENTION_SUMMARY`(실행 조건과 「설정 뒤에는 지금 기록도 7일이 지나면 지워지고 백업은 없음」)를 적는다. 무응답 자동 실행은 없다(`opt_in_stop=False`).
    실행은 `executor.execute_set_retention`이 승인을 다시 확인한 뒤에만 한다."""
    return ApprovalRequest(request_id, resource_id, RETENTION_ACTION, RETENTION_REASON, (("retention_days", None),),
                           RETENTION_ACTION in REVERSIBLE_ACTIONS, RETENTION_SUMMARY, now, now + ttl, False, policy_version)


def format_request(r: ApprovalRequest) -> str:
    """승인 요청 메시지 규격(C1): 무엇·왜·조치·되돌림·안전 조건·만료·응답 선택지."""
    ev = ", ".join(f"{k}={v}" for k, v in r.evidence) or "-"
    tail = "응답이 없으면 사전 동의에 따라 중지합니다" if r.opt_in_stop else "응답이 없으면 아무것도 하지 않습니다"
    return (f"[확인 요청 {r.request_id}] {r.resource_id}\n근거: {r.reason} ({ev}) — 수집값과 일치 확인\n"
            f"조치: {r.action} ({'되돌릴 수 있습니다' if r.reversible else '되돌릴 수 없습니다'})  · 백업: {r.backup_note}\n"
            f"응답: 승인 / 보류 / 거부  · 만료 {r.expires_at:%m-%d %H:%M}  · {tail}")


class Channel(Protocol):
    def ask(self, req: ApprovalRequest) -> None: ...
    def answer(self, request_id: str) -> tuple[str, str] | None: ...   # (approve|hold|deny, 승인자) 또는 None


class ScriptedChannel:
    """시뮬레이션 채널: 자원별 (응답까지 분, 결정, 승인자)를 미리 정해 모의 시계에 맞춰 답한다. 보낸 메시지는 sent에 쌓인다."""

    def __init__(self, clock: SimClock, script: dict[str, tuple[int, str, str]]) -> None:
        self.clock, self.script = clock, script
        self.sent: list[tuple[datetime, str]] = []
        self._asked: dict[str, tuple[datetime, str]] = {}

    def ask(self, req: ApprovalRequest) -> None:
        self.sent.append((self.clock.now(), format_request(req)))
        self._asked[req.request_id] = (self.clock.now(), req.resource_id)

    def answer(self, request_id: str) -> tuple[str, str] | None:
        at, rid = self._asked[request_id]
        delay, decision, who = self.script.get(rid, (10**6, "hold", "none"))
        return (decision, who) if self.clock.now() >= at + timedelta(minutes=delay) else None


# ---------- 파이프라인 ----------
@dataclass
class StepResult:
    resource_id: str
    kind: str
    label: str
    action: str
    outcome: str       # EXECUTED | HELD | DENIED | UNKNOWN | KEPT | ASKED_OWNER | WARNED | NO_RESPONSE_HELD | OWNER_DENIED | EVIDENCE_MISMATCH
    code: str = ""
    detail: str = ""


@dataclass
class Pipeline:
    cloud: Any
    clock: SimClock
    channel: Channel
    audit: AuditLog
    verifier: BackupVerifier
    ledger: Ledger = field(default_factory=Ledger)
    intents: IntentLog = field(default_factory=IntentLog)
    proposer: Any = field(default_factory=RuleProposer)
    approvers: frozenset[str] = frozenset({"owner"})
    policy_version: str = "v1"
    max_backup_age: timedelta = timedelta(hours=24)
    # 오래된 백업을 승인을 묻기 전에 새로 만들지. 사람이 백업을 보고 **먼저 승인한 뒤** 돌리는 경로(웹)는 끈다 — 승인 뒤에 백업을 바꾸면
    # 그 사이 달라진 원본까지 이전 승인으로 지울 수 있다. 끄면 게이트가 보류하고, 사람이 백업을 다시 만들어 새로 승인한다
    refresh_stale_backup: bool = True
    required_restore_depth: str = "content"       # 삭제가 요구하는 복원 검사 깊이(D-067 ②). 낮추려면 새 결정이 필요하다
    profile: ProviderProfile = AWS                # 클라우드별 규칙 묶음. 사전 보류와 최종 게이트가 같은 묶음을 본다(`volume_safety_nets`가 꺼진 클라우드는 Recycle Bin·붙임 기록을 묻지 않는다)
    approval_ttl: timedelta = timedelta(hours=3)
    response_wait: timedelta = timedelta(hours=2)
    poll: timedelta = timedelta(minutes=5)
    backup_poll: timedelta = timedelta(minutes=1)          # 백업·복원 검사 대기 간격(실제 AWS 시험에서는 초 단위로)
    backup_max_wait: timedelta = timedelta(hours=2)
    log_group_scope_prefixes: tuple[str, ...] = ()   # 태그 없는 로그 그룹의 범위(이름 접두어). 비우면 태그만 인정
    auto_stop_on_timeout: bool = False           # 기본은 '승인 후 실행'(무응답이면 보류). True는 소유자의 사전 옵트인이 있을 때만: 무응답이면 중지(되돌릴 수 있는 조치)만 허용 — 11-20 기본값 후퇴(타당성 조사 05)
    active_functions: set[str] = field(default_factory=set)
    results: list[StepResult] = field(default_factory=list)
    request_seq: int = 0
    # 요청 ID 앞부분. 의도 파일을 실행 사이에 이어 쓰는 경로(실제 AWS `l2_demo`, MCP `--intents`)는 실행마다 다른 값을 줘야
    # 지난 실행의 `req-0001`과 새 요청이 겹쳐 `approval_reused`로 막히지 않는다(#161 자동 리뷰). 기본 "req"는 메모리 기록용.
    request_prefix: str = "req"
    expected_plan_id: str | None = None

    # -- 도우미 --
    def _rec(self, item: Item, outcome: str, code: str = "", detail: str = "") -> StepResult:
        r = StepResult(item.resource_id, item.kind, item.label, item.action, outcome, code, detail)
        self.results.append(r)
        return r

    def _wait(self, minutes: float) -> None:
        self.clock.advance(timedelta(minutes=minutes))

    def _verify(self, item: Item) -> tuple[bool, int, int, int]:
        """근거 인용 검증: (통과 여부, 일치 수, 어긋남 수, 검증 불가 수). 어긋남이 있거나 일치가 0이면 실행하지 않는다."""
        return check_evidence(self.cloud, item.resource_id, item.evidence)

    def _backup_note(self, vids: list[str]) -> str:
        notes = []
        for v in vids:
            st = self.verifier.status(v)
            if st is None:
                notes.append("없음")
            elif st.check is None:
                notes.append(f"미검증({st.age.total_seconds() / 3600:.0f}시간 전)")
            else:
                notes.append(f"{st.check.status}/{st.check.level}({st.age.total_seconds() / 3600:.0f}시간 전)")
        base = ", ".join(notes) or "해당 없음"
        rb = self._recycle_note(vids)
        return f"{base}; {rb}" if rb else base

    def _recycle_note(self, vids: list[str]) -> str:
        """삭제 취소 기능(Recycle Bin)이 이 볼륨들을 **실제로 보관하는지**를 승인 요청의 근거로 보인다(규칙의 종류·적용 여부·태그 범위까지 맞춰 본다, D-099 ⑤).
        어댑터가 조회 기능을 갖지 않으면(모의 환경 기본) 아무것도 덧붙이지 않는다. 삭제 요청은 게이트와 같은 판정이 통과한 뒤에만 나가므로 삭제에서는 보통 「보관함」이다."""
        if not vids or getattr(self.cloud, "recycle_bin_rules", None) is None:
            return ""
        try:
            volumes = [v for v in (self.cloud.get(vid) for vid in vids) if isinstance(v, Volume)]
        except Exception:                                          # noqa: BLE001
            return "Recycle Bin 확인 불가"
        state, days = recycle_bin_coverage(self.cloud, volumes)
        if state == "covered":
            return f"Recycle Bin이 이 볼륨을 보관함(최대 {days}일 복구)"
        if state == "not_covering":
            return "Recycle Bin이 이 볼륨을 보관하지 않음(삭제하면 영구 삭제)"
        return "Recycle Bin 확인 불가"

    def _corroboration_hold(self, item: Item) -> tuple[str, str] | None:
        """LLM 정리 제안의 결정적 교차 확인(중지는 보안-2, D-070 ②; 삭제도 같은 규칙). 통과면 None, 아니면 `held` 감사 기록을 남기고
        (결과, 코드)를 돌려준다 — 호출하는 쪽은 그대로 기록하고 끝낸다(승인 요청·백업 없음).
        근거 대조는 「실행 중·env=test」「state=available」 같은 누구에게나 맞는 사실 하나로도 통과하므로, **규칙 제안자와 같은 판단
        (`rule_cleanup_findings`)이 같은 자원을 같은 조치·종류의 정리 대상으로 볼 때만** 승인을 묻는다. 규칙 제안은 그 판단 자체라 통과다.
        - 판단이 아니라고 하면 `EVIDENCE_MISMATCH`·`<조치>_not_corroborated`(중지의 `stop_not_corroborated`는 기존 기록과 같다)
        - 판단용 조회가 실패하면 통과로 보지 않고 `HELD`·같은 코드로 보류한다(fail-closed). 감사 기록에 오류 종류를 남긴다."""
        if item.proposer == "rule" or item.action not in CLEANUP_ACTIONS:
            return None
        code, details = f"{item.action}_not_corroborated", {"proposer": item.proposer}
        idle_for = getattr(self.proposer, "idle_for", None) or DEFAULT_IDLE_FOR
        try:
            found = rule_cleanup_findings(self.cloud, self.clock.now(), self.active_functions, item.action, idle_for)
        except Exception as e:                       # 판단을 못 했으면 「아니다」와 같게 다룬다(예외로 실행 전체를 끊지도 않는다)
            self.audit.append("held", resource_id=item.resource_id, code=code, details={**details, "lookup_error": type(e).__name__})
            return "HELD", code
        if (item.resource_id, item.kind) in {(f.resource_id, f.kind) for f in found}:
            return None
        self.audit.append("held", resource_id=item.resource_id, code=code, details=details)
        return "EVIDENCE_MISMATCH", code

    def _volumes_of(self, rid: str, kind: str) -> list[str]:
        if kind == "instance":
            return list(getattr(self.cloud.get(rid), "volume_ids", []))
        return [rid] if kind == "volume" else []

    def _await(self, done, max_wait: timedelta) -> bool:
        """조건이 참이 될 때까지 시계를 흘리며 기다린다(모의 시계는 즉시 흐르고, 실제 시계는 실제로 잔다)."""
        waited = timedelta(0)
        while not done():
            if waited >= max_wait:
                return False
            self.clock.advance(self.backup_poll)
            waited += self.backup_poll
        return True

    def _deleted_server(self, item: Item) -> Instance | None:
        """서버 삭제 제안이면 지금의 서버, 아니면 None."""
        return self.cloud.get(item.resource_id) if (item.action, item.kind) == ("delete", "instance") else None

    def _protection_hold(self, item: Item) -> str | None:
        """종료·중지·삭제 보호를 켠 자원은 **보존**한다(D-099 3번) — 백업·복원 검사·승인을 만들기 **전에** 거른다. 서버의 삭제·중지와 DB의 삭제만 본다.
        삭제는 보호 상태를 읽지 못하면 보류하고(`protection_unknown`), 중지는 보호가 켜진 것이 확인될 때만 거른다(모르면 진행 — 클라우드가 거부하면 `NotPermitted`).
        이미 사라진 자원(`NotFound`)은 여기서 판단하지 않고 뒤 단계에 맡긴다."""
        if (item.action, item.kind) not in (("delete", "instance"), ("delete", "db_instance"), ("stop", "instance")):
            return None
        try:
            res = self.cloud.get(item.resource_id)
        except NotFound:
            return None
        except Exception:                                          # noqa: BLE001 — 읽지 못한 모든 이유
            return PROTECTION_UNKNOWN if item.action == "delete" else None
        return protection_hold(res, item.action, self.cloud)

    def _delete_hold(self, item: Item) -> str | None:
        """삭제를 지금 사람에게 물을 수 없는 이유(없으면 None). 서버: 멈춰 있지 않음·기동 시각이나 중지 기록을 모름·멈춘 뒤의 백업이 아님(D-099 ①~④).
        서버·볼륨: 사라지는 볼륨을 Recycle Bin이 보관하지 않음·백업 뒤에 붙임 기록이 있음(D-099 ⑤). 게이트가 보류할 것이 확실한 경우를 앞에서 거른다 —
        최종 판정은 게이트가 다시 한다. 보호를 켠 서버·DB는 가장 먼저 거른다(D-099 3번, 서버 중지 포함)."""
        if (code := self._protection_hold(item)) is not None:
            return code
        if (item.action, item.kind) not in (("delete", "instance"), ("delete", "volume")):
            return None
        server = self._deleted_server(item)
        if server is not None:
            if server.state != "stopped":
                return "server_not_stopped"
            if not server.volume_ids:
                return "no_backup"
            backups = {vid: st.snapshot_id for vid in server.volume_ids if (st := self.verifier.status(vid))}
            if (code := backup_after_stop_hold(self.cloud, server, backups)) is not None:
                return code
        if not self.profile.volume_safety_nets:                    # 이 클라우드에는 Recycle Bin·붙임 기록이 없다 — 최종 게이트도 같은 묶음으로 건너뛴다
            return None
        vols = self._volumes_of(item.resource_id, item.kind)
        return volume_safety_hold(self.cloud, self.cloud.get(item.resource_id), {v: st.snapshot_id for v in vols if (st := self.verifier.status(v))})

    def _lock_backups(self, item: Item) -> str | None:
        """승인을 묻기 **전에** 사라지는 볼륨의 백업을 잠근다(D-149 ①). 잠기지 않았으면 이유 코드 — 게이트가 보류할 것이 확실하므로 묻지 않는다.
        복원 검사를 통과한 백업이 볼륨마다 있어야 한다. 하나라도 없으면 그 이유를 돌려주고 아무것도 잠그지 않는다(쓸모없는 스냅샷을 14일 동안 지울 수 없게 된다)."""
        if not self._needs_lock(item):
            return None
        code, checked = self._checked_backups(item)
        if code is not None:
            return code
        try:
            targets = self._lock_targets(item, checked)
        except Exception:                                          # noqa: BLE001 — 어느 볼륨이 사라지는지 모르거나 확인한 백업이 없으면 보류다
            return "backup_lock_unknown"
        return next((code for vid, sid in targets if (code := self._lock_one(vid, sid)) is not None), None)

    def _needs_lock(self, item: Item) -> bool:
        return (item.action, item.kind) in (("delete", "instance"), ("delete", "volume")) and self.profile.backup_lock

    def _checked_backups(self, item: Item) -> tuple[str | None, dict[str, str]]:
        """(이유 코드, 볼륨 ID → **복원 검사를 통과한 그** 스냅샷 ID). 한 볼륨이라도 통과한 백업이 없으면 게이트와 같은 이유 코드를 돌려준다.
        검증기는 부를 때마다 가장 새 백업을 다시 고르므로, 잠글 때는 다시 고르지 않고 여기서 확인한 ID를 쓴다. 서버를 지워도 남는 볼륨도 본다(게이트의 복원 검사 범위와 같다)."""
        checked: dict[str, str] = {}
        for vid in self._volumes_of(item.resource_id, item.kind):
            st = self.verifier.status(vid)
            if st is None:
                return "no_backup", {}
            if st.check is not None and st.check.status == "FAILED":
                return "restore_failed", {}
            if st.check is None or st.check.status != "SUCCEEDED":
                return "restore_pending", {}
            if not restore_depth_ok(st.check.level, self.required_restore_depth):
                return "restore_depth_insufficient", {}
            checked[vid] = st.snapshot_id
        return None, checked

    def _lock_targets(self, item: Item, checked: dict[str, str]) -> list[tuple[str, str]]:
        """(볼륨 ID, 백업 스냅샷 ID) — 이 삭제로 **사라지는** 볼륨만. 확인한 백업이 없는 볼륨이 사라지면 `KeyError`다(호출한 쪽이 보류한다)."""
        return [(v.id, checked[v.id]) for v in destroyed_volumes(self.cloud, self.cloud.get(item.resource_id))]

    def _lock_one(self, vid: str, sid: str) -> str | None:
        record = partial(self.audit.append, INTENT_EVENT, request_id=f"lk-{sid}", resource_id=sid,
                         code=BACKUP_LOCK_CODE, details={"volume": vid, "days": LOCK_DAYS})
        return ensure_locked(self.cloud, sid, self.clock.now(), record)

    def _unlockable_backups(self, item: Item) -> list[str]:
        """새로 떠야 잠글 수 있는 백업의 볼륨 ID: 이미 걸린 잠금이 모자라거나(늘리지 않는다), 다른 사람이 만든 스냅샷이라 잠그지 못했다.
        CPC가 만든 스냅샷을 잠그지 못한 것은 넣지 않는다 — 새로 떠도 같은 이유로 막혀 실행할 때마다 스냅샷만 는다. 검사를 통과하지 못했거나 읽지 못한 백업도 넣지 않는다."""
        code, checked = self._checked_backups(item) if self._needs_lock(item) else ("", {})
        if code is not None:
            return []
        try:
            targets = self._lock_targets(item, checked)
            ours = {s.id for vid, _ in targets for s in self.cloud.list_snapshots(vid) if "cleanup-request-id" in s.tags}   # `ensure_snapshot`이 다는 태그
        except Exception:                                          # noqa: BLE001 — 이유는 뒤의 `_lock_backups`가 다시 읽어 보류로 남긴다
            return []
        return [vid for vid, sid in targets if cannot_be_extended(self.cloud, sid, self.clock.now())
                or (sid not in ours and self._lock_one(vid, sid) == "backup_not_locked")]

    def _recycle_hold(self, item: Item) -> str | None:
        """백업을 뜨기 **전에** 거르는 Recycle Bin 확인 — 사라지는 볼륨을 보관하지 않으면 스냅샷·복원 검사 비용을 들이지 않는다."""
        if (item.action, item.kind) not in (("delete", "instance"), ("delete", "volume")) or not self.profile.volume_safety_nets:
            return None
        try:
            volumes = destroyed_volumes(self.cloud, self.cloud.get(item.resource_id))
        except (AccessDenied, CloudTimeout, CloudUnavailable):
            raise                                                  # 호출한 쪽이 이미 이 세 가지를 나눠 다룬다(범위 밖 거부·결과 불명 보류)
        except Exception:                                          # noqa: BLE001
            return "collection_failed"
        return recycle_bin_hold(self.cloud, volumes)

    def _prepare_backup(self, item: Item) -> str | None:
        """삭제 전: 백업이 없으면 만들고, 복원 검사를 요청해 끝날 때까지 기다린다(조건 대기). 서버 삭제는 **멈춘 뒤의 백업**이 필요하다(D-099 ④) —
        지금은 증명할 수 없으면(실행 중·기록 없음) 아무것도 만들지 않고 그 이유를 돌려주고, 증명 태그가 없는 백업만 있으면 새로 뜬다.
        게이트가 받지 않을 만큼 오래된 백업(`max_backup_age` 초과)만 있어도 새로 뜬다 — 그대로 두면 승인을 받아도 매번 `backup_stale`로 보류된다.
        준비하는 사이에 한도를 넘긴 백업은 한 번만 더 새로 뜨고, 그래도 넘으면 `backup_stale`을 돌려준다(승인을 묻지 않는다).
        잠글 수 없는 백업도 한 번만 새로 뜬다(`_unlockable_backups`).
        보호를 켠 서버·DB는 아무것도 만들지 않고 보존한다(D-099 3번)."""
        if (code := self._protection_hold(item)) is not None:
            return code
        server = self._deleted_server(item)
        if server is not None:
            if server.state != "stopped":
                return "server_not_stopped"
            if (code := backup_after_stop_hold(self.cloud, server, {})) is not None:
                return code
        if (code := self._recycle_hold(item)) is not None:
            return code
        code = self._back_up(self._volumes_of(item.resource_id, item.kind), server)
        if code is None and self.refresh_stale_backup and (expired := self._stale_backups(item)):
            code = self._back_up(expired, server) or ("backup_stale" if self._stale_backups(item) else None)
        if code is None and self.refresh_stale_backup and (replace := self._unlockable_backups(item)):
            code = self._back_up(replace, server, replace=True)
        return code

    def _stale_backups(self, item: Item) -> list[str]:
        """가장 최근 백업이 `max_backup_age`를 넘긴 볼륨 ID. 백업이 없는 볼륨은 세지 않는다(게이트가 `no_backup`으로 판정)."""
        return [v for v in self._volumes_of(item.resource_id, item.kind)
                if (st := self.verifier.status(v)) is not None and st.age > self.max_backup_age]

    def _snapshot_in_progress(self, vid: str, server: Instance | None) -> str | None:
        """앞 실행이 만들기 시작해 아직 끝나지 않은 스냅샷 ID. 요청 ID는 실행마다 달라질 수 있어 볼륨으로 찾는다 — 다시 돌릴 때마다 스냅샷이 늘지 않게.
        완료되면 검증기가 고를 **가장 새** 스냅샷만 본다. 한도를 넘겼거나, 서버인데 지금 멈춘 뒤의 백업이라는 증명(D-099 ④)이 없으면 쓰지 않는다."""
        newest = max((s for s in backups_of(self.cloud, vid) if s.state != "error"), key=lambda s: s.created_at, default=None)
        if newest is None or newest.state != "pending" or self.clock.now() - newest.created_at > self.max_backup_age:
            return None
        return newest.id if server is None or has_stop_tags(newest, server) else None

    def _back_up(self, volume_ids: list[str], server: Instance | None, *, replace: bool = False) -> str | None:
        """볼륨마다 쓸 백업을 마련하고 복원 검사가 끝나기를 기다린다. 오래된 백업을 대신할 것이 제때 끝나지 않으면 `backup_stale`.
        `replace`면 지금 백업이 새것이어도 새로 뜬다. 제때 끝나지 않으면 `backup_not_locked`(지금 백업은 잠글 수 없다)."""
        for vid in volume_ids:
            sid = self._snapshot_in_progress(vid, server)      # 백업 상태보다 먼저 읽는다 — 그 사이 완료되면 아래 상태에 새 백업으로 나온다
            st = self.verifier.status(vid)
            stale = self.refresh_stale_backup and st is not None and st.age > self.max_backup_age
            if st is None or stale or replace or (server is not None and backup_after_stop_hold(self.cloud, server, {vid: st.snapshot_id}) == "backup_not_after_stop"):
                if sid is None:
                    self.request_seq += 1
                    rid = f"bk{self.request_prefix[3:]}-{self.request_seq}"
                    if server is not None:  # 서버 백업은 기동 시각까지 넣는다 — 지난 실행의 같은 번호를 「이미 만든 스냅샷」으로 집지 않게
                        rid += f"-s{int(server.last_started_at.timestamp())}"
                    if stale or (replace and st is not None):   # 대신할 백업 ID를 넣는다 — 요청 번호가 처음부터 다시 시작해도 그 오래된 스냅샷을 「이미 만든 스냅샷」으로 집지 않게
                        rid += f"-r{st.snapshot_id}"
                    self.audit.append(INTENT_EVENT, request_id=rid, resource_id=vid, code=BACKUP_SNAPSHOT_CODE)   # 호출 전 기록(D-123 ④) — 저장하지 못하면 예외로 멈춰 만들지 않는다
                    sid = ensure_snapshot(self.cloud, vid, rid, extra_tags=stop_proof_tags(server) if server is not None else None)
                self._await(lambda: (x := self.verifier.status(vid)) is not None
                            and (x.snapshot_id == sid or (server is None and not replace and x.age <= self.max_backup_age)), self.backup_max_wait)   # 스냅샷 완료
                if replace and ((now_st := self.verifier.status(vid)) is None or now_st.snapshot_id != sid):
                    return "backup_not_locked"
                if stale and ((now_st := self.verifier.status(vid)) is None or now_st.age > self.max_backup_age):
                    return "backup_stale"   # 새 백업이 제때 끝나지 않았다 — 오래된 백업으로 복원 검사를 하거나 승인을 묻지 않는다
            if (pre := self.verifier.status(vid)) is not None:
                if pre.check is None:                                                                # 아직 검사하지 않은 스냅샷 → 아래 요청이 임시 볼륨을 만드는 호출이다
                    self.audit.append(INTENT_EVENT, request_id=f"rc-{pre.snapshot_id}", resource_id=pre.snapshot_id,
                                      code=BACKUP_RESTORE_CHECK_CODE, details={"volume": vid})        # 호출 전 기록(웹 경로 `_record`와 같은 이름·대상)
                self.verifier.request(vid, snapshot_id=pre.snapshot_id)                              # 기록한 그 스냅샷만 — 사이에 더 새 것이 생겨도 다시 고르지 않는다(그 새 것은 검사 전이라 게이트가 보류)
            self._await(lambda: (st := self.verifier.status(vid)) is not None and st.check is not None
                        and st.check.status != "RUNNING", self.backup_max_wait)                    # 복원 검사 완료
            self.audit.append("proposed", resource_id=vid, code="backup_prepared",
                              details={"status": self._backup_note([vid])})
        return None

    def _below_required_depth(self, item: Item) -> list[str]:
        """복원 검사는 성공했지만 깊이가 요구에 못 미치는 볼륨 ID. 아직 끝나지 않았거나 없는 검사는 여기서 세지 않는다(게이트가 판정)."""
        return [v for v in self._volumes_of(item.resource_id, item.kind)
                if (st := self.verifier.status(v)) and st.check and st.check.status == "SUCCEEDED"
                and not restore_depth_ok(st.check.level, self.required_restore_depth)]

    def _restore_unreadable(self, item: Item) -> list[str]:
        """복원 검사가 끝났지만 성공도 실패도 아닌 상태(상한 도달 `BUDGET_EXHAUSTED`·모르는 이름)인 볼륨 ID. 게이트는 이를 보류로 읽는다(`restore_pending`) —
        보류할 것이 확실하면 사람에게 승인을 묻지 않는다. 진행 중(`RUNNING`)이거나 요청 전인 검사는 여기서 세지 않는다(기존대로 게이트가 판정).
        LangGraph 판 흐름(`graph.py`의 `_prepare_backup_node`)도 같은 처리를 쓴다(`tests/test_graph_restore_hold.py`)."""
        return [v for v in self._volumes_of(item.resource_id, item.kind)
                if (st := self.verifier.status(v)) and st.check and st.check.status not in ("RUNNING", "SUCCEEDED", "FAILED")]

    def _next_request_id(self) -> str:
        self.request_seq += 1
        return f"{self.request_prefix}-{self.request_seq:04d}"

    def _request_for(self, item: Item) -> ApprovalRequest:
        rid = self._next_request_id()
        now = self.clock.now()
        vols = self._volumes_of(item.resource_id, item.kind)
        return ApprovalRequest(rid, item.resource_id, item.action, item.reason, item.evidence,
                               item.action in REVERSIBLE_ACTIONS, self._backup_note(vols), now, now + self.approval_ttl,
                               self._auto_stop_allowed(item), self.policy_version, self._stopped_since_start(item), item.tag_digest)

    def _auto_stop_allowed(self, item: Item) -> bool:
        """무응답 자동 중지(사전 동의)를 쓸 수 있는가. 규칙 제안에만(보안-2), 그리고 만료 서버의 중지는 제외한다 — 삭제로 가는 첫 단계라 명시 승인을 받는다(D-099)."""
        return item.action == "stop" and self.auto_stop_on_timeout and item.proposer == "rule" and item.reason != EXPIRED_REASON

    def _stopped_since_start(self, item: Item) -> datetime | None:
        """승인을 묻는 지금 삭제할 서버가 멈춰 있으면 그 마지막 기동 시각 — 승인에 묶여 게이트가 「그 뒤에 켠 적 없음」을 본다(D-099 ②)."""
        server = self._deleted_server(item)
        return server.last_started_at if server is not None and server.state == "stopped" else None

    def _ask_and_wait(self, item: Item, req: ApprovalRequest | None = None) -> tuple[str, str, ApprovalRequest]:
        """승인을 묻고 기다린다. `req`를 주면 그 요청(조치별 전용 요청 — 보존 기간 설정의 `retention_request`)을 그대로 보낸다."""
        req = req if req is not None else self._request_for(item)
        self.audit.append("owner_asked", request_id=req.request_id, resource_id=item.resource_id, code=item.action,
                          details={"reason": item.reason, "backup": req.backup_note})
        self.channel.ask(req)
        waited = timedelta(0)
        while waited < self.response_wait:
            ans = self.channel.answer(req.request_id)
            if ans:
                return ans[0], ans[1], req
            self.clock.advance(self.poll)
            waited += self.poll
        return "none", "", req

    # -- 본 흐름 --
    def run(self) -> list[StepResult]:
        now = self.clock.now()
        items = self.proposer.propose(self.cloud, now, self.active_functions)               # 1·2. 수집 + 판정
        for it in items:
            self.audit.append("proposed", resource_id=it.resource_id, actor=it.proposer, code=f"{it.label}:{it.action}",
                              details={"reason": it.reason, "evidence": [list(e) for e in it.evidence], "flags": list(it.flags),
                                     **({"opinion_unverified": it.opinion} if it.opinion else {})})
        for it in items:
            self._handle(it)
        resume(self.cloud, self.ledger, self.intents, audit=self.audit)                   # 재시작·응답 유실 뒤 확정(감사 기록을 먼저 남긴다)
        return self.results

    def _handle(self, it: Item) -> None:
        if it.label == "keep":
            self._rec(it, "KEPT"); return
        if it.label == "warn":
            self.audit.append("owner_asked", resource_id=it.resource_id, code="warn_exposure", details={"reason": it.reason})
            self.channel.ask(ApprovalRequest(f"warn-{it.resource_id}", it.resource_id, "warn", it.reason, it.evidence, True,
                                             "-", self.clock.now(), self.clock.now(), False))
            self._rec(it, "WARNED", it.reason); return
        if it.label == "ask_owner":
            self.audit.append("owner_asked", resource_id=it.resource_id, code="ask_owner", details={"reason": it.reason})
            self._rec(it, "ASKED_OWNER", it.reason); return
        # cleanup 제안: 근거가 수집값과 맞지 않으면 사람에게 묻는 쪽으로 내린다(LLM이 근거를 지어내도 실행되지 않음)
        passed, n_ok, n_bad, n_unv = self._verify(it)
        if not passed:
            self.audit.append("held", resource_id=it.resource_id, code="evidence_mismatch",
                              details={"proposer": it.proposer, "match": n_ok, "mismatch": n_bad, "unverifiable": n_unv})
            self._rec(it, "EVIDENCE_MISMATCH", "evidence_mismatch"); return
        if (held := self._corroboration_hold(it)) is not None:                               # LLM 중지·삭제 제안: 규칙과 같은 판단이 대상으로 보지 않으면 묻지 않는다
            self._rec(it, *held); return
        if (protected := self._protection_hold(it)) is not None:                             # 종료·중지·삭제 보호를 켠 자원은 백업도 승인도 만들지 않고 보존한다(D-099 3번)
            self.audit.append("held", resource_id=it.resource_id, code=protected)
            self._rec(it, "HELD", protected); return
        if it.action == "delete":
            try:
                unready = self._prepare_backup(it)                                           # 3. 복원 검사(필요 시 백업부터)
            except AccessDenied:                                                             # 범위 밖(운영 등)은 권한이 백업조차 못 만들게 막는다 — 승인을 묻지 않고 거부하고 다음 항목으로
                self.audit.append("denied", resource_id=it.resource_id, code="backup_denied")
                self._rec(it, "DENIED", "backup_denied"); return
            except (CloudTimeout, CloudUnavailable):                                         # 백업 준비 결과 불명 → 성공으로 세지 않고 보류
                self.audit.append("held", resource_id=it.resource_id, code="collection_failed")
                self._rec(it, "HELD", "collection_failed"); return
            if unready is not None:                                                           # 준비가 끝나지 않았다 — 옛 백업의 검사 결과로 판정하지 않는다
                self.audit.append("held", resource_id=it.resource_id, code=unready)
                self._rec(it, "HELD", unready); return
            failed = [v for v in self._volumes_of(it.resource_id, it.kind)
                      if (st := self.verifier.status(v)) and st.check and st.check.status == "FAILED"]
            if failed:                                                                        # 복원 실패면 승인을 묻지 않고 거부
                self.audit.append("denied", resource_id=it.resource_id, code="restore_failed", details={"volumes": failed})
                self._rec(it, "DENIED", "restore_failed"); return
            if (shallow := self._below_required_depth(it)):                                   # 게이트가 보류할 것이 확실하면 사람에게 승인을 묻지 않는다
                self.audit.append("held", resource_id=it.resource_id, code="restore_depth_insufficient", details={"volumes": shallow})
                self._rec(it, "HELD", "restore_depth_insufficient"); return
            if (pending := self._restore_unreadable(it)):                                     # 상한 도달 같은 성공도 실패도 아닌 결과 — 게이트가 보류할 것이 확실하다
                self.audit.append("held", resource_id=it.resource_id, code="restore_pending", details={"volumes": pending})
                self._rec(it, "HELD", "restore_pending"); return
            if (unready := self._delete_hold(it) or self._lock_backups(it)) is not None:             # 서버: 멈춤·멈춘 뒤의 백업(D-099 ①~④), 사라지는 볼륨: Recycle Bin·붙임 기록(⑤)
                self.audit.append("held", resource_id=it.resource_id, code=unready)
                self._rec(it, "HELD", unready); return
        decision, who, req = self._ask_and_wait(it)                                          # 4. 승인
        opted_in = False                                                                      # 사전 동의 자동 승인인지는 **이 분기**만 정한다(승인자 이름으로 판단하지 않는다)
        if decision == "none":
            if self._auto_stop_allowed(it):                                                  # LLM 제안·만료 서버는 무응답이면 보류(보안-2, D-099)
                self.audit.append("owner_no_response", request_id=req.request_id, resource_id=it.resource_id, code="opt_in_stop")
                who, decision, opted_in = "opt-in-policy", "approve", True
            else:
                self._no_response(it, req); return
        if decision in ("hold", "deny"):
            self._refused(it, decision, who, req); return
        self.audit.append("approval_issued", request_id=req.request_id, resource_id=it.resource_id, actor=who, code=it.action)
        if it.action == "stop":                                                              # 5a. 중지(되돌릴 수 있음)
            code = stop_denial(self.cloud, resource_id=it.resource_id, approver=who, approvers=self.approvers,
                               req_resource_id=req.resource_id, req_action=req.action, issued_at=req.issued_at,
                               expires_at=req.expires_at, now=self.clock.now(), opt_in=opted_in, expected_plan_id=self.expected_plan_id)   # 중지 직전 재확인(보안-2)
            if code:
                self.audit.append("denied", request_id=req.request_id, resource_id=it.resource_id, code=code)
                self._rec(it, "DENIED", code); return
            call = execute_stop_traced(self.cloud, it.resource_id, expected_plan_id=self.expected_plan_id)
            out = call.outcome
            # 되돌리기는 이 기록(우리가 요청한 중지)만 근거로 쓴다. 이 기록을 저장하지 못하면 근거가 없을 뿐이라 되돌리지 못하는 쪽(안전 쪽)으로 실패한다
            # — 그래서 시작과 달리 호출 전 의도 기록을 두지 않는다(시험: test_start_path_security.test_a_lost_stop_record_fails_on_the_safe_side).
            self.audit.append(STOP_AUDIT_EVENTS[out], request_id=req.request_id,
                              resource_id=it.resource_id, code=out, details={"stop_called": call.called})
            self._rec(it, out, out); return
        approval = Approval(req.request_id, it.resource_id, "delete", who if who != "opt-in-policy" else "none",
                            req.issued_at, req.expires_at, req.policy_version,
                            target_started_at=req.target_started_at, target_tag_digest=req.target_tag_digest)   # 5b. 삭제: 게이트 뒤에서만(승인은 요청 때의 정책 버전에 묶인다)
        res = execute_delete(cloud=self.cloud, ledger=self.ledger, intents=self.intents, audit=self.audit,
                             verifier=self.verifier, approval=approval, resource_id=it.resource_id, action="delete",
                             dispatch_now=self.clock.now, now=self.clock.now(), policy_version=self.policy_version, approvers=self.approvers,
                             max_backup_age=self.max_backup_age, scope_prefixes=self.log_group_scope_prefixes,
                             required_depth=self.required_restore_depth, profile=self.profile)
        self._rec(it, res.status, res.decision.code if res.decision else "")

    def _no_response(self, it: Item, req: ApprovalRequest) -> StepResult:
        self.audit.append("held", request_id=req.request_id, resource_id=it.resource_id, code="no_response")
        return self._rec(it, "NO_RESPONSE_HELD", "no_response")

    def _refused(self, it: Item, decision: str, who: str, req: ApprovalRequest) -> StepResult:
        self.audit.append("held" if decision == "hold" else "denied", request_id=req.request_id,
                          resource_id=it.resource_id, actor=who, code=f"owner_{decision}")
        return self._rec(it, "HELD" if decision == "hold" else "OWNER_DENIED", f"owner_{decision}")

    # -- 되돌리기(D-089) --
    def run_start(self, resource_id: str) -> StepResult:
        """이 감사 기록이 중지한 서버 하나를 다시 시작한다: 승인 요청(되돌릴 수 있음) → 승인 → 시작 직전 재확인(`start_denial`) → 의도 기록 → 시작 → 결과 기록.
        사전 동의 자동 시작은 없다(무응답이면 보류). 중지 경로와 같은 순서로 감사 기록을 남긴다."""
        it = restore_item(resource_id)
        decision, who, req = self._ask_and_wait(it)
        if decision == "none":
            return self._no_response(it, req)
        if decision in ("hold", "deny"):
            return self._refused(it, decision, who, req)
        self.audit.append("approval_issued", request_id=req.request_id, resource_id=resource_id, actor=who, code=it.action)
        code = start_denial(self.cloud, resource_id=resource_id, approver=who, approvers=self.approvers, req_resource_id=req.resource_id,
                            req_action=req.action, expires_at=req.expires_at, now=self.clock.now(), audit_entries=self.audit.entries, expected_plan_id=self.expected_plan_id)
        if code:
            self.audit.append("denied", request_id=req.request_id, resource_id=resource_id, code=code)
            return self._rec(it, "DENIED", code)
        # 호출 전에 의도를 먼저 남긴다: 저장하지 못하면 예외로 멈춰 시작하지 않고, 저장되면 그 뒤 결과 기록이 사라져도 이 서버는 「우리가 멈춘 서버」가 아니다
        self.audit.append(INTENT_EVENT, request_id=req.request_id, resource_id=resource_id, code=START_INTENT_CODE)
        out = execute_start(self.cloud, resource_id, expected_plan_id=self.expected_plan_id)
        self.audit.append(START_AUDIT_EVENTS[out], request_id=req.request_id, resource_id=resource_id, code=out)
        return self._rec(it, out, out)

    # -- 보존 기간 설정(되돌릴 수 없음, D-089 ④) --
    def run_retention(self, resource_id: str) -> StepResult:
        """로그 그룹 하나의 보존 기간을 정한다: 승인 요청(`retention_request` — 되돌릴 수 없음, 무응답 자동 실행 없음) → 승인 →
        실행기(`execute_set_retention`: 쓰기 직전 재확인 → 요청 ID 선점 → 한 번 쓰기 → 다시 읽어 확인, 감사 기록). `run_start`와 같은 순서다.
        무응답이면 사전 동의(`auto_stop_on_timeout`)가 있어도 보류한다 — 사전 동의는 되돌릴 수 있는 중지에만 있다."""
        it = retention_item(resource_id)
        req = retention_request(self._next_request_id(), resource_id, self.clock.now(), self.approval_ttl, self.policy_version)
        decision, who, req = self._ask_and_wait(it, req)
        if decision == "none":
            return self._no_response(it, req)
        if decision in ("hold", "deny"):
            return self._refused(it, decision, who, req)
        self.audit.append("approval_issued", request_id=req.request_id, resource_id=resource_id, actor=who, code=req.action)
        approval = Approval(req.request_id, resource_id, req.action, who, req.issued_at, req.expires_at, req.policy_version)
        res = execute_set_retention(self.cloud, approval=approval, resource_id=resource_id, approvers=self.approvers, now=self.clock.now(),
                                    policy_version=self.policy_version, intents=self.intents, audit=self.audit,
                                    scope_prefixes=self.log_group_scope_prefixes, expected_plan_id=self.expected_plan_id)
        return self._rec(it, res.status, res.decision.code if res.decision else "")

    # -- 기록 --
    def summary_markdown(self, title: str = "통합 흐름 시연") -> str:
        lines = [f"# {title}", "", "| 자원 | 종류 | 제안 | 결과 | 사유 |", "|---|---|---|---|---|"]
        for r in self.results:
            lines.append(f"| {r.resource_id} | {r.kind} | {r.label}:{r.action} | **{r.outcome}** | {r.code} |")
        lines += ["", f"감사 로그 {len(self.audit.entries)}건, 해시 체인 {'정상' if not self.audit.verify() else '이상: ' + str(self.audit.verify())}", ""]
        return "\n".join(lines)


def messages_markdown(channel: ScriptedChannel) -> str:
    return "\n\n".join(f"**{t:%m-%d %H:%M}**\n```\n{m}\n```" for t, m in channel.sent)
