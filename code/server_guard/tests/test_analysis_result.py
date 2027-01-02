"""#417 1차 고도화 C-05·C-06: 서비스 후보와 최종 결과의 형식. 예시 JSON은 설명용으로 만든 값이다."""
from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

from server_guard.analysis_result import (
    check_analysis, check_candidates, check_dependency, combine, evidence_at, evidence_id, field, merge_evidence, number_services, values_of,
)

DATA = Path(__file__).parent / "data" / "analysis_result"
EXAMPLES = ("candidates_found", "candidates_truncated", "candidates_failed", "dependency_found", "dependency_undecided", "dependency_failed", "analysis")
CHECKS = {"candidates": check_candidates, "dependency": check_dependency, "analysis": check_analysis}


def example(name):
    return json.loads((DATA / f"{name}.json").read_text(encoding="utf-8"))


def service(path=".", target=None, role=None, source="src-01", refs=(), number=None):
    """`target`은 실행하는 파일 이름이다. 없으면 모르는 것으로 둔다."""
    made = {
        "source_id": source, "service_path": path, "name": path,
        "target": field("confirmed", {"kind": "file", "name": target}, refs or ["ev-1"]) if target else field("unknown", reason="incomplete_scan"),
        "role": field("confirmed", role, refs or ["ev-1"]) if role else field("unknown", reason="incomplete_scan"),
        "shared_paths": [], "alias_refs": [],
    }
    return {"service_id": number, **made} if number else made


def ids(services):
    return [(item["service_id"], item["service_path"], (item["target"]["value"] or {}).get("name")) for item in services]


def problem(module, number="svc-01", code="unreadable"):
    return {"code": code, "target_type": "service", "target_id": number, "module": module, "path": None, "retryable": False}


# --- 예시 ---

@pytest.mark.parametrize("name", EXAMPLES)
def test_the_agreed_examples_have_the_right_shape(name):
    assert CHECKS[name.split("_")[0]](example(name)) == []


def test_evidence_ids_follow_the_agreed_rule():
    """번호는 근거의 내용으로 정해진다. 공용 함수로 바꿀 때 이 시험이 그대로 통과해야 한다."""
    items = [item for name in (*EXAMPLES, "after_answer") for item in example(name)["evidence"]]
    assert len(items) == 21 and all(evidence_id(item) == item["evidence_id"] for item in items)


# --- 서비스 번호(C-05) ---

def test_numbers_follow_source_folder_and_target():
    found = [service("web", "server.js"), service("api", "worker.py"), service("api", "main.py"), service("api", "main.py", source="src-02")]
    assert ids(number_services(found)) == [("svc-01", "api", "main.py"), ("svc-02", "api", "worker.py"), ("svc-03", "web", "server.js"), ("svc-04", "api", "main.py")]
    assert number_services(found) == number_services(found[::-1])


def test_a_candidate_target_is_ordered_by_its_first_candidate():
    def unsure(*names):
        options = [{"value": {"kind": "file", "name": name}, "evidence_refs": ["ev-1"]} for name in names]
        return {**service("api"), "target": field("candidate", candidates=options, reason="needs_runtime_check")}
    found = [service("api"), unsure("worker.py", "app.py"), service("api", "main.py"), unsure("jobs.py", "zz.py")]
    numbered = number_services(found)
    assert [[value["name"] for value in values_of(item["target"])[:1]] for item in numbered] == [["jobs.py"], ["main.py"], ["worker.py"], []]      # 모르면 맨 뒤
    assert numbered == number_services(found[::-1])


def test_only_candidates_that_are_the_same_in_every_way_are_joined():
    first = service("api", "main.py", "backend_api", refs=["ev-1"])
    second = service("api", "main.py", "backend_api", refs=["ev-2"])
    first["shared_paths"] = [{"path": "docker-compose.yml", "evidence_refs": ["ev-3"]}]
    second["shared_paths"] = [{"path": "docker-compose.yml", "evidence_refs": ["ev-4"]}]
    second["alias_refs"] = ["ev-5"]
    before = copy.deepcopy([first, second])
    [joined] = number_services([first, second])
    assert joined["target"]["evidence_refs"] == ["ev-1", "ev-2"]
    assert joined["shared_paths"] == [{"path": "docker-compose.yml", "evidence_refs": ["ev-3", "ev-4"]}]
    assert joined["alias_refs"] == ["ev-5"]
    assert [first, second] == before                                      # 받은 후보는 바꾸지 않는다
    assert len(number_services([first, service("api", "main.py", "worker")])) == 2
    assert len(number_services([first, service("api", "jobs.py", "backend_api")])) == 2


