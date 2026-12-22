"""#342 설정 조정의 실행 조건을 두 비교 후보에 동일하게 적용한다."""
from __future__ import annotations

import json
import os
import re
import time
from base64 import b64encode
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, dataclass
from decimal import Decimal
from functools import partial
from itertools import product
from pathlib import Path
from statistics import median
from tempfile import NamedTemporaryFile
from uuid import uuid4

import httpx

from .natural_language import ModelClassification
from .natural_language_budget import ModelBudget
from .natural_language_experiment_comparison import (
    Call, Comparison, InputKind, TrialResults, compare_settings, planned_calls,
)
from .natural_language_experiment_ledger import CallKind, ExperimentCallDenied, ExperimentCallLedger
from .natural_language_experiment_scorer import Grade, grading_fingerprints, run_experiment_case

TUNING_LEDGER_PATH = Path("~/cpc-experiment/nl-tuning-272.jsonl")
TUNING_RESULTS_DIR = Path("~/cpc-experiment/results")
TUNING_MODEL = "gpt-6-luna"
# 실험 중 응답 제한은 멈춘 요청만 막는다. 서비스 기준을 넘긴 호출은 실패가 아니라 따로 센다.
TUNING_TIMEOUT_SECONDS = 60
SERVICE_LIMIT_SECONDS = 10
TUNING_BUDGET = ModelBudget(
    max_input_tokens=1024,
    max_output_tokens=256,
    input_usd_per_million=Decimal("0.10"),
    output_usd_per_million=Decimal("0.50"),
)


async def run_tuning_case(
    *,
    api_key: str,
    user_input: str,
    strict: bool,
    accepted: Sequence[ModelClassification],
    input_id: str,
    repetition: int,
    ledger_path: Path = TUNING_LEDGER_PATH,
    transport: httpx.AsyncBaseTransport | None = None,
    archive_response: Callable[[httpx.Response, str], None] | None = None,
    clock: Callable[[], float] = time.monotonic,
    on_elapsed: Callable[[CallKind, int], None] | None = None,
) -> Grade:
    """초기화된 #342 원장에 예약하고, 확정한 조건으로 한 회차를 처리한다."""
    def guarded_archive(response: httpx.Response, call_id: str) -> None:
        assert archive_response is not None
        if _contains_key(response.content, api_key):
            # 기존 원문 저장 실패 경로가 고정된 사유를 기록하고 예약을 유지한다.
            raise OSError
        archive_response(response, call_id)

    return await run_experiment_case(
        ledger=ExperimentCallLedger(342, path=ledger_path),
        api_key=api_key,
        model=TUNING_MODEL,
        user_input=user_input,
        strict=strict,
        policy=TUNING_BUDGET,
        accepted=accepted,
        input_id=input_id,
        repetition=repetition,
        transport=transport,
        reasoning_effort="none",
        archive_response=guarded_archive if archive_response is not None else None,
        timeout_seconds=TUNING_TIMEOUT_SECONDS,
        clock=clock,
        on_elapsed=on_elapsed,
    )


@dataclass(frozen=True)
class TuningInput:
    kind: InputKind
    text: str
    accepted: Sequence[ModelClassification]
    expected: ModelClassification | None = None


@dataclass(frozen=True)
class TuningRun:
    comparison: Comparison
    a: TrialResults
    b: TrialResults
    stopped_reason: str | None = None
    result_path: Path | None = None
    latency: Mapping[str, Mapping[str, int | None]] | None = None


def _latency_summary(elapsed: Sequence[int]) -> dict[str, int | None]:
    """한 설정에서 실제로 보낸 생성 호출의 소요 시간(밀리초) 집계."""
    return {
        "first_generation_elapsed_ms": elapsed[0] if elapsed else None,
        "calls": len(elapsed),
        "median_elapsed_ms": round(median(elapsed)) if elapsed else None,
        "max_elapsed_ms": max(elapsed, default=None),
        "over_10s_count": sum(value > SERVICE_LIMIT_SECONDS * 1000 for value in elapsed),
    }


def _write_result(path: Path, record: dict) -> None:
    with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as stream:
        temporary = Path(stream.name)
        try:
            json.dump(record, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
            stream.close()
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)


def _create_response_archive(path: Path) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)
    directory_fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(directory_fd)
    finally:
        os.close(directory_fd)


_JSON_STRING = re.compile(r'"(?:[^"\\\x00-\x1f]|\\(?:["\\/bfnrt]|u[0-9a-fA-F]{4}))*"')


def _contains_key(body: bytes, api_key: str) -> bool:
    if not api_key:
        return False
    forms = {api_key, *(json.dumps(api_key, ensure_ascii=ascii_only)[1:-1] for ascii_only in (True, False))}
    if any(form.encode("utf-8") in body for form in forms):
        return True
    # JSON 문자열에서 \uXXXX 등 다른 이스케이프 표기도 풀고 부분 문자열만 비교한다.
    return any(
        any(form in json.loads(token[0]) for form in forms)
        for token in _JSON_STRING.finditer(body.decode("utf-8", errors="replace"))
    )


