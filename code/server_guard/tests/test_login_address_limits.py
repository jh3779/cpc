"""로그인 전 요청의 한도를 접속 주소마다 따로 세는지 본다(`web_limits.py`, `web_worker_guard.py`, `web_session_guard.py`).

주소는 문서용으로 예약된 값(192.0.2.0/24, 198.51.100.0/24, 203.0.113.0/24, 2001:db8::/32)만 쓴다.
"""
import asyncio

import pytest

pytest.importorskip("fastapi")
from fastapi.testclient import TestClient  # noqa: E402
from starlette.requests import Request  # noqa: E402
from starlette.responses import Response  # noqa: E402
from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware  # noqa: E402

from server_guard import web_limits as wl  # noqa: E402
from server_guard.web_worker_guard import GuardedRequests, RequestLimited, WorkerGuard  # noqa: E402
from test_web_session_guard import WIDE, guarded as session_guard  # noqa: E402,F401
from test_web_auth import design, site  # noqa: E402,F401

GROUPS = ("login", "upload", "github", "approval")
ONE, OTHER = "192.0.2.1", "198.51.100.7"
PATHS = {"login": "/api/auth/login", "callback": "/api/auth/callback"}


def limits(clock=lambda: 0, **budget):
    return wl.WebLimits({k: {**dict(requests=1, seconds=60, concurrent=1, body_bytes=128), **budget} for k in GROUPS}, clock)


def request(address, path=PATHS["login"]):
    return Request({"type": "http", "method": "GET", "path": path, "headers": [], "client": address and (address, 0)})


async def ok(_):
    return Response(status_code=200)


def status(limit, address, path=PATHS["login"]):
    return asyncio.run(limit.run(request(address, path), ok)).status_code


@pytest.mark.parametrize("path", [*PATHS.values(), "/api/invites/preview", "/api/invites/start"])
def test_one_address_does_not_use_up_the_login_budget_of_another(path):
    limit = limits()
    assert [status(limit, ONE, path) for _ in range(3)] == [200, 429, 429]
    assert [status(limit, OTHER, path) for _ in range(2)] == [200, 429]


@pytest.mark.parametrize(("address", "cell"), [
    ("192.0.2.1", "192.0.2.1"), ("::ffff:192.0.2.1", "192.0.2.1"),
    ("2001:db8:1:2:3:4:5:6", "2001:db8:1:2::"), ("2001:db8:1:2::9", "2001:db8:1:2::"), ("2001:db8:1:3::9", "2001:db8:1:3::"),
    ("fe80::1%en0", "fe80::"), ("testclient", ""), ("", ""), ("192.0.2.1, 198.51.100.7", "")])
def test_an_address_is_counted_as_one_visitor(address, cell):
    assert wl.client_address({"client": (address, 0)}) == cell


@pytest.mark.parametrize("scope", [{}, {"client": None}])
def test_a_request_without_an_address_uses_the_shared_cell(scope):
    assert wl.client_address(scope) == ""


def test_requests_without_an_address_share_one_budget():
    limit = limits()
    assert [status(limit, address) for address in (None, "testclient", "unix")] == [200, 429, 429]


def test_an_address_is_not_used_after_login():
    """로그인 뒤의 경로는 사용자로 센다. 주소를 바꿔도 로그인하지 않은 요청의 칸은 하나다."""
    limit = limits()
    assert [status(limit, address, "/api/github/repos") for address in (ONE, OTHER)] == [200, 429]


def test_old_addresses_are_forgotten_and_full_cells_are_not(monkeypatch):
    monkeypatch.setattr(wl, "MAX_ADDRESSES", 3)
    now = [0]
    limit = limits(lambda: now[0])
    assert [status(limit, f"192.0.2.{n}") for n in range(3)] == [200] * 3
    # 칸이 다 차면 새 주소들은 한 칸을 함께 쓴다. 이미 칸이 있는 주소는 자기 한도 그대로다.
    assert [status(limit, f"192.0.2.{n}") for n in (10, 11, 0)] == [200, 429, 429]
    assert len(limit._recent) == 4
    now[0] += 60
    assert [status(limit, f"192.0.2.{n}") for n in (20, 21)] == [200, 200]
    assert set(limit._recent) == set(limit._active) and len(limit._recent) <= 4


def test_a_request_in_progress_keeps_its_cell(monkeypatch):
    monkeypatch.setattr(wl, "MAX_ADDRESSES", 1)
    now = [0]
    limit = limits(lambda: now[0], requests=5)

    async def long_login(_):
        now[0] += 600                                                # 다른 주소가 오래된 칸을 지울 시각이 지나도
        assert (await limit.run(request(OTHER), ok)).status_code == 200
        assert (await limit.run(request(ONE), ok)).status_code == 429    # 처리 중인 요청은 계속 센다
        return Response(status_code=200)

    assert asyncio.run(limit.run(request(ONE), long_login)).status_code == 200
    assert status(limit, ONE) == 200


