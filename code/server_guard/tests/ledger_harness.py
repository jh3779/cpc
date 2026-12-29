"""원장(감사 기록) 쓰기 실패 시험의 공용 도구 — D-123 ⑩ ㉢(`test_ledger_write_failure.py`·`test_ledger_write_failure_mcp.py`).
pytest·conftest를 부르지 않는다(lg_cns 환경의 러너도 이 파일을 쓴다)."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable

from server_guard.audit import AuditLog

CHANGES = ("stop", "start", "set_tag", "create_snapshot", "start_restore_check", "create_db_snapshot", "start_db_restore_check",
           "delete", "create", "set_log_retention", "lock_snapshot")
PRE_EVENTS = ("approval_issued", "intent")          # + 허용(ALLOW) 판정의 `gate_decision`


@dataclass
class Trace:
    """원장 쓰기(성공·실패)와 변경 호출을 한 줄에 순서대로 적는다."""
    rows: list[tuple[str, str, str, dict[str, Any]]] = field(default_factory=list)   # (종류 rec|fail|call, 이벤트·메서드, 대상, 내용)
    armed_at: int = 0

    def calls(self, since: int = 0) -> list[tuple[str, str]]:
        return [(m, t) for kind, m, t, _ in self.rows[since:] if kind == "call"]


class LedgerDown(AuditLog):
    """`arm(k)` 뒤 k번째 쓰기부터 모두 실패한다(원장에 닿지 못함). `once`면 k번째 쓰기 **하나만** 실패하고 그 뒤는 다시 쓰인다(일시적 실패 뒤 회복).
    저장하지 못한 기록은 남기지 않는다(`FileAuditLog`와 같다). `after_record`(선택)는 기록이 저장된 직후 불린다 — 기록과 호출 사이에 바깥 상태가 바뀌는 경우를 만든다."""

    def __init__(self, now: Callable[..., Any], trace: Trace, once: bool = False) -> None:
        super().__init__(now)
        self.trace, self.fail_from, self.seen, self.once = trace, None, 0, once
        self.after_record: Callable[[str, dict[str, Any]], None] | None = None

    def arm(self, k: int | None) -> None:
        self.fail_from, self.seen, self.trace.armed_at = k, 0, len(self.trace.rows)

    def append(self, event: str, **kw: Any) -> dict:
        self.seen += 1
        rid = kw.get("resource_id", "")
        if self.fail_from is not None and (self.seen == self.fail_from if self.once else self.seen >= self.fail_from):
            self.trace.rows.append(("fail", event, rid, {}))
            raise OSError("ledger unavailable")
        row = super().append(event, **kw)
        self.trace.rows.append(("rec", event, rid, {"code": kw.get("code", ""), **dict(kw.get("details") or {})}))
        if self.after_record is not None:
            self.after_record(event, kw)
        return row


class Traced:
    """클라우드 앞에 끼워 변경 호출을 원장 쓰기와 같은 줄에 적는다. 읽기는 그대로 넘긴다."""

    def __init__(self, inner: Any, trace: Trace) -> None:
        self._inner, self._trace = inner, trace

    def __getattr__(self, name: str) -> Any:
        attr = getattr(self._inner, name)
        if name not in CHANGES:
            return attr

        def call(*args: Any, **kw: Any) -> Any:
            self._trace.rows.append(("call", name, target_of(name, args, kw), {}))
            return attr(*args, **kw)
        return call


def target_of(method: str, args: tuple, kw: dict) -> str:
    if method == "create":                          # 생성은 사양의 계획 ID가 대상이다(호출 전 기록은 그 계획의 허용 판정)
        spec = args[0] if args else kw["spec"]
        return str(spec.tags.get("provision-id", ""))
    return str(args[0] if args else next(iter(kw.values()), ""))


@dataclass
class Run:
    trace: Trace
    audit: LedgerDown


def sweep(scenario: Callable[..., Run], once: bool = False) -> tuple[Run, list[tuple[int, Run]]]:
    """실패 없는 실행 하나와, 그 실행이 쓴 원장 기록 수 + 1까지 모든 실패 지점의 실행을 돌려준다(`once`면 그 지점의 쓰기 하나만 실패)."""
    clean = scenario(None, once=once)
    writes = sum(1 for kind, *_ in clean.trace.rows[clean.trace.armed_at:] if kind == "rec")
    assert writes > 0 and clean.trace.calls(clean.trace.armed_at), "시나리오가 원장 쓰기와 변경 호출을 모두 해야 시험이 뜻이 있다"
    return clean, [(k, scenario(k, once=once)) for k in range(1, writes + 2)]


def attempt(fn: Callable[[], Any], errors: tuple[type[BaseException], ...] = (OSError,)) -> None:
    """한 번 해 보고 원장 실패(등)로 멈추면 **한 번 더** 한다 — 일시적 실패 뒤 운영자·에이전트가 다시 시도하는 경우.
    원장이 계속 끊겨 있으면 다시 해도 같은 곳에서 멈춘다."""
    for _ in range(2):
        try:
            fn()
            return
        except errors:
            continue


def is_pre_record(row: tuple[str, str, str, dict[str, Any]] | None, events: tuple[str, ...] = PRE_EVENTS) -> bool:
    """호출 전 기록인가: 승인 발급·의도, 또는 허용(ALLOW) 판정."""
    return row is not None and (row[1] in events or (row[1] == "gate_decision" and str(row[3].get("verdict", "")).upper() == "ALLOW"))


def _pre_kinds(rows: list[tuple[str, str, str, dict[str, Any]]], i: int, target: str) -> frozenset[str]:
    """i번째 줄(호출) 앞에 저장된, 그 대상에 대한 호출 전 기록의 종류."""
    return frozenset("gate_decision" if r[1] == "gate_decision" else r[1] for r in rows[:i] if r[0] == "rec" and r[2] == target and is_pre_record(r))


def weaker_calls(clean: Run, run: Run) -> list[tuple[str, str, list[str], list[str]]]:
    """정상 실행보다 **적은** 호출 전 기록으로 나간 호출. 정상 실행에 없던 호출은 바로 앞 기록이 호출 전 기록이어야 한다.
    일시적 실패 뒤 다시 시도해도 승인 기록 없이 실행되는 경로(상태만 바뀌고 기록은 실패)를 잡는다."""
    want: dict[tuple[str, str], frozenset[str]] = {}
    for i, (kind, method, target, _) in enumerate(clean.trace.rows):
        if kind == "call":
            want.setdefault((method, target), _pre_kinds(clean.trace.rows, i, target))
    bad = []
    for i, (kind, method, target, _) in enumerate(run.trace.rows):
        if kind != "call":
            continue
        got = _pre_kinds(run.trace.rows, i, target)
        need = want.get((method, target))
        if need is None:
            last = next((r for r in reversed(run.trace.rows[:i]) if r[0] == "rec" and r[2] == target), None)
            if not is_pre_record(last):
                bad.append((method, target, sorted(got), ["<바로 앞 호출 전 기록>"]))
        elif not need <= got:
            bad.append((method, target, sorted(got), sorted(need)))
    return bad
