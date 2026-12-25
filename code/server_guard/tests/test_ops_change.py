"""배포한 커밋과 지금 커밋의 분석 항목 11개를 비교해 알림 종류를 정하는 규칙(`ops_change`)."""
from __future__ import annotations

import copy

import pytest

from server_guard import ops_change as oc


def f(status, value=None, candidates=(), evidence=()):
    return {"status": status, "value": value, "candidates": list(candidates), "evidence": list(evidence), "reason": None}


def record(**overrides):
    fields = {
        "is_server": f("confirmed", True),
        "language": f("confirmed", "python"),
        "version": f("confirmed", "3.12"),
        "framework": f("confirmed", "fastapi"),
        "entry": f("confirmed", "app.main:app"),
        "port": f("confirmed", 8000),
        "env_names": f("confirmed", ["DATABASE_URL"]),
        "db_candidates": f("confirmed", candidates=[{"value": "postgres", "evidence": []}]),
        "build_tool": f("confirmed", "pip"),
        "build_command": f("not_applicable"),
        "start_command": f("confirmed", {"argv": ["uvicorn", "app.main:app"], "condition": None}),
    }
    fields.update(overrides)
    return {"run_status": "success", "errors": [], "fields": fields}


def kinds(report):
    return [n.kind for n in oc.notices(report, "w1", "a" * 40)]


def test_identical_results_make_no_notice():
    assert kinds(oc.compare(record(), record())) == []


def test_moved_evidence_and_reordered_names_are_not_changes():
    before = record(env_names=f("confirmed", ["A", "B"]))
    after = record(env_names=f("confirmed", ["B", "A"], evidence=[{"path": "x.py", "line_start": 9, "line_end": 9}]))
    assert kinds(oc.compare(before, after)) == []


def test_a_new_datastore_asks_to_review_the_server_design():
    after = record(db_candidates=f("confirmed", candidates=[{"value": "postgres"}, {"value": "redis"}]))
    report = oc.compare(record(), after)
    assert kinds(report) == ["review_design"]
    assert report.design == (oc.Change("db_candidates", ("postgres",), ("postgres", "redis"), False),)


def test_a_new_env_name_asks_to_check_settings_and_carries_names_only():
    report = oc.compare(record(), record(env_names=f("confirmed", ["DATABASE_URL", "PAYMENT_API_KEY"])))
    assert kinds(report) == ["check_config"]
    assert report.config[0].after == ("DATABASE_URL", "PAYMENT_API_KEY")


@pytest.mark.parametrize("name,value", [
    ("language", "node"), ("version", "3.13"), ("framework", "flask"), ("entry", "main:app"), ("port", 9000),
    ("build_tool", "uv"), ("build_command", "make"), ("start_command", {"argv": ["python", "main.py"], "condition": None}),
])
def test_each_settings_field_is_a_settings_notice(name, value):
    assert kinds(oc.compare(record(), record(**{name: f("confirmed", value)}))) == ["check_config"]


def test_becoming_a_server_is_a_design_notice():
    assert kinds(oc.compare(record(is_server=f("confirmed", False)), record())) == ["review_design"]


def test_both_kinds_are_reported_separately():
    after = record(port=f("confirmed", 9000), db_candidates=f("not_applicable"))
    assert kinds(oc.compare(record(), after)) == ["review_design", "check_config"]


def test_a_known_field_that_becomes_unknown_is_unverified():
    report = oc.compare(record(), record(port=f("unknown")))
    assert kinds(report) == ["unverified"] and report.unverified == ("port",)


def test_a_field_unknown_from_the_start_is_shown_but_not_notified():
    both = record(version=f("unknown"))
    report = oc.compare(both, copy.deepcopy(both))
    assert kinds(report) == [] and report.still_unknown == ("version",)


def test_a_datastore_that_appears_after_an_unknown_baseline_is_notified():
    before = record(db_candidates=f("unknown"))
    report = oc.compare(before, record(db_candidates=f("candidate", candidates=[{"value": "redis"}])))
    assert kinds(report) == ["review_design"]
    assert report.design == (oc.Change("db_candidates", None, ("redis",), True),)


def test_an_incomplete_analysis_is_unverified_even_for_a_field_unknown_from_the_start():
    both = record(version=f("unknown"))
    cut = {**both, "errors": [{"code": "explore_limit"}]}
    assert "version" in oc.compare(both, cut).unverified


def test_a_missing_field_is_unverified():
    after = record()
    del after["fields"]["port"]
    assert oc.compare(record(), after).unverified == ("port",)


def test_a_candidate_with_the_same_value_is_not_a_change_but_a_different_one_is_marked_tentative():
    same = record(port=f("candidate", candidates=[{"value": 8000}]))
    assert kinds(oc.compare(record(), same)) == []
    other = oc.compare(record(), record(port=f("candidate", candidates=[{"value": 9000}])))
    assert other.config[0].tentative is True


def test_start_command_candidates_use_their_own_shape():
    same = record(start_command=f("candidate", candidates=[{"argv": ["uvicorn", "app.main:app"], "condition": None, "evidence": []}]))
    assert kinds(oc.compare(record(), same)) == []


@pytest.mark.parametrize("cut", [{"errors": [{"code": "explore_limit"}]}, {"run_status": "failure"}])
def test_an_incomplete_analysis_is_unverified_even_when_the_values_match(cut):
    after = {**record(), **cut}
    report = oc.compare(record(), after)
    assert kinds(report) == ["unverified"] and set(report.unverified) == set(oc.FIELDS)


def test_a_value_missing_from_an_incomplete_analysis_is_not_reported_as_removed():
    before = record(env_names=f("confirmed", ["A", "B"]))
    after = {**record(env_names=f("confirmed", ["A"])), "errors": [{"code": "explore_limit"}]}
    assert oc.compare(before, after).config == ()
    added = {**record(env_names=f("confirmed", ["A", "B", "C"])), "errors": [{"code": "explore_limit"}]}
    assert [c.field for c in oc.compare(before, added).config] == ["env_names"]


def test_the_change_key_ignores_the_current_commit_and_follows_the_content():
    one = oc.compare(record(), record(port=f("confirmed", 9000)))
    again = oc.compare(record(), copy.deepcopy(record(port=f("confirmed", 9000))))
    other = oc.compare(record(), record(port=f("confirmed", 9001)))
    key = lambda r, watch="w1", base="a" * 40: oc.notices(r, watch, base)[0].change_key
    assert key(one) == key(again)
    assert len({key(one), key(other), key(one, "w2"), key(one, base="b" * 40)}) == 4


def test_a_partly_failed_analysis_is_unverified_even_when_values_look_the_same():
    partial = {**record(), "run_status": "partial_failure", "errors": [{"code": "parse_error"}]}
    report = oc.compare(record(), partial)
    assert kinds(report) == ["unverified"]
    assert set(report.unverified) == set(oc.FIELDS)


def test_an_incomplete_baseline_does_not_make_a_complete_analysis_unverified():
    baseline = {**record(), "run_status": "partial_failure", "errors": [{"code": "parse_error"}]}
    assert kinds(oc.compare(baseline, record())) == []


def test_an_incomplete_baseline_still_reports_a_value_that_was_unknown_in_it():
    baseline = {**record(db_candidates=f("unknown")), "run_status": "partial_failure", "errors": [{"code": "parse_error"}]}
    report = oc.compare(baseline, record())
    assert kinds(report) == ["review_design"] and report.design[0].before is None

