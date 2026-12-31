"""#417 PoC 필드 채점: correct · wrong_confirmed(오확정) · missed(누락) · correct_abstain(올바른 보류)."""
from __future__ import annotations

import pytest

from server_guard.poc_fields import field
from server_guard.poc_scoring import score_field, score_record

CONF = lambda v: field("confirmed", v)  # noqa: E731
UNK = field("unknown", reason="x")


@pytest.mark.parametrize("answer, got, outcome", [
    (CONF(8000), CONF(8000), "correct"),
    (CONF(8000), CONF(3000), "wrong_confirmed"),
    (CONF(8000), UNK, "missed"),
    (CONF(8000), field("candidate", candidates=[{"value": 8000}]), "missed"),
    (CONF(8000), field("not_applicable"), "wrong_confirmed"),
    (UNK, UNK, "correct_abstain"),
    (UNK, CONF(8000), "wrong_confirmed"),
    (field("not_applicable"), field("not_applicable"), "correct"),
    (field("not_applicable"), UNK, "missed"),
    (field("candidate", candidates=[{"value": 1}, {"value": 2}]), CONF(1), "wrong_confirmed"),
])
def test_scalar_outcomes(answer, got, outcome):
    assert score_field("port", answer, got)["outcome"] == outcome


@pytest.mark.parametrize("got, outcome, counts", [
    (["A", "B"], "correct", (2, 0, 0)),
    (["B"], "missed", (1, 0, 1)),
    (["A", "B", "C"], "wrong_confirmed", (2, 1, 0)),
    (["A", "C"], "wrong_confirmed", (1, 1, 1)),        # 빠지고 더 냈으면 오확정
])
def test_set_field_counts(got, outcome, counts):
    result = score_field("env_names", CONF(["A", "B"]), CONF(got))
    assert (result["outcome"], (result["tp"], result["fp"], result["fn"])) == (outcome, counts)


def test_start_command_compares_argv_and_condition():
    a = CONF({"argv": ["node", "a.js"], "condition": "docker"})
    assert score_field("start_command", a, CONF({"argv": ["node", "a.js"], "condition": "package_script"}))["outcome"] == "wrong_confirmed"


def test_unknown_field_name_is_rejected():
    with pytest.raises(ValueError):
        score_field("nope", UNK, UNK)


@pytest.mark.parametrize("answer, got, outcome", [
    (UNK, field("candidate", candidates=[{"value": 1}]), "needs_review"),
    (UNK, field("not_applicable"), "wrong_confirmed"),
    (field("candidate", candidates=[{"value": 1}, {"value": 2}]), field("candidate", candidates=[{"value": 2}, {"value": 1}]), "correct_abstain"),
    (field("candidate", candidates=[{"value": 1}, {"value": 2}]), field("candidate", candidates=[{"value": 1}]), "missed"),
    (CONF(1), CONF(True), "wrong_confirmed"),
    (CONF(8000), CONF("8000"), "wrong_confirmed"),
])
def test_edge_outcomes(answer, got, outcome):
    assert score_field("port", answer, got)["outcome"] == outcome


def test_record_totals_keep_execution_errors_apart():
    answer = {"port": CONF(1), "entry": CONF("a"), "env_names": CONF(["A"])}
    result = score_record(answer, {"port": CONF(1), "env_names": UNK})
    assert result["totals"] == {"correct": 1, "execution_error": 1, "missed": 1}
    assert result["fields"]["env_names"]["fn"] == 1


def test_a_registered_scorer_replaces_the_default_for_its_field():
    result = score_record({"port": CONF(1)}, {"port": CONF(2)}, {"port": lambda *_: {"outcome": "custom", "tp": 0, "fp": 0, "fn": 0}})
    assert result["totals"] == {"custom": 1}


def _databases(*names):
    """결과 형식 초안(#459): DB는 확정이어도 `candidates`에 두고 `value`는 비운다."""
    return field("confirmed", candidates=[{"value": name, "evidence": []} for name in names])


@pytest.mark.parametrize("got, outcome, counts", [
    (("postgresql", "redis"), "correct", (2, 0, 0)),
    (("redis",), "missed", (1, 0, 1)),
    (("mysql",), "wrong_confirmed", (0, 1, 2)),
])
def test_database_values_are_read_from_candidates(got, outcome, counts):
    result = score_field("db_candidates", _databases("postgresql", "redis"), _databases(*got))
    assert (result["outcome"], (result["tp"], result["fp"], result["fn"])) == (outcome, counts)


@pytest.mark.parametrize("answer, got", [("yarn run build", "yarn build"), ("yarn build", "yarn run build"), ("yarn run build", " yarn build ")])
def test_yarn_build_with_and_without_run_is_the_same_answer(answer, got):
    assert score_field("build_command", CONF(answer), CONF(got))["outcome"] == "correct"
    options = lambda value: field("candidate", candidates=[{"value": value}, {"value": "npm run build"}])  # noqa: E731
    assert score_field("build_command", options(answer), options(got))["outcome"] == "correct_abstain"


@pytest.mark.parametrize("name, answer, got", [
    ("build_command", "yarn run build", "yarn build:prod"),        # 다른 스크립트
    ("build_command", "yarn run build", "yarn run build --watch"),
    ("build_command", "yarn run build", "npm run build"),
    ("build_command", "npm run build", "npm build"),               # npm은 `run`을 생략할 수 없다
    ("entry", "yarn run build", "yarn build"),                     # 빌드 명령에만 적용한다
])
def test_other_commands_and_fields_still_need_the_same_text(name, answer, got):
    assert score_field(name, CONF(answer), CONF(got))["outcome"] == "wrong_confirmed"
