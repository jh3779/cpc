"""#417 1차 고도화 C-07: 확인 질문과 답을 반영한 다시 계산. 검증기(B-08)가 준비되기 전이라 검증 결과는 만들어 넣는다."""
from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

from server_guard.analysis_questions import AnswerRejected, apply_answers, make_questions
from server_guard.analysis_result import check_analysis, combine, field

DATA = Path(__file__).parent / "data" / "analysis_result"
LABELS = {"none": "필요 없음", "postgres": "PostgreSQL", "mysql": "MySQL", "unknown": "모르겠음"}


def pairs(*values):
    return [{"value": value, "label": LABELS.get(value, value)} for value in values]


def example(name):
    return json.loads((DATA / f"{name}.json").read_text(encoding="utf-8"))


def issue(target="svc-01", name="needs.db", **changes):
    """검증 문제 하나(협의안의 예시 모양)."""
    return {"target_id": target, "field": name, "issue_type": "missing", "reason": "no_db_evidence", "options": pairs(*LABELS), "evidence_refs": [],
            "required": True, "requires_confirmation": True, **changes}


def which(*values, **changes):
    """어느 DB로 설계할지 묻는 문제."""
    return issue(name="design_datastore", issue_type="multiple", reason="multiple_datastores", options=pairs(*values, "unknown"), **changes)


def store(number, engine, status="candidate", ref="ev-1", environments=()):
    sure = status == "confirmed"
    return {"datastore_id": f"svc-01/db-{number:02d}",
            "engine": field("confirmed", engine, [ref]) if sure else field("candidate", candidates=[{"value": engine, "evidence_refs": [ref]}], reason="env_default"),
            "roles": field("unknown", reason="usage_unresolved"), "environments": list(environments), "provisioning_intent": "undecided"}


def analysis(*stores, issues=None, needs=None, selected=("svc-01",)):
    candidates = example("candidates_found")
    results = []
    for number in selected:
        mine = list(stores) if number == "svc-01" else []
        used = [{"evidence_id": "ev-1", "source_id": "src-01", "path": "backend/db.py", "line_start": 1, "line_end": 1, "type": "connection_code", "key": None}]
        results.append({"service_id": number, "run_status": "success", "errors": [], "evidence": used, "fields": {}, "datastores": mine,
                        "needs": {"db": needs or field("unknown", reason="not_found")}, "datastore_scan": "complete"})
        if number == "svc-01":                                           # 유형은 기술 분석이 확정한다
            results[-1]["role"] = field("confirmed", "web_app", ["ev-c141ca7f28d0"])
    result = combine(candidates, {"dependency": results}, analysis_id="analysis-02", sources=[], selected=selected,
                     validation={"run_status": "success", "errors": [], "evidence": [], "validation": [issue()] if issues is None else issues})
    result["questions"] = make_questions(result)
    assert check_analysis(result) == []
    return result


def checked_by(problems, **changed):
    """검증기가 돌려주는 모듈의 결과."""
    return {"run_status": "success", "errors": [], "evidence": [], "validation": problems, **changed}


def put(result, *answers, revision=2, validate=None):
    """검증기를 따로 주지 않으면 처음에 찾은 문제를 그대로 다시 돌려준다."""
    return apply_answers(result, answers, revision=revision, validate=validate or (lambda _: checked_by(result["validation"])))


def answered(result, value, revision=2, name="needs.db"):
    before = copy.deepcopy(result)
    made = put(result, {"question_id": f"svc-01:{name}", "value": value, "revision": revision}, revision=revision)
    assert result == before and check_analysis(made) == []                # 처음 결과는 그대로다
    return made


def engines(result):
    return [(item["datastore_id"], item["engine"]["value"] or item["engine"]["candidates"][0]["value"], item["engine"]["status"])
            for item in result["services"][0]["datastores"]]


def needed(result):
    return result["services"][0]["needs"]["db"]


def design(result):
    chosen = result["services"][0]["design_datastore"]
    return chosen["status"], chosen["value"], chosen["reason"]


def notices(result):
    return [(item["code"], item["target_id"]) for item in result["notices"]]


# --- 질문 ---

def test_the_question_is_the_agreed_example():
    assert analysis()["questions"] == example("questions")


