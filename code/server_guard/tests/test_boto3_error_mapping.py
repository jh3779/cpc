"""어댑터가 botocore 예외를 CloudPort 예외로 바꾸는지 — 실제 AWS 시험(L2)에서 거부가 예외로 새어 나간 일이 있어 추가했다."""
import pytest
from botocore.exceptions import ClientError, ConnectTimeoutError, ReadTimeoutError
from moto import mock_aws

from server_guard.port import AccessDenied, CloudTimeout, CloudUnavailable, NotFound, ResourceInUse
from test_contract_l0_vs_l1 import MotoBackend


@pytest.fixture
def cloud(monkeypatch):
    for k, v in {"AWS_ACCESS_KEY_ID": "testing", "AWS_SECRET_ACCESS_KEY": "testing", "AWS_SESSION_TOKEN": "testing",
                 "AWS_DEFAULT_REGION": "ap-northeast-2", "AWS_CONFIG_FILE": "/nonexistent",
                 "AWS_SHARED_CREDENTIALS_FILE": "/nonexistent"}.items():
        monkeypatch.setenv(k, v)
    with mock_aws():
        yield MotoBackend().cloud


def boom(code):
    def f(**kw):
        raise ClientError({"Error": {"Code": code, "Message": "x"}}, "Op")
    return f


@pytest.mark.parametrize("code,expected", [("AccessDenied", AccessDenied), ("UnauthorizedOperation", AccessDenied),
                                           ("AccessDeniedException", AccessDenied), ("VolumeInUse", ResourceInUse),
                                           ("ThrottlingException", CloudUnavailable), ("InvalidVolume.NotFound", NotFound)])
def test_client_errors_become_port_errors(cloud, monkeypatch, code, expected):
    monkeypatch.setattr(cloud.ec2, "delete_volume", boom(code))
    with pytest.raises(expected):
        cloud.delete("vol-00000000")


def test_timeouts_map_to_unknown_vs_not_delivered(cloud, monkeypatch):
    def read_timeout(**kw): raise ReadTimeoutError(endpoint_url="x")
    def connect_timeout(**kw): raise ConnectTimeoutError(endpoint_url="x")
    monkeypatch.setattr(cloud.ec2, "stop_instances", read_timeout)
    with pytest.raises(CloudTimeout):
        cloud.stop("i-00000000")                       # 응답을 못 받음 → 반영 여부 불명
    monkeypatch.setattr(cloud.ec2, "stop_instances", connect_timeout)
    with pytest.raises(CloudUnavailable):
        cloud.stop("i-00000000")                       # 닿지 않음 → 반영 안 됨


def test_unmapped_errors_still_propagate_and_normal_calls_are_unaffected(cloud, monkeypatch):
    monkeypatch.setattr(cloud.ec2, "delete_volume", boom("SomethingNew"))
    with pytest.raises(ClientError):
        cloud.delete("vol-00000000")
    assert cloud.list_inventory(["volume"]) == []


def test_stop_on_instance_in_wrong_state_is_unknown_not_a_crash(cloud, monkeypatch):
    from server_guard.executor import execute_stop
    iid = None
    monkeypatch.setattr(cloud.ec2, "stop_instances", boom("IncorrectInstanceState"))
    monkeypatch.setattr(cloud, "get", lambda rid: type("I", (), {"state": "running"})())
    assert execute_stop(cloud, "i-0123") == "UNKNOWN"