def test_many_addresses_together_cannot_hold_the_whole_server():
    """주소를 나눠도 로그인 전 요청을 함께 처리하는 수에는 상한이 있다."""
    limit = limits(requests=5)
    kinds = [*PATHS.values()]                                        # 로그인 시작과 콜백을 번갈아 보내도 합쳐서 센다

    async def nest(count):
        async def inner(_):
            if count < wl.LOGIN_TOTAL:
                return await nest(count + 1)
            return await limit.run(request("203.0.113.200"), ok)
        return await limit.run(request(f"203.0.113.{count}", kinds[count % 2]), inner)

    assert asyncio.run(nest(1)).status_code == 429
    assert status(limit, "203.0.113.200") == 200


def test_one_address_that_uses_everything_it_can_leaves_room_for_another():
    limit = limits(requests=5)

    async def callback(_):
        assert (await limit.run(request(ONE), ok)).status_code == 429
        return await limit.run(request(OTHER), ok)

    async def login(_):
        return await limit.run(request(ONE, PATHS["callback"]), callback)

    assert asyncio.run(limit.run(request(ONE), login)).status_code == 200


def test_only_the_proxy_on_this_computer_can_name_the_address():
    """Caddy는 127.0.0.1에서 붙고, 방문자가 직접 적은 X-Forwarded-For를 지운다. 밖에서 바로 붙은 요청의 머리글은 믿지 않는다."""
    seen = []

    async def app(scope, receive, send):
        seen.append(wl.client_address(scope))

    wrapped = ProxyHeadersMiddleware(app, trusted_hosts="127.0.0.1")
    for peer in ("127.0.0.1", OTHER):
        scope = {"type": "http", "client": (peer, 1), "headers": [(b"x-forwarded-for", ONE.encode())]}
        asyncio.run(wrapped(scope, None, None))
    assert seen == [ONE, OTHER]


# ---- 같은 컴퓨터의 작업 프로세스들이 함께 쓰는 한도(`SERVER_GUARD_SESSION_GUARD_DB`) ----
def guarded(path, client=wl.client_address):
    async def app(scope, receive, send):
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b""})
    budget = wl.Budget(requests=1, seconds=60, concurrent=1, body_bytes=128)
    return GuardedRequests(app, guard=WorkerGuard(path, clock=lambda: 100), category=wl.category, policy={"login": budget, "callback": budget},
                           resolve=lambda scope: None, client=client, login_total=wl.LOGIN_TOTAL, rotate_after=60, response_limit=1024, diagnostic=lambda *_: None)


def guarded_status(app, address, path):
    sent = []

    async def send(message):
        sent.append(message)
    asyncio.run(app({"type": "http", "method": "GET", "path": path, "headers": [], "client": (address, 0)}, None, send))
    return sent[0]["status"]


@pytest.mark.parametrize("path", PATHS.values())
def test_worker_processes_count_each_address_together(tmp_path, path):
    first, second = (guarded(tmp_path / "guard.db") for _ in range(2))
    assert guarded_status(first, ONE, path) == 200
    assert guarded_status(second, ONE, path) == 429
    assert guarded_status(second, OTHER, path) == 200
    assert guarded_status(first, "2001:db8:1:2::1", path) == 200
    assert guarded_status(second, "2001:db8:1:2::ffff", path) == 429


def test_worker_processes_have_a_total_for_requests_in_progress(tmp_path):
    guard = WorkerGuard(tmp_path / "guard.db", clock=lambda: 100)
    budget = wl.Budget(requests=5, seconds=60, concurrent=1, body_bytes=128)
    with guard.slot("login", budget, ONE, total=2), guard.slot("callback", budget, OTHER, total=2):
        with pytest.raises(RequestLimited):
            with guard.slot("login", budget, "203.0.113.1", total=2):
                pass
        with pytest.raises(RequestLimited):                          # 로그인 시작과 콜백을 합쳐 센다
            with guard.slot("callback", budget, "203.0.113.1", total=2):
                pass
        with guard.slot("approval", budget, "1"):                    # 로그인한 사용자의 요청은 이 상한과 상관없다
            pass
    with guard.slot("login", budget, "203.0.113.1", total=2):
        pass


def test_the_login_server_counts_each_address_through_the_shared_file(session_guard):
    """실제 앱에 건 세션 가드도 접속 주소로 센다."""
    _, build = session_guard
    client, _, _ = build({**WIDE, "login": {**WIDE["login"], "requests": 1}})
    app = client().app
    one, other = (TestClient(app, base_url="http://127.0.0.1", follow_redirects=False, client=(address, 1)) for address in (ONE, OTHER))
    first = one.get(PATHS["login"]).status_code
    assert first != 429
    assert [c.get(PATHS["login"]).status_code for c in (one, other)] == [429, first]
