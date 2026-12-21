"""허가 표(`permit.py`) 1단계 — 타입·저장소 규칙(메모리판·파일판 공통). 설계: docs/02_technical-design/허가-표-1단계-상세설계-20261216.md 3-1·3-2·3-5·4절.

불변 조건 → 시험(문서 4절, 번호는 그 표의 번호):
 1 표 없이·위조 객체로는 삭제 호출 0회      test_forged_or_unissued_permits_never_reach_the_cloud · test_verify_*
 2 표와 다른 자원·동작 거부                  test_a_call_that_differs_from_the_permit_never_reaches_the_cloud · test_verify_rejects_*
 3 같은 표는 한 번만(저장소 쪽)              test_a_permit_is_confirmed_only_once · (경쟁은 test_permit_durable.py)
 6 만료 무응답 표의 세대 번호(원시 동작)      test_expiry_silence_confirm_needs_the_current_generation
 8 같은 자원의 실행 확정은 하나              test_confirm_is_refused_while_another_permit_holds_the_resource · test_a_second_approval_for_one_resource_is_blocked_at_confirm
 (4·5·7은 1-c·2단계 몫 — 문서 5절 표)
허용 전이(3-5 표): test_the_transition_matrix_is_exactly_the_documented_one — (함수 × 원래 상태 × 되돌림 표시) 전체를 열거한다.
멱등 발급(3-4, 추가 시험 ⑨): test_issue_or_get_*.
모든 시험은 모의 시계·가짜 호출 계수기만 쓴다. 실제 AWS·GCP는 부르지 않는다."""
from __future__ import annotations

import dataclasses
from datetime import datetime, timedelta, timezone

import pytest

from permit_helpers import HOUR, T0, CallCounter, expiry_permit, gate_permit, make_store, reach, rollback_permit, run_gate
from server_guard.permit import DurablePermitStore, MemoryPermitStore, Permit, PermitKind, PermitState, PermitStore

STATES = list(PermitState)
MEMORY_STATES = [s for s in STATES if s is not PermitState.DELETING]            # 예약 칸은 파일을 직접 고쳐야 닿는다


@pytest.fixture(params=["memory", "durable"])
def kind(request):
    return request.param


@pytest.fixture
def store(kind, tmp_path):
    return make_store(kind, tmp_path)


# ------------------------------------------------------------------ 타입
def test_both_stores_implement_the_one_interface():
    assert issubclass(MemoryPermitStore, PermitStore) and issubclass(DurablePermitStore, PermitStore)
    with pytest.raises(TypeError):
        PermitStore()                                                           # 인터페이스는 직접 만들지 못한다


def test_the_reserved_deleting_state_exists_but_nothing_reaches_it():
    assert PermitState.DELETING.value == "deleting"
    assert {s.value for s in PermitState} == {"issued", "confirmed", "deleting", "done", "unknown", "aborted_before_call", "expired"}


@pytest.mark.parametrize("over", [
    {"issued_at": datetime(2026, 12, 21, 9, 0)},                                # 시간대 없는 시각은 비교가 어긋난다 — 거부
    {"expires_at": datetime(2026, 12, 21, 10, 0)},
])
def test_a_permit_needs_timezone_aware_times(over):
    with pytest.raises(ValueError):
        gate_permit(**over)


def test_a_permit_must_expire_after_it_is_issued():
    with pytest.raises(ValueError):
        gate_permit(expires_at=T0)
    with pytest.raises(ValueError):
        gate_permit(expires_at=T0 - HOUR)


@pytest.mark.parametrize("over", [
    {"permit_id": ""}, {"action": ""}, {"request_id": ""}, {"approver": ""}, {"policy_version": ""},
    {"resource_ids": ()}, {"resource_ids": ("",)}, {"resource_ids": ("a", "b")},      # 게이트 통과 표는 자원 하나
    {"requester": ""},                                                           # 빈 문자열은 「미상」이 아니다 — 미상은 None
    {"bound": {"x": 1}},                                                         # 게이트 통과 표의 묶음 칸은 비어 있다
])
def test_a_gate_pass_permit_rejects_malformed_fields(over):
    with pytest.raises(ValueError):
        gate_permit(**over)


