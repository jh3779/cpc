"""`block_integrity` 검사(D-067 ②·D-100): 스냅샷 블록을 표본으로 읽어 공급자가 돌려준 SHA256 체크섬과 대조한다. **원본과 같다는 보장이 아니라 「손상 없이 읽힌다」는 뜻**이라 결과 깊이는 `content`가 될 수 없다.

호출은 모두 예산 원장의 영속 예약 뒤에만 나간다(N=64·M=1,000). 블록 읽기 권한이 없으면 검사하지 않은 것으로 보고 `shallow`를 돌려주고, 상한에 닿으면 성공으로 읽히지 않는 상태(`BUDGET_EXHAUSTED`)를 돌려준다(게이트는 모르는 상태를 보류로 읽는다).
"""
import base64
import hashlib

import pytest

from server_guard.block_integrity import BlockRef, check_block_integrity
from server_guard.model import RESTORE_LEVELS
from server_guard.port import AccessDenied, CloudTimeout
from server_guard.restore_budget import CALLS_PER_CHECK, CALLS_PER_DAY, InMemoryBudgetLedger

ACCT, REGION, DAY = "<ACCT>", "ap-southeast-2", "2026-12-07"


def b64(data: bytes) -> str:
    return base64.b64encode(hashlib.sha256(data).digest()).decode()


class FakeReader:
    """블록 n개짜리 스냅샷. `corrupt`의 블록은 체크섬과 다른 데이터를 돌려준다. 호출 횟수·호출 순간의 원장 기록 수를 남긴다."""

    def __init__(self, n, *, page_size=10_000, corrupt=(), list_error=None, read_error=None, algorithm="SHA256", ledger=None):
        self.data = {i: f"block-{i}".encode() for i in range(n)}
        self.page_size, self.corrupt, self.list_error, self.read_error, self.algorithm = page_size, set(corrupt), list_error, read_error, algorithm
        self.ledger, self.list_calls, self.read_calls, self.seen = ledger, 0, 0, []
        self.read_indexes = []

    def _spy(self):
        if self.ledger is not None:
            self.seen.append(len(self.ledger.records()))

    def list_blocks(self, snapshot_id, next_token):
        self._spy()
        self.list_calls += 1
        if self.list_error:
            raise self.list_error
        start = int(next_token or 0)
        idx = sorted(self.data)[start:start + self.page_size]
        nxt = str(start + self.page_size) if start + self.page_size < len(self.data) else None
        return [BlockRef(i, f"tok-{i}") for i in idx], nxt

    def read_block(self, snapshot_id, ref):
        self._spy()
        self.read_calls += 1
        self.read_indexes.append(ref.index)
        if self.read_error:
            raise self.read_error
        data = self.data[ref.index]
        return (data + b"!" if ref.index in self.corrupt else data), b64(data), self.algorithm


def run(reader, ledger=None, **kw):
    ledger = ledger or InMemoryBudgetLedger()
    return check_block_integrity(reader, ledger, volume_id="vol-1", snapshot_id="snap-1", day=DAY, account=ACCT, region=REGION, **kw), ledger


def reserve_n(ledger, n, check="vol-1:snap-1"):
    for _ in range(n):
        ledger.reserve(check_id=check, api="GetSnapshotBlock", day=DAY, account=ACCT, region=REGION)


def test_a_small_snapshot_is_read_in_full_and_succeeds_at_block_integrity_only():
    reader = FakeReader(10)
    res, ledger = run(reader)
    assert (res.check.status, res.check.level) == ("SUCCEEDED", "block_integrity")
    assert (res.blocks_read, res.blocks_total) == (10, 10)
    assert ledger.used_for_check("vol-1:snap-1") == 11                                            # 목록 1 + 블록 10


def test_the_result_is_never_content_level():
    """체크섬이 맞아도 「원본과 같다」는 뜻이 아니다 — 어떤 결과도 content를 주장하지 않는다."""
    for reader in (FakeReader(10), FakeReader(0), FakeReader(5, corrupt={2}), FakeReader(5, list_error=AccessDenied("x"))):
        res, _ = run(reader)
        assert res.check.level != "content" and res.check.level in RESTORE_LEVELS


