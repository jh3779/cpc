"""계약 시험 — 같은 시험을 FakeCloud(L0)와 moto 위의 Boto3Cloud(L1)에 똑같이 돌려, 둘이 같은 모양으로 답하는지 확인한다.
차이가 나는 곳이 곧 'L0만으로는 알 수 없는 것'이다(README의 알려진 차이 참고)."""
from __future__ import annotations

import json
from datetime import timedelta

import boto3
import pytest
from botocore.exceptions import ClientError
from moto import mock_aws

from server_guard.boto3_cloud import Boto3Cloud
from server_guard.clock import SimClock
from server_guard.fake_cloud import FakeCloud
from server_guard.port import AmbiguousResource, NotFound, NotSupported
from conftest import MANIFEST

TRUST = json.dumps({"Version": "2012-10-17", "Statement": [
    {"Effect": "Allow", "Principal": {"Service": "lambda.amazonaws.com"}, "Action": "sts:AssumeRole"}]})


class FakeBackend:
    name = "fake"

    def __init__(self):
        self.clock = SimClock(); self.fake = FakeCloud(self.clock); self.cloud = self.fake

    def instance(self, tags): return self.fake.add_instance(tags=tags)
    def volume(self, tags): return self.fake.add_volume(tags=tags, data_manifest=MANIFEST)
    def log_group(self, name): return self.fake.add_log_group(name)
    def role(self, name, tags): return self.fake.add_role(name, tags=tags)
    def db_instance(self, name, tags): return self.fake.add_db_instance(name, tags=tags)
    def settle(self): self.clock.advance(timedelta(minutes=30))


class MotoBackend:
    name = "moto"

    def __init__(self):
        self.cloud = Boto3Cloud("ap-northeast-2")
        self.ec2, self.logs, self.iam = self.cloud.ec2, self.cloud.logs, self.cloud.iam

    @staticmethod
    def _spec(rtype, tags):
        # 빈 태그 목록을 주면 moto가 거부한다 → 태그가 없으면 항목 자체를 뺀다
        return [{"ResourceType": rtype, "Tags": [{"Key": k, "Value": v} for k, v in tags.items()]}] if tags else []

    def instance(self, tags):
        ami = self.ec2.describe_images()["Images"][0]["ImageId"]
        r = self.ec2.run_instances(ImageId=ami, MinCount=1, MaxCount=1, TagSpecifications=self._spec("instance", tags))
        return r["Instances"][0]["InstanceId"]

    def volume(self, tags):
        return self.ec2.create_volume(AvailabilityZone="ap-northeast-2a", Size=8,
                                      TagSpecifications=self._spec("volume", tags))["VolumeId"]

    def log_group(self, name):
        self.logs.create_log_group(logGroupName=name); return name

    def role(self, name, tags):
        self.iam.create_role(RoleName=name, AssumeRolePolicyDocument=TRUST,
                             Tags=[{"Key": k, "Value": v} for k, v in tags.items()])
        return name

    def db_instance(self, name, tags):
        kw = {"DBInstanceIdentifier": name, "Engine": "postgres", "DBInstanceClass": "db.t3.micro",
              "AllocatedStorage": 20, "MasterUsername": "app_admin", "ManageMasterUserPassword": True}
        if tags:
            kw["Tags"] = [{"Key": k, "Value": v} for k, v in tags.items()]
        self.cloud.rds.create_db_instance(**kw)
        return name

    def instance_profile(self, name):
        self.iam.create_instance_profile(InstanceProfileName=name)
        return name

    def settle(self): pass


@pytest.fixture(params=["fake", "moto"])
def backend(request, monkeypatch):
    for k, v in {"AWS_ACCESS_KEY_ID": "testing", "AWS_SECRET_ACCESS_KEY": "testing",
                 "AWS_SESSION_TOKEN": "testing", "AWS_DEFAULT_REGION": "ap-northeast-2",
                 "AWS_CONFIG_FILE": "/nonexistent", "AWS_SHARED_CREDENTIALS_FILE": "/nonexistent"}.items():
        monkeypatch.setenv(k, v)
    if request.param == "fake":
        yield FakeBackend()
    else:
        with mock_aws():
            yield MotoBackend()


