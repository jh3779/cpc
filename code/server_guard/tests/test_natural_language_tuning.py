import asyncio
import json

import httpx
import pytest

from server_guard import natural_language_tuning as tuning
from server_guard.natural_language import ModelClassification
from server_guard.natural_language_experiment_ledger import ExperimentCallDenied, ExperimentCallLedger
from server_guard.natural_language_tuning import TuningInput, run_tuning_case, run_tuning_comparison


@pytest.mark.parametrize("strict", [False, True])
@pytest.mark.parametrize("input_tokens", [1024, 1025])
def test_tuning_applies_frozen_limits_and_reasoning(tmp_path, strict, input_tokens):
    path = tmp_path / "tuning.jsonl"
    ExperimentCallLedger(342, path=path).initialize()
    requests = []

    def respond(request):
        payload = json.loads(request.content)
        requests.append(payload)
        assert payload["model"] == "gpt-6-luna"
        assert payload["reasoning"] == {"effort": "none"}
        assert payload["text"]["format"]["strict"] is strict
        if request.url.path.endswith("/input_tokens"):
            return httpx.Response(200, json={"object": "response.input_tokens", "input_tokens": input_tokens})
        assert input_tokens <= 1024
        return httpx.Response(200, json={
            "status": "completed",
            "model": "gpt-6-luna",
            "usage": {"input_tokens": input_tokens, "output_tokens": 16},
            "output": [{
                "type": "message", "role": "assistant", "status": "completed",
                "content": [{"type": "output_text", "text": '{"wants":["deploy"],"cleanup_target":null}'}],
            }],
        })

    result = asyncio.run(run_tuning_case(
        api_key="fake-key", user_input="합성 입력", strict=strict,
        accepted=[ModelClassification(("deploy",))], input_id="synthetic", repetition=1,
        ledger_path=path, transport=httpx.MockTransport(respond),
    ))
    if input_tokens > 1024:
        assert result.status == "input_limit"
        assert len(requests) == 1
    else:
        assert result.passed
        count, generation = requests
        assert generation == count | {"max_output_tokens": 256, "service_tier": "default", "store": False}


@pytest.mark.parametrize("fail_b", [False, True])
def test_tuning_runner_passes_paired_grades_to_comparison(tmp_path, fail_b):
    path = tmp_path / "tuning.jsonl"
    ExperimentCallLedger(342, path=path).initialize()
    expected = [ModelClassification(("deploy",))]
    inputs = {
        "first": TuningInput("first", "합성 배포", expected),
        "correction": TuningInput("correction", "합성 정정", expected),
    }
    requests = []

    def respond(request):
        payload = json.loads(request.content)
        requests.append(payload)
        if request.url.path.endswith("/input_tokens"):
            return httpx.Response(200, json={"object": "response.input_tokens", "input_tokens": 1024})
        if fail_b and payload["text"]["format"]["strict"]:
            raise httpx.ReadTimeout("synthetic")
        return httpx.Response(200, json={
            "status": "completed", "model": "gpt-6-luna", "service_tier": "default",
            "usage": {"input_tokens": 1024, "output_tokens": 256},
            "output": [{
                "type": "message", "role": "assistant", "status": "completed",
                "content": [{"type": "output_text", "text": '{"wants":["deploy"],"cleanup_target":null}'}],
            }],
        })

    run = asyncio.run(run_tuning_comparison(
        api_key="fake-key", inputs=inputs, ledger_path=path, transport=httpx.MockTransport(respond),
        results_dir=tmp_path / "results",
    ))
    assert run.result_path.parent == tmp_path / "results"
    saved = json.loads(run.result_path.read_text(encoding="utf-8"))
    assert saved["status"] == ("incomplete" if fail_b else "complete")
    assert saved["comparison"]["winner"] == run.comparison.winner
    assert saved["stopped_reason"] == run.stopped_reason
    assert len(saved["planned"]) == 4
    ledger_entries = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    result_call_ids = {
        item["grade"]["call_id"]
        for rounds in saved["rounds"].values()
        for item in rounds
        if item["grade"]["call_id"] is not None
    }
    terminal_generation_ids = {
        entry["call_id"]
        for entry in ledger_entries
        if entry.get("kind") == "generate" and entry.get("event") in {"completed", "execution_failed"}
    }
    assert result_call_ids == terminal_generation_ids
    if not fail_b:
        archive_path = run.result_path.parent / saved["raw_responses_file"]
        archived = [json.loads(line) for line in archive_path.read_text(encoding="utf-8").splitlines()]
        archived_ids = {item["call_id"] for item in archived}
        completed_generation_ids = {
            entry["call_id"] for entry in ledger_entries
            if entry.get("kind") == "generate" and entry.get("event") == "completed"
        }
        assert archived_ids == result_call_ids == completed_generation_ids
        assert all(item["status_code"] == 200 for item in archived)
        assert all(json.loads(item["body"])["status"] == "completed" for item in archived)
    assert saved["rounds"]["A"][0]["grade"]["call_id"] == run.a.grades["first", 1].call_id
    assert "합성 배포" not in run.result_path.read_text(encoding="utf-8")
    assert run.a.instructions_sha256 == run.b.instructions_sha256
    assert all(body["reasoning"] == {"effort": "none"} for body in requests)
    assert [body["max_output_tokens"] for body in requests[1::2]] == [256] * (len(requests) // 2)
    assert all("max_output_tokens" not in body for body in requests[::2])
    if fail_b:
        assert len(requests) == 4  # A/B each make one count and one generation attempt.
        assert run.a.grades["first", 1].passed
        assert run.b.grades["first", 1].status == "timeout"
        assert ("first", 2) not in run.b.grades
        assert run.stopped_reason == "timeout"
        assert run.comparison.winner is run.comparison.score_a is run.comparison.score_b is None
    else:
        assert len(requests) == 16
        assert run.stopped_reason is None
        assert run.comparison.winner == "B"
        assert run.comparison.score_a.first_inputs_passed_all == 1
        for a_count, a_generation, b_count, b_generation in zip(
            requests[::4], requests[1::4], requests[2::4], requests[3::4], strict=True,
        ):
            assert a_count["text"]["format"]["strict"] is False
            assert b_count["text"]["format"]["strict"] is True
            assert a_generation == a_count | {"max_output_tokens": 256, "service_tier": "default", "store": False}
            assert b_generation == b_count | {"max_output_tokens": 256, "service_tier": "default", "store": False}
            a_count["text"]["format"]["strict"] = True
            assert a_count == b_count


def test_tuning_count_failure_is_recorded_once_and_stops_before_generation(tmp_path):
    path = tmp_path / "tuning.jsonl"
    ExperimentCallLedger(342, path=path).initialize()
    requests = []

    def fail_count(request):
        requests.append(request.url.path)
        return httpx.Response(503, json={"error": {"message": "synthetic count failure"}})

    run = asyncio.run(run_tuning_comparison(
        api_key="fake-key",
        inputs={"synthetic-1": TuningInput(
            "first", "synthetic input", [ModelClassification(("deploy",))],
        )},
        ledger_path=path,
        transport=httpx.MockTransport(fail_count),
        results_dir=tmp_path / "results",
    ))

    assert requests == ["/v1/responses/input_tokens"]
    assert run.stopped_reason == "invalid_count"
    saved = json.loads(run.result_path.read_text(encoding="utf-8"))
    assert saved["status"] == "incomplete"
    events = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()][1:]
    assert [(entry["event"], entry["kind"]) for entry in events] == [
        ("reserved", "count"), ("execution_failed", "count"),
    ]
    assert events[0]["call_id"] == events[1]["call_id"]


