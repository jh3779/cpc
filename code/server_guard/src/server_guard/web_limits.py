"""프로세스 단위 웹 요청 예산. 운영 값은 서버 구성에서만 받는다."""
import asyncio
from collections import deque
from dataclasses import dataclass
from ipaddress import IPv6Address, ip_address
import math
from threading import Lock
from time import monotonic

from fastapi.responses import JSONResponse

from .web_auth import AuthStoreError

BEFORE_LOGIN = frozenset({"login", "callback"})                     # 사용자를 아직 모르는 분류. 접속 주소로 나눠 센다
# 로그인 전 요청은 모든 주소와 두 분류를 합쳐 `concurrent`의 이 배수까지만 함께 처리한다.
# 한 주소가 쓸 수 있는 것은 분류마다 한 배씩 두 배까지라, 한 주소가 다 써도 다른 주소의 몫이 남는다
LOGIN_TOTAL = 3
MAX_ADDRESSES = 1000                                                # 이 프로세스가 분류마다 기억하는 주소의 수. 넘으면 가장 오래 쓰지 않은 주소의 기록을 지운다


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


def client_address(scope):
    """로그인 전 요청의 한도를 셀 접속 주소. 알 수 없으면 빈 문자열(한 칸을 함께 쓴다).

    `client`는 연결한 상대의 주소다. 같은 컴퓨터의 프록시(127.0.0.1)가 붙었을 때만 uvicorn이 `X-Forwarded-For`의 값으로 바꾼다.
    IPv6은 한 사람이 받는 묶음(/64)을 하나로 본다.
    """
    try:
        address = ip_address((scope.get("client") or ("",))[0])
    except ValueError:
        return ""
    if address.version == 6:
        address = address.ipv4_mapped or IPv6Address(int(address) >> 64 << 64)
    return str(address)


class WebLimits:
    def __init__(self, policy, clock=monotonic):
        self._policy = {key: Budget(**policy[key]) for key in ("login", "upload", "github", "approval")}
        # 시작과 콜백의 설정은 공유하되 요청 횟수와 동시 처리 수는 따로 센다.
        self._policy["callback"] = self._policy["login"]
        self._clock = clock
        self._lock = Lock()
        # (분류, 주체)마다 센다. 로그인 전 경로의 주체는 접속 주소이고, 나머지는 서버가 확인한 사용자다. 모르면 빈 문자열 한 칸을 함께 쓴다.
        # 칸 수는 로그인이 허용된 사용자 수와 `MAX_ADDRESSES`로 묶인다(쿠키나 머리글 값으로는 늘지 않는다).
        self._recent: dict[tuple[str, str], deque] = {}
        self._active: dict[tuple[str, str], int] = {}

    def _make_room(self, group, now):
        """처음 보는 주소의 칸을 만들기 전에 다 지난 칸을 지운다. 그래도 자리가 없으면 가장 오래 쓰지 않은 칸을 지운다.

        지워진 주소는 한도가 새로 시작된다. 그러려면 한도의 `seconds` 안에 주소 `MAX_ADDRESSES`개가 필요하고, 함께 처리하는 수는 그때도 묶인다.
        처리 중인 요청이 있는 칸은 지우지 않는다.
        """
        cells = [key for key in self._recent if key[0] == group]
        idle = sorted((key for key in cells if not self._active.get(key)), key=lambda key: self._recent[key][-1] if self._recent[key] else -math.inf)
        for left, key in zip(range(len(cells), 0, -1), idle):
            if left < MAX_ADDRESSES and self._recent[key] and self._recent[key][-1] > now - self._policy[group].seconds:
                break
            del self._recent[key]
            self._active.pop(key, None)

    def _busy(self, key, limit):
        if self._active.get(key, 0) >= limit.concurrent:
            return True
        return key[0] in BEFORE_LOGIN and sum(n for (group, _), n in self._active.items() if group in BEFORE_LOGIN) >= limit.concurrent * LOGIN_TOTAL

    async def run(self, request, call_next, subject=None):
        group = category(request.url.path.rstrip("/"))
        if not group:
            return await call_next(request)
        limit = self._policy[group]
        # 세션을 DB에서 찾는 동안 다른 요청을 막지 않는다
        key = (group, await asyncio.to_thread(subject) if subject and group not in BEFORE_LOGIN else "")
        with self._lock:
            now = self._clock()
            if group in BEFORE_LOGIN:
                key = (group, client_address(request.scope))
            recent = self._recent.get(key, deque())
            while recent and recent[0] <= now - limit.seconds:
                recent.popleft()
            if len(recent) >= limit.requests:
                delay = max(1, math.ceil(recent[0] + limit.seconds - now))
                return JSONResponse({"detail": "잠시 뒤 다시 시도해 주세요."}, status_code=429,
                                    headers={"Retry-After": str(delay)})
            if self._busy(key, limit):
                return JSONResponse({"detail": "처리 중인 요청이 많아요."}, status_code=429,
                                    headers={"Retry-After": "1"})
            # 여기부터 받아들인 요청이다. 거절한 요청은 어느 칸도 만들거나 지우지 않는다
            if group in BEFORE_LOGIN and key not in self._recent:
                self._make_room(group, now)
            self._recent[key] = recent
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
