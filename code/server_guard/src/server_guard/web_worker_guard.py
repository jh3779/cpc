"""공유 저장소가 필요한 웹 요청 제한과 권한 회수의 로컬 SQLite 구현."""
from contextlib import closing, contextmanager
import math
import secrets
import sqlite3
import time


class RequestLimited(Exception):
    def __init__(self, retry_after):
        super().__init__("request limit")
        self.retry_after = retry_after


class WorkerGuard:
    def __init__(self, path, *, clock=time.time):
        self.path, self.clock = path, clock
        with closing(sqlite3.connect(path)) as db:
            db.executescript("""
            CREATE TABLE IF NOT EXISTS web_slots(
                token TEXT PRIMARY KEY, category TEXT NOT NULL, issued REAL NOT NULL, active INTEGER NOT NULL);
            CREATE INDEX IF NOT EXISTS web_slot_time ON web_slots(category, issued);
            CREATE TABLE IF NOT EXISTS web_epochs(
                member INTEGER PRIMARY KEY, epoch INTEGER NOT NULL);
            """)

    @contextmanager
    def transaction(self):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            yield db

    @contextmanager
    def slot(self, category, budget):
        """유실된 활성 슬롯은 임의의 시간 경과만으로 풀지 않는다."""
        if category not in {"login", "callback", "upload", "github", "approval"}:
            raise ValueError("unknown category")
        token = secrets.token_hex(16)
        with self.transaction() as db:
            now = self.clock()
            cutoff = now - budget.seconds
            db.execute("DELETE FROM web_slots WHERE category=? AND active=0 AND issued<=?", (category, cutoff))
            recent, oldest = db.execute("SELECT count(*),min(issued) FROM web_slots WHERE category=? AND issued>?",
                                        (category, cutoff)).fetchone()
            if recent >= budget.requests:
                raise RequestLimited(max(1, math.ceil(oldest - cutoff)))
            active, = db.execute("SELECT count(*) FROM web_slots WHERE category=? AND active=1", (category,)).fetchone()
            if active >= budget.concurrent:
                raise RequestLimited(1)
            db.execute("INSERT INTO web_slots VALUES (?,?,?,1)", (token, category, now))
        try:
            yield
        finally:
            with self.transaction() as db:
                db.execute("UPDATE web_slots SET active=0 WHERE token=?", (token,))

    def epoch(self, member):
        with self.transaction() as db:
            row = db.execute("SELECT epoch FROM web_epochs WHERE member=?", (member,)).fetchone()
            return row[0] if row else 0

    def revoke(self, member, revoke_user):
        """세션 삭제가 실패해도 진행 중 작업의 이전 세대는 되살리지 않는다."""
        with self.transaction() as db:
            db.execute("INSERT INTO web_epochs VALUES (?,1) ON CONFLICT(member) DO UPDATE SET epoch=epoch+1", (member,))
        revoke_user(member)

    def require_current(self, member, expected, *, issued_at, rotate_after):
        if (type(expected) is not int or self.epoch(member) != expected
                or not 0 <= self.clock() - issued_at < rotate_after):
            raise PermissionError("reauthentication required")


class GuardedRequests:
    """#436의 분류·정책을 주입하는 비스트리밍 API용 ASGI 경계. 로그인 자체는 기존 서버가 담당한다.

    resolve(scope)는 서버의 인증된 (회원, 발급 당시 회수 세대, 발급 시각)을 돌려준다.
    민감 작업은 호출 직전에 scope["cpc.require_current"]()로 다시 확인한다.
    """
    def __init__(self, app, *, guard, category, policy, resolve, rotate_after, response_limit, diagnostic):
        if any(type(n) is not int or n <= 0 for n in (rotate_after, response_limit)):
            raise ValueError("invalid request policy")
        self.app, self.guard, self.category = app, guard, category
        self.policy, self.resolve, self.diagnostic = policy, resolve, diagnostic
        self.rotate_after, self.response_limit = rotate_after, response_limit

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        group = self.category(scope["path"].rstrip("/"))
        if group is None:
            return await self.app(scope, receive, send)
        trace = secrets.token_hex(16)
        headers = [(b"cache-control", b"no-store"), (b"x-request-id", trace.encode())]
        status, body = 503, bytearray()
        response = None
        complete = False

        async def collect(message):
            nonlocal response, complete
            if message["type"] == "http.response.start" and response is None:
                response = message
            elif message["type"] == "http.response.body" and response is not None and not complete:
                part = message.get("body", b"")
                if len(body) + len(part) > self.response_limit:
                    raise OverflowError("response too large")
                body.extend(part)
                complete = not message.get("more_body", False)
            else:
                raise ValueError("unsupported response")

        try:
            limit = self.policy[group]
            with self.guard.slot(group, limit):
                if group not in ("login", "callback"):
                    session = self.resolve(scope)
                    if session is None:
                        raise PermissionError()
                    member, epoch, issued = session

                    def check():
                        if self.resolve(scope) != session:
                            raise PermissionError()
                        self.guard.require_current(member, epoch, issued_at=issued, rotate_after=self.rotate_after)

                    check()
                    scope = dict(scope, **{"cpc.require_current": check})
                await self.app(scope, receive, collect)
                if not complete:
                    raise ValueError("incomplete response")
            if group not in ("login", "callback"):
                check()
            status = response["status"]
            headers.extend((k, v) for k, v in response.get("headers", ())
                           if k.lower() not in {b"cache-control", b"x-request-id"})
        except RequestLimited as exc:
            status = 429
            headers.append((b"retry-after", str(exc.retry_after).encode()))
            body.clear()
        except PermissionError:
            status = 403
            body.clear()
        except Exception:
            # 예외 메시지와 부분 응답을 외부 진단이나 클라이언트에 전달하지 않는다.
            status = 503
            body.clear()
        self.diagnostic(trace, group, status)
        await send({"type": "http.response.start", "status": status, "headers": headers})
        await send({"type": "http.response.body", "body": bytes(body)})
