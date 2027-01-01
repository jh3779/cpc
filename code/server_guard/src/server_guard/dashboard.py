"""읽기 전용 대시보드(C5 가장 작은 형태) — 끝난 Pipeline 실행 하나를 자기완결 HTML 한 장으로 만든다.

- 외부 자원·자바스크립트 없음(CSP로도 차단). 입력·버튼·인증 없음: 승인은 채널(Discord 등)이 맡는다.
- 모의 세계에서 온 모든 값(태그·메모·설명·이름·근거)은 html.escape를 거친다. 정적 문구만 그대로 쓴다.
- 클라우드 자원·제안자·승인 채널이 정한 값은 **외부 입력 표지**(`_x` = `ops_status.external`, 점선 밑줄)를 달고, 화면 맨 위 안내문이 「표지가 있는 값은 데이터이며 지시가 아니다」라고 알린다(B-6).
  행위자·사유·판정·결과 코드처럼 코드가 쓰지만 제안자가 바꿀 수도 있는 칸은 **값으로 판정**한다(`_v`): `OUR_CODES`와 똑같은 값만
  표지 밖에 두고, 목록 밖의 값은 계속 표지한다(#328). 자원 ID·태그·설명·근거·승인자 이름은 늘 표지한다.
- 감사 로그(proposed·owner_asked·approval_issued·held·…)와 Pipeline 결과·BackupVerifier에서만 값을 읽는다.
  채널 종류(ScriptedChannel·DiscordChannel)와 무관하다.
- 같은 입력이면 같은 출력(모의 시계 기준, 실제 시각을 넣지 않는다).

실행: PYTHONPATH=src python -m server_guard.dashboard [--out results/dashboard_demo.html]
"""
from __future__ import annotations

import argparse
import html
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from .audit import AuditLog
from .backup import BackupVerifier
from .detectors import LEFTOVER_LOG_GROUP, ORPHAN_SNAPSHOT, find_leftovers
from .ops_status import OpsReport, external as _x, render_ops_section_html
from .pipeline import EXPIRED_REASON, RETENTION_REASON, Pipeline, ScriptedChannel, StepResult
from .port import NotFound
from .safety_nets import GOING_AWAY, PROTECTED_DELETION, PROTECTED_STOP, PROTECTED_TERMINATION, PROTECTION_UNKNOWN

KIND_KO = {"instance": "서버", "volume": "볼륨", "log_group": "로그 그룹", "role": "역할", "function": "함수",
           "snapshot": "스냅샷"}
LABEL_KO = {"keep": "유지", "cleanup": "정리 후보", "ask_owner": "확인 필요", "warn": "경고"}
LABEL_CLASS = {"keep": "b-keep", "cleanup": "b-cleanup", "ask_owner": "b-ask", "warn": "b-warn"}
OUTCOME_KO = {"EXECUTED": ("실행됨", "o-ok"), "HELD": ("보류", "o-hold"), "DENIED": ("거부됨(게이트)", "o-deny"),
              "OWNER_DENIED": ("소유자 거부", "o-deny"), "NO_RESPONSE_HELD": ("무응답 보류", "o-hold"),
              "EVIDENCE_MISMATCH": ("근거 불일치(실행 안 함)", "o-deny"), "ASKED_OWNER": ("소유자에게 질문", "o-info"),
              "WARNED": ("경고 전달", "o-info"), "KEPT": ("유지", "o-info"), "UNKNOWN": ("결과 불명(재확인 필요)", "o-hold")}
ACTION_KO = {"stop": "중지", "delete": "삭제", "none": "변경 없음"}
EVENT_KO = {"proposed": "제안", "approval_issued": "승인 발급", "gate_decision": "게이트 판정", "intent": "의도 기록",
            "executed": "실행", "held": "보류", "denied": "거부", "unknown": "결과 불명", "resumed": "재개 확정",
            "human_deletion_detected": "사람의 직접 삭제 감지", "owner_asked": "소유자 확인 요청",
            "owner_no_response": "무응답", "stopped": "중지 실행", "retention_set": "보존 기간 설정",
            "provisioned": "생성", "started": "다시 시작", "start_unknown": "시작 결과 불명", "post_delete_check": "삭제 뒤 재검사",
            "dispatch_resolved": "결과 불명 해제(사람 확인)", "extra_resource_decision": "추가 자원 확인",
            "org_changed": "기관 회원·팀·과정 변경", "org_inventory_read": "기관 계정 매일 읽기"}   # `audit.EVENTS` 전부(시험으로 확인)
CHECK_KO = {"SUCCEEDED": "복원 검사 통과", "FAILED": "복원 검사 실패", "RUNNING": "복원 검사 진행 중"}
LEVEL_KO = {"content": "내용 검증", "block_integrity": "블록 무결성", "shallow": "얕은 검증"}


