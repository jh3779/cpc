"""①~④의 실제 도구, 실제 예산 객체, 공통 실행 함수를 이은 시험(#417 PoC). 모델만 가짜다.

여러 PR의 모듈이 모두 `main`에 있어야 돈다. 하나라도 없으면 건너뛴다. 마지막 PR이 병합되면 저절로 돌기 시작한다."""
from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from server_guard import llm_arm
from server_guard.agent_run import run_agent
from server_guard.poc_agent_tools import analysis_tools, file_tools
from server_guard.poc_arm2 import ENV_DB_DUTY, STACK_DUTY, run_arm2
from server_guard.poc_arm3 import run_arm3
from server_guard.poc_collect import collect
from server_guard.poc_fields import FIELD_NAMES, evidence, field
from server_guard.poc_role_prompts import ROLE_INSTRUCTIONS, compose_instructions
from server_guard.poc_runner import run_arm0, run_arm1, write_record
from test_agent_loop import ask
from test_agent_run import answer, codes, said
from test_llm_budget import USAGE, http_error, lines, server  # noqa: F401
from test_llm_responses import reply

budget_module = pytest.importorskip("server_guard.poc_budget")
detect_build = pytest.importorskip("server_guard.build_rules").detect_build
analyze_env_db = pytest.importorskip("server_guard.db_env").analyze_env_db
analyze_stack = pytest.importorskip("server_guard.stack").analyze_stack
mock = pytest.importorskip("server_guard.agent_run_mock")

CASES = Path(__file__).parent / "data" / "poc" / "cases"
PARTS = {"build": detect_build, "inspect_env": analyze_env_db, "inspect_stack": analyze_stack}
INSTRUCTIONS = {"language": compose_instructions("analyze_stack", STACK_DUTY), "db_env": compose_instructions("analyze_env_db", ENV_DB_DUTY), **ROLE_INSTRUCTIONS}
ALL = [(name, {}) for name in mock.ROLE_TOOLS.values()]
SETTLED = ("confirmed", "not_applicable")


def new_budget(calls=40, tokens=1_000_000, cost=10.0):
    return budget_module.Budget(calls, tokens, cost, 1.0, 2.0)


@pytest.fixture
def setup(tmp_path, server, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "k")
    server.common = {"budget": new_budget(), "model": "m", "synthetic_confirmed": True, "max_calls": 100, "audit_path": str(tmp_path / "a.jsonl")}
    server.audit = tmp_path / "a.jsonl"
    return server


def role_run(server, role, *replies, case="01", **kwargs):
    server.replies = [item if callable(item) else reply(item) for item in replies]
    tools = [analysis_tools(**PARTS)[mock.ROLE_TOOLS[role]], *file_tools()]
    return run_agent(role, **{"instructions": INSTRUCTIONS[role], "fields": mock.ROLE_FIELDS[role], "tools": tools, "service_root": ".",
                              "case_dir": CASES / case, **server.common, **kwargs})


def echo(record):
    """0안의 판정을 그대로 옮겨 답하는 모델."""
    return answer(**{name: item for name, item in record["fields"].items()})


# ---- 0~3안의 같은 조건 ----
@pytest.mark.parametrize("case", ["01", "02", "04", "05"])
def test_every_arm_ends_with_the_rule_values_when_the_agent_adds_nothing(setup, case):
    zero = run_arm0(CASES / case, case_id=case, commit="c", **PARTS)
    setup.replies = [reply(ask(*ALL)), reply(echo(zero))]
    two = run_arm2(CASES / case, case_id=case, commit="c", **setup.common, **PARTS)
    three = {}
    for role, names in mock.ROLE_FIELDS.items():
        three.update(role_run(setup, role, ask((mock.ROLE_TOOLS[role], {})), echo(zero), case=case)["fields"])
    assert two["fields"] == {name: three[name] for name in FIELD_NAMES} and two["run_status"] == "success"
    for name, item in zero["fields"].items():
        assert two["fields"][name]["status"] == item["status"], name
        if item["status"] in SETTLED:
            assert two["fields"][name] == item
        else:
            assert [option for option in item["candidates"] if option["evidence"]] == two["fields"][name]["candidates"], name
    assert two["errors"] == zero["errors"]

    class Silent:
        """1안의 모델. 아무 필드도 답하지 않는다."""

        model, record, call_ids, audit_path = "m", [], [], None

        def json_call(self, prompt, *, strict=False):
            return {"fields": {}}
    one = run_arm1(zero, CASES / case, Silent(), synthetic_case=True)
    assert (one["run_status"], one["stop_reason"], one["errors"]) == ("success", None, zero["errors"])      # 호출이 실패해도 아래 비교는 통과한다
    assert {name: item for name, item in one["fields"].items() if item["status"] in SETTLED} == \
        {name: item for name, item in two["fields"].items() if item["status"] in SETTLED}


