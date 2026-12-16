"""`content` 검증기(S4, D-100 ④·복원 검사 2단계 설계 3절) 모의 시험 — **실제 AWS를 부르지 않는다**(`MockIsolatedRestore`).

불변 조건(설계 3-2·3-3, 소유자 결정 ①~⑥ 권고안):
1. 임시 자원을 만들기 **전에** 의도를 디스크에 남기고, 저장하지 못하면 아무것도 만들지 않는다.
2. 과금 호출(볼륨 복원·임시 서버 실행)마다 영속 예약을 먼저 남기고, 검사 1회·하루 상한에 닿으면 보류(`BUDGET_EXHAUSTED`)다. 같은 검사 재시도도 상한을 이어 쓴다.
3. 성공·실패 모두 임시 자원을 지우고 **다시 조회**한다. 남았거나 확인하지 못하면 성공이 아니다.
4. 중단된 검사는 의도 기록과 **태그로 찾은** 임시 자원만 정리하고 새로 만들지 않는다.
5. 기준 목록이 있어야 `content`다. 없으면 새 등급 `filesystem_readable`까지만 주장하고(결정 ①) `content`로 부르지 않는다.
6. 15분 안에 결과가 오지 않거나 결과를 읽지 못하면(결과 불명) 성공이 아니다.
7. 기준도 비고 복원도 비어 대조가 성공한 경우는 `content`가 아니다(`no_files`, 거짓 성공 방지 — #346 리뷰). 비어 있지 않은 기준과 빈 복원은 기존대로 `manifest_mismatch:files`.
8. 의도 기록이 손상돼도(`IntentLogUnreadable`) 일반 검사(`check_content`)의 호출자는 예외 대신 결과를 받는다. 자원을 만들기 전이면 아무것도 만들지 않고, 정리 뒤면 정리 결과를 잃지 않는다. 시작 복구(`recover_content_checks`)는 예외를 그대로 낸다(시작을 멈추는 쪽).
9. (알려진 한계, 시험으로 고정) 정리 뒤 재조회는 한 번이고 비면 의도를 닫는다. 목록 반영 지연으로 가려진 자원은 열린 의도만 보는 시작 복구도 찾지 못한다 — S5 전에 늦은 재확인을 설계한다.
"""
from __future__ import annotations

import pytest

from server_guard.content_check import (BUDGET_EXHAUSTED, CHECK_MINUTES, CHECKS_PER_DAY, FileContentLedger, InMemoryContentLedger, check_content,
                                        parse_result, recover_content_checks)
from server_guard.content_check_mock import MockIsolatedRestore
from server_guard.executor import DurableIntentLog, IntentLog, IntentLogUnreadable
from server_guard.manifest import build_manifest
from server_guard.model import RESTORE_LEVELS, restore_depth_ok
from server_guard.port import AccessDenied, CloudUnavailable

ENTRIES = [("/a", 10, "aa"), ("/b", 20, "bb")]
REF = build_manifest(ENTRIES)
ACCT, REGION, DAY = "123456789012", "ap-southeast-2", "2026-12-13"


class Crash(BaseException):
    """프로세스가 도중에 죽은 것(검사기가 삼키면 안 된다)."""


class Clock:
    def __init__(self):
        self.t = 0.0

    def sleep(self, s):
        self.t += s

    def now(self):
        return self.t


def creates(port):
    """임시 자원을 만든 호출(조회·삭제는 세지 않는다)."""
    return [c for c in port.calls if c[0] in ("restore_volume", "launch_checker")]


def run(port=None, ledger=None, intents=None, *, reference=REF, volume="vol-1", snap="snap-1", clock=None, day=DAY):
    port = port or MockIsolatedRestore(ENTRIES)
    ledger = ledger or InMemoryContentLedger()
    intents = intents if intents is not None else IntentLog()
    clock = clock or Clock()
    res = check_content(port, ledger, intents, volume_id=volume, snapshot_id=snap, reference=reference, day=day, account=ACCT, region=REGION,
                        sleep=clock.sleep, monotonic=clock.now)
    return res, port, ledger, intents


# ── 성공·등급 ──
def test_a_matching_reference_is_content_and_leaves_nothing_behind():
    res, port, _, intents = run()
    assert (res.check.status, res.check.level) == ("SUCCEEDED", "content")
    assert port.live() == [] and intents.pending() == []


