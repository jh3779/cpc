"""삭제 게이트가 `content` 검증기를 **실제로 거쳐야만** 삭제를 허용한다(WBS 3.1, 모의까지 — 실제 AWS를 부르지 않는다. 어댑터는 S5, 소유자 승인 뒤, DEC-006).

고치기 전에는 `check_content`를 부르는 곳이 시험뿐이라(`grep`), 게이트는 격리 복원이 돌았는지와 무관한 모의 비교(`restore_check_status`)만 읽었다.

불변 조건(이 파일이 고정하는 것 — 게이트·검증기 의미는 바꾸지 않는다):
0. **검증 실패·읽기 실패는 거부가 아니라 보류다**(D-107 (3)①, K-35). 같은 판정(`HOLD`)이어야 하고 `DENY`로 읽히면 안 된다 — 일시적인 읽기 오류가 「백업이 틀렸다」는 최종 거부가 되지 않게 한다.
1. ALLOW는 격리 복원(볼륨 복원+임시 서버)이 **실제로 돌고** 목록이 기준과 같았을 때만 나온다. 복원이 안 돌았으면 ALLOW가 아니다.
2. 목록이 다르거나 임시 자원이 남으면 ALLOW가 아니다. 읽지 못하거나 상한에 닿거나 의도 기록을 못 쓰면 ALLOW가 아니고 **새 임시 자원을 만들지 않는다.**
3. 기준 목록이 없으면 `content`가 아니라 깊이 부족 보류다.
4. 같은 스냅샷의 검사는 한 번만 돈다(상태 조회·판정을 여러 번 불러도 과금 호출은 늘지 않는다).
"""
from __future__ import annotations

from datetime import timedelta

import pytest

from server_guard.content_check import APIS, CHECKS_PER_DAY, InMemoryContentLedger
from server_guard.content_check_mock import MockIsolatedRestore
from server_guard.content_gate import ContentBackupVerifier
from server_guard.executor import IntentLog, IntentLogUnreadable
from server_guard.gate import Verdict, evaluate_delete
from server_guard.manifest import build_manifest
from server_guard.port import CloudUnavailable

from conftest import World

ENTRIES = [("/a", 10, "aa"), ("/b", 20, "bb")]
ACCT, REGION, DAY = "123456789012", "ap-southeast-2", "2026-12-16"


class Clock:
    """대기 시간을 실제로 기다리지 않고 흘려 보내는 가짜 시계(15분 제한 시험이 실제로 15분을 기다리지 않게)."""
    def __init__(self):
        self.t = 0.0

    def sleep(self, s):
        self.t += s

    def now(self):
        return self.t


def build(port=None, *, reference=True, ledger=None, intents=None, request=True):
    """기준 목록을 가진(또는 없는) 볼륨과 그 최신 스냅샷, `content` 검증기를 꽂은 시험 세계."""
    w, clock = World(), Clock()
    vid = w.fake.add_volume(tags={"env": "test"}, age=timedelta(days=12), data_manifest=build_manifest(ENTRIES) if reference else None)
    w.backup(vid, verify=False)
    port = port or MockIsolatedRestore(ENTRIES)
    w.verifier = ContentBackupVerifier(w.cloud, w.clock.now, port, ledger or InMemoryContentLedger(), intents if intents is not None else IntentLog(),
                                       account=ACCT, region=REGION, day=DAY, sleep=clock.sleep, monotonic=clock.now)
    if request:
        w.verifier.request(vid)
    return w, vid, port


def judge(w, vid):
    return evaluate_delete(cloud=w.cloud, ledger=w.ledger, **w.gate(w.approval(vid), vid, "delete"))


def creates(port):
    return [c for c in port.calls if c[0] in ("restore_volume", "launch_checker")]


def test_a_delete_is_allowed_only_after_the_isolated_restore_actually_ran():
    w, vid, port = build()
    d = judge(w, vid)
    assert (d.verdict, d.code) == (Verdict.ALLOW, "ok")
    assert [c[0] for c in creates(port)] == ["restore_volume", "launch_checker"]       # 격리 복원이 실제로 돌았다
    assert port.live() == []                                                           # 임시 자원은 남지 않았다


