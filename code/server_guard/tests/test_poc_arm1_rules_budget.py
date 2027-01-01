"""1안(`poc_runner.run_arm1`)이 규칙 결과를 모델에게 보여 주는 것과 사례별 예산(#595의 C·D). 모델만 가짜다."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from server_guard import agent_run, llm_arm, poc_runner
from server_guard.build_rules import detect_build
from server_guard.db_env import analyze_env_db
from server_guard.poc_budget import Budget, BudgetExceeded
from server_guard.poc_fields import FIELD_NAMES, evidence, field
from server_guard.poc_role_prompts import ROLE_INSTRUCTIONS
from server_guard.poc_runner import run_arm0, run_arm1
from server_guard.stack import analyze_stack
from test_poc_runner import FakeChat, _case, _real_chat, _reply

CASES = Path(__file__).parent / "data" / "poc" / "cases"
PARTS = {"build": detect_build, "inspect_env": analyze_env_db, "inspect_stack": analyze_stack}


def _shown(prompt: str) -> dict:
    """프롬프트에 적힌 규칙 결과."""
    block = prompt.split("\n규칙 결과\n")[1].split("\n\n")[0]
    return {name: json.loads(text) for name, text in (line.split(": ", 1) for line in block.splitlines())}


def _run(root: Path, reply: dict | None = None, *, errors: list | None = None, **fields):
    """0안 결과의 일부를 바꾼 뒤 1안을 돌린다. (0안, 1안, 프롬프트)"""
    base = run_arm0(root, case_id="01", commit="0000000")
    base["fields"].update(fields)
    base["errors"] += errors or []
    chat = FakeChat(reply)
    return base, run_arm1(base, root, chat, synthetic_case=True), chat.prompts[0]


# ---- 규칙 결과 보여 주기 ----
@pytest.mark.parametrize("case", ["01", "02", "04", "05"])
def test_the_model_sees_what_the_rules_found(case):
    """확정값·후보·이유·근거를 2안·3안의 분석 도구가 돌려주는 모양 그대로 준다."""
    base = run_arm0(CASES / case, case_id=case, commit="c", **PARTS)
    base["fields"]["version"] = field("unknown", reason="no_signal")         # 규칙이 모두 정한 사례(02·05)에서도 물을 칸을 하나 남긴다
    chat = FakeChat()
    run_arm1(base, CASES / case, chat, synthetic_case=True)
    assert _shown(chat.prompts[0]) == {**base["fields"], "errors": base["errors"]}


def test_the_candidate_rule_is_the_one_the_other_arms_get(tmp_path):
    same = "그 이유를 없애는 근거 줄을 찾았을 때만 confirmed로 바꾸고, 못 찾으면 후보를 그대로 둔다"
    prompt = _run(_case(tmp_path))[2]
    assert all(same in " ".join(text.split()) for text in (prompt, *ROLE_INSTRUCTIONS.values()))


def test_analysis_errors_are_shown(tmp_path):
    error = {"code": "too_large", "path": "big.py"}
    assert _shown(_run(_case(tmp_path), errors=[error])[2])["errors"] == [error]


def test_a_key_shaped_value_in_the_rule_result_is_masked(tmp_path):
    key = "AKIA" + "Q7" * 8                                                  # 키 형식만 흉내 낸 값(실제 키가 아니다)
    _, _, prompt = _run(_case(tmp_path), version=field("candidate", candidates=[{"value": key, "evidence": []}], reason="x"))
    assert key not in prompt and _shown(prompt)["version"]["candidates"][0]["value"] == "<redacted>"


@pytest.mark.parametrize("name, text", [
    ("Dockerfile", 'FROM node:20\nENV DB_PASSWORD=neutral-value-7\nCMD ["node", "server.js", "--password", "neutral-value-7"]\n'),
    ("Dockerfile", "FROM node:20\nRUN API_TOKEN=neutral-value-7 npm run build\nCMD DB_PASSWORD=neutral-value-7 node server.js\n"),
    ("package.json", '{"scripts": {"start": "API_TOKEN=neutral-value-7 node server.js", "build": "tsc --token neutral-value-7"}}\n'),
    ("app.py", 'import os, psycopg\nurl = os.getenv("DB_PASSWORD", "neutral-value-7")\n'),
    ("app.py", 'import psycopg\npsycopg.connect("postgres://u:neutral-value-7@db/x")\n'),
])
def test_the_rule_result_adds_no_secret_that_the_files_hide(tmp_path, name, text):
    root = _case(tmp_path)
    (root / name).write_text(text, encoding="utf-8")
    (root / "server.js").write_text("require('http').createServer().listen(3000)\n", encoding="utf-8")
    chat = FakeChat()
    run_arm1(run_arm0(root, case_id="01", commit="0000000", **PARTS), root, chat, synthetic_case=True)
    assert len(chat.prompts) == 1 and "neutral-value-7" not in chat.prompts[0]


def test_a_file_named_only_by_a_candidate_is_sent(tmp_path):
    root = _case(tmp_path)
    (root / "store").mkdir()
    (root / "store" / "links.py").write_text("import psycopg\n", encoding="utf-8")
    found = field("candidate", candidates=[{"value": "postgres", "evidence": [evidence("store/links.py", 1)]}], reason="driver_only")
    assert "=== store/links.py ===\n1: import psycopg" in _run(root, db_candidates=found)[2]


# ---- 규칙이 준 줄을 근거로 인정 ----
def _unsent(tmp_path, name="store.py", lines=5):
    """커서 본문을 보내지 않는 파일."""
    root = _case(tmp_path)
    (root / name).write_text("#" * 70_000 + "\n" + "x\n" * (lines - 1), encoding="utf-8")
    return root


@pytest.mark.parametrize("start, end, taken", [(2, 3, True), (3, 3, True), (2, 4, False), (4, 4, False), (1, 2, False), (2, 10**12, False), (3, 2, False), (-5, 3, False)])
def test_a_line_the_rules_gave_is_evidence_even_when_the_file_is_not_sent(tmp_path, start, end, taken):
    root = _unsent(tmp_path)
    found = field("candidate", candidates=[{"value": "postgres", "evidence": [evidence("store.py", 2, 3)]}], reason="driver_only")
    given = {"path": "store.py", "line_start": start, "line_end": end}
    answer = {"status": "candidate", "value": None, "candidates": [{"value": "postgres"}], "evidence": [given]}
    base, record, prompt = _run(root, _reply("db_candidates", answer), db_candidates=found)
    assert "=== store.py ===" not in prompt
    got = record["fields"]["db_candidates"]
    assert (got["reason"], got["evidence"]) == ("llm", [given]) if taken else got == base["fields"]["db_candidates"]


def test_a_range_with_a_line_nobody_showed_is_not_evidence(tmp_path):
    root = _unsent(tmp_path)
    found = field("candidate", candidates=[{"value": "postgres", "evidence": [evidence("store.py", 2), evidence("store.py", 4), evidence("store.py", 5)]}], reason="x")
    answer = {"status": "candidate", "value": None, "candidates": [{"value": "postgres"}], "evidence": [evidence("store.py", 2, 4)]}
    base, record, _ = _run(root, _reply("db_candidates", answer), db_candidates=found)
    assert record["fields"]["db_candidates"] == base["fields"]["db_candidates"]


def test_a_line_given_for_another_field_counts_too(tmp_path):
    """2안·3안도 도구가 준 줄이면 어느 필드의 것인지 가리지 않는다."""
    root = _unsent(tmp_path)
    answer = {"status": "confirmed", "value": "3.12", "evidence": [evidence("store.py", 2)]}
    _, record, _ = _run(root, _reply("version", answer), language=field("confirmed", "python", [evidence("store.py", 2)]))
    assert record["fields"]["version"]["value"] == "3.12"


@pytest.mark.parametrize("name, value, taken", [("build_tool", "npm", True), ("build_tool", "yarn", False), ("version", "20", False)])
def test_a_lock_file_proves_only_the_tool_that_writes_it(tmp_path, name, value, taken):
    root = _case(tmp_path)
    (root / "package-lock.json").write_text("{\n" + " " * 70_000 + "\n}\n", encoding="utf-8")      # 커서 본문을 보내지 않는다
    proof = [evidence("package-lock.json", 1)]
    found = field("candidate", candidates=[{"value": "npm", "evidence": proof}], evidence=proof, reason="build_tool_conflict")
    base, record, prompt = _run(root, _reply(name, {"status": "confirmed", "value": value, "evidence": proof}), build_tool=found)
    assert "=== package-lock.json ===" not in prompt
    assert (record["fields"][name]["status"] == "confirmed") is taken


@pytest.mark.parametrize("value", [None, "yarn"])
def test_a_lock_file_stays_in_the_field_evidence_next_to_another_file(tmp_path, value):
    """2안·3안과 같다: 받아들인 후보의 잠금 파일은 다른 근거가 있어도 필드 근거에 남는다."""
    root = _case(tmp_path)
    (root / "yarn.lock").write_text("#" * 70_000 + "\n", encoding="utf-8")                        # 커서 본문을 보내지 않는다
    proof = [evidence("requirements.txt", 1), evidence("yarn.lock", 1), evidence("package-lock.json", 1)]
    found = field("candidate", candidates=[{"value": "yarn", "evidence": [evidence("yarn.lock", 1)]},
                                           {"value": "npm", "evidence": [evidence("package-lock.json", 1)]}], reason="build_tool_conflict")
    answer = {"status": "candidate", "value": value, "candidates": [{"value": "yarn"}], "evidence": proof}
    _, record, _ = _run(root, _reply("build_tool", answer), build_tool=found)
    assert record["fields"]["build_tool"]["evidence"] == proof[:2]


# ---- 규칙의 DB 후보를 확정으로 바꾸기 ----
def _database(tmp_path, *options, status="confirmed"):
    root = _case(tmp_path)
    (root / "store.py").write_text("import psycopg\nimport redis\npsycopg.connect(URL)\nredis.Redis(HOST)\n", encoding="utf-8")
    found = field("candidate", candidates=[{"value": "postgres", "evidence": [evidence("store.py", 1)]},
                                           {"value": "redis", "evidence": [evidence("store.py", 2)]}], reason="declared_dependency_only")
    answer = {"status": status, "value": None, "candidates": [{"value": value, "evidence": [evidence("store.py", *lines)]} for value, *lines in options],
              "evidence": []}
    base, record, _ = _run(root, _reply("db_candidates", answer), db_candidates=found)
    errors = [error for error in record["errors"] if error not in base["errors"]]
    return record["fields"]["db_candidates"], errors


REFUSED = [{"code": "llm_field_rejected", "path": None, "field": "db_candidates"}]


@pytest.mark.parametrize("options", [[("postgres", 1), ("redis", 2)], [("postgres", 2)], [("postgres", 1, 2)], [("postgres", 3), ("redis", 2)],
                                     [("postgres", 4)], [("postgres", 4), ("redis", 3)]])
def test_a_line_that_is_not_its_connection_does_not_confirm_a_database(tmp_path, options):
    """드라이버를 불러오는 줄과 다른 DB의 연결은 근거가 아니다. 하나라도 그런 DB가 있으면 목록 전체를 확정하지 않고, 규칙의 후보도 잃지 않는다."""
    got, errors = _database(tmp_path, *options)
    assert (got["status"], got["reason"], errors) == ("candidate", "declared_dependency_only", REFUSED)
    assert {option["value"] for option in got["candidates"]} == {"postgres", "redis"}


@pytest.mark.parametrize("options", [[("postgres", 3), ("redis", 4)], [("postgres", 3)], [("postgres", 1, 3)]])
def test_a_connection_line_can_confirm_a_database(tmp_path, options):
    got, errors = _database(tmp_path, *options)
    assert (got["status"], got["reason"], errors) == ("confirmed", "llm", [])
    assert [option["value"] for option in got["candidates"]] == [value for value, *_ in options]


@pytest.mark.parametrize("names, reason, status", [
    (("postgres", "mysql"), "multiple_datastores", "candidate"), (("postgres", "redis"), "multiple_datastores", "confirmed"),
    (("postgres",), "env_default", "candidate"), (("postgres",), "execution_condition_not_selected", "candidate"),
    (("postgres",), "incomplete_scan", "confirmed"), (("postgres",), "declared_dependency_only", "confirmed"),
])
def test_a_reason_the_rules_could_not_settle_the_database_also_stops_the_model(tmp_path, names, reason, status):
    """연결 줄이 진짜여도, 규칙이 DB를 하나로 정할 수 없다고 한 이유가 있으면 모델도 확정하지 못한다."""
    ruled = {**_declared(*names), "reason": reason}
    got, errors = _alone(tmp_path, "store.py", "import psycopg\npsycopg.connect(URL)\n", 2, ruled=ruled)
    assert (got["status"], errors) == (status, REFUSED if status == "candidate" else [])
    if status == "candidate":
        assert got["reason"] == reason and {option["value"] for option in got["candidates"]} == set(names)


def _alone(tmp_path, name, text, *lines, ruled):
    root = _case(tmp_path)
    (root / name).write_text(text, encoding="utf-8")
    proof = [evidence(name, *lines)]
    answer = {"status": "confirmed", "value": None, "candidates": [{"value": "postgres"}], "evidence": proof}
    base, record, _ = _run(root, _reply("db_candidates", answer), db_candidates=ruled, version=field("unknown", None, [evidence(name, 1)], reason="x"))
    assert record["fields"]["db_candidates"]["evidence"] == proof                                  # 근거는 받았고, 확정할지만 다르다
    return record["fields"]["db_candidates"], [error for error in record["errors"] if error not in base["errors"]]


def _declared(*names):
    return field("candidate", candidates=[{"value": name, "evidence": [evidence("requirements.txt", 1)]} for name in names], reason="declared_dependency_only")


def test_a_database_the_rules_did_not_find_needs_a_connection_too(tmp_path):
    """규칙이 후보를 내지 못했어도 같은 기준이다. 확정하지 못하면 모델이 낸 후보로 둔다."""
    unknown = field("unknown", None, [evidence("store.py", 1)], reason="no_signal")
    got, errors = _alone(tmp_path, "store.py", "import psycopg\npsycopg.connect(URL)\n", 2, ruled=unknown)
    assert (got["status"], errors) == ("confirmed", [])
    (tmp_path / "other").mkdir()
    got, errors = _alone(tmp_path / "other", "store.py", "import psycopg\npsycopg.connect(URL)\n", 1, ruled=unknown)
    assert (got["status"], got["reason"], got["evidence"], errors) == ("candidate", "llm", [evidence("store.py", 1)], REFUSED)


@pytest.mark.parametrize("names, status", [(("postgres",), "confirmed"), (("postgres", "redis"), "confirmed"), (("postgres", "mysql"), "candidate"),
                                           (("mysql",), "candidate"), ((), "candidate")])
def test_an_unnamed_connection_confirms_only_the_one_declared_sql_database(tmp_path, names, status):
    got, _ = _alone(tmp_path, "store.py", "engine = create_engine(url)\n", 1, ruled=_declared(*names))
    assert got["status"] == status


@pytest.mark.parametrize("name, text", [
    ("Dockerfile", "FROM eclipse-temurin:21-jdk\n"), ("store.py", "engine = create_engine(\n    'mysql+pymysql://db/x')\n"),
    ("application.properties", "! spring.datasource.url=jdbc:postgresql://db/x\n"), ("Store.java", 'log.info("jdbc:postgresql://db/x");\n'),
    ("store.py", 'engine = create_engine("""mysql+pymysql://db/x""")\n'), ("store.py", "tip = \"Try url='postgres://db/x'\"\nprint(tip)\n"),
])
def test_a_line_that_only_mentions_a_database_does_not_confirm_it(tmp_path, name, text):
    """이미지 선언, 다른 DB로 이어지는 호출의 첫 줄, 주석, 로그 문구."""
    got, errors = _alone(tmp_path, name, text, 1, ruled=_declared("postgres"))
    assert (got["status"], errors) == ("candidate", REFUSED)


