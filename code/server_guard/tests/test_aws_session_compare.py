"""도구 비교 시험용 세션(`purpose="compare"`, D-081 초안) 시험 — 실제 AWS를 호출하지 않는다(가짜 STS 클라이언트만 쓴다).

비교 시험은 정리용(`sg-cleanup-test`)·시작용(`sg-start-test`) 역할과 **섞이지 않는다**: 자기 역할(`sg-compare-test`)·자기 승인 표시(`SERVER_GUARD_ALLOW_COMPARE_AWS`)·자기 역할 ARN 변수만 쓴다.
기존 승인 표시나 다른 목적의 역할로는 열리지 않고, 비교 승인 표시로 다른 목적의 세션이 열리지도 않는다(권한 분리, S0 결정 9 · DEC-006 ⑤).
"""
from datetime import datetime, timezone

import pytest

from server_guard import aws_session as aws
from server_guard.aws_session import (RealCallNotApproved, SessionConfig, SessionConfigError, compare_config_from_env,
                                      compare_session_from_env, create_session)

ACCT = "123456789012"
MFA = "arn:aws:iam::123456789012:mfa/sg-tester"
COMPARE_ROLE = "arn:aws:iam::123456789012:role/sg-compare-test"
CLEANUP_ROLE = "arn:aws:iam::123456789012:role/sg-cleanup-test"
START_ROLE = "arn:aws:iam::123456789012:role/sg-start-test"
EXPIRY = datetime(2026, 12, 3, 12, 0, tzinfo=timezone.utc)


@pytest.fixture(autouse=True)
def profiles_requested(monkeypatch):
    """프로파일 이름을 **기록만** 하고 실제 `~/.aws` 설정은 읽지 않는다 — 훅·CI는 AWS 설정 파일이 없는 환경이라 이름이 있는 프로파일을 실제로 열면 `ProfileNotFound`가 난다
    (이 시험이 로컬에 `sg-tester` 프로파일이 있는 환경에 몰래 기대던 것을 로컬 CI가 잡았다). `test_aws_session.py`의 같은 이름 픽스처와 같은 방식이다."""
    real, seen = aws.boto3.Session, []

    def fake(*args, profile_name=None, **kwargs):
        if profile_name is not None:
            seen.append(profile_name)
        return real(*args, **kwargs)
    monkeypatch.setattr(aws.boto3, "Session", fake)
    return seen


class FakeSts:
    def __init__(self, role="sg-compare-test"):
        self.calls: list[dict] = []
        self.role = role

    def assume_role(self, **kw):
        self.calls.append(kw)
        return {"Credentials": {"AccessKeyId": "ASIAFAKEFAKEFAKE", "SecretAccessKey": "SECRETKEYVALUE0123456789abcdef", "SessionToken": "TOKENVALUE", "Expiration": EXPIRY},
                "AssumedRoleUser": {"Arn": f"arn:aws:sts::{ACCT}:assumed-role/{self.role}/server-guard-l2"}}


def cfg(role=COMPARE_ROLE, **over):
    base = dict(region="ap-southeast-2", profile="sg-tester", role_arn=role, mfa_serial=MFA, expected_account=ACCT)
    base.update(over)
    return SessionConfig(**base)


def token():
    return "123456"


def test_a_compare_session_is_created_with_its_own_flag_and_its_own_role():
    sts = FakeSts()
    s = create_session(cfg(), token_provider=token, sts=sts, purpose="compare", env={aws.ENV_ALLOW_COMPARE: "1"})
    assert s.region == "ap-southeast-2" and s.role_arn == COMPARE_ROLE
    assert sts.calls[0]["RoleArn"] == COMPARE_ROLE and sts.calls[0]["DurationSeconds"] <= 3600 and sts.calls[0]["SerialNumber"] == MFA
    assert "Tags" not in sts.calls[0]


@pytest.mark.parametrize("other_flag", [aws.ENV_ALLOW_REAL, aws.ENV_ALLOW_START, aws.ENV_ALLOW_A2A])
def test_other_approval_flags_do_not_open_a_compare_session(other_flag):
    sts = FakeSts()
    with pytest.raises(RealCallNotApproved):
        create_session(cfg(), token_provider=token, sts=sts, purpose="compare", env={other_flag: "1"})
    assert sts.calls == []                                                     # MFA 코드를 묻기 전, AWS를 부르기 전에 멈춘다


def test_the_compare_flag_does_not_open_a_cleanup_or_start_session():
    for purpose, role in (("cleanup", CLEANUP_ROLE), ("start", START_ROLE)):
        sts = FakeSts()
        with pytest.raises(RealCallNotApproved):
            create_session(cfg(role=role), token_provider=token, sts=sts, purpose=purpose, env={aws.ENV_ALLOW_COMPARE: "1"})
        assert sts.calls == []


@pytest.mark.parametrize("wrong", [CLEANUP_ROLE, START_ROLE, "arn:aws:iam::123456789012:role/sg-compare-test-admin"])
def test_a_compare_session_refuses_any_role_other_than_the_approved_one(wrong):
    sts = FakeSts()
    with pytest.raises(SessionConfigError, match="승인한 역할"):
        create_session(cfg(role=wrong), token_provider=token, sts=sts, purpose="compare", env={aws.ENV_ALLOW_COMPARE: "1"})
    assert sts.calls == []


