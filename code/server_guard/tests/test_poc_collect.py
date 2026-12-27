"""#417 PoC 결과 취합(C-10) 시험."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from server_guard.poc_collect import collect, main, write_report
from server_guard.poc_fields import FIELD_NAMES, field

ANSWERS = Path(__file__).parent / "data" / "poc" / "answers"


def _answer(case="01"):
    return json.loads((ANSWERS / f"{case}.json").read_text(encoding="utf-8"))["fields"]


def _record(case, arm, fields=None, **extra):
    record = {"schema_version": "draft-1", "case_id": case, "arm": arm, "commit": "abc1234", "service_root": ".",
              "rule_version": "abc1234", "model_config": None if arm == 0 else "model-a", "run_status": "success",
              "stop_reason": None, "errors": [], "fields": fields or _answer(case),
              "measurements": {"elapsed_ms": 5, "cpu_ms": None, "max_memory_mb": None},
              "usage": {"calls": 0, "input_tokens": 0, "output_tokens": 0, "cost_usd": None, "unmeasured_calls": 0}}
    return {**record, **extra}


def _save(directory, record, name=None):
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / (name or f"{record['case_id']}_arm{record['arm']}.json")
    path.write_text(json.dumps(record, ensure_ascii=False), encoding="utf-8")
    return path


def _codes(result):
    return [problem["code"] for problem in result["problems"]]


def test_an_answer_shaped_record_is_scored_as_correct_or_abstain(tmp_path):
    _save(tmp_path, _record("01", 0))
    result = collect([tmp_path], ANSWERS, ["01"])
    row = result["rows"][0]
    assert result["problems"] == []
    assert row["totals"]["correct"] + row["totals"]["correct_abstain"] == len(FIELD_NAMES) - 1     # version은 따로
    assert row["version"] == "correct_abstain"
    assert result["missing"] == [{"case": "01", "arm": arm} for arm in (1, 2, 3)]


def test_change_table_lists_only_fields_that_differ(tmp_path):
    lost = {**_answer(), "port": field("unknown", reason="no_signal")}
    _save(tmp_path, _record("01", 0, lost))
    _save(tmp_path, _record("01", 1))
    first, second, third = collect([tmp_path], ANSWERS, ["01"])["changes"]
    assert (first["cases"], first["same"], len(first["changed"])) == (["01"], len(FIELD_NAMES) - 1, 1)
    change = first["changed"][0]
    assert (change["field"], change["before"], change["after"]) == ("port", "missed", "correct")
    assert (change["before_value"], change["after_value"]) == ("unknown", "confirmed: 8000")
    assert second["cases"] == third["cases"] == []


def test_a_changed_value_with_the_same_outcome_is_still_listed(tmp_path):
    _save(tmp_path, _record("01", 0, {**_answer(), "port": field("confirmed", 1)}))
    _save(tmp_path, _record("01", 1, {**_answer(), "port": field("confirmed", 2)}))
    change = collect([tmp_path], ANSWERS, ["01"])["changes"][0]["changed"][0]
    assert change["before"] == change["after"] == "wrong_confirmed"


def test_duplicates_are_reported_and_not_chosen(tmp_path):
    _save(tmp_path / "first", _record("01", 0))
    _save(tmp_path / "again", _record("01", 0))
    result = collect([tmp_path / "first", tmp_path / "again"], ANSWERS, ["01"])
    assert _codes(result) == ["duplicate_record"] and result["rows"] == []
    assert {"case": "01", "arm": 0} not in result["missing"]                  # 빠진 것이 아니라 고르지 못한 것


@pytest.mark.parametrize("broken", [
    {"arm": 2}, {"case_id": "04"}, {"fields": []}, {"fields": {"port": {"status": "maybe"}}}, {"usage": [1]},
])
def test_a_record_that_does_not_match_the_format_is_reported(tmp_path, broken):
    _save(tmp_path, {**_record("01", 0), **broken}, name="01_arm0.json")
    result = collect([tmp_path], ANSWERS, ["01"])
    assert _codes(result) == ["invalid_record"] and result["rows"] == []
    assert {"case": "01", "arm": 0} not in result["missing"]


def test_unreadable_json_and_other_names_are_reported(tmp_path):
    (tmp_path / "01_arm0.json").write_text("{", encoding="utf-8")
    (tmp_path / "notes.json").write_text("{}", encoding="utf-8")
    assert sorted(_codes(collect([tmp_path], ANSWERS, ["01"]))) == ["invalid_record", "unexpected_file"]
    assert _codes(collect([tmp_path / "nowhere"], ANSWERS, ["01"])) == ["run_dir_not_found"]


@pytest.mark.parametrize("key", ["commit", "service_root", "rule_version", "model_config"])
def test_different_conditions_are_reported_but_kept(tmp_path, key):
    _save(tmp_path, _record("01", 1))
    _save(tmp_path, _record("01", 2, **{key: "other"}))
    result = collect([tmp_path], ANSWERS, ["01"])
    assert [p["field"] for p in result["problems"]] == [key] and len(result["rows"]) == 2


def test_a_case_without_an_answer_is_not_scored(tmp_path):
    _save(tmp_path, _record("03", 0, _answer()))
    result = collect([tmp_path], ANSWERS, ["03"])
    assert _codes(result) == ["answer_missing_or_invalid"] and result["rows"] == []


def test_report_keeps_unmeasured_apart_from_zero_and_never_overwrites(tmp_path):
    runs, out = tmp_path / "runs", tmp_path / "out"
    source = _save(runs, _record("01", 0))
    before = source.read_bytes()
    scores, report = write_report(out, collect([runs], ANSWERS, ["01"]))
    assert "| 01 | 0 | 5 | - | - | 0 | 0 | 0 | - | 0 |" in report.read_text(encoding="utf-8")
    assert json.loads(scores.read_text(encoding="utf-8"))["rows"][0]["case"] == "01"
    assert source.read_bytes() == before
    with pytest.raises(FileExistsError):
        write_report(out, collect([runs], ANSWERS, ["01"]))


def test_out_folder_must_differ_from_the_run_folder(tmp_path):
    _save(tmp_path, _record("01", 0))
    with pytest.raises(SystemExit):
        main(["--runs", str(tmp_path), "--answers", str(ANSWERS), "--out", str(tmp_path), "--cases", "01"])
    assert not (tmp_path / "scores.json").exists()


def test_a_run_stopped_by_the_total_call_cap_is_not_compared(tmp_path):
    _save(tmp_path, _record("01", 0))
    _save(tmp_path, _record("01", 1, run_status="partial_failure", stop_reason="calls",
                            errors=[{"code": "llm_call_cap", "path": None}]))
    result = collect([tmp_path], ANSWERS, ["01"])
    assert _codes(result) == ["llm_call_cap"]
    assert [row["arm"] for row in result["rows"]] == [0] and result["changes"][0]["cases"] == []
    assert [(row["arm"], row["elapsed_ms"]) for row in result["capped"]] == [(1, 5)]
    assert {"case": "01", "arm": 1} not in result["missing"]
    _, report = write_report(tmp_path / "out", result)
    assert "| 01 | 1 | 5 | - | - | 0 | 0 | 0 | - | 0 |" in report.read_text(encoding="utf-8")


def test_a_run_that_used_up_its_case_budget_is_compared(tmp_path):
    _save(tmp_path, _record("01", 1, run_status="partial_failure", stop_reason="calls"))
    result = collect([tmp_path], ANSWERS, ["01"])
    assert [row["arm"] for row in result["rows"]] == [1] and result["capped"] == []


def test_a_candidate_start_command_that_only_changes_its_condition_is_listed(tmp_path):
    def command(condition):
        return field("candidate", candidates=[{"argv": ["node", "boot.js"], "condition": condition, "evidence": []}])

    _save(tmp_path, _record("01", 1, {**_answer(), "start_command": command("docker")}))
    _save(tmp_path, _record("01", 2, {**_answer(), "start_command": command("package_script")}))
    changed = collect([tmp_path], ANSWERS, ["01"])["changes"][1]["changed"]
    assert [c["field"] for c in changed] == ["start_command"]
    assert "docker" in changed[0]["before_value"] and "package_script" in changed[0]["after_value"]


@pytest.mark.parametrize("name, item", [
    ("port", field("confirmed", "8000")),
    ("port", field("confirmed")),
    ("is_server", field("confirmed", "true")),
    ("env_names", field("confirmed", "LOG_LEVEL")),
    ("port", field("candidate", candidates=[{"value": "8000", "evidence": []}])),
    ("start_command", field("confirmed", "node boot.js")),
])
def test_a_value_of_the_wrong_type_is_reported_not_scored(tmp_path, name, item):
    _save(tmp_path, _record("01", 0, {**_answer(), name: item}))
    result = collect([tmp_path], ANSWERS, ["01"])
    assert _codes(result) == ["invalid_record"] and result["problems"][0]["fields"] == [name]
    assert result["rows"] == []


@pytest.mark.parametrize("case", ["01", "02", "04", "05"])
def test_every_answer_has_values_of_the_expected_type(tmp_path, case):
    _save(tmp_path, _record(case, 0))
    assert collect([tmp_path], ANSWERS, [case])["problems"] == []


def test_a_capped_run_with_a_broken_field_keeps_its_usage(tmp_path):
    used = {"calls": 2, "input_tokens": 10, "output_tokens": 5, "cost_usd": 0.01, "unmeasured_calls": 0}
    _save(tmp_path, _record("01", 1, {**_answer(), "port": field("confirmed", "8000")}, usage=used,
                            errors=[{"code": "llm_call_cap", "path": None}]))
    result = collect([tmp_path], ANSWERS, ["01"])
    assert sorted(_codes(result)) == ["invalid_record", "llm_call_cap"] and result["rows"] == []
    assert [(row["calls"], row["cost_usd"]) for row in result["capped"]] == [(2, 0.01)]


def test_a_long_entry_point_from_the_rules_is_accepted(tmp_path):
    entry = "pkg." * 60 + "main:app"
    _save(tmp_path, _record("01", 0, {**_answer(), "entry": field("confirmed", entry)}))
    result = collect([tmp_path], ANSWERS, ["01"])
    assert result["problems"] == [] and result["rows"][0]["fields"]["entry"]["outcome"] == "wrong_confirmed"


@pytest.mark.parametrize("status", ["confirmed", "candidate"])
def test_database_names_written_in_value_are_reported_not_scored(tmp_path, status):
    _save(tmp_path, _record("02", 0, {**_answer("02"), "db_candidates": field(status, ["postgres", "redis"])}))
    result = collect([tmp_path], ANSWERS, ["02"])
    assert _codes(result) == ["invalid_record"] and result["problems"][0]["fields"] == ["db_candidates"]
    assert result["rows"] == []


def test_the_collector_loads_without_the_posix_only_lock_module():
    source = Path(__file__).parents[1] / "src"
    code = "import sys; sys.modules['fcntl'] = None; import server_guard.poc_collect"
    subprocess.run([sys.executable, "-c", code], check=True, env={**os.environ, "PYTHONPATH": str(source)})
