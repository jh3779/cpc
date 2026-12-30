"""기관 계정의 승인 삭제 시험 실행기(`l2_org_delete`)와 그때 쓰는 브로커 정책 시험. 실제 AWS는 부르지 않는다(모의 AWS).

지키는 것:
- 설정·실행 승인·브로커 신원·대상·그룹 ID 입력 중 하나라도 어긋나면 **삭제 역할을 맡지 않고 삭제 호출도 0회**다.
- 합격은 「삭제 호출 1회 + 잔여 0」일 때만이다. 읽지 못한 잔여는 0이 아니다.
- 결과를 모르는 삭제가 남아 있으면 다음 실행이 새로 지우지 않는다. 같은 계정·리전의 실행은 한 번에 하나다.
- 삭제 요청은 실제 전송이 한 번이다(SDK가 스스로 다시 보내지 않는다).
- 브로커 프로파일이 장기 키에서 시작하거나 자격을 얻는 방식이 하나로 정해지지 않으면 AWS를 부르지 않는다. 검사한 설정으로만 세션을 만든다.
- 이 컴퓨터의 기록 폴더에서 만든 계획만 지운다. 다른 컴퓨터의 실행은 지난 삭제의 결과를 알 수 없다.
- 실행기가 부르는 AWS 동작은 모두 템플릿 v07의 읽기·삭제 역할이 허용하는 것이다.
- 화면과 결과 파일에 계정 번호·External ID·만든 사람 ID·그룹 ID 전체를 싣지 않는다.
"""
from __future__ import annotations

import json
import re
import shlex
import shutil
from datetime import datetime, timedelta, timezone
from pathlib import Path

import boto3
import pytest
from botocore.awsrequest import AWSResponse
from botocore.exceptions import ClientError
from moto import mock_aws
from test_cfn_org_setup_template import PARAMS, gen, template  # noqa: F401 — fixture
from test_org_deploy_role import _policy, allowed

from server_guard import l2_org_delete as runner
from server_guard.aws_session import RealCallNotApproved
from server_guard.boto3_cloud import Boto3Cloud
from server_guard.l2_org_check import CheckConfigError
from server_guard.org_aws import OrgCloudAccount, assume_org_role
from server_guard.port import AccessDenied, CloudTimeout

ACCT, BROKER_ACCT = "1" * 12, "2" * 12
REGION = "ap-southeast-2"
EXT = "link-value-stage-0002"
PLAN, OWNER = "plan-stage2-1a2b3c4d", "own_0011223344556677"
BROKER = f"arn:aws:iam::{BROKER_ACCT}:role/cpc-broker"
CALLER = f"arn:aws:sts::{BROKER_ACCT}:assumed-role/cpc-broker/session-1"
TAGS = {"env": "test", "provision-id": PLAN, "cpc-owner": OWNER}
ACCOUNT = dict(org_ref="org_stage002", account_id=ACCT, tag_prefix="cpc-", external_id=EXT, template_version="org-setup-v07",
               **{f"{p}_role_arn": f"arn:aws:iam::{ACCT}:role/cpc-{p}" for p in ("read", "delete", "tag")})


KEYLESS = {"cpc-broker": {"role_arn": BROKER, "source_profile": "signin"}, "signin": {"login_session": "session-value"}}


def _profiles(folder, profiles, name="aws-config"):
    """AWS 설정 파일(`name`이 `aws-credentials`면 공유 자격 파일)을 쓴다."""
    prefix = "" if name == "aws-credentials" else "profile "
    (folder / name).write_text("\n".join(f"[{p if p.startswith('sso-session ') else prefix + p}]\n" + "\n".join(f"{k} = {v}" for k, v in values.items()) for p, values in profiles.items()))


class Broker:
    """브로커 프로파일의 STS. 역할 맡기는 모의 AWS로 넘기고 목적별로 남긴다."""

    def __init__(self):
        self.caller, self.assumed, self.made = CALLER, [], 0
        self.inner = boto3.client("sts", region_name=REGION)

    def __call__(self, **_kw):
        self.made += 1
        return self

    def client(self, _name):
        return self

    def get_caller_identity(self):
        return {"Arn": self.caller}

    def assume_role(self, **kw):
        self.assumed.append(kw["RoleArn"].rsplit("-", 1)[-1])
        return self.inner.assume_role(**kw)


class Stage:
    """모의 기관 계정 하나와 실행기 설정."""

    def __init__(self, tmp_path):
        self.tmp, self.broker, self.said, self.asked = tmp_path, Broker(), [], []
        self.answer, self.slept, self.clock = None, [], datetime.now(timezone.utc)
        self.env = {"SERVER_GUARD_REGION": REGION, "SERVER_GUARD_ACCOUNT_ID": ACCT, "SERVER_GUARD_BROKER_PROFILE": "cpc-broker",
                    "SERVER_GUARD_APPROVED_BROKER_FILE": str(tmp_path / "broker")}
        (tmp_path / "broker").write_text(BROKER)
        self.config()
        session = assume_org_role(OrgCloudAccount(**ACCOUNT), "read", sts=self.broker.inner, session_name="seed", region=REGION).session
        self.ec2 = session.client("ec2")
        self.vpc = self.ec2.describe_vpcs()["Vpcs"][0]["VpcId"]
        self.group = self.make(TAGS)
        self.register(PLAN)

    def register(self, plan):
        """이 컴퓨터에서 만든 계획으로 적는다(`--new-plan`이 하는 일에서 이름만 고정)."""
        runner._register_plan(runner._state_path(self.tmp / "state", ACCT, REGION), plan)

    def config(self, **over):
        data = {**ACCOUNT, "broker_principal_arn": BROKER, "issued_owner_ids": [OWNER], **over}
        (self.tmp / "org_check.json").write_text(json.dumps(data))

    def make(self, tags, name="stage-two"):
        return self.ec2.create_security_group(GroupName=name, Description="x", VpcId=self.vpc, TagSpecifications=[
            {"ResourceType": "security-group", "Tags": [{"Key": k, "Value": v} for k, v in tags.items()]}])["GroupId"]

    def ask(self, prompt):
        self.asked.append(prompt)
        if callable(self.answer):
            return self.answer()
        return self.group if self.answer is None else self.answer

    def run(self, **over):
        kw = dict(config_path=self.tmp / "org_check.json", env=self.env, group_id=self.group, plan_id=PLAN, owner_id=OWNER, approve=True, dry_run=False,
                  out_dir=self.tmp / "results", state_dir=self.tmp / "state", session_factory=self.broker, ask=self.ask,
                  now=lambda: self.clock, sleep=self.slept.append, say=self.said.append)
        kw.update(over)
        return runner.run(**kw)

    def report(self):
        return sorted((self.tmp / "results").glob("*.md"), key=lambda p: p.stat().st_mtime_ns)[-1].read_text()

    def groups(self):
        return {g["GroupId"] for g in self.ec2.describe_security_groups()["SecurityGroups"]}

    def assert_kept(self):
        assert self.group in self.groups()
        assert "delete" not in self.broker.assumed


