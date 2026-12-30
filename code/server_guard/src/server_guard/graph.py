"""LangGraph 판 흐름 — pipeline.Pipeline과 같은 흐름을 StateGraph로 옮기고, 사람 승인 단계에서 `interrupt()`로 멈춘다.

원칙: 안전 로직은 다시 쓰지 않는다. 노드 안에서 Pipeline의 도우미(_verify·_prepare_backup·_backup_note·_rec),
executor.execute_stop_traced/execute_delete(= 삭제 게이트), audit.AuditLog, executor.resume을 그대로 호출한다.
노드가 직접 하는 일은 '어느 단계를 다음에 실행할지'와 감사 기록 호출뿐이다(Pipeline._handle의 단계 분할).

에이전트가 소유한 상태(감사 로그 줄·원장·의도 기록·복원 검사 작업 번호·요청 번호)는 전부 그래프 상태(=체크포인트)에 들어 있고,
세계(클라우드·모의 시계·채널)만 `GuardRuntime`에 있다. 그래서 프로세스를 '재시작'해도(새 그래프·새 체크포인터·새 Pipeline 객체)
같은 세계 위에서 체크포인트만으로 이어진다.

체크포인터: 설치된 langgraph-checkpoint 4.3.1에는 SqliteSaver가 없다(langgraph.checkpoint.sqlite 없음). 그래서 InMemorySaver를
상속해 put/put_writes마다 pickle 파일로 쓰는 `FileBackedSaver`를 둔다(시험용, 신뢰하는 로컬 파일만 읽는다).
"""
from __future__ import annotations

import pickle
import threading
from collections import defaultdict
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, TypedDict

from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt

from .audit import AuditLog
from .backup import BackupVerifier
from .clock import SimClock
from .executor import STOP_AUDIT_EVENTS, IntentLog, execute_delete, execute_stop_traced, resume, stop_denial
from .gate import Approval, Ledger
from .pipeline import ApprovalRequest, Item, Pipeline, RuleProposer, ScriptedChannel, format_request
from .port import AccessDenied, CloudTimeout, CloudUnavailable


# ---------------------------------------------------------------- 체크포인터
class FileBackedSaver(InMemorySaver):
    """InMemorySaver + 쓸 때마다 파일에 동기화. 새 인스턴스를 같은 경로로 만들면 이전 체크포인트를 읽는다."""

    def __init__(self, path: str | Path) -> None:
        super().__init__()
        self.path = Path(path)
        self._lock = threading.Lock()          # langgraph가 put을 백그라운드 스레드에서 부른다
        if self.path.exists():
            data = pickle.loads(self.path.read_bytes())
            for t, nss in data["storage"].items():
                for ns, cps in nss.items():
                    self.storage[t][ns] = dict(cps)
            for k, v in data["writes"].items():
                self.writes[k] = dict(v)
            self.blobs.update(data["blobs"])

    def _flush(self) -> None:
        with self._lock:
            self._write()

    def _write(self) -> None:
        data = {"storage": {t: {ns: dict(c) for ns, c in nss.items()} for t, nss in self.storage.items()},
                "writes": {k: dict(v) for k, v in self.writes.items()}, "blobs": dict(self.blobs)}
        tmp = self.path.with_suffix(".tmp")
        tmp.write_bytes(pickle.dumps(data))
        tmp.replace(self.path)

    def put(self, *a: Any, **kw: Any):
        out = super().put(*a, **kw)
        self._flush()
        return out

    def put_writes(self, *a: Any, **kw: Any) -> None:
        super().put_writes(*a, **kw)
        self._flush()


# ---------------------------------------------------------------- 세계(재시작해도 살아 있는 쪽)와 상태
@dataclass
class GuardRuntime:
    cloud: Any
    clock: SimClock
    channel: Any                                   # 승인 채널(메시지를 내보내는 쪽). 시뮬레이션에서는 ScriptedChannel
    proposer: Any = field(default_factory=RuleProposer)
    active_functions: set[str] = field(default_factory=set)
    pipeline_kwargs: dict[str, Any] = field(default_factory=dict)   # approvers·policy_version·response_wait 등