def test_the_requester_stays_unknown_and_is_never_filled_from_the_approver():
    p = gate_permit(requester=None, approver="owner")
    assert p.requester is None                                                  # 3-4: 요청자와 승인자는 다른 역할 — 대신 채우지 않는다


def test_rollback_review_and_expiry_silence_bound_fields_are_checked():
    assert rollback_permit().resource_ids == ("a", "b")
    for bad in ({}, {"plan_id": "p"}, {"plan_id": "", "selected_resource_ids": ["a", "b"]}, {"plan_id": "p", "selected_resource_ids": ["a"]},
                {"plan_id": "p", "selected_resource_ids": ["a", "b"], "extra": 1}):
        with pytest.raises(ValueError):
            rollback_permit(bound=bad)
    with pytest.raises(ValueError):
        rollback_permit(resource_ids=("a", "a"))                                 # 같은 자원이 두 번 들어 있으면 거부
    assert expiry_permit().bound["generation"] == 0
    for key in ("expires_tag", "notice_record_id", "grace_until", "generation"):
        b = dict(expiry_permit().bound)
        del b[key]
        with pytest.raises(ValueError):
            expiry_permit(bound=b)
    with pytest.raises(ValueError):
        expiry_permit(generation=-1)
    with pytest.raises(ValueError):
        expiry_permit(generation=True)                                           # bool은 숫자가 아니다
    with pytest.raises(ValueError):
        expiry_permit(resource_ids=("x", "y"))                                    # 만료 무응답 표는 자원 하나


def test_a_permit_is_immutable_and_its_bound_cannot_be_edited():
    p = rollback_permit()
    with pytest.raises(dataclasses.FrozenInstanceError):
        p.action = "stop"                                                        # type: ignore[misc]
    with pytest.raises(TypeError):
        p.bound["plan_id"] = "other"                                             # type: ignore[index]
    src = {"plan_id": "p", "selected_resource_ids": ["a", "b"]}
    q = rollback_permit(bound=src)
    src["plan_id"] = "changed"
    src["selected_resource_ids"].append("c")
    assert q.bound["plan_id"] == "p" and q.bound["selected_resource_ids"] == ("a", "b")   # 넘긴 사전을 나중에 바꿔도 표는 그대로


@pytest.mark.parametrize("make", [gate_permit, rollback_permit, expiry_permit])
def test_a_permit_round_trips_through_json_data(make):
    p = make()
    assert Permit.from_dict(p.to_dict()) == p
    d = p.to_dict()
    import json
    assert json.loads(json.dumps(d)) == d                                        # 순수 JSON 값만 담는다


def test_from_dict_rejects_unknown_or_missing_keys():
    d = gate_permit().to_dict()
    with pytest.raises(ValueError):
        Permit.from_dict({**d, "extra": 1})
    del d["approver"]
    with pytest.raises(ValueError):
        Permit.from_dict(d)


# ------------------------------------------------------------------ 멱등 발급(추가 시험 ⑨)
def test_issue_creates_an_issued_record(store):
    r = store.issue_or_get(gate_permit())
    assert r.ok and r.code == "ok" and r.record.state is PermitState.ISSUED and not r.record.retry_marked
    assert store.get("p1") == r.record and store.get("nope") is None


def test_issue_or_get_is_idempotent_and_keeps_the_first_issued_at(store):
    first = store.issue_or_get(gate_permit()).record
    again = store.issue_or_get(gate_permit(issued_at=T0 + timedelta(minutes=5))).record      # 서비스 거부 뒤 같은 승인으로 다시 온 호출
    assert again == first and again.permit.issued_at == T0
    assert len(store.records()) == 1


@pytest.mark.parametrize("over", [
    {"resource_ids": ("i-2",)}, {"action": "stop"}, {"request_id": "other"}, {"requester": "alice"}, {"approver": "other"},
    {"policy_version": "v2"}, {"expires_at": T0 + 2 * HOUR},
])
def test_the_same_id_with_different_identity_fields_is_a_conflict(store, over):
    store.issue_or_get(gate_permit())
    r = store.issue_or_get(gate_permit(**over))
    assert not r.ok and r.code == "permit_id_conflict"
    assert store.get("p1").permit == gate_permit()                              # 처음 것이 그대로다


