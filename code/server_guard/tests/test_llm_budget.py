"""`Chat`에 사례별 예산과 역할 이름을 연결한 부분의 시험(#417). 네트워크로 보내지 않고 `_open`을 가짜로 바꾼다."""
import io
import json
import urllib.error

import pytest

from server_guard import llm_arm

USAGE = {"prompt_tokens": 10, "completion_tokens": 5}


class Exceeded(Exception):
    """예산 객체가 올리는 예외 대신 쓴다. `Chat`은 종류를 몰라도 그대로 올려야 한다."""


class FakeBudget:
    def __init__(self, limit=99, events=None):
        self.limit, self.reserved, self.recorded = limit, 0, []
        self.events = events if events is not None else []

    def reserve(self):
        if self.reserved >= self.limit:
            raise Exceeded("calls")
        self.reserved += 1
        self.events.append("budget")

    def record(self, usage):
        self.recorded.append(usage)


class _Resp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def answer(content='{"ok": true}', usage=USAGE):
    body = {"model": "m-1", "choices": [{"message": {"content": content}}], "usage": usage}
    return lambda: _Resp(json.dumps(body).encode())


def http_error(code):
    def raise_it():
        raise urllib.error.HTTPError("u", code, "x", {}, io.BytesIO(b"no"))
    return raise_it


@pytest.fixture
def server(monkeypatch):
    """`replies`를 차례로 돌려주는 가짜 서버. 보낸 요청 본문은 `sent`에 남는다."""
    class Server:
        replies, sent = [], []
    fake = Server()
    fake.replies, fake.sent = [], []

    def open_(req, timeout=0):
        fake.sent.append(json.loads(req.data))
        return fake.replies.pop(0)()
    monkeypatch.setattr(llm_arm, "_open", open_)
    monkeypatch.setattr(llm_arm, "_PROCESS_CALLS", 0)
    monkeypatch.setattr(llm_arm.time, "sleep", lambda s: None)
    monkeypatch.delenv("SG_LLM_MAX_CALLS", raising=False)
    monkeypatch.delenv("SG_LLM_AUDIT_LOG", raising=False)
    return fake


def lines(path):
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def test_success_reserves_once_and_records_the_usage(server):
    server.replies = [answer()]
    budget = FakeBudget()
    assert llm_arm.Chat("k", "m", budget=budget).json_call("p") == {"ok": True}
    assert (budget.reserved, budget.recorded) == (1, [USAGE])


@pytest.mark.parametrize("audited", [True, False])
def test_the_approved_cap_is_reached_only_by_calls_that_count(server, tmp_path, audited):
    chat = llm_arm.Chat("k", "m", max_calls=1, audit_path=str(tmp_path / "a.jsonl") if audited else None)
    assert chat.at_cap is False
    server.replies = [http_error(400), answer()]
    with pytest.raises(SystemExit):
        chat.json_call("p")
    assert chat.at_cap is False                                  # 과금 없이 거절돼 자리를 돌려받았다
    chat.json_call("p")
    assert chat.at_cap is True


def test_budget_is_checked_before_the_audit_reservation_and_the_request(server, monkeypatch, tmp_path):
    events, real = [], llm_arm._append_line

    def append(f, entry):
        events.append(entry["status"])
        real(f, entry)
    monkeypatch.setattr(llm_arm, "_append_line", append)
    server.replies = [lambda: (events.append("request"), answer()())[1]]
    llm_arm.Chat("k", "m", audit_path=str(tmp_path / "a.jsonl"), budget=FakeBudget(events=events)).json_call("p")
    assert events == ["budget", "reserved", "request", "ok"]


def test_exhausted_budget_sends_nothing_and_leaves_no_reservation(server, tmp_path):
    log, budget = tmp_path / "a.jsonl", FakeBudget(limit=0)
    chat = llm_arm.Chat("k", "m", audit_path=str(log), budget=budget)
    with pytest.raises(Exceeded):
        chat.json_call("p")
    assert server.sent == [] and not log.exists()               # 승인받은 전체 호출 수를 쓰지 않는다
    assert chat.call_ids == [] and budget.recorded == [] and llm_arm._PROCESS_CALLS == 0


def test_every_retry_spends_the_budget(server):
    server.replies = [http_error(503), http_error(429), answer()]
    budget = FakeBudget()
    llm_arm.Chat("k", "m", budget=budget).json_call("p")
    assert (budget.reserved, budget.recorded) == (3, [None, None, USAGE])


