"""삭제 게이트의 소유자 대조 — 남의 자원은 지우지 않는다(WBS 3.3, 모의까지).

게이트(`evaluate_delete`)는 `env=test` 범위만 보고 **누가 요청했는지·누가 만들었는지는 몰랐다**(고치기 전에는 `ownership` 인자 자체가 없다).
이 파일은 선택 인자 `ownership`(`ownership.OwnershipPolicy`)을 넘겼을 때의 판정을 고정한다.

가정(소유자가 PR에서 확인한다 — 이 파일이 고정하는 것):
- 「남의 자원」은 **다른 계정이면서 같은 팀도 아닌** 자원이다 → 거부(`owner_mismatch`). 같은 팀 안은 거부하지 않는다(D-108 ⑯: 알림만, 알림은 이 PR 범위 밖).
- 만든 사람 기록이 없거나 읽지 못하면 거부가 아니라 **보류**(`owner_unknown`·`owner_unreadable`)다 — 사람이 결정한다.
- 신원은 **로그인 계정 기록**이다. 태그에 사람이 적은 글자(요청 본문의 `owner`)는 신원으로 쓰지 않는다 — 정책이 `owner_of`로 기록을 읽어 온다.
- 정규화하지 않는다: 대소문자·앞뒤 공백이 다르면 다른 사람이다. 빈 값은 「모름」이다.
- `ownership`을 넘기지 않으면 기존 판정과 완전히 같다(기본 꺼짐 — 요청자를 아는 호출자 연결은 5.1 이후).
"""
from __future__ import annotations

from datetime import timedelta

import pytest

from server_guard.executor import IntentLog, execute_delete
from server_guard.gate import Verdict, evaluate_delete
from server_guard.manifest import build_manifest
from server_guard.ownership import OwnershipPolicy, Requester

from conftest import World

ENTRIES = [("/a", 10, "aa")]
A = Requester("acct-A", "team-1")
B = Requester("acct-B", "team-2")        # 다른 팀
A2 = Requester("acct-A2", "team-1")      # A와 같은 팀의 다른 계정


def world(tags=None):
    w = World()
    vid = w.fake.add_volume(tags=tags or {"env": "test"}, age=timedelta(days=12), data_manifest=build_manifest(ENTRIES))
    w.fake.seed_snapshot(vid, age=timedelta(hours=1), corrupted=False, tags={})
    w.verifier.request(vid)
    w.clock.advance(timedelta(minutes=21))
    return w, vid


def policy(requester, owner):
    return OwnershipPolicy(requester, lambda res: owner)


def judge(w, vid, ownership=None):
    kw = {} if ownership is None else {"ownership": ownership}
    return evaluate_delete(cloud=w.cloud, ledger=w.ledger, **w.gate(w.approval(vid), vid, "delete"), **kw)


def test_without_an_ownership_policy_the_decision_is_unchanged():
    w, vid = world()
    assert (judge(w, vid).verdict, judge(w, vid).code) == (Verdict.ALLOW, "ok")


def test_a_delete_requested_for_someone_elses_resource_is_denied():
    w, vid = world()
    d = judge(w, vid, policy(B, A))
    assert (d.verdict, d.code) == (Verdict.DENY, "owner_mismatch")


def test_the_owner_and_a_teammate_may_delete():
    w, vid = world()
    assert judge(w, vid, policy(A, A)).verdict is Verdict.ALLOW
    assert judge(w, vid, policy(A2, A)).verdict is Verdict.ALLOW          # 같은 팀: 거부하지 않는다(D-108 ⑯)


@pytest.mark.parametrize("requester", [Requester("ACCT-A", "team-9"), Requester(" acct-A", "team-9"), Requester("acct-A ", None), Requester("acct-A2", "Team-1")])
def test_look_alike_identities_are_different_people(requester):
    w, vid = world()
    assert (judge(w, vid, policy(requester, A)).verdict, judge(w, vid, policy(requester, A)).code) == (Verdict.DENY, "owner_mismatch")


@pytest.mark.parametrize("owner", [None, Requester("", "team-1"), Requester("", None)])
def test_an_unknown_owner_is_held_not_denied(owner):
    w, vid = world()
    d = judge(w, vid, policy(A, owner))
    assert (d.verdict, d.code) == (Verdict.HOLD, "owner_unknown")


def test_an_unreadable_owner_record_is_held():
    w, vid = world()

    def broken(res):
        raise OSError("record store down")
    d = judge(w, vid, OwnershipPolicy(A, broken))
    assert (d.verdict, d.code) == (Verdict.HOLD, "owner_unreadable")


@pytest.mark.parametrize("requester", [Requester("", "team-1"), Requester("", None)])
def test_an_unknown_requester_is_held(requester):
    w, vid = world()
    d = judge(w, vid, policy(requester, A))
    assert (d.verdict, d.code) == (Verdict.HOLD, "requester_unknown")


def test_an_empty_team_is_not_a_team():
    """팀 값이 둘 다 비어 있어도 같은 팀으로 보지 않는다."""
    w, vid = world()
    d = judge(w, vid, policy(Requester("acct-B", ""), Requester("acct-A", "")))
    assert (d.verdict, d.code) == (Verdict.DENY, "owner_mismatch")


def test_earlier_checks_keep_their_codes():
    """소유자 대조는 승인·범위 검사 **뒤**에 있다 — 범위 밖 자원은 소유자와 무관하게 `out_of_scope`다."""
    w, vid = world(tags={"env": "prod"})
    d = judge(w, vid, policy(B, A))
    assert (d.verdict, d.code) == (Verdict.DENY, "out_of_scope")
    w2, vid2 = world()
    d2 = evaluate_delete(cloud=w2.cloud, ledger=w2.ledger, **w2.gate(None, vid2, "delete"), ownership=policy(B, A))
    assert (d2.verdict, d2.code) == (Verdict.DENY, "no_approval")


def test_a_denied_owner_check_deletes_nothing_and_does_not_spend_the_approval():
    w, vid = world()
    res = execute_delete(cloud=w.cloud, ledger=w.ledger, intents=IntentLog(), **w.gate(w.approval(vid), vid, "delete"), ownership=policy(B, A))
    assert res.status == "DENIED" and res.decision.code == "owner_mismatch"
    assert vid in {r.id for r in w.fake.list_inventory(["volume"])}
    assert w.ledger.spent == set()


def test_the_owner_check_runs_on_the_resource_the_gate_just_read():
    """`owner_of`는 게이트가 방금 읽은 자원 객체를 받는다 — 승인 때 읽은 값이 아니다."""
    w, vid = world()
    seen = []
    p = OwnershipPolicy(A, lambda res: seen.append(res.id) or A)
    assert judge(w, vid, p).verdict is Verdict.ALLOW and seen == [vid]
