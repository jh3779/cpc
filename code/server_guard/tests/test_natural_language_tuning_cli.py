import asyncio
import hashlib
import json
import os
from pathlib import Path

import httpx
import pytest

from server_guard import natural_language_client as client
from server_guard import natural_language_tuning_cli as cli
from server_guard import natural_language_tuning_sample as samples
from server_guard.natural_language_experiment_comparison import planned_calls
from server_guard.natural_language_experiment_ledger import ExperimentCallDenied, ExperimentCallLedger
from test_natural_language_tuning_sample import _manifest_for, _synthetic_sample_markdown


SHA = "abcd1234" * 5
KEY = "synthetic-cli-private-marker"
MEMO = "synthetic rate confirmed"


@pytest.fixture
def local(tmp_path, monkeypatch):
    ledger = tmp_path / "ledger.jsonl"
    results = tmp_path / "results"
    monkeypatch.setattr(cli, "TUNING_LEDGER_PATH", ledger)
    monkeypatch.setattr(cli, "TUNING_RESULTS_DIR", results)
    return ledger, results


@pytest.fixture
def sample(tmp_path, monkeypatch):
    path = tmp_path / "synthetic.md"
    path.write_text(_synthetic_sample_markdown(), encoding="utf-8")
    manifest = tmp_path / "synthetic-manifest.json"
    manifest.write_text(json.dumps(_manifest_for(samples.load_tuning_sample(path))), encoding="utf-8")
    monkeypatch.setattr(samples, "_MANIFEST_PATH", manifest)
    monkeypatch.setattr(cli, "_MANIFEST_PATH", manifest)
    return path


def no_send(_):
    pytest.fail("unexpected HTTP request")


def token():
    return f"{SHA[:8]}-{cli.grading_fingerprints()['instructions_sha256'][:8]}"


def run(sample, *, handler=no_send, key=KEY, memo=MEMO, confirm=None, notice=None,
        git_probe=lambda: (SHA, False)):
    argv = ["run", "--sample", str(sample), "--confirm", token() if confirm is None else confirm,
            "--count-free-confirmed", memo]
    if notice is not None:
        argv += ["--second-run-notice", notice]
    return cli.main(argv, {"OPENAI_API_KEY": key}, transport=httpx.MockTransport(handler), git_probe=git_probe)


def init(ledger):
    ExperimentCallLedger(342, path=ledger).initialize()


def run_files(directory):
    return sorted(directory.glob("*.json"))


def entries(path):
    return [json.loads(row) for row in path.read_text(encoding="utf-8").splitlines()]


def matrix_provider(sample, requests):
    cases = samples.load_tuning_sample(sample).inputs
    schedule = iter(input_id for input_id, _ in planned_calls(
        {input_id: case.kind for input_id, case in cases.items()},
    ) for _ in range(2))

    def provider(request):
        requests.append(request.url.path)
        if request.url.path.endswith("input_tokens"):
            return count_reply()
        accepted = cases[next(schedule)].accepted[0]
        raw = json.dumps({"wants": accepted.wants, "cleanup_target": accepted.cleanup_target})
        return generation_reply(raw)

    return provider


def count_reply():
    return httpx.Response(200, json={"object": "response.input_tokens", "input_tokens": 40})


def generation_reply(raw):
    return httpx.Response(200, json={
        "status": "completed", "model": cli.TUNING_MODEL, "service_tier": "default",
        "usage": {"input_tokens": 40, "output_tokens": 10},
        "output": [{"type": "message", "role": "assistant", "status": "completed",
                    "content": [{"type": "output_text", "text": raw}]}],
    })


def unavailable_git():
    raise OSError


