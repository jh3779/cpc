"""L2 실행기(l2_run_all) 시험 — 실제 AWS를 호출하지 않는다(가짜 STS·가짜 시험 함수).

확인하는 것: 시험 이름·순서 정리, **MFA 코드 한 번으로 한 세션 공유**, 승인 없으면 코드를 묻기 전에 중단, 실제 변경 시험 앞의 확인, 실패·거부·만료 시 이후 시험 중단,
옵션 전달, 각 시험 스크립트가 세션을 받을 수 있는 형태인지."""
import argparse
import inspect
from datetime import datetime, timedelta, timezone

import pytest

from server_guard import l2_run_all as r
from server_guard.aws_session import AwsSession, SessionExpired

ROLE = "arn:aws:iam::123456789012:role/sg-cleanup-test"
MFA = "arn:aws:iam::123456789012:mfa/sg-tester"
EXPIRY = datetime(2036, 1, 1, tzinfo=timezone.utc)


class FakeSts:
    def __init__(self):
        self.calls = []

    def assume_role(self, **kw):
        self.calls.append(kw)
        return {"Credentials": {"AccessKeyId": "ASIAFAKE", "SecretAccessKey": "SECRETSECRET", "SessionToken": "TOKEN", "Expiration": EXPIRY},
                "AssumedRoleUser": {"Arn": "arn:aws:sts::123456789012:assumed-role/sg-cleanup-test/server-guard-l2"}}


class Prompt:
    def __init__(self, value="123456"):
        self.value, self.calls = value, 0

    def __call__(self):
        self.calls += 1
        return self.value


@pytest.fixture(autouse=True)
def _no_real_profile_lookup(monkeypatch):
    """전용 프로파일 이름은 설정하되(#130) 실제 `~/.aws`는 읽지 않는다 — 훅·CI에는 AWS 설정 파일이 없어 이름 있는 프로파일을 열면 `ProfileNotFound`가 난다."""
    import server_guard.aws_session as aws_mod
    real = aws_mod.boto3.Session
    monkeypatch.setattr(aws_mod.boto3, "Session", lambda *a, profile_name=None, **k: real(*a, **k))


