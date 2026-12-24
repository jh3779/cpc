"""웹 작업 기록(로컬 SQLite) — 다시 켜도 남고, 계정 번호·ARN·폴더 경로·파일 원문은 남기지 않으며, 저장 실패가 화면 동작을 바꾸지 않는다."""
from __future__ import annotations

import sqlite3

import pytest

from server_guard import web_history as wh

ACCOUNT = "1" * 12
ARN = f"arn:aws:iam::{ACCOUNT}:role/demo"
PLAN = "plan-svc-202612031259-ebfe524c9094"


def test_nothing_is_stored_unless_a_file_is_configured(tmp_path):
    store = wh.HistoryStore.from_env({})
    store.record("analysis", mode="mock", project="svc")
    assert not store.enabled and store.recent() == []


def test_records_survive_a_restart_newest_first(tmp_path):
    env = {wh.ENV_WEB_DB: str(tmp_path / "sub" / "history.db")}
    first = wh.HistoryStore.from_env(env)
    first.record("analysis", mode="engine", project="svc", status="web_app")
    first.record("design", mode="engine", project="svc", plan_id=PLAN, status="ALLOW", detail={"resources": ["instance"]})
    again = wh.HistoryStore.from_env(env).recent()
    assert [r["kind"] for r in again] == ["design", "analysis"] and again[0]["plan_id"] == PLAN and again[0]["detail"] == {"resources": ["instance"]}
    assert len(wh.HistoryStore.from_env(env).recent(limit=1)) == 1
    assert (tmp_path / "sub" / "history.db").stat().st_mode & 0o077 == 0


def test_account_numbers_and_arns_are_masked_but_plan_ids_are_kept(tmp_path):
    path = tmp_path / "h.db"
    store = wh.HistoryStore(path)
    store.record("deploy", mode="aws", project=f"acct {ACCOUNT}", plan_id=PLAN, status=ARN,
                 detail={"error": f"AccessDenied {ARN} account {ACCOUNT}", "log": f"/aws/lambda/{PLAN}-test"})
    row = store.recent()[0]
    assert ACCOUNT.encode() not in path.read_bytes() and b"arn:aws" not in path.read_bytes()
    assert row["plan_id"] == PLAN and row["detail"]["log"] == f"/aws/lambda/{PLAN}-test" and "<ARN>" in row["status"]


def test_repeated_results_are_written_once(tmp_path):
    store = wh.HistoryStore(tmp_path / "h.db")
    for status in ("done", "done", "retry"):
        store.record("cleanup_result", mode="engine", plan_id=PLAN, status=status, detail={"rows": 1}, once=True)
    assert [r["status"] for r in store.recent()] == ["retry", "done"]


def test_once_compares_with_the_plans_latest_record(tmp_path):
    store = wh.HistoryStore(tmp_path / "h.db")
    result = {"action": "teardown", "left": 1}
    store.record("deploy", mode="engine", plan_id=PLAN, status="teardown_failed", detail=result, once=True)
    store.record("deploy", mode="engine", plan_id=PLAN, status="teardown_started", detail={"action": "teardown"})
    store.record("deploy", mode="engine", plan_id=PLAN, status="teardown_failed", detail=result, once=True)

    assert [(row["status"], row["detail"]) for row in reversed(store.recent())] == [
        ("teardown_failed", result),
        ("teardown_started", {"action": "teardown"}),
        ("teardown_failed", result),
    ]


def test_once_cleanup_result_is_recorded_again_after_an_intervening_plan_event(tmp_path):
    store = wh.HistoryStore(tmp_path / "h.db")
    result = {"rows": 1}
    store.record("cleanup_result", mode="engine", plan_id=PLAN, status="recorded", detail=result, once=True)
    store.record("deploy", mode="engine", plan_id=PLAN, status="teardown_started", detail={"action": "teardown"})
    store.record("cleanup_result", mode="engine", plan_id=PLAN, status="recorded", detail=result, once=True)

    assert [row["kind"] for row in reversed(store.recent())] == ["cleanup_result", "deploy", "cleanup_result"]


def test_a_configured_file_that_cannot_be_opened_stops_the_server(tmp_path):
    with pytest.raises(wh.HistoryConfigError):
        wh.HistoryStore(tmp_path)                                   # 폴더를 파일로 가리켰다


