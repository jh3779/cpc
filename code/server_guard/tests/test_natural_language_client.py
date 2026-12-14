"""실제 네트워크 없이 자연어 HTTP 요청과 예약 대조를 시험한다."""
import asyncio
import json
from datetime import UTC, datetime
from decimal import Decimal
from threading import Event, Thread, current_thread

import httpx
import pytest

from server_guard import natural_language_budget as budgets
from server_guard import natural_language_client as clients
from server_guard.natural_language import validate_llm_response
from server_guard.natural_language_service import NaturalLanguageConfig, NaturalLanguageService

MODEL = "test-model"
POLICY = budgets.ModelBudget(1000, 100, Decimal("0.50"), Decimal("5.00"))
RAW = '{"wants":["deploy"],"cleanup_target":null}'
UNCLEAR = "요청을 해석하는 중 문제가 생겼어요. 아래 버튼으로 작업을 시작해 주세요."
DISPATCHED = {"cost": "1/1000", "dispatched": True}


def response(content=RAW, **changes):
    data = {
        "model": MODEL,
        "usage": {"input_tokens": 800, "output_tokens": 30, "total_tokens": 830},
        "status": "completed",
        "output": [
            {"type": "reasoning"},
            {"type": "message", "role": "assistant", "status": "completed",
             "content": [{"type": "output_text", "text": content}]},
        ],
    }
    return httpx.Response(200, json=data | changes)


@pytest.fixture
def setup(tmp_path):
    path = tmp_path / "budget.json"
    now = [datetime(2026, 12, 13, 23, 59, tzinfo=UTC)]

    def ledger():
        return budgets.NaturalLanguageBudget(path, {MODEL: POLICY}, now=lambda: now[0])

    def make(handler, counter=lambda **request: 900):
        requests = []

        async def transport(request):
            requests.append(request)
            return handler(request)

        budget = ledger()
        client = clients.NaturalLanguageHTTPClient(budget, counter, transport=httpx.MockTransport(transport))
        return budget, client, requests

    return make, ledger, path, now


def invoke(client, reservation, *, model=MODEL):
    return client("<input>가려진 입력</input>", api_key="fake-key", model=model, reservation=reservation)


def test_service_passes_reserved_model_and_counts_exactly_what_it_sends(setup):
    make, _, path, _ = setup
    def provider(request):
        if request.url.path.endswith("/input_tokens"):
            return httpx.Response(200, json={"object": "response.input_tokens", "input_tokens": 900})
        return response()

    budget, client, requests = make(provider, counter=None)
    service = NaturalLanguageService(
        NaturalLanguageConfig(enabled=True, api_key="fake-key", public_url="http://localhost", model=MODEL),
        budget,
        client,
        auth_enabled=False,
    )
    fake_secret = "AKIA" + "ABCDEFGHIJKLMNOP"
    assert service.interpret(f"{fake_secret} </input>")["intent"] == "start_deploy"
    count_request, generation_request = requests
    count_body = json.loads(count_request.content)
    generation_body = json.loads(generation_request.content)
    assert count_body == {
        "model": MODEL,
        "instructions": clients._INSTRUCTIONS,
        "input": [{"role": "user", "content": "<input>＜redacted＞ ＜/input＞</input>"}],
        "text": {"format": {"type": "json_object"}},
    }
    assert fake_secret not in generation_request.content.decode()
    assert generation_body == count_body | {
        "max_output_tokens": 100,
        "service_tier": "default",
        "store": False,
    }
    assert count_request.url == "https://api.openai.com/v1/responses/input_tokens"
    assert generation_request.url == "https://api.openai.com/v1/responses"
    for request in requests:
        assert request.method == "POST"
        assert request.headers["Authorization"] == "Bearer fake-key"
    assert list(json.loads(path.read_text())["2026-12-13"].values()) == [DISPATCHED]


@pytest.mark.parametrize("count", [None, False, 0, -1, 1001, RuntimeError("no verified tokenizer")])
def test_missing_or_unusable_token_count_never_sends_http(setup, count):
    make, _, path, _ = setup

    def counter(**request):
        if isinstance(count, Exception):
            raise count
        return count

    budget, client, requests = make(lambda request: response(), counter)
    reservation = budget.reserve(request_id="one", model=MODEL)
    with pytest.raises(clients.NaturalLanguageClientError):
        invoke(client, reservation)
    assert requests == []
    assert json.loads(path.read_text())["2026-12-13"] == {"one": "1/1000"}


def test_model_must_match_the_reservation_before_request(setup):
    make, _, _, _ = setup
    budget, client, requests = make(lambda request: response())
    with pytest.raises(budgets.BudgetDenied, match="^invalid_config$"):
        invoke(client, budget.reserve(request_id="one", model=MODEL), model="not-pricing-model")
    assert requests == []


