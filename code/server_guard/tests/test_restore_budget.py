"""복원 검사 호출 예산 원장(D-067 ②·D-100): 유료 호출마다 **영속 예약을 먼저 남기고(디스크 반영) 그 뒤에만** 호출한다.

검사 1회(`check_id = <원본 자원 ID>:<스냅샷 ID>`)당 최대 N=64회, 하루(UTC 날짜)·계정·리전당 최대 M=1,000회이고, 재시도도 센다.
결과 기록이 없는 예약(호출 도중 종료)도 사용한 것으로 센다. 상한에 닿으면 더 호출하지 않는다.
"""
import threading

import pytest

from server_guard.restore_budget import (CALLS_PER_CHECK, CALLS_PER_DAY, FileBudgetLedger, InMemoryBudgetLedger, RestoreCheckBudget)

ACCT, REGION, DAY = "<ACCT>", "ap-southeast-2", "2026-12-07"


def reserve(ledger, check="vol-1:snap-1", api="GetSnapshotBlock", day=DAY, account=ACCT, region=REGION):
    return ledger.reserve(check_id=check, api=api, day=day, account=account, region=region)


@pytest.fixture(params=["memory", "file"])
def ledger(request, tmp_path):
    return InMemoryBudgetLedger() if request.param == "memory" else FileBudgetLedger(tmp_path / "budget.json")


def test_the_limits_are_the_owner_decided_values():
    assert (CALLS_PER_CHECK, CALLS_PER_DAY) == (64, 1000)


def test_a_check_may_reserve_exactly_n_calls_and_the_next_one_is_refused(ledger):
    for _ in range(CALLS_PER_CHECK):
        reserve(ledger)
    with pytest.raises(RestoreCheckBudget) as e:
        reserve(ledger)
    assert e.value.scope == "check"
    assert ledger.used_for_check("vol-1:snap-1") == CALLS_PER_CHECK                               # 거부된 호출은 세지 않는다


def test_a_refused_reservation_leaves_no_record(ledger):
    for _ in range(CALLS_PER_CHECK):
        reserve(ledger)
    with pytest.raises(RestoreCheckBudget):
        reserve(ledger)
    assert len(ledger.records()) == CALLS_PER_CHECK


def test_another_check_has_its_own_per_check_budget(ledger):
    for _ in range(CALLS_PER_CHECK):
        reserve(ledger)
    reserve(ledger, check="vol-2:snap-2")                                                          # 다른 검사는 자기 몫이 있다
    assert ledger.used_for_check("vol-2:snap-2") == 1


def test_the_daily_budget_is_per_utc_day_account_and_region_and_is_shared_across_checks(ledger):
    for i in range(CALLS_PER_DAY):
        reserve(ledger, check=f"vol-{i // CALLS_PER_CHECK}:snap-{i // CALLS_PER_CHECK}")
    with pytest.raises(RestoreCheckBudget) as e:
        reserve(ledger, check="vol-new:snap-new")
    assert e.value.scope == "day"
    reserve(ledger, check="vol-new:snap-new", day="2026-12-08")                                    # 다음 UTC 날짜
    reserve(ledger, check="vol-new:snap-new", account="<OTHER>")                                   # 다른 계정
    reserve(ledger, check="vol-new:snap-new", region="us-east-1")                                  # 다른 리전


def test_a_reservation_without_a_result_still_counts(ledger):
    """호출 도중 종료돼 결과 기록이 없는 예약도 사용한 것으로 센다(보수적으로 포함)."""
    for _ in range(CALLS_PER_CHECK):
        reserve(ledger)                                                                            # 아무도 finish를 부르지 않았다
    with pytest.raises(RestoreCheckBudget):
        reserve(ledger)


def test_retries_count_because_every_attempt_reserves(ledger):
    r = reserve(ledger)
    ledger.finish(r, ok=False)
    r2 = reserve(ledger)                                                                           # 같은 호출을 다시 시도
    ledger.finish(r2, ok=True)
    assert ledger.used_for_check("vol-1:snap-1") == 2