def env(monkeypatch, *, role=True):
    for k in ("SERVER_GUARD_REGION", "SERVER_GUARD_ROLE_ARN", "SERVER_GUARD_MFA_SERIAL", "SERVER_GUARD_ACCOUNT_ID", "SERVER_GUARD_AWS_PROFILE", "SERVER_GUARD_ALLOW_REAL_AWS"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("SERVER_GUARD_REGION", "ap-southeast-2")
    if role:
        monkeypatch.setenv("SERVER_GUARD_ROLE_ARN", ROLE)
        monkeypatch.setenv("SERVER_GUARD_MFA_SERIAL", MFA)
        monkeypatch.setenv("SERVER_GUARD_ACCOUNT_ID", "123456789012")            # 승인한 시험 계정 번호(가짜) — 역할 ARN과 별도 설정
        monkeypatch.setenv("SERVER_GUARD_AWS_PROFILE", "sg-tester")              # 전용 프로파일(#130 자동 리뷰) — 없으면 세션을 만들지 않는다


def recorder(names, fail=None):
    seen, funcs = [], {}
    for n in names:
        def f(aws, a, _n=n):
            seen.append((_n, id(aws)))
            if _n == fail:
                raise RuntimeError("boom")
        funcs[n] = f
    return seen, funcs


# ---- 시험 이름과 순서 ----
def test_steps_are_normalized_to_the_safe_order_and_defaults_apply():
    assert r.parse_steps(None) == ("survey", "policy", "demo")
    assert r.parse_steps("demo, survey") == ("survey", "demo")                 # 입력 순서와 무관하게 읽기 → 변경
    assert r.parse_steps("idle,leftovers,policy") == ("policy", "leftovers", "idle")
    for bad in ("nope", "survey,nope", ",", " "):
        with pytest.raises(r.StepError):
            r.parse_steps(bad)


def test_read_only_steps_never_ask_for_confirmation_and_change_steps_always_do():
    assert set(r.CHANGES) == {"demo", "leftovers", "idle"}
    assert "survey" not in r.CHANGES and "policy" not in r.CHANGES


# ---- 세션 공유와 승인 ----
def test_one_mfa_code_creates_one_session_shared_by_every_step(monkeypatch):
    env(monkeypatch)
    sts, prompt = FakeSts(), Prompt()
    seen, funcs = recorder(["survey", "policy", "demo"])
    code = r.main(["--approve"], token_provider=prompt, sts=sts, confirm=lambda m: True, funcs=funcs)
    assert code == 0 and prompt.calls == 1 and len(sts.calls) == 1               # MFA 코드 1번, 역할 맡기 1번
    assert [n for n, _ in seen] == ["survey", "policy", "demo"]
    assert len({i for _, i in seen}) == 1                                         # 모두 같은 세션 객체


def test_without_approval_it_stops_before_the_mfa_prompt(monkeypatch, capsys):
    env(monkeypatch)
    sts, prompt = FakeSts(), Prompt()
    seen, funcs = recorder(["survey", "policy", "demo"])
    code = r.main([], token_provider=prompt, sts=sts, confirm=lambda m: True, funcs=funcs)
    assert code == 3 and prompt.calls == 0 and sts.calls == [] and seen == []
    assert "RealCallNotApproved" in capsys.readouterr().out


def test_environment_approval_works_like_the_flag(monkeypatch):
    env(monkeypatch)
    monkeypatch.setenv("SERVER_GUARD_ALLOW_REAL_AWS", "1")
    sts = FakeSts()
    seen, funcs = recorder(["survey"])
    assert r.main(["--steps", "survey"], token_provider=Prompt(), sts=sts, funcs=funcs) == 0 and len(sts.calls) == 1


def test_list_shows_the_plan_without_any_session_or_code(monkeypatch, capsys):
    env(monkeypatch)
    sts, prompt = FakeSts(), Prompt()
    assert r.main(["--list", "--steps", "survey,demo"], token_provider=prompt, sts=sts) == 0
    out = capsys.readouterr().out
    assert "계획:" in out and "통합 흐름" in out and prompt.calls == 0 and sts.calls == []


def test_a_wrong_step_name_is_rejected_before_anything_happens(monkeypatch, capsys):
    env(monkeypatch)
    prompt = Prompt()
    assert r.main(["--approve", "--steps", "survey,nope"], token_provider=prompt, sts=FakeSts()) == 2
    assert prompt.calls == 0 and "모르는 시험" in capsys.readouterr().out


# ---- 확인·실패·만료 ----
class FakeAws:
    def __init__(self, expires_in=timedelta(hours=1)):
        self.expires_at = datetime.now(timezone.utc) + expires_in

    def require_valid(self, margin=timedelta(minutes=5)):
        if self.expires_at - datetime.now(timezone.utc) < margin:
            raise SessionExpired("곧 만료")


def opts(**kw):
    return argparse.Namespace(**{"encrypted": False, "trail_wait": 900, "idle_minutes": 5, **kw})


def test_a_denied_confirmation_stops_the_change_step_and_everything_after_it():
    seen, funcs = recorder(list(r.STEPS))
    asked = []
    res = r.run_steps(("survey", "policy", "demo", "idle"), FakeAws(), opts(), funcs=funcs, confirm=lambda m: (asked.append(m), False)[1])
    assert [n for n, _ in seen] == ["survey", "policy"]                           # 읽기까지만 실행
    assert [x.status for x in res] == ["완료", "완료", "건너뜀(확인 거부)", "실행 안 함"]
    assert len(asked) == 1 and "통합 흐름" in asked[0] and "실제 변경" in asked[0]


def test_confirmation_is_asked_for_each_change_step_but_never_for_read_steps():
    seen, funcs = recorder(list(r.STEPS))
    asked = []
    r.run_steps(r.STEPS, FakeAws(), opts(), funcs=funcs, confirm=lambda m: (asked.append(m), True)[1])
    assert len(asked) == 3 and [n for n, _ in seen] == list(r.STEPS)


def test_a_failing_step_stops_the_rest_and_is_reported():
    seen, funcs = recorder(["survey", "policy", "demo"], fail="policy")
    res = r.run_steps(("survey", "policy", "demo"), FakeAws(), opts(), funcs=funcs, confirm=lambda m: True)
    assert [x.status for x in res] == ["완료", "실패", "실행 안 함"] and "RuntimeError" in res[1].detail
    assert [n for n, _ in seen] == ["survey", "policy"]
    text = r.summary(res)
    assert "실패" in text and "실행 안 함" in text


def test_a_session_about_to_expire_prevents_the_next_step_from_starting():
    seen, funcs = recorder(["survey", "policy"])
    res = r.run_steps(("survey", "policy"), FakeAws(expires_in=timedelta(minutes=3)), opts(), funcs=funcs, confirm=lambda m: True)
    assert seen == [] and res[0].status == "실패" and "SessionExpired" in res[0].detail and res[1].status == "실행 안 함"


def test_main_returns_nonzero_when_any_step_did_not_complete(monkeypatch):
    env(monkeypatch)
    seen, funcs = recorder(["survey", "policy", "demo"], fail="survey")
    assert r.main(["--approve"], token_provider=Prompt(), sts=FakeSts(), confirm=lambda m: True, funcs=funcs) == 1
    assert [n for n, _ in seen] == ["survey"]


# ---- 옵션 전달 ----
def test_demo_receives_encrypted_and_trail_wait_options(monkeypatch):
    from server_guard import l2_demo, l2_idle
    got = {}
    monkeypatch.setattr(l2_demo, "main", lambda argv=None, aws=None: got.setdefault("demo", (argv, aws)))
    monkeypatch.setattr(l2_idle, "main", lambda argv=None, aws=None: got.setdefault("idle", (argv, aws)))
    funcs = r.step_funcs()
    marker = object()
    funcs["demo"](marker, opts(encrypted=True, trail_wait=300))
    funcs["idle"](marker, opts(idle_minutes=7))
    assert got["demo"] == (["--encrypted", "--trail-wait", "300"], marker)
    assert got["idle"] == (["--idle-minutes", "7"], marker)


def test_demo_without_encrypted_has_no_encrypted_flag(monkeypatch):
    from server_guard import l2_demo
    calls = []
    monkeypatch.setattr(l2_demo, "main", lambda argv=None, aws=None: calls.append(argv))
    r.step_funcs()["demo"](object(), opts(encrypted=False, trail_wait=900))
    assert calls == [["--trail-wait", "900"]]


@pytest.mark.parametrize("module", ["l2_survey", "l2_policy_check", "l2_demo", "l2_idle", "l2_leftovers"])
def test_every_step_script_can_take_a_shared_session_and_arguments(module):
    mod = __import__(f"server_guard.{module}", fromlist=["main"])
    params = inspect.signature(mod.main).parameters
    assert list(params) == ["argv", "aws"] and all(p.default is None for p in params.values())


@pytest.mark.parametrize("missing", ["role", "mfa", "account", "both"])
def test_without_the_role_and_mfa_settings_nothing_runs_even_when_approved(monkeypatch, capsys, missing):
    """설정 파일을 불러오지 않아 역할·MFA가 비면 --approve가 있어도 세션을 만들기 전에 중단한다(기본 AWS 자격으로 실행되는 것을 막는다)."""
    env(monkeypatch, role=(missing != "both"))
    if missing == "role":
        monkeypatch.delenv("SERVER_GUARD_ROLE_ARN")
    if missing == "mfa":
        monkeypatch.delenv("SERVER_GUARD_MFA_SERIAL")
    if missing == "account":
        monkeypatch.delenv("SERVER_GUARD_ACCOUNT_ID")
    sts, prompt = FakeSts(), Prompt()
    seen, funcs = recorder(["survey", "policy", "demo"])
    built = []
    monkeypatch.setattr(r, "create_session", lambda *a, **k: built.append(1))
    code = r.main(["--approve"], token_provider=prompt, sts=sts, confirm=lambda m: True, funcs=funcs)
    assert code == 2 and built == [] and seen == [] and prompt.calls == 0 and sts.calls == []
    assert "설정이 없습니다" in capsys.readouterr().out


def test_list_still_works_without_the_settings(monkeypatch, capsys):
    env(monkeypatch, role=False)
    assert r.main(["--list"], token_provider=Prompt(), sts=FakeSts()) == 0 and "계획:" in capsys.readouterr().out


def test_plan_text_does_not_promise_confirmations_when_no_step_changes_anything(monkeypatch, capsys):
    env(monkeypatch)
    r.main(["--list", "--steps", "survey,policy"])
    out = capsys.readouterr().out
    assert "없음 (읽기·DryRun만 실행)" in out and "확인을 묻습니다" not in out
    r.main(["--list", "--steps", "survey,demo"])
    assert "확인을 묻습니다" in capsys.readouterr().out


# ---- 자동 리뷰 2차: 시험별 최소 남은 시간, SystemExit도 요약에 ----
def test_each_step_needs_enough_session_time_left_for_its_longest_run():
    from datetime import timedelta as td
    assert r.step_margin("survey") == td(minutes=5) and r.step_margin("policy") == td(minutes=5)
    assert r.step_margin("demo") == td(minutes=40)                                   # 백업 대기 최대 10분×2 + CloudTrail 대기 기본 15분 + 여유 5분
    assert r.step_margin("idle", opts(idle_minutes=30)) == td(minutes=45)


def test_a_session_with_six_minutes_left_runs_read_steps_but_never_starts_the_volume_test():
    seen, funcs = recorder(["survey", "policy", "demo"])
    res = r.run_steps(("survey", "policy", "demo"), FakeAws(expires_in=timedelta(minutes=6)), opts(), funcs=funcs, confirm=lambda m: True)
    assert [n for n, _ in seen] == ["survey", "policy"]                               # 5분 검사는 통과하지만
    assert [x.status for x in res] == ["완료", "완료", "실패"] and "SessionExpired" in res[2].detail


def test_a_step_that_exits_with_system_exit_is_summarized_and_stops_the_rest():
    def policy(aws, a):
        raise SystemExit("실패: 탐침 사용자가 정리되지 않았다")
    seen, funcs = recorder(["survey", "demo"])
    funcs["policy"] = policy
    res = r.run_steps(("survey", "policy", "demo"), FakeAws(), opts(), funcs=funcs, confirm=lambda m: True)
    assert [x.status for x in res] == ["완료", "실패", "실행 안 함"] and "SystemExit" in res[1].detail
    assert "실행 요약" in r.summary(res)


# ---- 자동 리뷰 3차: 확인 문구 범위, 확인 직후 재검사, --trail-wait 반영 ----
def test_leftovers_confirmation_text_names_the_detached_test_volume_path():
    assert "env=test 볼륨" in r.CHANGES["leftovers"] and "삭제" in r.CHANGES["leftovers"]


def test_session_time_is_checked_again_right_after_a_slow_confirmation():
    class SlowAws(FakeAws):
        def __init__(self):
            super().__init__(expires_in=timedelta(minutes=26))          # 25분 검사는 통과한다
    aws = SlowAws()
    seen, funcs = recorder(["demo"])

    def slow_yes(message):
        aws.expires_at = datetime.now(timezone.utc) + timedelta(minutes=6)    # 확인 대기 중 시간이 흘렀다
        return True
    res = r.run_steps(("demo",), aws, opts(), funcs=funcs, confirm=slow_yes)
    assert seen == [] and res[0].status == "실패" and "SessionExpired" in res[0].detail      # 볼륨을 만들기 전에 막는다


def test_a_longer_trail_wait_raises_the_demo_margin_by_the_same_amount():
    """자동 리뷰: 코드가 기다리는 최대 시간(백업 10분 + 복원 검사 10분 + CloudTrail --trail-wait)을 모두 합친 만큼 자격이 남아 있어야 한다."""
    from datetime import timedelta as td
    assert r.step_margin("demo", opts()) == td(minutes=40) == r.step_margin("demo")      # 기본(900초)
    assert r.step_margin("demo", opts(trail_wait=1800)) == td(minutes=55)
    assert r.step_margin("demo", opts(trail_wait=60)) == td(minutes=26)                  # 줄이면 그만큼 줄어든다
    assert r.step_margin("demo", opts(trail_wait=0)) == td(minutes=25)


def test_a_session_with_thirty_minutes_left_never_starts_the_volume_test_with_the_default_waits():
    seen, funcs = recorder(["demo"])
    res = r.run_steps(("demo",), FakeAws(expires_in=timedelta(minutes=30)), opts(), funcs=funcs, confirm=lambda m: True)
    assert seen == [] and res[0].status == "실패" and "SessionExpired" in res[0].detail      # 예전 25분 기준이면 시작했을 구간


def test_a_policy_mismatch_stops_the_runner_before_the_volume_test():
    from server_guard.l2_policy_check import PolicyMismatchError
    seen, funcs = recorder(["survey", "demo"])

    def policy(aws, a):
        raise PolicyMismatchError("실패: 정책 불일치 1건 — 스냅샷 삭제")
    funcs["policy"] = policy
    res = r.run_steps(("survey", "policy", "demo"), FakeAws(), opts(), funcs=funcs, confirm=lambda m: True)
    assert [n for n, _ in seen] == ["survey"]                                              # demo는 시작도 하지 않는다
    assert [x.status for x in res] == ["완료", "실패", "실행 안 함"] and "PolicyMismatchError" in res[1].detail


# ---- DEC-006 ⑥: 변경 시험을 고르면 정책 검사가 자동으로 앞에 붙는다 ----
def test_choosing_a_change_step_adds_the_policy_check_in_the_safe_order():
    assert r.with_policy_first(("demo",)) == (("policy", "demo"), True)
    assert r.with_policy_first(("idle", "survey", "leftovers")) == (("survey", "policy", "leftovers", "idle"), True)
    assert r.with_policy_first(("survey", "policy", "demo")) == (("survey", "policy", "demo"), False)       # 이미 있으면 그대로
    assert r.with_policy_first(("policy",)) == (("policy",), False) and r.with_policy_first(("survey",)) == (("survey",), False)   # 읽기만이면 더하지 않는다
    assert r.with_policy_first(()) == ((), False)


def test_the_runner_tells_the_user_when_it_added_the_policy_check(monkeypatch, capsys):
    env(monkeypatch)
    assert r.main(["--steps", "demo", "--list"]) == 0
    out = capsys.readouterr().out
    assert "정책 23건" in out and out.index("정책 23건") < out.index("통합 흐름") and "자동으로 더했습니다" in out
    assert r.main(["--steps", "survey,policy", "--list"]) == 0
    assert "자동으로 더했습니다" not in capsys.readouterr().out


def test_a_demo_only_run_executes_the_policy_check_first_and_stops_on_its_mismatch(monkeypatch):
    from server_guard.l2_policy_check import PolicyMismatchError
    env(monkeypatch)
    calls = []

    def policy(aws, a):
        calls.append("policy")
        raise PolicyMismatchError("실패: 정책 불일치 1건")
    funcs = {"policy": policy, "demo": lambda aws, a: calls.append("demo")}
    rc = r.main(["--steps", "demo", "--approve"], token_provider=lambda: "123456", sts=FakeSts(), confirm=lambda m: True, funcs=funcs)
    assert rc == 1 and calls == ["policy"]                                          # demo는 시작하지 않는다
