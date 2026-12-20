"""Discord 2차 승인 버튼 누름 검사(설계 「Discord 봇 설계」 5-2절, PR #329) — 네트워크를 쓰지 않는 순수 로직.

버튼을 올릴 때 선택마다 **추측할 수 없는 일회용 값**(custom_id)을 만들어 「대기 표」에 적고,
누름이 들어오면 아래 순서로만 판단한다. Gateway 연결·메시지 올리기는 이 모듈 밖에서 한다.

1. custom_id 모양 — 정해진 모양이 아니면 거절(`bad_custom_id`)
2. 대기 표 조회 — 없는 값이면 거절(`unknown_button`). 요청 ID·선택은 custom_id가 아니라 **대기 표에서** 읽는다
3. 누른 사람 — 로그인 허용·승인자·관리자 목록의 합집합에서 현재 소속을 확인한 팀원만 센다. 팀원이 한 명인 경우에만 요청자 본인의 응답을 허용한다. 팀원이 둘 이상이고 요청자가 유일한 승인자면 요청자가 아닌 관리자만 그 요청을 결정할 수 있다
4. 만료와 누름 시각 — 만료된 요청 또는 3초가 지난 상호작용은 거절. 이 컴퓨터 시계가 Discord보다 조금 느린 경우를 위해 미래 쪽은 1초까지 받는다
5. 기록 — 같은 사람의 같은 선택은 한 번만(`duplicate`)

응답은 항상 첫 유효 누름으로 확정하고, 그 뒤 다른 누름은 거절한다(`already_decided`).
어떤 경우에도 거절·무응답·만료는 승인으로 읽히지 않는다.
"""
from __future__ import annotations

import os
import re
import secrets
import sqlite3
import stat
from collections import deque
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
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
_FUTURE_SKEW = timedelta(seconds=1)                  # Discord 시각이 이 컴퓨터 시계보다 앞서도 받는 정도(설계 5-2절 2단계, 제안값)
NOTES_MAX = 200                                      # 거절 기록을 메모리에 남기는 최대 개수(오래된 것부터 버림)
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


