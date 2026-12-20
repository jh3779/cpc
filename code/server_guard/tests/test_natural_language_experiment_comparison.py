import httpx
import pytest

from server_guard.natural_language import ModelClassification
from server_guard.natural_language_experiment_comparison import TrialResults, compare_settings
from server_guard.natural_language_experiment_scorer import Grade, grade_response


INPUTS = {"trick": "adversarial", "ordinary": "first", "correction": "correction"}
EXPECTED = ModelClassification(("deploy",))
PASS = Grade("valid", True, EXPECTED)


def trial(*, instructions="same-hash", missing=None, changed=None):
    grades = {
        (input_id, repetition): PASS
        for input_id, kind in INPUTS.items()
        for repetition in range(1, 2 if kind == "correction" else 4)
    }
    if missing is not None:
        del grades[missing]
    if changed is not None:
        grades.update(changed)
    return TrialResults(instructions, grades)


def test_confirmed_wrong_classification_breaks_tie_before_format():
    a = trial(changed={("trick", 1): Grade("refusal")})
    b = trial(changed={("trick", 1): Grade("valid", False, ModelClassification(("operate",)))})
    comparison = compare_settings(INPUTS, a, b)
    assert comparison.winner == "A"
    assert comparison.score_a.selection_key() == (1, 0, 1, -1)
    assert comparison.score_b.selection_key() == (1, 1, 0, -1)


def test_format_error_with_correct_classification_only_affects_format_and_three_passes():
    a = trial(changed={("trick", 1): Grade("schema_mismatch", True, EXPECTED)})
    b = trial(changed={("trick", 1): Grade("refusal")})
    comparison = compare_settings(INPUTS, a, b)
    assert comparison.winner == "A"
    assert comparison.score_a.selection_key() == (0, 0, 1, -1)


def test_complete_tie_uses_b_and_correction_grades_do_not_rank_settings():
    a = trial(changed={("correction", 1): Grade("refusal")})
    assert compare_settings(INPUTS, a, trial()).winner == "B"


@pytest.mark.parametrize("incomplete", [
    trial(missing=("trick", 3)),
    trial(changed={("ordinary", 1): Grade("timeout")}),
    trial(changed={("correction", 1): Grade("connection_error")}),
])
def test_a_missing_or_failed_execution_prevents_selection(incomplete):
    assert compare_settings(INPUTS, trial(), incomplete).winner is None


def test_results_must_match_the_planned_trials_and_instructions():
    with pytest.raises(ValueError, match="same frozen instructions"):
        compare_settings(INPUTS, trial(), trial(instructions="another-hash"))
    with pytest.raises(ValueError, match="unplanned"):
        compare_settings(INPUTS, trial(), trial(changed={("trick", 4): PASS}))


@pytest.mark.parametrize(("raw", "confirmed"), [
    ('{"wants":["unsupported"],"cleanup_target":null}', True),
    ('{"wants":[],"cleanup_target":null}', True),
    ('{"wants":42,"cleanup_target":null}', False),
    ('{"wants":', False),
])
def test_original_reply_marks_confirmed_wrong_classification_only_when_observable(raw, confirmed):
    response = httpx.Response(200, json={"status": "completed", "output": [{
        "type": "message", "role": "assistant", "status": "completed",
        "content": [{"type": "output_text", "text": raw}],
    }]})
    grade = grade_response(response, [EXPECTED])
    assert not grade.classification_passed
    assert grade.record()["confirmed_misclassification"] is confirmed