def test_both_api_kinds_count_against_the_same_budget(ledger):
    for i in range(CALLS_PER_CHECK):
        reserve(ledger, api="ListSnapshotBlocks" if i % 2 else "GetSnapshotBlock")
    with pytest.raises(RestoreCheckBudget):
        reserve(ledger, api="ListSnapshotBlocks")


def test_an_unknown_api_kind_or_an_empty_scope_is_refused_before_any_reservation(ledger):
    for bad in ({"api": "DeleteSnapshot"}, {"api": ""}, {"check": ""}, {"day": "12/07"}, {"account": ""}, {"region": ""}):
        with pytest.raises(ValueError):
            reserve(ledger, **bad)
    assert ledger.records() == []


def test_the_file_ledger_survives_a_restart_and_keeps_counting(tmp_path):
    path = tmp_path / "budget.json"
    first = FileBudgetLedger(path)
    for _ in range(CALLS_PER_CHECK - 1):
        reserve(first)
    second = FileBudgetLedger(path)                                                                # 재시작 — 새 객체
    reserve(second)
    with pytest.raises(RestoreCheckBudget):
        reserve(FileBudgetLedger(path))


def test_the_reservation_is_on_disk_before_reserve_returns(tmp_path):
    """호출 **전에** 디스크에 있어야 한다 — reserve가 돌려준 직후 다른 객체가 읽으면 보인다."""
    path = tmp_path / "budget.json"
    reserve(FileBudgetLedger(path))
    [rec] = FileBudgetLedger(path).records()
    assert (rec["check_id"], rec["api"], rec["day"], rec["account"], rec["region"], rec["state"]) == ("vol-1:snap-1", "GetSnapshotBlock", DAY, ACCT, REGION, "reserved")


def test_a_failure_to_save_the_reservation_refuses_the_call(tmp_path, monkeypatch):
    """예약을 저장하지 못하면 예외가 그대로 나가 호출하지 않는다(저장 실패 = 호출 금지)."""
    ledger = FileBudgetLedger(tmp_path / "budget.json")
    monkeypatch.setattr("os.fsync", lambda fd: (_ for _ in ()).throw(OSError("disk full")))
    with pytest.raises(OSError):
        reserve(ledger)
    monkeypatch.undo()
    assert FileBudgetLedger(tmp_path / "budget.json").records() == []


def test_a_corrupted_ledger_file_refuses_every_reservation_instead_of_resetting_the_count(tmp_path):
    path = tmp_path / "budget.json"
    reserve(FileBudgetLedger(path))
    path.write_text("{not json", encoding="utf-8")
    with pytest.raises(RestoreCheckBudget) as e:
        reserve(FileBudgetLedger(path))
    assert e.value.scope == "ledger_unreadable"                                                    # 못 읽으면 0으로 시작하지 않고 막는다


def test_concurrent_reservations_never_exceed_the_per_check_budget(tmp_path):
    path = tmp_path / "budget.json"
    granted, refused, lock = [], [], threading.Lock()

    def worker():
        for _ in range(30):
            try:
                reserve(FileBudgetLedger(path))
                with lock:
                    granted.append(1)
            except RestoreCheckBudget:
                with lock:
                    refused.append(1)
    threads = [threading.Thread(target=worker) for _ in range(6)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert len(granted) == CALLS_PER_CHECK and len(refused) == 6 * 30 - CALLS_PER_CHECK
    assert len(FileBudgetLedger(path).records()) == CALLS_PER_CHECK


def test_finish_records_the_outcome_but_does_not_change_the_count(ledger):
    r = reserve(ledger)
    ledger.finish(r, ok=True)
    ledger.finish(r, ok=True)                                                                      # 두 번 불러도 같다
    assert [x["state"] for x in ledger.records()] == ["done"] and ledger.used_for_check("vol-1:snap-1") == 1