@pytest.fixture
def stage(tmp_path, monkeypatch):
    for key in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN"):
        monkeypatch.setenv(key, "testing")
    monkeypatch.setenv("AWS_CONFIG_FILE", str(tmp_path / "aws-config"))
    monkeypatch.setenv("AWS_SHARED_CREDENTIALS_FILE", str(tmp_path / "aws-credentials"))
    _profiles(tmp_path, KEYLESS)
    for key in ("SERVER_GUARD_CLAIM_DB", "SERVER_GUARD_CLAIM_SCOPE", "SERVER_GUARD_CLAIM_HEAD_FILE", "SERVER_GUARD_CLAIM_TIMEOUT"):
        monkeypatch.delenv(key, raising=False)
    with mock_aws():
        yield Stage(tmp_path)


def _failing(monkeypatch, name, error, *, after=False):
    """실제 어댑터의 한 동작을 실패시킨다. `after`면 AWS에는 반영된 뒤 응답을 잃은 상황이다."""
    original = getattr(Boto3Cloud, name)

    def fail(self, *args, **kwargs):
        if after:
            original(self, *args, **kwargs)
        raise error
    monkeypatch.setattr(Boto3Cloud, name, fail)
    return original


# ---------------------------------------------------------------- 합격

def test_one_typed_approval_deletes_the_one_group_and_nothing_is_left(stage):
    other = stage.make({**TAGS, "provision-id": "plan-other"}, "other")
    before = stage.groups()
    assert stage.run() == 0
    assert before - stage.groups() == {stage.group} and other in stage.groups()
    assert len(stage.asked) == 1 and stage.group in stage.asked[0]
    assert stage.broker.assumed == ["read", "delete"]
    report = stage.report()
    assert "## 결과: 합격" in report and "삭제 호출 1회" in report and "): 0개" in report
    assert "| delete | DeleteSecurityGroup | 1 |" in report and report.count("| delete |") == 1
    events = [json.loads(line)["event"] for line in next((stage.tmp / "state").glob("*/audit.jsonl")).read_text().splitlines()]
    assert events.index("owner_asked") < events.index("approval_issued") < events.index("gate_decision") < events.index("executed")


def test_running_again_finds_nothing_to_delete(stage):
    assert stage.run() == 0
    stage.broker.assumed.clear()
    assert stage.run() == 2
    assert "delete" not in stage.broker.assumed and len(stage.asked) == 1


def test_neither_the_screen_nor_the_report_carries_identifying_values(stage):
    assert stage.run() == 0
    stage.group = stage.make(TAGS, "second")
    stage.answer = "no"
    assert stage.run() == 2
    shown = "\n".join(stage.said) + "".join(p.read_text() for p in (stage.tmp / "results").glob("*.md"))
    for secret in (ACCT, BROKER_ACCT, EXT, OWNER, stage.group, "arn:aws"):
        assert secret not in shown
    assert f"sg-…{stage.group[-4:]}" not in "\n".join(stage.said)


def test_an_unexpected_error_is_shown_by_its_kind_only(stage):
    def broken():
        raise RuntimeError(f"{ACCT} {EXT} {OWNER}")
    stage.answer = broken
    assert stage.run() == 2
    shown = "\n".join(stage.said) + stage.report()
    assert "RuntimeError" in shown and not any(secret in shown for secret in (ACCT, EXT, OWNER))
    stage.assert_kept()


def test_the_report_masks_identifying_values_even_if_a_line_carries_them(stage):
    request = runner.load_request(config_path=stage.tmp / "org_check.json", env=stage.env, group_id=stage.group, plan_id=PLAN, owner_id=OWNER)
    text = runner._document(request, started=stage.clock, status="중단", body=[f"{ACCT} {EXT} {OWNER} {stage.group}"])
    assert f"<ACCT> <EXTERNAL_ID> <OWNER> sg-…{stage.group[-4:]}" in text


def test_the_local_record_is_private_and_kept_apart_per_account(stage):
    assert stage.run() == 0
    folder, = (stage.tmp / "state").iterdir()
    assert folder.stat().st_mode & 0o077 == 0 and ACCT not in folder.name
    assert runner._state_path(stage.tmp / "state", ACCT, REGION) == folder
    assert folder not in (runner._state_path(stage.tmp / "state", ACCT, "us-east-1"), runner._state_path(stage.tmp / "state", "3" * 12, REGION))


# ---------------------------------------------------------------- 시작 전에 멈춤

@pytest.mark.parametrize("over", [
    {"group_id": ""}, {"group_id": "sg-app"}, {"group_id": "i-0123456789abcdef0"}, {"group_id": "sg-0123abcd\n"}, {"plan_id": "stage2"}, {"plan_id": ""},
    {"owner_id": "own_other00000001"}, {"owner_id": ""},
])
def test_wrong_arguments_stop_before_any_session(stage, over):
    with pytest.raises(CheckConfigError):
        stage.run(**over)
    assert stage.broker.made == 0 and not (stage.tmp / "results").exists()


@pytest.mark.parametrize("name, value", [
    ("SERVER_GUARD_REGION", "us-east-1"), ("SERVER_GUARD_ACCOUNT_ID", "3" * 12), ("SERVER_GUARD_ACCOUNT_ID", None), ("SERVER_GUARD_BROKER_PROFILE", None),
])
def test_a_setting_that_was_not_approved_separately_stops_before_any_session(stage, name, value):
    stage.env = {k: v for k, v in {**stage.env, name: value}.items() if v is not None}
    with pytest.raises(CheckConfigError):
        stage.run()
    assert stage.broker.made == 0


def test_another_broker_than_the_approved_one_stops_before_any_session(stage):
    (stage.tmp / "broker").write_text(BROKER.replace("cpc-broker", "someone"))
    with pytest.raises(CheckConfigError):
        stage.run()
    assert stage.broker.made == 0


