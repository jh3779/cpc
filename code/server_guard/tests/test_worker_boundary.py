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
        with other.slot("github", policy):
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
