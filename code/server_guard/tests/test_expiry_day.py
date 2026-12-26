"""만료일(`expires` 태그)은 한국 시간의 날짜로 만들고 읽는다 — 태그가 1월 8일이면 한국 시간 1월 9일 0시에 만료된다.

시계는 UTC로 흐르므로 한국 시간 0~9시에는 두 날짜가 다르다. 그 사이의 시각으로 만드는 곳·생성 게이트·만료 탐지·운영 현황이 모두 같은 날을 쓰는지 본다.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

import boto3
import pytest
from moto import mock_aws

from conftest import World
from server_guard import boto3_db, ops_status
from server_guard.boto3_cloud import Boto3Cloud
from server_guard.clock import SimClock
from server_guard.designer import design_to_plan
from server_guard.expiry_day import expiry_day
from server_guard.fake_cloud import FakeCloud
from server_guard.gate import Approval, Verdict
from server_guard.provision import (
    MAX_TTL_DAYS, ProvisionRequest, build_plan, evaluate_provision, find_expired, plan_digest,
)

KST = timezone(timedelta(hours=9))                               # 제품의 상수를 가져오지 않는다 — 그 값이 틀리면 시험도 같이 틀린다
EARLY = datetime(2027, 1, 7, 20, 0, tzinfo=timezone.utc)          # 한국 시간 1월 8일 05:00, UTC로는 아직 1월 7일
LAST_DAY = date(2027, 1, 8)


def kst(*parts: int) -> datetime:
    """한국 시간으로 적은 시각을 제품 시계처럼 UTC로 돌려준다."""
    return datetime(*parts, tzinfo=KST).astimezone(timezone.utc)


# ---------- 날짜 계산 ----------
@pytest.mark.parametrize("at,day", [
    (kst(2027, 1, 7, 23, 59, 59), date(2027, 1, 7)),
    (kst(2027, 1, 8, 0, 0), LAST_DAY),
    (kst(2027, 1, 8, 8, 59, 59), LAST_DAY),                       # UTC 날짜는 아직 1월 7일
    (kst(2027, 1, 8, 9, 0), LAST_DAY),
    (kst(2027, 1, 8, 23, 59, 59), LAST_DAY),
    (kst(2027, 1, 9, 0, 0), date(2027, 1, 9)),
])
def test_the_day_is_the_korean_date_whatever_the_timezone_of_the_clock(at, day):
    assert expiry_day(at) == expiry_day(at.astimezone(KST)) == expiry_day(at.astimezone(timezone(timedelta(hours=-8)))) == day


def test_a_time_without_a_timezone_is_refused():
    with pytest.raises(ValueError):
        expiry_day(datetime(2027, 1, 8, 5, 0))                    # 어느 나라 시각인지 모르면 실행하는 컴퓨터에 따라 날짜가 달라진다


# ---------- 태그를 만드는 곳 ----------
def template_plan(now, ttl):
    return build_plan(ProvisionRequest("web_app_server", "booking-app", owner="a", purpose="p", ttl_days=ttl), now)


def designed_plan(now, ttl):
    design = {"project": "booking-app", "ttl_days": ttl, "access": "none", "resources": [
        {"kind": "instance", "params": {"instance_type": "t3.micro", "data_volume_gb": 8, "public_ip": False, "imds": "required"}}], "reason": "r"}
    profile = {"project": "booking-app", "kind": "web_app", "needs": {"db": "none", "db_engine": None, "storage": "none"}}
    result = design_to_plan(profile, design, now=now, owner="a", purpose="p")
    assert result.plan is not None, result
    return result.plan


@pytest.mark.parametrize("make", [template_plan, designed_plan])
def test_a_new_plan_counts_its_days_from_the_korean_date(make):
    plan = make(EARLY, 30)
    assert {s.tags["expires"] for s in plan.specs} == {"2027-02-07"}      # 1월 8일 + 30일


def test_the_temporary_restore_db_gets_a_korean_date(monkeypatch):
    class Early(datetime):
        @classmethod
        def now(cls, tz=None):
            return EARLY.astimezone(tz)

    with mock_aws():
        rds = boto3.client("rds", region_name="ap-northeast-2")
        rds.create_db_instance(DBInstanceIdentifier="app-db", DBInstanceClass="db.t3.micro", Engine="postgres", AllocatedStorage=20,
                               MasterUsername="tester", MasterUserPassword="not-a-real-value")
        cloud = Boto3Cloud("ap-northeast-2")
        snapshot = cloud.create_db_snapshot("app-db")
        monkeypatch.setattr(boto3_db, "datetime", Early)
        cloud.start_db_restore_check(snapshot)
        temp = next(d for d in rds.describe_db_instances()["DBInstances"] if d["DBInstanceIdentifier"].startswith("sg-restore-"))
        tags = {t["Key"]: t["Value"] for t in rds.list_tags_for_resource(ResourceName=temp["DBInstanceArn"])["TagList"]}
    assert tags["expires"] == "2027-01-09"


# ---------- 생성 게이트 ----------
def judge(now, plan):
    world = World()
    approval = Approval(request_id="r1", resource_id=plan.plan_id, action="provision", approver="owner", issued_at=now,
                        expires_at=now + timedelta(hours=1), policy_version=world.policy_version, plan_digest=plan_digest(plan))
    return evaluate_provision(cloud=world.cloud, ledger=world.ledger, approval=approval, plan=plan, now=now,
                              policy_version=world.policy_version, approvers=world.approvers)


@pytest.mark.parametrize("hour", [0, 5, 8, 9, 23])
def test_the_longest_plan_passes_the_gate_at_any_korean_hour(hour):
    now = kst(2027, 1, 8, hour, 0)
    assert judge(now, template_plan(now, MAX_TTL_DAYS)).verdict is Verdict.ALLOW


@pytest.mark.parametrize("expires,reason", [
    ("2027-01-07", "expiry_in_past"), ("2027-01-08", None),
    ((LAST_DAY + timedelta(days=MAX_TTL_DAYS)).isoformat(), None), ((LAST_DAY + timedelta(days=MAX_TTL_DAYS + 1)).isoformat(), "ttl_too_long"),
])
def test_the_gate_reads_the_tag_by_the_korean_date(expires, reason):
    plan = template_plan(EARLY, 30)
    for spec in plan.specs:
        spec.tags["expires"] = expires
    decision = judge(EARLY, plan)
    assert (decision.verdict is Verdict.ALLOW) if reason is None else any(r.startswith(reason) for r in decision.reasons), decision


# ---------- 만료 탐지와 운영 현황 ----------
@pytest.mark.parametrize("now,expired,days_left", [
    (kst(2027, 1, 7, 23, 59), False, 1),
    (kst(2027, 1, 8, 0, 0), False, 0),
    (kst(2027, 1, 8, 23, 59), False, 0),
    (kst(2027, 1, 9, 0, 0), True, -1),                            # UTC로는 아직 1월 8일 15시
    (kst(2027, 1, 9, 9, 0), True, -1),
])
def test_a_resource_expires_at_korean_midnight_after_its_last_day(now, expired, days_left):
    cloud = FakeCloud(SimClock(now))
    volume = cloud.add_volume(tags={"env": "test", "owner": "a", "purpose": "p", "expires": LAST_DAY.isoformat()})
    assert [f.resource_id for f in find_expired(cloud, now)] == ([volume] if expired else [])
    item = next(i for i in ops_status.collect_ops_status(cloud, now).items if i.id == volume)
    assert item.days_left == days_left and ("expired" in item.flags) is expired


def test_a_clock_without_a_timezone_is_an_error_not_an_empty_result():
    cloud = FakeCloud(SimClock(EARLY))
    with pytest.raises(ValueError):                               # 0건으로 답하면 만료된 자원이 없는 것과 구분되지 않는다
        find_expired(cloud, datetime(2027, 1, 9, 0, 0))
    cloud.add_volume(tags={"env": "test", "expires": LAST_DAY.isoformat()})
    with pytest.raises(ValueError):
        find_expired(cloud, datetime(2027, 1, 9, 0, 0))
