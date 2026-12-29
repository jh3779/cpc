"""허가 표(permit) — ⑤(결정)이 발급하고 ⑥(실행)이 삭제 호출 **직전에 한 번만** 확정하는 표와 그 저장소(WBS 1.3.3, 1단계).
설계: docs/02_technical-design/허가-표-1단계-상세설계-20261216.md (합의 미확인 — 소유자 결정 6건은 문서의 「권장」안으로 진행).

이 모듈은 **저장소와 규칙만** 가진다. 클라우드·게이트·실행기를 모르고 표준 라이브러리만 쓴다 — `gate`·`executor`가 이 모듈을 가져오므로 되돌아 가져오면 순환이 된다.
 * 표는 값이 아니라 **저장소의 기록**이 진짜다: `verify`는 넘겨받은 `Permit` 객체를 믿지 않고 `permit_id`로 저장소를 다시 읽어 모든 필드를 대조한다.
 * `confirm`은 한 잠금 안에서 모든 조건(상태·만료·같은 자원의 다른 표·세대 번호)을 확인하고 「실행 확정」으로 바꾼다. 성공한 호출자만 클라우드를 부를 수 있다.
 * 허용 전이는 3-5의 표가 전부이고, 표에 없는 전이는 어느 구현에서도 거부된다. 끝 상태(`끝남`·`호출 전 중단`·`만료됨`)는 어떤 함수도 바꾸지 못한다.
 * 저장하지 못하면 예외가 그대로 나간다 — 호출자는 클라우드를 부르지 않는다(실패-폐쇄). 파일을 읽을 수 없으면 `PermitStoreUnreadable`로 멈춘다.
시각은 모두 호출자가 넣는다(`gate`와 같음, 시간대가 있는 값만 받는다). 실제 AWS·GCP는 부르지 않는다."""
from __future__ import annotations

import contextlib
import json
import os
import tempfile
import threading
from abc import ABC, abstractmethod
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from enum import StrEnum
from pathlib import Path
from types import MappingProxyType
from typing import Any, Callable, Iterator, Mapping, TypeVar

try:
    import fcntl
except ImportError:                                               # pragma: no cover — 파일 잠금이 없는 환경(Windows). `DurableIntentLog`와 같은 제약
    fcntl = None  # type: ignore[assignment]


class PermitKind(StrEnum):
    GATE_PASS = "gate_pass"                                       # ⑤이 `ALLOW`일 때 발급(자원 하나)
    ROLLBACK_REVIEW = "rollback_review"                           # 배포 되돌리기 검토(자원 여럿, 4단계 — 1-a는 형식만)
    EXPIRY_SILENCE = "expiry_silence"                             # 만료 무응답(5단계 — 1-a는 형식과 세대 번호의 원시 동작만)


class PermitState(StrEnum):
    ISSUED = "issued"                                             # 발급됨
    CONFIRMED = "confirmed"                                       # 실행 확정 — 이 표를 가진 호출자 하나만 클라우드를 부를 수 있다
    DELETING = "deleting"                                         # 삭제 시작 — **칸만 예약**하고 1단계는 어떤 함수도 여기로 보내지 않는다(만료 무응답 표만 거칠 예정, 설계 3-2)
    DONE = "done"                                                 # 끝남
    UNKNOWN = "unknown"                                           # 결과 불명 — 호출이 나갔는지 모른다. 같은 자원의 새 확정을 계속 막는다
    ABORTED_BEFORE_CALL = "aborted_before_call"                   # 호출 전 중단
    EXPIRED = "expired"                                           # 만료됨


# 같은 자원에 대해 **다른 표**의 실행 확정을 막는 상태(불변 조건 8 — 표 종류가 달라도 막는다). 끝남·호출 전 중단·만료됨·발급됨은 막지 않는다.
HOLDING_STATES = frozenset({PermitState.CONFIRMED, PermitState.DELETING, PermitState.UNKNOWN})


# 삭제 상한(D-149 ③): 최근 24시간에 확정된 삭제가 이 수에 닿으면 새 확정을 거부한다. 올리는 설정은 없다(낮추기만).
DELETE_CAP = 10
DELETE_CAP_WINDOW = timedelta(hours=24)
# 이미 지웠거나 지웠을 수 있는 상태. `발급됨`·`만료됨`과, 거부돼 `발급됨`으로 돌아온 표는 세지 않는다.
# `호출 전 중단`도 센다: 의도 기록만 잃으면 복구가 이미 나간 호출도 이 상태로 닫는다(표만 보고는 구분하지 못한다).
DELETE_SPENT_STATES = HOLDING_STATES | {PermitState.DONE, PermitState.ABORTED_BEFORE_CALL}


