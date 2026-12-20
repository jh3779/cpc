"""`approval_roles.decide_second_approval`의 빠진 분기를 고정한다 — 변조 시험(`docs/06_qa-release/변조-시험-현황-20261219.md`)에서 기존 시험이 잡지 못한 변조를 잡는다.

- 빈 팀원 명단은 **보류**다(코드만이 아니라 결과도). 거부로 굳으면 「팀 정보가 아직 없다」가 「승인할 수 없다」로 읽힌다.
- 요청자가 유일한 승인자이고 독립된 관리자가 따로 있을 때, 요청자 본인이 누르면 `self_approval`로 거부된다(다른 팀원이 누르는 `not_independent_decider`와 사유가 다르다).
"""
from __future__ import annotations

from server_guard.approval_roles import Roster, decide_second_approval


def ask(roster, requester, approver):
    return decide_second_approval(roster, requester, approver, lambda account: True)


def test_an_empty_roster_holds_and_does_not_deny():
    d = ask(Roster(frozenset()), "alice", "bob")
    assert (d.outcome, d.code, d.audit) == ("hold", "roster_empty", None)


def test_the_requester_who_is_the_only_approver_cannot_press_even_when_an_independent_admin_exists():
    roster = Roster(members=frozenset({"alice", "bob", "carol"}), approvers=frozenset({"alice"}), admins=frozenset({"carol"}))
    d = ask(roster, "alice", "alice")
    assert (d.outcome, d.code, d.audit) == ("deny", "self_approval", None)
    other = ask(roster, "alice", "bob")                                           # 다른 팀원이 누르면 사유가 다르다
    assert (other.outcome, other.code) == ("deny", "not_independent_decider")
