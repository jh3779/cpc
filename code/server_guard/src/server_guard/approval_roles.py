"""삭제의 2차 승인을 누가 할 수 있는지 판정하는 순수 정책(WBS 5.1, 모의까지) — 요청자≠승인자, 1인 팀만 본인 승인.

설계: `docs/02_technical-design/모듈-지도-설계안-20261210.md` 3-3절(D-108 ⑮~⑲, 11차 ㊶)과 D-119 ③④.
이 모듈은 **어디에도 연결되지 않은 판정 함수**다 — 로그인·Discord·웹 서버가 이 함수를 부르도록 잇는 일은 뒤 단계 ⬜.
신원은 로그인 계정 문자열이고 **정규화하지 않는다**(대소문자·공백이 다르면 다른 사람, 빈 값은 모름).

판정 규칙(위에서 아래로, 먼저 맞는 것):
1. 요청자·승인자 중 하나라도 모르면(빈 값) 보류 `identity_unknown`.
2. 승인자가 Discord를 연결하지 않았으면 보류 `discord_not_linked`(D-119 ④: 모든 모드에서 승인 불가, 연결 안내).
3. 팀원 명단이 비었으면 보류 `roster_empty`.
4. 팀원이 한 명뿐이면: 요청자·승인자가 모두 그 사람일 때만 승인 — 감사 기록 「본인 승인」(㊶: 판정은 팀원 수). 그 밖은 거부 `not_a_member`.
5. 팀원이 둘 이상이면: 요청자가 팀원이 아니면 거부 `requester_not_a_member`, 요청자 본인의 승인은 거부 `self_approval`.
6. 요청자가 **유일한 승인자**이면 요청자가 아닌 **관리자**만 결정한다 — 관리자면 승인(「관리자 결정」), 아니면 거부 `not_independent_decider`.
   요청자 말고 팀원인 관리자가 없어서 독립된 결정자가 없으면 보류 `no_independent_decider`(2차 승인 대기, 세부는 팀 논의 ⬜).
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
    if not roster.members:
        return _hold("roster_empty")
    if len(roster.members) == 1:
        sole = next(iter(roster.members))
        if requester == sole and approver == sole:
            return RoleDecision("approve", "self_approval_sole_member", "본인 승인")
        return _deny("not_a_member")
    if requester not in roster.members:
        return _deny("requester_not_a_member")
    if approver == requester:
        return _deny("self_approval")
    if roster.approvers == frozenset({requester}):                 # 요청자가 유일한 승인자 — 관리자가 대신 결정한다
        if approver in roster.admins and approver in roster.members:
            return RoleDecision("approve", "admin_decision", "관리자 결정")
        if not ((roster.admins & roster.members) - {requester}):
            return _hold("no_independent_decider")
        return _deny("not_independent_decider")
    if approver in roster.approvers and approver in roster.members:
        return RoleDecision("approve", "approved", "승인")
    return _deny("not_approver")
