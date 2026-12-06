"""실제 AWS 어댑터(L1)의 보호 설정(D-099 3번) — moto 위에서, 응답 모양은 botocore 서비스 모델 그대로. 실제 AWS는 부르지 않는다.

- 종료·중지 보호(`DescribeInstanceAttribute`)는 **보호가 필요한 곳만 전용 읽기(`read_protection`)로** 읽는다. `get()`·전체 목록은 읽지 않는다(호출이 늘지 않고 다른 흐름의 권한이 넓어지지 않게). 못 읽으면 「모름」이다.
- DB의 삭제 보호는 `DescribeDBInstances` 응답에 이미 들어 있다.
- 서비스가 보호 때문에 호출을 거부하면 분류되지 않은 예외로 새지 않고 `NotPermitted`(아무 일도 없었다)로 옮긴다.
"""
import pytest
from datetime import datetime, timezone

from botocore.exceptions import ClientError, EndpointConnectionError
from moto import mock_aws

from server_guard.boto3_cloud import _translate
from server_guard.executor import execute_stop_traced
from server_guard.model import Instance
from server_guard.port import CloudUnavailable, NotPermitted
from server_guard.safety_nets import protection_hold
from test_contract_l0_vs_l1 import MotoBackend


@pytest.fixture
def moto(monkeypatch):
    for k, v in {"AWS_ACCESS_KEY_ID": "testing", "AWS_SECRET_ACCESS_KEY": "testing", "AWS_SESSION_TOKEN": "testing",
                 "AWS_DEFAULT_REGION": "ap-northeast-2", "AWS_CONFIG_FILE": "/nonexistent",
                 "AWS_SHARED_CREDENTIALS_FILE": "/nonexistent"}.items():
        monkeypatch.setenv(k, v)
    with mock_aws():
        yield MotoBackend()


def protect(moto, iid, **attrs):
    for name, value in attrs.items():           # moto는 한 호출에 속성을 둘 주면 첫 속성만 반영한다 — 속성마다 호출한다
        moto.cloud.ec2.modify_instance_attribute(InstanceId=iid, **{name: {"Value": value}})


def flags(res):
    return res.termination_protection, res.stop_protection


# ---------------------------------------------------------------- 서버: 보호가 필요한 곳만 전용 읽기로 읽는다
def test_the_dedicated_read_returns_both_protection_settings(moto):
    iid = moto.instance({"env": "test"})
    assert moto.cloud.read_protection(iid) == (False, False)
    protect(moto, iid, DisableApiTermination=True)
    assert moto.cloud.read_protection(iid) == (True, False)
    protect(moto, iid, DisableApiTermination=False, DisableApiStop=True)
    assert moto.cloud.read_protection(iid) == (False, True)


def test_the_judgement_reads_through_the_adapter_when_given_the_cloud(moto):
    iid = moto.instance({"env": "test"})
    res = moto.cloud.get(iid)
    assert protection_hold(res, "delete", moto.cloud) is None and protection_hold(res, "stop", moto.cloud) is None
    protect(moto, iid, DisableApiTermination=True)
    assert protection_hold(res, "delete", moto.cloud) == "protected_from_termination"      # 같은 사본이어도 읽은 값으로 판정한다
    protect(moto, iid, DisableApiStop=True)
    assert protection_hold(res, "stop", moto.cloud) == "protected_from_stop"


def test_without_the_cloud_an_unread_server_is_unknown_so_a_delete_holds(moto):
    """어댑터의 `get()`은 보호를 읽지 않는다 — 그 값으로만 판정하면 「모름」이라 삭제는 보류한다(읽는 것을 잊은 경로가 「보호 없음」으로 통과하지 않는다)."""
    iid = moto.instance({"env": "test"})
    assert protection_hold(moto.cloud.get(iid), "delete") == "protection_unknown"


