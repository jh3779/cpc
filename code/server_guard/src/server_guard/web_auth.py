"""웹 GitHub 로그인(GitHub App의 사용자 인증) — 허용 목록에 든 사람과 기관 회원만, 자기 계획만.

`SERVER_GUARD_WEB_AUTH=github`일 때만 켠다(기본 꺼짐 = 로컬 단일 사용자 동작 그대로). 켜면 아래가 모두 있어야 하고, 하나라도
없거나 형식이 틀리면 **서버를 시작하지 않는다**: 앱의 Client ID·Client secret, 허용할 GitHub 숫자 ID 목록, 공개 주소, 기록 DB(파일이나 공용 DB).

- 로그인: state를 **DB(해시, 10분, 1회용)와 브라우저 쿠키 양쪽**에 두고 콜백에서 대조한다(남의 로그인을 끝내게 하는 위조 방지).
- 토큰 교환·사용자 조회는 표준 라이브러리로 GitHub를 부른다. GitHub 토큰은 **DB·파일에 쓰지 않는다** — 저장소 목록(D-092 초안)을 위해
  서버 **메모리에만** 세션별로 두고, 로그아웃·세션 만료·허용 목록 제외·서버 재시작 때 사라진다.
- 세션: 무작위 값을 `HttpOnly`·`SameSite=Lax` 쿠키로 주고 DB에는 SHA-256 해시만 둔다. 절대 만료 12시간.
- 판단은 바뀌지 않는 **숫자 ID**로 한다(계정 이름은 표시용).
- 인증 DB를 읽지 못하면 로그인이 필요한 요청은 모두 거부한다(fail-closed).
- `SERVER_GUARD_DB`(공용 DB 주소)가 있으면 사용자·로그인 시도·세션·계획 주인을 **공용 DB에만** 적고 읽는다. 공용 DB에 닿지 못해도
  파일로 넘어가지 않고 거부한다. 파일의 세션은 옮기지 않으므로 모두 다시 로그인한다(D-131 ⑤). 이때 `SERVER_GUARD_WEB_DB`는 없어도 된다.
  파일 설정도 함께 주면 켤 때 옮기지 않은 계획이 있는지, 파일로 되돌렸던 적이 있는지 본다. 파일 설정이 없으면 둘 다 알 수 없다.
- 공용 DB가 있으면 활성 기관 회원도 로그인한다(#603). 회원인지는 요청마다 세션을 확인한 **뒤에** 한 번 읽는다(허용 목록에 든 사람은 읽지
  않는다). 회원이 쓸 수 있는 범위(`User.reach`)는 `member_reach`가 정하고 `api`가 경로마다 막는다.
"""
from __future__ import annotations

import base64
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
from typing import Any, Callable, Mapping, Protocol

from .db import ENV_DB, Database
from .login_store import SharedLogins
from .member_reach import ALL, MemberReach
from .plan_owner_store import PlanOwnerRefused, SharedPlanOwners
from .web_history import ENV_AUTH, ENV_WEB_DB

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
    "CREATE TABLE IF NOT EXISTS session_activity (token_hash TEXT PRIMARY KEY, seen_at TEXT NOT NULL)",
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
    def __init__(self, reason: str, token: str | None = None):
        super().__init__(reason)
        self.reason = reason                                          # 화면에 그대로 보내는 짧은 코드(failed | denied | 초대로 가입하지 못한 이유)
        self.token = token                                            # 가입은 못 했지만 이미 쓰던 사람이라 로그인은 됐다 — 새 세션 값


@dataclass(frozen=True)
class User:
    github_id: int
    login: str
    reach: str = ALL                                                  # 쓸 수 있는 범위(`member_reach`)

    @property
    def approver(self) -> str:
        return f"github:{self.github_id}"


Join = Callable[[int, str], "str | None"]                             # (GitHub 숫자 ID, 계정 이름)으로 가입시킨다. 못 했으면 이유 코드


