"""로그인 전 요청의 한도를 접속 주소마다 따로 세는지 본다(`web_limits.py`, `web_worker_guard.py`, `web_session_guard.py`).

주소는 문서용으로 예약된 값(192.0.2.0/24, 198.51.100.0/24, 203.0.113.0/24, 2001:db8::/32)만 쓴다.
"""
import asyncio
import threading

import pytest

pytest.importorskip("fastapi")
from fastapi.testclient import TestClient  # noqa: E402
from starlette.requests import Request  # noqa: E402
from starlette.responses import Response  # noqa: E402
from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware  # noqa: E402

from server_guard import web_limits as wl, web_session_guard as wsg  # noqa: E402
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


def test_old_addresses_are_forgotten():
    now = [0]
    limit = limits(lambda: now[0])
    assert [status(limit, f"192.0.2.{n}") for n in range(3)] == [200] * 3
    now[0] += 60
    assert status(limit, "192.0.2.20") == 200
    assert list(limit._recent) == [("login", "192.0.2.20")] and set(limit._active) == set(limit._recent)


def test_a_full_table_drops_the_address_that_was_quiet_the_longest(monkeypatch):
    """새 방문자를 막지도, 한 칸에 몰지도 않는다. 먼저 온 주소라도 최근에 썼으면 남긴다."""
    monkeypatch.setattr(wl, "MAX_ADDRESSES", 3)
    now = [0]
    limit = limits(lambda: now[0], requests=2)
    for n in (0, 1, 2, 0, 3):
        now[0] += 1
        assert status(limit, f"192.0.2.{n}") == 200
    assert {address for _, address in limit._recent} == {"192.0.2.0", "192.0.2.2", "192.0.2.3"}
    assert [status(limit, f"192.0.2.{n}") for n in (0, 3, 3)] == [429, 200, 429]


def test_an_address_keeps_its_count_while_the_table_is_full(monkeypatch):
    """불변 조건: 칸이 남아 있는 주소는 다른 주소의 칸이 만료되거나 지워져도 한도가 새로 시작되지 않는다."""
    monkeypatch.setattr(wl, "MAX_ADDRESSES", 2)
    now = [0]
    limit = limits(lambda: now[0])
    assert [status(limit, f"192.0.2.{n}") for n in (0, 1)] == [200, 200]
    now[0] = 59
    assert [status(limit, OTHER), status(limit, OTHER)] == [200, 429]
    now[0] = 60
    assert status(limit, OTHER) == 429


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
                           resolve=lambda scope: None, client=client, rotate_after=60, response_limit=1024, diagnostic=lambda *_: None)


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


def test_login_starts_left_by_a_killed_process_do_not_stop_callbacks(tmp_path):
    """강제 종료로 남은 처리 중 칸은 그 주소의 그 분류에만 남는다."""
    guard = WorkerGuard(tmp_path / "guard.db", clock=lambda: 1000)
    budget = wl.Budget(requests=5, seconds=60, concurrent=1, body_bytes=128)
    with guard.transaction() as db:
        for n in range(20):
            db.execute("INSERT INTO web_slots VALUES (?, 'login', 10, 1)", (f"dead{n}@192.0.2.{n}",))
    for category, address in (("callback", "192.0.2.1"), ("callback", OTHER), ("login", OTHER)):
        with guard.slot(category, budget, address):
            pass
    with pytest.raises(RequestLimited):
        with guard.slot("login", budget, "192.0.2.1"):
            pytest.fail()


# 이 변경 바로 앞 판이 쓰던 조건과 기록 모양. 로그인 전 요청의 주체는 늘 빈 문자열이었다
BEFORE = "SELECT count(*) FROM web_slots WHERE category=? AND (instr(token, ':') = 0 OR substr(token, instr(token, ':') + 1) = '') AND issued>?"