@pytest.mark.parametrize("issues", [
    [], [issue(requires_confirmation=False)], [issue(target="svc-02")], [issue(target="svc-01/db-01")],
    [issue(name="port")], [issue(name="relations")], [issue(name="provisioning_intent")],          # D-133이 허용하지 않은 질문
])
def test_only_what_may_be_asked_becomes_a_question(issues):
    assert analysis(issues=issues)["questions"] == []


@pytest.mark.parametrize("value", ["required", "none"])
def test_what_is_already_settled_is_not_asked(value):
    assert analysis(needs=field("confirmed", value, ["ev-1"]))["questions"] == []


def test_the_same_field_is_asked_once():
    [question] = analysis(issues=[issue(evidence_refs=["ev-1"]), issue(issue_type="weak_evidence", evidence_refs=["ev-1", "ev-c141ca7f28d0"])])["questions"]
    assert (question["issue_type"], question["evidence_refs"]) == ("missing", ["ev-1", "ev-c141ca7f28d0"])


def test_the_service_is_named_when_there_are_several():
    questions = analysis(issues=[issue(), issue(target="svc-02")], selected=("svc-01", "svc-02"))["questions"]
    assert [(item["question_id"], item["target_id"], item["text"]) for item in questions] == [
        ("svc-01:needs.db", "svc-01", "backend 서비스에 DB가 필요한가요?"), ("svc-02:needs.db", "svc-02", "frontend 서비스에 DB가 필요한가요?")]


def test_not_knowing_can_always_be_chosen_and_other_values_are_left_out():
    [question] = analysis(issues=[issue(options=pairs("mysql", "oracle"))])["questions"]
    assert question["options"] == pairs("mysql", "unknown")


# --- 어느 DB로 설계할지 ---

POSTGRES, MYSQL = "svc-01/db-01", "svc-01/db-02"


@pytest.mark.parametrize("first, second, none", [("confirmed", "confirmed", False), ("confirmed", "candidate", False), ("candidate", "candidate", True)])
def test_which_database_is_asked_when_there_are_several(first, second, none):
    """D-133 A15. 확정된 것과 후보를 함께 세고, 확정된 DB가 없을 때만 「필요 없음」을 고를 수 있다."""
    both = [store(1, "postgres", first), store(2, "mysql", second)]
    [question] = analysis(*both, issues=[issue(), which(POSTGRES, MYSQL, "none")])["questions"]      # DB가 필요한지는 함께 묻지 않는다
    assert (question["question_id"], question["text"]) == ("svc-01:design_datastore", "이 서비스를 배포할 때 어느 DB를 쓰나요?")
    assert [option["value"] for option in question["options"]] == [POSTGRES, MYSQL, *(["none"] if none else []), "unknown"]


@pytest.mark.parametrize("other", [
    store(2, "redis", "confirmed"), store(2, "sqlite", "confirmed"), store(2, "h2"), store(2, "mysql", "confirmed", environments=["test"]),
    store(2, "mysql", environments=["development"]),
])
def test_a_database_that_is_not_counted_does_not_raise_the_question(other):
    result = analysis(store(1, "postgres", "confirmed"), other, issues=[which(POSTGRES, MYSQL)], needs=field("confirmed", "required", ["ev-1"]))
    assert (result["questions"], design(result)) == ([], ("confirmed", POSTGRES, None))


def test_a_database_that_is_not_counted_cannot_be_chosen():
    result = analysis(store(1, "postgres", "confirmed"), store(2, "mongodb"), store(3, "mysql", environments=["test"]),
                      issues=[which(POSTGRES, MYSQL, "svc-01/db-03", "svc-02/db-01")])
    assert [option["value"] for option in result["questions"][0]["options"]] == [POSTGRES, MYSQL, "unknown"]
    for value in ("svc-01/db-03", "svc-02/db-01", "svc-01/db-09", "none"):
        with pytest.raises(AnswerRejected, match="invalid_answer"):
            answered(result, value, name="design_datastore")


def test_the_chosen_database_is_the_one_for_the_design():
    first = analysis(store(1, "postgres", "confirmed"), store(2, "mysql", "confirmed"), issues=[which(POSTGRES, MYSQL)], needs=field("confirmed", "required", ["ev-1"]))
    assert (design(first), notices(first)) == (("unknown", None, "multiple_datastores"), [])      # 답하기 전에는 안내하지 않는다
    made = answered(first, POSTGRES, name="design_datastore")
    assert (design(made), notices(made), made["validation"]) == (("confirmed", POSTGRES, None), [("datastore_not_selected", MYSQL)], [])
    assert (engines(made), needed(made)) == (engines(first), needed(first))      # 고르지 않은 DB도 확정 그대로 남는다