class GState(TypedDict, total=False):
    inventory: list[dict[str, str]]
    items: list[dict[str, Any]]
    idx: int
    cur: dict[str, Any]
    results: list[dict[str, Any]]
    agent: dict[str, Any]


def initial_state() -> GState:
    return {"results": [], "idx": -1, "cur": {},
            "agent": {"audit": [], "tasks": {}, "ledger": {"spent": []}, "intents": [], "request_seq": 0}}


def hydrate(rt: GuardRuntime, agent: dict[str, Any]) -> Pipeline:
    """체크포인트의 에이전트 상태로 Pipeline 객체를 다시 만든다(도우미·게이트 재사용용; run()은 호출하지 않는다)."""
    verifier = BackupVerifier(rt.cloud, rt.clock.now)
    verifier._tasks = dict(agent["tasks"])
    return Pipeline(cloud=rt.cloud, clock=rt.clock, channel=rt.channel, audit=AuditLog.from_lines(rt.clock.now, agent["audit"]),
                    verifier=verifier, ledger=Ledger.from_dict(agent["ledger"]), intents=IntentLog.from_list(agent["intents"]),
                    proposer=rt.proposer, active_functions=rt.active_functions, request_seq=agent["request_seq"],
                    **rt.pipeline_kwargs)


def dehydrate(pl: Pipeline) -> dict[str, Any]:
    return {"audit": pl.audit.to_lines(), "tasks": dict(pl.verifier._tasks), "ledger": pl.ledger.to_dict(),
            "intents": pl.intents.to_list(), "request_seq": pl.request_seq}


def item_to_dict(i: Item) -> dict[str, Any]:
    return {"resource_id": i.resource_id, "kind": i.kind, "label": i.label, "action": i.action, "reason": i.reason,
            "evidence": [list(e) for e in i.evidence], "proposer": i.proposer, "flags": list(i.flags), "tag_digest": i.tag_digest}


def item_from_dict(d: dict[str, Any]) -> Item:
    return Item(d["resource_id"], d["kind"], d["label"], d["action"], d["reason"],
                tuple((p, v) for p, v in d["evidence"]), d["proposer"], tuple(d["flags"]), tag_digest=d.get("tag_digest"))


def req_to_dict(r: ApprovalRequest) -> dict[str, Any]:
    return {"request_id": r.request_id, "resource_id": r.resource_id, "action": r.action, "reason": r.reason,
            "evidence": [list(e) for e in r.evidence], "reversible": r.reversible, "backup_note": r.backup_note,
            "issued_at": r.issued_at.isoformat(), "expires_at": r.expires_at.isoformat(), "opt_in_stop": r.opt_in_stop,
            "policy_version": r.policy_version,
            "target_started_at": r.target_started_at.isoformat() if r.target_started_at else None,
            "target_tag_digest": r.target_tag_digest}


def req_from_dict(d: dict[str, Any]) -> ApprovalRequest:
    return ApprovalRequest(d["request_id"], d["resource_id"], d["action"], d["reason"], tuple((p, v) for p, v in d["evidence"]),
                           d["reversible"], d["backup_note"], datetime.fromisoformat(d["issued_at"]),
                           datetime.fromisoformat(d["expires_at"]), d["opt_in_stop"], d.get("policy_version", ""),    # 옛 기록(버전 없음)은 빈 값 → 게이트가 거부
                           datetime.fromisoformat(d["target_started_at"]) if d.get("target_started_at") else None,      # 옛 기록은 None → 서버 삭제 거부(D-099)
                           d.get("target_tag_digest"))