@pytest.mark.parametrize("env", [{}, {"SERVER_GUARD_ALLOW_ORG_CHECK": "1"}, {"SERVER_GUARD_ALLOW_REAL_AWS": "1"}, {"SERVER_GUARD_ALLOW_ORG_DELETE": "yes"}])
def test_the_approval_of_another_run_does_not_open_this_one(stage, env):
    with pytest.raises(RealCallNotApproved):
        stage.run(approve=False, env={**stage.env, **env})
    assert stage.broker.made == 0


def test_a_dry_run_makes_no_session_and_no_file(stage):
    assert stage.run(approve=False, dry_run=True) == 0
    assert stage.broker.made == 0 and not (stage.tmp / "results").exists() and not list((stage.tmp / "state").glob("*/run.lock"))
    assert not any(secret in "".join(stage.said) for secret in (ACCT, EXT, OWNER, stage.group))


def test_partial_shared_claim_settings_stop_before_any_session(stage, monkeypatch):
    monkeypatch.setenv("SERVER_GUARD_CLAIM_SCOPE", "x")
    with pytest.raises(runner.ClaimConfigError):
        stage.run()
    assert stage.broker.made == 0


def test_a_report_that_cannot_be_created_stops_before_any_session(stage):
    (stage.tmp / "results").write_text("not a folder")
    with pytest.raises(CheckConfigError):
        stage.run()
    assert stage.broker.made == 0


def test_a_caller_that_is_not_the_broker_role_assumes_nothing(stage):
    stage.broker.caller = f"arn:aws:iam::{BROKER_ACCT}:user/admin"
    assert stage.run() == 2
    assert stage.broker.assumed == [] and stage.asked == []
    assert "삭제 호출은 없었다" in stage.report()


STATIC = {"aws_access_key_id": "testing", "aws_secret_access_key": "testing"}
EXPORT = "aws configure export-credentials --profile {} --format process"
VIA_HOP = {"role_arn": BROKER, "source_profile": "hop"}
SSO = {"sso_start_url": "https://example.test/start", "sso_region": REGION, "sso_account_id": BROKER_ACCT, "sso_role_name": "x"}


@pytest.mark.parametrize("profiles", [
    {"cpc-broker": {"role_arn": BROKER, "source_profile": "user"}, "user": STATIC},
    {"cpc-broker": {"role_arn": BROKER, "source_profile": "user"}, "user": {**STATIC, "login_session": "x"}},
    {"cpc-broker": {"role_arn": BROKER, "source_profile": "user"}, "user": {**STATIC, "aws_session_token": "testing"}},
    {"cpc-broker": {"role_arn": BROKER, "source_profile": "hop"}, "hop": {"role_arn": BROKER, "source_profile": "user"}, "user": STATIC},
    {"cpc-broker": {"role_arn": BROKER, "source_profile": "hop"}, "hop": {"credential_process": EXPORT.format("user")}, "user": STATIC},
    {"cpc-broker": {"role_arn": BROKER, "source_profile": "hop"}, "hop": {"credential_process": "print-my-keys --profile signin"}, "signin": {"login_session": "x"}},
    {"cpc-broker": {"role_arn": BROKER, "source_profile": "hop"}, "hop": {"credential_process": "tool print stored-keys --profile signin"}, "signin": {"login_session": "x"}},
    {"cpc-broker": {"role_arn": BROKER, "source_profile": "hop"}, "hop": {"credential_process": "aws 'unclosed"}},
    {"cpc-broker": {"role_arn": BROKER, "credential_source": "Environment"}},
    {"cpc-broker": {"role_arn": BROKER, "source_profile": "signin", "web_identity_token_file": "/token"}, "signin": {"login_session": "x"}},
    {"cpc-broker": {"role_arn": BROKER, "source_profile": "cpc-broker"}},
    {"cpc-broker": {"role_arn": BROKER, "source_profile": "gone"}},
    {"cpc-broker": {"role_arn": BROKER, "source_profile": "empty"}, "empty": {"region": REGION}},
    {"cpc-broker": STATIC},
    {},
    # 로그인 설정이 모자라면 SDK는 같은 프로파일의 다른 방식으로 넘어간다
    {"cpc-broker": VIA_HOP, "hop": {"sso_start_url": "https://example.test/start", "credential_process": "print-my-keys"}},
    {"cpc-broker": VIA_HOP, "hop": {**SSO, "credential_process": "print-my-keys"}},
    {"cpc-broker": VIA_HOP, "hop": {"login_session": "x", "credential_process": "print-my-keys"}},
    {"cpc-broker": VIA_HOP, "hop": {"login_session": "x", "credential_process": EXPORT.format("signin")}, "signin": {"login_session": "x"}},
    {"cpc-broker": VIA_HOP, "hop": {"login_session": "x", "web_identity_token_file": "/token"}},
    {"cpc-broker": VIA_HOP, "hop": {"login_session": "x", **SSO}},
    {"cpc-broker": VIA_HOP, "hop": {"login_session": ""}},
    {"cpc-broker": {**VIA_HOP, "credential_source": "Environment"}, "hop": {"login_session": "x"}},
    {"cpc-broker": {**VIA_HOP, "credential_process": "print-my-keys"}, "hop": {"login_session": "x"}},
    *({"cpc-broker": VIA_HOP, "hop": {k: v for k, v in SSO.items() if k != missing}} for missing in SSO),
    {"cpc-broker": VIA_HOP, "hop": {"sso_session": "corp", "sso_account_id": BROKER_ACCT, "sso_role_name": "x"}},
    {"cpc-broker": VIA_HOP, "hop": {"sso_session": "corp", "sso_account_id": BROKER_ACCT, "sso_role_name": "x"},
     "sso-session corp": {"sso_region": REGION}},
    # 역할을 맡지 않는 프로파일은 로그인 자격을 못 얻으면 SDK가 컨테이너·서버 자격까지 찾는다
    {"cpc-broker": {"login_session": "x"}},
])
@pytest.mark.parametrize("dry_run", [False, True])
def test_a_broker_profile_that_may_start_from_a_stored_key_stops_before_any_session(stage, profiles, dry_run):
    _profiles(stage.tmp, profiles)
    with pytest.raises(CheckConfigError) as caught:
        stage.run(dry_run=dry_run)
    assert stage.broker.made == 0 and not (stage.tmp / "results").exists()
    assert BROKER_ACCT not in str(caught.value) and "testing" not in str(caught.value)