def test_choosing_a_candidate_confirms_it():
    first = analysis(store(1, "postgres"), store(2, "mysql"), issues=[which(POSTGRES, MYSQL, "none")])
    made = answered(first, MYSQL, name="design_datastore")
    assert engines(made) == [(POSTGRES, "postgres", "candidate"), (MYSQL, "mysql", "confirmed")]
    assert (needed(made)["value"], design(made)[1], notices(made)) == ("required", MYSQL, [("datastore_not_selected", POSTGRES)])


@pytest.mark.parametrize("value, need, chosen", [
    ("none", ("confirmed", "none"), ("not_applicable", None, None)), ("unknown", ("unknown", None), ("unknown", None, "multiple_datastores")),
])
def test_a_design_without_a_database_keeps_what_was_found(value, need, chosen):
    first = analysis(store(1, "postgres"), store(2, "mysql"), issues=[which(POSTGRES, MYSQL, "none")])
    made = answered(first, value, name="design_datastore")
    assert ((needed(made)["status"], needed(made)["value"]), design(made), engines(made)) == (need, chosen, engines(first))
    assert notices(made) == [("datastore_not_selected", POSTGRES), ("datastore_not_selected", MYSQL)]


# --- CPC가 만들지 못하는 DB와 함께 찾은 DB ---

@pytest.mark.parametrize("status", ["confirmed", "candidate"])
def test_the_only_database_cpc_cannot_create_is_not_asked(status):
    """D-133 A16. 어느 답이든 설계가 같다. 안내만 한다."""
    result = analysis(store(1, "mongodb", status))
    assert (result["questions"], notices(result)) == ([], [("datastore_provisioning_unsupported", POSTGRES)])


def test_a_database_cpc_cannot_create_is_told_once():
    first = analysis(store(1, "postgres", "confirmed"), store(2, "mongodb", "confirmed"), issues=[which(POSTGRES, MYSQL)])
    told = [("datastore_provisioning_unsupported", MYSQL)]
    assert notices(first) == notices(answered(first, POSTGRES, name="design_datastore")) == told
    assert notices(answered(first, MYSQL, name="design_datastore")) == [*told, ("datastore_not_selected", POSTGRES)]


@pytest.mark.parametrize("engine", ["sqlite", "h2"])
def test_an_embedded_database_is_told_only_next_to_another(engine):
    assert notices(analysis(store(1, engine, "confirmed"), store(2, "postgres", "confirmed"))) == [("embedded_database_also_used", POSTGRES)]
    alone = analysis(store(1, engine, "confirmed"))
    assert notices(alone) == notices(answered(alone, "postgres")) == []      # 답으로 적은 DB는 코드에서 함께 찾은 것이 아니다


@pytest.mark.parametrize("engine", ["sqlite", "mongodb", "redis"])
def test_a_database_only_for_development_is_not_told(engine):
    assert notices(analysis(store(1, engine, environments=["test"]), store(2, "postgres", "confirmed"))) == []


# --- 종류와 앱의 서버 ---

KINDS, SERVERS = ("web_app", "static_site", "function", "app"), ("subfolder", "elsewhere", "none")


def validator(result):
    """검증기(B-08)를 흉내 낸다. 종류를 정해야 앱의 서버를, 서버를 둘 웹 앱이어야 DB를 묻는다."""
    problems = []
    for service in (service for service in result["services"] if service["service_id"] in result["selected_service_ids"]):
        number, role, server = service["service_id"], service["role"], service["app_server"]["value"]
        if role["status"] != "confirmed":
            problems.append(issue(number, "role", reason="needs_runtime_check", options=pairs(*KINDS, "worker", "unknown")))
        elif role["value"] == "app" and server is None:
            problems.append(issue(number, "app_server", reason="not_asked", options=pairs(*SERVERS, "unknown")))
        elif (role["value"] == "web_app" or server == "elsewhere") and service["needs"]["db"]["status"] == "unknown":
            problems.append(issue(number))
    return problems


