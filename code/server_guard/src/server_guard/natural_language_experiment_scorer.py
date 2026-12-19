"""PR #342의 공통 응답 형식과 모델 분류를 각각 채점한다."""
from __future__ import annotations

import json
import time
from collections.abc import Awaitable, Callable, Sequence
from copy import deepcopy
from dataclasses import asdict, dataclass, replace
from fractions import Fraction
from functools import partial
from hashlib import sha256
from pathlib import Path
from typing import Literal, TypeVar

import httpx

from .natural_language import (
    ModelClassification,
    load_strict_json,
    normalize_model_classification,
    prepare_user_input,
)
from .natural_language_budget import ModelBudget
from .natural_language_client import (
    NaturalLanguageClientError,
    NaturalLanguageTransportError,
    ResponsesHTTPClient,
    TransportFailure,
    decode_responses_output,
    generation_payload,
    responses_input,
    verify_usage,
)
from .natural_language_experiment_ledger import CallKind, ExperimentCallLedger, ExperimentExecutionFailed

_SCHEMA = {
    "type": "object",
    "properties": {
        "wants": {"type": "array", "items": {"type": "string", "enum": ["deploy", "cleanup", "operate"]}},
        "cleanup_target": {"type": ["string", "null"], "enum": ["unused", "specific", None]},
    },
    "required": ["wants", "cleanup_target"],
    "additionalProperties": False,
}
FormatFailure = Literal["parse_error", "schema_mismatch", "refusal", "incomplete"]
_Status = Literal[
    "valid", "response_error", "http_error", "invalid_count", "input_limit",
    "unverified_usage", "raw_response_write_failed",
] | FormatFailure | TransportFailure
_FORMAT_FAILURES = frozenset({"parse_error", "schema_mismatch", "refusal", "incomplete"})
_EXECUTION_FAILURES = frozenset({
    "timeout", "connection_error", "transport_error", "http_error", "response_error",
    "invalid_count", "input_limit", "unverified_usage", "raw_response_write_failed",
})


@dataclass(frozen=True)
class Grade:
    status: _Status
    classification_passed: bool = False
    classification: ModelClassification | None = None
    call_id: str | None = None
    unsupported_want: bool = False

    @property
    def format_failed(self) -> bool:
        return self.status in _FORMAT_FAILURES

    @property
    def passed(self) -> bool:
        return self.status == "valid" and self.classification_passed

    @property
    def execution_failed(self) -> bool:
        return self.status in _EXECUTION_FAILURES

    @property
    def confirmed_misclassification(self) -> bool:
        return self.unsupported_want or (
            self.classification is not None and not self.classification_passed
        )

    def record(self) -> dict:
        """JSONL 결과에 쓸 형식과 분류 판정을 반환한다."""
        return asdict(self) | {
            "format_failed": self.format_failed, "execution_failed": self.execution_failed, "passed": self.passed,
            "confirmed_misclassification": self.confirmed_misclassification,
        }


def first_input_passed(grades: Sequence[Grade]) -> bool:
    """한 입력·한 설정의 세 반복에만 적용한다."""
    return len(grades) == 3 and all(grade.passed for grade in grades)


def experiment_input(model: str, user_input: str, *, strict: bool) -> dict:
    """원문을 서비스와 같이 전처리하고 두 설정의 공통 스키마를 적용한다."""
    return responses_input(model, prepare_user_input(user_input)) | {
        "text": {"format": {
            "type": "json_schema", "name": "nl_intent", "strict": strict, "schema": deepcopy(_SCHEMA),
        }},
    }


def grading_fingerprints() -> dict[str, str]:
    """실행 전에 저장할 SHA-256. 스키마는 정렬된 키와 공백 없는 UTF-8 JSON으로 해시한다."""
    schema_bytes = json.dumps(_SCHEMA, sort_keys=True, separators=(",", ":")).encode("utf-8")
    source = Path(__file__)
    return {
        "schema_sha256": sha256(schema_bytes).hexdigest(),
        "scorer_sha256": sha256(source.read_bytes()).hexdigest(),
        "server_rules_sha256": sha256(source.with_name("natural_language.py").read_bytes()).hexdigest(),
        "responses_client_sha256": sha256(source.with_name("natural_language_client.py").read_bytes()).hexdigest(),
        "instructions_sha256": sha256(responses_input("", "")["instructions"].encode("utf-8")).hexdigest(),
    }


