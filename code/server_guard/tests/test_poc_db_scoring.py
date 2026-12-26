"""`db_candidates` 채점(#486): 이름을 찾았는지(건수)와 확정했는지(판정)를 따로 본다."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from server_guard.poc_db_scoring import score_databases
from server_guard.poc_fields import field
from server_guard.poc_scoring import score_record

ANSWERS = Path(__file__).resolve().parent / "data" / "poc" / "answers"
UNKNOWN, NONE = field("unknown", reason="no_signal"), field("not_applicable")


def _db(status, *names):
    return field(status, candidates=[{"value": name, "evidence": []} for name in names])


def _score(answer, got):
    result = score_databases("db_candidates", answer, got)
    return result["outcome"], (result["tp"], result["fp"], result["fn"])


TWO = ("postgres", "redis")


@pytest.mark.parametrize("answer, got, outcome, counts", [
    # 정답이 확정
    (_db("confirmed", *TWO), _db("confirmed", "redis", "postgres"), "correct", (2, 0, 0)),
    (_db("confirmed", *TWO), _db("confirmed", "redis"), "missed", (1, 0, 1)),
    (_db("confirmed", *TWO), _db("confirmed", *TWO, "mysql"), "wrong_confirmed", (2, 1, 0)),
    (_db("confirmed", *TWO), _db("candidate", *TWO), "missed", (2, 0, 0)),              # 이름은 다 찾았다
    (_db("confirmed", *TWO), _db("candidate", *TWO, "mysql"), "missed", (2, 1, 0)),
    (_db("confirmed", *TWO), UNKNOWN, "missed", (0, 0, 2)),
    (_db("confirmed", *TWO), NONE, "wrong_confirmed", (0, 0, 2)),
    # 정답이 후보
    (_db("candidate", *TWO), _db("candidate", "redis", "postgres"), "correct_abstain", (2, 0, 0)),
    (_db("candidate", *TWO), _db("candidate", "redis"), "missed", (1, 0, 1)),
    (_db("candidate", *TWO), _db("candidate", *TWO, "mysql"), "needs_review", (2, 1, 0)),
    (_db("candidate", *TWO), _db("confirmed", *TWO), "wrong_confirmed", (2, 0, 0)),
    (_db("candidate", *TWO), UNKNOWN, "missed", (0, 0, 2)),
    (_db("candidate", *TWO), NONE, "wrong_confirmed", (0, 0, 2)),
    # 정답이 미확인
    (UNKNOWN, UNKNOWN, "correct_abstain", (0, 0, 0)),
    (UNKNOWN, _db("candidate", "redis"), "needs_review", (0, 1, 0)),
    (UNKNOWN, _db("confirmed", "redis"), "wrong_confirmed", (0, 1, 0)),
    (UNKNOWN, NONE, "wrong_confirmed", (0, 0, 0)),
    # 정답이 해당 없음
    (NONE, NONE, "correct", (0, 0, 0)),
    (NONE, UNKNOWN, "missed", (0, 0, 0)),
    (NONE, _db("candidate", "redis"), "needs_review", (0, 1, 0)),
    (NONE, _db("confirmed", "redis"), "wrong_confirmed", (0, 1, 0)),
])
def test_outcome_and_counts(answer, got, outcome, counts):
    assert _score(answer, got) == (outcome, counts)


@pytest.mark.parametrize("got, outcome, counts", [
    (_db("candidate", "redis", "mysql"), "missed", (1, 1, 1)),              # 누락이 사람 확인보다 먼저다
    (_db("confirmed", "redis", "mysql"), "wrong_confirmed", (1, 1, 1)),     # 오확정이 누락보다 먼저다
])
@pytest.mark.parametrize("status", ["confirmed", "candidate"])
def test_missing_and_extra_names_together(status, got, outcome, counts):
    assert _score(_db(status, *TWO), got) == (outcome, counts)


def test_names_must_match_exactly_except_for_surrounding_spaces():
    assert _score(_db("confirmed", "postgres"), _db("confirmed", " postgres ")) == ("correct", (1, 0, 0))
    assert _score(_db("confirmed", "postgres"), _db("confirmed", "postgresql")) == ("wrong_confirmed", (0, 1, 1))


def test_score_record_uses_it_by_default():
    result = score_record({"db_candidates": _db("confirmed", *TWO)}, {"db_candidates": _db("candidate", *TWO)})
    assert result["fields"]["db_candidates"] == {"outcome": "missed", "tp": 2, "fp": 0, "fn": 0}
    assert result["totals"] == {"missed": 1}


def test_a_given_scorer_still_replaces_the_default():
    custom = {"outcome": "custom", "tp": 0, "fp": 0, "fn": 0}
    result = score_record({"db_candidates": UNKNOWN}, {"db_candidates": UNKNOWN}, {"db_candidates": lambda *_: custom})
    assert result["totals"] == {"custom": 1}


@pytest.mark.parametrize("path", sorted(ANSWERS.glob("*.json")), ids=lambda path: path.stem)
def test_every_answer_file_scores_itself_as_right(path):
    answer = json.loads(path.read_text(encoding="utf-8"))["fields"]["db_candidates"]
    outcome, (_, fp, fn) = _score(answer, answer)
    assert outcome in ("correct", "correct_abstain") and (fp, fn) == (0, 0)
