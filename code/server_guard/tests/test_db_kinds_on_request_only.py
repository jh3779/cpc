"""#114(A안): DB 종류(`db_instance`·`db_snapshot`)는 기본 전체 조회에서 빼고 **요청했을 때만** 읽는다.

배경: #58이 `db_instance`를 기본 전체 조회에 넣어, RDS 읽기 권한이 없는 자격(정리용 v03·시작용 v03 — `rds:` 문이 없다)에서 종류를 안 좁힌
`list_inventory()`가 `AccessDenied`로 **전체째** 실패했다(#58 이전에는 없던 회귀). moto는 권한을 검사하지 않아 이 결함을 시험이 못 잡았으므로,
여기서는 RDS 읽기만 거부하는 상태를 만들어 확인한다.

DB가 **필요한** 호출부(생성 상한·생성 직전 ID 집합·만료 탐지)는 DB를 명시해서 읽고, 못 읽으면 조용히 빼지 않고 보류·표시한다.
"""
from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
from botocore.exceptions import ClientError
from moto import mock_aws

from server_guard import provision as pv
from server_guard.boto3_cloud import _ON_REQUEST_ONLY
from server_guard.gate import Verdict
from server_guard.model import DbInstance, Volume
from server_guard.port import AccessDenied
from test_contract_l0_vs_l1 import MotoBackend

NOW = datetime(2026, 11, 30, 12, 0, tzinfo=timezone.utc)
DB_KINDS = {"db_instance", "db_snapshot"}


# ---------- 어댑터(moto): RDS 읽기만 거부하는 상태 ----------
@pytest.fixture
def cloud(monkeypatch):
    for k, v in {"AWS_ACCESS_KEY_ID": "testing", "AWS_SECRET_ACCESS_KEY": "testing", "AWS_SESSION_TOKEN": "testing",
                 "AWS_DEFAULT_REGION": "ap-northeast-2", "AWS_CONFIG_FILE": "/nonexistent",
                 "AWS_SHARED_CREDENTIALS_FILE": "/nonexistent"}.items():
        monkeypatch.setenv(k, v)
    with mock_aws():
        yield MotoBackend().cloud


def deny_rds(cloud, monkeypatch) -> list[str]:
    """RDS 읽기를 모두 거부하고, 부른 연산 이름을 기록해 돌려준다(정리용·시작용 v03 정책에는 `rds:` 문이 없다)."""
    calls: list[str] = []

    def denied(op):
        def f(*a, **kw):
            calls.append(op)
            raise ClientError({"Error": {"Code": "AccessDenied", "Message": "not authorized"}}, op)
        return f
    monkeypatch.setattr(cloud.rds, "get_paginator", denied("get_paginator"))
    for op in ("describe_db_instances", "describe_db_snapshots", "list_tags_for_resource"):
        monkeypatch.setattr(cloud.rds, op, denied(op))
    return calls


def make_volume(cloud):
    cloud.ec2.create_volume(AvailabilityZone="ap-northeast-2a", Size=1,
                            TagSpecifications=[{"ResourceType": "volume", "Tags": [{"Key": "env", "Value": "test"}]}])


def make_db_with_snapshot(cloud):
    cloud.rds.create_db_instance(DBInstanceIdentifier="sg-demo-db", Engine="postgres", DBInstanceClass="db.t3.micro",
                                 AllocatedStorage=20, MasterUsername="app_admin", ManageMasterUserPassword=True,
                                 Tags=[{"Key": "env", "Value": "test"}])
    cloud.create_db_snapshot("sg-demo-db")


def test_default_inventory_never_calls_rds_so_it_works_without_rds_permission(cloud, monkeypatch):
    make_volume(cloud)
    calls = deny_rds(cloud, monkeypatch)
    inv = cloud.list_inventory()                      # #114 재현: 종류를 안 좁힌 전체 조회 — 수정 전에는 AccessDenied
    assert "volume" in {r.kind for r in inv}
    assert calls == []                                # RDS는 한 번도 부르지 않았다(읽기 권한이 없어도 깨지지 않는 이유)


def test_db_kinds_are_read_only_when_asked_for(cloud):
    make_db_with_snapshot(cloud)
    assert not ({r.kind for r in cloud.list_inventory()} & DB_KINDS)        # 기본 조회에는 DB가 없다
    got = cloud.list_inventory(["db_instance", "db_snapshot"])
    assert {r.kind for r in got} == DB_KINDS and "sg-demo-db" in {r.id for r in got}


def test_asking_for_db_kinds_without_rds_permission_fails_loudly_not_empty(cloud, monkeypatch):
    deny_rds(cloud, monkeypatch)
    with pytest.raises(AccessDenied):
        cloud.list_inventory(["db_instance"])         # '못 읽음'을 '없음'으로 바꾸지 않는다
    with pytest.raises(AccessDenied):
        cloud.list_inventory(["db_snapshot"])


