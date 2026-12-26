"""운영 변경 알림의 저장(`ops_watch`)과 API(`ops_watch_api`)."""
from __future__ import annotations

import pytest

from server_guard import ops_watch as ow
from test_ops_change import f, record

A, B, C = "a" * 40, "b" * 40, "c" * 40


@pytest.fixture
def store(tmp_path):
    return ow.OpsWatchStore(tmp_path / "web.db")


def register(store, plan="plan-1", result=None):
    return store.register(plan_id=plan, user_id="u1", repo="owner/name", branch="main", baseline_sha=A, result=result or record())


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


def test_registering_a_plan_again_replaces_the_old_watch(store):
    old = register(store)
    new = register(store)
    with pytest.raises(ow.NotFound):
        store.apply_analysis(old, B, port(9000))
    assert store.view("plan-1")["watch"]["watch_id"] == new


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