def unsure(*stores, role=None, **fields):
    """종류를 묻는 `backend` 서비스 하나의 결과. 탐색이 낸 후보만 있다."""
    result = analysis(*stores, issues=[])
    service = result["services"][0]
    service["role"] = role or field("candidate", candidates=[{"value": "backend_api", "evidence_refs": ["ev-c141ca7f28d0"]}], reason="needs_runtime_check")
    service["fields"] = fields
    result["validation"] = validator(result)
    result["questions"] = make_questions(result)
    assert check_analysis(result) == []
    return result


def say(first, **answers):
    """종류, 앱의 서버, DB의 답을 한꺼번에 넣는다."""
    names = {"db": "needs.db"}
    before = copy.deepcopy(first)
    made = put(first, *({"question_id": f"svc-01:{names.get(name, name)}", "value": value, "revision": turn}
                        for turn, (name, value) in enumerate(answers.items(), 2)), revision=len(answers) + 1, validate=lambda result: checked_by(validator(result)))
    assert first == before and check_analysis(made) == []
    return made


def waiting(result):
    """아직 답하지 않은 질문."""
    return [item["field"] for item in result["questions"] if item["question_id"] not in [answer["question_id"] for answer in result["answers"]]]


APP = field("confirmed", "app", ["ev-c141ca7f28d0"])


@pytest.mark.parametrize("role", [
    None, field("unknown", reason="no_role_evidence"),
    field("conflict", candidates=[{"value": value, "evidence_refs": ["ev-c141ca7f28d0"]} for value in ("web_app", "app")], reason="x"),
])
def test_the_kind_is_asked_until_it_is_certain(role):
    """D-133 A14. `worker`는 고를 수 없다."""
    [question] = unsure(role=role)["questions"]
    assert (question["question_id"], question["text"]) == ("svc-01:role", "이 프로젝트는 무엇인가요?")
    assert [option["value"] for option in question["options"]] == [*KINDS, "unknown"]


def test_a_kind_that_is_certain_is_not_asked():
    assert analysis(issues=[issue(name="role", options=pairs(*KINDS)), issue(name="app_server", options=pairs(*SERVERS))])["questions"] == []


def test_the_answers_lead_from_one_question_to_the_next():
    first = unsure()
    web = say(first, role="web_app")
    assert (web["services"][0]["role"]["value"], waiting(first), waiting(web)) == ("web_app", ["role"], ["needs.db"])
    assert web["services"][0]["role"]["evidence_refs"] == [web["evidence"][-1]["evidence_id"]]      # 탐색의 후보(`backend_api`)는 이름이 달라 근거로 옮기지 않는다
    both = say(first, role="web_app", db="postgres")
    assert (waiting(both), both["validation"], design(both)[0]) == ([], [], "confirmed")
    assert [(item["question_id"], item["revision"]) for item in both["answers"]] == [("svc-01:role", 2), ("svc-01:needs.db", 3)]


@pytest.mark.parametrize("server, left", [("elsewhere", ["needs.db"]), ("subfolder", []), ("none", []), ("unknown", [])])
@pytest.mark.parametrize("role", [None, APP])
def test_an_app_is_asked_about_its_server_and_stays_an_app(role, server, left):
    first = unsure(role=role)
    made = say(first, **({} if role else {"role": "app"}), app_server=server)
    service = made["services"][0]
    assert (service["role"]["value"], service["app_server"]["value"], waiting(made)) == ("app", None if server == "unknown" else server, left)
    if role:
        assert (waiting(first), service["role"]) == (["app_server"], role)      # 코드로 확정한 종류와 근거는 그대로다


@pytest.mark.parametrize("kind", ["static_site", "function"])
def test_the_other_kinds_ask_nothing_more(kind):
    made = say(unsure(), role=kind)
    assert (waiting(made), made["validation"]) == ([], [])


def test_not_knowing_the_kind_is_not_asked_again_but_holds_the_design():
    """D-133 A1, 통합 사례 ROLE-01."""
    made = say(unsure(), role="unknown")
    [left] = made["validation"]
    assert (left["required"], left["requires_confirmation"], left["options"], make_questions(made)) == (True, False, [], [])
    assert made["services"] == unsure()["services"]


