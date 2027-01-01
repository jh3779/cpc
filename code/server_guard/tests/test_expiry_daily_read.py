"""기관 계정을 하루 한 번 읽는 길(#316, 2026-12-29 조건). 가짜 STS와 가짜 클라우드만 쓴다.

SQLite는 늘, MySQL은 `SERVER_GUARD_TEST_MYSQL_URL`이 있으면 돈다.
"""
import json
from datetime import datetime, timedelta, timezone

import pytest

from server_guard.audit import AuditLog
from server_guard.expiry_daily_read import READ_KINDS, SESSION_NAME, DailyRead, read_accounts
from server_guard.expiry_day import KST
from server_guard.model import Resource
from server_guard.org_aws import TEMPLATE_VERSIONS
from server_guard.port import AccessDenied
from test_db import db, empty  # noqa: F401 — pytest가 쓰는 fixture

NOW = datetime(2027, 1, 8, 10, tzinfo=KST)
REGION = "ap-northeast-2"
ACCOUNTS = {"conn-a": ("org_aaaa1111", "111111111111"), "conn-b": ("org_bbbb2222", "222222222222")}


@pytest.fixture
def seeded(db):  # noqa: F811
    with db.transaction() as tx:
        tx.insert("users", github_id=1, revoke_epoch=0, link_version=0)
        for connection, (org, account) in ACCOUNTS.items():
            tx.insert("institutions", institution_id=org, tag_prefix="cpc-")
            tx.insert("cloud_accounts", cloud_account_id=connection, institution_id=org, provider="aws", connection_version=3,
                      account_ref=account, external_id=f"external-id-of-{connection}", template_version=max(TEMPLATE_VERSIONS),
                      region=REGION, checked_at=NOW.isoformat(), check_result="passed",
                      **{f"{p}_role_ref": f"arn:aws:iam::{account}:role/cpc-{p}" for p in ("read", "delete", "tag")})
            tx.insert("teams", team_id=f"team-{connection}", institution_id=org, admin_generation=0, approver_set_version=0)
            tx.insert("plan_owners", plan_id=f"plan-{connection}", github_id=1, team_id=f"team-{connection}",
                      cloud_account_id=connection, is_migrated=0)
    return db


class Sts:
    """맡은 역할의 계정을 적어 둔다. `refused`의 계정은 거절하고, `during`은 역할을 맡는 동안 할 일이다."""

    def __init__(self, refused=(), during=None):
        self.calls, self.refused, self.during = [], refused, during

    def assume_role(self, **call):
        self.calls.append(call)
        account = call["RoleArn"].split(":")[4]
        if account in self.refused:
            raise RuntimeError(f"{account} 거절")
        if self.during:
            self.during(account)
        return {"AssumedRoleUser": {"Arn": f"arn:aws:sts::{account}:assumed-role/cpc-read/{call['RoleSessionName']}"},
                "Credentials": {"AccessKeyId": "a", "SecretAccessKey": "b", "SessionToken": "c",
                                "Expiration": datetime.now(timezone.utc) + timedelta(hours=1)}}


class Clouds:
    """계정마다 다른 목록을 준다. `denied`는 (계정, 종류)다."""

    def __init__(self, resources=None, denied=()):
        self.resources, self.denied, self.asked = resources or {}, set(denied), []

    def __call__(self, session):
        account, clouds = session.role_arn.split(":")[4], self

        class Cloud:
            def list_inventory(self, kinds=None):
                clouds.asked.append((account, tuple(kinds)))
                if (account, kinds[0]) in clouds.denied:
                    raise AccessDenied(f"{account}에서 거절")
                return [r for r in clouds.resources.get(account, ()) if r.kind in kinds]
        return Cloud()


def _server(connection, resource_id, **tags):
    return Resource(resource_id, {"env": "test", "expires": "2027-01-08", "provision-id": f"plan-{connection}", **tags}, NOW, kind="instance")


def _both():
    return Clouds({"111111111111": [_server("conn-a", "i-a")], "222222222222": [_server("conn-b", "i-b")]})


def _read(database, clouds, *, sts=None, audit=None, previous=None):
    return read_accounts(database, sts=sts or Sts(), audit=audit or AuditLog(lambda: NOW), now=lambda: NOW, previous=previous,
                         cloud_factory=clouds)


def _set(database, statement, *params):
    with database.transaction() as tx:
        tx.execute(statement, params)


def _numbers(database):
    with database.transaction() as tx:
        return {row["resource_id"]: row["resource_no"] for row in tx.all("SELECT * FROM resources")}


