"""#417 1차 고도화 C-08: 최종 결과를 설계로 넘기는 모양."""
from __future__ import annotations

import copy
from datetime import datetime, timezone

import pytest

from server_guard.analysis_handoff import to_design
from server_guard.analysis_result import CREATED_ENGINES, check_analysis, field
from server_guard.app_run import build_app
from server_guard.deployer import prepare_deployment
from server_guard.provision import DB_ENGINES
from server_guard.webapp_flow import suggest_design
from test_analysis_questions import APP, analysis, answered, clash, issue, put, say, store, unsure, which


def sure(value):
    return field("confirmed", value, ["ev-1"])


def port(default=None, name=None, effective=None):
    return {"default": default, "env_name": name, "effective": effective}


def ready(*stores, needs=None, **fields):
    """물을 것이 없는 `backend` 서비스 하나의 결과."""
    result = analysis(*stores, needs=needs or sure("required" if stores else "none"), issues=[])
    result["services"][0]["fields"] = {name: item if isinstance(item, dict) and "status" in item else sure(item) for name, item in fields.items()}
    assert check_analysis(result) == []
    return result


def resources(handed):
    return [item["kind"] for item in suggest_design(handed["profile"])["resources"]]


# --- 서비스 하나 ---

def test_one_service_becomes_the_profile_that_the_design_takes():
    result = ready(store(1, "postgres", "confirmed"), language="python", framework="fastapi", entry="app.py", port=port(effective=8000))
    before = copy.deepcopy(result)
    handed = to_design(result)
    evidence = handed["profile"].pop("evidence")
    assert handed["profile"] == {"project": "backend", "kind": "web_app", "runtime": "python", "framework": "fastapi", "entry": "backend/app.py", "port": 8000,
                                 "needs": {"db": "sql", "db_engine": "postgres", "storage": "unknown"}}
    assert [item["field"] for item in evidence] == ["kind", "runtime", "framework", "entry", "port", "needs.db", "needs.db_engine"]
    assert evidence[1] == {"field": "runtime", "path": "backend/db.py", "value": "1번째 줄", "source": "rule"}
    assert (handed["held"], handed["notices"], handed["analysis"]) == ([], [], before)
    assert result == before


@pytest.mark.parametrize("name, item, key", [
    ("entry", "app.main:app", "entry"),                                   # 모듈 이름을 파일로 추측하지 않는다
    ("entry", field("candidate", candidates=[{"value": "app.py", "evidence_refs": []}], reason="x"), "entry"),
    ("port", field("candidate", candidates=[{"value": port(8000, "PORT"), "evidence_refs": []}], reason="env_default"), "port"),
    ("port", port(8000, "PORT"), "port"), ("port", 8000, "port"),        # 숫자 하나면 적용되는 값인지 기본값인지 모른다
    ("framework", "nestjs", "framework"), ("language", "rust", "runtime"),
])
def test_what_is_not_certain_stays_unknown(name, item, key):
    profile = to_design(ready(**{name: item}))["profile"]
    assert profile[key] == "unknown" and key not in [proof["field"] for proof in profile["evidence"]]


@pytest.mark.parametrize("language, runtime", [("python", "python"), ("javascript", "node"), ("typescript", "node"), ("java", "java"), ("kotlin", "java")])
def test_the_language_becomes_the_runtime(language, runtime):
    assert to_design(ready(language=language))["profile"]["runtime"] == runtime


@pytest.mark.parametrize("engines, db, engine, made", [
    (["mysql"], "sql", "mysql", True), (["postgres", "mysql"], "unknown", "unknown", False), (["sqlite"], "unknown", "unknown", False),
    (["mongodb"], "nosql", "unknown", False), (["postgres", "redis"], "sql", "postgres", True), ([], "none", "unknown", False),
])
def test_only_the_database_for_the_design_is_handed_over(engines, db, engine, made):
    handed = to_design(ready(*(store(number, name, "confirmed") for number, name in enumerate(engines, 1))))
    assert (handed["profile"]["needs"]["db"], handed["profile"]["needs"]["db_engine"]) == (db, engine)
    assert ("db_instance" in resources(handed)) is made