def test_a_later_write_failure_does_not_raise_and_is_reported(tmp_path, monkeypatch):
    store = wh.HistoryStore(tmp_path / "h.db")

    def broken(self):
        raise sqlite3.OperationalError("disk I/O error")
    monkeypatch.setattr(wh.HistoryStore, "_connect", broken)
    store.record("analysis", mode="engine", project="svc")
    assert "저장하지 못했다" in store.last_error and store.recent() == []


# ---- HTTP: 실제 화면 흐름이 남기는 것 ----
@pytest.fixture
def web(tmp_path, monkeypatch):
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    from server_guard import api

    monkeypatch.setattr(api, "HISTORY", wh.HistoryStore(tmp_path / "db" / "h.db"))
    return api, TestClient(api.app, base_url="http://127.0.0.1", headers={"Origin": "http://localhost:5173"})


def _project(tmp_path):
    root = tmp_path / "secret-folder-name" / "shop-app"
    root.mkdir(parents=True)
    (root / "requirements.txt").write_text("flask==3.0.0-marker\npsycopg2-binary\n", encoding="utf-8")
    (root / "app.py").write_text("from flask import Flask\napp = Flask(__name__)\n", encoding="utf-8")
    return root


def test_the_web_flow_is_recorded_without_paths_file_text_or_arns(web, tmp_path):
    api, client = web
    analyzed = client.post("/api/analyze", json={"folder": str(_project(tmp_path))}).json()
    plan = client.post("/api/design/prepare", json={"profile": analyzed["profile"], "design_text": analyzed["design_text"]}).json()
    assert client.post("/api/deploy/aws/connect", json={"plan_id": plan["plan_id"], "role_arn": ARN}).status_code == 200
    assert client.post("/api/deploy/approval/submit", json={"plan_id": plan["plan_id"], "digest": plan["digest"], "fee_confirmed": True}).status_code == 200

    body = client.get("/api/history").json()

    assert body["enabled"] and not body["error"]
    assert [i["kind"] for i in body["items"]] == ["deploy", "design", "analysis"]
    assert body["items"][1]["plan_id"] == plan["plan_id"] and body["items"][2]["project"] == "shop-app"
    raw = api.HISTORY.path.read_bytes()
    for forbidden in (b"secret-folder-name", b"3.0.0-marker", ACCOUNT.encode(), b"arn:aws:iam::" + ACCOUNT.encode()):
        assert forbidden not in raw


def test_cleanup_actions_are_recorded_and_polling_does_not_repeat_them(web):
    _, client = web
    pid = "history-demo"
    client.post(f"/api/cleanup/{pid}/backup", json={})
    client.get(f"/api/cleanup/{pid}/result")                            # 승인 전 조회는 결과가 아니다
    client.post(f"/api/cleanup/{pid}/approval", json={"action": "approve", "checked": True})
    for _ in range(3):
        client.get(f"/api/cleanup/{pid}/result")
    kinds = [i["kind"] for i in client.get("/api/history").json()["items"]]
    assert kinds.count("cleanup_backup") == 1 and kinds.count("cleanup_approval") == 1
    assert 1 <= kinds.count("cleanup_result") <= 2                       # 내용이 바뀔 때만(모의 응답은 몇 번 뒤 한 줄이 바뀐다)


def test_a_broken_history_file_does_not_change_the_screen_response(web, tmp_path, monkeypatch):
    _, client = web
    root = _project(tmp_path)

    def broken(self):
        raise sqlite3.OperationalError("disk I/O error")
    monkeypatch.setattr(wh.HistoryStore, "_connect", broken)
    assert client.post("/api/analyze", json={"folder": str(root)}).status_code == 200
    assert "못했다" in client.get("/api/history").json()["error"]


# ---- #214 리뷰 보완 ----
@pytest.mark.parametrize("plan_id", [f"plan-{ACCOUNT}", f"plan-x-{ACCOUNT}-abcdef123456", f"plan-{ARN}", f"plan-x-209999999999-abcdef123456",
                                     f"plan-{ACCOUNT}-202612031259-abcdef123456"])
def test_values_that_only_look_like_plan_ids_are_still_masked(tmp_path, plan_id):
    path = tmp_path / "h.db"
    store = wh.HistoryStore(path)
    store.record("deploy", mode="mock", plan_id=plan_id, detail={"echo": plan_id})
    raw = path.read_bytes()
    assert ACCOUNT.encode() not in raw and b"arn:aws" not in raw and b"209999999999" not in raw


