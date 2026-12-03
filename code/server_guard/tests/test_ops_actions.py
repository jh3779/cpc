"""운영 화면 조치(D-089) — 정리 검토로 이동(B)·서버 하나 중지(C1). 실제 AWS를 부르지 않는다(engine = `FakeCloud`).

불변 조건
- 조회(`GET /api/ops/{plan}/actions`)는 읽기만 한다. 대상 목록은 서버가 정한다(중지: 이 계획의 정리 제안 중 중지 항목).
- 중지는 그 목록 밖의 ID(삭제 후보·범위 밖·없는 ID)를 받지 않는다.
- 모든 조치는 확인 체크와 지금 이 서버의 모드·인스턴스가 있어야 한다. 모의(mock) 모드는 조치를 성공으로 답하지 않는다.
- 조치는 파이프라인(승인 → 재확인 → 실행기 → 감사)을 거치고, 거부·결과 불명은 코드와 함께 실패로 보인다.
- 운영 화면 조치는 정리 승인 상태를 바꾸지 않고, 뒤이은 정리 승인은 이미 중지한 서버를 다시 다루지 않는다."""
from __future__ import annotations

import ast
from datetime import timedelta
from pathlib import Path

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fastapi.testclient import TestClient  # noqa: E402

from server_guard import api, web_backend as wb  # noqa: E402
from server_guard.ops_status import FLAG_KO as OPS_FLAG_KO  # noqa: E402

ORIGIN = {"origin": "http://localhost:5173"}
PID = "plan-ops-actions"
SRC = Path(__file__).resolve().parents[1] / "src" / "server_guard"


def client(monkeypatch, mode="engine"):
    monkeypatch.setattr(api, "BACKEND", wb.make_backend({wb.ENV_WEB_BACKEND: mode} if mode != "mock" else {}))
    return TestClient(api.app, base_url="http://127.0.0.1:8000")


def guard() -> dict[str, str]:
    return {"expected_mode": api.BACKEND.mode, "server_instance": api.BACKEND.instance}


def actions(c, pid=PID) -> dict:
    r = c.get(f"/api/ops/{pid}/actions")
    assert r.status_code == 200, r.text
    return r.json()


def act(c, verb, rid, pid=PID, **over):
    return c.post(f"/api/ops/{pid}/{verb}", json={"resource_id": rid, "checked": True, **guard(), **over}, headers=ORIGIN)


def session(pid=PID):
    return api.BACKEND.cleanup.session(pid)


def fake_of(pid=PID):
    return session(pid).cloud._inner                                      # engine_world: PolicyEnforcedCloud(FakeCloud)


def ids(rows) -> set[str]:
    return {r["id"] for r in rows}


def events_for(rid, pid=PID) -> list[tuple[str, str]]:
    return [(e["event"], e["code"]) for e in session(pid).pipeline.audit.entries if e["resource_id"] == rid]


def the_idle_server(c, pid=PID) -> str:
    stoppable = actions(c, pid)["stoppable"]
    assert len(stoppable) == 1, stoppable
    return stoppable[0]["id"]


def no_approval_was_issued(pid=PID) -> bool:
    return not [e for e in session(pid).pipeline.audit.entries if e["event"] == "approval_issued"]


# ---------------------------------------------------------------- B. 정리 검토로 이동
def test_the_actions_come_from_the_cleanup_proposals_of_the_same_plan(monkeypatch):
    c = client(monkeypatch)
    body = actions(c)
    s = session()
    assert body["mode"] == "engine"
    assert ids(body["cleanup_candidates"]) == {it.resource_id for it in s.items if it.label == "cleanup"}
    assert ids(body["stoppable"]) == {it.resource_id for it in s.items if it.label == "cleanup" and it.action == "stop"}
    assert body["stop_blocked_reason"] is None
    plan = c.get(f"/api/cleanup/{PID}").json()                            # 정리 화면 행에도 같은 ID가 실려 두 화면을 맞출 수 있다
    assert [r["id"] for r in plan["resources"]] == [it.resource_id for it in s.items]


def test_the_mock_cleanup_rows_stay_as_they_were_with_an_empty_id(monkeypatch):
    rows = client(monkeypatch, "mock").get(f"/api/cleanup/{PID}").json()["resources"]
    assert rows and all(r["id"] is None for r in rows)


def test_expiring_items_outside_the_cleanup_proposals_get_a_note(monkeypatch):
    assert wb.EXPIRY_FLAGS <= set(OPS_FLAG_KO)                           # 운영 현황의 표시 코드와 같은 이름을 쓴다
    c = client(monkeypatch)
    actions(c)
    fake = fake_of()
    young = fake.add_volume(tags={"env": "test", "expires": "2000-01-01"}, age=timedelta(days=1))   # 만료는 지났지만 정리 규칙(방치 7일)에는 아직 안 걸린다
    body = actions(c)
    assert young in ids(body["expiry_not_proposed"])
    assert not (ids(body["expiry_not_proposed"]) & ids(body["cleanup_candidates"]))


