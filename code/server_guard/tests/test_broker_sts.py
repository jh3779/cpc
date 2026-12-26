"""브로커 신원으로 STS 클라이언트 만들기(`broker_sts`, D-118 ②). 실제 AWS와 실제 자격 도우미는 부르지 않는다."""
import json
import os
import subprocess
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from botocore.exceptions import ClientError, EndpointConnectionError

from server_guard import broker_sts
from server_guard.broker_sts import BrokerIdentity, BrokerIdentityError, broker_sts_client, fetch_broker_credentials, load_broker_identity

ACCOUNT, OTHER, REGION = "1" * 12, "2" * 12, "ap-southeast-2"
ANYWHERE = f"arn:aws:rolesanywhere:{REGION}:{ACCOUNT}"
CALLER = f"arn:aws:sts::{ACCOUNT}:assumed-role/cpc-broker/serial"


@pytest.fixture
def values(tmp_path):
    for name, mode in (("helper", 0o700), ("cert.pem", 0o644), ("key.pem", 0o600)):
        (tmp_path / name).write_text("x")
        (tmp_path / name).chmod(mode)
    return {"helper": str(tmp_path / "helper"), "certificate": str(tmp_path / "cert.pem"), "private_key": str(tmp_path / "key.pem"),
            "trust_anchor_arn": f"{ANYWHERE}:trust-anchor/ta-1", "profile_arn": f"{ANYWHERE}:profile/pr-1",
            "role_arn": f"arn:aws:iam::{ACCOUNT}:role/service/cpc-broker", "region": REGION}


def _answer(minutes=60, **changes):
    expires = (datetime.now(timezone.utc) + timedelta(minutes=minutes)).strftime("%Y-%m-%dT%H:%M:%SZ")
    return {"Version": 1, "AccessKeyId": "id-one", "SecretAccessKey": "value-one", "SessionToken": "value-two", "Expiration": expires, **changes}


def _helper(answer, code=0, calls=None):
    def run(command, **options):
        if calls is not None:
            calls.append((command, options))
        out = answer if isinstance(answer, bytes) else json.dumps(answer).encode()
        return SimpleNamespace(returncode=code, stdout=out, stderr=f"detail {ACCOUNT}".encode())
    return run


def _sts(caller=CALLER, error=None):
    def get_caller_identity():
        if error:
            raise error
        return {"Arn": caller}
    return SimpleNamespace(get_caller_identity=get_caller_identity)


# ---- 설정 ----

@pytest.mark.parametrize("change", [
    {"helper": "aws_signing_helper"}, {"private_key": "key.pem"}, {"certificate": None}, {"certificate": "/a\0b"},
    {"region": "Sydney"}, {"region": "us-east-1"},                                      # 앵커·프로필의 리전과 다르다
    {"trust_anchor_arn": f"{ANYWHERE}:profile/pr-1"}, {"profile_arn": f"{ANYWHERE}:trust-anchor/ta-1"},
    {"role_arn": f"arn:aws:iam::{ACCOUNT}:user/someone"}, {"role_arn": f"arn:aws:iam::{ACCOUNT}:root"},
    {"role_arn": f"arn:aws:iam::{OTHER}:role/cpc-broker"},                              # 다른 계정의 역할
    {"role_arn": f"arn:aws:iam::{ACCOUNT}:role/cpc-broker\n"},
    {"session_seconds": 900}, {"session_seconds": 43201}, {"session_seconds": True}, {"session_seconds": "3600"},
])
def test_a_wrong_setting_is_refused_without_showing_its_value(values, change):
    with pytest.raises(BrokerIdentityError) as error:
        BrokerIdentity(**{**values, **change})
    assert ACCOUNT not in str(error.value) and OTHER not in str(error.value) and values["helper"] not in str(error.value)


def test_the_repr_shows_neither_account_nor_paths(values):
    text = repr(BrokerIdentity(**values))
    assert ACCOUNT not in text and values["private_key"] not in text