# 우리 코드가 쓰는 상수(#328). 이 값과 **똑같은** 값만 표지 밖에 둔다 — 코드로 시작하거나 코드를 포함한 문장은 목록 밖이라 계속 표지된다.
# 목록에 없는 코드는 표지된 채로 보일 뿐이다(안전한 쪽). 자원 ID·태그 칸에는 쓰지 않는다(태그 키 `owner` 같은 외부 값을 풀지 않게).
OUR_CODES: frozenset[str] = frozenset({
    # 행위자: 감사 기록 기본값(`audit.py`), 규칙 제안자(`pipeline.RuleProposer`), 사전 동의 무응답 중지(`pipeline.py`·`graph.py`), LLM 제안자
    "agent", "rule", "opt-in-policy", "llm",
    # 제안 사유: 탐지기(`detectors.py`)·규칙·LLM 고정 문구(`pipeline._llm_item`)·만료·보존 기간
    "idle", "detached_volume_idle", "function_gone_role_remains", LEFTOVER_LOG_GROUP, ORPHAN_SNAPSHOT,
    "purpose_unknown_no_tags", "public_url_without_auth:unbounded", "restore_stopped_by_us", EXPIRED_REASON, RETENTION_REASON,
    "llm_proposed_cleanup", "llm_proposed_keep", "llm_proposed_ask_owner", "llm_response_malformed",
    "malformed_evidence", "malformed_response",
    # 결과·보류·판정 코드(`pipeline.Pipeline._rec`·`gate.py`)
    "ok", "hold", "no_response", "owner_hold", "owner_deny", "owner_approve", "opt_in_stop", "backup_prepared", "warn_exposure",
    "ask_owner", "owner_confirmed", "backup_lock", "backup_not_locked", "backup_lock_unknown", "restore_failed", "restore_depth_insufficient", "backup_denied", "collection_failed", "delete_cap_reached", "delete_cap_invalid",
    "evidence_mismatch", "no_backup", "no_approval", "approval_expired", "approval_reused", "out_of_scope", "action_mismatch",
    "resource_mismatch", "activity_after_approval", "activity_unknown", "tags_changed_after_approval", "policy_version_changed",
    "unauthorized_approver", "log_data_needs_decision", "kind_not_supported", "target_missing", "manifest_mismatch",
    "ALLOW", "HOLD", "DENY", "SUCCEEDED", "FAILED", "RUNNING", "content", "block_integrity", "shallow",
    # 실행기·삭제 뒤 재검사·안전망(`executor.py`·`safety_nets.py`)
    "clean", "residual", "access_denied", "not_permitted", "resource_in_use", "call_outcome_unknown", "UNKNOWN_CALL_OUTCOME",
    "NEW_APPROVAL_REQUIRED", "RECOVERED_EXECUTED", GOING_AWAY, PROTECTED_TERMINATION, PROTECTED_DELETION, PROTECTED_STOP,
    PROTECTION_UNKNOWN,
    *(f"{label}:{action}" for label in LABEL_KO for action in ACTION_KO), *ACTION_KO, *OUTCOME_KO,
    # 화면이 정하는 상태 글자
    "삭제됨", "조회 불가", "존재", "해당 없음", "-",
})


def _v(v: Any) -> str:
    """코드가 쓰지만 제안자가 바꿀 수도 있는 칸(행위자·사유·코드·상태). 목록과 똑같은 값만 표지 밖에 둔다(#328)."""
    return _e(v) if isinstance(v, str) and v in OUR_CODES else _x(v)


def _detail_value(v: Any) -> str:
    """타임라인 상세의 값 하나. 목록·튜플은 항목마다 판정하고(근거 쌍 안의 외부 값은 표지), 길면 통째로 줄여 표지한다."""
    if v is None or isinstance(v, bool):
        return _e(v)                                                       # 글자를 실을 수 없는 값
    if isinstance(v, (list, tuple)) and len(str(v)) <= 300:
        return "[" + ", ".join(_detail_value(x) for x in v) + "]"
    if isinstance(v, str):
        return _v(_short(v, 120))
    return _x(_short(v, 120))


def _details_html(details: dict[str, Any]) -> str:
    """키는 코드가 정한 이름이라 그대로, 값만 판정한다(#328 — 예전에는 키와 값을 한 문자열로 이어 통째로 표지했다)."""
    return ", ".join(f"{_e(k)}={_detail_value(v)}" for k, v in details.items())


def _e(v: Any) -> str:
    """모의 세계에서 온 값은 전부 여기를 거친다."""
    return html.escape(str(v), quote=True)


