"""여러 작업 프로세스가 함께 쓰는 세션 회수·요청 한도(`web_worker_guard`)를 실제 ASGI 앱 바깥에 건다.

`SERVER_GUARD_SESSION_GUARD_DB`가 있고 로그인을 켠 서버에서만 붙는다. 한도는 `SERVER_GUARD_WEB_LIMITS`(#436)를 함께 쓴다.
- 로그인(콜백) 때 그 세션에 지금의 회수 세대를 적는다. 요청마다, 그리고 응답을 내보내기 직전에 다시 대조한다.
- 회수하면 진행 중인 응답도 내보내지 않는다(403). 적힌 세대가 없는 세션(가드를 켜기 전의 것)은 다시 로그인한다.
- 회수 명령은 진행 중인 요청이 끝난 뒤에 완료된다. 완료 뒤에는 회수 전 세션으로 시작되는 호출(외부 호출·상태 변경)이 없다.
  회수가 끝난 뒤의 요청은 세션이 지워져 401이고, 세션 행이 남았으면 403이다.
- 로그인하지 않은 요청과 공개 경로는 앱의 지금 응답(401 등)을 그대로 둔다.
- 계획 소유·승인자를 확인하는 곳(`api._own`·`api._approver`)에서 한 번 더 대조한다. 이미 시작한 조치는 끊지 않고 끝까지 기다린다.
운영 명령: python -m server_guard.web_session_guard {revoke,clear-slots}
"""
import argparse
import fcntl
import hashlib
import json
import logging
import os
import secrets
import sqlite3
import sys
import time
from contextlib import closing, contextmanager, nullcontext
from http.cookies import SimpleCookie

from starlette.requests import HTTPConnection

from .web_auth import SESSION_COOKIE, SESSION_TTL, AuthConfigError, AuthStoreError, WebAuth
from .web_limits import Budget, category
from .web_worker_guard import GuardedRequests, WorkerGuard

ENV_DB = "SERVER_GUARD_SESSION_GUARD_DB"
ENV_LIMITS = "SERVER_GUARD_WEB_LIMITS"
ENV_MAX_AGE = "SERVER_GUARD_SESSION_MAX_SECONDS"
CALLBACK = "/api/auth/callback"
UNGUARDED = frozenset({"/api/health", "/api/auth/me", "/api/auth/logout"})
RESPONSE_LIMIT = 8 * 1024 * 1024
_log = logging.getLogger(__name__)


class SessionGuardConfigError(Exception):
    pass


class Bindings:
    """세션 값의 해시 → (회원, 발급 때의 회수 세대, 발급 시각). 세션 값 자체는 저장하지 않는다."""

    def __init__(self, path):
        self.path = path
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("CREATE TABLE IF NOT EXISTS guard_sessions(token_hash TEXT PRIMARY KEY, member INTEGER NOT NULL, "
                       "epoch INTEGER NOT NULL, issued REAL NOT NULL)")

    def add(self, token, member, epoch, issued):
        with closing(sqlite3.connect(self.path, timeout=5)) as db, db:
            db.execute("DELETE FROM guard_sessions WHERE issued<?", (issued - SESSION_TTL.total_seconds(),))
            db.execute("INSERT OR REPLACE INTO guard_sessions VALUES(?,?,?,?)", (_hash(token), member, epoch, issued))

    def get(self, token):
        with closing(sqlite3.connect(self.path, timeout=5)) as db, db:
            return db.execute("SELECT member, epoch, issued FROM guard_sessions WHERE token_hash=?", (_hash(token),)).fetchone()


def _hash(token):
    return hashlib.sha256(token.encode()).hexdigest()


def _cookie(scope):
    """앱(`request.cookies`)과 **같은 해석기**로 읽는다. 다르게 읽으면 가드는 익명으로 넘기고 앱은 로그인으로 처리한다."""
    return HTTPConnection(scope).cookies.get(SESSION_COOKIE)