@pytest.mark.parametrize("engine, code", [("mysql", "ok"), ("postgres", "db_engine_mismatch")])
def test_the_design_takes_the_profile(engine, code):
    """지금 설계 변환기가 넘긴 결과를 그대로 받고, 분석과 다른 DB는 거절한다."""
    profile = to_design(answered(analysis(store(1, "mysql")), "mysql"))["profile"]
    design = suggest_design(profile)
    next(item for item in design["resources"] if item["kind"] == "db_instance")["params"]["engine"] = engine
    made = prepare_deployment(profile, design, now=datetime(2027, 1, 4, tzinfo=timezone.utc), owner="owner", purpose="test")
    assert made.code == code


# --- 사용자의 답 ---

def test_an_answer_is_handed_over_as_an_answer():
    handed = to_design(answered(analysis(store(1, "mysql")), "mysql"))
    assert handed["profile"]["needs"]["db_engine"] == "mysql"
    assert {"field": "needs.db", "path": "(사용자 답)", "value": "MySQL", "source": "user"} in handed["profile"]["evidence"]
    assert [item["source"] for item in handed["profile"]["evidence"] if item["field"] == "needs.db_engine"] == ["user", "rule"]


@pytest.mark.parametrize("number", [1, 2])
def test_the_answer_about_which_database_is_handed_over_as_an_answer(number):
    """D-133 3-3절. 코드에서 확정한 DB를 골랐을 때도 사용자의 답을 적는다."""
    first = analysis(store(1, "postgres", "confirmed"), store(2, "mysql"), needs=sure("required"), issues=[which("svc-01/db-01", "svc-01/db-02")])
    handed = to_design(answered(first, f"svc-01/db-{number:02d}", name="design_datastore"))
    for name in ("needs.db", "needs.db_engine"):
        assert [item["source"] for item in handed["profile"]["evidence"] if item["field"] == name] == ["user", "rule"]


def test_a_line_is_handed_over_once_when_nothing_was_asked():
    handed = to_design(ready(store(1, "postgres", "confirmed")))
    assert [(item["field"], item["source"]) for item in handed["profile"]["evidence"] if item["field"].startswith("needs")] == [("needs.db", "rule"), ("needs.db_engine", "rule")]


def test_the_design_waits_for_a_required_answer():
    first = analysis(store(1, "mysql"))
    waiting, unsure, settled = to_design(first), to_design(answered(first, "unknown")), to_design(answered(first, "none"))
    assert waiting["held"] == [{"service_id": "svc-01", "reason": "question_unanswered", "question_id": "svc-01:needs.db"}]
    assert waiting["profile"]["needs"]["db"] == "unknown"                 # DB를 묻지 않는 배포 모드는 이 프로필을 쓴다
    assert (unsure["profile"]["needs"]["db"], unsure["held"]) == ("unknown", [])
    assert (settled["profile"]["needs"]["db"], settled["held"], settled["revision"]) == ("none", [], 2)


def test_the_profile_is_empty_when_more_than_the_database_is_open():
    result = analysis(store(1, "mysql"))
    result["services"][0]["role"] = field("unknown", reason="x")
    handed = to_design(result)
    assert (handed["profile"], [item["reason"] for item in handed["held"]]) == (None, ["question_unanswered", "kind_unresolved"])