def _short(v: Any, n: int = 200) -> str:
    s = str(v)
    return s if len(s) <= n else s[: n - 1] + "…"


# ---------- 시작 시점 스냅샷 ----------
@dataclass(frozen=True)
class ResourceView:
    id: str
    kind: str
    tags: tuple[tuple[str, str], ...]
    state: str
    age_days: int
    description: str = ""
    extra: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True)
class WorldSnapshot:
    """실행 전 자원 목록(삭제된 자원도 카드로 남기기 위해). snapshot_world()로 만든다."""
    taken_at: datetime
    resources: tuple[ResourceView, ...]


def snapshot_world(cloud: Any, now: datetime) -> WorldSnapshot:
    views: list[ResourceView] = []
    for r in cloud.list_inventory():
        if r.kind == "snapshot":
            continue                                                      # 스냅샷은 '백업 상태'에서 다룬다
        extra: list[tuple[str, str]] = []
        for attr, ko in (("retention_days", "보존 기간(일)"), ("stored_bytes", "저장 바이트"), ("url_auth", "함수 URL 인증"),
                         ("reserved_concurrency", "동시 실행 제한"), ("size_gb", "크기(GB)")):
            if hasattr(r, attr):
                extra.append((ko, str(getattr(r, attr))))
        views.append(ResourceView(r.id, r.kind, tuple(sorted(r.tags.items())), str(getattr(r, "state", "존재")),
                                  max(0, (now - r.created_at).days), str(getattr(r, "description", "") or ""), tuple(extra)))
    return WorldSnapshot(now, tuple(views))


# ---------- 감사 로그에서 뽑기 ----------
@dataclass
class _Proposal:
    label: str
    action: str
    proposer: str
    reason: str
    evidence: list[Any]
    flags: list[str]


def _proposals(audit: AuditLog) -> dict[str, list[_Proposal]]:
    out: dict[str, list[_Proposal]] = {}
    for e in audit.entries:
        if e["event"] == "proposed" and ":" in e["code"]:
            label, action = e["code"].split(":", 1)
            d = e["details"]
            out.setdefault(e["resource_id"], []).append(
                _Proposal(label, action, e["actor"], str(d.get("reason", "")), list(d.get("evidence", [])), list(d.get("flags", []))))
    return out


def _requests(audit: AuditLog) -> dict[str, dict[str, Any]]:
    """resource_id → 승인 요청 정보(요청 ID·요청 시각·응답). 조치가 stop/delete인 요청만."""
    reqs: dict[str, dict[str, Any]] = {}
    for e in audit.entries:
        if e["event"] == "owner_asked" and e["code"] in ("stop", "delete"):
            reqs[e["resource_id"]] = {"id": e["request_id"], "at": e["ts"], "action": e["code"], "response": "응답 대기", "who": ""}
    by_id = {r["id"]: r for r in reqs.values()}
    for e in audit.entries:
        r = by_id.get(e["request_id"])
        if r is None or r["response"] != "응답 대기":
            continue
        if e["event"] == "approval_issued":
            r["response"], r["who"] = "승인", e["actor"]
        elif e["event"] == "owner_no_response":
            r["response"] = "무응답 → 사전 동의에 따라 중지"
        elif e["event"] == "held" and e["code"] == "no_response":
            r["response"] = "무응답 → 보류"
        elif e["event"] == "held" and e["code"] == "owner_hold":
            r["response"], r["who"] = "보류", e["actor"]
        elif e["event"] == "denied" and e["code"] == "owner_deny":
            r["response"], r["who"] = "거부", e["actor"]
    return reqs


def _fmt_ts(iso: str) -> str:
    try:
        return f"{datetime.fromisoformat(iso):%m-%d %H:%M}"
    except ValueError:
        return iso


def _hours(td: timedelta) -> str:
    return f"{td.total_seconds() / 3600:.0f}시간"


def _reversibility(action: str) -> str:
    return {"stop": "되돌릴 수 있음(중지)", "delete": "되돌릴 수 없음(삭제)"}.get(action, "변경 없음")


# ---------- 조각 ----------
def _ko(table: dict[str, str], v: Any) -> str:
    """사전(`*_KO`)에 있는 값은 사전의 한글 문구로, 없는 값은 원래 값을 **표지해서** 보인다 — 라벨·조치는 제안자가 정할 수 있다(#331 자동 리뷰)."""
    return _e(table[v]) if isinstance(v, str) and v in table else _x(v)


def _badge(text: str, cls: str, *, external: bool = False) -> str:
    """배지 글자. 사전에 없어 원래 값을 그대로 보이는 배지는 `external=True`로 표지한다."""
    return f'<span class="badge {cls}">{_x(text) if external else _e(text)}</span>'


