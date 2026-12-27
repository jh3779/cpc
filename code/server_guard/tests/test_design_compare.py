"""설계 비용 비교 API. 기대 금액은 시드니 단가로 따로 계산한 값이다(30일 = 720시간).
서버 0.0132×720 = 9.504, 디스크 8GB 0.096×8×720/730 = 0.7575, 20GB 1.8937, 공인 IPv4 0.005×720 = 3.6."""
from __future__ import annotations

import json
from dataclasses import replace
from decimal import Decimal
from types import SimpleNamespace

import pytest

pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402

from server_guard import api, design_compare, pricing  # noqa: E402

PROFILE = {"project": "shop", "kind": "web_app", "needs": {}}


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(api, "BACKEND", SimpleNamespace(mode="mock"))       # 계획을 기억하려 들면 속성이 없어 실패한다
    return TestClient(api.app, base_url="http://127.0.0.1", headers={"Origin": "http://localhost:5173"})


def design(access="ssm", *, extra=(), top=None, **params):
    return json.dumps({"project": "shop", "access": access, "resources": [{"kind": "instance", "params": params}, *extra], **(top or {})})


PLAIN, WITH_IP, BIG = design("none"), design(), design(data_volume_gb=20)


def post(client, texts, **body):
    return client.post("/api/design/compare", json={"profile": PROFILE, "design_texts": texts, **body})


def ok(res):
    assert res.status_code == 200, res.text
    assert res.json()["ok"] is True, res.text
    return res.json()


def usd(text):
    assert "E" not in text
    return str(Decimal(text).quantize(Decimal("0.0001")))


def test_compares_against_the_first_design(client):
    body = ok(post(client, [PLAIN, WITH_IP, BIG]))
    assert body["days"] == 30 and body["budget_note"] is None
    assert [usd(o["estimate"]["subtotal_usd"]) for o in body["options"]] == ["11.0190", "14.6190", "15.7552"]
    assert [usd(o["difference_usd"]) for o in body["options"]] == ["0.0000", "3.6000", "4.7362"]
    assert all(o["difference_confirmed"] and o["budget"] is None for o in body["options"])
    assert usd(ok(post(client, [WITH_IP, PLAIN]))["options"][1]["difference_usd"]) == "-3.6000"


@pytest.mark.parametrize("existing,expected", [
    ("86", [("within", "97.0190", "2.9810", None), ("exceeded", "100.6190", None, "0.6190")]),
    ("90", [("exceeded", "101.0190", None, "1.0190"), ("exceeded", "104.6190", None, "4.6190")]),
])
def test_judges_the_typed_budget_and_says_it_is_not_verified(client, existing, expected):
    body = ok(post(client, [PLAIN, WITH_IP], budget={"limit_usd": "100", "existing_usd": existing}))
    shown = [tuple(b[k] if k == "status" or b[k] is None else usd(b[k]) for k in ("status", "total_usd", "remaining_usd", "over_by_usd"))
             for b in (o["budget"] for o in body["options"])]
    assert shown == expected
    assert body["budget_note"] == design_compare.BUDGET_NOTE


def test_budget_without_the_existing_amount_is_unconfirmed(client):
    body = ok(post(client, [PLAIN, WITH_IP], budget={"limit_usd": "100"}))
    assert [o["budget"]["status"] for o in body["options"]] == ["unconfirmed"] * 2
    assert body["options"][0]["budget"]["total_usd"] is None


def test_days_come_from_the_designs_or_the_request(client):
    five, ten = design(top={"ttl_days": 5}), design(top={"ttl_days": 10})
    assert ok(post(client, [five, five]))["days"] == 5
    mixed = post(client, [five, ten]).json()
    assert (mixed["ok"], mixed["code"], mixed["options"]) == (False, "days_differ", [])
    assert post(client, [WITH_IP, ten]).json()["code"] == "days_differ"     # 안 적은 설계서는 30일이다
    body = ok(post(client, [five, ten], days=30))
    assert body["days"] == 30 and [o["design_days"] for o in body["options"]] == [5, 10]
    assert [usd(o["estimate"]["subtotal_usd"]) for o in body["options"]] == ["14.6190"] * 2


def test_uncosted_items_leave_the_difference_unconfirmed(client):
    logs = design(extra=[{"kind": "log_group"}])
    body = ok(post(client, [WITH_IP, logs], budget={"limit_usd": "100", "existing_usd": "0"}))
    assert [o["difference_confirmed"] for o in body["options"]] == [True, False]
    assert body["options"][1]["estimate"]["uncosted"] and body["options"][1]["difference_usd"] is not None
    assert [o["budget"]["status"] for o in body["options"]] == ["within", "unconfirmed"]


