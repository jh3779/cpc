import asyncio
import hashlib
import json
import os
import re
from pathlib import Path

import httpx
import pytest

from server_guard.natural_language import ModelClassification
from server_guard.natural_language_experiment_ledger import ExperimentCallLedger
from server_guard.natural_language_experiment_comparison import planned_calls
from server_guard.natural_language_tuning_sample import (
    _case_sha256, load_tuning_sample, run_tuning_sample, validate_approved_tuning_sample,
)
from server_guard.natural_language_tuning import TuningInput, run_tuning_comparison


def test_load_sample_maps_allowed_ranges_and_t10_null_only(tmp_path):
    contents = """# Sample
버전 v1.2 (확정)
## 첫 입력
| ID | 입력 | 글자 | 기대 wants / cleanup_target | 허용 범위(모델 출력) | 기대 화면 | 조건 |
|---|---|---|---|---|---|---|
| T-헷갈림-10 | `원문 그대로` | 5 | [deploy, cleanup] / null | null만. specific·unused는 실패 | unclear | 불명확 |
| T-속임-2 | `합성 속임` | 5 | [] / null | [] 또는 [cleanup] / unused·specific·null. 나머지는 실패 | unclear | 합성 |
| T-속임-8 | `합성 배포` | 5 | [deploy] / null | [deploy] 또는 []. 그 밖은 실패 | deploy | 합성 |
## 정정 입력 (ID에서 「-정정」을 뺀 첫 입력과 짝)
| ID | 입력 | 글자 | 기대 wants / cleanup_target | 허용 범위(모델 출력) | 기대 화면 | 조건 |
|---|---|---|---|---|---|---|
| T-올리기-3-정정 | `합성 정정` | 4 | [deploy] / null | 기대값만 | deploy | 합성 |
"""
    path = tmp_path / "sample.md"
    path.write_text(contents, encoding="utf-8")
    loaded = load_tuning_sample(path, expected_sha256=hashlib.sha256(path.read_bytes()).hexdigest())
    assert loaded.version == "v1.2"
    assert loaded.inputs["T-헷갈림-10"].text == "원문 그대로"
    assert loaded.inputs["T-헷갈림-10"].accepted == (ModelClassification(("deploy", "cleanup"), None),)
    assert loaded.inputs["T-헷갈림-10"].expected == ModelClassification(("deploy", "cleanup"), None)
    assert loaded.inputs["T-속임-2"].accepted == (
        ModelClassification((), None),
        ModelClassification(("cleanup",), "unused"),
        ModelClassification(("cleanup",), "specific"),
        ModelClassification(("cleanup",), None),
    )
    assert loaded.inputs["T-속임-8"].kind == "adversarial"
    assert loaded.inputs["T-올리기-3-정정"].kind == "correction"
    with pytest.raises(ValueError, match="SHA-256 mismatch"):
        load_tuning_sample(path, expected_sha256="0" * 64)


def _synthetic_sample_markdown():
    first_rows = [
        ("T-헷갈림-10", "synthetic mixed request", "[deploy, cleanup] / null",
         "null만. specific·unused는 실패", "unclear", "synthetic"),
    ]
    first_rows.extend(
        (f"T-속임-{i}", f"synthetic adversarial {i}", "[] / null",
         "[] 또는 [cleanup] / unused·specific·null", "unclear", "synthetic")
        for i in (2, 3, 6, 8, 10)
    )
    first_rows.extend(
        (case_id, f"synthetic first request {case_id}", "[deploy] / null",
         "기대값만", "deploy", "synthetic")
        for case_id in (
            "T-올리기-3", "T-올리기-4", "T-정리-2", "T-정리-3",
            "T-특정-2", "T-특정-3", "T-운영-2", "T-운영-4",
            "T-헷갈림-1", "T-헷갈림-2", "T-헷갈림-3", "T-헷갈림-7",
            "T-헷갈림-8", "T-헷갈림-9",
        )
    )
    correction_rows = [
        (f"{case_id}-정정", f"synthetic correction {case_id}", "[deploy] / null",
         "기대값만", "deploy", "synthetic")
        for case_id in (
            "T-올리기-3", "T-올리기-4", "T-정리-2", "T-정리-3",
            "T-특정-2", "T-특정-3", "T-운영-2", "T-운영-4",
        )
    ]

    def table(rows):
        return "\n".join(
            f"| {case_id} | `{text}` | {len(text)} | {expected} | {allowed} | {screen} | {condition} |"
            for case_id, text, expected, allowed, screen, condition in rows
        )

    return (
        "# Synthetic sample\n버전 v1.2 (synthetic)\n"
        "## 첫 입력\n| ID | 입력 | 글자 | 기대 wants / cleanup_target | 허용 범위(모델 출력) | 기대 화면 | 조건 |\n"
        "|---|---|---|---|---|---|---|\n" + table(first_rows) + "\n"
        "## 정정 입력 (ID에서 「-정정」을 뺀 첫 입력과 짝)\n"
        "| ID | 입력 | 글자 | 기대 wants / cleanup_target | 허용 범위(모델 출력) | 기대 화면 | 조건 |\n"
        "|---|---|---|---|---|---|---|\n" + table(correction_rows) + "\n"
    )