def _codes(audit):
    return [(entry["details"]["cloud_account_id"], entry["code"]) for entry in audit.entries]


def test_every_connected_account_is_read_with_the_read_role(seeded):
    sts, clouds = Sts(), _both()
    result = _read(seeded, clouds, sts=sts)
    assert result.complete and set(result.accounts) == set(ACCOUNTS) and result.leave_out == frozenset()
    assert set(_numbers(seeded)) == {"i-a", "i-b"}
    assert [call["RoleArn"] for call in sts.calls] == [f"arn:aws:iam::{account}:role/cpc-read" for _, account in ACCOUNTS.values()]
    assert {call["RoleSessionName"] for call in sts.calls} == {SESSION_NAME} and not any("Tags" in call for call in sts.calls)


def test_each_kind_is_asked_for_on_its_own_and_db_snapshots_are_not(seeded):
    clouds = _both()
    _read(seeded, clouds)
    assert [kinds for account, kinds in clouds.asked if account == "111111111111"] == [(kind,) for kind in READ_KINDS]
    assert "db_snapshot" not in READ_KINDS and "db_instance" in READ_KINDS


def test_one_failing_account_does_not_stop_the_next(seeded):
    _read(seeded, _both())
    audit = AuditLog(lambda: NOW)
    result = _read(seeded, _both(), sts=Sts(refused=["111111111111"]), audit=audit)
    assert result.failed == {"conn-a": "RuntimeError"} and set(result.accounts) == {"conn-b"} and not result.complete
    assert result.leave_out == {_numbers(seeded)["i-a"]}                        # 지워진 것으로 치지 않고 알림만 미룬다
    assert _codes(audit) == [("conn-a", "started"), ("conn-a", "failed"), ("conn-b", "started"), ("conn-b", "read")]


def test_nothing_is_read_when_the_start_cannot_be_recorded(seeded):
    class Full(AuditLog):
        def append(self, event, **kw):
            raise OSError("디스크가 가득 참")
    sts, clouds = Sts(), _both()
    result = _read(seeded, clouds, sts=sts, audit=Full(lambda: NOW))
    assert result.failed == {"conn-a": "OSError", "conn-b": "OSError"} and not sts.calls and not clouds.asked


def test_a_result_that_cannot_be_recorded_keeps_what_was_read(seeded):
    class OnlyStarts(AuditLog):
        def append(self, event, *, code="", **kw):
            if code != "started":
                raise OSError("디스크가 가득 참")
            return super().append(event, code=code, **kw)
    audit = OnlyStarts(lambda: NOW)
    assert _read(seeded, _both(), audit=audit).complete and set(_numbers(seeded)) == {"i-a", "i-b"}
    assert _codes(audit) == [("conn-a", "started"), ("conn-b", "started")]


def test_the_record_has_counts_and_codes_but_no_account_number_or_external_id(seeded):
    audit = AuditLog(lambda: NOW)
    clouds = _both()
    clouds.denied = {("111111111111", "volume")}
    _read(seeded, clouds, sts=Sts(refused=["222222222222"]), audit=audit)
    start, end = audit.entries[:2]
    assert start["event"] == end["event"] == "org_inventory_read" and start["request_id"] == end["request_id"] != ""
    assert start["details"] == {"institution_id": "org_aaaa1111", "cloud_account_id": "conn-a", "connection_version": 3, "session_name": SESSION_NAME}
    assert end["code"] == "partial" and end["details"]["counts"]["instance"] == 1 and end["details"]["unchecked"] == {"volume": "AccessDenied"}
    written = json.dumps(audit.entries, ensure_ascii=False)
    assert not any(secret in written for secret in ("111111111111", "222222222222", "external-id-of", "arn:aws"))


@pytest.mark.parametrize("change", [
    "UPDATE cloud_accounts SET check_result = NULL WHERE cloud_account_id = 'conn-a'",
    "UPDATE cloud_accounts SET template_version = 'org-setup-v01' WHERE cloud_account_id = 'conn-a'",
])
def test_an_account_that_must_be_checked_again_is_not_read(seeded, change):
    _read(seeded, _both())
    _set(seeded, change)
    sts, audit = Sts(), AuditLog(lambda: NOW)
    result = _read(seeded, _both(), sts=sts, audit=audit)
    assert result.failed == {"conn-a": "ConnectionNotUsable"} and len(sts.calls) == 1
    assert result.leave_out == {_numbers(seeded)["i-a"]} and "conn-a" not in dict(_codes(audit))