def test_no_known_amount_means_no_difference(client):
    only_logs = json.dumps({"project": "shop", "resources": [{"kind": "log_group"}]})
    for texts in ([WITH_IP, only_logs], [only_logs, WITH_IP]):
        assert ok(post(client, texts))["options"][1]["difference_usd"] is None


def test_an_unreadable_price_table_is_not_shown_as_zero_difference(client, monkeypatch):
    def broken(*args, **kwargs):
        raise pricing.PriceTableError("x")
    monkeypatch.setattr(pricing, "load_prices", broken)
    body = ok(post(client, [PLAIN, WITH_IP], budget={"limit_usd": "100", "existing_usd": "0"}))
    assert [o["difference_usd"] for o in body["options"]] == [None, None]
    assert [o["budget"]["status"] for o in body["options"]] == ["unconfirmed"] * 2


def test_a_price_change_during_the_request_does_not_become_a_difference(client, monkeypatch):
    real, reads = pricing.load_prices, []

    def dearer_each_time():
        reads.append(1)
        return {k: replace(p, unit_price=p.unit_price * len(reads)) for k, p in real().items()}
    monkeypatch.setattr(pricing, "load_prices", dearer_each_time)
    body = ok(post(client, [PLAIN, PLAIN, PLAIN]))
    assert [usd(o["difference_usd"]) for o in body["options"]] == ["0.0000"] * 3 and len(reads) == 1


def test_a_price_table_that_recovers_during_the_request_is_unreadable_for_every_design(client, monkeypatch):
    real, reads = pricing.load_prices, []

    def fails_once():
        reads.append(1)
        if len(reads) == 1:
            raise pricing.PriceTableError("x")
        return real()
    monkeypatch.setattr(pricing, "load_prices", fails_once)
    shown = [o["estimate"] for o in ok(post(client, [PLAIN, WITH_IP]))["options"]]
    assert all(not e["items"] and {u["reason"] for u in e["uncosted"]} == {"price_table_unreadable"} for e in shown)


@pytest.mark.parametrize("existing,status,over", [("0", "unconfirmed", None), ("90", "unconfirmed", None), ("120", "exceeded", "20.0000")])
def test_an_unknown_cost_is_not_added_up_as_zero(client, existing, status, over):
    only_logs = json.dumps({"project": "shop", "resources": [{"kind": "log_group"}]})
    known, unknown = (o["budget"] for o in ok(post(client, [PLAIN, only_logs], budget={"limit_usd": "100", "existing_usd": existing}))["options"])
    assert known["total_usd"] is not None and unknown["total_usd"] is None and unknown["remaining_usd"] is None
    assert unknown["status"] == status and (unknown["over_by_usd"] and usd(unknown["over_by_usd"])) == over
    assert unknown["over_by_is_minimum"] is (over is not None)


@pytest.mark.parametrize("readable", [True, False])
def test_a_design_with_nothing_to_charge_adds_zero(client, monkeypatch, readable):
    def broken():
        raise pricing.PriceTableError("x")
    if not readable:
        monkeypatch.setattr(pricing, "load_prices", broken)
    only_role = json.dumps({"project": "shop", "resources": [{"kind": "role"}]})
    first, second = ok(post(client, [only_role, only_role], budget={"limit_usd": "100", "existing_usd": "90"}))["options"]
    assert (second["budget"]["status"], usd(second["budget"]["total_usd"]), usd(second["budget"]["remaining_usd"])) == ("within", "90.0000", "10.0000")
    assert second["estimate"]["items"] == second["estimate"]["uncosted"] == [] and usd(second["difference_usd"]) == "0.0000"
    assert second["difference_confirmed"] is True and first["budget"] == second["budget"]


ONLY_LOGS, ONLY_ROLE = (json.dumps({"project": "shop", "resources": [{"kind": k}]}) for k in ("log_group", "role"))
SOME_UNKNOWN = design(extra=[{"kind": "log_group"}])