@pytest.mark.parametrize("value, db, engine", [("svc-01/db-02", "sql", "mysql"), ("svc-01/db-03", "nosql", "unknown"), ("unknown", "unknown", "unknown")])
def test_the_chosen_database_goes_into_the_design(value, db, engine):
    """D-133 A1·A15·A16. 만들지 못하는 DB를 고르거나 모르겠다고 하면 DB만 빼고 설계한다."""
    first = analysis(store(1, "postgres", "confirmed"), store(2, "mysql", "confirmed"), store(3, "mongodb", "confirmed"), needs=sure("required"),
                     issues=[which("svc-01/db-01", "svc-01/db-02", "svc-01/db-03")])
    handed = to_design(answered(first, value, name="design_datastore"))
    profile = handed["profile"]
    assert (handed["held"], profile["needs"]["db"], profile["needs"]["db_engine"]) == ([], db, engine)
    assert [item["params"]["engine"] for item in suggest_design(profile)["resources"] if item["kind"] == "db_instance"] == ([engine] if engine == "mysql" else [])
    assert prepare_deployment(profile, suggest_design(profile), now=datetime(2027, 1, 4, tzinfo=timezone.utc), owner="owner", purpose="test").code == "ok"


@pytest.mark.parametrize("role", [sure("backend_api"), field("candidate", candidates=[{"value": "backend_api", "evidence_refs": []}], reason="x")])
def test_the_design_waits_when_the_kind_is_not_known(role):
    result = ready()
    result["services"][0]["role"] = role
    handed = to_design(result)
    assert (handed["profile"], [item["reason"] for item in handed["held"]]) == (None, ["kind_unresolved"])


def test_a_failed_service_is_held():
    result = ready()
    result["services"][0]["run_status"] = "failure"
    assert [item["reason"] for item in to_design(result)["held"]] == ["analysis_failed"]


# --- 종류와 앱의 서버 ---

@pytest.mark.parametrize("role", [None, APP])
def test_an_app_whose_server_is_elsewhere_gets_an_empty_server(role):
    """D-133 A8·A10. 결과의 종류는 `app` 그대로이고 넘길 때만 웹 앱이다."""
    answers = {**({} if role else {"role": "app"}), "app_server": "elsewhere", "db": "postgres"}
    handed = to_design(say(unsure(role=role, entry=sure("App.js"), language=sure("javascript")), **answers))
    profile = handed["profile"]
    assert (profile["kind"], profile["entry"], profile["needs"]["db_engine"], handed["held"]) == ("web_app", "unknown", "postgres", [])
    assert [item["source"] for item in profile["evidence"] if item["field"] == "kind"] == ["rule" if role else "user", "user"]
    assert handed["analysis"]["services"][0]["role"]["value"] == "app" and resources(handed)[:2] == ["instance", "db_instance"]


@pytest.mark.parametrize("role, answers, handed_over", [
    (None, {"role": "app", "app_server": "elsewhere"}, None), (APP, {"app_server": "elsewhere"}, None),
    (None, {"role": "web_app"}, ["node", "express", "backend/App.js", 3000]),      # 웹 서비스면 찾은 값이 만들 서버의 값이다
])
def test_what_was_found_in_an_app_is_not_handed_over_as_the_server(role, answers, handed_over):
    """앱용 빈 서버에는 코드가 없다. 앱의 실행 환경, 프레임워크, 진입 파일, 포트는 넘기지 않고 분석 결과에만 남긴다."""
    names = ["runtime", "framework", "entry", "port"]
    found = {"language": sure("javascript"), "framework": sure("express"), "entry": sure("App.js"), "port": sure(port(effective=3000))}
    handed = to_design(say(unsure(role=role, **found), **answers, db="none"))
    profile = handed["profile"]
    assert [profile[name] for name in names] == (handed_over or ["unknown"] * 4)
    assert [name for name in names if name in [item["field"] for item in profile["evidence"]]] == (names if handed_over else [])
    assert handed["analysis"]["services"][0]["fields"] == found and handed["held"] == []
    assert (build_app(profile, "https://github.com/a/b", "0" * 40, "none")[0] is None) is (handed_over is None)      # 앱 실행(R2)도 붙지 않는다(A8)


@pytest.mark.parametrize("server, reason", [("none", "no_server_needed"), ("subfolder", "server_in_subfolder")])
def test_an_app_without_a_server_to_make_gets_no_design(server, reason):
    handed = to_design(say(unsure(), role="app", app_server=server))
    assert (handed["profile"], [item["reason"] for item in handed["held"]]) == (None, [reason])


