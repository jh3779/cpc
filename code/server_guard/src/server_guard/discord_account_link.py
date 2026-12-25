"""Discord 계정 연결의 오프라인 서비스 모형.

웹 세션과 GitHub 재로그인 결과는 신뢰된 서비스가 검증해 전달해야 한다.
실제 OAuth, Discord, 운영 DB 및 삭제 게이트에는 연결하지 않는다.
"""
from __future__ import annotations

import hashlib
import re
import secrets
import sqlite3
from collections.abc import Callable
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from server_guard.web_auth import GitHubClient, WebAuth

_ID = re.compile(r"[0-9]{15,20}")
_EPOCH_MS = 1420070400000


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


@dataclass(frozen=True)
class LinkAttempt:
    attempt_id: str
    buttons: dict[str, str]


@dataclass(frozen=True)
class NoticeEvidence:
    github_id: int
    version: int
    channel_id: str
    message_id: str


class LinkStore:
    """시험용 연결 원장. 호출자는 세션과 OAuth 신원을 직접 검증한 서비스여야 한다."""

    def __init__(self, database: Path, *, login_enabled: bool, now: Callable[[], datetime],
                 can_view_team: Callable[[str], bool], emergency_open: Callable[[int], bool],
                 verify_notice: Callable[[NoticeEvidence], bool]) -> None:
        self.database, self.now = database, now
        self.login_enabled = login_enabled
        self.can_view_team, self.emergency_open = can_view_team, emergency_open
        self.verify_notice = verify_notice
        with closing(self._connect()) as db, db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS link_attempts (
                    id TEXT PRIMARY KEY, github_id INTEGER NOT NULL, session_hash TEXT NOT NULL,
                    kind TEXT NOT NULL, old_id TEXT, new_id TEXT NOT NULL, expires REAL NOT NULL,
                    status TEXT NOT NULL, old_seen INTEGER NOT NULL DEFAULT 0,
                    new_seen INTEGER NOT NULL DEFAULT 0, state_hash TEXT UNIQUE
                );
                CREATE UNIQUE INDEX IF NOT EXISTS active_link_attempt
                    ON link_attempts(github_id) WHERE status IN ('pending','dm_confirmed');
                CREATE TABLE IF NOT EXISTS link_buttons (
                    token_hash TEXT PRIMARY KEY, attempt_id TEXT NOT NULL, role TEXT NOT NULL,
                    discord_id TEXT NOT NULL, used INTEGER NOT NULL DEFAULT 0
                );
                CREATE TABLE IF NOT EXISTS account_links (
                    discord_id TEXT PRIMARY KEY, github_id INTEGER NOT NULL, version INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS link_accounts (
                    github_id INTEGER PRIMARY KEY, version INTEGER NOT NULL,
                    notice_version INTEGER NOT NULL, notice_confirmed REAL
                );
                CREATE TABLE IF NOT EXISTS link_events (
                    seq INTEGER PRIMARY KEY, github_id INTEGER NOT NULL, version INTEGER NOT NULL,
                    event TEXT NOT NULL, at REAL NOT NULL
                );
            """)

    def _connect(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.database, timeout=5)
        db.row_factory = sqlite3.Row
        return db

    def start(self, github_id: int, session: str, new_id: str, *, kind: str,
              old_id: str | None = None) -> LinkAttempt:
        """github_id와 session은 인증된 웹 세션에서만 전달한다."""
        if not self.login_enabled or type(github_id) is not int or github_id <= 0 or not session:
            raise ValueError("authenticated session required")
        if kind not in ("first", "add", "replace") or not _ID.fullmatch(new_id):
            raise ValueError("invalid link request")
        if kind == "first" and old_id is not None:
            raise ValueError("first link has no old account")
        if kind != "first" and (not old_id or not _ID.fullmatch(old_id) or old_id == new_id):
            raise ValueError("old account required")
        if kind != "first" and self.emergency_open(github_id) is not False:
            raise ValueError("emergency approval open")
        now = self.now()
        aid = secrets.token_urlsafe(24)
        buttons = {}
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            links = {r["discord_id"] for r in db.execute(
                "SELECT discord_id FROM account_links WHERE github_id=?", (github_id,))}
            if (kind == "first" and links) or (kind != "first" and old_id not in links):
                raise ValueError("current link mismatch")
            if new_id in links:
                raise ValueError("already linked")
            db.execute("""UPDATE link_attempts SET status='cancelled', state_hash=NULL
                WHERE github_id=? AND status IN ('pending','dm_confirmed')""", (github_id,))
            db.execute("""INSERT INTO link_attempts(id,github_id,session_hash,kind,old_id,new_id,expires,status)
                VALUES (?,?,?,?,?,?,?,'pending')""",
                (aid, github_id, _digest(session), kind, old_id, new_id, (now + timedelta(minutes=30)).timestamp()))
            for role, uid in (("new", new_id), ("old", old_id)):
                if uid is None: continue
                token = secrets.token_urlsafe(32)
                db.execute("INSERT INTO link_buttons(token_hash,attempt_id,role,discord_id) VALUES (?,?,?,?)",
                           (_digest(token), aid, role, uid))
                buttons[role] = token
        return LinkAttempt(aid, buttons)

    def confirm_dm(self, token: str, discord_id: str, interaction_id: str) -> str:
        """봇이 전달한 누름을 확인한다. 이 단계만으로 연결을 확정하지 않는다."""
        if not token or not _ID.fullmatch(discord_id) or not _ID.fullmatch(interaction_id):
            return "invalid"
        stamp = int(interaction_id)
        if stamp >= 1 << 64: return "stale"
        now = self.now()
        age = int(now.timestamp() * 1000) - (_EPOCH_MS + (stamp >> 22))
        if not 0 <= age < 3000: return "stale"
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("""SELECT b.*, a.status,a.expires,a.kind FROM link_buttons b
                JOIN link_attempts a ON a.id=b.attempt_id WHERE token_hash=?""", (_digest(token),)).fetchone()
            if row is None or row["used"] or row["status"] != "pending": return "invalid"
            if now.timestamp() >= row["expires"]: return "expired"
            if row["discord_id"] != discord_id: return "wrong_account"
            db.execute("UPDATE link_buttons SET used=1 WHERE token_hash=?", (_digest(token),))
            field = "old_seen" if row["role"] == "old" else "new_seen"
            db.execute(f"UPDATE link_attempts SET {field}=1 WHERE id=?", (row["attempt_id"],))
            db.execute("""UPDATE link_attempts SET status='dm_confirmed'
                WHERE id=? AND new_seen=1 AND (kind='first' OR old_seen=1)""", (row["attempt_id"],))
            return "confirmed" if db.execute("SELECT status FROM link_attempts WHERE id=?",
                                             (row["attempt_id"],)).fetchone()[0] == "dm_confirmed" else "waiting"

    def begin_reauth(self, attempt_id: str, github_id: int, session: str) -> str | None:
        """재로그인 state를 시도·기존 브라우저 세션에 묶는다."""
        if not self.login_enabled or not session: return None
        state = secrets.token_urlsafe(32)
        with closing(self._connect()) as db, db:
            changed = db.execute("""UPDATE link_attempts SET state_hash=?
                WHERE id=? AND github_id=? AND session_hash=? AND status='dm_confirmed' AND expires>?""",
                (_digest(state), attempt_id, github_id, _digest(session), self.now().timestamp())).rowcount
            return state if changed == 1 else None


    def claim_reauth(self, state: str, session: str) -> str | None:
        """OAuth 교환 전에 상태를 한 번만 내부 확인값으로 바꾼다."""
        if not state or not session or not self.login_enabled:
            return None
        claim = secrets.token_urlsafe(32)
        with closing(self._connect()) as db, db:
            changed = db.execute("""UPDATE link_attempts SET state_hash=?
                WHERE state_hash=? AND session_hash=? AND status='dm_confirmed' AND expires>?""",
                (_digest(claim), _digest(state), _digest(session), self.now().timestamp())).rowcount
            return claim if changed == 1 else None


    def discard_reauth(self, claim: str, session: str) -> None:
        """실패한 교환의 내부 확인값을 폐기한다."""
        with closing(self._connect()) as db, db:
            db.execute("""UPDATE link_attempts SET state_hash=NULL
                WHERE state_hash=? AND session_hash=?""", (_digest(claim), _digest(session)))

    def finish_reauth(self, state: str, session: str, verified_github_id: int) -> str:
        """verified_github_id는 GitHub에서 검증한 숫자 ID만 허용하는 내부 경계다."""
        if not self.login_enabled or not state or not session or type(verified_github_id) is not int:
            return "invalid"
        now = self.now().timestamp()
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            a = db.execute("SELECT * FROM link_attempts WHERE state_hash=?", (_digest(state),)).fetchone()
            if a is None or a["session_hash"] != _digest(session): return "invalid_state"
            db.execute("UPDATE link_attempts SET state_hash=NULL WHERE id=?", (a["id"],))
            if a["status"] != "dm_confirmed" or now >= a["expires"]: return "expired"
            if a["github_id"] != verified_github_id: return "wrong_github"
            try:
                if self.can_view_team(a["new_id"]) is not True: return "channel_unconfirmed"
                if a["kind"] != "first" and self.emergency_open(a["github_id"]) is not False:
                    return "emergency_open"
            except Exception:
                return "verification_unavailable"
            existing = db.execute("SELECT github_id FROM account_links WHERE discord_id=?", (a["new_id"],)).fetchone()
            if existing: return "discord_in_use"
            links = {r[0] for r in db.execute("SELECT discord_id FROM account_links WHERE github_id=?",
                                              (a["github_id"],))}
            if (a["kind"] == "first" and links) or (a["kind"] != "first" and a["old_id"] not in links):
                return "link_changed"
            account = db.execute("SELECT * FROM link_accounts WHERE github_id=?", (a["github_id"],)).fetchone()
            version = account["version"] + 1 if account else 1
            if account is None:
                db.execute("INSERT INTO link_accounts VALUES (?,?,?,NULL)", (a["github_id"], version, version))
            else:
                db.execute("UPDATE link_accounts SET version=? WHERE github_id=?", (version, a["github_id"]))
            if a["kind"] == "replace":
                db.execute("DELETE FROM account_links WHERE discord_id=? AND github_id=?", (a["old_id"], a["github_id"]))
            db.execute("INSERT INTO account_links VALUES (?,?,?)", (a["new_id"], a["github_id"], version))
            # 기존 연결의 버전도 갱신한다. 이전 버전에 묶인 요청은 재사용할 수 없다.
            db.execute("UPDATE account_links SET version=? WHERE github_id=?", (version, a["github_id"]))
            db.execute("UPDATE link_attempts SET status='complete' WHERE id=?", (a["id"],))
            if account is None:
                db.execute("INSERT INTO link_events(github_id,version,event,at) VALUES (?,?,?,?)",
                           (a["github_id"], version, "first_link_team_notice", now))
            db.execute("INSERT INTO link_events(github_id,version,event,at) VALUES (?,?,?,?)",
                       (a["github_id"], version, "invalidate_pending_and_audit", now))
            return "linked"



    def account_version(self, account: str) -> int | None:
        """연결된 CPC 계정의 현재 버전. 연결이 없으면 버튼을 발급하지 않는다."""
        if not self.login_enabled or not isinstance(account, str) or not account.isascii() or not account.isdecimal():
            return None
        with closing(self._connect()) as db:
            row = db.execute("""SELECT a.version FROM link_accounts a
                WHERE a.github_id=? AND EXISTS
                (SELECT 1 FROM account_links l WHERE l.github_id=a.github_id)""", (account,)).fetchone()
            return row["version"] if row else None

    def linked_account(self, discord_id: str):
        """현재 연결과 버전을 읽는다. 봇이 전달한 CPC 계정은 신뢰하지 않는다."""
        from .discord_responses import LinkedAccount
        if not self.login_enabled or not isinstance(discord_id, str) or not _ID.fullmatch(discord_id):
            return None
        with closing(self._connect()) as db:
            row = db.execute("SELECT github_id,version FROM account_links WHERE discord_id=?", (discord_id,)).fetchone()
            return LinkedAccount(str(row["github_id"]), row["version"]) if row else None

    def creator_discord_id(self, account: str) -> str | None:
        """만든 사람 계정에 연결된 Discord ID(만료·방치 알림 멘션용, D-120 ③·설계 6-2절).

        멘션할 사람이 하나로 정해질 때만 돌려준다. 연결이 없거나(연결 전·해제 뒤), 한 계정에
        Discord 계정이 둘 이상 붙어 어느 쪽을 부를지 정해져 있지 않으면 None — 멘션 없이 올린다.
        호출자가 넘긴 계정 문자열은 믿지 않고 자리 모양만 확인한 뒤 원장에서 읽는다.
        `account`는 숫자만 든 문자열(GitHub ID)이어야 하며, `github:<ID>` 모양을 그대로 넘기면 None이다.
        """
        if not self.login_enabled or not isinstance(account, str) or not account.isascii() or not account.isdecimal():
            return None
        with closing(self._connect()) as db:
            rows = db.execute("SELECT discord_id FROM account_links WHERE github_id=? LIMIT 2",
                              (account,)).fetchall()
        return rows[0]["discord_id"] if len(rows) == 1 else None

    def confirm_first_notice(self, evidence: NoticeEvidence) -> bool:
        """서비스의 독립 조회기가 메시지·작성자·계정·버전을 확인한 뒤에만 기록한다."""
        if not _ID.fullmatch(evidence.channel_id) or not _ID.fullmatch(evidence.message_id): return False
        try:
            if self.verify_notice(evidence) is not True: return False
        except Exception:
            return False
        with closing(self._connect()) as db, db:
            return db.execute("""UPDATE link_accounts SET notice_confirmed=?
                WHERE github_id=? AND notice_version=? AND notice_confirmed IS NULL""",
                (self.now().timestamp(), evidence.github_id, evidence.version)).rowcount == 1

    def deletion_ready(self, github_id: int) -> bool:
        """첫 연결 대기 조건만 확인한다. 다른 삭제 승인 조건은 별도 게이트가 검사한다."""
        if not self.login_enabled: return False
        with closing(self._connect()) as db:
            row = db.execute("SELECT notice_confirmed FROM link_accounts WHERE github_id=?", (github_id,)).fetchone()
        return bool(row and row["notice_confirmed"] is not None
                    and self.now().timestamp() >= row["notice_confirmed"] + timedelta(hours=24).total_seconds())


class AuthenticatedLinkFlow:
    """웹 세션을 매 단계 확인하는 오프라인 연결 경계. HTTP 경로는 등록하지 않는다.

    재인증 ID는 별도 OAuth 콜백이 새로 검증한 결과만 전달해야 한다.
    """
    def __init__(self, store: LinkStore, auth: WebAuth) -> None:
        self.store, self.auth = store, auth

    def _user_id(self, session: str | None) -> int:
        if not self.auth.enabled or not session:
            raise ValueError("authenticated session required")
        user = self.auth.user_for(session)
        if user is None:
            raise ValueError("authenticated session required")
        return user.github_id

    def start(self, session: str, new_id: str, *, kind: str,
              old_id: str | None = None) -> LinkAttempt:
        return self.store.start(self._user_id(session), session, new_id, kind=kind, old_id=old_id)

    def begin_reauth(self, attempt_id: str, session: str) -> str | None:
        return self.store.begin_reauth(attempt_id, self._user_id(session), session)


    def finish_reauth(self, state: str, session: str, verified_github_id: int) -> str:
        try:
            user_id = self._user_id(session)
        except ValueError:
            return "invalid_session"
        if user_id != verified_github_id:
            self.store.finish_reauth(state, session, -1)  # 확인된 상태는 재사용하지 않는다
            return "wrong_github"
        return self.store.finish_reauth(state, session, verified_github_id)


class MockableLinkOAuth:
    """연결 전용 OAuth 조정 모형. HTTP 경로와 실제 GitHub 클라이언트는 등록하지 않는다.

    호출 측은 state를 HttpOnly·SameSite=Lax 쿠키에 보관하고 콜백에서 삭제해야 한다.
    HTTPS 배포에서는 Secure도 설정한다. github는 시험용 클라이언트를 주입한다.
    """
    def __init__(self, flow: AuthenticatedLinkFlow, github: GitHubClient) -> None:
        self.flow, self.github = flow, github

    def start(self, attempt_id: str, session: str) -> tuple[str, str] | None:
        from urllib.parse import urlencode
        from server_guard.web_auth import AUTHORIZE_URL

        state = self.flow.begin_reauth(attempt_id, session)
        if state is None:
            return None
        auth = self.flow.auth
        query = urlencode({"client_id": auth.client_id, "redirect_uri": auth.callback_url + "/discord-link",
                           "state": state, "allow_signup": "false"})
        return state, f"{AUTHORIZE_URL}?{query}"

    def callback(self, *, code: str, state: str, cookie_state: str, session: str) -> str:
        from server_guard.web_auth import GitHubError

        if not code or not state or not cookie_state or not secrets.compare_digest(state.encode(), cookie_state.encode()):
            return "invalid_state"
        try:
            self.flow._user_id(session)
        except ValueError:
            return "invalid_session"
        claim = self.flow.store.claim_reauth(state, session)
        if claim is None:
            return "invalid_state"
        try:
            token = self.github.exchange(code, self.flow.auth.callback_url + "/discord-link")
            uid, _ = self.github.user(token)
        except GitHubError:
            self.flow.store.discard_reauth(claim, session)
            return "github_unavailable"
        if type(uid) is not int or uid <= 0:
            self.flow.store.discard_reauth(claim, session)
            return "github_unavailable"
        return self.flow.finish_reauth(claim, session, uid)