@pytest.mark.parametrize("between", ["=", " ", ": "])
def test_a_spring_setting_confirms_with_any_separator(tmp_path, between):
    text = f"spring.datasource.url{between}jdbc:postgresql://db/x\n"
    got, errors = _alone(tmp_path, "application.properties", text, 1, ruled=_declared("postgres"))
    assert (got["status"], errors) == ("confirmed", [])


def test_a_masked_connection_line_still_counts(tmp_path):
    """비밀 이름이 있어 모델에게는 가린 줄도 원본으로 본다."""
    got, errors = _alone(tmp_path, "store.py", "import psycopg\npsycopg.connect(password=PASSWORD)\n", 2, ruled=_declared("postgres"))
    assert (got["status"], errors) == ("confirmed", [])


def test_keeping_the_candidate_is_not_a_refusal(tmp_path):
    got, errors = _database(tmp_path, ("postgres", 1), status="candidate")
    assert (got["status"], got["reason"], errors) == ("candidate", "llm", [])


def test_both_runners_know_the_same_lock_files():
    assert poc_runner._LOCK_FILES == agent_run._LOCK_FILES


# ---- 사례별 예산 ----
def _budget(calls=10, tokens=1_000_000, cost=10.0):
    return Budget(calls, tokens, cost, 1.0, 2.0)


