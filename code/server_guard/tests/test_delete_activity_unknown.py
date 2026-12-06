"""삭제 게이트: 멈춰 있지 않은 서버의 마지막 활동 시각을 모르면 지우지 않고 보류한다(D-097).

고치기 전에는 `last_activity_at`이 없으면 「승인 뒤 활동」 비교를 건너뛰어, 백업·승인 조건만 맞으면 삭제가 허용됐다.
"""
from datetime import timedelta

import pytest

from server_guard.executor import IntentLog, execute_delete
from server_guard.gate import Verdict, evaluate_delete

from conftest import World


def world_with_server(*, state: str = "running", backup: bool = True):
    w = World()
    iid, vid = w.instance_with_volume()
    if backup:
        w.backup(vid)
    server = w.fake._resources[iid]
    server.state = state
    server.last_activity_at = None                                   # 활동 신호를 읽지 못했다
    return w, iid


def judge(w, approval, rid):
    return evaluate_delete(cloud=w.cloud, ledger=w.ledger, **w.gate(approval, rid, "delete"))


# `stopped`가 아닌 상태는 모두 보류한다 — 모르는 상태 이름도 「멈췄다」로 읽지 않는다
@pytest.mark.parametrize("state", ["running", "pending", "stopping", "shutting-down", "", "unheard-of"])
def test_server_not_stopped_with_unknown_activity_is_held(state):
    w, iid = world_with_server(state=state)
    d = judge(w, w.approval(iid), iid)
    assert (d.verdict, d.code) == (Verdict.HOLD, "activity_unknown")


def test_held_delete_calls_nothing_and_keeps_the_approval():
    w, iid = world_with_server(state="stopped")
    approval, intents = w.approval(iid), IntentLog()
    w.fake._resources[iid].state = "stopping"                        # 승인 뒤 상태가 잠깐 「멈춤」으로 읽히지 않는다
    res = execute_delete(cloud=w.cloud, ledger=w.ledger, intents=intents, **w.gate(approval, iid, "delete"))
    assert (res.status, res.decision.code) == ("HELD", "activity_unknown")
    assert iid in {r.id for r in w.fake.list_inventory(["instance"])}
    assert [e for e in w.fake.lookup_events(w.clock.now().replace(year=2000)) if e.name == "TerminateInstances"] == []
    assert approval.request_id not in w.ledger.spent
    # 다시 멈춤으로 읽히면(그 사이 기동 없음) 같은 승인으로 실행된다
    w.fake._resources[iid].state = "stopped"
    again = execute_delete(cloud=w.cloud, ledger=w.ledger, intents=intents, **w.gate(approval, iid, "delete"))
    assert again.status == "EXECUTED"


def test_unknown_activity_is_held_even_before_the_backup_check():
    w, iid = world_with_server(backup=False)
    d = judge(w, w.approval(iid), iid)
    assert (d.verdict, d.code) == (Verdict.HOLD, "activity_unknown")


# AWS·GCP 어댑터는 멈춘 서버의 활동 시각을 비워 둔다. 멈춘 서버까지 보류하면 정리 대상을 지울 수 없어 활동 시각 대신
# 기동 시각·접속 기록·멈춘 뒤의 백업으로 판정한다(D-099, tests/test_server_delete_stop.py).
def test_stopped_server_without_activity_still_follows_backup_conditions():
    w, iid = world_with_server(state="stopped")
    assert judge(w, w.approval(iid), iid).verdict is Verdict.ALLOW
    w2, iid2 = world_with_server(state="stopped", backup=False)
    assert judge(w2, w2.approval(iid2), iid2).code == "no_backup"


@pytest.mark.parametrize("state", ["running", "stopped"])
def test_known_activity_after_approval_is_still_denied_in_any_state(state):
    w, iid = world_with_server(state=state)
    approval = w.approval(iid)
    w.fake._resources[iid].last_activity_at = approval.issued_at + timedelta(seconds=1)
    d = judge(w, approval, iid)
    assert (d.verdict, d.code) == (Verdict.DENY, "activity_after_approval")