@pytest.mark.parametrize("item, status, value, names", [
    (None, "candidate", None, ["python", "rust"]),                                      # 도구가 낸 `go`는 어느 방식에도 남기지 않는다
    (said("confirmed", "c++", [("requirements.txt", 1)]), "candidate", None, ["c++"]), (said("confirmed", "kotlin", [("requirements.txt", 1)]), "confirmed", "kotlin", []),
    (said("confirmed", "go", [("requirements.txt", 1)]), "candidate", None, ["python", "rust"])])
def test_every_arm_takes_the_same_languages(setup, tmp_path, item, status, value, names):
    """도구가 섞인 언어를 후보로 낸 저장소를 0~3안의 실행기와 취합까지 보낸다."""
    root = tmp_path / "case"
    root.mkdir()
    for name, text in {"requirements.txt": "fastapi==0.115.0\n", "main.py": "app = 1\n", "go.mod": "module a\n", "Cargo.toml": "[package]\n"}.items():
        (root / name).write_text(text, encoding="utf-8")
    given = {"language": item} if item else {}

    class Model:
        model, record, call_ids, audit_path = "m", [], [], None

        def json_call(self, prompt, *, strict=False):
            return {"fields": given}
    zero = run_arm0(root, case_id="01", commit="c", **PARTS)
    assert [option["value"] for option in analyze_stack(root)["fields"]["language"]["candidates"]] == ["go", "python", "rust"]
    assert [option["value"] for option in zero["fields"]["language"]["candidates"]] == ["python", "rust"]
    looked = ask(("analyze_stack", {}), ("read_file", {"path": "requirements.txt"}))
    records = [run_arm1(zero, root, Model(), synthetic_case=True)]
    setup.replies = [reply(looked), reply(answer(**given))]
    records.append(run_arm2(root, case_id="01", commit="c", **setup.common, **PARTS))
    setup.replies = [reply(looked), reply(answer(**given)), *[reply(answer())] * 3]
    records.append(run_arm3(root, case_id="01", commit="c", **{**setup.common, "budget": new_budget()}, **PARTS))
    for record in records:
        got = record["fields"]["language"]
        assert (record["run_status"], got["status"], got["value"], [option["value"] for option in got["candidates"]]) == ("success", status, value, names)
        write_record(tmp_path / "out", record)
    assert shown_languages(setup) == [zero["fields"]["language"]] * 2                   # 2안·3안의 모델도 `go`를 뺀 0안의 결과를 본다
    (tmp_path / "answers").mkdir()
    right = {"language": field("candidate", candidates=[{"value": "c++", "evidence": [evidence("requirements.txt", 1)]}])}
    (tmp_path / "answers" / "01.json").write_text(json.dumps({"fields": right}), encoding="utf-8")
    result = collect([tmp_path / "out"], tmp_path / "answers", cases=("01",))
    want = "correct_abstain" if names == ["c++"] else "wrong_confirmed" if value else "missed"
    assert not result["problems"] and [row["fields"]["language"]["outcome"] for row in result["rows"]] == [want] * 3


def shown_languages(server):
    """2안·3안의 모델이 `analyze_stack`에서 받은 언어 필드. 요청마다 앞 대화가 되풀이되므로 답 하나에 한 번만 센다."""
    given = {item["call_id"] + sent["instructions"]: json.loads(item["output"])
             for sent in server.sent for item in sent["input"] if item.get("type") == "function_call_output"}
    return [response["fields"]["language"] for response in given.values() if "language" in response.get("fields", {})]


def test_other_languages_are_dropped_when_the_model_fails(setup, tmp_path):
    for name, text in {"requirements.txt": "fastapi==0.115.0\n", "go.mod": "module a\n"}.items():
        (tmp_path / name).write_text(text, encoding="utf-8")
    setup.replies = [reply(ask(("analyze_stack", {}))), http_error(400)]
    got = run_arm2(tmp_path, case_id="01", commit="c", **setup.common, **PARTS)
    assert got["run_status"] == "partial_failure" and [option["value"] for option in got["fields"]["language"]["candidates"]] == ["python"]