def test_the_compare_role_does_not_open_a_cleanup_or_start_session():
    for purpose, flag in (("cleanup", aws.ENV_ALLOW_REAL), ("start", aws.ENV_ALLOW_START)):
        sts = FakeSts()
        with pytest.raises(SessionConfigError, match="승인한 역할"):
            create_session(cfg(), token_provider=token, sts=sts, purpose=purpose, env={flag: "1"})
        assert sts.calls == []


def test_a_compare_session_is_limited_to_the_approved_region():
    sts = FakeSts()
    with pytest.raises(SessionConfigError, match="승인한 리전"):
        create_session(cfg(region="ap-northeast-2"), token_provider=token, sts=sts, purpose="compare", env={aws.ENV_ALLOW_COMPARE: "1"})
    assert sts.calls == []


def test_a_compare_session_keeps_the_account_and_profile_guards():
    for bad in (cfg(expected_account=None), cfg(expected_account="999999999999"), cfg(profile=None)):
        sts = FakeSts()
        with pytest.raises(SessionConfigError):
            create_session(bad, token_provider=token, sts=sts, purpose="compare", env={aws.ENV_ALLOW_COMPARE: "1"})
        assert sts.calls == []


def test_the_assumed_roles_account_is_checked_after_the_assume():
    sts = FakeSts()
    sts.assume_role = lambda **kw: {"Credentials": {"AccessKeyId": "A", "SecretAccessKey": "S", "SessionToken": "T", "Expiration": EXPIRY},
                                    "AssumedRoleUser": {"Arn": "arn:aws:sts::999999999999:assumed-role/sg-compare-test/x"}}
    with pytest.raises(SessionConfigError, match="계정"):
        create_session(cfg(), token_provider=token, sts=sts, purpose="compare", env={aws.ENV_ALLOW_COMPARE: "1"})


def test_session_tags_are_not_accepted_for_a_compare_session():
    with pytest.raises(SessionConfigError):
        create_session(cfg(), token_provider=token, sts=FakeSts(), purpose="compare", env={aws.ENV_ALLOW_COMPARE: "1"}, session_tags={"provision-id": "x"})


def test_the_compare_config_reads_only_the_compare_role_variable():
    env = {aws.ENV_ROLE_ARN: CLEANUP_ROLE, aws.ENV_START_ROLE_ARN: START_ROLE, aws.ENV_COMPARE_ROLE_ARN: COMPARE_ROLE,
           aws.ENV_MFA_SERIAL: MFA, aws.ENV_ACCOUNT: ACCT, aws.ENV_PROFILE: "sg-tester"}
    assert compare_config_from_env(env).role_arn == COMPARE_ROLE
    assert compare_config_from_env({k: v for k, v in env.items() if k != aws.ENV_COMPARE_ROLE_ARN}).role_arn is None   # 다른 목적의 역할로 대신하지 않는다
    with pytest.raises(SessionConfigError):
        compare_config_from_env({**env, aws.ENV_COMPARE_ROLE_ARN: "not-an-arn"})


def test_the_public_entry_point_builds_a_compare_session_from_the_environment():
    env = {aws.ENV_COMPARE_ROLE_ARN: COMPARE_ROLE, aws.ENV_MFA_SERIAL: MFA, aws.ENV_ACCOUNT: ACCT, aws.ENV_PROFILE: "sg-tester",
           aws.ENV_ALLOW_COMPARE: "1", aws.ENV_REGION: "ap-southeast-2"}
    sts = FakeSts()
    s = compare_session_from_env(token_provider=token, sts=sts, env=env)
    assert s.role_arn == COMPARE_ROLE and len(sts.calls) == 1


def test_an_unknown_purpose_is_still_refused():
    with pytest.raises(SessionConfigError, match="목적"):
        create_session(cfg(), token_provider=token, sts=FakeSts(), purpose="admin", env={aws.ENV_ALLOW_COMPARE: "1"})


def test_the_repr_of_a_compare_session_shows_no_credentials():
    s = create_session(cfg(), token_provider=token, sts=FakeSts(), purpose="compare", env={aws.ENV_ALLOW_COMPARE: "1"})
    text = repr(s)
    assert "SECRETKEYVALUE" not in text and "TOKENVALUE" not in text and "ASIAFAKE" not in text


def test_the_missing_settings_message_names_the_compare_variables_not_the_cleanup_ones():
    with pytest.raises(SessionConfigError) as e:
        create_session(cfg(role=None), token_provider=token, sts=FakeSts(), purpose="compare", env={aws.ENV_ALLOW_COMPARE: "1"})
    msg = str(e.value)
    assert aws.ENV_COMPARE_ROLE_ARN in msg and aws.ENV_MFA_SERIAL in msg and aws.ENV_ROLE_ARN not in msg.replace(aws.ENV_COMPARE_ROLE_ARN, "")