@pytest.mark.parametrize("answers", [
    {"app_server": "elsewhere"}, {"db": "postgres"}, {"role": "web_app", "app_server": "none"}, {"role": "static_site", "db": "postgres"},
    {"role": "app", "app_server": "none", "db": "mysql"}, {"role": "unknown", "db": "mysql"},
])
def test_an_answer_that_no_longer_has_a_question_is_refused(answers):
    """D-133 A12. 화면이 그 답을 지우고 다시 보낸다."""
    with pytest.raises(AnswerRejected, match="unknown_question"):
        say(unsure(), **answers)


def test_the_kind_can_be_changed_or_taken_back():
    first = unsure(store(1, "mysql"))
    assert say(first, role="app", app_server="elsewhere", db="mysql")["services"][0]["datastores"][0]["engine"]["status"] == "confirmed"
    web = say(first, role="web_app")
    assert (web["services"][0]["app_server"]["value"], waiting(web), engines(web)) == (None, ["needs.db"], engines(first))
    assert {**say(first), "revision": 1} == first


def test_the_evidence_of_the_chosen_kind_is_kept():
    role = field("conflict", candidates=[{"value": "web_app", "evidence_refs": ["ev-c141ca7f28d0"]}, {"value": "app", "evidence_refs": ["ev-1"]}], reason="x")
    assert say(unsure(role=role), role="app")["services"][0]["role"]["evidence_refs"][1:] == ["ev-1"]


def test_only_an_answer_about_the_database_tells_what_was_left_out():
    first = unsure(store(1, "mysql"))
    assert (notices(say(first, role="web_app")), notices(say(first, role="web_app", db="none"))) == ([], [("datastore_not_selected", POSTGRES)])


@pytest.mark.parametrize("port, status", [
    (field("unknown", reason="no_start_command"), "not_applicable"), (field("unknown", reason="dev_server_only"), "unknown"),
    (field("candidate", candidates=[{"value": 3000, "evidence_refs": []}], reason="env_default"), "candidate"),
])
def test_a_static_site_without_a_start_command_has_no_port(port, status):
    """통합 사례 PORT-01~03. 사용자가 정적 사이트라고 답했을 때도 같다."""
    assert say(unsure(port=port), role="static_site")["services"][0]["fields"]["port"]["status"] == status
    assert say(unsure(port=port), role="web_app")["services"][0]["fields"]["port"] == port


# --- 답 ---

def test_the_result_after_an_answer_is_the_agreed_example():
    made, wanted = answered(analysis(), "postgres"), example("after_answer")
    assert (made["revision"], made["answers"]) == (wanted["revision"], wanted["answers"])
    assert all(made["services"][0][name] == wanted[name] for name in ("needs", "datastores", "design_datastore"))
    assert wanted["evidence"][0] in made["evidence"]


def test_an_answer_confirms_the_candidate_that_was_found():
    """R05의 모양: redis는 확정, mysql과 sqlite는 후보다."""
    made = answered(analysis(store(1, "mysql"), store(2, "redis", "confirmed"), store(3, "sqlite")), "mysql")
    assert engines(made) == [("svc-01/db-01", "mysql", "confirmed"), ("svc-01/db-02", "redis", "confirmed"), ("svc-01/db-03", "sqlite", "candidate")]
    assert made["services"][0]["datastores"][0]["engine"]["evidence_refs"] == ["ev-e6d906f6d1b8", "ev-1"]
    assert (needed(made)["value"], needed(made)["evidence_refs"]) == ("required", ["ev-e6d906f6d1b8"])


def test_an_engine_that_was_not_found_gets_the_next_number():
    made = answered(analysis(store(1, "mysql"), store(2, "redis", "confirmed")), "postgres")
    assert engines(made) == [("svc-01/db-01", "mysql", "candidate"), ("svc-01/db-02", "redis", "confirmed"), ("svc-01/db-03", "postgres", "confirmed")]


@pytest.mark.parametrize("status", ["confirmed", "candidate"])
def test_no_database_removes_nothing(status):
    """관계가 가리키는 DB의 번호가 사라지지 않는다."""
    made = answered(analysis(store(1, "mysql"), store(2, "redis", status), store(3, "sqlite", status)), "none")
    assert (needed(made)["status"], needed(made)["value"], design(made)) == ("confirmed", "none", ("not_applicable", None, None))
    assert engines(made) == [("svc-01/db-01", "mysql", "candidate"), ("svc-01/db-02", "redis", status), ("svc-01/db-03", "sqlite", status)]
    assert ("datastore_not_selected", "svc-01/db-01") in notices(made) and len(made["notices"]) == 3