def test_the_same_value_as_candidate_and_as_confirmed_is_one_service():
    sure = service("api", "main.py")
    maybe = {**service("api"), "target": field("candidate", candidates=[{"value": {"name": "main.py", "kind": "file"}, "evidence_refs": ["ev-2"]}], reason="x")}
    for order in ([sure, maybe], [maybe, sure]):
        [joined] = number_services(order)
        assert (joined["target"]["status"], joined["target"]["value"]["name"]) == ("confirmed", "main.py")


def test_a_number_stays_when_the_repository_is_searched_again():
    first = number_services([service("api", "main.py"), service("web", "server.js")])
    again = number_services([service("admin", "app.py"), service("web", "server.js"), service("api", "main.py")], first)
    assert ids(again) == [("svc-01", "api", "main.py"), ("svc-02", "web", "server.js"), ("svc-03", "admin", "app.py")]


def test_the_number_of_a_missing_service_is_not_used_again():
    first = number_services([service("api", "main.py"), service("web", "server.js")])
    second = number_services([service("api", "main.py"), service("admin", "app.py")], first)
    assert ids(second) == [("svc-01", "api", "main.py"), ("svc-03", "admin", "app.py")]
    back = number_services([service("web", "server.js")], [*first, second[1]])
    assert ids(back) == [("svc-02", "web", "server.js")]


@pytest.mark.parametrize("before, now, expected", [
    ([service(number="svc-01")], [service(target="main.py")], ["svc-01"]),                                     # 몰랐다가 알게 됨
    ([service(target="main.py", number="svc-01")], [service()], ["svc-01"]),                                   # 이번에는 보지 못함
    ([service(target="main.py", number="svc-01")], [service(target="jobs.py")], ["svc-02"]),                   # 다른 파일을 실행함
    ([service(number="svc-01")], [service(target="jobs.py"), service(target="main.py")], ["svc-02", "svc-03"]),   # 어느 쪽인지 알 수 없음
    ([service(target="main.py", number="svc-01")], [service(target="main.py", role="backend_api")], ["svc-01"]),  # 유형만 알게 됨
])
def test_a_service_whose_target_was_unknown_keeps_its_number_only_when_nothing_else_fits(before, now, expected):
    assert [item["service_id"] for item in number_services(now, before)] == expected


def test_numbers_are_ordered_as_numbers():
    many = number_services([service(f"app{index:03d}", "main.py") for index in range(101)])
    assert [item["service_id"] for item in many[-2:]] == ["svc-100", "svc-101"]
    assert number_services([service("new", "main.py")], many)[0]["service_id"] == "svc-102"


# --- 최종 결과(C-06) ---

def parts():
    """초안 6절의 예시를 만드는 모듈별 결과. `frontend`의 기술 분석이 실패했다."""
    whole = example("analysis")
    port = whole["services"][0]["fields"]["port"]
    used = [item for item in whole["evidence"] if item["key"] == "PORT"]
    stage = whole["services"][0]["support"]
    return whole, {
        "dependency": [example("dependency_found"), example("dependency_undecided")],
        "execution": {"run_status": "success", "errors": [], "evidence": used, "services": [
            {"service_id": "svc-01", "run_status": "success", "fields": {"port": port}}, {"service_id": "svc-02", "run_status": "success", "fields": {}}]},
        "technology": {"run_status": "partial_failure", "evidence": [], "errors": whole["services"][1]["errors"], "services": [
            {"service_id": "svc-01", "run_status": "success", "fields": {}, "support": stage, "role": whole["services"][0]["role"]},
            {"service_id": "svc-02", "run_status": "failure", "fields": {}}]},
    }


