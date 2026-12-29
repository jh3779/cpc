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
    assert "세금·데이터 전송비 제외" in text and text.endswith("실제 청구와 다를 수 있음)")        # K-77: 금액에는 늘 한계가 붙는다
    assert "확인 전" not in text and "계산 못 함" not in text and "소계" not in text


def test_the_request_text_says_when_a_price_is_unverified_or_an_item_cannot_be_priced():
    unverified = request_text(estimate([server()], region=SEOUL_AWS, days=1))             # 서울 AWS 부트 디스크 크기는 확인 전
    assert "확인 전 단가 포함" in unverified and "USD(" in unverified
    partial = request_text(estimate([server(), ResourceSpec("db_instance", params={"engine": "postgres"})], region=SYDNEY_AWS, days=3))
    assert "계산 못 한 항목: DB" in partial and "3일 계속 운영" in partial


def test_the_request_text_writes_no_amount_when_nothing_could_be_priced():
    text = request_text(estimate([server()], region="us-east-1", days=2))
    assert text.startswith("예상 비용: 계산 못 함(") and "USD" not in text and "계산 못 한 항목: 서버" in text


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


# ---- 자동 리뷰(014d95a5)의 필수 보완 ----
def test_a_partial_total_is_labelled_as_a_subtotal_and_names_what_is_missing():
    """서버만 있는 설계와 DB가 더해진 설계가 같은 금액을 보이므로, 빠진 항목을 이름으로 적고 금액 앞에 「소계」를 붙인다."""
    server_only = request_text(estimate([server()], region=SYDNEY_AWS, days=7))
    with_db = request_text(estimate([server(), ResourceSpec("db_instance", params={"engine": "postgres"}), ResourceSpec("log_group", params={"retention_days": 14})],
                                    region=SYDNEY_AWS, days=7))
    assert "소계" not in server_only and "계산 못 한 항목" not in server_only
    assert "계산된 항목 소계 " in with_db and "계산 못 한 항목: DB·로그" in with_db and with_db.endswith("실제 청구와 다를 수 있음)")
    assert with_db.split(" USD")[0].split()[-1] == server_only.split(" USD")[0].split()[-1]          # 금액은 같다 — 그래서 이름과 「소계」가 필요하다


def test_a_server_whose_boot_disk_cannot_be_sized_names_the_boot_disk():
    text = request_text(estimate([ResourceSpec("instance", params={"image_id": "ami-1", "instance_type": "t3.micro"})], region=SYDNEY_AWS, days=2))
    assert "계산 못 한 항목: 서버의 부트 디스크" in text and "소계" in text


def test_a_plan_with_nothing_to_charge_is_not_reported_as_a_failed_calculation():
    """권한 역할만 있는 계획: API는 complete=True·소계 0이므로 요청문도 「계산 못 함」이 아니라 「과금 대상 항목 없음」이어야 한다."""
    result = estimate([ResourceSpec("role")], region=SYDNEY_AWS, days=7)
    assert result.complete and not result.items
    text = request_text(result)
    assert text.startswith("예상 비용: 과금 대상 항목 없음(") and "USD" not in text and "계산 못 함" not in text


def test_the_local_web_preview_shows_the_cost_in_the_approval_request():
    """기존 로컬 승인 요청 화면도 금액을 보인다(리뷰: API만 연결하면 이 화면은 「확인 전」으로 남는다)."""
    from server_guard import webapp as w
    from server_guard import webapp_render
    import json
    profile = {"project": "todo-app", "kind": "web_app", "needs": {"db": "none", "db_engine": "unknown", "storage": "none"}}
    app = w.WebApp(0)
    app.state.profile = profile
    app.prepare(json.dumps({**design(ttl_days=7), "project": "todo-app"}), "owner", "시험")
    assert app.state.prepared is not None and app.state.prepared.ok
    html = webapp_render.render_page(app.state, app.token)
    assert "예상 비용: " in html and "USD(7일 계속 운영" in html and "확인 전(⬜)" not in html
    assert app.state.prepared.deployment.estimate.region == w.ESTIMATE_REGION == SYDNEY_AWS      # 모의 실행용 서울이 아니라 승인 리전의 단가


def test_an_unreadable_price_table_gives_a_failed_estimate_not_a_null_and_not_a_price(monkeypatch):
    """API 명세: 단가표를 못 읽으면 `estimate`는 null이 아니라 items가 빈 객체다. 이때 소계 「0」은 금액이 아니다."""
    monkeypatch.setattr(pricing, "load_prices", lambda *a, **k: (_ for _ in ()).throw(pricing.PriceTableError("깨짐")))
    from server_guard.api import _estimate_out
    dep = prepare(design(ttl_days=7), region=SYDNEY_AWS)
    out = _estimate_out(dep.estimate)
    assert out is not None and out.items == [] and out.complete is False and out.subtotal_usd == "0"
    assert [u.reason for u in out.uncosted] == ["price_table_unreadable"]
    assert dep.request_text.count("예상 비용: 계산 못 함(") == 1


def test_a_plan_with_nothing_to_charge_is_a_complete_empty_estimate_in_the_api_object():
    from server_guard.api import _estimate_out
    out = _estimate_out(estimate([ResourceSpec("role")], region=SYDNEY_AWS, days=7))
    assert out.complete is True and out.items == [] and out.uncosted == [] and out.subtotal_usd == "0"


# ---- 자동 리뷰(6da12c12)의 필수 보완 ----
def test_the_local_web_opens_without_the_aws_library():
    """리뷰: 표준 라이브러리만으로 여는 로컬 웹이 `aws_session`(→ boto3)을 불러오면 서버가 열리기 전에 종료된다."""
    import subprocess
    import sys
    from pathlib import Path
    src = str(Path(__file__).resolve().parents[1] / "src")
    code = ("import sys\nsys.modules['boto3'] = None\nsys.modules['botocore'] = None\nsys.modules['botocore.exceptions'] = None\n"
            "from server_guard import webapp\nassert webapp.ESTIMATE_REGION == 'ap-southeast-2'\nprint('ok')")
    done = subprocess.run([sys.executable, "-c", code], env={"PYTHONPATH": src, "PATH": "/usr/bin:/bin"}, capture_output=True, text=True)
    assert done.returncode == 0 and done.stdout.strip() == "ok", done.stderr[-400:]


def test_the_approved_region_has_one_source_that_aws_session_re_exports():
    from server_guard import aws_session, regions
    assert aws_session.APPROVED_REGIONS is regions.APPROVED_REGIONS and regions.APPROVED_REGIONS == frozenset({"ap-southeast-2"})


def test_a_plan_with_only_unpriceable_resources_is_a_failed_estimate_in_both_the_api_object_and_the_request():
    """로그 그룹만 있는 계획: `items`가 비고 `uncosted`가 있다 — API 응답과 요청문 모두 「계산 못 함」이고 금액으로 읽히면 안 된다."""
    from server_guard.api import _estimate_out
    result = estimate([ResourceSpec("log_group", params={"retention_days": 14})], region=SYDNEY_AWS, days=7)
    out = _estimate_out(result)
    assert out.items == [] and [u.kind for u in out.uncosted] == ["log_group"] and out.complete is False and out.subtotal_usd == "0"
    text = request_text(result)
    assert text.startswith("예상 비용: 계산 못 함(") and "계산 못 한 항목: 로그" in text and "USD" not in text and "소계" not in text