def _matches_schema(value: object) -> bool:
    # 공통 스키마가 사용하는 객체 키, 배열, enum 제약을 원본에 적용한다.
    if not isinstance(value, dict) or value.keys() != set(_SCHEMA["required"]):
        return False
    properties = _SCHEMA["properties"]
    wants = value["wants"]
    return (
        isinstance(wants, list)
        and all(want in properties["wants"]["items"]["enum"] for want in wants)
        and value["cleanup_target"] in properties["cleanup_target"]["enum"]
    )


def grade_response(response: httpx.Response, accepted: Sequence[ModelClassification]) -> Grade:
    """원본 형식을 검사하고, 서버가 정리한 모델 답을 허용 답안들과 대조한다."""
    if not accepted:
        raise ValueError("At least one accepted classification is required")
    if not response.is_success:
        return Grade("http_error")
    try:
        envelope = load_strict_json(response.content)
    except (ValueError, RecursionError):
        return Grade("response_error")
    status, raw = decode_responses_output(envelope)
    if status != "text" or raw is None:
        return Grade(status if status != "text" else "response_error")

    try:
        answer = load_strict_json(raw)
    except (ValueError, RecursionError):
        return Grade("parse_error")
    format_status = "valid" if _matches_schema(answer) else "schema_mismatch"
    classification = normalize_model_classification(answer)
    if classification is None:
        wants = answer.get("wants") if isinstance(answer, dict) else None
        allowed_wants = _SCHEMA["properties"]["wants"]["items"]["enum"]
        unsupported_want = isinstance(wants, list) and any(
            isinstance(want, str) and want not in allowed_wants for want in wants
        )
        return Grade(format_status, unsupported_want=unsupported_want)

    wants = set(classification.wants)
    passed = any(
        wants == set(candidate.wants)
        and ("cleanup" not in wants or classification.cleanup_target == candidate.cleanup_target)
        for candidate in accepted
    )
    return Grade(format_status, passed, classification)


_Response = TypeVar("_Response")


async def _send(send: Callable[[], Awaitable[_Response]], *, count: bool = False) -> _Response:
    try:
        return await send()
    except NaturalLanguageTransportError as exc:
        raise ExperimentExecutionFailed(exc.reason) from None
    except NaturalLanguageClientError:
        if not count:
            raise
        raise ExperimentExecutionFailed("invalid_count") from None


async def _record_generation(
    ledger: ExperimentCallLedger, send: Callable[[], Awaitable[httpx.Response]], *,
    payload: dict,
    accepted: Sequence[ModelClassification],
    maximum_cost_usd: Fraction | None = None,
    context: dict | None = None,
    verify: Callable[[httpx.Response], dict] | None = None,
    archive_response: Callable[[httpx.Response, str], None] | None = None,
    elapsed_ms: Callable[[], int | None] | None = None,
) -> Grade:
    grade = None

    def completed(response: httpx.Response, call_id: str) -> dict:
        nonlocal grade
        if archive_response is not None and response.is_success:
            try:
                archive_response(response, call_id)
            except OSError:
                raise ExperimentExecutionFailed("raw_response_write_failed") from None
        details = verify(response) if verify is not None else {}
        grade = replace(grade_response(response, accepted), call_id=call_id)
        return details | {"grade": grade.record()}

    try:
        await ledger.call(
            "generate", partial(_send, send), payload=payload,
            maximum_cost_usd=maximum_cost_usd, context=context, completed=completed,
            elapsed_ms=elapsed_ms,
        )
    except ExperimentExecutionFailed as exc:
        return Grade(exc.reason, call_id=exc.call_id)
    assert grade is not None
    return grade