def test_the_same_id_with_different_bound_is_a_conflict(store):
    store.issue_or_get(rollback_permit())
    r = store.issue_or_get(rollback_permit(bound={"plan_id": "plan-2", "selected_resource_ids": ["a", "b"]}))
    assert not r.ok and r.code == "permit_id_conflict"


def test_the_same_id_with_a_different_kind_is_a_conflict(store):
    store.issue_or_get(gate_permit("x1", "i-1"))
    r = store.issue_or_get(expiry_permit("x1", "i-1"))
    assert not r.ok and r.code == "permit_id_conflict"


@pytest.mark.parametrize("state", [s for s in MEMORY_STATES if s is not PermitState.ISSUED])
def test_a_finished_or_running_id_is_never_issued_again(store, state, tmp_path):
    reach(store, gate_permit(), state)
    before = store.get("p1")
    r = store.issue_or_get(gate_permit())
    assert not r.ok and r.code == "permit_id_conflict"                          # 끝난 승인을 다시 살리지 않는다(호환 껍데기는 이것을 `approval_reused`로 돌려준다)
    assert store.get("p1") == before


# ------------------------------------------------------------------ confirm — 3-2의 네 조건
def test_confirm_moves_an_issued_permit_to_confirmed(store):
    store.issue_or_get(gate_permit())
    r = store.confirm("p1", T0 + timedelta(minutes=1))
    assert r.ok and r.record.state is PermitState.CONFIRMED and store.get("p1").state is PermitState.CONFIRMED


def test_a_permit_is_confirmed_only_once(store):
    store.issue_or_get(gate_permit())
    assert store.confirm("p1", T0 + timedelta(minutes=1)).ok
    again = store.confirm("p1", T0 + timedelta(minutes=2))
    assert not again.ok and again.code == "not_issued"


def test_confirm_of_an_unknown_id_is_refused(store):
    r = store.confirm("nope", T0)
    assert not r.ok and r.code == "not_issued" and store.records() == []


def test_confirm_refuses_at_and_after_expiry_and_records_the_expiry(store):
    store.issue_or_get(gate_permit())
    r = store.confirm("p1", T0 + HOUR)                                           # 정확히 만료 시각 — `now < expires_at`이어야 한다
    assert not r.ok and r.code == "expired"
    assert store.get("p1").state is PermitState.EXPIRED                          # confirm이 만료를 발견하면 저장한다(3-5 표의 `expire`)
    assert store.confirm("p1", T0 + timedelta(minutes=1)).code == "not_issued"   # 만료됨은 끝 상태 — 시계가 되돌아가도 되살아나지 않는다


def test_confirm_accepts_the_last_instant_before_expiry(store):
    store.issue_or_get(gate_permit())
    assert store.confirm("p1", T0 + HOUR - timedelta(microseconds=1)).ok


def test_confirm_refuses_when_the_clock_runs_backwards(store):
    store.issue_or_get(gate_permit())
    r = store.confirm("p1", T0 - timedelta(seconds=1))                           # 6절: 저장된 issued_at보다 이른 now
    assert not r.ok and r.code == "clock_backwards" and store.get("p1").state is PermitState.ISSUED


def test_confirm_needs_a_timezone_aware_now(store):
    store.issue_or_get(gate_permit())
    with pytest.raises(ValueError):
        store.confirm("p1", datetime(2026, 12, 21, 9, 1))
    assert store.get("p1").state is PermitState.ISSUED


BLOCKING = [PermitState.CONFIRMED, PermitState.UNKNOWN, PermitState.DELETING]
NOT_BLOCKING = [PermitState.ISSUED, PermitState.DONE, PermitState.ABORTED_BEFORE_CALL, PermitState.EXPIRED]


@pytest.mark.parametrize("other_state", BLOCKING)
def test_confirm_is_refused_while_another_permit_holds_the_resource(kind, tmp_path, other_state):
    if kind == "memory" and other_state is PermitState.DELETING:
        pytest.skip("예약 칸은 파일판에서만 직접 주입한다")
    store = make_store(kind, tmp_path)
    reach(store, gate_permit("holder", "i-1"), other_state, tmp_path=tmp_path)
    store = make_store(kind, tmp_path) if kind == "durable" else store          # 파일판은 다시 열어 디스크 값으로 판단한다
    store.issue_or_get(gate_permit("late", "i-1"))
    r = store.confirm("late", T0 + timedelta(minutes=1))
    assert not r.ok and r.code == "resource_busy" and r.blocked_by == ("holder",)
    assert store.get("late").state is PermitState.ISSUED                        # 거부는 아무것도 바꾸지 않는다