def test_budget_can_run_out_between_retries(server, tmp_path):
    log = tmp_path / "a.jsonl"
    server.replies = [http_error(503), answer()]
    budget = FakeBudget(limit=1)
    with pytest.raises(Exceeded):
        llm_arm.Chat("k", "m", audit_path=str(log), budget=budget).json_call("p")
    assert len(server.sent) == 1 and budget.recorded == [None]
    assert [line["status"] for line in lines(log)] == ["reserved", "error"]


@pytest.mark.parametrize("audited", [True, False])
@pytest.mark.parametrize("max_calls, error", [(1, llm_arm.CallCapReached), (2, Exceeded), (None, Exceeded)])
def test_the_approved_cap_is_reported_when_the_budget_runs_out_with_it(server, tmp_path, audited, max_calls, error):
    log = tmp_path / "a.jsonl"
    server.replies = [http_error(503), answer()]
    with pytest.raises(error):
        llm_arm.Chat("k", "m", max_calls=max_calls, audit_path=str(log) if audited else None, budget=FakeBudget(limit=1)).json_call("p")
    assert len(server.sent) == 1 and (not audited or [line["status"] for line in lines(log)] == ["reserved", "error"])


def test_a_refused_request_does_not_count_toward_the_cap_when_the_budget_stops(server, tmp_path):
    """요금 없이 거절된 요청은 전체 상한의 자리를 돌려받는다. 예산만 다 쓴 것이다."""
    server.replies = [http_error(400)]
    chat = llm_arm.Chat("k", "m", max_calls=1, audit_path=str(tmp_path / "a.jsonl"), budget=FakeBudget(limit=1))
    with pytest.raises(SystemExit):
        chat.json_call("p")
    with pytest.raises(Exceeded):
        chat.json_call("p")


@pytest.mark.parametrize("reply, error, recorded", [
    (http_error(400), SystemExit, None),                        # 서버가 거절
    (http_error(302), SystemExit, None),                        # 처리 여부를 모름
    (lambda: _Resp(b"not json"), ValueError, None),             # 응답을 읽지 못함
    (answer(content="not json"), ValueError, USAGE),            # 답이 JSON이 아니어도 쓴 양은 안다
])
def test_failed_requests_are_recorded_once(server, reply, error, recorded):
    server.replies = [reply]
    budget = FakeBudget()
    with pytest.raises(error):
        llm_arm.Chat("k", "m", budget=budget).json_call("p")
    assert (budget.reserved, budget.recorded) == (1, [recorded])


def test_timeout_is_recorded_as_unmeasured(server):
    def timeout():
        raise TimeoutError("t")
    server.replies = [timeout]
    budget = FakeBudget()
    with pytest.raises(TimeoutError):
        llm_arm.Chat("k", "m", budget=budget).json_call("p")
    assert budget.recorded == [None]


def test_usage_is_recorded_once_when_the_completion_line_cannot_be_written(server, monkeypatch, tmp_path):
    def fail(*_):
        raise OSError("disk")
    monkeypatch.setattr(llm_arm, "_append_audit", fail)
    server.replies = [answer()]
    budget = FakeBudget()
    with pytest.raises(OSError):
        llm_arm.Chat("k", "m", audit_path=str(tmp_path / "a.jsonl"), budget=budget).json_call("p")
    assert budget.recorded == [USAGE]


def test_unsent_request_is_not_recorded_when_the_approved_cap_stops_it(server, tmp_path):
    budget = FakeBudget()
    chat = llm_arm.Chat("k", "m", max_calls=0, audit_path=str(tmp_path / "a.jsonl"), budget=budget)
    with pytest.raises(llm_arm.CallCapReached):
        chat.json_call("p")
    assert server.sent == [] and (budget.reserved, budget.recorded) == (1, [])     # 예산의 1회는 되돌리지 않는다(#459)


def test_role_is_on_the_reservation_line_even_if_the_run_stops_there(server, tmp_path):
    def killed():
        raise KeyboardInterrupt
    log = tmp_path / "a.jsonl"
    server.replies = [killed]
    with pytest.raises(KeyboardInterrupt):
        llm_arm.Chat("k", "m", audit_path=str(log), role="db_env").json_call("p")
    assert lines(log)[0]["status"] == "reserved" and lines(log)[0]["role"] == "db_env"