def test_every_arm_confirms_kotlin_from_the_source_file(setup, tmp_path):
    """언어를 알 수 있는 곳이 `.kt` 파일뿐인 저장소. 도구가 후보의 근거로 준 줄이면 1안도 확정할 수 있다."""
    source = tmp_path / "src/main/kotlin/App.kt"
    source.parent.mkdir(parents=True)
    source.write_text("fun main() {}\n", encoding="utf-8")
    (tmp_path / "build.gradle.kts").write_text('plugins { id("my.common") }\n', encoding="utf-8")
    given = {"language": said("confirmed", "kotlin", [("src/main/kotlin/App.kt", 1)])}

    class Model:
        model, record, call_ids, audit_path = "m", [], [], None

        def json_call(self, prompt, *, strict=False):
            return {"fields": given}
    zero = run_arm0(tmp_path, case_id="01", commit="c", **PARTS)
    records = [run_arm1(zero, tmp_path, Model(), synthetic_case=True)]
    setup.replies = [reply(ask(("analyze_stack", {}))), reply(answer(**given))]
    records.append(run_arm2(tmp_path, case_id="01", commit="c", **setup.common, **PARTS))
    setup.replies = [reply(ask(("analyze_stack", {}))), reply(answer(**given)), *[reply(answer())] * 3]
    records.append(run_arm3(tmp_path, case_id="01", commit="c", **{**setup.common, "budget": new_budget()}, **PARTS))
    assert zero["fields"]["language"]["status"] == "candidate"
    assert [(record["fields"]["language"]["status"], record["fields"]["language"]["value"]) for record in records] == [("confirmed", "kotlin")] * 3


STORE = "import psycopg\nimport redis\npsycopg.connect(URL)\nredis.Redis(HOST)\n"
UNNAMED = "from sqlalchemy import create_engine\nengine = create_engine(url)\n"


def declared_only(project_root):
    """의존성 선언만 보는 ③ 도구. 도구가 후보로 둔 DB를 모델이 확정할 때를 보려고 연결 코드의 근거를 뺀다."""
    response = analyze_env_db(project_root)
    options = [{**option, "evidence": [entry for entry in option["evidence"] if entry["path"] == "requirements.txt"]}
               for option in response["fields"]["db_candidates"]["candidates"]]
    response["fields"]["db_candidates"].update(status="candidate", candidates=options, reason="declared_dependency_only")
    return response


@pytest.mark.parametrize("called", [True, False])
@pytest.mark.parametrize("declared, text, given, status, names", [
    (("psycopg", "redis"), STORE, {"postgres": 3, "redis": 4}, "confirmed", ["postgres", "redis"]),
    (("psycopg", "redis"), STORE, {"postgres": 3, "redis": 2}, "candidate", ["postgres", "redis"]),     # 하나라도 불러오기 줄뿐이면 목록 전체가 후보다
    (("psycopg", "redis"), STORE, {"postgres": 1}, "candidate", ["postgres", "redis"]),                 # 도구가 낸 후보를 잃지 않는다
    (("psycopg", "redis"), STORE, {"postgres": 4}, "candidate", ["postgres", "redis"]),                 # 다른 DB의 연결
    (("psycopg", "sqlalchemy"), UNNAMED, {"postgres": 2}, "confirmed", ["postgres"]),                   # 선언한 SQL DB가 하나뿐이다
    (("psycopg", "pymysql", "sqlalchemy"), UNNAMED, {"postgres": 2}, "candidate", ["mysql", "postgres"]),
])
def test_every_arm_confirms_a_database_by_the_same_rule(setup, tmp_path, declared, text, given, status, names, called):
    """확정에는 그 DB의 연결 코드가 든 줄이 있어야 한다. 도구를 부르지 않은 실행도 채운 도구 결과로 같게 본다.
    연결 코드는 1안도 모델에 보내는 `main.py`에 둔다."""
    root = tmp_path / "case"
    root.mkdir()
    (root / "requirements.txt").write_text("".join(f"{name}==1.0\n" for name in declared), encoding="utf-8")
    (root / "main.py").write_text(text, encoding="utf-8")
    item = said("confirmed", None, candidates=[{"value": name, "evidence": [evidence("main.py", line)]} for name, line in given.items()])

    class Model:
        model, record, call_ids, audit_path = "m", [], [], None

        def json_call(self, prompt, *, strict=False):
            return {"fields": {"db_candidates": item}}
    parts = {**PARTS, "inspect_env": declared_only}
    zero = run_arm0(root, case_id="01", commit="c", **parts)
    assert zero["fields"]["db_candidates"]["status"] == "candidate"
    looked = reply(ask(*[("analyze_env_db", {})] * called, ("read_file", {"path": "main.py"})))
    records = [run_arm1(zero, root, Model(), synthetic_case=True)]
    setup.replies = [looked, reply(answer(db_candidates=item))]
    records.append(run_arm2(root, case_id="01", commit="c", **setup.common, **parts))
    setup.replies = [reply(answer()), reply(answer()), looked, reply(answer(db_candidates=item)), reply(answer())]
    records.append(run_arm3(root, case_id="01", commit="c", **{**setup.common, "budget": new_budget()}, **parts))
    for record in records:
        got = record["fields"]["db_candidates"]
        refused = [error.get("field") for error in record["errors"] if error["code"] == "llm_field_rejected"]
        assert status == "confirmed" or got["evidence"][0]["path"] == "main.py"              # 모델의 답을 받아서 낮춘 것이다
        assert (record["run_status"], got["status"], sorted(option["value"] for option in got["candidates"])) == ("success", status, names)
        assert refused == ["db_candidates"] * (status == "candidate")
        assert status == "confirmed" or got["reason"] == zero["fields"]["db_candidates"]["reason"]