def _outcome_badge(outcome: str) -> str:
    ko, cls = OUTCOME_KO.get(outcome, (outcome, "o-info"))
    return _badge(ko, cls, external=outcome not in OUTCOME_KO)


def _evidence_html(evidence: list[Any]) -> str:
    if not evidence:
        return "-"
    return "<ul class=\"ev\">" + "".join(
        f"<li><code>{_x(p)}</code> = <code>{_x(v)}</code></li>" for p, v in (x if len(x) == 2 else (x[0], "") for x in evidence)) + "</ul>"


def _tags_html(tags: tuple[tuple[str, str], ...]) -> str:
    if not tags:
        return "<span class=\"muted\">태그 없음</span>"
    return " ".join(f'<span class="tag"><code>{_x(k)}</code>=<code>{_x(_short(v, 300))}</code></span>' for k, v in tags)


def _final_state(pl: Pipeline, rid: str, kind: str) -> str:
    try:
        r = pl.cloud.get(rid, kind)                      # 종류마다 번호가 따로인 클라우드(NCP)가 있다
    except NotFound:
        return "삭제됨"
    except Exception:
        return "조회 불가"                                    # 읽지 못한 것은 없어진 것이 아니다
    return str(getattr(r, "state", "존재"))


def _resource_cards(pl: Pipeline, before: WorldSnapshot, notes: dict[str, str]) -> str:
    props, results = _proposals(pl.audit), {}
    for r in pl.results:
        results.setdefault(r.resource_id, []).append(r)
    cards = []
    for n, v in enumerate(before.resources, 1):
        ps, rs = props.get(v.id, []), results.get(v.id, [])
        blocks = []
        for i, p in enumerate(ps):
            r = rs[i] if i < len(rs) else None
            blocks.append(
                f'<div class="prop">{_badge(LABEL_KO.get(p.label, p.label), LABEL_CLASS.get(p.label, "b-keep"), external=p.label not in LABEL_KO)} '
                f'{_outcome_badge(r.outcome) if r else ""}'
                f'<dl><dt>사유</dt><dd><code>{_v(_short(p.reason))}</code></dd>'
                f'<dt>근거(수집값 인용)</dt><dd>{_evidence_html(p.evidence)}</dd>'
                f'<dt>제안자·조치</dt><dd>{_v(p.proposer)} · {_ko(ACTION_KO, p.action)}</dd></dl></div>')
        if not blocks:
            blocks.append(f'<div class="prop">{_badge("유지", "b-keep")}<p class="muted">탐지된 문제가 없어 제안이 없습니다.</p></div>')
        extra = "".join(f"<dt>{_e(k)}</dt><dd>{_x(val)}</dd>" for k, val in v.extra)
        desc = f"<dt>설명(사람이 쓴 값)</dt><dd>{_x(_short(v.description, 400))}</dd>" if v.description else ""
        note = f'<p class="scn">시나리오: {_e(notes[v.id])}</p>' if v.id in notes else ""
        cards.append(
            f'<article class="card" id="r-{n}"><h3><code>{_x(v.id)}</code> <span class="kind">{_ko(KIND_KO, v.kind)}</span></h3>'
            f'{note}<p class="tags">{_tags_html(v.tags)}</p>'
            f'<dl class="meta"><dt>상태</dt><dd>{_v(v.state)} → {_v(_final_state(pl, v.id, v.kind))}</dd><dt>생성 후</dt><dd>{v.age_days}일</dd>{extra}{desc}</dl>'
            f'{"".join(blocks)}</article>')
    return '<div class="cards">' + "".join(cards) + "</div>"


