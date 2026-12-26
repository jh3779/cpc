"""로그인 세션만 있는 병렬 승인·재개가 보류를 해제할 수 없다."""
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, Lock

import pytest
pytest.importorskip("fastapi")
from server_guard import api, web_backend
from test_web_auth import A, B, browser, design, login, site  # noqa: F401


@pytest.mark.parametrize("held_in", ["initial", "retry"])
@pytest.mark.parametrize("mode", ["mock", "engine"])
def test_parallel_confirmation_cannot_change_a_held_request(site, monkeypatch, mode, held_in):
    gh, _ = site
    clients = [browser() for _ in range(3)]
    for c, uid in zip(clients, (A, A, B)):
        login(c, gh, uid)
    plan = design(clients[0])["plan_id"]
    server = web_backend.make_backend({"SERVER_GUARD_WEB_BACKEND": mode})
    monkeypatch.setattr(api, "BACKEND", server)
    url = f"/api/cleanup/{plan}/approval"
    assert not clients[0].get(url, params={"context": held_in}).json()["held"]
    assert clients[0].post(url, params={"context": held_in}, json={"action": "hold"}).status_code == 200
    if server.cleanup:
        monkeypatch.setattr(server.cleanup, "submit", lambda *_a, **_kw: pytest.fail("unexpected execution"))

    instance = clients[0].get("/api/backend").json()["instance"]

    def post(job):
        c, action, context = job
        payload = {"action": action, "checked": True, "verified": True, "expected_mode": mode,
                   "server_instance": instance, "approver": "owner"}
        return c.post(url, params={"context": context}, json=payload).status_code

    owns = api.AUTH.owns
    entered = []
    lock = Lock()
    overlap = Barrier(3, timeout=10)

    def check_inside_endpoint(user, plan_id):
        assert plan_id == plan
        with lock:
            entered.append(user)
        # 소유권 판정을 돌려주기 전에 세 요청이 모두 엔드포인트에 들어와야 한다.
        overlap.wait()
        return owns(user, plan_id)

    with monkeypatch.context() as scope, ThreadPoolExecutor(max_workers=3) as pool:
        scope.setattr(api.AUTH, "owns", check_inside_endpoint)
        for context in ("initial", "retry"):
            entered.clear()
            jobs = list(zip(clients, ("approve", "resume", "approve"), [context] * 3))
            assert list(pool.map(post, jobs)) == [403, 403, 404]
            assert len(entered) == 3 and not overlap.broken
            scope.setattr(api.AUTH, "owns", owns)
            assert clients[0].get(url, params={"context": held_in}).json()["held"], context
            scope.setattr(api.AUTH, "owns", check_inside_endpoint)
    if server.cleanup:
        session = server.cleanup.session(plan)
        assert not session.approved_at
        assert not any(e["event"] == "approval_issued" for e in session.pipeline.audit.entries)
