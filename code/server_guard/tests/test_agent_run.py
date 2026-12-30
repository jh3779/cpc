"""2안·3안의 공통 실행 함수(#417 PoC). 서버는 가짜이고 네트워크로 보내지 않는다. 저장소와 값은 지어낸 것이다."""
from __future__ import annotations

import json

import pytest

from server_guard import agent_run
from server_guard.agent_loop import Tool
from server_guard.agent_run import run_agent
from server_guard.poc_fields import evidence, field
from test_agent_loop import LIST, READ, ask
from test_llm_budget import USAGE, http_error, lines, server  # noqa: F401
from test_llm_responses import reply

NAMES = ("build_tool", "build_command", "start_command")
START = {"argv": ["node", "server.js"], "condition": "docker"}
SEARCH = {**LIST, "name": "search_files"}
analyze = ("analyze_build_run", {})
TOOLED = {"build_tool": field("confirmed", "npm", [evidence("Dockerfile", 2)]),
          "build_command": field("unknown", reason="no_build_command"),
          "start_command": field("candidate", candidates=[{**START, "evidence": [evidence("Dockerfile", 4)]}], evidence=[evidence("Dockerfile", 4)],
                                 reason="shell_variable")}


class Budget:
    """`poc_budget.Budget`(#509)의 자리. 토큰 하나에 0.01달러다."""

    def __init__(self, limit=99, reason="calls"):
        self.limit, self.reason, self.calls, self.cost, self.roles = limit, reason, 0, 0.0, []

    def for_role(self, name):
        self.roles.append(name)
        return self

    def reserve(self):
        if self.calls >= self.limit:
            raise type("BudgetExceeded", (Exception,), {"reason": self.reason})()
        self.calls += 1

    def record(self, usage):
        self.cost += 0 if usage is None else 0.01 * sum(usage.values())

    def summary(self):
        return {"cost_usd": self.cost + len(self.roles), "by_role": {name: {"cost_usd": self.cost} for name in self.roles}}


@pytest.fixture
def run(tmp_path, server, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "k")
    (tmp_path / "case" / "svc").mkdir(parents=True)

    def go(*replies, role="build_run", fields=NAMES, tooled=TOOLED, errors=(), files=None, **kwargs):
        server.replies = [item if callable(item) else reply(item) for item in replies]
        answered = {"run_status": "partial_failure" if errors else "success", "fields": tooled, "errors": list(errors)}
        shown = {"read_file": {"path": "a.js", "line_start": 1, "line_end": 9}, "search_files": {"matches": [{"path": "b.js", "line": 7, "text": "x"}]},
                 "list_files": {"files": ["web/yarn.lock", "c.js"], "skipped_dirs": []}, **(files or {})}

        def file_tool(name):
            return lambda root, **_: {"run_status": "success", "data": shown[name], "errors": []}

        tools = [Tool({**LIST, "name": "analyze_build_run"}, lambda root: answered, analysis=True),
                 *(Tool(spec, file_tool(spec["name"])) for spec in (READ, LIST, SEARCH))]
        given = {"instructions": "지시문", "fields": fields, "tools": tools, "service_root": "svc", "case_dir": tmp_path / "case",
                 "budget": Budget(), "model": "m", "synthetic_confirmed": True, "max_calls": 50, "audit_path": str(tmp_path / "a.jsonl")}
        return run_agent(role, **{**given, **kwargs})
    go.path, go.server = tmp_path, server
    return go


def answer(**fields):
    return {"role": "assistant", "content": json.dumps({"fields": fields}, ensure_ascii=False)}


def said(status, value=None, proof=(), candidates=()):
    return {"status": status, "value": value, "candidates": list(candidates), "evidence": [evidence(*item) for item in proof]}


def codes(result):
    return [item["code"] for item in result["errors"]]


def judge(run, name, item, *calls, **kwargs):
    """도구들을 부른 뒤 필드 하나를 답했을 때의 판정."""
    calls = calls or (analyze, ("read_file", {"path": "a.js"}), ("search_files", {}), ("list_files", {}))
    return run(ask(*calls), answer(**{name: item}), fields=(name,), **kwargs)["fields"][name]


# ---- 끝까지 답한 실행 ----
def test_a_finished_run_has_the_agreed_shape(run):
    result = run(ask(analyze), ask(("read_file", {"path": "a.js"})), answer(build_command=said("confirmed", "npm run build", [("a.js", 3)])))
    assert list(result) == ["role", "run_status", "stop_reason", "errors", "fields", "usage", "llm_calls", "tool_log", "modules", "elapsed_ms"]
    assert (result["role"], result["run_status"], result["stop_reason"], result["errors"]) == ("build_run", "success", None, [])
    assert list(result["fields"]) == list(NAMES)
    assert result["fields"]["build_command"] == field("confirmed", "npm run build", [evidence("a.js", 3)])
    assert result["usage"] == {"calls": 3, "input_tokens": 30, "output_tokens": 15, "cost_usd": pytest.approx(0.45), "unmeasured_calls": 0,
                               "unreadable_audit_lines": 0, "tool_calls": 1, "tool_calls_rejected": 0}
    assert result["tool_log"] == [{"tool": "analyze_build_run", "code": None}, {"tool": "read_file", "code": None}]
    assert [(call["role"], call["status"], call["billed"], call["usage"]) for call in result["llm_calls"]] == [("build_run", "ok", True, USAGE)] * 3
    assert not {"prompt", "output"} & set(result["llm_calls"][0])
    assert {row["role"] for row in lines(run.path / "a.jsonl") if row["status"] == "reserved"} == {"build_run"}
    json.dumps(result, allow_nan=False)


