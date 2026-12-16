"""WBS 5.1 — 삭제 2차 승인 역할 판정(설계안 3-3절, D-119 ③④). 판정 함수만 시험한다(연결 없음)."""
from __future__ import annotations

import pytest

from server_guard.approval_roles import Roster, decide_second_approval

LINKED = {"alice", "bob", "carol", "dan", "solo"}


def linked(account: str) -> bool:
    return account in LINKED


TEAM = Roster(members=frozenset({"alice", "bob", "carol"}), approvers=frozenset({"bob", "carol"}), admins=frozenset({"carol"}))


def ask(roster, requester, approver, link=linked):
    return decide_second_approval(roster, requester, approver, link)


def test_another_approver_approves_a_teammates_request():
    d = ask(TEAM, "alice", "bob")
    assert (d.outcome, d.code, d.audit) == ("approve", "approved", "승인")


def test_the_requester_cannot_approve_their_own_request_in_a_team():
    d = ask(TEAM, "bob", "bob")
    assert (d.outcome, d.code) == ("deny", "self_approval") and d.audit is None


def test_a_member_who_is_not_an_approver_cannot_approve():
    d = ask(TEAM, "bob", "alice")
    assert (d.outcome, d.code) == ("deny", "not_approver")


def test_a_one_person_team_approves_itself_and_records_it():
    solo = Roster(members=frozenset({"solo"}), approvers=frozenset({"solo"}), admins=frozenset({"solo"}))
    d = ask(solo, "solo", "solo")
    assert (d.outcome, d.code, d.audit) == ("approve", "self_approval_sole_member", "본인 승인")


def test_self_approval_depends_on_the_member_count_not_the_approver_count():
    # 팀원이 둘인데 승인자가 한 명(요청자 본인) — 본인 승인으로 끝나지 않는다(㊶)
    two = Roster(members=frozenset({"alice", "bob"}), approvers=frozenset({"alice"}), admins=frozenset({"alice"}))
    d = ask(two, "alice", "alice")
    assert d.outcome == "deny" and d.audit is None


def test_an_outsider_cannot_approve_a_one_person_teams_request():
    solo = Roster(members=frozenset({"solo"}), approvers=frozenset({"solo"}))
    assert ask(solo, "solo", "bob").code == "not_a_member"
    assert ask(solo, "bob", "solo").code == "not_a_member"


def test_when_the_requester_is_the_only_approver_a_non_requester_admin_decides():
    roster = Roster(members=frozenset({"alice", "bob", "carol"}), approvers=frozenset({"alice"}), admins=frozenset({"carol"}))
    d = ask(roster, "alice", "carol")
    assert (d.outcome, d.code, d.audit) == ("approve", "admin_decision", "관리자 결정")


def test_when_the_requester_is_the_only_approver_another_member_cannot_decide():
    roster = Roster(members=frozenset({"alice", "bob", "carol"}), approvers=frozenset({"alice"}), admins=frozenset({"carol"}))
    d = ask(roster, "alice", "bob")
    assert (d.outcome, d.code) == ("deny", "not_independent_decider")


def test_when_the_requester_is_the_only_approver_and_the_only_admin_the_request_waits():
    roster = Roster(members=frozenset({"alice", "bob"}), approvers=frozenset({"alice"}), admins=frozenset({"alice"}))
    for who in ("alice", "bob"):
        d = ask(roster, "alice", who)
        assert d.outcome in ("hold", "deny")
    assert ask(roster, "alice", "bob").outcome == "hold" and ask(roster, "alice", "bob").code == "no_independent_decider"


def test_an_admin_who_is_not_a_member_does_not_count_as_a_decider():
    roster = Roster(members=frozenset({"alice", "bob"}), approvers=frozenset({"alice"}), admins=frozenset({"alice", "ghost"}))
    assert ask(roster, "alice", "ghost").code != "admin_decision"
    assert ask(roster, "alice", "bob").code == "no_independent_decider"


def test_without_a_discord_link_nobody_can_approve_in_any_mode():
    for roster, req, appr in ((TEAM, "alice", "bob"), (Roster(frozenset({"solo"}), frozenset({"solo"})), "solo", "solo")):
        d = ask(roster, req, appr, link=lambda _a: False)
        assert (d.outcome, d.code) == ("hold", "discord_not_linked")


@pytest.mark.parametrize("bad", ["raise", None, "yes", 1])
def test_an_unreadable_or_non_boolean_link_check_holds(bad):
    def check(_a):
        if bad == "raise":
            raise RuntimeError("down")
        return bad
    d = ask(TEAM, "alice", "bob", link=check)
    assert d.outcome == "hold" and d.code in ("discord_unreadable", "discord_not_linked")


@pytest.mark.parametrize("requester,approver", [("", "bob"), ("alice", ""), (None, "bob"), ("alice", None)])
def test_an_unknown_identity_holds(requester, approver):
    assert ask(TEAM, requester, approver).code == "identity_unknown"


@pytest.mark.parametrize("approver", ["Bob", " bob", "bob ", "BOB"])
def test_look_alike_accounts_are_other_people(approver):
    d = ask(TEAM, "alice", approver, link=lambda _a: True)
    assert d.outcome == "deny" and d.code == "not_approver"


def test_a_requester_outside_the_team_is_denied():
    assert ask(TEAM, "dan", "bob").code == "requester_not_a_member"


def test_an_empty_roster_holds():
    assert ask(Roster(frozenset()), "alice", "bob").code == "roster_empty"


def test_an_approver_who_left_the_team_cannot_approve():
    roster = Roster(members=frozenset({"alice", "carol"}), approvers=frozenset({"bob", "carol"}), admins=frozenset({"carol"}))
    assert ask(roster, "alice", "bob").code == "not_approver"
