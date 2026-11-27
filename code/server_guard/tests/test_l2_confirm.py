"""실제 변경 시험(l2_demo·l2_idle·l2_leftovers)을 단독 실행할 때의 실행별 확인(DEC-006 ⑤, 자동 리뷰) — 가짜 입력·가짜 세션만 쓴다."""
import pytest

from server_guard import l2_demo, l2_idle, l2_leftovers
from server_guard.aws_session import ChangeNotConfirmed, require_change_confirmation

MODULES = [l2_demo, l2_idle, l2_leftovers]


@pytest.mark.parametrize("answer", ["", "n", "N", "no", "아니오", "yy", " ", "예"])
def test_anything_but_y_stops_before_a_session_is_created(answer):
    with pytest.raises(ChangeNotConfirmed):
        require_change_confirmation("변경 시험", ask=lambda m: answer)


@pytest.mark.parametrize("answer", ["y", "Y", "yes", " YES "])
def test_y_continues(answer):
    require_change_confirmation("변경 시험", ask=lambda m: answer)


def test_the_prompt_says_what_will_change():
    seen = []
    require_change_confirmation("서버를 중지하고 다시 시작합니다", ask=lambda m: seen.append(m) or "y")
    assert "서버를 중지하고 다시 시작합니다" in seen[0] and seen[0].endswith("(y/N): ")


@pytest.mark.parametrize("mod", MODULES)
def test_a_standalone_run_asks_first_and_never_creates_a_session_or_asks_for_the_mfa_code_without_a_yes(monkeypatch, mod):
    monkeypatch.setattr("builtins.input", lambda prompt="": "n")
    monkeypatch.setattr(mod, "session_from_env", lambda *a, **k: pytest.fail("확인 없이 세션을 만들었다(MFA 코드를 물었다)"))
    with pytest.raises(ChangeNotConfirmed):
        mod.main([])


@pytest.mark.parametrize("mod", MODULES)
def test_a_run_shared_by_the_runner_does_not_ask_again(monkeypatch, mod):
    """실행기(l2_run_all)는 변경 시험마다 이미 물었다 — 같은 시험을 두 번 묻지 않는다."""
    monkeypatch.setattr("builtins.input", lambda prompt="": pytest.fail("실행기가 부른 시험이 다시 물었다"))

    class Boom(Exception):
        pass

    class Aws:
        def require_valid(self, *a, **k):
            raise Boom()
    with pytest.raises(Boom):                                                        # 확인 없이 곧바로 세션 사용(여기서 중단시켜 AWS를 부르지 않는다)
        mod.main([], aws=Aws())


@pytest.mark.parametrize("mod", MODULES)
def test_the_standalone_entry_turns_a_declined_confirmation_into_an_exit_message(mod):
    import inspect
    src = inspect.getsource(mod)
    assert "ChangeNotConfirmed" in src.split('if __name__ == "__main__":')[1]