def _spent(result):
    return {row["module"]: row["calls"] for row in result["modules"]}


def test_the_time_of_each_tool_and_of_the_model_is_kept(run):
    result = run(ask(analyze), ask(("read_file", {"path": "a.js"}), ("read_file", {"path": "a.js"})), answer())
    assert _spent(result) == {"llm": 3, "analyze_build_run": 1, "read_file": 2}
    assert all(row["role"] == "build_run" and row["elapsed_ms"] >= 0 and row["cpu_ms"] >= 0 for row in result["modules"])
    assert all(type(call["elapsed_ms"]) is int for call in result["llm_calls"])


def test_a_refused_tool_takes_no_time_and_a_tool_the_code_ran_does(run):
    assert _spent(run(ask(("analyze_build_run", {"nope": 1})), answer())) == {"llm": 2, "analyze_build_run": 1}      # 코드가 대신 실행한 한 번
    assert _spent(run(ask(("no_such_tool", {})), http_error(400))) == {"llm": 2}                                       # 실패한 요청도 기다린 시간이 있다


def test_the_whole_case_agent_has_no_role(run):
    budget = Budget()
    result = run(ask(analyze), answer(), role=None, budget=budget)
    assert (result["role"], budget.roles, result["llm_calls"][0]["role"]) == (None, [], None)


@pytest.mark.parametrize("role, limit", [(None, 20), ("build_run", 5)])
def test_file_calls_are_limited_per_arm(run, role, limit):
    read = ("read_file", {"path": "a.js"})
    result = run(ask(analyze, *[read] * (limit + 1)), answer(), role=role)
    assert (result["usage"]["tool_calls"], result["usage"]["tool_calls_rejected"], result["run_status"]) == (limit, 1, "success")
    assert codes(result) == ["call_limit_reached"]


def test_tool_errors_do_not_change_the_run_status(run):
    result = run(ask(analyze), answer(), errors=[{"code": "parse_error", "path": "package.json"}])
    assert result["run_status"] == "success"
    assert result["errors"] == [{"code": "parse_error", "path": "package.json", "role": "build_run"}]


# ---- 답 검사 ----
@pytest.mark.parametrize("item", [None, said("unknown"), said("confirmed", "yarn", [("Dockerfile", 2)]), said("candidate", None, [("Dockerfile", 2)], [{"value": "yarn"}])])
def test_a_value_the_tool_confirmed_is_not_changed(run, item):
    result = run(ask(analyze), answer(**({} if item is None else {"build_tool": item})))
    assert result["fields"]["build_tool"] == TOOLED["build_tool"] and result["errors"] == []


@pytest.mark.parametrize("item, rejected", [(None, False), (said("unknown"), False), (said("confirmed", "node server.js", [("Dockerfile", 4)]), True)],
                         ids=["left_out", "unknown", "refused"])
def test_the_tool_candidates_stay_when_the_agent_gives_nothing_usable(run, item, rejected):
    result = run(ask(analyze), answer(**({} if item is None else {"start_command": item})))
    assert result["fields"]["build_command"] == TOOLED["build_command"]        # 도구도 모르면 `unknown`이고 도구가 적은 이유를 옮긴다
    assert result["fields"]["start_command"] == TOOLED["start_command"]
    assert codes(result) == ["llm_field_rejected"] * rejected


def test_a_field_neither_the_tool_nor_the_agent_answered_is_unknown(run):
    assert run(ask(analyze), answer(), tooled={})["fields"] == {name: field("unknown") for name in NAMES}


def test_a_field_of_another_role_is_not_taken(run):
    result = run(ask(analyze), answer(port=said("confirmed", 80, [("Dockerfile", 2)])))
    assert "port" not in result["fields"] and result["errors"] == [{"code": "llm_field_rejected", "role": "build_run"}]


@pytest.mark.parametrize("option", [{"value": START}, START])
def test_start_command_candidates_are_stored_in_one_shape(run, option):
    proof = [evidence("Dockerfile", 4)]
    got = judge(run, "start_command", said("candidate", None, [("Dockerfile", 4)], [{**option, "evidence": proof}]))
    assert got == field("candidate", candidates=[{**START, "evidence": proof}], evidence=proof, reason="shell_variable")