@pytest.mark.parametrize("failure", ["denied", "network", "missing_key", "not_a_bool"])
def test_a_protection_that_cannot_be_read_is_unknown_not_unprotected(moto, monkeypatch, failure):
    iid = moto.instance({"env": "test"})

    def describe_instance_attribute(**kw):
        if failure == "denied":
            raise ClientError({"Error": {"Code": "UnauthorizedOperation"}}, "DescribeInstanceAttribute")
        if failure == "network":
            raise EndpointConnectionError(endpoint_url="https://ec2.example")
        if failure == "missing_key":
            return {"InstanceId": kw["InstanceId"]}
        return {"InstanceId": kw["InstanceId"], "DisableApiTermination": {"Value": "yes"}, "DisableApiStop": {"Value": 1}}
    monkeypatch.setattr(moto.cloud.ec2, "describe_instance_attribute", describe_instance_attribute)
    assert moto.cloud.read_protection(iid) == (None, None)
    res = moto.cloud.get(iid)
    assert protection_hold(res, "delete", moto.cloud) == "protection_unknown"
    assert protection_hold(res, "stop", moto.cloud) is None                                   # 중지는 모르면 시도하고 클라우드가 거부하게 둔다


def test_a_read_that_raises_unexpectedly_is_also_unknown():
    class Exploding:
        def read_protection(self, instance_id):
            raise RuntimeError("boom")
    res = Instance(id="i-1", tags={}, created_at=datetime(2026, 12, 6, tzinfo=timezone.utc), termination_protection=False)
    assert protection_hold(res, "delete", Exploding()) == "protection_unknown"                 # 이미 가진 값(False)보다 읽으려다 실패한 사실이 우선한다


def test_lookups_never_read_protection_so_other_flows_need_no_new_permission(moto, monkeypatch):
    """`get()`과 전체 목록은 `DescribeInstanceAttribute`를 부르지 않는다 — 서버 조회마다 호출이 늘지 않고, 보호가 필요 없는 흐름(시작 흐름 등)의 권한 범위가 넓어지지 않는다."""
    iid = moto.instance({"env": "test"}); moto.instance({"env": "test"})

    def boom(**kw):
        raise AssertionError("조회가 보호 설정을 읽었다")
    monkeypatch.setattr(moto.cloud.ec2, "describe_instance_attribute", boom)
    got = moto.cloud.get(iid)
    listed = moto.cloud._instances()
    assert (got.termination_protection, got.stop_protection) == (None, None)
    assert len(listed) == 2 and all((i.termination_protection, i.stop_protection) == (None, None) for i in listed)


# ---------------------------------------------------------------- 서버: 보호 때문에 거부된 호출
def test_a_stop_refused_because_of_stop_protection_is_not_permitted_and_denied_by_the_executor(moto):
    iid = moto.instance({"env": "test"})
    protect(moto, iid, DisableApiStop=True)
    with pytest.raises(NotPermitted):
        moto.cloud.stop(iid)
    call = execute_stop_traced(moto.cloud, iid)
    assert (call.outcome, call.called) == ("DENIED", False)
    assert moto.cloud.get(iid).state == "running"


def test_a_terminate_refused_because_of_termination_protection_is_not_permitted(moto):
    iid = moto.instance({"env": "test"})
    protect(moto, iid, DisableApiTermination=True)
    with pytest.raises(NotPermitted):
        moto.cloud.delete(iid)


def test_only_the_not_permitted_code_is_newly_classified():
    err = lambda code: ClientError({"Error": {"Code": code}}, "StopInstances")
    assert isinstance(_translate(err("OperationNotPermitted")), NotPermitted)
    assert _translate(err("SomethingElseEntirely")) is None                  # 표에 없는 다른 코드는 그대로 둔다(분류를 넓히지 않는다)


