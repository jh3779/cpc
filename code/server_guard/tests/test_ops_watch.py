"""운영 변경 알림의 저장(`ops_watch`)과 API(`ops_watch_api`)."""
from __future__ import annotations

from datetime import datetime, timezone

import pytest

from server_guard import ops_watch as ow
from test_ops_change import f, record

A, B, C = "a" * 40, "b" * 40, "c" * 40


@pytest.fixture
def store(tmp_path):
    return ow.OpsWatchStore(tmp_path / "web.db")


def register(store, plan="plan-1", result=None, public=False):
    return store.register(plan_id=plan, user_id="u1", repo="owner/name", branch="main", baseline_sha=A, result=result or record(),
                          public=public)


def open_kinds(store, plan="plan-1"):
    return [n["kind"] for n in store.view(plan)["notices"]]


def port(value):
    return record(port=f("confirmed", value))


def test_a_change_makes_one_notice_and_the_same_content_does_not_repeat(store):
    watch = register(store)
    store.apply_analysis(watch, B, port(9000))
    first = store.view("plan-1")["notices"]
    store.apply_analysis(watch, C, port(9000))
    assert [n["kind"] for n in first] == ["check_config"]
    assert store.view("plan-1")["notices"][0]["notice_id"] == first[0]["notice_id"]
    assert len(store.view("plan-1")["history"]) == 1


def test_new_content_replaces_the_notice_and_is_recorded(store):
    watch = register(store)
    store.apply_analysis(watch, B, port(9000))
    first = store.view("plan-1")["notices"][0]["notice_id"]
    store.apply_analysis(watch, C, port(9001))
    view = store.view("plan-1")
    assert [n["notice_id"] for n in view["notices"]] != [first] and len(view["notices"]) == 1
    assert [h["sha"] for h in view["history"]] == [B, C]


def test_a_vanished_change_says_cleared_only_if_something_was_delivered(store):
    watch = register(store)
    store.apply_analysis(watch, B, port(9000))
    store.apply_analysis(watch, C, record())
    assert open_kinds(store) == []
    store.apply_analysis(watch, B, port(9000))
    store.mark_delivered(store.view("plan-1")["notices"][0]["notice_id"])
    store.apply_analysis(watch, C, record())
    assert open_kinds(store) == ["cleared"]
    store.apply_analysis(watch, B, port(9000))
    assert open_kinds(store) == ["check_config"]
    assert len(store.view("plan-1")["history"]) == 5


def test_confirm_moves_the_baseline_to_what_the_user_saw(store):
    watch = register(store)
    store.apply_analysis(watch, B, port(9000))
    store.acknowledge(watch, B, store.view("plan-1")["watch"]["revision"])
    view = store.view("plan-1")
    assert view["watch"]["baseline_sha"] == B and view["notices"] == [] and view["changes"] == []
    assert len(view["history"]) == 1                      # 기록은 남는다


def test_confirm_is_refused_when_the_same_commit_was_analyzed_again(store):
    watch = register(store)
    store.apply_analysis(watch, B, port(9000))
    seen = store.view("plan-1")["watch"]["revision"]
    store.apply_analysis(watch, B, port(9000))                       # 같은 결과는 판이 그대로다
    assert store.view("plan-1")["watch"]["revision"] == seen
    store.apply_analysis(watch, B, port(9001))
    with pytest.raises(ow.Conflict):
        store.acknowledge(watch, B, seen)
    assert open_kinds(store) == ["check_config"]


def test_a_confirmed_notice_stays_closed_when_the_same_analysis_is_saved_again(store):
    watch = register(store)
    partial = {**record(), "run_status": "partial_failure", "errors": [{"code": "parse_error"}]}
    store.apply_analysis(watch, B, partial)
    store.acknowledge(watch, B, store.view("plan-1")["watch"]["revision"])
    store.apply_analysis(watch, B, partial)
    assert open_kinds(store) == []


def test_after_confirming_a_partial_analysis_a_complete_one_with_the_same_values_is_quiet(store):
    watch = register(store)
    partial = {**record(), "run_status": "partial_failure", "errors": [{"code": "parse_error"}]}
    store.apply_analysis(watch, B, partial)
    store.acknowledge(watch, B, store.view("plan-1")["watch"]["revision"])
    store.apply_analysis(watch, C, record())
    assert open_kinds(store) == []


