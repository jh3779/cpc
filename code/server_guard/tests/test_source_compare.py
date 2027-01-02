"""삭제 직전의 마지막 대조(D-149 ⑥) — 판정·횟수 제한·정리. 클라우드는 상태를 가진 가짜 포트다."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest

from server_guard.audit import AuditLog, AuditLogCorrupt
from server_guard.clock import SimClock
from server_guard.executor import DurableIntentLog, Ledger, resume
from server_guard.fake_cloud import FakeCloud
from server_guard.port import CloudTimeout, CloudUnavailable, Resource
from server_guard.restore_budget import RestoreCheckBudget
from server_guard.source_compare import (COMPARES_PER_BACKUP, COMPARES_PER_DAY, PAGES_PER_COMPARE, PAGES_PER_DAY, FileCompareLedger,
                                         InMemoryCompareLedger, SnapshotFacts, compared_source, recover_comparisons)

VOL, BACKUP = "vol-1", "snap-backup"
START = datetime(2026, 12, 29, 3, 0, tzinfo=timezone.utc)


class Died(BaseException):
    """프로세스가 죽은 것처럼 어떤 `except Exception`에도 걸리지 않는다."""


class Port:
    def __init__(self) -> None:
        self.now, self.calls = START, []
        self.tag, self.state = None, "available"
        self.facts = {BACKUP: SnapshotFacts(VOL, True, 8)}
        self.pages = [(False, None)]
        self.latest, self.pending_polls = SnapshotFacts(VOL, True, 8), 0
        self.made, self.gone, self.unknown_creation = {}, set(), False
        self.fail, self.on_page = {}, lambda: None

    def _call(self, name):
        self.calls.append(name)
        if name in self.fail:
            raise self.fail[name]

    def source_state(self, volume_id):
        self._call("state"); return self.state

    def fence(self, volume_id):
        self._call("fence"); return self.tag

    def set_fence(self, volume_id, value):
        self._call("set_fence"); self.tag = value

    def clear_fence(self, volume_id, value):
        self._call("clear_fence")
        if self.tag == value:
            self.tag = None

    def snapshot_source(self, volume_id, tags):
        self._call("snapshot")
        sid = f"snap-{len(self.made)}"
        self.made[sid], self.facts[sid] = tags["cleanup-request-id"], self.latest
        return sid

    def snapshot_facts(self, snapshot_id):
        self._call("facts")
        facts = self.facts[snapshot_id]
        if snapshot_id != BACKUP and self.pending_polls:
            self.pending_polls -= 1
            return SnapshotFacts(facts.volume_id, False, facts.size_gib)
        return facts

    def changed_page(self, backup_id, latest_id, token):
        assert (backup_id, latest_id in self.made) == (BACKUP, True)
        self._call("page"); self.on_page()
        return self.pages[int(token or 0)]

    def created_temps(self, request_id):
        return None if self.unknown_creation else frozenset(("snapshot", s) for s, r in self.made.items() if r == request_id)

    def confirmed_absent(self, kind, resource_id):
        return resource_id in self.gone

    def delete_temp(self, kind, resource_id):
        self._call("delete"); self.gone.add(resource_id)

    def sleep(self, seconds):
        self.now += timedelta(seconds=seconds)

    def left(self):
        return set(self.made) - self.gone


@pytest.fixture
def port():
    return Port()


@pytest.fixture
def intents(tmp_path):
    return DurableIntentLog(tmp_path / "intents.json")


def _audit():
    return AuditLog(lambda: START)


def _compared(port, intents, ledger=None, audit=None, **kw):
    args = {"run_id": uuid4().hex, "volume_id": VOL, "backup_id": BACKUP, "account": "acct", "region": "r", "now": lambda: port.now, "sleep": port.sleep} | kw
    return compared_source(port, ledger or InMemoryCompareLedger(), intents, audit or _audit(), **args)


def _hold(port, intents, ledger=None, **kw):
    with _compared(port, intents, ledger, **kw) as result:
        return result.hold(VOL, BACKUP, port.now)


def _clean(port, intents) -> bool:
    return port.tag is None and not port.left() and not intents.pending()


def test_unchanged_source_passes_and_the_fence_stays_until_the_deletion_is_over(port, intents):
    port.pages, port.pending_polls = [(False, "1"), (False, None)], 2
    with _compared(port, intents) as result:
        assert result.hold(VOL, BACKUP, port.now) is None
        assert port.tag is not None and [e["resource_id"] for e in intents.pending()] == [VOL]
    assert _clean(port, intents) and port.calls.index("set_fence") < port.calls.index("snapshot")


def test_the_result_is_only_for_that_volume_that_backup_and_ten_minutes(port, intents):
    with _compared(port, intents) as r:
        assert r.hold("vol-2", BACKUP, port.now) == r.hold(VOL, "snap-other", port.now) == "source_compare_unknown"
        assert r.hold(VOL, BACKUP, START + timedelta(minutes=10, seconds=-1)) is None
        assert r.hold(VOL, BACKUP, START + timedelta(minutes=10)) == "source_compare_stale"
        assert r.hold(VOL, BACKUP, START - timedelta(seconds=1)) == "source_compare_stale"


def test_the_ten_minutes_start_before_the_snapshot_call(port, intents):
    real = port.snapshot_source
    port.snapshot_source = lambda *a: (port.sleep(120), real(*a))[1]
    with _compared(port, intents) as r:
        assert r.requested_at == START


def test_one_changed_block_holds_and_stops_paying(port, intents):
    port.pages = [(False, "1"), (True, "2"), (False, None)]
    assert _hold(port, intents) == "source_changed"
    assert port.calls.count("page") == 2 and _clean(port, intents)


@pytest.mark.parametrize("change, code", [
    (lambda p: setattr(p, "latest", SnapshotFacts(VOL, True, 16)), "source_changed"),
    (lambda p: setattr(p, "latest", SnapshotFacts("vol-2", True, 8)), "source_compare_unknown"),
    (lambda p: p.facts.update({BACKUP: SnapshotFacts("vol-2", True, 8)}), "source_compare_unknown"),
    (lambda p: p.facts.update({BACKUP: SnapshotFacts(VOL, False, 8)}), "source_compare_unknown"),
    (lambda p: setattr(p, "pages", [(False, "0")]), "source_compare_unknown"),
    (lambda p: setattr(p, "pending_polls", 1000), "source_compare_stale"),
    (lambda p: setattr(p, "on_page", lambda: p.sleep(600)), "source_compare_stale"),
    (lambda p: setattr(p, "state", "in-use"), "source_attached"),
    (lambda p: setattr(p, "on_page", lambda: setattr(p, "state", "in-use")), "source_attached"),
    (lambda p: setattr(p, "on_page", lambda: setattr(p, "tag", None)), "source_fence_missing"),
    (lambda p: setattr(p, "set_fence", lambda *a: None), "source_fence_missing"),
], ids=["grown", "other-latest", "other-backup", "backup-pending", "token-loop", "never-completes", "slow-pages", "attached", "attached-later",
        "fence-removed", "fence-not-written"])
def test_anything_unproven_holds_and_is_cleaned_up(port, intents, change, code):
    change(port)
    assert _hold(port, intents) == code
    assert _clean(port, intents)


@pytest.mark.parametrize("change", [lambda p: setattr(p, "state", "in-use"), lambda p: setattr(p, "set_fence", lambda *a: None)])
def test_nothing_is_paid_for_before_the_fence_is_confirmed(port, intents, change):
    change(port)
    _hold(port, intents)
    assert "snapshot" not in port.calls


def test_waiting_and_repeated_tokens_stop_early(port, intents):
    port.pending_polls = 1000
    _hold(port, intents)
    assert port.now - START <= timedelta(minutes=10)
    port.pending_polls, port.pages = 0, [(False, "0")]
    _hold(port, intents)
    assert port.calls.count("page") == 2


@pytest.mark.parametrize("name", ["fence", "state", "set_fence", "snapshot", "facts", "page"])
def test_a_failed_call_holds(port, intents, name):
    port.fail[name] = CloudUnavailable("x")
    assert _hold(port, intents) == "source_compare_unknown"


def test_a_lock_someone_else_wrote_is_neither_overwritten_nor_removed(port, intents):
    port.tag = "true"
    assert _hold(port, intents) == "source_locked"
    assert port.tag == "true" and "set_fence" not in port.calls and "snapshot" not in port.calls


# ---- 횟수 제한 ----
def test_pages_stop_at_the_limit_without_another_call(port, intents):
    port.pages = [(False, str(i + 1)) for i in range(PAGES_PER_COMPARE + 5)]
    assert _hold(port, intents) == "source_compare_unknown"
    assert port.calls.count("page") == PAGES_PER_COMPARE and _clean(port, intents)


def test_a_backup_is_compared_only_so_many_times_even_when_the_response_is_lost(port, intents):
    port.fail["snapshot"], ledger = CloudTimeout("x"), InMemoryCompareLedger()
    for _ in range(COMPARES_PER_BACKUP + 2):
        assert _hold(port, intents, ledger) == "source_compare_unknown"
    assert port.calls.count("snapshot") == COMPARES_PER_BACKUP


def test_daily_limits_count_each_kind_separately_and_by_request_day(tmp_path):
    ledger = FileCompareLedger(tmp_path / "l.json")
    def reserve(api, check, day="2026-12-29", region="r"):
        ledger.reserve(check_id=check, api=api, day=day, account="acct", region=region)
    for i in range(PAGES_PER_COMPARE):
        reserve("ListChangedBlocks", "w0")
    for i in range(COMPARES_PER_DAY):
        reserve("CreateSnapshot", f"b{i}")
    with pytest.raises(RestoreCheckBudget):
        reserve("CreateSnapshot", "one-more")
    for i in range(PAGES_PER_COMPARE, PAGES_PER_DAY):
        reserve("ListChangedBlocks", f"w{i // PAGES_PER_COMPARE}")
    with pytest.raises(RestoreCheckBudget):
        reserve("ListChangedBlocks", "w-new")
    reserve("ListChangedBlocks", "w-new", day="2026-12-30")
    reserve("ListChangedBlocks", "w-new", region="r2")


def test_pages_after_midnight_count_on_the_new_day(port, intents):
    port.now, ledger = datetime(2026, 12, 29, 23, 59, 30, tzinfo=timezone.utc), InMemoryCompareLedger()
    port.pending_polls = 6
    assert _hold(port, intents, ledger) is None
    assert [(r["api"], r["day"]) for r in ledger.records() if r.get("api")] == [("CreateSnapshot", "2026-12-29"), ("ListChangedBlocks", "2026-12-30")]


def test_an_unwritable_ledger_means_no_paid_call(port, intents):
    class Broken(InMemoryCompareLedger):
        def reserve(self, **kw):
            raise OSError("disk")
    assert _hold(port, intents, Broken()) == "source_compare_unknown"
    assert "snapshot" not in port.calls and _clean(port, intents)


def test_a_result_that_could_not_be_recorded_is_not_a_pass(port, intents):
    class Forgetful(InMemoryCompareLedger):
        def finish(self, reservation, *, ok):
            return False
    assert _hold(port, intents, Forgetful()) == "source_compare_unknown" and _clean(port, intents)


# ---- 정리와 복구 ----
def test_an_unwritable_intent_means_no_tag(port, intents, monkeypatch):
    monkeypatch.setattr(intents, "record", lambda *a, **k: (_ for _ in ()).throw(OSError("disk")))
    assert _hold(port, intents) == "source_compare_unknown" and port.calls == []


def test_a_failed_deletion_inside_still_cleans_up(port, intents):
    with pytest.raises(RuntimeError), _compared(port, intents):
        raise RuntimeError("delete failed")
    assert _clean(port, intents)


@pytest.mark.parametrize("breakage", [
    lambda p: p.fail.update(delete=CloudTimeout("x")), lambda p: p.fail.update(clear_fence=CloudUnavailable("x")),
    lambda p: setattr(p, "unknown_creation", True)], ids=["snapshot", "fence", "creation-unknown"])
def test_unfinished_cleanup_stays_open_blocks_the_next_compare_and_is_recovered(port, intents, tmp_path, breakage):
    breakage(port)
    _hold(port, intents)
    work = [e["request_id"] for e in intents.pending()]
    assert len(work) == 1 and recover_comparisons(lambda run, volume: port, intents) == work
    port.calls.clear()
    assert _hold(port, intents) == "source_compare_unknown" and port.calls == []
    port.fail, port.unknown_creation = {}, False
    assert recover_comparisons(lambda run, volume: port, DurableIntentLog(tmp_path / "intents.json")) == []
    assert _clean(port, DurableIntentLog(tmp_path / "intents.json"))


def test_a_stuck_snapshot_does_not_keep_the_volume_fenced(port, intents):
    port.fail["delete"] = CloudTimeout("x")
    _hold(port, intents)
    assert port.tag is None


def test_only_one_compare_runs_on_a_volume_at_a_time(port, intents, tmp_path, monkeypatch):
    """미완료 기록 조회와 새 기록 추가는 따로 일어난다. 둘 다 「없음」으로 읽어도 두 번째 대조는 첫 대조의 차단 태그를 건드리지 않는다."""
    other = DurableIntentLog(tmp_path / "intents.json")
    monkeypatch.setattr(other, "pending", lambda: [])
    with _compared(port, intents) as first:
        mine, port.tag = port.tag, None                                                  # 두 번째 작업이 태그를 읽은 때는 첫 작업이 쓰기 전이었다
        port.calls.clear()
        assert _hold(port, other) == "source_compare_unknown" and port.calls == []
        port.tag = mine
        assert first.hold(VOL, BACKUP, port.now) is None
        with _compared(port, other, volume_id="vol-2") as elsewhere:                     # 다른 볼륨은 막지 않는다(가짜 포트는 태그가 하나라 여기까지 온다)
            assert elsewhere.code == "source_locked"
    assert _clean(port, intents)


def test_every_paid_call_is_audited_first_under_one_work_id(port, intents):
    audit, ledger = _audit(), InMemoryCompareLedger()
    port.pages = [(False, "1"), (False, None)]
    seen = []
    port.on_page = lambda: seen.append(len(audit.entries))
    with _compared(port, intents, ledger, audit):
        [work] = [e["request_id"] for e in intents.pending()]
    assert [(e["event"], e["request_id"], e["code"]) for e in audit.entries] == [
        ("intent", work, "CreateSnapshot"), ("intent", work, "ListChangedBlocks"), ("intent", work, "ListChangedBlocks")]
    assert seen == [2, 3] and len({e["details"]["reservation"] for e in audit.entries}) == 3


@pytest.mark.parametrize("error", [OSError("disk"), AuditLogCorrupt("chain")])
def test_an_unusable_audit_log_means_no_paid_call(port, intents, error):
    """기록이 깨진 것도 쓰지 못한 것과 같이 그 볼륨의 보류로 돌려준다 — 예외로 올리면 다른 볼륨의 처리까지 멈춘다."""
    class Broken(AuditLog):
        def append(self, *a, **kw):
            raise error
    assert _hold(port, intents, audit=Broken(lambda: START)) == "source_compare_unaudited"
    assert "snapshot" not in port.calls and _clean(port, intents)


def test_recovery_leaves_a_running_compare_alone(port, intents, tmp_path):
    with _compared(port, intents) as r:
        assert recover_comparisons(lambda run, volume: port, DurableIntentLog(tmp_path / "intents.json")) == []
        assert port.tag is not None and port.left() and r.hold(VOL, BACKUP, port.now) is None


def test_recovery_after_death_never_creates(port, intents, tmp_path, monkeypatch):
    port.fail["page"] = Died()
    monkeypatch.setattr("server_guard.source_compare._clean_up", lambda *a: False)
    with pytest.raises(Died):
        _hold(port, intents)
    monkeypatch.undo()
    assert port.tag is not None and port.left()
    port.calls.clear()
    assert recover_comparisons(lambda run, volume: port, DurableIntentLog(tmp_path / "intents.json")) == []
    assert _clean(port, DurableIntentLog(tmp_path / "intents.json")) and not {"snapshot", "page", "set_fence"} & set(port.calls)


def test_recovery_ignores_other_kinds_of_work(port, intents):
    intents.record("r1", "delete", VOL)
    assert recover_comparisons(lambda run, volume: port, intents) == [] and port.calls == [] and len(intents.pending()) == 1


@pytest.mark.parametrize("volume_left", [True, False])
def test_the_delete_recovery_leaves_a_compare_for_its_own_recovery(port, intents, tmp_path, monkeypatch, volume_left):
    """같은 기록 파일을 쓰는 삭제 복구가 먼저 돌아도 대조 기록을 닫거나 「삭제됨」으로 적지 않는다. 닫으면 차단 태그와 임시 스냅샷을 정리할 근거가 사라진다."""
    port.fail["page"] = Died()
    monkeypatch.setattr("server_guard.source_compare._clean_up", lambda *a: False)
    with pytest.raises(Died):
        _hold(port, intents)
    monkeypatch.undo()
    cloud, again, audit = FakeCloud(SimClock()), DurableIntentLog(tmp_path / "intents.json"), _audit()
    if volume_left:
        cloud._resources[VOL] = Resource(VOL, {"env": "test"}, START, kind="volume")
    assert resume(cloud, Ledger(), again, audit) == {} and audit.entries == []
    assert recover_comparisons(lambda run, volume: port, again) == [] and _clean(port, again)


def test_recovery_asks_for_a_port_of_the_interrupted_run(port, intents, tmp_path):
    """차단 태그는 그 실행의 세션만 지울 수 있다. 세션 하나를 얻지 못해도 나머지는 정리한다."""
    ours, other = uuid4().hex, uuid4().hex
    intents.record(f"compare-{other}", "source_compare", "vol-other")
    intents.record(f"compare-{ours}", "source_compare", VOL)
    asked = []

    def port_for(run, volume):
        asked.append((run, volume))
        if run == other:
            raise CloudTimeout("x")
        return port
    assert recover_comparisons(port_for, intents) == [f"compare-{other}"] and asked == [(other, "vol-other"), (ours, VOL)]
    assert [e["request_id"] for e in intents.pending()] == [f"compare-{other}"]


@pytest.mark.parametrize("run_id", ["", "x", "A" * 32, "a" * 31, "a" * 32 + "\n"])
def test_a_run_id_that_is_not_ours_is_refused_before_any_call(port, intents, run_id):
    with pytest.raises(ValueError), _compared(port, intents, run_id=run_id):
        pass
    assert port.calls == [] and intents.pending() == []