def test_without_the_new_arguments_the_request_and_audit_lines_are_unchanged(server, tmp_path):
    log = tmp_path / "a.jsonl"
    server.replies = [answer()]
    llm_arm.Chat("k", "m", audit_path=str(log)).json_call("p")
    assert set(server.sent[0]) == {"model", "response_format", "messages", "temperature"}
    assert set(lines(log)[0]) == {"status", "call_id", "ts", "model_requested", "prompt_sha256"}


def test_output_token_limit_is_sent_with_every_request(server):
    server.replies = [http_error(503), answer()]
    llm_arm.Chat("k", "m", max_output_tokens=300).json_call("p")
    assert [body["max_completion_tokens"] for body in server.sent] == [300, 300]


@pytest.mark.parametrize("value", [0, -1, True, 1.5, "300"])
def test_output_token_limit_must_be_a_positive_integer(value):
    with pytest.raises(ValueError):
        llm_arm.Chat("k", "m", max_output_tokens=value)


@pytest.mark.parametrize("reply, usage", [(answer(content="not json"), USAGE), (http_error(503), None)])
def test_audit_line_is_kept_even_if_the_budget_cannot_record(server, tmp_path, reply, usage):
    class Broken(FakeBudget):
        def record(self, usage):
            super().record(usage)
            raise OSError("budget")
    log, budget = tmp_path / "a.jsonl", Broken()
    server.replies = [reply, answer()]
    with pytest.raises(OSError, match="budget") as error:
        llm_arm.Chat("k", "m", audit_path=str(log), budget=budget).json_call("p")
    assert [line["status"] for line in lines(log)] == ["reserved", "error"] and lines(log)[1].get("usage") == usage
    assert len(server.sent) == 1 and budget.recorded == [usage]      # 더 보내지 않는다
    assert error.value.__context__ is not None                       # 원래 요청 오류도 함께 보인다


def test_budget_is_recorded_even_if_the_audit_step_is_interrupted(server, monkeypatch):
    def interrupted(*a):
        raise KeyboardInterrupt
    monkeypatch.setattr(llm_arm.Chat, "_finish_error", interrupted)
    server.replies = [answer(content="not json")]
    budget = FakeBudget()
    with pytest.raises(KeyboardInterrupt):
        llm_arm.Chat("k", "m", budget=budget).json_call("p")
    assert budget.recorded == [USAGE]


def test_usage_is_kept_when_the_user_stops_after_the_response(server, monkeypatch, tmp_path):
    real = json.loads

    def stop(text, **kwargs):
        if text == '{"ok": true}':                                   # 응답 본문은 읽었고 모델 답을 읽는 순간
            raise KeyboardInterrupt
        return real(text, **kwargs)
    log, budget = tmp_path / "a.jsonl", FakeBudget()
    server.replies = [answer()]
    chat = llm_arm.Chat("k", "m", audit_path=str(log), budget=budget)
    with monkeypatch.context() as m:
        m.setattr(llm_arm.json, "loads", stop)
        with pytest.raises(KeyboardInterrupt):
            chat.json_call("p")
    assert budget.recorded == [USAGE]
    assert (lines(log)[1]["billed"], lines(log)[1]["usage"]) == (True, USAGE)


@pytest.mark.parametrize("stop", [KeyboardInterrupt, OSError])
def test_usage_is_kept_when_closing_the_response_fails(server, tmp_path, stop):
    class Closing(_Resp):
        def __exit__(self, *a):
            raise stop
    log, budget = tmp_path / "a.jsonl", FakeBudget()
    server.replies = [lambda: Closing(answer()().read())]
    with pytest.raises(stop):
        llm_arm.Chat("k", "m", audit_path=str(log), budget=budget).json_call("p")
    assert budget.recorded == [USAGE]
    assert (lines(log)[1]["billed"], lines(log)[1]["usage"]) == (True, USAGE)


def test_user_stop_is_not_hidden_by_a_budget_failure(server):
    class Broken(FakeBudget):
        def record(self, usage):
            raise OSError("budget")

    def killed():
        raise KeyboardInterrupt
    server.replies = [killed]
    with pytest.raises(KeyboardInterrupt):
        llm_arm.Chat("k", "m", budget=Broken()).json_call("p")