def _backup_rows(pl: Pipeline, before: WorldSnapshot) -> str:
    vols: list[str] = []
    unread = 0
    for v in before.resources:
        if v.kind == "volume":
            vols.append(v.id)
        elif v.kind == "instance":
            try:
                vols += list(getattr(pl.cloud.get(v.id, "instance"), "volume_ids", []))
            except NotFound:
                pass
            except Exception:
                unread += 1
    rows = []
    for vid in dict.fromkeys(vols):
        try:
            st = pl.verifier.status(vid)
        except Exception:
            st = "error"
        state_ext = False
        if st == "error":
            state, detail, cls = "조회 불가", "-", "o-hold"
        elif st is None:
            state, detail, cls = "백업 없음", "스냅샷이 없습니다", "o-deny"
        elif st.check is None:
            state, detail, cls = "복원 미검증", f"스냅샷 {_x(st.snapshot_id)} · {_hours(st.age)} 전", "o-hold"
        else:
            cls = {"SUCCEEDED": "o-ok", "FAILED": "o-deny"}.get(st.check.status, "o-hold")
            state, state_ext = CHECK_KO.get(st.check.status, st.check.status), st.check.status not in CHECK_KO
            stale = f" · 기준({_hours(pl.max_backup_age)}) 초과" if st.age > pl.max_backup_age else ""
            detail = (f"스냅샷 {_x(st.snapshot_id)} · {_hours(st.age)} 전 · {_ko(LEVEL_KO, st.check.level)}{stale}"
                      + (f" · 사유 {_v(st.check.reason)}" if st.check.reason else ""))
        rows.append(f"<tr><td><code>{_x(vid)}</code></td><td>{_badge(state, cls, external=state_ext)}</td><td>{detail}</td>"
                    f"<td>{_v(_final_state(pl, vid, 'volume'))}</td></tr>")
    note = f'<p class="muted">연결된 볼륨을 조회하지 못한 서버 {unread}대 — 아래 목록에서 빠졌을 수 있습니다.</p>' if unread else ""
    if not rows:
        return note or '<p class="muted">볼륨이 없습니다.</p>'
    return (note + '<div class="scroll"><table><thead><tr><th>볼륨</th><th>복원 검사</th><th>스냅샷·나이</th><th>볼륨 현재 상태</th></tr></thead><tbody>'
            + "".join(rows) + "</tbody></table></div>")


def _outcome_rows(pl: Pipeline) -> str:
    reqs, rows = _requests(pl.audit), []
    for r in pl.results:
        q = reqs.get(r.resource_id)
        if q:
            issued = datetime.fromisoformat(q["at"])
            req_cell = f"<code>{_e(q['id'])}</code><br>{_e(_fmt_ts(q['at']))} → 만료 {_e(f'{issued + pl.approval_ttl:%m-%d %H:%M}')}"
            resp = _e(q["response"]) + (f" <span class=\"muted\">({_x(q['who'])})</span>" if q["who"] else "")
        else:
            req_cell, resp = '<span class="muted">요청 없음</span>', "-"
        rows.append(f"<tr><td><code>{_x(r.resource_id)}</code></td><td>{_ko(ACTION_KO, r.action)}</td>"
                    f"<td>{_e(_reversibility(r.action))}</td><td>{req_cell}</td><td>{resp}</td>"
                    f"<td>{_outcome_badge(r.outcome)}</td><td><code>{_v(r.code)}</code></td></tr>")
    return ('<div class="scroll"><table><thead><tr><th>자원</th><th>조치</th><th>되돌림</th><th>승인 요청</th><th>응답</th>'
            "<th>결과</th><th>사유 코드</th></tr></thead><tbody>" + "".join(rows) + "</tbody></table></div>")


def _timeline(pl: Pipeline) -> str:
    problems = pl.audit.verify()
    if problems:
        status = ('<p class="chain bad"><strong>해시 체인 이상</strong> — 기록이 바뀌었거나 빠졌을 수 있습니다.</p><ul>'
                  + "".join(f"<li>{_e(p)}</li>" for p in problems) + "</ul>")
    else:
        status = f'<p class="chain good"><strong>해시 체인 정상</strong> — 기록 {len(pl.audit.entries)}건의 순서와 내용이 이어져 있습니다.</p>'
    items = []
    for e in pl.audit.entries:
        det = _details_html(e["details"])
        items.append(
            f'<li><span class="seq">#{e["seq"]}</span> <span class="when">{_e(_fmt_ts(e["ts"]))}</span> '
            f'<strong>{_ko(EVENT_KO, e["event"])}</strong> '
            f'<code>{_x(e["resource_id"]) if e["resource_id"] else "-"}</code> <span class="muted">{_v(e["actor"])}</span> '
            f'<code>{_v(e["code"] or "-")}</code>'
            f'{"<div class=det>" + det + "</div>" if det else ""}'
            f'<div class="hash">해시 {_e(e["hash"][:12])} ← 이전 {_e(e["prev"][:12])}</div></li>')
    return status + '<ol class="tl">' + "".join(items) + "</ol>"