@pytest.mark.parametrize("category", ["login", "callback"])
@pytest.mark.parametrize("address", [ONE, "2001:db8:1:2::", ""])
def test_a_change_of_version_does_not_refill_the_budget(tmp_path, category, address):
    now = [10]
    guard = WorkerGuard(tmp_path / "guard.db", clock=lambda: now[0])
    budget = wl.Budget(requests=1, seconds=60, concurrent=1, body_bytes=128)
    with guard.transaction() as db:                                  # 올리기: 옛 판의 기록은 누구의 것인지 몰라 모든 주소에 센다
        db.execute("INSERT INTO web_slots VALUES ('abc:', ?, 10, 0)", (category,))
    with pytest.raises(RequestLimited):
        with guard.slot(category, budget, address):
            pytest.fail()
    now[0] = 70
    with guard.slot(category, budget, address):
        pass
    with guard.transaction() as db:                                  # 되돌리기: 옛 판의 조건이 새 기록을 센다
        assert db.execute(BEFORE, (category, 10)).fetchone() == (1,)


def test_the_login_server_counts_each_address_through_the_shared_file(session_guard):
    """실제 앱에 건 세션 가드도 접속 주소로 센다."""
    _, build = session_guard
    client, _, _ = build({**WIDE, "login": {**WIDE["login"], "requests": 1}})
    app = client().app
    one, other = (TestClient(app, base_url="http://127.0.0.1", follow_redirects=False, client=(address, 1)) for address in (ONE, OTHER))
    first = one.get(PATHS["login"]).status_code
    assert first != 429
    assert [c.get(PATHS["login"]).status_code for c in (one, other)] == [429, first]


def test_a_refused_newcomer_does_not_erase_another_address(monkeypatch):
    """불변 조건: 받아들이지 않은 요청은 어느 주소의 기록도 바꾸지 않는다."""
    monkeypatch.setattr(wl, "MAX_ADDRESSES", 4)
    limit = limits()
    assert status(limit, ONE) == 200

    async def fill(count):
        async def inner(_):
            return await (fill(count + 1) if count < wl.LOGIN_TOTAL else limit.run(request(OTHER), ok))
        return await limit.run(request(f"203.0.113.{count}"), inner)

    assert asyncio.run(fill(1)).status_code == 429
    assert ("login", OTHER) not in limit._recent
    assert status(limit, ONE) == 429


def session_guard_over(app, path, **budget):
    budget = wsg.Budget(**{**dict(requests=1, seconds=60, concurrent=1, body_bytes=128), **budget})
    return wsg.SessionGuard(app, auth=None, guard=WorkerGuard(path, clock=lambda: 100), bindings=None,
                            policy={"login": budget, "callback": budget}, max_age=60)


async def call(app, address, path):
    sent = []

    async def send(message):
        sent.append(message)
    await app({"type": "http", "method": "GET", "path": path, "headers": [], "client": (address, 0)}, None, send)
    return sent[0]["status"], dict(sent[0]["headers"]).get(b"retry-after")


@pytest.mark.parametrize("path", PATHS.values())
def test_a_process_that_is_full_does_not_spend_the_budget_of_the_address(tmp_path, monkeypatch, path):
    """공용 파일을 쓸 때의 동시 처리 상한. 콜백은 세션 저장까지 끝나야 자리를 돌려주고, 거절된 요청은 횟수에 남지 않는다."""
    async def scenario():
        gate, waiting = threading.Event(), []

        async def app(scope, receive, send):
            await send({"type": "http.response.start", "status": 200, "headers": [(b"set-cookie", b"a=b")]})
            await send({"type": "http.response.body", "body": b""})
            if path == PATHS["login"]:
                waiting.append(1)
                await asyncio.to_thread(gate.wait, 5)

        def bind(self, header):                                      # 세션 저장이 DB에서 밀린 상황
            waiting.append(1)
            gate.wait(5)
        monkeypatch.setattr(wsg.SessionGuard, "_bind", bind)
        guard = session_guard_over(app, tmp_path / "guard.db")
        working = [asyncio.create_task(call(guard, f"203.0.113.{n}", path)) for n in range(wl.LOGIN_TOTAL)]
        for _ in range(500):
            if len(waiting) == wl.LOGIN_TOTAL:
                break
            await asyncio.sleep(0.01)
        refused = await call(guard, ONE, PATHS["callback"]), await call(guard, ONE, PATHS["login"])
        gate.set()
        return refused, [s for s, _ in await asyncio.gather(*working)], await call(guard, ONE, path), await call(guard, ONE, path)

    refused, working, again, spent = asyncio.run(scenario())
    assert refused == ((429, b"1"), (429, b"1")) and working == [200] * wl.LOGIN_TOTAL
    assert again[0] == 200 and spent == (429, b"60")