def _write(path, data, mode=0o600):
    path.write_text(data if isinstance(data, str) else json.dumps(data))
    path.chmod(mode)
    return path


def test_the_settings_file_is_read(tmp_path, values):
    assert load_broker_identity(_write(tmp_path / "broker.json", values)) == BrokerIdentity(**values)
    assert load_broker_identity(_write(tmp_path / "broker.json", {**values, "session_seconds": 7200})).session_seconds == 7200


def test_a_settings_file_with_wrong_keys_or_open_permissions_is_refused(tmp_path, values):
    path = tmp_path / "broker.json"
    without_role = {k: v for k, v in values.items() if k != "role_arn"}
    for data, mode in ((without_role, 0o600), ({**values, "access_key": "x"}, 0o600), ([], 0o600), ("{", 0o600), (values, 0o640)):
        with pytest.raises(BrokerIdentityError):
            load_broker_identity(_write(path, data, mode))
    with pytest.raises(BrokerIdentityError):
        load_broker_identity(tmp_path / "missing.json")


def test_a_settings_file_inside_the_repository_is_refused(monkeypatch, tmp_path, values):
    monkeypatch.setattr(broker_sts, "REPO_ROOT", tmp_path.resolve())
    with pytest.raises(BrokerIdentityError, match="저장소 밖"):
        load_broker_identity(_write(tmp_path / "broker.json", values))


# ---- 도우미 부르기 ----

def test_the_helper_gets_only_the_configured_identity_and_no_service_environment(monkeypatch, values):
    monkeypatch.setenv("AWS_PROFILE", "someone-else")
    calls = []
    got = fetch_broker_credentials(BrokerIdentity(**values, session_seconds=7200), run=_helper(_answer(), calls=calls))
    (command, options), = calls
    assert command[:2] == [values["helper"], "credential-process"]
    assert dict(zip(command[2::2], command[3::2])) == {
        "--certificate": values["certificate"], "--private-key": values["private_key"], "--trust-anchor-arn": values["trust_anchor_arn"],
        "--profile-arn": values["profile_arn"], "--role-arn": values["role_arn"], "--region": REGION, "--session-duration": "7200"}
    assert options["env"] == {"PATH": "/usr/bin:/bin"} and options["timeout"] and not options.get("shell")
    assert (got["access_key"], got["secret_key"], got["token"]) == ("id-one", "value-one", "value-two")
    assert datetime.fromisoformat(got["expiry_time"]).utcoffset() is not None


@pytest.mark.parametrize("name,mode", [("private_key", 0o640), ("private_key", 0o604), ("certificate", 0o666), ("helper", 0o722), ("helper", 0o600)])
def test_files_others_could_read_or_replace_stop_before_the_helper_runs(values, name, mode):
    os.chmod(values[name], mode)
    calls = []
    with pytest.raises(BrokerIdentityError):
        fetch_broker_credentials(BrokerIdentity(**values), run=_helper(_answer(), calls=calls))
    assert calls == []


@pytest.mark.parametrize("name", ["helper", "certificate", "private_key"])
def test_a_missing_file_or_a_folder_stops_before_the_helper_runs(values, tmp_path, name):
    for path in (tmp_path / "missing", tmp_path):
        calls = []
        with pytest.raises(BrokerIdentityError):
            fetch_broker_credentials(BrokerIdentity(**{**values, name: str(path)}), run=_helper(_answer(), calls=calls))
        assert calls == []


@pytest.mark.parametrize("answer", [
    b"", b"not json", b"[]", b"[" * 100_000, _answer(Version=2), _answer(AccessKeyId=""), _answer(SecretAccessKey=None),
    {k: v for k, v in _answer().items() if k != "SessionToken"}, _answer(Expiration="soon"), _answer(Expiration=None),
    _answer(Expiration="2099-01-01T00:00:00"), _answer(minutes=-1),
])
def test_an_unusable_answer_is_refused(values, answer):
    with pytest.raises(BrokerIdentityError) as error:
        fetch_broker_credentials(BrokerIdentity(**values), run=_helper(answer))
    assert "value-one" not in str(error.value)