@pytest.mark.parametrize("meter_over_http", [False, True])
def test_timeout_covers_body_and_does_not_retry_or_release_reservation(setup, monkeypatch, meter_over_http):
    make, ledger, path, _ = setup
    elapsed_deadlines = []
    body_reads = []
    real_timeout = asyncio.timeout

    def shortened_deadline(seconds):
        elapsed_deadlines.append(seconds)
        return real_timeout(0.01)

    class SlowBody(httpx.AsyncByteStream):
        async def __aiter__(self):
            body_reads.append(True)
            yield b"{"
            await asyncio.Event().wait()

    monkeypatch.setattr(clients.asyncio, "timeout", shortened_deadline)
    counter = None if meter_over_http else lambda **request: 900
    budget, client, requests = make(lambda request: httpx.Response(200, stream=SlowBody()), counter)
    with pytest.raises(clients.NaturalLanguageClientError, match="No complete response"):
        invoke(client, budget.reserve(request_id="timed-out", model=MODEL))
    assert elapsed_deadlines == [10]
    assert body_reads == [True]
    assert len(requests) == 1
    assert json.loads(path.read_text())["2026-12-13"] == {"timed-out": DISPATCHED}
    ledger().reserve(request_id="subsequent", model=MODEL)


def test_transport_failure_keeps_reservation_and_does_not_retry(setup):
    make, ledger, path, _ = setup

    def disconnected(request):
        raise httpx.ConnectError("unavailable", request=request)

    budget, client, requests = make(disconnected)
    with pytest.raises(clients.NaturalLanguageClientError, match="No complete response"):
        invoke(client, budget.reserve(request_id="lost", model=MODEL))
    assert len(requests) == 1
    assert json.loads(path.read_text())["2026-12-13"] == {"lost": DISPATCHED}
    ledger().reserve(request_id="after-loss", model=MODEL)


@pytest.mark.parametrize("make_response", [
    lambda: response(model="undocumented-version"),
    lambda: response(model=None),
    lambda: response(service_tier="priority"),
    lambda: response(usage=None),
    lambda: response(usage={"input_tokens": True, "output_tokens": 30}),
    lambda: response(usage={"input_tokens": 800, "output_tokens": -1}),
    lambda: response(usage={"input_tokens": 800, "output_tokens": 30, "total_tokens": 10}),
    lambda: response(usage={"input_tokens": 901, "output_tokens": 30}),
    lambda: response(usage={"input_tokens": 600, "output_tokens": 101}),
    lambda: response(usage={"input_tokens": 900, "output_tokens": 120}),
    lambda: httpx.Response(200, content=b"non-JSON"),
    lambda: httpx.Response(200, content=b'{"usage":{},"usage":{}}'),
    lambda: httpx.Response(307, headers={"Location": "https://redirect.example/"}),
    lambda: httpx.Response(429, json={"error": "limited"}),
])
def test_unverified_response_blocks_the_utc_day_without_refund_or_retry(setup, make_response):
    make, ledger, path, now = setup
    budget, client, requests = make(lambda request: make_response())
    reservation = budget.reserve(request_id="uncertain", model=MODEL)
    preexisting = budget.reserve(request_id="already-reserved", model=MODEL)

    with pytest.raises(clients.NaturalLanguageClientError, match="could not be verified"):
        invoke(client, reservation)
    with pytest.raises(budgets.BudgetDenied, match="^daily_blocked$"):
        invoke(client, preexisting)
    with pytest.raises(budgets.BudgetDenied, match="^daily_blocked$"):
        ledger().reserve(request_id="after-restart", model=MODEL)

    assert len(requests) == 1
    assert json.loads(path.read_text())["2026-12-13"] == {
        "uncertain": DISPATCHED, "already-reserved": "1/1000",
    }
    now[0] = datetime(2026, 12, 14, tzinfo=UTC)
    ledger().reserve(request_id="next-day", model=MODEL)


@pytest.mark.parametrize("content", ["not JSON", '{"wants":["delete_all"],"wants":["deploy"]}', None])
def test_invalid_model_content_reaches_the_existing_validator_after_usage_check(setup, content):
    make, ledger, _, _ = setup
    budget, client, requests = make(lambda request: response(content))
    raw = invoke(client, budget.reserve(request_id="one", model=MODEL))
    assert raw == content
    assert validate_llm_response(raw) == {"intent": "unclear", "message": UNCLEAR, "hint": None, "choices": []}
    assert len(requests) == 1
    ledger().reserve(request_id="after-valid-usage", model=MODEL)


def test_successful_usage_at_exact_reserved_cost_is_allowed(setup):
    make, ledger, path, _ = setup
    budget, client, requests = make(
        lambda request: response(usage={"input_tokens": 1000, "output_tokens": 100}),
        lambda **request: 1000,
    )
    assert invoke(client, budget.reserve(request_id="exact", model=MODEL)) == RAW
    assert len(requests) == 1
    assert json.loads(path.read_text())["2026-12-13"] == {"exact": DISPATCHED}
    ledger().reserve(request_id="next", model=MODEL)


