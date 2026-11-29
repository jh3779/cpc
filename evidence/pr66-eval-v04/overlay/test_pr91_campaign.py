from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import json
from pathlib import Path
from threading import Barrier

import pytest

import guarded_capture as guard
from official_score import ANSWERS, answer_index, load_scorer, score_profiles, verify_pr91_artifacts
from record_contract import validate_record
from test_guarded_capture import Connection, PROMPT, Response, plan, reply


OFFICIAL = Path(__file__).resolve().parents[1] / "official"
PRODUCT = OFFICIAL / "code" / "server_guard"
DATA = PRODUCT / "tests" / "data"
SCORER = PRODUCT / "scripts" / "report_analyzer_eval.py"


def test_original_fields_are_reused():
    scorer = load_scorer(SCORER)
    expected = {path.stem: guard.read(path) for path in (DATA / "expected").glob("*.json")}
    observed = deepcopy(expected)
    observed["empty-folder"]["kind"] = "function"
    observed["empty-folder"]["needs"]["storage"] = "changed-outside-scored-fields"
    result = score_profiles(observed, expected, scorer)
    assert (result["correct"], result["total"]) == (119, 120)
    assert result["unknown_guesses"] == [{"sample_id": "empty-folder", "field": "kind",
                                         "expected": "unknown", "observed": "function"}]
    assert answer_index(DATA / "expected")["concatenated_sha256"] == ANSWERS


def test_fixed_answer_index_rejects_drift(tmp_path):
    index = guard.read(OFFICIAL / "expected-index.json")
    index["files"]["empty-folder.json"] = "0" * 64
    changed = tmp_path / "expected-index.json"
    guard.save(changed, index)
    with pytest.raises(ValueError, match="pr91_answer_index_mismatch"):
        verify_pr91_artifacts(guard.read(OFFICIAL / "a5_provenance.json"), changed,
                              SCORER, DATA / "MANIFEST.md")


@pytest.mark.parametrize("valid_content", [True, False])
def test_provider_usage_is_audited_on_success_and_parse_failure(tmp_path, valid_content):
    ledger = guard.Ledger(tmp_path / "ledger", plan(), "synthetic_stub")
    slot = ("A4", "a4-clean", 1)
    calls = []
    usage = {"prompt_tokens": 4, "completion_tokens": 2, "total_tokens": 6,
             "prompt_tokens_details": {"cached_tokens": 1, "unrecognized": "private-marker"},
             "unrecognized": "private-marker"}
    body = {"model": "fixture-model", "usage": usage,
            "choices": [{"message": {"content": '{"suggestions":[]}' if valid_content else 17}}]}
    transport = guard.NoRetryHTTP(
        "mock-only-key",
        lambda *_, **__: Connection(Response(200, json.dumps(body).encode()), calls),
        on_attempt=lambda: ledger.mark_http_start(*slot),
        on_response=lambda status, totals: ledger.record_provider_response(*slot, status, totals),
    )
    if valid_content:
        rec = guard.capture(ledger, *slot, PROMPT, transport)
        validate_record(rec, sample_id=slot[1], round_no=1, input_sha256="a"*64,
                        code_sha256=guard.CODE, model=guard.MODEL,
                        model_version="fixture-model", origin="synthetic_stub")
    else:
        with pytest.raises(RuntimeError, match="recorded_failure_stop"):
            guard.capture(ledger, *slot, PROMPT, transport)
    assert len(calls) == 1
    row, = ledger.rows()
    assert row["status"] == ("received" if valid_content else "call_failed")
    assert row["record"]["model_version"] == "fixture-model"
    assert row["provider_http_status"] == 200
    assert row["usage"] == {"prompt_tokens": 4, "completion_tokens": 2, "total_tokens": 6,
                            "prompt_tokens_details": {"cached_tokens": 1}}
    assert ledger.stats()["usage_observations"] == 1
    assert "private-marker" not in json.dumps(row)
    assert "mock-only-key" not in json.dumps(row)


def test_concurrent_independent_ledger_connections_cannot_both_reserve(tmp_path):
    path = tmp_path / "campaign.sqlite"
    configuration = plan()
    guard.Ledger(path, configuration, "synthetic_stub")
    ready = Barrier(2)

    def reserve():
        ledger = guard.Ledger(path, configuration, "synthetic_stub")
        ready.wait(timeout=10)
        try:
            ledger.reserve("A4", "a4-clean", 1, will_call=True)
        except ValueError as error:
            assert str(error) == "unresolved_or_failed_slot_stop"
            return False
        return True

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: reserve(), range(2)))
    assert sorted(results) == [False, True]
    reopened = guard.Ledger(path, configuration, "synthetic_stub")
    assert reopened.stats()["http_attempts_reserved"] == reopened.stats()["pending"] == 1
    with pytest.raises(ValueError, match="unresolved_or_failed_slot_stop"):
        guard.capture(reopened, "A4", "a4-clean", 2, PROMPT, reply)
