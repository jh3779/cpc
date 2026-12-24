"""웹 GitHub 로그인(GitHub App의 사용자 인증) — 허용 목록에 든 사람만, 자기 계획만.

`SERVER_GUARD_WEB_AUTH=github`일 때만 켠다(기본 꺼짐 = 로컬 단일 사용자 동작 그대로). 켜면 아래가 모두 있어야 하고, 하나라도
없거나 형식이 틀리면 **서버를 시작하지 않는다**: 앱의 Client ID·Client secret, 허용할 GitHub 숫자 ID 목록, 공개 주소, 기록 DB 파일.

- 로그인: state를 **DB(해시, 10분, 1회용)와 브라우저 쿠키 양쪽**에 두고 콜백에서 대조한다(남의 로그인을 끝내게 하는 위조 방지).
- 토큰 교환·사용자 조회는 표준 라이브러리로 GitHub를 부른다. GitHub 토큰은 **DB·파일에 쓰지 않는다** — 저장소 목록(D-092 초안)을 위해
  서버 **메모리에만** 세션별로 두고, 로그아웃·세션 만료·허용 목록 제외·서버 재시작 때 사라진다.
- 세션: 무작위 값을 `HttpOnly`·`SameSite=Lax` 쿠키로 주고 DB에는 SHA-256 해시만 둔다. 절대 만료 12시간.
- 판단은 바뀌지 않는 **숫자 ID**로 한다(계정 이름은 표시용).
- 인증 DB를 읽지 못하면 로그인이 필요한 요청은 모두 거부한다(fail-closed).
"""
from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import secrets
import sqlite3
import threading
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Mapping, Protocol

from .web_history import ENV_WEB_DB

ENV_AUTH = "SERVER_GUARD_WEB_AUTH"
ENV_CLIENT_ID = "SERVER_GUARD_GITHUB_CLIENT_ID"
ENV_CLIENT_SECRET = "SERVER_GUARD_GITHUB_CLIENT_SECRET"
ENV_ALLOWED = "SERVER_GUARD_ALLOWED_GITHUB_IDS"
ENV_PUBLIC_URL = "SERVER_GUARD_WEB_PUBLIC_URL"

SESSION_COOKIE = "sg_session"
STATE_COOKIE = "sg_oauth"
SESSION_TTL = timedelta(hours=12)
STATE_TTL = timedelta(minutes=10)
AUTHORIZE_URL = "https://github.com/login/oauth/authorize"
TOKEN_URL = "https://github.com/login/oauth/access_token"
USER_URL = "https://api.github.com/user"
HTTP_TIMEOUT_S = 10

LOCAL_HOSTS = frozenset({"127.0.0.1", "localhost"})
_PUBLIC_URL = re.compile(r"(?i)https?://[A-Za-z0-9.-]+(:[0-9]{1,5})?")
_DEFAULT_PORTS = {"http": 80, "https": 443}


def normalise_public_origin(raw: str) -> str:
    """설정한 공개 주소를 **브라우저가 보내는 Origin과 같은 모양**으로 바꾼다: 스킴·호스트 소문자, 기본 포트(80·443) 생략.
    그래야 콜백 주소·허용 Origin·쿠키가 브라우저의 값과 정확히 맞는다(#215 리뷰). 형식이 틀리거나 포트가 범위 밖이면 거부한다."""
    if not _PUBLIC_URL.fullmatch(raw):
        raise AuthConfigError(f"{ENV_PUBLIC_URL}는 http(s)://호스트[:포트] 형식이어야 한다(경로 없이)")
    parts = urllib.parse.urlsplit(raw)
    scheme, host = parts.scheme.lower(), (parts.hostname or "").lower()
    try:
        port = parts.port
    except ValueError:
        raise AuthConfigError(f"{ENV_PUBLIC_URL}의 포트가 올바르지 않다") from None
    if not host or (port is not None and not 1 <= port <= 65535):
        raise AuthConfigError(f"{ENV_PUBLIC_URL}의 호스트나 포트가 올바르지 않다")
    return f"{scheme}://{host}" + ("" if port in (None, _DEFAULT_PORTS[scheme]) else f":{port}")