@pytest.mark.parametrize("answers", [{"role": "unknown"}, {"role": "app", "app_server": "unknown"}])
def test_the_design_waits_when_the_kind_or_the_server_stays_unknown(answers):
    handed = to_design(say(unsure(), **answers))
    assert (handed["profile"], [item["reason"] for item in handed["held"]]) == (None, ["answered_unknown", "kind_unresolved"])


@pytest.mark.parametrize("role, server, reason", [("worker", None, "worker_not_supported"), ("app", "none", "no_server_needed")])
def test_a_service_with_nothing_to_design_does_not_stop_the_other(role, server, reason):
    """통합 사례 WORKER-01."""
    result = analysis(issues=[], needs=sure("none"), selected=("svc-01", "svc-02"))
    result["services"][1].update(role=sure(role), **({"app_server": sure(server)} if server else {}))
    handed = to_design(result)
    assert (handed["profile"]["project"], handed["held"]) == ("backend", [{"service_id": "svc-02", "reason": reason, "question_id": None}])


@pytest.mark.parametrize("changes, held", [
    ({}, ["problem_unresolved"]), ({"required": False}, []), ({"target": "svc-02"}, []), ({"target": "rel-01"}, []), ({"name": "needs.db"}, []),
])
def test_a_required_problem_that_cannot_be_asked_holds_the_design(changes, held):
    result = ready()
    result["validation"] = [issue(**{"name": "entry", "requires_confirmation": False, "options": [], **changes})]
    handed = to_design(result)
    assert ([item["reason"] for item in handed["held"]], handed["profile"] is None) == (held, bool(held))


# --- 안내 ---

def test_the_notices_of_the_result_are_handed_over():
    result = ready(store(1, "redis", "confirmed"), store(2, "postgres", "confirmed"))
    assert to_design(result)["notices"] == result["notices"] and len(result["notices"]) == 1


def test_what_cpc_can_create_is_what_the_design_allows():
    assert set(CREATED_ENGINES) == DB_ENGINES


# --- 서비스 여럿 ---

def test_several_services_are_handed_over_as_they_are():
    result = analysis(store(1, "redis", "confirmed"), issues=[issue()], selected=("svc-01", "svc-02"))
    handed = to_design(result)
    assert (handed["profile"], handed["analysis"]) == (None, result)
    assert [(item["service_id"], item["reason"]) for item in handed["held"]] == [("svc-01", "question_unanswered"), ("svc-02", "kind_unresolved")]
    assert [item["target_id"] for item in handed["notices"]] == ["svc-01/db-01"]


@pytest.mark.parametrize("engine", ["sqlite", "h2"])
def test_the_answer_reaches_the_design_next_to_a_database_for_development(engine):
    handed = to_design(answered(analysis(store(1, engine, "confirmed")), "postgres"))
    assert (handed["profile"]["needs"]["db"], handed["profile"]["needs"]["db_engine"]) == ("sql", "postgres")
    assert "db_instance" in resources(handed)


@pytest.mark.parametrize("engine", ["oracle", "sqlserver"])
def test_a_large_database_is_handed_over_as_sql_without_an_engine(engine):
    handed = to_design(ready(store(1, engine, "confirmed")))
    assert (handed["profile"]["needs"]["db"], handed["profile"]["needs"]["db_engine"]) == ("sql", "unknown")
    assert [item["code"] for item in handed["notices"]] == ["datastore_provisioning_unsupported"]


# --- 서버만 만드는 실행 방식 ---

def test_no_database_is_handed_over_when_only_a_server_is_made():
    result = ready(store(1, "postgres", "confirmed"))
    usual, only = to_design(result), to_design(result, server_only=True)
    assert usual["profile"]["needs"]["db_engine"] == "postgres"
    assert (only["profile"]["needs"]["db"], only["profile"]["needs"]["db_engine"], only["held"]) == ("unknown", "unknown", [])
    assert "db_instance" not in resources(only)
    assert not [item for item in only["profile"]["evidence"] if item["field"].startswith("needs")]
    assert only["analysis"] == result                                     # 찾은 DB는 분석에 남는다