@pytest.mark.parametrize("other_state", NOT_BLOCKING)
def test_other_states_do_not_hold_the_resource(store, other_state):
    reach(store, gate_permit("other", "i-1"), other_state)
    store.issue_or_get(gate_permit("late", "i-1"))
    assert store.confirm("late", T0 + timedelta(minutes=2)).ok


def test_the_resource_hold_ignores_the_kind_of_the_other_permit(store):
    reach(store, rollback_permit("r1", ("a", "b")), PermitState.CONFIRMED)       # 종류가 달라도 막는다(3-2의 3번)
    store.issue_or_get(gate_permit("g1", "b"))
    assert store.confirm("g1", T0 + timedelta(minutes=2)).code == "resource_busy"
    store.issue_or_get(gate_permit("g2", "c"))
    assert store.confirm("g2", T0 + timedelta(minutes=2)).ok                    # 겹치지 않는 자원은 막지 않는다
    store.issue_or_get(rollback_permit("r2", ("c", "d")))                       # g2가 c를 쥐고 있다 — 여러 자원 중 하나만 겹쳐도 막는다
    r = store.confirm("r2", T0 + timedelta(minutes=2))
    assert not r.ok and r.code == "resource_busy" and r.blocked_by == ("g2",)


def test_the_hold_is_released_when_the_holder_finishes_or_reverts(store):
    reach(store, gate_permit("holder", "i-1"), PermitState.UNKNOWN)
    store.issue_or_get(gate_permit("late", "i-1"))
    assert store.confirm("late", T0 + timedelta(minutes=2)).code == "resource_busy"
    assert store.resolve("holder").ok                                            # 결과 불명 → 끝남(복구 전용): 확정된 삭제가 자원을 영구히 막지 않는다
    assert store.confirm("late", T0 + timedelta(minutes=2)).ok


def test_a_reverted_holder_no_longer_blocks(store):
    reach(store, gate_permit("holder", "i-1"), PermitState.CONFIRMED, marked=True)
    store.issue_or_get(gate_permit("late", "i-1"))
    assert store.confirm("late", T0 + timedelta(minutes=2)).code == "resource_busy"
    assert store.revert("holder").ok
    assert store.confirm("late", T0 + timedelta(minutes=2)).ok


def test_a_second_approval_for_one_resource_is_blocked_at_confirm(store):
    """설계 2절의 틈을 막는 쪽: 서로 다른 승인 두 건이 같은 자원을 **함께** 선점하는 경우, 허가 표는 두 번째 `confirm`을 거부한다.
    (같은 시나리오가 현재 코드에서는 둘 다 통과한다 — test_permit_claim_gap.py)"""
    a, b = gate_permit("req-A", "i-1"), gate_permit("req-B", "i-1")
    counter = CallCounter()
    store.issue_or_get(a)
    store.issue_or_get(b)
    assert run_gate(store, a, counter) == "ok"
    assert run_gate(store, b, counter) == "resource_busy"
    assert counter.calls == ["i-1"]


# ------------------------------------------------------------------ 불변 조건 6(원시 동작)
def test_expiry_silence_confirm_needs_the_current_generation(store):
    store.issue_or_get(expiry_permit(generation=3))
    assert store.get("e1").generation == 3
    for wrong in (None, 0, 2, 4):
        r = store.confirm("e1", T0 + timedelta(minutes=1), bound_generation=wrong)
        assert not r.ok and r.code == "generation_changed" and store.get("e1").state is PermitState.ISSUED
    assert store.bump_generation("e1").record.generation == 4                   # 응답이 도착해 세대가 올랐다(올리는 쪽은 5단계)
    assert store.confirm("e1", T0 + timedelta(minutes=1), bound_generation=3).code == "generation_changed"
    assert store.confirm("e1", T0 + timedelta(minutes=1), bound_generation=4).ok


