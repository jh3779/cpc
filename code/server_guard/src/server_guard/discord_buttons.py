"""Discord 버튼 누름 검사(설계 「Discord 봇 설계」 5-2절, PR #329) — 네트워크를 쓰지 않는 순수 로직.

버튼을 올릴 때 선택마다 **추측할 수 없는 일회용 값**(custom_id)을 만들어 「대기 표」에 적고,
누름이 들어오면 아래 순서로만 판단한다. Gateway 연결·메시지 올리기는 이 모듈 밖에서 한다.

1. custom_id 모양 — 정해진 모양이 아니면 거절(`bad_custom_id`)
2. 대기 표 조회 — 없는 값이면 거절(`unknown_button`). 요청 ID·선택은 custom_id가 아니라 **대기 표에서** 읽는다
3. 누른 사람 — Discord 숫자 ID가 허용 목록에 있어야 한다(`not_allowed`). 봇 자신은 허용 목록에 넣을 수 없다
4. 만료 — 서버 시계로 만료 시각 이후면 거절(`expired`)
5. 기록 — 같은 사람의 같은 선택은 한 번만(`duplicate`)

응답 모양(설계 5-3절)은 `jh3779` 판정 전이라 **기본은 지금 반응 방식과 같다**: 서로 다른 결정이 있으면 보류.
`first_click_closes=True`이면 첫 유효 누름으로 확정하고 그 뒤 누름은 거절한다(`already_decided`).
어떤 경우에도 거절·무응답·만료는 승인으로 읽히지 않는다.
"""
from __future__ import annotations

import re
import secrets
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Callable, Iterable, Mapping

CUSTOM_ID_MAX = 100                                  # Discord 버튼 custom_id 길이 한도
EPHEMERAL = 1 << 6                                   # 메시지 플래그: 누른 사람에게만 보임
SNOWFLAKE = re.compile(r"^\d{15,20}$")               # discord_channel.SNOWFLAKE와 같은 모양
_PREFIX = "cpc:v1:"
_CUSTOM_ID = re.compile(r"^cpc:v1:[A-Za-z0-9_\-]{22}$")   # secrets.token_urlsafe(16) = 22자
CHOICES = ("approve", "hold", "deny")

_REFUSAL_KO = {
    "bad_custom_id": "알 수 없는 버튼입니다.",
    "unknown_button": "알 수 없는 버튼입니다. 이미 지난 요청일 수 있습니다.",
    "not_allowed": "이 요청에 답할 수 있는 사람으로 등록되어 있지 않습니다.",
    "expired": "답할 수 있는 시간이 지났습니다.",
    "already_decided": "이미 결정된 요청입니다.",
}


@dataclass(frozen=True)
class ClickResult:
    accepted: bool
    reason: str                                      # "recorded" · "duplicate" 또는 거절 이유
    request_id: str | None = None
    decision: str | None = None


@dataclass
class _Button:
    request_id: str
    choice: str


@dataclass
class _Pending:
    expires_at: datetime
    clicks: dict[str, set[str]] = field(default_factory=dict)   # 사용자 ID → 누른 선택들
    first: tuple[str, str] | None = None                       # (선택, 사용자 ID) — 첫 유효 누름