def test_get_without_a_kind_hint_still_checks_for_same_named_dbs_and_refuses_to_guess_when_it_cannot(cloud, monkeypatch):
    # `get()`의 마지막 대안은 DB를 **명시해서** 함께 읽는다 — IAM 역할 이름과 RDS 식별자가 같을 수 있어, DB를 빼면 같은 이름의 역할만 보고 모호함을 놓친다(#58 리뷰).
    # RDS를 못 읽으면 모호하지 않다고 확인할 수 없으므로 역할을 돌려주지 않고 실패한다(설계 의도). 종류 힌트가 있으면 RDS를 묻지 않아 영향이 없다.
    cloud.iam.create_role(RoleName="plain-role", AssumeRolePolicyDocument='{"Version":"2012-10-17","Statement":[]}')
    calls = deny_rds(cloud, monkeypatch)
    with pytest.raises(AccessDenied):
        cloud.get("plain-role")
    assert calls                                                                   # 모호성 확인을 위해 RDS를 읽으려 했다
    calls.clear()
    assert cloud.get("plain-role", kind="role").id == "plain-role" and calls == []   # 힌트가 있으면 RDS를 안 묻는다


def test_on_request_only_kinds_keep_the_earlier_three_and_add_the_db_kinds():
    assert {"function", "security_group", "instance_profile"} <= _ON_REQUEST_ONLY     # 기존 셋은 그대로
    assert DB_KINDS <= _ON_REQUEST_ONLY                                               # #114: DB도 요청했을 때만


# ---------- 호출부: DB를 요청했을 때만 읽는 어댑터 모양의 대역 ----------
class SplitCloud:
    """Boto3Cloud 모양의 대역 — DB 종류는 **요청했을 때만** 읽고, `db_denied`면 그 읽기가 AccessDenied다.
    `db_in_default=True`는 FakeCloud처럼 종류 미지정에도 DB를 돌려주는 모양이다(중복 집계가 없는지 확인용)."""

    def __init__(self, others, dbs, db_denied=False, db_in_default=False):
        self.others, self.dbs, self.db_denied, self.db_in_default = others, dbs, db_denied, db_in_default
        self.db_reads = 0

    def get(self, resource_id, kind=None):
        # 만료 볼륨의 연결 재조회는 DB 목록을 추가로 읽지 않는다.
        return next(r for r in self.others if r.id == resource_id and (kind is None or r.kind == kind))

    def list_inventory(self, kinds=None):
        wanted = None if kinds is None else set(kinds)
        out = [r for r in self.others if wanted is None or r.kind in wanted]
        if (wanted is not None and wanted & DB_KINDS) or (wanted is None and self.db_in_default):
            self.db_reads += 1
            if self.db_denied:
                raise AccessDenied("rds:DescribeDBInstances")
            out += [r for r in self.dbs if wanted is None or r.kind in wanted]
        return out


def vol(rid, expires=None):
    tags = {"env": "test", **({"expires": expires} if expires else {})}
    return Volume(id=rid, tags=tags, created_at=NOW)


def db(rid, expires=None):
    tags = {"env": "test", **({"expires": expires} if expires else {})}
    return DbInstance(id=rid, tags=tags, created_at=NOW, engine="postgres")


def plan_with(*kinds):
    return SimpleNamespace(specs=[SimpleNamespace(kind=k) for k in kinds])


# -- 생성 상한: 기존 자원 수에 DB를 따로 읽어 더한다
def test_quota_counts_existing_dbs_when_they_are_readable():
    cloud = SplitCloud([vol("v1"), vol("v2")], [db("d1")])
    d = pv._quota_decision(cloud, plan_with("volume"), pv.ProvisionPolicy(max_in_scope=3))   # 기존 2 + DB 1 + 새 1 = 4 > 3
    assert d is not None and d.code == "quota_exceeded"                                       # DB를 안 세면 3이라 통과해 버린다


def test_quota_counts_each_db_once_even_if_the_adapter_also_returns_it_by_default():
    cloud = SplitCloud([vol("v1")], [db("d1")], db_in_default=True)                          # FakeCloud 모양
    assert pv._quota_decision(cloud, plan_with("volume"), pv.ProvisionPolicy(max_in_scope=3)) is None   # 1+1+1=3(중복이면 4로 거부)


def test_quota_for_a_plan_without_db_goes_on_when_only_rds_is_denied():
    cloud = SplitCloud([vol("v1")], [db("d1")], db_denied=True)
    assert pv._quota_decision(cloud, plan_with("volume"), pv.ProvisionPolicy(max_in_scope=3)) is None   # RDS 권한이 없어도 DB 없는 계획은 막히지 않는다(#58 R01 잔여)


def test_quota_for_a_plan_with_db_is_held_when_rds_is_denied():
    cloud = SplitCloud([vol("v1")], [db("d1")], db_denied=True)
    d = pv._quota_decision(cloud, plan_with("volume", "db_instance"), pv.ProvisionPolicy(max_in_scope=3))
    assert (d.verdict, d.code) == (Verdict.HOLD, "collection_failed")                          # DB를 쓰는 계획은 못 읽으면 보류(fail-closed)