def test_a_delete_is_not_allowed_when_the_restore_was_never_requested():
    w, vid, port = build(request=False)
    d = judge(w, vid)
    assert (d.verdict, d.code) == (Verdict.HOLD, "restore_pending")
    assert port.calls == []                                                             # 판정만으로 복원을 일으키지 않는다


def test_a_restored_list_that_differs_from_the_reference_is_held_and_leaves_nothing():
    w, vid, port = build(MockIsolatedRestore(ENTRIES + [("/c", 1, "cc")]))
    d = judge(w, vid)
    assert (d.verdict, d.code) == (Verdict.HOLD, "restore_pending")
    assert w.verifier.status(vid).check.reason.startswith("manifest_mismatch")          # 보류해도 이유는 남는다
    assert port.live() == []


def test_without_a_reference_list_the_check_cannot_reach_content_and_the_delete_is_held():
    w, vid, port = build(reference=False)
    d = judge(w, vid)
    assert (d.verdict, d.code) == (Verdict.HOLD, "restore_depth_insufficient")


def test_leftover_temp_resources_hold_the_delete():
    w, vid, port = build(MockIsolatedRestore(ENTRIES, delete_is_noop=True))
    assert (judge(w, vid).verdict, judge(w, vid).code) == (Verdict.HOLD, "restore_pending")


@pytest.mark.parametrize("fault", [dict(read_error=CloudUnavailable("x")), dict(never_ready=True), dict(raw_result="garbage"), dict(raw_result="error:disk")])
def test_an_unreadable_or_malformed_result_holds_the_delete(fault):
    w, vid, port = build(MockIsolatedRestore(ENTRIES, **fault))
    d = judge(w, vid)
    assert (d.verdict, d.code) == (Verdict.HOLD, "restore_pending")                     # 읽기 실패는 거부가 아니라 보류다(D-107)
    assert port.live() == []


def test_the_daily_limit_holds_the_delete_and_creates_nothing_more():
    ledger = InMemoryContentLedger()
    for i in range(CHECKS_PER_DAY):                                                    # 오늘 상한을 다른 검사들이 이미 썼다
        for api in APIS:
            ledger.finish(ledger.reserve(check_id=f"other-{i}", api=api, day=DAY, account=ACCT, region=REGION), ok=True)
    w, vid, port = build(ledger=ledger)
    d = judge(w, vid)
    assert (d.verdict, d.code) == (Verdict.HOLD, "restore_pending")
    assert creates(port) == []


def test_an_unreadable_intent_log_creates_nothing_and_holds_the_delete():
    class Broken(IntentLog):
        def pending(self):
            raise IntentLogUnreadable("x")
    w, vid, port = build(intents=Broken())
    d = judge(w, vid)
    assert (d.verdict, d.code) == (Verdict.HOLD, "restore_pending")
    assert port.calls == []


def test_a_newer_temporary_comparison_snapshot_does_not_replace_the_checked_backup():
    w, vid, _ = build()
    checked = w.verifier.status(vid).snapshot_id
    w.fake.create_snapshot(vid, {"env": "test", "purpose": "restore-check", "provision-id": "check-of-plan-web-1"})
    w.clock.advance(w.fake.snapshot_delay)
    assert w.verifier.status(vid).snapshot_id == checked
    assert judge(w, vid).verdict is Verdict.ALLOW


def test_the_same_snapshot_is_checked_once_however_often_it_is_read():
    w, vid, port = build()
    for _ in range(3):
        w.verifier.request(vid)
        w.verifier.status(vid)
        judge(w, vid)
    assert [c[0] for c in creates(port)] == ["restore_volume", "launch_checker"]
    assert w.verifier.status(vid).check.status == "SUCCEEDED"                          # 다시 요청해도 통과한 결과가 상한 도달 같은 값으로 덮이지 않는다
    assert judge(w, vid).verdict is Verdict.ALLOW