def test_a_restore_that_differs_from_the_reference_fails():
    res, port, _, _ = run(port=MockIsolatedRestore([("/a", 10, "aa")]))
    assert res.check.status == "FAILED" and res.check.reason.startswith("manifest_mismatch")
    assert port.live() == []


def test_without_a_reference_only_the_new_filesystem_readable_level_is_claimed_never_content():
    res, port, _, _ = run(reference=None)
    assert (res.check.status, res.check.level, res.check.reason) == ("SUCCEEDED", "filesystem_readable", "no_reference_manifest")
    assert not restore_depth_ok(res.check.level, "content")                      # 기본 요구 깊이 content에는 못 미친다 → 삭제는 보류
    assert restore_depth_ok(res.check.level, "block_integrity")
    assert port.live() == []


def test_the_new_level_sits_between_block_integrity_and_content():
    assert RESTORE_LEVELS == ("shallow", "block_integrity", "filesystem_readable", "content")


def test_an_empty_restore_is_not_readable_evidence_without_a_reference():
    res, _, _, _ = run(port=MockIsolatedRestore([]), reference=None)
    assert res.check.status == "FAILED" and res.check.reason == "no_files"


def test_an_empty_reference_and_an_empty_restore_is_not_content():
    empty = build_manifest([])
    assert empty["files"] == 0
    res, port, _, intents = run(port=MockIsolatedRestore([]), reference=empty)
    assert res.check.status == "FAILED" and res.check.reason == "no_files"
    assert not restore_depth_ok(res.check.level, "content")
    assert port.live() == [] and intents.pending() == []


def test_a_non_empty_reference_with_an_empty_restore_still_reports_the_mismatch():
    res, *_ = run(port=MockIsolatedRestore([]))
    assert res.check.status == "FAILED" and res.check.reason == "manifest_mismatch:files"


# ── 의도·예약 ──
def test_a_failed_intent_write_creates_nothing_and_spends_no_budget():
    class Broken(IntentLog):
        def record(self, *a, **k):
            raise OSError("disk full")
    port, ledger = MockIsolatedRestore(ENTRIES), InMemoryContentLedger()
    res, *_ = run(port=port, ledger=ledger, intents=Broken())
    assert res.check.status == "FAILED" and res.check.reason == "intent_unavailable"
    assert port.calls == [] and ledger.records() == []


def test_the_intent_is_on_disk_before_the_first_temp_resource_exists(tmp_path):
    seen = {}
    intents = DurableIntentLog(tmp_path / "intents.json")
    port = MockIsolatedRestore(ENTRIES)
    original = port.restore_volume

    def spy(*a, **k):
        seen["pending"] = DurableIntentLog(tmp_path / "intents.json").pending()      # 다른 객체로 파일을 다시 읽는다
        return original(*a, **k)
    port.restore_volume = spy
    run(port=port, intents=intents)
    assert seen["pending"] and seen["pending"][0]["action"] == "content_check"


def test_every_paid_call_is_reserved_before_it_is_made():
    ledger = InMemoryContentLedger()
    port = MockIsolatedRestore(ENTRIES)
    orig_restore, orig_launch = port.restore_volume, port.launch_checker
    seen = []

    def spy_restore(*a, **k):
        seen.append(("CreateVolume", [r["api"] for r in ledger.records()]))
        return orig_restore(*a, **k)

    def spy_launch(*a, **k):
        seen.append(("RunInstances", [r["api"] for r in ledger.records()]))
        return orig_launch(*a, **k)
    port.restore_volume, port.launch_checker = spy_restore, spy_launch
    run(port=port, ledger=ledger)
    assert seen == [("CreateVolume", ["CreateVolume"]), ("RunInstances", ["CreateVolume", "RunInstances"])]
    assert all(r["state"] == "done" for r in ledger.records())


def test_the_second_run_of_the_same_check_is_held_by_the_per_check_cap_and_creates_nothing():
    ledger = InMemoryContentLedger()
    run(ledger=ledger)
    port = MockIsolatedRestore(ENTRIES)
    res, *_ = run(port=port, ledger=ledger)
    assert res.check.status == BUDGET_EXHAUSTED and res.check.reason == "restore_check_budget"
    assert creates(port) == [] and port.live() == []