def test_moto_is_active_so_no_real_aws_is_ever_called():
    with mock_aws():
        acct = boto3.client("sts", region_name="ap-northeast-2").get_caller_identity()["Account"]
        assert acct == "123456789012"          # moto의 가짜 계정 번호


def test_inventory_shapes_match(backend):
    i, v = backend.instance({"env": "test"}), backend.volume({"env": "test"})
    lg, role = backend.log_group("/aws/lambda/fn"), backend.role("fn-role", {"created-for": "fn"})
    db = backend.db_instance("sg-eval-db", {"env": "test"})
    inv = {r.id: r for r in backend.cloud.list_inventory()}
    dbs = {r.id: r for r in backend.cloud.list_inventory(["db_instance"])}    # DB는 요청해서 읽는다 — L1 기본 조회에는 없다(#114, 함수·접속용 자원과 같은 처리)
    assert inv[i].kind == "instance" and inv[i].state == "running" and inv[i].tags["env"] == "test"
    assert inv[v].kind == "volume" and inv[v].state == "available" and inv[v].tags["env"] == "test"
    assert inv[lg].kind == "log_group" and inv[lg].retention_days is None      # 보존 기간 없음 = 만료 없음
    assert inv[role].kind == "role" and inv[role].tags["created-for"] == "fn"
    assert (dbs[db].kind == "db_instance" and dbs[db].engine == "postgres"
            and dbs[db].tags["env"] == "test" and dbs[db].publicly_accessible is False)
    assert {r.id for r in backend.cloud.list_inventory(["volume"])} >= {v} and i not in {
        r.id for r in backend.cloud.list_inventory(["volume"])}


def test_l1_same_id_across_kinds_is_ambiguous_not_first_match(monkeypatch):
    """L0(FakeCloud)는 자원을 ID 하나짜리 dict에 저장해 이 충돌이 날 수 없다 — L1(moto)에서만 재현되는 차이다.
    IAM 역할 이름과 RDS 식별자는 서로 다른 네임스페이스라 같은 문자열일 수 있는데, get()이 첫 일치를 돌려주면
    게이트가 확인한 자원과 delete()·set_tag()가 실제로 조치하는 자원이 어긋날 수 있다(자동 리뷰, #58)."""
    for k, v in {"AWS_ACCESS_KEY_ID": "testing", "AWS_SECRET_ACCESS_KEY": "testing",
                 "AWS_SESSION_TOKEN": "testing", "AWS_DEFAULT_REGION": "ap-northeast-2",
                 "AWS_CONFIG_FILE": "/nonexistent", "AWS_SHARED_CREDENTIALS_FILE": "/nonexistent"}.items():
        monkeypatch.setenv(k, v)
    with mock_aws():
        m = MotoBackend()
        m.role("shared-name", {"env": "test"})
        m.db_instance("shared-name", {"env": "prod"})
        with pytest.raises(AmbiguousResource):
            m.cloud.get("shared-name")
        with pytest.raises(AmbiguousResource):
            m.cloud.delete("shared-name")
        with pytest.raises(AmbiguousResource):
            m.cloud.set_tag("shared-name", "k", "v")


def test_l1_db_instance_named_with_project_sg_prefix_is_still_found(monkeypatch):
    """L1(moto)에서만 재현되는 문제다. `get()`은 `sg-`로 시작하는 이름을 역할·인스턴스 프로파일로만 먼저 찾는데(#64),
    둘 다 아니면 바로 NotFound로 끝났다. 그런데 `designer.py`가 짓는 DB 인스턴스 이름이 항상 `sg-<프로젝트>-db` 형태라,
    고치지 않으면 시작 에이전트가 만든 DB는 생성된 뒤 다시는 get()·delete()·set_tag()로 찾을 수 없었다(자동 리뷰, #58)."""
    for k, v in {"AWS_ACCESS_KEY_ID": "testing", "AWS_SECRET_ACCESS_KEY": "testing",
                 "AWS_SESSION_TOKEN": "testing", "AWS_DEFAULT_REGION": "ap-northeast-2",
                 "AWS_CONFIG_FILE": "/nonexistent", "AWS_SHARED_CREDENTIALS_FILE": "/nonexistent"}.items():
        monkeypatch.setenv(k, v)
    with mock_aws():
        m = MotoBackend()
        db = m.db_instance("sg-myproject-db", {"env": "test"})
        assert m.cloud.get(db).kind == "db_instance"
        m.cloud.set_tag(db, "env", "test")
        m.cloud.delete(db)
        with pytest.raises(NotFound):
            m.cloud.get(db)


