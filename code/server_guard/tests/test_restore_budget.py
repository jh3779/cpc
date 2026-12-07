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


def test_a_refusal_is_recorded_once_without_counting_against_the_budget(ledger):
    """#310 자동 리뷰: 상한 때문에 멈춘 사건이 원장에 남는다(재시작 뒤에도 사유·범위를 알 수 있다). 거부 기록은 호출 수에 들지 않고, 같은 거부를 되풀이해도 하나만 남는다."""
    for _ in range(CALLS_PER_CHECK):
        reserve(ledger)
    for _ in range(3):
        with pytest.raises(RestoreCheckBudget):
            reserve(ledger)
    refusals = [r for r in ledger.records() if r["state"] == "refused"]
    assert len(refusals) == 1 and refusals[0]["scope"] == "check" and refusals[0]["check_id"] == "vol-1:snap-1"
    assert (refusals[0]["day"], refusals[0]["account"], refusals[0]["region"]) == (DAY, ACCT, REGION)
    assert ledger.used_for_check("vol-1:snap-1") == CALLS_PER_CHECK and len(ledger.records()) == CALLS_PER_CHECK + 1
    reserve(ledger, check="vol-2:snap-2")                                                          # 거부 기록이 다른 검사의 예약을 막지 않는다


def test_a_daily_refusal_is_recorded_and_the_refusal_record_does_not_use_up_the_daily_budget(ledger):
    for i in range(CALLS_PER_DAY):
        reserve(ledger, check=f"vol-{i // 60}:snap-{i // 60}")
    with pytest.raises(RestoreCheckBudget) as e:
        reserve(ledger, check="vol-x:snap-x")
    assert e.value.scope == "day"
    assert [r["scope"] for r in ledger.records() if r["state"] == "refused"] == ["day"]
    assert sum(1 for r in ledger.records() if r["state"] != "refused") == CALLS_PER_DAY
    reserve(ledger, check="vol-x:snap-x", day="2026-12-08")                                        # 다음 날은 새 예산


def test_a_refusal_survives_a_restart_in_the_file_ledger(tmp_path):
    path = tmp_path / "budget.json"
    first = FileBudgetLedger(path)
    for _ in range(CALLS_PER_CHECK):
        reserve(first)
    with pytest.raises(RestoreCheckBudget):
        reserve(first)
    [refusal] = [r for r in FileBudgetLedger(path).records() if r["state"] == "refused"]
    assert refusal["scope"] == "check"
    with pytest.raises(RestoreCheckBudget):
        reserve(FileBudgetLedger(path))
    assert sum(1 for r in FileBudgetLedger(path).records() if r["state"] == "refused") == 1


def test_a_refusal_that_cannot_be_saved_still_refuses_the_call(tmp_path, monkeypatch):
    path = tmp_path / "budget.json"
    ledger = FileBudgetLedger(path)
    for _ in range(CALLS_PER_CHECK):
        reserve(ledger)
    monkeypatch.setattr("os.fsync", lambda fd: (_ for _ in ()).throw(OSError("disk full")))
    with pytest.raises(RestoreCheckBudget) as e:
        reserve(ledger)
    assert e.value.scope == "check"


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
    assert sum(1 for r in FileBudgetLedger(path).records() if r["state"] != "refused") == CALLS_PER_CHECK


def test_finish_records_the_outcome_but_does_not_change_the_count(ledger):
    r = reserve(ledger)
    ledger.finish(r, ok=True)
    ledger.finish(r, ok=True)                                                                      # 두 번 불러도 같다
    assert [x["state"] for x in ledger.records()] == ["done"] and ledger.used_for_check("vol-1:snap-1") == 1


def test_finish_reports_whether_the_outcome_was_recorded(tmp_path, monkeypatch):
    """#310 자동 리뷰: 결과를 저장하지 못했다는 사실이 호출자에게 보인다(예약은 `reserved`로 남아 같은 수로 센다)."""
    ledger = FileBudgetLedger(tmp_path / "budget.json")
    res = reserve(ledger)
    assert ledger.finish(res, ok=True) is True
    res2 = reserve(ledger)
    monkeypatch.setattr("os.fsync", lambda fd: (_ for _ in ()).throw(OSError("disk full")))
    assert ledger.finish(res2, ok=True) is False
    monkeypatch.undo()
    assert [r["state"] for r in FileBudgetLedger(tmp_path / "budget.json").records()][0] == "done"
    memory = InMemoryBudgetLedger()
    assert memory.finish(reserve(memory), ok=True) is True