@pytest.mark.parametrize("given", [["postgres"], ["postgres", "h2"]])
def test_no_arm_confirms_databases_that_differ_by_environment(setup, tmp_path, given):
    """기본 설정은 postgres, `local` 설정은 h2다. 두 줄 모두 진짜 접속 설정이어도 어느 환경으로 띄우는지 몰라 후보로 둔다."""
    root = tmp_path / "case"
    config = root / "src" / "main" / "resources"
    config.mkdir(parents=True)
    (root / "build.gradle").write_text("dependencies {\n    runtimeOnly 'org.postgresql:postgresql'\n    runtimeOnly 'com.h2database:h2'\n}\n", encoding="utf-8")
    (config / "application.properties").write_text("spring.datasource.url=jdbc:postgresql://db:5432/app\n", encoding="utf-8")
    (config / "application-local.properties").write_text("spring.datasource.url=jdbc:h2:mem:testdb\n", encoding="utf-8")
    lines = {"postgres": evidence("src/main/resources/application.properties", 1), "h2": evidence("src/main/resources/application-local.properties", 1)}
    item = said("confirmed", None, candidates=[{"value": name, "evidence": [lines[name]]} for name in given])

    class Model:
        model, record, call_ids, audit_path = "m", [], [], None

        def json_call(self, prompt, *, strict=False):
            return {"fields": {"db_candidates": item}}
    zero = run_arm0(root, case_id="01", commit="c", **PARTS)
    assert (zero["fields"]["db_candidates"]["status"], zero["fields"]["db_candidates"]["reason"]) == ("candidate", "multiple_datastores")
    looked = reply(ask(("analyze_env_db", {})))
    records = [run_arm1(zero, root, Model(), synthetic_case=True)]
    setup.replies = [looked, reply(answer(db_candidates=item))]
    records.append(run_arm2(root, case_id="01", commit="c", **setup.common, **PARTS))
    setup.replies = [reply(answer()), reply(answer()), looked, reply(answer(db_candidates=item)), reply(answer())]
    records.append(run_arm3(root, case_id="01", commit="c", **{**setup.common, "budget": new_budget()}, **PARTS))
    for record in records:
        got = record["fields"]["db_candidates"]
        assert (got["status"], got["reason"], sorted(option["value"] for option in got["candidates"])) == ("candidate", "multiple_datastores", ["h2", "postgres"])
        assert [error.get("field") for error in record["errors"] if error["code"] == "llm_field_rejected"] == ["db_candidates"]


