"""복구 대조 규칙(설계 3-5) — 허가의 상태·되돌림 표시와 **같은 요청 ID의 의도 기록 항목**으로 「무엇을 해야 하는가」를 도출하는 순수 함수.
규칙 표의 **모든 칸**에 규칙이 있어야 한다(빠진 칸이 있으면 이 시험이 실패한다). 저장 지점별 종료 시험(X1~Z4)과 시작 순서(①→②→③)는 `execute_permit`·`resume`이 생기는 1-b의 몫이다 —
여기서는 그 시험이 기대할 **판정 표**를 먼저 고정한다. 의도 기록의 단계 이름은 `executor.IntentLog`가 쓰는 것과 같다(이 모듈은 `executor`를 가져오지 않으므로 문자열로 받는다)."""
from __future__ import annotations

import itertools

import pytest

from server_guard.permit import PermitState, ReconcileAction, reconcile_action

A = ReconcileAction
PHASES = [None, "intent", "closing", "closed", "resolving", "recovering", "done"]       # None = 같은 요청 ID 항목이 없다


def act(state, marked, phase, dispatched):
    return reconcile_action(state, retry_marked=marked, intent_phase=phase, dispatched=dispatched)


# 문서 3-5 「대조 규칙 표」: (의도 기록 항목, 호출 표시) → (표시 없음, 표시 있음)
CONFIRMED_TABLE = {
    (None, False): (A.CLAIM_THEN_ABORT, A.REVERT),
    ("intent", False): (A.CLOSE_THEN_ABORT, A.RELEASE_THEN_REVERT),
    ("intent", True): (A.MARK_UNKNOWN, A.RELEASE_THEN_REVERT),
    ("closing", False): (A.ABORT, A.ABORT),
    ("closed", False): (A.ABORT, A.ABORT),
    ("closed", True): (A.SETTLE_DONE, A.SETTLE_DONE),
    ("resolving", True): (A.MARK_UNKNOWN, A.KEEP),
    ("recovering", True): (A.MARK_UNKNOWN, A.KEEP),
    ("done", True): (A.SETTLE_DONE, A.SETTLE_DONE),
    ("done", False): (A.SETTLE_DONE, A.SETTLE_DONE),
}


@pytest.mark.parametrize("cell", sorted(CONFIRMED_TABLE, key=str))
def test_the_confirmed_permit_rules_match_the_documented_table(cell):
    phase, dispatched = cell
    unmarked, marked = CONFIRMED_TABLE[cell]
    assert act(PermitState.CONFIRMED, False, phase, dispatched) is unmarked
    assert act(PermitState.CONFIRMED, True, phase, dispatched) is marked


@pytest.mark.parametrize("phase,dispatched,marked", list(itertools.product(PHASES, [False, True], [False, True])))
def test_every_cell_of_the_product_has_a_rule(phase, dispatched, marked):
    """곱 전체 열거: 의도 기록의 모든 단계 × 호출 표시 유무 × 되돌림 표시 유무에서 함수는 항상 규칙(또는 명시적 불일치)을 돌려준다."""
    for state in PermitState:
        assert isinstance(act(state, marked, phase, dispatched), ReconcileAction)


def test_combinations_the_table_does_not_list_fail_closed_as_inconsistent():
    """표에 없는 칸(예: 닫는 중인데 호출 표시가 있다, 모르는 단계)은 상태를 바꾸지 않고 불일치로 올린다 — 어느 쪽으로도 추측해 열지 않는다."""
    assert act(PermitState.CONFIRMED, False, "closing", True) is A.INCONSISTENT
    assert act(PermitState.CONFIRMED, True, "closing", True) is A.INCONSISTENT
    assert act(PermitState.CONFIRMED, False, None, True) is A.INCONSISTENT          # 항목이 없는데 호출 표시가 있다는 말은 모순
    for marked in (False, True):
        assert act(PermitState.CONFIRMED, marked, "weird", False) is A.INCONSISTENT
        assert act(PermitState.CONFIRMED, marked, "weird", True) is A.INCONSISTENT
        assert act(PermitState.UNKNOWN, marked, "weird", True) is A.INCONSISTENT


