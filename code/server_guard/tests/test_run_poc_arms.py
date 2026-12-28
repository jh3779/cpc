"""`scripts/run_poc_arms.py`. 실제 LLM은 부르지 않는다."""
import fcntl
import io
import json
import os
import shutil
import subprocess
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
    """새 프로세스를 띄우지 않고 같은 함수를 부른다. 부른 사례를 남긴다."""
    seen = []

    def run(args, case, commit):
        seen.append(case)
        arms.run_case(args, case, commit)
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


@pytest.fixture
def rules(arms, ran, tmp_path):
    """0안을 돌려 둔 폴더."""
    folder = tmp_path / "rules"
    assert arms.main(["arm0", "--out", str(folder)]) == 0
    ran.clear()
    return folder


def _once(rules, tmp_path, *extra, **changed):
    options = {"arm0": rules, "out": tmp_path / "once", "model": "m", "max-calls": 9, "audit-log": tmp_path / "audit.jsonl"} | changed
    return ["arm1", *(str(part) for name, value in options.items() for part in (f"--{name}", value)), *extra]


def _read(folder, name):
    return json.loads((folder / name).read_text(encoding="utf-8"))


def test_rules_run_in_a_new_process(arms, tmp_path):
    assert arms.main(["arm0", "--out", str(tmp_path), "--cases", "01"]) == 0
    record = _read(tmp_path, "01_arm0.json")
    assert (record["commit"], record["usage"]["calls"], record["llm_calls"]) == ("HEAD", 0, [])
    assert record["fields"]["build_tool"]["value"] == "pip"


def test_a_failed_process_stops_the_run(arms, tmp_path, capsys):
    tmp_path.chmod(0o500)                                              # 결과를 쓰지 못한다
    try:
        assert arms.main(["arm0", "--out", str(tmp_path)]) == 1
    finally:
        tmp_path.chmod(0o700)
    err = capsys.readouterr().err
    assert "01: 실행하지 못해 멈춘다" in err and "02:" not in err


def test_every_case_runs_and_plain_leaves_the_new_tools_out(arms, ran, tmp_path):
    assert arms.main(["arm0", "--out", str(tmp_path), "--plain"]) == 0
    assert ran == sorted(path.name for path in arms.CASE_ROOT.iterdir() if path.is_dir()) and len(ran) >= 4
    assert _read(tmp_path, "01_arm0.json")["fields"]["build_tool"]["status"] == "unknown"


@pytest.mark.parametrize("name", ["../../projects", "/tmp", ".", "linked"])
def test_only_the_registered_case_folders_run(arms, ran, tmp_path, monkeypatch, name):
    cases = tmp_path / "cases"
    (tmp_path / "elsewhere").mkdir()
    shutil.copytree(arms.CASE_ROOT / "01", cases / "01")
    (cases / "linked").symlink_to(tmp_path / "elsewhere")
    monkeypatch.setattr(arms, "CASE_ROOT", cases)
    with pytest.raises(SystemExit, match="없는 사례"):
        arms.main(["arm0", "--out", str(tmp_path / "out"), "--cases", "01", name])
    assert ran == []
    assert arms.main(["arm0", "--out", str(tmp_path / "out")]) == 0 and ran == ["01"]


@pytest.mark.parametrize("option", ["max-calls", "audit-log", "model", "arm0", "out"])
@pytest.mark.parametrize("value", [None, "", " "])
def test_the_model_run_needs_every_option_filled(arms, ran, rules, sent, tmp_path, option, value):
    command = _once(rules, tmp_path, **({} if value is None else {option: value}))
    if value is None:
        at = command.index(f"--{option}")
        del command[at:at + 2]
    with pytest.raises(SystemExit):
        arms.main(command)
    assert ran == sent == []


def test_the_model_run_starts_from_the_rule_results_and_stops_at_the_cap(arms, ran, rules, sent, tmp_path):
    assert arms.main(_once(rules, tmp_path, **{"max-calls": 1})) == 1
    assert ran == ["01", "02"]                                         # 상한 1회: 둘째 사례에서 멈추고 나머지는 돌리지 않는다
    assert [(body["model"], body["max_completion_tokens"]) for body in sent] == [("m", 4000)]
    assert "=== app/main.py ===\n1: import os" in sent[0]["messages"][0]["content"]
    first, second = _read(tmp_path / "once", "01_arm1.json"), _read(tmp_path / "once", "02_arm1.json")
    assert first["usage"]["calls"] == 1 and first["run_status"] == "success"
    assert first["fields"]["entry"] == _read(rules, "01_arm0.json")["fields"]["entry"]
    assert second["stop_reason"] == "calls" and [e["code"] for e in second["errors"]] == ["llm_call_cap"]


