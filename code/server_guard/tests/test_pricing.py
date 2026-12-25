"""예상 비용 계산. 기대값은 구현과 따로 단가표에서 손으로 계산해 둔 값이다."""

from datetime import datetime, timezone
from decimal import Decimal

import pytest

from server_guard.designer import design_to_plan
from server_guard.model import ResourceSpec
from server_guard.pricing import PriceTableError, display, estimate, load_prices, server_cost

SEOUL_AWS, SYDNEY_AWS = "ap-northeast-2", "ap-southeast-2"
SEOUL_GCP, SYDNEY_GCP = "asia-northeast3", "australia-southeast1"


def server(itype, data=10, public_ip=False):
    return ResourceSpec("instance", params={"instance_type": itype, "data_volume_gb": data, "public_ip": public_ip})


@pytest.mark.parametrize("region,itype,one_day,five_days", [
    (SEOUL_AWS, "t3.micro", "0.3660", "1.8299"),
    (SEOUL_GCP, "e2-micro", "0.2921", "1.4604"),
    (SEOUL_GCP, "e2-small", "0.5500", "2.7499"),
    (SYDNEY_AWS, "t3.micro", "0.3736", "1.8681"),
    (SYDNEY_GCP, "e2-micro", "0.3208", "1.6038"),
    (SYDNEY_GCP, "e2-small", "0.6060", "3.0300"),
])
def test_server_with_boot_and_data_disk_matches_hand_calculation(region, itype, one_day, five_days):
    for days, expected in ((1, one_day), (5, five_days)):
        result = estimate([server(itype)], region=region, days=days)
        assert not result.uncosted and result.complete == (region in (SEOUL_AWS, SYDNEY_AWS))
        assert display(result.subtotal) == expected


def test_a_designed_plan_includes_boot_disk_and_public_ip():
    designed = design_to_plan(
        {"project": "shop", "kind": "web_app", "needs": {}},
        {"project": "shop", "access": "ssm", "resources": [{"kind": "instance"}]},
        now=datetime(2026, 12, 25, tzinfo=timezone.utc), owner="o", purpose="p")
    assert designed.ok, designed.code
    result = estimate(designed.plan.specs, region=SYDNEY_AWS, days=30)
    assert result.complete
    assert {i.label: display(i.amount) for i in result.items} == {
        "서버 t3.micro": "9.5040", "부트 디스크 8GB": "0.7575", "데이터 디스크 8GB": "0.7575", "공인 IPv4": "3.6000"}
    assert display(result.subtotal) == "14.6190"


@pytest.mark.parametrize("seconds,billed", [(0, 0), (1, 60), (59, 60), (60, 60), (61, 61)])
def test_server_time_has_a_sixty_second_minimum(seconds, billed):
    assert server_cost(Decimal("3600"), seconds) == Decimal(billed)


@pytest.mark.parametrize("spec,reason", [
    (ResourceSpec("db_instance", params={"instance_class": "db.t3.micro"}), "kind_not_supported"),
    (ResourceSpec("function"), "kind_not_supported"),
    (server("m5.large"), "no_price"),
    (ResourceSpec("volume", params={"size_gb": True}), "bad_size"),
])
def test_what_cannot_be_priced_is_reported_not_guessed(spec, reason):
    result = estimate([spec, ResourceSpec("volume", params={"size_gb": 10})], region=SEOUL_AWS, days=1)
    assert not result.complete
    assert reason in {u.reason for u in result.uncosted}
    assert result.subtotal > 0


def test_unknown_region_prices_nothing():
    result = estimate([server("t3.micro")], region="us-east-1", days=1)
    assert not result.complete and not result.items


def test_missing_price_row_is_reported():
    prices = load_prices()
    del prices[(SEOUL_AWS, "public_ipv4")]
    result = estimate([server("t3.micro", public_ip=True)], region=SEOUL_AWS, days=1, prices=prices)
    assert not result.complete and [u.reason for u in result.uncosted] == ["no_price"]


HEADER = "cloud,region,item,sku,unit_price,unit,currency,effective_date,collected_date,source\n"
ROW = "aws,r,disk,S,1,GB-Mo,USD,2026-12-01,2026-12-24,https://example.com/p\n"


def test_a_well_formed_row_loads(tmp_path):
    path = tmp_path / "p.csv"
    path.write_text(HEADER + ROW, encoding="utf-8")
    assert load_prices(path)[("r", "disk")].verified


@pytest.mark.parametrize("body", [
    "",
    ROW.replace(",1,", ",abc,"),
    ROW.replace(",1,", ",-1,"),
    ROW.replace("USD", "KRW"),
    ROW + ROW,
    ROW.replace("aws,", "gcq,"),
    ROW.replace("GB-Mo", "Hrs"),
    ROW.replace(",disk,", ",dsk,"),
    ROW.replace(",S,", ",,"),
    ROW.replace("2026-12-24", "어제"),
    ROW + "gcp,r,e2_vcpu,S,1,h,USD,2026-12-01,2026-12-24,https://example.com/p\n",
])
def test_broken_price_table_is_an_error(tmp_path, body):
    path = tmp_path / "p.csv"
    path.write_text(HEADER + body, encoding="utf-8")
    with pytest.raises(PriceTableError):
        load_prices(path)


@pytest.mark.parametrize("source", ["확인 필요", "AWS Price List (pricing.us-east-1.amazonaws.com)"])
def test_a_row_without_a_source_address_is_not_verified(tmp_path, source):
    path = tmp_path / "p.csv"
    path.write_text(HEADER + ROW.replace("https://example.com/p", source), encoding="utf-8")
    assert not load_prices(path)[("r", "disk")].verified


def test_an_unregistered_cloud_without_a_unit_is_rejected(tmp_path):
    path = tmp_path / "p.csv"
    path.write_text("cloud,region,item,sku,unit_price,currency,effective_date,collected_date,source,unit\n"
                    "gcq,r,disk,S,1,USD,2026-12-01,2026-12-24,https://example.com/p\n", encoding="utf-8")
    with pytest.raises(PriceTableError):
        load_prices(path)


@pytest.mark.parametrize("region,itype", [(SEOUL_GCP, "e2-micro"), (SYDNEY_GCP, "e2-small")])
def test_an_unchecked_price_is_used_but_not_called_complete(region, itype):
    result = estimate([server(itype, public_ip=True)], region=region, days=1)
    assert not result.complete and not result.uncosted and result.subtotal > 0
    assert result.unverified == ("disk", "e2_memory", "e2_vcpu", "public_ipv4")


@pytest.mark.parametrize("days", [0, -1, True, 1.5])
def test_days_must_be_a_positive_integer(days):
    with pytest.raises(ValueError):
        estimate([], region=SEOUL_AWS, days=days)
