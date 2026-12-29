"""`scripts/run_poc_arms.py`. 실제 LLM은 부르지 않는다."""
import fcntl
import io
import json
import os
import subprocess
import urllib.error
from pathlib import Path

import pytest

from server_guard import llm_arm

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"


@pytest.fixture
def arms(monkeypatch):
    """스크립트 모듈. 고치는 중에도 시험이 돌게 커밋 확인은 바꿔 둔다(확인 자체는 아래에서 따로 시험한다)."""
    monkeypatch.syspath_prepend(str(SCRIPTS))
    import run_poc_arms
    monkeypatch.setattr(run_poc_arms, "_commit", lambda: "HEAD")
    return run_poc_arms


@pytest.fixture
def ran(arms, monkeypatch):
    """새 프로세스를 띄우지 않고 같은 함수를 부른다. 부른 (방식, 사례)를 남긴다."""
    seen = []

    def run(args, arm, root, case, commit):
        seen.append((arm, case))
        arms.run_case(args, arm, root, case, commit)
        return True
    monkeypatch.setattr(arms, "_in_new_process", run)
    return seen


@pytest.fixture
def sent(monkeypatch):
    """`Chat`은 진짜를 쓰고 통신만 바꾼다. 보낸 요청 본문을 남긴다."""
    bodies = []

    def answer(request, timeout):
        bodies.append(json.loads(request.data))
        message = {"content": json.dumps({"fields": {"env_names": {"status": "unknown"}}})}
        return io.BytesIO(json.dumps({"model": "m-1", "choices": [{"message": message}],
                                      "usage": {"prompt_tokens": 10, "completion_tokens": 5}}).encode())
    monkeypatch.setattr(llm_arm, "_open", answer)
    monkeypatch.setattr(llm_arm, "_PROCESS_CALLS", 0)
    monkeypatch.setenv("OPENAI_API_KEY", "k")
    monkeypatch.delenv(llm_arm.AUDIT_LOG_ENV, raising=False)
    return bodies


BUDGET = {"case-max-calls": 3, "case-max-tokens": 1000, "case-max-cost": 0.5, "price-in": 2, "price-out": 8}


def _once(tmp_path, **changed):
    options = {"out": tmp_path / "once", "model": "m", "max-calls": 9, "audit-log": tmp_path / "audit.jsonl"} | BUDGET | changed
    return ["arm1", "--cases", "01", "02", "04", *(str(part) for name, value in options.items() for part in (f"--{name}", value))]


def _read(folder, name):
    return json.loads((folder / name).read_text(encoding="utf-8"))


def test_rules_run_in_a_new_process(arms, tmp_path):
    assert arms.main(["arm0", "--out", str(tmp_path), "--cases", "01"]) == 0
    record = _read(tmp_path, "01_arm0.json")
    assert (record["commit"], record["usage"]["calls"], record["llm_calls"]) == ("HEAD", 0, [])
    assert record["fields"]["build_tool"]["value"] == "pip"