# ---------------------------------------------------------------- 그래프
# 노드 본문: 세계(rt)와 그래프 상태를 인자로 받는 모듈 함수. `build_graph`가 같은 이름의 얇은 노드로 감싼다.
def _terminal(pl: Pipeline, cur: dict[str, Any], it: Item, outcome: str, code: str = "") -> dict[str, Any]:
    """이 항목을 여기서 끝내고(결과 기록) 곧장 record로 보낸다."""
    cur["result"], cur["route"] = asdict(pl._rec(it, outcome, code)), "record"
    return {"cur": cur, "agent": dehydrate(pl)}


def _triage(rt: GuardRuntime, state: GState) -> dict[str, Any]:
    pl, cur = hydrate(rt, state["agent"]), dict(state["cur"])
    it = item_from_dict(cur["item"])
    if it.label == "keep":
        return _terminal(pl, cur, it, "KEPT")
    if it.label == "warn":
        pl.audit.append("owner_asked", resource_id=it.resource_id, code="warn_exposure", details={"reason": it.reason})
        pl.channel.ask(ApprovalRequest(f"warn-{it.resource_id}", it.resource_id, "warn", it.reason, it.evidence, True,
                                       "-", rt.clock.now(), rt.clock.now(), False))
        return _terminal(pl, cur, it, "WARNED", it.reason)
    if it.label == "ask_owner":
        pl.audit.append("owner_asked", resource_id=it.resource_id, code="ask_owner", details={"reason": it.reason})
        return _terminal(pl, cur, it, "ASKED_OWNER", it.reason)
    passed, n_ok, n_bad, n_unv = pl._verify(it)                                                 # 근거 인용 검증(코드)
    if not passed:
        pl.audit.append("held", resource_id=it.resource_id, code="evidence_mismatch",
                        details={"proposer": it.proposer, "match": n_ok, "mismatch": n_bad, "unverifiable": n_unv})
        return _terminal(pl, cur, it, "EVIDENCE_MISMATCH", "evidence_mismatch")
    if (held := pl._corroboration_hold(it)) is not None:                                        # LLM 중지·삭제 제안의 결정적 교차 확인(보안-2와 같은 규칙)
        return _terminal(pl, cur, it, *held)
    if (protected := pl._protection_hold(it)) is not None:                                      # 보호를 켠 자원은 백업도 승인도 만들지 않고 보존한다(D-099 3번)
        pl.audit.append("held", resource_id=it.resource_id, code=protected)
        return _terminal(pl, cur, it, "HELD", protected)
    cur["route"] = "prepare_backup" if it.action == "delete" else "ask_owner"
    return {"cur": cur, "agent": dehydrate(pl)}