def _with(chat, budget):
    chat.budget = budget
    return chat


def _spent(tmp_path, chat):
    root = _case(tmp_path)
    base = run_arm0(root, case_id="01", commit="0000000")
    return base, run_arm1(base, root, chat, synthetic_case=True)


def test_the_cost_comes_from_the_budget(tmp_path, monkeypatch):
    _, record = _spent(tmp_path, _with(_real_chat(tmp_path, monkeypatch), _budget()))
    assert (record["usage"]["calls"], record["usage"]["cost_usd"]) == (1, pytest.approx((10 * 1.0 + 2 * 2.0) / 1_000_000))


@pytest.mark.parametrize("budgeted", [True, False])
def test_an_unmeasured_request_leaves_the_cost_unknown(tmp_path, monkeypatch, budgeted):
    _, record = _spent(tmp_path, _with(_real_chat(tmp_path, monkeypatch, *([429] if budgeted else [])), _budget() if budgeted else None))
    assert record["run_status"] == "success" and record["usage"]["cost_usd"] is None


def test_a_broken_audit_line_leaves_the_cost_unknown(tmp_path, monkeypatch):
    append = llm_arm._append_line

    def noisy(f, entry):
        append(f, entry)
        if entry["status"] == "ok":
            f.write("{broken\n")
            f.flush()
    monkeypatch.setattr(llm_arm, "_append_line", noisy)
    _, record = _spent(tmp_path, _with(_real_chat(tmp_path, monkeypatch), _budget()))
    assert (record["usage"]["calls"], record["usage"]["cost_usd"]) == (2, None)


