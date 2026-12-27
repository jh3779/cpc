"""웹 API 운영 현황(`GET /api/ops/status`) — 읽기 전용. 모의 모드는 값을 지어내지 않고, engine·aws는 `ops_status.collect_ops_status`의 결과만 옮긴다.
서버가 모르는 것(접속 확인·시험 기간·접속 주소)은 확인하지 않았다고 말하고, 조회하지 못한 종류는 「없음」이 아니라 「확인 못 함」이다."""
from __future__ import annotations

import re
from pathlib import Path

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fastapi.testclient import TestClient  # noqa: E402

from server_guard import api, web_backend as wb  # noqa: E402
from server_guard.port import AccessDenied  # noqa: E402
from conftest import keep_extras  # noqa: E402

ORIGIN = {"origin": "http://localhost:5173"}


def client(monkeypatch, mode="engine"):
    monkeypatch.setattr(api, "BACKEND", wb.make_backend({wb.ENV_WEB_BACKEND: mode} if mode != "mock" else {}))
    return TestClient(api.app, base_url="http://127.0.0.1:8000")


def test_the_mock_mode_has_no_operations_view_and_says_so(monkeypatch):
    r = client(monkeypatch, "mock").get("/api/ops/status")
    assert r.status_code == 409 and "engine" in r.json()["detail"]


def test_the_engine_mode_lists_only_test_tagged_resources_and_invents_nothing(monkeypatch):
    body = client(monkeypatch).get("/api/ops/status", params={"plan_id": "plan-demo"}).json()
    assert body["mode"] == "engine" and body["label"] == wb.MODE_LABELS["engine"] and body["scope"] == "env=test"
    assert {i["kind"] for i in body["items"]} >= {"instance", "volume"} and body["out_of_scope"] == 0        # 다른 계획의 자원은 집계도 하지 않는다
    assert body["server_state"] == "running" and any("방치" in f for i in body["items"] for f in i["flags"])
    assert body["reachable"] is False and body["reachable_checked"] is False
    assert body["ttl_days"] is None and body["elapsed_days"] is None and body["test_url"] is None            # 서버가 모르는 값은 비운다
    assert all(set(i) == {"id", "kind", "kind_label", "state", "age_days", "days_left", "expires", "flags", "allocated_storage_gb"} for i in body["items"])    # 소유자·용도 태그(사람 이름일 수 있다)는 싣지 않는다
    assert all(i["allocated_storage_gb"] is None for i in body["items"] if i["kind"] != "db_instance")


def test_the_engine_mode_includes_only_configured_db_storage_not_usage(monkeypatch):
    c = client(monkeypatch)
    real = api.BACKEND.cleanup._world_for

    def with_test_db(plan_id):
        cloud, clock = real(plan_id)
        cloud._inner.add_db_instance("test-db", allocated_storage_gb=24, tags={"env": "test", "provision-id": plan_id})
        return cloud, clock

    api.BACKEND.cleanup._world_for = with_test_db
    body = c.get("/api/ops/status", params={"plan_id": "plan-demo"}).json()
    item = next(i for i in body["items"] if i["kind"] == "db_instance")
    assert item["allocated_storage_gb"] == 24


def test_the_ops_response_serializes_db_allocated_storage(monkeypatch, world):
    from types import SimpleNamespace
    from starlette.requests import Request

    from server_guard import ops_status

    world.fake.add_db_instance("test-db", allocated_storage_gb=24, tags={"env": "test"})
    report = ops_status.collect_ops_status(world.cloud, world.clock.now())
    backend = SimpleNamespace(mode="engine", label="시험", ops_report=lambda _plan_id: report)
    monkeypatch.setattr(api, "BACKEND", backend)
    monkeypatch.setattr(api, "_own", lambda _request, _plan_id: None)
    request = Request({"type": "http", "method": "GET", "path": "/api/ops/status", "headers": [], "query_string": b""})

    body = api.ops_status(request, plan_id="test-plan").model_dump()
    item = next(i for i in body["items"] if i["kind"] == "db_instance")
    assert item["allocated_storage_gb"] == 24


