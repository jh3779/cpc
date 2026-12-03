"""운영 화면 조치(D-089) — 정리 검토로 이동(B). 실제 AWS를 부르지 않는다(engine = `FakeCloud`).

불변 조건
- 조회(`GET /api/ops/{plan}/actions`)는 읽기만 한다. 대상 목록은 서버가 정한다(정리 화면과 같은 계획 세션의 제안).
- 모의(mock) 모드는 조치 대상을 지어내지 않는다."""
from __future__ import annotations

from datetime import timedelta

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fastapi.testclient import TestClient  # noqa: E402

from server_guard import api, web_backend as wb  # noqa: E402
from server_guard.ops_status import FLAG_KO as OPS_FLAG_KO  # noqa: E402

PID = "plan-ops-actions"


def client(monkeypatch, mode="engine"):
    monkeypatch.setattr(api, "BACKEND", wb.make_backend({wb.ENV_WEB_BACKEND: mode} if mode != "mock" else {}))
    return TestClient(api.app, base_url="http://127.0.0.1:8000")


def actions(c, pid=PID) -> dict:
    r = c.get(f"/api/ops/{pid}/actions")
    assert r.status_code == 200, r.text
    return r.json()


def session(pid=PID):
    return api.BACKEND.cleanup.session(pid)


def fake_of(pid=PID):
    return session(pid).cloud._inner                                      # engine_world: PolicyEnforcedCloud(FakeCloud)


def ids(rows) -> set[str]:
    return {r["id"] for r in rows}


# ---------------------------------------------------------------- B. 정리 검토로 이동
def test_the_actions_come_from_the_cleanup_proposals_of_the_same_plan(monkeypatch):
    c = client(monkeypatch)
    body = actions(c)
    s = session()
    assert body["mode"] == "engine"
    assert ids(body["cleanup_candidates"]) == {it.resource_id for it in s.items if it.label == "cleanup"}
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