@pytest.mark.parametrize(("options", "reason"), [
    ({"key": ""}, "OPENAI_API_KEY"),
    ({"confirm": "wrong"}, "확인 토큰"),
    ({"memo": "  "}, "확인 메모"),
    ({"git_probe": lambda: (SHA, True)}, "작업 트리"),
    ({"git_probe": unavailable_git}, "Git 상태"),
    ({}, "초기화"),
])
def test_run_refuses_without_prerequisites(local, sample, capsys, options, reason):
    ledger, results = local
    assert run(sample, **options) == 1
    assert reason in capsys.readouterr().out
    assert not ledger.exists() and not results.exists()
    assert not ledger.with_suffix(".jsonl.lock").exists()


def test_run_rejects_changed_sample_before_side_effects(local, sample, capsys):
    ledger, results = local
    init(ledger)
    before = ledger.read_bytes()
    sample.write_bytes(sample.read_bytes() + b"\nchanged")
    assert run(sample) == 1
    assert "매니페스트 검증" in capsys.readouterr().out
    assert ledger.read_bytes() == before and not results.exists()


def test_complete_matrix_records_context_scores_and_normal_raw_response(local, sample, capsys):
    ledger, results = local
    init(ledger)
    requests = []
    provider = matrix_provider(sample, requests)
    bodies = []

    def capture(request):
        response = provider(request)
        if request.url.path.endswith("/responses"):
            bodies.append(response.content.decode())
        return response

    assert run(sample, handler=capture) == 0
    assert requests.count("/v1/responses/input_tokens") == requests.count("/v1/responses") == 136
    [path] = run_files(results)
    result = json.loads(path.read_bytes())
    assert result["run_context"] == {
        "code_sha": SHA, "count_free_confirmation": MEMO, "second_run_notice": None,
    }
    assert result["status"] == "complete"
    archive = path.with_name(result["raw_responses_file"])
    assert [row["body"] for row in entries(archive)] == bodies
    output = capsys.readouterr()
    for line, setting in zip(output.out.splitlines()[:2], ("a", "b"), strict=True):
        assert json.loads(line.partition(": ")[2]) == result["comparison"]["score_" + setting]
    assert str(path) in output.out
    assert all(KEY not in value for value in (
        output.out, output.err, path.read_text(), ledger.read_text(), archive.read_text(),
    ))
    assert run(sample) == 1
    assert "같은 지시문" in capsys.readouterr().out
    assert run_files(results) == [path]


def test_second_instruction_requires_notice_and_third_is_denied(local, sample, capsys, monkeypatch):
    ledger, results = local
    init(ledger)
    assert run(sample, handler=matrix_provider(sample, [])) == 0
    before = ledger.read_bytes()
    monkeypatch.setattr(client, "_INSTRUCTIONS", "synthetic second instruction")
    assert run(sample) == 1
    assert "--second-run-notice" in capsys.readouterr().out
    assert len(run_files(results)) == 1 and ledger.read_bytes() == before
    notice = "https://example.test/pull/342#issuecomment-1"
    requests = []
    assert run(sample, handler=matrix_provider(sample, requests), notice=notice) == 0
    assert len(requests) == 272
    assert {json.loads(p.read_bytes())["run_context"]["second_run_notice"] for p in run_files(results)} == {
        None, notice,
    }
    monkeypatch.setattr(client, "_INSTRUCTIONS", "synthetic third instruction")
    assert run(sample, notice=notice) == 1
    assert "세 번째" in capsys.readouterr().out
    assert len(run_files(results)) == 2


@pytest.mark.parametrize("phase", ["generate", "count"])
def test_transport_failure_stops_immediately(local, sample, capsys, phase):
    ledger, results = local
    init(ledger)
    requests = []

    def provider(request):
        requests.append(request.url.path)
        if request.url.path.endswith("input_tokens") and phase == "generate":
            return count_reply()
        raise httpx.ReadTimeout("synthetic timeout")

    assert run(sample, handler=provider) == 2
    assert requests == ["/v1/responses/input_tokens"] + (["/v1/responses"] if phase == "generate" else [])
    [path] = run_files(results)
    result = json.loads(path.read_bytes())
    assert result["status"] == "incomplete"
    assert result["stopped_reason"] == "timeout"
    assert "중단 사유: timeout" in capsys.readouterr().out


