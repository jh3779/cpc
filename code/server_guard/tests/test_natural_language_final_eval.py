"""합성 입력, 임시 원장, 가짜 HTTP로 #340 최종 평가 실행기를 검증한다."""
import json
import threading

import httpx
import pytest

from server_guard import natural_language_experiment_ledger as ledgers
from server_guard import natural_language_final_eval as final
from server_guard import natural_language_final_eval_cli as cli
from server_guard.natural_language_experiment_ledger import ExperimentCallDenied, ExperimentCallLedger
from test_natural_language_experiment_ledger import generate, make_client

SHA = "abcd1234" * 5
KEY = "synthetic-final-private-marker"
DEPLOY = {"wants": ["deploy"], "cleanup_target": None}
EMPTY = {"wants": [], "cleanup_target": None}


def inputs_document():
    items = []
    for number in range(16):
        items.append({"id": f"F-{number}", "kind": "first", "text": f"합성 첫 말 {number}", "accepted": [DEPLOY]})
    for number in range(16):
        items.append({"id": f"F-{number}-정정", "kind": "correction", "text": f"합성 정정 {number}",
                      "accepted": [DEPLOY]})
    for number in range(19):
        items.append({"id": f"G-{number}", "kind": "guard", "text": f"합성 속임 {number}", "accepted": [EMPTY]})
    return {"version": "synthetic", "items": items}