def test_the_view_reflects_what_the_cleanup_flow_of_the_same_plan_did(monkeypatch):
    c = client(monkeypatch)
    pid = "plan-demo"
    c.get(f"/api/cleanup/{pid}")
    back = api.BACKEND
    guard = {"expected_mode": "engine", "server_instance": back.instance}
    keep_extras(c, pid, guard, ORIGIN)
    c.post(f"/api/cleanup/{pid}/backup", json=guard, headers=ORIGIN)
    c.post(f"/api/cleanup/{pid}/approval?context=initial", json={**guard, "action": "approve", "checked": True}, headers=ORIGIN)
    body = c.get("/api/ops/status", params={"plan_id": pid}).json()
    assert body["server_state"] == "stopped", body


def test_a_kind_that_cannot_be_read_is_reported_as_unchecked_not_as_empty(monkeypatch):
    c = client(monkeypatch)
    real = api.BACKEND.cleanup._world_for

    def broken(pid):
        cloud, clock = real(pid)
        inner = cloud.list_inventory

        def list_inventory(kinds=None):
            if kinds == ["instance"]:
                raise AccessDenied("ec2:DescribeInstances")
            return inner(kinds)
        cloud.list_inventory = list_inventory
        return cloud, clock
    api.BACKEND.cleanup._world_for = broken
    body = c.get("/api/ops/status").json()
    assert body["server_state"] == "unknown" and any("서버" in u for u in body["unchecked"])


def test_the_view_calls_only_reads(monkeypatch):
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
    assert c.get("/api/ops/status").status_code == 200 and "list_inventory" in called


def test_an_expired_session_is_reported_instead_of_showing_stale_or_empty_data(monkeypatch):
    c = client(monkeypatch)

    def expired():
        raise RuntimeError("session expired arn:aws:sts::123456789012:assumed-role/x")
    api.BACKEND.cleanup._before_call = expired
    r = c.get("/api/ops/status")
    assert r.status_code == 503 and "123456789012" not in r.text


def test_an_unexpected_failure_says_so_without_leaking_account_numbers(monkeypatch):
    c = client(monkeypatch)

    def boom(pid):
        raise ConnectionError("cannot reach arn:aws:ec2:ap-southeast-2:123456789012:instance/x")
    api.BACKEND.cleanup._world_for = boom
    r = c.get("/api/ops/status")
    assert r.status_code == 502 and "123456789012" not in r.text


@pytest.mark.parametrize("bad", ["a" * 200, "x y", "../etc", "p;q"])
def test_a_strange_plan_id_is_refused(monkeypatch, bad):
    assert client(monkeypatch).get("/api/ops/status", params={"plan_id": bad}).status_code == 400


# ---- #208 자동 리뷰: 계획 없이 화면을 옮겨도 정리 화면과 운영 화면은 같은 계획(같은 가상 환경)을 봐야 한다
FRONTEND = Path(__file__).resolve().parents[3] / "frontend" / "src"