class ButtonDesk:
    """대기 표와 누름 검사. 지금은 메모리에 두고, 저장 위치(공유 저장소)는 설계 10절 6번에서 정한다."""

    def __init__(self, bot_user_id: str, allowlist: Mapping[str, str] | Iterable[str],
                 now: Callable[[], datetime], *, first_click_closes: bool = False) -> None:
        names = dict(allowlist) if isinstance(allowlist, Mapping) else {u: u for u in allowlist}
        if not names:
            raise ValueError("승인자 허용 목록이 비어 있습니다")
        for uid in (bot_user_id, *names):
            if not SNOWFLAKE.match(str(uid)):
                raise ValueError("ID는 Discord 숫자 ID여야 합니다(사용자 이름·별명은 허용 목록에 쓸 수 없습니다)")
        if bot_user_id in names:
            raise ValueError("봇 자신은 승인자가 될 수 없습니다")
        self.bot_user_id, self._names, self.now = bot_user_id, names, now
        self.first_click_closes = first_click_closes
        self._buttons: dict[str, _Button] = {}
        self._pending: dict[str, _Pending] = {}
        self.notes: list[str] = []                   # 진단 기록(custom_id 값·사용자 본문 없음)

    def __repr__(self) -> str:
        return f"ButtonDesk(approvers={len(self._names)}, pending={len(self._pending)})"

    # -- 올리기 --
    def register(self, request_id: str, choices: Iterable[str], *, expires_at: datetime) -> dict[str, str]:
        """요청 하나의 버튼들을 대기 표에 적고 {선택: custom_id}를 돌려준다."""
        choices = tuple(choices)
        if not choices or any(c not in CHOICES for c in choices) or len(set(choices)) != len(choices):
            raise ValueError("선택은 approve·hold·deny 중에서 겹치지 않게 골라야 합니다")
        if expires_at <= self.now():
            raise ValueError("이미 만료된 요청은 올릴 수 없습니다")
        if request_id in self._pending:
            raise ValueError("이미 올린 요청입니다")
        self._pending[request_id] = _Pending(expires_at)
        out: dict[str, str] = {}
        for c in choices:
            cid = _PREFIX + secrets.token_urlsafe(16)
            while cid in self._buttons:              # 128비트라 사실상 일어나지 않지만, 겹치면 다른 요청을 가리키게 된다
                cid = _PREFIX + secrets.token_urlsafe(16)
            self._buttons[cid] = _Button(request_id, c)
            out[c] = cid
        return out

    # -- 누름 --
    def click(self, custom_id: Any, user_id: Any) -> ClickResult:
        if not isinstance(custom_id, str) or len(custom_id) > CUSTOM_ID_MAX or not _CUSTOM_ID.match(custom_id):
            return self._refuse("-", "bad_custom_id")
        btn = self._buttons.get(custom_id)
        if btn is None:
            return self._refuse("-", "unknown_button")
        rid = btn.request_id
        uid = user_id if isinstance(user_id, str) else ""
        if not SNOWFLAKE.match(uid) or uid == self.bot_user_id or uid not in self._names:
            return self._refuse(rid, "not_allowed")
        p = self._pending[rid]
        if self.now() >= p.expires_at:
            return self._refuse(rid, "expired")
        if self.first_click_closes and p.first is not None:
            if p.first == (btn.choice, uid):
                return ClickResult(True, "duplicate", rid, btn.choice)
            return self._refuse(rid, "already_decided")
        mine = p.clicks.setdefault(uid, set())
        if btn.choice in mine:
            return ClickResult(True, "duplicate", rid, btn.choice)
        mine.add(btn.choice)
        if p.first is None:
            p.first = (btn.choice, uid)
        return ClickResult(True, "recorded", rid, btn.choice)

    def _refuse(self, request_id: str, reason: str) -> ClickResult:
        self.notes.append(f"{request_id}: {reason}")
        return ClickResult(False, reason, None if request_id == "-" else request_id)

    # -- Channel 프로토콜의 answer와 같은 모양 --
    def answer(self, request_id: str) -> tuple[str, str] | None:
        p = self._pending.get(request_id)
        if p is None or p.first is None:
            return None
        if self.now() >= p.expires_at:
            return None                              # 만료 뒤에는 응답 없음(discord_channel.answer와 같음)
        if self.first_click_closes:
            choice, uid = p.first
            return choice, self._names[uid]
        decisions = set().union(*p.clicks.values())
        if len(decisions) > 1:
            self.notes.append(f"{request_id}: conflicting_clicks")
            return "hold", self._names[sorted(p.clicks)[0]]
        (decision,) = decisions
        return decision, self._names[sorted(u for u, d in p.clicks.items() if decision in d)[0]]


def interaction_reply(result: ClickResult) -> dict[str, Any]:
    """3초 안에 보낼 첫 답의 본문. 거절·중복은 누른 사람에게만, 처음 받은 누름은 메시지를 고친다(버튼 끄기는 호출하는 쪽)."""
    no_ping = {"parse": []}
    if result.accepted and result.reason == "recorded":
        return {"type": 7, "data": {"content": "답을 받았습니다 — 처리 중", "allowed_mentions": no_ping}}
    text = "이미 받은 답입니다." if result.accepted else _REFUSAL_KO.get(result.reason, "처리할 수 없는 버튼입니다.")
    return {"type": 4, "data": {"content": text, "flags": EPHEMERAL, "allowed_mentions": no_ping}}