@pytest.mark.parametrize("reason", ["calls", "tokens", "cost"])
def test_a_spent_budget_stops_with_its_reason_and_no_error_code(tmp_path, monkeypatch, reason):
    budget = _budget(**{"calls": {"calls": 1}, "tokens": {"tokens": 5}, "cost": {"cost": 0.000001}}[reason])
    budget.reserve()
    budget.record({"prompt_tokens": 4, "completion_tokens": 1})
    base, record = _spent(tmp_path, _with(_real_chat(tmp_path, monkeypatch), budget))
    assert (record["run_status"], record["stop_reason"], record["errors"]) == ("partial_failure", reason, base["errors"])
    assert record["fields"] == base["fields"] and record["llm_calls"] == []
    assert (record["usage"]["calls"], record["usage"]["cost_usd"]) == (0, 0)


def test_a_missing_audit_file_is_still_a_failure_after_an_earlier_request(tmp_path, monkeypatch):
    """앞 사례에서 보낸 요청의 기록이 사라졌으면, 이번에 보낸 것이 없어도 0건이라고 적지 않는다."""
    chat = _with(_real_chat(tmp_path, monkeypatch), _budget(calls=1))
    chat.json_call("x")
    Path(chat.audit_path).rename(tmp_path / "moved.jsonl")
    base, record = _spent(tmp_path, chat)
    assert (record["stop_reason"], record["errors"], record["usage"]["calls"]) == ("error", [*base["errors"], {"code": "audit_failed", "path": None}], None)