class PermitCode(StrEnum):
    OK = "ok"
    NOT_ISSUED = "not_issued"                                     # 없거나 `발급됨`이 아니다
    EXPIRED = "expired"
    RESOURCE_BUSY = "resource_busy"
    GENERATION_CHANGED = "generation_changed"
    CLOCK_BACKWARDS = "clock_backwards"                           # 넘겨받은 시각이 발급 시각보다 이르다(설계 6절)
    PERMIT_ID_CONFLICT = "permit_id_conflict"                     # 같은 ID가 이미 다른 내용이거나 `발급됨`이 아니다(호환 껍데기는 `approval_reused`로 돌려준다)
    NOT_FOUND = "not_found"
    BAD_STATE = "bad_state"                                       # 허용 전이표에 없는 (함수 × 원래 상태)
    NOT_MARKED = "not_marked"                                     # 되돌림 표시가 없다
    NOT_EXPIRED = "not_expired"
    PERMIT_MISMATCH = "permit_mismatch"                           # 넘겨받은 객체가 저장소의 기록과 다르다(위조·낡은 객체)
    RESOURCE_MISMATCH = "resource_mismatch"
    ACTION_MISMATCH = "action_mismatch"
    DELETE_CAP_REACHED = "delete_cap_reached"                     # 최근 24시간 삭제가 상한에 닿았다. 표는 `발급됨` 그대로라 만료 전에 다시 할 수 있다


class PermitStoreUnreadable(ValueError):
    """허가 표 파일을 읽을 수 없다. 무시하고 새로 시작하면 이전 실행 확정 기록을 잃어 같은 삭제를 다시 부를 수 있으므로 **멈춘다**(사람이 확인한다)."""


# ------------------------------------------------------------------ 값
def _text(name: str, value: Any) -> str:
    if not isinstance(value, str) or not value:
        raise ValueError(f"{name}은(는) 비어 있지 않은 문자열이어야 한다")
    return value


def _aware(name: str, value: Any) -> datetime:
    if not isinstance(value, datetime) or value.utcoffset() is None:
        raise ValueError(f"{name}은(는) 시간대가 있는 시각이어야 한다")
    return value


def _freeze(value: Any) -> Any:
    """묶음 칸의 값을 바꿀 수 없는 형태로(사전 → 읽기 전용, 목록 → 튜플). JSON으로 되는 값만 허용한다."""
    if isinstance(value, Mapping):
        if not all(isinstance(k, str) for k in value):
            raise ValueError("묶음 칸의 키는 문자열이어야 한다")
        return MappingProxyType({k: _freeze(v) for k, v in value.items()})
    if isinstance(value, (list, tuple)):
        return tuple(_freeze(v) for v in value)
    if value is None or isinstance(value, (str, int, bool)):
        return value
    raise ValueError(f"묶음 칸에 넣을 수 없는 값: {type(value).__name__}")


