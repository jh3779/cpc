"""기관 AWS 연결 점검의 서비스 층. 실제 AWS·네트워크를 쓰지 않는다."""
from __future__ import annotations

from datetime import datetime, timezone

import pytest
from botocore.exceptions import ClientError

from server_guard import org_connect
from server_guard.org_aws import ConnectionCheck, InMemoryCloudAccountStore, OrgAwsError, OrgCloudAccount

ORG_A, ORG_B = "org_aaaa1111", "org_bbbb2222"
ACCT_A, ACCT_B = "111122223333", "444455556666"
BROKER = f"arn:aws:iam::{ACCT_A}:role/broker"


def _account(org: str, number: str, external_id: str) -> OrgCloudAccount:
    return OrgCloudAccount(org_ref=org, account_id=number, tag_prefix="cpc-", external_id=external_id,
                           read_role_arn=f"arn:aws:iam::{number}:role/cpc-read",
                           delete_role_arn=f"arn:aws:iam::{number}:role/cpc-delete",
                           tag_role_arn=f"arn:aws:iam::{number}:role/cpc-tag", template_version="org-setup-v02")


class Accounts(InMemoryCloudAccountStore):
    def __init__(self) -> None:
        super().__init__()
        self.put(_account(ORG_A, ACCT_A, "Ab3_dEf-ghIjk.LmNoPqRs"))
        self.put(_account(ORG_B, ACCT_B, "Zz9_yXw-vuTsr.QpOnMlKj"))


class Owners:
    def __init__(self, ids=None, error: Exception | None = None) -> None:
        self.ids = {ORG_A: frozenset({"own_aaaa1111"}), ORG_B: frozenset({"own_bbbb2222"})} if ids is None else ids
        self.error, self.asked = error, []

    def issued_owner_ids(self, org_ref: str):
        self.asked.append(org_ref)
        if self.error:
            raise self.error
        return self.ids.get(org_ref, frozenset())


class Sts:
    def __init__(self) -> None:
        self.calls: list[dict] = []

    def assume_role(self, **kwargs):
        self.calls.append(kwargs)
        raise ClientError({"Error": {"Code": "AccessDenied", "Message": "x"}}, "AssumeRole")


def _check(org=ORG_A, number=ACCT_A, *, accounts=None, owners=None, sts=None):
    sts = sts or Sts()
    return org_connect.connect_check(org, number, accounts=accounts or Accounts(), owners=owners or Owners(), sts=sts,
                                     broker_principal_arn=BROKER, session_name="connect-check", region="ap-southeast-2"), sts


def _spy(monkeypatch) -> list[tuple]:
    seen: list[tuple] = []

    def fake(account, **kwargs):
        seen.append((account, kwargs))
        return ConnectionCheck((), ())

    monkeypatch.setattr(org_connect, "check_connection", fake)
    return seen


def test_each_org_is_checked_with_its_own_link_and_owner_ids(monkeypatch):
    seen = _spy(monkeypatch)
    _check(ORG_A, ACCT_A)
    _check(ORG_B, ACCT_B)
    assert [(a.org_ref, a.account_id, k["issued_owner_ids"]) for a, k in seen] == [
        (ORG_A, ACCT_A, frozenset({"own_aaaa1111"})), (ORG_B, ACCT_B, frozenset({"own_bbbb2222"}))]


def test_another_orgs_account_is_refused_before_any_lookup():
    owners, sts = Owners(), Sts()
    with pytest.raises(OrgAwsError) as error:
        _check(ORG_A, ACCT_B, owners=owners, sts=sts)
    assert not owners.asked and not sts.calls and ACCT_B not in str(error.value)


def test_a_store_that_returns_the_wrong_link_is_refused():
    class Broken(Accounts):
        def resolve(self, org_ref, account_id):
            return super().resolve(ORG_B, ACCT_B)

    sts = Sts()
    with pytest.raises(OrgAwsError):
        _check(ORG_A, ACCT_A, accounts=Broken(), sts=sts)
    assert not sts.calls


@pytest.mark.parametrize("owners", [Owners(error=RuntimeError(f"db down for {ACCT_A}")), Owners(ids={ORG_A: None}),
                                    Owners(ids={ORG_A: ["own_aaaa1111"]})])
def test_owner_id_lookup_failure_or_wrong_shape_makes_no_sts_call(owners):
    sts = Sts()
    with pytest.raises(OrgAwsError) as error:
        _check(owners=owners, sts=sts)
    assert not sts.calls and ACCT_A not in str(error.value)


def test_store_errors_do_not_carry_their_message():
    class Down(Accounts):
        def resolve(self, org_ref, account_id):
            raise RuntimeError(f"connection refused for {account_id}")

    with pytest.raises(OrgAwsError) as error:
        _check(accounts=Down())
    assert ACCT_A not in str(error.value) and error.value.__cause__ is None and error.value.__suppress_context__


def test_first_link_passes_an_empty_set_and_reaches_the_read_role_only():
    result, sts = _check(owners=Owners(ids={}))
    assert [f.code for f in result.findings] == ["assume_failed"]
    assert [c["RoleArn"].rsplit("/", 1)[-1] for c in sts.calls] == ["cpc-read"]