def test_a_retry_that_the_budget_refuses_keeps_the_request_already_sent(tmp_path, monkeypatch):
    base, record = _spent(tmp_path, _with(_real_chat(tmp_path, monkeypatch, 503), _budget(calls=1)))
    assert (record["stop_reason"], record["errors"], [call["status"] for call in record["llm_calls"]]) == ("calls", base["errors"], ["error"])
    assert (record["usage"]["calls"], record["usage"]["unmeasured_calls"], record["usage"]["cost_usd"]) == (1, 1, None)


def test_the_approved_cap_is_told_apart_from_the_budget(tmp_path, monkeypatch):
    base, record = _spent(tmp_path, _with(_real_chat(tmp_path, monkeypatch, max_calls=0), _budget()))
    assert (record["stop_reason"], record["errors"]) == ("calls", [*base["errors"], {"code": "llm_call_cap", "path": None}])
    assert (record["usage"]["calls"], record["usage"]["cost_usd"]) == (0, 0)


def test_a_lost_completion_line_is_an_audit_failure_even_when_the_budget_stopped_the_run(tmp_path, monkeypatch):
    """예산이 재시도를 막았지만 앞 요청의 줄이 사라졌다. 비교에 쓸 수 없는 기록이므로 예산 때문에 멈춘 것으로 적지 않는다(2안·3안과 같다)."""
    chat = _with(_real_chat(tmp_path, monkeypatch, 503), _budget(calls=1))
    reserve = chat.budget.reserve

    def forget():
        if chat.call_ids:
            Path(chat.audit_path).write_text("", encoding="utf-8")
        reserve()
    chat.budget.reserve = forget
    base, record = _spent(tmp_path, chat)
    assert (record["stop_reason"], record["errors"]) == ("error", [*base["errors"], {"code": "audit_failed", "path": None}])


