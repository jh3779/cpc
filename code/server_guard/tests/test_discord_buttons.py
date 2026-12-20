"""Discord 버튼 누름 검사 시험(설계 #329 5-2절). 실제 Discord·네트워크는 쓰지 않는다.

검사 순서: custom_id 모양 → 대기 표 조회(없음·닫힘) → 누른 사람(허용 목록) → 만료 → 기록.
어떤 경우에도 거절·무응답이 승인으로 읽히지 않는다.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from server_guard.discord_buttons import (CUSTOM_ID_MAX, EPHEMERAL, ButtonDesk, interaction_reply)

BOT = "700000000000000002"
OWNER = "700000000000000011"
OWNER2 = "700000000000000012"
REQUESTER = "700000000000000013"
OUTSIDER = "700000000000000099"
T0 = datetime(2026, 12, 11, 10, 0, tzinfo=timezone.utc)


class Clock:
    def __init__(self) -> None:
        self.t = T0

    def __call__(self) -> datetime:
        return self.t


def account(fixture_id: str) -> str:
    return f"github:{fixture_id}"


def make_desk(allow=None, *, team_members=None, login_members=None, administrators=None, discord_accounts=None) -> tuple[ButtonDesk, Clock]:
    clock = Clock()
    approvers = allow if allow is not None else {OWNER: "owner"}
    members = team_members if team_members is not None else set(approvers) | {REQUESTER}
    managers = administrators if administrators is not None else {}
    return ButtonDesk(
        bot_user_id=BOT,
        approvers=lambda: {account(uid): name for uid, name in approvers.items()},
        team_members=lambda: {account(uid) for uid in members},
        login_members=lambda: {account(uid) for uid in (members if login_members is None else login_members)},
        account_for_discord=account if discord_accounts is None else discord_accounts.get,
        administrators=lambda: {account(uid): name for uid, name in managers.items()},
        now=clock,
    ), clock


def register(desk: ButtonDesk, request_id: str = "req-1", minutes: int = 30, requester_id: str = REQUESTER) -> dict[str, str]:
    return desk.register(request_id, ("approve", "hold", "deny"), requester_id=account(requester_id), expires_at=T0 + timedelta(minutes=minutes))


# ---------- 만들기 ----------
def click(desk, custom_id, user_id, *, age=timedelta(0)):
    epoch = datetime(2015, 1, 1, tzinfo=timezone.utc)
    milliseconds = (desk.now() - epoch - age) // timedelta(milliseconds=1)
    return desk.click(custom_id, user_id, interaction_id=str(milliseconds << 22))


def test_role_lists_require_cpc_account_ids():
    with pytest.raises(ValueError):
        ButtonDesk(bot_user_id=BOT, approvers=lambda: {"someone#1234": "x"}, now=Clock(),
                   team_members=lambda: {account(OWNER)}, login_members=lambda: {account(OWNER)},
                   account_for_discord=account, administrators=lambda: {})
    with pytest.raises(ValueError):
        ButtonDesk(bot_user_id=BOT, approvers=lambda: {OWNER: "raw Discord ID"}, now=Clock(),
                   team_members=lambda: {account(OWNER)}, login_members=lambda: {account(OWNER)},
                   account_for_discord=account, administrators=lambda: {})


def test_custom_ids_are_unpredictable_unique_and_fit_discord_limit():
    desk, _ = make_desk()
    a, b = register(desk, "req-1"), register(desk, "req-2")
    ids = list(a.values()) + list(b.values())
    assert len(set(ids)) == 6
    for cid in ids:
        assert len(cid) <= CUSTOM_ID_MAX
        assert "req-" not in cid and "approve" not in cid        # 요청 ID·선택은 custom_id에 싣지 않는다


def test_register_refuses_unknown_choice_and_past_expiry_and_duplicate_request():
    desk, _ = make_desk()
    with pytest.raises(ValueError):
        desk.register("r", ("approve", "delete_everything"), requester_id=account(OUTSIDER), expires_at=T0 + timedelta(minutes=5))
    with pytest.raises(ValueError):
        desk.register("r", ("approve",), requester_id=account(OUTSIDER), expires_at=T0)
    register(desk, "r2")
    with pytest.raises(ValueError):
        register(desk, "r2")


# ---------- 정상 ----------
@pytest.mark.parametrize("choice", ["approve", "hold", "deny"])
def test_allowlisted_click_records_decision_with_approver_name(choice):
    desk, _ = make_desk()
    ids = register(desk)
    r = click(desk, ids[choice], OWNER)
    assert r.accepted and r.request_id == "req-1" and r.decision == choice
    assert desk.answer("req-1") == (choice, "owner")


def test_no_click_means_no_response():
    desk, _ = make_desk()
    register(desk)
    assert desk.answer("req-1") is None
    assert desk.answer("never-registered") is None


# ---------- custom_id ----------
@pytest.mark.parametrize("bad", ["", "x" * (CUSTOM_ID_MAX + 1), "cpc:v1:", "approve", "req-1:approve", None, 123])
def test_malformed_or_unknown_custom_id_is_refused(bad):
    desk, _ = make_desk()
    register(desk)
    r = click(desk, bad, OWNER)
    assert not r.accepted and r.reason in ("bad_custom_id", "unknown_button")
    assert desk.answer("req-1") is None


def test_tampered_custom_id_is_refused():
    desk, _ = make_desk()
    cid = register(desk)["approve"]
    flipped = cid[:-1] + ("A" if cid[-1] != "A" else "B")
    r = click(desk, flipped, OWNER)
    assert not r.accepted and r.reason == "unknown_button"
    assert desk.answer("req-1") is None


def test_button_of_one_request_never_decides_another():
    desk, _ = make_desk()
    a = register(desk, "req-a")
    register(desk, "req-b")
    r = click(desk, a["approve"], OWNER)
    assert r.request_id == "req-a"
    assert desk.answer("req-b") is None


# ---------- 누른 사람 ----------
def test_non_allowlisted_user_is_refused_even_for_approve():
    desk, _ = make_desk()
    ids = register(desk)
    r = click(desk, ids["approve"], OUTSIDER)
    assert not r.accepted and r.reason == "not_allowed"
    assert desk.answer("req-1") is None


@pytest.mark.parametrize("who", [BOT, "", "owner", None, "7000000000000000111111"])
def test_bot_or_non_numeric_user_is_refused(who):
    desk, _ = make_desk()
    ids = register(desk)
    r = click(desk, ids["approve"], who)
    assert not r.accepted
    assert desk.answer("req-1") is None


# ---------- 만료 ----------
def test_click_at_or_after_expiry_is_refused_and_answer_is_none():
    desk, clock = make_desk()
    ids = register(desk, minutes=30)
    clock.t = T0 + timedelta(minutes=30)
    r = click(desk, ids["approve"], OWNER)
    assert not r.accepted and r.reason == "expired"
    assert desk.answer("req-1") is None


def test_decision_recorded_before_expiry_is_not_returned_after_expiry():
    desk, clock = make_desk()
    ids = register(desk, minutes=30)
    click(desk, ids["approve"], OWNER)
    clock.t = T0 + timedelta(minutes=31)
    assert desk.answer("req-1") is None                          # 지금 어댑터와 같다: 만료 뒤에는 응답 없음


# ---------- 중복·충돌 (첫 유효 누름으로 확정) ----------
def test_same_click_twice_is_recorded_once():
    desk, _ = make_desk()
    ids = register(desk)
    assert click(desk, ids["approve"], OWNER).accepted
    r2 = click(desk, ids["approve"], OWNER)
    assert r2.accepted and r2.reason == "duplicate"
    assert desk.answer("req-1") == ("approve", "owner")


@pytest.mark.parametrize("later_choice", ["approve", "deny"])
def test_first_valid_click_wins_across_users(later_choice):
    desk, _ = make_desk({OWNER: "owner", OWNER2: "owner2"})
    ids = register(desk)
    assert click(desk, ids["approve"], OWNER).accepted
    later = click(desk, ids[later_choice], OWNER2)
    assert not later.accepted and later.reason == "already_decided"
    assert desk.answer("req-1") == ("approve", "owner")


def test_first_valid_click_wins_when_one_person_changes_mind():
    desk, _ = make_desk()
    ids = register(desk)
    assert click(desk, ids["approve"], OWNER).accepted
    later = click(desk, ids["deny"], OWNER)
    assert not later.accepted and later.reason == "already_decided"
    assert desk.answer("req-1") == ("approve", "owner")


# ---------- 첫 유효 누름으로 확정은 항상 적용 ----------
def test_first_click_keeps_first_decision_and_refuses_later():
    desk, _ = make_desk({OWNER: "owner", OWNER2: "owner2"})
    ids = register(desk)
    assert click(desk, ids["deny"], OWNER2).accepted
    r = click(desk, ids["approve"], OWNER)
    assert not r.accepted and r.reason == "already_decided"
    assert desk.answer("req-1") == ("deny", "owner2")


def test_first_click_still_refuses_outsiders_and_expired():
    desk, clock = make_desk()
    ids = register(desk)
    assert not click(desk, ids["approve"], OUTSIDER).accepted
    clock.t = T0 + timedelta(hours=1)
    assert not click(desk, ids["approve"], OWNER).accepted
    assert desk.answer("req-1") is None


# ---------- 답장 모양(3초 안의 첫 답) ----------
def test_refusals_reply_only_to_the_clicker():
    desk, _ = make_desk()
    ids = register(desk)
    for r in (click(desk, ids["approve"], OUTSIDER), click(desk, "nope", OWNER)):
        reply = interaction_reply(r)
        assert reply["type"] == 4 and reply["data"]["flags"] & EPHEMERAL
        assert reply["data"]["allowed_mentions"] == {"parse": []}


def test_accepted_click_updates_the_message_and_mentions_nobody():
    desk, _ = make_desk()
    r = click(desk, register(desk)["approve"], OWNER)
    reply = interaction_reply(r)
    assert reply["type"] == 7
    assert reply["data"]["components"] == []
    assert reply["data"]["allowed_mentions"] == {"parse": []}


def test_refusal_text_does_not_leak_request_or_allowlist():
    desk, _ = make_desk()
    ids = register(desk, "req-secret-name")
    text = str(interaction_reply(click(desk, ids["approve"], OUTSIDER)))
    assert "req-secret-name" not in text and OWNER not in text


def test_notes_record_refusals_without_custom_id_values():
    desk, _ = make_desk()
    ids = register(desk)
    click(desk, ids["approve"], OUTSIDER)
    assert desk.notes and all(ids["approve"] not in n for n in desk.notes)

def test_requester_cannot_self_approve_in_a_team_even_when_sole_approver():
    approvers = {OWNER: "owner"}
    desk, _ = make_desk(approvers, team_members={OWNER, OWNER2})
    ids = register(desk, requester_id=OWNER)
    approvers[OWNER2] = "owner2"
    assert click(desk, ids["approve"], OWNER).reason == "not_allowed"
    assert desk.answer("req-1") is None
    del approvers[OWNER2]
    assert click(desk, ids["approve"], OWNER).reason == "not_allowed"
    assert desk.answer("req-1") is None


def test_another_administrator_decides_when_requester_is_sole_approver():
    desk, _ = make_desk(
        {OWNER: "owner"}, team_members={OWNER, OWNER2}, administrators={OWNER2: "admin"}
    )
    ids = register(desk, requester_id=OWNER)
    assert click(desk, ids["approve"], OWNER).reason == "not_allowed"
    result = click(desk, ids["hold"], OWNER2)
    assert result.accepted and result.reason == "recorded"
    assert result.decision == "hold" and result.manager_decision
    assert not result.self_approval
    assert desk.answer("req-1") == ("hold", "admin")




def test_concurrent_clicks_record_exactly_one_first_response(monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    from time import sleep

    from server_guard import discord_buttons

    desk, _ = make_desk({OWNER: "owner", OWNER2: "owner2"})
    ids = register(desk)
    simultaneous = Barrier(2, timeout=5)
    read_roles = desk._approvers
    make_result = discord_buttons.ClickResult

    def synchronized_roles():
        simultaneous.wait()
        return read_roles()

    def delayed_record(accepted, reason, *args, **kwargs):
        if reason == "recorded":
            sleep(0.05)  # 저장 객체 생성 중에도 다른 누름이 먼저 기록되지 않아야 한다
        return make_result(accepted, reason, *args, **kwargs)

    monkeypatch.setattr(desk, "_approvers", synchronized_roles)
    monkeypatch.setattr(discord_buttons, "ClickResult", delayed_record)
    with ThreadPoolExecutor(max_workers=2) as workers:
        approval = workers.submit(click, desk, ids["approve"], OWNER)
        denial = workers.submit(click, desk, ids["deny"], OWNER2)
        results = [approval.result(timeout=5), denial.result(timeout=5)]

    assert sorted(result.reason for result in results) == ["already_decided", "recorded"]
    winner = next(result for result in results if result.accepted)
    assert desk.answer("req-1") == (winner.decision, "owner" if winner.decision == "approve" else "owner2")


def test_account_link_lookup_failure_leaves_request_pending():
    desk, _ = make_desk()
    ids = register(desk)

    def failed_lookup(discord_id):
        raise RuntimeError("connection store unavailable")

    desk._account_for_discord = failed_lookup
    assert click(desk, ids["approve"], OWNER).reason == "not_allowed"
    assert desk.answer("req-1") is None
    desk._account_for_discord = account
    assert click(desk, ids["approve"], OWNER).reason == "recorded"


def test_account_link_change_expires_pending_and_recorded_requests():
    discord_accounts = {OWNER: account(OWNER), OWNER2: account(OWNER2)}
    desk, _ = make_desk(
        {OWNER: "owner", OWNER2: "owner2"},
        team_members={OWNER, OWNER2},
        discord_accounts=discord_accounts,
    )
    pending = register(desk, "pending", requester_id=OWNER)
    recorded = register(desk, "recorded", requester_id=OWNER)
    other = register(desk, "other", requester_id=OWNER2)
    assert click(desk, recorded["approve"], OWNER2).reason == "recorded"

    desk.expire_requests_for_account(account(OWNER))
    del discord_accounts[OWNER]
    discord_accounts[OUTSIDER] = account(OWNER)

    assert click(desk, pending["approve"], OWNER2).reason == "expired"
    assert desk.answer("pending") is None
    assert desk.answer("recorded") is None
    assert click(desk, other["approve"], OUTSIDER).reason == "recorded"


def test_unlinked_current_member_still_blocks_self_approval():
    desk, _ = make_desk(
        {OWNER: "owner", OWNER2: "other approver"},
        team_members={OWNER, OWNER2},
        discord_accounts={OWNER: account(OWNER)},
    )
    ids = register(desk, requester_id=OWNER)

    assert click(desk, ids["approve"], OWNER).reason == "not_allowed"
    assert click(desk, ids["approve"], OWNER2).reason == "not_allowed"
    assert desk.answer("req-1") is None


def test_second_discord_identity_cannot_decide_for_same_cpc_requester():
    desk, _ = make_desk(
        {OWNER: "owner", OWNER2: "other approver"},
        team_members={OWNER, OWNER2},
        discord_accounts={OWNER: account(OWNER), OUTSIDER: account(OWNER), OWNER2: account(OWNER2)},
    )
    ids = register(desk, requester_id=OWNER)

    assert click(desk, ids["approve"], OUTSIDER).reason == "not_allowed"
    assert click(desk, ids["approve"], OWNER2).reason == "recorded"


def test_current_team_leader_without_web_login_counts_and_decides():
    desk, _ = make_desk(
        {OWNER: "owner"},
        login_members={OWNER},
        team_members={OWNER, OWNER2},
        administrators={OWNER2: "team leader"},
    )
    ids = register(desk, requester_id=OWNER)

    assert click(desk, ids["approve"], OWNER).reason == "not_allowed"
    assert desk.answer("req-1") is None
    result = click(desk, ids["approve"], OWNER2)
    assert result.reason == "recorded" and result.manager_decision and not result.self_approval
    assert desk.answer("req-1") == ("approve", "team leader")


def test_removed_team_leader_cannot_decide_with_stale_login_and_admin_entries():
    team = {OWNER, OWNER2, REQUESTER}
    desk, _ = make_desk(
        {OWNER: "owner"},
        login_members={OWNER, OWNER2, REQUESTER},
        team_members=team,
        administrators={OWNER2: "team leader"},
    )
    ids = register(desk, requester_id=OWNER)
    team.remove(OWNER2)

    assert click(desk, ids["approve"], OWNER2).reason == "not_allowed"
    assert click(desk, ids["approve"], OWNER).reason == "not_allowed"
    assert desk.answer("req-1") is None


def test_requester_as_only_administrator_must_wait_for_another_approver():
    approvers = {OWNER: "owner"}
    desk, _ = make_desk(
        approvers, team_members={OWNER, OWNER2}, administrators={OWNER: "owner"}
    )
    ids = register(desk, requester_id=OWNER)
    assert click(desk, ids["approve"], OWNER).reason == "not_allowed"
    assert click(desk, ids["approve"], OWNER2).reason == "not_allowed"
    assert desk.answer("req-1") is None

    approvers[OWNER2] = "owner2"
    result = click(desk, ids["approve"], OWNER2)
    assert result.accepted and result.reason == "recorded"
    assert not result.manager_decision and not result.self_approval


def test_departed_approver_cannot_decide():
    members = {OWNER, OWNER2, OUTSIDER}
    desk, _ = make_desk({OWNER2: "owner2", OUTSIDER: "departed"}, team_members=members)
    ids = register(desk, requester_id=OWNER)
    members.remove(OUTSIDER)

    assert click(desk, ids["approve"], OUTSIDER).reason == "not_allowed"
    assert desk.answer("req-1") is None
    assert click(desk, ids["approve"], OWNER2).reason == "recorded"


def test_departed_administrator_cannot_decide():
    desk, _ = make_desk(
        {OWNER: "owner"}, team_members={OWNER, OWNER2}, administrators={OUTSIDER: "departed"}
    )
    ids = register(desk, requester_id=OWNER)

    assert click(desk, ids["approve"], OUTSIDER).reason == "not_allowed"
    assert desk.answer("req-1") is None


def test_departed_approver_does_not_block_current_administrator():
    desk, _ = make_desk(
        {OWNER: "owner", OUTSIDER: "departed"}, team_members={OWNER, OWNER2}, administrators={OWNER2: "admin"}
    )
    ids = register(desk, requester_id=OWNER)

    result = click(desk, ids["approve"], OWNER2)
    assert result.reason == "recorded" and result.manager_decision and not result.self_approval
    assert desk.answer("req-1") == ("approve", "admin")


def test_departed_approver_does_not_allow_self_approval_in_a_team():
    desk, _ = make_desk({OWNER: "owner", OUTSIDER: "departed"}, team_members={OWNER, OWNER2})
    ids = register(desk, requester_id=OWNER)

    assert click(desk, ids["approve"], OWNER).reason == "not_allowed"
    assert desk.answer("req-1") is None


def test_requester_can_self_approve_in_a_single_member_project():
    desk, _ = make_desk({OWNER: "owner"}, team_members={OWNER})
    result = click(desk, register(desk, requester_id=OWNER)["approve"], OWNER)
    assert result.accepted and result.reason == "recorded"
    assert result.self_approval and not result.manager_decision


@pytest.mark.parametrize("choice", ["hold", "deny"])
def test_sole_approver_requester_hold_or_deny_is_not_marked_as_self_approval(choice):
    desk, _ = make_desk(team_members={OWNER})
    ids = register(desk, requester_id=OWNER)
    result = click(desk, ids[choice], OWNER)
    assert result.accepted and result.reason == "recorded"
    assert not result.self_approval
    assert desk.answer("req-1") == (choice, "owner")


@pytest.mark.parametrize("age", [timedelta(seconds=3), timedelta(minutes=2), timedelta(seconds=-1)])
def test_late_or_future_interaction_is_not_recorded(age):
    desk, _ = make_desk()
    ids = register(desk)
    assert click(desk, ids["approve"], OWNER, age=age).reason == "stale_interaction"
    assert desk.answer("req-1") is None
    assert click(desk, ids["approve"], OWNER).reason == "recorded"
