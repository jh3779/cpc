"""`scripts/run_poc_arms.py`. 실제 LLM은 부르지 않는다."""
import importlib.util
import io
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from server_guard import llm_arm

ROOT = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location("run_poc_arms", ROOT / "scripts" / "run_poc_arms.py")
arms = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(arms)

LLM = ["--model", "m", "--max-calls", "1"]


@pytest.fixture
def inline(monkeypatch):
    """자식 프로세스를 띄우지 않고 같은 인자로 부른다. 부른 사례를 남긴다."""
    ran = []

    def run(command, check):
        ran.append(command[-1])
        return SimpleNamespace(returncode=arms.main(command[2:]))
    monkeypatch.setattr(arms.subprocess, "run", run)
    return ran


def _read(folder, name):
    return json.loads((folder / name).read_text(encoding="utf-8"))


def test_rules_run_in_a_new_process_and_never_overwrite(tmp_path):
    command = ["arm0", "--commit", "abc1234", "--out", str(tmp_path), "--cases", "01"]
    assert arms.main(command) == 0
    record = _read(tmp_path, "01_arm0.json")
    assert (record["commit"], record["usage"]["calls"], record["llm_calls"]) == ("abc1234", 0, [])
    assert record["fields"]["build_tool"]["value"] == "pip"
    before = (tmp_path / "01_arm0.json").read_bytes()
    assert arms.main(command) == 1 and (tmp_path / "01_arm0.json").read_bytes() == before


def test_every_case_runs_and_plain_leaves_the_new_tools_out(tmp_path, inline):
    assert arms.main(["arm0", "--commit", "abc1234", "--out", str(tmp_path), "--plain"]) == 0
    assert inline == sorted(path.name for path in arms.CASE_ROOT.iterdir() if path.is_dir()) and len(inline) >= 4
    assert _read(tmp_path, "01_arm0.json")["fields"]["build_tool"]["status"] == "unknown"


def test_an_unknown_case_runs_nothing(tmp_path, inline):
    with pytest.raises(SystemExit):
        arms.main(["arm0", "--commit", "abc1234", "--out", str(tmp_path), "--cases", "01", "../../projects"])
    assert inline == []


@pytest.mark.parametrize("missing", ["--max-calls", "--audit-log", "--model", "--arm0"])
def test_the_model_run_needs_every_limit(tmp_path, inline, missing):
    options = {"--arm0": "x", "--model": "m", "--max-calls": "1", "--audit-log": "a", "--out": str(tmp_path)}
    del options[missing]
    with pytest.raises(SystemExit):
        arms.main(["arm1", *(part for pair in options.items() for part in pair)])
    assert inline == []


def test_the_model_run_starts_from_the_rule_results_and_stops_at_the_cap(tmp_path, inline, monkeypatch):
    sent = []

    def answer(request, timeout):
        sent.append(json.loads(request.data))
        message = {"content": json.dumps({"fields": {"env_names": {"status": "unknown"}}})}
        return io.BytesIO(json.dumps({"model": "m-1", "choices": [{"message": message}],
                                      "usage": {"prompt_tokens": 10, "completion_tokens": 5}}).encode())
    monkeypatch.setattr(llm_arm, "_open", answer)                       # `Chat`은 진짜를 쓰고 통신만 바꾼다
    monkeypatch.setattr(llm_arm, "_PROCESS_CALLS", 0)
    monkeypatch.setenv("OPENAI_API_KEY", "k")
    rules, out, audit = tmp_path / "rules", tmp_path / "once", tmp_path / "audit.jsonl"
    assert arms.main(["arm0", "--commit", "abc1234", "--out", str(rules)]) == 0
    inline.clear()
    assert arms.main(["arm1", "--arm0", str(rules), "--out", str(out), "--audit-log", str(audit), *LLM]) == 1
    assert inline == ["01", "02"]                                      # 상한 1회: 둘째 사례에서 멈추고 나머지는 돌리지 않는다
    assert [(body["model"], body["max_completion_tokens"]) for body in sent] == [("m", 4000)]
    assert "=== app/main.py ===\n1: import os" in sent[0]["messages"][0]["content"]
    first, second = _read(out, "01_arm1.json"), _read(out, "02_arm1.json")
    assert first["usage"]["calls"] == 1 and first["run_status"] == "success" and first["commit"] == "abc1234"
    assert first["fields"]["entry"] == _read(rules, "01_arm0.json")["fields"]["entry"]
    assert second["stop_reason"] == "calls" and [e["code"] for e in second["errors"]] == ["llm_call_cap"]


def test_without_a_key_nothing_is_written(tmp_path, inline, monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    rules = tmp_path / "rules"
    assert arms.main(["arm0", "--commit", "abc1234", "--out", str(rules), "--cases", "01"]) == 0
    with pytest.raises(SystemExit, match="OPENAI_API_KEY"):
        arms.main(["arm1", "--arm0", str(rules), "--out", str(tmp_path / "once"), "--audit-log", str(tmp_path / "a"), *LLM, "--cases", "01"])
    assert not (tmp_path / "once").exists() and not (tmp_path / "a").exists()