class GitHubClient(Protocol):
    def exchange(self, code: str, redirect_uri: str, *, code_verifier: str | None = None) -> str: ...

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

    def exchange(self, code: str, redirect_uri: str, *, code_verifier: str | None = None) -> str:
        body = urllib.parse.urlencode({"client_id": self._id, "client_secret": self._secret, "code": code, "redirect_uri": redirect_uri,
                                       **({"code_verifier": code_verifier} if code_verifier else {})}).encode()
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


class _FileLogins:
    """로그인 시도와 세션을 웹 서버의 파일에 적고 읽는다. 하는 일은 `login_store.SharedLogins`와 같다."""

    def __init__(self, run):
        self._run = run

    def add_state(self, state_hash: str, expires: datetime, now: datetime) -> None:
        self._run(lambda db: (db.execute("DELETE FROM oauth_states WHERE expires_at < ?", (now.isoformat(),)),
                              db.execute("INSERT INTO oauth_states VALUES (?, ?)", (state_hash, expires.isoformat()))))

    def take_state(self, state_hash: str) -> str | None:
        def consume(db: sqlite3.Connection) -> str | None:
            row = db.execute("SELECT expires_at FROM oauth_states WHERE state_hash = ?", (state_hash,)).fetchone()
            deleted = db.execute("DELETE FROM oauth_states WHERE state_hash = ?", (state_hash,)).rowcount
            return row[0] if row and deleted == 1 else None
        return self._run(consume)

    def save(self, token_hash: str, previous_hash: str, github_id: int, login: str, now: datetime, expires: datetime) -> None:
        def save(db: sqlite3.Connection) -> None:
            db.execute("DELETE FROM sessions WHERE expires_at <= ? OR token_hash = ?", (now.isoformat(), previous_hash))
            db.execute("DELETE FROM session_activity WHERE token_hash NOT IN (SELECT token_hash FROM sessions)")
            db.execute("INSERT INTO session_activity VALUES (?, ?)", (token_hash, now.isoformat()))
            db.execute("INSERT INTO users VALUES (?, ?, ?, ?) ON CONFLICT(github_id) DO UPDATE SET login = excluded.login, last_seen = excluded.last_seen",
                       (github_id, login, now.isoformat(), now.isoformat()))
            db.execute("INSERT INTO sessions VALUES (?, ?, ?)", (token_hash, github_id, expires.isoformat()))
        self._run(save)

    def use(self, token_hash: str, valid, clock) -> tuple[int, str] | None:
        def check(db):
            db.execute("BEGIN IMMEDIATE")
            now = clock()
            row = db.execute("""SELECT s.github_id, s.expires_at, u.login, a.seen_at
                FROM sessions s JOIN users u ON u.github_id=s.github_id
                LEFT JOIN session_activity a ON a.token_hash=s.token_hash WHERE s.token_hash=?""", (token_hash,)).fetchone()
            if row is None:
                return None
            uid, expires_at, login, seen_at = row
            if not valid(uid, expires_at, seen_at, now):
                db.execute("DELETE FROM sessions WHERE token_hash=?", (token_hash,))
                db.execute("DELETE FROM session_activity WHERE token_hash=?", (token_hash,))
                return None
            db.execute("UPDATE session_activity SET seen_at=? WHERE token_hash=?", (now.isoformat(), token_hash))
            return uid, login
        return self._run(check)

    def peek(self, token_hash: str) -> tuple[int, str, str | None] | None:
        return self._run(lambda db: db.execute("""SELECT s.github_id, s.expires_at, a.seen_at FROM sessions s
            LEFT JOIN session_activity a ON a.token_hash=s.token_hash WHERE s.token_hash=?""", (token_hash,)).fetchone())

    def revoke(self, github_id: int) -> None:
        def revoke(db):
            db.execute("DELETE FROM session_activity WHERE token_hash IN (SELECT token_hash FROM sessions WHERE github_id=?)", (github_id,))
            db.execute("DELETE FROM sessions WHERE github_id=?", (github_id,))
        self._run(revoke)

    def remove(self, token_hash: str) -> None:
        self._run(lambda db: (db.execute("DELETE FROM sessions WHERE token_hash = ?", (token_hash,)),
                              db.execute("DELETE FROM session_activity WHERE token_hash = ?", (token_hash,))))


