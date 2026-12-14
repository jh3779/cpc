"""Parse and run the adjustment-only representative sample Markdown."""
from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path

import httpx

from .natural_language import ModelClassification
from .natural_language_experiment_comparison import InputKind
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


@dataclass(frozen=True)
class TuningSample:
    version: str
    sha256: str
    source_name: str
    inputs: Mapping[str, TuningInput]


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
        inputs[input_id] = TuningInput(input_kind, text_match.group(1), allowed)

    if not inputs:
        raise ValueError("No tuning inputs were found in the sample")
    return TuningSample(version_match.group(1), digest, source.name, inputs)


async def run_tuning_sample(
    *,
    api_key: str,
    sample_path: str | Path,
    expected_sha256: str,
    ledger_path: Path = TUNING_LEDGER_PATH,
    transport: httpx.AsyncBaseTransport | None = None,
    results_dir: Path = TUNING_RESULTS_DIR,
) -> TuningRun:
    """Verify the pinned adjustment sample, construct TuningInputs, and run its A/B matrix."""
    sample = load_tuning_sample(sample_path, expected_sha256=expected_sha256)
    return await run_tuning_comparison(
        api_key=api_key,
        inputs=sample.inputs,
        ledger_path=ledger_path,
        transport=transport,
        results_dir=results_dir,
        sample_metadata={
            "version": sample.version,
            "sha256": sample.sha256,
            "source_name": sample.source_name,
        },
    )