def test_not_knowing_changes_nothing_but_is_remembered():
    first = analysis(store(1, "mysql"))
    made = answered(first, "unknown")
    assert (made["services"], made["evidence"], made["questions"]) == (first["services"], first["evidence"], first["questions"])
    [left] = made["validation"]                                           # 더 묻지도, 설계를 막지도 않는다
    assert (left["reason"], left["required"], left["requires_confirmation"], left["options"]) == ("no_db_evidence", False, False, [])
    assert make_questions(made) == []
    assert (made["revision"], made["answers"]) == (2, [{"question_id": "svc-01:needs.db", "value": "unknown", "source": "user", "revision": 2}])


def test_an_answered_problem_is_no_longer_listed():
    first = analysis(issues=[issue(), issue(name="port")])
    assert [item["field"] for item in answered(first, "none")["validation"]] == ["port"]


def test_an_answer_can_be_changed_or_taken_back():
    first = analysis(store(1, "mysql"))
    second = answered(first, "none")
    third = answered(first, "mysql", 3)
    assert (second["revision"], third["revision"], engines(third)) == (2, 3, [("svc-01/db-01", "mysql", "confirmed")])
    back = put(first, revision=4)
    assert {**back, "revision": 1} == first and back["revision"] == 4


def test_the_numbers_are_written_as_they_were_given():
    first = analysis(issues=[issue(), issue(target="svc-02")], selected=("svc-01", "svc-02"))
    third = put(first, {"question_id": "svc-01:needs.db", "value": "none", "revision": 2},
                {"question_id": "svc-02:needs.db", "value": "unknown", "revision": 3}, revision=3)
    assert [(item["question_id"], item["revision"]) for item in third["answers"]] == [("svc-01:needs.db", 2), ("svc-02:needs.db", 3)]


def test_the_source_is_written_here():
    made = put(analysis(), {"question_id": "svc-01:needs.db", "value": "none", "source": "rule", "revision": 2})
    assert made["answers"] == [{"question_id": "svc-01:needs.db", "value": "none", "source": "user", "revision": 2}]


@pytest.mark.parametrize("answers, code", [
    ([{"question_id": "svc-02:needs.db", "value": "none"}], "unknown_question"), ([{"value": "none"}], "unknown_question"),
    ([{"question_id": ["svc-01:needs.db"], "value": "none"}], "unknown_question"),
    ([{"question_id": "svc-01:needs.db", "value": "sqlite"}], "invalid_answer"), ([{"question_id": "svc-01:needs.db"}], "invalid_answer"),
    ([{"question_id": "svc-01:needs.db", "value": "none"}, {"question_id": "svc-01:needs.db", "value": "mysql"}], "duplicate_answer"),
])
def test_an_answer_to_something_else_is_refused(answers, code):
    first = analysis()
    with pytest.raises(AnswerRejected, match=code):
        put(first, *({"revision": 2, **answer} for answer in answers))
    assert first == analysis()


def test_an_answer_does_not_replace_what_the_rules_confirmed():
    result = analysis(store(1, "postgres"))
    result["services"][0]["needs"]["db"] = field("confirmed", "required", ["ev-1"])      # 물은 뒤에 정해졌거나 질문이 잘못 붙은 경우
    with pytest.raises(AnswerRejected, match="already_settled"):
        answered(result, "none")


def test_nothing_can_be_answered_when_nothing_was_asked():
    settled = analysis(needs=field("confirmed", "required", ["ev-1"]))
    with pytest.raises(AnswerRejected, match="unknown_question"):
        answered(settled, "none")


def test_the_number_of_a_question_does_not_depend_on_the_others():
    both = analysis(issues=[issue(target="svc-02"), issue()], selected=("svc-01", "svc-02"))["questions"]
    alone = analysis(issues=[issue()], selected=("svc-01", "svc-02"))["questions"]
    assert [item["question_id"] for item in both] == ["svc-02:needs.db", "svc-01:needs.db"]
    assert [item["question_id"] for item in alone] == ["svc-01:needs.db"]


