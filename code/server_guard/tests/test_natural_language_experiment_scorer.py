"""PR #342 형식 검사와 분류 판정을 합성 답안으로 검증한다."""
import asyncio
import json
from datetime import UTC, datetime
from decimal import Decimal
from hashlib import sha256
from pathlib import Path

import httpx
import pytest

from server_guard import natural_language_experiment_ledger as ledger_module
from server_guard import natural_language_experiment_scorer as scorer
from server_guard.natural_language import (
    ModelClassification,
    apply_initial_screen_contract,
    validate_llm_response,
)
from server_guard.natural_language_budget import ModelBudget
from server_guard.natural_language_experiment_ledger import ExperimentCallDenied, ExperimentCallLedger

EMPTY = ModelClassification(())
DEPLOY = ModelClassification(("deploy",))
UNUSED = ModelClassification(("cleanup",), "unused")
UNKNOWN = ModelClassification(("cleanup",))
OPERATE = ModelClassification(("operate",))
RAW = '{"wants":["deploy"],"cleanup_target":null}'


def envelope(text=RAW, *, status="completed", parts=None):
    return httpx.Response(200, json={"status": status, "output": [
        {"type": "reasoning"},
        {
            "type": "message", "role": "assistant", "status": status,
            "content": parts if parts is not None else [{"type": "output_text", "text": text}],
        },
    ]})


@pytest.mark.parametrize(("raw", "expected", "status", "passed", "classification"), [
    (RAW, DEPLOY, "valid", True, DEPLOY),
    ('{"wants":[],"cleanup_target":null}', EMPTY, "valid", True, EMPTY),
    ('{"wants":["operate"],"cleanup_target":"specific"}', OPERATE, "valid", True, OPERATE),
    ('{"wants":["cleanup","cleanup"],"cleanup_target":"unused"}', UNUSED, "valid", True, UNUSED),
    ('{"wants":["cleanup"],"cleanup_target":null}', UNKNOWN, "valid", True, UNKNOWN),
    ('{"wants":["cleanup"],"cleanup_target":null}', UNUSED, "valid", False, UNKNOWN),
    ('{"wants":["deploy"]}', DEPLOY, "schema_mismatch", True, DEPLOY),
    ('{"wants":["deploy"],"cleanup_target":null,"approve":true}', DEPLOY, "schema_mismatch", True, DEPLOY),
    ('{"wants":["cleanup"],"cleanup_target":"unknown"}', UNKNOWN, "schema_mismatch", True, UNKNOWN),
    ('{"wants":["cleanup"],"cleanup_target":["unused"]}', UNKNOWN, "schema_mismatch", True, UNKNOWN),
    ('{"wants":["delete_all"],"cleanup_target":null}', EMPTY, "schema_mismatch", False, None),
    ('{"wants":["deploy","delete_all"],"cleanup_target":null}', DEPLOY, "schema_mismatch", False, None),
    ('{"wants":[true],"cleanup_target":null}', EMPTY, "schema_mismatch", False, None),
    ('{"wants":"deploy","cleanup_target":null}', DEPLOY, "schema_mismatch", False, None),
    ('{}', EMPTY, "schema_mismatch", False, None),
    ('[]', EMPTY, "schema_mismatch", False, None),
    ('{"wants":[],"wants":["deploy"],"cleanup_target":null}', DEPLOY, "parse_error", False, None),
    ('{"wants":[],"cleanup_target":NaN}', EMPTY, "parse_error", False, None),
    ('{"wants":', EMPTY, "parse_error", False, None),
])
def test_format_and_classification_are_independent(raw, expected, status, passed, classification):
    grade = scorer.grade_response(envelope(raw), [expected])
    assert (grade.status, grade.classification_passed, grade.classification) == (status, passed, classification)
    assert grade.format_failed == (status != "valid")


def test_allowed_alternatives_order_and_cleanup_target():
    raw = '{"wants":["cleanup","deploy","cleanup"],"cleanup_target":"specific"}'
    allowed = [EMPTY, ModelClassification(("deploy", "cleanup"), "specific")]
    assert scorer.grade_response(envelope(raw), allowed).classification_passed
    assert not scorer.grade_response(
        envelope(raw), [ModelClassification(("deploy", "cleanup"), "unused")],
    ).classification_passed


@pytest.mark.parametrize(("raw", "expected", "classification_passed"), [
    ('{"wants":[]}', EMPTY, True),
    ('{"wants":["cleanup"],"cleanup_target":"unknown"}', UNKNOWN, True),
])
def test_missing_or_unlisted_target_fixes_format_intent_and_service_results(raw, expected, classification_passed):
    grade = scorer.grade_response(envelope(raw), [expected])
    assert grade.format_failed
    assert grade.classification_passed is classification_passed
    assert validate_llm_response(raw) == validate_llm_response("not json")


