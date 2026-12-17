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
    for requester, other in (("alice", "bob"), ("bob", "alice")):  # 두 사람 모두 요청자로 — 집합에서 먼저 나오는 사람(해시 시드)에 기대지 않는다
        two = Roster(members=frozenset({requester, other}), approvers=frozenset({requester}), admins=frozenset({requester}))
        d = ask(two, requester, requester)
        assert d.outcome == "hold" and d.audit is None             # 독립된 결정자가 없어 대기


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
    for who in ("alice", "bob"):                                   # 요청자 본인이 눌러도 거부로 끝내지 않고 대기로 둔다
        d = ask(roster, "alice", who)
        assert (d.outcome, d.code) == ("hold", "no_independent_decider")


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


def test_a_one_person_team_whose_only_member_is_not_an_approver_holds():
    roster = Roster(members=frozenset({"solo"}), approvers=frozenset(), admins=frozenset())
    d = ask(roster, "solo", "solo")
    assert d.outcome == "hold" and d.audit is None
    other = Roster(members=frozenset({"solo"}), approvers=frozenset({"alice"}), admins=frozenset())
    assert ask(other, "solo", "solo").outcome == "hold"


def test_a_departed_approver_left_in_the_list_does_not_block_the_admin_decision():
    roster = Roster(members=frozenset({"alice", "carol"}), approvers=frozenset({"alice", "ghost"}), admins=frozenset({"carol"}))
    d = ask(roster, "alice", "carol")
    assert (d.outcome, d.audit) == ("approve", "관리자 결정")
    assert ask(roster, "alice", "ghost").outcome != "approve"


def test_a_departed_approver_left_in_the_list_does_not_make_a_self_approval():
    roster = Roster(members=frozenset({"alice", "carol"}), approvers=frozenset({"alice", "ghost"}), admins=frozenset())
    assert ask(roster, "alice", "alice").outcome != "approve"


def _people_sets():
    names = ("a", "b", "c")
    for mask in range(8):
        yield frozenset(n for i, n in enumerate(names) if mask >> i & 1)


def test_exhaustive_invariants_over_every_small_roster():
    """사람 셋(+빈 값)으로 만들 수 있는 모든 명단·요청자·승인자 조합에서 승인이 나는 조건을 한꺼번에 검사한다."""
    ids = ("", "a", "b", "c")
    checked = approved = 0
    for members in _people_sets():
        for approvers in _people_sets():
            for admins in _people_sets():
                roster = Roster(members, approvers, admins)
                eff = approvers & members
                for requester in ids:
                    for approver in ids:
                        d = ask(roster, requester, approver, link=lambda _a: True)
                        checked += 1
                        if d.outcome != "approve":
                            assert d.audit is None
                            continue
                        approved += 1
                        assert requester and approver and requester in members and approver in members
                        if approver == requester:                  # 본인 승인은 팀원이 한 명이고 그가 승인자일 때뿐
                            assert members == {approver} and approver in approvers and d.audit == "본인 승인"
                        elif d.audit == "관리자 결정":
                            assert approver in admins and eff == {requester}
                        else:
                            assert d.audit == "승인" and approver in eff and eff != {requester}
    assert checked == 8 * 8 * 8 * 16 and approved > 0