def test_a_key_in_the_shared_credentials_file_is_seen_too(stage):
    _profiles(stage.tmp, {"signin": STATIC}, "aws-credentials")
    with pytest.raises(CheckConfigError, match="저장된 키"):
        stage.run()
    assert stage.broker.made == 0


@pytest.mark.parametrize("profiles", [
    {"cpc-broker": VIA_HOP, "hop": SSO},
    {"cpc-broker": VIA_HOP, "hop": {"sso_session": "corp", "sso_account_id": BROKER_ACCT, "sso_role_name": "x"},
     "sso-session corp": {"sso_start_url": "https://example.test/start", "sso_region": REGION}},
    {"cpc-broker": {"role_arn": BROKER, "source_profile": "hop"}, "hop": {"credential_process": EXPORT.format("signin")}, "signin": {"login_session": "x"}},
])
def test_a_broker_profile_that_starts_from_a_sign_in_is_accepted(stage, profiles):
    _profiles(stage.tmp, profiles)
    copied = []

    def factory(**kw):
        config = kw["botocore_session"].full_config
        copied.append({**config["profiles"], **{f"sso-session {name}": values for name, values in config["sso_sessions"].items()}})
        return stage.broker(**kw)
    assert stage.run(session_factory=factory) == 0
    signed_in = {name: values for name, values in profiles.items() if "credential_process" not in values}
    assert copied[0].keys() == profiles.keys() and {name: copied[0][name] for name in signed_in} == signed_in


def _fake_aws_command(stage, monkeypatch):
    """자격 대신 자기가 읽게 된 설정을 `seen`에 남기는 `aws` 명령."""
    seen, folder = stage.tmp / "seen", stage.tmp / "bin"
    folder.mkdir()
    (folder / "aws").write_text(f'''#!/bin/sh
{{ echo "args=$*"; echo "credentials=$AWS_SHARED_CREDENTIALS_FILE"; cat "$AWS_CONFIG_FILE"; }} > "{seen}"
echo '{{"Version": 1, "AccessKeyId": "testing", "SecretAccessKey": "testing"}}'
''')
    (folder / "aws").chmod(0o755)
    monkeypatch.setenv("PATH", f"{folder}:/usr/bin:/bin")
    return seen


def test_the_credentials_come_from_the_checked_settings_even_through_the_aws_command(stage, monkeypatch):
    """검사한 뒤 설정 파일이 저장된 키로 바뀌어도, SDK와 SDK가 부르는 `aws` 명령은 검사한 설정만 읽는다."""
    seen, methods = _fake_aws_command(stage, monkeypatch), []
    _profiles(stage.tmp, {"cpc-broker": {**VIA_HOP, "region": REGION}, "hop": {"credential_process": EXPORT.format("signin")},
                          "signin": {"login_session": "checked", "region": REGION}, "unrelated": {"login_session": "elsewhere"}})

    def factory(**kw):
        _profiles(stage.tmp, {"cpc-broker": STATIC, "hop": STATIC, "signin": STATIC})
        _profiles(stage.tmp, {"cpc-broker": STATIC, "hop": STATIC, "signin": STATIC}, "aws-credentials")
        real = boto3.Session(**kw)
        credentials = real.get_credentials()
        credentials.get_frozen_credentials()
        methods.append((real.profile_name, credentials.method))
        return stage.broker(**kw)
    assert stage.run(session_factory=factory) == 0
    assert methods == [("cpc-broker", "assume-role")]
    read = seen.read_text()
    assert "args=configure export-credentials --profile signin --format process\n" in read and "credentials=/dev/null\n" in read
    assert "login_session = checked" in read and read.count(f"region = {REGION}") == 2 and "aws_access_key_id" not in read and "elsewhere" not in read


def test_the_copied_settings_are_private_and_gone_after_the_run(stage):
    folders = []

    def factory(**kw):
        path = Path(kw["botocore_session"].get_config_variable("config_file"))
        folders.append((path, path.stat().st_mode & 0o077, path.parent.stat().st_mode & 0o077))
        return stage.broker(**kw)
    assert stage.run(session_factory=factory) == 0
    (path, file_mode, folder_mode), = folders
    assert folder_mode == 0 and not path.exists()


@pytest.mark.parametrize("name", ["with space", "quo'te", "한글"])
def test_a_profile_name_survives_the_copy(stage, monkeypatch, name):
    seen = _fake_aws_command(stage, monkeypatch)
    quoted = shlex.quote(name)
    (stage.tmp / "aws-config").write_text(f"""[profile cpc-broker]
role_arn = {BROKER}
source_profile = hop
[profile hop]
credential_process = aws configure export-credentials --profile {quoted}
[profile {quoted}]
login_session = checked
""")

    def factory(**kw):
        boto3.Session(**kw).get_credentials().get_frozen_credentials()
        return stage.broker(**kw)
    assert stage.run(session_factory=factory) == 0
    assert f"--profile {name}\n" in seen.read_text() or f"--profile {name} --format process\n" in seen.read_text()


def test_settings_that_do_not_survive_the_copy_stop_before_any_session(stage, monkeypatch):
    monkeypatch.setattr(runner, "_config_text", lambda _checked, _path: "[profile cpc-broker]\nregion = x\n")
    assert stage.run() == 2
    assert stage.broker.made == 0 and "검사한 설정" in stage.report()


# ---------------------------------------------------------------- 이 컴퓨터에서 만든 계획

def _another_computer(stage, name="other-home"):
    return stage.tmp / name


def test_another_computer_cannot_delete_for_a_plan_it_did_not_make(stage, monkeypatch):
    """첫 컴퓨터가 삭제의 결과를 모르는 채 끝났다. 그 기록이 없는 컴퓨터에서 같은 계획의 다른 그룹을 지울 수 없어야 한다."""
    get, down = Boto3Cloud.get, []

    def lose(self, *_args, **_kwargs):
        down.append(1)
        raise CloudTimeout("lost")

    def read(self, rid):
        if down:
            raise CloudTimeout("lost")
        return get(self, rid)
    with monkeypatch.context() as lost:
        lost.setattr(Boto3Cloud, "delete", lose)
        lost.setattr(Boto3Cloud, "get", read)
        assert stage.run() == 1
    made, first = stage.broker.made, stage.group
    stage.ec2.delete_tags(Resources=[first], Tags=[{"Key": "provision-id"}])
    stage.group = stage.make(TAGS, "replacement")
    for dry_run in (True, False):
        with pytest.raises(CheckConfigError, match="이 컴퓨터에서 만든 계획이 아니다"):
            stage.run(state_dir=_another_computer(stage), dry_run=dry_run)
    assert stage.broker.made == made and {first, stage.group} <= stage.groups() and not _another_computer(stage).exists()


