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
ACCT = "123456789012"                                   # 승인한 시험 계정 번호(시험용 가짜 번호) — 역할 ARN과 별도 설정으로 받는다
MFA = "arn:aws:iam::123456789012:mfa/sg-tester"
SECRET = "SECRETKEYVALUE0123456789abcdefABCDEF"
EXPIRY = datetime(2026, 11, 26, 12, 0, tzinfo=timezone.utc)


class FakeSts:
    def __init__(self, error: Exception | None = None, assumed_arn: str = "arn:aws:sts::123456789012:assumed-role/sg-cleanup-test/server-guard-l2"):
        self.calls: list[dict] = []
        self.error = error
        self.assumed_arn = assumed_arn

    def assume_role(self, **kw):
        self.calls.append(kw)
        if self.error:
            raise self.error
        return {"Credentials": {"AccessKeyId": "ASIAFAKEFAKEFAKE", "SecretAccessKey": SECRET, "SessionToken": "TOKENVALUE", "Expiration": EXPIRY},
                "AssumedRoleUser": {"Arn": self.assumed_arn}}


def cfg(**over):
    base = dict(region="ap-southeast-2", profile="sg-tester", role_arn=ROLE, mfa_serial=MFA, expected_account=ACCT)
    base.update(over)
    return SessionConfig(**base)


@pytest.fixture(autouse=True)
def profiles_requested(monkeypatch):
    """프로파일 이름을 **기록만** 하고 실제 `~/.aws` 설정은 읽지 않는다 — 훅·CI는 AWS 설정 파일이 없는 환경(`AWS_CONFIG_FILE=/nonexistent`)이라, 이름이 있는 프로파일을
    실제로 열면 `ProfileNotFound`가 난다. 반환값은 `boto3.Session(profile_name=…)`으로 요청된 이름 목록이다."""
    real, seen = aws.boto3.Session, []

    def fake(*args, profile_name=None, **kwargs):
        if profile_name is not None:
            seen.append(profile_name)
        return real(*args, **kwargs)
    monkeypatch.setattr(aws.boto3, "Session", fake)
    return seen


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
                         "SERVER_GUARD_ROLE_ARN": ROLE, "SERVER_GUARD_MFA_SERIAL": MFA, "SERVER_GUARD_ACCOUNT_ID": ACCT})
    assert c == SessionConfig("ap-southeast-2", "sg-tester", ROLE, MFA, ACCT)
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
def test_even_when_approved_a_session_needs_the_role_and_mfa_settings_and_never_uses_default_credentials(monkeypatch):
    """승인했어도 역할 ARN·MFA 시리얼이 없으면 기본 AWS 자격으로 세션을 만들지 않는다(자동 리뷰: 잘못된 프로파일 계정의 자원을 건드릴 수 있음)."""
    built = []
    monkeypatch.setattr(aws.boto3, "Session", lambda *a, **k: built.append(1))
    sts, prompt = FakeSts(), Prompt()
    for c in (SessionConfig("ap-southeast-2"), cfg(role_arn=None), cfg(mfa_serial=None)):
        with pytest.raises(SessionConfigError, match="MFA 역할|MFA"):
            create_session(c, sts=sts, token_provider=prompt, allow_real_calls=True)
    assert built == [] and sts.calls == [] and prompt.calls == 0


def test_the_assumed_role_account_must_match_the_approved_account():
    """역할을 맡은 결과의 계정이 승인한 계정과 다르면 임시 자격을 쓰지 않는다."""
    for bad in ("arn:aws:sts::999999999999:assumed-role/sg-cleanup-test/server-guard-l2", "", "not-an-arn"):
        with pytest.raises(SessionConfigError, match="계정"):
            create_session(cfg(), sts=FakeSts(assumed_arn=bad), token_provider=Prompt(), allow_real_calls=True)
    s = create_session(cfg(), sts=FakeSts(), token_provider=Prompt(), allow_real_calls=True)
    assert s.role_arn == ROLE


