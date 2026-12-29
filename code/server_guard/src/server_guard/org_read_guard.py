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


def _valid(binding):
    return (type(binding) is ReadBinding
            and all(type(v) is str and v.strip() for v in (binding.member, binding.org, binding.template))
            and type(binding.regions) is frozenset
            and all(type(v) is int and v > 0 for v in (binding.membership_version, binding.connection_version)))


def _require_binding(expected, resolve):
    try:
        actual = resolve(expected.member, expected.org, expected.account.account_id)
    except Exception:
        raise PermissionError("binding unavailable") from None
    if not _valid(actual) or actual != expected:
        raise PermissionError("inactive binding")


def require_consistent(expected, region):
    """요청에 묶인 값끼리 맞는지 본다(기관·계정·리전·템플릿). 권한 원본은 부르지 않는다."""
    if (not _valid(expected) or expected.org != expected.account.org_ref
            or not region or region not in expected.regions or expected.template != expected.account.template_version):
        raise PermissionError("invalid binding")


def require_session(expected, resolve, session, *, region, role_arn, now=None):
    """지금도 유효한 연결이고, 세션이 그 연결의 `role_arn` 역할이며 만료 전인지 본다."""
    _require_binding(expected, resolve)
    expires = session.expires_at
    if (session.role_arn != role_arn or session.region != region
            or not isinstance(expires, datetime) or expires.utcoffset() is None
            or expires <= (now() if now else datetime.now(timezone.utc))):
        raise PermissionError("unusable session")


def _require_session(expected, resolve, session, region, now):
    require_session(expected, resolve, session, region=region, role_arn=expected.account.read_role_arn, now=now)


def read_once(expected: ReadBinding, *, region: str, resolve, assume_read, consume, now=None):
    """consume은 외부에 전송하지 않고 한 페이지의 평가가 끝난 결과만 반환한다."""
    require_consistent(expected, region)
    _require_binding(expected, resolve)
    session = assume_read(expected.account, region)
    _require_session(expected, resolve, session, region, now)
    result = consume(session)
    _require_session(expected, resolve, session, region, now)
    return result


def read_plan_pages(expected: ReadBinding, *, plan_id: str, region: str, resolve_plan, sts,
                    session_name: str, fetch_page, page_limit: int, publication, deliver, now=None):
    """기관·계획 권한 원본과 읽기 브로커를 주입한다. 완료 전에는 어떤 페이지도 넘기지 않는다.

    resolve_plan(member, org, account_id, plan_id)은 활성 권한과 연결을 함께 대조한다.
    fetch_page는 해당 계획으로 필터링한 불변 응답 행 묶음과 다음 커서를 돌려준다.
    조회 결과를 직접 반환하지 않는다. 임대와 전달 함수는 첫 역할 발급 전부터 필수다.
    publication(expected, plan_id)은 회수와 같은 권한 원본의 읽기 임대다.
    deliver(rows)는 임대 안에서 동기적으로 응답을 확정하고 전송 결과를 반환한다.
    """
    from .org_aws import assume_org_role

    if not callable(publication) or not callable(deliver):
        raise ValueError("publication and deliver must be callable")
    if type(plan_id) is not str or not plan_id.strip() or type(page_limit) is not int or page_limit < 1:
        raise PermissionError("invalid plan query")

    def resolve(member, org, account_id):
        return resolve_plan(member, org, account_id, plan_id)

    def issue(account, target):
        return assume_org_role(account, "read", sts=sts, session_name=session_name, region=target)

    rows, seen, cursor = [], set(), None
    for _ in range(page_limit):
        def consume(session):
            page, next_cursor = fetch_page(session, plan_id, cursor)
            return tuple(page), next_cursor, session

        page, cursor, session = read_once(expected, region=region, resolve=resolve, assume_read=issue,
                                          consume=consume, now=now)
        rows.extend(page)
        if cursor is None:
            result = tuple(rows)
            with publication(expected, plan_id):
                _require_session(expected, resolve, session, region, now)
                return deliver(result)
            raise PermissionError("publication interrupted")
        if type(cursor) is not str or not cursor or cursor in seen:
            raise PermissionError("invalid pagination")
        seen.add(cursor)
    raise PermissionError("page limit reached")
