"""기관 조회 요청 한 건의 소속과 연결 세대를 대조한다. 기본 자격 경로는 없다."""
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any


@dataclass(frozen=True)
class ReadBinding:
    member: str = field(repr=False)
    org: str
    membership_version: int
    connection_version: int
    account: Any = field(repr=False)
    regions: frozenset[str]
    template: str


def read_once(expected: ReadBinding, *, region: str, resolve, assume_read, consume, now=None):
    """expected는 서버가 보관한 요청이다. resolve는 현재 활성 소속과 연결만 반환한다."""
    if (not expected.member or not expected.org or expected.org != expected.account.org_ref
            or not region or region not in expected.regions or expected.template != expected.account.template_version
            or any(type(v) is not int or v <= 0 for v in (expected.membership_version, expected.connection_version))):
        raise PermissionError("invalid binding")

    def current():
        return resolve(expected.member, expected.org, expected.account.account_id) == expected

    if not current():
        raise PermissionError("inactive binding")
    session = assume_read(expected.account, region)
    expires = session.expires_at
    if (session.role_arn != expected.account.read_role_arn or session.region != region
            or not isinstance(expires, datetime) or expires.utcoffset() is None or not current()
            or expires <= (now() if now else datetime.now(timezone.utc))):
        raise PermissionError("unusable session")
    return consume(session)