def test_results_of_the_modules_become_the_agreed_example():
    whole, modules = parts()
    made = combine(example("candidates_found"), modules, analysis_id="analysis-01", sources=whole["sources"], selected=["svc-01", "svc-02"])
    for result in (made, whole):
        result["evidence"].sort(key=lambda item: item["evidence_id"])
    assert made == whole


def test_a_module_without_a_result_does_not_remove_the_others():
    candidates = example("candidates_found")
    made = combine(candidates, {"dependency": [example("dependency_found")], "execution": None}, analysis_id="analysis-01", sources=[], selected=["svc-01"])
    first = made["services"][0]
    assert (made["run_status"], first["run_status"]) == ("partial_failure", "partial_failure")
    assert [(error["module"], error["code"]) for error in first["errors"]] == [("execution", "no_result")]
    assert first["fields"]["env_names"]["status"] == "confirmed"
    assert check_analysis(made) == []


def test_a_service_that_was_not_selected_stays_in_the_list_without_a_run():
    made = combine(example("candidates_found"), {"dependency": [example("dependency_found")]}, analysis_id="analysis-01", sources=[], selected=["svc-01"])
    other = made["services"][1]
    assert (made["run_status"], other["service_id"], other["run_status"], other["fields"]) == ("success", "svc-02", None, {})
    assert other["needs"]["db"]["reason"] == "not_analyzed"
    assert check_analysis(made) == []


def test_the_whole_run_fails_only_when_every_selected_service_failed():
    failed = example("dependency_failed")
    other = {**example("dependency_undecided")}
    both = combine(example("candidates_found"), {"dependency": [failed, other]}, analysis_id="analysis-01", sources=[], selected=["svc-01", "svc-02"])
    alone = combine(example("candidates_found"), {"dependency": [failed]}, analysis_id="analysis-01", sources=[], selected=["svc-01"])
    assert [both["run_status"], both["services"][0]["run_status"], both["services"][1]["run_status"]] == ["partial_failure", "failure", "success"]
    assert alone["run_status"] == "failure"
    assert check_analysis(both) == check_analysis(alone) == []


@pytest.mark.parametrize("name, status", [("candidates_truncated", "partial_failure"), ("candidates_failed", "failure")])
def test_what_went_wrong_in_the_search_is_kept(name, status):
    found = example(name)
    made = combine(found, {}, analysis_id="analysis-01", sources=[], selected=[])
    assert (made["run_status"], made["errors"], made["coverage"]) == (status, found["errors"], found["coverage"])
    assert check_analysis(made) == []


def test_results_that_cannot_be_put_together_stop():
    candidates, result = example("candidates_found"), example("dependency_found")
    given = {"analysis_id": "analysis-01", "sources": [], "selected": ["svc-01"]}
    with pytest.raises(ValueError, match="같은 필드"):
        combine(candidates, {"dependency": [result], "other": [result]}, **given)
    without_fields = {**copy.deepcopy(result), "fields": {}}
    with pytest.raises(ValueError, match="needs"):                        # 필드가 아닌 칸도 조용히 덮지 않는다
        combine(candidates, {"dependency": [without_fields], "other": [without_fields]}, **given)
    broken = {**copy.deepcopy(result), "needs": {"db": "required"}}
    with pytest.raises(ValueError, match="형식과 다르다"):
        combine(candidates, {"dependency": [broken]}, **given)
    with pytest.raises(ValueError, match="후보에 없는"):
        combine(candidates, {}, **{**given, "selected": ["svc-09"]})
    changed = copy.deepcopy(result)
    changed["evidence"][0]["evidence_id"] = candidates["evidence"][0]["evidence_id"]
    with pytest.raises(ValueError, match="다른 내용"):
        combine(candidates, {"dependency": [changed]}, **given)


CALL = evidence_at("src-01", "frontend/src/api.ts", 8, 8, "http_call", "VITE_API_URL")      # 다른 모듈은 찾지 않는 근거


