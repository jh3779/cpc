"""프로세스 단위 웹 요청 예산. 운영 값은 서버 구성에서만 받는다."""
import asyncio
from collections import deque
from dataclasses import dataclass
import math
from threading import Lock
from time import monotonic

from fastapi.responses import JSONResponse

from .web_auth import AuthStoreError


@dataclass(frozen=True)
class Budget:
    requests: int
    seconds: int
    concurrent: int
    body_bytes: int

    def __post_init__(self):
        if any(type(n) is not int or n <= 0 for n in vars(self).values()):
            raise ValueError("positive request limits required")


def category(path):
    if path == "/api/auth/callback":
        return "callback"
    if path in ("/api/auth/login", "/api/invites/preview", "/api/invites/start"):
        return "login"
    if path == "/api/analyze/upload":
        return "upload"
    if path in ("/api/github/repos", "/api/analyze/github", "/api/ops/changes/check"):
        return "github"
    if "/approval" in path or path.endswith(("/stop", "/start", "/retention")):
        return "approval"
    return None


def session_subject(auth, token):
    """요청 한도를 셀 주체. 유효한 세션의 사용자만 자기 칸을 갖는다 — 쿠키·헤더 값 자체는 칸을 나누지 않는다."""
    try:
        member = auth.session_member(token)
    except AuthStoreError:
        return ""
    return "" if member is None else str(member)


class WebLimits:
    def __init__(self, policy, clock=monotonic):
        self._policy = {key: Budget(**policy[key]) for key in ("login", "upload", "github", "approval")}
        # 시작과 콜백의 설정은 공유하되 요청 횟수와 동시 처리 수는 따로 센다.
        self._policy["callback"] = self._policy["login"]
        self._clock = clock
        self._lock = Lock()
        # (분류, 주체)마다 센다. 주체는 서버가 확인한 사용자만 따로 갖고 나머지는 빈 문자열 한 칸을 함께 쓴다.
        # 그래서 칸 수는 로그인이 허용된 사용자 수로 묶인다(요청이 보낸 값으로는 늘지 않는다).
        self._recent: dict[tuple[str, str], deque] = {}
        self._active: dict[tuple[str, str], int] = {}

    async def run(self, request, call_next, subject=None):
        group = category(request.url.path.rstrip("/"))
        if not group:
            return await call_next(request)
        limit = self._policy[group]
        # 로그인 전 경로는 한 칸. 세션을 DB에서 찾는 동안 다른 요청을 막지 않는다
        key = (group, await asyncio.to_thread(subject) if subject and group not in ("login", "callback") else "")
        with self._lock:
            now = self._clock()
            recent = self._recent.setdefault(key, deque())
            while recent and recent[0] <= now - limit.seconds:
                recent.popleft()
            if len(recent) >= limit.requests:
                delay = max(1, math.ceil(recent[0] + limit.seconds - now))
                return JSONResponse({"detail": "잠시 뒤 다시 시도해 주세요."}, status_code=429,
                                    headers={"Retry-After": str(delay)})
            if self._active.get(key, 0) >= limit.concurrent:
                return JSONResponse({"detail": "처리 중인 요청이 많아요."}, status_code=429,
                                    headers={"Retry-After": "1"})
            self._active[key] = self._active.get(key, 0) + 1
            recent.append(now)
        try:
            size = request.headers.get("content-length")
            if size and (not size.isascii() or not size.isdigit() or len(size) > 19 or int(size) > limit.body_bytes):
                return JSONResponse({"detail": "요청 크기 초과"}, status_code=413)
            if not size or request.headers.get("transfer-encoding"):
                return JSONResponse({"detail": "요청 크기가 필요해요."}, status_code=411) if request.method == "POST" else await call_next(request)
            return await call_next(request)
        finally:
            with self._lock:
                self._active[key] -= 1