def test_a_config_file_that_cannot_be_parsed_does_not_stop_any_arm(setup, tmp_path):
    """DB의 근거로 댄 INI를 해석하지 못해도 세 방식 모두 DB만 후보로 두고 다른 필드와 호출 기록을 남긴다. 1안은 규칙이 근거로 든 파일만 모델에 보낸다."""
    root = tmp_path / "case"
    root.mkdir()
    (root / "requirements.txt").write_text("fastapi==1.0\n", encoding="utf-8")
    (root / "Dockerfile").write_text("FROM python:3.12\nCOPY . .\nRUN pip install -r requirements.txt\n", encoding="utf-8")
    (root / "settings.ini").write_text("[cache]\nurl = redis://cache:6379/0\n[other]\nflag\n    more\n", encoding="utf-8")
    proof = [evidence("settings.ini", 2)]
    options = [{"value": "redis", "evidence": proof}]
    ruled = {"env_names": field("unknown", reason="no_signal"), "db_candidates": field("candidate", candidates=options, evidence=proof, reason="weak")}
    parts = {**PARTS, "inspect_env": lambda _: {"fields": ruled, "errors": []}}
    item = said("confirmed", None, [("settings.ini", 2)], options)

    class Model:
        model, record, call_ids, audit_path = "m", [], [], None

        def json_call(self, prompt, *, strict=False):
            assert "=== settings.ini ===" in prompt
            return {"fields": {"db_candidates": item}}
    zero = run_arm0(root, case_id="01", commit="c", **parts)
    records = [run_arm1(zero, root, Model(), synthetic_case=True)]
    looked = reply(ask(("analyze_env_db", {})))
    setup.replies = [looked, reply(answer(db_candidates=item))]
    records.append(run_arm2(root, case_id="01", commit="c", **setup.common, **parts))
    setup.replies = [reply(answer()), reply(answer()), looked, reply(answer(db_candidates=item)), reply(answer())]
    records.append(run_arm3(root, case_id="01", commit="c", **{**setup.common, "budget": new_budget()}, **parts))
    for record in records:
        assert (record["run_status"], record["fields"]["db_candidates"]) == ("success", ruled["db_candidates"])
        assert [error.get("field") for error in record["errors"] if error["code"] == "llm_field_rejected"] == ["db_candidates"]
        assert record["fields"]["build_tool"] == zero["fields"]["build_tool"] and zero["fields"]["build_tool"]["status"] == "confirmed"
    assert [record["usage"]["calls"] for record in records[1:]] == [2, 5]


# ---- 모의 응답(#517)과 실제 함수 ----
FIRST = {role: ask((tool, {})) for role, tool in mock.ROLE_TOOLS.items()}
SCENES = {
    "success": ([answer()], {}), "llm_error": ([http_error(400)], {}), "invalid_answer": ([{"role": "assistant", "content": "[]"}], {}),
    "calls_limit": ([], {"budget": (4, 1_000_000, 10.0)}), "tokens_limit": ([], {"budget": (40, 40, 10.0)}), "cost_limit": ([], {"budget": (40, 1_000_000, 0.00004)}),
    "call_cap": ([], {"max_calls": 1}), "start_rejected": ([], {"max_calls": None}), "llm_error_first": (None, {}),
    "repeated_calls": ([ask(*[("read_file", {"path": "requirements.txt"})] * 6), ask(("list_files", {})), ask(("list_files", {}))], {}),
}


@pytest.mark.parametrize("role", list(mock.ROLE_FIELDS))
@pytest.mark.parametrize("scene", list(SCENES))
def test_the_real_function_stops_like_the_mock(setup, role, scene):
    replies, change = SCENES[scene]
    if "budget" in change:
        change = {"budget": new_budget(*change["budget"])}
    got = role_run(setup, role, *([http_error(400)] if replies is None else [FIRST[role], *replies]), **change)
    want = mock.mock_run_agent(role, scene)
    assert set(got) == set(want) and set(got["usage"]) == set(want["usage"]) and set(got["fields"]) == set(want["fields"])
    assert got["stop_reason"] == want["stop_reason"]
    assert [item for item in got["errors"] if item["code"] not in ("invalid_arguments",)] == want["errors"]
    if scene != "success":
        left = any(item["status"] != "unknown" for item in got["fields"].values())
        assert got["run_status"] == ("partial_failure" if left else "failure")
    for name in ("tool_calls", "tool_calls_rejected"):
        assert got["usage"][name] == want["usage"][name]
    assert set(got["llm_calls"][0] if got["llm_calls"] else ()) == set(want["llm_calls"][0] if want["llm_calls"] else ())


