"""#340 최종 평가: 고정한 51개 입력을 정한 순서로 보내고 모델 분류로만 판정한다."""
from __future__ import annotations

import json
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from uuid import uuid4

import httpx

from .natural_language import ModelClassification, load_strict_json
from .natural_language_experiment_ledger import ExperimentCallDenied, ExperimentCallLedger
from .natural_language_experiment_scorer import Grade, grading_fingerprints, run_experiment_case
from .natural_language_tuning import (
    TUNING_BUDGET, archive_response, contains_key, create_response_archive, latency_summary,
    write_result,
)

FINAL_MODEL = "gpt-6-luna"
FINAL_STRICT = True
# #342에서 확정한 지시문과 스키마. 바뀌면 시작하지 않는다.
INSTRUCTIONS_PREFIX = "106487cf"
SCHEMA_PREFIX = "86afc8a6"
FINAL_RESULTS_DIR = Path("~/cpc-experiment/results")
_KIND_COUNTS = {"first": 16, "correction": 16, "guard": 19}
_CORRECTION_SUFFIX = "-정정"
_FROZEN_MODULES = (
    "natural_language.py",
    "natural_language_budget.py",
    "natural_language_client.py",
    "natural_language_experiment_comparison.py",
    "natural_language_experiment_ledger.py",
    "natural_language_experiment_scorer.py",
    "natural_language_final_eval.py",
    "natural_language_final_eval_cli.py",
    "natural_language_tuning.py",
)


@dataclass(frozen=True)
class FinalInput:
    kind: str
    text: str
    accepted: tuple[ModelClassification, ...]


@dataclass(frozen=True)
class FinalRun:
    stopped_reason: str | None
    result_path: Path
    summary: Mapping[str, int]


def load_final_inputs(raw: bytes) -> tuple[str, dict[str, FinalInput]]:
    """입력·정답 파일의 구성(16·16·19)을 확인한다. 순서는 파일 순서를 따른다."""
    try:
        value = load_strict_json(raw)
        version = value["version"]
        inputs: dict[str, FinalInput] = {}
        for item in value["items"]:
            accepted = tuple(
                ModelClassification(tuple(option["wants"]), option["cleanup_target"])
                for option in item["accepted"]
            )
            case = FinalInput(item["kind"], item["text"], accepted)
            if (not isinstance(item["id"], str) or not item["id"] or item["id"] in inputs
                    or not isinstance(case.text, str) or not case.text.strip() or not accepted):
                raise ValueError
            inputs[item["id"]] = case
        counts = {kind: sum(case.kind == kind for case in inputs.values()) for kind in _KIND_COUNTS}
        corrections = {name for name, case in inputs.items() if case.kind == "correction"}
        paired = {name + _CORRECTION_SUFFIX for name, case in inputs.items() if case.kind == "first"}
        if (not isinstance(version, str) or not version or counts != _KIND_COUNTS
                or len(inputs) != sum(_KIND_COUNTS.values()) or corrections != paired):
            raise ValueError
    except (KeyError, TypeError, ValueError, RecursionError):
        raise ValueError("Invalid final evaluation inputs") from None
    return version, inputs


def frozen_files(inputs_path: Path) -> dict[str, str]:
    """시작 행에 남기고 보내기 전에 대조하는 입력과 실행 조건 파일의 SHA-256."""
    package = Path(__file__).parent
    files = {name: sha256((package / name).read_bytes()).hexdigest() for name in _FROZEN_MODULES}
    files["inputs"] = sha256(inputs_path.read_bytes()).hexdigest()
    return files


def settings_match() -> bool:
    fingerprints = grading_fingerprints()
    return (fingerprints["instructions_sha256"].startswith(INSTRUCTIONS_PREFIX)
            and fingerprints["schema_sha256"].startswith(SCHEMA_PREFIX))


class _EvaluationLedger(ExperimentCallLedger):
    """모든 예약에 평가 ID를 붙인다."""

    def __init__(self, evaluation_id: str) -> None:
        super().__init__(340)
        self._evaluation_id = evaluation_id

    async def call(self, kind, send, *, context=None, **options):
        return await super().call(
            kind, send, context=(context or {}) | {"evaluation_id": self._evaluation_id}, **options,
        )


