"""리전 설정화와 MFA 역할 세션 생성(`aws_session.py`) 시험 — 실제 AWS를 호출하지 않는다(가짜 STS 클라이언트만 쓴다).

확인하는 것: 리전 우선순위·형식, 역할 맡기 인자(역할·세션 이름·1시간 이하·MFA), **승인 없이는 MFA 코드를 묻기 전에 중단**, MFA 코드 형식,
키·코드가 메시지·repr에 나오지 않음, 만료 임박 검사, L2 스크립트에 리전 문자열이 박혀 있지 않음.
시작 상태(2026-11-26(목)): 시험 환경은 시드니(`ap-southeast-2`)이고 역할은 MFA를 요구한다(이슈 #47). 실제 맡기 시험은 소유자 승인 뒤 별도다(⬜)."""
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from botocore.exceptions import ClientError

from server_guard import aws_session as aws
from server_guard.aws_session import (AwsSession, RealCallNotApproved, SessionConfig, SessionConfigError, SessionExpired,
                                      config_from_env, create_session, region_az, resolve_region, session_from_env)

ROLE = "arn:aws:iam::123456789012:role/sg-cleanup-test"
MFA = "arn:aws:iam::123456789012:mfa/sg-tester"
SECRET = "SECRETKEYVALUE0123456789abcdefABCDEF"
EXPIRY = datetime(2026, 11, 26, 12, 0, tzinfo=timezone.utc)


class FakeSts:
    def __init__(self, error: Exception | None = None):
        self.calls: list[dict] = []
        self.error = error

    def assume_role(self, **kw):
        self.calls.append(kw)
        if self.error:
            raise self.error
        return {"Credentials": {"AccessKeyId": "ASIAFAKEFAKEFAKE", "SecretAccessKey": SECRET, "SessionToken": "TOKENVALUE", "Expiration": EXPIRY}}


def cfg(**over):
    base = dict(region="ap-southeast-2", profile=None, role_arn=ROLE, mfa_serial=MFA)
    base.update(over)
    return SessionConfig(**base)


class Prompt:
    """MFA 코드를 주는 가짜 입력. 몇 번 불렸는지 센다."""
    def __init__(self, value="123456"):
        self.value, self.calls = value, 0

    def __call__(self):
        self.calls += 1
        return self.value


# ---- 리전 ----
def test_region_priority_is_argument_then_environment_then_default():
    assert resolve_region(None, {}) == "ap-northeast-2"
    assert resolve_region(None, {"SERVER_GUARD_REGION": "ap-southeast-2"}) == "ap-southeast-2"
    assert resolve_region("us-east-1", {"SERVER_GUARD_REGION": "ap-southeast-2"}) == "us-east-1"
    assert resolve_region(None, {"SERVER_GUARD_REGION": ""}) == "ap-northeast-2"           # 빈 값은 설정 없음


@pytest.mark.parametrize("bad", ["Seoul", "ap_northeast_2", "ap-northeast-2; rm -rf /", "ap-northeast", "AP-NORTHEAST-2", " ap-northeast-2", "ap-northeast-2\n"])
def test_malformed_regions_are_rejected(bad):
    with pytest.raises(SessionConfigError):
        resolve_region(bad, {})
    with pytest.raises(SessionConfigError):
        resolve_region(None, {"SERVER_GUARD_REGION": bad})


def test_region_az_follows_the_region():
    assert region_az("ap-southeast-2") == "ap-southeast-2a"
    assert region_az("ap-northeast-2", "c") == "ap-northeast-2c"
    for bad in (("ap-southeast-2", "ab"), ("ap-southeast-2", "1"), ("nowhere", "a")):
        with pytest.raises(SessionConfigError):
            region_az(*bad)


def test_scripts_do_not_hardcode_a_region():
    """L2 스크립트와 실제 AWS 시험 코드 안에 리전 문자열이 박혀 있으면 시험 환경이 바뀔 때 엉뚱한 리전을 부른다."""
    src = Path(aws.__file__).parent
    for name in ("l2_demo.py", "l2_idle.py", "l2_leftovers.py", "l2_survey.py", "a2a_aws.py"):
        text = (src / name).read_text(encoding="utf-8")
        assert "ap-northeast-2" not in text.replace("ap-northeast-2로", ""), f"{name}에 리전 문자열이 박혀 있다"


# ---- 설정 읽기 ----
def test_config_from_env_reads_only_non_secret_settings():
    c = config_from_env({"SERVER_GUARD_REGION": "ap-southeast-2", "SERVER_GUARD_AWS_PROFILE": "sg-tester",
                         "SERVER_GUARD_ROLE_ARN": ROLE, "SERVER_GUARD_MFA_SERIAL": MFA})
    assert c == SessionConfig("ap-southeast-2", "sg-tester", ROLE, MFA)
    empty = config_from_env({})
    assert empty == SessionConfig("ap-northeast-2", None, None, None)