def test_a_large_snapshot_is_sampled_evenly_within_the_per_check_budget():
    reader = FakeReader(5000)
    res, ledger = run(reader)
    assert (res.check.status, res.check.level) == ("SUCCEEDED", "block_integrity")
    assert res.blocks_total == 5000 and res.blocks_read == CALLS_PER_CHECK - 1                  # 목록 1회를 뺀 나머지
    assert ledger.used_for_check("vol-1:snap-1") == CALLS_PER_CHECK
    got = reader.read_indexes
    assert got[0] == 0 and len(set(got)) == len(got) and got == sorted(got)
    assert max(got) > 5000 * 0.9 and 2400 < got[len(got) // 2] < 2600                             # 처음부터 끝까지 고르게


def test_a_corrupted_sampled_block_fails_the_check():
    res, _ = run(FakeReader(10, corrupt={4}))
    assert (res.check.status, res.check.reason) == ("FAILED", "block_checksum_mismatch")


def test_an_unsupported_checksum_algorithm_fails_instead_of_passing():
    res, _ = run(FakeReader(3, algorithm="CRC32"))
    assert (res.check.status, res.check.reason) == ("FAILED", "block_checksum_algorithm_unsupported")


def test_a_snapshot_with_no_blocks_fails():
    res, _ = run(FakeReader(0))
    assert (res.check.status, res.check.level, res.check.reason) == ("FAILED", "block_integrity", "no_blocks")


@pytest.mark.parametrize("where", ["list_error", "read_error"])
def test_a_denied_block_read_means_not_checked_and_reports_shallow(where):
    res, _ = run(FakeReader(5, **{where: AccessDenied("ebs:GetSnapshotBlock")}))
    assert (res.check.level, res.check.reason) == ("shallow", "block_read_denied") and res.blocks_read == 0


def test_other_errors_fail_the_check_with_the_failing_step():
    assert run(FakeReader(5, list_error=CloudTimeout("t")))[0].check.reason == "block_list_failed:CloudTimeout"
    assert run(FakeReader(5, read_error=CloudTimeout("t")))[0].check.reason == "block_read_failed:CloudTimeout"
    assert run(FakeReader(5, list_error=CloudTimeout("t")))[0].check.status == "FAILED"


def test_every_call_is_reserved_on_the_ledger_before_it_is_made():
    ledger = InMemoryBudgetLedger()
    reader = FakeReader(6, ledger=ledger)
    run(reader, ledger)
    assert reader.seen == list(range(1, 8))                                                         # i번째 호출 순간 원장에 이미 i개 예약이 있다


def test_pagination_counts_each_list_call():
    reader = FakeReader(10, page_size=3)
    res, ledger = run(reader)
    assert reader.list_calls == 4 and ledger.used_for_check("vol-1:snap-1") == 4 + 10 and res.blocks_total == 10


def test_a_check_whose_budget_is_already_spent_makes_no_call_and_is_not_a_success():
    ledger = InMemoryBudgetLedger()
    reserve_n(ledger, CALLS_PER_CHECK)
    reader = FakeReader(10)
    res, _ = run(reader, ledger)
    assert res.check.status == "BUDGET_EXHAUSTED" and res.check.status not in ("SUCCEEDED", "FAILED")
    assert (reader.list_calls, reader.read_calls) == (0, 0)


def test_running_the_same_check_twice_continues_the_budget_instead_of_resetting_it():
    ledger = InMemoryBudgetLedger()
    first, _ = run(FakeReader(5000), ledger)
    assert first.check.status == "SUCCEEDED"
    reader = FakeReader(5000)
    second, _ = run(reader, ledger)                                                                 # 같은 check_id — 상한이 이어진다
    assert second.check.status == "BUDGET_EXHAUSTED" and (reader.list_calls, reader.read_calls) == (0, 0)


def test_the_daily_budget_stops_a_check_in_the_middle_and_it_is_not_reported_as_a_pass():
    ledger = InMemoryBudgetLedger()
    for i in range(CALLS_PER_DAY - 5):
        ledger.reserve(check_id=f"other-{i // 64}:snap-{i // 64}", api="GetSnapshotBlock", day=DAY, account=ACCT, region=REGION)
    reader = FakeReader(100)
    res, _ = run(reader, ledger)
    assert res.check.status == "BUDGET_EXHAUSTED"
    assert (reader.list_calls, reader.read_calls) == (1, 4)                                         # 남은 5회: 목록 1 + 블록 4, 그 뒤 호출 없음


def test_a_partial_read_never_returns_success_even_if_every_block_read_so_far_matched():
    ledger = InMemoryBudgetLedger()
    for i in range(CALLS_PER_DAY - 3):
        ledger.reserve(check_id=f"other-{i // 64}:snap-{i // 64}", api="GetSnapshotBlock", day=DAY, account=ACCT, region=REGION)
    res, _ = run(FakeReader(50), ledger)
    assert res.check.status != "SUCCEEDED" and res.blocks_read == 2


def test_the_check_id_is_volume_and_snapshot():
    ledger = InMemoryBudgetLedger()
    run(FakeReader(2), ledger)
    assert {r["check_id"] for r in ledger.records()} == {"vol-1:snap-1"}


class _FinishFails(InMemoryBudgetLedger):
    """호출 결과를 원장에 저장하지 못하는 원장(디스크 오류). `fail_api`의 결과 기록만 실패한다."""

    def __init__(self, fail_api):
        super().__init__()
        self.fail_api = fail_api

    def finish(self, reservation, *, ok):
        if reservation.api == self.fail_api:
            return False
        return super().finish(reservation, ok=ok)


@pytest.mark.parametrize("api", ["GetSnapshotBlock", "ListSnapshotBlocks"])
def test_a_check_stops_and_is_not_a_success_when_a_call_result_cannot_be_recorded(api):
    """#310 자동 리뷰: 호출은 성공했는데 결과를 원장에 저장하지 못하면 검사를 계속해 성공으로 끝내지 않는다(감사 기록과 결과가 어긋난다)."""
    reader = FakeReader(5)
    result, _ = run(reader, ledger=_FinishFails(api))
    assert result.check.status != "SUCCEEDED" and result.check.reason == "ledger_record_failed"
    assert reader.read_calls <= 1 and (api == "GetSnapshotBlock" or reader.read_calls == 0)        # 저장하지 못한 뒤에는 더 읽지 않는다


@pytest.mark.parametrize("where,error", [
    ("ListSnapshotBlocks", AccessDenied("ebs:ListSnapshotBlocks")), ("ListSnapshotBlocks", CloudTimeout("list")),
    ("GetSnapshotBlock", AccessDenied("ebs:GetSnapshotBlock")), ("GetSnapshotBlock", CloudTimeout("read"))])
def test_a_call_error_path_also_puts_a_failed_result_record_first(where, error):
    """#310 2차 자동 리뷰(선택): 권한 거부·호출 오류 경로에서도 결과를 원장에 남기지 못했으면 그 사실이 먼저 보고된다(「검사하지 않음」·호출 실패로 가리지 않는다)."""
    reader = FakeReader(5, list_error=error if where == "ListSnapshotBlocks" else None, read_error=error if where == "GetSnapshotBlock" else None)
    result, _ = run(reader, ledger=_FinishFails(where))
    assert result.check.status != "SUCCEEDED" and result.check.reason == "ledger_record_failed"


# ---- 원장 예외 — 검사기 밖으로 새면 호출자가 죽는다(S2b에서 어댑터 연결 전에 닫는다) ----
class _ReserveFails(InMemoryBudgetLedger):
    """예약을 저장하지 못하는 원장(디스크 오류). 예약이 없으면 호출도 없어야 한다."""

    def __init__(self, error, *, after=0):
        super().__init__()
        self.error, self.after, self.n = error, after, 0

    def reserve(self, **kw):
        self.n += 1
        if self.n > self.after:
            raise self.error
        return super().reserve(**kw)


@pytest.mark.parametrize("after", [0, 1])                                                           # 목록 예약에서·블록 예약에서
def test_a_reservation_that_cannot_be_saved_ends_the_check_without_a_call_or_an_exception(after):
    reader = FakeReader(5)
    result, _ = run(reader, ledger=_ReserveFails(OSError("disk full"), after=after))
    assert result.check.status == "FAILED" and result.check.reason == "ledger_unavailable"
    assert result.check.level == "block_integrity"
    assert (reader.list_calls, reader.read_calls) == (after, 0)                                      # 예약하지 못한 호출은 나가지 않았다


class _UsedFails(InMemoryBudgetLedger):
    def __init__(self, error):
        super().__init__()
        self.error = error

    def used_for_check(self, check_id):
        raise self.error


def test_a_ledger_that_cannot_be_read_for_the_check_total_is_a_hold_not_an_exception():
    from server_guard.restore_budget import RestoreCheckBudget
    reader = FakeReader(5)
    result, _ = run(reader, ledger=_UsedFails(RestoreCheckBudget("ledger_unreadable")))
    assert result.check.status == "BUDGET_EXHAUSTED" and reader.read_calls == 0
    reader = FakeReader(5)
    result, _ = run(reader, ledger=_UsedFails(OSError("disk")))
    assert result.check.status == "FAILED" and result.check.reason == "ledger_unavailable" and reader.read_calls == 0


# ---- 자정 경계 — #313 자동 리뷰(선택 개선): 호출마다 그 시각의 UTC 날짜로 예약한다(검사 시작일로 묶지 않는다) ----
def test_every_call_is_reserved_with_the_utc_day_at_that_moment():
    days = iter(["2026-12-07", "2026-12-07", "2026-12-08", "2026-12-08"])                           # 목록·첫 블록은 자정 전, 다음 블록부터 자정 뒤
    ledger = InMemoryBudgetLedger()
    reader = FakeReader(3)
    res = check_block_integrity(reader, ledger, volume_id="vol-1", snapshot_id="snap-1", day=lambda: next(days), account=ACCT, region=REGION)
    assert res.check.status == "SUCCEEDED"
    assert [(r["api"], r["day"]) for r in ledger.records()] == [
        ("ListSnapshotBlocks", "2026-12-07"), ("GetSnapshotBlock", "2026-12-07"), ("GetSnapshotBlock", "2026-12-08"), ("GetSnapshotBlock", "2026-12-08")]


def test_a_day_that_is_not_a_valid_date_never_reaches_a_call():
    reader = FakeReader(3)
    with pytest.raises(ValueError):                                                                  # 원장이 날짜 형식을 거부한다(호출 전)
        check_block_integrity(reader, InMemoryBudgetLedger(), volume_id="vol-1", snapshot_id="snap-1", day=lambda: "not-a-day", account=ACCT, region=REGION)
    assert reader.list_calls == 0