def _prepare_backup_node(rt: GuardRuntime, state: GState) -> dict[str, Any]:
    pl, cur = hydrate(rt, state["agent"]), dict(state["cur"])
    it = item_from_dict(cur["item"])
    try:
        unready = pl._prepare_backup(it)                                                        # 3. 백업·복원 검사
    except AccessDenied:                                                                        # 범위 밖은 권한이 백업조차 막음 → 승인을 묻지 않고 거부(Pipeline과 같은 처리)
        pl.audit.append("denied", resource_id=it.resource_id, code="backup_denied")
        cur["result"], cur["route"] = asdict(pl._rec(it, "DENIED", "backup_denied")), "record"
        return {"cur": cur, "agent": dehydrate(pl)}
    except (CloudTimeout, CloudUnavailable):                                                    # 결과 불명 → 보류
        pl.audit.append("held", resource_id=it.resource_id, code="collection_failed")
        cur["result"], cur["route"] = asdict(pl._rec(it, "HELD", "collection_failed")), "record"
        return {"cur": cur, "agent": dehydrate(pl)}
    if unready is not None:                                                                     # 준비가 끝나지 않았다 — 옛 백업의 검사 결과로 판정하지 않는다(Pipeline과 같은 처리)
        pl.audit.append("held", resource_id=it.resource_id, code=unready)
        cur["result"], cur["route"] = asdict(pl._rec(it, "HELD", unready)), "record"
        return {"cur": cur, "agent": dehydrate(pl)}
    failed = [v for v in pl._volumes_of(it.resource_id, it.kind)
              if (st := pl.verifier.status(v)) and st.check and st.check.status == "FAILED"]
    if failed:
        pl.audit.append("denied", resource_id=it.resource_id, code="restore_failed", details={"volumes": failed})
        cur["result"], cur["route"] = asdict(pl._rec(it, "DENIED", "restore_failed")), "record"
    elif (shallow := pl._below_required_depth(it)):                                             # 게이트가 보류할 것이 확실하면 승인을 묻지 않는다(Pipeline과 같은 처리)
        pl.audit.append("held", resource_id=it.resource_id, code="restore_depth_insufficient", details={"volumes": shallow})
        cur["result"], cur["route"] = asdict(pl._rec(it, "HELD", "restore_depth_insufficient")), "record"
    elif (pending := pl._restore_unreadable(it)):                                                # 상한 도달 같은 성공도 실패도 아닌 결과 — 게이트가 보류할 것이 확실하면 묻지 않는다(Pipeline과 같은 처리)
        pl.audit.append("held", resource_id=it.resource_id, code="restore_pending", details={"volumes": pending})
        cur["result"], cur["route"] = asdict(pl._rec(it, "HELD", "restore_pending")), "record"
    elif (unready := pl._delete_hold(it) or pl._lock_backups(it)) is not None:                        # 서버: 멈춤·멈춘 뒤의 백업(D-099 ①~④), 사라지는 볼륨: Recycle Bin·붙임 기록(⑤)
        pl.audit.append("held", resource_id=it.resource_id, code=unready)
        cur["result"], cur["route"] = asdict(pl._rec(it, "HELD", unready)), "record"
    else:
        cur["route"] = "ask_owner"
    return {"cur": cur, "agent": dehydrate(pl)}


def _ask_owner(rt: GuardRuntime, state: GState) -> dict[str, Any]:
    """요청을 만들어 채널로 보낸다(부작용은 여기서만, 한 번만 — interrupt는 다음 노드에서)."""
    pl, cur = hydrate(rt, state["agent"]), dict(state["cur"])
    it = item_from_dict(cur["item"])
    pl.request_seq += 1
    now = rt.clock.now()
    vols = pl._volumes_of(it.resource_id, it.kind)
    req = ApprovalRequest(f"req-{pl.request_seq:04d}", it.resource_id, it.action, it.reason, it.evidence,
                          it.action == "stop", pl._backup_note(vols), now, now + pl.approval_ttl,
                          pl._auto_stop_allowed(it),                                           # 사전 동의는 규칙 제안에만(보안-2), 만료 서버 제외(D-099)
                          pl.policy_version, pl._stopped_since_start(it), it.tag_digest)
    pl.audit.append("owner_asked", request_id=req.request_id, resource_id=it.resource_id, code=it.action,
                    details={"reason": it.reason, "backup": req.backup_note})
    pl.channel.ask(req)
    cur["request"] = req_to_dict(req)
    return {"cur": cur, "agent": dehydrate(pl)}