def test_the_dedicated_profile_name_is_what_boto3_is_asked_to_open(profiles_requested):
    """프로파일이 있어도 이름이 boto3에 전달되지 않으면 기본 자격 체인으로 돌 수 있다 — 설정한 이름 그대로 요청한다."""
    create_session(cfg(profile="sg-tester"), token_provider=Prompt(), allow_real_calls=True, sts=FakeSts())
    assert profiles_requested == ["sg-tester"]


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
                 "SERVER_GUARD_ACCOUNT_ID": ACCT, "SERVER_GUARD_ALLOW_REAL_AWS": "1", "SERVER_GUARD_AWS_PROFILE": "sg-tester"}.items():
        monkeypatch.setenv(k, v)
    sts = FakeSts()
    s = session_from_env(token_provider=Prompt(), sts=sts)
    assert s.region == "ap-southeast-2" and sts.calls[0]["RoleArn"] == ROLE


def test_session_from_env_without_role_settings_stops_even_when_approved(monkeypatch):
    for k in ("SERVER_GUARD_REGION", "SERVER_GUARD_ROLE_ARN", "SERVER_GUARD_MFA_SERIAL", "SERVER_GUARD_ACCOUNT_ID", "SERVER_GUARD_AWS_PROFILE", "SERVER_GUARD_ALLOW_REAL_AWS"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("SERVER_GUARD_ALLOW_REAL_AWS", "1")
    monkeypatch.setattr(aws.boto3, "Session", lambda *a, **k: pytest.fail("역할 설정 없이 세션을 만들었다"))
    sts, prompt = FakeSts(), Prompt()
    with pytest.raises(SessionConfigError):
        session_from_env(token_provider=prompt, sts=sts)
    assert sts.calls == [] and prompt.calls == 0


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
    for k in ("SERVER_GUARD_REGION", "SERVER_GUARD_ROLE_ARN", "SERVER_GUARD_MFA_SERIAL", "SERVER_GUARD_ACCOUNT_ID", "SERVER_GUARD_AWS_PROFILE", "SERVER_GUARD_ALLOW_REAL_AWS"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setattr(aws.boto3, "Session", lambda *a, **k: pytest.fail("승인 없이 세션을 만들었다"))
    with pytest.raises(RealCallNotApproved):
        session_from_env(token_provider=Prompt(), sts=FakeSts())


# ---- 자동 리뷰: 승인 계정 번호는 역할 ARN과 별도로 고정한다 ----
def test_a_real_call_session_needs_the_approved_account_number_before_anything_else_happens(monkeypatch):
    built, sts, prompt = [], FakeSts(), Prompt()
    monkeypatch.setattr(aws.boto3, "Session", lambda *a, **k: built.append(1) or pytest.fail("세션을 만들었다"))
    for account in (None, "", "12345", "12345678901a", "１２３４５６７８９０１２", "123456789012\n"):
        with pytest.raises(SessionConfigError, match="SERVER_GUARD_ACCOUNT_ID|승인 계정 번호"):
            create_session(cfg(expected_account=account), sts=sts, token_provider=prompt, allow_real_calls=True)
    assert built == [] and sts.calls == [] and prompt.calls == 0                    # MFA 코드도 묻지 않았다


def test_a_valid_role_of_another_account_is_refused_before_the_mfa_prompt():
    """다른 계정의 유효한 역할 ARN을 잘못 복사해도(역할 ARN끼리의 비교로는 통과한다) 승인 계정과 다르면 맡기 전에 멈춘다."""
    other_role = "arn:aws:iam::999999999999:role/sg-cleanup-test"
    sts, prompt = FakeSts(assumed_arn="arn:aws:sts::999999999999:assumed-role/sg-cleanup-test/server-guard-l2"), Prompt()
    with pytest.raises(SessionConfigError, match="역할 ARN의 계정이 승인한") as exc:
        create_session(cfg(role_arn=other_role), sts=sts, token_provider=prompt, allow_real_calls=True)
    assert sts.calls == [] and prompt.calls == 0                                    # 역할도 맡지 않았고 MFA 코드도 묻지 않았다
    assert "999999999999" not in str(exc.value) and ACCT not in str(exc.value)      # 계정 번호는 메시지에 싣지 않는다


def test_the_account_number_setting_is_validated_when_read_from_the_environment():
    assert config_from_env({"SERVER_GUARD_ACCOUNT_ID": ACCT}).expected_account == ACCT
    assert config_from_env({}).expected_account is None
    for bad in ("123", "abcdefghijkl", ACCT + "0", "１２３４５６７８９０１２"):
        with pytest.raises(SessionConfigError, match="승인 계정 번호"):
            config_from_env({"SERVER_GUARD_ACCOUNT_ID": bad})


# ---- 자동 리뷰: 승인 범위(역할 이름·리전)를 코드가 고정한다(DEC-006 ⑤) ----
@pytest.mark.parametrize("role_name", ["sg-admin", "sg-cleanup-test-2", "xsg-cleanup-test", "Sg-Cleanup-Test", "sg-cleanup-test/extra"])
def test_a_role_of_the_approved_account_but_another_name_is_refused_before_the_mfa_prompt(role_name):
    sts, prompt = FakeSts(), Prompt()
    with pytest.raises(SessionConfigError, match="승인한 역할") as exc:
        create_session(cfg(role_arn=f"arn:aws:iam::{ACCT}:role/{role_name}"), sts=sts, token_provider=prompt, allow_real_calls=True)
    assert sts.calls == [] and prompt.calls == 0 and ACCT not in str(exc.value)


@pytest.mark.parametrize("region", ["ap-northeast-2", "us-east-1", "ap-southeast-1", "ap-southeast-2 "])
def test_a_region_other_than_the_approved_one_is_refused_before_the_mfa_prompt(region):
    sts, prompt = FakeSts(), Prompt()
    with pytest.raises(SessionConfigError, match="승인한 리전"):
        create_session(cfg(region=region), sts=sts, token_provider=prompt, allow_real_calls=True)
    assert sts.calls == [] and prompt.calls == 0


def test_the_approved_role_with_a_path_and_the_approved_region_still_work():
    s = create_session(cfg(role_arn=f"arn:aws:iam::{ACCT}:role/team/sg-cleanup-test"), sts=FakeSts(), token_provider=Prompt(), allow_real_calls=True)
    assert s.region == "ap-southeast-2"


def test_the_approved_range_constants_match_the_decision_record():
    from server_guard import aws_session
    assert aws_session.APPROVED_ROLE_NAME == "sg-cleanup-test" and aws_session.APPROVED_REGIONS == frozenset({"ap-southeast-2"})


# ---- 자동 리뷰(#50): A2A 시험은 L2 승인과 별도 승인이 필요하다(DEC-006은 L2 다섯 종류만 승인) ----
def test_an_a2a_run_needs_its_own_approval_not_the_l2_one():
    from server_guard.aws_session import ENV_ALLOW_A2A, ENV_ALLOW_REAL, RealCallNotApproved, require_a2a_approval
    with pytest.raises(RealCallNotApproved):
        require_a2a_approval(env={})
    with pytest.raises(RealCallNotApproved):
        require_a2a_approval(env={ENV_ALLOW_REAL: "1"})                             # L2 공통 승인만으로는 열리지 않는다
    for bad in ("0", "true", "yes", "", " 1"):
        with pytest.raises(RealCallNotApproved):
            require_a2a_approval(env={ENV_ALLOW_A2A: bad})
    require_a2a_approval(env={ENV_ALLOW_A2A: "1"})
    require_a2a_approval(approve=True, env={})
    with pytest.raises(RealCallNotApproved):
        require_a2a_approval(approve=False, env={})


# ---- 자동 리뷰·정경님 리뷰(#50): `--serve` 직접 실행은 부모의 확인·정책 검사를 건너뛰므로 부모가 만든 증표가 있어야 하고, 증표는 오래 살지 않는다 ----
def test_a_service_started_directly_is_refused_before_any_aws_call():
    import os
    from server_guard.aws_session import ENV_A2A_PARENT, RealCallNotApproved, require_verified_parent
    for env in ({}, {ENV_A2A_PARENT: ""}, {ENV_A2A_PARENT: "123"}, {ENV_A2A_PARENT: "123:0123456789abcdef"},                      # 시각이 없는 옛 형식
                {ENV_A2A_PARENT: "abc:0123456789abcdef:100"}, {ENV_A2A_PARENT: "123:XYZ:100"}, {ENV_A2A_PARENT: "123:0123456789abcdef:100"}):
        with pytest.raises(RealCallNotApproved):
            require_verified_parent(env=env, ppid=os.getpid(), now=100.0)


def test_a_service_started_by_the_verified_parent_is_accepted():
    from server_guard.aws_session import ENV_A2A_PARENT, RealCallNotApproved, mark_verified_parent, require_verified_parent
    env: dict[str, str] = {}
    value = mark_verified_parent(env=env, pid=4242, now=1000.0)
    parts = value.split(":")
    assert env[ENV_A2A_PARENT] == value and parts[0] == "4242" and len(parts[1]) == 16 and parts[2] == "1000"
    require_verified_parent(env=env, ppid=4242, now=1000.0)                                                                # 부모가 증표를 만든 프로세스일 때만
    with pytest.raises(RealCallNotApproved):
        require_verified_parent(env=env, ppid=4243, now=1000.0)                                                            # 증표를 물려받았어도 직접 부모가 아니면 거부


def test_the_proof_expires_with_the_role_session_so_a_reused_pid_cannot_use_an_old_one():
    from server_guard.aws_session import MAX_SESSION_SECONDS, RealCallNotApproved, mark_verified_parent, require_verified_parent
    env: dict[str, str] = {}
    mark_verified_parent(env=env, pid=4242, now=1000.0)
    require_verified_parent(env=env, ppid=4242, now=1000.0 + MAX_SESSION_SECONDS)                                          # 세션 최대 시간까지는 유효
    with pytest.raises(RealCallNotApproved):
        require_verified_parent(env=env, ppid=4242, now=1000.0 + MAX_SESSION_SECONDS + 1)                                  # 지난 증표는 PID가 같아도 거부
    with pytest.raises(RealCallNotApproved):
        require_verified_parent(env=env, ppid=4242, now=1000.0 - 120)                                                      # 미래 시각의 증표도 거부


def test_each_mark_makes_a_fresh_token():
    from server_guard.aws_session import mark_verified_parent
    a, b = {}, {}
    assert mark_verified_parent(env=a, pid=1, now=1.0) != mark_verified_parent(env=b, pid=1, now=1.0)


# ---- 시작 시험(`l2_start_check`)의 세션: 정리용과 **승인 표시·역할이 분리**된다(DEC-006 보탬 승인 전에는 열리지 않는다) ----
START_ROLE = "arn:aws:iam::123456789012:role/sg-start-test"


def _start_sts():
    return FakeSts(assumed_arn="arn:aws:sts::123456789012:assumed-role/sg-start-test/server-guard-l2")


def test_a_start_session_needs_its_own_approval_flag_not_the_cleanup_one():
    from server_guard.aws_session import ENV_ALLOW_REAL, ENV_ALLOW_START
    prompt, sts = Prompt(), _start_sts()
    with pytest.raises(RealCallNotApproved):
        create_session(cfg(role_arn=START_ROLE), sts=sts, token_provider=prompt, env={}, purpose="start")
    with pytest.raises(RealCallNotApproved):
        create_session(cfg(role_arn=START_ROLE), sts=sts, token_provider=prompt, env={ENV_ALLOW_REAL: "1"}, purpose="start")     # 정리용 승인으로는 열리지 않는다
    for bad in ("0", "true", " 1", ""):
        with pytest.raises(RealCallNotApproved):
            create_session(cfg(role_arn=START_ROLE), sts=sts, token_provider=prompt, env={ENV_ALLOW_START: bad}, purpose="start")
    assert prompt.calls == 0 and sts.calls == []                                                   # 승인 전에는 MFA 코드를 묻지도 역할을 맡지도 않는다
    s = create_session(cfg(role_arn=START_ROLE), sts=sts, token_provider=prompt, env={ENV_ALLOW_START: "1"}, purpose="start")
    assert s.region == "ap-southeast-2" and prompt.calls == 1


def test_the_start_approval_flag_does_not_open_a_cleanup_session():
    from server_guard.aws_session import ENV_ALLOW_START
    with pytest.raises(RealCallNotApproved):
        create_session(cfg(), sts=FakeSts(), token_provider=Prompt(), env={ENV_ALLOW_START: "1"})


def test_each_purpose_accepts_only_its_own_role_name():
    from server_guard.aws_session import ENV_ALLOW_START
    with pytest.raises(SessionConfigError):                                                         # 정리용 역할로 시작 시험을 할 수 없다
        create_session(cfg(), sts=FakeSts(), token_provider=Prompt(), env={ENV_ALLOW_START: "1"}, purpose="start")
    with pytest.raises(SessionConfigError):                                                         # 시작용 역할로 정리 시험을 할 수 없다
        create_session(cfg(role_arn=START_ROLE), sts=_start_sts(), token_provider=Prompt(), allow_real_calls=True)
    with pytest.raises(SessionConfigError):
        create_session(cfg(role_arn="arn:aws:iam::123456789012:role/sg-start-test2"), sts=_start_sts(), token_provider=Prompt(), allow_real_calls=True, purpose="start")


def test_an_unknown_purpose_is_refused():
    with pytest.raises(SessionConfigError):
        create_session(cfg(), sts=FakeSts(), token_provider=Prompt(), allow_real_calls=True, purpose="anything")


def test_the_start_config_reads_only_the_start_role_variable_and_never_the_cleanup_role():
    from server_guard.aws_session import ENV_ROLE_ARN, ENV_START_ROLE_ARN, start_config_from_env
    env = {ENV_ROLE_ARN: ROLE, "SERVER_GUARD_MFA_SERIAL": MFA, "SERVER_GUARD_ACCOUNT_ID": ACCT, "SERVER_GUARD_REGION": "ap-southeast-2"}
    assert start_config_from_env(env).role_arn is None                                             # 정리용 역할 ARN을 시작 시험에 쓰지 않는다
    got = start_config_from_env({**env, ENV_START_ROLE_ARN: START_ROLE})
    assert got.role_arn == START_ROLE and got.mfa_serial == MFA and got.expected_account == ACCT
    with pytest.raises(SessionConfigError):
        start_config_from_env({**env, ENV_START_ROLE_ARN: "not-an-arn"})


# ---- 시작용 세션 태그(#64 후속): 실행별 provision-id로 종료·삭제 범위를 이번 실행으로 제한 ----
PLAN_ID = "plan-start-check-202611290000-aaaa1111"


def test_a_start_session_passes_the_plan_id_as_the_only_session_tag():
    sts = FakeSts(assumed_arn="arn:aws:sts::123456789012:assumed-role/sg-start-test/server-guard-l2")
    create_session(cfg(role_arn=START_ROLE), sts=sts, token_provider=Prompt(), allow_real_calls=True, purpose="start", session_tags={"provision-id": PLAN_ID})
    assert sts.calls[0]["Tags"] == [{"Key": "provision-id", "Value": PLAN_ID}]
    assert "TransitiveTagKeys" not in sts.calls[0]                                              # 다른 역할로 이어지지 않는다


def test_the_public_start_session_entry_point_requires_a_plan_id_and_sends_it_as_the_session_tag():
    """공용 진입점이 계획 ID 없이 세션을 만들면 v03이 보안 그룹 규칙 변경·삭제를 거부해 잔여물이 남는다(자동 리뷰 #78)."""
    from server_guard.aws_session import ENV_START_ROLE_ARN, start_session_from_env
    env = {ENV_START_ROLE_ARN: START_ROLE, "SERVER_GUARD_MFA_SERIAL": MFA, "SERVER_GUARD_ACCOUNT_ID": ACCT, "SERVER_GUARD_REGION": "ap-southeast-2",
           "SERVER_GUARD_ALLOW_START_AWS": "1", "SERVER_GUARD_AWS_PROFILE": "sg-tester"}
    with pytest.raises(TypeError):
        start_session_from_env(env=env)                                                              # 계획 ID가 없으면 만들 수 없다
    sts = FakeSts(assumed_arn="arn:aws:sts::123456789012:assumed-role/sg-start-test/server-guard-l2")
    start_session_from_env(plan_id=PLAN_ID, env=env, sts=sts, token_provider=Prompt())
    assert sts.calls[0]["Tags"] == [{"Key": "provision-id", "Value": PLAN_ID}]


def test_without_session_tags_no_tags_are_sent_so_existing_sessions_are_unchanged():
    sts = FakeSts(assumed_arn="arn:aws:sts::123456789012:assumed-role/sg-start-test/server-guard-l2")
    create_session(cfg(role_arn=START_ROLE), sts=sts, token_provider=Prompt(), allow_real_calls=True, purpose="start")
    assert "Tags" not in sts.calls[0]


@pytest.mark.parametrize("tags", [{"env": "test"}, {"provision-id": "x"}, {"provision-id": "plan-x y"}, {"provision-id": PLAN_ID, "env": "test"},
                                  {"provision-id": "plan-" + "a" * 250}, {"provision-id": 5}])
def test_bad_session_tags_are_refused_before_the_mfa_code_is_asked(tags):
    sts, prompt = FakeSts(), Prompt()
    with pytest.raises(SessionConfigError):
        create_session(cfg(role_arn=START_ROLE), sts=sts, token_provider=prompt, allow_real_calls=True, purpose="start", session_tags=tags)
    assert sts.calls == [] and prompt.calls == 0


def test_session_tags_are_for_the_start_purpose_only():
    sts, prompt = FakeSts(), Prompt()
    with pytest.raises(SessionConfigError):
        create_session(cfg(), sts=sts, token_provider=prompt, allow_real_calls=True, purpose="cleanup", session_tags={"provision-id": PLAN_ID})
    assert sts.calls == [] and prompt.calls == 0


# ---- 전용 프로파일 필수·호출자 확인(#130 자동 리뷰) ----
def test_a_session_without_a_dedicated_profile_is_refused_before_the_mfa_prompt_and_any_aws_call(monkeypatch):
    """프로파일이 없으면 boto3가 기본 자격 체인(환경 변수 키 등)으로 넘어가 다른 사용자로 실행된다 — MFA 코드를 묻기 전에, STS·세션 생성 없이 멈춘다."""
    built = []
    monkeypatch.setattr(aws.boto3, "Session", lambda *a, **k: built.append(1))
    sts, prompt = FakeSts(), Prompt()
    for missing in (None, ""):
        for purpose in ("cleanup", "start"):
            role = ROLE if purpose == "cleanup" else ROLE.replace("sg-cleanup-test", "sg-start-test")
            with pytest.raises(SessionConfigError, match="SERVER_GUARD_AWS_PROFILE"):
                create_session(cfg(profile=missing, role_arn=role), sts=sts, token_provider=prompt, allow_real_calls=True, purpose=purpose)
    assert built == [] and sts.calls == [] and prompt.calls == 0


def test_the_profile_requirement_comes_from_the_environment_helper_too():
    """환경 변수에서 읽는 경로도 프로파일이 비어 있으면 설정이 비게 되고, 그 설정으로는 세션이 만들어지지 않는다."""
    c = config_from_env({"SERVER_GUARD_REGION": "ap-southeast-2", "SERVER_GUARD_ROLE_ARN": ROLE, "SERVER_GUARD_MFA_SERIAL": MFA, "SERVER_GUARD_ACCOUNT_ID": ACCT})
    assert c.profile is None
    sts, prompt = FakeSts(), Prompt()
    with pytest.raises(SessionConfigError, match="프로파일"):
        create_session(c, sts=sts, token_provider=prompt, allow_real_calls=True)
    assert sts.calls == [] and prompt.calls == 0


def test_require_profile_returns_the_name_and_never_echoes_it_on_failure():
    assert aws.require_profile("sg-tester") == "sg-tester"
    with pytest.raises(SessionConfigError) as e:
        aws.require_profile(None)
    assert "sg-tester" in str(e.value)            # 시험 사용자 **이름**(승인된 계약)은 안내로 보이지만 프로파일 값이나 계정 번호는 없다
    assert ACCT not in str(e.value)


def test_the_caller_must_be_exactly_the_approved_tester_user_of_the_approved_account():
    ok = f"arn:aws:iam::{ACCT}:user/sg-tester"
    aws.verify_tester_identity(ok, ACCT)
    for bad in (f"arn:aws:iam::{ACCT}:user/admin",                                  # 같은 계정의 다른 사용자(관리자)
                f"arn:aws:iam::{ACCT}:user/sg-tester-2", f"arn:aws:iam::{ACCT}:user/team/sg-tester",
                f"arn:aws:iam::{ACCT}:root", f"arn:aws:sts::{ACCT}:assumed-role/sg-start-test/x",
                "arn:aws:iam::999999999999:user/sg-tester",                          # 다른 계정의 같은 이름
                "", "sg-tester"):
        with pytest.raises(SessionConfigError, match="시험 사용자") as e:
            aws.verify_tester_identity(bad, ACCT)
        assert ACCT not in str(e.value) and "999999999999" not in str(e.value)