_SCHEMA = (
    "CREATE TABLE IF NOT EXISTS users (github_id INTEGER PRIMARY KEY, login TEXT NOT NULL, first_seen TEXT NOT NULL, last_seen TEXT NOT NULL)",
    "CREATE TABLE IF NOT EXISTS oauth_states (state_hash TEXT PRIMARY KEY, expires_at TEXT NOT NULL)",
    "CREATE TABLE IF NOT EXISTS sessions (token_hash TEXT PRIMARY KEY, github_id INTEGER NOT NULL, expires_at TEXT NOT NULL)",
    "CREATE TABLE IF NOT EXISTS plan_owners (plan_id TEXT PRIMARY KEY, github_id INTEGER NOT NULL, created_at TEXT NOT NULL)",
)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _hash(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


class AuthConfigError(RuntimeError):
    """로그인 설정이 빠졌거나 틀렸다 — 서버를 시작하지 않는다. 메시지에 비밀값을 싣지 않는다."""


class AuthStoreError(RuntimeError):
    """인증 DB를 읽거나 쓰지 못했다 — 요청을 거부한다."""


class GitHubError(RuntimeError):
    """GitHub가 코드를 받지 않았거나 응답하지 않았다."""


class LoginFailed(RuntimeError):
    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason                                          # 화면에 그대로 보내는 짧은 코드(failed | denied)


@dataclass(frozen=True)
class User:
    github_id: int
    login: str

    @property
    def approver(self) -> str:
        return f"github:{self.github_id}"


class GitHubClient(Protocol):
    def exchange(self, code: str, redirect_uri: str) -> str: ...

    def user(self, token: str) -> tuple[int, str]: ...


class UrllibGitHub:
    """GitHub OAuth 웹 흐름(GitHub App의 사용자 인증)을 표준 라이브러리로 부른다."""

    def __init__(self, client_id: str, client_secret: str):
        self._id, self._secret = client_id, client_secret

    def _json(self, req: urllib.request.Request) -> Any:
        try:
            with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT_S) as res:  # noqa: S310 — 고정된 https 주소만 부른다
                return json.load(res)
        except (urllib.error.URLError, OSError, ValueError) as exc:
            raise GitHubError(type(exc).__name__) from None

    def exchange(self, code: str, redirect_uri: str) -> str:
        body = urllib.parse.urlencode({"client_id": self._id, "client_secret": self._secret, "code": code, "redirect_uri": redirect_uri}).encode()
        data = self._json(urllib.request.Request(TOKEN_URL, data=body, headers={"Accept": "application/json"}, method="POST"))
        token = data.get("access_token") if isinstance(data, dict) else None
        if not isinstance(token, str) or not token:
            raise GitHubError(str(data.get("error", "no_token")) if isinstance(data, dict) else "no_token")
        return token

    def user(self, token: str) -> tuple[int, str]:
        data = self._json(urllib.request.Request(USER_URL, headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json",
                                                                    "X-GitHub-Api-Version": "2022-11-28"}))
        uid, login = (data.get("id"), data.get("login")) if isinstance(data, dict) else (None, None)
        if not isinstance(uid, int) or isinstance(uid, bool) or not isinstance(login, str):
            raise GitHubError("bad_user")
        return uid, login