@contextmanager
def _operations(path, member, epoch, *, drain=False):
    """(회원, 회수 세대)의 실행 중 조치 잠금. 요청은 실행부터 전송까지 공유로 잡고, 회수는 배타로 기다린다.

    세대마다 파일이 달라, 회수 뒤에 다시 로그인한 세션이 이전 세대의 회수를 굶기지 않는다.
    """
    key = hashlib.sha256(f"{member}:{epoch}".encode()).hexdigest()
    fd = os.open(f"{os.path.realpath(path)}.operate.{key}", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX if drain else fcntl.LOCK_SH | fcntl.LOCK_NB)
        yield
    finally:
        os.close(fd)


def revoke(guard, member, revoke_user):
    """세대를 올려 새 조치를 막고 세션을 지운 뒤, 이전 세대로 실행 중인 조치가 끝나야 돌아온다."""
    guard.revoke(member, revoke_user)
    for epoch in range(guard.epoch(member)):
        with _operations(guard.path, member, epoch, drain=True):
            pass


class SessionGuard:
    def __init__(self, app, *, auth, guard, bindings, policy, max_age):
        self.app, self.auth, self.guard, self.bindings = app, auth, guard, bindings
        self.guarded = GuardedRequests(self._bind_new_sessions, guard=guard, category=self.group, policy=policy, resolve=self.resolve,
                                       rotate_after=max_age, response_limit=RESPONSE_LIMIT, diagnostic=self._diagnostic)

    @staticmethod
    def group(path):
        if not path.startswith("/api/") or path in UNGUARDED:
            return None
        return category(path) or "session"

    @staticmethod
    def _diagnostic(trace, group, status):
        _log.info("guarded request %s group=%s status=%s", trace, group, status)

    def resolve(self, scope):
        token = _cookie(scope)
        user = self.auth.user_for(token) if token else None
        row = self.bindings.get(token) if user else None
        if row is None or row[0] != user.github_id:
            return None
        return row

    async def _bind_new_sessions(self, scope, receive, send):
        if scope["path"].rstrip("/") != CALLBACK:
            return await self.app(scope, receive, send)

        async def tap(message):
            if message["type"] == "http.response.start":
                for name, value in message.get("headers", ()):
                    if name.lower() == b"set-cookie":
                        self._bind(value.decode("latin-1"))
            await send(message)

        await self.app(scope, receive, tap)

    def _bind(self, header):
        jar = SimpleCookie()
        jar.load(header)
        token = jar[SESSION_COOKIE].value if SESSION_COOKIE in jar else ""
        user = self.auth.user_for(token) if token else None
        if user is not None:
            self.bindings.add(token, user.github_id, self.guard.epoch(user.github_id), self.guard.clock())

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["method"] == "OPTIONS":
            return await self.app(scope, receive, send)
        group = self.group(scope["path"].rstrip("/"))
        if group is None:
            return await self.app(scope, receive, send)
        running = nullcontext()
        if group not in ("login", "callback"):
            token = _cookie(scope)
            try:
                user = self.auth.user_for(token) if token else None
                bound = self.bindings.get(token) if user else None
            except (AuthStoreError, sqlite3.Error):
                return await _answer(send, group, 503, "로그인 정보를 확인하지 못했어요. 잠시 뒤 다시 시도해 주세요.")
            if user is None:
                # 지금 계약대로 앱이 401을 답한다. 가드가 확인하지 못한 쿠키는 앱에 넘기지 않는다.
                bare = [(k, v) for k, v in scope["headers"] if k.lower() != b"cookie"]
                return await self.app(dict(scope, headers=bare), receive, send)
            if bound is None:
                return await _answer(send, group, 401, "다시 로그인해 주세요.")
            member, epoch, _ = bound
            if epoch == self.guard.epoch(member):                  # 지난 세대는 잠금 없이 넘긴다(안에서 거절)
                running = _operations(self.guard.path, member, epoch)
        try:
            # 잠금을 잡은 **뒤에** 안쪽 검사가 세대를 다시 읽는다. 그래서 회수 완료 뒤에 시작되는 조치가 없다.
            with running:
                await self.guarded(scope, receive, send)
        except BlockingIOError:                                    # 회수가 마무리되는 순간
            await _answer(send, group, 403, "권한이 회수됐어요. 다시 로그인해 주세요.")


