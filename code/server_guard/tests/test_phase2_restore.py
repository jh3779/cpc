"""D-114 ⑤. 일시적으로 빈 목록은 정리 성공 증거가 아니다."""
import pytest
from server_guard.content_check import recover_content_checks
from server_guard.content_check_mock import MockIsolatedRestore
from server_guard.executor import DurableIntentLog
from test_content_check import ENTRIES, creates, run


class DelayedInventory(MockIsolatedRestore):
    visible = False

    def list_temps(self, request_id):
        return super().list_temps(request_id) if self.visible else []


@pytest.mark.parametrize("visible_at_start", [True, False])
def test_invisible_temps_cannot_finish_and_recovery_only_cleans(tmp_path, visible_at_start):
    path = tmp_path / "intent.jsonl"
    port = DelayedInventory(ENTRIES)
    port.visible = visible_at_start
    result, _, _, _ = run(port=port, intents=DurableIntentLog(path))
    before = list(creates(port))
    assert len(before) == 2
    restarted = DurableIntentLog(path)
    if visible_at_start:
        assert result.check.status == "SUCCEEDED"
        assert not port.live() and not restarted.pending()
    else:
        assert port.live()
        assert result.check.status != "SUCCEEDED"
        assert len(restarted.pending()) == 1
        port.visible = True
        recover_content_checks(port, restarted)
        assert not port.live() and not DurableIntentLog(path).pending()
    assert recover_content_checks(port, DurableIntentLog(path)) == []
    assert creates(port) == before


def test_same_request_tag_is_not_ownership():
    port = MockIsolatedRestore(ENTRIES)
    rid = port.add_foreign({"cleanup-request-id": "content-vol-1:snap-1"})
    result, _, _, intents = run(port=port)
    assert result.check.status == "FAILED" and intents.pending()
    assert rid in port.live() and ("delete_temp", rid) not in port.calls


def test_recovery_skips_active_check_and_second_request_cannot_create(tmp_path):
    path = tmp_path / "intents"
    port = MockIsolatedRestore(ENTRIES)
    launch = port.launch_checker

    def concurrent(*args):
        assert recover_content_checks(port, DurableIntentLog(path)) == []
        blocked, *_ = run(port=port, intents=DurableIntentLog(path))
        assert blocked.check.reason == "check_in_progress"
        return launch(*args)

    port.launch_checker = concurrent
    assert run(port=port, intents=DurableIntentLog(path))[0].check.status == "SUCCEEDED"
    assert len(creates(port)) == 2 and not port.live()


def test_delayed_reconciliation_uses_the_original_attempt_only(tmp_path):
    port = DelayedInventory(ENTRIES)
    journal = DurableIntentLog(tmp_path / "intents")
    run(port=port, intents=journal)
    waits = []

    def advance(seconds):
        waits.append(seconds)
        if len(waits) == 2:
            port.visible = True

    result, = recover_content_checks(port, journal, sleep=advance, retry_delays=(1, 2, 4))
    assert waits == [1, 2] and not journal.pending() and not port.live()
    assert result.check.status == "FAILED" and len(creates(port)) == 2


def test_missing_creation_history_never_closes_previous_attempt(tmp_path):
    journal = DurableIntentLog(tmp_path / "intents")
    run(port=DelayedInventory(ENTRIES), intents=journal)
    result, = recover_content_checks(MockIsolatedRestore(ENTRIES), journal)
    assert result.check.reason == "temp_resources_unverified" and journal.pending()


def test_partial_creation_history_cannot_confirm_hidden_resources(tmp_path):
    class Incomplete(DelayedInventory):
        def created_temps(self, request_id):
            return frozenset({("volume", "unrelated")})

    port = Incomplete(ENTRIES)
    journal = DurableIntentLog(tmp_path / "journal")
    result, _, _, _ = run(port=port, intents=journal)
    assert result.check.reason == "temp_resources_unverified"
    assert len(port.live()) == 2 and journal.pending()
    assert not any(call[0] == "delete_temp" for call in port.calls)


@pytest.mark.parametrize("stage", ["before", "legacy", "dispatch"])
def test_empty_creation_history_only_closes_a_proven_pre_call_crash(tmp_path, stage):
    path = tmp_path / "intent"
    journal = DurableIntentLog(path)
    port = MockIsolatedRestore(ENTRIES)
    journal.record("job", "content_check", "snapshot", track_creation=stage != "legacy")
    if stage == "dispatch":
        assert journal.dispatching("job")
    result, = recover_content_checks(port, DurableIntentLog(path))
    assert not creates(port)
    assert bool(DurableIntentLog(path).pending()) == (stage != "before")
    if stage == "before":
        assert (result.check.status, result.check.level, result.check.reason) == ("FAILED", "shallow", "recovered_cleaned")


def test_crash_after_launch_recovery_never_claims_filesystem_readable(tmp_path):
    path = tmp_path / "intent"
    port = MockIsolatedRestore(ENTRIES, crash_after_launch=KeyboardInterrupt)
    with pytest.raises(KeyboardInterrupt):
        run(port=port, intents=DurableIntentLog(path))
    assert DurableIntentLog(path).pending()[0]["dispatching"] == "1"
    result, = recover_content_checks(port, DurableIntentLog(path))
    assert (result.check.level, result.check.status) == ("shallow", "FAILED")
    assert not port.live() and not DurableIntentLog(path).pending()