def test_the_file_ledger_refuses_to_start_without_process_wide_file_locking(tmp_path, monkeypatch):
    """#310 자동 리뷰: 잠금이 없는 환경에서는 여러 프로세스가 같은 상한을 함께 통과할 수 있으므로 실패-폐쇄로 시작을 거부한다(`DurableIntentLog`와 같다)."""
    monkeypatch.setattr("server_guard.restore_budget.fcntl", None)
    with pytest.raises(RuntimeError):
        FileBudgetLedger(tmp_path / "budget.json")


def _fsync_log(monkeypatch):
    """(종류, 이름이 아닌 inode) 순서 기록. `os.replace`와 `os.fsync`를 감시한다."""
    import os
    import stat
    events = []
    real_fsync, real_replace = os.fsync, os.replace

    def fsync(fd):
        st = os.fstat(fd)
        events.append(("fsync_dir" if stat.S_ISDIR(st.st_mode) else "fsync_file", st.st_ino))
        return real_fsync(fd)

    def replace(a, b):
        events.append(("replace", None))
        return real_replace(a, b)
    monkeypatch.setattr("os.fsync", fsync)
    monkeypatch.setattr("os.replace", replace)
    return events


def test_the_directory_is_synced_after_the_replace_so_a_host_crash_cannot_lose_the_reservation(tmp_path, monkeypatch):
    """#310 자동 리뷰: 파일 내용만 동기화하면 `os.replace`가 바꾼 디렉터리 항목이 호스트 장애 뒤 사라질 수 있다."""
    import os
    events = _fsync_log(monkeypatch)
    reserve(FileBudgetLedger(tmp_path / "budget.json"))
    kinds = [k for k, _ in events]
    assert kinds.index("fsync_file") < kinds.index("replace") < len(kinds) - 1 - kinds[::-1].index("fsync_dir")
    assert ("fsync_dir", os.stat(tmp_path).st_ino) in events


def test_every_new_directory_of_the_ledger_path_is_synced_on_first_creation(tmp_path, monkeypatch):
    import os
    events = _fsync_log(monkeypatch)
    reserve(FileBudgetLedger(tmp_path / "a" / "b" / "budget.json"))
    synced = {ino for kind, ino in events if kind == "fsync_dir"}
    assert {os.stat(tmp_path).st_ino, os.stat(tmp_path / "a").st_ino, os.stat(tmp_path / "a" / "b").st_ino} <= synced


def test_a_failure_to_sync_the_directory_refuses_the_call(tmp_path, monkeypatch):
    import os
    import stat
    real = os.fsync

    def fsync(fd):
        if stat.S_ISDIR(os.fstat(fd).st_mode):
            raise OSError("directory sync failed")
        return real(fd)
    monkeypatch.setattr("os.fsync", fsync)
    with pytest.raises(OSError):
        reserve(FileBudgetLedger(tmp_path / "budget.json"))


def test_separate_processes_never_exceed_the_per_check_budget(tmp_path):
    """#310 자동 리뷰: 스레드가 아니라 **별도 프로세스**가 같은 원장을 동시에 써도 상한을 넘지 않는다."""
    import os
    import subprocess
    import sys
    from pathlib import Path
    src = str(Path(__file__).resolve().parents[1] / "src")
    code = (
        "import sys\n"
        "from server_guard.restore_budget import FileBudgetLedger, RestoreCheckBudget\n"
        "n = 0\n"
        "for _ in range(30):\n"
        "    try:\n"
        "        FileBudgetLedger(sys.argv[1]).reserve(check_id='vol-1:snap-1', api='GetSnapshotBlock', day='2026-12-07', account='<ACCT>', region='ap-southeast-2')\n"
        "        n += 1\n"
        "    except RestoreCheckBudget:\n"
        "        pass\n"
        "print(n)\n")
    env = {**os.environ, "PYTHONPATH": src, "PYTHONDONTWRITEBYTECODE": "1"}
    path = str(tmp_path / "budget.json")
    procs = [subprocess.Popen([sys.executable, "-c", code, path], stdout=subprocess.PIPE, text=True, env=env) for _ in range(5)]
    granted = sum(int(p.communicate(timeout=120)[0].strip()) for p in procs)
    assert granted == CALLS_PER_CHECK
    assert sum(1 for r in FileBudgetLedger(path).records() if r["state"] != "refused") == CALLS_PER_CHECK


