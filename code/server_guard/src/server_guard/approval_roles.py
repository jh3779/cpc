"""삭제의 2차 승인을 누가 할 수 있는지 판정하는 순수 정책(WBS 5.1, 모의까지) — 요청자≠승인자, 1인 팀만 본인 승인.

설계: `docs/02_technical-design/모듈-지도-설계안-20261210.md` 3-3절(D-108 ⑮~⑲, 11차 ㊶)과 D-119 ③④.
Discord 버튼 검사와 역할 판정을 공유한다. 로그인·Discord Gateway·웹 서버와의 연결은 뒤 단계에서 다룬다.
`decide_second_approval()`는 **로그인을 켠 웹 서비스 전용**이다(D-119 ④의 적용 범위). 로그인을 끈 로컬 서버는 Discord 연결 정보가 없어 이 함수로 승인하면 늘 보류되므로 호출하지 않는다.
신원은 로그인 계정 문자열이고 **정규화하지 않는다**(대소문자·공백이 다르면 다른 사람, 빈 값은 모름).

판정 규칙(위에서 아래로, 먼저 맞는 것):
1. 요청자·승인자 중 하나라도 모르면(빈 값) 보류 `identity_unknown`.
2. 승인자가 Discord를 연결하지 않았으면 보류 `discord_not_linked`(D-119 ④: 모든 모드에서 승인 불가, 연결 안내).
3. 팀원 명단이 비었으면 보류 `roster_empty`. 승인자 목록은 팀원만 센다(팀을 떠난 사람이 목록에 남아 있어도 승인자가 아니다).
4. 팀원이 한 명뿐이면: 그 사람이 승인자 목록에 없으면 보류 `approver_not_designated`, 요청자·승인자가 모두 그 사람일 때만 승인 — 감사 기록 「본인 승인」(㊶: 판정은 팀원 수). 그 밖은 거부 `not_a_member`.
5. 팀원이 둘 이상이면 요청자가 팀원이 아닐 때 거부 `requester_not_a_member`.
6. 요청자가 **유일한 승인자**이면 요청자가 아닌 **관리자(팀원)**만 결정한다 — 관리자면 승인(「관리자 결정」).
   요청자 말고 팀원인 관리자가 없어 독립된 결정자가 없으면 **누가 눌러도** 보류 `no_independent_decider`(2차 승인 대기, 세부는 팀 논의 ⬜). 결정자는 있는데 다른 사람이 누르면 거부 `not_independent_decider`(요청자 본인이면 `self_approval`).
6-1. 그 밖에 요청자 본인의 승인은 거부 `self_approval`.
7. 그 밖에는 승인자 목록에 든 사람만 승인한다(`not_approver`로 거부). 승인 — 감사 기록 「승인」.
"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass


@dataclass(frozen=True)
class Roster:
    """팀 명단. 승인자·관리자 목록은 웹 로그인 허용 목록과 나뉜 설정값이다(설계안 3-3절)."""
    members: frozenset[str]
    approvers: frozenset[str] = frozenset()
    admins: frozenset[str] = frozenset()


@dataclass(frozen=True)
class RoleDecision:
    outcome: str                  # "approve" | "hold" | "deny"
    code: str
    audit: str | None = None      # 승인일 때만: "본인 승인" | "관리자 결정" | "승인"


def _hold(code: str) -> RoleDecision:
    return RoleDecision("hold", code)


def _deny(code: str) -> RoleDecision:
    return RoleDecision("deny", code)


def decide_second_approval(roster: Roster, requester: str, approver: str, discord_linked: Callable[[str], bool]) -> RoleDecision:
    """`approver`가 `requester`의 삭제 요청을 2차 승인해도 되는지. 읽는 도중 어떤 예외든 보류로 닫는다(지우지 않는다)."""
    if not isinstance(requester, str) or not isinstance(approver, str) or not requester or not approver:
        return _hold("identity_unknown")
    try:
        linked = discord_linked(approver) is True
    except Exception:                                              # noqa: BLE001 — 연결 여부를 읽지 못한 모든 이유는 보류다
        return _hold("discord_unreadable")
    if not linked:
        return _hold("discord_not_linked")
    return decide_roster_approval(roster, requester, approver)


def decide_roster_approval(roster: Roster, requester: str, approver: str) -> RoleDecision:
    """신원과 Discord 연결을 호출 측에서 확인한 뒤 팀 명단으로 응답 권한을 판정한다."""
    if not roster.members:
        return _hold("roster_empty")
    approvers = roster.approvers & roster.members                  # 팀을 떠난 사람이 목록에 남아 있어도 세지 않는다
    if len(roster.members) == 1:
        sole = next(iter(roster.members))
        if sole not in approvers:                                  # 승인자로 지정되지 않은 한 명짜리 팀은 사람이 정리한다
            return _hold("approver_not_designated")
        if requester == sole and approver == sole:
            return RoleDecision("approve", "self_approval_sole_member", "본인 승인")
        return _deny("not_a_member")
    if requester not in roster.members:
        return _deny("requester_not_a_member")
    if approvers == frozenset({requester}):                        # 요청자가 유일한 승인자 — 요청자가 아닌 관리자(팀원)가 대신 결정한다
        deciders = (roster.admins & roster.members) - {requester}
        if approver in deciders:
            return RoleDecision("approve", "admin_decision", "관리자 결정")
        if not deciders:                                           # 누가 눌러도 독립된 결정자가 없다 — 거부로 끝내지 않고 2차 승인 대기
            return _hold("no_independent_decider")
        return _deny("self_approval" if approver == requester else "not_independent_decider")
    if approver == requester:
        return _deny("self_approval")
    if approver in approvers:
        return RoleDecision("approve", "approved", "승인")
    return _deny("not_approver")