@pytest.mark.parametrize("change", ["connection_version = 4", "connection_version = 4, disconnected_at = '2027-01-08T01:00:00+00:00'"])
def test_a_connection_changed_while_reading_writes_nothing(seeded, change):
    def during(account):
        if account == "111111111111":
            _set(seeded, f"UPDATE cloud_accounts SET {change} WHERE cloud_account_id = 'conn-a'")
    audit = AuditLog(lambda: NOW)
    result = _read(seeded, _both(), sts=Sts(during=during), audit=audit)
    assert set(_numbers(seeded)) == {"i-b"} and ("conn-a", "discarded") in _codes(audit)
    assert not result.complete and not result.accounts["conn-a"].complete


def test_a_disconnected_account_is_not_read_and_its_alerts_wait(seeded):
    first = _read(seeded, _both())
    _set(seeded, "UPDATE cloud_accounts SET disconnected_at = ? WHERE cloud_account_id = 'conn-a'", NOW.isoformat())
    for previous in (None, first):                       # 오늘 이미 읽은 계정이라도 끊었으면 그 결과를 쓰지 않는다
        sts = Sts()
        result = _read(seeded, _both(), sts=sts, previous=previous)
        assert all("222222222222" in call["RoleArn"] for call in sts.calls) and set(result.accounts) == {"conn-b"}
        assert result.complete and result.leave_out == {_numbers(seeded)["i-a"]}


def test_resources_nobody_read_are_held_back(seeded):
    _set(seeded, "INSERT INTO cloud_accounts (cloud_account_id, institution_id, provider, connection_version) VALUES ('gcp-1', 'org_aaaa1111', 'gcp', 1)")
    _read(seeded, _both())
    with seeded.transaction() as tx:
        row = tx.one("SELECT * FROM resources WHERE resource_id = 'i-a'")
        for account, location, name in (("conn-a", "us-east-1", "i-far"), ("gcp-1", "asia-northeast3", "vm-1"), ("conn-a", "global", "role-1")):
            tx.insert("resources", **{k: v for k, v in row.items() if k != "resource_no"} | {
                "cloud_account_id": account, "location": location, "resource_id": name, "resource_type": "role" if name == "role-1" else "instance"})
    numbers = _numbers(seeded)
    result = _read(seeded, _both())
    assert result.untouched == {numbers["i-far"], numbers["vm-1"]}
    assert result.accounts["conn-a"].sweep.gone == {numbers["role-1"]} and result.leave_out == {numbers["i-far"], numbers["vm-1"], numbers["role-1"]}


def test_only_accounts_with_something_unread_are_read_again(seeded):
    clouds = _both()
    clouds.denied = {("111111111111", "instance")}
    _read(seeded, _both())
    first = _read(seeded, clouds)
    assert not first.complete and first.leave_out == {_numbers(seeded)["i-a"]}
    sts = Sts()
    second = _read(seeded, _both(), sts=sts, previous=first)
    assert [call["RoleArn"] for call in sts.calls] == [f"arn:aws:iam::{ACCOUNTS['conn-a'][1]}:role/cpc-read"]
    assert second.complete and second.leave_out == frozenset() and second.accounts["conn-b"] is first.accounts["conn-b"]


def test_an_account_connected_later_the_same_day_is_read(seeded):
    _set(seeded, "UPDATE cloud_accounts SET disconnected_at = ? WHERE cloud_account_id = 'conn-a'", NOW.isoformat())
    first = _read(seeded, _both())
    _set(seeded, "UPDATE cloud_accounts SET disconnected_at = NULL, connection_version = 5 WHERE cloud_account_id = 'conn-a'")
    assert set(_read(seeded, _both(), previous=first).accounts) == set(ACCOUNTS)


def test_keep_tags_of_every_account_are_passed_on(seeded):
    clouds = Clouds({"111111111111": [_server("conn-a", "i-a", keep="true")], "222222222222": [_server("conn-b", "i-b", keep="true")]})
    assert _read(seeded, clouds).keep_tagged == set(_numbers(seeded).values())


def test_without_a_broker_client_no_role_is_taken(seeded):
    result = read_accounts(seeded, sts=None, audit=AuditLog(lambda: NOW), now=lambda: NOW, cloud_factory=_both())
    assert set(result.failed.values()) == {"OrgAwsError"} and _numbers(seeded) == {}


def test_an_empty_result_holds_nothing():
    assert DailyRead().complete and DailyRead().leave_out == frozenset() == DailyRead().keep_tagged