def test_the_per_check_cap_survives_a_restart(tmp_path):
    run(ledger=FileContentLedger(tmp_path / "ledger.json"))
    res, port, *_ = run(ledger=FileContentLedger(tmp_path / "ledger.json"), port=MockIsolatedRestore(ENTRIES))
    assert res.check.status == BUDGET_EXHAUSTED and creates(port) == []


def test_the_daily_cap_holds_a_different_check_on_the_same_day():
    ledger = InMemoryContentLedger()
    for i in range(CHECKS_PER_DAY):
        res, *_ = run(ledger=ledger, snap=f"snap-{i}")
        assert res.check.status == "SUCCEEDED"
    port = MockIsolatedRestore(ENTRIES)
    res, *_ = run(ledger=ledger, snap="snap-next", port=port)
    assert res.check.status == BUDGET_EXHAUSTED and creates(port) == []
    res2, *_ = run(ledger=ledger, snap="snap-next", day="2026-12-14")            # 다음 날은 새로 센다
    assert res2.check.status == "SUCCEEDED"


def test_a_ledger_that_cannot_record_the_result_stops_the_check_and_still_cleans_up():
    class Lossy(InMemoryContentLedger):
        def finish(self, reservation, *, ok):
            return False
    res, port, *_ = run(ledger=Lossy())
    assert res.check.status == "FAILED" and res.check.reason == "ledger_record_failed"
    assert port.live() == []


# ── 호출 실패 ──
def test_a_failed_volume_restore_fails_the_check_and_leaves_nothing():
    port = MockIsolatedRestore(ENTRIES, fail_restore=CloudUnavailable("x"))
    res, *_ = run(port=port)
    assert res.check.status == "FAILED" and res.check.reason.startswith("restore_volume_failed")
    assert port.live() == []


def test_a_denied_launch_deletes_the_restored_volume():
    port = MockIsolatedRestore(ENTRIES, fail_launch=AccessDenied("x"))
    res, *_ = run(port=port)
    assert res.check.status == "FAILED" and res.check.reason.startswith("launch_failed")
    assert port.live() == []


# ── 결과 불명·시간 ──
def test_no_result_within_the_time_limit_fails_and_cleans_up():
    clock = Clock()
    port = MockIsolatedRestore(ENTRIES, never_ready=True)
    res, *_ = run(port=port, clock=clock)
    assert res.check.status == "FAILED" and res.check.reason == "result_timeout"
    assert clock.t >= CHECK_MINUTES * 60 and port.live() == []


def test_an_unreadable_result_is_unknown_not_success():
    port = MockIsolatedRestore(ENTRIES, read_error=CloudUnavailable("x"))
    res, *_ = run(port=port)
    assert res.check.status == "FAILED" and res.check.reason in ("result_unreadable", "result_timeout") and port.live() == []


@pytest.mark.parametrize("raw", ["", "files=1", "files=-1;bytes=1;checksum=" + "a" * 64, "files=1;bytes=1;checksum=zz", "files=1;bytes=1;checksum=" + "a" * 64 + ";x=1",
                                 "files=a;bytes=1;checksum=" + "a" * 64, "error:mount_failed",
                                 "files=1;bytes=1;checksum=" + "a" * 64 + "\n",                      # 끝 줄바꿈은 한 줄 모양이 아니다
                                 "files=\uff11;bytes=1;checksum=" + "a" * 64, "files=1;bytes=\u0661;checksum=" + "a" * 64,          # 전각·아랍 숫자
                                 "error:mount_failed\n"])
def test_a_malformed_or_error_result_is_a_failure(raw):
    with pytest.raises(ValueError):
        parse_result(raw)
    res, port, *_ = run(port=MockIsolatedRestore(ENTRIES, raw_result=raw))
    assert res.check.status == "FAILED" and res.check.reason.startswith("result_") and port.live() == []


# ── 정리·재조회 ──
def test_a_cleanup_failure_is_not_success_and_keeps_the_intent_open():
    port = MockIsolatedRestore(ENTRIES, fail_delete=CloudUnavailable("x"))
    res, _, _, intents = run(port=port)
    assert res.check.status == "FAILED" and res.check.reason == "temp_resources_left" and res.temps_left
    assert intents.pending()                                                     # 복구가 이어서 정리한다


def test_an_unverifiable_leftover_check_is_not_success():
    port = MockIsolatedRestore(ENTRIES, fail_list=CloudUnavailable("x"))
    res, _, _, intents = run(port=port)
    assert res.check.status == "FAILED" and res.check.reason == "temp_resources_unverified" and intents.pending()