def test_the_actions_view_only_reads(monkeypatch):
    c = client(monkeypatch)
    real = api.BACKEND.cleanup._world_for
    called: list[str] = []

    class ReadsOnly:
        def __init__(self, inner):
            self.inner = inner

        def __getattr__(self, name):
            value = getattr(self.inner, name)
            if callable(value):
                called.append(name)
                assert not name.startswith(("stop", "start", "delete", "create", "terminate", "tag", "set", "put")), name
            return value
    api.BACKEND.cleanup._world_for = lambda pid: (lambda cl: (ReadsOnly(cl[0]), cl[1]))(real(pid))
    assert c.get(f"/api/ops/{PID}/actions").status_code == 200 and "list_inventory" in called


def test_the_mock_mode_has_no_ops_actions(monkeypatch):
    r = client(monkeypatch, "mock").get(f"/api/ops/{PID}/actions")
    assert r.status_code == 409 and r.json()["detail"] == wb.OPS_MOCK_REFUSAL


@pytest.mark.parametrize("bad", ["a" * 200, "x y", "p;q"])
def test_a_strange_plan_id_is_refused(monkeypatch, bad):
    assert client(monkeypatch).get(f"/api/ops/{bad}/actions").status_code == 400


# ---------------------------------------------------------------- C1. 서버 하나 중지
def test_an_ops_stop_goes_through_the_pipeline_and_reports_the_reread_state(monkeypatch):
    c = client(monkeypatch)
    rid = the_idle_server(c)
    r = act(c, "stop", rid)
    assert r.status_code == 200, r.text
    body = r.json()
    assert (body["action"], body["outcome"], body["ok"], body["status"]) == ("stop", "EXECUTED", True, "중지됨")
    assert fake_of().get(rid).state == "stopped"
    assert events_for(rid)[-3:] == [("owner_asked", "stop"), ("approval_issued", "stop"), ("stopped", "EXECUTED")]
    assert [e["details"] for e in session().pipeline.audit.entries if e["event"] == "stopped"] == [{"stop_called": True}]
    assert session().pipeline.audit.verify() == []                       # 세션의 감사 체인에 그대로 이어진다
    again = act(c, "stop", rid)
    assert again.status_code == 409 and again.json()["detail"] == wb.OPS_ALREADY_STOPPED


@pytest.mark.parametrize("pick", ["delete_candidate", "out_of_scope", "unknown"])
def test_an_ops_stop_refuses_anything_outside_the_proposed_stop_set(monkeypatch, pick):
    c = client(monkeypatch)
    body = actions(c)
    fake = fake_of()
    rid = {"delete_candidate": next(t["id"] for t in body["cleanup_candidates"] if t["id"] not in ids(body["stoppable"])),
           "out_of_scope": next(r.id for r in fake.list_inventory() if r.tags.get("env") == "prod"),
           "unknown": "i-does-not-exist"}[pick]
    before = {r.id: getattr(r, "state", None) for r in fake.list_inventory()}
    r = act(c, "stop", rid)
    assert r.status_code == 409 and r.json()["detail"] == wb.OPS_NOT_STOP_TARGET
    assert {r.id: getattr(r, "state", None) for r in fake.list_inventory()} == before and no_approval_was_issued()


@pytest.mark.parametrize("over, status", [
    ({"checked": False}, 400),
    ({"expected_mode": None, "server_instance": None}, 409),
    ({"server_instance": "0" * 16}, 409),
    ({"expected_mode": "mock"}, 409),
])
def test_an_ops_stop_needs_the_check_and_this_servers_mode_and_instance(monkeypatch, over, status):
    c = client(monkeypatch)
    rid = the_idle_server(c)
    r = act(c, "stop", rid, **over)
    assert r.status_code == status and fake_of().get(rid).state == "running" and no_approval_was_issued()


@pytest.mark.parametrize("extra", [{"expected_mode": None, "server_instance": None}, {}])
def test_the_mock_mode_never_reports_an_ops_stop_as_done(monkeypatch, extra):
    c = client(monkeypatch, "mock")
    r = act(c, "stop", "i-0001", **extra)
    assert r.status_code == 409 and r.json() == {"detail": wb.OPS_MOCK_REFUSAL}


