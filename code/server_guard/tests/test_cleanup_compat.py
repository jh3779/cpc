"""리뷰 #64(재검토 2-1): 시작 기능이 어댑터에 추가한 `iam:ListRolePolicies` 호출이 **정리용 v03 자격**(그 권한이 없다)의 기존 동작을 깨면 안 된다.
- 정리 쪽(`get`·게이트·근거 재검증): 인라인 정책 목록을 못 읽어도 역할 정보를 그대로 돌려주고 삭제 판정이 이어진다.
- 시작 쪽(생성 뒤 재확인): 인라인 정책을 확인하지 못했으면 정상 생성으로 판정하지 않는다(`post_check_unavailable`).
moto는 권한을 검사하지 않으므로 거부는 호출 실패를 주입해 흉내 낸다. 실제 AWS에서는 확인하지 않았다 ⬜."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from botocore.exceptions import ClientError
from moto import mock_aws

from server_guard.backup import BackupVerifier
from server_guard.detectors import check_evidence
from server_guard.gate import Approval, Ledger, Verdict, evaluate_delete
from server_guard.provision import SSM_POLICY_ARN, _post_check
from test_boto3_access_resources import IamWithManagedPolicies, ROLE, spec
from test_contract_l0_vs_l1 import MotoBackend


@pytest.fixture
def b(monkeypatch):
    for k, v in {"AWS_ACCESS_KEY_ID": "testing", "AWS_SECRET_ACCESS_KEY": "testing", "AWS_SESSION_TOKEN": "testing",
                 "AWS_DEFAULT_REGION": "ap-northeast-2", "AWS_CONFIG_FILE": "/nonexistent", "AWS_SHARED_CREDENTIALS_FILE": "/nonexistent"}.items():
        monkeypatch.setenv(k, v)
    with mock_aws():
        yield MotoBackend()


def deny_inline_policy_listing(cloud):
    """정리용 v03 자격처럼 `iam:ListRolePolicies`만 거부한다(나머지 IAM 읽기는 그대로)."""
    inner = cloud.iam

    class Denied:
        def __getattr__(self, n):
            return getattr(inner, n)

        def list_role_policies(self, **kw):
            raise ClientError({"Error": {"Code": "AccessDenied", "Message": "not allowed"}}, "ListRolePolicies")
    cloud.iam = Denied()


def make_cleanup_role(b):
    b.role("sg-cleanup-demo-role", {"env": "test", "created-by": "agent"})
    return "sg-cleanup-demo-role"


def test_get_returns_the_role_even_when_the_inline_policy_listing_is_denied(b):
    rid = make_cleanup_role(b)
    deny_inline_policy_listing(b.cloud)
    role = b.cloud.get(rid)                                                                    # 예전에는 AccessDenied가 그대로 나갔다
    assert role.id == rid and role.tags["env"] == "test" and role.inline_policies is None       # 못 읽은 값은 '알 수 없음'(None)


def test_the_cleanup_gate_still_decides_on_a_role_when_the_inline_policy_listing_is_denied(b):
    rid = make_cleanup_role(b)
    deny_inline_policy_listing(b.cloud)
    b.cloud.function_scope_is_complete = True                                                   # 함수용 역할의 리전 조건(D-101 ④)은 이 시험의 관심사가 아니다
    now = datetime.now(timezone.utc)
    ap = Approval(request_id="req-1", resource_id=rid, action="delete", approver="owner", issued_at=now, expires_at=now + timedelta(hours=1), policy_version="v1")
    d = evaluate_delete(cloud=b.cloud, ledger=Ledger(), verifier=BackupVerifier(b.cloud, lambda: now), approval=ap, resource_id=rid, action="delete", now=now,
                        policy_version="v1", approvers=frozenset({"owner"}), max_backup_age=timedelta(hours=24))
    assert (d.verdict, d.code) == (Verdict.ALLOW, "ok")                                         # 삭제 판정이 예외 없이 이어진다


def test_evidence_recheck_of_a_role_still_works_when_the_inline_policy_listing_is_denied(b):
    rid = make_cleanup_role(b)
    deny_inline_policy_listing(b.cloud)
    ok, matched, mismatched, unverifiable = check_evidence(b.cloud, rid, (("tags.env", "test"),))
    assert (ok, mismatched) == (True, 0), (matched, unverifiable)


def test_the_start_recheck_does_not_pass_a_role_whose_inline_policies_could_not_be_read(b):
    b.cloud.iam = IamWithManagedPolicies(b.cloud.iam)
    s = spec("role", ROLE, trust_service="ec2.amazonaws.com", managed_policy_arns=[SSM_POLICY_ARN])
    b.cloud.create(s)
    assert _post_check(b.cloud, s, ROLE) == []                                                  # 읽을 수 있으면 통과
    deny_inline_policy_listing(b.cloud)
    out = _post_check(b.cloud, s, ROLE)
    assert any(d.startswith("post_check_unavailable:role.inline_policies") for d in out), out    # 못 읽으면 정상으로 보지 않는다