@pytest.mark.parametrize("make_pair", [
    lambda m, name: (m.role(name, {}), m.instance_profile(name)),
    lambda m, name: (m.instance_profile(name), m.db_instance(name, {})),
    lambda m, name: (m.role(name, {}), m.db_instance(name, {})),
], ids=["role+profile", "profile+db", "role+db"])
def test_l1_sg_prefixed_name_collision_is_ambiguous_not_first_match(monkeypatch, make_pair):
    """`designer.py`가 짓는 접속용 이름(역할·인스턴스 프로파일·DB)은 모두 `sg-`로 시작해 같은 문자열일 수 있다.
    고치기 전에는 `get()`이 역할 → 인스턴스 프로파일 순으로 먼저 찾은 것을 바로 돌려주고, `delete()`는 인스턴스
    프로파일을 역할보다 먼저 확인해 — 둘의 순서가 달라서 게이트가 본 자원과 실제로 조치되는 자원이 어긋날 수
    있었다(Moreumi 리뷰, #58 2차)."""
    for k, v in {"AWS_ACCESS_KEY_ID": "testing", "AWS_SECRET_ACCESS_KEY": "testing",
                 "AWS_SESSION_TOKEN": "testing", "AWS_DEFAULT_REGION": "ap-northeast-2",
                 "AWS_CONFIG_FILE": "/nonexistent", "AWS_SHARED_CREDENTIALS_FILE": "/nonexistent"}.items():
        monkeypatch.setenv(k, v)
    with mock_aws():
        m = MotoBackend()
        make_pair(m, "sg-shared-name")
        with pytest.raises(AmbiguousResource):
            m.cloud.get("sg-shared-name")
        with pytest.raises(AmbiguousResource):
            m.cloud.delete("sg-shared-name")
        with pytest.raises(AmbiguousResource):
            m.cloud.set_tag("sg-shared-name", "k", "v")


def test_kind_hint_skips_the_other_two_namespaces_entirely(monkeypatch):
    """`get(id, kind=...)`은 이미 종류를 아는 호출자(예: 생성 뒤 재확인)를 위한 지름길이다 — 같은 이름으로 다른 종류가
    있어도 힌트로 준 종류만 보고 바로 돌려준다(모호성 검사 없이, 그래서 DB를 전혀 안 물어 RDS가 막혀도 성공한다). 생성 직후
    호출자는 **정확히 뭘 만들었는지** 이미 알고 있어서 안전하다 — delete()·set_tag()가 쓰는 힌트 없는 경로(모호하면
    AmbiguousResource로 보류)와는 다른 용도다(#58 리뷰 R01)."""
    for k, v in {"AWS_ACCESS_KEY_ID": "testing", "AWS_SECRET_ACCESS_KEY": "testing",
                 "AWS_SESSION_TOKEN": "testing", "AWS_DEFAULT_REGION": "ap-northeast-2",
                 "AWS_CONFIG_FILE": "/nonexistent", "AWS_SHARED_CREDENTIALS_FILE": "/nonexistent"}.items():
        monkeypatch.setenv(k, v)
    with mock_aws():
        m = MotoBackend()
        m.role("sg-shared-name", {"env": "test"})
        m.db_instance("sg-shared-name", {"env": "prod"})
        profile = m.instance_profile("sg-profile-x")
        db = m.db_instance("sg-db-x", {})
        real_describe_db = m.cloud.rds.describe_db_instances
        real_get_role = m.cloud.iam.get_role

        def rds_denied(*a, **k):
            raise ClientError({"Error": {"Code": "AccessDenied", "Message": "x"}}, "DescribeDBInstances")
        monkeypatch.setattr(m.cloud.rds, "describe_db_instances", rds_denied)
        assert m.cloud.get("sg-shared-name", kind="role").kind == "role"          # DB를 전혀 안 묻고 바로 역할을 돌려준다(RDS가 막혀도 성공)
        assert m.cloud.get(profile, kind="instance_profile").kind == "instance_profile"

        monkeypatch.setattr(m.cloud.rds, "describe_db_instances", real_describe_db)   # 복구 — 이 아래 모호성 검사는 RDS가 실제로 동작해야 한다
        with pytest.raises(AmbiguousResource):
            m.cloud.get("sg-shared-name")                                        # 힌트가 없으면 여전히 모호성 검사(기존 동작 그대로)

        def iam_denied(*a, **k):
            raise ClientError({"Error": {"Code": "AccessDenied", "Message": "x"}}, "GetRole")
        monkeypatch.setattr(m.cloud.iam, "get_role", iam_denied)
        assert m.cloud.get(db, kind="db_instance").kind == "db_instance"          # IAM이 막혀도 db_instance 힌트는 역할·프로파일을 전혀 안 묻는다
        monkeypatch.setattr(m.cloud.iam, "get_role", real_get_role)