def test_a_marked_permit_with_a_closed_or_closing_intent_is_never_reverted():
    """되돌려도 같은 요청 ID는 `claim`이 거부한다(소진) — 되돌리면 같은 승인이 영원히 막힌 발급됨으로 남는다."""
    for phase in ("closing", "closed"):
        for dispatched in (False, True):
            assert act(PermitState.CONFIRMED, True, phase, dispatched) not in (A.REVERT, A.RELEASE_THEN_REVERT)


def test_an_unflagged_open_intent_is_never_left_for_resume_when_the_mark_is_present():
    """3-5 시작 순서의 이유: 표시 있는 허가는 `resume`이 열린 의도를 닫기 **전에** 처리돼야 한다 — 표가 되돌림(release→revert)을 가리킨다."""
    assert act(PermitState.CONFIRMED, True, "intent", False) is A.RELEASE_THEN_REVERT          # Y5


def test_an_unknown_result_permit_ends_only_by_the_rows_that_end_it():
    for dispatched in (False, True):
        for marked in (False, True):
            assert act(PermitState.UNKNOWN, marked, "done", dispatched) is A.RESOLVE_DONE
    for marked in (False, True):
        assert act(PermitState.UNKNOWN, marked, "closed", True) is A.RESOLVE_DONE              # 사람 해제가 결과를 확정
        assert act(PermitState.UNKNOWN, marked, "closed", False) is A.INCONSISTENT             # 문서 예: 결과 불명인데 호출 표시 없는 closed
        for phase in ("resolving", "recovering"):
            assert act(PermitState.UNKNOWN, marked, phase, True) is A.KEEP
        assert act(PermitState.UNKNOWN, marked, "intent", True) is A.KEEP
        assert act(PermitState.UNKNOWN, marked, "intent", False) is A.INCONSISTENT
        assert act(PermitState.UNKNOWN, marked, "closing", False) is A.INCONSISTENT
        assert act(PermitState.UNKNOWN, marked, None, False) is A.INCONSISTENT


@pytest.mark.parametrize("state", [PermitState.ISSUED, PermitState.DONE, PermitState.ABORTED_BEFORE_CALL, PermitState.EXPIRED])
def test_states_that_need_no_recovery_are_left_alone(state):
    for phase, dispatched, marked in itertools.product(PHASES, [False, True], [False, True]):
        assert act(state, marked, phase, dispatched) is A.NOTHING


def test_the_reserved_deleting_state_is_kept_blocked():
    for phase, dispatched, marked in itertools.product(PHASES, [False, True], [False, True]):
        assert act(PermitState.DELETING, marked, phase, dispatched) is A.KEEP               # 쓰지 않는 예약 칸 — 5단계가 규칙을 정하기 전에는 건드리지 않는다


# 3-5 「저장 지점 열거」 중 판정만으로 확인되는 행: 재시작 때 만나는 (허가 / 의도 / 표시) → 첫 동작
@pytest.mark.parametrize("row,args,expected", [
    ("X1", (PermitState.CONFIRMED, False, None, False), A.CLAIM_THEN_ABORT),
    ("X2", (PermitState.CONFIRMED, False, "intent", False), A.CLOSE_THEN_ABORT),
    ("X3", (PermitState.CONFIRMED, False, "intent", True), A.MARK_UNKNOWN),
    ("X6", (PermitState.CONFIRMED, False, "done", True), A.SETTLE_DONE),
    ("Y1", (PermitState.CONFIRMED, True, "intent", True), A.RELEASE_THEN_REVERT),
    ("Y2", (PermitState.CONFIRMED, True, None, False), A.REVERT),
    ("Y3", (PermitState.ISSUED, False, None, False), A.NOTHING),
    ("Y4", (PermitState.CONFIRMED, False, "intent", True), A.MARK_UNKNOWN),
    ("Y5", (PermitState.CONFIRMED, True, "intent", False), A.RELEASE_THEN_REVERT),
    ("Y6", (PermitState.CONFIRMED, True, None, False), A.REVERT),
    ("Z2", (PermitState.CONFIRMED, False, "closing", False), A.ABORT),
    ("Z3", (PermitState.ABORTED_BEFORE_CALL, False, "closing", False), A.NOTHING),
    ("Z4", (PermitState.ABORTED_BEFORE_CALL, False, "closed", False), A.NOTHING),
])
def test_the_documented_crash_rows_derive_the_documented_first_action(row, args, expected):
    state, marked, phase, dispatched = args
    assert act(state, marked, phase, dispatched) is expected, row