def test_finish_does_not_claim_success_for_a_reservation_the_ledger_does_not_hold(ledger):
    """#310 2차 자동 리뷰(선택): 예약 행이 없거나 번호만 같고 검사·API가 다르면 결과를 기록했다고 보고하지 않는다(원장 삭제·되돌림·번호 재사용)."""
    from server_guard.restore_budget import Reservation
    res = reserve(ledger)
    assert ledger.finish(Reservation(res.seq + 7, res.check_id, res.api), ok=True) is False       # 없는 번호
    assert ledger.finish(Reservation(res.seq, "other:check", res.api), ok=True) is False          # 번호는 같지만 다른 검사
    assert ledger.finish(Reservation(res.seq, res.check_id, "ListSnapshotBlocks"), ok=True) is False   # 다른 API
    assert [r["state"] for r in ledger.records()] == ["reserved"]                                  # 잘못된 호출은 기록을 바꾸지 않는다
    assert ledger.finish(res, ok=True) is True
    assert ledger.finish(res, ok=True) is True                                                     # 이미 닫힌 같은 예약은 그대로 True


def test_finish_after_the_ledger_file_was_emptied_reports_false(tmp_path):
    path = tmp_path / "budget.json"
    ledger = FileBudgetLedger(path)
    res = reserve(ledger)
    path.write_text("[]", encoding="utf-8")                                                        # 원장을 지우거나 되돌렸다
    assert ledger.finish(res, ok=True) is False


def test_finish_does_not_treat_a_refusal_record_as_a_reservation(ledger):
    from server_guard.restore_budget import Reservation
    for _ in range(CALLS_PER_CHECK):
        reserve(ledger)
    with pytest.raises(RestoreCheckBudget):
        reserve(ledger)
    [refusal] = [r for r in ledger.records() if r["state"] == "refused"]
    assert ledger.finish(Reservation(refusal["seq"], refusal["check_id"], refusal["api"]), ok=True) is False
    assert [r["state"] for r in ledger.records() if r["seq"] == refusal["seq"]] == ["refused"]


# ---- 예약 식별자 — #311 자동 리뷰(선택 개선): 원장을 되돌린 뒤 같은 검사·API의 새 예약이 같은 번호를 받으면 이전 호출의 결과 기록이 새 예약을 닫았다 ----
def _rewind(ledger, tmp_path):
    """원장을 비운다(지우거나 이전 상태로 되돌림)."""
    if isinstance(ledger, FileBudgetLedger):
        ledger.path.write_text("[]", encoding="utf-8")
    else:
        ledger._records.clear()


def test_a_reservation_made_after_the_ledger_was_rewound_is_not_closed_by_the_earlier_call(ledger, tmp_path):
    a = reserve(ledger)                                                                              # 호출 A를 예약하고 과금 호출을 했다
    _rewind(ledger, tmp_path)
    b = reserve(ledger)                                                                              # 같은 검사·API의 새 예약 — 번호도 같다
    assert (a.seq, a.check_id, a.api) == (b.seq, b.check_id, b.api) and a != b                       # 번호·검사·API만으로는 구분되지 않는다 — 식별자가 구분한다
    assert ledger.finish(a, ok=True) is False                                                        # A의 결과 기록은 B의 행을 닫지 못한다
    assert [r["state"] for r in ledger.records()] == ["reserved"]
    assert ledger.finish(b, ok=True) is True and [r["state"] for r in ledger.records()] == ["done"]


def test_every_reservation_has_its_own_identifier(ledger):
    ids = {reserve(ledger).rid for _ in range(5)}
    assert len(ids) == 5 and all(isinstance(i, str) and len(i) >= 16 for i in ids)
    assert {r["rid"] for r in ledger.records()} == ids                                               # 원장 행에도 같은 값이 저장된다


def test_a_reservation_without_an_identifier_never_closes_a_row(ledger):
    from server_guard.restore_budget import Reservation
    res = reserve(ledger)
    assert ledger.finish(Reservation(res.seq, res.check_id, res.api), ok=True) is False             # 식별자가 비어 있으면 어떤 행도 닫지 않는다
    assert ledger.finish(Reservation(res.seq, res.check_id, res.api, ""), ok=True) is False
    assert [r["state"] for r in ledger.records()] == ["reserved"]