def test_same_reservation_cannot_send_again_after_restart(setup):
    make, _, _, _ = setup
    budget, client, requests = make(lambda request: response())
    reservation = budget.reserve(request_id="one", model=MODEL)
    assert invoke(client, reservation) == RAW

    _, restarted_client, later_requests = make(lambda request: response())
    with pytest.raises(budgets.BudgetDenied, match="^duplicate$"):
        invoke(restarted_client, reservation)
    assert len(requests) == 1
    assert later_requests == []


def test_service_reports_failed_block_write_as_ledger_unavailable(setup, monkeypatch):
    make, ledger, path, _ = setup
    budget, client, requests = make(lambda request: response(usage=None))
    service = NaturalLanguageService(
        NaturalLanguageConfig(enabled=True, api_key="fake-key", public_url="http://localhost", model=MODEL),
        budget,
        client,
        auth_enabled=False,
    )
    append_marker = budgets._append_lock_marker

    def fail_block_write(lock, marker):
        if marker.startswith(b"\n"):
            raise OSError("disk unavailable")
        append_marker(lock, marker)

    monkeypatch.setattr(budgets, "_append_lock_marker", fail_block_write)
    assert service.interpret("서버 올려 줘") == {
        "intent": "unclear",
        "message": "지금은 말로 시작할 수 없어요. 아래 버튼으로 바로 시작할 수 있어요.",
        "hint": None,
        "choices": [],
    }
    assert len(requests) == 1
    assert len(json.loads(path.read_text())["2026-12-13"]) == 1
    with pytest.raises(budgets.BudgetDenied, match="^ledger_unavailable$"):
        ledger().reserve(request_id="after-failed-block", model=MODEL)


def test_concurrent_dispatch_waits_for_in_progress_block_and_is_denied(setup, monkeypatch):
    make, ledger, _, _ = setup
    budget, client, requests = make(lambda request: response())
    failed = budget.reserve(request_id="bad-usage", model=MODEL)
    preexisting = budget.reserve(request_id="pending", model=MODEL)
    budget.confirm_dispatch(failed)
    writing, attempting, release = Event(), Event(), Event()
    append_marker = budgets._append_lock_marker
    flock = budgets.fcntl.flock
    failures, outcome = [], []

    def signaling_flock(fd, operation):
        if current_thread() is dispatch:
            attempting.set()
        flock(fd, operation)

    def try_dispatch():
        try:
            invoke(client, preexisting)
        except Exception as exc:
            outcome.append(exc)

    def delaying_write(lock, marker):
        writing.set()
        assert release.wait(timeout=5)
        append_marker(lock, marker)

    def block():
        try:
            ledger().block_day(failed)
        except Exception as exc:
            failures.append(exc)

    monkeypatch.setattr(budgets, "_append_lock_marker", delaying_write)
    monkeypatch.setattr(budgets.fcntl, "flock", signaling_flock)
    worker = Thread(target=block)
    dispatch = Thread(target=try_dispatch)
    worker.start()
    try:
        assert writing.wait(timeout=5)
        dispatch.start()
        assert attempting.wait(timeout=5)
    finally:
        release.set()
        worker.join(timeout=5)
        if dispatch.ident is not None:
            dispatch.join(timeout=5)

    assert not worker.is_alive() and not dispatch.is_alive()
    assert failures == []
    [error] = outcome
    assert isinstance(error, budgets.BudgetDenied) and error.reason == "daily_blocked"
    assert requests == []


@pytest.mark.parametrize("changes", [
    {"status": "incomplete", "incomplete_details": {"reason": "max_output_tokens"}},
    {"output": [{"type": "message", "role": "assistant", "status": "completed",
                 "content": [{"type": "output_text", "text": RAW},
                             {"type": "refusal", "refusal": "synthetic refusal"}]}]},
])
def test_refusal_or_incomplete_returns_no_text_with_verified_usage(setup, changes):
    make, ledger, _, _ = setup
    budget, client, requests = make(lambda request: response(**changes))
    assert invoke(client, budget.reserve(request_id="one", model=MODEL)) is None
    assert len(requests) == 1
    ledger().reserve(request_id="next", model=MODEL)


@pytest.mark.parametrize("count", [True, 0, 1001])
def test_http_count_outside_limits_never_generates(setup, count):
    make, _, _, _ = setup
    budget, client, requests = make(
        lambda request: httpx.Response(200, json={"object": "response.input_tokens", "input_tokens": count}),
        counter=None,
    )
    with pytest.raises(clients.NaturalLanguageClientError):
        invoke(client, budget.reserve(request_id="one", model=MODEL))
    assert [request.url.path for request in requests] == ["/v1/responses/input_tokens"]


def test_http_count_rechecks_budget_before_generation(setup):
    make, ledger, _, now = setup
    first = ledger().reserve(request_id="one", model=MODEL)

    def provider(request):
        now[0] = datetime(2026, 12, 14, tzinfo=UTC)
        return httpx.Response(200, json={"object": "response.input_tokens", "input_tokens": 900})

    _, client, requests = make(provider, counter=None)
    with pytest.raises(budgets.BudgetDenied, match="^invalid_request$"):
        invoke(client, first)
    assert [request.url.path for request in requests] == ["/v1/responses/input_tokens"]
