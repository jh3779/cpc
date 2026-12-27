"""운영 현황(읽기 전용, D-049) — 범위 안 자원의 상태·마지막 활동·방치 후보·만료일을 한 번에 보여 준다.

- **읽기만 한다**: 클라우드에는 `list_inventory`만 부른다. 생성·중지·삭제·태그 변경은 하지 않는다.
- **종류별로 따로 조회한다**: 한 종류의 조회가 실패해도 다른 종류의 결과를 버리지 않는다(#58 R04와 같은 이유).
- **조회가 실패하면 "없다"가 아니라 "확인하지 못했다"로 표시한다**(fail-closed). 활동 신호가 없는 서버도 "활동 없음"이 아니라 "알 수 없음"이다.
  어댑터가 태그를 읽지 않는 종류(`TAGS_NOT_READ`, 실제 AWS의 로그 그룹)는 범위를 판단할 수 없어 "범위 밖"이 아니라 "확인하지 못함"으로 표시한다.
- 방치 후보는 `detectors.find_idle_instances`를 그대로 쓴다(규칙을 따로 만들지 않는다). 방치 기준 12시간은 시험용 값이며 현장 근거가 없다.
- 알림·비용 추정·장애 원인 분석·성능 최적화·트래픽 관리·Discord 봇은 포함하지 않는다(D-049).
- 같은 입력이면 같은 출력(`now`를 호출자가 넣는다).
- 「먼저 볼 것(주의)」은 위 표시(`flags`)를 사유별로 다시 묶은 것이다 — 판정을 새로 하지 않고, 표시 문구는 `ATTENTION_KO`·`describe_attention`에만 둔다.

실행(모의 환경): PYTHONPATH=src python -m server_guard.ops_status
다른 클라우드를 읽으려면 `collect_ops_status(cloud, now)`에 `CloudPort`를 넘긴다. 실제 AWS는 읽기 권한이 있는 자격과 소유자 승인(DEC-006)이 있을 때만,
소유자가 직접 실행한다(이 모듈은 실제 AWS 실행 경로를 따로 두지 않는다).
"""
from __future__ import annotations

import argparse
import html
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from enum import Enum
from typing import Any

from .detectors import find_idle_instances
from .expiry_day import expiry_day
from .model import DbInstance, LogGroup
from .port import CloudError
from .tag_keys import responsible_of

OPS_KINDS = ("instance", "volume", "log_group", "role", "db_instance")  # DB는 요청 시 조회해 권한이 없으면 종류 단위로 확인 불가를 남긴다
IDLE_FOR = timedelta(hours=12)                                 # 시험용 값 — 근거 없음(PLAN 11절)
EXPIRING_WITHIN = timedelta(days=2)

# 표시 순서(위쪽일수록 먼저 봐야 한다)와 한국어 이름
_FLAG_ORDER = ("expired", "idle_candidate", "expiring_soon", "activity_unknown", "idle_unchecked", "bad_expiry_tag", "no_expiry_tag",
               "retention_unset", "keep")
FLAG_KO = {
    "expired": "만료 지남", "idle_candidate": "방치 후보", "expiring_soon": "만료 임박", "activity_unknown": "활동 알 수 없음",
    "idle_unchecked": "방치 판정 못 함", "bad_expiry_tag": "만료 태그 형식 오류", "no_expiry_tag": "만료일 없음",
    "retention_unset": "보존 기간 미설정", "keep": "보존 표시(keep)",
}
KIND_KO = {"instance": "서버", "volume": "디스크", "log_group": "로그 그룹", "role": "IAM 역할", "db_instance": "DB"}
_IDLE_DETECTOR = "idle_detector"                               # `unchecked`에서 종류 대신 쓰는 이름(방치 판정의 조회)
_TAGS_NOT_READ = "TagsNotRead"


class AttentionCode(str, Enum):
    """「먼저 볼 것」의 사유."""
    EXPIRED = "expired"
    EXPIRING_SOON = "expiring_soon"
    IDLE_CANDIDATE = "idle_candidate"
    UNCHECKED = "unchecked"
    RETENTION_UNSET = "retention_unset"


class UncheckedCause(str, Enum):
    """「확인하지 못함」의 이유."""
    READ_FAILED = "read_failed"                 # 조회 실패
    TAGS_NOT_READ = "tags_not_read"             # 어댑터가 이 종류의 태그를 읽지 않아 범위를 판단하지 못함
    NO_ACTIVITY_SIGNAL = "no_activity_signal"   # 실행 중인데 활동 신호가 없음
    BAD_EXPIRY_TAG = "bad_expiry_tag"           # 만료 태그를 날짜로 읽지 못함


