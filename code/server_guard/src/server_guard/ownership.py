"""삭제 게이트의 소유자 대조 정책(WBS 3.3, 모의까지) — 남의 자원은 지우지 않는다.

`gate.evaluate_delete(..., ownership=OwnershipPolicy(...))`가 승인·범위·태그 지문 검사 **뒤에** 부른다. 넘기지 않으면 검사하지 않는다(기본 꺼짐).
- 요청자의 계정 또는 팀이 자원을 만든 사람과 같으면 통과한다. 같은 팀 안의 요청은 거부하지 않는다(D-108 ⑯: 알림만 — 알림은 이 모듈이 하지 않는다).
- 계정이 다르고 **두 팀이 모두 확인되며 서로 다르면** 거부(`owner_mismatch`).
- 계정이 다르고 **팀을 모르면**(한쪽이라도 기록이 없거나 빈 값) 거부가 아니라 **보류**(`owner_team_unknown`) — 팀을 모르는 것과 팀이 다르다고 확인한 것은 다르다.
- 요청자나 만든 사람을 알 수 없으면 거부가 아니라 **보류**한다(`requester_unknown`·`owner_unknown`·`owner_unreadable`) — 사람이 결정한다.
신원은 로그인 계정 기록이다(`owner_of`가 읽는다). 태그에 사람이 적은 글자는 신원이 아니다.
**`owner_of`가 돌려주는 사람 = 그 계획을 만든 사람**이다. `plan_owners`는 로그인 계정(GitHub ID)과 시각을 기록하고, **만들 당시의 팀은 공용 DB에 회원 번호를 함께 적은 계획에만 있다**(`plan_owner_store.py`) — 회원 번호를 넘기는 쪽과 팀을 읽어 여기에 주는 쪽은 미구현이다 ⬜(팀을 알 수 없으면 거부하지 않고 `owner_team_unknown`으로 보류한다). 자원을 실제로 가진 사람이 계획 작성자와 다를 수 있지만(A·B 사례) 그 사람을 따로 기록하는 필드는 이 모듈이 정하지 않는다 — 소유자 결정 2026-12-17(목): 지금 구조를 유지하고 자원 소유자 필드는 나중에 더한다(미구현 ⬜). 문자열은 **정규화하지 않는다**(대소문자·공백이 다르면 다른 사람, 빈 값은 모름).
"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from .gate import Decision, Verdict


@dataclass(frozen=True)
class Requester:
    """요청자 또는 만든 사람의 신원. `account`는 로그인 계정, `team`은 소속 팀(없으면 None)."""
    account: str
    team: str | None = None


def _hold(code: str) -> Decision:
    return Decision(Verdict.HOLD, code, (code,))


class OwnershipPolicy:
    def __init__(self, requester: Requester, owner_of: Callable[[Any], Requester | None]) -> None:
        self.requester, self.owner_of = requester, owner_of

    def __call__(self, res: Any) -> Decision | None:
        """통과하면 None, 아니면 판정(DENY 또는 HOLD). 읽는 도중 어떤 예외든 보류로 닫는다."""
        me = self.requester
        if not me.account:
            return _hold("requester_unknown")
        try:
            owner = self.owner_of(res)
        except Exception:                                          # noqa: BLE001 — 기록을 읽지 못한 모든 이유는 보류다(지우지 않는다)
            return _hold("owner_unreadable")
        if owner is None or not owner.account:
            return _hold("owner_unknown")
        if owner.account == me.account:
            return None
        if not me.team or not owner.team:                          # 팀을 모르면 「다른 팀」으로 확인된 것이 아니다 — 거부하지 않고 사람이 본다
            return _hold("owner_team_unknown")
        if me.team == owner.team:
            return None
        return Decision(Verdict.DENY, "owner_mismatch", ("owner_mismatch",))
