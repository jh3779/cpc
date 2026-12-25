"""범위 예산을 자연어 POST 경로에 건 상태의 HTTP 시험(공급자는 가짜)."""
import json

import pytest

pytest.importorskip("fastapi")

import httpx

from server_guard import budget_wiring as bw
from test_api_natural_language import (CALL_ERROR, MODEL, ORIGIN, POLICY, configure, mock_provider, post,  # noqa: F401
                                       site, unclear)

DEPLOY = "start_deploy"


@pytest.fixture
def scoped(configure, monkeypatch, tmp_path):
    setup, client, requests, ledger_path = configure
    folder = tmp_path / "scoped"
    folder.mkdir()
    state = {"reply": mock_provider,
             "count": lambda: httpx.Response(200, json={"object": "response.input_tokens", "input_tokens": 800})}
    real_client = bw.NaturalLanguageHTTPClient

    def start(limits=None, members=None, counter=True):
        (folder / "config.json").write_text(json.dumps({"limits": limits or {"total": 5, "org": 3, "user": 2},
                                                        "members": {"local": "org-a"} if members is None else members}))
        monkeypatch.setenv(bw.ENV_DIR, str(folder))

        def handle(request):
            requests.append(request)
            return state["count" if request.url.path.endswith("/input_tokens") else "reply"]()

        monkeypatch.setattr(bw, "NaturalLanguageHTTPClient",
                            lambda budget, counter: real_client(budget, counter, transport=httpx.MockTransport(handle)))
        setup(omit=None if counter else "counter")
        return client

    return start, requests, folder, state


def send(client, key=None):
    response = post(client, headers={"Origin": ORIGIN, **({"Idempotency-Key": key} if key else {})})
    assert response.status_code == 200
    return response.json()


def entries(folder, scope):
    path = folder / f"ledger-{scope}.json"
    return [e for day in json.loads(path.read_text()).values() for e in day.values()] if path.exists() else []


def slots(folder):
    return bw.Scoped(folder, {MODEL: POLICY}).jobs()


def test_one_call_is_recorded_in_every_scope_and_in_the_service_ledger(scoped, configure):
    start, requests, folder, _ = scoped
    assert send(start())["intent"] == DEPLOY
    assert len(requests) == 1 and slots(folder) == []
    for scope in ("total", "org-org-a", "user-local"):
        (entry,) = entries(folder, scope)
        assert entry["usage"]["input_tokens"] == 600 and entry["usage"]["output_tokens"] == 30
    (service_entry,) = [e for day in json.loads(configure[3].read_text()).values() for e in day.values()]
    assert service_entry["usage"]["output_tokens"] == 30


def test_the_same_key_is_never_sent_twice(scoped):
    start, requests, folder, _ = scoped
    client = start()
    assert send(client, "request-0001")["intent"] == DEPLOY
    assert send(client, "request-0001") == unclear(bw._DUPLICATE_MESSAGE)
    assert len(requests) == 1 and len(entries(folder, "total")) == 1
    assert send(client, "request-0002")["intent"] == DEPLOY


@pytest.mark.parametrize("key", ["short", "a" * 65, "with space 1", "semi;colon-1"])
def test_a_malformed_key_sends_nothing(scoped, key):
    start, requests, _, _ = scoped
    assert send(start(), key)["intent"] == "unclear"
    assert requests == []


def test_a_lost_response_keeps_the_place_and_blocks_the_retry(scoped):
    start, requests, folder, state = scoped

    def lost():
        raise httpx.ReadTimeout("gone")
    state["reply"] = lost
    client = start(limits={"total": 5, "org": 5, "user": 1})
    assert send(client, "request-0001") == unclear(CALL_ERROR)
    assert slots(folder) == [{"job": "local:request-0001", "state": "unknown", "receipt": False}]
    state["reply"] = mock_provider
    assert send(client, "request-0001") == unclear(bw._DUPLICATE_MESSAGE)
    assert send(client, "request-0002")["intent"] == "unclear"         # 사용자 한도 1칸이 아직 점유 중
    assert len(requests) == 1


def test_an_operator_release_frees_the_place_but_not_the_job(scoped):
    start, requests, folder, state = scoped

    def lost():
        raise httpx.ReadTimeout("gone")
    state["reply"] = lost
    client = start(limits={"total": 5, "org": 5, "user": 1})
    send(client, "request-0001")
    env = {bw.ENV_DIR: str(folder)}
    assert bw.main(["release", "--job", "local:request-0001"], env) == 0
    assert bw.main(["release", "--job", "local:request-0001"], env) == 1
    state["reply"] = mock_provider
    assert send(client, "request-0001") == unclear(bw._DUPLICATE_MESSAGE)
    assert send(client, "request-0002")["intent"] == DEPLOY
    assert len(entries(folder, "total")) == 2                          # 풀어도 예약액은 남는다


