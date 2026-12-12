"""Discord 2차 승인 버튼 누름 검사(설계 「Discord 봇 설계」 5-2절, PR #329) — 네트워크를 쓰지 않는 순수 로직.

버튼을 올릴 때 선택마다 **추측할 수 없는 일회용 값**(custom_id)을 만들어 「대기 표」에 적고,
누름이 들어오면 아래 순서로만 판단한다. Gateway 연결·메시지 올리기는 이 모듈 밖에서 한다.

1. custom_id 모양 — 정해진 모양이 아니면 거절(`bad_custom_id`)
2. 대기 표 조회 — 없는 값이면 거절(`unknown_button`). 요청 ID·선택은 custom_id가 아니라 **대기 표에서** 읽는다
3. 누른 사람 — 현재 승인자 목록에 있어야 하며, 요청자 본인은 승인자가 한 명일 때만 답할 수 있다
4. 만료와 누름 시각 — 만료된 요청 또는 3초가 지난 상호작용은 거절
5. 기록 — 같은 사람의 같은 선택은 한 번만(`duplicate`)

응답은 항상 첫 유효 누름으로 확정하고, 그 뒤 다른 누름은 거절한다(`already_decided`).
어떤 경우에도 거절·무응답·만료는 승인으로 읽히지 않는다.
"""
from __future__ import annotations

import re
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Iterable, Mapping

CUSTOM_ID_MAX = 100                                  # Discord 버튼 custom_id 길이 한도
EPHEMERAL = 1 << 6                                   # 메시지 플래그: 누른 사람에게만 보임
SNOWFLAKE = re.compile(r"^\d{15,20}$")               # discord_channel.SNOWFLAKE와 같은 모양
_PREFIX = "cpc:v1:"
_CUSTOM_ID = re.compile(r"^cpc:v1:[A-Za-z0-9_\-]{22}$")   # secrets.token_urlsafe(16) = 22자
_DISCORD_EPOCH = datetime(2015, 1, 1, tzinfo=timezone.utc)
_REPLY_WINDOW = timedelta(seconds=3)
CHOICES = ("approve", "hold", "deny")

_REFUSAL_KO = {
    "bad_custom_id": "알 수 없는 버튼입니다.",
    "unknown_button": "알 수 없는 버튼입니다. 이미 지난 요청일 수 있습니다.",
    "not_allowed": "이 요청에 답할 수 있는 사람으로 등록되어 있지 않습니다.",
    "stale_interaction": "버튼 응답 시간이 지났습니다. 다시 눌러 주세요.",
    "expired": "답할 수 있는 시간이 지났습니다.",
    "already_decided": "이미 결정된 요청입니다.",
}


@dataclass(frozen=True)
class ClickResult:
    accepted: bool
    reason: str                                      # "recorded" · "duplicate" 또는 거절 이유
    request_id: str | None = None
    decision: str | None = None
    self_approval: bool = False


@dataclass
class _Button:
    request_id: str
    choice: str


@dataclass
class _Pending:
    expires_at: datetime
    requester_id: str
    first: ClickResult | None = None
    responder_id: str | None = None
    responder_name: str | None = None


