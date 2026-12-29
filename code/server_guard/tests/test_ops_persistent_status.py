"""배포 이후 지속 조회 — 배포한 지 며칠 뒤, 서버를 다시 띄운 뒤에도 계획 ID로 상태와 만료일을 읽는다(읽기 전용, 가짜 클라우드).
기관 계정의 읽기 어댑터는 `WebBackend.org_reader`로 주입한다 — 실제 AWS와 실제 연결은 여기서 부르지 않는다."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fastapi.testclient import TestClient  # noqa: E402

from server_guard import api, web_backend as wb  # noqa: E402
from server_guard.port import CloudError  # noqa: E402

PLAN = "plan-org"


@pytest.fixture
def expires(world):
    day = datetime.now(timezone.utc).date() + timedelta(days=30)
    world.fake.add_instance(tags={"env": "test", "provision-id": PLAN, "expires": day.isoformat()})
    world.fake.add_instance(tags={"env": "test", "provision-id": "plan-other", "expires": day.isoformat()})
    return day


def client(monkeypatch, org_reader):
    """새 백엔드 = 서버를 다시 띄운 상태(배포 때의 세션이나 메모리 기록이 없다)."""
    monkeypatch.setattr(api, "BACKEND", wb.WebBackend("mock", org_reader=org_reader))
    return TestClient(api.app, base_url="http://127.0.0.1:8000")


def status(c):
    return c.get("/api/ops/status", params={"plan_id": PLAN})


def servers(response):
    assert response.status_code == 200, response.text
    return [i for i in response.json()["items"] if i["kind"] == "instance"]


def test_a_new_backend_reads_the_plan_again_days_later(monkeypatch, world, expires):
    calls = []

    def reader(plan_id):
        calls.append(plan_id)
        return world.cloud

    first = servers(status(client(monkeypatch, reader)))

    class Later(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime.now(tz) + timedelta(days=3)

    monkeypatch.setattr(wb, "datetime", Later)
    later = servers(status(client(monkeypatch, reader)))

    assert len(first) == len(later) == 1                                   # 다른 계획의 서버는 보이지 않는다
    assert first[0]["expires"] == later[0]["expires"] == expires.isoformat()
    assert first[0]["days_left"] - later[0]["days_left"] == 3
    assert calls == [PLAN, PLAN]                                           # 조회마다 읽기 어댑터를 새로 받는다


def test_a_failed_read_reports_only_the_failure_and_shows_no_earlier_result(monkeypatch, world, expires):
    connected = [True]

    def reader(plan_id):
        if not connected[0]:
            raise PermissionError("arn:aws:iam::123456789012:role/x")
        return world.cloud

    c = client(monkeypatch, reader)
    assert servers(status(c))
    connected[0] = False
    r = status(c)
    assert r.status_code == 502 and "PermissionError" in r.json()["detail"]
    assert set(r.json()) == {"detail"} and "123456789012" not in r.text


class Denied:
    """`readable`만 읽히는 클라우드. 로그 그룹은 태그를 읽지 않는 어댑터(실제 AWS)와 같게 둔다."""
    TAGS_NOT_READ = frozenset({"log_group"})

    def __init__(self, cloud, readable=()):
        self.cloud, self.readable = cloud, readable

    def list_inventory(self, kinds):
        if not set(kinds) <= set(self.readable):
            raise CloudError("arn:aws:iam::123456789012:role/x")
        return self.cloud.list_inventory(kinds)

    def __getattr__(self, name):
        return getattr(self.cloud, name)


def test_a_read_in_which_every_kind_failed_is_a_failure(monkeypatch, world, expires):
    r = status(client(monkeypatch, lambda _p: Denied(world.cloud)))
    assert r.status_code == 502 and set(r.json()) == {"detail"} and "123456789012" not in r.text


def test_a_read_in_which_some_kinds_failed_shows_the_rest_and_names_them(monkeypatch, world, expires):
    r = status(client(monkeypatch, lambda _p: Denied(world.cloud, ("instance",))))
    assert len(servers(r)) == 1
    assert all(any(line.startswith(api.OPS_KIND_KO[kind]) for line in r.json()["unchecked"]) for kind in ("volume", "role", "db_instance", "log_group"))


def test_a_plan_without_an_org_connection_keeps_the_previous_behaviour(monkeypatch):
    r = status(client(monkeypatch, lambda _plan_id: None))
    assert r.status_code == 409 and "engine" in r.json()["detail"]


def test_someone_elses_plan_is_refused_before_any_cloud_read(monkeypatch):
    from fastapi import HTTPException

    def refuse(_request, _plan_id):
        raise HTTPException(404, "이 계정의 계획이 아니에요.")

    calls = []
    c = client(monkeypatch, calls.append)
    monkeypatch.setattr(api, "_own", refuse)
    assert status(c).status_code == 404 and calls == []