def test_get_missing_raises_not_found(backend):
    for rid in ("i-00000000", "vol-00000000", "snap-00000000", "/aws/lambda/none", "no-such-role",
                "sg-no-such-db"):
        with pytest.raises(NotFound):
            backend.cloud.get(rid)


def test_db_instance_tag_roundtrip(backend):
    db = backend.db_instance("sg-tag-db", {"env": "test"})
    backend.cloud.set_tag(db, "cleanup-status", "candidate")
    assert backend.cloud.get(db).tags["cleanup-status"] == "candidate"


def test_stop_start_and_tag_roundtrip(backend):
    i = backend.instance({"env": "test"})
    backend.cloud.stop(i); assert backend.cloud.get(i).state == "stopped"
    backend.cloud.start(i); assert backend.cloud.get(i).state == "running"
    backend.cloud.set_tag(i, "cleanup-status", "candidate")
    assert backend.cloud.get(i).tags["cleanup-status"] == "candidate"


def test_snapshot_then_shallow_or_content_restore_check_succeeds(backend):
    v = backend.volume({"env": "test"})
    sid = backend.cloud.create_snapshot(v, {"request-id": "r1"})
    backend.settle()
    snaps = backend.cloud.list_snapshots(v)
    assert [s.id for s in snaps] == [sid] and snaps[0].state == "completed" and snaps[0].tags["request-id"] == "r1"
    task = backend.cloud.start_restore_check(sid); backend.settle()
    check = backend.cloud.restore_check_status(task)
    assert check.status == "SUCCEEDED" and check.level in ("content", "shallow")


def test_db_snapshot_then_shallow_restore_check_succeeds(backend):
    db = backend.db_instance("sg-dbsnap-db", {"env": "test"})
    sid = backend.cloud.create_db_snapshot(db, {"request-id": "r1"})
    backend.settle()
    snaps = backend.cloud.list_db_snapshots(db)
    assert [s.id for s in snaps] == [sid] and snaps[0].state == "available" and snaps[0].tags["request-id"] == "r1"
    task = backend.cloud.start_db_restore_check(sid); backend.settle()
    check = backend.cloud.db_restore_check_status(task)
    assert (check.status, check.level) == ("SUCCEEDED", "shallow")


def test_delete_each_kind(backend):
    v, lg, role = backend.volume({}), backend.log_group("/aws/lambda/x"), backend.role("x-role", {})
    db = backend.db_instance("sg-delete-db", {})
    dbsnap = backend.cloud.create_db_snapshot(db); backend.settle()
    for rid in (v, lg, role, dbsnap, db):
        backend.cloud.delete(rid)
        with pytest.raises(NotFound):
            backend.cloud.get(rid)


def test_known_gap_creation_history_is_only_available_in_l0(backend):
    """알려진 차이: moto 어댑터는 생성 이력을 제공하지 않는다 → 시나리오 16은 L0와 L2에서만 시험한다."""
    since = __import__("datetime").datetime(2000, 1, 1, tzinfo=__import__("datetime").timezone.utc)
    if backend.name == "fake":
        backend.volume({})
        assert backend.cloud.lookup_events(since) != []
    else:
        with pytest.raises(NotSupported):
            backend.cloud.lookup_events(since)