def test_a_new_commit_with_identical_results_still_lists_unknown_fields(store):
    unknown = record(version=f("unknown"))
    watch = register(store, result=unknown)
    store.apply_analysis(watch, B, unknown)
    view = store.view("plan-1")
    assert view["still_unknown"] == ["version"] and view["notices"] == []


def test_confirm_is_refused_when_a_newer_commit_arrived(store):
    watch = register(store)
    store.apply_analysis(watch, B, port(9000))
    store.apply_analysis(watch, C, port(9001))
    with pytest.raises(ow.Conflict):
        store.acknowledge(watch, B, 1)
    assert store.view("plan-1")["watch"]["baseline_sha"] == A


def test_a_response_survives_a_reload_and_does_not_move_the_baseline(store, tmp_path):
    watch = register(store)
    store.apply_analysis(watch, B, port(9000))
    notice = store.view("plan-1")["notices"][0]["notice_id"]
    store.respond(watch, notice, "hold", "다음 주에", "u1")
    again = ow.OpsWatchStore(tmp_path / "web.db").view("plan-1")
    assert (again["notices"][0]["response"], again["notices"][0]["reason"]) == ("hold", "다음 주에")
    assert again["watch"]["baseline_sha"] == A


def test_a_modify_request_needs_a_reason_and_secrets_are_masked(store):
    watch = register(store)
    store.apply_analysis(watch, B, port(9000))
    notice = store.view("plan-1")["notices"][0]["notice_id"]
    with pytest.raises(ValueError):
        store.respond(watch, notice, "modify", "  ", "u1")
    fake = "AKI" + "AABCDEFGHIJKLMNOP"                 # 키 모양 가짜 값은 저장소 검사에 걸리지 않게 실행할 때 조립한다
    store.respond(watch, notice, "modify", f"키는 {fake}", "u1")
    assert fake not in store.view("plan-1")["notices"][0]["reason"]


def test_another_plans_notice_and_a_replaced_notice_cannot_be_answered(store):
    one, two = register(store, "plan-1"), register(store, "plan-2")
    store.apply_analysis(one, B, port(9000))
    old = store.view("plan-1")["notices"][0]["notice_id"]
    with pytest.raises(ow.NotFound):
        store.respond(two, old, "adopt", "", "u1")
    store.apply_analysis(one, C, port(9001))
    with pytest.raises(ow.Conflict):
        store.respond(one, old, "adopt", "", "u1")


def test_registering_a_plan_again_keeps_the_watch_and_another_repo_is_refused(store):
    old = register(store)
    store.apply_analysis(old, B, port(9000))
    before = store.view("plan-1")
    assert register(store) == old and store.view("plan-1") == before
    for repo, branch in (("owner/other", "main"), ("owner/name", "dev")):
        with pytest.raises(ow.Conflict):
            store.register(plan_id="plan-1", user_id="u1", repo=repo, branch=branch, baseline_sha=C, result=record())
    assert store.view("plan-1") == before


def test_evidence_lines_are_not_stored(store, tmp_path):
    result = record(port=f("confirmed", 8000, evidence=[{"path": "secret/place.py", "line_start": 1, "line_end": 1}]))
    register(store, result=result)
    assert b"secret/place.py" not in (tmp_path / "web.db").read_bytes()


# --- API ---

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fastapi import HTTPException  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from server_guard import api  # noqa: E402

ORIGIN = {"origin": "http://localhost:5173"}


@pytest.fixture
def web(monkeypatch, store):
    monkeypatch.setattr(api, "OPS_WATCH", store)
    watch = register(store)
    store.apply_analysis(watch, B, port(9000))
    return TestClient(api.app, base_url="http://127.0.0.1:8000")