def test_the_answer_is_the_kind_of_the_database_that_was_not_known():
    nameless = {**store(2, "mysql"), "engine": field("unknown", refs=["ev-1"], reason="engine_unresolved")}
    made = answered(analysis(store(1, "redis"), nameless), "postgres")
    assert engines(made) == [("svc-01/db-01", "redis", "candidate"), ("svc-01/db-02", "postgres", "confirmed")]
    assert made["services"][0]["datastores"][1]["engine"]["evidence_refs"][1:] == ["ev-1"]      # 코드에서 찾은 줄도 남는다


def test_the_answer_is_not_the_database_used_only_in_tests():
    made = answered(analysis(store(1, "mysql", environments=["test"])), "mysql")
    assert (engines(made), design(made)[1]) == ([(POSTGRES, "mysql", "candidate"), (MYSQL, "mysql", "confirmed")], MYSQL)


# --- 답을 넣은 뒤의 검증 ---

NEW_PROOF = {"evidence_id": "ev-new", "source_id": "src-01", "path": "backend/app.py", "line_start": 3, "line_end": 3, "type": "connection_code", "key": None}
SERVICE_ERROR = {"code": "timeout", "target_type": "service", "target_id": "svc-01", "module": "validation", "path": None, "retryable": True}
SOURCE_ERROR = {"code": "timeout", "target_type": "source", "target_id": "src-01", "module": "validation", "path": None, "retryable": True}
NEED = {"question_id": "svc-01:needs.db", "value": "mysql", "revision": 2}


def test_a_failed_check_does_not_take_the_answer():
    first = analysis()
    before = copy.deepcopy(first)
    with pytest.raises(AnswerRejected, match="validation_failed"):
        put(first, NEED, validate=lambda _: checked_by([], run_status="failure", errors=[SERVICE_ERROR]))
    assert first == before


@pytest.mark.parametrize("error", [SERVICE_ERROR, SOURCE_ERROR])
def test_a_partly_failed_check_is_used_and_its_error_is_written(error):
    left = issue(name="port", requires_confirmation=False, options=[], evidence_refs=["ev-new"])
    made = put(analysis(), NEED, validate=lambda _: checked_by([left], run_status="partial_failure", errors=[error], evidence=[NEW_PROOF]))
    service = made["services"][0]
    assert (needed(made)["status"], made["validation"], made["run_status"]) == ("confirmed", [left], "partial_failure")
    assert made["evidence"].count(NEW_PROOF) == 1 and check_analysis(made) == []
    assert (service["errors"], made["errors"], service["run_status"]) == ([], [error], "success")   # 검증 오류는 서비스를 바꾸지 않는다


def test_a_check_cannot_point_at_evidence_it_did_not_give():
    left = issue(name="port", requires_confirmation=False, options=[], evidence_refs=["ev-new"])
    with pytest.raises(ValueError, match="근거다"):
        put(analysis(), NEED, validate=lambda _: checked_by([left]))


def test_only_the_errors_of_the_last_check_are_written():
    turns = []

    def once_unsure(result):
        turns.append(1)
        if len(turns) == 1:
            return checked_by(validator(result), run_status="partial_failure", errors=[SERVICE_ERROR])
        return checked_by(validator(result))

    made = put(unsure(), {"question_id": "svc-01:role", "value": "web_app", "revision": 2},
               {"question_id": "svc-01:needs.db", "value": "none", "revision": 3}, revision=3, validate=once_unsure)
    assert (len(turns), made["errors"], made["services"][0]["errors"], made["run_status"]) == (2, [], [], "success")


@pytest.mark.parametrize("answer", ["postgres", "mysql"])
def test_an_answer_settles_the_database_that_had_two_candidates(answer):
    proofs = [{"value": name, "evidence_refs": [ref]} for name, ref in (("postgres", "ev-1"), ("mysql", "ev-c141ca7f28d0"))]
    both = {**store(1, "postgres"), "engine": field("conflict", candidates=proofs, reason="conflicting_configuration")}
    stores = answered(analysis(both), answer)["services"][0]["datastores"]
    assert [(item["datastore_id"], item["engine"]["value"]) for item in stores] == [("svc-01/db-01", answer)]   # DB가 늘지 않는다
    other = {"postgres": "ev-c141ca7f28d0", "mysql": "ev-1"}[answer]
    assert other not in stores[0]["engine"]["evidence_refs"]             # 다른 DB를 가리키던 근거는 옮기지 않는다