# ---------------------------------------------------------------- DB: 삭제 보호
def make_db(moto, name, protected):
    moto.cloud.rds.create_db_instance(DBInstanceIdentifier=name, DBInstanceClass="db.t3.micro", Engine="postgres", MasterUsername="u",
                                      MasterUserPassword="pw123456", AllocatedStorage=20, DeletionProtection=protected,
                                      Tags=[{"Key": "env", "Value": "test"}])


def test_the_adapter_reads_the_deletion_protection_of_a_database(moto):
    make_db(moto, "db-on", True); make_db(moto, "db-off", False)
    assert moto.cloud.get("db-on").deletion_protection is True
    assert moto.cloud.get("db-off").deletion_protection is False
    assert {d.id: d.deletion_protection for d in moto.cloud._db_instances()} == {"db-on": True, "db-off": False}


def test_a_database_response_without_the_field_is_unknown(moto):
    make_db(moto, "db-on", True)
    described = moto.cloud.rds.describe_db_instances(DBInstanceIdentifier="db-on")["DBInstances"][0]
    described.pop("DeletionProtection")
    assert moto.cloud._db_instance_from(described).deletion_protection is None


@pytest.mark.parametrize("kind", [None, "db_instance"])
def test_a_delete_refused_because_of_deletion_protection_is_not_permitted(moto, kind):
    make_db(moto, "db-on", True)
    with pytest.raises(NotPermitted):
        moto.cloud.delete("db-on", kind)
    assert moto.cloud.get("db-on").state == "available"                     # 아무 일도 없었다


def test_other_database_delete_errors_are_not_reclassified_as_not_permitted(moto, monkeypatch):
    """`InvalidParameterCombination`은 다른 검증 오류에도 쓰이는 코드다 — 보호 때문임을 확인한 경우만 옮긴다."""
    make_db(moto, "db-off", False)

    def delete_db_instance(**kw):
        raise ClientError({"Error": {"Code": "InvalidParameterCombination", "Message": "some other validation problem"}}, "DeleteDBInstance")
    monkeypatch.setattr(moto.cloud.rds, "delete_db_instance", delete_db_instance)
    with pytest.raises(ClientError):
        moto.cloud.delete("db-off", "db_instance")


@pytest.mark.parametrize("failure", ["client_error", "network"])
def test_a_refused_database_delete_whose_protection_cannot_be_reread_is_unknown_not_a_raw_leak(moto, monkeypatch, failure):
    """삭제가 `InvalidParameterCombination`으로 거부된 뒤 보호를 다시 읽는 조회가 실패하면 「보호 없음」으로 읽고 원본 예외를 새게 하지 않는다 —
    보호 때문인지 확인하지 못했으므로 실행기가 결과 불명(`UNKNOWN`)과 감사 기록을 남길 수 있게 `CloudUnavailable`이다(#296 자동 리뷰)."""
    make_db(moto, "db-on", True)

    def describe_db_instances(**kw):
        if failure == "client_error":
            raise ClientError({"Error": {"Code": "ServiceUnavailable"}}, "DescribeDBInstances")
        raise EndpointConnectionError(endpoint_url="https://rds.example")
    monkeypatch.setattr(moto.cloud.rds, "describe_db_instances", describe_db_instances)
    with pytest.raises(CloudUnavailable):
        moto.cloud.delete("db-on", "db_instance")


def test_a_refused_database_delete_still_confirmed_unprotected_keeps_the_original_error(moto, monkeypatch):
    """보호가 꺼진 것이 **확인된** 다른 검증 오류는 재분류하지 않는다(기존 동작 그대로)."""
    make_db(moto, "db-off", False)

    def delete_db_instance(**kw):
        raise ClientError({"Error": {"Code": "InvalidParameterCombination", "Message": "some other validation problem"}}, "DeleteDBInstance")
    monkeypatch.setattr(moto.cloud.rds, "delete_db_instance", delete_db_instance)
    with pytest.raises(ClientError):
        moto.cloud.delete("db-off", "db_instance")