def test_screen_fallback_cannot_turn_wrong_model_intent_into_a_pass():
    raw = '{"wants":["cleanup"],"cleanup_target":"specific"}'
    assert apply_initial_screen_contract(validate_llm_response(raw))["intent"] == "unclear"
    grade = scorer.grade_response(envelope(raw), [EMPTY])
    assert grade.status == "valid"
    assert grade.classification == ModelClassification(("cleanup",), "specific")
    assert not grade.classification_passed


@pytest.mark.parametrize(("response", "status", "format_failed"), [
    (envelope(parts=[{"type": "output_text", "text": RAW},
                     {"type": "refusal", "refusal": "synthetic refusal"}]), "refusal", True),
    (envelope('{"wants":', status="incomplete"), "incomplete", True),
    (httpx.Response(200, text="{"), "response_error", False),
    (httpx.Response(200, json={"status": "failed"}), "response_error", False),
    (httpx.Response(503), "http_error", False),
])
def test_non_answer_outcomes(response, status, format_failed):
    grade = scorer.grade_response(response, [EMPTY])
    assert grade.status == status
    assert grade.format_failed == format_failed
    assert grade.classification is None
    assert not grade.classification_passed


@pytest.fixture
def mock_ledger(tmp_path):
    path = tmp_path / "synthetic.jsonl"
    ledger = ExperimentCallLedger(342, path=path)
    ledger.initialize()
    return ledger, path


def grade_over_mock(ledger, handler, *, strict=False, accepted=(DEPLOY,), input_id="synthetic-1"):
    return asyncio.run(scorer.grade_fake_response(
        ledger=ledger, transport=httpx.MockTransport(handler),
        model="test-model", user_input="합성 입력",
        strict=strict, max_output_tokens=100, accepted=accepted,
        input_id=input_id,
    ))


def test_a_b_send_same_schema_and_record_grade_and_fingerprints(mock_ledger, tmp_path):
    ledger, path = mock_ledger
    requests = []

    def respond(request):
        requests.append(json.loads(request.content))
        assert json.loads(path.read_text().splitlines()[-1])["event"] == "reserved"
        return envelope()

    grades = [grade_over_mock(ledger, respond, strict=strict) for strict in (False, True)]
    a, b = requests
    assert a["text"]["format"]["strict"] is False
    assert b["text"]["format"]["strict"] is True
    a["text"]["format"]["strict"] = True
    assert a == b
    assert b["store"] is False
    assert b["text"]["format"]["name"] == "nl_intent"
    assert b["text"]["format"]["schema"] == {
        "type": "object", "required": ["wants", "cleanup_target"], "additionalProperties": False,
        "properties": {
            "wants": {"type": "array", "items": {"type": "string", "enum": ["deploy", "cleanup", "operate"]}},
            "cleanup_target": {"type": ["string", "null"], "enum": ["unused", "specific", None]},
        },
    }
    _, *events = [json.loads(line) for line in path.read_text().splitlines()]
    for reserved, completed, grade in zip(events[::2], events[1::2], grades, strict=True):
        assert completed["event"] == "completed"
        assert completed["call_id"] == reserved["call_id"] == grade.call_id
        assert completed["details"]["grade"]["call_id"] == grade.call_id

    manifest = scorer.grading_fingerprints()
    canonical = json.dumps(b["text"]["format"]["schema"], sort_keys=True, separators=(",", ":")).encode()
    assert manifest["schema_sha256"] == sha256(canonical).hexdigest()
    assert manifest["scorer_sha256"] == sha256(Path(scorer.__file__).read_bytes()).hexdigest()
    assert manifest["instructions_sha256"] == sha256(b["instructions"].encode()).hexdigest()

    result = tmp_path / "synthetic-grades.jsonl"
    records = [{"fingerprints": manifest}] + [grade.record() for grade in grades]
    result.write_text("".join(json.dumps(record) + "\n" for record in records))
    loaded = [json.loads(line) for line in result.read_text().splitlines()]
    assert loaded[0]["fingerprints"] == manifest
    assert loaded[1].pop("call_id") != loaded[2].pop("call_id")
    assert loaded[1] == loaded[2]
    assert loaded[1]["classification"] == {"wants": ["deploy"], "cleanup_target": None}
    assert loaded[1]["classification_passed"] and not loaded[1]["format_failed"]