def _thaw(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {k: _thaw(v) for k, v in value.items()}
    if isinstance(value, tuple):
        return [_thaw(v) for v in value]
    return value


_EXPIRY_BOUND_KEYS = frozenset({"expires_tag", "notice_record_id", "grace_until", "generation"})
_ROLLBACK_BOUND_KEYS = frozenset({"plan_id", "selected_resource_ids"})


def _check_bound(kind: "PermitKind", resource_ids: tuple[str, ...], bound: Mapping[str, Any]) -> None:
    """종류별 묶음 칸(설계 3-1)."""
    if kind is PermitKind.GATE_PASS:
        # 1-a의 빈 표도 읽되, 실행기는 승인 당시의 시각·대상 증거까지 묶인 표만 받는다.
        if bound and (not isinstance(bound, Mapping) or set(bound) != {"approved_at", "target_started_at", "target_tag_digest", "plan_digest"}
                      or not all(v is None or isinstance(v, str) for v in bound.values())):
            raise ValueError("게이트 통과 표의 승인 정보가 다르다")
    elif kind is PermitKind.ROLLBACK_REVIEW:
        if set(bound) != _ROLLBACK_BOUND_KEYS:
            raise ValueError(f"되돌리기 검토 표의 묶음 칸은 {sorted(_ROLLBACK_BOUND_KEYS)}이어야 한다")
        _text("plan_id", bound["plan_id"])
        selected = bound["selected_resource_ids"]
        if not isinstance(selected, tuple) or sorted(selected) != sorted(resource_ids):
            raise ValueError("고른 자원 ID 목록이 표의 자원 ID와 같아야 한다")
    else:
        if set(bound) != _EXPIRY_BOUND_KEYS:
            raise ValueError(f"만료 무응답 표의 묶음 칸은 {sorted(_EXPIRY_BOUND_KEYS)}이어야 한다")
        for key in ("expires_tag", "notice_record_id"):
            _text(key, bound[key])
        _aware("grace_until", _parse_time(_text("grace_until", bound["grace_until"])))
        _generation(bound["generation"])


def _generation(value: Any) -> int:
    if type(value) is not int or value < 0:                      # bool은 숫자가 아니다
        raise ValueError("세대 번호는 0 이상의 정수여야 한다")
    return value


def _parse_time(text: str) -> datetime:
    try:
        return datetime.fromisoformat(text)
    except ValueError as exc:
        raise ValueError(f"시각을 읽을 수 없다: {text!r}") from exc


@dataclass(frozen=True)
class Permit:
    """허가 표 한 장. 불변 값이다 — 쓰는 곳은 저장소뿐이고, 값이 같다고 믿지 않는다(`PermitStore.verify`)."""
    permit_id: str
    kind: PermitKind
    resource_ids: tuple[str, ...]                                 # 되돌리기 검토 표는 여러 자원, 나머지는 하나
    action: str
    request_id: str
    requester: str | None                                         # **1단계는 None(미상)을 허용**하고 승인자로 대신 채우지 않는다(설계 3-4)
    approver: str
    policy_version: str
    issued_at: datetime
    expires_at: datetime
    bound: Mapping[str, Any] = field(default_factory=dict)        # 종류별 묶음 칸 — 게이트 통과 표는 승인 당시의 증거

    def __post_init__(self) -> None:
        for name in ("permit_id", "action", "request_id", "approver", "policy_version"):
            _text(name, getattr(self, name))
        if self.requester is not None:
            _text("requester", self.requester)                    # 빈 문자열은 「미상」이 아니다
        object.__setattr__(self, "kind", PermitKind(self.kind))
        ids = tuple(self.resource_ids)
        if not ids or any(not isinstance(i, str) or not i for i in ids) or len(set(ids)) != len(ids):
            raise ValueError("resource_ids는 비어 있지 않고 겹치지 않는 문자열 목록이어야 한다")
        if self.kind is not PermitKind.ROLLBACK_REVIEW and len(ids) != 1:
            raise ValueError("이 종류의 표는 자원이 하나여야 한다")
        object.__setattr__(self, "resource_ids", ids)
        if _aware("issued_at", self.issued_at) >= _aware("expires_at", self.expires_at):
            raise ValueError("만료 시각은 발급 시각보다 늦어야 한다")
        bound = _freeze(self.bound)
        _check_bound(self.kind, ids, bound)
        object.__setattr__(self, "bound", bound)

    def identity(self) -> tuple[Any, ...]:
        """같은 신원인가를 가르는 필드(`issued_at`만 뺀다 — 멱등 발급은 처음 값을 유지한다, 설계 3-4)."""
        return (self.permit_id, self.kind.value, self.resource_ids, self.action, self.request_id, self.requester, self.approver,
                self.policy_version, self.expires_at, json.dumps(_thaw(self.bound), sort_keys=True))

    def to_dict(self) -> dict[str, Any]:
        return {"permit_id": self.permit_id, "kind": self.kind.value, "resource_ids": list(self.resource_ids), "action": self.action,
                "request_id": self.request_id, "requester": self.requester, "approver": self.approver, "policy_version": self.policy_version,
                "issued_at": self.issued_at.isoformat(), "expires_at": self.expires_at.isoformat(), "bound": _thaw(self.bound)}

    @classmethod
    def from_dict(cls, data: Any) -> "Permit":
        keys = {"permit_id", "kind", "resource_ids", "action", "request_id", "requester", "approver", "policy_version", "issued_at", "expires_at", "bound"}
        if not isinstance(data, dict) or set(data) != keys:
            raise ValueError("허가 표 항목의 키가 다르다")
        if not isinstance(data["resource_ids"], list) or not isinstance(data["bound"], dict):
            raise ValueError("resource_ids는 목록, bound는 사전이어야 한다")
        return cls(permit_id=data["permit_id"], kind=data["kind"], resource_ids=tuple(data["resource_ids"]), action=data["action"],
                   request_id=data["request_id"], requester=data["requester"], approver=data["approver"], policy_version=data["policy_version"],
                   issued_at=_parse_time(_text("issued_at", data["issued_at"])), expires_at=_parse_time(_text("expires_at", data["expires_at"])),
                   bound=data["bound"])


@dataclass(frozen=True)
class PermitRecord:
    """저장소가 가진 허가의 **기록**. 상태·되돌림 표시·세대 번호는 표(`Permit`)가 아니라 여기에 있다."""
    permit: Permit
    state: PermitState
    retry_marked: bool = False                                    # 「삭제가 일어나지 않았음이 확실해 같은 승인으로 다시 시도할 수 있다」는 표시(3-5). 상태는 그대로 `실행 확정`
    generation: int = 0                                           # 만료 무응답 표의 현재 응답 세대(처음 값은 묶음 칸의 `generation`). 올리는 쪽은 5단계
    confirmed_by: str | None = None                               # 실행 확정한 서버의 의도 기록 번호. 공용 DB판만 채운다 — 파일판은 의도 기록과 같은 자리에 있어 가를 것이 없다

    def to_dict(self) -> dict[str, Any]:
        return {"permit": self.permit.to_dict(), "state": self.state.value, "retry_marked": self.retry_marked, "generation": self.generation}

    @classmethod
    def from_dict(cls, data: Any) -> "PermitRecord":
        if not isinstance(data, dict) or set(data) != {"permit", "state", "retry_marked", "generation"}:
            raise ValueError("허가 기록의 키가 다르다")
        state = PermitState(data["state"])
        if type(data["retry_marked"]) is not bool:
            raise ValueError("retry_marked는 true/false여야 한다")
        if data["retry_marked"] and state in (PermitState.ISSUED, PermitState.EXPIRED):
            raise ValueError("되돌림 표시는 실행 확정 이후의 기록에만 있을 수 있다")     # `revert`가 표시를 지우고, 만료는 표시 없는 발급됨에서만 온다
        return cls(Permit.from_dict(data["permit"]), state, data["retry_marked"], _generation(data["generation"]))


@dataclass(frozen=True)
class StoreResult:
    ok: bool
    code: PermitCode
    record: PermitRecord | None = None
    blocked_by: tuple[str, ...] = ()                              # `resource_busy`일 때 자원을 쥔 다른 표의 ID


def _ok(record: PermitRecord) -> StoreResult:
    return StoreResult(True, PermitCode.OK, record)


def _no(code: PermitCode, record: PermitRecord | None = None, blocked_by: tuple[str, ...] = ()) -> StoreResult:
    return StoreResult(False, code, record, blocked_by)


# ------------------------------------------------------------------ 규칙(저장소 구현이 같은 규칙을 쓴다 — 트랜잭션 안에서만 부른다)
Records = dict[str, PermitRecord]
Outcome = tuple[StoreResult, bool]                                # (결과, 바뀌었는가)


def _issue(recs: Records, permit: Permit) -> Outcome:
    cur = recs.get(permit.permit_id)
    if cur is None:
        gen = permit.bound["generation"] if permit.kind is PermitKind.EXPIRY_SILENCE else 0
        recs[permit.permit_id] = rec = PermitRecord(permit, PermitState.ISSUED, False, gen)
        return _ok(rec), True
    if cur.state is PermitState.ISSUED and cur.permit.identity() == permit.identity():
        return _ok(cur), False                                    # 같은 신원의 다시 발급 — 기존 표를 그대로(처음 `issued_at` 유지)
    return _no(PermitCode.PERMIT_ID_CONFLICT, cur), False         # 끝났거나 진행 중이거나 내용이 다른 같은 ID는 되살리지 않는다


def _deletes_in_window(recs: Records, now: datetime) -> int:
    """최근 24시간에 확정된 삭제 수. 확정 시각 칸이 없어 만료 시각으로 센다.

    확정은 만료 전에만 되므로 24시간 안에 확정된 표는 하나도 빠지지 않는다. 대신 승인 유효 시간만큼 더 오래 셀 수 있다(엄격한 쪽)."""
    since = now - DELETE_CAP_WINDOW
    return sum(len(r.permit.resource_ids) for r in recs.values()
               if r.permit.action == "delete" and r.state in DELETE_SPENT_STATES and r.permit.expires_at > since)


def _confirm(recs: Records, permit_id: str, now: datetime, bound_generation: int | None, delete_cap: int, unrecorded: int) -> Outcome:
    """설계 3-2의 조건을 **같은 잠금 안에서** 모두 본다. 순서: ① 상태 ② 만료 ③ 같은 자원의 다른 표 ④ 세대 번호 ⑤ 삭제 상한(D-149 ③)."""
    cur = recs.get(permit_id)
    if cur is None or cur.state is not PermitState.ISSUED:
        return _no(PermitCode.NOT_ISSUED, cur), False
    p = cur.permit
    if now < p.issued_at:                                         # 시계가 거꾸로 가면 만료된 표가 되살아날 수 있다(설계 6절)
        return _no(PermitCode.CLOCK_BACKWARDS, cur), False
    if now >= p.expires_at:
        recs[permit_id] = expired = replace(cur, state=PermitState.EXPIRED)          # 만료를 발견하면 저장한다(3-5 표의 `expire`)
        return _no(PermitCode.EXPIRED, expired), True
    mine = set(p.resource_ids)
    busy = tuple(sorted(o.permit.permit_id for o in recs.values()
                        if o.permit.permit_id != permit_id and o.state in HOLDING_STATES and mine & set(o.permit.resource_ids)))
    if busy:
        return _no(PermitCode.RESOURCE_BUSY, cur, busy), False
    if p.kind is PermitKind.EXPIRY_SILENCE and (type(bound_generation) is not int or bound_generation != cur.generation):
        return _no(PermitCode.GENERATION_CHANGED, cur), False
    if p.action == "delete" and _deletes_in_window(recs, now) + unrecorded + len(p.resource_ids) > delete_cap:
        return _no(PermitCode.DELETE_CAP_REACHED, cur), False
    recs[permit_id] = confirmed = replace(cur, state=PermitState.CONFIRMED)
    return _ok(confirmed), True


def _verify(recs: Records, permit: Permit, resource_ids: tuple[str, ...], action: str, now: datetime) -> Outcome:
    cur = recs.get(permit.permit_id)
    if cur is None or cur.state is not PermitState.ISSUED:
        return _no(PermitCode.NOT_ISSUED, cur), False
    if cur.permit != permit:                                      # 객체를 믿지 않는다 — 저장소의 기록과 모든 필드가 같아야 한다
        return _no(PermitCode.PERMIT_MISMATCH, cur), False
    if sorted(resource_ids) != sorted(cur.permit.resource_ids):
        return _no(PermitCode.RESOURCE_MISMATCH, cur), False
    if action != cur.permit.action:
        return _no(PermitCode.ACTION_MISMATCH, cur), False
    if now >= cur.permit.expires_at:
        return _no(PermitCode.EXPIRED, cur), False                # 기록은 `confirm`이 한다 — 읽기만
    return _ok(cur), False


def _step(recs: Records, permit_id: str, *, frm: PermitState, to: PermitState, marked: bool | None = None, set_mark: bool | None = None,
          not_marked_code: PermitCode = PermitCode.BAD_STATE) -> Outcome:
    """허용 전이표의 한 행: 지금 상태가 `frm`(그리고 표시가 `marked`)일 때만 `to`로 바꾼다. 아니면 아무것도 바꾸지 않는다."""
    cur = recs.get(permit_id)
    if cur is None:
        return _no(PermitCode.NOT_FOUND), False
    if cur.state is not frm:
        return _no(PermitCode.BAD_STATE, cur), False
    if marked is not None and cur.retry_marked is not marked:
        return _no(not_marked_code, cur), False
    recs[permit_id] = nxt = replace(cur, state=to, retry_marked=cur.retry_marked if set_mark is None else set_mark)
    return _ok(nxt), True


def _settle(recs: Records, permit_id: str, outcome: PermitState) -> Outcome:
    return _step(recs, permit_id, frm=PermitState.CONFIRMED, to=outcome)


def _bump(recs: Records, permit_id: str) -> Outcome:
    cur = recs.get(permit_id)
    if cur is None:
        return _no(PermitCode.NOT_FOUND), False
    if cur.state is not PermitState.ISSUED or cur.permit.kind is not PermitKind.EXPIRY_SILENCE:
        return _no(PermitCode.BAD_STATE, cur), False
    recs[permit_id] = nxt = replace(cur, generation=cur.generation + 1)
    return _ok(nxt), True


def _expire(recs: Records, permit_id: str, now: datetime) -> Outcome:
    cur = recs.get(permit_id)
    if cur is not None and cur.state is PermitState.ISSUED and now < cur.permit.expires_at:
        return _no(PermitCode.NOT_EXPIRED, cur), False            # 일찍 만료시켜 정상 표를 죽이지 못한다
    return _step(recs, permit_id, frm=PermitState.ISSUED, to=PermitState.EXPIRED)


# ------------------------------------------------------------------ 저장소 인터페이스
class PermitStore(ABC):
    """허가 표 저장소 — 같은 인터페이스를 메모리판·파일판이 구현하고, 서버형 DB는 같은 시험을 통과하는 새 구현으로 잇는다(설계 3-3, D-123 ⑩).
    모든 변경은 **조건부 갱신**이다: 함수마다 정해진 원래 상태에서만 성공하고 아니면 아무것도 바꾸지 않는다(3-5의 허용 전이 전체표).
    쓰는 함수(`issue_or_get`)는 ⑤(`gate.py`)와 배포 되돌리기 모듈만 가져올 수 있게 1-c의 가져오기 검사가 지킨다."""

    @abstractmethod
    def issue_or_get(self, permit: Permit) -> StoreResult:
        """멱등 발급(설계 3-4): ID가 없으면 만들고, 같은 ID가 `발급됨`이고 신원 필드가 모두 같으면 기존 것을 돌려준다(`issued_at`은 처음 값). 그 밖은 `permit_id_conflict`."""

    @abstractmethod
    def get(self, permit_id: str) -> PermitRecord | None: ...

    @abstractmethod
    def records(self) -> list[PermitRecord]:
        """모든 기록의 사본(`permit_id` 순). 복구 대조가 쓴다."""

    def held_elsewhere(self, record: PermitRecord) -> bool:
        """다른 서버가 실행을 쥔 허가인가. 복구는 이런 허가를 건드리지 않는다(K-97). 의도 기록과 함께 있는 저장소에는 없다."""
        return False

    @abstractmethod
    def verify(self, permit: Permit, *, resource_ids: tuple[str, ...], action: str, now: datetime) -> StoreResult:
        """⑥이 호출 직전에 하는 읽기 대조: 저장소의 `발급됨` 기록과 넘겨받은 객체·자원·동작이 모두 같고 만료 전인가. 아무것도 바꾸지 않는다."""

    @abstractmethod
    def confirm(self, permit_id: str, now: datetime, bound_generation: int | None = None, *,
                expected: Permit | None = None, delete_cap: int = DELETE_CAP, unrecorded: int = 0) -> StoreResult:
        """`발급됨` → `실행 확정`. 한 잠금 안에서 실행기가 대조한 표(expected)·상태·만료·같은 자원의 다른 표·(만료 무응답 표의) 세대 번호·삭제 상한을 모두 확인한다. 성공한 호출자만 클라우드를 부른다.
        `unrecorded`는 이 저장소에 기록이 없는 최근 삭제 수다(`IntentLog.deletes_without_permit`) — 상한에 더한다."""

    @abstractmethod
    def mark_retry(self, permit_id: str) -> StoreResult:
        """`실행 확정`(표시 없음) → 같은 상태에 되돌림 표시. **의도 기록을 `release`하기 전에** 먼저 저장한다(3-5)."""

    @abstractmethod
    def revert(self, permit_id: str) -> StoreResult:
        """`실행 확정`(표시 있음) → `발급됨`, 표시도 같은 갱신에서 지운다. 만료 시각은 그대로다."""

    @abstractmethod
    def settle(self, permit_id: str, outcome: PermitState) -> StoreResult:
        """`실행 확정` → `끝남`(`DONE`) 또는 `결과 불명`(`UNKNOWN`). 다른 결과는 `ValueError`."""

    @abstractmethod
    def resolve(self, permit_id: str) -> StoreResult:
        """복구 전용: `결과 불명` → `끝남`. 없으면 확정된 삭제도 자원을 영구히 막는다."""

    @abstractmethod
    def abort_before_call(self, permit_id: str) -> StoreResult:
        """복구 전용: `실행 확정` → `호출 전 중단`(의도 기록에서 같은 요청 ID를 먼저 선점한 뒤에만 부른다, 설계 3-3)."""

    @abstractmethod
    def expire(self, permit_id: str, now: datetime) -> StoreResult:
        """`발급됨` → `만료됨`. 만료 시각이 지났을 때만(`not_expired`)."""

    @abstractmethod
    def bump_generation(self, permit_id: str) -> StoreResult:
        """만료 무응답 표의 응답 세대 번호를 하나 올린다(`발급됨`일 때만). 원시 동작 — 이것을 부르는 응답 처리기는 5단계다."""


T = TypeVar("T")


class _MapStore(PermitStore):
    """기록 사전 위에서 규칙을 돌리는 공통 구현. 하위 클래스는 **트랜잭션**(`_transact`)만 정한다 — 잠금·읽기·저장이 거기에 있다."""

    @abstractmethod
    def _transact(self, fn: Callable[[Records], tuple[T, bool]], *, write: bool, counting: bool = False) -> T:
        """`fn(기록 사전)`을 한 번에 하나씩 돌린다. `fn`이 `(결과, 바뀌었나)`를 돌려주고 바뀌었을 때만 저장한다. 저장하지 못하면 예외가 그대로 나간다.
        `counting`은 `fn`이 다른 표의 수를 근거로 쓴다는 뜻이다 — 그 사이 다른 확정이 끼어들지 못하게 해야 한다."""

    def issue_or_get(self, permit: Permit) -> StoreResult:
        return self._transact(lambda r: _issue(r, permit), write=True)

    def get(self, permit_id: str) -> PermitRecord | None:
        return self._transact(lambda r: (r.get(permit_id), False), write=False)

    def records(self) -> list[PermitRecord]:
        return self._transact(lambda r: ([r[k] for k in sorted(r)], False), write=False)

    def verify(self, permit: Permit, *, resource_ids: tuple[str, ...], action: str, now: datetime) -> StoreResult:
        _aware("now", now)
        ids = tuple(resource_ids)
        return self._transact(lambda r: _verify(r, permit, ids, action, now), write=False)

    def confirm(self, permit_id: str, now: datetime, bound_generation: int | None = None, *,
                expected: Permit | None = None, delete_cap: int = DELETE_CAP, unrecorded: int = 0) -> StoreResult:
        _aware("now", now)
        if type(delete_cap) is not int or not 1 <= delete_cap <= DELETE_CAP or type(unrecorded) is not int or unrecorded < 0:
            raise ValueError(f"삭제 상한은 1~{DELETE_CAP}, 기록 없는 삭제 수는 0 이상이어야 한다")

        def checked(records: Records) -> Outcome:
            cur = records.get(permit_id)
            if expected is not None and cur is not None and cur.permit != expected:
                return _no(PermitCode.PERMIT_MISMATCH, cur), False
            return _confirm(records, permit_id, now, bound_generation, delete_cap, unrecorded)

        return self._transact(checked, write=True, counting=True)

    def mark_retry(self, permit_id: str) -> StoreResult:
        return self._transact(lambda r: _step(r, permit_id, frm=PermitState.CONFIRMED, to=PermitState.CONFIRMED, marked=False, set_mark=True), write=True)

    def revert(self, permit_id: str) -> StoreResult:
        return self._transact(lambda r: _step(r, permit_id, frm=PermitState.CONFIRMED, to=PermitState.ISSUED, marked=True, set_mark=False,
                                              not_marked_code=PermitCode.NOT_MARKED), write=True)

    def settle(self, permit_id: str, outcome: PermitState) -> StoreResult:
        if outcome not in (PermitState.DONE, PermitState.UNKNOWN):
            raise ValueError("정산 결과는 끝남 또는 결과 불명이어야 한다")
        return self._transact(lambda r: _settle(r, permit_id, outcome), write=True)

    def resolve(self, permit_id: str) -> StoreResult:
        return self._transact(lambda r: _step(r, permit_id, frm=PermitState.UNKNOWN, to=PermitState.DONE), write=True)

    def abort_before_call(self, permit_id: str) -> StoreResult:
        return self._transact(lambda r: _step(r, permit_id, frm=PermitState.CONFIRMED, to=PermitState.ABORTED_BEFORE_CALL), write=True)

    def expire(self, permit_id: str, now: datetime) -> StoreResult:
        _aware("now", now)
        return self._transact(lambda r: _expire(r, permit_id, now), write=True)

    def bump_generation(self, permit_id: str) -> StoreResult:
        return self._transact(lambda r: _bump(r, permit_id), write=True)


class MemoryPermitStore(_MapStore):
    """메모리판 — 프로세스 안의 잠금 하나로 직렬화한다. 재시작하면 사라지므로 시험·모의 환경용이다(운영은 파일판 이상)."""

    def __init__(self) -> None:
        self._records: Records = {}
        self._lock = threading.Lock()

    def _transact(self, fn: Callable[[Records], tuple[T, bool]], *, write: bool, counting: bool = False) -> T:
        with self._lock:
            result, _changed = fn(self._records)
            return result


class DurablePermitStore(_MapStore):
    """파일판 — `DurableIntentLog`와 같은 방식이다: 바꿀 때마다 파일 잠금(`<경로>.lock`, `flock`) 안에서 **최신 내용을 다시 읽고**, 임시 파일에 쓴 뒤
    `fsync` → `os.replace` → 디렉터리 `fsync`로 바꾼다(쓰다 죽어도 반쯤 쓰인 파일이 남지 않고, 전원이 나가도 확정이 사라지지 않는다).
    저장하지 못하면(`OSError` 등) 예외가 그대로 나가 **호출자는 클라우드를 부르지 않는다**. 읽을 수 없는 파일은 `PermitStoreUnreadable`로 멈춘다(빈 표로 읽지 않는다).
    여러 객체·프로세스가 같은 파일을 써도 서로 덮어쓰지 않는다 — 읽기도 공유 잠금 안에서 해서 쓰는 도중의 내용을 보지 않는다."""

    VERSION = 1

    def __init__(self, path: str | os.PathLike[str]) -> None:
        if fcntl is None:
            raise RuntimeError("파일 잠금(fcntl)을 지원하지 않는 환경에서는 DurablePermitStore를 쓸 수 없다")
        self.path = Path(path)
        self._lock_path = Path(str(path) + ".lock")
        self._transact(lambda r: (None, False), write=False)      # 열 때 한 번 읽어 본다 — 읽을 수 없는 파일이면 여기서 멈춘다

    @contextlib.contextmanager
    def _locked(self, exclusive: bool) -> Iterator[None]:
        fd = os.open(self._lock_path, os.O_CREAT | os.O_RDWR, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH)
            yield
        finally:
            os.close(fd)                                          # 닫으면 잠금이 풀린다

    def _load(self) -> Records:
        if not self.path.exists():
            return {}
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            if not isinstance(data, dict) or data.get("version") != self.VERSION or not isinstance(data.get("records"), list):
                raise ValueError("허가 표 파일의 모양이 다르다")
            recs: Records = {}
            for item in data["records"]:
                rec = PermitRecord.from_dict(item)
                if rec.permit.permit_id in recs:
                    raise ValueError("같은 허가 ID가 두 번 있다")
                recs[rec.permit.permit_id] = rec
            return recs
        except (OSError, ValueError, TypeError, KeyError) as exc:     # `PermitState(…)`·`PermitKind(…)`의 모르는 값도 ValueError
            raise PermitStoreUnreadable(f"허가 표 파일을 읽을 수 없다: {self.path}") from exc

    def _write(self, recs: Records) -> None:
        payload = {"version": self.VERSION, "records": [recs[k].to_dict() for k in sorted(recs)]}
        fd, tmp = tempfile.mkstemp(dir=self.path.parent, prefix=self.path.name + ".", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(payload, fh, ensure_ascii=False)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp, self.path)
            dfd = os.open(self.path.parent, os.O_RDONLY)          # 이름 바꾸기도 디스크에 남긴다
            try:
                os.fsync(dfd)
            finally:
                os.close(dfd)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass                                              # 이미 바뀐 뒤(디렉터리 fsync 실패)에는 임시 파일이 없다
            raise

    def _transact(self, fn: Callable[[Records], tuple[T, bool]], *, write: bool, counting: bool = False) -> T:
        with self._locked(write):
            recs = self._load()
            result, changed = fn(recs)
            if changed:
                self._write(recs)
            return result


# ------------------------------------------------------------------ 복구 대조 규칙(설계 3-5) — 순수 함수
class ReconcileAction(StrEnum):
    """재시작 때 허가 하나에 해야 할 **첫 동작**. 실행은 executor.resume이 한다(선점·`release`·`finish_close`는 의도 기록의 일이다)."""
    NOTHING = "nothing"                                           # 복구할 것 없음
    KEEP = "keep"                                                 # 건드리지 않는다 — 다른 복구·사람 해제가 끝난 뒤 다음 시작에 다시 대조
    CLAIM_THEN_ABORT = "claim_then_abort"                         # 의도 기록에서 같은 요청 ID를 먼저 선점한 뒤에만 `호출 전 중단`(3-3). 선점이 거부되면 허가를 건드리지 않는다
    CLOSE_THEN_ABORT = "close_then_abort"                         # `begin_close_unflagged` → `abort_before_call` → `finish_close`
    ABORT = "abort"                                               # 이미 닫히는 중·닫힌(호출 표시 없음) 의도 — `abort_before_call`
    MARK_UNKNOWN = "mark_unknown"                                 # `settle(UNKNOWN)` — 호출이 나갔는지 모른다
    SETTLE_DONE = "settle_done"                                   # `settle(DONE)`
    RESOLVE_DONE = "resolve_done"                                 # `resolve`(결과 불명 → 끝남)
    REVERT = "revert"                                             # `revert` → `발급됨`
    RELEASE_THEN_REVERT = "release_then_revert"                   # 조건부 `release`(의도가 `intent`일 때만) → `revert`
    INCONSISTENT = "inconsistent"                                 # 표에 없는 조합 — 상태를 바꾸지 않고 감사에 `permit_inconsistent`(실패-폐쇄)


def reconcile_action(state: PermitState, *, retry_marked: bool, intent_phase: str | None, dispatched: bool) -> ReconcileAction:
    """허가의 상태·되돌림 표시와 같은 요청 ID의 의도 기록 항목(`phase`, 호출 직전 표시 `dispatched`)으로 첫 동작을 도출한다.
    `intent_phase`는 `executor.IntentLog`의 단계 이름이고 항목이 없으면 None이다. 표에 없는 칸은 모두 `INCONSISTENT`다(추측해서 열거나 닫지 않는다)."""
    A = ReconcileAction
    phase = intent_phase
    if state is PermitState.UNKNOWN:                              # `결과 불명`은 끝남으로 가는 행만 적용한다(표시는 보지 않는다)
        if phase == "done" or (phase == "closed" and dispatched):
            return A.RESOLVE_DONE
        if phase in ("resolving", "recovering") or (phase == "intent" and dispatched):
            return A.KEEP
        return A.INCONSISTENT
    if state is PermitState.DELETING:
        return A.KEEP                                             # 예약 칸 — 5단계가 규칙을 정하기 전에는 건드리지 않는다
    if state is not PermitState.CONFIRMED:
        return A.NOTHING
    if phase is None:
        return A.INCONSISTENT if dispatched else (A.REVERT if retry_marked else A.CLAIM_THEN_ABORT)
    if phase == "intent":
        if retry_marked:
            return A.RELEASE_THEN_REVERT                          # 표시는 삭제가 없었음을 직접 본 뒤에만 저장하므로 믿는다
        return A.MARK_UNKNOWN if dispatched else A.CLOSE_THEN_ABORT
    if phase == "closing":
        return A.INCONSISTENT if dispatched else A.ABORT          # 닫는 중은 호출 표시 없는 의도에서만 온다. 같은 요청 ID는 소진 — 되돌려도 `claim`이 거부한다
    if phase == "closed":
        return A.SETTLE_DONE if dispatched else A.ABORT
    if phase in ("resolving", "recovering"):
        return A.KEEP if retry_marked else A.MARK_UNKNOWN
    if phase == "done":
        return A.SETTLE_DONE
    return A.INCONSISTENT