# 사유의 순서는 여기 한 곳에서만 정한다(급한 것부터).
# 만료 지남: 소유자가 정한 기한이 이미 지났다 — 근거가 가장 확실하다.
# 만료 임박: 같은 기한이 곧 온다 — 시간이 정해져 있다.
# 방치 후보: 12시간 기준이 시험용 값이라 근거가 만료보다 약하다.
# 확인하지 못함: 문제의 근거가 아니라 판단할 수 없다는 뜻이다 — 「주의 없음」으로 숨기지 않을 뿐 문제가 확인된 것보다 뒤에 둔다.
# 보존 기간 미설정: 로그가 천천히 쌓이는 것으로 기한이 없다.
ATTENTION_ORDER: tuple[AttentionCode, ...] = (
    AttentionCode.EXPIRED, AttentionCode.EXPIRING_SOON, AttentionCode.IDLE_CANDIDATE, AttentionCode.UNCHECKED, AttentionCode.RETENTION_UNSET,
)
ATTENTION_KO = {
    AttentionCode.EXPIRED: "만료 지남", AttentionCode.EXPIRING_SOON: "만료 임박", AttentionCode.IDLE_CANDIDATE: "방치 후보",
    AttentionCode.UNCHECKED: "확인하지 못함", AttentionCode.RETENTION_UNSET: "보존 기간 미설정(로그가 계속 쌓임)",
}
UNCHECKED_CAUSE_KO = {
    UncheckedCause.READ_FAILED: "조회 실패", UncheckedCause.TAGS_NOT_READ: "태그를 읽지 않는 종류(범위를 판단하지 못함)",
    UncheckedCause.NO_ACTIVITY_SIGNAL: "활동 신호 없음(권한 거부와 데이터 없음을 구분하지 못함)",
    UncheckedCause.BAD_EXPIRY_TAG: "만료 태그를 날짜로 읽지 못함",
}
# 표시 → 주의 사유. 여기 없는 표시(만료일 없음·keep)는 주의가 아니다 — 태그가 없는 것은 읽기 실패가 아니고, keep은 소유자의 보존 표시다.
_ATTENTION_OF_FLAG: dict[str, tuple[AttentionCode, UncheckedCause | None]] = {
    "expired": (AttentionCode.EXPIRED, None),
    "expiring_soon": (AttentionCode.EXPIRING_SOON, None),
    "idle_candidate": (AttentionCode.IDLE_CANDIDATE, None),
    "activity_unknown": (AttentionCode.UNCHECKED, UncheckedCause.NO_ACTIVITY_SIGNAL),
    "idle_unchecked": (AttentionCode.UNCHECKED, UncheckedCause.READ_FAILED),
    "bad_expiry_tag": (AttentionCode.UNCHECKED, UncheckedCause.BAD_EXPIRY_TAG),
    "retention_unset": (AttentionCode.RETENTION_UNSET, None),
}


@dataclass(frozen=True)
class OpsItem:
    id: str
    kind: str
    state: str
    age_days: int
    owner: str
    purpose: str
    last_activity_at: datetime | None       # 서버만 의미가 있다(없으면 None = 알 수 없음)
    idle_hours: int | None                  # 마지막 활동으로부터 지난 시간(내림), 알 수 없으면 None
    expires: date | None
    days_left: int | None                   # 만료일까지 남은 일수(오늘이 만료일이면 0, 지났으면 음수)
    flags: tuple[str, ...]
    allocated_storage_gb: int | None = None  # DB의 설정 용량만 표시하며 실제 사용량을 뜻하지 않는다


@dataclass(frozen=True)
class AttentionReason:
    code: AttentionCode
    days_left: int | None = None                # 만료 지남·만료 임박
    idle_hours: int | None = None               # 방치 후보
    cause: UncheckedCause | None = None         # 확인하지 못함
    error: str | None = None                    # 조회 실패의 예외 이름(원문에는 계정 번호가 있을 수 있어 이름만)


@dataclass(frozen=True)
class AttentionEntry:
    target: str                                 # 자원 ID. 종류 전체를 읽지 못했으면 종류 이름
    kind: str
    whole_kind: bool
    reasons: tuple[AttentionReason, ...]