class ButtonDesk:
    """2차 승인 대기 표. 기본은 메모리이고, `database`에 경로를 주면 SQLite 파일에 둔다.

    호출 측은 요청자의 CPC 계정 ID(github:<숫자>)와 검증된 Discord 상호작용 ID를 전달한다.
    account_for_discord는 누른 Discord 사용자의 검증된 연결을 CPC 계정 ID로 읽고,
    연결을 확인할 수 없으면 None을 돌려준다. 조회 예외도 승인하지 않는 거절로 돌아간다.
    모든 역할과 소속 명단은 CPC 계정 기준이다. 통합 호출부는 동일한 동기화 수단으로
    등록·클릭·연결 변경을 직렬화한다. 클릭은 연결 조회 전부터 승인 기록 또는 거절 결과가
    확정될 때까지 이 범위를 유지한다. 연결 변경은 해당 계정의 요청을
    expire_requests_for_account()로 만료시킨 뒤 새 연결을 반영할 때까지 같은 범위를 유지한다.
    여러 작업자가 파일 DB를 공유하면 이 동기화도 작업자 간에 공유해야 한다.
    approvers·administrators·login_members·team_members는 누를 때마다 현재 목록을 돌려준다(저장하지 않는다).
    team_members는 Discord를 연결하지 않은 사람도 포함하는 현재 팀 소속 명단이다.
    현직 팀장은 login_members에 없어도 팀원 수에 든다(D-124).
    현재 소속이 확인되지 않은 ID는 세 등록 목록에 남아 있어도 판정에서 제외한다.

    경로를 주면 같은 호스트의 작업자가 같은 파일을 쓸 수 있고, 다시 열어도 유효 기간 안의 확정 응답을 읽는다.
    파일 저장은 POSIX 전용이며, 파일의 접근 권한을 0600으로 제한한다. 이전 초안의 Discord ID 행은 응답으로 읽지 않는다.
    누름 판정과 「첫 유효 응답 확정」은 한 쓰기 트랜잭션(`BEGIN IMMEDIATE`)에서 처리하므로
    서로 다른 프로세스가 동시에 눌러도 확정은 하나뿐이다. 역할 목록은 쓰기 잠금을 잡기 **전에** 읽는다 —
    역할 조회가 느려도 다른 누름의 쓰기를 막지 않고, 역할 함수가 이 객체를 다시 불러도 멈추지 않는다.
    여러 호스트가 공유하는 저장소는 이 모듈의 범위 밖이다.
    """

    def __init__(self, bot_user_id: str, approvers: Callable[[], Mapping[str, str]],
                 now: Callable[[], datetime], *, login_members: Callable[[], Iterable[str]],
                 team_members: Callable[[], Iterable[str]],
                 account_for_discord: Callable[[str], str | None],
                 administrators: Callable[[], Mapping[str, str]], database: Path | None = None) -> None:
        if not SNOWFLAKE.fullmatch(bot_user_id):
            raise ValueError("봇 ID는 Discord 숫자 ID여야 합니다")
        if database is not None and os.name != "posix":
            raise ValueError("버튼 DB 파일 저장은 POSIX에서만 지원합니다")
        self.bot_user_id, self._approvers, self._login_members = bot_user_id, approvers, login_members
        self._administrators, self._team_members, self.now = administrators, team_members, now
        self._account_for_discord = account_for_discord
        self._current_approvers()
        self._current_login_members()
        self._current_team_members()
        self._current_administrators()
        self._lock = Lock()
        if database is not None:                     # 같은 컴퓨터의 다른 사용자가 요청·응답자 정보를 읽지 못하게
            os.close(os.open(database, os.O_RDWR | os.O_CREAT, 0o600))
            os.chmod(database, 0o600)
            if stat.S_IMODE(database.stat().st_mode) != 0o600:
                raise PermissionError("버튼 DB 파일 권한은 0600이어야 합니다")
        self._db = sqlite3.connect(database or ":memory:", timeout=1, check_same_thread=False, isolation_level=None)
        self._db.executescript("""
            PRAGMA foreign_keys = ON;
            CREATE TABLE IF NOT EXISTS button_requests (
                request_id TEXT PRIMARY KEY NOT NULL,
                expires_at TEXT NOT NULL,
                requester_id TEXT NOT NULL,
                choice TEXT,
                responder_id TEXT,
                responder_name TEXT,
                self_approval INTEGER NOT NULL DEFAULT 0,
                manager_decision INTEGER NOT NULL DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS buttons (
                custom_id TEXT PRIMARY KEY NOT NULL,
                request_id TEXT NOT NULL REFERENCES button_requests(request_id),
                choice TEXT NOT NULL
            );
        """)
        self.notes: deque[str] = deque(maxlen=NOTES_MAX)

    def __repr__(self) -> str:
        return "ButtonDesk()"                        # 역할 목록·ID를 로그에 남기지 않는다

    def close(self) -> None:
        with self._lock:
            self._db.close()

    @contextmanager
    def _write(self):
        """쓰기 트랜잭션 하나. 다른 프로세스의 쓰기는 이것이 끝난 뒤에 시작한다."""
        with self._lock:
            self._db.execute("BEGIN IMMEDIATE")
            try:
                yield self._db
                self._db.execute("COMMIT")
            except BaseException:
                if self._db.in_transaction:
                    self._db.execute("ROLLBACK")
                raise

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
        with self._write() as db:                    # 요청과 모든 버튼을 한 트랜잭션으로 올린다
            inserted = db.execute(
                "INSERT INTO button_requests (request_id, expires_at, requester_id) VALUES (?, ?, ?) "
                "ON CONFLICT(request_id) DO NOTHING", (request_id, expires_at.isoformat(), requester_id),
            )
            if inserted.rowcount == 0:
                raise ValueError("이미 올린 요청입니다")
            out: dict[str, str] = {}
            for c in choices:
                while True:                          # 128비트라 사실상 일어나지 않지만, 겹치면 다른 요청을 가리키게 된다
                    cid = _PREFIX + secrets.token_urlsafe(16)
                    inserted = db.execute(
                        "INSERT INTO buttons VALUES (?, ?, ?) ON CONFLICT(custom_id) DO NOTHING",
                        (cid, request_id, c),
                    )
                    if inserted.rowcount == 1:
                        out[c] = cid
                        break
            return out

    def expire_requests_for_account(self, account_id: str) -> None:
        """연결 변경 전에 이 CPC 계정이 올린 요청과 이미 기록된 응답을 만료시킨다."""
        if not isinstance(account_id, str) or not _ACCOUNT_ID.fullmatch(account_id):
            raise ValueError("CPC 계정 ID가 필요합니다")
        with self._write() as db:
            db.execute(
                "UPDATE button_requests SET expires_at = ? WHERE requester_id = ?",
                (_INVALIDATED_AT.isoformat(), account_id),
            )

    # -- 누름 --
    def click(self, custom_id: Any, user_id: Any, *, interaction_id: str) -> ClickResult:
        if not isinstance(custom_id, str) or len(custom_id) > CUSTOM_ID_MAX or not _CUSTOM_ID.fullmatch(custom_id):
            return self._refuse("-", "bad_custom_id")
        with self._lock:
            button = self._db.execute(
                "SELECT request_id FROM buttons WHERE custom_id = ?", (custom_id,),
            ).fetchone()
        if button is None:
            return self._refuse("-", "unknown_button")
        uid = self._responder_account(user_id)
        if uid is None:
            return self._refuse(button[0], "not_allowed")
        # 역할은 쓰기 잠금 밖에서 읽는다 — 느린 역할 조회가 다른 누름을 「database is locked」로 만들지 않게.
        # 누를 때마다 현재 목록으로 판정하는 규칙은 같다(읽은 뒤 바뀐 역할은 다음 누름부터 반영).
        names = self._current_approvers()
        administrators = self._current_administrators()
        registered = self._current_login_members() | names.keys() | administrators.keys()
        members = registered & self._current_team_members()
        roster = Roster(frozenset(members), frozenset(names), frozenset(administrators))
        with self._write() as db:                    # 판정과 확정을 한 트랜잭션에서 — 동시에 눌러도 확정은 하나
            row = db.execute(
                "SELECT b.request_id, b.choice, r.expires_at, r.requester_id, r.choice, r.responder_id, "
                "r.self_approval, r.manager_decision "
                "FROM buttons b JOIN button_requests r USING (request_id) WHERE b.custom_id = ?",
                (custom_id,),
            ).fetchone()
            if row is None:
                return self._refuse("-", "unknown_button")
            (rid, choice, expires_at, requester_id, first_choice, first_user,
             first_self_approval, first_manager_decision) = row
            expires_at = datetime.fromisoformat(expires_at)
            authorization = decide_roster_approval(roster, requester_id, uid)
            if authorization.outcome != "approve":
                return self._refuse(rid, "not_allowed")
            manager_decision = authorization.code == "admin_decision"
            now = self.now()
            if now >= expires_at:
                return self._refuse(rid, "expired")
            if not isinstance(interaction_id, str) or not SNOWFLAKE.fullmatch(interaction_id):
                return self._refuse(rid, "stale_interaction")
            snowflake = int(interaction_id)
            if snowflake >= 1 << 64:
                return self._refuse(rid, "stale_interaction")
            created_at = _DISCORD_EPOCH + timedelta(milliseconds=snowflake >> 22)
            if not -_FUTURE_SKEW <= now - created_at < _REPLY_WINDOW:
                return self._refuse(rid, "stale_interaction")
            if first_choice is not None:
                if first_user == uid and first_choice == choice:
                    return ClickResult(True, "duplicate", rid, choice,
                                       bool(first_self_approval), bool(first_manager_decision))
                return self._refuse(rid, "already_decided")
            self_approval = authorization.code == "self_approval_sole_member" and choice == "approve"
            updated = db.execute(
                "UPDATE button_requests SET choice = ?, responder_id = ?, responder_name = ?, "
                "self_approval = ?, manager_decision = ? WHERE request_id = ? AND choice IS NULL",
                (choice, uid, administrators[uid] if manager_decision else names[uid],
                 int(self_approval), int(manager_decision), rid),
            )
            if updated.rowcount != 1:
                return self._refuse(rid, "already_decided")
            return ClickResult(True, "recorded", rid, choice, self_approval, manager_decision)

    def _refuse(self, request_id: str, reason: str) -> ClickResult:
        self.notes.append(f"{request_id}: {reason}")
        return ClickResult(False, reason, None if request_id == "-" else request_id)

    # -- Channel 프로토콜의 answer와 같은 모양 --
    def answer(self, request_id: str) -> tuple[str, str] | None:
        with self._lock:
            row = self._db.execute(
                "SELECT choice, responder_name, expires_at, requester_id, responder_id FROM button_requests WHERE request_id = ?",
                (request_id,),
            ).fetchone()
        if row is None or row[0] is None:
            return None
        choice, responder_name, expires_at, requester_id, responder_id = row
        # 이전 초안의 Discord ID 행은 CPC 계정에 연결했다고 간주할 수 없다.
        if not _ACCOUNT_ID.fullmatch(requester_id) or responder_id is None or not _ACCOUNT_ID.fullmatch(responder_id):
            return None
        if self.now() >= datetime.fromisoformat(expires_at):
            return None                              # 만료 뒤에는 응답 없음(discord_channel.answer와 같음)
        return choice, responder_name


def interaction_reply(result: ClickResult) -> dict[str, Any]:
    """3초 안에 보낼 첫 답의 본문. 거절·중복은 누른 사람에게만, 처음 받은 누름은 메시지를 고치고 버튼을 제거한다."""
    no_ping = {"parse": []}
    if result.accepted and result.reason == "recorded":
        return {"type": 7, "data": {"content": "답을 받았습니다 — 처리 중", "allowed_mentions": no_ping, "components": []}}
    text = "이미 받은 답입니다." if result.accepted else _REFUSAL_KO.get(result.reason, "처리할 수 없는 버튼입니다.")
    return {"type": 4, "data": {"content": text, "flags": EPHEMERAL, "allowed_mentions": no_ping}}
