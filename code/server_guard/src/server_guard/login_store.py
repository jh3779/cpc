"""로그인 시도와 세션을 공용 DB에 적고 읽는다(D-131 ①⑤, D-144). `web_auth.WebAuth`가 `SERVER_GUARD_DB`가 있을 때 쓴다.

로그인 규칙(허용 목록·만료·유휴)은 `web_auth`에 있고 여기는 저장만 한다. 세션 값과 state는 해시로만 받는다.
세션에는 발급할 때의 `users.revoke_epoch`를 함께 적는다. 그 값이 오르면 행이 남아 있어도 없는 세션으로 본다.
"""
from __future__ import annotations

from collections.abc import Callable
from datetime import datetime

from .db import Database, Duplicate, is_deadlock, timestamp

_ATTEMPTS = 5    # 같은 사람이 동시에 처음 로그인하면 겹치거나 교착한다
_SESSION = "SELECT github_id, expires_at, last_seen_at, revoke_epoch FROM sessions WHERE token_hash = ?"


class SharedLogins:
    def __init__(self, database: Database) -> None:
        self._database = database

    def add_state(self, state_hash: str, expires: datetime, now: datetime) -> None:
        def work(tx):
            _purge(tx, "oauth_states", "state_hash", now)
            tx.insert("oauth_states", state_hash=state_hash, expires_at=timestamp(expires))
        self._write(work)

    def take_state(self, state_hash: str) -> str | None:
        """한 번만 꺼낸다. 동시에 와도 지운 쪽 하나만 만료 시각을 받는다."""
        def work(tx):
            row = tx.one("SELECT expires_at FROM oauth_states WHERE state_hash = ?", (state_hash,))
            deleted = tx.execute("DELETE FROM oauth_states WHERE state_hash = ?", (state_hash,))
            return row["expires_at"] if row and deleted == 1 else None
        return self._write(work)

    def save(self, token_hash: str, previous_hash: str, github_id: int, login: str, now: datetime, expires: datetime) -> None:
        def work(tx):
            at = timestamp(now)
            user = tx.one("SELECT revoke_epoch FROM users WHERE github_id = ?" + tx.for_update, (github_id,))
            if user is None:
                tx.insert("users", github_id=github_id, login=login, first_seen=at, last_seen=at, revoke_epoch=0, link_version=0)
            else:                                                    # 계획만 만든 사람의 행에는 첫 로그인 시각이 비어 있다
                tx.execute("UPDATE users SET login = ?, first_seen = COALESCE(first_seen, ?), last_seen = ? WHERE github_id = ?",
                           (login, at, at, github_id))
            _purge(tx, "sessions", "token_hash", now)
            tx.execute("DELETE FROM sessions WHERE token_hash = ?", (previous_hash,))
            tx.insert("sessions", token_hash=token_hash, github_id=github_id, expires_at=timestamp(expires), issued_at=at,
                      last_seen_at=at, revoke_epoch=user["revoke_epoch"] if user else 0)
        self._write(work)

    def use(self, token_hash: str, valid: Callable[..., bool], clock: Callable[[], datetime]) -> tuple[int, str] | None:
        """유효하면 마지막 사용 시각을 고치고 (숫자 ID, 계정 이름)을, 아니면 세션을 지우고 None을 준다."""
        def work(tx):
            row = tx.one(_SESSION + tx.for_update, (token_hash,))
            if row is None:
                return None
            now, user = clock(), _user(tx, row)
            if user is None or not valid(row["github_id"], row["expires_at"], row["last_seen_at"], now):
                tx.execute("DELETE FROM sessions WHERE token_hash = ?", (token_hash,))
                return None
            tx.execute("UPDATE sessions SET last_seen_at = ? WHERE token_hash = ?", (timestamp(now), token_hash))
            return row["github_id"], user["login"]
        return self._write(work)

    def peek(self, token_hash: str) -> tuple[int, str, str | None] | None:
        """(숫자 ID, 만료 시각, 마지막 사용 시각). 읽기만 한다."""
        with self._database.transaction() as tx:
            row = tx.one(_SESSION, (token_hash,))
            return (row["github_id"], row["expires_at"], row["last_seen_at"]) if row and _user(tx, row) else None

    def revoke(self, github_id: int) -> None:
        def work(tx):
            tx.execute("UPDATE users SET revoke_epoch = revoke_epoch + 1 WHERE github_id = ?", (github_id,))
            tx.execute("DELETE FROM sessions WHERE github_id = ?", (github_id,))
        self._write(work)

    def clear(self) -> None:
        self._write(lambda tx: tx.execute("DELETE FROM sessions"))

    def remove(self, token_hash: str) -> None:
        self._write(lambda tx: tx.execute("DELETE FROM sessions WHERE token_hash = ?", (token_hash,)))

    def _write(self, work):
        for attempt in range(_ATTEMPTS):
            try:
                with self._database.transaction() as tx:
                    return work(tx)
            except Exception as error:                               # 둘 다 저장된 것이 없어 새 트랜잭션에서 다시 해도 된다
                if attempt == _ATTEMPTS - 1 or not (isinstance(error, Duplicate) or is_deadlock(error)):
                    raise


def _user(tx, session):
    """세션을 발급한 뒤 회수되지 않은 사용자."""
    user = tx.one("SELECT login, revoke_epoch FROM users WHERE github_id = ?", (session["github_id"],))
    return user if user is not None and user["revoke_epoch"] == session["revoke_epoch"] else None


def _purge(tx, table, key, now):
    """만료된 행을 지운다. 표 전체를 잠그지 않도록 잠금 없이 찾고 하나씩 지운다."""
    for row in tx.all(f"SELECT {key} FROM {table} WHERE expires_at <= ?", (timestamp(now),)):
        tx.execute(f"DELETE FROM {table} WHERE {key} = ?", (row[key],))
