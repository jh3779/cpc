"""S06 대역 전용. 임시 세션 생성 시도 횟수만 관측한다."""
from datetime import datetime, timedelta, timezone

import pytest

from server_guard import org_aws as org
from test_org_aws import ACCT, OTHER, FakeSts, _account


@pytest.fixture
def calls(monkeypatch):
    created = []

    def fake_session(**kwargs):
        created.append(True)
        return object()

    monkeypatch.setattr(org.boto3, "Session", fake_session)
    return created


def read(record, sts):
    return org.assume_org_role(record, "read", sts=sts, region="ap-northeast-2",
                               session_name="cpc-check")


@pytest.mark.parametrize("field", ["org", "account", "role"])
def test_bad_binding_never_calls_sts(field, calls):
    sts = FakeSts()
    store = org.InMemoryCloudAccountStore()
    record = _account()
    store.put(record)
    with pytest.raises(org.OrgAwsError):
        if field == "role":
            target = _account(read_role_arn=record.tag_role_arn)
        else:
            target = store.resolve("org_8f3a9c22" if field == "org" else record.org_ref,
                                   OTHER if field == "account" else ACCT)
        read(target, sts)
    assert len(sts.calls) == 0 and len(calls) == 0


@pytest.mark.parametrize("field", ["account", "role"])
def test_wrong_response_never_builds_session(field, calls):
    account = OTHER if field == "account" else ACCT
    role = "cpc-tag" if field == "role" else "cpc-read"
    sts = FakeSts(assumed_arn=f"arn:aws:sts::{account}:assumed-role/{role}/cpc-check")
    with pytest.raises(org.OrgAwsError):
        read(_account(), sts)
    assert len(sts.calls) == 1 and len(calls) == 0


@pytest.mark.parametrize("kind", ["current", "missing", "past", "naive"])
def test_expiry_before_session_construction(kind, calls):
    class ClockSts(FakeSts):
        def assume_role(self, **kwargs):
            result = super().assume_role(**kwargs)
            credentials = result["Credentials"]
            now = datetime.now(timezone.utc)
            if kind == "missing":
                credentials.pop("Expiration")
            elif kind == "past":
                credentials["Expiration"] = now - timedelta(minutes=1)
            elif kind == "naive":
                credentials["Expiration"] = now.replace(tzinfo=None) + timedelta(minutes=5)
            else:
                credentials["Expiration"] = now + timedelta(minutes=5)
            return result

    sts = ClockSts()
    try:
        read(_account(), sts)
    except org.OrgAwsError:
        rejected = True
    else:
        rejected = False
    assert len(sts.calls) == 1
    assert len(calls) == int(kind == "current")
    assert rejected == (kind != "current")