def relations(**changed):
    """`frontend`가 `backend`를 부르는 것으로 보인다는 결과. 계약 v2.1에서 합의한 모양이다."""
    return {"run_status": "success", "errors": [], "evidence": [CALL], "relations": [
        {"relation_id": "rel-01", "from_id": "svc-02", "role": "http", "target_type": "service", "to_id": None, "status": "candidate", "evidence_refs": [],
         "alternatives": [{"to_id": "svc-01", "evidence_refs": [CALL["evidence_id"]]}], "unresolved_reason": "endpoint_not_resolved"}], **changed}


def validation(**changed):
    return {"run_status": "success", "errors": [], "evidence": [CALL], "validation": [
        {"target_id": "rel-01", "field": "to_id", "issue_type": "weak_evidence", "reason": "endpoint_not_resolved", "evidence_refs": [CALL["evidence_id"]],
         "required": True, "requires_confirmation": False, "options": []}], **changed}


def whole_result(**given):
    modules = {"dependency": [example("dependency_found"), example("dependency_undecided")]}
    return combine(example("candidates_found"), modules, analysis_id="analysis-01", sources=[], selected=["svc-01", "svc-02"], **given)


@pytest.mark.parametrize("given", [{"relations": relations()}, {"validation": validation()}, {"relations": relations(), "validation": validation()}])
def test_the_evidence_of_relations_and_validation_is_kept(given):
    made = whole_result(**given)
    assert made["evidence"].count(CALL) == 1
    for name, result in given.items():
        assert made[name] == result[name]
    assert (made["run_status"], check_analysis(made)) == ("success", [])


@pytest.mark.parametrize("name, result", [("relations", relations), ("validation", validation)])
def test_a_failure_of_relations_or_validation_is_kept_with_the_others(name, result):
    error = {"code": "timeout", "target_type": "source", "target_id": "src-01", "module": name, "path": None, "retryable": True}
    made = whole_result(**{name: result(run_status="failure", errors=[error], evidence=[], **{name: []})})
    assert (made["run_status"], made["errors"], made[name]) == ("partial_failure", [error], [])
    assert {service["run_status"] for service in made["services"]} == {"success"}
    with pytest.raises(ValueError, match="run_status"):                   # 실패했다면서 오류가 없으면 조용히 넘기지 않는다
        whole_result(**{name: result(run_status="failure")})


@pytest.mark.parametrize("name, result", [("relations", relations), ("validation", validation)])
def test_relations_and_validation_cannot_point_at_evidence_that_is_not_there(name, result):
    with pytest.raises(ValueError, match="근거다"):
        whole_result(**{name: result(evidence=[])})


def test_the_same_evidence_from_two_modules_is_kept_once():
    one = {"evidence_id": "ev-1", "path": "a.py"}
    assert merge_evidence([one], [dict(one)]) == [one]


# --- 검사 ---

def put(result, path, value):
    for key in path[:-1]:
        result = result[key]
    if value is KeyError:
        del result[path[-1]]
    else:
        result[path[-1]] = value