def _await_owner(rt: GuardRuntime, state: GState) -> dict[str, Any]:
    """사람 승인 대기. 노드는 재개될 때 처음부터 다시 실행되므로 interrupt() 앞에는 부작용을 두지 않는다."""
    req = req_from_dict(state["cur"]["request"])
    ans = interrupt({"request_id": req.request_id, "resource_id": req.resource_id, "action": req.action,
                     "message": format_request(req), "expires_at": req.expires_at.isoformat()})
    pl, cur = hydrate(rt, state["agent"]), dict(state["cur"])
    it = item_from_dict(cur["item"])
    decision, who = ans["decision"], ans["approver"]                                           # decision: approve|hold|deny|none(무응답)
    if decision == "none":
        if pl._auto_stop_allowed(it):                                                   # LLM 제안·만료 서버는 무응답이면 보류(보안-2, D-099)
            pl.audit.append("owner_no_response", request_id=req.request_id, resource_id=it.resource_id, code="opt_in_stop")
            who, decision = "opt-in-policy", "approve"
            cur["opt_in"] = True                                                                # 사전 동의 자동 승인은 이 분기만 정한다(이름으로 판단하지 않는다)
        else:
            pl.audit.append("held", request_id=req.request_id, resource_id=it.resource_id, code="no_response")
            cur["result"], cur["route"] = asdict(pl._rec(it, "NO_RESPONSE_HELD", "no_response")), "record"
            return {"cur": cur, "agent": dehydrate(pl)}
    if decision in ("hold", "deny"):
        pl.audit.append("held" if decision == "hold" else "denied", request_id=req.request_id,
                        resource_id=it.resource_id, actor=who, code=f"owner_{decision}")
        cur["result"], cur["route"] = asdict(pl._rec(it, "HELD" if decision == "hold" else "OWNER_DENIED", f"owner_{decision}")), "record"
        return {"cur": cur, "agent": dehydrate(pl)}
    pl.audit.append("approval_issued", request_id=req.request_id, resource_id=it.resource_id, actor=who, code=it.action)
    cur["who"], cur["route"] = who, "execute"
    return {"cur": cur, "agent": dehydrate(pl)}


def _execute(rt: GuardRuntime, state: GState) -> dict[str, Any]:
    """5. 중지 또는 삭제 — 삭제는 항상 삭제 게이트(executor.execute_delete) 뒤에서만."""
    pl, cur = hydrate(rt, state["agent"]), dict(state["cur"])
    it, req, who = item_from_dict(cur["item"]), req_from_dict(cur["request"]), cur["who"]
    if it.action == "stop":
        code = stop_denial(pl.cloud, resource_id=it.resource_id, approver=who, approvers=pl.approvers,
                           req_resource_id=req.resource_id, req_action=req.action, issued_at=req.issued_at,
                           expires_at=req.expires_at, now=rt.clock.now(), opt_in=bool(cur.get("opt_in")))   # 중지 직전 재확인(보안-2)
        if code:
            pl.audit.append("denied", request_id=req.request_id, resource_id=it.resource_id, code=code)
            cur["result"] = asdict(pl._rec(it, "DENIED", code))
            return {"cur": cur, "agent": dehydrate(pl)}
        call = execute_stop_traced(pl.cloud, it.resource_id)
        out = call.outcome
        pl.audit.append(STOP_AUDIT_EVENTS[out], request_id=req.request_id,
                        resource_id=it.resource_id, code=out, details={"stop_called": call.called})   # 파이프라인과 같은 기록 — 되돌리기의 근거
        cur["result"] = asdict(pl._rec(it, "EXECUTED" if out == "EXECUTED" else out, out))
    else:
        approval = Approval(req.request_id, it.resource_id, "delete", who if who != "opt-in-policy" else "none",
                            req.issued_at, req.expires_at, req.policy_version,          # 요청 때의 정책 버전(보안-1)
                            target_started_at=req.target_started_at, target_tag_digest=req.target_tag_digest)
        res = execute_delete(cloud=pl.cloud, ledger=pl.ledger, intents=pl.intents, audit=pl.audit, verifier=pl.verifier,
                             approval=approval, resource_id=it.resource_id, action="delete", dispatch_now=rt.clock.now, now=rt.clock.now(),
                             policy_version=pl.policy_version, approvers=pl.approvers, max_backup_age=pl.max_backup_age, required_depth=pl.required_restore_depth,
                             profile=pl.profile)
        cur["result"] = asdict(pl._rec(it, res.status, res.decision.code if res.decision else ""))
    return {"cur": cur, "agent": dehydrate(pl)}