def test_a_copied_record_is_not_the_original_one(stage):
    """기록 폴더를 복사하면 그 뒤의 의도와 잠금은 서로 보이지 않는다."""
    shutil.copytree(stage.tmp / "state", _another_computer(stage))
    with pytest.raises(CheckConfigError, match="이 컴퓨터에서 만든 계획이 아니다"):
        stage.run(state_dir=_another_computer(stage))
    assert stage.broker.made == 0


@pytest.mark.parametrize("content", ["", "x", "0", "-1"])
def test_a_plan_record_that_cannot_be_read_as_ours_stops_before_any_session(stage, content):
    next((stage.tmp / "state").glob(f"*/{PLAN}.plan")).write_text(content)
    with pytest.raises(CheckConfigError):
        stage.run()
    assert stage.broker.made == 0


def test_a_plan_belongs_to_one_account_and_region(stage):
    assert runner._registered(runner._state_path(stage.tmp / "state", ACCT, REGION), PLAN)
    assert not runner._registered(runner._state_path(stage.tmp / "state", ACCT, "us-east-1"), PLAN)


def test_a_new_plan_is_made_without_calling_aws_and_can_be_used(stage):
    plans = []
    for _ in range(2):
        assert runner.new_plan(config_path=stage.tmp / "org_check.json", env=stage.env, state_dir=stage.tmp / "fresh", say=stage.said.append) == 0
        plans.append(re.search(r"plan-stage2-[0-9a-f]{16}", stage.said[-1])[0])
    assert plans[0] != plans[1] and stage.broker.made == 0
    folder, = (stage.tmp / "fresh").iterdir()
    assert folder.stat().st_mode & 0o077 == 0
    stage.group = stage.make({**TAGS, "provision-id": plans[1]}, "for-new-plan")
    assert stage.run(plan_id=plans[1], state_dir=stage.tmp / "fresh") == 0
    assert not any(secret in "".join(stage.said) for secret in (ACCT, EXT, OWNER, BROKER))


def test_a_new_plan_needs_the_same_separate_approvals(stage):
    (stage.tmp / "broker").write_text(BROKER.replace("cpc-broker", "someone"))
    with pytest.raises(CheckConfigError):
        runner.new_plan(config_path=stage.tmp / "org_check.json", env=stage.env, state_dir=stage.tmp / "fresh", say=stage.said.append)
    assert not (stage.tmp / "fresh").exists()


def test_a_plan_is_never_registered_twice(stage):
    with pytest.raises(FileExistsError):
        stage.register(PLAN)


# ---------------------------------------------------------------- 대상 확인

@pytest.mark.parametrize("change", [
    {"env": "prod"}, {"env": None}, {"provision-id": "plan-other"}, {"provision-id": None}, {"cpc-owner": "own_other00000001"}, {"cpc-owner": None}, {"keep": "true"},
])
def test_a_group_that_is_not_plainly_ours_is_never_offered_for_approval(stage, change):
    stage.group = stage.make({k: v for k, v in {**TAGS, **change}.items() if v is not None}, "changed")
    stage.ec2.delete_tags(Resources=[g for g in stage.groups() if g != stage.group], Tags=[{"Key": "provision-id"}])
    assert stage.run() == 2
    assert stage.asked == []
    stage.assert_kept()


def test_a_group_in_use_is_never_offered_for_approval(stage):
    subnet = stage.ec2.describe_subnets()["Subnets"][0]["SubnetId"]
    stage.ec2.create_network_interface(SubnetId=subnet, Groups=[stage.group])
    assert stage.run() == 2
    assert stage.asked == [] and "쓰는 곳 1개" in stage.report()
    stage.assert_kept()


@pytest.mark.parametrize("kind", ["security_group", "volume"])
def test_another_resource_of_the_same_plan_stops_the_run(stage, kind):
    if kind == "security_group":
        stage.make(TAGS, "sibling")
    else:
        stage.ec2.create_volume(AvailabilityZone=f"{REGION}a", Size=1, TagSpecifications=[
            {"ResourceType": "volume", "Tags": [{"Key": "provision-id", "Value": PLAN}]}])
    assert stage.run() == 2
    assert stage.asked == [] and "다른 자원이 1개" in stage.report()
    stage.assert_kept()


def _default_group(stage):
    return next(g["GroupId"] for g in stage.ec2.describe_security_groups()["SecurityGroups"] if g["GroupName"] == "default" and g["VpcId"] == stage.vpc)


def test_a_default_group_with_the_plan_tag_stops_the_run(stage):
    """제품의 목록은 기본 보안 그룹을 후보에서 뺀다. 잔여를 셀 때도 빠지면 남아 있는데 0이 된다."""
    stage.ec2.create_tags(Resources=[_default_group(stage)], Tags=[{"Key": "provision-id", "Value": PLAN}])
    assert stage.run() == 2
    assert stage.asked == [] and "다른 자원이 1개" in stage.report()
    stage.assert_kept()


def test_a_default_group_tagged_during_the_run_is_counted_as_left(stage, monkeypatch):
    original = Boto3Cloud.delete

    def tagged(self, *args, **kwargs):
        original(self, *args, **kwargs)
        stage.ec2.create_tags(Resources=[_default_group(stage)], Tags=[{"Key": "provision-id", "Value": PLAN}])
    monkeypatch.setattr(Boto3Cloud, "delete", tagged)
    assert stage.run() == 1
    assert "잔여 1개" in stage.report()


def test_the_default_group_itself_can_never_be_the_target(stage):
    stage.group = _default_group(stage)
    stage.ec2.create_tags(Resources=[stage.group], Tags=[{"Key": k, "Value": v} for k, v in TAGS.items()])
    assert stage.run() == 2
    assert stage.asked == []
    stage.assert_kept()


def test_a_group_that_does_not_exist_is_not_a_success(stage):
    assert stage.run(group_id="sg-0123456789abcdef0") == 2
    assert stage.asked == []
    stage.assert_kept()


