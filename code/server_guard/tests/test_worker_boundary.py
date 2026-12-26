import asyncio
from types import SimpleNamespace

import pytest
from server_guard.web_worker_guard import GuardedRequests, WorkerGuard


@pytest.mark.parametrize("case,status", [("ok", 200), ("revoked", 403), ("expired", 403), ("missing", 403),
                                         ("lost", 503), ("limit", 429), ("huge", 503), ("before", 403)])
def test_response_guard(tmp_path, case, status):
    now = [10]
    worker, other = (WorkerGuard(tmp_path / "shared", clock=lambda: now[0]) for _ in range(2))
    events, calls, diagnostics = [], [], []
    policy = SimpleNamespace(requests=3, concurrent=1, seconds=60)
    session = (3, worker.epoch(3), 9)
    secret = "private-sample"

    async def app(scope, receive, send):
        if case == "before":
            other.revoke(3, lambda _: None)
        scope["cpc.require_current"]()
        calls.append("read")
        await send({"type": "http.response.start", "status": 200, "headers": [(b"cache-control", b"public")]})
        await send({"type": "http.response.body", "body": secret.encode(), "more_body": True})
        if case == "lost":
            raise RuntimeError(secret)
        if case == "revoked":
            other.revoke(3, lambda _: None)
        if case == "expired":
            now[0] = 19
        await send({"type": "http.response.body", "body": b"x" * (100 if case == "huge" else 1)})

    wrapped = GuardedRequests(app, guard=worker, category=lambda _: "github", policy={"github": policy},
                              resolve=lambda _: None if case == "missing" else session, rotate_after=10,
                              response_limit=80, diagnostic=lambda *entry: diagnostics.append(entry))

    async def send(message):
        events.append(message)

    def run():
        asyncio.run(wrapped({"type": "http", "path": "/sample", "query_string": secret.encode(),
                             "headers": [(b"cookie", secret.encode())]}, None, send))

    if case == "limit":
        with other.slot("github", policy, subject="3"):      # 같은 회원의 다른 프로세스 요청
            run()
    else:
        run()
    assert events[0]["status"] == status
    assert dict(events[0]["headers"])[b"cache-control"] == b"no-store"
    assert secret not in repr(diagnostics)
    assert diagnostics[0][1:] == ("github", status)
    if status != 200:
        assert secret not in repr(events)
    else:
        assert events[1]["body"] == secret.encode() + b"x"
    if case in {"limit", "before", "missing"}:
        assert not calls
    if case == "limit":
        assert dict(events[0]["headers"])[b"retry-after"] == b"1"


def _peer_revoke(path, member):
    WorkerGuard(path).revoke(member, lambda _: None)


def test_other_process_revokes_during_buffered_response(tmp_path):
    from multiprocessing import get_context

    path = tmp_path / "sessions"
    guard = WorkerGuard(path, clock=lambda: 10)
    events, logs, actions = [], [], []
    markers = [b"private-query", b"private-cookie", b"private-header", b"private-payload"]

    async def app(scope, receive, send):
        await send({"type": "http.response.start", "status": 200, "headers": [(b"set-cookie", markers[1])]})
        await send({"type": "http.response.body", "body": (await receive())["body"], "more_body": True})
        peer = get_context("spawn").Process(target=_peer_revoke, args=(path, 11))
        peer.start()
        peer.join(15)
        assert peer.exitcode == 0
        scope["cpc.require_current"]()
        actions.append(1)

    async def record(event):
        events.append(event)

    async def receive():
        return {"type": "http.request", "body": markers[3]}

    api = GuardedRequests(app, guard=guard, category=lambda _: "approval",
                          policy={"approval": SimpleNamespace(requests=3, concurrent=1, seconds=60)},
                          resolve=lambda _: (11, 0, 9), rotate_after=30, response_limit=256,
                          diagnostic=lambda *row: logs.append(row))
    asyncio.run(api({"type": "http", "path": "/approval", "query_string": markers[0],
                     "headers": [(b"cookie", markers[1]), (b"x-example", markers[2])]}, receive, record))
    assert events[0]["status"] == 403 and events[1]["body"] == b""
    assert guard.epoch(11) == 1 and not actions
    assert all(value.decode() not in repr((logs, events)) for value in markers)


@pytest.mark.parametrize("disconnect", [True, False])
def test_publication_drains_before_revoke_returns_and_holds_slot(tmp_path, disconnect):
    import threading
    path = tmp_path / "worker"
    first, peer = [WorkerGuard(path, clock=lambda: 10) for _ in range(2)]
    limits = SimpleNamespace(requests=10, concurrent=1, seconds=60)
    changed = threading.Event()
    statuses, events = [], []

    async def app(scope, receive, send):
        await send({"type": "http.response.start", "status": 200})
        await send({"type": "http.response.body", "body": b"reply"})

    api = GuardedRequests(app, guard=first, category=lambda _: "github", policy={"github": limits},
                          resolve=lambda _: (1, 0, 9), rotate_after=30, response_limit=128,
                          diagnostic=lambda *args: None)

    async def scenario():
        scope = {"type": "http", "path": "/api"}
        revocations = []

        async def capture(message):
            if "status" in message:
                statuses.append(message["status"])

        async def slow(message):
            events.append(message["type"])
            if "status" in message:
                revocations.append(asyncio.create_task(peer.revoke_async(1, lambda _: changed.set())))
                assert await asyncio.to_thread(changed.wait, 5)
                assert not revocations[0].done()
                await api(scope, None, capture)
                assert statuses == [429]
            elif disconnect:
                raise ConnectionError()

        if disconnect:
            with pytest.raises(ConnectionError):
                await api(scope, None, slow)
        else:
            await api(scope, None, slow)
        await asyncio.wait_for(revocations[0], 5)
        await api(scope, None, capture)
        assert statuses == [429, 403]
        assert events == ["http.response.start", "http.response.body"]

    asyncio.run(scenario())
