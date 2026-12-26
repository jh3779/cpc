"""승인 요청문과 설계 준비 응답에 싣는 예상 비용. 금액 자체의 기대값은 test_pricing.py가 단가표에서 손으로 계산해 두었다.
여기서는 그 금액이 요청문에 어떻게 쓰이고(둘째 자리 USD·한계 문구), 승인 지문에 영향을 주지 않는지를 확인한다."""
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest

from server_guard import pricing
from server_guard.audit import AuditLog
from server_guard.deployer import prepare_deployment
from server_guard.model import ResourceSpec
from server_guard.pricing import estimate, request_text, usd2
from server_guard.provision import format_provision_request
from server_guard.provision_plan import DEFAULT_TTL_DAYS

SEOUL_AWS, SYDNEY_AWS = "ap-northeast-2", "ap-southeast-2"
NOW = datetime(2026, 12, 26, 9, 0, tzinfo=timezone.utc)
PROFILE = {"project": "todo-app", "kind": "web_app", "needs": {"db": "none", "storage": "none"}}


def server(public_ip=True):
    return ResourceSpec("instance", params={"instance_type": "t3.micro", "data_volume_gb": 8, "public_ip": public_ip})


def design(**extra):
    return {"project": "todo-app", "access": "ssm", "resources": [{"kind": "instance", "params": {"instance_type": "t3.micro", "data_volume_gb": 8, "public_ip": True}}], **extra}


def prepare(design_dict, **kw):
    res = prepare_deployment(PROFILE, design_dict, now=NOW, owner="o", purpose="p", audit=AuditLog(lambda: NOW), run_id="aaaa1111", **kw)
    assert res.ok, res.code
    return res.deployment


# ---- 금액 표시: 둘째 자리 USD ----
@pytest.mark.parametrize("amount,shown", [("14.619", "14.62"), ("0.005", "0.01"), ("0.0049", "0.00"), ("9.5040", "9.50"), ("100", "100.00")])
def test_usd2_rounds_half_up_to_two_places(amount, shown):
    assert usd2(Decimal(amount)) == shown


def test_the_request_text_shows_the_verified_sydney_example_with_its_limits():
    result = estimate([server()], region=SYDNEY_AWS, days=30)
    assert result.complete and pricing.display(result.subtotal) == "14.6190"        # 구현 제안의 계산 예시(손 계산)와 같다
    text = request_text(result)
    assert text.startswith("예상 비용: 14.62 USD(30일 계속 운영, 단가 수집 ")
    assert "세금·데이터 전송비 제외" in text
    assert "확인 전" not in text and "계산 못 함" not in text


def test_the_request_text_says_when_a_price_is_unverified_or_an_item_cannot_be_priced():
    unverified = request_text(estimate([server()], region=SEOUL_AWS, days=1))             # 서울 AWS 부트 디스크 크기는 확인 전
    assert "확인 전 단가 포함" in unverified and "USD(" in unverified
    partial = request_text(estimate([server(), ResourceSpec("db_instance", params={"engine": "postgres"})], region=SYDNEY_AWS, days=3))
    assert "일부 항목은 계산 못 함" in partial and "3일 계속 운영" in partial


def test_the_request_text_writes_no_amount_when_nothing_could_be_priced():
    text = request_text(estimate([server()], region="us-east-1", days=2))
    assert text.startswith("예상 비용: 계산 못 함(") and "USD" not in text


# ---- 요청문 함수는 문구를 받기만 한다 ----
def test_the_request_function_prints_the_given_cost_text_and_keeps_the_old_wording_without_it():
    dep = prepare(design())
    plain = format_provision_request(dep.plan, NOW, NOW + timedelta(hours=1))
    with_cost = format_provision_request(dep.plan, NOW, NOW + timedelta(hours=1), None, "예상 비용: 1.00 USD(시험)")
    assert "예상 비용: 확인 전(⬜)" in plain
    assert "예상 비용: 1.00 USD(시험)" in with_cost and "확인 전(⬜)" not in with_cost
    assert "켜 두는 동안 비용이 발생할 수 있습니다" in with_cost


# ---- 설계 준비: 설계서의 ttl_days로 계산하고 지문에는 영향이 없다 ----
def test_the_deployment_estimates_with_the_design_ttl_days_and_puts_it_in_the_request_text():
    dep = prepare(design(ttl_days=7), region=SYDNEY_AWS)
    assert dep.estimate is not None and dep.estimate.days == 7 and dep.estimate.region == SYDNEY_AWS
    assert "7일 계속 운영" in dep.request_text and "예상 비용: 확인 전(⬜)" not in dep.request_text
    assert dep.request_text.count("USD(") == 1


def test_the_default_ttl_days_is_used_when_the_design_has_none():
    dep = prepare(design(), region=SYDNEY_AWS)
    assert dep.estimate.days == DEFAULT_TTL_DAYS and f"{DEFAULT_TTL_DAYS}일 계속 운영" in dep.request_text


def test_without_a_region_nothing_is_estimated_and_the_request_keeps_the_old_wording():
    dep = prepare(design(ttl_days=7))
    assert dep.estimate is None and "예상 비용: 확인 전(⬜)" in dep.request_text


def test_the_estimate_does_not_change_the_approval_digest_or_the_plan():
    with_cost = prepare(design(ttl_days=7), region=SYDNEY_AWS)
    without = prepare(design(ttl_days=7))
    assert with_cost.digest == without.digest and with_cost.plan == without.plan
    assert with_cost.request_text != without.request_text                           # 달라지는 것은 요청문뿐이다


def test_a_price_table_that_cannot_be_read_does_not_block_the_request(monkeypatch):
    monkeypatch.setattr(pricing, "load_prices", lambda *a, **k: (_ for _ in ()).throw(pricing.PriceTableError("깨짐")))
    dep = prepare(design(ttl_days=7), region=SYDNEY_AWS)
    assert dep.estimate is not None and not dep.estimate.items and dep.estimate.uncosted
    assert "예상 비용: 계산 못 함(" in dep.request_text


@pytest.mark.parametrize("ttl", [0, -1, "7", None, 1.5, True])
def test_a_day_count_that_cannot_be_priced_leaves_the_request_with_the_old_wording(ttl):
    """설계서 검증이 먼저 걸러 주지만, 여기까지 새어 와도 승인 요청을 막지 않는다."""
    from server_guard.deployer import _estimate_for
    dep = prepare(design())
    assert _estimate_for(dep.plan, {"ttl_days": ttl}, SYDNEY_AWS) is None


def test_a_design_that_is_not_a_dict_uses_the_default_days():
    from server_guard.deployer import _estimate_for
    dep = prepare(design())
    assert _estimate_for(dep.plan, None, SYDNEY_AWS).days == DEFAULT_TTL_DAYS