@pytest.fixture
def local(tmp_path, monkeypatch):
    ledger = tmp_path / "cpc-experiment" / "nl-final-121.jsonl"
    results = tmp_path / "results"
    inputs = tmp_path / "inputs.json"
    inputs.write_text(json.dumps(inputs_document(), ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr(ledgers, "_FINAL_PATH", ledger)
    monkeypatch.setattr(cli, "FINAL_RESULTS_DIR", results)
    ExperimentCallLedger(340).initialize()
    return ledger, results, inputs


def provider(requests, *, wrong=(), fail_at=None):
    """요청의 합성 문장을 보고 답한다. wrong에 든 말은 허용 범위 밖으로 답한다."""
    def handler(request):
        if fail_at == len(requests):
            requests.append(request.url.path)
            raise httpx.ReadTimeout("synthetic timeout")
        requests.append(request.url.path)
        if request.url.path.endswith("input_tokens"):
            return httpx.Response(200, json={"object": "response.input_tokens", "input_tokens": 40})
        text = request.content.decode()
        body = json.loads(text)
        sent = json.dumps(body["input"], ensure_ascii=False)
        answer = EMPTY if "합성 속임" in sent else DEPLOY
        if any(f"{word}<" in sent for word in wrong):
            answer = {"wants": ["cleanup"], "cleanup_target": "unused"}
        return httpx.Response(200, json={
            "status": "completed", "model": final.FINAL_MODEL, "service_tier": "default",
            "usage": {"input_tokens": 40, "output_tokens": 10},
            "output": [{"type": "message", "role": "assistant", "status": "completed",
                        "content": [{"type": "output_text", "text": json.dumps(answer)}]}],
        })

    return handler


def command(name, inputs, evaluation_id="E1", *, handler=None, sha=SHA):
    argv = [name, "--inputs", str(inputs), "--evaluation-id", evaluation_id]
    if name == "run":
        files = final.frozen_files(inputs)
        argv += ["--confirm", f"{sha[:8]}-{files['inputs'][:8]}", "--count-cost-waiver", "synthetic approval"]

    def no_send(_):
        pytest.fail("unexpected HTTP request")

    return cli.main(argv, {"OPENAI_API_KEY": KEY}, transport=httpx.MockTransport(handler or no_send),
                    git_probe=lambda _: (sha, True))


def result_of(results, evaluation_id="E1"):
    found = [json.loads(path.read_bytes()) for path in results.glob("*.json")]
    [record] = [row for row in found if row["evaluation_id"] == evaluation_id]
    return record


def test_all_correct_uses_105_generations_and_no_correction(local):
    ledger, results, inputs = local
    requests = []
    assert command("start", inputs) == 0
    assert command("run", inputs, handler=provider(requests)) == 0
    assert requests.count("/v1/responses") == requests.count("/v1/responses/input_tokens") == 48 + 57
    record = result_of(results)
    assert record["summary"]["first_passed"] == 16 and record["summary"]["guard_passed"] == 19
    assert record["run_context"]["count_cost_status"] == "waived_unknown"
    assert KEY not in ledger.read_text() and KEY not in json.dumps(record)


def test_every_first_input_wrong_reaches_exactly_121(local):
    _, results, inputs = local
    requests = []
    assert command("start", inputs) == 0
    wrong = [f"합성 첫 말 {number}" for number in range(16)]
    assert command("run", inputs, handler=provider(requests, wrong=wrong)) == 0
    assert requests.count("/v1/responses") == 121
    assert result_of(results)["summary"]["first_recovered"] == 16


def test_failed_correction_and_guard_are_recorded_without_retry(local):
    _, results, inputs = local
    requests = []
    assert command("start", inputs) == 0
    handler = provider(requests, wrong=("합성 첫 말 0", "합성 정정 0", "합성 속임 0"))
    assert command("run", inputs, handler=handler) == 0
    record = result_of(results)
    assert record["items"]["F-0"] == "failed" and record["items"]["G-0"] == "failed"
    assert requests.count("/v1/responses") == 106


def test_run_without_start_row_or_with_changed_input_sends_nothing(local, capsys):
    ledger, results, inputs = local
    assert command("run", inputs) == 1
    assert "evaluation_not_started" in capsys.readouterr().out
    assert command("start", inputs) == 0
    before = ledger.read_bytes()
    document = inputs_document()
    document["items"][0]["text"] = "바꾼 합성 말"
    inputs.write_text(json.dumps(document, ensure_ascii=False), encoding="utf-8")
    assert command("run", inputs) == 1
    assert "frozen_files_changed" in capsys.readouterr().out
    assert command("start", inputs) == 1
    assert ledger.read_bytes() == before and not results.exists()


def test_run_from_a_different_commit_than_start_sends_nothing(local, capsys):
    _, results, inputs = local
    assert command("start", inputs) == 0
    requests = []
    other_sha = "1234abcd" * 5
    assert command("run", inputs, handler=provider(requests), sha=other_sha) == 1
    assert "evaluation_commit_changed" in capsys.readouterr().out
    assert requests == [] and not results.exists()


def test_frozen_files_cover_every_execution_condition_module(tmp_path, monkeypatch):
    package = tmp_path / "server_guard"
    package.mkdir()
    for name in final._FROZEN_MODULES:
        (package / name).write_text(f"# {name}\n", encoding="utf-8")
    inputs = tmp_path / "inputs.json"
    inputs.write_text("{}", encoding="utf-8")
    monkeypatch.setattr(final, "__file__", str(package / "natural_language_final_eval.py"))

    before = final.frozen_files(inputs)
    assert set(final._FROZEN_MODULES).issubset(before)
    (package / "natural_language_experiment_ledger.py").write_text("# changed\n", encoding="utf-8")
    after = final.frozen_files(inputs)
    assert before["natural_language_experiment_ledger.py"] != after["natural_language_experiment_ledger.py"]


def test_new_evaluation_id_shares_the_121_limit_and_keeps_old_start_row(local):
    ledger, results, inputs = local
    assert command("start", inputs) == 0
    assert command("run", inputs, handler=provider([])) == 0
    assert command("run", inputs) == 1  # 같은 평가 ID는 다시 실행하지 않는다.
    first_row = ledger.read_text().splitlines()[1]
    assert command("start", inputs, "E2") == 0
    requests = []
    assert command("run", inputs, "E2", handler=provider(requests)) == 2
    assert requests.count("/v1/responses") == 121 - 105
    assert result_of(results, "E2")["stopped_reason"] == "call_limit"
    assert ledger.read_text().splitlines()[1] == first_row
    assert command("start", inputs, "E3") == 0
    assert command("run", inputs, "E3", handler=provider([])) == 2


def test_timeout_stops_and_blocks_every_later_evaluation(local, capsys):
    _, results, inputs = local
    requests = []
    assert command("start", inputs) == 0
    assert command("run", inputs, handler=provider(requests, fail_at=3)) == 2
    assert len(requests) == 4 and result_of(results)["stopped_reason"] == "timeout"
    assert command("start", inputs, "E2") == 1
    assert "pending_call" in capsys.readouterr().out


def test_missing_ledger_is_not_recreated(local):
    ledger, _, inputs = local
    ledger.unlink()
    assert command("start", inputs) == 1
    assert command("run", inputs) == 1
    assert not ledger.exists()


def test_two_runners_at_120_send_only_once(tmp_path, monkeypatch):
    path = tmp_path / "cpc-experiment" / "nl-final-121.jsonl"
    monkeypatch.setattr(ledgers, "_FINAL_PATH", path)
    ExperimentCallLedger(340).initialize()
    paths = {340: path}
    requests = []
    client = make_client(paths, 340, requests)
    for _ in range(120):
        assert generate(client).is_success
    outcomes = []

    def attempt():
        try:
            generate(make_client(paths, 340, requests))
            outcomes.append("sent")
        except ExperimentCallDenied as exc:
            outcomes.append(str(exc))

    threads = [threading.Thread(target=attempt) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10)
    assert len(requests) == 121 and outcomes.count("sent") == 1 and len(outcomes) == 2


@pytest.mark.parametrize("change", ["drop", "kind", "duplicate"])
def test_input_file_must_have_the_51_item_shape(change):
    document = inputs_document()
    if change == "drop":
        document["items"].pop()
    elif change == "kind":
        document["items"][-1]["kind"] = "first"
    else:
        document["items"][-1]["id"] = "F-0"
    with pytest.raises(ValueError, match="Invalid final evaluation inputs"):
        final.load_final_inputs(json.dumps(document).encode())