def test_the_generation_matters_only_for_expiry_silence_and_only_while_issued(store):
    store.issue_or_get(gate_permit())
    assert store.bump_generation("p1").code == "bad_state"                       # 다른 종류에는 세대 번호가 없다
    assert store.confirm("p1", T0 + timedelta(minutes=1), bound_generation=99).ok   # 게이트 통과 표는 넘겨받은 세대 번호를 보지 않는다
    store.issue_or_get(expiry_permit())
    assert store.confirm("e1", T0 + timedelta(minutes=1), bound_generation=0).ok
    assert store.bump_generation("e1").code == "bad_state"                       # 실행 확정 뒤에는 올리지 못한다
    assert store.bump_generation("nope").code == "not_found"


def test_the_generation_check_comes_after_the_busy_check_and_changes_nothing(store):
    reach(store, gate_permit("holder", "i-9"), PermitState.CONFIRMED)
    store.issue_or_get(expiry_permit(generation=1))
    assert store.confirm("e1", T0 + timedelta(minutes=2), bound_generation=1).code == "resource_busy"
    assert store.confirm("e1", T0 + timedelta(minutes=2), bound_generation=7).code == "resource_busy"      # 3번(자원)이 4번(세대)보다 먼저다 — 문서 3-2의 순서
    assert store.get("e1").state is PermitState.ISSUED


# ------------------------------------------------------------------ 허용 전이 전체표(3-5)
# (함수, 원래 상태, 되돌림 표시) → (결과 상태, 결과 표시). 표에 없는 조합은 모두 거부되고 아무것도 바뀌지 않아야 한다.
ALLOWED = {
    ("confirm", PermitState.ISSUED, False): (PermitState.CONFIRMED, False),
    ("mark_retry", PermitState.CONFIRMED, False): (PermitState.CONFIRMED, True),
    ("revert", PermitState.CONFIRMED, True): (PermitState.ISSUED, False),
    ("settle_done", PermitState.CONFIRMED, False): (PermitState.DONE, False),
    ("settle_done", PermitState.CONFIRMED, True): (PermitState.DONE, True),
    ("settle_unknown", PermitState.CONFIRMED, False): (PermitState.UNKNOWN, False),
    ("settle_unknown", PermitState.CONFIRMED, True): (PermitState.UNKNOWN, True),
    ("resolve", PermitState.UNKNOWN, False): (PermitState.DONE, False),
    ("abort_before_call", PermitState.CONFIRMED, False): (PermitState.ABORTED_BEFORE_CALL, False),
    ("abort_before_call", PermitState.CONFIRMED, True): (PermitState.ABORTED_BEFORE_CALL, True),
    ("expire", PermitState.ISSUED, False): (PermitState.EXPIRED, False),
}
FUNCTIONS = sorted({f for f, _, _ in ALLOWED})


def _call(store, fn: str, permit_id: str = "p1"):
    soon, late = T0 + timedelta(minutes=1), T0 + 2 * HOUR
    return {
        "confirm": lambda: store.confirm(permit_id, soon),
        "mark_retry": lambda: store.mark_retry(permit_id),
        "revert": lambda: store.revert(permit_id),
        "settle_done": lambda: store.settle(permit_id, PermitState.DONE),
        "settle_unknown": lambda: store.settle(permit_id, PermitState.UNKNOWN),
        "resolve": lambda: store.resolve(permit_id),
        "abort_before_call": lambda: store.abort_before_call(permit_id),
        "expire": lambda: store.expire(permit_id, late),
    }[fn]()


@pytest.mark.parametrize("fn", FUNCTIONS)
@pytest.mark.parametrize("state", STATES)
@pytest.mark.parametrize("marked", [False, True])
def test_the_transition_matrix_is_exactly_the_documented_one(kind, tmp_path, fn, state, marked):
    if marked and state is not PermitState.CONFIRMED:
        pytest.skip("되돌림 표시는 실행 확정 상태에서만 생긴다")
    if kind == "memory" and state is PermitState.DELETING:
        pytest.skip("예약 칸은 파일판에서만 직접 주입한다")
    store = make_store(kind, tmp_path)
    reach(store, gate_permit(), state, marked=marked, tmp_path=tmp_path)
    store = make_store(kind, tmp_path) if kind == "durable" else store
    before = store.get("p1")
    result = _call(store, fn)
    after = store.get("p1")
    if (fn, state, marked) in ALLOWED:
        want_state, want_mark = ALLOWED[(fn, state, marked)]
        assert result.ok, (fn, state, marked, result.code)
        assert (after.state, after.retry_marked) == (want_state, want_mark)
    else:
        assert not result.ok, f"표에 없는 전이가 통과했다: {fn} / {state.value} / 표시 {marked}"
        assert after == before, "거부된 호출이 기록을 바꿨다"