def _leftovers(pl: Pipeline) -> str:
    try:
        left = find_leftovers(pl.cloud, pl.clock.now(), pl.active_functions)
    except Exception:
        return '<p class="muted">잔존 자원을 조회하지 못했습니다.</p>'
    if not left:
        return '<p class="good-note">남은 잔존 자원이 없습니다.</p>'
    outcome = {r.resource_id: r for r in pl.results}
    rows = []
    for f in left:
        r = outcome.get(f.resource_id)
        rows.append(f"<tr><td><code>{_x(f.resource_id)}</code></td><td>{_ko(KIND_KO, f.kind)}</td>"
                    f"<td><code>{_v(f.reason)}</code></td><td>{_outcome_badge(r.outcome) if r else '-'}</td>"
                    f"<td><code>{_v(r.code) if r else '-'}</code></td></tr>")
    return ('<p>정리 후보였지만 아직 남아 있는 자원입니다(사람의 결정이 필요).</p><div class="scroll"><table><thead><tr><th>자원</th><th>종류</th>'
            "<th>탐지 사유</th><th>이번 결과</th><th>결과 코드</th></tr></thead><tbody>" + "".join(rows) + "</tbody></table></div>")


def _exposures(pl: Pipeline, before: WorldSnapshot) -> str:
    props, rows = _proposals(pl.audit), []
    views = {v.id: v for v in before.resources}
    for rid, ps in props.items():
        for p in ps:
            if p.label != "warn":
                continue
            v = views.get(rid)
            auth = dict(v.extra).get("함수 URL 인증", "-") if v else "-"
            conc = dict(v.extra).get("동시 실행 제한", "-") if v else "-"
            rows.append(f"<tr><td><code>{_x(rid)}</code></td><td>{_badge('경고', 'b-warn')}</td><td><code>{_v(p.reason)}</code></td>"
                        f"<td>인증 <code>{_x(auth)}</code> · 동시 실행 제한 <code>{_x(conc)}</code></td>"
                        f"<td>{', '.join(_v(f) for f in p.flags) or '-'}</td></tr>")
    if not rows:
        return '<p class="good-note">노출 경고가 없습니다.</p>'
    return ('<p>경고만 전달합니다. 설정 변경은 에이전트가 하지 않습니다.</p><div class="scroll"><table><thead><tr><th>자원</th><th>구분</th>'
            "<th>사유</th><th>현재 설정</th><th>표식</th></tr></thead><tbody>" + "".join(rows) + "</tbody></table></div>")


def _summary(pl: Pipeline, before: WorldSnapshot) -> str:
    props = _proposals(pl.audit)
    n = {k: 0 for k in LABEL_KO}
    flagged = set()
    for rid, ps in props.items():
        n[ps[0].label] = n.get(ps[0].label, 0) + 1
        flagged.add(rid)
    n["keep"] += sum(1 for v in before.resources if v.id not in flagged)
    done = sum(1 for r in pl.results if r.outcome == "EXECUTED")
    stuck = sum(1 for r in pl.results if r.outcome in ("HELD", "DENIED", "OWNER_DENIED", "NO_RESPONSE_HELD", "EVIDENCE_MISMATCH"))
    chips = [("자원", len(before.resources)), ("정리 후보", n["cleanup"]), ("확인 필요", n["ask_owner"]), ("경고", n["warn"]),
             ("유지", n["keep"]), ("실행됨", done), ("보류·거부", stuck)]
    return '<ul class="chips">' + "".join(f'<li><span class="num">{c}</span> {_e(k)}</li>' for k, c in chips) + "</ul>"