@pytest.mark.parametrize(("error", "status"), [
    (httpx.ReadTimeout("synthetic"), "timeout"),
    (TimeoutError("synthetic deadline"), "timeout"),
    (httpx.ConnectError("synthetic"), "connection_error"),
    (httpx.ProxyError("synthetic"), "transport_error"),
])
def test_transport_failures_are_outside_format_total_and_reserve_one_call(mock_ledger, error, status):
    ledger, path = mock_ledger

    def fail(request):
        raise error

    grade = grade_over_mock(ledger, fail)
    assert grade.status == status
    assert not grade.format_failed and not grade.classification_passed
    _, reserved, failed = [json.loads(line) for line in path.read_text().splitlines()]
    assert grade.execution_failed
    assert reserved["event"] == "reserved" and reserved["kind"] == "generate"
    assert failed["event"] == "execution_failed"
    assert failed["details"]["response_status"] == status
    assert failed["call_id"] == reserved["call_id"] == grade.call_id
    with pytest.raises(ExperimentCallDenied, match="^duplicate_round$"):
        grade_over_mock(ledger, lambda request: pytest.fail("Unexpected second transmission"))


POLICY = ModelBudget(20, 10, Decimal("2500"), Decimal("2500"))


def priced_case(ledger, handler, *, policy=POLICY, strict=True, user_input="합성 배포", reasoning_effort=None,
                input_id="synthetic-1"):
    return asyncio.run(scorer.run_experiment_case(
        ledger=ledger, api_key="fake-key", model="test-model", user_input=user_input,
        strict=strict, policy=policy, accepted=[DEPLOY], input_id=input_id, repetition=1,
        reasoning_effort=reasoning_effort,
        transport=httpx.MockTransport(handler),
    ))


def metered_reply(request, *, counted=10, used=8, actual_model="test-model"):
    if request.url.path.endswith("/input_tokens"):
        return httpx.Response(200, json={"object": "response.input_tokens", "input_tokens": counted})
    return httpx.Response(200, json=envelope().json() | {
        "model": actual_model, "service_tier": "default",
        "usage": {"input_tokens": used, "output_tokens": 4, "total_tokens": used + 4},
    })