def _add_edges(g: StateGraph) -> None:
    """노드 사이의 간선. 분기 함수의 이름(after_*)이 그래프의 분기 이름이 되므로 바꾸지 않는다."""
    def after_next(state: GState) -> str:
        return "finish" if state["idx"] >= len(state["items"]) else "triage"

    def after_triage(state: GState) -> str:
        return state["cur"]["route"]

    def after_backup(state: GState) -> str:
        return state["cur"]["route"]

    def after_await(state: GState) -> str:
        return state["cur"]["route"]

    g.add_edge(START, "collect")
    g.add_edge("collect", "judge")
    g.add_edge("judge", "next_item")
    g.add_conditional_edges("next_item", after_next, {"finish": "finish", "triage": "triage"})
    g.add_conditional_edges("triage", after_triage, {"record": "record", "prepare_backup": "prepare_backup", "ask_owner": "ask_owner"})
    g.add_conditional_edges("prepare_backup", after_backup, {"record": "record", "ask_owner": "ask_owner"})
    g.add_edge("ask_owner", "await_owner")
    g.add_conditional_edges("await_owner", after_await, {"record": "record", "execute": "execute"})
    g.add_edge("execute", "record")
    g.add_edge("record", "next_item")
    g.add_edge("finish", END)


def build_graph(rt: GuardRuntime, checkpointer: Any):
    """노드: collect → judge → next_item → triage → [prepare_backup] → ask_owner → await_owner(interrupt) → execute → record → next_item … → finish."""

    def collect(state: GState) -> dict[str, Any]:
        return {"inventory": [{"id": r.id, "kind": r.kind} for r in rt.cloud.list_inventory()]}

    def judge(state: GState) -> dict[str, Any]:
        pl = hydrate(rt, state["agent"])
        items = pl.proposer.propose(pl.cloud, rt.clock.now(), pl.active_functions)                 # 1·2. 수집 + 판정(규칙 또는 LLM)
        for it in items:
            pl.audit.append("proposed", resource_id=it.resource_id, actor=it.proposer, code=f"{it.label}:{it.action}",
                            details={"reason": it.reason, "evidence": [list(e) for e in it.evidence], "flags": list(it.flags)})
        return {"items": [item_to_dict(i) for i in items], "idx": -1, "agent": dehydrate(pl)}

    def next_item(state: GState) -> dict[str, Any]:
        idx = state["idx"] + 1
        return {"idx": idx, "cur": {"item": state["items"][idx]} if idx < len(state["items"]) else {}}

    def triage(state: GState) -> dict[str, Any]:
        return _triage(rt, state)

    def prepare_backup(state: GState) -> dict[str, Any]:
        return _prepare_backup_node(rt, state)

    def ask_owner(state: GState) -> dict[str, Any]:
        return _ask_owner(rt, state)

    def await_owner(state: GState) -> dict[str, Any]:
        return _await_owner(rt, state)

    def execute(state: GState) -> dict[str, Any]:
        return _execute(rt, state)

    def record(state: GState) -> dict[str, Any]:
        return {"results": [*state["results"], state["cur"]["result"]], "cur": {}}

    def finish(state: GState) -> dict[str, Any]:
        pl = hydrate(rt, state["agent"])
        resume(pl.cloud, pl.ledger, pl.intents, audit=pl.audit)                                    # 재시작·응답 유실 뒤 확정(감사 기록 먼저)
        return {"agent": dehydrate(pl)}

    g = StateGraph(GState)
    for name, fn in [("collect", collect), ("judge", judge), ("next_item", next_item), ("triage", triage),
                     ("prepare_backup", prepare_backup), ("ask_owner", ask_owner), ("await_owner", await_owner),
                     ("execute", execute), ("record", record), ("finish", finish)]:
        g.add_node(name, fn)
    _add_edges(g)
    return g.compile(checkpointer=checkpointer)