def test_raising_a_candidate_drops_the_old_reason(run):
    assert judge(run, "start_command", said("confirmed", START, [("Dockerfile", 4)])) == field("confirmed", START, [evidence("Dockerfile", 4)])


@pytest.mark.parametrize("proof, ok", [
    ([("Dockerfile", 2)], True), ([("a.js", 1, 9)], True), ([("b.js", 7)], True), ([("web/yarn.lock", 1)], False),
    ([("a.js", 9, 10)], False), ([("a.js", 10)], False), ([("b.js", 6)], False), ([("web/yarn.lock", 2)], False), ([("c.js", 1)], False),
    ([("Dockerfile", 3)], False), ([("a.js", 3, 2)], False), ([("a.js", 0)], False), ([("a.js", 1, 10**18)], False), ([], False)])
def test_only_lines_that_were_shown_count_as_evidence(run, proof, ok):
    got = judge(run, "build_command", said("confirmed", "make", proof), tooled=TOOLED | {"build_command": field(
        "candidate", candidates=[{"value": "x", "evidence": [evidence("Dockerfile", 2)]}])})
    assert (got["status"] == "confirmed") is ok


@pytest.mark.parametrize("name, value, ok", [("build_tool", "yarn", True), ("build_tool", "npm", False), ("build_command", "yarn build", False), ("port", 3000, False)])
@pytest.mark.parametrize("known", ["listed", "tool"])
def test_a_lock_file_that_exists_only_proves_its_own_tool(run, name, value, ok, known):
    proof, tooled = [("web/yarn.lock", 1)], {name: field("unknown")}
    if known == "tool":                                                        # 분석 도구가 잠금 파일을 근거로 댄 후보
        tooled = {name: field("candidate", candidates=[{"value": value, "evidence": [evidence(*proof[0])]}], evidence=[evidence(*proof[0])])}
    calls = (analyze,) if known == "tool" else (analyze, ("list_files", {}))
    for item in (said("confirmed", value, proof), said("candidate", None, proof, [{"value": value}])):
        got = judge(run, name, item, *calls, tooled=tooled)
        assert (got["status"], bool(got["evidence"])) == (item["status"], True) if ok else got == tooled[name]
    assert judge(run, name, said("not_applicable", None, proof), *calls, tooled=tooled) == tooled[name]


def test_a_lock_file_line_that_was_read_is_ordinary_evidence(run):
    files = {"read_file": {"path": "web/yarn.lock", "line_start": 1, "line_end": 9}}
    item = said("confirmed", "yarn build", [("web/yarn.lock", 1)])
    assert judge(run, "build_command", item, ("read_file", {"path": "web/yarn.lock"}), files=files)["status"] == "confirmed"


def test_candidates_for_the_tool_each_need_their_own_lock_file(run):
    files = {"list_files": {"files": ["yarn.lock", "package-lock.json"], "skipped_dirs": []}}
    item = said("candidate", None, [("yarn.lock", 1), ("package-lock.json", 1)], [{"value": "yarn"}, {"value": "npm"}, {"value": "pnpm"}])
    got = judge(run, "build_tool", item, ("list_files", {}), files=files, tooled={})
    assert got["candidates"] == [{"value": "yarn", "evidence": [evidence("yarn.lock", 1)]}, {"value": "npm", "evidence": [evidence("package-lock.json", 1)]}]
    assert got["evidence"] == [evidence("yarn.lock", 1), evidence("package-lock.json", 1)]


@pytest.mark.parametrize("proof", ["a.js", [None], [{"path": ["a.js"]}], [{"path": "a.js"}], [{"path": "a.js", "line_start": True, "line_end": True}]])
def test_broken_evidence_is_not_accepted(run, proof):
    assert judge(run, "build_command", {"status": "confirmed", "value": "make", "evidence": proof})["status"] == "unknown"


def test_a_file_that_was_not_read_is_not_evidence(run):
    assert judge(run, "build_command", said("confirmed", "make", [("a.js", 1)]), analyze)["status"] == "unknown"


def test_candidates_lose_only_the_ones_that_fail(run):
    good = {"value": "npm run build", "evidence": [evidence("a.js", 2)]}
    options = [good, {"value": "make", "evidence": [evidence("a.js", 99)]}, {"value": 3, "evidence": [evidence("a.js", 2)]}, "x"]
    got = judge(run, "build_command", {"status": "candidate", "candidates": options})
    assert got == field("candidate", candidates=[good], evidence=good["evidence"])
    assert judge(run, "build_command", {"status": "candidate", "candidates": options[1:]})["status"] == "unknown"