@pytest.mark.parametrize("name", ["get", "security_group_users", "list_inventory"])
def test_a_read_that_fails_before_the_approval_deletes_nothing(stage, monkeypatch, name):
    _failing(monkeypatch, name, ClientError({"Error": {"Code": "UnauthorizedOperation", "Message": f"{ACCT} {EXT}"}}, "Describe"))
    assert stage.run() == 2
    assert stage.asked == [] and ACCT not in stage.report()
    stage.assert_kept()


# ---------------------------------------------------------------- 승인

@pytest.mark.parametrize("answer", ["", "y", "yes", "sg-", "other"])
def test_anything_but_the_full_group_id_is_a_refusal(stage, answer):
    stage.answer = stage.group[:-1] if answer == "other" else answer
    assert stage.run() == 2
    stage.assert_kept()
    assert "| delete |" not in stage.report()


@pytest.mark.parametrize("error", [EOFError(), KeyboardInterrupt()])
def test_no_terminal_or_ctrl_c_at_the_question_deletes_nothing(stage, error):
    def stop():
        raise error
    stage.answer = stop
    assert stage.run() == 2
    stage.assert_kept()


@pytest.mark.parametrize("change", ["tag", "keep", "in_use"])
def test_a_group_changed_while_the_question_is_open_is_not_deleted(stage, change):
    def answer():
        if change == "in_use":
            subnet = stage.ec2.describe_subnets()["Subnets"][0]["SubnetId"]
            stage.ec2.create_network_interface(SubnetId=subnet, Groups=[stage.group])
        else:
            stage.ec2.create_tags(Resources=[stage.group], Tags=[{"Key": "keep" if change == "keep" else "note", "Value": "true"}])
        return stage.group
    stage.answer = answer
    assert stage.run() == 1
    assert "## 결과: 불합격" in stage.report() and "삭제 호출 0회" in stage.report() and "): 1개" in stage.report()
    stage.assert_kept()


def test_an_approval_that_expires_before_the_delete_deletes_nothing(stage, monkeypatch):
    original = runner.execute_delete

    def late(**kw):
        stage.clock += runner.APPROVAL_TTL + timedelta(seconds=1)
        return original(**{**kw, "now": stage.clock})
    monkeypatch.setattr(runner, "execute_delete", late)
    assert stage.run() == 1
    assert "approval_expired" in stage.report()
    stage.assert_kept()


# ---------------------------------------------------------------- 결과

def test_a_group_still_visible_for_a_moment_is_waited_for(stage, monkeypatch):
    original, seen = Boto3Cloud.list_inventory, []
    ghost = Boto3Cloud(REGION, session=assume_org_role(OrgCloudAccount(**ACCOUNT), "read", sts=stage.broker.inner, session_name="seed", region=REGION).session).get(stage.group)

    def lagging(self, kinds=None):
        seen.append(1)
        found = original(self, kinds)
        return [*found, ghost] if 2 <= len(seen) <= 3 else found
    monkeypatch.setattr(Boto3Cloud, "list_inventory", lagging)
    assert stage.run() == 0
    assert stage.slept == [runner.SETTLE_SECONDS] * 2


@pytest.mark.parametrize("left", ["remains", "unreadable"])
def test_leftovers_or_an_unreadable_account_after_the_delete_is_a_failure(stage, monkeypatch, left):
    original, seen = Boto3Cloud.list_inventory, []

    def after(self, kinds=None):
        seen.append(1)
        found = original(self, kinds)
        if len(seen) == 1:
            stage.kept = [r for r in found if r.id == stage.group]
            return found
        if left == "unreadable":
            raise AccessDenied("UnauthorizedOperation")
        return [*found, *stage.kept]
    monkeypatch.setattr(Boto3Cloud, "list_inventory", after)
    assert stage.run() == 1
    assert ("잔여 1개" if left == "remains" else "잔여를 확인하지 못함") in stage.report()
    assert len(stage.slept) == runner.SETTLE_ATTEMPTS - 1


def test_a_refused_delete_is_a_failure_with_the_group_still_there(stage, monkeypatch):
    _failing(monkeypatch, "delete", AccessDenied("UnauthorizedOperation"))
    assert stage.run() == 1
    assert "## 결과: 불합격(DENIED" in stage.report() and "): 1개" in stage.report()
    assert stage.group in stage.groups()


def test_a_lost_answer_is_settled_by_reading_the_account_not_by_a_second_delete(stage, monkeypatch):
    _failing(monkeypatch, "delete", CloudTimeout("lost"), after=True)
    assert stage.run() == 0
    assert "삭제 호출 1회" in stage.report() and stage.group not in stage.groups()


@pytest.mark.parametrize("applied", [False, True])
def test_an_unknown_result_blocks_the_next_run_until_the_group_is_seen_gone(stage, monkeypatch, applied):
    delete, get, down = Boto3Cloud.delete, Boto3Cloud.get, []

    def lose(self, *args, **kwargs):
        if applied:
            delete(self, *args, **kwargs)
        down.append(1)                                   # 응답을 잃고, 바로 뒤의 확인 조회도 실패한다
        raise CloudTimeout("lost")

    def read(self, rid):
        if down:
            raise CloudTimeout("lost")
        return get(self, rid)
    monkeypatch.setattr(Boto3Cloud, "delete", lose)
    monkeypatch.setattr(Boto3Cloud, "get", read)
    assert stage.run() == 1
    assert "## 결과: 결과 불명" in stage.report()
    monkeypatch.setattr(Boto3Cloud, "delete", delete)
    monkeypatch.setattr(Boto3Cloud, "get", get)
    first, stage.group = stage.group, stage.make(TAGS, "second")
    if not applied:                                      # 같은 계획의 자원이 둘이라 멈추는 것과 섞이지 않게 한다
        stage.ec2.delete_tags(Resources=[first], Tags=[{"Key": "provision-id"}])
    stage.broker.assumed.clear()
    assert stage.run() == (0 if applied else 2)          # 앞의 삭제가 반영됐으면 그때 확정하고 새 승인을 받는다
    assert ("delete" in stage.broker.assumed) is applied and len(stage.asked) == (2 if applied else 1)
    if not applied:
        assert "지난 실행의 삭제 결과를 아직 모른다" in stage.report()