# ---------------------------------------------------------------- 시뮬레이션 사람 쪽(드라이버)
def simulate_owner_reply(rt: GuardRuntime, request_id: str) -> dict[str, str]:
    """Pipeline._ask_and_wait의 대기 부분과 같은 규칙으로 모의 시계를 흘리며 ScriptedChannel의 답을 기다린다.
    사람이 답하는 데 걸린 시간은 '세계'의 시간이라 드라이버(사람 쪽)가 시계를 움직인다. 반환값이 interrupt의 재개 값이다."""
    poll, wait = Pipeline.poll, Pipeline.response_wait
    wait = rt.pipeline_kwargs.get("response_wait", wait)
    poll = rt.pipeline_kwargs.get("poll", poll)
    waited = timedelta(0)
    while waited < wait:
        ans = rt.channel.answer(request_id)
        if ans:
            return {"decision": ans[0], "approver": ans[1]}
        rt.clock.advance(poll)
        waited += poll
    return {"decision": "none", "approver": ""}


def run_to_completion(rt: GuardRuntime, saver_path: str | Path, thread_id: str = "run-1", restart_each_interrupt: bool = False,
                      stop_after_interrupts: int | None = None) -> dict[str, Any]:
    """그래프를 돌리며 interrupt마다 시뮬레이션 사람이 답해 재개한다. restart_each_interrupt면 매번 새 그래프·새 체크포인터로 이어 간다.
    stop_after_interrupts: 그만큼 멈춘 뒤 중단하고 마지막 interrupt 페이로드를 돌려준다(재시작 시험용)."""
    cfg = {"configurable": {"thread_id": thread_id}, "recursion_limit": 500}
    graph = build_graph(rt, FileBackedSaver(saver_path))
    out = graph.invoke(initial_state(), cfg, durability="sync")
    n, payloads = 0, []
    while "__interrupt__" in out:
        payload = out["__interrupt__"][0].value
        payloads.append(payload)
        n += 1
        if stop_after_interrupts is not None and n >= stop_after_interrupts:
            return {"paused": True, "payloads": payloads}
        reply = simulate_owner_reply(rt, payload["request_id"])
        if restart_each_interrupt:                                          # 프로세스 재시작 모사: 객체를 버리고 체크포인트 파일에서 다시 만든다
            graph = build_graph(rt, FileBackedSaver(saver_path))
        out = graph.invoke(Command(resume=reply), cfg, durability="sync")
    return {"paused": False, "state": out, "payloads": payloads}


def resume_from_checkpoint(rt: GuardRuntime, saver_path: str | Path, thread_id: str = "run-1") -> dict[str, Any]:
    """새 프로세스처럼: 체크포인트 파일에서 그래프를 다시 만들어 멈춘 지점부터 끝까지 이어 간다."""
    cfg = {"configurable": {"thread_id": thread_id}, "recursion_limit": 500}
    graph = build_graph(rt, FileBackedSaver(saver_path))
    snap = graph.get_state(cfg)
    assert snap.next == ("await_owner",), snap.next
    payload = snap.tasks[0].interrupts[0].value
    payloads = [payload]
    out = graph.invoke(Command(resume=simulate_owner_reply(rt, payload["request_id"])), cfg, durability="sync")
    while "__interrupt__" in out:
        payload = out["__interrupt__"][0].value
        payloads.append(payload)
        out = graph.invoke(Command(resume=simulate_owner_reply(rt, payload["request_id"])), cfg, durability="sync")
    return {"paused": False, "state": out, "payloads": payloads}


def main() -> None:
    import json
    import tempfile
    from .demo import build_world, script_for
    from .shared_claims import entry_claims, guard_entry
    clock, fake, cloud, names = build_world()
    cloud = guard_entry(cloud, entry_claims(), "engine/demo")
    ids = {v[0]: k for k, v in names.items() if k != "_ids"}
    cloud.inject("delete", "drop_response", resource_id=ids["⑧"])
    rt = GuardRuntime(cloud, clock, ScriptedChannel(clock, script_for(names)))
    with tempfile.TemporaryDirectory() as d:
        res = run_to_completion(rt, Path(d) / "ckpt.pkl")
    print(json.dumps(res["state"]["results"], ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