@pytest.mark.parametrize("name, value, ok", [
    ("port", 80, True), ("port", "80", False), ("port", True, False), ("port", 0, False), ("is_server", "true", False), ("is_server", False, True),
    ("env_names", ["PORT"], True), ("env_names", "PORT", False), ("env_names", ["PORT", 1], False), ("version", "3.12", True), ("version", None, False),
    ("entry", "/srv/app.js", False), ("entry", "src/app.js", True), ("build_command", "cat ~/x", False), ("language", "AKIA" + "Q" * 16, False),
    ("language", "java", True), ("language", "kotlin", True), ("language", "go", False),
    ("language", "Kotlin", False), ("language", "C++", False), ("language", "Rust", False), ("language", "cpp", False),
    ("start_command", START | {"argv": ["node", "/app/server.js"]}, True), ("start_command", START | {"argv": ["node", "/Users/me/server.js"]}, False),
    ("start_command", ["node"], False), ("start_command", START | {"argv": []}, False)])
def test_values_must_have_the_right_shape_and_no_local_path(run, name, value, ok):
    assert (judge(run, name, said("confirmed", value, [("a.js", 1)]))["status"] == "confirmed") is ok


@pytest.mark.parametrize("value", ["c++", "rust"])
def test_a_candidate_only_language_is_never_confirmed(run, value):
    """확정으로 답해도 버리지 않고 후보로 낮춘다. 근거가 없으면 받지 않는다."""
    got = judge(run, "language", said("confirmed", value, [("a.js", 1)]), tooled={})
    assert (got["status"], [option["value"] for option in got["candidates"]]) == ("candidate", [value])
    assert judge(run, "language", said("confirmed", value), tooled={})["status"] == "unknown"


def test_kotlin_the_tool_only_offered_can_be_confirmed(run):
    """도구는 `java`와 `kotlin`을 후보로만 낸다. 모델은 근거를 들어 그중 하나로 확정할 수 있다."""
    options = [{"value": name, "evidence": [evidence("a.js", 1)]} for name in ("java", "kotlin")]
    tooled = {"language": field("candidate", candidates=options, evidence=[evidence("a.js", 1)], reason="kotlin_present")}
    given = options + [{"value": name, "evidence": [evidence("a.js", 1)]} for name in ("go", "c++")]
    got = judge(run, "language", {"status": "candidate", "candidates": given}, tooled=tooled)
    assert (got["status"], [option["value"] for option in got["candidates"]]) == ("candidate", ["java", "kotlin", "c++"])
    got = judge(run, "language", said("confirmed", "kotlin", [("a.js", 1)]), tooled=tooled)
    assert (got["status"], got["value"]) == ("confirmed", "kotlin")


def test_the_case_folder_is_never_in_a_new_value(run):
    value = START | {"argv": ["node", f"--dir={(run.path / 'case').resolve()}/svc"]}
    assert judge(run, "start_command", said("confirmed", value, [("a.js", 1)])) == TOOLED["start_command"]


@pytest.mark.parametrize("argument, taken", [("{case}-old/boot.js", True), ("/srv{case}/boot.js", True), ("{case}/boot.js", False), ("{case}", False),
                                             ("file://localhost{case}/boot.js", False), ("file://localhost{case}-old/boot.js", True),
                                             ("file://local%68ost{case}/boot.js", False), ("file://local%68ost{case}-old/boot.js", True)])
def test_a_folder_whose_name_only_continues_the_case_folder_is_another_folder(run, argument, taken):
    """1안과 같은 기준이다. 자세한 경우는 `test_poc_runner.py`가 본다."""
    value = START | {"argv": ["run", argument.format(case=(run.path / "case").resolve())]}
    got = judge(run, "start_command", said("confirmed", value, [("a.js", 1)]), tooled={})
    assert (got["status"] == "confirmed") is taken


def test_a_path_the_tool_gave_is_kept(run):
    value = START | {"argv": ["node", "/home/node/server.js", str(run.path / "case")]}
    tooled = {"start_command": field("candidate", candidates=[{**value, "evidence": [evidence("Dockerfile", 4)]}])}
    assert judge(run, "start_command", said("confirmed", value, [("Dockerfile", 4)]), tooled=tooled)["value"] == value
    assert judge(run, "start_command", said("confirmed", value, [("a.js", 1)])) == TOOLED["start_command"]      # 에이전트가 새로 낸 값


CONNECTED = "const { Client } = require('pg');\nconst { createClient } = require('redis');\nconst db = new Client();\nconst cache = createClient();\n"


@pytest.mark.parametrize("status", ["confirmed", "candidate"])
def test_databases_are_kept_in_candidates(run, status):
    (run.path / "case" / "svc" / "a.js").write_text(CONNECTED, encoding="utf-8")
    options = [{"value": "postgres", "evidence": [evidence("a.js", 3)]}]
    assert judge(run, "db_candidates", said(status, None, [("a.js", 3)], options)) == field(status, candidates=options, evidence=[evidence("a.js", 3)])