@dataclass(frozen=True)
class OpsReport:
    taken_at: datetime
    scope: tuple[str, str]
    idle_for: timedelta
    expiring_within: timedelta
    items: tuple[OpsItem, ...]
    unchecked: tuple[tuple[str, str], ...]  # (종류 또는 "idle_detector", 실패 이유) — 확인하지 못한 것
    out_of_scope: int                       # 범위 밖(예: env≠test)이라 표시하지 않은 자원 수
    attention: tuple[AttentionEntry, ...] = ()   # 먼저 볼 것 — 급한 것부터(`ATTENTION_ORDER`)

    def counts(self) -> dict[str, int]:
        c = {"items": len(self.items), "unchecked": len(self.unchecked), "out_of_scope": self.out_of_scope}
        for f in _FLAG_ORDER:
            c[f] = sum(1 for i in self.items if f in i.flags)
        return c

    def attention_counts(self) -> dict[str, int]:
        """먼저 볼 것의 전체 건수와 사유별 건수(한 건에 사유가 여럿이면 사유마다 센다)."""
        c = {"total": len(self.attention)}
        for code in ATTENTION_ORDER:
            c[code.value] = sum(1 for e in self.attention if any(r.code is code for r in e.reasons))
        return c


def _parse_expiry(raw: str | None) -> tuple[date | None, bool]:
    """(만료일, 형식 오류 여부). 태그가 없으면 (None, False), 읽을 수 없으면 (None, True)."""
    if raw is None:
        return None, False
    try:
        return date.fromisoformat(raw), False
    except ValueError:
        return None, True


def _item_attention(item: OpsItem, idle_error: str | None) -> AttentionEntry | None:
    reasons: list[AttentionReason] = []
    for flag in item.flags:
        if flag not in _ATTENTION_OF_FLAG:
            continue
        code, cause = _ATTENTION_OF_FLAG[flag]
        reasons.append(AttentionReason(
            code, cause=cause,
            days_left=item.days_left if code in (AttentionCode.EXPIRED, AttentionCode.EXPIRING_SOON) else None,
            idle_hours=item.idle_hours if code is AttentionCode.IDLE_CANDIDATE else None,
            error=idle_error if flag == "idle_unchecked" else None))
    return AttentionEntry(item.id, item.kind, False, _ordered_reasons(reasons)) if reasons else None


def _kind_attention(kind: str, why: str) -> AttentionEntry:
    cause_name = why.split("(")[0]
    reason = (AttentionReason(AttentionCode.UNCHECKED, cause=UncheckedCause.TAGS_NOT_READ) if cause_name == _TAGS_NOT_READ
              else AttentionReason(AttentionCode.UNCHECKED, cause=UncheckedCause.READ_FAILED, error=cause_name))
    return AttentionEntry(kind, kind, True, (reason,))


def _ordered_reasons(reasons: list[AttentionReason]) -> tuple[AttentionReason, ...]:
    return tuple(sorted(reasons, key=lambda r: (ATTENTION_ORDER.index(r.code), r.cause.value if r.cause else "")))


def _attention_sort_key(entry: AttentionEntry) -> tuple[int, int, str, str]:
    """가장 급한 사유 → 같은 사유면 남은 일수가 적은 것 → 종류 → 대상 이름(같은 입력이면 같은 순서)."""
    first = entry.reasons[0]
    return ATTENTION_ORDER.index(first.code), first.days_left or 0, entry.kind, entry.target


def build_attention(items: tuple[OpsItem, ...], unchecked: tuple[tuple[str, str], ...]) -> tuple[AttentionEntry, ...]:
    """표시(`flags`)와 확인하지 못한 종류로 「먼저 볼 것」을 만든다. 읽지 못한 종류는 「주의 없음」이 아니라 종류 단위 「확인하지 못함」이다."""
    idle_error = next((why for kind, why in unchecked if kind == _IDLE_DETECTOR), None)
    entries = [e for e in (_item_attention(i, idle_error) for i in items) if e is not None]
    entries += [_kind_attention(kind, why) for kind, why in unchecked if kind != _IDLE_DETECTOR]
    return tuple(sorted(entries, key=_attention_sort_key))