def test_a_delete_that_returns_but_leaves_the_resource_is_caught_by_the_recheck():
    port = MockIsolatedRestore(ENTRIES, delete_is_noop=True)
    res, *_ = run(port=port)
    assert res.check.status == "FAILED" and res.check.reason == "temp_resources_left"


class _LaggingList(MockIsolatedRestore):
    """목록 조회가 반영 지연으로 막 만든 자원을 아직 보여 주지 않는 포트(🟡 가정 — 실제 호출로 확인하지 못함)."""

    def list_temps(self, request_id):
        self.calls.append(("list_temps", request_id))
        return []


def test_a_lagging_list_closes_the_intent_and_recovery_does_not_find_the_hidden_resource():
    """알려진 한계(D-114 ⑤, K-35): 재조회는 한 번이고 비어 있으면 의도를 닫는다. 시작 복구는 열린 의도만 다루므로 가려진 자원을 다시 찾지 않는다 — 고쳐지면 이 시험을 바꾼다."""
    port = _LaggingList(ENTRIES)
    res, _, _, intents = run(port=port)
    assert res.check.status == "SUCCEEDED" and res.temps_left == ()
    assert intents.pending() == []                                              # 비어 보여서 의도를 닫았다
    assert port.live()                                                          # 실제로는 임시 자원이 남아 있다
    assert recover_content_checks(port, intents) == [] and port.live()          # 복구는 닫힌 의도를 보지 않는다


def test_temp_resources_are_isolated_and_tagged():
    port = MockIsolatedRestore(ENTRIES)
    run(port=port)
    for kind, tags in port.created_tags:
        assert tags["env"] == "test" and tags["purpose"] == "restore-check" and tags["cleanup-request-id"].startswith("content-")
        if kind == "instance":
            assert tags["isolated"] == "no-inbound-no-public-ip"


# ── 중단 복구 ──
def test_a_crash_right_after_creating_is_cleaned_by_recovery_using_tags_and_creates_nothing_new():
    port = MockIsolatedRestore(ENTRIES, crash_after_launch=Crash)
    intents = IntentLog()
    ledger = InMemoryContentLedger()
    with pytest.raises(Crash):
        run(port=port, intents=intents, ledger=ledger)
    assert port.live() and intents.pending()
    port.crash_after_launch = None
    made = len(port.calls)
    out = recover_content_checks(port, intents)
    assert port.live() == [] and intents.pending() == []
    assert out and out[0].check.reason == "recovered_cleaned"
    assert [c for c in port.calls[made:] if c[0] in ("restore_volume", "launch_checker")] == []        # 새로 만들지 않는다


def test_recovery_deletes_only_what_the_tag_of_that_check_finds():
    port = MockIsolatedRestore(ENTRIES, crash_after_launch=Crash)
    intents = IntentLog()
    with pytest.raises(Crash):
        run(port=port, intents=intents)
    other = port.add_foreign(tags={"env": "test", "purpose": "restore-check", "cleanup-request-id": "content-other:check"})
    mine_untagged = port.add_foreign(tags={"env": "test"})
    recover_content_checks(port, intents)
    assert set(port.live()) == {other, mine_untagged}


def test_recovery_that_cannot_delete_keeps_the_intent_and_reports_it():
    port = MockIsolatedRestore(ENTRIES, crash_after_launch=Crash)
    intents = IntentLog()
    with pytest.raises(Crash):
        run(port=port, intents=intents)
    port.crash_after_launch, port.fail_delete = None, CloudUnavailable("x")
    out = recover_content_checks(port, intents)
    assert intents.pending()
    assert out[0].check.status == "FAILED" and out[0].check.reason == "temp_resources_left"


def test_a_new_check_for_the_same_snapshot_after_a_crash_does_not_create_more():
    port = MockIsolatedRestore(ENTRIES, crash_after_launch=Crash)
    intents, ledger = IntentLog(), InMemoryContentLedger()
    with pytest.raises(Crash):
        run(port=port, intents=intents, ledger=ledger)
    port.crash_after_launch = None
    made = len([c for c in port.calls if c[0] in ("restore_volume", "launch_checker")])
    res, *_ = run(port=port, intents=intents, ledger=ledger)
    assert res.check.status == "FAILED" and res.check.reason == "previous_check_unfinished"
    assert len([c for c in port.calls if c[0] in ("restore_volume", "launch_checker")]) == made and port.live() == []