class WebAuth:
    def __init__(self, *, enabled: bool, db_path: Path | None = None, client_id: str = "", allowed: frozenset[int] = frozenset(),
                 public_url: str = "", github: GitHubClient | None = None, plans: SharedPlanOwners | None = None,
                 logins: SharedLogins | None = None, reach: Callable[[int], str | None] | None = None):
        self.enabled, self.path, self.client_id, self.allowed, self.public_url, self.github = enabled, db_path, client_id, allowed, public_url, github
        self._gh_tokens: dict[str, tuple[str, int, datetime]] = {}   # 세션 해시 → (GitHub 토큰, 숫자 ID, 세션 만료 시각) — 메모리에만(D-092 초안)
        self._gh_lock = threading.Lock()
        self._plans, self._member_reach = plans, reach
        self._shared_logins, self._file_logins = logins, _FileLogins(self._run)
        self._settling, self._settled = threading.Lock(), False
        self._pkce: dict[str, tuple[str, datetime, Join | None]] = {}   # state 해시 → (검증값, 만료 시각, 초대로 시작했으면 가입시키는 함수)
        self.idle_timeout = timedelta(minutes=30)
        if not enabled:
            return
        if db_path is None:                                           # 공용 DB만 쓴다 — 표를 읽을 수 있는지만 본다
            assert plans is not None and logins is not None
            self._require_moved(plans)
            return
        try:
            db_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            with contextlib.closing(self._connect()) as db, db:
                for stmt in _SCHEMA:
                    db.execute(stmt)
            os.chmod(db_path, 0o600)
        except (OSError, sqlite3.Error) as exc:
            raise AuthConfigError(f"{ENV_WEB_DB} 파일을 열지 못했다({type(exc).__name__})") from None
        if plans is not None:
            self._require_moved(plans)

    def _drop_sessions_of_the_other_store(self) -> None:
        """로그인을 두는 곳이 바뀌었으면 앞서 쓰던 세션을 못 쓰게 한다 — 그사이 회수한 사람의 옛 세션이 되살아나지 않게.
        서버를 켤 때가 아니라 로그인 정보를 처음 쓰기 직전에 한다: 다른 설정이 틀려 시작하지 못하거나 설치 전에 불러와 보기만 하면 지우지 않는다.
        파일의 `user_version`이 1이면 파일에 로그인을 두고 마지막으로 쓴 것이다. 공용 DB의 행은 이 표시를 보고 공용 DB를 다시 쓸 때 지운다."""
        with self._settling:
            if self._settled or self.path is None:                    # 파일이 없으면 되돌렸던 흔적도 없다(되돌렸다면 `--add-plans`가 세션을 지운다)
                return
            with contextlib.closing(self._connect()) as db, db:
                if self._shared_logins is None:
                    db.execute("PRAGMA user_version = 1")
                else:
                    if db.execute("PRAGMA user_version").fetchone()[0] == 1:
                        self._shared_logins.clear()
                    db.execute("DELETE FROM sessions")
                    db.execute("DELETE FROM session_activity")
                    db.execute("PRAGMA user_version = 0")
            self._settled = True

    def _require_moved(self, plans: SharedPlanOwners) -> None:
        """옮기지 않은 계획이 있으면 시작하지 않는다 — 그 계획은 주인에게도 404가 된다."""
        old = self._run(lambda db: db.execute("SELECT plan_id, github_id FROM plan_owners").fetchall()) if self.path else []
        try:
            left = plans.not_moved(old)
        except Exception as exc:                                     # 드라이버 문구에는 접속 정보가 들어 있을 수 있다
            raise AuthConfigError(f"{ENV_DB}의 계획 표를 읽지 못했다({type(exc).__name__})") from None
        if left:
            raise AuthConfigError(f"{ENV_WEB_DB}에 공용 DB로 옮기지 않은 계획이 {left}개 있다 — `python -m server_guard.db_migrate`로 먼저 옮긴다"
                                  "(공용 DB를 이미 쓴 적이 있으면 `--add-plans`를 붙인다)")

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None, *, github: GitHubClient | None = None) -> "WebAuth":
        env = os.environ if env is None else env
        mode = env.get(ENV_AUTH, "").strip()
        if not mode:
            require_login_for_public_address(env)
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
        shared = env.get(ENV_DB, "").strip()
        if not db and not shared:
            raise AuthConfigError(f"로그인을 켜면 {ENV_WEB_DB}(세션·계획 주인을 둘 파일)나 {ENV_DB}(공용 DB 주소)가 필요하다")
        plans = logins = reach = None
        if shared:
            try:
                database = Database(shared)
            except Exception as exc:
                raise AuthConfigError(f"{ENV_DB}가 올바르지 않다({type(exc).__name__})") from None
            plans, logins, reach = SharedPlanOwners(database), SharedLogins(database), MemberReach(database)
        idle = env.get("SERVER_GUARD_IDLE_SECONDS")                   # 옛 세션은 로그인 정보를 처음 쓰기 직전에 지운다. 틀린 설정은 그 전에 여기서 거른다
        if idle and (not idle.isascii() or not idle.isdecimal() or not 0 < int(idle) <= SESSION_TTL.total_seconds()):
            raise AuthConfigError("invalid idle timeout")
        auth = cls(enabled=True, db_path=Path(db).expanduser() if db else None, client_id=client_id, allowed=frozenset(int(p) for p in parts), public_url=public,
                   github=github or UrllibGitHub(client_id, secret), plans=plans, logins=logins, reach=reach)
        if idle:
            auth.idle_timeout = timedelta(seconds=int(idle))
        return auth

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

    def _logins(self, fn):
        """공용 DB를 쓰면 공용 DB에서만 한다. 실패해도 파일로 넘어가지 않는다."""
        if not self._settled:
            try:
                self._drop_sessions_of_the_other_store()
            except Exception as exc:                                 # 옛 세션을 지우지 못하면 로그인도 받지 않는다
                raise AuthStoreError(type(exc).__name__) from None
        if self._shared_logins is None:
            return fn(self._file_logins)
        try:
            return fn(self._shared_logins)
        except Exception as exc:                                     # 드라이버 문구에는 접속 정보가 들어 있을 수 있다
            raise AuthStoreError(type(exc).__name__) from None

    # ---- 로그인 ----
    def start_login(self, join: Join | None = None) -> tuple[str, str]:
        """state와 승인 주소를 만든다. PKCE 검증값은 같은 프로세스에서 한 번만 교환한다.
        `join`은 GitHub 확인이 끝난 뒤 한 번 부른다. 적은 이름과 동의도 검증값처럼 이 프로세스의 메모리에만 있다."""
        state = secrets.token_urlsafe(32)
        expires = _now() + STATE_TTL
        self._logins(lambda logins: logins.add_state(_hash(state), expires, _now()))
        verifier = secrets.token_urlsafe(48)
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
        with self._gh_lock:
            self._pkce = {k: v for k, v in self._pkce.items() if v[1] > _now()}
            self._pkce[_hash(state)] = (verifier, expires, join)
        query = urllib.parse.urlencode({"code_challenge": challenge, "code_challenge_method": "S256",
                                        "client_id": self.client_id, "redirect_uri": self.callback_url, "state": state, "allow_signup": "false"})
        return state, f"{AUTHORIZE_URL}?{query}"

    def finish_login(self, code: str, state: str, cookie_state: str, *, previous: str | None = None) -> tuple[User, str]:
        """콜백 처리. 성공하면 (사용자, 새 세션 값). 실패는 `LoginFailed`다. 세션은 만들지 않는다. 다만 초대로 가입하지 못한 사람이 이미
        회원이거나 허용 목록에 있으면 로그인은 시키고 `LoginFailed.token`에 세션 값을 싣는다."""
        if not code or not state or not cookie_state or not secrets.compare_digest(state.encode(), cookie_state.encode()):
            raise LoginFailed("failed")
        expires_at = self._logins(lambda logins: logins.take_state(_hash(state)))
        if expires_at is None or datetime.fromisoformat(expires_at) <= _now():
            raise LoginFailed("failed")
        assert self.github is not None
        try:
            with self._gh_lock:
                proof = self._pkce.pop(_hash(state), None)
            if proof is None or proof[1] <= _now():
                raise LoginFailed("failed")
            gh_token = self.github.exchange(code, self.callback_url, code_verifier=proof[0])
            uid, login = self.github.user(gh_token)
        except GitHubError:
            raise LoginFailed("failed") from None
        try:
            notice = proof[2](uid, login) if proof[2] else None
        except Exception as exc:                                     # 드라이버 문구에는 접속 정보가 들어 있을 수 있다
            raise AuthStoreError(type(exc).__name__) from None
        reach = self._reach(uid)
        if reach is None:
            raise LoginFailed(notice or "denied")
        token = secrets.token_urlsafe(32)
        now = _now()
        self._logins(lambda logins: logins.save(_hash(token), _hash(previous or ""), uid, login, now, now + SESSION_TTL))
        with self._gh_lock:
            if previous:
                self._gh_tokens.pop(_hash(previous), None)
            self._gh_tokens[_hash(token)] = (gh_token, uid, now + SESSION_TTL)   # 메모리에만 — DB에는 세션 해시만 있다
        self._purge_tokens()
        if notice:
            raise LoginFailed(notice, token)
        return User(uid, login, reach), token

    def _reach(self, uid: int) -> str | None:
        """이 사람이 쓸 수 있는 범위. 허용 목록에도 없고 활성 회원도 아니면 None."""
        if uid in self.allowed:
            return ALL
        if self._member_reach is None:
            return None
        try:
            return self._member_reach(uid)
        except Exception as exc:                                     # 드라이버 문구에는 접속 정보가 들어 있을 수 있다
            raise AuthStoreError(type(exc).__name__) from None

    def _purge_tokens(self) -> None:
        """만료된 세션·허용 목록에서 빠진 사람의 GitHub 토큰을 **모두** 지운다 — 그 세션으로 다시 요청하지 않아도 남지 않게(#227 리뷰).
        로그인·세션 확인·토큰 조회·로그아웃 때마다 부른다(메모리 사전 한 번 훑기).
        기관 회원도 로그인하는 서버에서는 만료만 본다 — 회원인지는 DB에 물어야 해서, 회원이 아니게 된 사람의 토큰은 `revoke_user`나 그 사람의
        다음 요청 때 지운다. 그 전에도 그 사람의 요청은 막혀 토큰을 쓸 수 없다."""
        now, only_allowed = _now(), self._member_reach is None
        with self._gh_lock:
            for key in [k for k, (_, uid, expires) in self._gh_tokens.items() if expires <= now or (only_allowed and uid not in self.allowed)]:
                del self._gh_tokens[key]

    def user_for(self, token: str | None) -> User | None:
        """세션 값의 사용자. 없거나 만료됐거나, 허용 목록에도 없고 활성 회원도 아니면 None. DB를 못 읽으면 `AuthStoreError`."""
        self._purge_tokens()
        if not token:
            return None
        key = _hash(token)
        found = self._logins(lambda logins: logins.use(key, self._valid, _now))
        reach = self._reach(found[0]) if found else None              # 세션 행을 잠근 트랜잭션 안에서 다른 연결로 읽지 않는다
        user = User(*found, reach) if found and reach else None
        if found and user is None:
            self._logins(lambda logins: logins.remove(key))
        if user is None:
            with self._gh_lock:
                self._gh_tokens.pop(key, None)
        return user

    def revoke_user(self, uid: int) -> None:
        """소속 또는 권한 변경 시 호출한다. 다음 요청에는 다시 로그인해야 한다."""
        self._logins(lambda logins: logins.revoke(uid))
        with self._gh_lock:
            self._gh_tokens = {k: v for k, v in self._gh_tokens.items() if v[1] != uid}

    def github_token_for(self, token: str | None) -> str | None:
        """세션의 GitHub 토큰(메모리). `user_for`가 None인 세션이면 지우고 None. 로그인을 끈 서버는 늘 None."""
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
            self._logins(lambda logins: logins.remove(_hash(token)))

    # ---- 계획 주인 ----
    def set_owner(self, plan_id: str, user: User, *, member_id: str | None = None, cloud_account_id: str | None = None) -> None:
        """기관 계획은 회원 번호와 클라우드 계정 번호를 함께 넘긴다(공용 DB에만 적을 수 있다). 적지 못하면 `AuthStoreError`."""
        if self._plans is not None:
            self._shared(lambda plans: plans.set_owner(plan_id, user.github_id, user.login, _now(), member_id=member_id,
                                                       cloud_account_id=cloud_account_id))
            return
        if member_id is not None or cloud_account_id is not None:
            raise ValueError(f"기관 계획은 {ENV_DB}가 있어야 적을 수 있다")
        self._run(lambda db: db.execute("INSERT INTO plan_owners VALUES (?, ?, ?) ON CONFLICT(plan_id) DO NOTHING",
                                        (plan_id, user.github_id, _now().isoformat())))

    def owns(self, user: User, plan_id: str) -> bool:
        if self._plans is not None:
            return self._shared(lambda plans: plans.owns(user.github_id, plan_id))
        row = self._run(lambda db: db.execute("SELECT github_id FROM plan_owners WHERE plan_id = ?", (plan_id,)).fetchone())
        return row is not None and row[0] == user.github_id

    def _shared(self, fn):
        try:
            return fn(self._plans)
        except PlanOwnerRefused as exc:
            raise AuthStoreError(str(exc)) from None
        except ValueError:                                           # 인자를 잘못 넘긴 코드
            raise
        except Exception as exc:
            raise AuthStoreError(type(exc).__name__) from None

    def _valid(self, uid: int, expires_at: str, seen_at: str | None, now: datetime) -> bool:
        return (datetime.fromisoformat(expires_at) > now
                and bool(seen_at) and datetime.fromisoformat(seen_at) + self.idle_timeout > now)

    def session_member(self, token: str | None) -> int | None:
        """유효한 세션의 GitHub 숫자 ID. `user_for`와 같은 조건을 보지만 **읽기만 한다** — 한도에 걸려 거절할 요청이 유휴 만료를 늦추지 않게."""
        if not token:
            return None
        row = self._logins(lambda logins: logins.peek(_hash(token)))
        return row[0] if row and self._valid(*row, _now()) and self._reach(row[0]) else None


def require_login_for_public_address(env: Mapping[str, str]) -> None:
    """로그인 없는 서버는 이 컴퓨터에서만 쓴다 — 공개 주소를 정했으면 로그인도 켜야 뜬다. 파일이나 클라우드를 건드리지 않으므로 서버 준비보다 먼저 부를 수 있다."""
    if not env.get(ENV_AUTH, "").strip() and restrict_demo_tools(env):
        raise AuthConfigError(f"{ENV_PUBLIC_URL}가 이 컴퓨터(127.0.0.1·localhost)의 주소가 아니면 {ENV_AUTH}=github이 필요하다(로그인 없이는 누구나 승인할 수 있다)")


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
