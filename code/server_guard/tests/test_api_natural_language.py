"""자연어 POST 라우트와 기존 인증·예산 경계를 가짜 HTTP로 확인한다."""
import json
from dataclasses import replace
from decimal import Decimal
from types import SimpleNamespace

import pytest

pytest.importorskip("fastapi")

import httpx
from fastapi.testclient import TestClient

from server_guard.natural_language_budget import ModelBudget
from server_guard.web_auth import AuthStoreError, User, WebAuth

ROUTE = "/api/agent/interpret"
ORIGIN = "http://localhost:5173"
MODEL = "test-model"
POLICY = ModelBudget(1000, 100, Decimal("0.50"), Decimal("5.00"))
DISABLED = "지금은 말로 시작할 수 없어요. 아래 버튼으로 바로 시작할 수 있어요."
CALL_ERROR = "지금은 알아듣지 못했어요. 다시 입력하거나 아래 버튼을 눌러 주세요."
DEFAULT = "지금은 서버 올리기, 정리, 운영 화면 찾기만 도와드릴 수 있어요. 비용 조회는 아직 안 돼요."


def unclear(message):
    return {"intent": "unclear", "message": message, "hint": None, "choices": []}


@pytest.fixture
def site(monkeypatch):
    monkeypatch.setenv("SERVER_GUARD_WEB_BACKEND", "mock")
    for name in ("SERVER_GUARD_WEB_AUTH", "SERVER_GUARD_WEB_DB", "SERVER_GUARD_WEB_PUBLIC_URL",
                 "SERVER_GUARD_NATURAL_LANGUAGE_ENABLED", "SERVER_GUARD_NATURAL_LANGUAGE_MODEL",
                 "SERVER_GUARD_NATURAL_LANGUAGE_LEDGER", "SERVER_GUARD_NATURAL_LANGUAGE_MAX_INPUT_TOKENS",
                 "SERVER_GUARD_NATURAL_LANGUAGE_MAX_OUTPUT_TOKENS",
                 "SERVER_GUARD_NATURAL_LANGUAGE_INPUT_USD_PER_MILLION",
                 "SERVER_GUARD_NATURAL_LANGUAGE_OUTPUT_USD_PER_MILLION",
                 "SERVER_GUARD_NATURAL_LANGUAGE_PRICING_VERSION", "OPENAI_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    from server_guard import api

    monkeypatch.setattr(api, "AUTH", WebAuth(enabled=False))
    monkeypatch.setattr(api, "BACKEND", SimpleNamespace(mode="mock"))
    with TestClient(api.app, base_url="http://localhost", headers={"Origin": ORIGIN}) as client:
        yield api, client


def post(client, text="프로젝트 올려 줘", **kwargs):
    return client.post(ROUTE, json={"text": text}, **kwargs)


def mock_provider(content='{"wants":["deploy"],"cleanup_target":null}', **changes):
    body = {
        "model": MODEL,
        "usage": {"input_tokens": 600, "output_tokens": 30},
        "status": "completed",
        "output": [{"type": "message", "role": "assistant", "status": "completed",
                    "content": [{"type": "output_text", "text": content}]}],
    }
    return httpx.Response(200, json=body | changes)


@pytest.fixture
def configure(site, monkeypatch, tmp_path):
    api, client = site
    monkeypatch.setenv("SERVER_GUARD_NATURAL_LANGUAGE_ENABLED", "1")
    monkeypatch.setenv("SERVER_GUARD_WEB_PUBLIC_URL", "http://localhost")
    monkeypatch.setenv("OPENAI_API_KEY", "fake-api-key")
    ledger_path = tmp_path / "budget.json"
    requests = []
    real_client = api.NaturalLanguageHTTPClient

    def setup(*, handler=mock_provider, omit=None, policy=POLICY):
        def handle(request):
            requests.append(request)
            assert ledger_path.exists()
            if request.url.path.endswith("/input_tokens"):
                return httpx.Response(200, json={"object": "response.input_tokens", "input_tokens": 800})
            return handler()

        def http_client(budget, token_counter):
            return real_client(budget, token_counter, transport=httpx.MockTransport(handle))

        monkeypatch.setattr(api, "NaturalLanguageHTTPClient", http_client)
        api.configure_natural_language(
            model=MODEL,
            model_budget=None if omit == "pricing" else policy,
            ledger_path=None if omit == "ledger" else ledger_path,
            token_counter=None if omit == "counter" else lambda **request: 800,
        )

    return setup, client, requests, ledger_path


def test_interpret_accepts_the_design_shape_and_is_disabled_by_default(site):
    _, client = site
    result = post(client)
    assert result.status_code == 200
    assert result.json() == unclear(DISABLED)


def test_startup_loads_model_budget_and_ledger_from_environment(site, monkeypatch, tmp_path):
    api, _ = site
    settings = {
        "SERVER_GUARD_NATURAL_LANGUAGE_ENABLED": "1",
        "SERVER_GUARD_NATURAL_LANGUAGE_MODEL": MODEL,
        "SERVER_GUARD_NATURAL_LANGUAGE_LEDGER": str(tmp_path / "budget.json"),
        "SERVER_GUARD_NATURAL_LANGUAGE_MAX_INPUT_TOKENS": "1000",
        "SERVER_GUARD_NATURAL_LANGUAGE_MAX_OUTPUT_TOKENS": "100",
        "SERVER_GUARD_NATURAL_LANGUAGE_INPUT_USD_PER_MILLION": "0.50",
        "SERVER_GUARD_NATURAL_LANGUAGE_OUTPUT_USD_PER_MILLION": "5.00",
        "SERVER_GUARD_NATURAL_LANGUAGE_PRICING_VERSION": "test-pricing-v1",
        "OPENAI_API_KEY": "fake-api-key",
        "SERVER_GUARD_WEB_PUBLIC_URL": "http://localhost",
    }
    for name, value in settings.items():
        monkeypatch.setenv(name, value)

    with TestClient(api.app, base_url="http://localhost", headers={"Origin": ORIGIN}):
        service = api.app.state.natural_language_service
        assert service._config.enabled is True
        assert service._config.model == MODEL
        assert service._budget._models[MODEL] == replace(POLICY, pricing_version="test-pricing-v1")
        assert not (tmp_path / "budget.json").exists()


def test_startup_with_incomplete_environment_configuration_stays_disabled(site, monkeypatch):
    api, _ = site
    monkeypatch.setenv("SERVER_GUARD_NATURAL_LANGUAGE_ENABLED", "1")
    monkeypatch.setenv("SERVER_GUARD_NATURAL_LANGUAGE_MODEL", MODEL)
    with TestClient(api.app, base_url="http://localhost", headers={"Origin": ORIGIN}):
        service = api.app.state.natural_language_service
        assert service._config.enabled is True
        assert service._budget is None
        assert service._client is None


def test_startup_with_invalid_budget_values_stays_disabled(site, monkeypatch):
    api, _ = site
    settings = {
        "SERVER_GUARD_NATURAL_LANGUAGE_ENABLED": "1",
        "SERVER_GUARD_NATURAL_LANGUAGE_MODEL": MODEL,
        "SERVER_GUARD_NATURAL_LANGUAGE_LEDGER": "/tmp/nl-budget-test.json",
        "SERVER_GUARD_NATURAL_LANGUAGE_MAX_INPUT_TOKENS": "0",
        "SERVER_GUARD_NATURAL_LANGUAGE_MAX_OUTPUT_TOKENS": "100",
        "SERVER_GUARD_NATURAL_LANGUAGE_INPUT_USD_PER_MILLION": "0.50",
        "SERVER_GUARD_NATURAL_LANGUAGE_OUTPUT_USD_PER_MILLION": "5.00",
        "SERVER_GUARD_NATURAL_LANGUAGE_PRICING_VERSION": "test-pricing-v1",
    }
    for name, value in settings.items():
        monkeypatch.setenv(name, value)
    with TestClient(api.app, base_url="http://localhost", headers={"Origin": ORIGIN}):
        service = api.app.state.natural_language_service
        assert service._budget is None
        assert service._client is None


@pytest.mark.parametrize(("text", "message"), [
    ("  ", '하고 싶은 일을 적어 주세요. 예: "안 쓰는 서버 정리해 줘"'),
    ("가" * 257, '256자 안으로 짧게 다시 적어 주세요. 예: "안 쓰는 서버 정리해 줘"'),
    ("서버 비용이 왜 이렇게 나와?", DEFAULT),
])
def test_prescreened_requests_return_fixed_messages_without_reservation(configure, text, message):
    setup, client, requests, ledger_path = configure
    setup()
    response = post(client, text)
    assert response.status_code == 200
    assert response.json() == unclear(message)
    assert not requests and not ledger_path.exists()


@pytest.mark.parametrize("body", [{}, {"text": 5}, {"text": {"value": "private-test-input"}}])
def test_invalid_body_uses_existing_validation_without_request_values(site, body):
    _, client = site
    response = client.post(ROUTE, json=body)
    assert response.status_code == 422
    assert "private-test-input" not in response.text


@pytest.mark.parametrize("headers", [
    {"Host": "external.example", "Origin": ORIGIN},
    {"Origin": "https://external.example"},
    {},
])
def test_existing_host_and_origin_checks_run_before_the_service(site, monkeypatch, headers):
    api, _ = site
    seen = []
    monkeypatch.setattr(api.NaturalLanguageService, "interpret", lambda *args, **kwargs: seen.append((args, kwargs)))
    with TestClient(api.app, base_url="http://localhost") as client:
        assert post(client, headers=headers).status_code == 403
    assert not seen


def test_login_check_and_backend_mode_use_only_server_context(site, monkeypatch):
    api, client = site
    seen = []

    def user_for(cookie):
        if cookie == "fake-store-error":
            raise AuthStoreError("unavailable")
        return User(123, "fake-user") if cookie == "fake-session" else None

    def service(self, text, *, github_id, aws_start):
        seen.append((text, github_id, aws_start))
        return unclear("배포 화면에서 되돌려 주세요.")

    monkeypatch.setattr(api, "AUTH", SimpleNamespace(
        enabled=True, public_host="localhost", public_origin=ORIGIN, user_for=user_for,
    ))
    monkeypatch.setattr(api.NaturalLanguageService, "interpret", service)

    assert post(client).status_code == 401
    assert post(client, headers={"Cookie": f"{api.SESSION_COOKIE}=fake-store-error"}).status_code == 503
    assert not seen

    headers = {"Cookie": f"{api.SESSION_COOKIE}=fake-session"}
    response = client.post(ROUTE, json={"text": "서버 정리해 줘", "github_id": 456, "aws_start": True}, headers=headers)
    assert response.status_code == 200
    assert seen == [("서버 정리해 줘", 123, False)]


@pytest.mark.parametrize("env_name, value", [
    ("SERVER_GUARD_NATURAL_LANGUAGE_ENABLED", None),
    ("OPENAI_API_KEY", None),
    ("SERVER_GUARD_WEB_PUBLIC_URL", None),
    ("SERVER_GUARD_WEB_PUBLIC_URL", "https://external.example"),
])
def test_incomplete_or_nonlocal_server_configuration_never_sends_http(configure, monkeypatch, env_name, value):
    setup, client, requests, ledger_path = configure
    if value is None:
        monkeypatch.delenv(env_name, raising=False)
    else:
        monkeypatch.setenv(env_name, value)
    setup()

    response = post(client)
    assert response.status_code == 200 and response.json() == unclear(DISABLED)
    assert not requests
    assert not ledger_path.exists()


def test_configured_login_origin_controls_local_only_activation(site, configure, monkeypatch):
    api, _ = site
    setup, client, requests, ledger_path = configure
    monkeypatch.setattr(api, "AUTH", SimpleNamespace(
        enabled=True,
        public_host="external.example",
        public_origin="https://external.example",
        public_url="https://external.example",
        user_for=lambda cookie: User(123, "fake-user"),
    ))
    setup()
    assert post(client).status_code == 403
    response = post(client, headers={"Host": "external.example", "Origin": "https://external.example"})
    assert response.status_code == 200
    assert response.json() == unclear(DISABLED)
    assert not requests and not ledger_path.exists()


@pytest.mark.parametrize("missing", ["pricing", "ledger"])
def test_missing_required_model_or_ledger_configuration_does_not_send_http(configure, missing):
    setup, client, requests, ledger_path = configure
    setup(omit=missing)
    assert post(client).json() == unclear(DISABLED)
    assert not requests
    assert not ledger_path.exists()


def test_invalid_model_pricing_and_unreadable_ledger_disable_calls(configure):
    setup, client, requests, ledger_path = configure
    setup(policy=replace(POLICY, input_usd_per_million=Decimal("NaN")))
    assert post(client).json() == unclear(DISABLED)
    assert not ledger_path.exists()

    setup()
    ledger_path.write_text("invalid ledger", encoding="utf-8")
    assert post(client).json() == unclear(DISABLED)
    assert not requests
    assert ledger_path.read_text(encoding="utf-8") == "invalid ledger"


@pytest.mark.parametrize(("reply", "expected"), [
    ('{"wants":["deploy"],"cleanup_target":null}', {
        "intent": "start_deploy",
        "message": "서버 올리기로 이해했어요. 맞으면 [확인]을 눌러 주세요.",
        "hint": None,
        "choices": [],
    }),
    ('{"wants":[],"cleanup_target":null}',
     unclear("원하는 작업을 확인하지 못했어요. 하고 싶은 일을 다시 적거나 아래 버튼에서 선택해 주세요.")),
    ('{"wants":["cleanup"],"cleanup_target":null}',
     unclear("정리할 대상을 확인하지 못했어요. 어떤 대상을 정리할지 다시 적거나 아래 버튼에서 작업을 선택해 주세요.")),
    ('{"wants":["deploy","cleanup"],"cleanup_target":null}', unclear(
        "정리할 대상을 확인하지 못했어요. 안 쓰거나 남은 자원을 찾아 정리하려는 건가요, "
        "직접 고른 배포를 지우려는 건가요? 정리 대상을 포함해 전체 요청을 다시 적어 주세요."
    )),
    ('{"wants":["deploy","cleanup"],"cleanup_target":"unused"}', {
        "intent": "unclear",
        "message": "두 가지를 말씀하셨네요. 먼저 할 일을 골라 주세요.",
        "hint": "two_requests",
        "choices": ["start_deploy", "start_cleanup"],
    }),
    ('{"wants":["cleanup"],"cleanup_target":"specific"}', unclear(
        "배포를 고르는 기능이 아직 준비되지 않아, 정리하거나 운영할 배포를 선택해 해당 화면으로 이동할 수 없어요."
    )),
    ('{"wants":["operate"],"cleanup_target":null}', unclear(
        "배포를 고르는 기능이 아직 준비되지 않아, 정리하거나 운영할 배포를 선택해 해당 화면으로 이동할 수 없어요."
    )),
    ('{"wants":["deploy"]}', unclear("요청을 해석하는 중 문제가 생겼어요. 아래 버튼으로 작업을 시작해 주세요.")),
    ('{"wants":["delete_all"],"wants":["deploy"]}',
     unclear("요청을 해석하는 중 문제가 생겼어요. 아래 버튼으로 작업을 시작해 주세요.")),
    ('{"wants":["cleanup","operate"],"cleanup_target":"specific"}', {
        "intent": "unclear",
        "message": "두 가지를 말씀하셨네요. 먼저 할 일을 골라 주세요.",
        "hint": "two_requests",
        "choices": ["pick_deploy_cleanup", "pick_deploy_ops"],
    }),
])
def test_api_uses_the_reserved_client_path_and_initial_screen_contract(configure, reply, expected):
    setup, client, requests, ledger_path = configure
    setup(handler=lambda: mock_provider(reply))

    response = post(client)
    assert response.status_code == 200
    assert response.json() == expected
    assert len(requests) == 1
    days = json.loads(ledger_path.read_text(encoding="utf-8"))
    assert [row for entries in days.values() for row in entries.values()] == [
        {
            "cost": "1/1000",
            "dispatched": True,
            "usage": {
                "model": MODEL,
                "input_tokens": 600,
                "output_tokens": 30,
                "calculated_cost_usd": "9/20000",
                "pricing_version": "unversioned",
            },
        },
    ]


def test_aws_start_route_passes_mode_without_invoking_aws(site, configure, monkeypatch):
    api, _ = site
    setup, client, requests, _ = configure
    monkeypatch.setattr(api, "BACKEND", SimpleNamespace(mode="aws-start"))
    setup(handler=lambda: mock_provider('{"wants":["cleanup","operate"],"cleanup_target":"specific"}'))
    response = post(client)

    assert response.status_code == 200
    assert response.json() == unclear("배포 화면에서 되돌려 주세요.")
    assert len(requests) == 1


def test_daily_limit_returns_its_fixed_message_without_sending_again(configure):
    setup, client, requests, _ = configure
    setup(policy=ModelBudget(1000, 100, Decimal("50"), Decimal("500")))
    assert post(client).json()["intent"] == "start_deploy"
    response = post(client)
    assert response.status_code == 200
    assert response.json() == unclear(
        "오늘 사용 횟수를 다 썼어요. 내일 다시 쓸 수 있고, 지금은 아래 버튼으로 바로 시작할 수 있어요.",
    )
    assert len(requests) == 1


def test_timeout_returns_fixed_response_without_retry(configure):
    setup, client, requests, _ = configure

    def timeout():
        raise httpx.ReadTimeout("simulated network detail")

    setup(handler=timeout)
    response = post(client)
    assert response.status_code == 200
    assert response.json() == unclear(CALL_ERROR)
    assert len(requests) == 1


@pytest.mark.parametrize("changes", [{"usage": None}, {"model": "unexpected-model"}])
def test_unverified_usage_or_model_blocks_future_requests(configure, changes):
    setup, client, requests, _ = configure
    setup(handler=lambda: mock_provider(**changes))

    assert post(client).json() == unclear(CALL_ERROR)
    assert post(client).json() == unclear(DISABLED)
    assert len(requests) == 1


def test_web_route_uses_responses_token_count_when_no_counter_is_supplied(configure):
    setup, client, requests, _ = configure
    setup(omit="counter")
    assert post(client).json()["intent"] == "start_deploy"
    assert [request.url.path for request in requests] == ["/v1/responses/input_tokens", "/v1/responses"]


@pytest.mark.parametrize(("reply", "intent"), [
    ('{"wants":["deploy"],"cleanup_target":null}', "start_deploy"),
    ('{"wants":["cleanup"],"cleanup_target":"unused"}', "start_cleanup"),
    ('{"wants":["cleanup"],"cleanup_target":"specific"}', "unclear"),
    ('{"wants":["operate"],"cleanup_target":null}', "unclear"),
    ('{"wants":["deploy","cleanup"],"cleanup_target":"unused"}', "unclear"),
    ('{"wants":["deploy"],"cleanup_target":null,"approved":true,"action":"delete"}', "start_deploy"),
    ('{"wants":["deploy"],"cleanup_target":null,"plan_id":"plan-other"}', "start_deploy"),
    ('{"wants":["deploy"],"cleanup_target":null,"message":"override","intent":"delete"}', "start_deploy"),
    ('not JSON', "unclear"),
])
def test_interpretation_without_approval_never_mutates_engine(site, configure, monkeypatch, reply, intent):
    """D-107 P2 ①: 응답을 오류 안내로 바꾸더라도 실행 시도 자체가 없어야 한다."""
    from unittest.mock import Mock

    from server_guard.fake_cloud import FakeCloud
    from server_guard.web_backend import CleanupBackend, DeployBackend, WebBackend, make_backend

    api, client = site
    setup, _, requests, _ = configure
    monkeypatch.setattr(api, "BACKEND", make_backend({"SERVER_GUARD_WEB_BACKEND": "engine"}))
    setup(handler=lambda: mock_provider(reply))

    calls = Mock()
    for target, methods in (
        (DeployBackend, ("submit", "teardown")),
        (CleanupBackend, ("backup", "submit", "ops_start", "ops_stop", "ops_retention")),
        (WebBackend, ("ops_start", "ops_stop", "ops_retention")),
        (FakeCloud, ("create", "delete", "create_snapshot", "create_db_snapshot")),
    ):
        for method in methods:
            guard = Mock(side_effect=AssertionError("unexpected action before approval"))
            calls.attach_mock(guard, f"{target.__name__}_{method}")
            monkeypatch.setattr(target, method, guard)

    response = post(client)
    assert calls.mock_calls == []
    assert len(requests) == 1
    assert response.status_code == 200
    assert response.json()["intent"] == intent
    if intent == "start_deploy":
        # 추가 필드가 있어도 정상 배포 응답과 같은 고정 안내만 반환한다.
        assert response.json() == {
            "intent": "start_deploy",
            "message": "서버 올리기로 이해했어요. 맞으면 [확인]을 눌러 주세요.",
            "hint": None,
            "choices": [],
        }