def test_the_view_shows_changes_and_confirm_clears_them(web):
    body = web.get("/api/ops/changes", params={"plan_id": "plan-1"}).json()
    assert body["changes"][0]["field"] == "port" and body["watch"]["latest_sha"] == B
    seen = {"plan_id": "plan-1", "watch_id": body["watch"]["watch_id"], "seen_sha": B, "seen_revision": 1}
    stale = web.post("/api/ops/changes/confirm", json={**seen, "watch_id": "before-re-register"}, headers=ORIGIN)
    assert stale.status_code == 409
    r = web.post("/api/ops/changes/confirm", json=seen, headers=ORIGIN)
    assert r.status_code == 200 and r.json()["notices"] == []


def test_a_response_is_stored_and_read_back(web):
    notice = web.get("/api/ops/changes", params={"plan_id": "plan-1"}).json()["notices"][0]["notice_id"]
    body = {"plan_id": "plan-1", "notice_id": notice, "action": "adopt"}
    assert web.post("/api/ops/changes/respond", json=body, headers=ORIGIN).status_code == 200
    assert web.get("/api/ops/changes", params={"plan_id": "plan-1"}).json()["notices"][0]["response"] == "adopt"


def test_someone_who_does_not_own_the_plan_is_refused_everywhere(web, monkeypatch):
    def refuse(_request, _plan_id):
        raise HTTPException(404, "이 계정의 계획이 아니에요.")

    monkeypatch.setattr(api, "_own", refuse)
    assert web.get("/api/ops/changes", params={"plan_id": "plan-1"}).status_code == 404
    for path, extra in (("confirm", {"watch_id": "w", "seen_sha": B, "seen_revision": 1}), ("respond", {"notice_id": "x", "action": "adopt"})):
        assert web.post(f"/api/ops/changes/{path}", json={"plan_id": "plan-1", **extra}, headers=ORIGIN).status_code == 404


def test_without_a_database_the_api_says_so_and_an_unwatched_plan_is_empty(web, monkeypatch):
    assert web.get("/api/ops/changes", params={"plan_id": "other"}).json()["watch"] is None
    monkeypatch.setattr(api, "OPS_WATCH", None)
    assert web.get("/api/ops/changes", params={"plan_id": "plan-1"}).status_code == 409


def test_a_delivery_report_that_arrives_after_the_change_vanished_still_makes_one_cleared(store):
    watch = register(store)
    store.apply_analysis(watch, B, port(9000))
    first = store.view("plan-1")["notices"][0]["notice_id"]            # 봇이 보내는 중
    store.apply_analysis(watch, C, record())                           # 그사이 코드가 원래대로 돌아와 알림이 대체된다
    assert open_kinds(store) == []
    store.mark_delivered(first)                                        # 보고가 분석보다 늦게 닿는다
    assert open_kinds(store) == ["cleared"]
    store.mark_delivered(first)                                        # 같은 보고가 다시 와도 하나뿐이다
    assert open_kinds(store) == ["cleared"]


def test_a_late_delivery_report_leaves_a_confirmed_notice_and_a_still_present_change_alone(store):
    watch = register(store)
    store.apply_analysis(watch, B, port(9000))
    confirmed = store.view("plan-1")["notices"][0]["notice_id"]
    seen = store.view("plan-1")["watch"]
    store.acknowledge(watch, seen["latest_sha"], seen["revision"])      # 사용자가 「확인」해 닫았다
    store.mark_delivered(confirmed)
    assert open_kinds(store) == []
    store.apply_analysis(watch, C, port(9001))
    replaced = store.view("plan-1")["notices"][0]["notice_id"]
    store.apply_analysis(watch, B, port(9002))                         # 새 내용이 이전 알림을 대신한다(변화는 남아 있다)
    store.mark_delivered(replaced)
    assert open_kinds(store) == ["check_config"]


def test_the_first_delivery_time_is_kept_when_the_same_report_comes_again(store):
    watch = register(store, public=True)
    store.apply_analysis(watch, B, port(9000))
    notice = store.view("plan-1")["notices"][0]["notice_id"]

    def stamp():
        with store._connect() as db:
            return db.execute("SELECT delivered_at FROM ops_notices WHERE notice_id=?", (notice,)).fetchone()[0]

    assert stamp() is None and [n["notice_id"] for n in store.bot_notices()[0]] == [notice]
    store.mark_delivered(notice)
    first = stamp()
    assert first is not None and store.bot_notices()[0] == []
    store.mark_delivered(notice)
    assert stamp() == first
    with pytest.raises(ow.NotFound):
        store.mark_delivered("no-such-notice")


