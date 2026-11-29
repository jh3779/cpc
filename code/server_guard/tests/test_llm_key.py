"""LLM 평가 실행기의 키 입력(D-026): 키는 환경 변수 OPENAI_API_KEY에서 읽고, 파일은 환경 변수가 없을 때의 옛 방식일 뿐이다.
실제 호출·네트워크는 쓰지 않는다(Chat을 가짜로 바꿔 받은 키만 확인한다)."""
import sys

import pytest

from server_guard import demo, llm_arm, llm_arm2

KEY = "sk-test-not-a-real-key"


class _Stop(Exception):
    pass


def _fake_chat(seen):
    class FakeChat:
        def __init__(self, key, model):
            seen.append(key)
            raise _Stop

    return FakeChat


def test_environment_variable_is_used_without_any_file(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", KEY)
    assert llm_arm.load_key() == KEY
    assert llm_arm.load_key(None) == KEY


def test_environment_variable_wins_over_the_old_env_file(monkeypatch, tmp_path):
    f = tmp_path / ".env"
    f.write_text("OPENAI_API_KEY=sk-from-file\n", encoding="utf-8")
    monkeypatch.setenv("OPENAI_API_KEY", KEY)
    assert llm_arm.load_key(str(f)) == KEY


def test_old_env_file_is_used_only_when_the_variable_is_missing(monkeypatch, tmp_path):
    f = tmp_path / ".env"
    f.write_text('OPENAI_API_KEY="sk-from-file"\n', encoding="utf-8")
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    assert llm_arm.load_key(str(f)) == "sk-from-file"


@pytest.mark.parametrize("empty", ["", "   "])
def test_missing_or_blank_key_stops_with_a_message_that_has_no_key(monkeypatch, tmp_path, empty):
    monkeypatch.setenv("OPENAI_API_KEY", empty)
    f = tmp_path / ".env"
    f.write_text("OTHER=1\n", encoding="utf-8")
    for arg in (None, str(f)):
        with pytest.raises(SystemExit) as e:
            llm_arm.load_key(arg)
        assert "OPENAI_API_KEY" in str(e.value.code) and KEY not in str(e.value.code)


def test_llm_arm_starts_with_the_variable_alone(monkeypatch, tmp_path):
    seen = []
    monkeypatch.setenv("OPENAI_API_KEY", KEY)
    monkeypatch.setattr(llm_arm, "Chat", _fake_chat(seen))
    monkeypatch.setattr(sys, "argv", ["llm_arm", "--out", str(tmp_path / "o.json")])
    with pytest.raises(_Stop):
        llm_arm.main()
    assert seen == [KEY]


def test_llm_arm2_starts_with_the_variable_alone(monkeypatch, tmp_path):
    seen = []
    monkeypatch.setenv("OPENAI_API_KEY", KEY)
    monkeypatch.setattr(llm_arm2, "Chat", _fake_chat(seen))
    monkeypatch.setattr(sys, "argv", ["llm_arm2", "--judge-only", "--out", str(tmp_path / "o.json")])
    with pytest.raises(_Stop):
        llm_arm2.main()
    assert seen == [KEY]


@pytest.mark.parametrize("mod,argv", [(llm_arm, ["llm_arm"]), (llm_arm2, ["llm_arm2"])])
def test_without_key_or_file_the_run_stops_with_our_message_not_an_argument_error(monkeypatch, mod, argv):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.setattr(sys, "argv", argv)
    with pytest.raises(SystemExit) as e:
        mod.main()
    assert isinstance(e.value.code, str) and "OPENAI_API_KEY" in e.value.code     # argparse의 "required"(코드 2)가 아니다


def test_demo_llm_flag_without_a_value_uses_the_variable(monkeypatch, tmp_path):
    seen = []
    monkeypatch.setenv("OPENAI_API_KEY", KEY)
    monkeypatch.setattr("server_guard.llm_arm.Chat", _fake_chat(seen))
    monkeypatch.setattr(sys, "argv", ["demo", "--llm", "--out", str(tmp_path)])
    with pytest.raises(_Stop):
        demo.main()
    assert seen == [KEY]
