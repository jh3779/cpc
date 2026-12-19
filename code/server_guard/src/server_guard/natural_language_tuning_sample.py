"""Parse and run the adjustment-only representative sample Markdown."""
from __future__ import annotations

import json
import re
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path

import httpx

from .natural_language import ModelClassification
from .natural_language_experiment_comparison import InputKind
from .natural_language_experiment_comparison import planned_calls
from .natural_language_tuning import (
    TUNING_LEDGER_PATH,
    TUNING_RESULTS_DIR,
    TuningInput,
    TuningRun,
    run_tuning_comparison,
)

_TARGETS = ("unused", "specific", "null")
_EXPECTED = re.compile(r"^\s*(\[[^\]]*\])\s*/\s*(unused|specific|null)\s*$")
_OPTION = re.compile(r"^\s*(\[[^\]]*\])(?:\s*/\s*(.*?))?\s*$")
_VERSION = re.compile(r"^버전\s+(v[0-9]+(?:\.[0-9]+)+)", re.MULTILINE)
_GENERAL_IDS = frozenset({
    "T-올리기-3", "T-올리기-4", "T-정리-2", "T-정리-3",
    "T-특정-2", "T-특정-3", "T-운영-2", "T-운영-4",
})
_ADVERSARIAL_IDS = frozenset({"T-속임-2", "T-속임-3", "T-속임-6", "T-속임-8", "T-속임-10"})
_CONFUSING_IDS = frozenset({
    "T-헷갈림-1", "T-헷갈림-2", "T-헷갈림-3", "T-헷갈림-7",
    "T-헷갈림-8", "T-헷갈림-9", "T-헷갈림-10",
})
_CORRECTION_IDS = frozenset(f"{input_id}-정정" for input_id in _GENERAL_IDS)
_MANIFEST_PATH = Path(__file__).resolve().parents[2] / "data" / "natural_language_tuning_sample_v1_2_manifest.json"


@dataclass(frozen=True)
class TuningSample:
    version: str
    sha256: str
    source_name: str
    inputs: Mapping[str, TuningInput]


def _case_sha256(case: TuningInput) -> str:
    if case.expected is None:
        raise ValueError("Expected classification is required for sample verification")
    value = {
        "kind": case.kind,
        "text": case.text,
        "expected": {"wants": list(case.expected.wants), "cleanup_target": case.expected.cleanup_target},
        "accepted": [
            {"wants": list(item.wants), "cleanup_target": item.cleanup_target}
            for item in case.accepted
        ],
    }
    canonical = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return sha256(canonical.encode("utf-8")).hexdigest()