def test_a_release_is_refused_once_the_usage_is_verified(scoped, monkeypatch, capsys):
    """자동 리뷰: 응답은 검증됐고 원장 쓰기만 실패한 작업을 운영자가 비우면 사용량을 다시 정산할 길이 없었다."""
    start, requests, folder, _ = scoped
    limits = {"total": 5, "org": 5, "user": 1}
    client = start(limits=limits)
    real = bw.NaturalLanguageBudget.record_usage

    def fail_for_org(self, reservation, **usage):
        if self._path.name == "ledger-org-org-a.json":
            raise OSError("disk")
        real(self, reservation, **usage)
    monkeypatch.setattr(bw.NaturalLanguageBudget, "record_usage", fail_for_org)
    assert send(client, "request-0001")["intent"] == DEPLOY
    pending = [{"job": "local:request-0001", "state": "unknown", "receipt": True}]
    assert slots(folder) == pending
    capsys.readouterr()
    assert bw.main(["release", "--job", "local:request-0001"], {bw.ENV_DIR: str(folder)}) == 1
    assert capsys.readouterr().out.strip() == "needs_settlement"
    assert slots(folder) == pending
    assert send(client, "request-0002") == unclear(bw._BUSY_MESSAGE)   # 정산 전까지 칸은 그대로다
    monkeypatch.setattr(bw.NaturalLanguageBudget, "record_usage", real)
    start(limits=limits)                                               # 재시작
    assert slots(folder) == [] and len(requests) == 1
    for scope in ("total", "org-org-a", "user-local"):
        (entry,) = entries(folder, scope)
        assert entry["usage"]["output_tokens"] == 30


@pytest.mark.parametrize("disk_fails", [False, True])
def test_usage_verified_after_an_operator_release_is_still_settled(scoped, monkeypatch, disk_fails):
    """응답을 기다리는 사이 운영자가 칸을 비워도, 뒤늦게 검증된 사용량은 세 범위 원장에 들어간다."""
    start, requests, folder, state = scoped
    released = []

    def reply_after_release():
        released.append(bw.main(["release", "--job", "local:request-0001"], {bw.ENV_DIR: str(folder)}))
        return mock_provider()
    state["reply"] = reply_after_release
    client = start()
    real = bw.NaturalLanguageBudget.record_usage

    def fail_for_org(self, reservation, **usage):
        if disk_fails and self._path.name == "ledger-org-org-a.json":
            raise OSError("disk")
        real(self, reservation, **usage)
    monkeypatch.setattr(bw.NaturalLanguageBudget, "record_usage", fail_for_org)
    assert send(client, "request-0001")["intent"] == DEPLOY
    assert released == [0]
    if disk_fails:
        assert slots(folder) == [{"job": "local:request-0001", "state": "released", "receipt": True}]
        monkeypatch.setattr(bw.NaturalLanguageBudget, "record_usage", real)
        start()                                                        # 재시작 때 정산
    assert slots(folder) == [] and len(requests) == 1
    for scope in ("total", "org-org-a", "user-local"):
        (entry,) = entries(folder, scope)
        assert entry["usage"]["output_tokens"] == 30
    assert send(client, "request-0001") == unclear(bw._DUPLICATE_MESSAGE)
    assert len(requests) == 1


def test_a_settlement_stopped_halfway_is_finished_once_at_the_next_start(scoped, monkeypatch):
    start, requests, folder, _ = scoped
    client = start()
    real = bw.NaturalLanguageBudget.record_usage

    def fail_for_org(self, reservation, **usage):
        if self._path.name == "ledger-org-org-a.json":
            raise OSError("disk")
        real(self, reservation, **usage)
    monkeypatch.setattr(bw.NaturalLanguageBudget, "record_usage", fail_for_org)
    assert send(client, "request-0001")["intent"] == DEPLOY            # 응답은 검증됐다. 정산만 남는다
    assert slots(folder) == [{"job": "local:request-0001", "state": "unknown", "receipt": True}]
    assert "usage" not in entries(folder, "org-org-a")[0]
    monkeypatch.setattr(bw.NaturalLanguageBudget, "record_usage", real)
    client = start()                                                   # 재시작
    assert slots(folder) == [] and len(requests) == 1
    for scope in ("total", "org-org-a", "user-local"):
        (entry,) = entries(folder, scope)
        assert entry["usage"]["output_tokens"] == 30
    start()
    assert len(entries(folder, "total")) == 1


def test_a_user_without_an_org_is_not_sent(scoped):
    start, requests, _, _ = scoped
    assert send(start(members={}))["intent"] == "unclear"
    assert requests == []


