"""정리 세션은 **저장소 밖에 따로 둔 승인 팀 계정 번호**와 정확히 같은 계정에서만 열린다(#201 자동 리뷰 4차, D-084).

개인 계정에도 같은 이름의 정리 역할(`sg-cleanup-test`)이 생겼으므로(D-084), 설정 계정·역할 ARN·프로파일이 서로 맞기만 하면 통과하던 기존 검사로는
개인 계정·승인되지 않은 다른 계정에서의 정리 시험을 막지 못한다. 기준 파일이 없거나 형식이 틀리거나 다르면 MFA 코드를 묻기 전에 멈춘다."""
from __future__ import annotations

import pytest

from server_guard import aws_session as a

ACCT = "123456789012"
ENV = {"SERVER_GUARD_ALLOW_REAL_AWS": "1", "SERVER_GUARD_REGION": "ap-southeast-2", "SERVER_GUARD_AWS_PROFILE": "sg-tester",
       "SERVER_GUARD_ROLE_ARN": f"arn:aws:iam::{ACCT}:role/sg-cleanup-test", "SERVER_GUARD_MFA_SERIAL": f"arn:aws:iam::{ACCT}:mfa/sg-tester",
       "SERVER_GUARD_ACCOUNT_ID": ACCT}


def _session(env, asked):
    return a.create_session(a.config_from_env(env), token_provider=lambda: asked.append(1) or "123456", sts=object(), env=env)


@pytest.mark.parametrize("content", [None, "", "999999999999", "12345678901", "not-a-number"])
def test_a_missing_wrong_or_malformed_team_account_file_stops_before_the_mfa_prompt(tmp_path, monkeypatch, content):
    f = tmp_path / "approved"
    if content is not None:
        f.write_text(content)
    monkeypatch.setenv("SERVER_GUARD_APPROVED_TEAM_ACCOUNT_FILE", str(f))
    asked = []
    with pytest.raises(a.SessionConfigError) as e:
        _session(dict(ENV), asked)
    assert asked == [] and "999999999999" not in str(e.value) and ACCT not in str(e.value)


def test_the_env_mapping_can_point_to_the_file_too(tmp_path, monkeypatch):
    monkeypatch.delenv("SERVER_GUARD_APPROVED_TEAM_ACCOUNT_FILE", raising=False)
    f = tmp_path / "approved"
    f.write_text("999999999999")
    asked = []
    with pytest.raises(a.SessionConfigError):
        _session({**ENV, "SERVER_GUARD_APPROVED_TEAM_ACCOUNT_FILE": str(f)}, asked)
    assert asked == []


def test_the_start_session_does_not_need_the_team_account_file(tmp_path, monkeypatch):
    monkeypatch.setenv("SERVER_GUARD_APPROVED_TEAM_ACCOUNT_FILE", str(tmp_path / "없음"))
    with pytest.raises(Exception) as e:                     # 시작 세션은 다른 검사(승인 표시 등)에서 멈출 수는 있어도 팀 계정 파일 때문에 멈추지는 않는다
        a.create_session(a.config_from_env({**ENV, "SERVER_GUARD_ROLE_ARN": f"arn:aws:iam::{ACCT}:role/sg-start-test"}), purpose="start",
                         token_provider=lambda: "123456", sts=object(), env={**ENV, "SERVER_GUARD_ALLOW_START_AWS": "1"})
    assert "팀 계정" not in str(e.value)