def describe_attention(reason: AttentionReason, idle_for: timedelta) -> str:
    """사유 한 건의 설명 문구(남은 일수·시험용 기준·확인하지 못한 이유)."""
    if reason.code is AttentionCode.EXPIRED:
        return f"{-(reason.days_left or 0)}일 지남"
    if reason.code is AttentionCode.EXPIRING_SOON:
        return f"남은 {reason.days_left}일"
    if reason.code is AttentionCode.IDLE_CANDIDATE:
        return f"마지막 활동 {reason.idle_hours}시간 전 · 방치 기준 {int(idle_for.total_seconds() // 3600)}시간은 시험용 값(현장 근거 없음)"
    if reason.code is AttentionCode.RETENTION_UNSET:
        return "보존 기간이 없어 로그가 지워지지 않음"
    why = UNCHECKED_CAUSE_KO[reason.cause] if reason.cause else ATTENTION_KO[reason.code]
    return f"{why}({reason.error})" if reason.error else why


def collect_ops_status(
    cloud: Any, now: datetime, *, scope: tuple[str, str] = ("env", "test"),
    plan_id: str | None = None, idle_for: timedelta = IDLE_FOR, expiring_within: timedelta = EXPIRING_WITHIN,
    kinds: tuple[str, ...] = OPS_KINDS,
) -> OpsReport:
    items: list[OpsItem] = []
    unchecked: list[tuple[str, str]] = []
    out_of_scope = 0
    tags_not_read = getattr(cloud, "TAGS_NOT_READ", frozenset())       # 어댑터가 태그를 읽지 않는 종류(실제 AWS의 로그 그룹 등 — `boto3_cloud.py`)
    for kind in kinds:
        if kind in tags_not_read:
            unchecked.append((kind, f"{_TAGS_NOT_READ}(이 어댑터는 이 종류의 태그를 읽지 않아 범위를 판단하지 못함)"))   # 읽지 못한 태그를 "범위 밖"으로 읽지 않는다
            continue
        try:
            resources = cloud.list_inventory([kind])
        except CloudError as exc:
            unchecked.append((kind, type(exc).__name__))        # 이 종류는 "없다"가 아니라 "확인하지 못했다"
            continue
        idle_ids: set[str] = set()
        idle_known = True
        if kind == "instance":
            try:
                idle_ids = {f.resource_id for f in find_idle_instances(cloud, now, idle_for, scope)}
            except CloudError as exc:
                idle_known = False
                unchecked.append((_IDLE_DETECTOR, type(exc).__name__))
        for r in resources:
            # 다른 계획은 제외 건수나 경고에도 나타내지 않는다.
            if plan_id is not None and (not plan_id or r.tags.get("provision-id") != plan_id
                                        or r.tags.get("env") != "test"):
                continue
            if r.tags.get(scope[0]) != scope[1]:
                out_of_scope += 1                                # 범위 밖은 보여 주지 않는다(개수만)
                continue
            flags: list[str] = []
            last = getattr(r, "last_activity_at", None)
            idle_hours: int | None = None
            if kind == "instance":
                if last is not None:
                    idle_hours = max(0, int((now - last).total_seconds() // 3600))
                if getattr(r, "state", "") == "running" and last is None:
                    flags.append("activity_unknown")             # 활동 신호가 없으면 "활동 없음"으로 읽지 않는다
                if idle_known and r.id in idle_ids:
                    flags.append("idle_candidate")
                if not idle_known and getattr(r, "state", "") == "running":
                    flags.append("idle_unchecked")               # 방치 판정을 못 한 실행 중 서버를 「이상 없음」으로 보이지 않는다
                if r.tags.get("keep") == "true":
                    flags.append("keep")
            if isinstance(r, LogGroup) and r.retention_days is None:
                flags.append("retention_unset")
            expires, bad = _parse_expiry(r.tags.get("expires"))
            days_left: int | None = None
            if bad:
                flags.append("bad_expiry_tag")
            elif expires is None:
                flags.append("no_expiry_tag")
            else:
                days_left = (expires - expiry_day(now)).days
                if days_left < 0:
                    flags.append("expired")
                elif timedelta(days=days_left) <= expiring_within:
                    flags.append("expiring_soon")
            items.append(OpsItem(
                id=r.id, kind=kind, state=str(getattr(r, "state", "") or "존재"), age_days=max(0, (now - r.created_at).days),
                owner=responsible_of(r.tags) or "-", purpose=r.tags.get("purpose", "-"),
                last_activity_at=last, idle_hours=idle_hours, expires=expires, days_left=days_left,
                flags=tuple(f for f in _FLAG_ORDER if f in flags),
                allocated_storage_gb=r.allocated_storage_gb if isinstance(r, DbInstance) else None))
    ordered = tuple(sorted(items, key=lambda i: (min((_FLAG_ORDER.index(f) for f in i.flags if f != "keep"), default=len(_FLAG_ORDER)), i.kind, i.id)))
    return OpsReport(now, scope, idle_for, expiring_within, ordered, tuple(unchecked), out_of_scope, build_attention(ordered, tuple(unchecked)))


# ---------- 보여 주기 ----------
def _item_line(i: OpsItem) -> str:
    parts = [f"{i.id} ({KIND_KO.get(i.kind, i.kind)}, {i.state})"]
    if i.kind == "instance":
        parts.append(f"마지막 활동 {i.idle_hours}시간 전" if i.idle_hours is not None else "마지막 활동 알 수 없음(권한 거부 또는 데이터 없음)")
    if i.allocated_storage_gb is not None:
        parts.append(f"할당 저장 용량 {i.allocated_storage_gb} GB (실제 사용량 아님)")
    if i.expires is not None and i.days_left is not None:
        parts.append(f"만료 {i.expires:%m-%d}" + (f"(남은 {i.days_left}일)" if i.days_left >= 0 else f"({-i.days_left}일 지남)"))
    parts.append(f"소유자 {i.owner}")
    shown = [FLAG_KO[f] for f in i.flags if f != "keep"]
    if len(shown) > 1:                                          # 한 자원에 표시가 여럿이면 모두 적는다(요약 개수와 줄이 어긋나 보이지 않게)
        parts.append("표시: " + ", ".join(shown))
    if "keep" in i.flags:
        parts.append(FLAG_KO["keep"])
    return " · ".join(parts)


def render_ops_text(report: OpsReport) -> str:
    c = report.counts()
    h = int(report.idle_for.total_seconds() // 3600)
    lines = [
        f"운영 현황(읽기 전용) — 기준 시각 {report.taken_at:%Y-%m-%d %H:%M} · 범위 {report.scope[0]}={report.scope[1]} · "
        f"방치 기준 {h}시간(시험용 값) · 만료 임박 {report.expiring_within.days}일 이내",
        f"요약: 자원 {c['items']}개 · 만료 지남 {c['expired']} · 방치 후보 {c['idle_candidate']} · 만료 임박 {c['expiring_soon']} · "
        f"활동 알 수 없음 {c['activity_unknown']} · 확인하지 못한 항목 {c['unchecked']}",
    ]
    for f in _FLAG_ORDER:
        group = [i for i in report.items if (f in i.flags) and not any(g in i.flags for g in _FLAG_ORDER[:_FLAG_ORDER.index(f)] if g != "keep")]
        if not group or f == "keep":
            continue
        lines.append(f"[{FLAG_KO[f]}] {len(group)}개")
        lines += [f"  - {_item_line(i)}" for i in group]
    ok = [i for i in report.items if not any(f != "keep" for f in i.flags)]
    if ok:
        lines.append(f"[이상 없음] {len(ok)}개")
        lines += [f"  - {_item_line(i)}" for i in ok]
    if report.unchecked:
        lines.append("[확인하지 못한 것] 아래는 \"없다\"가 아니라 \"확인하지 못했다\"입니다.")
        lines += [f"  - {k}: {why}" for k, why in report.unchecked]
    if report.out_of_scope:
        lines.append(f"범위 밖({report.scope[0]}≠{report.scope[1]}) 자원 {report.out_of_scope}개는 표시하지 않습니다.")
    lines.append("※ 이 보고서는 읽기만 하며 자원을 바꾸지 않습니다. 방치 기준은 시험용 값이고, 알림·비용 추정은 하지 않습니다.")
    lines.append("※ 마지막 활동을 알 수 없는 서버는 CloudWatch 조회 거부와 데이터 없음을 구분하지 못합니다(`boto3_cloud.py` `_last_activity`가 둘 다 None을 돌려줌, 구분은 후속).")
    return "\n".join(lines) + "\n"


def external(v: Any) -> str:
    """클라우드 자원·제안자·채널이 정한 값(이름·태그·설명·사유·근거·승인자)을 화면에 낼 때의 **외부 입력 표지**.
    이스케이프한 값을 `<span class="ext">`로 감싼다 — 점선 밑줄로 「데이터이며 지시가 아님」을 구별한다(대시보드 CSS가 모양을 정한다).
    우리가 쓴 정적 문구에는 쓰지 않는다. 표지는 보여 주기일 뿐 값을 믿게 만들지 않는다(B-6)."""
    return f'<span class="ext">{html.escape(str(v), quote=True)}</span>'


def render_ops_section_html(report: OpsReport) -> str:
    """대시보드에 넣는 구역 한 개(`<section id="ops">`). 모든 값은 html.escape를 거치고, 외부에서 온 값은 `external` 표지를 단다."""
    e = html.escape
    x = external
    c = report.counts()
    rows = []
    for i in report.items:
        flags = ", ".join(FLAG_KO[f] for f in i.flags) or "이상 없음"
        act = (f"{i.idle_hours}시간 전" if i.idle_hours is not None else "알 수 없음(권한 거부 또는 데이터 없음)") if i.kind == "instance" else "-"
        exp = (f"{i.expires:%m-%d}(남은 {i.days_left}일)" if (i.days_left or 0) >= 0 else f"{i.expires:%m-%d}({-(i.days_left or 0)}일 지남)") if i.expires else "-"
        rows.append(f"<tr><td>{x(i.id)}</td><td>{e(KIND_KO.get(i.kind, i.kind))}</td><td>{x(i.state)}</td><td>{e(act)}</td>"
                    f"<td>{e(exp)}</td><td>{x(i.owner)}</td><td>{e(flags)}</td></tr>")
    table = ("<table><thead><tr><th>자원</th><th>종류</th><th>상태</th><th>마지막 활동</th><th>만료</th><th>소유자</th><th>표시</th></tr></thead>"
             f"<tbody>{''.join(rows)}</tbody></table>") if rows else "<p class=\"muted\">표시할 자원이 없습니다.</p>"
    miss = ""
    if report.unchecked:
        miss = ("<p class=\"banner\">확인하지 못한 항목이 있습니다 — 아래는 \"없다\"가 아니라 \"확인하지 못했다\"입니다: "
                + x(", ".join(f"{k}({why})" for k, why in report.unchecked)) + "</p>")
    h = int(report.idle_for.total_seconds() // 3600)
    return (f"<section id=\"ops\"><h2>운영 현황 (읽기 전용)</h2>"
            f"<p class=\"muted\">기준 시각 {e(f'{report.taken_at:%m-%d %H:%M}')} · 범위 {e(report.scope[0])}={e(report.scope[1])} · "
            f"방치 기준 {h}시간(시험용 값) · 자원 {c['items']}개 · 만료 지남 {c['expired']} · 방치 후보 {c['idle_candidate']} · 만료 임박 {c['expiring_soon']} · "
            f"범위 밖 {c['out_of_scope']}개는 표시하지 않음. 읽기만 하며 알림·비용 추정은 하지 않습니다.</p>{miss}{table}</section>")


# ---------- 모의 환경으로 보여 주기 ----------
def build_demo_world() -> tuple[Any, datetime]:
    """결정적인 작은 모의 세계(시계 고정). 방치·만료·알 수 없음·범위 밖이 한 번씩 나오게 만든다."""
    from .clock import SimClock
    from .fake_cloud import FakeCloud
    clock = SimClock()
    cloud = FakeCloud(clock)
    now = clock.now()
    D = timedelta
    def tags(owner: str, expires: date | None, **extra: str) -> dict[str, str]:
        t = {"env": "test", "owner": owner, "purpose": "demo"}
        if expires is not None:
            t["expires"] = expires.isoformat()
        t.update(extra)
        return t
    today = expiry_day(now)
    cloud.add_instance(tags=tags("alice", today + D(days=1)), age=D(days=3), last_activity_ago=D(hours=30))     # 방치 후보 + 만료 임박
    cloud.add_instance(tags=tags("bob", today + D(days=9)), age=D(days=2), last_activity_ago=D(hours=1))        # 이상 없음
    cloud.add_instance(tags=tags("carol", today + D(days=5)), age=D(days=1), last_activity_ago=None)            # 활동 알 수 없음
    cloud.add_db_instance("demo-db", engine="postgres", allocated_storage_gb=20,
                          tags=tags("dana", today + D(days=9)))                                                # 모의 DB 설정 용량
    cloud.add_volume(tags=tags("alice", today - D(days=1)), age=D(days=8))                                      # 만료 지남
    cloud.add_volume(tags={"env": "test", "owner": "dave"}, age=D(days=4))                                      # 만료일 없음
    cloud.add_instance(tags={"env": "prod", "owner": "ops"}, age=D(days=40), last_activity_ago=D(hours=2))      # 범위 밖
    return cloud, now


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description="운영 현황(읽기 전용) — 모의 환경 시연")
    ap.parse_args(argv)
    cloud, now = build_demo_world()
    print(render_ops_text(collect_ops_status(cloud, now)), end="")


if __name__ == "__main__":
    main()