# ── 파이프라인 경로: 게이트가 보류할 것이 확실하면 사람에게 승인을 묻지 않는다(`test_restore_depth_gate.py`의 같은 원칙) ──
def _pipeline(w, vid, channel_answers):
    from server_guard.audit import AuditLog
    from server_guard.pipeline import Pipeline, ScriptedChannel
    from server_guard.provision_expiry import ExpiryProposer
    audit = AuditLog(w.clock.now)
    pl = Pipeline(cloud=w.cloud, clock=w.clock, channel=ScriptedChannel(w.clock, {vid: channel_answers}), audit=audit, verifier=w.verifier, proposer=ExpiryProposer())
    return pl, audit


def _expired_world(port=None, ledger=None):
    w, clock = World(), Clock()
    vid = w.fake.add_volume(tags={"env": "test", "expires": "2000-01-01"}, age=timedelta(days=12), data_manifest=build_manifest(ENTRIES))
    w.verifier = ContentBackupVerifier(w.cloud, w.clock.now, port or MockIsolatedRestore(ENTRIES), ledger or InMemoryContentLedger(), IntentLog(),
                                       account=ACCT, region=REGION, day=DAY, sleep=clock.sleep, monotonic=clock.now)
    return w, vid


def test_the_pipeline_deletes_an_expired_volume_only_after_the_isolated_restore_and_the_approval():
    w, vid = _expired_world()
    pl, audit = _pipeline(w, vid, (1, "approve", "owner"))
    out = {r.resource_id: (r.outcome, r.code) for r in pl.run()}
    assert out[vid] == ("EXECUTED", "ok"), out
    assert [e for e in audit.entries if e["event"] == "owner_asked" and e["resource_id"] == vid]          # 사람에게 물었고
    assert vid not in {r.id for r in w.fake.list_inventory(["volume"])}


def test_when_the_daily_limit_is_reached_the_pipeline_holds_without_asking_a_person():
    ledger = InMemoryContentLedger()
    for i in range(CHECKS_PER_DAY):
        for api in APIS:
            ledger.finish(ledger.reserve(check_id=f"other-{i}", api=api, day=DAY, account=ACCT, region=REGION), ok=True)
    w, vid = _expired_world(ledger=ledger)
    pl, audit = _pipeline(w, vid, (1, "approve", "owner"))
    out = {r.resource_id: (r.outcome, r.code) for r in pl.run()}
    assert out[vid][0] == "HELD", out
    assert [e for e in audit.entries if e["event"] == "owner_asked" and e["resource_id"] == vid] == []         # 보류할 것이 확실한데 승인을 묻지 않는다
    assert vid in {r.id for r in w.fake.list_inventory(["volume"])}


def test_when_the_restore_result_cannot_be_read_the_pipeline_holds_without_asking_a_person():
    w, vid = _expired_world(port=MockIsolatedRestore(ENTRIES, read_error=CloudUnavailable("x")))
    pl, audit = _pipeline(w, vid, (1, "approve", "owner"))
    out = {r.resource_id: (r.outcome, r.code) for r in pl.run()}
    assert out[vid] == ("HELD", "restore_pending"), out
    assert [e for e in audit.entries if e["event"] == "owner_asked" and e["resource_id"] == vid] == []
    assert vid in {r.id for r in w.fake.list_inventory(["volume"])}


def test_when_the_restored_list_differs_the_pipeline_holds_without_asking_a_person():
    w, vid = _expired_world(port=MockIsolatedRestore(ENTRIES + [("/c", 1, "cc")]))
    pl, audit = _pipeline(w, vid, (1, "approve", "owner"))
    out = {r.resource_id: (r.outcome, r.code) for r in pl.run()}
    assert out[vid] == ("HELD", "restore_pending"), out
    assert [e for e in audit.entries if e["event"] == "owner_asked" and e["resource_id"] == vid] == []
