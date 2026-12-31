"""기관 연결 점검 실행기(`l2_org_check`) 시험 — AWS를 부르지 않는다(가짜 세션·STS).

지키는 것:
- 승인·설정·계정·리전·브로커 신원 중 하나라도 어긋나면 역할을 맡지 않는다(앞의 것들은 AWS 세션조차 만들지 않는다).
- 브로커 프로파일의 호출자가 설정의 브로커 **역할**과 다르면 점검을 시작하지 않는다.
- 화면과 결과 파일에 계정 번호·External ID·역할 ARN을 싣지 않는다. 이전 결과 파일을 덮어쓰지 않는다.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

import pytest
from botocore.exceptions import ClientError, ProfileNotFound

from server_guard import l2_org_check as runner
from server_guard import org_aws
from server_guard.aws_session import RealCallNotApproved
from server_guard.org_aws import CheckFinding, ConnectionCheck, OrgAwsError, ServiceIdentityError

ACCT = "111122223333"
BROKER_ACCT = "999988887777"
EXT = "Ab3_dEf-ghIjk.LmNoPqRs"
BROKER = f"arn:aws:iam::{BROKER_ACCT}:role/cpc-broker"
BROKER_CALLER = f"arn:aws:sts::{BROKER_ACCT}:assumed-role/cpc-broker/botocore-session-1"
NOW = datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone.utc)
SECRETS = (ACCT, BROKER_ACCT, EXT)
OK = ConnectionCheck((), ("read", "delete", "tag"), True, False)


def _config(**over) -> dict:
    data = dict(org_ref="org_7f3a9c21", account_id=ACCT, tag_prefix="cpc-", external_id=EXT,
                read_role_arn=f"arn:aws:iam::{ACCT}:role/cpc-read",
                delete_role_arn=f"arn:aws:iam::{ACCT}:role/cpc-delete",
                tag_role_arn=f"arn:aws:iam::{ACCT}:role/cpc-tag",
                template_version="org-setup-v07", broker_principal_arn=BROKER, issued_owner_ids=[])
    data.update(over)
    return data


def _write(tmp_path: Path, data) -> Path:
    path = tmp_path / "org_check.json"
    path.write_text(data if isinstance(data, str) else json.dumps(data), encoding="utf-8")
    return path


def _pin(tmp_path: Path, arn: str = BROKER) -> Path:
    """설정 파일과 따로 둔 승인 브로커 ARN 파일."""
    path = tmp_path / "approved_broker_role_arn"
    path.write_text(arn + "\n", encoding="utf-8")
    return path


def _env(**over) -> dict:
    env = {"SERVER_GUARD_REGION": "ap-southeast-2", "SERVER_GUARD_ACCOUNT_ID": ACCT,
           "SERVER_GUARD_BROKER_PROFILE": "cpc-broker", "SERVER_GUARD_ALLOW_ORG_CHECK": "1"}
    env.update(over)
    return {k: v for k, v in env.items() if v is not None}


class FakeSts:
    def __init__(self, caller=BROKER_CALLER, *, identity_error: str | None = None, assume_error: str | None = None):
        self.caller, self.identity_error, self.assume_error = caller, identity_error, assume_error
        self.assumed: list[dict] = []

    def get_caller_identity(self):
        if self.identity_error:
            raise ClientError({"Error": {"Code": self.identity_error, "Message": BROKER}}, "GetCallerIdentity")
        return {"Arn": self.caller, "Account": self.caller.split(":")[4]}

    def assume_role(self, **kwargs):
        self.assumed.append(kwargs)
        raise ClientError({"Error": {"Code": self.assume_error or "AccessDenied", "Message": EXT}}, "AssumeRole")


class Sessions:
    """`boto3.Session` 자리 — 만든 횟수와 인자를 남긴다."""

    def __init__(self, sts: FakeSts | None = None, *, error: Exception | None = None):
        self.sts, self.error = sts or FakeSts(), error
        self.made: list[dict] = []

    def __call__(self, **kwargs):
        self.made.append(kwargs)
        if self.error:
            raise self.error
        sts = self.sts

        class _Session:
            def client(self, name, **_):
                assert name == "sts"
                return sts

        return _Session()


class Checker:
    def __init__(self, result: ConnectionCheck = OK):
        self.result = result
        self.calls: list[tuple] = []

    def __call__(self, account, **kwargs):
        self.calls.append((account, kwargs))
        return self.result


def _run(tmp_path, *, data=None, env=None, sessions=None, checker=None, approve=False, dry_run=False, now=NOW, pin=BROKER):
    env = dict(_env() if env is None else env)
    if pin is not None:
        env.setdefault("SERVER_GUARD_APPROVED_BROKER_FILE", str(_pin(tmp_path, pin)))
    else:
        env["SERVER_GUARD_APPROVED_BROKER_FILE"] = str(tmp_path / "no-such-pin")
    lines: list[str] = []
    sessions = sessions or Sessions()
    checker = checker or Checker()
    code = runner.run(config_path=_write(tmp_path, _config() if data is None else data), env=env,
                      approve=approve, dry_run=dry_run, out_dir=tmp_path / "results", session_factory=sessions,
                      checker=checker, now=now, say=lines.append)
    return code, "\n".join(lines), sessions, checker


def _reports(tmp_path) -> list[Path]:
    return sorted((tmp_path / "results").glob("*.md"))


def test_without_approval_no_session_is_made(tmp_path):
    sessions = Sessions()
    with pytest.raises(RealCallNotApproved):
        _run(tmp_path, env=_env(SERVER_GUARD_ALLOW_ORG_CHECK=None), sessions=sessions)
    assert sessions.made == []


def test_approve_flag_is_the_same_approval(tmp_path):
    code, *_ = _run(tmp_path, env=_env(SERVER_GUARD_ALLOW_ORG_CHECK=None), approve=True)
    assert code == 0


def test_dry_run_checks_the_settings_without_any_aws_session(tmp_path):
    code, out, sessions, checker = _run(tmp_path, env=_env(SERVER_GUARD_ALLOW_ORG_CHECK=None, SERVER_GUARD_BROKER_PROFILE=None),
                                        dry_run=True)
    assert code == 0 and sessions.made == [] and checker.calls == [] and _reports(tmp_path) == []
    assert not any(secret in out for secret in SECRETS)


@pytest.mark.parametrize("data", [
    "{not json", "[]",
    {k: v for k, v in _config().items() if k != "external_id"},
    {k: v for k, v in _config().items() if k != "issued_owner_ids"},
    _config(extra=EXT),
    _config(issued_owner_ids="owner_1234567"),
    _config(issued_owner_ids=[1]),
    _config(broker_principal_arn=f"arn:aws:iam::{BROKER_ACCT}:user/cpc-broker"),     # 템플릿은 역할 ARN만 받는다
    _config(broker_principal_arn=f"arn:aws:iam::{BROKER_ACCT}:root"),
    _config(external_id=None),
])
def test_a_wrong_settings_file_stops_before_aws_and_hides_values(tmp_path, data):
    sessions = Sessions()
    with pytest.raises((runner.CheckConfigError, OrgAwsError)) as caught:
        _run(tmp_path, data=data, sessions=sessions)
    assert sessions.made == []
    assert not any(secret in str(caught.value) for secret in SECRETS)


def test_a_missing_settings_file_is_a_config_error(tmp_path):
    with pytest.raises(runner.CheckConfigError):
        runner.run(config_path=tmp_path / "none.json", env=_env(), approve=False, dry_run=True, out_dir=tmp_path / "results")


def test_a_settings_file_inside_the_repository_is_refused():
    with pytest.raises(runner.CheckConfigError, match="저장소 밖"):
        runner.load_target(Path(runner.__file__).resolve().parents[2] / "org_check.example.json")


@pytest.mark.parametrize("account", [None, "444455556666", ""])
def test_the_account_must_be_pinned_separately(tmp_path, account):
    sessions = Sessions()
    with pytest.raises(runner.CheckConfigError):
        _run(tmp_path, env=_env(SERVER_GUARD_ACCOUNT_ID=account), sessions=sessions)
    assert sessions.made == []


def test_only_the_approved_region_is_checked(tmp_path):
    sessions = Sessions()
    with pytest.raises(runner.CheckConfigError):
        _run(tmp_path, env=_env(SERVER_GUARD_REGION="us-east-1"), sessions=sessions)
    assert sessions.made == []


def test_without_a_broker_profile_the_default_credentials_are_not_used(tmp_path):
    sessions = Sessions()
    with pytest.raises(runner.CheckConfigError):
        _run(tmp_path, env=_env(SERVER_GUARD_BROKER_PROFILE=None), sessions=sessions)
    assert sessions.made == []


@pytest.mark.parametrize("caller", [
    f"arn:aws:iam::{BROKER_ACCT}:user/admin",
    f"arn:aws:iam::{BROKER_ACCT}:root",
    f"arn:aws:sts::{BROKER_ACCT}:assumed-role/admin/session-1",
    f"arn:aws:sts::{BROKER_ACCT}:assumed-role/cpc-broker-2/session-1",
    f"arn:aws:sts::{ACCT}:assumed-role/cpc-broker/session-1",
])
def test_a_caller_that_is_not_the_broker_role_stops_the_check(tmp_path, caller):
    sessions = Sessions(FakeSts(caller))
    checker = Checker()
    code, lines, *_ = _run(tmp_path, sessions=sessions, checker=checker)
    assert code == 2 and checker.calls == [] and sessions.sts.assumed == []
    assert "브로커 역할이 아니다" in lines and not any(secret in lines for secret in SECRETS)


def test_a_broker_role_with_a_path_matches_its_assumed_session(tmp_path):
    broker = f"arn:aws:iam::{BROKER_ACCT}:role/service/cpc-broker"
    code, _, _, checker = _run(tmp_path, data=_config(broker_principal_arn=broker), pin=broker)
    assert code == 0 and len(checker.calls) == 1


@pytest.mark.parametrize("sessions", [
    Sessions(FakeSts(identity_error="ExpiredToken")),
    Sessions(error=ProfileNotFound(profile="cpc-broker")),
])
def test_an_unreadable_broker_identity_stops_the_check(tmp_path, sessions):
    code, lines, _, checker = _run(tmp_path, sessions=sessions)
    assert code == 2 and checker.calls == []
    assert "브로커 신원을 확인하지 못했다" in lines and not any(secret in lines for secret in SECRETS)


MFA_REFUSED = "MultiFactorAuthentication failed with invalid MFA one time pass code. "
NOT_AUTHORIZED = f"User: arn:aws:iam::{BROKER_ACCT}:user/tester is not authorized to perform: sts:AssumeRole on resource: {BROKER}"
CALLER_NOT_ALLOWED = f"{NOT_AUTHORIZED} because no identity-based policy allows the sts:AssumeRole action"


@pytest.mark.parametrize("code, message, operation, shown, hidden", [
    ("AccessDenied", MFA_REFUSED, "AssumeRole", "MFA", "신뢰 정책"),
    ("AccessDenied", NOT_AUTHORIZED, "AssumeRole", "신뢰 정책", "MFA 코드"),
    ("AccessDenied", f"모르는 문구 {BROKER_ACCT}", "AssumeRole", "AccessDenied", "MFA"),
    ("AccessDenied", NOT_AUTHORIZED, "GetCallerIdentity", "AccessDenied", "신뢰 정책"),
    ("ExpiredToken", MFA_REFUSED, "AssumeRole", "ExpiredToken", "MFA"),
    ("AccessDenied", None, "AssumeRole", "AccessDenied", "MFA"),
])
def test_a_refused_broker_role_says_which_side_to_look_at(tmp_path, code, message, operation, shown, hidden):
    """프로파일이 브로커 역할을 맡다 거부되면 MFA 문제와 권한 문제를 나눠 알린다. AWS 문구는 계정 번호가 들어 있어 그대로 싣지 않는다."""
    refused = Sessions(error=ClientError({"Error": {"Code": code, "Message": message}}, operation))
    exit_code, lines, _, checker = _run(tmp_path, sessions=refused)
    text = lines + _reports(tmp_path)[0].read_text(encoding="utf-8")
    assert exit_code == 2 and checker.calls == []
    assert code in text and shown in text and hidden not in text
    assert not any(secret in text for secret in (*SECRETS, BROKER_ACCT, "arn:aws", "tester"))


@pytest.mark.parametrize("message", [NOT_AUTHORIZED, CALLER_NOT_ALLOWED])
def test_a_permission_refusal_names_both_the_caller_policy_and_the_role_trust(tmp_path, message):
    """같은 거부 문구가 호출자 정책 때문에도, 역할 신뢰 정책 때문에도 나온다 — 한쪽만 안내하지 않는다."""
    refused = Sessions(error=ClientError({"Error": {"Code": "AccessDenied", "Message": message}}, "AssumeRole"))
    _, lines, *_ = _run(tmp_path, sessions=refused)
    text = lines + _reports(tmp_path)[0].read_text(encoding="utf-8")
    assert "sts:AssumeRole을 허용하는지" in text and "신뢰 정책" in text
    assert not any(secret in text for secret in (*SECRETS, BROKER_ACCT, "arn:aws", "tester"))


def test_the_check_gets_the_recorded_values(tmp_path):
    code, _, sessions, checker = _run(tmp_path, data=_config(issued_owner_ids=["owner_1234567"]))
    account, kwargs = checker.calls[0]
    assert code == 0
    assert (account.account_id, account.external_id, account.org_ref) == (ACCT, EXT, "org_7f3a9c21")
    assert kwargs["sts"] is sessions.sts and kwargs["broker_principal_arn"] == BROKER
    assert kwargs["region"] == "ap-southeast-2" and kwargs["issued_owner_ids"] == frozenset({"owner_1234567"})
    assert sessions.made == [{"profile_name": "cpc-broker", "region_name": "ap-southeast-2"}]


def test_a_failed_check_returns_one_and_lists_the_findings_without_secrets(tmp_path):
    result = ConnectionCheck((CheckFinding("policy_mismatch", "delete", f"본문이 다르다 {ACCT} {EXT}"),
                              CheckFinding("tag_key_conflict", None, "`env` 태그 자원 1개")), ("read", "delete", "tag"), True)
    code, out, *_ = _run(tmp_path, checker=Checker(result))
    text = _reports(tmp_path)[0].read_text(encoding="utf-8")
    assert code == 1
    assert "불합격" in text and "policy_mismatch" in text and "tag_key_conflict" in text
    assert not any(secret in text + out for secret in SECRETS)
    assert "arn:aws" not in text


def test_a_passing_check_writes_a_passing_report(tmp_path):
    code, *_ = _run(tmp_path)
    text = _reports(tmp_path)[0].read_text(encoding="utf-8")
    assert code == 0 and "결과: 합격" in text and "확인하지 않는 것" in text
    assert not any(secret in text for secret in SECRETS)


def test_the_real_check_is_wired_to_the_broker_sts(tmp_path):
    sessions = Sessions(FakeSts(assume_error="AccessDenied"))
    lines: list[str] = []
    code = runner.run(config_path=_write(tmp_path, _config()), env=_env(SERVER_GUARD_APPROVED_BROKER_FILE=str(_pin(tmp_path))), approve=False, dry_run=False,
                      out_dir=tmp_path / "results", session_factory=sessions, now=NOW, say=lines.append)
    (call,) = sessions.sts.assumed
    assert code == 1 and call["RoleArn"].endswith(":role/cpc-read") and call["ExternalId"] == EXT
    text = _reports(tmp_path)[0].read_text(encoding="utf-8")
    assert "assume_failed" in text and not any(secret in text + "\n".join(lines) for secret in SECRETS)


def test_an_expired_broker_identity_stops_the_check_instead_of_failing_the_organization(tmp_path):
    code = runner.run(config_path=_write(tmp_path, _config()), env=_env(SERVER_GUARD_APPROVED_BROKER_FILE=str(_pin(tmp_path))), approve=False,
                      dry_run=False, out_dir=tmp_path / "results", session_factory=Sessions(FakeSts(assume_error="ExpiredToken")), now=NOW)
    assert code == 2
    text = _reports(tmp_path)[0].read_text(encoding="utf-8")
    assert "중단" in text and "ExpiredToken" in text and "불합격" not in text and not any(secret in text for secret in SECRETS)



def test_an_earlier_report_is_not_overwritten(tmp_path):
    _run(tmp_path)
    first = _reports(tmp_path)[0].read_text(encoding="utf-8")
    _run(tmp_path, checker=Checker(ConnectionCheck((), (), False)))
    reports = _reports(tmp_path)
    assert len(reports) == 2 and first in [r.read_text(encoding="utf-8") for r in reports]


def test_main_reports_a_setup_problem_with_exit_code_two(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("SERVER_GUARD_ACCOUNT_ID", ACCT)
    assert runner.main(["--config", str(tmp_path / "none.json"), "--dry-run"]) == 2
    assert "설정 파일" in capsys.readouterr().out


# ---- 승인한 서비스 브로커는 설정 파일과 따로 고정한다(D-118 ② 브로커 계정 하나) ----

@pytest.mark.parametrize("dry_run", [True, False])
@pytest.mark.parametrize("pin", [
    None,                                                       # 승인 파일 없음
    "",
    "not-an-arn",
    f"arn:aws:iam::{BROKER_ACCT}:role/other-broker",            # 설정의 브로커가 승인한 것이 아니다
    f"arn:aws:iam::{ACCT}:role/cpc-broker",
])
def test_a_broker_that_is_not_the_pinned_one_stops_before_aws(tmp_path, pin, dry_run):
    sessions = Sessions()
    with pytest.raises(runner.CheckConfigError) as caught:
        _run(tmp_path, sessions=sessions, pin=pin, dry_run=dry_run)
    assert sessions.made == []
    assert not any(secret in str(caught.value) for secret in SECRETS)


def test_a_broker_inside_the_checked_account_is_refused_even_when_pinned(tmp_path):
    inside = f"arn:aws:iam::{ACCT}:role/cpc-broker"
    sessions = Sessions(FakeSts(f"arn:aws:sts::{ACCT}:assumed-role/cpc-broker/s-1"))
    with pytest.raises(runner.CheckConfigError, match="다른 계정"):
        _run(tmp_path, data=_config(broker_principal_arn=inside), pin=inside, sessions=sessions)
    assert sessions.made == []


def test_a_pin_file_inside_the_repository_is_refused(tmp_path):
    inside = Path(runner.__file__).resolve().parents[2] / "org_check.example.json"
    sessions = Sessions()
    with pytest.raises(runner.CheckConfigError, match="저장소 밖"):
        _run(tmp_path, env=_env(SERVER_GUARD_APPROVED_BROKER_FILE=str(inside)), sessions=sessions)
    assert sessions.made == []


# ---- AWS를 부른 실행은 반드시 기록이 남는다 ----

def test_nothing_is_called_when_the_report_cannot_be_created(tmp_path):
    (tmp_path / "results").write_text("디렉터리가 아니다", encoding="utf-8")
    sessions = Sessions()
    with pytest.raises(runner.CheckConfigError, match="AWS를 부르지 않았다"):
        _run(tmp_path, sessions=sessions)
    assert sessions.made == []


def test_the_start_record_exists_before_the_first_aws_call(tmp_path):
    seen: list[str] = []

    class Looking(Sessions):
        def __call__(self, **kwargs):
            seen.extend(p.read_text(encoding="utf-8") for p in _reports(tmp_path))
            return super().__call__(**kwargs)

    _run(tmp_path, sessions=Looking())
    assert len(seen) == 1 and "끝나지 않음" in seen[0]
    final = _reports(tmp_path)
    assert len(final) == 1 and "끝나지 않음" not in final[0].read_text(encoding="utf-8")


def test_a_stopped_identity_check_is_recorded(tmp_path):
    sessions = Sessions(FakeSts(f"arn:aws:iam::{BROKER_ACCT}:user/admin"))
    assert _run(tmp_path, sessions=sessions)[0] == 2
    (report,) = _reports(tmp_path)
    text = report.read_text(encoding="utf-8")
    assert "결과: 중단" in text and not any(secret in text for secret in SECRETS)


def test_an_unexpected_failure_is_recorded_without_its_message(tmp_path):
    def boom(account, **_):
        raise RuntimeError(f"{ACCT} {EXT}")

    assert _run(tmp_path, checker=boom)[0] == 2
    (report,) = _reports(tmp_path)
    text = report.read_text(encoding="utf-8")
    assert "결과: 중단" in text and "RuntimeError" in text and not any(secret in text for secret in SECRETS)


def test_a_failed_final_write_keeps_the_start_record_and_says_so(tmp_path, monkeypatch):
    def full(*_):
        raise OSError("disk full")

    monkeypatch.setattr(runner.os, "replace", full)
    code, out, *_ = _run(tmp_path)
    (report,) = _reports(tmp_path)
    assert code == 2 and "합격" in out and "기록하지 못했다" in out
    assert "끝나지 않음" in report.read_text(encoding="utf-8")
    assert [p.name for p in (tmp_path / "results").iterdir()] == [report.name]      # 임시 파일을 남기지 않는다


def test_runs_without_an_aws_call_leave_no_record(tmp_path):
    with pytest.raises(RealCallNotApproved):
        _run(tmp_path, env=_env(SERVER_GUARD_ALLOW_ORG_CHECK=None))
    with pytest.raises(runner.CheckConfigError):
        _run(tmp_path, env=_env(SERVER_GUARD_BROKER_PROFILE=None))
    assert _reports(tmp_path) == []


# ---- 점검이 AWS를 부르기 전에 거부하는 것은 dry-run도 거부한다 ----

@pytest.mark.parametrize("dry_run", [True, False])
@pytest.mark.parametrize("owner", ["short", "name@example.com", "has space 1234", ""])
def test_a_wrong_owner_id_is_refused_before_aws(tmp_path, owner, dry_run):
    sessions = Sessions()
    with pytest.raises(OrgAwsError):
        _run(tmp_path, data=_config(issued_owner_ids=[owner]), sessions=sessions, dry_run=dry_run)
    assert sessions.made == []


@pytest.mark.parametrize("dry_run", [True, False])
def test_an_unreadable_template_is_refused_before_aws(tmp_path, monkeypatch, dry_run):
    monkeypatch.setitem(org_aws.ORG_TEMPLATE_FILES, "org-setup-v07", tmp_path / "missing-template.json")
    sessions = Sessions()
    with pytest.raises(OrgAwsError):
        _run(tmp_path, sessions=sessions, dry_run=dry_run)
    assert sessions.made == []


def test_main_does_not_print_the_message_of_an_unexpected_error(monkeypatch, capsys):
    def boom(**_):
        raise RuntimeError(f"{ACCT} {EXT}")

    monkeypatch.setattr(runner, "run", boom)
    assert runner.main(["--approve"]) == 2
    out = capsys.readouterr()
    assert "RuntimeError" in out.out and not any(secret in out.out + out.err for secret in SECRETS)


@pytest.mark.parametrize("enabled, word", [(True, "켜짐"), (False, "꺼짐"), (None, "확인하지 못함")])
def test_the_report_says_whether_the_deploy_part_is_on(tmp_path, enabled, word):
    code, *_ = _run(tmp_path, checker=Checker(ConnectionCheck((), ("read", "delete", "tag"), True, enabled)))
    assert f"- 배포 부분(선택 항목): {word}" in _reports(tmp_path)[0].read_text(encoding="utf-8").splitlines()    # 있는지만 적는다
    assert code == (1 if enabled is None else 0)


def test_the_report_does_not_call_an_open_deploy_role_locked(tmp_path):
    """요약은 켜졌는지만 말하고, 잠금이 풀린 것은 어긋남 표가 말한다 — 둘이 엇갈리면 읽는 사람이 닫혀 있다고 본다."""
    opened = CheckFinding("trust_deploy_open", "deploy", "신뢰 정책이 템플릿과 다르다")
    code, *_ = _run(tmp_path, checker=Checker(ConnectionCheck((opened,), ("read", "delete", "tag"), True, True)))
    report = _reports(tmp_path)[0].read_text(encoding="utf-8")
    assert code == 1 and "trust_deploy_open" in report and "잠겨" not in report


@pytest.mark.parametrize("failure, shown", [
    (ClientError({"Error": {"Code": "ExpiredToken", "Message": ACCT}}, "GetCallerIdentity"), "ExpiredToken"),
    (ServiceIdentityError("기관 역할 맡기 실패: ExpiredToken"), "ExpiredToken"),
    (OrgAwsError(f"예상하지 못한 문구 {ACCT}"), "OrgAwsError"),
    (RuntimeError(ACCT), "RuntimeError"),
    (KeyboardInterrupt(), "KeyboardInterrupt")])
@pytest.mark.parametrize("recordable", [True, False])
def test_the_screen_says_stopped_once_aws_may_have_been_called(tmp_path, monkeypatch, capsys, failure, shown, recordable):
    """「점검하지 않았다」는 AWS를 부르기 전에만 쓴다. 시작 기록을 만든 뒤에는 무엇으로 멈춰도 중단과 결과 파일을 알린다."""
    def fail(*args, **kwargs):
        raise failure
    sts = FakeSts()
    if isinstance(failure, ClientError):
        sts.get_caller_identity = fail
    for name, value in _env(SERVER_GUARD_APPROVED_BROKER_FILE=str(_pin(tmp_path))).items():
        monkeypatch.setenv(name, value)
    monkeypatch.chdir(tmp_path)
    real = runner.run
    monkeypatch.setattr(runner, "run", lambda **kw: real(**kw, session_factory=Sessions(sts), checker=fail))
    if not recordable:
        monkeypatch.setattr(runner, "_finish", lambda *a: (_ for _ in ()).throw(OSError()))
    assert runner.main(["--config", str(_write(tmp_path, _config())), "--approve"]) == 2
    out = "".join(capsys.readouterr())
    (report,) = _reports(tmp_path)
    assert "중단" in out and shown in out and report.name in out and "점검하지 않았다" not in out
    assert ("시작 기록만" in out) is not recordable
    assert not any(secret in out for secret in SECRETS)