async def _answer(send, group, status, detail):
    """가드가 직접 만드는 거절. 다른 응답처럼 추적 ID를 달고 진단 로그를 남긴다."""
    trace = secrets.token_hex(16)
    body = json.dumps({"detail": detail}, ensure_ascii=False).encode()
    await send({"type": "http.response.start", "status": status, "headers": [
        (b"content-type", b"application/json"), (b"cache-control", b"no-store"), (b"x-request-id", trace.encode()),
        (b"content-length", str(len(body)).encode())]})
    await send({"type": "http.response.body", "body": body})
    SessionGuard._diagnostic(trace, group, status)


def _policy(raw):
    try:
        data = json.loads(raw)
        budgets = {name: Budget(**data[name]) for name in ("login", "upload", "github", "approval")}
    except (ValueError, KeyError, TypeError) as exc:
        raise SessionGuardConfigError(f"{ENV_LIMITS}를 읽지 못했다({type(exc).__name__})") from None
    return {**budgets, "callback": budgets["login"], "session": None}


def install(app, *, auth, env=None):
    """설정이 없으면 아무것도 붙이지 않는다. 있는데 조건이 안 맞으면 시작하지 않는다."""
    env = os.environ if env is None else env
    path = env.get(ENV_DB, "").strip()
    if not path:
        return False
    if not auth.enabled:
        raise SessionGuardConfigError(f"{ENV_DB}는 로그인을 켠 서버에서만 쓴다")
    policy = _policy(env.get(ENV_LIMITS, ""))
    try:
        max_age = int(env.get(ENV_MAX_AGE, int(SESSION_TTL.total_seconds())))
        if max_age <= 0:
            raise ValueError
        guard, bindings = WorkerGuard(path), Bindings(path)
        os.chmod(path, 0o600)
    except (ValueError, OSError, sqlite3.Error) as exc:
        raise SessionGuardConfigError(f"세션 가드를 준비하지 못했다({type(exc).__name__})") from None
    app.add_middleware(SessionGuard, auth=auth, guard=guard, bindings=bindings, policy=policy, max_age=max_age)
    return True


def main(argv=None, env=None):
    env = os.environ if env is None else env
    parser = argparse.ArgumentParser(prog="python -m server_guard.web_session_guard")
    sub = parser.add_subparsers(dest="command", required=True)
    revoke = sub.add_parser("revoke", help="회원의 모든 세션과 진행 중인 응답을 막는다")
    revoke.add_argument("--member", type=int, required=True, help="GitHub 숫자 사용자 ID")
    sub.add_parser("clear-slots", help="서버를 모두 멈춘 뒤, 죽은 프로세스가 남긴 처리 중 칸을 비운다")
    args = parser.parse_args(argv)
    path = env.get(ENV_DB, "").strip()
    if not path:
        print(f"{ENV_DB}를 설정한다", file=sys.stderr)
        return 2
    try:
        guard = WorkerGuard(path, clock=time.time)
        if args.command == "revoke":
            auth = WebAuth.from_env(env)
            if not auth.enabled:
                print("로그인 설정(서버와 같은 환경 변수)이 필요하다", file=sys.stderr)
                return 2
            revoke(guard, args.member, auth.revoke_user)          # 실행 중인 조치가 끝날 때까지 기다린다
        else:
            with guard.transaction() as db:
                db.execute("UPDATE web_slots SET active=0")
    except (AuthConfigError, AuthStoreError, sqlite3.Error, OSError) as exc:
        print(f"실패: {type(exc).__name__}", file=sys.stderr)
        return 1
    print("ok")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