def test_a_file_made_before_the_bot_columns_gets_them_and_reopens_cleanly(tmp_path):
    import sqlite3
    path = tmp_path / "old.db"
    with sqlite3.connect(path) as db:
        db.execute("CREATE TABLE ops_watches (watch_id TEXT PRIMARY KEY, plan_id TEXT NOT NULL UNIQUE, user_id TEXT NOT NULL,"
                   " repo TEXT NOT NULL, branch TEXT NOT NULL, last_seen_sha TEXT NOT NULL, last_checked_at TEXT,"
                   " baseline_sha TEXT NOT NULL, baseline_result TEXT NOT NULL, latest_sha TEXT, latest_result TEXT,"
                   " revision INTEGER NOT NULL DEFAULT 0)")
        db.execute("INSERT INTO ops_watches VALUES ('w0','p0','u','o/n','main',?,NULL,?,'{}',NULL,NULL,0)", (A, A))
        db.execute("CREATE TABLE ops_notices (notice_id TEXT PRIMARY KEY, watch_id TEXT NOT NULL, kind TEXT NOT NULL,"
                   " change_key TEXT NOT NULL, fields TEXT NOT NULL, baseline_sha TEXT NOT NULL, created_at TEXT NOT NULL,"
                   " status TEXT NOT NULL, delivered_at TEXT, response TEXT, reason TEXT, responded_by TEXT, responded_at TEXT)")
        now = datetime.now(timezone.utc).isoformat()
        db.execute("INSERT INTO ops_notices VALUES ('n0','w0','check_config','k','[]',?,?,'superseded',NULL,NULL,NULL,NULL,NULL)", (A, now))
    store = ow.OpsWatchStore(path)
    with store._connect() as db:
        db.execute("UPDATE ops_watches SET is_public=1")
    assert [n["notice_id"] for n in store.bot_notices()[1]] == ["n0"]     # 대체 시각이 없는 예전 알림은 만든 시각으로 센다
    with store._connect() as db:
        db.execute("UPDATE ops_watches SET is_public=0")
    assert store.public_active() == []                                  # 예전 행은 공개로 등록된 적이 없어 봇에 나가지 않는다
    assert store.report_head("w0", B, datetime.now(timezone.utc)) == "closed"
    ow.OpsWatchStore(path)                                              # 두 번째로 열어도 그대로다


def test_the_view_tells_a_private_repository_from_one_that_can_no_longer_be_seen(store):
    def shown(plan):
        watch = store.view(plan)["watch"]
        return watch["state"], watch["is_public"]

    register(store, "private")
    gone = store.register(plan_id="gone", user_id="u1", repo="owner/gone", branch="main", baseline_sha=A, result=record(), public=True)
    assert shown("private") == ("active", False) and shown("gone") == ("active", True)
    with store._connect() as db:
        db.execute("UPDATE ops_watches SET state='unreachable' WHERE watch_id=?", (gone,))
    assert shown("gone") == ("unreachable", True)


def test_a_report_for_a_notice_replaced_before_the_confirm_does_not_bring_cleared_back(store):
    """같은 커밋을 다시 분석해 비교 기준의 커밋 ID가 그대로여도, 「확인」 앞의 알림은 새 기준에 세지 않는다."""
    watch = register(store)
    for delivered_first in (True, False):
        store.apply_analysis(watch, A, port(9000 if delivered_first else 9100))
        old = store.view("plan-1")["notices"][0]["notice_id"]
        if delivered_first:
            store.mark_delivered(old)
        store.apply_analysis(watch, A, port(9001 if delivered_first else 9101))      # 앞 알림이 대체된다
        seen = store.view("plan-1")["watch"]
        store.acknowledge(watch, seen["latest_sha"], seen["revision"])
        store.mark_delivered(old)
        assert open_kinds(store) == []
        store.apply_analysis(watch, B, port(9001 if delivered_first else 9101))      # 새 기준과 같은 내용
        assert open_kinds(store) == []