def test_terminal_states_are_never_changed_by_any_function(store):
    for i, state in enumerate([PermitState.DONE, PermitState.ABORTED_BEFORE_CALL, PermitState.EXPIRED]):
        pid = f"t{i}"
        reach(store, gate_permit(pid, f"r-{i}"), state)
        before = store.get(pid)
        for fn in FUNCTIONS:
            assert not _call(store, fn, pid).ok
        assert store.get(pid) == before


def test_settle_accepts_only_done_or_unknown_as_outcomes(store):
    reach(store, gate_permit(), PermitState.CONFIRMED)
    for bad in (PermitState.ISSUED, PermitState.CONFIRMED, PermitState.ABORTED_BEFORE_CALL, PermitState.EXPIRED, PermitState.DELETING):
        with pytest.raises(ValueError):
            store.settle("p1", bad)
    assert store.get("p1").state is PermitState.CONFIRMED


def test_unknown_ids_are_not_found_for_every_mutation(store):
    for fn in FUNCTIONS:
        if fn == "confirm":
            continue
        r = _call(store, fn, "nope")
        assert not r.ok and r.code == "not_found"


def test_revert_clears_the_retry_mark_in_the_same_update(store):
    reach(store, gate_permit(), PermitState.CONFIRMED)
    assert store.revert("p1").code == "not_marked"                              # 표시 없이는 되돌리지 못한다 — 호출이 나갔는지 모르는 허가를 다시 살리지 않는다
    assert store.mark_retry("p1").ok and store.mark_retry("p1").code == "bad_state"
    assert store.revert("p1").ok
    r = store.get("p1")
    assert r.state is PermitState.ISSUED and not r.retry_marked
    assert store.confirm("p1", T0 + timedelta(minutes=3)).ok                    # 만료 시각은 그대로 — 같은 승인으로 다시 시도할 수 있다(D-071)


def test_a_reverted_permit_is_not_extended_past_its_expiry(store):
    reach(store, gate_permit(), PermitState.CONFIRMED, marked=True)
    assert store.revert("p1").ok
    assert store.get("p1").permit.expires_at == T0 + HOUR
    assert store.confirm("p1", T0 + HOUR).code == "expired"


def test_expire_needs_the_expiry_time_to_have_passed(store):
    store.issue_or_get(gate_permit())
    r = store.expire("p1", T0 + timedelta(minutes=30))
    assert not r.ok and r.code == "not_expired" and store.get("p1").state is PermitState.ISSUED
    assert store.expire("p1", T0 + HOUR).ok and store.get("p1").state is PermitState.EXPIRED


# ------------------------------------------------------------------ 표는 값이 아니라 저장소의 기록이 진짜다(3-1) — 불변 조건 1·2
def test_verify_accepts_the_stored_permit_for_its_own_resource_and_action(store):
    p = gate_permit()
    store.issue_or_get(p)
    r = store.verify(p, resource_ids=("i-1",), action="delete", now=T0 + timedelta(minutes=1))
    assert r.ok and r.record.state is PermitState.ISSUED
    assert store.get("p1").state is PermitState.ISSUED                          # verify는 읽기뿐이다


def test_verify_rejects_a_permit_that_was_never_issued(store):
    assert store.verify(gate_permit(), resource_ids=("i-1",), action="delete", now=T0).code == "not_issued"


@pytest.mark.parametrize("forged", [
    {"expires_at": T0 + 100 * HOUR}, {"resource_ids": ("i-2",)}, {"action": "stop"}, {"approver": "mallory"},
    {"policy_version": "v9"}, {"requester": "mallory"}, {"issued_at": T0 + timedelta(seconds=1)},
])
def test_verify_rejects_a_forged_permit_object(store, forged):
    store.issue_or_get(gate_permit())
    fake = gate_permit(**forged)                                                # 같은 ID, 고쳐 쓴 객체
    r = store.verify(fake, resource_ids=fake.resource_ids, action=fake.action, now=T0 + timedelta(minutes=1))
    assert not r.ok and r.code == "permit_mismatch"