@pytest.mark.parametrize("lost", ["", "{}"])
@pytest.mark.parametrize("sends", [0, 1])
def test_a_lost_earlier_call_is_an_audit_failure_when_the_budget_stops_the_run(tmp_path, monkeypatch, lost, sends):
    """앞 사례의 호출 줄만 사라지고 이번 사례의 줄은 남았다. 승인받은 전체 호출 수를 믿을 수 없으므로 예산 때문에 멈춘 것으로 적지 않는다."""
    chat = _with(_real_chat(tmp_path, monkeypatch), _budget())
    chat.json_call("x")
    first, path = chat.call_ids[0], Path(chat.audit_path)
    chat.budget = _budget(calls=1)
    if not sends:                                                            # 이번 사례의 첫 요청부터 막는다
        chat.budget.reserve()
        chat.budget.record(None)
    _real_chat(tmp_path, monkeypatch, 503)                                    # 다음 요청은 503으로 끝난다
    reserve = chat.budget.reserve

    def forget():
        if len(chat.call_ids) == 1 + sends:
            lines = path.read_text(encoding="utf-8").splitlines()             # 이번 사례의 줄은 자리까지 그대로 둔다
            path.write_text("".join(f"{lost.ljust(len(line)) if first in line else line}\n" for line in lines), encoding="utf-8")
        reserve()
    chat.budget.reserve = forget
    base, record = _spent(tmp_path, chat)
    assert (record["stop_reason"], record["errors"]) == ("error", [*base["errors"], {"code": "audit_failed", "path": None}])
    assert len(chat.call_ids) == 1 + sends


def test_an_audit_file_swapped_while_it_is_checked_is_a_failure(tmp_path, monkeypatch):
    chat = _with(_real_chat(tmp_path, monkeypatch), _budget(calls=1))
    chat.json_call("x")
    path, lock = Path(chat.audit_path), llm_arm.fcntl.flock

    def swap(handle, how):
        if path.exists() and path.stat().st_size and chat.budget.refused:
            path.rename(tmp_path / "moved.jsonl")
            path.write_text("", encoding="utf-8")
        lock(handle, how)
    chat.budget = _Refusing()
    monkeypatch.setattr(llm_arm.fcntl, "flock", swap)
    with pytest.raises(llm_arm.AuditFailed):
        chat.json_call("y")


class _Refusing:
    refused = False

    def reserve(self):
        self.refused = True
        raise BudgetExceeded("calls")


def test_checking_the_audit_file_writes_nothing(tmp_path, monkeypatch):
    chat = _with(_real_chat(tmp_path, monkeypatch), _budget(calls=1))
    chat.json_call("x")
    before = Path(chat.audit_path).read_bytes()
    base, record = _spent(tmp_path, chat)
    assert (record["stop_reason"], record["errors"]) == ("calls", base["errors"])
    assert Path(chat.audit_path).read_bytes() == before


def test_every_field_has_a_place_in_the_shown_result(tmp_path):
    assert list(_shown(_run(_case(tmp_path))[2])) == [*FIELD_NAMES, "errors"]
