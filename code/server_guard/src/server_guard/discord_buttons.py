"""Discord 2차 승인 버튼 누름 검사(설계 「Discord 봇 설계」 5-2절, PR #329) — 네트워크를 쓰지 않는 순수 로직.

버튼을 올릴 때 선택마다 **추측할 수 없는 일회용 값**(custom_id)을 만들어 「대기 표」에 적고,
누름이 들어오면 아래 순서로만 판단한다. Gateway 연결·메시지 올리기는 이 모듈 밖에서 한다.

1. custom_id 모양 — 정해진 모양이 아니면 거절(`bad_custom_id`)
2. 대기 표 조회 — 없는 값이면 거절(`unknown_button`). 요청 ID·선택은 custom_id가 아니라 **대기 표에서** 읽는다
3. 누른 사람 — 로그인 허용·승인자·관리자 목록의 합집합에서 현재 소속을 확인한 팀원만 센다. 팀원이 한 명인 경우에만 요청자 본인의 응답을 허용한다. 팀원이 둘 이상이고 요청자가 유일한 승인자면 요청자가 아닌 관리자만 그 요청을 결정할 수 있다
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
from threading import Lock
from typing import Any, Callable, Iterable, Mapping

from .approval_roles import Roster, decide_roster_approval

CUSTOM_ID_MAX = 100                                  # Discord 버튼 custom_id 길이 한도
EPHEMERAL = 1 << 6                                   # 메시지 플래그: 누른 사람에게만 보임
SNOWFLAKE = re.compile(r"^\d{15,20}$")               # discord_channel.SNOWFLAKE와 같은 모양
_ACCOUNT_ID = re.compile(r"github:[1-9][0-9]*")           # web_auth의 승인 정책 계정 표현
_PREFIX = "cpc:v1:"
_CUSTOM_ID = re.compile(r"^cpc:v1:[A-Za-z0-9_\-]{22}$")   # secrets.token_urlsafe(16) = 22자
_INVALIDATED_AT = datetime.min.replace(tzinfo=timezone.utc)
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
    manager_decision: bool = False                   # 유일한 승인자가 요청자인 다인 팀에서 관리자 대리 결정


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

    호출 측은 요청자의 CPC 계정 ID(github:<숫자>)와 검증된 Discord 상호작용 ID를 전달한다.
    account_for_discord는 누른 Discord 사용자의 검증된 연결을 CPC 계정 ID로 읽고,
    연결을 확인할 수 없으면 None을 돌려준다. 조회 예외도 승인하지 않는 거절로 돌아간다.
    모든 역할과 소속 명단은 CPC 계정 기준이다. 통합 호출부는 동일한 동기화 수단으로
    등록·클릭·연결 변경을 직렬화한다. 클릭은 연결 조회 전부터 승인 기록 또는 거절 결과가
    확정될 때까지 이 범위를 유지한다. 연결 변경은 해당 계정의 요청을
    expire_requests_for_account()로 만료시킨 뒤 새 연결을 반영할 때까지 같은 범위를 유지한다.
    여러 작업자가 파일 DB를 공유하면 이 동기화도 작업자 간에 공유해야 한다.
    approvers·administrators·login_members·team_members는 누를 때마다 현재 목록을 돌려준다.
    team_members는 Discord를 연결하지 않은 사람도 포함하는 현재 팀 소속 명단이다.
    현직 팀장은 login_members에 없어도 팀원 수에 든다(D-124).
    현재 소속이 확인되지 않은 ID는 세 등록 목록에 남아 있어도 판정에서 제외한다.
    계정·역할 조회는 잠금 밖에서 하고, 대기 표 변경과 첫 응답 확인·기록은 같은 잠금에서 처리한다.
    """

    def __init__(self, bot_user_id: str, approvers: Callable[[], Mapping[str, str]],
                 now: Callable[[], datetime], *, login_members: Callable[[], Iterable[str]],
                 team_members: Callable[[], Iterable[str]],
                 account_for_discord: Callable[[str], str | None],
                 administrators: Callable[[], Mapping[str, str]]) -> None:
        if not SNOWFLAKE.fullmatch(bot_user_id):
            raise ValueError("봇 ID는 Discord 숫자 ID여야 합니다")
        self.bot_user_id, self._approvers, self._login_members = bot_user_id, approvers, login_members
        self._administrators, self._team_members, self.now = administrators, team_members, now
        self._account_for_discord = account_for_discord
        self._current_approvers()
        self._current_login_members()
        self._current_team_members()
        self._current_administrators()
        self._lock = Lock()
        self._buttons: dict[str, _Button] = {}
        self._pending: dict[str, _Pending] = {}
        self.notes: list[str] = []

    def _validate_role_ids(self, ids: Iterable[str], role: str) -> set[str]:
        if isinstance(ids, (str, bytes)):
            raise ValueError(f"{role} 목록은 CPC 계정 ID의 묶음이어야 합니다")
        values = set(ids)
        if any(not isinstance(uid, str) or not _ACCOUNT_ID.fullmatch(uid) for uid in values):
            raise ValueError(f"{role}는 github:<숫자> 형식의 CPC 계정 ID여야 합니다")
        return values

    def _current_approvers(self) -> dict[str, str]:
        names = dict(self._approvers())
        self._validate_role_ids(names, "승인자")
        return names

    def _current_login_members(self) -> set[str]:
        return self._validate_role_ids(self._login_members(), "로그인 허용 목록")

    def _current_team_members(self) -> set[str]:
        return self._validate_role_ids(self._team_members(), "현재 팀원")

    def _responder_account(self, discord_id: Any) -> str | None:
        if not isinstance(discord_id, str) or not SNOWFLAKE.fullmatch(discord_id) or discord_id == self.bot_user_id:
            return None
        try:
            account = self._account_for_discord(discord_id)
        except Exception:  # noqa: BLE001 — 연결 조회 실패는 승인할 수 없다
            return None
        return account if isinstance(account, str) and _ACCOUNT_ID.fullmatch(account) else None

    def _current_administrators(self) -> dict[str, str]:
        names = dict(self._administrators())
        self._validate_role_ids(names, "관리자")
        return names

    # -- 올리기 --
    def register(self, request_id: str, choices: Iterable[str], *, requester_id: str,
                 expires_at: datetime) -> dict[str, str]:
        """요청 하나의 버튼들을 대기 표에 적고 {선택: custom_id}를 돌려준다."""
        if not isinstance(requester_id, str) or not _ACCOUNT_ID.fullmatch(requester_id):
            raise ValueError("요청자는 CPC 계정 ID여야 합니다")
        choices = tuple(choices)
        if not choices or any(c not in CHOICES for c in choices) or len(set(choices)) != len(choices):
            raise ValueError("선택은 approve·hold·deny 중에서 겹치지 않게 골라야 합니다")
        if expires_at <= self.now():
            raise ValueError("이미 만료된 요청은 올릴 수 없습니다")
        with self._lock:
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

    def expire_requests_for_account(self, account_id: str) -> None:
        """연결 변경 전에 이 CPC 계정이 올린 요청과 이미 기록된 응답을 만료시킨다."""
        if not isinstance(account_id, str) or not _ACCOUNT_ID.fullmatch(account_id):
            raise ValueError("CPC 계정 ID가 필요합니다")
        with self._lock:
            for pending in self._pending.values():
                if pending.requester_id == account_id:
                    pending.expires_at = _INVALIDATED_AT

    # -- 누름 --
    def click(self, custom_id: Any, user_id: Any, *, interaction_id: str) -> ClickResult:
        if not isinstance(custom_id, str) or len(custom_id) > CUSTOM_ID_MAX or not _CUSTOM_ID.match(custom_id):
            return self._refuse("-", "bad_custom_id")
        with self._lock:
            btn = self._buttons.get(custom_id)
            if btn is None:
                return self._refuse("-", "unknown_button")
            rid = btn.request_id
            p = self._pending[rid]
        uid = self._responder_account(user_id)
        if uid is None:
            return self._refuse(rid, "not_allowed")
        names = self._current_approvers()
        administrators = self._current_administrators()
        registered = self._current_login_members() | names.keys() | administrators.keys()
        members = registered & self._current_team_members()
        roster = Roster(frozenset(members), frozenset(names), frozenset(administrators))
        authorization = decide_roster_approval(roster, p.requester_id, uid)
        if authorization.outcome != "approve":
            return self._refuse(rid, "not_allowed")
        manager_decision = authorization.code == "admin_decision"
        with self._lock:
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
                    return ClickResult(True, "duplicate", rid, btn.choice,
                                       p.first.self_approval, p.first.manager_decision)
                return self._refuse(rid, "already_decided")
            self_approval = authorization.code == "self_approval_sole_member" and btn.choice == "approve"
            p.first = ClickResult(True, "recorded", rid, btn.choice, self_approval, manager_decision)
            p.responder_id, p.responder_name = uid, administrators[uid] if manager_decision else names[uid]
            return p.first

    def _refuse(self, request_id: str, reason: str) -> ClickResult:
        self.notes.append(f"{request_id}: {reason}")
        return ClickResult(False, reason, None if request_id == "-" else request_id)

    # -- Channel 프로토콜의 answer와 같은 모양 --
    def answer(self, request_id: str) -> tuple[str, str] | None:
        with self._lock:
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
