"""로그인 화면에서 선택 계획 ID를 명시적으로 보내야 하는 API 계약."""
import pytest
pytest.importorskip("fastapi")
from server_guard import api
from test_web_auth import A, B, browser, design, login, site  # noqa: F401


@pytest.mark.parametrize("params,code", [({}, 404), ({"plan_id": "ops-view"}, 404), ({"plan_id": ""}, 400),
                                          ({"plan_id": "absent"}, 404)])
def test_invalid_selection_does_not_construct_a_world(site, monkeypatch, params, code):
    gh, _ = site
    client = browser()
    login(client, gh, A)
    monkeypatch.setattr(api.BACKEND, "ops_report", lambda *_: pytest.fail("unexpected backend query"))
    assert client.get("/api/ops/status", params=params).status_code == code


def test_each_fetch_uses_the_selected_plan_and_checks_ownership_again(site, monkeypatch):
    gh, _ = site
    client, other = browser(), browser()
    login(client, gh, A)
    login(other, gh, B)
    first, second, foreign = design(client)["plan_id"], design(client)["plan_id"], design(other)["plan_id"]
    queried = []
    report = api.BACKEND.ops_report

    def observe(plan):
        queried.append(plan)
        return report(plan)

    monkeypatch.setattr(api.BACKEND, "ops_report", observe)
    for plan in (first, second, foreign, first):
        response = client.get("/api/ops/status", params={"plan_id": plan})
        assert response.status_code == (404 if plan == foreign else 200)
        assert foreign not in response.text
    assert queried == [first, second, first]
    monkeypatch.setattr(api.AUTH, "owns", lambda *_: False)
    assert client.get("/api/ops/status", params={"plan_id": first}).status_code == 404
    assert client.get(f"/api/ops/{first}/actions").status_code == 404
    assert queried == [first, second, first]