def test_raw_response_write_failure_keeps_reservation_and_blocks_followup(tmp_path, monkeypatch):
    path = tmp_path / "tuning.jsonl"
    ExperimentCallLedger(342, path=path).initialize()
    requests = []

    def respond(request):
        requests.append(request.url.path)
        if request.url.path.endswith("/input_tokens"):
            return httpx.Response(200, json={"object": "response.input_tokens", "input_tokens": 1024})
        return httpx.Response(200, json={
            "status": "completed", "model": "gpt-6-luna", "service_tier": "default",
            "usage": {"input_tokens": 1024, "output_tokens": 16},
            "output": [{
                "type": "message", "role": "assistant", "status": "completed",
                "content": [{"type": "output_text", "text": '{"wants":["deploy"],"cleanup_target":null}'}],
            }],
        })

    def fail_archive(*_args):
        raise OSError("synthetic archive write failure")

    monkeypatch.setattr(tuning, "_archive_response", fail_archive)
    accepted = [ModelClassification(("deploy",))]
    inputs = {"first": TuningInput("first", "synthetic deploy input", accepted)}
    run = asyncio.run(run_tuning_comparison(
        api_key="fake-key", inputs=inputs, ledger_path=path, transport=httpx.MockTransport(respond),
        results_dir=tmp_path / "results",
    ))

    saved = json.loads(run.result_path.read_text(encoding="utf-8"))
    assert saved["status"] == "incomplete"
    assert saved["stopped_reason"] == "raw_response_write_failed"
    grade = saved["rounds"]["A"][0]["grade"]
    assert grade["status"] == "raw_response_write_failed"
    assert grade["call_id"]

    rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()][1:]
    generation_reserved = next(row for row in rows if row.get("kind") == "generate" and row["event"] == "reserved")
    generation_failed = next(row for row in rows if row.get("kind") == "generate" and row["event"] == "execution_failed")
    assert generation_reserved["call_id"] == generation_failed["call_id"] == grade["call_id"]
    assert generation_failed["details"]["response_status"] == "raw_response_write_failed"

    archive_path = run.result_path.parent / saved["raw_responses_file"]
    assert archive_path.exists() and archive_path.read_bytes() == b""
    before_followup = len(requests)
    with pytest.raises(ExperimentCallDenied, match="^pending_call$"):
        asyncio.run(tuning.run_tuning_case(
            api_key="fake-key", user_input="synthetic follow-up", strict=False, accepted=accepted,
            input_id="followup", repetition=1, ledger_path=path, transport=httpx.MockTransport(respond),
        ))
    assert len(requests) == before_followup
