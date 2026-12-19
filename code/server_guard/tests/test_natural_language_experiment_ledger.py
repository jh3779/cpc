"""합성 입력, 임시 JSONL 원장과 가짜 HTTP로 실험 호출을 검증한다."""
import asyncio
import json
import select
import stat
import subprocess
import sys
from uuid import uuid4

import httpx
import pytest

from server_guard import natural_language_experiment_ledger as ledgers
from server_guard.natural_language_client import ResponsesHTTPClient, responses_input
from server_guard.natural_language_experiment_ledger import ExperimentCallDenied, ExperimentCallLedger

PAYLOAD = responses_input("test-model", "<input>합성 요청</input>")
WORKER = """
import asyncio
import sys
from pathlib import Path
from uuid import uuid4

import httpx

from server_guard import natural_language_experiment_ledger as ledgers
from server_guard.natural_language_client import ResponsesHTTPClient, responses_input

issue, kind, path, report_lock, round_id = sys.argv[1:]
issue = int(issue)
if issue == 340:
    ledgers._FINAL_PATH = Path(path)

if report_lock == "True":
    original_flock = ledgers.fcntl.flock

    def announce_lock(fd, flags):
        print("locking", flush=True)
        return original_flock(fd, flags)

    ledgers.fcntl.flock = announce_lock

def transport(request):
    print("sent", flush=True)
    return httpx.Response(200, json={"object": "response.input_tokens", "input_tokens": 10})

ledger = ledgers.ExperimentCallLedger(issue, path=path if issue == 342 else None)
client = ResponsesHTTPClient(transport=httpx.MockTransport(transport), experiment_ledger=ledger)
payload = responses_input("test-model", "<input>synthetic</input>")
context = {"strict": False, "input_id": round_id or uuid4().hex, "repetition": 1}
try:
    if kind == "generate":
        asyncio.run(client.generate(payload, "fake-key", 100, context=context))
    else:
        asyncio.run(client.count(payload, "fake-key", context=context))
except ledgers.ExperimentCallDenied as exc:
    print(exc)
"""


def ledger_for(paths, issue):
    return ExperimentCallLedger(issue, path=paths[issue] if issue == 342 else None)


@pytest.fixture
def paths(tmp_path, monkeypatch):
    paths = {
        340: tmp_path / "cpc-experiment" / "nl-final-121.jsonl",
        342: tmp_path / "tuning-test.jsonl",
    }
    monkeypatch.setattr(ledgers, "_FINAL_PATH", paths[340])
    for issue in paths:
        ledger_for(paths, issue).initialize()
    return paths


def events(path):
    return [json.loads(line) for line in path.read_text().splitlines()][1:]


def make_client(paths, issue, requests, on_send=None):
    def handler(request):
        requests.append(request.url.path)
        if on_send is not None:
            on_send()
        if request.url.path.endswith("/input_tokens"):
            return httpx.Response(200, json={"object": "response.input_tokens", "input_tokens": 10})
        return httpx.Response(200, json={"status": "completed"})

    return ResponsesHTTPClient(
        transport=httpx.MockTransport(handler), experiment_ledger=ledger_for(paths, issue),
    )


def count(client, payload=PAYLOAD, *, round_id=None):
    return asyncio.run(client.count(payload, "fake-key", context={
        "strict": False, "input_id": round_id or uuid4().hex, "repetition": 1,
    }))


def generate(client, payload=PAYLOAD):
    return asyncio.run(client.generate(payload, "fake-key", 100, context={
        "strict": False, "input_id": uuid4().hex, "repetition": 1,
    }))


def worker_command(paths, issue, kind, *, report_lock=False, round_id=""):
    return [sys.executable, "-c", WORKER, str(issue), kind, str(paths[issue]), str(report_lock), round_id]


def another_process(paths, issue, kind="generate", *, round_id=""):
    result = subprocess.run(
        worker_command(paths, issue, kind, round_id=round_id), check=True, capture_output=True, text=True, timeout=5,
    )
    return result.stdout.splitlines()