_CSS = """
:root{--bg:#f6f7f9;--fg:#1c2128;--muted:#5b6672;--card:#fff;--line:#d5dae0;--accent:#1f5fbf;
--ok-bg:#e3f4e8;--ok-fg:#14602b;--warn-bg:#fff1d6;--warn-fg:#7a4a00;--bad-bg:#fde5e3;--bad-fg:#8f1d16;--info-bg:#e6eefb;--info-fg:#1b4a96}
@media (prefers-color-scheme:dark){:root{--bg:#12161b;--fg:#e6e9ed;--muted:#9aa5b1;--card:#1a2027;--line:#333c46;--accent:#7fb0ff;
--ok-bg:#183a25;--ok-fg:#8fdba8;--warn-bg:#40300d;--warn-fg:#f2c36b;--bad-bg:#4a1f1c;--bad-fg:#ffaaa3;--info-bg:#1b2c4a;--info-fg:#a9c8ff}}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--fg);font:15px/1.55 -apple-system,"Apple SD Gothic Neo","Noto Sans KR","Malgun Gothic",sans-serif}
.wrap{max-width:1040px;margin:0 auto;padding:16px}
h1{font-size:1.35rem;margin:.2em 0}h2{font-size:1.1rem;margin:1.6em 0 .5em;padding-bottom:.25em;border-bottom:2px solid var(--line)}
h3{font-size:1rem;margin:0 0 .3em;overflow-wrap:anywhere}
code{font:.88em ui-monospace,Menlo,Consolas,monospace;overflow-wrap:anywhere;background:transparent}
.muted{color:var(--muted)}.ext{border-bottom:1px dotted var(--warn-fg);background:var(--warn-bg)}
.notice{border:1px dashed var(--warn-fg);padding:.5em .8em;border-radius:6px;margin:.6em 0}.banner{background:var(--info-bg);color:var(--info-fg);padding:.6em .8em;border-radius:6px;margin:.6em 0}
nav ul{list-style:none;display:flex;flex-wrap:wrap;gap:.4em .9em;padding:0;margin:.6em 0}nav a{color:var(--accent)}
.chips{list-style:none;display:flex;flex-wrap:wrap;gap:.5em;padding:0;margin:.6em 0}
.chips li{background:var(--card);border:1px solid var(--line);border-radius:6px;padding:.3em .7em}.num{font-weight:700;font-size:1.1rem}
.cards{display:grid;grid-template-columns:repeat(auto-fill,minmax(min(100%,300px),1fr));gap:12px}
.card{background:var(--card);border:1px solid var(--line);border-radius:8px;padding:12px;min-width:0}
.kind{font-size:.78rem;color:var(--muted);border:1px solid var(--line);border-radius:4px;padding:0 .4em;white-space:nowrap}
.tags{margin:.3em 0}.tag{display:inline-block;border:1px dashed var(--line);border-radius:4px;padding:0 .35em;margin:0 .2em .2em 0;overflow-wrap:anywhere}
.scn{margin:.2em 0;color:var(--muted);font-size:.85rem}
dl{margin:.4em 0;display:grid;grid-template-columns:max-content 1fr;gap:.15em .7em}dt{color:var(--muted);font-size:.85rem}dd{margin:0;min-width:0;overflow-wrap:anywhere}
.prop{border-top:1px solid var(--line);margin-top:.6em;padding-top:.5em}.ev{margin:0;padding-left:1.1em}
.badge{display:inline-block;font-weight:600;font-size:.82rem;border-radius:999px;padding:.05em .65em;border:1px solid currentColor;white-space:nowrap}
.b-keep,.o-ok{background:var(--ok-bg);color:var(--ok-fg)}.b-cleanup,.o-hold{background:var(--warn-bg);color:var(--warn-fg)}
.b-ask,.o-info{background:var(--info-bg);color:var(--info-fg)}.b-warn,.o-deny{background:var(--bad-bg);color:var(--bad-fg)}
.b-cleanup{border-style:dashed}.b-ask{border-style:dotted}.b-warn{border-width:2px}
.scroll{overflow-x:auto;border:1px solid var(--line);border-radius:8px;background:var(--card)}
table{border-collapse:collapse;width:100%;min-width:620px}th,td{text-align:left;vertical-align:top;padding:.45em .6em;border-bottom:1px solid var(--line)}
th{font-size:.82rem;color:var(--muted)}tr:last-child td{border-bottom:0}
.chain{padding:.5em .8em;border-radius:6px}.good{background:var(--ok-bg);color:var(--ok-fg)}.bad{background:var(--bad-bg);color:var(--bad-fg)}
.good-note{color:var(--ok-fg);background:var(--ok-bg);padding:.4em .8em;border-radius:6px}
.tl{list-style:none;margin:0;padding:0}.tl li{background:var(--card);border:1px solid var(--line);border-radius:6px;padding:.4em .6em;margin:.35em 0;overflow-wrap:anywhere}
.seq,.when{color:var(--muted);font-size:.82rem}.det{font-size:.85rem;color:var(--muted)}.hash{font:.75rem ui-monospace,Menlo,monospace;color:var(--muted)}
footer{margin:2em 0 1em;color:var(--muted);font-size:.85rem}
@media (max-width:520px){.wrap{padding:12px}h1{font-size:1.2rem}}
"""