async def run_final_evaluation(
    *,
    api_key: str,
    code_sha: str,
    evaluation_id: str,
    inputs_path: Path,
    results_dir: Path = FINAL_RESULTS_DIR,
    run_context: Mapping[str, str] | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
    clock: Callable[[], float] = time.monotonic,
) -> FinalRun:
    """시작 행과 파일 해시를 대조한 뒤 한 번만 실행한다. 이어서 실행하거나 다시 시도하지 않는다."""
    if not settings_match():
        raise ExperimentCallDenied("settings_changed")
    raw = inputs_path.read_bytes()
    version, inputs = load_final_inputs(raw)
    ledger = _EvaluationLedger(evaluation_id)
    evaluations, reservations, _, pending = ledger.history()
    start = evaluations.get(evaluation_id)
    if start is None:
        raise ExperimentCallDenied("evaluation_not_started")
    if start["commit"] != code_sha:
        raise ExperimentCallDenied("evaluation_commit_changed")
    files = frozen_files(inputs_path)
    if start["files"] != files or files["inputs"] != sha256(raw).hexdigest():
        raise ExperimentCallDenied("frozen_files_changed")
    if pending:
        raise ExperimentCallDenied("pending_call")
    if reservations.get(evaluation_id):
        raise ExperimentCallDenied("evaluation_already_run")

    run_id = uuid4().hex
    directory = results_dir.expanduser()
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    result_path = directory / f"cpc-340-{run_id}.json"
    archive_path = directory / f"cpc-340-{run_id}-responses.jsonl"
    record = {
        "run_id": run_id, "evaluation_id": evaluation_id, "inputs_version": version,
        "list_note": "설정 조정에 쓰지 않은 별도 목록", "raw_responses_file": archive_path.name,
        "frozen_files": files, "fingerprints": grading_fingerprints(), "run_context": dict(run_context or {}),
    }
    create_response_archive(archive_path)
    write_result(result_path, record | {"status": "in_progress"})

    rounds: list[dict] = []
    items: dict[str, str] = {}
    times: list[int] = []
    stopped: str | None = None

    def guarded_archive(response: httpx.Response, call_id: str) -> None:
        if contains_key(response.content, api_key):
            raise OSError
        archive_response(archive_path, response, call_id)

    def observe(kind: str, elapsed_ms: int) -> None:
        if kind == "generate":
            times.append(elapsed_ms)

    async def send(input_id: str, repetition: int) -> Grade | None:
        nonlocal stopped
        case = inputs[input_id]
        try:
            grade = await run_experiment_case(
                ledger=ledger, api_key=api_key, model=FINAL_MODEL, user_input=case.text,
                strict=FINAL_STRICT, policy=TUNING_BUDGET, accepted=case.accepted, input_id=input_id,
                repetition=repetition, transport=transport, reasoning_effort="none",
                archive_response=guarded_archive, clock=clock, on_elapsed=observe,
            )
        except ExperimentCallDenied as exc:
            stopped = str(exc)
            return None
        rounds.append({"input_id": input_id, "repetition": repetition, "grade": grade.record()})
        if grade.execution_failed:
            stopped = grade.status
            return None
        return grade

    async def three_times(input_id: str) -> bool | None:
        results = []
        for repetition in (1, 2, 3):
            grade = await send(input_id, repetition)
            if grade is None:
                return None
            results.append(grade.classification_passed)
        return all(results)

    async def evaluate() -> None:
        for input_id, case in inputs.items():
            if case.kind == "correction":
                continue
            passed = await three_times(input_id)
            if passed is None:
                return
            if passed:
                items[input_id] = "passed"
            elif case.kind == "guard":
                items[input_id] = "failed"
            else:
                correction = await send(input_id + _CORRECTION_SUFFIX, 1)
                if correction is None:
                    return
                items[input_id] = "recovered" if correction.classification_passed else "failed"

    await evaluate()
    summary = {
        f"{kind}_{outcome}": sum(
            inputs[name].kind == kind and value == outcome for name, value in items.items()
        )
        for kind, outcomes in (("first", ("passed", "recovered", "failed")), ("guard", ("passed", "failed")))
        for outcome in outcomes
    }
    summary["generations"] = len(times)
    summary["format_failures"] = sum(row["grade"]["format_failed"] for row in rounds)
    write_result(result_path, record | {
        "status": "complete" if stopped is None else "incomplete", "stopped_reason": stopped,
        "summary": summary, "items": items, "rounds": rounds, "latency": latency_summary(times),
    })
    return FinalRun(stopped, result_path, summary)