def _first_answer_is_an_error(monkeypatch, operation):
    """`operation`의 첫 전송에 503을 돌려준다. 전송할 때마다 하나씩 쌓이는 목록을 준다."""
    sent, make = [], boto3.Session.client

    class Raw:
        def stream(self, *_a, **_k):
            yield b"<Response><Errors><Error><Code>ServiceUnavailable</Code><Message>x</Message></Error></Errors></Response>"

    def first_fails(request, **_kw):
        sent.append(1)
        return AWSResponse(request.url, 503, {}, Raw()) if len(sent) == 1 else None

    def client(self, name, *args, **kwargs):
        made = make(self, name, *args, **kwargs)
        made.meta.events.register_first(f"before-send.ec2.{operation}", first_fails)
        return made
    monkeypatch.setattr(boto3.Session, "client", client)
    return sent


def test_a_transient_server_error_is_not_sent_again(stage, monkeypatch):
    """SDK 기본 설정은 일시 오류에 같은 삭제를 다시 보낸다. 그러면 두 번 보내고도 「1회」로 합격할 수 있다."""
    sent = _first_answer_is_an_error(monkeypatch, "DeleteSecurityGroup")
    assert stage.run() == 1
    assert len(sent) == 1                                # 모의 AWS는 503을 줘도 요청을 처리한다 — 그룹이 남았는지는 여기서 보지 않는다
    assert "## 결과: 결과 불명" in stage.report() and "| delete | DeleteSecurityGroup | 1 |" in stage.report()


def test_a_request_the_sdk_sends_again_is_counted_twice(stage, monkeypatch):
    sent = _first_answer_is_an_error(monkeypatch, "DescribeSecurityGroups")
    clouds = runner._RoleClouds()
    clouds(assume_org_role(OrgCloudAccount(**ACCOUNT), "read", sts=stage.broker.inner, session_name="seed", region=REGION)).get(stage.group)
    assert len(sent) == 2 and clouds.sent == [("read", "DescribeSecurityGroups")] * 2


def test_a_second_run_cannot_start_beside_a_running_one(stage, monkeypatch):
    """첫 실행이 응답을 기다리는 동안 시작한 실행은 앞의 결과를 모른 채 다른 그룹을 지울 수 있다 — 시작하지 못해야 한다."""
    delete, get, down, second = Boto3Cloud.delete, Boto3Cloud.get, [], []
    replacement = stage.make({**TAGS, "provision-id": "plan-later"}, "replacement")
    stage.register("plan-later")

    def lose(self, *_args, **_kwargs):
        made = stage.broker.made
        try:
            second.append(stage.run(group_id=replacement, plan_id="plan-later", ask=lambda _prompt: replacement))
        except CheckConfigError as exc:
            second.append(str(exc))
        second.append(stage.broker.made - made)
        down.append(1)
        raise CloudTimeout("lost")

    def read(self, rid):
        if down:
            raise CloudTimeout("lost")
        return get(self, rid)
    monkeypatch.setattr(Boto3Cloud, "delete", lose)
    monkeypatch.setattr(Boto3Cloud, "get", read)
    assert stage.run() == 1
    assert "이미 실행 중" in str(second[0]) and second[1] == 0
    monkeypatch.setattr(Boto3Cloud, "delete", delete)
    monkeypatch.setattr(Boto3Cloud, "get", get)
    assert stage.run(group_id=replacement, plan_id="plan-later", ask=lambda _prompt: replacement) == 2   # 첫 결과를 모르는 동안은 계속 막힌다
    assert {stage.group, replacement} <= stage.groups()


def test_a_finished_or_failed_run_leaves_the_lock_free(stage):
    stage.answer = "no"
    assert stage.run() == 2
    stage.answer = None
    assert stage.run() == 0


def test_a_run_stopped_while_deleting_says_that_the_call_was_made(stage, monkeypatch):
    _failing(monkeypatch, "delete", KeyboardInterrupt(), after=True)
    assert stage.run() == 2
    assert "삭제 호출이 나갔다" in stage.report() and "삭제 호출이 나갔다" in stage.said[-1]


def test_a_result_that_cannot_be_written_is_reported_and_leaves_the_start_record(stage, monkeypatch):
    def full(*_a):
        raise OSError("disk full")
    monkeypatch.setattr(runner, "_finish", full)
    assert stage.run() == 2
    assert "합격" in stage.said[-1] and "시작함 — 끝나지 않음" in stage.report()


@pytest.mark.parametrize("deletes, left, ok", [(1, 0, True), (0, 0, False), (2, 0, False), (1, 1, False), (1, None, False)])
def test_a_pass_needs_exactly_one_delete_and_a_confirmed_zero(deletes, left, ok):
    assert runner._verdict(runner.ExecResult("EXECUTED"), deletes, left)[0] is ok


# ---------------------------------------------------------------- 명령줄

def test_the_command_never_prints_a_value_from_an_unexpected_error(monkeypatch, capsys):
    def broken(**_kw):
        raise RuntimeError(f"{ACCT} {EXT}")
    monkeypatch.setattr(runner, "run", broken)
    assert runner.main(["--group", "sg-0123abcd", "--plan", PLAN, "--owner", OWNER]) == 2
    out = capsys.readouterr().out
    assert "RuntimeError" in out and ACCT not in out and EXT not in out


def test_the_command_has_no_way_around_typing_the_group_id():
    options = set(re.findall(r'add_argument\("(--[a-z-]+)"', open(runner.__file__, encoding="utf-8").read()))
    assert options == {"--config", "--group", "--plan", "--owner", "--approve", "--dry-run", "--new-plan"}


@pytest.mark.parametrize("argv", [[], ["--group", "sg-0123abcd"], ["--group", "sg-0123abcd", "--plan", PLAN], ["--new-plan", "--approve"],
                                  ["--new-plan", "--dry-run"], ["--new-plan", "--plan", PLAN]])
def test_making_a_plan_and_deleting_are_never_mixed(monkeypatch, argv):
    for name in ("run", "new_plan"):
        monkeypatch.setattr(runner, name, lambda **_kw: pytest.fail("실행되면 안 된다"))
    with pytest.raises(SystemExit) as stopped:
        runner.main(argv)
    assert stopped.value.code == 2


