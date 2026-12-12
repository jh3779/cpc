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
OUTSIDER = "700000000000000099"
T0 = datetime(2026, 12, 11, 10, 0, tzinfo=timezone.utc)


class Clock:
    def __init__(self) -> None:
        self.t = T0

    def __call__(self) -> datetime:
        return self.t


def make_desk(allow=None, **kw) -> tuple[ButtonDesk, Clock]:
    clock = Clock()
    return ButtonDesk(bot_user_id=BOT, allowlist=allow if allow is not None else {OWNER: "owner"}, now=clock, **kw), clock


def register(desk: ButtonDesk, request_id: str = "req-1", minutes: int = 30) -> dict[str, str]:
    return desk.register(request_id, ("approve", "hold", "deny"), expires_at=T0 + timedelta(minutes=minutes))


# ---------- 만들기 ----------
def test_allowlist_must_be_numeric_ids_and_not_the_bot():
    with pytest.raises(ValueError):
        ButtonDesk(bot_user_id=BOT, allowlist={"someone#1234": "x"}, now=Clock())
    with pytest.raises(ValueError):
        ButtonDesk(bot_user_id=BOT, allowlist={BOT: "bot"}, now=Clock())
    with pytest.raises(ValueError):
        ButtonDesk(bot_user_id=BOT, allowlist={}, now=Clock())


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
        desk.register("r", ("approve", "delete_everything"), expires_at=T0 + timedelta(minutes=5))
    with pytest.raises(ValueError):
        desk.register("r", ("approve",), expires_at=T0)
    register(desk, "r2")
    with pytest.raises(ValueError):
        register(desk, "r2")


# ---------- 정상 ----------
@pytest.mark.parametrize("choice", ["approve", "hold", "deny"])
def test_allowlisted_click_records_decision_with_approver_name(choice):
    desk, _ = make_desk()
    ids = register(desk)
    r = desk.click(ids[choice], OWNER)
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
    r = desk.click(bad, OWNER)
    assert not r.accepted and r.reason in ("bad_custom_id", "unknown_button")
    assert desk.answer("req-1") is None


def test_tampered_custom_id_is_refused():
    desk, _ = make_desk()
    cid = register(desk)["approve"]
    flipped = cid[:-1] + ("A" if cid[-1] != "A" else "B")
    r = desk.click(flipped, OWNER)
    assert not r.accepted and r.reason == "unknown_button"
    assert desk.answer("req-1") is None


def test_button_of_one_request_never_decides_another():
    desk, _ = make_desk()
    a = register(desk, "req-a")
    register(desk, "req-b")
    r = desk.click(a["approve"], OWNER)
    assert r.request_id == "req-a"
    assert desk.answer("req-b") is None


# ---------- 누른 사람 ----------
def test_non_allowlisted_user_is_refused_even_for_approve():
    desk, _ = make_desk()
    ids = register(desk)
    r = desk.click(ids["approve"], OUTSIDER)
    assert not r.accepted and r.reason == "not_allowed"
    assert desk.answer("req-1") is None


@pytest.mark.parametrize("who", [BOT, "", "owner", None, "7000000000000000111111"])
def test_bot_or_non_numeric_user_is_refused(who):
    desk, _ = make_desk()
    ids = register(desk)
    r = desk.click(ids["approve"], who)
    assert not r.accepted
    assert desk.answer("req-1") is None


# ---------- 만료 ----------
def test_click_at_or_after_expiry_is_refused_and_answer_is_none():
    desk, clock = make_desk()
    ids = register(desk, minutes=30)
    clock.t = T0 + timedelta(minutes=30)
    r = desk.click(ids["approve"], OWNER)
    assert not r.accepted and r.reason == "expired"
    assert desk.answer("req-1") is None


def test_decision_recorded_before_expiry_is_not_returned_after_expiry():
    desk, clock = make_desk()
    ids = register(desk, minutes=30)
    desk.click(ids["approve"], OWNER)
    clock.t = T0 + timedelta(minutes=31)
    assert desk.answer("req-1") is None                          # 지금 어댑터와 같다: 만료 뒤에는 응답 없음


# ---------- 중복·충돌 (첫 유효 누름으로 확정) ----------
def test_same_click_twice_is_recorded_once():
    desk, _ = make_desk()
    ids = register(desk)
    assert desk.click(ids["approve"], OWNER).accepted
    r2 = desk.click(ids["approve"], OWNER)
    assert r2.accepted and r2.reason == "duplicate"
    assert desk.answer("req-1") == ("approve", "owner")