def _archive_response(path: Path, response: httpx.Response, call_id: str) -> None:
    record = {
        "call_id": call_id, "status_code": response.status_code,
        "elapsed_ms": response.extensions.get("elapsed_ms"),
    }
    try:
        record["body"] = response.content.decode("utf-8")
    except UnicodeDecodeError:
        record["body_base64"] = b64encode(response.content).decode("ascii")
    line = (json.dumps(record, ensure_ascii=False) + "\n").encode("utf-8")
    # r+b keeps a missing archive from being recreated with different permissions.
    with path.open("r+b") as stream:
        stream.seek(0, os.SEEK_END)
        stream.write(line)
        stream.flush()
        os.fsync(stream.fileno())


async def run_tuning_comparison(
    *,
    api_key: str,
    inputs: Mapping[str, TuningInput],
    ledger_path: Path = TUNING_LEDGER_PATH,
    transport: httpx.AsyncBaseTransport | None = None,
    results_dir: Path = TUNING_RESULTS_DIR,
    sample_metadata: Mapping[str, str] | None = None,
    run_context: Mapping[str, str | None] | None = None,
    clock: Callable[[], float] = time.monotonic,
) -> TuningRun:
    """호출자가 제공한 한 차례의 입력을 A/B로 짝지어 실행하고 별도 모듈에서 비교한다."""
    kinds = {input_id: case.kind for input_id, case in inputs.items()}
    calls = planned_calls(kinds)
    if any(not input_id or not case.text.strip() or not case.accepted for input_id, case in inputs.items()):
        raise ValueError("Each planned input requires an ID, text and accepted classifications")
    fingerprints = grading_fingerprints()
    instructions_hash = fingerprints["instructions_sha256"]
    run_id = uuid4().hex
    directory = results_dir.expanduser()
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    result_path = directory / f"cpc-342-{run_id}.json"
    archive_path = directory / f"cpc-342-{run_id}-responses.jsonl"
    record = {
        "run_id": run_id,
        "raw_responses_file": archive_path.name,
        "ledger_path": str(ledger_path.expanduser().resolve()),
        "fingerprints": fingerprints,
        "planned": [
            {"input_id": input_id, "kind": kinds[input_id], "repetition": repetition}
            for input_id, repetition in calls
        ],
    }
    if sample_metadata is not None:
        record["sample"] = dict(sample_metadata)
    if run_context is not None:
        record["run_context"] = dict(run_context)
    _create_response_archive(archive_path)
    _write_result(result_path, record | {"status": "in_progress"})
    a: dict[Call, Grade] = {}
    b: dict[Call, Grade] = {}
    stopped_reason = None
    generation_times: dict[bool, list[int]] = {False: [], True: []}

    def observe(times: list[int], kind: CallKind, elapsed_ms: int) -> None:
        if kind == "generate":
            times.append(elapsed_ms)

    for (input_id, repetition), (strict, grades) in product(calls, ((False, a), (True, b))):
        case = inputs[input_id]
        try:
            grade = await run_tuning_case(
                api_key=api_key, user_input=case.text, strict=strict, accepted=case.accepted,
                input_id=input_id, repetition=repetition, ledger_path=ledger_path, transport=transport,
                archive_response=partial(_archive_response, archive_path),
                clock=clock, on_elapsed=partial(observe, generation_times[strict]),
            )
        except ExperimentCallDenied as exc:
            stopped_reason = str(exc)
            break
        grades[input_id, repetition] = grade
        if grade.execution_failed:
            stopped_reason = grade.status
            break

    results_a = TrialResults(instructions_hash, a)
    results_b = TrialResults(instructions_hash, b)
    comparison = compare_settings(kinds, results_a, results_b)
    latency = {"A": _latency_summary(generation_times[False]), "B": _latency_summary(generation_times[True])}
    _write_result(result_path, record | {
        "status": "complete" if comparison.winner is not None else "incomplete",
        "stopped_reason": stopped_reason,
        "comparison": asdict(comparison),
        "latency": latency,
        "rounds": {
            setting: [
                {"input_id": input_id, "repetition": repetition, "grade": grade.record()}
                for (input_id, repetition), grade in grades.items()
            ]
            for setting, grades in (("A", a), ("B", b))
        },
    })
    return TuningRun(comparison, results_a, results_b, stopped_reason, result_path, latency)


# #340 최종 평가 실행기가 같은 저장 규칙을 쓴다.
write_result = _write_result
create_response_archive = _create_response_archive
archive_response = _archive_response
contains_key = _contains_key
latency_summary = _latency_summary