ENV = ("fields", "env_names")
WRONG = [
    ("dependency_found", ("fields",), []),
    ("dependency_found", ("schema_version",), "phase0"),
    ("dependency_found", ("analysis_id",), ""),
    ("dependency_found", ("revision",), 0),
    ("dependency_found", (*ENV, "status"), "sure"),
    ("dependency_found", (*ENV, "reason"), KeyError),
    ("dependency_found", (*ENV, "note"), "더한 칸"),
    ("dependency_found", (*ENV, "value"), None),                          # 확정인데 값이 없다
    ("dependency_found", (*ENV, "evidence_refs"), []),                    # 확정인데 근거가 없다
    ("dependency_found", (*ENV, "evidence_refs"), ["ev-없음"]),
    ("dependency_found", ("needs", "db", "value"), "postgres"),
    ("dependency_found", ("datastores", 0, "datastore_id"), "db-01"),
    ("dependency_found", ("datastores", 1, "datastore_id"), "svc-01/db-01"),
    ("dependency_found", ("datastores", 0, "roles", "value"), ["store"]),
    ("dependency_found", ("datastores", 0, "environments"), ["local"]),
    ("dependency_found", ("datastores", 0, "provisioning_intent"), "create"),
    ("dependency_found", ("datastores", 1, "engine", "value"), "redis"),  # 확정이 아닌데 값이 있다
    ("dependency_found", ("datastores", 1, "engine", "candidates"), []),
    ("dependency_found", ("datastores", 1, "engine", "status"), "conflict"),      # 어긋나는 값이 하나뿐이다
    ("dependency_found", ("datastore_scan",), "done"),
    ("dependency_found", ("run_status",), "failed"),
    ("dependency_found", ("run_status",), "partial_failure"),             # 오류가 없다
    ("dependency_found", ("evidence", 1, "evidence_id"), "ev-bda3d5fa13d8"),
    ("dependency_found", ("evidence", 0, "line_start"), 0),
    ("dependency_found", ("evidence", 0, "line_end"), 1),
    ("dependency_undecided", (*ENV, "reason"), None),
    ("dependency_failed", ("run_status",), "success"),
    ("dependency_failed", ("errors", 0, "retryable"), KeyError),
    ("dependency_failed", ("errors", 0, "target_type"), "module"),
    ("candidates_found", ("services", 0, "target", "value"), "app.main:app"),
    ("candidates_found", ("services", 1, "target", "value", "kind"), "class"),
    ("candidates_found", ("services", 0, "alias_refs"), ["ev-없음"]),
    ("candidates_found", ("services", 0, "shared_paths", 0, "evidence_refs"), ["ev-없음"]),
    ("candidates_found", ("services", 1, "service_id"), "svc-01"),
    ("candidates_found", ("services", 0, "run_status"), "success"),
    ("candidates_found", ("excluded", 0, "reason"), None),
    ("candidates_found", ("excluded", 0), {"path": "examples/demo", "reason": "example_path"}),      # 어느 소스의 폴더인지 없다
    ("candidates_truncated", ("run_status",), "failure"),                 # 전체 실패인데 후보가 있다
    ("candidates_truncated", ("coverage", "skipped"), ["packages/legacy"]),
    ("analysis", ("schema_version",), "1"),
    ("analysis", ("revision",), 0),
    ("analysis", ("run_status",), "success"),                             # 서비스 하나가 실패했다
    ("analysis", ("selected_service_ids",), ["svc-01"]),                  # 고르지 않은 서비스에 실행 상태가 있다
    ("analysis", ("selected_service_ids",), ["svc-01", "svc-02", "svc-03"]),
    ("analysis", ("services", 1, "service_id"), ["svc-02"]),
    ("analysis", ("services", 1, "errors"), []),
    ("analysis", ("services", 0, "support", "design"), "yes"),
    ("analysis", ("relations",), None),
    ("analysis", ("services", 0, "design_datastore", "value"), "svc-02/db-01"),
    ("analysis", ("services", 0, "app_server"), {"status": "confirmed", "value": "here", "candidates": [], "evidence_refs": ["ev-c141ca7f28d0"], "reason": None}),
    ("analysis", ("notices", 0, "code"), "datastore_not_created"),
    ("analysis", ("notices", 0, "target_id"), "svc-01/db-09"),
    ("analysis", ("notices", 0, "evidence_refs"), ["ev-000000000000"]),
]


@pytest.mark.parametrize("name, path, value", WRONG)
def test_a_wrong_shape_is_reported(name, path, value):
    result = example(name)
    put(result, path, value)
    assert CHECKS[name.split("_")[0]](result)


@pytest.mark.parametrize("path", ["/etc/hosts", "C:/app/db.py", "backend\\db.py", "../db.py", "backend/../db.py", "./db.py", "backend/", "~/db.py", "", None])
def test_a_path_outside_the_repository_is_reported(path):
    result = example("dependency_found")
    result["evidence"][0]["path"] = path
    assert check_dependency(result) == ["evidence[0].path: 저장소 루트 기준 경로가 아니다"]


@pytest.mark.parametrize("check", CHECKS.values())
@pytest.mark.parametrize("result", [None, [], {}, "글", {"evidence": 1}, {"evidence": [None, 1, {}]}])
def test_something_else_is_reported_without_an_exception(check, result):
    assert check(result)