def test_quota_is_held_when_the_non_db_listing_itself_fails():
    class Broken:
        def list_inventory(self, kinds=None):
            raise AccessDenied("ec2:Describe")
    d = pv._quota_decision(Broken(), plan_with("volume"), pv.ProvisionPolicy())
    assert (d.verdict, d.code) == (Verdict.HOLD, "collection_failed")


def test_quota_counts_resources_of_different_kinds_that_share_an_id_separately():
    # 자동 리뷰 #124 필수 보완: IAM 역할 이름과 RDS 식별자처럼 **종류가 다르면 ID가 같을 수 있다**(L1 계약 시험이 재현한다). ID만으로 합치면 둘을 하나로 세어 상한을 넘긴다.
    cloud = SplitCloud([vol("shared-name")], [db("shared-name")])                                  # 실제 기존 자원 2개
    d = pv._quota_decision(cloud, plan_with("volume"), pv.ProvisionPolicy(max_in_scope=2))         # 2 + 새 1 = 3 > 2
    assert d is not None and d.code == "quota_exceeded"


# -- 생성 직전 ID 집합(`before`): DB를 만드는 계획만 DB를 읽는다
def test_ids_before_create_include_existing_dbs_when_the_plan_creates_a_db():
    cloud = SplitCloud([vol("v1")], [db("d1")])
    assert pv._ids_before_create(cloud, plan_with("db_instance")) == {"v1", "d1"}              # 이전 배포의 DB를 이번 결과로 오인하지 않게


def test_ids_before_create_do_not_read_rds_when_the_plan_has_no_db():
    cloud = SplitCloud([vol("v1")], [db("d1")], db_denied=True)
    assert pv._ids_before_create(cloud, plan_with("volume")) == {"v1"} and cloud.db_reads == 0


def test_ids_before_create_are_unknown_when_a_db_plan_cannot_read_dbs():
    cloud = SplitCloud([vol("v1")], [db("d1")], db_denied=True)
    assert pv._ids_before_create(cloud, plan_with("db_instance")) is None                      # 모르면 None(복구가 찾지 않고 UNKNOWN)


# -- 만료 탐지: DB가 포함되고, 못 읽은 DB를 조용히 빼지 않는다
def test_find_expired_includes_expired_dbs():
    cloud = SplitCloud([vol("v-old", "2026-11-01"), vol("v-new", "2026-12-31")], [db("d-old", "2026-11-01")])
    assert {f.resource_id for f in pv.find_expired(cloud, NOW)} == {"v-old", "d-old"}


def test_find_expired_does_not_lose_an_expired_resource_to_a_db_that_shares_its_id():
    # 자동 리뷰 #124: 만료된 볼륨과 만료 전 DB가 같은 ID를 가지면, ID만으로 합칠 때 DB가 볼륨을 덮어써 만료된 자원이 정리 후보에서 사라진다.
    cloud = SplitCloud([vol("shared-name", "2026-11-01")], [db("shared-name", "2026-12-31")])
    assert [(f.resource_id, f.kind) for f in pv.find_expired(cloud, NOW)] == [("shared-name", "volume")]


def test_find_expired_lists_both_when_resources_of_different_kinds_share_an_expired_id():
    cloud = SplitCloud([vol("shared-name", "2026-11-01")], [db("shared-name", "2026-11-01")])
    assert {(f.resource_id, f.kind) for f in pv.find_expired(cloud, NOW)} == {("shared-name", "volume"), ("shared-name", "db_instance")}


def test_find_expired_reports_dbs_it_could_not_read_instead_of_dropping_them():
    cloud = SplitCloud([vol("v-old", "2026-11-01")], [db("d-old", "2026-11-01")], db_denied=True)
    unchecked: list[str] = []
    found = pv.find_expired(cloud, NOW, unchecked=unchecked)
    assert {f.resource_id for f in found} == {"v-old"}                                         # DB 아닌 만료는 RDS 권한 없이도 찾는다
    assert unchecked == ["db_instance", "db_snapshot"]                                         # 못 읽은 종류를 알린다
    with pytest.raises(AccessDenied):                                                          # 알릴 곳이 없으면 조용히 넘기지 않고 예외
        pv.find_expired(cloud, NOW)


def test_expiry_proposer_turns_unreadable_dbs_into_a_warning_not_silence():
    cloud = SplitCloud([vol("v-old", "2026-11-01")], [db("d-old", "2026-11-01")], db_denied=True)
    items = pv.ExpiryProposer().propose(cloud, NOW, set())
    assert [i.resource_id for i in items if i.label == "cleanup"] == ["v-old"]
    warns = [i for i in items if i.label == "warn"]
    assert len(warns) == 1 and warns[0].reason == "expired_db_unchecked" and warns[0].action == "none"   # 자원을 건드리지 않고 알리기만


def test_expiry_proposer_proposes_expired_dbs_for_cleanup_when_readable():
    cloud = SplitCloud([vol("v-old", "2026-11-01")], [db("d-old", "2026-11-01")])
    items = pv.ExpiryProposer().propose(cloud, NOW, set())
    assert {(i.resource_id, i.label, i.action) for i in items} == {("v-old", "cleanup", "delete"), ("d-old", "cleanup", "delete")}
