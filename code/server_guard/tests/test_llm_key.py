"""LLM 평가 실행기의 키 입력(D-026·K-16): 키는 **환경 변수 OPENAI_API_KEY로만** 받는다 — 파일 경로를 받는 입력은 코드에 없다.
실제 호출·네트워크는 쓰지 않는다(Chat을 가짜로 바꿔 받은 키만 확인한다)."""
import ast
import inspect
import sys
from pathlib import Path

import pytest

from server_guard import demo, llm_arm, llm_arm2

KEY = "sk-test-not-a-real-key"


def _isolate_cli_env(monkeypatch):
    """main()이 프로세스 환경 변수에 심는 값(SG_LLM_*)이 다른 시험으로 새지 않게, 시험이 끝나면 원래대로 되돌린다."""
    for name in ("SG_LLM_MAX_CALLS", "SG_LLM_AUDIT_LOG"):
        monkeypatch.setenv(name, "x")
        monkeypatch.delenv(name)


class _Stop(Exception):
    pass


def _fake_chat(seen):
    class FakeChat:
        def __init__(self, key, model, max_calls=None, audit_path=None):
            seen.append(key)
            raise _Stop

    return FakeChat


def test_environment_variable_is_used_without_any_file(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", KEY)
    assert llm_arm.load_key() == KEY


def test_load_key_takes_no_file_path():
    """키 파일 경로를 받는 인자 자체가 없다 — 호출자가 실수로 경로를 넘길 수도 없다(K-16)."""
    assert list(inspect.signature(llm_arm.load_key).parameters) == []
    with pytest.raises(TypeError):
        llm_arm.load_key("some/.env")  # type: ignore[call-arg]


def test_a_dot_env_file_in_the_working_directory_is_never_read(monkeypatch, tmp_path):
    """환경 변수가 없으면 중단한다 — 현재 폴더의 .env가 있어도 읽지 않는다(반례: 옛 방식이 조용히 되살아나는 경우)."""
    (tmp_path / ".env").write_text(f"OPENAI_API_KEY={KEY}\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    with pytest.raises(SystemExit) as e:
        llm_arm.load_key()
    assert "OPENAI_API_KEY" in str(e.value.code) and KEY not in str(e.value.code)


@pytest.mark.parametrize("empty", ["", "   "])
def test_missing_or_blank_key_stops_with_a_message_that_has_no_key(monkeypatch, empty):
    monkeypatch.setenv("OPENAI_API_KEY", empty)
    with pytest.raises(SystemExit) as e:
        llm_arm.load_key()
    assert "OPENAI_API_KEY" in str(e.value.code) and KEY not in str(e.value.code)


def test_no_code_path_passes_a_file_to_load_key():
    """src 전체에서 load_key 호출은 인자가 없어야 한다(새 호출이 경로를 다시 들여오지 못하게 하는 불변 조건)."""
    src_dir = Path(inspect.getsourcefile(llm_arm)).parent
    offenders = []
    for path in sorted(src_dir.glob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Call):
                f = node.func
                name = f.id if isinstance(f, ast.Name) else f.attr if isinstance(f, ast.Attribute) else ""
                if name == "load_key" and (node.args or node.keywords):
                    offenders.append(f"{path.name}:{node.lineno}")
    assert offenders == []


def test_llm_arm_starts_with_the_variable_alone(monkeypatch, tmp_path):
    _isolate_cli_env(monkeypatch)
    seen = []
    monkeypatch.setenv("OPENAI_API_KEY", KEY)
    monkeypatch.setattr(llm_arm, "Chat", _fake_chat(seen))
    monkeypatch.setattr(sys, "argv", ["llm_arm", "--out", str(tmp_path / "o.json")])
    with pytest.raises(_Stop):
        llm_arm.main()
    assert seen == [KEY]


def test_llm_arm2_starts_with_the_variable_alone(monkeypatch, tmp_path):
    _isolate_cli_env(monkeypatch)
    seen = []
    monkeypatch.setenv("OPENAI_API_KEY", KEY)
    monkeypatch.setattr(llm_arm2, "Chat", _fake_chat(seen))
    monkeypatch.setattr(sys, "argv", ["llm_arm2", "--judge-only", "--out", str(tmp_path / "o.json")])
    with pytest.raises(_Stop):
        llm_arm2.main()
    assert seen == [KEY]


@pytest.mark.parametrize("mod,argv", [(llm_arm, ["llm_arm"]), (llm_arm2, ["llm_arm2"])])
def test_without_key_or_file_the_run_stops_with_our_message_not_an_argument_error(monkeypatch, mod, argv):
    _isolate_cli_env(monkeypatch)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.setattr(sys, "argv", argv)
    with pytest.raises(SystemExit) as e:
        mod.main()
    assert isinstance(e.value.code, str) and "OPENAI_API_KEY" in e.value.code     # argparse의 "required"(코드 2)가 아니다


def test_demo_llm_flag_without_a_value_uses_the_variable(monkeypatch, tmp_path):
    _isolate_cli_env(monkeypatch)
    seen = []
    monkeypatch.setenv("OPENAI_API_KEY", KEY)
    monkeypatch.setattr("server_guard.llm_arm.Chat", _fake_chat(seen))
    monkeypatch.setattr(sys, "argv", ["demo", "--llm", "--out", str(tmp_path)])
    with pytest.raises(_Stop):
        demo.main()
    assert seen == [KEY]


@pytest.mark.parametrize("mod,argv", [(llm_arm, ["llm_arm", "--env", "k.env"]), (llm_arm2, ["llm_arm2", "--env", "k.env"])])
def test_the_old_env_file_option_is_gone_and_the_run_stops_before_any_chat(monkeypatch, tmp_path, capsys, mod, argv):
    """--env는 더 이상 없는 옵션이다: 인자 오류(코드 2)로 멈추고, 환경 변수가 있어도 Chat을 만들지 않는다(조용히 무시하지 않는다)."""
    _isolate_cli_env(monkeypatch)
    seen = []
    key_file = tmp_path / "k.env"
    key_file.write_text(f"OPENAI_API_KEY={KEY}\n", encoding="utf-8")
    monkeypatch.setenv("OPENAI_API_KEY", KEY)
    monkeypatch.setattr(mod, "Chat", _fake_chat(seen))
    monkeypatch.setattr(sys, "argv", [argv[0], "--env", str(key_file)])
    with pytest.raises(SystemExit) as e:
        mod.main()
    assert e.value.code == 2 and seen == []
    assert KEY not in capsys.readouterr().err


@pytest.mark.parametrize("mod", [llm_arm, llm_arm2, demo])
def test_usage_text_never_tells_people_to_pass_a_key_file(mod):
    """실행 예시(모듈 설명)가 없어진 옵션을 안내하지 않는다 — 안내와 실제 인터페이스가 어긋나면 사람이 옛 방식을 찾게 된다."""
    doc = mod.__doc__ or ""
    assert not any(bad in doc for bad in ("<.env", ".env 경로", "--env <", "--env ", "--llm [<"))


def test_demo_llm_flag_with_a_path_is_rejected_before_any_chat(monkeypatch, tmp_path, capsys):
    """데모의 --llm은 값을 받지 않는다 — 경로를 주면 인자 오류로 멈춘다(옛 방식으로 되살아나지 않는다)."""
    _isolate_cli_env(monkeypatch)
    seen = []
    key_file = tmp_path / "k.env"
    key_file.write_text(f"OPENAI_API_KEY={KEY}\n", encoding="utf-8")
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.setattr("server_guard.llm_arm.Chat", _fake_chat(seen))
    monkeypatch.setattr(sys, "argv", ["demo", "--llm", str(key_file), "--out", str(tmp_path)])
    with pytest.raises(SystemExit) as e:
        demo.main()
    assert e.value.code == 2 and seen == []
    assert KEY not in capsys.readouterr().err


# ── 호출 감사 기록과 승인 상한(D-026: 건수·모델·버전·시각·프롬프트 해시 기록, 상한 초과는 중단) ──
import hashlib
import io
import json
from datetime import datetime


class _FakeResp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def _fake_urlopen(calls, model_actual="gpt-4o-mini-2024-07-18"):
    def urlopen(req, timeout=0):
        calls.append(req)
        body = {"model": model_actual, "choices": [{"message": {"content": json.dumps({"ok": True})}}], "usage": {"total_tokens": 3}}
        return _FakeResp(json.dumps(body).encode())
    return urlopen


@pytest.fixture
def fresh_counter(monkeypatch):
    monkeypatch.setattr(llm_arm, "_PROCESS_CALLS", 0)
    _isolate_cli_env(monkeypatch)                       # 이 시험들은 실제 감사 파일을 쓰지 않는다(필요한 시험이 직접 경로를 준다)


def test_each_call_records_utc_time_models_and_prompt_hash(monkeypatch, fresh_counter):
    sent = []
    monkeypatch.setattr(llm_arm, "_open", _fake_urlopen(sent))
    chat = llm_arm.Chat(KEY, "gpt-4o-mini")
    assert chat.json_call("합성 문장") == {"ok": True}
    r = chat.record[0]
    assert r["prompt_sha256"] == hashlib.sha256("합성 문장".encode("utf-8")).hexdigest()
    assert (r["model_requested"], r["model_actual"]) == ("gpt-4o-mini", "gpt-4o-mini-2024-07-18")
    assert datetime.fromisoformat(r["ts"]).utcoffset().total_seconds() == 0
    assert chat.calls == 1 and KEY not in json.dumps(chat.record)             # 키는 기록에 남지 않는다


@pytest.mark.parametrize("choice,recorded,fails", [
    ({"finish_reason": "stop", "message": {"content": "{}"}}, "stop", False),
    ({"message": {"content": "{}"}}, None, False),                             # 알려 주지 않는 서버
    ({"finish_reason": "length", "message": {"content": '{"fields": {'}}, "length", True),
    ({"finish_reason": "length", "message": {"content": ""}}, "length", True),  # 출력 상한을 생각하는 데 다 썼다
    ({"finish_reason": "content_filter", "message": {"content": None}}, "content_filter", True),
    ({"finish_reason": {"a": 1}, "message": {"content": ""}}, None, True),
    (None, None, True),
    ("x", None, True),
])
def test_the_audit_line_tells_a_cut_off_answer_from_a_bad_one(tmp_path, monkeypatch, fresh_counter, choice, recorded, fails):
    body = {"model": "m-1", "usage": {"total_tokens": 3}, "choices": [] if choice is None else [choice]}
    monkeypatch.setattr(llm_arm, "_open", lambda req, timeout=0: _FakeResp(json.dumps(body).encode()))
    audit = tmp_path / "audit.jsonl"
    chat = llm_arm.Chat(KEY, "m", audit_path=str(audit))
    if fails:
        with pytest.raises((ValueError, LookupError, TypeError)):
            chat.json_call("문장")
    else:
        chat.json_call("문장")
    line = json.loads(audit.read_text(encoding="utf-8").splitlines()[-1])
    assert (line["status"], line["finish_reason"], line["usage"]) == ("error" if fails else "ok", recorded, {"total_tokens": 3})


@pytest.mark.parametrize("place", ["finish_reason", "model", "content", "unreadable"])
def test_a_reply_that_utf8_cannot_hold_still_leaves_its_usage(tmp_path, monkeypatch, fresh_counter, place):
    odd = "끝\ud800"                                                        # 짝이 없는 대리 문자
    body = {"model": odd if place == "model" else "m-1", "usage": {"total_tokens": 3}, "choices": [{
        "finish_reason": odd if place in ("finish_reason", "unreadable") else "stop",
        "message": {"content": "" if place == "unreadable" else json.dumps({"v": odd if place == "content" else 1})}}]}
    monkeypatch.setattr(llm_arm, "_open", lambda req, timeout=0: _FakeResp(json.dumps(body).encode()))
    audit = tmp_path / "audit.jsonl"
    chat = llm_arm.Chat(KEY, "m", audit_path=str(audit))
    if place == "unreadable":
        with pytest.raises(ValueError):
            chat.json_call("문장", strict=True)
    else:
        chat.json_call("문장", strict=True)
    lines = audit.read_text(encoding="utf-8").splitlines()
    line = json.loads(lines[-1])
    assert len(lines) == 2 and line["status"] == ("error" if place == "unreadable" else "ok")
    assert line["usage"] == {"total_tokens": 3}
    assert (line["model_actual"], line["finish_reason"]) == (body["model"], body["choices"][0]["finish_reason"])
    assert place == "unreadable" or line["output"] == json.loads(body["choices"][0]["message"]["content"])


def test_the_replay_and_result_files_are_complete_when_utf8_cannot_hold_a_reply(tmp_path, monkeypatch, fresh_counter, capsys):
    odd = "끝\ud800"
    body = {"model": "m-1", "usage": {"total_tokens": 3}, "choices": [{"finish_reason": odd, "message": {"content": json.dumps({"v": odd})}}]}
    monkeypatch.setattr(llm_arm, "_open", lambda req, timeout=0: _FakeResp(json.dumps(body).encode()))
    monkeypatch.setattr(llm_arm, "load_key", lambda: KEY)
    monkeypatch.setattr(llm_arm, "experiment_s05", lambda chat: chat.json_call("문장"))
    monkeypatch.setattr(llm_arm, "experiment_judgement", lambda chat: {})
    monkeypatch.setattr("sys.argv", ["llm_arm", "--out", str(tmp_path / "arm.json"), "--audit-log", str(tmp_path / "audit.jsonl")])
    llm_arm.main()
    saved, replay = (json.loads((tmp_path / name).read_text(encoding="utf-8")) for name in ("arm.json", "record.json"))
    assert saved["s05"] == {"v": odd} and [r["output"] for r in replay] == [{"v": odd}]
    assert "finish_reason" not in replay[0]                                    # 끝난 이유는 감사 기록에만 남긴다
    assert json.loads((tmp_path / "audit.jsonl").read_text(encoding="utf-8").splitlines()[-1])["finish_reason"] == odd
    assert json.loads(capsys.readouterr().out)["s05"] == {"v": odd}


def test_call_limit_stops_before_the_next_call_and_counts_across_chats(monkeypatch, fresh_counter):
    sent = []
    monkeypatch.setattr(llm_arm, "_open", _fake_urlopen(sent))
    a, b = llm_arm.Chat(KEY, "m", max_calls=2), llm_arm.Chat(KEY, "m", max_calls=2)
    a.json_call("1"); b.json_call("2")                                         # 서로 다른 Chat이어도 프로세스 합산
    with pytest.raises(SystemExit) as e:
        a.json_call("3")
    assert "상한 2회" in str(e.value.code) and "재승인" in str(e.value.code)
    assert len(sent) == 2                                                      # 상한에 닿은 뒤에는 네트워크 요청이 나가지 않는다


def test_call_limit_can_come_from_the_environment_and_must_be_an_integer(monkeypatch, fresh_counter):
    monkeypatch.setattr(llm_arm, "_open", _fake_urlopen([]))
    monkeypatch.setenv("SG_LLM_MAX_CALLS", "1")
    chat = llm_arm.Chat(KEY, "m")
    chat.json_call("1")
    with pytest.raises(SystemExit):
        chat.json_call("2")
    monkeypatch.setenv("SG_LLM_MAX_CALLS", "일흔여덟")
    with pytest.raises(SystemExit):
        llm_arm.Chat(KEY, "m")


def test_without_a_limit_nothing_is_enforced(monkeypatch, fresh_counter):
    monkeypatch.setattr(llm_arm, "_open", _fake_urlopen([]))
    chat = llm_arm.Chat(KEY, "m")
    for i in range(5):
        chat.json_call(str(i))
    assert chat.calls == 5


def test_llm_arm2_cli_limit_applies_to_every_chat_it_creates(monkeypatch, tmp_path, fresh_counter):
    _isolate_cli_env(monkeypatch)
    monkeypatch.setenv("OPENAI_API_KEY", KEY)
    monkeypatch.setattr(sys, "argv", ["llm_arm2", "--judge-only", "--max-calls", "7", "--out", str(tmp_path / "o.json")])
    seen = []

    def fake_chat(key, model):
        seen.append(llm_arm.Chat(key, model).max_calls)
        raise _Stop
    monkeypatch.setattr(llm_arm2, "Chat", fake_chat)
    with pytest.raises(_Stop):
        llm_arm2.main()
    assert seen == [7]


# ── 병렬 호출의 원자적 상한, 중단·오류에도 남는 감사 기록(자동 리뷰 #84 3차) ──
import threading
import time
import urllib.error


def test_parallel_calls_never_pass_the_limit(monkeypatch, fresh_counter):
    sent = []

    def slow(req, timeout=0):
        time.sleep(0.02)                                                       # 확인과 증가 사이에 다른 호출이 끼어들 틈을 크게 만든다
        return _fake_urlopen(sent)(req, timeout)
    monkeypatch.setattr(llm_arm, "_open", slow)
    chats = [llm_arm.Chat(KEY, "m", max_calls=5) for _ in range(12)]
    outcome = []

    def run(c):
        try:
            c.json_call("x"); outcome.append("ok")
        except SystemExit:
            outcome.append("stopped")
    ts = [threading.Thread(target=run, args=(c,)) for c in chats]
    [t.start() for t in ts]; [t.join() for t in ts]
    assert outcome.count("ok") == 5 and outcome.count("stopped") == 7
    assert len(sent) == 5                                                      # 네트워크 요청도 정확히 5번


def test_every_call_is_appended_to_the_audit_file_even_when_the_run_is_stopped(monkeypatch, tmp_path, fresh_counter):
    sent, log = [], tmp_path / "sub" / "audit.jsonl"
    monkeypatch.setattr(llm_arm, "_open", _fake_urlopen(sent))
    chat = llm_arm.Chat(KEY, "gpt-4o-mini", max_calls=2, audit_path=str(log))
    chat.json_call("하나"); chat.json_call("둘")
    with pytest.raises(SystemExit):
        chat.json_call("셋")                                                   # 상한에 닿아 중단 — 기록 파일은 이미 두 호출을 갖고 있다
    every = [json.loads(l) for l in log.read_text(encoding="utf-8").splitlines()]
    assert [l["status"] for l in every] == ["reserved", "ok", "reserved", "ok"]        # 호출마다 요청 전 예약 → 완료(세 번째는 상한 전에 멈춰 예약도 없다)
    lines = [l for l in every if l["status"] != "reserved"]
    assert [l["prompt_sha256"] for l in lines] == [hashlib.sha256(p.encode()).hexdigest() for p in ("하나", "둘")]
    assert all(l["model_actual"] == "gpt-4o-mini-2024-07-18" and l["ts"] and l["prompt"] and KEY not in json.dumps(l) for l in lines)


def test_audit_file_can_come_from_the_environment(monkeypatch, tmp_path, fresh_counter):
    log = tmp_path / "env.jsonl"
    monkeypatch.setenv("SG_LLM_AUDIT_LOG", str(log))
    monkeypatch.setattr(llm_arm, "_open", _fake_urlopen([]))
    llm_arm.Chat(KEY, "m").json_call("p")
    assert [json.loads(l)["status"] for l in log.read_text(encoding="utf-8").splitlines()] == ["reserved", "ok"]


def test_a_failed_call_gives_the_slot_back_and_leaves_an_error_line(monkeypatch, tmp_path, fresh_counter):
    log = tmp_path / "a.jsonl"

    def boom(req, timeout=0):
        raise urllib.error.HTTPError("u", 400, "bad", {}, io.BytesIO(b"no"))
    monkeypatch.setattr(llm_arm, "_open", boom)
    chat = llm_arm.Chat(KEY, "m", max_calls=1, audit_path=str(log))
    with pytest.raises(SystemExit):
        chat.json_call("p")
    assert llm_arm._PROCESS_CALLS == 0                                          # 응답이 없던 호출은 상한을 쓰지 않는다
    monkeypatch.setattr(llm_arm, "_open", _fake_urlopen([]))
    assert chat.json_call("p") == {"ok": True}                                  # 그래서 같은 상한 안에서 다시 시도할 수 있다
    kinds = [json.loads(l) for l in log.read_text(encoding="utf-8").splitlines()]
    assert [(k["status"], k.get("billed")) for k in kinds] == [("reserved", None), ("error", False), ("reserved", None), ("ok", None)]


def test_a_billed_call_whose_answer_cannot_be_read_keeps_its_slot(monkeypatch, tmp_path, fresh_counter):
    log = tmp_path / "b.jsonl"

    def not_json(req, timeout=0):
        body = {"model": "m", "choices": [{"message": {"content": "이건 JSON이 아님"}}], "usage": {}}
        return _FakeResp(json.dumps(body).encode())
    monkeypatch.setattr(llm_arm, "_open", not_json)
    chat = llm_arm.Chat(KEY, "m", max_calls=1, audit_path=str(log))
    with pytest.raises(json.JSONDecodeError):
        chat.json_call("p")
    assert llm_arm._PROCESS_CALLS == 1                                          # 과금된 호출은 상한에서 돌려주지 않는다
    with pytest.raises(SystemExit):
        chat.json_call("p")
    assert json.loads(log.read_text(encoding="utf-8").splitlines()[1])["billed"] is True             # [0]은 요청 전 예약 줄


def test_cli_audit_log_prefers_the_flag_then_the_variable_then_the_default(monkeypatch, tmp_path, fresh_counter):
    _isolate_cli_env(monkeypatch)
    monkeypatch.setenv("OPENAI_API_KEY", KEY)
    monkeypatch.setattr(llm_arm2, "Chat", _fake_chat([]))
    monkeypatch.chdir(tmp_path)
    got = []
    for extra, env in ((["--audit-log", "a.jsonl"], "env.jsonl"), ([], "env.jsonl"), ([], None)):
        if env:
            monkeypatch.setenv("SG_LLM_AUDIT_LOG", env)
        else:
            monkeypatch.delenv("SG_LLM_AUDIT_LOG", raising=False)
        monkeypatch.setattr(sys, "argv", ["llm_arm2", "--judge-only", *extra])
        with pytest.raises(_Stop):
            llm_arm2.main()
        got.append(__import__("os").environ["SG_LLM_AUDIT_LOG"])
    assert got == ["a.jsonl", "env.jsonl", "results/llm_audit2.jsonl"]


# ── 상한은 감사 기록의 기존 호출 수부터 이어 센다 / 과금된 오류도 사용량을 남긴다(자동 리뷰 #95) ──
def _restart(monkeypatch):
    """프로그램을 새로 실행한 것과 같게: 프로세스 안의 호출 수를 비운다(감사 기록이 있으면 상한은 파일에서 다시 센다)."""
    monkeypatch.setattr(llm_arm, "_PROCESS_CALLS", 0)


def test_the_cap_continues_from_the_calls_already_in_the_audit_file(monkeypatch, tmp_path, fresh_counter):
    sent, log = [], tmp_path / "e65.jsonl"
    monkeypatch.setattr(llm_arm, "_open", _fake_urlopen(sent))
    first = llm_arm.Chat(KEY, "m", max_calls=5, audit_path=str(log))
    for i in range(3):
        first.json_call(str(i))
    _restart(monkeypatch)                                                        # 중단 뒤 다시 시작하거나 실험군을 따로 실행한 경우
    again = llm_arm.Chat(KEY, "m", max_calls=5, audit_path=str(log))
    again.json_call("4"); again.json_call("5")                                   # 남은 2회만 허용된다
    with pytest.raises(SystemExit) as e:
        again.json_call("6")
    assert "누적 5회" in str(e.value.code) and len(sent) == 5                     # 456회 상한이 재실행마다 0에서 다시 시작하지 않는다


OLD = {"ts": "2026-01-01T00:00:00+00:00", "prompt_sha256": "a" * 64}               # 예약 줄이 없던 예전 형식에도 있는 칸


def test_prior_calls_count_successes_billed_errors_and_broken_lines_but_not_unbilled_errors(monkeypatch, tmp_path, fresh_counter):
    log = tmp_path / "mix.jsonl"
    log.write_text("\n".join([
        json.dumps({"status": "ok", "prompt": "a", **OLD}),
        json.dumps({"status": "error", "billed": False, "detail": "API 오류 400"}),      # 응답이 없던 호출 — 세지 않는다
        json.dumps({"status": "error", "billed": True, "usage": {"total_tokens": 9}}),    # 과금된 오류 — 센다
        '{"status": "ok", "prompt": "쓰다가 끊긴 줄',                                   # 깨진 줄 — 호출이 있었다고 보고 센다(보수적)
        "",
    ]) + "\n", encoding="utf-8")
    assert llm_arm._prior_calls(str(log)) == 3
    assert llm_arm._prior_calls(str(tmp_path / "없는-파일.jsonl")) == 0
    monkeypatch.setattr(llm_arm, "_open", _fake_urlopen([]))
    chat = llm_arm.Chat(KEY, "m", max_calls=4, audit_path=str(log))
    chat.json_call("하나")                                                         # 3 + 1 = 4
    with pytest.raises(SystemExit):
        chat.json_call("둘")


def test_the_existing_calls_are_added_once_per_file_even_with_several_chats(monkeypatch, tmp_path, fresh_counter):
    log = tmp_path / "two.jsonl"
    log.write_text("\n".join(json.dumps({"status": "ok", **OLD}) for _ in range(2)) + "\n", encoding="utf-8")
    monkeypatch.setattr(llm_arm, "_open", _fake_urlopen([]))
    a, b = llm_arm.Chat(KEY, "m", max_calls=4, audit_path=str(log)), llm_arm.Chat(KEY, "m", max_calls=4, audit_path=str(log))
    a.json_call("1"); b.json_call("2")                                           # 2 + 1 + 1 = 4 (기존 2회를 두 번 더하지 않는다)
    with pytest.raises(SystemExit):
        a.json_call("3")


def test_an_audit_file_that_cannot_be_read_stops_the_run_instead_of_guessing(monkeypatch, tmp_path, fresh_counter):
    unreadable = tmp_path / "is-a-folder.jsonl"
    unreadable.mkdir()                                                           # 파일이 아니라 폴더 — 이전 호출 수를 알 수 없다
    sent = []
    monkeypatch.setattr(llm_arm, "_open", _fake_urlopen(sent))
    with pytest.raises(SystemExit) as e:
        llm_arm.Chat(KEY, "m", max_calls=10, audit_path=str(unreadable)).json_call("x")
    assert "읽지 못해" in str(e.value.code) and sent == []                        # 네트워크 요청이 나가지 않았다


def test_without_a_cap_prior_calls_are_not_counted(monkeypatch, tmp_path, fresh_counter):
    log = tmp_path / "many.jsonl"
    log.write_text("\n".join(json.dumps({"status": "ok", **OLD}) for _ in range(500)) + "\n", encoding="utf-8")
    monkeypatch.setattr(llm_arm, "_open", _fake_urlopen([]))
    chat = llm_arm.Chat(KEY, "m", audit_path=str(log))                           # 상한이 없으면 기록 수와 무관하다
    assert chat.json_call("x") == {"ok": True}


def test_a_billed_call_whose_answer_cannot_be_read_keeps_its_usage_and_model_in_the_error_line(monkeypatch, tmp_path, fresh_counter):
    log = tmp_path / "usage.jsonl"

    def not_json(req, timeout=0):
        body = {"model": "gpt-4o-mini-2024-07-18", "choices": [{"message": {"content": "JSON이 아님"}}], "usage": {"total_tokens": 3, "prompt_tokens": 2}}
        return _FakeResp(json.dumps(body).encode())
    monkeypatch.setattr(llm_arm, "_open", not_json)
    chat = llm_arm.Chat(KEY, "gpt-4o-mini", max_calls=1, audit_path=str(log))
    with pytest.raises(json.JSONDecodeError):
        chat.json_call("p")
    line = json.loads(log.read_text(encoding="utf-8").splitlines()[1])                               # [0]은 요청 전 예약 줄
    assert line["status"] == "error" and line["billed"] is True
    assert line["usage"] == {"total_tokens": 3, "prompt_tokens": 2} and line["model_actual"] == "gpt-4o-mini-2024-07-18"   # 사후 합계가 실제보다 작아지지 않는다


# ── 과금 호출의 영속 예약(#183 자동 리뷰 b7e4e63 필수 보완) ──
# W1 감사 기록이 있으면 요청 전에 예약 줄을 쓰고 디스크에 확정한다. 예약을 쓰지 못하면 요청을 보내지 않는다.
# W2 예약은 서버가 HTTP 오류로 확실히 거절했을 때만 풀린다. 응답을 받은 뒤 기록 실패·시간 초과·연결 오류(요청이 나갔을 수 있음)·강제 종료는 계속 센다.
# W3 재시작 때 풀리지 않은 예약과 예전 형식(예약 없는) 기록을 함께 세되 한 호출을 두 번 세지 않는다.
def _lines(log):
    return [json.loads(l) for l in log.read_text(encoding="utf-8").splitlines() if l.strip()]


def test_w1_a_reservation_is_on_disk_before_the_request_is_sent(monkeypatch, tmp_path, fresh_counter):
    log, seen = tmp_path / "w1.jsonl", []

    def look(req, timeout=0):
        seen.append(_lines(log) if log.exists() else [])                           # 요청이 나가는 순간 파일에 무엇이 있었나
        return _fake_urlopen([])(req, timeout)
    monkeypatch.setattr(llm_arm, "_open", look)
    llm_arm.Chat(KEY, "m", max_calls=3, audit_path=str(log)).json_call("하나")
    (before,) = seen
    assert [l["status"] for l in before] == ["reserved"] and before[0]["call_id"]
    assert before[0]["prompt_sha256"] == hashlib.sha256("하나".encode()).hexdigest()
    done = _lines(log)
    assert [l["status"] for l in done] == ["reserved", "ok"] and done[1]["call_id"] == before[0]["call_id"]


@pytest.mark.parametrize("cap", [None, 3])
def test_w1_if_the_reservation_cannot_be_written_no_request_is_sent(monkeypatch, tmp_path, fresh_counter, cap):
    sent, real = [], llm_arm._append_line

    def fail_reserve(f, entry):
        if entry.get("status") == "reserved":
            raise OSError("디스크 가득 참")
        real(f, entry)
    monkeypatch.setattr(llm_arm, "_append_line", fail_reserve)
    monkeypatch.setattr(llm_arm, "_open", _fake_urlopen(sent))
    with pytest.raises(SystemExit) as e:
        llm_arm.Chat(KEY, "m", max_calls=cap, audit_path=str(tmp_path / "w1b.jsonl")).json_call("x")
    assert sent == [] and "예약" in str(e.value.code)
    assert llm_arm._PROCESS_CALLS == 0                                               # 나가지 않은 호출은 상한을 쓰지 않는다


def test_w2_an_audit_write_failure_after_the_answer_keeps_the_call_counted_after_restart(monkeypatch, tmp_path, fresh_counter):
    log, sent, real = tmp_path / "w2.jsonl", [], llm_arm._append_audit

    def fail_ok(path, entry, reserved_in):
        if entry.get("status") == "ok":
            raise OSError("디스크 가득 참")                                        # 응답은 받았는데(과금) 성공 줄을 못 씀
        real(path, entry, reserved_in)
    monkeypatch.setattr(llm_arm, "_append_audit", fail_ok)
    monkeypatch.setattr(llm_arm, "_open", _fake_urlopen(sent))
    with pytest.raises(OSError):
        llm_arm.Chat(KEY, "m", max_calls=1, audit_path=str(log)).json_call("x")
    assert llm_arm._PROCESS_CALLS == 1                                               # 같은 프로세스에서도 돌려주지 않는다
    err = _lines(log)[-1]
    assert err["status"] == "error" and err["billed"] is True and err["usage"] == {"total_tokens": 3}   # 과금으로 남겨 사후 합계가 맞다
    _restart(monkeypatch)
    monkeypatch.setattr(llm_arm, "_append_audit", real)
    with pytest.raises(SystemExit):
        llm_arm.Chat(KEY, "m", max_calls=1, audit_path=str(log)).json_call("y")     # 재시작해도 상한 1회를 이미 썼다
    assert len(sent) == 1


@pytest.mark.parametrize("exc", [TimeoutError("read timed out"), urllib.error.URLError("timed out"), KeyboardInterrupt()])
def test_w2_a_failure_where_the_request_may_have_gone_out_stays_counted(monkeypatch, tmp_path, fresh_counter, exc):
    log = tmp_path / "w2b.jsonl"

    def boom(req, timeout=0):
        raise exc
    monkeypatch.setattr(llm_arm, "_open", boom)
    with pytest.raises(BaseException):
        llm_arm.Chat(KEY, "m", max_calls=5, audit_path=str(log)).json_call("x")
    assert llm_arm._PROCESS_CALLS == 1
    assert llm_arm._prior_calls(str(log)) == 1


def test_w2_a_kill_after_the_request_leaves_only_the_reservation_and_it_is_counted(tmp_path):
    log = tmp_path / "killed.jsonl"
    log.write_text(json.dumps({"status": "reserved", "call_id": "c1"}) + "\n", encoding="utf-8")   # 예약 뒤 응답 기록 전에 강제 종료
    assert llm_arm._prior_calls(str(log)) == 1


def test_w2_an_http_rejection_still_releases_the_reservation_across_restart(monkeypatch, tmp_path, fresh_counter):
    log = tmp_path / "w2c.jsonl"

    def boom(req, timeout=0):
        raise urllib.error.HTTPError("u", 401, "unauthorized", {}, io.BytesIO(b"no"))
    monkeypatch.setattr(llm_arm, "_open", boom)
    with pytest.raises(SystemExit):
        llm_arm.Chat(KEY, "m", max_calls=1, audit_path=str(log)).json_call("x")
    assert llm_arm._PROCESS_CALLS == 0 and llm_arm._prior_calls(str(log)) == 0


def test_w3_each_call_is_counted_once_across_reservation_and_completion_lines(tmp_path):
    log = tmp_path / "mix2.jsonl"
    rows = [
        {"status": "ok", "prompt": "예전 형식"},                                       # 예약 없는 예전 줄 — 1
        {"status": "reserved", "call_id": "a"}, {"status": "ok", "call_id": "a"},      # 같은 호출 — 1
        {"status": "reserved", "call_id": "b"}, {"status": "error", "billed": True, "call_id": "b"},   # 과금 오류 — 1
        {"status": "reserved", "call_id": "c"}, {"status": "error", "billed": False, "call_id": "c"},  # 거절 — 0
        {"status": "reserved", "call_id": "d"}, {"status": "error", "billed": None, "call_id": "d"},   # 알 수 없음 — 1
        {"status": "ok", "call_id": "e"},                                               # 예약 줄이 없는 완료 — 1
    ]
    log.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
    assert llm_arm._prior_calls(str(log)) == 5


# ── 요청 하나에 예약 하나·프로세스 간 상한(#188 자동 리뷰 288d1b1 필수 보완) ──
# R 재시도도 요청마다 새로 예약하고 상한을 확인한다. 처리 여부가 불확실한 429·5xx는 돌려주지 않는다(4xx 거절만 돌려줌).
# P 상한 확인 → 예약 기록은 감사 기록 파일의 OS 잠금 안에서 한 번에 한다 — 두 프로세스가 같은 마지막 자리를 함께 쓰지 못한다.
def _status_then_ok(codes, sent):
    def urlopen(req, timeout=0):
        sent.append(req)
        if len(sent) <= len(codes):
            raise urllib.error.HTTPError("u", codes[len(sent) - 1], "err", {}, io.BytesIO(b"x"))
        return _fake_urlopen([])(req, timeout)
    return urlopen


def test_r_each_retry_is_its_own_reservation(monkeypatch, tmp_path, fresh_counter):
    log, sent = tmp_path / "r.jsonl", []
    monkeypatch.setattr(llm_arm.time, "sleep", lambda s: None)
    monkeypatch.setattr(llm_arm, "_open", _status_then_ok([500, 502, 503], sent))
    assert llm_arm.Chat(KEY, "m", max_calls=10, audit_path=str(log)).json_call("x") == {"ok": True}
    assert len(sent) == 4 and [l["status"] for l in _lines(log)].count("reserved") == 4
    assert llm_arm._prior_calls(str(log)) == 4                                        # 실제 요청 4번 = 상한 4회


def test_r_retries_stop_at_the_cap(monkeypatch, tmp_path, fresh_counter):
    log, sent = tmp_path / "r2.jsonl", []
    monkeypatch.setattr(llm_arm.time, "sleep", lambda s: None)
    monkeypatch.setattr(llm_arm, "_open", _status_then_ok([500, 500, 500, 500], sent))
    with pytest.raises(SystemExit) as e:
        llm_arm.Chat(KEY, "m", max_calls=2, audit_path=str(log)).json_call("x")
    assert len(sent) == 2 and "상한" in str(e.value.code)                             # 승인 2회를 넘는 재시도는 나가지 않는다


def test_r_an_uncertain_final_status_is_not_given_back(monkeypatch, tmp_path, fresh_counter):
    log, sent = tmp_path / "r3.jsonl", []
    monkeypatch.setattr(llm_arm.time, "sleep", lambda s: None)
    monkeypatch.setattr(llm_arm, "_open", _status_then_ok([429, 429, 429, 429], sent))
    with pytest.raises(SystemExit):
        llm_arm.Chat(KEY, "m", max_calls=10, audit_path=str(log)).json_call("x")
    assert len(sent) == 4 and llm_arm._prior_calls(str(log)) == 4


RACER = r"""
import io, json, os, sys, time
sys.path.insert(0, sys.argv[1])
from server_guard import llm_arm
log, go, sent = sys.argv[2], sys.argv[3], sys.argv[4]

class R(io.BytesIO):
    def __enter__(self): return self
    def __exit__(self, *a): return False

def urlopen(req, timeout=0):
    with open(sent, "a") as f: f.write("1\n")
    time.sleep(0.3)                                    # 응답을 늦게 받아 두 프로세스가 겹치게 한다
    body = {"model": "m", "choices": [{"message": {"content": json.dumps({"ok": True})}}], "usage": {}}
    return R(json.dumps(body).encode())
llm_arm._open = urlopen
while not os.path.exists(go): time.sleep(0.005)        # 두 프로세스를 같은 순간에 출발시킨다
try:
    llm_arm.Chat("k", "m", max_calls=1, audit_path=log).json_call("x"); print("ok")
except SystemExit:
    print("stopped")
"""


def test_p_two_processes_cannot_both_take_the_last_slot(tmp_path):
    import subprocess
    log, go, sent = tmp_path / "p.jsonl", tmp_path / "go", tmp_path / "sent"
    src = str(Path(llm_arm.__file__).resolve().parents[1])
    env = {k: v for k, v in __import__("os").environ.items() if not k.startswith(("SG_LLM_", "GIT_"))}
    ps = [subprocess.Popen([sys.executable, "-c", RACER, src, str(log), str(go), str(sent)], stdout=subprocess.PIPE, text=True, env=env)
          for _ in range(2)]
    time.sleep(0.5)
    go.write_text("go")
    outs = sorted(p.communicate(timeout=30)[0].strip() for p in ps)
    assert outs == ["ok", "stopped"] and sent.read_text().count("1") == 1               # 승인 1회 → 실제 요청 1번


# ── 줄바꿈 없이 끊긴 기록 뒤에 새 줄이 합쳐지지 않게(#188 자동 리뷰 e4f4cfc 필수 보완) ──
# N 감사 기록의 마지막 바이트가 줄바꿈이 아니면(쓰는 도중 끊긴 줄) 새 줄을 쓰기 전에 줄바꿈부터 넣는다 — 깨진 줄과 새 예약이 한 줄로 합쳐져 1회로 세지지 않게.
BROKEN = '{"status": "ok", "prompt": "쓰다가 끊긴 줄'                                # 개행 없이 끝난 예전 형식 줄


def test_n_a_reservation_after_a_truncated_line_is_counted_separately(tmp_path):
    log = tmp_path / "t.jsonl"
    log.write_text(BROKEN, encoding="utf-8")
    with open(log, "a+", encoding="utf-8") as f:
        llm_arm._append_line(f, {"status": "reserved", "call_id": "x1"})
    assert llm_arm._prior_calls(str(log)) == 2                                      # 깨진 줄 1 + 결과 없는 예약 1
    assert log.read_text(encoding="utf-8").splitlines()[1].startswith('{"status": "reserved"')


def test_n_a_killed_request_after_a_truncated_line_still_stops_at_the_cap(monkeypatch, tmp_path, fresh_counter):
    log, sent = tmp_path / "t2.jsonl", []
    log.write_text(BROKEN, encoding="utf-8")

    def killed(req, timeout=0):
        sent.append(req)
        raise KeyboardInterrupt()                                                     # 요청은 나갔고 결과를 남기기 전에 끝남
    monkeypatch.setattr(llm_arm, "_open", killed)
    monkeypatch.setattr(llm_arm.Chat, "_finish_error", lambda *a, **k: None)        # 강제 종료처럼 결과 줄도 남지 않음
    with pytest.raises(KeyboardInterrupt):
        llm_arm.Chat(KEY, "m", max_calls=2, audit_path=str(log)).json_call("x")
    _restart(monkeypatch)
    monkeypatch.setattr(llm_arm, "_open", _fake_urlopen(sent))
    with pytest.raises(SystemExit):
        llm_arm.Chat(KEY, "m", max_calls=2, audit_path=str(log)).json_call("y")     # 끊긴 줄 1 + 끊긴 요청 1 = 2 → 더 보내지 않는다
    assert len(sent) == 1


def test_n_result_lines_are_also_kept_on_their_own_line(tmp_path):
    log = tmp_path / "t3.jsonl"
    log.write_text(BROKEN, encoding="utf-8")
    llm_arm._append_audit(str(log), {"status": "ok", "call_id": "y"}, log.stat())
    assert len(log.read_text(encoding="utf-8").splitlines()) == 2


# ── 거절로 돌려주는 응답은 「확실한 거절」(4xx, 408·429 제외)뿐(#188 자동 리뷰 b7aa011 선택 개선) ──
@pytest.mark.parametrize("code", [504, 501, 599, 408])
def test_r_other_server_errors_and_timeouts_are_not_given_back(monkeypatch, tmp_path, fresh_counter, code):
    log, sent = tmp_path / f"s{code}.jsonl", []
    monkeypatch.setattr(llm_arm.time, "sleep", lambda s: None)
    monkeypatch.setattr(llm_arm, "_open", _status_then_ok([code], sent))
    with pytest.raises(SystemExit):
        llm_arm.Chat(KEY, "m", max_calls=5, audit_path=str(log)).json_call("x")
    assert len(sent) == 1 and llm_arm._prior_calls(str(log)) == 1                   # 처리됐을 수 있어 돌려주지 않는다(다시 시도도 하지 않음)


# ── 돌려주는 것은 4xx 거절(408·429 제외)뿐 — 3xx 등 그 밖의 HTTP 상태도 예약을 유지(#196 자동 리뷰 d421a8d 필수 보완) ──
@pytest.mark.parametrize("code", [300, 302, 304, 399, 600])
def test_r_non_4xx_http_statuses_keep_the_reservation(monkeypatch, tmp_path, fresh_counter, code):
    log, sent = tmp_path / f"h{code}.jsonl", []
    monkeypatch.setattr(llm_arm.time, "sleep", lambda s: None)
    monkeypatch.setattr(llm_arm, "_open", _status_then_ok([code], sent))
    with pytest.raises(SystemExit):
        llm_arm.Chat(KEY, "m", max_calls=1, audit_path=str(log)).json_call("x")
    assert len(sent) == 1 and llm_arm._prior_calls(str(log)) == 1                    # 다시 시도하지 않고, 상한에서 돌려주지도 않는다
    _restart(monkeypatch)
    with pytest.raises(SystemExit):
        llm_arm.Chat(KEY, "m", max_calls=1, audit_path=str(log)).json_call("y")     # 상한 1을 이미 썼다
    assert len(sent) == 1


@pytest.mark.parametrize("code", [400, 401, 403, 404, 422, 499])
def test_r_4xx_rejections_other_than_408_429_give_the_slot_back(monkeypatch, tmp_path, fresh_counter, code):
    log, sent = tmp_path / f"r{code}.jsonl", []
    monkeypatch.setattr(llm_arm, "_open", _status_then_ok([code], sent))
    with pytest.raises(SystemExit):
        llm_arm.Chat(KEY, "m", max_calls=1, audit_path=str(log)).json_call("x")
    assert len(sent) == 1 and llm_arm._prior_calls(str(log)) == 0


# ── 리다이렉트는 따라가지 않는다(#197 자동 리뷰 7998680 필수 보완) ──
# 실제 urllib으로 확인한다: POST가 301~303을 받으면 urllib 기본 처리기는 새 요청을 만들어 따라가며 Authorization 헤더도 복사한다.
# 따라가면 예약 1회에 요청이 2번 나가고 키가 리다이렉트 대상에 전달된다. 3xx는 처리 여부를 알 수 없는 응답으로 상한에 남긴다.
@pytest.mark.parametrize("code", [301, 302, 303, 307, 308])
def test_r_redirects_are_not_followed_and_the_key_stays_home(monkeypatch, tmp_path, fresh_counter, code):
    import http.server
    hits = []

    class H(http.server.BaseHTTPRequestHandler):
        def _any(self):
            hits.append((self.command, self.path, self.headers.get("Authorization")))
            if self.path == "/v1/chat":
                self.send_response(code)
                self.send_header("Location", "/elsewhere")
                self.send_header("Content-Length", "0")
                self.end_headers()
            else:
                body = json.dumps({"model": "m", "choices": [{"message": {"content": "{}"}}], "usage": {}}).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
        do_GET = do_POST = _any

        def log_message(self, *a):
            pass
    srv = http.server.HTTPServer(("127.0.0.1", 0), H)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        monkeypatch.setattr(llm_arm, "URL", f"http://127.0.0.1:{srv.server_address[1]}/v1/chat")
        log = tmp_path / f"redir{code}.jsonl"
        with pytest.raises(SystemExit):
            llm_arm.Chat(KEY, "m", max_calls=5, audit_path=str(log)).json_call("x")
    finally:
        srv.shutdown()
        srv.server_close()
    assert [h[1] for h in hits] == ["/v1/chat"]                                     # 리다이렉트 대상에는 아무 요청도(키도) 가지 않았다
    assert llm_arm._prior_calls(str(log)) == 1                                      # 처리 여부를 알 수 없어 상한에 남는다