# --- 종류가 충돌한 DB를 골랐거나 그것 하나뿐일 때 (#657 T52·T53) ---

def clash(number, *names):
    proofs = [{"value": name, "evidence_refs": ["ev-1"]} for name in names]
    return {**store(number, names[0]), "engine": field("conflict", candidates=proofs, reason="conflicting_configuration")}


def picked(*others):
    """확정 DB와 충돌 DB 가운데 충돌 DB를 고른다. 검증기는 그 뒤에 종류를 묻는 문제를 돌려준다."""
    first = analysis(store(1, "postgres", "confirmed"), clash(2, *(others or ("mysql", "mongodb"))),
                     issues=[which("svc-01/db-01", "svc-01/db-02")])
    after = lambda _: checked_by([which("svc-01/db-01", "svc-01/db-02"), issue()])
    chosen = {"question_id": "svc-01:design_datastore", "value": "svc-01/db-02", "revision": 2}
    return first, chosen, after, put(first, chosen, validate=after)


def test_the_kind_of_the_chosen_database_is_asked_next():
    made = picked()[3]
    asked = made["questions"][-1]
    assert (asked["question_id"], asked["text"]) == ("svc-01:needs.db", "고른 DB의 종류는 무엇인가요?")
    assert [option["value"] for option in asked["options"]] == ["postgres", "mysql", "unknown"]
    assert design(made)[:2] == ("confirmed", "svc-01/db-02") and engines(made)[1][2] == "conflict"


@pytest.mark.parametrize("value", ["mysql", "postgres"])          # postgres는 이 DB의 후보에 없다
def test_the_second_answer_goes_into_the_chosen_database(value):
    first, chosen, after, _ = picked()
    made = put(first, chosen, {"question_id": "svc-01:needs.db", "value": value, "revision": 3}, revision=3, validate=after)
    assert engines(made) == [(POSTGRES, "postgres", "confirmed"), ("svc-01/db-02", value, "confirmed")]
    assert design(made)[:2] == ("confirmed", "svc-01/db-02")
    assert notices(made) == [("datastore_not_selected", POSTGRES)]        # 두 번 답해도 한 번만 적는다
    assert check_analysis(made) == []


@pytest.mark.parametrize("value", ["postgres", "mysql"])
def test_an_answer_does_not_add_a_database_beside_the_only_clashing_one(value):
    made = answered(analysis(clash(1, "mongodb", "postgres")), value)
    assert engines(made) == [(POSTGRES, value, "confirmed")] and design(made)[:2] == ("confirmed", POSTGRES)


def test_a_clashing_database_without_a_kind_we_can_make_is_not_asked_again():
    first, chosen, after, made = picked("mongodb", "cassandra")
    assert [question["field"] for question in made["questions"]] == ["design_datastore"]


def needing(*stores):
    """DB가 필요한 것은 확정됐고 종류는 확정되지 않았다."""
    return analysis(*stores, needs=field("confirmed", "required", ["ev-1"]))


def test_a_needed_database_with_one_candidate_is_asked():
    first = needing(store(1, "mysql"))
    [question] = first["questions"]
    assert question["text"] == "이 웹 서비스의 DB 종류는 무엇인가요?"
    assert [option["value"] for option in question["options"]] == ["postgres", "mysql", "unknown"]
    made = answered(first, "mysql")
    assert (engines(made), design(made)) == ([(POSTGRES, "mysql", "confirmed")], ("confirmed", POSTGRES, None))


def test_only_the_lines_of_the_chosen_kind_are_kept():
    proofs = [{"value": name, "evidence_refs": [ref]} for name, ref in (("mysql", "ev-1"), ("mongodb", "ev-c141ca7f28d0"))]
    mixed = {**store(1, "mysql"), "engine": field("conflict", candidates=proofs, refs=["ev-1", "ev-c141ca7f28d0"], reason="x")}
    [kept] = answered(analysis(mixed), "mysql")["services"][0]["datastores"]
    assert kept["engine"]["evidence_refs"][1:] == ["ev-1"]


def test_an_answer_without_a_revision_is_refused():
    with pytest.raises(AnswerRejected, match="invalid_answer"):
        put(analysis(), {"question_id": "svc-01:needs.db", "value": "none"})