def test_the_new_plan_command_reaches_the_same_record_folder_as_a_run(monkeypatch):
    seen = []
    monkeypatch.setattr(runner, "new_plan", lambda **kw: seen.append(kw["state_dir"]) or 0)
    monkeypatch.setattr(runner, "run", lambda **kw: seen.append(kw["state_dir"]) or 0)
    assert runner.main(["--new-plan"]) == 0
    assert runner.main(["--group", "sg-0123abcd", "--plan", PLAN, "--owner", OWNER]) == 0
    assert seen[0] == seen[1]


# ---------------------------------------------------------------- 권한: 템플릿 v07의 역할과 브로커 정책

IAM_NAME = {"GetMetricStatistics": "cloudwatch:GetMetricStatistics"}


def test_every_call_is_one_the_two_template_roles_allow(stage, template, monkeypatch):  # noqa: F811
    """모의 AWS는 권한을 평가하지 않으므로, 부른 동작을 템플릿의 정책 문구와 대조한다. 서버·디스크·스냅샷이 있는 계정에서 센다."""
    subnet = stage.ec2.describe_subnets()["Subnets"][0]["SubnetId"]
    image = stage.ec2.describe_images()["Images"][0]["ImageId"]
    stage.ec2.run_instances(ImageId=image, MinCount=1, MaxCount=1, SubnetId=subnet)
    volume = stage.ec2.create_volume(AvailabilityZone=f"{REGION}a", Size=1)["VolumeId"]
    stage.ec2.create_snapshot(VolumeId=volume)
    seen, original = [], runner._RoleClouds
    monkeypatch.setattr(runner, "_RoleClouds", lambda: seen.append(original()) or seen[-1])
    assert stage.run() == 0
    calls = set(seen[0].sent)
    assert {name for role, name in calls if role == "read"} >= {"DescribeInstances", "DescribeVolumes", "DescribeSnapshots", "DescribeNetworkInterfaces",
                                                                "DescribeSecurityGroups", "GetMetricStatistics"}
    group = f"arn:aws:ec2:{REGION}:ACCOUNT:security-group/{stage.group}"
    tagged = {**{f"aws:ResourceTag/{k}": v for k, v in TAGS.items()}, "aws:PrincipalTag/provision-id": PLAN, "aws:PrincipalTag/cpc-owner": OWNER}
    params = {**PARAMS, "AWS::AccountId": "ACCOUNT"}
    for role, name in calls:
        policy = _policy(template, "ReadRole" if role == "read" else "DeleteRole", params)
        action = IAM_NAME.get(name, f"ec2:{name}")
        assert allowed(policy, action, "*" if role == "read" else group, {} if role == "read" else tagged), (role, action)
    assert not allowed(_policy(template, "DeleteRole", params), "ec2:DeleteSecurityGroup", group, {**tagged, "aws:ResourceTag/provision-id": "plan-other"})


def _broker_policy(gen, prefix="cpc-"):  # noqa: F811
    text = (gen.POLICY_DIR / "IAM정책-서비스브로커-기관삭제-v01.json").read_text(encoding="utf-8")
    for blank, value in (("<접두어>", prefix), ("<기관 계정>", "ACCOUNT"), ("<계획 ID>", PLAN)):
        assert blank in text
        text = text.replace(blank, value)
    assert "<" not in text                                # 준비 안내에 없는 빈칸이 남지 않는다
    return json.loads(text)


def _role(prefix, purpose, account="ACCOUNT"):
    return f"arn:aws:iam::{account}:role/{prefix}{purpose}"


def _session(prefix="cpc-", **tags):
    tags = {"provision-id": PLAN, f"{prefix}owner": OWNER} if not tags else {k.replace("_", "-"): v for k, v in tags.items()}
    return {**{f"aws:RequestTag/{k}": v for k, v in tags.items()}, "aws:TagKeys": list(tags)}


@pytest.mark.parametrize("prefix", ["cpc-", "abcde-"])
def test_the_broker_can_become_only_the_read_and_delete_roles_of_one_account(gen, prefix):  # noqa: F811
    broker = _broker_policy(gen, prefix)
    for action in ("sts:AssumeRole", "sts:SetSourceIdentity"):
        for purpose in ("read", "delete", "tag", "deploy", "server"):
            assert allowed(broker, action, _role(prefix, purpose), {}) is (purpose in ("read", "delete")), (action, purpose)
        assert not allowed(broker, action, _role(prefix, "delete", "OTHER"), {})
    assert not any("*" in a for st in broker["Statement"] for a in st["Action"])


@pytest.mark.parametrize("prefix", ["cpc-", "abcde-"])
def test_the_broker_can_tag_only_a_delete_session_for_this_plan(gen, prefix):  # noqa: F811
    broker = _broker_policy(gen, prefix)
    good = _session(prefix)
    assert allowed(broker, "sts:TagSession", _role(prefix, "delete"), good)
    for purpose in ("read", "tag", "deploy", "server"):
        assert not allowed(broker, "sts:TagSession", _role(prefix, purpose), good), purpose
    for bad in ({"provision_id": "plan-other", "cpc_owner": OWNER}, {"provision_id": PLAN}, {"cpc_owner": OWNER},
                {"provision_id": PLAN, "cpc_owner": OWNER, "env": "test"}):
        assert not allowed(_broker_policy(gen), "sts:TagSession", _role("cpc-", "delete"), _session(**bad)), bad


def test_the_product_sends_exactly_the_session_tags_the_broker_may_send(stage, gen, monkeypatch):  # noqa: F811
    sent, inner = [], stage.broker.assume_role
    monkeypatch.setattr(stage.broker, "assume_role", lambda **kw: sent.append(kw) or inner(**kw))
    assert stage.run() == 0
    for call in sent:
        purpose = call["RoleArn"].rsplit("-", 1)[-1]
        tags = {t["Key"]: t["Value"] for t in call.get("Tags", [])}
        assert bool(tags) is (purpose == "delete")
        if tags:
            context = {**{f"aws:RequestTag/{k}": v for k, v in tags.items()}, "aws:TagKeys": list(tags)}
            assert allowed(_broker_policy(gen), "sts:TagSession", _role("cpc-", purpose), context)


def test_the_guide_names_the_policy_file_and_the_owner_tag(gen):  # noqa: F811
    guide = runner.__doc__
    assert "IAM정책-서비스브로커-기관삭제-v01.json" in guide and (gen.POLICY_DIR / "IAM정책-서비스브로커-기관삭제-v01.json").exists()
    for tag in ("env=test", "provision-id=<계획 ID>", "<접두어>owner=<만든 사람 ID>"):
        assert tag in guide