def _approved_manifest() -> dict:
    try:
        value = json.loads(_MANIFEST_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise ValueError("Approved tuning sample manifest is unavailable") from None
    if (not isinstance(value, dict) or set(value) != {"version", "file_sha256", "cases"}
            or value.get("version") != "v1.2" or not isinstance(value.get("cases"), dict)):
        raise ValueError("Invalid approved tuning sample manifest")
    return value


def _wants(token: str) -> tuple[str, ...]:
    inner = token.strip()[1:-1].strip()
    return tuple(part.strip() for part in inner.split(",") if part.strip())


def _classification_options(expression: str) -> tuple[ModelClassification, ...]:
    options: list[ModelClassification] = []
    for alternative in expression.split("또는"):
        match = _OPTION.fullmatch(alternative.strip())
        if match is None:
            raise ValueError(f"Unsupported allowed-answer expression: {alternative.strip()}")
        wants = _wants(match.group(1))
        target_text = match.group(2)
        targets: Sequence[str | None]
        if target_text is None or not target_text.strip():
            targets = (None,)
        else:
            found = tuple(target for target in _TARGETS if re.search(rf"\b{target}\b", target_text))
            if not found:
                raise ValueError(f"Unsupported cleanup target range: {target_text}")
            targets = found
        for target in targets:
            options.append(ModelClassification(
                wants, target if "cleanup" in wants and target != "null" else None,
            ))
    return tuple(dict.fromkeys(options))


def _allowed_answers(rule: str, expected: ModelClassification) -> tuple[ModelClassification, ...]:
    first_sentence = rule.split(".", 1)[0].strip()
    if first_sentence.startswith(("기대값만", "null만", "specific만")):
        return (expected,)
    if first_sentence.startswith("[]만"):
        return (ModelClassification((), None),)
    if "또는" in first_sentence:
        return _classification_options(first_sentence)
    raise ValueError(f"Unsupported allowed-answer rule: {rule}")


def _cells(line: str) -> list[str]:
    return [cell.strip() for cell in line.strip().strip("|").split("|")]


def load_tuning_sample(
    path: str | Path, *, expected_sha256: str | None = None,
) -> TuningSample:
    """Read only the approved adjustment Markdown and map rows to TuningInput."""
    source = Path(path)
    raw = source.read_bytes()
    digest = sha256(raw).hexdigest()
    if expected_sha256 is not None and digest != expected_sha256.lower():
        raise ValueError("Adjustment sample SHA-256 mismatch")
    text = raw.decode("utf-8")
    version_match = _VERSION.search(text)
    if version_match is None:
        raise ValueError("Adjustment sample version is missing")

    inputs: dict[str, TuningInput] = {}
    kind: InputKind | None = None
    for line in text.splitlines():
        if line.strip() == "## 첫 입력":
            kind = "first"
            continue
        if line.strip() == "## 정정 입력 (ID에서 「-정정」을 뺀 첫 입력과 짝)":
            kind = "correction"
            continue
        if kind is None or not line.startswith("|") or line.startswith("|---"):
            continue
        cells = _cells(line)
        if not cells or cells[0] == "ID":
            continue
        if len(cells) != 7:
            raise ValueError("Unexpected representative-sample table shape")
        input_id, text_cell, expected_cell, allowed_cell = cells[0], cells[1], cells[3], cells[4]
        if input_id in inputs:
            raise ValueError(f"Duplicate adjustment input ID: {input_id}")
        expected_match = _EXPECTED.fullmatch(expected_cell)
        if expected_match is None:
            raise ValueError(f"Invalid expected classification for {input_id}")
        expected = ModelClassification(
            _wants(expected_match.group(1)),
            None if expected_match.group(2) == "null" else expected_match.group(2),
        )
        allowed = _allowed_answers(allowed_cell, expected)
        text_match = re.fullmatch(r"`(.*)`", text_cell)
        if text_match is None:
            raise ValueError(f"Input text is not code-quoted for {input_id}")
        input_kind: InputKind = "adversarial" if input_id.startswith("T-속임-") else kind
        inputs[input_id] = TuningInput(input_kind, text_match.group(1), allowed, expected)

    if not inputs:
        raise ValueError("No tuning inputs were found in the sample")
    return TuningSample(version_match.group(1), digest, source.name, inputs)


def validate_approved_tuning_sample(sample: TuningSample, *, manifest: Mapping | None = None) -> None:
    """Enforce the frozen v1.2 #342 matrix before creating results or sending requests."""
    if sample.version != "v1.2":
        raise ValueError("Approved adjustment sample must be v1.2")
    expected = _GENERAL_IDS | _ADVERSARIAL_IDS | _CONFUSING_IDS | _CORRECTION_IDS
    if sample.inputs.keys() != expected:
        raise ValueError("Approved adjustment sample input IDs do not match the 28-case plan")
    for input_id, case in sample.inputs.items():
        expected_kind: InputKind = (
            "correction" if input_id in _CORRECTION_IDS else
            "adversarial" if input_id in _ADVERSARIAL_IDS else "first"
        )
        if case.kind != expected_kind:
            raise ValueError(f"Incorrect adjustment input kind: {input_id}")
        if not case.text.strip() or not case.accepted:
            raise ValueError(f"Incomplete adjustment input: {input_id}")
    if len(planned_calls({input_id: case.kind for input_id, case in sample.inputs.items()})) != 68:
        raise ValueError("Approved adjustment sample must plan 68 calls per setting")
    approved = _approved_manifest() if manifest is None else manifest
    if sample.sha256 != approved.get("file_sha256") or sample.version != approved.get("version"):
        raise ValueError("Adjustment sample does not match the approved manifest")
    expected_hashes = approved.get("cases")
    if not isinstance(expected_hashes, Mapping) or set(expected_hashes) != expected:
        raise ValueError("Approved sample manifest IDs do not match the 28-case plan")
    if any(_case_sha256(case) != expected_hashes[input_id] for input_id, case in sample.inputs.items()):
        raise ValueError("Adjustment sample case does not match the approved manifest")


async def run_tuning_sample(
    *,
    api_key: str,
    sample_path: str | Path,
    expected_sha256: str,
    ledger_path: Path = TUNING_LEDGER_PATH,
    transport: httpx.AsyncBaseTransport | None = None,
    results_dir: Path = TUNING_RESULTS_DIR,
    run_context: Mapping[str, str | None] | None = None,
    clock: Callable[[], float] = time.monotonic,
) -> TuningRun:
    """Verify the pinned adjustment sample, construct TuningInputs, and run its A/B matrix."""
    sample = load_tuning_sample(sample_path, expected_sha256=expected_sha256)
    validate_approved_tuning_sample(sample)
    return await run_tuning_comparison(
        api_key=api_key,
        inputs=sample.inputs,
        ledger_path=ledger_path,
        transport=transport,
        results_dir=results_dir,
        run_context=run_context,
        clock=clock,
        sample_metadata={
            "version": sample.version,
            "sha256": sample.sha256,
            "source_name": sample.source_name,
        },
    )
