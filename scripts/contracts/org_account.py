"""#425의 구현을 가져오지 않고 후보 브랜치에 적용하는 저장소 계약 시험."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from threading import Barrier

import pytest

from server_guard.org_aws import CloudAccountConflict, InMemoryCloudAccountStore, OrgAwsError, assume_org_role
from test_org_aws import _account, FakeSts, ACCT


@pytest.fixture
def store():
    return InMemoryCloudAccountStore()


def test_two_institutions_cannot_register_the_same_account(store):
    barrier = Barrier(2)

    def register(org):
        record = _account(org_ref=org)
        barrier.wait(timeout=5)
        try:
            store.put(record)
        except CloudAccountConflict:
            return False
        return True

    orgs = ["org_7f3a9c21", "org_8f3a9c22"]
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(register, orgs))
    assert sum(results) == 1
    assert store.resolve(orgs[results.index(True)], ACCT).org_ref == orgs[results.index(True)]
    with pytest.raises(OrgAwsError):
        store.resolve(orgs[results.index(False)], ACCT)


def test_other_institution_cannot_reach_sts(store):
    sts = FakeSts()
    store.put(_account())
    with pytest.raises(OrgAwsError):
        account = store.resolve("org_8f3a9c22", ACCT)
        assume_org_role(account, "read", sts=sts, region="ap-northeast-2", session_name="cpc-check")
    assert not sts.calls


def test_read_only_session_must_still_be_current_and_bound(store, monkeypatch):
    from server_guard import org_aws
    monkeypatch.setattr(org_aws.boto3, "Session", lambda **kw: object())
    # 세션 생성도 대역으로 바꿔 실제 자격 탐색을 막는다.
    account = _account()
    store.put(account)
    sts = FakeSts()
    current = store.resolve(account.org_ref, ACCT)
    result = assume_org_role(current, "read", sts=sts, region="ap-northeast-2", session_name="cpc-check")
    assert len(sts.calls) == 1 and not sts.calls[0].get("Tags")
    assert result.expires_at > datetime.now(timezone.utc)
    assert result.role_arn == current.read_role_arn and result.region == "ap-northeast-2"
    assert current.external_id not in repr(result) and ACCT not in repr(result)
