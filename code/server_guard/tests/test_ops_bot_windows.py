"""운영 쪽 봇 창구 5개의 오프라인 시험. 실제 Discord·GitHub·클라우드는 부르지 않는다.

합의서(`Discord-봇-답변-20261225.md`)의 형식 그대로 시험한다. 인증기는 시험이 주입한다(실제 자격 발급은 따로).
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from server_guard import ops_watch as ow
from server_guard.discord_bot_api import BotPrincipal, bot_router
from server_guard.discord_responses import ResponseStore
from test_ops_change import f, record

A, B, C = "a" * 40, "b" * 40, "c" * 40
CHANNEL, MESSAGE = "700000000000000021", "700000000000000022"
OPS_URL = "https://cpc.example/ops"
NOW = datetime(2026, 12, 26, 3, tzinfo=timezone.utc)
TOKENS = {
    "watch": BotPrincipal("bot", frozenset({"repo_watch"})),
    "notices": BotPrincipal("bot", frozenset({"ops_notices"})),
    "deliver": BotPrincipal("bot", frozenset({"deliveries"})),
    "both": BotPrincipal("bot", frozenset({"deliveries", "ops_notices"})),
    "all": BotPrincipal("bot", frozenset({"repo_watch", "ops_notices", "deliveries"})),
}


def auth(token: str):
    return TOKENS.get(token)


def head(token: str = "all"):
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture
def ops(tmp_path):
    return ow.OpsWatchStore(tmp_path / "web.db")


@pytest.fixture
def client(tmp_path, ops):
    responses = ResponseStore(tmp_path / "responses.db", account_of=lambda _: None, is_approver=lambda _: False, now=lambda: NOW)
    app = FastAPI()
    app.include_router(bot_router(responses, auth, ops=ops, ops_url=OPS_URL))
    return TestClient(app)


def register(ops, plan="plan-1", repo="owner/name", public=True):
    return ops.register(plan_id=plan, user_id="u1", repo=repo, branch="main", baseline_sha=A, result=record(), public=public)


def port(value):
    return record(port=f("confirmed", value))


def report(client, watch_id, sha=B, observed="2026-12-26T10:00:00+09:00", token="all", **extra):
    body = {"watch_id": watch_id, "observed_at": observed, **({"head_sha": sha} if sha else {}), **extra}
    return client.post("/bot/repo-heads", json=body, headers=head(token))


def pending(ops, watch_id):
    with ops._connect() as db:
        row = db.execute("SELECT last_seen_sha, pending_sha, pending_since FROM ops_watches WHERE watch_id=?", (watch_id,)).fetchone()
    return dict(row)


def notices(client):
    """보낼 알림. 바깥 모양(`{"notices": [...], "replaced": [...]}`)이 달라지면 이 도우미를 쓰는 시험이 모두 실패한다."""
    body = client.get("/bot/ops-notices", headers=head()).json()
    assert set(body) == {"notices", "replaced"}
    return body["notices"]


def replaced(client):
    """보고 없이 대체된 알림의 ID. 봇이 채널에서 찾기만 하고 새로 보내지 않는다."""
    items = client.get("/bot/ops-notices", headers=head()).json()["replaced"]
    assert all(set(item) == {"notice_id", "created_at"} for item in items)
    return [item["notice_id"] for item in items]


def delivery(client, notice_id, token="all", report_id="r1", message=MESSAGE):
    return client.post("/bot/deliveries", json={"report_id": report_id, "notice_id": notice_id, "channel_id": CHANNEL,
                                                "message_id": message}, headers=head(token))


# ---------- 인증 ----------

def test_every_new_window_needs_its_own_scope(client, ops):
    watch = register(ops)
    calls = [("get", "/bot/repo-watches", None, "watch"), ("post", "/bot/repo-heads", {"watch_id": watch, "head_sha": B,
             "observed_at": "2026-12-26T10:00:00+09:00"}, "watch"), ("post", "/bot/repo-checks", {"watch_ids": [watch],
             "checked_at": "2026-12-26T10:00:00+09:00"}, "watch"), ("get", "/bot/ops-notices", None, "notices")]
    for method, path, body, need in calls:
        send = lambda token=None: getattr(client, method)(path, headers=head(token) if token else {}, **({"json": body} if body else {}))
        assert send().status_code == 401
        assert send("bogus").status_code == 401
        wrong = "notices" if need == "watch" else "watch"
        assert send(wrong).status_code == 403 and send(wrong).json()["detail"] == "bot_scope_required"
        assert send(need).status_code == 200


# ---------- 1. 확인 목록 ----------

def test_the_watch_list_gives_only_active_public_watches_with_the_agreed_fields(client, ops):
    public = register(ops, "p1", "owner/name", public=True)
    register(ops, "p2", "owner/secret", public=False)
    closed = register(ops, "p3", "owner/gone", public=True)
    with ops._connect() as db, db:
        db.execute("UPDATE ops_watches SET state='closed' WHERE watch_id=?", (closed,))
    got = client.get("/bot/repo-watches", headers=head()).json()
    assert got == {"watches": [{"watch_id": public, "repo": "owner/name", "branch": "main", "last_seen_sha": A}]}


def test_the_watch_list_is_an_empty_array_under_its_name_when_nothing_is_watched(client):
    assert client.get("/bot/repo-watches", headers=head()).json() == {"watches": []}


# ---------- 2. 새 커밋 보고 ----------

def test_a_new_commit_is_accepted_but_does_not_move_the_last_seen_commit(client, ops):
    watch = register(ops)
    assert report(client, watch).json() == {"status": "accepted"}
    state = pending(ops, watch)
    assert (state["last_seen_sha"], state["pending_sha"]) == (A, B) and state["pending_since"]


def test_the_same_commit_again_is_a_duplicate_and_does_not_restart_the_ten_minute_wait(client, ops):
    watch = register(ops)
    report(client, watch)
    first = pending(ops, watch)["pending_since"]
    assert report(client, watch).json() == {"status": "duplicate"}
    assert pending(ops, watch)["pending_since"] == first


def test_a_newer_commit_restarts_the_wait_and_going_back_to_an_older_one_is_new_again(client, ops):
    watch = register(ops)
    report(client, watch, B)
    assert report(client, watch, C).json() == {"status": "accepted"}
    assert pending(ops, watch)["pending_sha"] == C
    assert report(client, watch, B).json() == {"status": "accepted"}        # 예전 커밋으로 돌아간 변화는 새로 접수한다
    assert pending(ops, watch)["pending_sha"] == B
    assert report(client, watch, A).json() == {"status": "accepted"}        # 본 커밋으로 되돌아와도 접수한다(대기가 끝나면 서버가 지운다)


def test_a_late_report_of_an_older_look_does_not_replace_a_newer_commit(client, ops):
    watch = register(ops)
    at = lambda minute: f"2026-12-26T10:{minute:02d}:00+09:00"
    assert report(client, watch, C, at(12)).json() == {"status": "accepted"}
    waiting = pending(ops, watch)
    assert report(client, watch, B, at(0)).json() == {"status": "duplicate"}      # 먼저 본 B가 늦게 닿았다
    assert pending(ops, watch) == waiting
    assert report(client, watch, C, at(24)).json() == {"status": "duplicate"}     # 같은 커밋을 새로 봐도 대기는 그대로
    assert pending(ops, watch) == waiting
    assert report(client, watch, B, at(18)).json() == {"status": "duplicate"}     # 24분에 C를 본 뒤 닿은 18분의 관측
    assert report(client, watch, B, at(36)).json() == {"status": "accepted"}      # 실제로 B로 돌아갔다
    assert pending(ops, watch)["pending_sha"] == B


def test_the_last_seen_commit_with_nothing_waiting_is_a_duplicate(client, ops):
    watch = register(ops)
    assert report(client, watch, A).json() == {"status": "duplicate"}
    assert pending(ops, watch)["pending_sha"] is None


def test_closed_unknown_or_private_watches_answer_closed_and_keep_nothing(client, ops):
    private = register(ops, "p1", public=False)
    closed = register(ops, "p2")
    with ops._connect() as db, db:
        db.execute("UPDATE ops_watches SET state='unreachable' WHERE watch_id=?", (closed,))
    for watch_id in (private, closed, "no-such-watch"):
        assert report(client, watch_id).json() == {"status": "closed"}
    assert pending(ops, private)["pending_sha"] is None and pending(ops, closed)["pending_sha"] is None


def test_an_error_report_keeps_the_seen_and_pending_commits(client, ops):
    watch = register(ops)
    before = pending(ops, watch)
    assert report(client, watch, sha=None, error="not_found").json() == {"status": "accepted"}
    assert pending(ops, watch) == before
    assert report(client, "no-such-watch", sha=None, error="not_found").json() == {"status": "closed"}


@pytest.mark.parametrize("body", [
    {"watch_id": "w", "observed_at": "2026-12-26T10:00:00+09:00"},                                            # 둘 다 없음
    {"watch_id": "w", "head_sha": B, "error": "not_found", "observed_at": "2026-12-26T10:00:00+09:00"},      # 둘 다 있음
    {"watch_id": "w", "head_sha": B},                                                                         # 시각 없음
    {"watch_id": "w", "head_sha": B, "observed_at": "2026-12-26T10:00:00"},                                   # 시간대 없음
    {"watch_id": "w", "head_sha": "B" * 40, "observed_at": "2026-12-26T10:00:00+09:00"},                      # 대문자
    {"watch_id": "w", "head_sha": "b" * 39, "observed_at": "2026-12-26T10:00:00+09:00"},                      # 40자리가 아님
    {"watch_id": "w", "error": "timeout", "observed_at": "2026-12-26T10:00:00+09:00"},                        # 합의한 오류가 아님
    {"watch_id": "w", "head_sha": B, "observed_at": "2026-12-26T10:00:00+09:00", "team": "x"},                # 모르는 필드
])
def test_a_malformed_head_report_is_refused(client, body):
    assert client.post("/bot/repo-heads", json=body, headers=head()).status_code == 422


# ---------- 2-1. 확인 시각 보고 ----------

def checked(ops, watch_id):
    with ops._connect() as db:
        return db.execute("SELECT last_checked_at FROM ops_watches WHERE watch_id=?", (watch_id,)).fetchone()[0]


def test_check_times_are_recorded_for_known_open_watches_and_the_rest_do_not_reject_the_request(client, ops):
    one, two = register(ops, "p1"), register(ops, "p2")
    closed = register(ops, "p3")
    with ops._connect() as db, db:
        db.execute("UPDATE ops_watches SET state='closed' WHERE watch_id=?", (closed,))
    r = client.post("/bot/repo-checks", json={"watch_ids": [one, closed, "no-such-watch", one],
                                              "checked_at": "2026-12-26T10:05:00+09:00"}, headers=head())
    assert r.status_code == 200 and r.json() == {"status": "recorded"}
    assert datetime.fromisoformat(checked(ops, one)) == datetime(2026, 12, 26, 1, 5, tzinfo=timezone.utc)
    assert checked(ops, two) is None and checked(ops, closed) is None


def test_a_check_time_never_goes_back_and_never_runs_into_the_future(client, ops):
    watch = register(ops)
    send = lambda when: client.post("/bot/repo-checks", json={"watch_ids": [watch], "checked_at": when}, headers=head())
    send("2026-12-26T10:05:00+09:00")
    newest = checked(ops, watch)
    send("2026-12-26T10:00:00+09:00")                                       # 늦게 닿은 예전 보고
    assert checked(ops, watch) == newest
    future = (datetime.now(timezone.utc) + timedelta(days=3)).isoformat()
    send(future)                                                            # 시계가 틀린 봇
    assert datetime.fromisoformat(checked(ops, watch)) <= datetime.now(timezone.utc)


def test_an_empty_list_is_recorded_and_a_malformed_one_is_refused(client):
    assert client.post("/bot/repo-checks", json={"watch_ids": [], "checked_at": "2026-12-26T10:05:00+09:00"}, headers=head()).json() == {"status": "recorded"}
    for body in ({"watch_ids": ["w1"], "checked_at": "2026-12-26T10:05:00"}, {"watch_ids": [""], "checked_at": "2026-12-26T10:05:00+09:00"},
                 {"watch_ids": "w1", "checked_at": "2026-12-26T10:05:00+09:00"}, {"checked_at": "2026-12-26T10:05:00+09:00"}):
        assert client.post("/bot/repo-checks", json=body, headers=head()).status_code == 422


def test_five_hundred_watches_fit_in_one_report_and_one_more_is_refused_without_recording(client, ops):
    watch = register(ops)
    send = lambda count: client.post("/bot/repo-checks", headers=head(), json={
        "watch_ids": [watch, *(f"other-{i}" for i in range(count - 1))], "checked_at": "2026-12-26T10:05:00+09:00"})
    assert send(501).status_code == 422 and checked(ops, watch) is None
    assert send(500).json() == {"status": "recorded"} and checked(ops, watch) is not None


# ---------- 4. 알림 목록 ----------

def test_the_notice_list_has_the_agreed_fields_and_a_link_that_carries_the_notice_id(client, ops):
    watch = register(ops)
    ops.apply_analysis(watch, B, port(9000))
    got = notices(client)
    shown = ops.view("plan-1")["notices"][0]
    assert len(got) == 1 and set(got[0]) == {"notice_id", "kind", "repo", "change_key", "created_at", "url"}
    assert got[0]["notice_id"] == shown["notice_id"] and got[0]["kind"] == "check_config" and got[0]["repo"] == "owner/name"
    assert got[0]["created_at"] == shown["created_at"] and datetime.fromisoformat(got[0]["created_at"]).tzinfo is not None
    assert got[0]["url"] == f"{OPS_URL}?notice={shown['notice_id']}" and B not in str(got)          # 커밋 SHA는 넣지 않는다


def test_a_link_base_that_already_has_a_query_gets_an_ampersand(tmp_path, ops):
    responses = ResponseStore(tmp_path / "r.db", account_of=lambda _: None, is_approver=lambda _: False, now=lambda: NOW)
    app = FastAPI()
    app.include_router(bot_router(responses, auth, ops=ops, ops_url="https://cpc.example/ops?tab=changes"))
    watch = register(ops)
    ops.apply_analysis(watch, B, port(9000))
    url = notices(TestClient(app))[0]["url"]
    assert url.startswith("https://cpc.example/ops?tab=changes&notice=")


def test_replaced_confirmed_and_delivered_notices_leave_the_list(client, ops):
    watch = register(ops)
    ops.apply_analysis(watch, B, port(9000))
    old = notices(client)[0]["notice_id"]
    ops.apply_analysis(watch, C, port(9001))                                 # 새 알림이 이전 알림을 대신한다
    now = notices(client)
    assert len(now) == 1 and now[0]["notice_id"] != old
    assert delivery(client, now[0]["notice_id"]).status_code == 200
    assert notices(client) == []


def test_a_private_repositorys_notice_stays_on_the_screen_and_never_reaches_the_bot(client, ops):
    watch = register(ops, repo="owner/secret", public=False)
    ops.apply_analysis(watch, B, port(9000))
    assert notices(client) == []
    assert [n["kind"] for n in ops.view("plan-1")["notices"]] == ["check_config"]


def test_the_list_is_empty_without_notices(client, ops):
    register(ops)
    assert notices(client) == []


# ---------- 5. 전달 결과 ----------

def test_an_ops_notice_report_needs_both_scopes(client, ops):
    watch = register(ops)
    ops.apply_analysis(watch, B, port(9000))
    notice = notices(client)[0]["notice_id"]
    for only in ("deliver", "notices"):
        r = delivery(client, notice, only)
        assert r.status_code == 403 and r.json()["detail"] == "bot_scope_required"
    assert len(notices(client)) == 1          # 거절된 보고는 아무것도 바꾸지 않는다
    assert delivery(client, notice, "both").json() == {"status": "unverified"}


def test_another_kind_of_notice_still_needs_only_the_delivery_scope(client, ops):
    register(ops)
    assert delivery(client, "expiry-notice-1", "deliver").json() == {"status": "unverified"}
    assert delivery(client, "expiry-notice-1", "notices").status_code == 403


def test_a_successful_report_takes_the_notice_off_the_list_and_stamps_the_delivery_once(client, ops):
    watch = register(ops)
    ops.apply_analysis(watch, B, port(9000))
    notice = notices(client)[0]["notice_id"]
    assert delivery(client, notice).json() == {"status": "unverified"}
    assert notices(client) == []
    with ops._connect() as db:
        first = db.execute("SELECT delivered_at FROM ops_notices WHERE notice_id=?", (notice,)).fetchone()[0]
    assert first is not None
    assert delivery(client, notice).json() == {"status": "duplicate"}               # 같은 report_id를 다시 보냄
    with ops._connect() as db:
        assert db.execute("SELECT delivered_at FROM ops_notices WHERE notice_id=?", (notice,)).fetchone()[0] == first


def test_a_conflicting_report_is_refused_and_does_not_stamp_the_delivery(client, ops):
    watch = register(ops)
    ops.apply_analysis(watch, B, port(9000))
    notice = notices(client)[0]["notice_id"]
    assert delivery(client, notice, "both").status_code == 200
    with ops._connect() as db, db:
        db.execute("UPDATE ops_notices SET delivered_at=NULL WHERE notice_id=?", (notice,))
    assert delivery(client, notice, "both", message="700000000000000099").status_code == 409
    assert len(notices(client)) == 1


def test_a_report_that_failed_to_stamp_is_stamped_when_the_bot_sends_it_again(client, ops):
    watch = register(ops)
    ops.apply_analysis(watch, B, port(9000))
    notice = notices(client)[0]["notice_id"]
    delivery(client, notice)
    with ops._connect() as db, db:                                          # 첫 보고는 저장됐지만 도장이 안 찍힌 상황
        db.execute("UPDATE ops_notices SET delivered_at=NULL WHERE notice_id=?", (notice,))
    assert delivery(client, notice).json() == {"status": "duplicate"}
    assert notices(client) == []


def test_a_report_that_arrives_after_the_change_vanished_brings_one_cleared_notice(client, ops):
    watch = register(ops)
    ops.apply_analysis(watch, B, port(9000))
    first = notices(client)[0]["notice_id"]
    ops.apply_analysis(watch, C, record())                                  # 봇이 보내는 사이에 코드가 원래대로 돌아옴
    assert notices(client) == []
    assert delivery(client, first).status_code == 200
    got = notices(client)
    assert [n["kind"] for n in got] == ["cleared"] and got[0]["notice_id"] != first
    assert delivery(client, first).status_code == 200                       # 같은 보고가 다시 와도 하나뿐
    assert [n["kind"] for n in notices(client)] == ["cleared"]


def test_a_restarted_bot_gets_the_replaced_notice_back_and_its_report_brings_cleared(client, ops):
    watch = register(ops)
    ops.apply_analysis(watch, B, port(9000))
    sent = notices(client)[0]["notice_id"]                                  # 채널에 올리고 보고하기 전에 봇이 꺼졌다
    assert replaced(client) == []
    ops.apply_analysis(watch, C, record())                                  # 그사이 코드가 원래대로 돌아왔다
    assert notices(client) == [] and replaced(client) == [sent]             # 다시 켜진 봇이 ID를 되찾는다
    assert delivery(client, sent).status_code == 200
    assert [n["kind"] for n in notices(client)] == ["cleared"] and replaced(client) == []


def test_only_recent_public_unconfirmed_replaced_notices_are_offered(client, ops):
    watch, secret = register(ops, "p1"), register(ops, "p2", "owner/secret", public=False)
    for target in (watch, secret):
        ops.apply_analysis(target, B, port(9000))
        ops.apply_analysis(target, C, port(9001))
    offered = replaced(client)
    assert len(offered) == 1                                                # 비공개 저장소의 알림은 넣지 않는다

    def age(hours):
        with ops._connect() as db:
            db.execute("UPDATE ops_notices SET superseded_at=? WHERE notice_id=?",
                       ((datetime.now(timezone.utc) - timedelta(hours=hours)).isoformat(), offered[0]))

    age(25)
    assert replaced(client) == []
    age(23)
    assert replaced(client) == offered
    seen = ops.view("p1")["watch"]
    ops.acknowledge(watch, seen["latest_sha"], seen["revision"])            # 사용자가 확인하면 되찾을 필요가 없다
    assert replaced(client) == []


def test_a_not_found_report_takes_the_repo_off_the_list_at_once(client, ops):
    watch = register(ops)
    assert report(client, watch, sha=None, error="not_found").json() == {"status": "accepted"}
    assert client.get("/bot/repo-watches", headers=head()).json() == {"watches": []}      # 이름이 다음 목록에 나가지 않는다
    shown = ops.view("plan-1")["watch"]
    assert (shown["state"], shown["is_public"]) == ("unreachable", True)                  # 화면은 「볼 수 없습니다」로 안내한다
    assert shown["baseline_sha"] == A and shown["last_checked_at"] is None                # 기준은 남고 확인 성공으로 세지 않는다
    assert report(client, watch, sha=None, error="not_found").json() == {"status": "closed"}
    assert report(client, watch, sha=B).json() == {"status": "closed"}


def test_a_late_not_found_report_does_not_undo_a_newer_successful_check(client, ops):
    watch, now = register(ops), datetime.now(timezone.utc)
    ops.record_checks([watch], now - timedelta(minutes=1))
    assert ops.report_head(watch, None, now - timedelta(minutes=5)) == "duplicate"
    assert ops.view("plan-1")["watch"]["state"] == "active"
    assert ops.report_head(watch, None, now) == "accepted"
    assert ops.view("plan-1")["watch"]["state"] == "unreachable"


def test_waiting_notices_of_an_unreachable_repo_are_held_except_unwatchable(client, ops):
    watch, other = register(ops), register(ops, "plan-2", "owner/other")
    for target in (watch, other):
        ops.apply_analysis(target, B, port(9000))
    waiting = {n["repo"]: n["notice_id"] for n in notices(client)}
    assert set(waiting) == {"owner/name", "owner/other"}
    now = datetime.now(timezone.utc).isoformat()                            # 방금 한 분석보다 뒤에 본 404
    assert report(client, watch, sha=None, error="not_found", observed=now).json() == {"status": "accepted"}
    assert [n["repo"] for n in notices(client)] == ["owner/other"]          # 볼 수 없는 저장소의 이름은 팀 채널에 나가지 않는다
    assert waiting["owner/name"] in str(ops.view("plan-1"))                 # 운영 화면에는 남는다
    with ops._connect() as db:
        db.execute("UPDATE ops_notices SET kind='unwatchable' WHERE notice_id=?", (waiting["owner/name"],))
    assert "unwatchable" in [n["kind"] for n in notices(client)]            # 볼 수 없다는 알림만 예외다
    with ops._connect() as db:
        db.execute("UPDATE ops_notices SET kind='check_config' WHERE notice_id=?", (waiting["owner/name"],))
        db.execute("UPDATE ops_watches SET state='active' WHERE watch_id=?", (watch,))
    assert waiting["owner/name"] in [n["notice_id"] for n in notices(client)]                     # 돌아오면 다시 보낸다


def test_a_check_report_that_arrives_first_does_not_hide_the_new_commit(client, ops):
    watch, now = register(ops), datetime.now(timezone.utc)
    ops.record_checks([watch], now - timedelta(minutes=1))                                # 묶음 보고가 먼저 닿았다
    assert ops.report_head(watch, B, now - timedelta(minutes=2)) == "accepted"            # 같은 조회에서 본 새 커밋
    assert pending(ops, watch)["pending_sha"] == B
    assert ops.view("plan-1")["watch"]["last_checked_at"] == (now - timedelta(minutes=1)).isoformat()    # 화면 시각은 뒤로 가지 않는다
    assert ops.report_head(watch, C, now - timedelta(minutes=3)) == "duplicate"           # 더 먼저 본 커밋은 여전히 덮어쓰지 못한다
    assert pending(ops, watch)["pending_sha"] == B


def test_an_old_notice_replaced_just_now_is_still_offered(client, ops):
    watch = register(ops)
    ops.apply_analysis(watch, B, port(9000))
    with ops._connect() as db:
        db.execute("UPDATE ops_notices SET created_at=?", ((datetime.now(timezone.utc) - timedelta(hours=25)).isoformat(),))
    sent = notices(client)[0]["notice_id"]                                                # 하루 넘게 꺼졌던 봇이 이제 보냈다
    ops.apply_analysis(watch, C, record())
    assert replaced(client) == [sent]
    assert delivery(client, sent).status_code == 200
    assert [n["kind"] for n in notices(client)] == ["cleared"]


def test_a_notice_held_by_a_404_can_still_be_reported_by_its_id_only(client, ops):
    watch, secret = register(ops), register(ops, "plan-2", "owner/secret", public=False)
    for target in (watch, secret):
        ops.apply_analysis(target, B, port(9000))
    sent = notices(client)[0]["notice_id"]                                                # 보낸 뒤 보고 전에 봇이 꺼졌다
    assert ops.report_head(watch, None, datetime.now(timezone.utc)) == "accepted"
    assert notices(client) == [] and replaced(client) == [sent]                           # 이름 없이 ID와 만든 시각만 나간다
    with ops._connect() as db:
        db.execute("UPDATE ops_watches SET state='active' WHERE watch_id=?", (watch,))
    assert [n["notice_id"] for n in notices(client)] == [sent] and replaced(client) == []  # 돌아오면 보낼 목록에만 있다
    with ops._connect() as db:
        db.execute("UPDATE ops_watches SET state='unreachable' WHERE watch_id=?", (watch,))
    assert delivery(client, sent).status_code == 200
    assert replaced(client) == []


def test_a_404_in_the_middle_of_the_read_never_puts_one_notice_in_both_lists(client, ops, monkeypatch):
    watch = register(ops)
    ops.apply_analysis(watch, B, port(9000))
    connect, opened = ops._connect, []

    def connect_with_a_404_in_between():
        opened.append(1)
        if len(opened) == 2:                                                # 목록을 두 번에 나눠 읽으면 그 사이에 404가 처리된다
            monkeypatch.setattr(ops, "_connect", connect)
            assert ops.report_head(watch, None, datetime.now(timezone.utc)) == "accepted"
        return connect()

    monkeypatch.setattr(ops, "_connect", connect_with_a_404_in_between)
    body = client.get("/bot/ops-notices", headers=head()).json()
    monkeypatch.setattr(ops, "_connect", connect)
    to_send, to_look_up = ([n["notice_id"] for n in body[name]] for name in ("notices", "replaced"))
    assert len(to_send + to_look_up) == 1                                   # 한 알림은 한 목록에만 있다


# ---------- 설정 ----------

def test_the_new_windows_exist_only_when_a_store_is_given(tmp_path):
    responses = ResponseStore(tmp_path / "r.db", account_of=lambda _: None, is_approver=lambda _: False, now=lambda: NOW)
    app = FastAPI()
    app.include_router(bot_router(responses, auth))
    plain = TestClient(app)
    for path in ("/bot/repo-watches", "/bot/ops-notices"):
        assert plain.get(path, headers=head()).status_code == 404
    assert plain.post("/bot/deliveries", json={"report_id": "r1", "notice_id": "n1", "channel_id": CHANNEL, "message_id": MESSAGE},
                      headers=head("deliver")).json() == {"status": "unverified"}
    with pytest.raises(ValueError):
        bot_router(responses, auth, ops=ow.OpsWatchStore(tmp_path / "w.db"))