def test_a_failed_helper_does_not_leak_its_output(values):
    def slow(command, **_):
        raise subprocess.TimeoutExpired(command, 20, output=ACCOUNT.encode())

    def broken(*_, **__):
        raise PermissionError(13, "denied", values["helper"])

    for run in (_helper(_answer(), code=1), slow, broken):
        with pytest.raises(BrokerIdentityError) as error:
            fetch_broker_credentials(BrokerIdentity(**values), run=run)
        assert ACCOUNT not in str(error.value) and values["helper"] not in str(error.value)
        assert error.value.__suppress_context__ or error.value.__context__ is None


# ---- STS 클라이언트 ----

def _metadata(minutes=60, key="id-one"):
    return {"access_key": key, "secret_key": "value-one", "token": "value-two",
            "expiry_time": (datetime.now(timezone.utc) + timedelta(minutes=minutes)).isoformat()}


def test_the_client_is_returned_only_for_the_configured_broker_role(values):
    identity = BrokerIdentity(**values)
    good = _sts()
    assert broker_sts_client(identity, fetch=lambda _: _metadata(), client_factory=lambda *_: good) is good
    for caller in (f"arn:aws:iam::{ACCOUNT}:user/admin", f"arn:aws:sts::{OTHER}:assumed-role/cpc-broker/serial",
                   f"arn:aws:sts::{ACCOUNT}:assumed-role/cpc-broker-admin/serial", ""):
        with pytest.raises(BrokerIdentityError) as error:
            broker_sts_client(identity, fetch=lambda _: _metadata(), client_factory=lambda *_: _sts(caller))
        assert ACCOUNT not in str(error.value)


@pytest.mark.parametrize("error", [
    ClientError({"Error": {"Code": "ExpiredToken", "Message": ACCOUNT}}, "GetCallerIdentity"),
    EndpointConnectionError(endpoint_url=f"https://{ACCOUNT}.example"),
])
def test_an_identity_that_cannot_be_checked_is_not_used(values, error):
    with pytest.raises(BrokerIdentityError) as caught:
        broker_sts_client(BrokerIdentity(**values), fetch=lambda _: _metadata(), client_factory=lambda *_: _sts(error=error))
    assert ACCOUNT not in str(caught.value)


def test_credentials_are_fetched_again_before_they_expire_and_never_come_from_the_environment(monkeypatch, values):
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "ambient")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "ambient")
    monkeypatch.setenv("AWS_ENDPOINT_URL", "http://127.0.0.1:9")
    answers = [_metadata(minutes=5, key="first"), _metadata(minutes=60, key="second")]
    made = []

    def factory(credentials, region):
        made.append((credentials, broker_sts._sts_client(credentials, region)))
        return _sts()

    broker_sts_client(BrokerIdentity(**values), fetch=lambda _: answers.pop(0), client_factory=factory)
    credentials, client = made[0]
    assert client.meta.endpoint_url == f"https://sts.{REGION}.amazonaws.com"
    assert client._request_signer._credentials is credentials
    assert credentials.get_frozen_credentials().access_key == "second" and answers == []


def test_when_the_helper_fails_at_refresh_the_expired_credentials_are_not_used(values):
    answers = [_metadata(minutes=5)]
    made = []

    def fetch(_):
        if not answers:
            raise BrokerIdentityError("자격 도우미가 실패했다(종료 코드 1)")
        return answers.pop(0)

    broker_sts_client(BrokerIdentity(**values), fetch=fetch, client_factory=lambda c, _: made.append(c) or _sts())
    with pytest.raises(BrokerIdentityError):
        made[0].get_frozen_credentials()
