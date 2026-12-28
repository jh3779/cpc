"""#417 PoC 사례와 정답표의 모양 검사. 분석기의 출력과는 비교하지 않는다."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from server_guard.poc_collect import CASES, _values_ok
from server_guard.poc_fields import FIELD_NAMES, STATUSES
from server_guard.poc_runner import valid_value
from server_guard.poc_scoring import score_record

DATA = Path(__file__).resolve().parent / "data" / "poc"


def _answer(case_id):
    return json.loads((DATA / "answers" / f"{case_id}.json").read_text(encoding="utf-8"))


def test_every_case_has_one_answer():
    assert sorted(p.name for p in (DATA / "cases").iterdir() if p.is_dir()) == list(CASES)
    assert sorted(p.stem for p in (DATA / "answers").glob("*.json")) == list(CASES)


@pytest.mark.parametrize("case_id", CASES)
def test_answer_shape_and_evidence_lines(case_id):
    answer, root = _answer(case_id), DATA / "cases" / case_id
    assert answer["case_id"] == case_id and tuple(answer["fields"]) == FIELD_NAMES
    for name, item in answer["fields"].items():
        assert set(item) == {"status", "value", "candidates", "evidence", "reason"} and item["status"] in STATUSES
        if item["status"] == "confirmed" and name != "db_candidates":
            assert valid_value(name, item["value"]), name
        else:
            assert item["value"] is None, name
        assert _values_ok(name, item), name
        assert item["status"] not in ("confirmed", "candidate") or item["evidence"] or item["candidates"], name
        for proof in item["evidence"] + [e for c in item["candidates"] for e in c["evidence"]]:
            path = root / proof["path"]
            assert path.resolve().is_relative_to(root.resolve()) and path.is_file(), (name, proof)
            cited = path.read_text(encoding="utf-8").splitlines()[proof["line_start"] - 1:proof["line_end"]]
            assert len(cited) == proof["line_end"] - proof["line_start"] + 1 and cited[0].strip(), (name, proof)


@pytest.mark.parametrize("case_id", CASES)
def test_an_answer_scores_as_right_against_itself(case_id):
    fields = _answer(case_id)["fields"]
    assert set(score_record(fields, fields)["totals"]) <= {"correct", "correct_abstain"}


def test_a_port_candidate_written_as_text_is_refused():
    port = _answer("06")["fields"]["port"]
    assert _values_ok("port", port)
    port["candidates"][0]["value"] = str(port["candidates"][0]["value"])
    assert not _values_ok("port", port)