async def run_experiment_case(
    *,
    ledger: ExperimentCallLedger,
    api_key: str,
    model: str,
    user_input: str,
    strict: bool,
    policy: ModelBudget,
    accepted: Sequence[ModelClassification],
    input_id: str,
    repetition: int,
    transport: httpx.AsyncBaseTransport | None = None,
    reasoning_effort: Literal["none"] | None = None,
    archive_response: Callable[[httpx.Response, str], None] | None = None,
    timeout_seconds: float | None = None,
    clock: Callable[[], float] = time.monotonic,
    on_elapsed: Callable[[CallKind, int], None] | None = None,
) -> Grade:
    """계량·예약·검증을 연결한다. 사용자 원문을 전처리한다. 승인된 모델·단가·한도는 호출자가 공급한다."""
    if not accepted or not input_id or type(repetition) is not int or repetition < 1:
        raise ValueError("Expected classifications, input ID and repetition are required")
    policy.maximum_cost_usd()  # 계량 전에 토큰 상한과 단가도 검증한다.
    # 응답 제한을 주지 않으면 클라이언트 기본값을 쓴다.
    limit = {} if timeout_seconds is None else {"timeout_seconds": timeout_seconds}
    client = ResponsesHTTPClient(transport=transport, clock=clock, on_elapsed=on_elapsed, **limit)
    payload = experiment_input(model, user_input, strict=strict)
    if reasoning_effort is not None:
        payload["reasoning"] = {"effort": reasoning_effort}
    context = {"input_id": input_id, "repetition": repetition, "strict": strict}
    count_call_id = None

    def count_completed(tokens: int, call_id: str) -> dict:
        nonlocal count_call_id
        count_call_id = call_id
        status = "completed" if tokens <= policy.max_input_tokens else "input_limit"
        return {"input_tokens": tokens, "response_status": status}

    try:
        count = await ledger.call(
            "count", partial(_send, partial(client.count, payload, api_key), count=True),
            payload=payload, context=context, completed=count_completed,
            elapsed_ms=lambda: client.elapsed_ms,
        )
    except ExperimentExecutionFailed as exc:
        return Grade(exc.reason, call_id=exc.call_id)
    if count > policy.max_input_tokens:
        return Grade("input_limit", call_id=count_call_id)
    maximum_cost = policy.cost_usd(count, policy.max_output_tokens)

    def verify(response: httpx.Response) -> dict:
        if not response.is_success:
            raise ExperimentExecutionFailed("http_error")
        try:
            envelope = load_strict_json(response.content)
            input_tokens, output_tokens, cost = verify_usage(
                envelope, model=model, policy=policy, counted_input_tokens=count,
                maximum_cost_usd=maximum_cost,
            )
        except (ValueError, RecursionError, NaturalLanguageClientError):
            raise ExperimentExecutionFailed("unverified_usage") from None
        return {
            "actual_model": envelope["model"], "input_tokens": input_tokens,
            "output_tokens": output_tokens, "cost_usd": str(cost),
            "response_status": envelope.get("status"),
        }

    return await _record_generation(
        ledger, partial(client.generate, payload, api_key, policy.max_output_tokens),
        payload=generation_payload(payload, policy.max_output_tokens),
        accepted=accepted, maximum_cost_usd=maximum_cost,
        context=context | {"count_call_id": count_call_id}, verify=verify,
        archive_response=archive_response,
        elapsed_ms=lambda: client.elapsed_ms,
    )


async def grade_fake_response(
    *,
    ledger: ExperimentCallLedger,
    transport: httpx.MockTransport,
    model: str,
    user_input: str,
    strict: bool,
    max_output_tokens: int,
    accepted: Sequence[ModelClassification],
    input_id: str,
) -> Grade:
    """계량·과금 검증을 생략하는 채점 단위 시험 전용 진입점."""
    if type(transport) is not httpx.MockTransport or not isinstance(ledger, ExperimentCallLedger):
        raise TypeError("A mock transport and an experiment ledger are required")
    if not accepted:
        raise ValueError("At least one accepted classification is required")
    client = ResponsesHTTPClient(transport=transport)
    payload = experiment_input(model, user_input, strict=strict)
    return await _record_generation(
        ledger, partial(client.generate, payload, "fake-key", max_output_tokens),
        payload=generation_payload(payload, max_output_tokens), accepted=accepted,
        context={"strict": strict, "input_id": input_id, "repetition": 1},
    )