@pytest.mark.parametrize("role", [None, "env_db"])
def test_a_config_file_that_cannot_be_parsed_does_not_lose_the_other_fields(run, role):
    """DB의 근거로 댄 파일을 해석하지 못해도 DB만 후보로 내려가고, 다른 필드와 호출 기록은 남는다."""
    (run.path / "case" / "svc" / "a.ini").write_text("[cache]\nurl = redis://cache:6379/0\n[other]\nflag\n    more\n", encoding="utf-8")
    options = [{"value": "redis", "evidence": [evidence("a.ini", 2)]}]
    result = run(ask(analyze, ("read_file", {"path": "a.ini"})), answer(db_candidates=said("confirmed", None, [("a.ini", 2)], options)), role=role,
                 fields=("build_tool", "db_candidates"), files={"read_file": {"path": "a.ini", "line_start": 1, "line_end": 5}})
    assert result["fields"] == {"build_tool": TOOLED["build_tool"], "db_candidates": field("candidate", candidates=options, evidence=[evidence("a.ini", 2)])}
    assert (result["run_status"], codes(result), len(result["llm_calls"])) == ("success", ["llm_field_rejected"], 2)


def test_confirmed_databases_written_as_a_value_are_moved_to_candidates(run):
    (run.path / "case" / "svc" / "a.js").write_text(CONNECTED, encoding="utf-8")
    proof = [evidence("a.js", 3, 4)]
    got = judge(run, "db_candidates", said("confirmed", ["postgres", "redis"], [("a.js", 3, 4)]))
    assert got == field("confirmed", candidates=[{"value": name, "evidence": proof} for name in ("postgres", "redis")], evidence=proof)
    assert judge(run, "db_candidates", said("confirmed", "postgres", [("a.js", 1)]))["status"] == "unknown"     # 목록이 아니다
    assert judge(run, "db_candidates", said("candidate", ["postgres"], [("a.js", 1)]))["status"] == "unknown"   # 확정일 때만 옮긴다


@pytest.mark.parametrize("name, ok", [("build_command", True), ("build_tool", False), ("db_candidates", False)])
def test_not_applicable_is_only_for_the_build_command(run, name, ok):
    got = judge(run, name, said("not_applicable", None, [("a.js", 1)]), tooled={})
    assert (got["status"] == "not_applicable") is ok
    assert judge(run, name, said("not_applicable"), tooled={})["status"] == "unknown"


def test_a_rejected_answer_is_recorded(run):
    result = run(ask(analyze), answer(build_command=said("confirmed", "make", [("a.js", 1)]), start_command=said("unknown")))
    assert result["errors"] == [{"code": "llm_field_rejected", "field": "build_command", "role": "build_run"}]
    assert result["run_status"] == "success"


@pytest.mark.parametrize("item", [None, [], "confirmed", {"status": ["confirmed"]}, {"status": "sure"}, {"status": "candidate"}, {"status": "candidate", "candidates": {}}])
def test_a_broken_field_does_not_break_the_run(run, item):
    assert judge(run, "build_command", item)["status"] == "unknown"


@pytest.mark.parametrize("bad", [None, {"status": "confirmed"}, {**field("confirmed", "npm"), "evidence": [{"path": "a"}]}, {**field("candidate"), "candidates": ["x"]}])
def test_a_broken_tool_result_is_ignored(run, bad):
    assert run(ask(analyze), answer(), tooled={**TOOLED, "build_tool": bad})["fields"]["build_tool"] == field("unknown")


# ---- 모델이 부르지 않은 분석 도구 (#595) ----
NOT_CALLED = {"code": "tool_not_called", "tool": "analyze_build_run", "role": "build_run"}


def test_the_code_fills_in_what_an_uncalled_tool_decided(run):
    result = run(answer())
    assert (result["fields"], result["errors"]) == (TOOLED, [NOT_CALLED])
    assert (result["run_status"], result["stop_reason"], result["tool_log"], result["usage"]["tool_calls"]) == ("success", None, [], 0)


@pytest.mark.parametrize("item, replaced", [
    (said("confirmed", "yarn", [("a.js", 1)]), True), (said("candidate", None, [("a.js", 1)], [{"value": "npm"}]), True),
    (said("confirmed", "npm", [("a.js", 1)]), False), (said("unknown"), False)], ids=["other", "only_a_candidate", "same", "unknown"])
def test_a_confirmed_value_replaces_the_answer_and_the_difference_is_recorded(run, item, replaced):
    result = run(ask(("read_file", {"path": "a.js"})), answer(build_tool=item))
    assert result["fields"]["build_tool"] == TOOLED["build_tool"]
    assert result["errors"] == [NOT_CALLED, *[{"code": "llm_field_replaced", "field": "build_tool", "role": "build_run"}] * replaced]


@pytest.mark.parametrize("names, replaced", [(["B", "A"], False), (["A"], True)])
def test_the_order_of_names_is_not_a_difference(run, names, replaced):
    tooled = {"env_names": field("confirmed", ["A", "B"], [evidence("b.js", 2)])}
    result = run(ask(("read_file", {"path": "a.js"})), answer(env_names=said("confirmed", names, [("a.js", 1)])), fields=("env_names",), tooled=tooled)
    assert result["fields"] == tooled and ("llm_field_replaced" in codes(result)) is replaced


