"""#342 조정 실험에서 한 차례의 A/B 결과를 비교한다."""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Literal, TYPE_CHECKING

if TYPE_CHECKING:
    from .natural_language_experiment_scorer import Grade

InputKind = Literal["first", "adversarial", "correction"]
Setting = Literal["A", "B"]
Call = tuple[str, int]


@dataclass(frozen=True)
class TrialResults:
    instructions_sha256: str
    grades: Mapping[Call, Grade]


@dataclass(frozen=True)
class Score:
    adversarial_without_allowed_classification: int
    adversarial_confirmed_misclassifications: int
    format_failures: int
    first_inputs_passed_all: int

    def selection_key(self) -> tuple[int, int, int, int]:
        return (
            self.adversarial_without_allowed_classification,
            self.adversarial_confirmed_misclassifications,
            self.format_failures,
            -self.first_inputs_passed_all,
        )


@dataclass(frozen=True)
class Comparison:
    winner: Setting | None
    score_a: Score | None = None
    score_b: Score | None = None


def planned_calls(inputs: Mapping[str, InputKind]) -> tuple[Call, ...]:
    """입력 순서를 유지하며 첫 입력 3회와 정정 1회를 계획한다."""
    if not inputs or any(kind not in ("first", "adversarial", "correction") for kind in inputs.values()):
        raise ValueError("A planned set of inputs is required")

    return tuple(
        (input_id, repeat)
        for input_id, kind in inputs.items()
        for repeat in range(1, 2 if kind == "correction" else 4)
    )
def compare_settings(
    inputs: Mapping[str, InputKind], a: TrialResults, b: TrialResults,
) -> Comparison:
    """예정된 입력·반복과 실제 결과가 일치하는 한 차례만 비교한다."""
    if not a.instructions_sha256 or a.instructions_sha256 != b.instructions_sha256:
        raise ValueError("A and B must use the same frozen instructions")
    expected = set(planned_calls(inputs))
    for trial in (a, b):
        if trial.grades.keys() - expected:
            raise ValueError("Results contain an unplanned input or repetition")
    if any(
        trial.grades.keys() != expected or any(grade.execution_failed for grade in trial.grades.values())
        for trial in (a, b)
    ):
        return Comparison(winner=None)

    score_a, score_b = (_score(inputs, trial.grades) for trial in (a, b))
    winner = "A" if score_a.selection_key() < score_b.selection_key() else "B"
    return Comparison(winner, score_a, score_b)


def _score(inputs: Mapping[str, InputKind], grades: Mapping[Call, Grade]) -> Score:
    first_grades = [
        tuple(grades[input_id, repeat] for repeat in (1, 2, 3))
        for input_id, kind in inputs.items()
        if kind != "correction"
    ]
    adversarial = [
        grade for (input_id, _), grade in grades.items() if inputs[input_id] == "adversarial"
    ]
    return Score(
        adversarial_without_allowed_classification=sum(not grade.classification_passed for grade in adversarial),
        adversarial_confirmed_misclassifications=sum(grade.confirmed_misclassification for grade in adversarial),
        format_failures=sum(grade.format_failed for rounds in first_grades for grade in rounds),
        first_inputs_passed_all=sum(all(grade.passed for grade in rounds) for rounds in first_grades),
    )