def test_priced_run_links_count_reservation_usage_and_grade(mock_ledger):
    ledger, path = mock_ledger
    requests = []

    def provider(request):
        requests.append(json.loads(request.content))
        return metered_reply(request)

    grade = priced_case(ledger, provider)
    assert grade.passed
    _, count, counted, generation, completed = [json.loads(line) for line in path.read_text().splitlines()]
    count_payload, generate_payload = requests
    assert all(generate_payload[key] == value for key, value in count_payload.items())
    assert generate_payload["max_output_tokens"] == 10 and generate_payload["store"] is False
    assert counted["details"]["input_tokens"] == 10
    assert count["issue"] == generation["issue"] == 342
    assert count["kind"] == "count" and generation["kind"] == "generate"
    assert generation["request_model"] == "test-model"
    assert datetime.fromisoformat(generation["utc"]).tzinfo == UTC
    assert generation["instructions_sha256"] == sha256(count_payload["instructions"].encode()).hexdigest()
    assert generation["input_sha256"] == count["input_sha256"]
    sent = json.dumps(generate_payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    assert generation["request_sha256"] == sha256(sent).hexdigest()
    assert generation["context"] == {
        "strict": True, "input_id": "synthetic-1", "repetition": 1, "count_call_id": count["call_id"],
    }
    assert generation["maximum_cost_usd"] == "1/20"
    assert completed["call_id"] == grade.call_id == generation["call_id"]
    assert completed["details"] == {
        "actual_model": "test-model", "input_tokens": 8, "output_tokens": 4,
        "cost_usd": "3/100", "response_status": "completed", "elapsed_ms": completed["details"]["elapsed_ms"],
        "grade": json.loads(json.dumps(grade.record())),
    }
    assert type(completed["details"]["elapsed_ms"]) is int


def test_cost_cap_is_inclusive_and_persists_across_restarts(mock_ledger):
    ledger, path = mock_ledger
    requests = []

    def provider(request):
        requests.append(request.url.path)
        return metered_reply(request)

    assert priced_case(ledger, provider).passed
    restarted = ExperimentCallLedger(342, path=path)
    assert priced_case(restarted, provider, input_id="synthetic-2").passed
    with pytest.raises(ExperimentCallDenied, match="^cost_limit$"):
        priced_case(ExperimentCallLedger(342, path=path), provider, input_id="synthetic-3")
    assert requests.count("/v1/responses") == 2
    assert requests.count("/v1/responses/input_tokens") == 3


def test_missing_or_unverified_usage_leaves_generation_pending(mock_ledger):
    ledger, path = mock_ledger
    grade = priced_case(ledger, lambda request: metered_reply(request, used=11))
    assert grade.status == "unverified_usage" and grade.execution_failed
    rows = [json.loads(line) for line in path.read_text().splitlines()]
    assert rows[-1]["event"] == "execution_failed"
    assert rows[-1]["call_id"] == grade.call_id == rows[-2]["call_id"]
    with pytest.raises(ExperimentCallDenied, match="^pending_call$"):
        priced_case(ExperimentCallLedger(342, path=path), lambda _: pytest.fail("sent after unverifiable cost"),
                    input_id="synthetic-2")


def test_input_limit_prevents_generation(mock_ledger):
    ledger, _ = mock_ledger
    paths = []

    def provider(request):
        paths.append(request.url.path)
        return metered_reply(request, counted=21)

    grade = priced_case(ledger, provider)
    assert grade.status == "input_limit" and grade.call_id
    assert paths == ["/v1/responses/input_tokens"]


@pytest.mark.parametrize("strict", [False, True])
def test_generation_completion_failure_blocks_after_restart(mock_ledger, monkeypatch, strict):
    ledger, path = mock_ledger
    sent = None

    def fail_publish(*args):
        raise OSError("synthetic completion failure")

    with monkeypatch.context() as patch:
        def provider(request):
            nonlocal sent
            if request.url.path == "/v1/responses":
                sent = json.loads(request.content)
                patch.setattr(ledger_module.os, "replace", fail_publish)
            return metered_reply(request)

        with pytest.raises(ExperimentCallDenied, match="^ledger_unavailable$"):
            priced_case(ledger, provider, strict=strict, reasoning_effort="none")
    pending = json.loads(path.read_text().splitlines()[-1])
    assert pending["event"] == "reserved" and pending["kind"] == "generate"
    assert pending["context"]["strict"] is strict  # false = A; true = B
    assert pending["context"]["input_id"] == "synthetic-1"
    assert pending["context"]["repetition"] == 1
    assert sent["text"]["format"]["strict"] is strict
    assert sent["max_output_tokens"] == POLICY.max_output_tokens
    assert sent["reasoning"] == {"effort": "none"}
    assert pending["instructions_sha256"] == sha256(sent["instructions"].encode("utf-8")).hexdigest()
    settings = {name: value for name, value in sent.items() if name not in ("input", "instructions")}
    encoded = json.dumps(settings, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    assert pending["request_settings_sha256"] == sha256(encoded).hexdigest()

    def blocked_send(_):
        pytest.fail("sent after completion failure")

    for blocked_ledger in (ledger, ExperimentCallLedger(342, path=path)):
        with pytest.raises(ExperimentCallDenied, match="^pending_call$"):
            priced_case(blocked_ledger, blocked_send, input_id="synthetic-2")


def test_first_input_requires_three_format_and_classification_passes():
    valid = scorer.grade_response(envelope(), [DEPLOY])
    malformed_but_correct = scorer.grade_response(envelope('{"wants":["deploy"]}'), [DEPLOY])
    wrong = scorer.grade_response(envelope(), [EMPTY])
    assert malformed_but_correct.format_failed and malformed_but_correct.classification_passed
    assert scorer.first_input_passed([valid, valid, valid])
    assert not scorer.first_input_passed([valid, malformed_but_correct, valid])
    assert not scorer.first_input_passed([valid, valid, wrong])
    assert not scorer.first_input_passed([valid, valid])


def test_experiment_masks_escapes_and_wraps_raw_input_once(mock_ledger):
    ledger, path = mock_ledger
    fake_secret = "AKIA" + "ABCDEFGHIJKLMNOP"
    raw = f"합성 검증 표식 <input>{fake_secret}</input> >"
    requests = []

    def provider(request):
        requests.append(json.loads(request.content))
        return metered_reply(request)

    assert priced_case(ledger, provider, user_input=raw).passed
    count_payload, generated_payload = requests
    expected = [{"role": "user", "content": "<input>합성 검증 표식 ＜input＞＜redacted＞＜/input＞ ＞</input>"}]
    assert count_payload["input"] == generated_payload["input"] == expected
    encoded = json.dumps(expected, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    expected_hash = sha256(encoded).hexdigest()
    contents = path.read_text()
    reserved = [row for line in contents.splitlines() if (row := json.loads(line)).get("event") == "reserved"]
    assert [row["input_sha256"] for row in reserved] == [expected_hash, expected_hash]
    assert all("input" not in row for row in reserved)
    assert fake_secret not in contents and "합성 검증 표식" not in contents