def test_a_bad_setting_stops_the_start(scoped):
    start, _, folder, _ = scoped
    for limits, members in (({"total": 0, "org": 1, "user": 1}, None), ({"total": 1, "org": 1}, None),
                            (None, {"local": "../x"})):
        with pytest.raises(bw.BudgetWiringError):
            start(limits=limits, members=members)


def test_without_the_setting_the_service_is_unchanged(configure, monkeypatch):
    setup, client, requests, _ = configure
    monkeypatch.delenv(bw.ENV_DIR, raising=False)
    setup()
    for _ in range(2):
        assert send(client, "request-0001")["intent"] == DEPLOY
    assert len(requests) == 2 and bw.main(["status"], {}) == 2


def service_entries(configure):
    return [e for day in json.loads(configure[3].read_text()).values() for e in day.values()]


def test_a_request_refused_by_a_scope_limit_does_not_spend_the_shared_ledger(scoped, configure):
    start, requests, folder, state = scoped

    def lost():
        raise httpx.ReadTimeout("gone")
    state["reply"] = lost
    client = start(limits={"total": 5, "org": 5, "user": 1})
    send(client, "request-0001")
    for n in range(3):
        assert send(client, f"request-100{n}") == unclear(bw._BUSY_MESSAGE)
    assert len(service_entries(configure)) == 1 and len(entries(folder, "total")) == 1 and len(requests) == 1


@pytest.mark.parametrize("count", [
    lambda: httpx.Response(200, json={"object": "response.input_tokens", "input_tokens": 5000}),
    lambda: httpx.Response(500, json={}),
])
def test_a_failure_before_generation_frees_the_place_but_keeps_the_key(scoped, count):
    start, requests, folder, state = scoped
    good, state["count"] = state["count"], count
    client = start(limits={"total": 5, "org": 5, "user": 1}, counter=False)
    assert send(client, "request-0001")["intent"] == "unclear"
    assert slots(folder) == [] and len(requests) == 1                  # 계량만 나갔다
    state["count"] = good
    assert send(client, "request-0001") == unclear(bw._DUPLICATE_MESSAGE)
    assert send(client, "request-0002")["intent"] == DEPLOY
    assert len(entries(folder, "total")) == 2                          # 예약액은 남는다


def test_a_lost_generation_after_a_remote_count_keeps_the_place(scoped):
    start, requests, folder, state = scoped

    def lost():
        raise httpx.ReadTimeout("gone")
    state["reply"] = lost
    send(start(counter=False), "request-0001")
    assert slots(folder) == [{"job": "local:request-0001", "state": "unknown", "receipt": False}]
    assert len(requests) == 2


def test_a_request_that_never_reached_the_model_can_reuse_its_key(scoped):
    start, requests, folder, _ = scoped
    client = start()
    response = post(client, "  ", headers={"Origin": ORIGIN, "Idempotency-Key": "request-0001"})
    assert response.status_code == 200 and requests == [] and slots(folder) == []
    assert send(client, "request-0001")["intent"] == DEPLOY


def test_abandon_never_frees_a_job_that_has_a_receipt(scoped, monkeypatch):
    start, _, folder, _ = scoped
    client = start()

    def fail(self, reservation, **usage):
        if self._path.name == "ledger-total.json":
            raise OSError("disk")
    monkeypatch.setattr(bw.NaturalLanguageBudget, "record_usage", fail)
    send(client, "request-0001")
    budget = bw.Scoped(folder, {MODEL: POLICY}).budget
    assert budget.abandon("local:request-0001") is False and budget.abandon("local:request-0001", forget=True) is False
    assert slots(folder) != []


@pytest.mark.parametrize("broken", [("budget.json",), ("budget.json", "ledger-org-org-a.json")])
def test_verified_usage_is_kept_when_the_service_ledger_cannot_record_it(scoped, configure, monkeypatch, broken):
    start, requests, folder, _ = scoped
    client = start()
    real = bw.NaturalLanguageBudget.record_usage

    def fail(self, reservation, **usage):
        if self._path.name in broken:
            raise OSError("disk")
        real(self, reservation, **usage)
    monkeypatch.setattr(bw.NaturalLanguageBudget, "record_usage", fail)
    assert send(client, "request-0001") == unclear(CALL_ERROR)         # 서비스의 지금 동작(그날 차단)은 그대로
    if len(broken) == 2:
        assert slots(folder) == [{"job": "local:request-0001", "state": "unknown", "receipt": True}]
        monkeypatch.setattr(bw.NaturalLanguageBudget, "record_usage", real)
        start()                                                        # 재시작 때 정산
    assert slots(folder) == [] and len(requests) == 1
    for scope in ("total", "org-org-a", "user-local"):
        (entry,) = entries(folder, scope)
        assert entry["usage"]["input_tokens"] == 600 and entry["usage"]["output_tokens"] == 30
    assert "usage" not in service_entries(configure)[0]