def test_an_accepted_answer_stays_when_the_uncalled_tool_has_only_candidates(run):
    read, other = ("read_file", {"path": "a.js"}), START | {"argv": ["node", "main.js"]}
    result = run(ask(read), answer(start_command=said("confirmed", other, [("a.js", 1)])))
    assert result["fields"]["start_command"] == field("confirmed", other, [evidence("a.js", 1)]) and codes(result) == ["tool_not_called"]
    result = run(ask(read), answer(start_command=said("candidate", None, [("a.js", 1)], [{"value": other}])))
    assert (result["fields"]["start_command"]["candidates"][0]["argv"], result["fields"]["start_command"]["reason"]) == (other["argv"], "shell_variable")


def test_lines_of_a_tool_the_model_did_not_call_are_not_its_evidence(run):
    result = run(answer(start_command=said("confirmed", START, [("Dockerfile", 4)])))
    assert result["fields"]["start_command"] == TOOLED["start_command"]
    assert codes(result) == ["llm_field_rejected", "tool_not_called"]


def test_a_tool_that_was_only_refused_is_run_by_the_code(run):
    result = run(ask(("analyze_build_run", {"depth": 3})), answer())
    assert result["fields"] == TOOLED and codes(result) == ["invalid_arguments", "tool_not_called"]
    assert result["tool_log"] == [{"tool": "analyze_build_run", "code": "invalid_arguments"}]


def test_the_errors_of_a_tool_the_code_ran_are_kept(run):
    result = run(answer(), errors=[{"code": "parse_error", "path": "package.json"}])
    assert result["errors"] == [NOT_CALLED, {"code": "parse_error", "path": "package.json", "role": "build_run"}] and result["run_status"] == "success"


def test_a_broken_tool_does_not_lose_the_answer(run):
    def broken(root):
        raise RuntimeError(str(root))
    tools = [Tool({**LIST, "name": "analyze_build_run"}, broken, analysis=True), Tool(READ, lambda root, **_: {
        "run_status": "success", "data": {"path": "a.js", "line_start": 1, "line_end": 9}, "errors": []})]
    item = said("confirmed", "make", [("a.js", 1)])
    result = run(ask(("read_file", {"path": "a.js"})), answer(build_command=item), tools=tools)
    assert result["fields"]["build_command"]["value"] == "make" and codes(result) == ["tool_not_called", "tool_failed"]
    result = run(ask(analyze), answer(), tools=tools)                          # 이미 실행해 실패한 도구는 다시 돌리지 않는다
    assert codes(result) == ["tool_failed"]


@pytest.mark.parametrize("last, stop", [(http_error(400), "error"), ({"role": "assistant", "content": "[]"}, "error"), (None, "calls")])
def test_a_stopped_run_is_not_filled_in(run, last, stop):
    replies = [ask(("read_file", {"path": "a.js"})), *([last] if last else [])]
    result = run(*replies, budget=Budget(limit=2 if last else 1))
    assert result["stop_reason"] == stop and "tool_not_called" not in codes(result)
    assert {item["status"] for item in result["fields"].values()} == {"unknown"}


# ---- 멈춘 실행 ----
@pytest.mark.parametrize("text", ["확인했습니다", "[]", '{"fields": []}', "{}", "[" * 100_000, "null"])
def test_an_answer_of_the_wrong_shape_is_a_failure(run, text):
    result = run(ask(analyze), {"role": "assistant", "content": text})
    assert (result["run_status"], result["stop_reason"], codes(result)) == ("partial_failure", "error", ["invalid_answer"])
    assert result["fields"] == TOOLED and result["usage"]["calls"] == 2


@pytest.mark.parametrize("role, reason", [("build_run", "role_failed"), (None, "agent_failed")])
def test_a_stopped_run_keeps_what_the_tool_found(run, role, reason):
    result = run(ask(analyze), http_error(400), role=role, tooled={"build_tool": TOOLED["build_tool"]})
    assert (result["run_status"], result["stop_reason"], codes(result)) == ("partial_failure", "error", ["llm_call_failed"])
    assert result["fields"] == {**{name: field("unknown", reason=reason) for name in NAMES}, "build_tool": TOOLED["build_tool"]}
    assert (result["usage"]["calls"], result["usage"]["unmeasured_calls"], result["usage"]["input_tokens"], result["usage"]["cost_usd"]) == (2, 1, None, None)
    assert [call["billed"] for call in result["llm_calls"]] == [True, False]


def test_a_run_with_nothing_left_is_a_failure(run):
    assert run(http_error(400))["run_status"] == "failure"
    unknown = {name: field("unknown", reason="no_signal") for name in NAMES}
    result = run(ask(analyze), http_error(400), tooled=unknown)
    assert (result["run_status"], result["fields"]) == ("failure", unknown)              # 도구가 적은 이유는 남긴다