def test_final_path_is_fixed_and_tuning_path_must_be_separate(paths):
    with pytest.raises(ExperimentCallDenied, match="^invalid_config$"):
        ExperimentCallLedger(340, path=paths[342])
    with pytest.raises(ExperimentCallDenied, match="^invalid_config$"):
        ExperimentCallLedger(342)
    with pytest.raises(ExperimentCallDenied, match="^invalid_config$"):
        ExperimentCallLedger(342, path=paths[340])
    with pytest.raises(ExperimentCallDenied, match="^invalid_config$"):
        ExperimentCallLedger(342, path=paths[340].with_suffix(".jsonl.lock"))
    assert json.loads(paths[340].read_text()) == {"version": 2, "issue": 340}
    assert json.loads(paths[342].read_text()) == {"version": 2, "issue": 342}


@pytest.mark.parametrize(("issue", "limit"), [(340, 121)])
def test_count_and_generation_records_share_ids_with_their_completions(paths, issue, limit):
    requests = []
    first = make_client(paths, issue, requests)
    assert count(first) == 10
    assert generate(first).is_success
    counted, count_done, generated, generation_done = events(paths[issue])
    assert counted["kind"] == "count" and counted["event"] == "reserved"
    assert generated["kind"] == "generate" and generated["event"] == "reserved"
    for reserved, completed in [(counted, count_done), (generated, generation_done)]:
        assert completed["event"] == "completed"
        assert completed["issue"] == reserved["issue"] == issue
        assert completed["call_id"] == reserved["call_id"]
        assert completed["kind"] == reserved["kind"]
    assert counted["call_id"] != generated["call_id"]

    restarted = make_client(paths, issue, requests)
    for _ in range(limit - 1):
        assert generate(restarted).is_success
    with pytest.raises(ExperimentCallDenied, match="^call_limit$"):
        generate(restarted)
    assert another_process(paths, issue) == ["call_limit"]
    assert count(restarted) == 10
    assert requests.count("/v1/responses") == limit
    assert requests.count("/v1/responses/input_tokens") == 2
    with pytest.raises(ExperimentCallDenied, match="^ledger_unavailable$"):
        ledger_for(paths, issue).initialize()


def test_tuning_count_limit_blocks_273rd_request_before_dispatch(paths):
    requests = []
    client = make_client(paths, 342, requests)
    for payload in (PAYLOAD, PAYLOAD | {"instructions": "second"}):
        for _ in range(136):
            assert count(client, payload) == 10
        if payload is PAYLOAD:
            with pytest.raises(ExperimentCallDenied, match="^instruction_call_limit$"):
                count(client)

    restarted = make_client(paths, 342, requests)
    with pytest.raises(ExperimentCallDenied, match="^call_limit$"):
        count(restarted)

    assert requests == ["/v1/responses/input_tokens"] * 272
    entries = [json.loads(line) for line in paths[342].read_text().splitlines()][1:]
    assert sum(entry.get("event") == "reserved" and entry.get("kind") == "count" for entry in entries) == 272


def test_tuning_generation_hash_and_round_limits(paths):
    requests = []
    client = make_client(paths, 342, requests)
    second = PAYLOAD | {"instructions": "second"}
    third = PAYLOAD | {"instructions": "third"}
    for _ in range(136):
        assert generate(client).is_success
    with pytest.raises(ExperimentCallDenied, match="^instruction_call_limit$"):
        generate(client)
    assert generate(client, second).is_success
    for send in (count, generate):
        with pytest.raises(ExperimentCallDenied, match="^instruction_hash_limit$"):
            send(client, third)
    for _ in range(135):
        assert generate(client, second).is_success
    with pytest.raises(ExperimentCallDenied, match="^call_limit$"):
        generate(client, second)
    assert requests == ["/v1/responses"] * 272


def test_tuning_duplicate_persists_across_processes_and_requires_context(paths):
    requests = []
    client = make_client(paths, 342, requests)
    with pytest.raises(ExperimentCallDenied, match="^missing_round_context$"):
        asyncio.run(client.count(PAYLOAD, "fake-key"))
    assert count(client, round_id="same") == 10
    with pytest.raises(ExperimentCallDenied, match="^duplicate_round$"):
        count(make_client(paths, 342, requests), round_id="same")
    assert another_process(paths, 342, "count", round_id="same") == ["duplicate_round"]
    assert requests == ["/v1/responses/input_tokens"]