@pytest.mark.parametrize("text,verified,existing,status,total,remaining,over", [      # API 명세 「설계 비용 비교」의 예산 표. 한도 100, 설계 14.6190
    (WITH_IP, True, "0", "within", "14.6190", "85.3810", None), (WITH_IP, True, "85.381041", "reached", "100.0000", "0.0000", None),
    (WITH_IP, True, "90", "exceeded", "104.6190", None, "4.6190"),
    (ONLY_ROLE, True, "90", "within", "90.0000", "10.0000", None), (ONLY_ROLE, True, "100", "reached", "100.0000", "0.0000", None),
    (ONLY_ROLE, True, "120", "exceeded", "120.0000", None, "20.0000"),
    (SOME_UNKNOWN, True, "0", "unconfirmed", "14.6190", None, None), (SOME_UNKNOWN, True, "90", "exceeded", "104.6190", None, "4.6190"),
    (WITH_IP, False, "90", "unconfirmed", "104.6190", None, None), (WITH_IP, False, "120", "exceeded", "134.6190", None, "20.0000"),
    (ONLY_LOGS, True, "90", "unconfirmed", None, None, None), (ONLY_LOGS, True, "120", "exceeded", None, None, "20.0000"),
    *((text, verified, None, "unconfirmed", None, None, None)
      for text, verified in ((WITH_IP, True), (ONLY_ROLE, True), (SOME_UNKNOWN, True), (WITH_IP, False), (ONLY_LOGS, True))),
])
def test_budget_table_in_the_api_spec(client, monkeypatch, text, verified, existing, status, total, remaining, over):
    prices = {k: replace(p, verified=verified) for k, p in pricing.load_prices().items()}
    monkeypatch.setattr(pricing, "load_prices", lambda: prices)
    option = ok(post(client, [text, text], budget={"limit_usd": "100", "existing_usd": existing}))["options"][1]
    shown = option["budget"]
    assert (shown["status"], *(shown[k] and usd(shown[k]) for k in ("total_usd", "remaining_usd", "over_by_usd"))) == (status, total, remaining, over)
    assert shown["over_by_is_minimum"] is (status == "exceeded" and not option["estimate"]["complete"])


def test_a_partly_known_cost_is_added_to_the_total(client):
    logs = design(extra=[{"kind": "log_group"}])
    budget = ok(post(client, [WITH_IP, logs], budget={"limit_usd": "100", "existing_usd": "10"}))["options"][1]["budget"]
    assert (budget["status"], usd(budget["total_usd"])) == ("unconfirmed", "24.6190")


def test_a_rejected_design_is_named_by_its_position(client):
    body = post(client, [WITH_IP, design(data_volume_gb=31)]).json()
    assert (body["ok"], body["code"], body["design_index"], body["options"]) == (False, "disk_too_large", 1, [])
    res = post(client, [WITH_IP, "not json"])
    assert res.status_code == 400 and res.json()["detail"].startswith("2번째")
    assert post(client, [WITH_IP, "[" * 60_000]).status_code == 400


def test_real_deploy_mode_rejects_kinds_it_cannot_create(client, monkeypatch):
    texts = [WITH_IP, design(extra=[{"kind": "log_group"}])]
    assert ok(post(client, texts))
    monkeypatch.setattr(api, "BACKEND", SimpleNamespace(mode="aws-start"))
    body = post(client, texts).json()
    assert (body["code"], body["design_index"]) == ("kind_not_deployable", 1)
    assert ok(post(client, [PLAIN, WITH_IP]))


@pytest.mark.parametrize("body", [
    {"design_texts": [WITH_IP]}, {"design_texts": [WITH_IP] * 5}, {"design_texts": [WITH_IP, "x" * 65_537]},
    {"days": 0}, {"days": 181}, {"days": True}, {"days": "30"}, {"region": "ap-northeast-2"},
    {"budget": {"limit_usd": 100}}, {"budget": {"limit_usd": "100", "approved": True}}, {"budget": {}},
])
def test_requests_outside_the_contract_are_422(client, body):
    assert client.post("/api/design/compare", json={"profile": PROFILE, "design_texts": [PLAIN, WITH_IP], **body}).status_code == 422


@pytest.mark.parametrize("budget", [
    {"limit_usd": "0"}, {"limit_usd": "0.009"}, {"limit_usd": "-1"}, {"limit_usd": "NaN"}, {"limit_usd": "1e3"},
    {"limit_usd": "100", "existing_usd": "-1"}, {"limit_usd": "100", "existing_usd": ""},
])
def test_bad_amounts_are_400(client, budget):
    assert post(client, [PLAIN, WITH_IP], budget=budget).status_code == 400
    assert ok(post(client, [PLAIN, WITH_IP], budget={"limit_usd": "0.01", "existing_usd": "0"}))


def test_comparing_records_nothing(client, monkeypatch):
    def fail(*args, **kwargs):
        raise AssertionError("비교는 기록을 남기지 않는다")
    monkeypatch.setattr(api, "HISTORY", SimpleNamespace(record=fail))
    assert ok(post(client, [PLAIN, WITH_IP]))