@pytest.mark.parametrize("role, reason, command, status", [
    ("static_site", "no_start_command", None, "not_applicable"), ("static_site", "no_start_command", "no_run_command", "not_applicable"),
    ("static_site", "no_start_command", "file_unreadable", "unknown"),    # 명령이 없는 것이 아니라 읽지 못했다
    ("static_site", "dev_server_only", None, "unknown"), ("web_app", "no_start_command", None, "unknown"),
])
def test_only_a_static_site_without_a_start_command_has_no_port(role, reason, command, status):
    found = example("candidates_found")
    sure = field("confirmed", role, ["ev-c141ca7f28d0"])
    part = {"service_id": "svc-01", "run_status": "success", "errors": [], "evidence": [], "role": sure,
            "fields": {"port": field("unknown", reason=reason), **({"start_command": field("unknown", reason=command)} if command else {})}}
    result = combine(found, {"technology": part}, analysis_id="analysis-01", sources=[], selected=["svc-01"])
    assert result["services"][0]["fields"]["port"]["status"] == status


def test_the_report_does_not_repeat_a_value():
    result = example("dependency_found")
    result["fields"]["env_names"]["status"] = "hunter2"
    result["evidence"][0]["path"] = "/hunter2"
    result["hunter2"] = 1
    assert "hunter2" not in " ".join(check_dependency(result))


def test_an_answer_of_the_user_can_be_the_evidence():
    result = example("dependency_undecided")
    result["evidence"].append({"evidence_id": "ev-e6d906f6d1b8", "type": "user_answer", "key": "svc-01:needs.db"})
    result["needs"]["db"] = field("confirmed", "none", ["ev-e6d906f6d1b8"])
    assert check_dependency(result) == []


# --- 조립과 번호의 빠진 경우 ---

def test_a_module_that_failed_with_only_a_source_error_does_not_lose_the_others():
    error = {"code": "unreadable", "target_type": "source", "target_id": "src-01", "module": "run", "path": None, "retryable": True}
    parts = [{"service_id": number, "run_status": "failure", "errors": errors, "evidence": [], "fields": {}} for number, errors in (("svc-01", [error]), ("svc-02", []))]
    made = combine(example("candidates_found"), {"dependency": [example("dependency_found"), example("dependency_undecided")], "run": parts},
                   analysis_id="analysis-01", sources=[], selected=["svc-01", "svc-02"])
    assert (made["run_status"], made["errors"], check_analysis(made)) == ("partial_failure", [error], [])
    for found in made["services"][:2]:
        assert (found["run_status"], [item["code"] for item in found["errors"] if item["module"] == "run"]) == ("partial_failure", ["analysis_failed"])
    assert [len(found["datastores"]) for found in made["services"][:2]] == [len(example(name)["datastores"]) for name in ("dependency_found", "dependency_undecided")]


def candidate(*names, ref="ev-2"):
    options = [{"value": {"kind": "file", "name": name}, "evidence_refs": [ref]} for name in names]
    return {**service("api"), "target": field("candidate", candidates=options, reason="x")}


@pytest.mark.parametrize("before, now, number", [
    (candidate("app.py"), service("api", "jobs.py"), "svc-02"), (candidate("app.py"), candidate("jobs.py"), "svc-02"),
    (service("api", "app.py"), candidate("jobs.py"), "svc-02"), (candidate("app.py", "jobs.py"), service("api", "jobs.py"), "svc-01"),
    (service("api", "app.py"), candidate("app.py", "jobs.py"), "svc-01"), (candidate("app.py"), service("api"), "svc-01"),
])
def test_a_number_is_not_passed_to_something_else_that_is_run(before, now, number):
    assert [item["service_id"] for item in number_services([now], number_services([before]))] == [number]


def test_the_evidence_of_the_agreeing_candidate_stays_with_the_confirmed_value():
    for order in ([service("api", "app.py"), candidate("app.py")], [candidate("app.py"), service("api", "app.py")]):
        [joined] = number_services(order)
        assert joined["target"]["evidence_refs"] == ["ev-1", "ev-2"]


def test_the_whole_failed_only_when_every_chosen_service_failed():
    result = example("analysis")
    result["run_status"] = "failure"
    assert any(problem.startswith("run_status") for problem in check_analysis(result))


