"""어댑터가 botocore 예외를 CloudPort 예외로 바꾸는지 — 실제 AWS 시험(L2)에서 거부가 예외로 새어 나간 일이 있어 추가했다."""
import pytest
from botocore.exceptions import ClientError, ConnectionClosedError, ConnectTimeoutError, ReadTimeoutError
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


def closed(*_, **__):
    raise ConnectionClosedError(endpoint_url="https://ec2.example")


@pytest.mark.parametrize("read", [lambda c: c.list_inventory(["instance"]), lambda c: c.list_inventory(), lambda c: c.get("i-0123456789abcdef0"),
                                  lambda c: c.list_snapshots()], ids=["list_kind", "list_all", "get", "snapshots"])
def test_a_read_cut_off_by_the_connection_is_unavailable(cloud, monkeypatch, read):
    """조회는 아무것도 바꾸지 않으므로, 답을 받지 못한 이유와 상관없이 「읽지 못함」이다."""
    for name in ("get_paginator", "describe_instances", "describe_snapshots"):
        monkeypatch.setattr(cloud.ec2, name, closed)
    with pytest.raises(CloudUnavailable):
        read(cloud)


def test_a_write_cut_off_by_the_connection_is_not_called_unapplied(cloud, monkeypatch):
    """쓰기는 반영됐을 수 있다. 「반영되지 않음」(CloudUnavailable)으로 바꾸지 않고 지금처럼 그대로 낸다."""
    monkeypatch.setattr(cloud.ec2, "stop_instances", closed)
    with pytest.raises(ConnectionClosedError):
        cloud.stop("i-0123456789abcdef0")


def test_stop_on_instance_in_wrong_state_is_unknown_not_a_crash(cloud, monkeypatch):
    from server_guard.executor import execute_stop
    iid = None
    monkeypatch.setattr(cloud.ec2, "stop_instances", boom("IncorrectInstanceState"))
    monkeypatch.setattr(cloud, "get", lambda rid: type("I", (), {"state": "running"})())
    assert execute_stop(cloud, "i-0123") == "UNKNOWN"


# ---- DB 복원 확인은 "요청 접수"가 아니라 "실제 복원 성공"을 봐야 한다(자동 리뷰, #60) ----
def _db_snapshot_for_restore(cloud):
    cloud.rds.create_db_instance(DBInstanceIdentifier="src-db", Engine="postgres", DBInstanceClass="db.t3.micro",
                                 AllocatedStorage=20, MasterUsername="app_admin", ManageMasterUserPassword=True)
    return cloud.create_db_snapshot("src-db")


def _describe_returning(cloud, states):
    real = cloud.rds.describe_db_instances
    it = iter(states)
    def fake(**kw):
        resp = real(**kw)
        resp["DBInstances"][0]["DBInstanceStatus"] = next(it)
        return resp
    return fake


def test_db_restore_check_stays_running_until_actually_available(cloud, monkeypatch):
    """복원 요청이 접수된 직후 상태(creating)만 보고 바로 성공 처리하면 안 된다 — 실제로 available이 될 때까지 RUNNING이어야 한다."""
    sid = _db_snapshot_for_restore(cloud)
    task = cloud.start_db_restore_check(sid)
    monkeypatch.setattr(cloud.rds, "describe_db_instances", _describe_returning(cloud, ["creating", "available"]))
    first = cloud.db_restore_check_status(task)
    assert first.status == "RUNNING"
    second = cloud.db_restore_check_status(task)
    assert second.status == "SUCCEEDED"


def test_db_restore_check_fails_on_actual_failure_not_just_accepted_request(cloud, monkeypatch):
    """요청이 접수돼도 복원이 끝난 뒤 실패로 드러나면 FAILED여야 한다(암호화 키 접근 상실 등)."""
    sid = _db_snapshot_for_restore(cloud)
    task = cloud.start_db_restore_check(sid)
    monkeypatch.setattr(cloud.rds, "describe_db_instances", _describe_returning(cloud, ["failed"]))
    check = cloud.db_restore_check_status(task)
    assert (check.status, check.reason) == ("FAILED", "db_failed")


def test_db_restore_temp_instance_delete_failure_is_tracked_separately_from_verdict(cloud, monkeypatch):
    """임시 DB 삭제 실패는 복원 판정(성공/실패)과 별도로 추적해야 한다 — 안 그러면 조용히 과금이 이어진다."""
    sid = _db_snapshot_for_restore(cloud)
    task = cloud.start_db_restore_check(sid)
    monkeypatch.setattr(cloud.rds, "delete_db_instance", boom("InternalFailure"))
    check = cloud.db_restore_check_status(task)
    assert check.status == "SUCCEEDED"             # 판정은 상태로만 정한다
    assert len(cloud.stuck_restore_dbs) == 1         # 지우지 못한 임시 DB는 별도로 남는다


def test_db_restore_temp_instance_has_owner_and_expires_tags(cloud):
    """삭제가 실패해 stuck_restore_dbs에 남아도, 기존 만료 정리(find_expired)가 expires 태그로 잡을 수 있어야 한다."""
    sid = _db_snapshot_for_restore(cloud)
    cloud.start_db_restore_check(sid)
    temp = next(d for d in cloud.rds.describe_db_instances()["DBInstances"] if d["DBInstanceIdentifier"] != "src-db")
    tags = {t["Key"]: t["Value"] for t in cloud.rds.list_tags_for_resource(ResourceName=temp["DBInstanceArn"])["TagList"]}
    assert tags.get("owner") == "server-guard"
    assert tags.get("expires")


# ---- `sg-dbsnap-` 접두어는 AWS가 강제하는 형식이 아니다 — DB 이름이 우연히 같은 모양이어도 틀리면 안 된다(자동 리뷰, #60) ----
def test_db_instance_named_like_snapshot_prefix_is_still_identified_correctly(cloud):
    cloud.rds.create_db_instance(DBInstanceIdentifier="sg-dbsnap-prod", Engine="postgres", DBInstanceClass="db.t3.micro",
                                 AllocatedStorage=20, MasterUsername="app_admin", ManageMasterUserPassword=True)
    assert cloud.get("sg-dbsnap-prod").kind == "db_instance"
    cloud.set_tag("sg-dbsnap-prod", "env", "test")
    cloud.delete("sg-dbsnap-prod")
    with pytest.raises(NotFound):
        cloud.get("sg-dbsnap-prod")