@pytest.mark.parametrize("env", [{"SERVER_GUARD_ROLE_ARN": "not-an-arn"}, {"SERVER_GUARD_ROLE_ARN": "arn:aws:iam::123:role/x"},
                                 {"SERVER_GUARD_MFA_SERIAL": "short"}, {"SERVER_GUARD_ROLE_ARN": ROLE + "\n"}])
def test_malformed_arns_are_rejected(env):
    with pytest.raises(SessionConfigError):
        config_from_env(env)


def test_module_never_reads_the_mfa_code_or_keys_from_the_environment():
    source = Path(aws.__file__).read_text(encoding="utf-8")
    for forbidden in ("SERVER_GUARD_MFA_TOKEN", "AWS_SECRET_ACCESS_KEY", "AWS_ACCESS_KEY_ID", "TOKEN_CODE"):
        assert forbidden not in source


# ---- 역할이 없으면 호출하지 않는다 ----
def test_session_without_a_role_makes_no_sts_call():
    sts = FakeSts()
    s = create_session(SessionConfig("ap-southeast-2"), sts=sts, token_provider=Prompt(), allow_real_calls=True)
    assert s.region == "ap-southeast-2" and s.expires_at is None and s.role_arn is None
    assert s.session.region_name == "ap-southeast-2" and sts.calls == []


# ---- 역할 맡기 ----
def test_assume_role_passes_role_mfa_and_a_one_hour_cap_then_builds_a_temporary_session():
    sts, prompt = FakeSts(), Prompt("654321")
    s = create_session(cfg(), sts=sts, token_provider=prompt, allow_real_calls=True)
    assert len(sts.calls) == 1 and prompt.calls == 1
    kw = sts.calls[0]
    assert kw == {"RoleArn": ROLE, "RoleSessionName": "server-guard-l2", "DurationSeconds": 3600, "SerialNumber": MFA, "TokenCode": "654321"}
    assert kw["DurationSeconds"] <= 3600
    creds = s.session.get_credentials()
    assert (creds.access_key, creds.token) == ("ASIAFAKEFAKEFAKE", "TOKENVALUE")
    assert s.session.region_name == "ap-southeast-2" and s.expires_at == EXPIRY and s.role_arn == ROLE


def test_repr_and_str_never_show_credentials_or_the_session_object():
    s = create_session(cfg(), sts=FakeSts(), token_provider=Prompt(), allow_real_calls=True)
    for text in (repr(s), str(s)):
        assert SECRET not in text and "TOKENVALUE" not in text and "ASIAFAKEFAKEFAKE" not in text and "boto3" not in text.lower()


def test_without_approval_it_stops_before_asking_for_the_mfa_code_or_calling_aws():
    sts, prompt = FakeSts(), Prompt()
    with pytest.raises(RealCallNotApproved):
        create_session(cfg(), sts=sts, token_provider=prompt, allow_real_calls=None, env={})
    assert sts.calls == [] and prompt.calls == 0


@pytest.mark.parametrize("value,expected", [("1", True), ("0", False), ("true", False), ("", False), (" 1", False)])
def test_approval_environment_flag_is_exactly_one(value, expected):
    sts, prompt = FakeSts(), Prompt()
    kw = dict(sts=sts, token_provider=prompt, env={"SERVER_GUARD_ALLOW_REAL_AWS": value})
    if expected:
        create_session(cfg(), **kw)
        assert len(sts.calls) == 1
    else:
        with pytest.raises(RealCallNotApproved):
            create_session(cfg(), **kw)
        assert sts.calls == [] and prompt.calls == 0


def test_explicit_false_overrides_the_environment_approval():
    with pytest.raises(RealCallNotApproved):
        create_session(cfg(), sts=FakeSts(), token_provider=Prompt(), allow_real_calls=False, env={"SERVER_GUARD_ALLOW_REAL_AWS": "1"})


def test_a_role_without_an_mfa_serial_is_rejected_before_asking_for_a_code():
    sts, prompt = FakeSts(), Prompt()
    with pytest.raises(SessionConfigError, match="MFA"):
        create_session(cfg(mfa_serial=None), sts=sts, token_provider=prompt, allow_real_calls=True)
    assert sts.calls == [] and prompt.calls == 0


@pytest.mark.parametrize("token", ["12345", "1234567", "abcdef", " 123456", "123456 ", "12 456", "", "１２３４５６", 123456, None])
def test_mfa_code_must_be_exactly_six_ascii_digits_and_is_not_echoed(token):
    sts = FakeSts()
    with pytest.raises(SessionConfigError) as exc:
        create_session(cfg(), sts=sts, token_provider=Prompt(token), allow_real_calls=True)
    assert sts.calls == []
    if isinstance(token, str) and token.strip():
        assert token not in str(exc.value)                                                    # 입력값을 메시지에 싣지 않는다