def test_verify_rejects_a_call_for_another_resource_or_action(store):
    p = gate_permit()
    store.issue_or_get(p)
    assert store.verify(p, resource_ids=("i-2",), action="delete", now=T0).code == "resource_mismatch"
    assert store.verify(p, resource_ids=("i-1", "i-2"), action="delete", now=T0).code == "resource_mismatch"
    assert store.verify(p, resource_ids=("i-1",), action="stop", now=T0).code == "action_mismatch"
    assert store.verify(p, resource_ids=(), action="delete", now=T0).code == "resource_mismatch"


def test_verify_compares_resource_sets_for_multi_resource_permits(store):
    p = rollback_permit()
    store.issue_or_get(p)
    assert store.verify(p, resource_ids=("b", "a"), action="delete", now=T0).ok
    assert store.verify(p, resource_ids=("a",), action="delete", now=T0).code == "resource_mismatch"


@pytest.mark.parametrize("state", [PermitState.CONFIRMED, PermitState.DONE, PermitState.UNKNOWN, PermitState.ABORTED_BEFORE_CALL, PermitState.EXPIRED])
def test_verify_rejects_a_permit_that_is_no_longer_issued(store, state):
    p = gate_permit()
    reach(store, p, state)
    assert store.verify(p, resource_ids=("i-1",), action="delete", now=T0 + timedelta(minutes=1)).code == "not_issued"


def test_verify_refuses_an_expired_permit_without_changing_it(store):
    p = gate_permit()
    store.issue_or_get(p)
    assert store.verify(p, resource_ids=("i-1",), action="delete", now=T0 + HOUR).code == "expired"
    assert store.get("p1").state is PermitState.ISSUED                          # 기록은 confirm이 한다 — verify는 읽기만


def test_forged_or_unissued_permits_never_reach_the_cloud(store):
    counter = CallCounter()
    real = gate_permit()
    forged = gate_permit(expires_at=T0 + 100 * HOUR)
    assert run_gate(store, real, counter) == "not_issued"                       # 표 없이 부름
    store.issue_or_get(real)
    assert run_gate(store, forged, counter) == "permit_mismatch"                # 위조 객체
    assert run_gate(store, gate_permit("other"), counter) == "not_issued"       # 발급되지 않은 다른 ID
    assert counter.calls == []                                                  # 삭제 호출 0회
    assert run_gate(store, real, counter) == "ok" and counter.calls == ["i-1"]


@pytest.mark.parametrize("call", [
    {"resource_ids": ("i-2",)}, {"action": "stop"}, {"resource_ids": ("i-1", "i-2")},
])
def test_a_call_that_differs_from_the_permit_never_reaches_the_cloud(store, call):
    counter = CallCounter()
    store.issue_or_get(gate_permit())
    assert run_gate(store, gate_permit(), counter, **call) in ("resource_mismatch", "action_mismatch")
    assert counter.calls == []
    assert store.get("p1").state is PermitState.ISSUED                          # 거부된 호출이 표를 쓰지도 않았다


def test_records_and_get_return_snapshots(store):
    store.issue_or_get(gate_permit())
    snap = store.records()
    assert [r.permit.permit_id for r in snap] == ["p1"]
    snap.clear()
    assert len(store.records()) == 1
    with pytest.raises(dataclasses.FrozenInstanceError):
        store.get("p1").state = PermitState.DONE                                # type: ignore[misc]


def test_permit_module_depends_on_no_sibling_module():
    """`permit.py`는 표준 라이브러리만 쓴다 — 1-b에서 `executor`·`gate`가 가져오므로 되돌아 가져오면 순환이 된다."""
    import ast
    from pathlib import Path
    src = (Path(__file__).resolve().parents[1] / "src" / "server_guard" / "permit.py").read_text(encoding="utf-8")
    bad = [n.lineno for n in ast.walk(ast.parse(src))
           if (isinstance(n, ast.ImportFrom) and (n.level > 0 or (n.module or "").split(".")[0] == "server_guard"))
           or (isinstance(n, ast.Import) and any(a.name.split(".")[0] == "server_guard" for a in n.names))]
    assert bad == []
