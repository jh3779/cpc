"""L1 어댑터의 방치 신호(CloudWatch CPU) — moto 위에서 시험. 신호가 없거나 거부되면 추정하지 않는다."""
from datetime import datetime, timedelta, timezone

import pytest
from botocore.exceptions import ClientError
from moto import mock_aws

from server_guard.detectors import find_idle_instances
from test_contract_l0_vs_l1 import MotoBackend


@pytest.fixture
def moto(monkeypatch):
    for k, v in {"AWS_ACCESS_KEY_ID": "testing", "AWS_SECRET_ACCESS_KEY": "testing", "AWS_SESSION_TOKEN": "testing",
                 "AWS_DEFAULT_REGION": "ap-northeast-2", "AWS_CONFIG_FILE": "/nonexistent",
                 "AWS_SHARED_CREDENTIALS_FILE": "/nonexistent"}.items():
        monkeypatch.setenv(k, v)
    with mock_aws():
        yield MotoBackend()


def put_cpu(b, iid, hours_ago, value):
    b.cloud.cw.put_metric_data(Namespace="AWS/EC2", MetricData=[{
        "MetricName": "CPUUtilization", "Dimensions": [{"Name": "InstanceId", "Value": iid}], "Unit": "Percent",
        "Timestamp": datetime.now(timezone.utc) - timedelta(hours=hours_ago), "Value": value}])


def test_last_activity_is_the_latest_hour_with_cpu_above_threshold(moto):
    iid = moto.instance({"env": "test"})
    put_cpu(moto, iid, 30, 40.0); put_cpu(moto, iid, 20, 1.0); put_cpu(moto, iid, 3, 0.5)
    inst = moto.cloud.get(iid)
    age = datetime.now(timezone.utc) - inst.last_activity_at
    assert timedelta(hours=29) < age < timedelta(hours=31)                    # 30시간 전 높은 CPU가 마지막 활동


def test_no_datapoints_means_no_signal_and_detector_does_not_guess(moto):
    iid = moto.instance({"env": "test"})
    assert moto.cloud.get(iid).last_activity_at is None
    assert find_idle_instances(moto.cloud, datetime.now(timezone.utc), timedelta(hours=1)) == []


def test_only_idle_datapoints_falls_back_to_launch_time_not_to_a_made_up_activity(moto):
    iid = moto.instance({"env": "test"})
    put_cpu(moto, iid, 5, 0.5); put_cpu(moto, iid, 2, 0.8)
    inst = moto.cloud.get(iid)
    assert inst.last_activity_at == max(inst.created_at, datetime.now(timezone.utc) - moto.cloud.activity_lookback)


def test_cloudwatch_access_denied_means_no_signal(moto, monkeypatch):
    iid = moto.instance({"env": "test"})
    def deny(**kw):
        raise ClientError({"Error": {"Code": "AccessDenied", "Message": "x"}}, "GetMetricStatistics")
    monkeypatch.setattr(moto.cloud.cw, "get_metric_statistics", deny)
    assert moto.cloud.get(iid).last_activity_at is None


# ---- 승인 뒤 활동 재개를 실제 AWS 신호 모양으로(#162 자동 리뷰 2차) — 1시간 평균은 승인 직후의 짧은 사용을 묻어 버린다 ----

def put_cpu_every_5min(b, iid, minutes_ago_range, value_at):
    now = datetime.now(timezone.utc)
    for m in minutes_ago_range:
        b.cloud.cw.put_metric_data(Namespace="AWS/EC2", MetricData=[{
            "MetricName": "CPUUtilization", "Dimensions": [{"Name": "InstanceId", "Value": iid}], "Unit": "Percent",
            "Timestamp": now - timedelta(minutes=m), "Value": value_at(m)}])


def stop_check(b, iid, monkeypatch, issued_ago):
    """실제 어댑터(`Boto3Cloud.get`)로 중지 직전 재확인을 돈다. moto의 서버는 방금 시작됐으므로 시작 시각만 이틀 전으로 돌린다."""
    from server_guard.executor import stop_denial
    orig = b.cloud._activity
    monkeypatch.setattr(b.cloud, "_activity", lambda i, launch: orig(i, launch - timedelta(days=2)))
    now = datetime.now(timezone.utc)
    return stop_denial(b.cloud, resource_id=iid, approver="owner", approvers=frozenset({"owner"}), req_resource_id=iid,
                       req_action="stop", issued_at=now - timedelta(minutes=issued_ago), expires_at=now + timedelta(hours=2), now=now)


def test_a_short_burst_right_after_approval_blocks_the_stop_even_when_the_hourly_average_stays_low(moto, monkeypatch):
    iid = moto.instance({"env": "test"})
    put_cpu_every_5min(moto, iid, range(1, 180, 5), lambda m: 30.0 if m == 31 else 1.0)     # 승인(40분 전) 뒤 31분 전에 한 번 30%
    hourly = moto.cloud.cw.get_metric_statistics(
        Namespace="AWS/EC2", MetricName="CPUUtilization", Dimensions=[{"Name": "InstanceId", "Value": iid}],
        StartTime=datetime.now(timezone.utc) - timedelta(days=1), EndTime=datetime.now(timezone.utc), Period=3600, Statistics=["Average"])
    assert max(p["Average"] for p in hourly["Datapoints"]) < moto.cloud.activity_cpu_threshold   # 1시간 평균만 보면 활동이 없다
    assert stop_check(moto, iid, monkeypatch, issued_ago=40) == "activity_after_approval"


def test_a_stop_is_held_while_the_metrics_since_approval_have_not_arrived(moto, monkeypatch):
    iid = moto.instance({"env": "test"})
    put_cpu_every_5min(moto, iid, range(60, 240, 5), lambda m: 1.0)                          # 지표가 1시간 전까지만 들어왔다
    assert stop_check(moto, iid, monkeypatch, issued_ago=40) == "activity_unknown"


def test_a_stop_proceeds_when_the_metrics_cover_the_time_since_approval_and_show_no_use(moto, monkeypatch):
    iid = moto.instance({"env": "test"})
    put_cpu_every_5min(moto, iid, range(1, 240, 5), lambda m: 1.0)
    assert stop_check(moto, iid, monkeypatch, issued_ago=40) is None


def test_a_gap_in_the_metrics_since_approval_holds_the_stop(moto, monkeypatch):
    iid = moto.instance({"env": "test"})
    put_cpu_every_5min(moto, iid, [m for m in range(1, 240, 5) if not 20 <= m <= 35], lambda m: 1.0)   # 승인 뒤 구간에 빈틈
    assert stop_check(moto, iid, monkeypatch, issued_ago=40) == "activity_unknown"
