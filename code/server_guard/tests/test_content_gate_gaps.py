"""`content_gate.ContentBackupVerifier`의 빠진 분기를 고정한다 — 변조 시험(`docs/06_qa-release/변조-시험-현황-20261219.md`)에서 기존 시험이 잡지 못한 변조를 잡는다.

기존 `test_content_gate.py`는 모든 검증기를 `day=DAY`(고정 문자열)로 만들어서, **날짜를 주지 않았을 때의 기본값**(그 시각의 UTC 날짜)을 한 번도 쓰지 않는다.
이 기본값이 날짜가 아니라 매번 달라지는 값이면 하루 검사 상한(`CHECKS_PER_DAY`)이 사실상 풀려 과금 호출이 늘 수 있다.

불변 조건:
1. 날짜를 주지 않으면 검사는 **시계가 가리키는 UTC 날짜**로 하루 상한을 센다 — 그날 상한이 찼으면 보류하고 임시 자원을 만들지 않는다.
2. 다른 날의 사용량은 오늘의 상한에 들어가지 않는다.
3. 날짜가 바뀌면(UTC) 새 하루로 센다.
"""
from __future__ import annotations

from datetime import timedelta, timezone

from server_guard.content_check import APIS, CHECKS_PER_DAY, InMemoryContentLedger
from server_guard.content_check_mock import MockIsolatedRestore
from server_guard.content_gate import ContentBackupVerifier
from server_guard.executor import IntentLog
from server_guard.gate import Verdict, evaluate_delete
from server_guard.manifest import build_manifest

from conftest import World

ENTRIES = [("/a", 10, "aa"), ("/b", 20, "bb")]
ACCT, REGION = "123456789012", "ap-southeast-2"


def _used_up(ledger, day):
    for i in range(CHECKS_PER_DAY):
        for api in APIS:
            ledger.finish(ledger.reserve(check_id=f"other-{day}-{i}", api=api, day=day, account=ACCT, region=REGION), ok=True)


def _world(ledger, *, advance=timedelta(0), tz=timezone.utc):
    """날짜를 **주지 않은** 검증기를 꽂은 세계(기본 날짜 = 시계의 UTC 날짜). `tz`는 검증기가 보는 시계의 표기 시간대다(같은 순간)."""
    w = World()
    w.clock.advance(advance)
    vid = w.fake.add_volume(tags={"env": "test"}, age=timedelta(days=12), data_manifest=build_manifest(ENTRIES))
    w.backup(vid, verify=False)
    port = MockIsolatedRestore(ENTRIES)
    w.verifier = ContentBackupVerifier(w.cloud, lambda: w.clock.now().astimezone(tz), port, ledger, IntentLog(), account=ACCT, region=REGION, sleep=lambda s: None)
    return w, vid, port


def _judge(w, vid):
    w.verifier.request(vid)
    return evaluate_delete(cloud=w.cloud, ledger=w.ledger, **w.gate(w.approval(vid), vid, "delete"))


def _today(w):
    return w.clock.now().strftime("%Y-%m-%d")                                     # SimClock은 UTC다


def test_without_a_day_the_limit_of_the_clocks_utc_date_holds_the_delete():
    ledger = InMemoryContentLedger()
    w, vid, port = _world(ledger)
    _used_up(ledger, _today(w))                                                   # 오늘 상한을 다른 검사들이 이미 썼다
    d = _judge(w, vid)
    assert (d.verdict, d.code) == (Verdict.HOLD, "restore_pending")
    assert [c for c in port.calls if c[0] in ("restore_volume", "launch_checker")] == []


def test_without_a_day_the_usage_of_another_day_does_not_count():
    ledger = InMemoryContentLedger()
    w, vid, port = _world(ledger)
    _used_up(ledger, (w.clock.now() - timedelta(days=1)).strftime("%Y-%m-%d"))   # 어제 상한만 찼다
    assert _judge(w, vid).verdict is Verdict.ALLOW


def test_without_a_day_a_new_utc_date_starts_a_new_count():
    ledger = InMemoryContentLedger()
    w, vid, port = _world(ledger)
    first_day = _today(w)
    _used_up(ledger, first_day)
    w.clock.advance(timedelta(days=1))                                            # 시계가 다음 UTC 날짜로 넘어갔다
    assert _today(w) != first_day
    w.backup(vid, verify=False)                                                   # 새 스냅샷(전날 스냅샷은 신선도 한도에 걸릴 수 있다)
    assert _judge(w, vid).verdict is Verdict.ALLOW


def test_without_a_day_the_utc_date_is_used_even_when_the_clock_shows_another_time_zone():
    """시계가 UTC가 아닌 시간대(+09:00)로 표기돼도 날짜는 UTC다 — 현지 날짜로 세면 같은 순간의 상한이 두 날로 갈라져 하루 상한이 두 번 열린다."""
    kst = timezone(timedelta(hours=9))
    ledger = InMemoryContentLedger()
    w, vid, port = _world(ledger, advance=timedelta(hours=7), tz=kst)             # 2026-11-24 16:00 UTC = 2026-11-25 01:00 KST — 날짜가 다르다
    assert w.verifier.now().strftime("%Y-%m-%d") == "2026-11-25" and _today(w) == "2026-11-24"
    _used_up(ledger, _today(w))                                                   # 상한은 UTC 날짜(11-24)에 찼다
    d = _judge(w, vid)
    assert (d.verdict, d.code) == (Verdict.HOLD, "restore_pending")
    assert [c for c in port.calls if c[0] in ("restore_volume", "launch_checker")] == []


def test_a_snapshot_older_than_the_max_age_holds_with_backup_stale_and_a_fresh_one_passes():
    """스냅샷 나이(`BackupStatus.age`)가 게이트의 신선도 한도(24시간)와 비교된다 — 나이가 항상 0으로 읽히면 오래된 백업도 신선하다고 통과한다."""
    def judged(age):
        w = World()
        vid = w.fake.add_volume(tags={"env": "test"}, age=timedelta(days=12), data_manifest=build_manifest(ENTRIES))
        w.backup(vid, age=age, verify=False)
        w.verifier = ContentBackupVerifier(w.cloud, w.clock.now, MockIsolatedRestore(ENTRIES), InMemoryContentLedger(), IntentLog(),
                                           account=ACCT, region=REGION, sleep=lambda s: None)
        return _judge(w, vid)

    assert judged(timedelta(hours=1)).verdict is Verdict.ALLOW                    # 대조군: 신선하면 통과한다
    stale = judged(timedelta(hours=30))
    assert (stale.verdict, stale.code) == (Verdict.HOLD, "backup_stale")