# ---- 예산 ----
def test_one_role_out_of_budget_does_not_stop_the_others(setup):
    budget = new_budget(calls=8)                                             # 역할마다 2회
    first = role_run(setup, "language", FIRST["language"], ask(("list_files", {})), answer(), budget=budget)
    second = role_run(setup, "entrypoint", FIRST["entrypoint"], answer(), budget=budget)
    assert (first["stop_reason"], first["usage"]["calls"]) == ("calls", 2)
    assert (second["stop_reason"], second["usage"]["calls"]) == (None, 2)
    assert budget.summary()["calls"] == 4


def test_a_retry_is_paid_once_per_request(setup):
    budget = new_budget()
    got = role_run(setup, "language", http_error(503), FIRST["language"], answer(), budget=budget)
    summary = budget.summary()["by_role"]["language"]
    assert (summary["calls"], summary["unmeasured_calls"], summary["input_tokens"]) == (3, 1, 2 * USAGE["prompt_tokens"])
    assert (got["usage"]["calls"], got["usage"]["unmeasured_calls"], got["usage"]["cost_usd"]) == (3, 1, None)
    rows = lines(setup.audit)
    assert len([row for row in rows if row["status"] == "reserved"]) == 3 and len(rows) == 6


def test_the_cost_of_a_role_is_only_its_own(setup):
    budget = new_budget()
    each = (USAGE["prompt_tokens"] * 1.0 + USAGE["completion_tokens"] * 2.0) / 1_000_000
    for role in mock.ROLE_FIELDS:
        got = role_run(setup, role, FIRST[role], answer(), budget=budget)
        assert got["usage"]["cost_usd"] == pytest.approx(2 * each)
    assert budget.summary()["cost_usd"] == pytest.approx(8 * each)


@pytest.mark.parametrize("calls, sent", [(8, 8), (40, 40)])
def test_roles_that_run_together_never_pass_the_case_budget(setup, monkeypatch, calls, sent):
    """모델이 끝없이 새 도구를 부르려 해도 네 역할의 요청을 합쳐 사례 예산을 넘지 않는다."""
    count = []

    def open_(req, timeout=0):
        count.append(1)
        return reply(ask(("list_files", {})))()
    monkeypatch.setattr(llm_arm, "_open", open_)
    budget = new_budget(calls=calls)
    with ThreadPoolExecutor(4) as pool:
        runs = list(pool.map(lambda role: role_run(setup, role, budget=budget), mock.ROLE_FIELDS))
    assert len(count) == budget.summary()["calls"] == sum(run["usage"]["calls"] for run in runs) <= sent
    assert all(run["usage"]["calls"] <= calls // 4 and run["stop_reason"] in ("calls", "error") for run in runs)
    assert all(run["usage"]["tool_calls"] <= 5 for run in runs)
    ids = [call["call_id"] for run in runs for call in run["llm_calls"]]
    assert len(set(ids)) == len(ids) and all(call["role"] == run["role"] for run in runs for call in run["llm_calls"])


def test_two_cases_share_the_approved_cap_but_not_the_budget(setup):
    common = {**setup.common, "max_calls": 3}
    for case, stop, seen in (("01", None, []), ("04", "calls", ["llm_call_cap"])):
        setup.replies = [reply(ask(*ALL)), reply(answer())]
        record = run_arm2(CASES / case, case_id=case, commit="c", **{**common, "budget": new_budget()}, **PARTS)
        assert (record["stop_reason"], [code for code in codes(record) if code.startswith("llm_call")]) == (stop, seen)


# ---- 상태의 구분 ----
def test_not_found_not_needed_and_failed_are_told_apart(setup):
    setup.replies = [reply(ask(*ALL)), reply(answer(build_command=said("unknown"), version=said("unknown"), db_candidates=said("unknown")))]
    done = run_arm2(CASES / "01", case_id="01", commit="c", **setup.common, **PARTS)
    assert done["fields"]["build_command"]["status"] == "not_applicable" and done["fields"]["db_candidates"]["status"] == "unknown"
    assert done["fields"]["version"]["status"] == "candidate" and done["fields"]["version"]["candidates"]      # 모델이 모른다고 해도 도구의 후보는 남는다
    assert done["fields"]["db_candidates"]["reason"] != "agent_failed" and done["run_status"] == "success"
    setup.replies = [http_error(400)]
    failed = run_arm2(CASES / "01", case_id="01", commit="c", **setup.common, **PARTS)
    assert {item["reason"] for item in failed["fields"].values()} == {"agent_failed"} and failed["run_status"] == "failure"