def test_an_unusable_audit_file_stops_at_the_first_case(arms, ran, rules, sent, tmp_path):
    assert arms.main(_once(rules, tmp_path, **{"audit-log": tmp_path})) == 1        # 파일 자리에 폴더
    assert ran == ["01"] and sent == []
    assert [e["code"] for e in _read(tmp_path / "once", "01_arm1.json")["errors"]] == ["audit_failed"]


def test_an_existing_result_stops_the_run_before_any_request(arms, ran, rules, sent, tmp_path):
    once = tmp_path / "once"
    once.mkdir()
    (once / "05_arm1.json").write_text("옛 결과", encoding="utf-8")
    with pytest.raises(SystemExit, match="05_arm1.json"):
        arms.main(_once(rules, tmp_path))
    assert ran == sent == [] and (once / "05_arm1.json").read_text(encoding="utf-8") == "옛 결과"


def test_two_runs_do_not_share_an_output_folder(arms, ran, rules, sent, tmp_path):
    (tmp_path / "once").mkdir()
    other = os.open(tmp_path / "once", os.O_RDONLY)
    try:
        fcntl.flock(other, fcntl.LOCK_EX)
        with pytest.raises(SystemExit, match="다른 실행"):
            arms.main(_once(rules, tmp_path))
    finally:
        os.close(other)
    assert ran == sent == []


@pytest.mark.parametrize("change", [{"case_id": "02"}, {"arm": 1}, {"commit": "0" * 40}, {"commit": "--output=x"}, None])
def test_a_rule_result_that_does_not_match_stops_the_run_before_any_request(arms, ran, rules, sent, tmp_path, change):
    path = rules / "05_arm0.json"                                       # 마지막 사례여도 첫 사례의 요청 전에 막는다
    path.write_text("{" if change is None else json.dumps(_read(rules, path.name) | change), encoding="utf-8")
    with pytest.raises(SystemExit, match="05_arm0.json"):
        arms.main(_once(rules, tmp_path))
    assert ran == sent == []


def test_without_a_key_nothing_is_written(arms, ran, rules, sent, tmp_path, monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY")
    with pytest.raises(SystemExit, match="OPENAI_API_KEY"):
        arms.main(_once(rules, tmp_path))
    assert ran == [] and not (tmp_path / "once").exists() and not (tmp_path / "audit.jsonl").exists()


def test_the_recorded_commit_is_the_code_that_ran(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(SCRIPTS))
    import run_poc_arms as arms
    repo = tmp_path / "repo"
    for name in ("src/rule.py", "tests/data/poc/cases/01/app.py", "scripts/run_poc_arms.py", "README.md"):
        (repo / name).parent.mkdir(parents=True, exist_ok=True)
        (repo / name).write_text("1\n", encoding="utf-8")
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}

    def git(*args):
        return subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false",
                               *args], env=env, check=True, capture_output=True, text=True).stdout.strip()
    git("init", "-q")
    git("add", "-A")
    git("commit", "-qm", "a")
    monkeypatch.setattr(arms, "ROOT", repo)
    monkeypatch.setenv("GIT_DIR", str(tmp_path / "nowhere"))            # 훅 안에서 돌 때처럼
    measured = arms._commit()
    assert measured == git("rev-parse", "HEAD")

    record = {"case_id": "01", "arm": 0, "commit": measured}
    (tmp_path / "01_arm0.json").write_text(json.dumps(record), encoding="utf-8")
    (repo / "README.md").write_text("2\n", encoding="utf-8")
    git("commit", "-qam", "문서만")
    assert arms._rule_record(tmp_path, "01", arms._commit()) == record  # 규칙과 사례가 같으면 이어서 쓴다
    for name in ("src/rule.py", "tests/data/poc/cases/01/new.py"):
        (repo / name).write_text("3\n", encoding="utf-8")
        with pytest.raises(SystemExit, match="커밋하지 않은 변경"):
            arms._commit()
        git("add", "-A")
        git("commit", "-qm", "b")
        with pytest.raises(SystemExit, match="규칙·사례가 다르다"):
            arms._rule_record(tmp_path, "01", arms._commit())
