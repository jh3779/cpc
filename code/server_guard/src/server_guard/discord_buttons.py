"""Discord 버튼 누름 검사(설계 「Discord 봇 설계」 5-2절, PR #329) — 네트워크를 쓰지 않는 순수 로직.

버튼을 올릴 때 선택마다 **추측할 수 없는 일회용 값**(custom_id)을 만들어 「대기 표」에 적고,
누름이 들어오면 아래 순서로만 판단한다. Gateway 연결·메시지 올리기는 이 모듈 밖에서 한다.

1. custom_id 모양 — 정해진 모양이 아니면 거절(`bad_custom_id`)
2. 대기 표 조회 — 없는 값이면 거절(`unknown_button`). 요청 ID·선택은 custom_id가 아니라 **대기 표에서** 읽는다
3. 누른 사람 — Discord 숫자 ID가 허용 목록에 있어야 한다(`not_allowed`). 봇 자신은 허용 목록에 넣을 수 없다
4. 만료 — 서버 시계로 만료 시각 이후면 거절(`expired`)
5. 기록 — 같은 사람의 같은 선택은 한 번만(`duplicate`)

응답은 항상 첫 유효 누름으로 확정하고, 그 뒤 다른 누름은 거절한다(`already_decided`).
어떤 경우에도 거절·무응답·만료는 승인으로 읽히지 않는다.
"""
from __future__ import annotations

import re
import secrets
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from threading import Lock
from dataclasses import dataclass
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


class ButtonDesk:
    """같은 호스트의 작업자는 같은 로컬 SQLite 파일을 사용한다."""

    def __init__(self, bot_user_id: str, allowlist: Mapping[str, str] | Iterable[str],
                 now: Callable[[], datetime], *, database: Path | None = None) -> None:
        names = dict(allowlist) if isinstance(allowlist, Mapping) else {u: u for u in allowlist}
        if not names:
            raise ValueError("승인자 허용 목록이 비어 있습니다")
        for uid in (bot_user_id, *names):
            if not SNOWFLAKE.match(str(uid)):
                raise ValueError("ID는 Discord 숫자 ID여야 합니다(사용자 이름·별명은 허용 목록에 쓸 수 없습니다)")
        if bot_user_id in names:
            raise ValueError("봇 자신은 승인자가 될 수 없습니다")
        self.bot_user_id, self._names, self.now = bot_user_id, names, now
        self._lock = Lock()
        self._db = sqlite3.connect(database or ":memory:", timeout=1, check_same_thread=False)
        self._db.executescript("""
            PRAGMA foreign_keys = ON;
            CREATE TABLE IF NOT EXISTS button_requests (
                request_id TEXT PRIMARY KEY NOT NULL,
                expires_at TEXT NOT NULL,
                choice TEXT,
                user_id TEXT
            );
            CREATE TABLE IF NOT EXISTS buttons (
                custom_id TEXT PRIMARY KEY NOT NULL,
                request_id TEXT NOT NULL REFERENCES button_requests(request_id),
                choice TEXT NOT NULL
            );
        """)
        self.notes: list[str] = []

    def __repr__(self) -> str:
        return f"ButtonDesk(approvers={len(self._names)})"

    def close(self) -> None:
        with self._lock:
            self._db.close()

    @contextmanager
    def _write(self):
        with self._lock, self._db:
            self._db.execute("BEGIN IMMEDIATE")
            yield self._db

    def register(self, request_id: str, choices: Iterable[str], *, expires_at: datetime) -> dict[str, str]:
        """요청과 모든 버튼을 한 트랜잭션으로 등록한다."""
        choices = tuple(choices)
        if not choices or any(c not in CHOICES for c in choices) or len(set(choices)) != len(choices):
            raise ValueError("선택은 approve·hold·deny 중에서 겹치지 않게 골라야 합니다")
        with self._write() as db:
            if expires_at <= self.now():
                raise ValueError("이미 만료된 요청은 올릴 수 없습니다")
            inserted = db.execute(
                "INSERT INTO button_requests (request_id, expires_at) VALUES (?, ?) "
                "ON CONFLICT(request_id) DO NOTHING", (request_id, expires_at.isoformat()),
            )
            if inserted.rowcount == 0:
                raise ValueError("이미 올린 요청입니다")
            buttons = {}
            for choice in choices:
                while True:
                    custom_id = _PREFIX + secrets.token_urlsafe(16)
                    inserted = db.execute(
                        "INSERT INTO buttons VALUES (?, ?, ?) ON CONFLICT(custom_id) DO NOTHING",
                        (custom_id, request_id, choice),
                    )
                    if inserted.rowcount == 1:
                        buttons[choice] = custom_id
                        break
            return buttons

    def click(self, custom_id: Any, user_id: Any) -> ClickResult:
        if not isinstance(custom_id, str) or not _CUSTOM_ID.fullmatch(custom_id):
            return self._refuse("-", "bad_custom_id")
        with self._write() as db:
            row = db.execute(
                "SELECT b.request_id, b.choice, r.expires_at, r.choice, r.user_id "
                "FROM buttons b JOIN button_requests r USING (request_id) WHERE b.custom_id = ?",
                (custom_id,),
            ).fetchone()
            if row is None:
                return self._refuse("-", "unknown_button")
            rid, choice, expires_at, first_choice, first_user = row
            uid = user_id if isinstance(user_id, str) else ""
            if not SNOWFLAKE.fullmatch(uid) or uid == self.bot_user_id or uid not in self._names:
                return self._refuse(rid, "not_allowed")
            if self.now() >= datetime.fromisoformat(expires_at):
                return self._refuse(rid, "expired")
            if first_choice is not None:
                if (first_choice, first_user) == (choice, uid):
                    return ClickResult(True, "duplicate", rid, choice)
                return self._refuse(rid, "already_decided")
            updated = db.execute(
                "UPDATE button_requests SET choice = ?, user_id = ? WHERE request_id = ? AND choice IS NULL",
                (choice, uid, rid),
            )
            if updated.rowcount != 1:
                return self._refuse(rid, "already_decided")
            return ClickResult(True, "recorded", rid, choice)

    def _refuse(self, request_id: str, reason: str) -> ClickResult:
        self.notes.append(f"{request_id}: {reason}")
        return ClickResult(False, reason, None if request_id == "-" else request_id)

    # -- Channel 프로토콜의 answer와 같은 모양 --
    def answer(self, request_id: str) -> tuple[str, str] | None:
        with self._lock:
            row = self._db.execute(
                "SELECT choice, user_id, expires_at FROM button_requests WHERE request_id = ?",
                (request_id,),
            ).fetchone()
        if row is None:
            return None
        choice, uid, expires_at = row
        if choice is None or uid not in self._names or self.now() >= datetime.fromisoformat(expires_at):
            return None
        return choice, self._names[uid]


def interaction_reply(result: ClickResult) -> dict[str, Any]:
    """3초 안에 보낼 첫 답의 본문. 거절·중복은 누른 사람에게만, 처음 받은 누름은 메시지를 고친다(버튼 끄기는 호출하는 쪽)."""
    no_ping = {"parse": []}
    if result.accepted and result.reason == "recorded":
        return {"type": 7, "data": {"content": "답을 받았습니다 — 처리 중", "allowed_mentions": no_ping}}
    text = "이미 받은 답입니다." if result.accepted else _REFUSAL_KO.get(result.reason, "처리할 수 없는 버튼입니다.")
    return {"type": 4, "data": {"content": text, "flags": EPHEMERAL, "allowed_mentions": no_ping}}
