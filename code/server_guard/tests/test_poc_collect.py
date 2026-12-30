"""#417 PoC 결과 취합(C-10) 시험."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from server_guard.poc_collect import ANALYSIS_TOOLS, collect, main, write_report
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


def test_a_record_that_is_not_scored_does_not_raise_a_condition_warning(tmp_path):
    _save(tmp_path, _record("01", 0))
    _save(tmp_path, _record("01", 1))
    _save(tmp_path, _record("01", 2, {**_answer(), "port": field("confirmed", "8000")}, commit="other", rule_version="other"))
    _save(tmp_path, _record("01", 3, commit="other", model_config="other", errors=[{"code": "audit_failed", "path": None}]))
    result = collect([tmp_path], ANSWERS, ["01"])
    assert sorted(_codes(result)) == ["audit_failed", "invalid_record"] and len(result["rows"]) == 2


_FAKE_KEY = "AKIA" + "ABCDEFGHIJKLMNOP"                       # 지어낸 값이다. 비밀값 검사에 걸리지 않게 나눠 적는다


@pytest.mark.parametrize("name, item, secret", [
    ("start_command", field("confirmed", {"argv": ["node", "a.js", "--password", "fake-pass-123"], "condition": "docker"}), "fake-pass-123"),
    ("start_command", field("candidate", candidates=[{"argv": ["node", "--token=fake-pass-123"], "condition": "docker", "evidence": []}]),
     "fake-pass-123"),
    ("entry", field("confirmed", _FAKE_KEY), _FAKE_KEY),
    ("env_names", field("confirmed", [_FAKE_KEY]), _FAKE_KEY),
    ("db_candidates", field("candidate", candidates=[{"value": _FAKE_KEY, "evidence": []}]), _FAKE_KEY),
])
def test_a_secret_in_a_result_never_reaches_the_report(tmp_path, name, item, secret):
    _save(tmp_path / "runs", _record("01", 0))
    _save(tmp_path / "runs", _record("01", 1, {**_answer(), name: item}))
    result = collect([tmp_path / "runs"], ANSWERS, ["01"])
    assert _codes(result) == ["invalid_record"] and result["problems"][0]["fields"] == [name]
    for path in write_report(tmp_path / "out", result):
        assert secret not in path.read_text(encoding="utf-8")


def test_a_build_command_with_a_sensitive_task_name_keeps_its_score_and_usage(tmp_path):
    used = {"calls": 2, "input_tokens": 10, "output_tokens": 5, "cost_usd": 0.01, "unmeasured_calls": 0}
    _save(tmp_path, _record("01", 0))
    _save(tmp_path, _record("01", 1, {**_answer(), "build_command": field("confirmed", "npm run build:auth")}, usage=used))
    result = collect([tmp_path], ANSWERS, ["01"])
    assert _codes(result) == ["value_hidden"] and result["changes"][0]["cases"] == ["01"]
    assert [(row["arm"], row["calls"], row["cost_usd"]) for row in result["rows"]] == [(0, 0, None), (1, 2, 0.01)]


@pytest.mark.parametrize("item", [
    lambda secret: field("confirmed", f"npm run build --token={secret}"),
    lambda secret: field("candidate", candidates=[{"value": f"npm run build --password {secret}", "evidence": []}]),
])
def test_a_secret_in_a_build_command_is_hidden_but_a_change_is_still_seen(tmp_path, item):
    for arm, secret in ((0, "fake-pass-123"), (1, "fake-pass-456")):
        _save(tmp_path / "runs", _record("01", arm, {**_answer(), "build_command": item(secret)}))
    result = collect([tmp_path / "runs"], ANSWERS, ["01"])
    assert [change["field"] for change in result["changes"][0]["changed"]] == ["build_command"]
    for path in write_report(tmp_path / "out", result):
        text = path.read_text(encoding="utf-8")
        assert "가림" in text and "fake-pass" not in text


def test_secret_names_without_values_are_still_scored(tmp_path):
    _save(tmp_path, _record("01", 0, {**_answer(), "env_names": field("confirmed", ["DB_PASSWORD", "API_TOKEN"])}))
    assert collect([tmp_path], ANSWERS, ["01"])["problems"] == []


def test_a_case_without_an_answer_is_not_scored(tmp_path):
    _save(tmp_path, _record("03", 0, _answer()))
    result = collect([tmp_path], tmp_path / "no-answers", ["03"])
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


def test_a_value_utf8_cannot_hold_does_not_stop_the_report(tmp_path):
    odd = "pip\ud800"
    runs = tmp_path / "runs"
    _save(runs, _record("01", 0))
    runs.joinpath("01_arm1.json").write_text(json.dumps(_record("01", 1, {**_answer(), "build_tool": field("confirmed", odd)})), encoding="utf-8")
    scores, report = write_report(tmp_path / "out", collect([runs], ANSWERS, ["01"]))
    [changed] = json.loads(scores.read_text(encoding="utf-8"))["changes"][0]["changed"]
    text = report.read_text(encoding="utf-8")
    assert changed["field"] == "build_tool" and odd in json.loads(changed["after_value"].split(": ", 1)[1])
    assert "pip\\ud800" in text and "| 01 | 0 | success |" in text


def _databases(status, *names):
    return field(status, candidates=[{"value": name, "evidence": []} for name in names])


def _database_section(tmp_path, cases):
    _, report = write_report(tmp_path / "out", collect([tmp_path / "runs"], ANSWERS, cases))
    return report.read_text(encoding="utf-8").split("## DB 이름 대조")[1].split("## 변화표")[0]


def test_the_report_tells_found_database_names_from_none_found(tmp_path):
    for case, arm, found in (("02", 0, _databases("candidate", "postgres", "redis")), ("02", 1, field("unknown", reason="no_signal")),
                             ("02", 2, _databases("candidate", "postgres", "mysql")), ("02", 3, _databases("confirmed", "postgres", "redis")),
                             ("05", 0, _databases("candidate", "mysql"))):
        _save(tmp_path / "runs", _record(case, arm, {**_answer(case), "db_candidates": found}))
    section = _database_section(tmp_path, ["02", "05"])
    assert "| 02 | 0 | 2 | 0 | 0 | missed |" in section                       # 이름은 다 찾고 후보로 둔 것
    assert "| 02 | 1 | 0 | 0 | 2 | missed |" in section                       # 하나도 못 찾은 것
    assert "| 02 | 3 | 2 | 0 | 0 | correct |" in section
    assert "| 0 | 02, 05 | 2 | 2 | 1 | 1 | 0.67 | 0.67 | 0.67 |" in section            # 두 사례의 건수를 더해 계산한다
    assert "| 1 | 02 | 1 | 0 | 0 | 2 | - | 0.00 | 0.00 |" in section               # 낸 이름이 없으면 정밀도를 모른다
    assert "| 2 | 02 | 1 | 1 | 1 | 1 | 0.50 | 0.50 | 0.50 |" in section


def test_a_case_without_databases_has_no_ratio(tmp_path):
    _save(tmp_path / "runs", _record("01", 0))
    section = _database_section(tmp_path, ["01"])
    assert "| 01 | 0 | 0 | 0 | 0 | correct |" in section and "| 0 | 01 | 1 | 0 | 0 | 0 | - | - | - |" in section


def test_a_record_without_the_database_field_is_not_counted(tmp_path):
    fields = _answer("02")
    del fields["db_candidates"]
    _save(tmp_path / "runs", _record("02", 0, fields))
    _save(tmp_path / "runs", _record("05", 0))
    section = _database_section(tmp_path, ["02", "05"])
    assert "| 02 | 0 | - | - | - | execution_error |" in section
    assert "| 0 | 05 | 1 | 1 | 0 | 0 | 1.00 | 1.00 | 1.00 |" in section


def test_equal_case_counts_from_different_cases_are_told_apart(tmp_path):
    without = {case: {name: item for name, item in _answer(case).items() if name != "db_candidates"} for case in ("02", "05")}
    _save(tmp_path / "runs", _record("02", 0))
    _save(tmp_path / "runs", _record("05", 0, without["05"]))
    _save(tmp_path / "runs", _record("02", 1, without["02"]))
    _save(tmp_path / "runs", _record("05", 1, {**_answer("05"), "db_candidates": field("unknown", reason="no_signal")}))
    section = _database_section(tmp_path, ["02", "05"])
    assert "| 0 | 02 | 1 | 2 | 0 | 0 | 1.00 | 1.00 | 1.00 |" in section
    assert "| 1 | 05 | 1 | 0 | 0 | 1 | - | 0.00 | 0.00 |" in section
    assert "사례 목록이 다른 방식끼리는 점수를 바로 비교하지 않는다" in section


def test_filled_values_and_budget_stops_are_counted_per_arm(tmp_path):
    left = [{"code": "tool_not_called", "tool": "analyze_stack"}, {"code": "tool_not_called", "tool": "analyze_env_db"}, {"code": "llm_field_replaced", "field": "port"}]
    _save(tmp_path / "runs", _record("01", 0))
    _save(tmp_path / "runs", _record("01", 2, errors=left))
    _save(tmp_path / "runs", _record("01", 3, run_status="partial_failure", stop_reason="tokens"))
    result = collect([tmp_path / "runs"], ANSWERS, ["01"])
    assert [(note["arm"], note["tools_not_called"], note["fields_replaced"]) for note in result["notes"]] == [
        (0, [], []), (2, ["analyze_stack", "analyze_env_db"], ["port"]), (3, [], [])]
    section = _filled_section(tmp_path, result)
    assert "| 0 | 1 | 1 | 0 | 0 | 0 | 0 |" in section and "| 2 | 1 | 1 | 2 | 1 | 0 | 0 |" in section and "| 3 | 1 | 1 | 0 | 0 | 1 | 0 |" in section
    assert "| 01 | 2 | 함 | analyze_stack, analyze_env_db | port | 아님 | 아님 |" in section and "| 01 | 3 | 함 | 없음 | 없음 | tokens | 아님 |" in section
    assert "| 01 | 0 |" not in section


def _filled_section(tmp_path, result):
    _, report = write_report(tmp_path / "out", result)
    return report.read_text(encoding="utf-8").split("## 코드가 채운 값과 예산 상한")[1].split("## 시간")[0]


def test_results_that_are_not_scored_are_still_counted_as_stopped(tmp_path):
    """채점에서 빠졌다고 0건으로 보이면 안 된다. 전체 호출 상한은 사례별 예산과 칸이 다르다."""
    _save(tmp_path / "runs", _record("01", 1, {**_answer(), "port": field("confirmed", "8000")}, stop_reason="cost"))
    _save(tmp_path / "runs", _record("01", 2, stop_reason="tokens", errors=[{"code": "audit_bad_line"}, {"code": "tool_not_called", "tool": "analyze_stack"}]))
    _save(tmp_path / "runs", _record("01", 3, stop_reason="calls", errors=[{"code": "llm_call_cap"}, {"code": "audit_failed"}]))
    result = collect([tmp_path / "runs"], ANSWERS, ["01"])
    assert result["rows"] == [] and [(note["arm"], note["budget_stop"], note["call_cap"]) for note in result["notes"]] == [
        (1, "cost", False), (2, "tokens", False), (3, None, True)]
    section = _filled_section(tmp_path, result)
    assert "| 1 | 1 | 0 | 0 | 0 | 1 | 0 |" in section and "| 2 | 1 | 0 | 1 | 0 | 1 | 0 |" in section and "| 3 | 1 | 0 | 0 | 0 | 0 | 1 |" in section
    assert "| 01 | 2 | 안 함 | analyze_stack | 없음 | tokens | 아님 |" in section and "| 01 | 3 | 안 함 | 없음 | 없음 | 아님 | 닿음 |" in section


@pytest.mark.parametrize("scenes, budget_stop, call_cap", [
    ({"language": "tokens_limit", "entrypoint": "call_cap"}, "tokens", True), ({"language": "tokens_limit", "entrypoint": "audit_failed"}, "tokens", False),
    ({"entrypoint": "call_cap"}, None, True), ({"entrypoint": "audit_failed"}, None, False), ({"build_run": "cost_limit"}, "cost", False), ({}, None, False),
])
@pytest.mark.parametrize("name_order", [False, True])      # 역할 이름순으로 다시 저장한 결과도 같게 센다
def test_a_role_out_of_budget_is_counted_even_when_a_later_role_ends_the_run(tmp_path, scenes, budget_stop, call_cap, name_order):
    from server_guard.agent_run_mock import mock_run_agent
    from server_guard.poc_arm3 import run_arm3
    record = run_arm3(tmp_path, case_id="01", commit="c", budget=None, model="m", synthetic_confirmed=True,
                      agent=lambda role, **_: mock_run_agent(role, scenes.get(role, "success")))
    if name_order:
        record["roles"] = dict(sorted(record["roles"].items()))
    _save(tmp_path / "runs", record)
    (note,) = collect([tmp_path / "runs"], ANSWERS, ["01"])["notes"]
    assert (note["budget_stop"], note["call_cap"]) == (budget_stop, call_cap)


def test_a_result_without_an_answer_is_still_counted(tmp_path):
    _save(tmp_path / "runs", _record("01", 2, stop_reason="tokens"))
    result = collect([tmp_path / "runs"], tmp_path / "no-answers", ["01"])
    assert result["rows"] == [] and result["notes"][0]["budget_stop"] == "tokens"


@pytest.mark.parametrize("code, key", [("tool_not_called", "tool"), ("llm_field_replaced", "field")])
@pytest.mark.parametrize("name", ["PLACEHOLDER-NAME", ["port"], None])
def test_a_name_that_is_not_ours_is_reported_without_its_text(tmp_path, code, key, name):
    _save(tmp_path / "runs", _record("01", 2, errors=[{"code": code, key: name}]))
    result = collect([tmp_path / "runs"], ANSWERS, ["01"])
    assert result["problems"] == [{"code": "invalid_error_name", "case": "01", "arm": 2, "error": code, "key": key}]
    assert len(result["rows"]) == 1 and result["notes"][0]["tools_not_called"] == result["notes"][0]["fields_replaced"] == []
    for path in write_report(tmp_path / "out", result):
        assert "PLACEHOLDER-NAME" not in path.read_text(encoding="utf-8")


def _spent(module, elapsed, calls=1, **extra):
    return {"module": module, "calls": calls, "elapsed_ms": elapsed, "cpu_ms": 1.0, **extra}


def test_module_times_are_summed_per_arm_with_the_slowest_first(tmp_path):
    def measured(*modules):
        return {"elapsed_ms": 5, "cpu_ms": None, "max_memory_mb": None, "modules": list(modules)}
    _save(tmp_path / "runs", _record("01", 3, measurements=measured(_spent("analyze_stack", 10.0, role="language"), _spent("llm", 100.0, 2, role="language"),
                                                                    _spent("llm", 50.0, 2, role="db_env"))))
    _save(tmp_path / "runs", _record("02", 3, errors=[{"code": "audit_failed"}], measurements=measured(_spent("llm", 240.0, 3))))
    _save(tmp_path / "runs", _record("01", 0))                                            # 이 칸이 없던 기록
    result = collect([tmp_path / "runs"], ANSWERS, ["01", "02"])
    assert _codes(result) == ["audit_failed"]
    _, report = write_report(tmp_path / "out", result)
    section = report.read_text(encoding="utf-8").split("## 모듈별 시간")[1].split("## 필드별")[0]
    assert section.index("| 3 | llm | 2 | 7 | 390.0 | 0.97 | 195.0 | 240.0 (02) | 3.0 |") < section.index("| 3 | analyze_stack | 1 | 1 | 10.0 | 0.03 | 10.0 | 10.0 (01) | 1.0 |")
    assert "| 0 |" not in section and "부른 횟수" in section


@pytest.mark.parametrize("modules", ["PLACEHOLDER", [_spent("PLACEHOLDER", 1.0)], [_spent("llm", "PLACEHOLDER")], [_spent("llm", -1)], [_spent("llm", True)], ["PLACEHOLDER"],
                                     [_spent("llm", 10 ** 400)], [_spent("llm", 1.0, 10 ** 400)], [_spent("llm", 1e308), _spent("llm", 1e308)]])
def test_a_module_line_that_is_not_ours_is_reported_without_its_text(tmp_path, modules):
    _save(tmp_path / "runs", _record("01", 2, measurements={"elapsed_ms": 5, "modules": modules}))
    result = collect([tmp_path / "runs"], ANSWERS, ["01"])
    assert result["problems"] == [{"code": "invalid_module", "case": "01", "arm": 2}] and result["modules"] == [] and len(result["rows"]) == 1
    for path in write_report(tmp_path / "out", result):
        assert "PLACEHOLDER" not in path.read_text(encoding="utf-8")


def test_the_tool_names_are_the_ones_the_agents_use():
    from server_guard.poc_arm3 import ROLE_TOOLS
    assert ANALYSIS_TOOLS == tuple(ROLE_TOOLS.values())


def test_out_folder_must_differ_from_the_run_folder(tmp_path):
    _save(tmp_path, _record("01", 0))
    with pytest.raises(SystemExit):
        main(["--runs", str(tmp_path), "--answers", str(ANSWERS), "--out", str(tmp_path), "--cases", "01"])
    assert not (tmp_path / "scores.json").exists()


@pytest.mark.parametrize("code", ["llm_call_cap", "audit_failed", "audit_bad_line"])
def test_a_run_whose_record_cannot_be_compared_is_left_out(tmp_path, code):
    _save(tmp_path, _record("01", 0))
    _save(tmp_path, _record("01", 1, errors=[{"code": "not_found", "path": "a.py"}, {"code": code, "path": None}]))
    result = collect([tmp_path], ANSWERS, ["01"])
    assert _codes(result) == [code] and result["excluded"][0]["reasons"] == [code]
    assert [row["arm"] for row in result["rows"]] == [0] and result["changes"][0]["cases"] == []
    assert [(row["arm"], row["elapsed_ms"]) for row in result["excluded"]] == [(1, 5)]
    assert {"case": "01", "arm": 1} not in result["missing"]
    _, report = write_report(tmp_path / "out", result)
    assert "| 01 | 1 | 5 | - | - | 0 | 0 | 0 | - | 0 |" in report.read_text(encoding="utf-8")


def test_a_run_that_used_up_its_case_budget_is_compared(tmp_path):
    _save(tmp_path, _record("01", 1, run_status="partial_failure", stop_reason="calls"))
    result = collect([tmp_path], ANSWERS, ["01"])
    assert [row["arm"] for row in result["rows"]] == [1] and result["excluded"] == []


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
    assert [(row["calls"], row["cost_usd"]) for row in result["excluded"]] == [(2, 0.01)]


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