def test_assume_role_failure_reports_only_the_error_code():
    err = ClientError({"Error": {"Code": "AccessDenied", "Message": "MultiFactorAuthentication failed with invalid MFA one time pass code 123456"}}, "AssumeRole")
    with pytest.raises(SessionConfigError) as exc:
        create_session(cfg(), sts=FakeSts(error=err), token_provider=Prompt("123456"), allow_real_calls=True)
    assert "AccessDenied" in str(exc.value) and "123456" not in str(exc.value) and exc.value.__cause__ is None


# ---- 만료 ----
def test_require_valid_rejects_a_session_about_to_expire():
    s = AwsSession(object(), "ap-southeast-2", EXPIRY, ROLE)
    s.require_valid(now=EXPIRY - timedelta(minutes=30))                                      # 충분
    with pytest.raises(SessionExpired):
        s.require_valid(now=EXPIRY - timedelta(minutes=4))                                   # 5분 미만
    with pytest.raises(SessionExpired):
        s.require_valid(now=EXPIRY + timedelta(seconds=1))
    AwsSession(object(), "ap-northeast-2").require_valid()                                   # 역할 없는 세션은 만료가 없다


# ---- 환경 변수 진입점 ----
def test_session_from_env_uses_the_environment_settings(monkeypatch):
    for k, v in {"SERVER_GUARD_REGION": "ap-southeast-2", "SERVER_GUARD_ROLE_ARN": ROLE, "SERVER_GUARD_MFA_SERIAL": MFA,
                 "SERVER_GUARD_ALLOW_REAL_AWS": "1"}.items():
        monkeypatch.setenv(k, v)
    monkeypatch.delenv("SERVER_GUARD_AWS_PROFILE", raising=False)
    sts = FakeSts()
    s = session_from_env(token_provider=Prompt(), sts=sts)
    assert s.region == "ap-southeast-2" and sts.calls[0]["RoleArn"] == ROLE


def test_session_from_env_without_role_settings_does_not_call_aws(monkeypatch):
    for k in ("SERVER_GUARD_REGION", "SERVER_GUARD_ROLE_ARN", "SERVER_GUARD_MFA_SERIAL", "SERVER_GUARD_AWS_PROFILE", "SERVER_GUARD_ALLOW_REAL_AWS"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("SERVER_GUARD_ALLOW_REAL_AWS", "1")                              # 승인은 역할 유무와 무관하게 필요하다
    sts, prompt = FakeSts(), Prompt()
    s = session_from_env(token_provider=prompt, sts=sts)
    assert s.region == "ap-northeast-2" and sts.calls == [] and prompt.calls == 0


def test_result_file_names_never_collide_with_the_seoul_records():
    """서울 기록(`l2_run.md` 등)을 다른 리전 실행이 덮어쓰지 않게 리전 꼬리표를 붙인다(시드니 첫 통합 흐름이 서울 기록을 덮어쓴 일이 있었다)."""
    assert aws.result_suffix("ap-northeast-2") == ""
    assert aws.result_suffix("ap-southeast-2") == "_ap-southeast-2"
    src = Path(aws.__file__).parent
    for name, fixed in (("l2_demo.py", '"l2_run.md"'), ("l2_idle.py", '"l2_idle.md"'), ("l2_leftovers.py", '"l2_leftovers.md"')):
        assert fixed not in (src / name).read_text(encoding="utf-8"), f"{name}가 고정된 결과 파일 이름을 쓴다"


@pytest.mark.parametrize("role", [None, ROLE])
def test_without_approval_no_session_is_built_even_when_the_role_setting_is_missing(monkeypatch, role):
    """역할 설정(SERVER_GUARD_ROLE_ARN)을 빠뜨려도 승인 표시 없이는 boto3 세션 자체를 만들지 않는다(자동 리뷰 지적: 기본 프로파일 자격으로 실제 호출이 나가던 경로)."""
    built = []
    monkeypatch.setattr(aws.boto3, "Session", lambda *a, **k: built.append((a, k)))
    sts, prompt = FakeSts(), Prompt()
    with pytest.raises(RealCallNotApproved):
        create_session(cfg(role_arn=role), sts=sts, token_provider=prompt, env={})
    assert built == [] and sts.calls == [] and prompt.calls == 0


def test_session_from_env_stops_without_approval_even_with_no_role_settings(monkeypatch):
    for k in ("SERVER_GUARD_REGION", "SERVER_GUARD_ROLE_ARN", "SERVER_GUARD_MFA_SERIAL", "SERVER_GUARD_AWS_PROFILE", "SERVER_GUARD_ALLOW_REAL_AWS"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setattr(aws.boto3, "Session", lambda *a, **k: pytest.fail("승인 없이 세션을 만들었다"))
    with pytest.raises(RealCallNotApproved):
        session_from_env(token_provider=Prompt(), sts=FakeSts())