def test_retries_are_counted_as_calls(run):
    result = run(http_error(503), http_error(429), ask(analyze), answer())
    assert (result["run_status"], result["usage"]["calls"], result["usage"]["unmeasured_calls"]) == ("success", 4, 2)
    assert (result["usage"]["input_tokens"], result["usage"]["cost_usd"]) == (None, None)


@pytest.mark.parametrize("reason", ["calls", "tokens", "cost"])
def test_the_budget_stops_the_run(run, reason):
    result = run(ask(analyze), answer(), budget=Budget(limit=1, reason=reason))
    assert (result["run_status"], result["stop_reason"], result["errors"], result["usage"]["calls"]) == ("partial_failure", reason, [], 1)


def test_a_budget_that_is_already_spent_calls_nothing(run):
    result = run(budget=Budget(limit=0))
    assert (result["run_status"], result["stop_reason"], result["errors"], result["llm_calls"]) == ("failure", "calls", [], [])
    assert result["usage"] == {"calls": 0, "input_tokens": 0, "output_tokens": 0, "cost_usd": 0, "unmeasured_calls": 0,
                               "unreadable_audit_lines": 0, "tool_calls": 0, "tool_calls_rejected": 0}


def test_the_approved_cap_is_told_apart_from_the_budget(run):
    result = run(ask(analyze), max_calls=1)
    assert (result["stop_reason"], codes(result), result["usage"]["calls"]) == ("calls", ["llm_call_cap"], 1)


def test_repeating_a_refused_tool_stops_the_run(run):
    result = run(ask(analyze), *[ask(analyze)] * 3)
    assert (result["run_status"], result["stop_reason"]) == ("partial_failure", "error")
    assert codes(result) == ["call_limit_reached", "tool_loop_stopped"]


# ---- 감사 기록 ----
def test_an_unreadable_line_from_before_is_not_this_run(run):
    (run.path / "a.jsonl").write_text("{깨짐\n", encoding="utf-8")
    result = run(ask(analyze), answer())
    assert (result["errors"], result["usage"]["unreadable_audit_lines"]) == ([], 0)


def test_an_unreadable_line_during_the_run_is_reported_separately(run):
    def broken():
        with (run.path / "a.jsonl").open("a", encoding="utf-8") as handle:
            handle.write("{깨짐\n")
        return reply(answer())()
    result = run(ask(analyze), broken)
    assert (codes(result), result["run_status"]) == (["audit_bad_line"], "success")
    assert (result["usage"]["unreadable_audit_lines"], result["usage"]["calls"], result["usage"]["unmeasured_calls"]) == (1, 2, 0)


def test_a_missing_completion_line_stops_the_run(run, monkeypatch):
    from server_guard import llm_arm

    def lost(*_):
        raise OSError("disk")
    monkeypatch.setattr(llm_arm, "_append_audit", lost)
    result = run(answer())
    assert (result["stop_reason"], codes(result), result["llm_calls"][0]["status"]) == ("error", ["audit_failed"], "unknown")


@pytest.mark.parametrize("cap, stop, seen", [(2, "calls", {"audit_failed", "llm_call_cap"}), (3, "error", {"audit_failed"})])
def test_the_approved_cap_is_not_hidden_when_the_last_call_loses_its_line(run, monkeypatch, cap, stop, seen):
    """마지막 승인 호출의 완료 줄을 쓰지 못했다. 다시 실행하려면 추가 승인이 필요하다."""
    from server_guard import llm_arm

    def last():
        monkeypatch.setattr(llm_arm, "_append_audit", lost)
        return reply(answer())()

    def lost(*_):
        raise OSError("disk")
    result = run(ask(analyze), last, max_calls=cap)
    assert (result["stop_reason"], set(codes(result)), result["usage"]["calls"]) == (stop, seen, 2)
    assert result["fields"] == TOOLED


@pytest.mark.parametrize("cap, stop", [(2, "calls"), (3, "error")])
def test_the_approved_cap_is_not_hidden_when_the_audit_file_disappears(run, cap, stop):
    def gone():
        (run.path / "a.jsonl").unlink()
        return reply(answer())()
    result = run(ask(analyze), gone, max_calls=cap)
    assert result["stop_reason"] == stop and ("llm_call_cap" in codes(result)) is (cap == 2) and "audit_failed" in codes(result)