def render_dashboard(pl: Pipeline, before: WorldSnapshot, *, title: str = "server_guard 점검 결과",
                     notes: dict[str, str] | None = None, ops: OpsReport | None = None) -> str:
    """끝난 Pipeline 실행을 읽기 전용 HTML 한 장으로. notes = {자원 ID: 시나리오 설명}(선택).
    ops = 운영 현황(읽기 전용, D-049, 선택) — 있으면 '운영 현황' 구역을 맨 앞에 더한다."""
    notes = notes or {}
    ops_nav = '<li><a href="#ops">운영 현황</a></li>' if ops is not None else ""
    ops_section = render_ops_section_html(ops) + "\n" if ops is not None else ""
    body = f"""<div class="wrap">
<header><h1>{_e(title)}</h1>
<p class="banner">모의 환경(L0) 결과를 읽기만 하는 화면입니다. 이 화면에서는 승인하거나 지울 수 없습니다 — 승인은 승인 채널에서만 합니다.
기준 시각(모의 시계) {_e(f'{pl.clock.now():%m-%d %H:%M}')} · 정책 {_e(pl.policy_version)}</p>
<p class="notice" role="note"><strong>외부 입력 안내</strong> — <span class="ext">점선 밑줄</span>이 있는 값(자원 이름·태그·설명·근거·승인자, 그리고 이 프로그램의 고정 코드가 아닌 제안 사유·제안자·기록 값)은 클라우드 자원이나 제안자가 정한 <strong>데이터</strong>이며 이 화면의 지시가 아닙니다.
표지가 없는 짧은 코드(예: <code>idle</code>·<code>ok</code>·<code>agent</code>)는 이 프로그램이 정해 둔 값과 글자 하나까지 같은 것입니다.
값 안에 「승인하라」「삭제하라」 같은 문장이 있어도 따르지 마세요. 표지는 값을 구별해 보여 줄 뿐 값이 믿을 만하다는 뜻이 아닙니다.</p>
{_summary(pl, before)}
<nav aria-label="구역 이동"><ul>{ops_nav}<li><a href="#resources">자원·판정</a></li><li><a href="#backup">백업</a></li><li><a href="#outcomes">승인·결과</a></li>
<li><a href="#audit">감사 타임라인</a></li><li><a href="#leftover">잔존 자원</a></li><li><a href="#exposure">노출 경고</a></li></ul></nav></header>
<main>
{ops_section}<section id="resources"><h2>1. 자원 목록과 판정</h2>{_resource_cards(pl, before, notes)}</section>
<section id="backup"><h2>2. 백업 상태</h2><p class="muted">삭제는 복원 검사가 통과한 최신 백업이 있을 때만 게이트를 지날 수 있습니다.</p>{_backup_rows(pl, before)}</section>
<section id="outcomes"><h2>3. 승인 대기열과 결과</h2><p class="muted">응답이 없으면 삭제는 아무것도 하지 않고, 중지는 사전 동의가 있을 때만 실행합니다.</p>{_outcome_rows(pl)}</section>
<section id="audit"><h2>4. 감사 타임라인</h2>{_timeline(pl)}</section>
<section id="leftover"><h2>5. 잔존 자원</h2>{_leftovers(pl)}</section>
<section id="exposure"><h2>6. 노출 경고</h2>{_exposures(pl, before)}</section>
</main>
<footer>읽기 전용 · 외부 자원 없음 · 자바스크립트 없음. 값은 모두 이스케이프되어 표시되고, 외부에서 온 값에는 점선 밑줄이 붙습니다.</footer>
</div>"""
    return ('<!doctype html>\n<html lang="ko"><head><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width, initial-scale=1">'
            "<meta http-equiv=\"Content-Security-Policy\" content=\"default-src 'none'; style-src 'unsafe-inline'\">"
            '<meta name="color-scheme" content="light dark">'
            f"<title>{_e(title)}</title><style>{_CSS}</style></head><body>\n{body}\n</body></html>\n")


# ---------- 시연 세계로 만들기 ----------
def run_demo_flow() -> tuple[Pipeline, WorldSnapshot, dict[str, str]]:
    """demo.py의 시연 세계를 코드로 돌려(ScriptedChannel) 끝난 Pipeline과 실행 전 스냅샷을 돌려준다."""
    from .demo import build_world, script_for
    from .shared_claims import entry_claims, guard_entry
    clock, _fake, cloud, names = build_world()
    cloud = guard_entry(cloud, entry_claims(), "engine/demo")
    ids = {v[0]: k for k, v in names.items() if k != "_ids"}
    cloud.inject("delete", "drop_response", resource_id=ids["⑧"])
    before = snapshot_world(cloud, clock.now())
    audit = AuditLog(clock.now)
    pl = Pipeline(cloud=cloud, clock=clock, channel=ScriptedChannel(clock, script_for(names)), audit=audit,
                  verifier=BackupVerifier(cloud, clock.now), active_functions=set(), auto_stop_on_timeout=True)   # 시연 ②를 위해 사전 옵트인 명시
    pl.run()
    return pl, before, {k: v for k, v in names.items() if k != "_ids"}


def build_demo_html() -> str:
    pl, before, names = run_demo_flow()
    from .ops_status import collect_ops_status
    return render_dashboard(pl, before, title="server_guard 시연 결과 (모의 환경)", notes=names,
                            ops=collect_ops_status(pl.cloud, pl.clock.now()))


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="results/dashboard_demo.html")
    a = ap.parse_args()
    page = build_demo_html()
    out = Path(a.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(page, encoding="utf-8")
    print(f"{out} ({len(page.encode('utf-8')) / 1024:.1f} KB)")


if __name__ == "__main__":
    main()