def test_a_failed_process_stops_the_run(arms, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(arms, "_cases", lambda root, wanted: ["01", "zz/zz", "02"])       # 결과를 쓰지 못하는 사례
    assert arms.main(["arm0", "--out", str(tmp_path)]) == 1
    err = capsys.readouterr().err
    assert "zz/zz 0안: 실행하지 못해 멈춘다" in err and "02 0안" not in err and not (tmp_path / "02_arm0.json").exists()


def test_every_case_runs_and_plain_leaves_the_new_tools_out(arms, ran, tmp_path):
    assert arms.main(["arm0", "--out", str(tmp_path), "--plain"]) == 0
    assert {(0, "01"), (0, "02"), (0, "04"), (0, "05")} <= set(ran) and len(ran) == len(set(ran))
    assert {_read(tmp_path, "01_arm0.json")["fields"][name]["status"] for name in ("build_tool", "env_names", "version")} == {"unknown"}


def test_the_environment_tool_is_connected(arms, ran, tmp_path):
    assert arms.main(["arm0", "--out", str(tmp_path), "--cases", "02"]) == 0
    fields = _read(tmp_path, "02_arm0.json")["fields"]
    assert (fields["env_names"]["status"], fields["env_names"]["value"]) == ("confirmed", ["DATABASE_URL", "REDIS_URL"])
    assert (fields["db_candidates"]["status"], [each["value"] for each in fields["db_candidates"]["candidates"]]) == ("candidate", ["postgres", "redis"])


@pytest.mark.parametrize("option", ["max-calls", "audit-log", "model", "out", *BUDGET])
@pytest.mark.parametrize("value", [None, "", " "])
def test_the_model_run_needs_every_option_filled(arms, ran, sent, tmp_path, option, value):
    command = _once(tmp_path, **({} if value is None else {option: value}))
    if value is None:
        at = command.index(f"--{option}")
        del command[at:at + 2]
    with pytest.raises(SystemExit):
        arms.main(command)
    assert ran == sent == []


def test_the_model_run_starts_from_the_rule_results_and_stops_at_the_cap(arms, ran, sent, tmp_path):
    assert arms.main(_once(tmp_path, **{"max-calls": 1})) == 1
    assert ran == [(0, "01"), (0, "02"), (0, "04"), (1, "01"), (1, "02")]     # 상한 1회: 둘째 사례에서 멈추고 나머지는 돌리지 않는다
    assert [(body["model"], body["max_completion_tokens"]) for body in sent] == [("m", 4000)]
    assert "=== app/main.py ===\n1: import os" in sent[0]["messages"][0]["content"]
    rules, first, second = (_read(tmp_path / "once", name) for name in ("01_arm0.json", "01_arm1.json", "02_arm1.json"))
    assert first["usage"]["calls"] == 1 and first["run_status"] == "success" and first["commit"] == rules["commit"]
    assert first["fields"]["entry"] == rules["fields"]["entry"] and rules["fields"]["build_tool"]["value"] == "pip"
    assert second["stop_reason"] == "calls" and [e["code"] for e in second["errors"]] == ["llm_call_cap"]


@pytest.mark.parametrize("option", BUDGET)
@pytest.mark.parametrize("value", ["0", "-1", "nan", "inf", "많이"])
def test_a_budget_that_cannot_limit_anything_is_refused(arms, ran, sent, tmp_path, option, value):
    """가격이 0이면 비용 상한에 닿지 않는다."""
    with pytest.raises(SystemExit):
        arms.main([*_once(tmp_path), f"--{option}={value}"])                             # 뒤에 준 값이 앞의 값을 대신한다
    assert ran == sent == [] and not (tmp_path / "once").exists()


def test_every_case_gets_its_own_budget_and_the_cost_is_kept(arms, ran, sent, tmp_path, monkeypatch, capsys):
    chats, chat = [], arms.Chat
    monkeypatch.setattr(arms, "Chat", lambda *args, **options: chats.append(chat(*args, **options)) or chats[-1])
    assert arms.main(_once(tmp_path)) == 0 and len(sent) == 3
    budgets = [each.budget for each in chats]
    assert len({id(each) for each in budgets}) == 3
    assert {(b.max_calls, b.max_tokens, b.max_cost_usd, b.price_in, b.price_out) for b in budgets} == {(3, 1000, 0.5, 2.0, 8.0)}
    usage = _read(tmp_path / "once", "01_arm1.json")["usage"]
    assert (usage["calls"], usage["cost_usd"]) == (1, pytest.approx(60 / 1_000_000))              # 입력 10 × 2 + 출력 5 × 8
    assert "01 1안: success · 호출 1 · 토큰 10+5 · 비용 0.000060 USD" in capsys.readouterr().out


@pytest.fixture
def busy_once(sent, monkeypatch):
    """첫 요청만 503으로 실패한다. 요금이 나왔는지 알 수 없어 두 상한에 모두 센다."""
    answer = llm_arm._open

    def send(request, timeout):
        reply = answer(request, timeout)
        if len(sent) == 1:
            raise urllib.error.HTTPError(request.full_url, 503, "busy", {}, io.BytesIO(b""))
        return reply
    monkeypatch.setattr(llm_arm, "_open", send)
    monkeypatch.setattr(llm_arm.time, "sleep", lambda _: None)


@pytest.mark.parametrize("cases", [["01"], ["01", "02"]])
def test_the_approved_total_wins_when_both_limits_are_reached(arms, ran, sent, busy_once, tmp_path, cases):
    """승인받은 전체 수도 다 썼으면 그 사례를 비교에서 빼고 실행을 끝낸다. 다음 사례에서야 알리지 않는다."""
    assert arms.main([*_once(tmp_path, **{"max-calls": 1, "case-max-calls": 1}), "--cases", *cases]) == 1
    record = _read(tmp_path / "once", "01_arm1.json")
    assert (record["stop_reason"], [error["code"] for error in record["errors"]]) == ("calls", ["llm_call_cap"])
    assert len(sent) == 1 and not (tmp_path / "once" / "02_arm1.json").exists()


def test_a_case_that_used_its_budget_does_not_stop_the_next_case(arms, ran, sent, busy_once, tmp_path, capsys):
    """첫 사례의 요청이 실패하면 다시 보내려다 사례의 상한에 닿는다. 다음 사례는 새 예산으로 시작한다."""
    assert arms.main(_once(tmp_path, **{"case-max-calls": 1})) == 0 and len(sent) == 3
    first, second = (_read(tmp_path / "once", f"{case}_arm1.json") for case in ("01", "02"))
    assert (first["stop_reason"], first["usage"]["calls"], first["usage"]["cost_usd"], first["errors"]) == ("calls", 1, None, [])
    assert second["run_status"] == "success" and second["stop_reason"] is None
    assert "사용량을 받지 못한 요청 1건" in capsys.readouterr().out


def test_an_unusable_audit_file_stops_at_the_first_case(arms, ran, sent, tmp_path):
    (tmp_path / "folder.jsonl").mkdir()                                               # 파일 자리에 폴더
    assert arms.main(_once(tmp_path, **{"audit-log": tmp_path / "folder.jsonl"})) == 1
    assert ran[-1] == (1, "01") and sent == []
    assert [e["code"] for e in _read(tmp_path / "once", "01_arm1.json")["errors"]] == ["audit_failed"]


@pytest.mark.parametrize("place", ["same", "case", "link", "nested"])
def test_the_audit_file_cannot_be_inside_the_output_folder(arms, ran, sent, tmp_path, place):
    out = tmp_path / "once"
    audit = {"same": out / "04_arm0.json", "case": tmp_path / "ONCE" / "04_ARM0.json",
             "link": tmp_path / "audit.jsonl", "nested": out / "new" / "audit.jsonl"}[place]
    if place == "link":
        audit.symlink_to(out / "04_arm0.json")                                      # 아직 없는 결과를 가리킨다
    if place == "case" and not (out.mkdir() or audit.parent.exists()):
        pytest.skip("대소문자를 가리는 파일시스템")
    with pytest.raises(SystemExit, match="감사 파일"):
        arms.main(_once(tmp_path, **{"audit-log": audit}))
    assert ran == [] and sent == [] and list(out.iterdir()) == []


@pytest.mark.parametrize("text", ['{\n  "case_id": "01"\n}\n', '{"case_id": "01"}\n', "[]\n", "메모\n", "\n", b"\xff\n",
                                  '{"project": {"name": "a"},\n "mode": "b"}\n', '{"project": {"name": "a"},\n', '{\n  "case_id": "01",\n', '{ "a": 1,\n',
                                  '[\n{"status": "ok"},\n{"status": "ok", "call_id": "a"}\n]\n', '[\n{"status": "ok", "call_id": "a"}\n', '{"status": "ok"}\n',
                                  '{"status": "draft",\n "a": 1}\n', '{"status": "ok",\n "a": 1}\n', '{"status": "ok"}\n{"status": "reserved", "call_id": "a"}\n',
                                  '{"status": "ok", "call_id": "job-42", "result": "ready"}\n', '{"status": "draft",\n', '{"status": "ok",\n', '{"sta', "{메모\n",
                                  '{"status": "reserved", "call_id": "job-42", "ts": "x"', '{"status": "ok", "ts": "2026-01-01T00:00:00+00:00", "prompt_sha256": "abc"}\n',
                                  '{"status": "ok", "call_id": "job-42", "prompt_sha256": "' + "a" * 64 + '"}\n',
                                  '{"status": "done", "ts": "2026-01-01T00:00:00+00:00", "prompt_sha256": "' + "a" * 64 + '"}\n'])
def test_a_file_that_is_not_an_audit_log_is_left_alone(arms, ran, sent, tmp_path, text):
    other = tmp_path / "other.jsonl"
    before = text if isinstance(text, bytes) else text.encode()
    other.write_bytes(before)
    with pytest.raises(SystemExit, match="감사 파일"):
        arms.main(_once(tmp_path, **{"audit-log": other}))
    assert ran == [] and sent == [] and other.read_bytes() == before


@pytest.mark.parametrize("cut", [None, 45, 73, 90, 200])
def test_an_audit_log_we_wrote_is_continued(tmp_path, cut):
    """요청 기록은 언제나 예약 줄로 시작한다. 그 줄을 쓰다가 끊겨도 요청 번호까지 적혔으면 알아본다."""
    log = tmp_path / "audit.jsonl"
    with log.open("a", encoding="utf-8") as f:
        llm_arm._append_line(f, {"status": "reserved", "call_id": "0f" * 16, "ts": "2026-01-01T00:00:00+00:00", "model_requested": "m", "prompt_sha256": "a" * 64})
    log.write_bytes(log.read_bytes()[:cut])
    assert llm_arm.is_audit_file(str(log))
    assert llm_arm.is_audit_file(str(Path(llm_arm.__file__).parents[2] / "evaluation/results/llm-audit.jsonl"))     # 예약 줄이 없던 예전 형식


@pytest.mark.parametrize("name", ["01_arm0.json", "scores.json", "report.md", "audit"])
@pytest.mark.parametrize("state", ["missing", "empty", "linked"])
def test_only_a_jsonl_file_can_hold_the_audit_log(arms, ran, sent, tmp_path, name, state):
    """다른 실행이 결과 파일을 만들고 본문을 쓰기 전이면 비어 있어, 내용으로는 새 감사 파일과 구별할 수 없다."""
    other = tmp_path / name
    if state != "missing":
        other.touch()
    given = tmp_path / "audit.jsonl" if state == "linked" else other
    if state == "linked":
        given.symlink_to(other)
    with pytest.raises(SystemExit, match="jsonl"):
        arms.main(_once(tmp_path, **{"audit-log": given}))
    with pytest.raises(llm_arm.AuditFailed, match="jsonl"):                          # 스크립트를 거치지 않아도 같다
        llm_arm.Chat("k", "m", audit_path=str(given)).json_call("p")
    assert ran == sent == [] and (not other.exists() if state == "missing" else other.read_bytes() == b"")


def test_a_result_saved_there_after_the_start_is_left_alone(arms, ran, sent, tmp_path, monkeypatch):
    """시작할 때는 없던 파일이 규칙을 돌리는 사이에 생긴다(다른 실행이 저장한 결과)."""
    other, run_case = tmp_path / "other.jsonl", arms.run_case

    def save_first(*args):
        run_case(*args)
        if not other.exists():
            other.write_bytes((tmp_path / "once" / "01_arm0.json").read_bytes())
    monkeypatch.setattr(arms, "run_case", save_first)
    assert arms.main(_once(tmp_path, **{"audit-log": other, "max-calls": 900})) == 1
    assert sent == [] and other.read_bytes() == (tmp_path / "once" / "01_arm0.json").read_bytes()
    assert [e["code"] for e in _read(tmp_path / "once", "01_arm1.json")["errors"]] == ["audit_failed"]


HEAD = '{"status": "reserved", "call_id": "' + "0f" * 16 + '"'


@pytest.mark.parametrize("text", [HEAD + ',\n "queue": "a"}\n', HEAD + ',\n "queue": "a"\n', HEAD + '\n}\n', HEAD + ', "ts":\n"a"}\n',
                                  HEAD + ', "ts":\n{"status": "ok", "ts": "a", "prompt_sha256": "' + "a" * 64 + '"}\n}\n',
                                  HEAD + ', "ts":\n{},\n"queue": "a"}\n', HEAD + ', "ts":\n{},\n', HEAD + ', "ts":\n{\n"status": "ok"}}\n',
                                  '{"status": "a \\" b",\n "queue": "a"}\n', '{"status": "a \\" b",\n', "{}\n", "{\n}\n", '{"status": "ok"}\n'],
                         ids=["document", "unfinished", "closed", "value", "nested", "empty_object", "empty_object_unfinished", "open_object",
                              "escaped_quote", "escaped_quote_unfinished", "empty", "empty_lines", "one_line"])
def test_a_document_that_starts_like_a_cut_reservation_is_left_alone(arms, ran, sent, tmp_path, text):
    """첫 줄만 보면 쓰다가 끊긴 예약 줄과 같은 여러 줄짜리 문서."""
    other = tmp_path / "other.jsonl"
    other.write_text(text, encoding="utf-8")
    with pytest.raises(SystemExit, match="감사 파일"):
        arms.main(_once(tmp_path, **{"audit-log": other}))
    with pytest.raises(llm_arm.AuditFailed):                                         # 스크립트를 거치지 않아도 같다
        llm_arm.Chat("k", "m", audit_path=str(other)).json_call("p")
    assert ran == sent == [] and other.read_text(encoding="utf-8") == text


RESERVED = '{"status": "reserved", "call_id": "earlier", "ts": "2026-01-01T00:00:00+00:00", "prompt_sha256": "' + "a" * 64 + '"}\n'
CUT = '{"status": "reserved", "call_id": "0f0f'


@pytest.mark.parametrize("text, used", [(CUT + "\n" + RESERVED, 2), (CUT + "\n" + HEAD + "\n" + RESERVED, 3), (CUT, 1), (RESERVED + "{\n", 2)],
                         ids=["first", "twice", "only", "last"])
def test_a_broken_line_does_not_lock_out_the_audit_file(arms, ran, sent, tmp_path, text, used):
    """쓰다가 끊긴 줄도 호출 1회로 세고 이어 쓴다."""
    audit = tmp_path / "audit.jsonl"
    audit.write_text(text, encoding="utf-8")
    assert arms.main(_once(tmp_path, cases="01", **{"max-calls": used})) == 1 and sent == []
    assert arms.main(_once(tmp_path, cases="01", out=tmp_path / "again", **{"max-calls": used + 1})) == 0 and len(sent) == 1
    assert audit.read_text(encoding="utf-8").startswith(text)


def test_the_same_audit_file_keeps_counting_in_a_later_run(arms, ran, sent, tmp_path):
    (tmp_path / "audit.jsonl").touch()
    assert arms.main(_once(tmp_path, cases="01")) == 0
    used = len(sent)
    assert used >= 1
    assert arms.main(_once(tmp_path, cases="01", out=tmp_path / "again", **{"max-calls": used})) == 1
    assert len(sent) == used


@pytest.mark.parametrize("name", ["04_arm0.json", "04_arm1.json"])
def test_an_existing_result_stops_the_run_before_any_request(arms, ran, sent, tmp_path, name):
    old = tmp_path / "once" / name
    old.parent.mkdir()
    old.write_text("옛 결과", encoding="utf-8")
    with pytest.raises(SystemExit, match=name):
        arms.main(_once(tmp_path))
    assert ran == sent == [] and old.read_text(encoding="utf-8") == "옛 결과"


def test_a_folder_that_cannot_be_written_stops_the_run_before_any_request(arms, ran, sent, tmp_path, monkeypatch):
    def refuse(*_):
        raise PermissionError
    monkeypatch.setattr(arms, "write_record", refuse)
    with pytest.raises(PermissionError):
        arms.main(_once(tmp_path))
    assert ran == [(0, "01")] and sent == []


def test_two_runs_do_not_share_an_output_folder(arms, ran, sent, tmp_path):
    (tmp_path / "once").mkdir()
    other = os.open(tmp_path / "once", os.O_RDONLY)
    try:
        fcntl.flock(other, fcntl.LOCK_EX)
        with pytest.raises(SystemExit, match="다른 실행"):
            arms.main(_once(tmp_path))
    finally:
        os.close(other)
    assert ran == sent == []


def test_without_a_key_nothing_is_written(arms, ran, sent, tmp_path, monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY")
    with pytest.raises(SystemExit, match="OPENAI_API_KEY"):
        arms.main(_once(tmp_path))
    assert ran == [] and not (tmp_path / "once").exists() and not (tmp_path / "audit.jsonl").exists()


def test_only_the_committed_cases_and_code_run(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(SCRIPTS))
    import run_poc_arms as arms
    repo = tmp_path / "repo"
    for name in ("src/rule.py", f"{arms.CASES}/01/app.py", "scripts/run_poc_arms.py", ".gitignore"):
        (repo / name).parent.mkdir(parents=True, exist_ok=True)
        (repo / name).write_text("*.local\n", encoding="utf-8")
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}

    def git(*args):
        return subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false",
                               *args], env=env, check=True, capture_output=True, text=True).stdout.strip()
    git("init", "-q")
    git("add", "-A")
    git("commit", "-qm", "a")
    monkeypatch.setattr(arms, "ROOT", repo)
    monkeypatch.setenv("GIT_DIR", str(tmp_path / "nowhere"))            # 훅 안에서 돌 때처럼
    ignored = repo / arms.CASES / "real.local"                          # Git이 무시해 변경으로 보이지 않는 실제 프로젝트 사본
    ignored.mkdir()
    (ignored / "app.py").write_text("private\n", encoding="utf-8")
    (repo / arms.CASES / "01" / "note.local").write_text("private\n", encoding="utf-8")
    commit = arms._commit()
    assert commit == git("rev-parse", "HEAD")

    root = arms._export(commit, tmp_path / "export")
    assert arms._cases(root, None) == ["01"] and [path.name for path in (root / "01").iterdir()] == ["app.py"]
    for name in ("real.local", "../../projects", "/tmp", "."):
        with pytest.raises(SystemExit, match="커밋에 없는 사례"):
            arms._cases(root, ["01", name])
    ran = []
    monkeypatch.setattr(arms, "_in_new_process", lambda args, arm, root, case, commit: ran.append((case, root)) or arms.run_case(
        args, arm, root, case, commit) is None)
    assert arms.main(["arm0", "--out", str(tmp_path / "out")]) == 0     # 전체 실행도 꺼낸 사례를 쓴다
    assert [case for case, _ in ran] == ["01"] and repo not in ran[0][1].parents

    for name in ("src/rule.py", f"{arms.CASES}/01/new.py", "scripts/run_poc_arms.py"):
        (repo / name).write_text("3\n", encoding="utf-8")
        with pytest.raises(SystemExit, match="커밋하지 않은 변경"):
            arms._commit()
        git("add", "-A")
        git("commit", "-qm", "b")
