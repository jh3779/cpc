"""기관 AWS 연결 점검의 서비스 층(WBS 1.1.2의 첫 조각, D-137). 저장 방식과 웹 경로에 묶지 않는다.

connect_check(org_ref, account_id, *, accounts, owners, sts, broker_principal_arn, session_name, region, ...) -> ConnectionCheck

순서: 그 기관의 연결 기록 조회 → 그 기관에 발급한 owner ID 조회 → 연결 기록 다시 조회(그사이 끊겼는지) → `org_aws.check_connection`(읽기 역할만 맡는다).
조회 중 하나라도 실패하면 STS를 부르지 않는다. 조회 실패를 빈 집합(첫 연결)으로 바꾸지 않는다.

부르는 쪽의 책임: 요청한 사람이 `org_ref` 기관에 속하고 연결을 점검할 권한이 있는지는 여기서 확인하지 않는다.
"""
from __future__ import annotations

from collections.abc import Callable
from typing import Any, Protocol

from .org_aws import CloudAccountStore, ConnectionCheck, OrgAwsError, OrgCloudAccount, check_connection


class OwnerIdDirectory(Protocol):
    """서비스가 기관에 발급한 owner ID를 주는 쪽의 약속. 공용 DB 구현은 `org_registration_server.SharedOwnerIds`다."""

    def issued_owner_ids(self, org_ref: str) -> frozenset[str]:
        """그 기관에 발급한 ID 전부. 첫 연결이면 빈 집합, **읽지 못하면 예외**다."""


def connect_check(org_ref: str, account_id: str, *, accounts: CloudAccountStore, owners: OwnerIdDirectory, sts: Any,
                  broker_principal_arn: str, session_name: str, region: str,
                  iam_factory: Callable[..., Any] | None = None,
                  tagging_factory: Callable[..., Any] | None = None) -> ConnectionCheck:
    account = _resolve(accounts, org_ref, account_id)
    if account.org_ref != org_ref or account.account_id != account_id:
        raise OrgAwsError("이 기관에 연결된 계정이 아니다")     # 저장 구현이 약속을 어겨도 다른 연결로 점검하지 않는다
    try:
        issued = owners.issued_owner_ids(org_ref)
    except Exception:
        raise OrgAwsError("발급 owner ID를 읽지 못해 점검을 시작하지 않았다") from None
    if _resolve(accounts, org_ref, account_id) != account:
        raise OrgAwsError("그사이 연결이 바뀌었다 — 다시 시도한다")
    return check_connection(account, sts=sts, broker_principal_arn=broker_principal_arn, session_name=session_name,
                            region=region, iam_factory=iam_factory, tagging_factory=tagging_factory,
                            issued_owner_ids=issued)


def _resolve(accounts: CloudAccountStore, org_ref: str, account_id: str) -> OrgCloudAccount:
    try:
        return accounts.resolve(org_ref, account_id)
    except OrgAwsError:
        raise
    except Exception:                                    # 저장소의 오류 문구에는 계정 번호가 섞일 수 있어 잇지 않는다
        raise OrgAwsError("연결 기록을 읽지 못해 점검을 시작하지 않았다") from None