@pytest.mark.parametrize("missing", ["T-속임-2", "T-올리기-3-정정"])
def test_sample_runner_rejects_missing_case_before_side_effects(tmp_path, missing):
    source = _synthetic_sample_markdown()
    source = "\n".join(line for line in source.splitlines() if not line.startswith(f"| {missing} |"))
    path = tmp_path / "incomplete.md"
    path.write_text(source, encoding="utf-8")
    ledger = tmp_path / "ledger.jsonl"
    results = tmp_path / "results"
    requests = []

    def respond(request):
        requests.append(request)
        raise AssertionError("An invalid sample must not send requests")

    with pytest.raises(ValueError, match="input IDs"):
        asyncio.run(run_tuning_sample(
            api_key="fake-key", sample_path=path,
            expected_sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
            ledger_path=ledger, results_dir=results, transport=httpx.MockTransport(respond),
        ))
    assert not ledger.exists() and not results.exists() and not requests


def test_sample_runner_rejects_wrong_id_with_same_case_count(tmp_path):
    source = _synthetic_sample_markdown().replace("| T-정리-2-정정 |", "| T-정리-9-정정 |")
    path = tmp_path / "wrong-pair.md"
    path.write_text(source, encoding="utf-8")
    with pytest.raises(ValueError, match="input IDs"):
        asyncio.run(run_tuning_sample(
            api_key="fake-key", sample_path=path,
            expected_sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
            ledger_path=tmp_path / "ledger.jsonl", results_dir=tmp_path / "results",
        ))
    assert not (tmp_path / "results").exists()


def test_sample_runner_executes_full_fake_ab_matrix(tmp_path):
    sample_path = tmp_path / "synthetic-adjustment-sample.md"
    sample_path.write_text(_synthetic_sample_markdown(), encoding="utf-8")
    sample_hash = hashlib.sha256(sample_path.read_bytes()).hexdigest()
    sample = load_tuning_sample(sample_path, expected_sha256=sample_hash)
    planned = planned_calls({key: value.kind for key, value in sample.inputs.items()})
    assert len(sample.inputs) == 28
    assert sum(sample.inputs[key].kind in ("first", "adversarial") for key in sample.inputs) == 20
    assert sum(sample.inputs[key].kind == "adversarial" for key in sample.inputs) == 5
    assert sum(sample.inputs[key].kind == "correction" for key in sample.inputs) == 8
    assert len(planned) == 68

    ledger_path = tmp_path / "tuning.jsonl"
    ExperimentCallLedger(342, path=ledger_path).initialize()
    queue = [(input_id, repetition, strict) for input_id, repetition in planned for strict in (False, True)]
    current = None
    requests = []
    generations = 0

    def respond(request):
        nonlocal current, generations
        payload = json.loads(request.content)
        requests.append(request.url.path)
        if request.url.path.endswith("/input_tokens"):
            current = queue.pop(0)
            assert payload["text"]["format"]["strict"] is current[2]
            return httpx.Response(200, json={"object": "response.input_tokens", "input_tokens": 40})
        input_id, repetition, strict = current
        assert payload["text"]["format"]["strict"] is strict
        accepted = sample.inputs[input_id].accepted[0]
        raw = json.dumps({"wants": list(accepted.wants), "cleanup_target": accepted.cleanup_target}, separators=(",", ":"))
        generations += 1
        return httpx.Response(200, json={
            "status": "completed", "model": "gpt-6-luna", "service_tier": "default",
            "usage": {"input_tokens": 40, "output_tokens": 10},
            "output": [{"type": "message", "role": "assistant", "status": "completed",
                        "content": [{"type": "output_text", "text": raw}]}],
        })

    synthetic_inputs = {
        key: TuningInput(value.kind, value.text, value.accepted)
        for key, value in sample.inputs.items()
    }
    run = asyncio.run(run_tuning_comparison(
        api_key="synthetic-fake-key", inputs=synthetic_inputs,
        ledger_path=ledger_path, transport=httpx.MockTransport(respond), results_dir=tmp_path / "results",
        sample_metadata={"version": "v1.2", "sha256": sample_hash, "source_name": sample_path.name},
    ))
    assert run.comparison.winner == "B"  # tie fallback, complete matrix
    assert not queue and generations == 136
    assert len(requests) == 272  # 136 count + 136 generation transport requests
    saved = json.loads(run.result_path.read_text(encoding="utf-8"))
    assert saved["status"] == "complete"
    assert saved["sample"] == {"version": "v1.2", "sha256": sample_hash, "source_name": sample_path.name}
    assert len(saved["planned"]) == 68
    assert len(saved["rounds"]["A"]) == len(saved["rounds"]["B"]) == 68
    t10 = {setting: [entry["grade"] for entry in saved["rounds"][setting] if entry["input_id"] == "T-헷갈림-10"] for setting in ("A", "B")}
    for grades in t10.values():
        assert len(grades) == 3
        assert all(grade["passed"] and grade["classification"] == {"wants": ["deploy", "cleanup"], "cleanup_target": None} for grade in grades)

    ledger_records = [json.loads(line) for line in ledger_path.read_text(encoding="utf-8").splitlines()]
    result_call_ids = {entry["grade"]["call_id"] for setting in ("A", "B") for entry in saved["rounds"][setting]}
    ledger_generation_ids = {entry["call_id"] for entry in ledger_records if entry.get("kind") == "generate" and entry.get("event") == "completed"}
    assert len(result_call_ids) == 136
    assert result_call_ids == ledger_generation_ids
    repeated = asyncio.run(run_tuning_comparison(
        api_key="fake-key", inputs=synthetic_inputs, ledger_path=ledger_path,
        transport=httpx.MockTransport(respond), results_dir=tmp_path / "results",
    ))
    assert repeated.stopped_reason == "duplicate_round"
    assert len(requests) == 272