@pytest.mark.parametrize("name, result", [("relations", relations), ("validation", validation)])
def test_another_failed_service_does_not_cover_a_silent_failure(name, result):
    dependency = [example("dependency_found"), example("dependency_undecided")]
    dependency[0]["run_status"] = "failure"
    with pytest.raises(ValueError, match=f"{name}.run_status"):
        combine(example("candidates_found"), {"dependency": dependency}, analysis_id="analysis-01", sources=[],
                selected=["svc-01", "svc-02"], **{name: result(run_status="failure")})


def test_a_misspelled_status_of_one_module_is_refused():
    dependency = [example("dependency_found"), example("dependency_undecided")]
    other = [{"run_status": "sucess", "errors": [], "evidence": [], "service_id": number, "fields": {}} for number in ("svc-01", "svc-02")]
    with pytest.raises(ValueError, match="runtime.run_status"):
        combine(example("candidates_found"), {"dependency": dependency, "runtime": other}, analysis_id="analysis-01", sources=[],
                selected=["svc-01", "svc-02"])


@pytest.mark.parametrize("status, value, options, counted", [
    ("unknown", None, ["mysql"], False), ("candidate", None, ["mysql"], True), ("conflict", None, ["mysql", "mariadb"], True), ("confirmed", "mysql", [], True)])
def test_a_database_of_unknown_type_is_not_counted(status, value, options, counted):
    part = example("dependency_found")
    first = part["datastores"][0]
    refs = first["engine"]["evidence_refs"]
    second = {**copy.deepcopy(first), "datastore_id": "svc-01/db-03"}
    second["engine"] = {**second["engine"], "status": status, "value": value, "reason": None if status == "confirmed" else "needs_runtime_check",
                        "candidates": [{"value": option, "evidence_refs": refs} for option in options]}
    part["datastores"].append(second)
    assert check_dependency(part) == []
    made = combine(example("candidates_found"), {"dependency": [part]}, analysis_id="analysis-01", sources=[], selected=["svc-01"])
    chosen = made["services"][0]["design_datastore"]
    assert (chosen["value"], chosen["reason"]) == ((None, "multiple_datastores") if counted else (first["datastore_id"], None))


@pytest.mark.parametrize("name, result", [("relations", relations), ("validation", validation)])
def test_an_error_of_relations_or_validation_does_not_change_the_service(name, result):
    error = {"code": "timeout", "target_type": "service", "target_id": "svc-02", "module": name, "path": None, "retryable": True}
    before, made = whole_result(), whole_result(**{name: result(run_status="partial_failure", errors=[error])})
    assert made["services"] == before["services"]
    assert (made["run_status"], made["errors"], check_analysis(made)) == ("partial_failure", [error], [])


@pytest.mark.parametrize("key, other", [("analysis_id", "analysis-02"), ("revision", 2)])
@pytest.mark.parametrize("module", ["candidates", "dependency", "relations", "validation"])
def test_a_result_of_another_analysis_is_refused(module, key, other):
    candidates, part = example("candidates_found"), example("dependency_found")
    given = {"relations": relations(), "validation": validation()}
    {"candidates": candidates, "dependency": part, **given}[module][key] = other
    with pytest.raises(ValueError, match=f"{module}.{key}"):
        combine(candidates, {"dependency": [part]}, analysis_id="analysis-01", sources=[], selected=["svc-01"], **given)


@pytest.mark.parametrize("key, other", [("analysis_id", "analysis-02"), ("revision", 2)])
def test_a_service_result_of_another_analysis_inside_a_bundle_is_refused(key, other):
    inner = example("dependency_found")
    bundle = {"analysis_id": "analysis-01", "revision": 1, "run_status": "success", "errors": [], "evidence": inner["evidence"], "services": [inner]}
    inner[key] = other                                            # 묶음에는 이번 번호가 적혀 있고 안쪽 서비스만 다르다
    with pytest.raises(ValueError, match=f"dependency.services.{key}"):
        combine(example("candidates_found"), {"dependency": [bundle]}, analysis_id="analysis-01", sources=[], selected=["svc-01"])
