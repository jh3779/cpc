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