def test_two_processes_cannot_reserve_the_last_generation(paths, monkeypatch):
    requests = []
    initial = make_client(paths, 340, requests)
    for _ in range(120):
        generate(initial)
    assert count(initial) == 10
    real_replace = ledgers.os.replace
    rival = None

    def publish_while_rival_is_waiting(staged, destination):
        nonlocal rival
        if rival is None:
            rival = subprocess.Popen(
                worker_command(paths, 340, "generate", report_lock=True),
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            )
            assert select.select([rival.stdout], [], [], 5)[0]
            assert rival.stdout.readline().strip() == "locking"
            assert rival.poll() is None
        real_replace(staged, destination)

    def while_last_call_is_in_flight():
        assert events(paths[340])[-1]["event"] == "reserved"
        output, error = rival.communicate(timeout=5)
        assert rival.returncode == 0, error
        assert output.splitlines() == ["pending_call"]

    with monkeypatch.context() as patch:
        patch.setattr(ledgers.os, "replace", publish_while_rival_is_waiting)
        try:
            assert generate(make_client(paths, 340, requests, while_last_call_is_in_flight)).is_success
        finally:
            if rival is not None and rival.poll() is None:
                rival.kill()
                rival.communicate(timeout=5)
    assert requests.count("/v1/responses") == 121
    assert another_process(paths, 340) == ["call_limit"]


@pytest.mark.parametrize("directory", [False, True])
def test_reservation_sync_failure_sends_nothing(paths, monkeypatch, directory):
    real_fsync = ledgers.os.fsync

    def fail_sync(fd):
        if stat.S_ISDIR(ledgers.os.fstat(fd).st_mode) == directory:
            raise OSError("synthetic reservation sync failure")
        real_fsync(fd)

    requests = []
    with monkeypatch.context() as patch:
        patch.setattr(ledgers.os, "fsync", fail_sync)
        with pytest.raises(ExperimentCallDenied, match="^ledger_unavailable$"):
            generate(make_client(paths, 340, requests))
    assert requests == []
    if directory:
        assert events(paths[340])[-1]["event"] == "reserved"
        assert another_process(paths, 340) == ["pending_call"]
    else:
        assert events(paths[340]) == []


@pytest.mark.parametrize(("issue", "send", "kind", "route"), [
    (340, generate, "generate", "/v1/responses"),
    (342, count, "count", "/v1/responses/input_tokens"),
])
@pytest.mark.parametrize("operation", ["fsync", "replace"])
def test_completion_write_failure_blocks_only_its_experiment(paths, monkeypatch, issue, send, kind, route, operation):
    requests = []

    def fail_write(*args):
        raise OSError("synthetic completion write failure")

    with monkeypatch.context() as patch:
        def fail_after_response_starts():
            patch.setattr(ledgers.os, operation, fail_write)

        with pytest.raises(ExperimentCallDenied, match="^ledger_unavailable$"):
            send(make_client(paths, issue, requests, fail_after_response_starts))

    assert requests == [route]
    [pending] = events(paths[issue])
    assert pending["kind"] == kind and pending["event"] == "reserved"
    restarted = make_client(paths, issue, requests)
    with pytest.raises(ExperimentCallDenied, match="^pending_call$"):
        count(restarted)
    assert another_process(paths, issue) == ["pending_call"]
    assert another_process(paths, issue, kind="count") == ["pending_call"]
    assert events(paths[issue]) == [pending]
    assert requests == [route]
    other_issue = 340 if issue == 342 else 342
    assert another_process(paths, other_issue) == ["sent"]


def test_missing_ledger_is_not_recreated_by_a_call(paths):
    paths[340].unlink()
    requests = []
    with pytest.raises(ExperimentCallDenied, match="^ledger_unavailable$"):
        count(make_client(paths, 340, requests))
    assert requests == []
    assert not paths[340].exists()


def test_mismatched_completion_or_truncated_line_blocks_dispatch(paths):
    requests = []
    path = paths[340]
    assert generate(make_client(paths, 340, requests)).is_success
    header, reserved, completed = path.read_text().splitlines()
    wrong_completion = json.dumps(json.loads(completed) | {"call_id": "different-id"})
    for bad_tail in (wrong_completion + "\n", completed[:-1]):
        path.write_text("\n".join([header, reserved, bad_tail]))
        with pytest.raises(ExperimentCallDenied, match="^ledger_unavailable$"):
            generate(make_client(paths, 340, requests))
    assert requests == ["/v1/responses"]