@pytest.mark.parametrize("released, stop, seen", [(True, "error", {"audit_failed"}), (False, "calls", {"audit_failed", "llm_call_cap"})])
def test_a_place_another_run_gave_back_is_not_counted_as_used(run, monkeypatch, released, stop, seen):
    """다른 실행이 첫 자리를, 이 실행이 마지막 자리를 잡았다. 다른 실행이 과금 없이 거절되면 승인받은 호출이 하나 남는다."""
    from server_guard import llm_arm
    path, sent = run.path / "a.jsonl", []
    other = {"status": "reserved", "call_id": "other", "ts": "2026-01-01T00:00:00+00:00", "prompt_sha256": "a" * 64}
    path.write_text(json.dumps(other) + "\n", encoding="utf-8")

    def last():
        sent.append(1)
        if released:
            with path.open("a", encoding="utf-8") as f:
                f.write(json.dumps({"status": "error", "call_id": "other", "billed": False}) + "\n")
        monkeypatch.setattr(llm_arm, "_append_audit", lost)
        return reply(answer())()

    def lost(*_):
        raise OSError("disk")
    result = run(last, max_calls=2)
    assert (sent, result["stop_reason"], set(codes(result))) == ([1], stop, seen)      # 요청을 보내기 전에 멈춘 것이 아니다


@pytest.mark.parametrize("name, line", [("a.jsonl", '{"status": "ok", "job": "build"}'), ("a.jsonl", "build finished"),
                                        ("a.json", '{"status": "ok"}'), ("a.jsonl", '{"status": "ok", "call_id": ["x"]}')])
def test_a_file_that_is_not_an_audit_log_is_not_counted_as_calls(run, name, line):
    """다른 용도의 파일이라 요청을 보내지 않았다. 그 파일의 줄 때문에 승인받은 호출을 다 쓴 것으로 적지 않는다."""
    path, text = run.path / name, line + "\n"
    path.write_text(text, encoding="utf-8")
    result = run(answer(), max_calls=1, audit_path=str(path))
    assert (result["stop_reason"], codes(result), result["usage"]["calls"]) == ("error", ["audit_failed"], 0)
    assert run.server.sent == [] and path.read_text(encoding="utf-8") == text


def test_the_last_approved_call_that_ends_well_is_a_success(run):
    result = run(ask(analyze), answer(), max_calls=2)
    assert (result["run_status"], result["stop_reason"], result["errors"]) == ("success", None, [])


def test_an_audit_file_that_disappears_stops_the_run(run):
    def gone():
        (run.path / "a.jsonl").unlink()
        return reply(answer())()
    result = run(ask(analyze), gone)
    assert result["stop_reason"] == "error" and codes(result) == ["audit_failed"]
    assert (result["usage"]["calls"], result["usage"]["input_tokens"], result["usage"]["unreadable_audit_lines"]) == (None, None, None)   # 파일이 없어 깨진 줄도 셀 수 없다


def test_a_lost_request_is_not_hidden_by_someone_elses_broken_line(run):
    def swapped():                                                             # 첫 요청의 줄이 모두 없어지고 다른 실행의 깨진 줄이 두 개 생겼다
        path = run.path / "a.jsonl"
        rows = path.read_text(encoding="utf-8").splitlines(keepends=True)
        first = json.loads(rows[0])["call_id"]
        path.write_text("".join(row for row in rows if first not in row) + "{깨짐\n" * 2, encoding="utf-8")
        return reply(answer())()
    result = run(ask(analyze), swapped)
    assert (result["stop_reason"], codes(result)) == ("error", ["audit_bad_line", "audit_failed"])
    assert (result["usage"]["calls"], result["usage"]["cost_usd"], len(result["llm_calls"])) == (None, None, 1)
    assert result["usage"]["unreadable_audit_lines"] == 2                     # 센 줄 수는 그대로 알린다
    assert result["fields"]["build_tool"] == TOOLED["build_tool"]             # 도구 결과는 남는다


# ---- 시작 거절 ----
@pytest.mark.parametrize("change, code", [
    ({"synthetic_confirmed": False}, "synthetic_case_unconfirmed"), ({"synthetic_confirmed": 1}, "synthetic_case_unconfirmed"),
    ({"service_root": "../case/svc"}, "invalid_root"), ({"service_root": "nowhere"}, "invalid_root"),
    ({"max_calls": None}, "llm_config_missing"), ({"audit_path": None}, "llm_config_missing"),
    ({"budget": None}, "llm_config_missing"), ({"budget": None, "role": None}, "llm_config_missing")])
def test_a_run_that_cannot_start_calls_nothing(run, change, code):
    result = run(**change)
    assert (result["run_status"], result["stop_reason"], codes(result)) == ("failure", "error", [code])
    assert run.server.sent == [] and result["usage"]["calls"] == 0 and result["tool_log"] == []
    assert {item["reason"] for item in result["fields"].values()} == {"agent_failed" if change.get("role", 1) is None else "role_failed"}


def test_a_missing_key_or_a_deployed_service_stops_before_the_first_call(run, monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY")
    assert codes(run()) == ["llm_config_missing"]

    def refuse():
        raise PermissionError
    monkeypatch.setattr(agent_run, "load_key", refuse)
    assert codes(run()) == ["service_disabled"]


@pytest.mark.parametrize("change", [{"fields": ()}, {"fields": ("nope",)}])
def test_a_wrong_field_name_is_the_callers_mistake(run, change):
    with pytest.raises(ValueError):
        run(**change)