def test_first_valid_click_wins_across_users():
    desk, _ = make_desk({OWNER: "owner", OWNER2: "owner2"})
    ids = register(desk)
    assert desk.click(ids["approve"], OWNER).accepted
    later = desk.click(ids["deny"], OWNER2)
    assert not later.accepted and later.reason == "already_decided"
    assert desk.answer("req-1") == ("approve", "owner")


def test_first_valid_click_wins_when_one_person_changes_mind():
    desk, _ = make_desk()
    ids = register(desk)
    assert desk.click(ids["approve"], OWNER).accepted
    later = desk.click(ids["deny"], OWNER)
    assert not later.accepted and later.reason == "already_decided"
    assert desk.answer("req-1") == ("approve", "owner")


# ---------- 첫 유효 누름으로 확정은 항상 적용 ----------
def test_first_click_keeps_first_decision_and_refuses_later():
    desk, _ = make_desk({OWNER: "owner", OWNER2: "owner2"})
    ids = register(desk)
    assert desk.click(ids["deny"], OWNER2).accepted
    r = desk.click(ids["approve"], OWNER)
    assert not r.accepted and r.reason == "already_decided"
    assert desk.answer("req-1") == ("deny", "owner2")


def test_first_click_still_refuses_outsiders_and_expired():
    desk, clock = make_desk()
    ids = register(desk)
    assert not desk.click(ids["approve"], OUTSIDER).accepted
    clock.t = T0 + timedelta(hours=1)
    assert not desk.click(ids["approve"], OWNER).accepted
    assert desk.answer("req-1") is None


# ---------- 답장 모양(3초 안의 첫 답) ----------
def test_refusals_reply_only_to_the_clicker():
    desk, _ = make_desk()
    ids = register(desk)
    for r in (desk.click(ids["approve"], OUTSIDER), desk.click("nope", OWNER)):
        reply = interaction_reply(r)
        assert reply["type"] == 4 and reply["data"]["flags"] & EPHEMERAL
        assert reply["data"]["allowed_mentions"] == {"parse": []}


def test_accepted_click_updates_the_message_and_mentions_nobody():
    desk, _ = make_desk()
    r = desk.click(register(desk)["approve"], OWNER)
    reply = interaction_reply(r)
    assert reply["type"] == 7
    assert reply["data"]["allowed_mentions"] == {"parse": []}


def test_refusal_text_does_not_leak_request_or_allowlist():
    desk, _ = make_desk()
    ids = register(desk, "req-secret-name")
    text = str(interaction_reply(desk.click(ids["approve"], OUTSIDER)))
    assert "req-secret-name" not in text and OWNER not in text


def test_notes_record_refusals_without_custom_id_values():
    desk, _ = make_desk()
    ids = register(desk)
    desk.click(ids["approve"], OUTSIDER)
    assert desk.notes and all(ids["approve"] not in n for n in desk.notes)


def _click_in_process(database, custom_id, user_id, ready, results):
    desk = ButtonDesk(BOT, [OWNER, OWNER2], Clock(), database=database)
    try:
        ready.wait(timeout=10)
        results.put(desk.click(custom_id, user_id))
    finally:
        desk.close()


def test_concurrent_processes_record_one_decision_and_reopen(tmp_path):
    import multiprocessing

    database = tmp_path / "buttons.sqlite3"
    desk = ButtonDesk(BOT, [OWNER, OWNER2], Clock(), database=database)
    ids = register(desk)
    desk.close()

    ctx = multiprocessing.get_context("spawn")
    ready = ctx.Barrier(2)
    results = ctx.Queue()
    workers = [
        ctx.Process(target=_click_in_process, args=(database, ids[choice], user, ready, results))
        for choice, user in (("approve", OWNER), ("deny", OWNER2))
    ]
    for worker in workers:
        worker.start()
    try:
        clicks = [results.get(timeout=15) for _ in workers]
        for worker in workers:
            worker.join(timeout=5)
            assert worker.exitcode == 0
    finally:
        for worker in workers:
            if worker.is_alive():
                worker.terminate()
            worker.join()
        results.close()

    assert sorted(click.reason for click in clicks) == ["already_decided", "recorded"]
    winner = next(click for click in clicks if click.reason == "recorded")
    winning_user = OWNER if winner.decision == "approve" else OWNER2
    desk = ButtonDesk(BOT, [OWNER, OWNER2], Clock(), database=database)
    try:
        assert desk.answer("req-1") == (winner.decision, winning_user)
        assert desk.click(ids[winner.decision], winning_user).reason == "duplicate"
    finally:
        desk.close()