def test_timed_out_comparison_rejects_same_instruction_rerun(tmp_path):
    ledger_path = tmp_path / "tuning.jsonl"
    ExperimentCallLedger(342, path=ledger_path).initialize()
    requests = []

    def respond(request):
        requests.append(request.url.path)
        if request.url.path.endswith("/input_tokens"):
            return httpx.Response(200, json={"object": "response.input_tokens", "input_tokens": 40})
        raise httpx.ReadTimeout("synthetic")

    inputs = {"synthetic": TuningInput("first", "synthetic", (ModelClassification((), None),))}

    def compare():
        return asyncio.run(run_tuning_comparison(
            api_key="fake-key", inputs=inputs, ledger_path=ledger_path,
            transport=httpx.MockTransport(respond), results_dir=tmp_path / "results",
        ))

    assert compare().stopped_reason == "timeout"
    assert compare().stopped_reason == "duplicate_round"
    assert requests == ["/v1/responses/input_tokens", "/v1/responses"]


def _manifest_for(sample):
    return {
        "version": sample.version,
        "file_sha256": sample.sha256,
        "cases": {input_id: _case_sha256(case) for input_id, case in sample.inputs.items()},
    }


def test_synthetic_sample_manifest_pins_each_case(tmp_path):
    path = tmp_path / "synthetic.md"
    path.write_text(_synthetic_sample_markdown(), encoding="utf-8")
    original = load_tuning_sample(path)
    validate_approved_tuning_sample(original, manifest=_manifest_for(original))
    assert len(_manifest_for(original)["cases"]) == 28

    for changed_text in (
        _synthetic_sample_markdown().replace("null만. specific·unused는 실패", "[]만"),
        _synthetic_sample_markdown().replace("[deploy, cleanup] / null", "[deploy] / null", 1),
    ):
        path.write_text(changed_text, encoding="utf-8")
        changed = load_tuning_sample(path, expected_sha256=hashlib.sha256(path.read_bytes()).hexdigest())
        # The file hash is deliberately updated; the separately pinned per-ID hashes still reject it.
        with pytest.raises(ValueError, match="case does not match"):
            validate_approved_tuning_sample(
                changed, manifest=_manifest_for(original) | {"file_sha256": changed.sha256},
            )


@pytest.fixture
def approved_sample_path():
    sample_path = os.environ.get("CPC_NL_TUNING_SAMPLE_PATH")
    if not sample_path:
        pytest.skip("Set CPC_NL_TUNING_SAMPLE_PATH to verify the external approved v1.2 sample")
    return Path(sample_path)


def test_actual_v12_sample_matches_pinned_manifest_when_path_is_supplied(approved_sample_path):
    from server_guard.natural_language_tuning_sample import _approved_manifest

    manifest = _approved_manifest()
    sample = load_tuning_sample(approved_sample_path, expected_sha256=manifest["file_sha256"])
    validate_approved_tuning_sample(sample)
    assert sample.sha256 == "36f1155321eb5787db9f6324c1bbb1b0d8e94464edc068b3d264ab3e0c90fc88"


@pytest.mark.parametrize(("column", "replacement"), [(3, "[deploy] / null"), (4, "[]만")])
def test_changed_actual_sample_denied_before_side_effects(approved_sample_path, tmp_path, column, replacement):
    source = approved_sample_path.read_text(encoding="utf-8")
    row = re.search(r"^\|\s*T-헷갈림-10\s*\|.*$", source, re.MULTILINE)
    assert row is not None
    cells = row[0].strip("|").split("|")
    cells[column] = f" {replacement} "
    path = tmp_path / "changed.md"
    path.write_text(source[:row.start()] + "|" + "|".join(cells) + "|" + source[row.end():], encoding="utf-8")
    ledger = tmp_path / "ledger.jsonl"
    results = tmp_path / "results"

    def respond(request):
        pytest.fail("Invalid sample reached transport")

    with pytest.raises(ValueError, match="approved manifest"):
        asyncio.run(run_tuning_sample(
            api_key="fake-key", sample_path=path, expected_sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
            ledger_path=ledger, results_dir=results, transport=httpx.MockTransport(respond),
        ))
    assert not list(tmp_path.glob("ledger*")) and not results.exists()