def test_an_ops_stop_leaves_the_cleanup_approval_untouched_and_cleanup_still_runs(monkeypatch):
    c = client(monkeypatch)
    rid = the_idle_server(c)
    assert act(c, "stop", rid).json()["ok"]
    s = session()
    assert (s.approval, s.results, s.targets, s.channel.approved, s.approved_at) == ("pending", {}, frozenset(), frozenset(), None)
    name = wb.display_name(next(it for it in s.items if it.resource_id == rid))
    section = {line["label"]: line["value"] for line in c.get(f"/api/cleanup/{PID}/approval").json()["deleteSection"]}
    assert name not in section.get("중지", []) and section[wb.ALREADY_STOPPED_LABEL] == [name]
    assert c.post(f"/api/cleanup/{PID}/backup", json=guard(), headers=ORIGIN).json()["backupState"] == "done"
    assert c.post(f"/api/cleanup/{PID}/approval", json={"action": "approve", "checked": True, **guard()}, headers=ORIGIN).status_code == 200
    assert rid not in s.targets and rid not in s.results                  # 이미 멈춘 서버는 이번 정리 승인 대상에서 뺐다
    assert [e for e in events_for(rid) if e[0] == "owner_asked"] == [("owner_asked", "stop")]     # 두 번 묻지 않았다
    assert any(r.action == "delete" and r.outcome == "EXECUTED" for r in s.results.values())       # 나머지 정리는 그대로 돈다
    result = c.get(f"/api/cleanup/{PID}/result").json()
    rows = {row["resource"]: row for row in result["rows"]}
    assert rows[name]["status"] == "중지됨" and wb.OPS_STOPPED_OUTSIDE_APPROVAL in rows[name]["detail"]
    left = [it for it in s.items if it.label == "cleanup" and it.resource_id != rid
            and not (it.resource_id in s.results and s.results[it.resource_id].outcome == "EXECUTED")]
    assert any(f"정리하지 못한 대상 {len(left)}개" in line for line in result["remainingCostLines"])   # 이미 멈춘 서버를 「남은 대상」으로 세지 않는다


def test_a_refused_stop_shows_its_code_and_is_never_reported_as_success(monkeypatch):
    c = client(monkeypatch)
    rid = the_idle_server(c)
    fake = fake_of()
    real_get = fake.get

    def unobservable(resource_id, kind=None):
        r = real_get(resource_id, kind)
        if resource_id == rid:
            r.activity_observable = False                                 # 키 페어 SSH처럼 기록되지 않는 접속 경로가 있는 서버
        return r
    fake.get = unobservable
    body = act(c, "stop", rid).json()
    assert (body["ok"], body["outcome"], body["code"]) == (False, "DENIED", "activity_unobservable")
    assert body["status"] == wb.OPS_NOT_DONE_STATUS and body["detail"] == wb.OPS_CODE_KO["activity_unobservable"]
    assert fake.get(rid).state == "running" and rid in ids(actions(c)["stoppable"])
    assert session().ops_results[rid].code == "activity_unobservable"   # 마지막 결과는 서버별로 남는다(정리 승인 상태와 따로)
    assert session().results == {}


def test_an_ops_stop_waits_while_the_cleanup_is_held_running_or_blocked(monkeypatch):
    c = client(monkeypatch)
    rid = the_idle_server(c)
    c.post(f"/api/cleanup/{PID}/approval", json={"action": "hold"}, headers=ORIGIN)
    assert act(c, "stop", rid).json()["detail"] == wb.OPS_HELD and actions(c)["stop_blocked_reason"] == wb.OPS_HELD
    c.post(f"/api/cleanup/{PID}/approval", json={"action": "resume"}, headers=ORIGIN)
    session().running = True
    assert act(c, "stop", rid).json()["detail"] == wb.OPS_BUSY
    session().running = False
    monkeypatch.setattr(api.BACKEND.cleanup, "blocked_reason", lambda: "결과를 확정하지 못한 삭제 의도가 1건 남아 있어요")
    blocked = act(c, "stop", rid)
    assert blocked.status_code == 409 and "확정하지 못한" in blocked.json()["detail"]
    assert fake_of().get(rid).state == "running" and no_approval_was_issued()


def test_a_server_that_is_no_longer_idle_is_not_stopped(monkeypatch):
    c = client(monkeypatch)
    rid = the_idle_server(c)
    fake_of().touch(rid)                                                  # 화면을 연 뒤 누군가 다시 쓰기 시작했다
    r = act(c, "stop", rid)
    assert r.status_code == 409 and r.json()["detail"] == wb.OPS_NO_LONGER_PROPOSED
    assert fake_of().get(rid).state == "running" and no_approval_was_issued()


def test_the_request_ids_of_ops_actions_and_cleanup_never_collide(monkeypatch):
    c = client(monkeypatch)
    act(c, "stop", the_idle_server(c))
    c.post(f"/api/cleanup/{PID}/backup", json=guard(), headers=ORIGIN)
    c.post(f"/api/cleanup/{PID}/approval", json={"action": "approve", "checked": True, **guard()}, headers=ORIGIN)
    asked = [e["request_id"] for e in session().pipeline.audit.entries if e["event"] == "owner_asked" and e["request_id"]]
    assert len(asked) == len(set(asked)) >= 2


# ---------------------------------------------------------------- 구조: 웹 계층은 클라우드의 중지·시작을 직접 부르지 않는다
@pytest.mark.parametrize("module", ["api.py", "web_backend.py"])
def test_the_web_layer_never_calls_stop_or_start_on_a_cloud_directly(module):
    """중지·시작은 파이프라인과 실행기 뒤에서만 — 재확인과 감사 기록을 건너뛰는 지름길이 생기지 않게 소스에서 막는다
    (스레드의 인자 없는 `.start()`는 클라우드 호출이 아니다)."""
    tree = ast.parse((SRC / module).read_text(encoding="utf-8"))
    direct = [n.lineno for n in ast.walk(tree) if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
              and n.func.attr in ("stop", "start") and (n.args or n.keywords)]
    assert direct == []