def test_a_database_question_does_not_hold_a_server_only_design():
    result = analysis(store(1, "mysql"))
    assert to_design(result)["held"] and to_design(result, server_only=True)["held"] == []


def test_a_chosen_database_whose_kind_is_still_open_holds_the_design():
    from test_analysis_questions import picked
    first, chosen, after, made = picked()
    [held] = to_design(made)["held"]
    assert (held["reason"], held["question_id"]) == ("question_unanswered", "svc-01:needs.db")
    unsure_too = put(first, chosen, {"question_id": "svc-01:needs.db", "value": "unknown", "revision": 3}, revision=3, validate=after)
    handed = to_design(unsure_too)
    assert (handed["held"], handed["profile"]["needs"]["db_engine"]) == ([], "unknown")   # 「모르겠음」이면 DB만 뺀다(D-133)
    assert "db_instance" not in resources(handed)
    quiet = put(first, chosen)                                            # 검증기가 종류를 묻는 문제를 주지 않아도 보류한다
    assert [(item["reason"], item["question_id"]) for item in to_design(quiet)["held"]] == [("db_engine_unresolved", None)]
    assert to_design(quiet, server_only=True)["held"] == []


def test_a_conflicting_database_answered_unknown_leaves_only_the_database_out():
    handed = to_design(answered(analysis(clash(1, "postgres", "mysql")), "unknown"))
    assert (handed["held"], handed["profile"]["needs"]["db_engine"]) == ([], "unknown")
    assert "db_instance" not in resources(handed)


@pytest.mark.parametrize("role", ["static_site", "function"])
def test_a_conflicting_database_does_not_hold_what_is_not_a_web_app(role):
    made = say(unsure(clash(1, "postgres", "mysql")), role=role)
    assert to_design(made)["held"] == []


@pytest.mark.parametrize("environment", ["test", "development"])
def test_the_answer_is_not_written_on_a_database_only_for_development(environment):
    kept = {**store(1, "mysql", environments=[environment]), "engine": field("unknown", reason="not_found")}
    handed = to_design(answered(analysis(kept), "postgres"))
    first, new = handed["analysis"]["services"][0]["datastores"]
    assert (first, new["datastore_id"], new["engine"]["value"]) == (kept, "svc-01/db-02", "postgres")
    assert handed["analysis"]["services"][0]["design_datastore"]["value"] == "svc-01/db-02"
    assert (handed["held"], handed["profile"]["needs"]["db_engine"]) == ([], "postgres")


def test_a_needed_database_with_one_candidate_holds_the_design_until_it_is_answered():
    first = analysis(store(1, "mysql"), needs=field("confirmed", "required", ["ev-1"]))
    assert [item["reason"] for item in to_design(first)["held"]] == ["question_unanswered"]
    assert to_design(first, server_only=True)["held"] == []
    first["questions"], first["validation"] = [], []                      # 검증기가 문제를 주지 않아도 DB를 조용히 빼지 않는다
    assert [item["reason"] for item in to_design(first)["held"]] == ["db_engine_unresolved"]


def test_another_kind_than_the_candidate_does_not_settle_a_database_that_was_not_asked_about():
    nameless = {**store(2, "mysql"), "engine": field("unknown", refs=["ev-1"], reason="engine_unresolved")}
    first = analysis(store(1, "mysql"), nameless, needs=field("confirmed", "required", ["ev-1"]))
    handed = to_design(answered(first, "postgres"))
    candidate, kept, new = handed["analysis"]["services"][0]["datastores"]
    assert [candidate, kept] == first["services"][0]["datastores"]            # 후보와 종류를 모르는 DB는 그대로다
    assert (new["datastore_id"], new["engine"]["value"]) == ("svc-01/db-03", "postgres")
    assert [item["path"] for item in handed["profile"]["evidence"] if item["field"] == "needs.db_engine"] == ["(사용자 답)"]