class ButtonDesk:
    """메모리에 둔 2차 승인 대기 표.

    호출 측은 요청자의 연결된 Discord ID와 검증된 상호작용의 ID를 전달한다.
    approvers는 누를 때마다 현재 승인자의 Discord ID와 표시 이름을 돌려준다.
    """

    def __init__(self, bot_user_id: str, approvers: Callable[[], Mapping[str, str]],
                 now: Callable[[], datetime]) -> None:
        if not SNOWFLAKE.fullmatch(bot_user_id):
            raise ValueError("봇 ID는 Discord 숫자 ID여야 합니다")
        self.bot_user_id, self._approvers, self.now = bot_user_id, approvers, now
        self._current_approvers()
        self._buttons: dict[str, _Button] = {}
        self._pending: dict[str, _Pending] = {}
        self.notes: list[str] = []

    def _current_approvers(self) -> dict[str, str]:
        names = dict(self._approvers())
        if self.bot_user_id in names or any(not SNOWFLAKE.fullmatch(uid) for uid in names):
            raise ValueError("승인자는 봇을 제외한 Discord 숫자 ID여야 합니다")
        return names

    # -- 올리기 --
    def register(self, request_id: str, choices: Iterable[str], *, requester_id: str,
                 expires_at: datetime) -> dict[str, str]:
        """요청 하나의 버튼들을 대기 표에 적고 {선택: custom_id}를 돌려준다."""
        if not SNOWFLAKE.fullmatch(requester_id) or requester_id == self.bot_user_id:
            raise ValueError("요청자는 연결된 Discord 사용자여야 합니다")
        choices = tuple(choices)
        if not choices or any(c not in CHOICES for c in choices) or len(set(choices)) != len(choices):
            raise ValueError("선택은 approve·hold·deny 중에서 겹치지 않게 골라야 합니다")
        if expires_at <= self.now():
            raise ValueError("이미 만료된 요청은 올릴 수 없습니다")
        if request_id in self._pending:
            raise ValueError("이미 올린 요청입니다")
        self._pending[request_id] = _Pending(expires_at, requester_id)
        out: dict[str, str] = {}
        for c in choices:
            cid = _PREFIX + secrets.token_urlsafe(16)
            while cid in self._buttons:              # 128비트라 사실상 일어나지 않지만, 겹치면 다른 요청을 가리키게 된다
                cid = _PREFIX + secrets.token_urlsafe(16)
            self._buttons[cid] = _Button(request_id, c)
            out[c] = cid
        return out

    # -- 누름 --
    def click(self, custom_id: Any, user_id: Any, *, interaction_id: str) -> ClickResult:
        if not isinstance(custom_id, str) or len(custom_id) > CUSTOM_ID_MAX or not _CUSTOM_ID.match(custom_id):
            return self._refuse("-", "bad_custom_id")
        btn = self._buttons.get(custom_id)
        if btn is None:
            return self._refuse("-", "unknown_button")
        rid = btn.request_id
        p = self._pending[rid]
        uid = user_id if isinstance(user_id, str) else ""
        names = self._current_approvers()
        if uid not in names or (uid == p.requester_id and len(names) != 1):
            return self._refuse(rid, "not_allowed")
        now = self.now()
        if now >= p.expires_at:
            return self._refuse(rid, "expired")
        if not isinstance(interaction_id, str) or not SNOWFLAKE.fullmatch(interaction_id):
            return self._refuse(rid, "stale_interaction")
        snowflake = int(interaction_id)
        if snowflake >= 1 << 64:
            return self._refuse(rid, "stale_interaction")
        created_at = _DISCORD_EPOCH + timedelta(milliseconds=snowflake >> 22)
        if not timedelta(0) <= now - created_at < _REPLY_WINDOW:
            return self._refuse(rid, "stale_interaction")
        if p.first is not None:
            if p.responder_id == uid and p.first.decision == btn.choice:
                return ClickResult(True, "duplicate", rid, btn.choice)
            return self._refuse(rid, "already_decided")
        self_approval = uid == p.requester_id and btn.choice == "approve"
        p.first = ClickResult(True, "recorded", rid, btn.choice, self_approval)
        p.responder_id, p.responder_name = uid, names[uid]
        return p.first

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
        assert p.first.decision is not None and p.responder_name is not None
        return p.first.decision, p.responder_name


def interaction_reply(result: ClickResult) -> dict[str, Any]:
    """3초 안에 보낼 첫 답의 본문. 거절·중복은 누른 사람에게만, 처음 받은 누름은 메시지를 고치고 버튼을 제거한다."""
    no_ping = {"parse": []}
    if result.accepted and result.reason == "recorded":
        return {"type": 7, "data": {"content": "답을 받았습니다 — 처리 중", "allowed_mentions": no_ping, "components": []}}
    text = "이미 받은 답입니다." if result.accepted else _REFUSAL_KO.get(result.reason, "처리할 수 없는 버튼입니다.")
    return {"type": 4, "data": {"content": text, "flags": EPHEMERAL, "allowed_mentions": no_ping}}