def test_a_budget_that_runs_out_between_the_two_calls_holds_the_check_and_removes_the_restored_volume():
    class OneCall(InMemoryContentLedger):
        PER_CHECK = 1                                                                # 볼륨 복원은 되고 임시 서버 실행에서 상한에 닿는다
    ledger, port = OneCall(), MockIsolatedRestore(ENTRIES)
    res, _, _, intents = run(port=port, ledger=ledger)
    assert res.check.status == BUDGET_EXHAUSTED and res.check.reason == "restore_check_budget"
    assert [c[0] for c in creates(port)] == ["restore_volume"]                       # 서버는 부르지 않았다
    assert port.live() == [] and intents.pending() == []                              # 이미 만든 볼륨은 정리한다


def test_the_launch_caps_are_the_recommended_small_ones():
    assert CHECK_MINUTES == 15 and CHECKS_PER_DAY >= 1


def test_the_temp_server_is_deleted_before_its_volume():
    port = MockIsolatedRestore(ENTRIES)
    run(port=port)
    deletes = [rid for name, rid in port.calls if name == "delete_temp"]
    assert deletes and deletes[0].startswith("i-tmp") and deletes[-1].startswith("vol-tmp")          # 붙은 볼륨을 먼저 지우려다 막히지 않게


# ── 의도 기록이 손상됐을 때(#346 리뷰 필수 ②) ──
def corrupt(path):
    path.write_text("{not json", encoding="utf-8")


def test_a_corrupt_intent_log_before_the_check_returns_a_result_and_creates_nothing(tmp_path):
    path = tmp_path / "intents.json"
    intents = DurableIntentLog(path)
    corrupt(path)
    with pytest.raises(IntentLogUnreadable):
        intents.pending()                                                          # 전제: 이 객체는 손상된 파일을 읽으면 예외를 낸다
    port, ledger = MockIsolatedRestore(ENTRIES), InMemoryContentLedger()
    res, *_ = run(port=port, ledger=ledger, intents=intents)
    assert res.check.status == "FAILED" and res.check.reason == "intent_unavailable"
    assert port.calls == [] and ledger.records() == []


def test_an_intent_log_that_cannot_be_read_when_recording_creates_nothing():
    class Unreadable(IntentLog):
        def record(self, *a, **k):
            raise IntentLogUnreadable("x")
    port, ledger = MockIsolatedRestore(ENTRIES), InMemoryContentLedger()
    res, *_ = run(port=port, ledger=ledger, intents=Unreadable())
    assert res.check.status == "FAILED" and res.check.reason == "intent_unavailable"
    assert port.calls == [] and ledger.records() == []


def test_an_intent_log_that_turns_corrupt_during_the_check_keeps_the_result_and_the_cleanup(tmp_path):
    path = tmp_path / "intents.json"
    port = MockIsolatedRestore(ENTRIES)
    original = port.launch_checker

    def spy(*a, **k):
        corrupt(path)                                                              # 임시 자원이 생긴 뒤 의도 기록이 망가진다
        return original(*a, **k)
    port.launch_checker = spy
    res, *_ = run(port=port, intents=DurableIntentLog(path))
    assert (res.check.status, res.check.level) == ("SUCCEEDED", "content")         # 정리는 끝났고 결과는 사라지지 않는다
    assert port.live() == []


def test_an_unfinished_check_whose_intent_cannot_be_closed_still_reports_after_the_cleanup(tmp_path):
    class CannotClose(IntentLog):
        def done(self, request_id):
            raise IntentLogUnreadable("x")
    port = MockIsolatedRestore(ENTRIES, crash_after_launch=Crash)
    intents = CannotClose()
    with pytest.raises(Crash):
        run(port=port, intents=intents)
    port.crash_after_launch = None
    res, *_ = run(port=port, intents=intents)
    assert res.check.status == "FAILED" and res.check.reason == "previous_check_unfinished" and port.live() == []


def test_recovery_does_not_hide_an_unreadable_intent_log_server_start_stops_on_it(tmp_path):
    path = tmp_path / "intents.json"
    intents = DurableIntentLog(path)
    corrupt(path)
    with pytest.raises(IntentLogUnreadable):                                       # 시작 경로(web_backend)가 멈추는 쪽 — 결과 목록으로 바꾸지 않는다
        recover_content_checks(MockIsolatedRestore(ENTRIES), intents)