@pytest.mark.parametrize("escaped", [False, True])
def test_echoed_key_is_never_archived_and_leaves_pending_reservation(local, sample, capsys, escaped):
    ledger, results = local
    init(ledger)
    requests = []
    marker = "".join(chr(92) + f"u{ord(ch):04x}" for ch in KEY) if escaped else KEY

    def provider(request):
        requests.append(request.url.path)
        if request.url.path.endswith("input_tokens"):
            return count_reply()
        return httpx.Response(200, content=('{"echo":"' + marker + '"}').encode())

    assert run(sample, handler=provider) == 2
    assert requests == ["/v1/responses/input_tokens", "/v1/responses"]
    [path] = run_files(results)
    result = json.loads(path.read_bytes())
    assert result["status"] == "incomplete"
    assert result["stopped_reason"] == "raw_response_write_failed"
    archive = path.with_name(result["raw_responses_file"])
    assert archive.read_bytes() == b""
    reserved, failed = entries(ledger)[-2:]
    assert reserved["event"] == "reserved" and reserved["kind"] == "generate"
    assert failed["event"] == "execution_failed" and failed["call_id"] == reserved["call_id"]
    assert failed["details"] == {"response_status": "raw_response_write_failed"}
    fresh = ExperimentCallLedger(342, path=ledger)
    payload = cli.experiment_input(cli.TUNING_MODEL, "synthetic", strict=False)
    with pytest.raises(ExperimentCallDenied, match="^pending_call$"):
        asyncio.run(fresh.call(
            "count", no_send, payload=payload, context={
                "strict": False, "input_id": "fresh-id", "repetition": 1,
            },
        ))
    assert run(sample) == 1
    out = capsys.readouterr()
    for value in (out.out, out.err, path.read_text(), ledger.read_text(), archive.read_text()):
        assert KEY not in value and marker not in value


def test_init_ledger_creates_once(local):
    ledger, results = local
    args = ["init-ledger"]
    assert cli.main(args, {}, transport=httpx.MockTransport(no_send)) == 0
    before = ledger.read_bytes()
    assert cli.main(args, {}, transport=httpx.MockTransport(no_send)) == 1
    assert ledger.read_bytes() == before and not results.exists()


def test_preflight_is_local_and_reports_fingerprints_cost_and_token(local, sample, capsys):
    ledger, results = local
    results.mkdir()
    assert cli.main(["preflight", "--sample", str(sample)], {}, transport=httpx.MockTransport(no_send),
                    git_probe=lambda: (SHA, False)) == 0
    out = capsys.readouterr().out
    for name, value in cli.grading_fingerprints().items():
        assert f"{name}: {value}" in out
    assert hashlib.sha256(cli._MANIFEST_PATH.read_bytes()).hexdigest() in out
    assert hashlib.sha256(sample.read_bytes()).hexdigest() in out
    assert "strict만 다름: 예" in out and "$0.0626688" in out
    assert "OPENAI_API_KEY: 없음" in out and "원장: 없음" in out
    assert "결과 폴더 쓰기: 가능" in out
    assert out.splitlines()[-1] == f"실행 확인 토큰: {token()}"
    assert not ledger.exists() and not list(results.iterdir())


def test_preflight_uses_approved_external_sample_when_supplied(local, capsys):
    path = os.environ.get("CPC_NL_TUNING_SAMPLE_PATH")
    if not path:
        pytest.skip("external approved sample path not supplied")
    assert cli.main(["preflight", "--sample", str(Path(path))], {},
                    transport=httpx.MockTransport(no_send), git_probe=lambda: (SHA, False)) == 0
    assert "표본 SHA-256 일치:" in capsys.readouterr().out