def test_two_simultaneous_identical_results_are_written_once(tmp_path):
    import threading
    import time

    class Slow(sqlite3.Connection):                                         # 「없음」을 확인한 뒤 잠시 멈춰, 두 요청이 같은 판단을 하게 만든다
        def execute(self, sql, *args):
            cur = super().execute(sql, *args)
            if sql.startswith("SELECT kind, mode, project, plan_id, status, detail FROM history"):
                time.sleep(0.3)
            return cur
    store = wh.HistoryStore(tmp_path / "h.db")
    store._factory = Slow
    start = threading.Barrier(2)

    def go():
        start.wait()
        store.record("cleanup_result", mode="engine", plan_id=PLAN, status="recorded", detail={"rows": 1}, once=True)
    threads = [threading.Thread(target=go) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(store.recent()) == 1


def test_a_missed_write_stays_reported_after_later_writes_succeed(tmp_path, monkeypatch):
    store = wh.HistoryStore(tmp_path / "h.db")
    real = wh.HistoryStore._connect
    calls = {"n": 0}

    def flaky(self):
        calls["n"] += 1
        if calls["n"] == 1:
            raise sqlite3.OperationalError("database is locked")
        return real(self)
    monkeypatch.setattr(wh.HistoryStore, "_connect", flaky)
    store.record("analysis", mode="engine", project="a")                   # 놓침
    store.record("design", mode="engine", project="a")                     # 다음은 성공
    assert len(store.recent()) == 1
    assert "1건" in store.write_error and store.read_error == ""


def test_a_real_plan_id_keeps_its_time_and_run_id_but_not_an_account_in_the_name(tmp_path):
    store = wh.HistoryStore(tmp_path / "h.db")
    store.record("design", mode="engine", plan_id=f"plan-{ACCOUNT}-202612031259-abcdef123456")
    assert store.recent()[0]["plan_id"] == "plan-<ACCT>-202612031259-abcdef123456"


def test_deployment_query_matches_owner_and_old_designs_outside_recent_window(tmp_path):
    path = tmp_path / "history.db"
    store = wh.HistoryStore(path)
    store.record("design", mode="engine", plan_id=PLAN, project="previous title", github_id=1)
    store.record("design", mode="engine", plan_id=PLAN, project="latest title", github_id=1)
    store.record("design", mode="engine", plan_id=PLAN, project="unrelated title", github_id=2)
    store.record("deploy", mode="engine", plan_id=PLAN, status="ALLOW",
                 detail={"status": "created", "created": ["test-resource"]}, github_id=1)
    store.record("deploy", mode="engine", plan_id="plan-other", status="ALLOW",
                 detail={"status": "created", "created": ["test-resource"]}, github_id=2)
    store.record("deploy", mode="mock", plan_id="plan-empty", status="ALLOW",
                 detail={"status": "approved", "created": []}, github_id=1)
    with sqlite3.connect(path) as db:
        db.executemany(
            "INSERT INTO history (at, kind, mode, project, plan_id, status, detail, github_id) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            [("2026-12-13", "analysis", "mock", "other", "", "web_app", "{}", 1)] * (wh.MAX_LIMIT + 1),
        )

    assert all(row["kind"] == "analysis" for row in store.recent(wh.MAX_LIMIT))
    events = store.deployment_events(owner=1, owned_only=True)
    assert [(event.plan_id, event.project, event.status, event.created_resources) for event in events] == [
        (PLAN, "latest title", "created", True),
        ("plan-empty", "", "approved", False),
    ]
    assert [row["plan_id"] for row in wh.summarize_deployments(events)] == [PLAN]
    assert store.deployment_events(owner=None, owned_only=True) == []
    assert len(store.deployment_events()) == 3


def test_deployment_query_does_not_recreate_a_missing_history_file(tmp_path):
    path = tmp_path / "history.db"
    store = wh.HistoryStore(path)
    path.unlink()

    with pytest.raises(wh.HistoryReadError):
        store.deployment_events()
    assert not path.exists()


def test_ops_view_is_never_a_deployment():
    from server_guard.web_history import DeploymentEvent, summarize_deployments

    event = DeploymentEvent("ops-view", "2026-12-22", "demo", "created", True)
    assert summarize_deployments([event]) == []