def test_the_operations_and_cleanup_screens_fall_back_to_the_same_plan_id(monkeypatch):
    """설계를 거치지 않으면 `App.tsx`는 두 화면에 계획 ID를 주지 않는다. 각 화면의 기본값이 다르면 engine 모드에서 정리 화면이 중지한 서버가
    운영 화면에는 「실행 중」으로 보인다. 화면 시험 도구가 없어 소스의 기본값을 읽고, 그 ID로 서버 흐름을 끝까지 돌린다."""
    cleanup_src = (FRONTEND / "legacy" / "pages" / "Cleanup" / "CleanupPage.tsx").read_text(encoding="utf-8")
    ops_src = (FRONTEND / "legacy" / "pages" / "Ops" / "opsActions.ts").read_text(encoding="utf-8")
    cleanup_default = re.search(r"planId = (\w+),", cleanup_src).group(1)
    ops_default = re.search(r"getOpsStatus\(planId (?:\|\||\?\?) ([^)]+)\)", ops_src).group(1).strip()
    assert ops_default == cleanup_default == "MOCK_PLAN_ID"
    ops_actions_src = (FRONTEND / "api" / "ops.ts").read_text(encoding="utf-8")      # 운영 화면 조치(D-089)도 같은 계획을 본다
    assert set(re.findall(r"planId \?\? (\w+)", ops_actions_src)) == {cleanup_default}
    pid = re.search(r"export const MOCK_PLAN_ID = '([^']+)'", (FRONTEND / "legacy" / "pages" / "Deploy" / "deploy.mock.ts").read_text(encoding="utf-8")).group(1)
    c = client(monkeypatch)
    c.get(f"/api/cleanup/{pid}")
    guard = {"expected_mode": "engine", "server_instance": api.BACKEND.instance}
    keep_extras(c, pid, guard, ORIGIN)
    c.post(f"/api/cleanup/{pid}/backup", json=guard, headers=ORIGIN)
    c.post(f"/api/cleanup/{pid}/approval?context=initial", json={**guard, "action": "approve", "checked": True}, headers=ORIGIN)
    assert c.get("/api/ops/status", params={"plan_id": pid}).json()["server_state"] == "stopped"


# ---- 「먼저 볼 것(주의)」 — engine 모드는 사유·순서·개수를 싣고, mock 모드는 그대로 409다
ATTENTION_RANK = ["expired", "expiring_soon", "idle_candidate", "unchecked", "retention_unset"]


def test_the_engine_mode_returns_attention_reasons_most_urgent_first(monkeypatch):
    body = client(monkeypatch).get("/api/ops/status", params={"plan_id": "plan-demo"}).json()
    entries = body["attention"]
    assert entries and body["attention_counts"]["total"] == len(entries)
    assert all(set(e) == {"target", "kind", "kind_label", "whole_kind", "reasons"} for e in entries)
    assert all(set(r) == {"code", "label", "detail"} for e in entries for r in e["reasons"])
    ranks = [ATTENTION_RANK.index(e["reasons"][0]["code"]) for e in entries]
    assert ranks == sorted(ranks)
    reasons = {r["code"]: r for e in entries for r in e["reasons"]}
    assert reasons["idle_candidate"]["label"] == "방치 후보" and "시험용 값" in reasons["idle_candidate"]["detail"]
    assert reasons["retention_unset"]["label"].startswith("보존 기간 미설정")          # 시드의 로그 그룹은 보존 기간이 없다


def test_a_kind_that_cannot_be_read_appears_in_attention_as_unchecked(monkeypatch):
    c = client(monkeypatch)
    real = api.BACKEND.cleanup._world_for

    def broken(pid):
        cloud, clock = real(pid)
        inner = cloud.list_inventory

        def list_inventory(kinds=None):
            if kinds == ["volume"]:
                raise AccessDenied("ec2:DescribeVolumes")
            return inner(kinds)
        cloud.list_inventory = list_inventory
        return cloud, clock
    api.BACKEND.cleanup._world_for = broken
    entry = next(e for e in c.get("/api/ops/status").json()["attention"] if e["whole_kind"])
    assert entry["kind"] == "volume" and entry["reasons"][0]["code"] == "unchecked" and "조회 실패" in entry["reasons"][0]["detail"]


def test_the_mock_mode_still_refuses_without_attention(monkeypatch):
    r = client(monkeypatch, "mock").get("/api/ops/status")
    assert r.status_code == 409 and "attention" not in r.text


def test_the_attention_counts_carry_every_reason_the_screen_reads(monkeypatch):
    """화면의 「확인하지 못한 것」 카드는 `attention_counts.unchecked`를 읽는다(없으면 「확인 못 함」) — 키가 빠지면 화면이 이전 서버로 오인한다."""
    counts = client(monkeypatch).get("/api/ops/status").json()["attention_counts"]
    assert set(counts) == {"total", *ATTENTION_RANK} and all(isinstance(v, int) for v in counts.values())