class WebAuth:
    def __init__(self, *, enabled: bool, db_path: Path | None = None, client_id: str = "", allowed: frozenset[int] = frozenset(),
                 public_url: str = "", github: GitHubClient | None = None):
        self.enabled, self.path, self.client_id, self.allowed, self.public_url, self.github = enabled, db_path, client_id, allowed, public_url, github
        self._gh_tokens: dict[str, tuple[str, int, datetime]] = {}   # 세션 해시 → (GitHub 토큰, 숫자 ID, 세션 만료 시각) — 메모리에만(D-092 초안)
        self._gh_lock = threading.Lock()
        if not enabled:
            return
        try:
            assert db_path is not None
            db_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            with contextlib.closing(self._connect()) as db, db:
                for stmt in _SCHEMA:
                    db.execute(stmt)
            os.chmod(db_path, 0o600)
        except (OSError, sqlite3.Error) as exc:
            raise AuthConfigError(f"{ENV_WEB_DB} 파일을 열지 못했다({type(exc).__name__})") from None

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None, *, github: GitHubClient | None = None) -> "WebAuth":
        env = os.environ if env is None else env
        mode = env.get(ENV_AUTH, "").strip()
        if not mode:
            return cls(enabled=False)
        if mode != "github":
            raise AuthConfigError(f"{ENV_AUTH}는 github만 받는다")
        client_id, secret = env.get(ENV_CLIENT_ID, "").strip(), env.get(ENV_CLIENT_SECRET, "").strip()
        if not client_id or not secret:
            raise AuthConfigError(f"{ENV_CLIENT_ID}와 {ENV_CLIENT_SECRET}가 필요하다")
        parts = [p.strip() for p in env.get(ENV_ALLOWED, "").split(",") if p.strip()]
        if not parts or not all(p.isdigit() for p in parts):
            raise AuthConfigError(f"{ENV_ALLOWED}는 쉼표로 구분한 GitHub 숫자 ID 목록이어야 한다(계정 이름이 아니다)")
        public = normalise_public_origin(env.get(ENV_PUBLIC_URL, "").strip().rstrip("/"))
        if urllib.parse.urlsplit(public).hostname not in LOCAL_HOSTS and not public.startswith("https://"):
            raise AuthConfigError(f"{ENV_PUBLIC_URL}가 이 컴퓨터(127.0.0.1·localhost)가 아니면 https여야 한다(쿠키가 평문으로 오가지 않게)")
        db = env.get(ENV_WEB_DB, "").strip()
        if not db:
            raise AuthConfigError(f"로그인을 켜면 {ENV_WEB_DB}(세션·계획 주인을 둘 파일)가 필요하다")
        return cls(enabled=True, db_path=Path(db).expanduser(), client_id=client_id, allowed=frozenset(int(p) for p in parts), public_url=public,
                   github=github or UrllibGitHub(client_id, secret))

    @property
    def callback_url(self) -> str:
        return f"{self.public_url}/api/auth/callback"

    @property
    def public_origin(self) -> str:
        return self.public_url                                        # 경로 없는 scheme://host[:port] 형식만 받으므로 그대로 출처다

    @property
    def public_host(self) -> str:
        return urllib.parse.urlsplit(self.public_url).hostname or ""

    @property
    def secure_cookies(self) -> bool:
        return self.public_url.startswith("https://")

    def _connect(self) -> sqlite3.Connection:
        return sqlite3.connect(self.path, timeout=5)

    def _run(self, fn):
        try:
            with contextlib.closing(self._connect()) as db, db:
                return fn(db)
        except sqlite3.Error as exc:
            raise AuthStoreError(type(exc).__name__) from None

    # ---- 로그인 ----
    def start_login(self) -> tuple[str, str]:
        """(state, GitHub 승인 주소). state는 쿠키로도 브라우저에 준다."""
        state = secrets.token_urlsafe(32)
        expires = (_now() + STATE_TTL).isoformat()
        self._run(lambda db: (db.execute("DELETE FROM oauth_states WHERE expires_at < ?", (_now().isoformat(),)),
                              db.execute("INSERT INTO oauth_states VALUES (?, ?)", (_hash(state), expires))))
        query = urllib.parse.urlencode({"client_id": self.client_id, "redirect_uri": self.callback_url, "state": state, "allow_signup": "false"})
        return state, f"{AUTHORIZE_URL}?{query}"

    def finish_login(self, code: str, state: str, cookie_state: str) -> tuple[User, str]:
        """콜백 처리. 성공하면 (사용자, 새 세션 값). 실패는 `LoginFailed`(세션을 만들지 않는다)."""
        if not code or not state or not cookie_state or not secrets.compare_digest(state.encode(), cookie_state.encode()):
            raise LoginFailed("failed")

        def consume(db: sqlite3.Connection) -> bool:
            row = db.execute("SELECT expires_at FROM oauth_states WHERE state_hash = ?", (_hash(state),)).fetchone()
            deleted = db.execute("DELETE FROM oauth_states WHERE state_hash = ?", (_hash(state),)).rowcount
            return bool(row) and deleted == 1 and datetime.fromisoformat(row[0]) > _now()
        if not self._run(consume):
            raise LoginFailed("failed")
        assert self.github is not None
        try:
            gh_token = self.github.exchange(code, self.callback_url)
            uid, login = self.github.user(gh_token)
        except GitHubError:
            raise LoginFailed("failed") from None
        if uid not in self.allowed:
            raise LoginFailed("denied")
        token = secrets.token_urlsafe(32)
        now = _now()

        def save(db: sqlite3.Connection) -> None:
            db.execute("DELETE FROM sessions WHERE expires_at < ?", (now.isoformat(),))
            db.execute("INSERT INTO users VALUES (?, ?, ?, ?) ON CONFLICT(github_id) DO UPDATE SET login = excluded.login, last_seen = excluded.last_seen",
                       (uid, login, now.isoformat(), now.isoformat()))
            db.execute("INSERT INTO sessions VALUES (?, ?, ?)", (_hash(token), uid, (now + SESSION_TTL).isoformat()))
        self._run(save)
        with self._gh_lock:
            self._gh_tokens[_hash(token)] = (gh_token, uid, now + SESSION_TTL)   # 메모리에만 — DB에는 세션 해시만 있다
        self._purge_tokens()
        return User(uid, login), token

    def _purge_tokens(self) -> None:
        """만료된 세션·허용 목록에서 빠진 사람의 GitHub 토큰을 **모두** 지운다 — 그 세션으로 다시 요청하지 않아도 남지 않게(#227 리뷰).
        로그인·세션 확인·토큰 조회·로그아웃 때마다 부른다(메모리 사전 한 번 훑기)."""
        now = _now()
        with self._gh_lock:
            for key in [k for k, (_, uid, expires) in self._gh_tokens.items() if expires <= now or uid not in self.allowed]:
                del self._gh_tokens[key]

    def user_for(self, token: str | None) -> User | None:
        """세션 값의 사용자. 없거나 만료됐거나 허용 목록에서 빠졌으면 None. DB를 못 읽으면 `AuthStoreError`."""
        self._purge_tokens()
        if not token:
            return None
        row = self._run(lambda db: db.execute("SELECT s.github_id, s.expires_at, u.login FROM sessions s JOIN users u ON u.github_id = s.github_id "
                                              "WHERE s.token_hash = ?", (_hash(token),)).fetchone())
        if row is None or datetime.fromisoformat(row[1]) <= _now() or row[0] not in self.allowed:
            return None
        return User(row[0], row[2])

    def github_token_for(self, token: str | None) -> str | None:
        """세션의 GitHub 토큰(메모리). 세션이 없거나 만료됐거나 허용 목록에서 빠졌으면 지우고 None. 로그인을 끈 서버는 늘 None."""
        if not self.enabled or not token:
            return None
        key = _hash(token)
        if self.user_for(token) is None:
            with self._gh_lock:
                self._gh_tokens.pop(key, None)
            return None
        with self._gh_lock:
            entry = self._gh_tokens.get(key)
        return entry[0] if entry else None

    def logout(self, token: str | None) -> None:
        self._purge_tokens()
        if token:
            with self._gh_lock:
                self._gh_tokens.pop(_hash(token), None)
            self._run(lambda db: db.execute("DELETE FROM sessions WHERE token_hash = ?", (_hash(token),)))

    # ---- 계획 주인 ----
    def set_owner(self, plan_id: str, user: User) -> None:
        self._run(lambda db: db.execute("INSERT INTO plan_owners VALUES (?, ?, ?) ON CONFLICT(plan_id) DO NOTHING",
                                        (plan_id, user.github_id, _now().isoformat())))

    def owns(self, user: User, plan_id: str) -> bool:
        row = self._run(lambda db: db.execute("SELECT github_id FROM plan_owners WHERE plan_id = ?", (plan_id,)).fetchone())
        return row is not None and row[0] == user.github_id


def restrict_demo_tools(env: Mapping[str, str] | None = None) -> bool:
    """로그인 없는 로컬 환경에서만 시연용 도구를 허용한다."""
    env = os.environ if env is None else env
    if env.get(ENV_AUTH, "").strip():
        return True
    raw = env.get(ENV_PUBLIC_URL, "").strip()
    if not raw:
        return False
    try:
        origin = normalise_public_origin(raw.rstrip("/"))
    except AuthConfigError:
        return True
    return urllib.parse.urlsplit(origin).hostname not in LOCAL_HOSTS
