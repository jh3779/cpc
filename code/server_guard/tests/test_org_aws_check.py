"""기관 AWS 계정 연결 점검(`org_aws.check_connection`, D-137 ① 1.1.2) 시험.

지키는 것:
- 점검은 **읽기 역할만** 맡는다(삭제·태그 역할은 맡지 않는다). 맡기에 실패하면 IAM을 부르지 않고 그 사실만 결과로 낸다.
- 세 역할을 조회해 템플릿 v01이 만든 모양인지 대조한다 — 역할 존재·ARN, `<접두어>template-version` 태그, 신뢰 정책(브로커 하나만·
  `sts:AssumeRole`은 External ID 조건이 있어야·삭제·태그 역할의 `sts:TagSession`은 `provision-id`·`<접두어>owner` 두 키만).
- **실제 템플릿 JSON으로 만든 역할은 통과한다**(점검 규칙이 템플릿과 어긋나면 이 시험이 깨진다).
- 하나라도 어긋나면 `ok`가 거짓이다(실패-폐쇄). 결과 메시지에 계정 번호·External ID를 싣지 않는다.
"""
from __future__ import annotations

import copy
import json
import re
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote

import pytest
from botocore.exceptions import ClientError, EndpointConnectionError

from server_guard import org_aws
from server_guard.org_aws import OrgAwsError, OrgCloudAccount, check_connection

ACCT = "111122223333"
EXT = "Ab3_dEf-ghIjk.LmNoPqRs"
BROKER_ACCT = "999988887777"
OTHER = "444455556666"
BROKER = f"arn:aws:iam::{BROKER_ACCT}:role/cpc-broker"
PREFIX = "cpc-"
TEMPLATE = Path(__file__).resolve().parents[3] / "docs/02_technical-design/policies/CFN템플릿-기관설정-v01.json"
ROLE_RESOURCES = {"read": "ReadRole", "delete": "DeleteRole", "tag": "TagRole"}


def _account(**over) -> OrgCloudAccount:
    fields = dict(org_ref="org_7f3a9c21", account_id=ACCT, tag_prefix=PREFIX, external_id=EXT,
                  read_role_arn=f"arn:aws:iam::{ACCT}:role/{PREFIX}read",
                  delete_role_arn=f"arn:aws:iam::{ACCT}:role/{PREFIX}delete",
                  tag_role_arn=f"arn:aws:iam::{ACCT}:role/{PREFIX}tag",
                  template_version="org-setup-v01")
    fields.update(over)
    return OrgCloudAccount(**fields)


def _resolve(node, params):
    """템플릿의 `Ref`·`Fn::Sub`만 풀어 실제 배포 뒤 IAM이 돌려줄 문서 모양을 만든다(신뢰 정책·태그에 쓰이는 함수는 이 둘뿐)."""
    if isinstance(node, dict):
        if set(node) == {"Ref"}:
            return params[node["Ref"]]
        if set(node) == {"Fn::Sub"}:
            return re.sub(r"\$\{([^}]+)\}", lambda m: params[m[1]], node["Fn::Sub"])
        return {k: _resolve(v, params) for k, v in node.items()}
    if isinstance(node, list):
        return [_resolve(v, params) for v in node]
    return node


def _template_roles(*, prefix=PREFIX, external_id=EXT, broker=BROKER) -> dict[str, dict]:
    template = json.loads(TEMPLATE.read_text(encoding="utf-8"))
    params = {"TagPrefix": prefix, "ExternalId": external_id, "BrokerPrincipalArn": broker, "AWS::AccountId": ACCT}
    roles = {}
    for resource in ROLE_RESOURCES.values():
        props = template["Resources"][resource]["Properties"]
        name = _resolve(props["RoleName"], params)
        roles[name] = {
            "Path": "/", "RoleName": name, "RoleId": "AROAFAKE", "Arn": f"arn:aws:iam::{ACCT}:role/{name}",
            "AssumeRolePolicyDocument": _resolve(props["AssumeRolePolicyDocument"], params),
            "MaxSessionDuration": props["MaxSessionDuration"],
            "Tags": _resolve(props.get("Tags", []), params),
        }
    return roles


class FakeSts:
    def __init__(self, *, error: str | None = None):
        self.calls: list[dict] = []
        self._error = error

    def assume_role(self, **kwargs):
        self.calls.append(kwargs)
        if self._error:
            raise ClientError({"Error": {"Code": self._error, "Message": EXT}}, "AssumeRole")
        name = kwargs["RoleArn"].rsplit("/", 1)[-1]
        return {"Credentials": {"AccessKeyId": "ASIAFAKE", "SecretAccessKey": "s", "SessionToken": "t",
                                "Expiration": datetime(2030, 1, 1, tzinfo=timezone.utc)},
                "AssumedRoleUser": {"Arn": f"arn:aws:sts::{ACCT}:assumed-role/{name}/{kwargs['RoleSessionName']}"}}


class FakeIam:
    def __init__(self, roles: dict[str, dict], *, errors: dict[str, Exception] | None = None):
        self.roles = roles
        self.errors = errors or {}
        self.calls: list[str] = []

    def get_role(self, *, RoleName):
        self.calls.append(RoleName)
        if RoleName in self.errors:
            raise self.errors[RoleName]
        if RoleName not in self.roles:
            raise ClientError({"Error": {"Code": "NoSuchEntity", "Message": f"role {RoleName} in {ACCT}"}}, "GetRole")
        return {"Role": copy.deepcopy(self.roles[RoleName])}


def _check(iam: FakeIam, *, sts=None, account=None):
    sessions = []

    def factory(session):
        sessions.append(session)
        return iam

    result = check_connection(account or _account(), sts=sts or FakeSts(), broker_principal_arn=BROKER,
                              session_name="cpc-connect-check", region="ap-northeast-2", iam_factory=factory)
    return result, sessions


def _codes(result) -> set[tuple[str, str | None]]:
    return {(f.code, f.purpose) for f in result.findings}


def _statements(roles, purpose):
    return roles[f"{PREFIX}{purpose}"]["AssumeRolePolicyDocument"]["Statement"]


# ---- 통과 ----

def test_roles_built_from_the_real_template_pass():
    sts, iam = FakeSts(), FakeIam(_template_roles())
    result, sessions = _check(iam, sts=sts)
    assert result.ok, result.findings
    assert result.findings == ()
    assert result.checked_roles == ("read", "delete", "tag")
    assert iam.calls == ["cpc-read", "cpc-delete", "cpc-tag"]
    # 읽기 역할 하나만, 세션 태그 없이 맡는다
    assert [c["RoleArn"].rsplit("/", 1)[-1] for c in sts.calls] == ["cpc-read"]
    assert "Tags" not in sts.calls[0] and sts.calls[0]["ExternalId"] == EXT
    assert sessions[0].role_arn.endswith(":role/cpc-read")


def test_other_prefix_from_the_real_template_also_passes():
    acc = _account(tag_prefix="lab-", read_role_arn=f"arn:aws:iam::{ACCT}:role/lab-read",
                   delete_role_arn=f"arn:aws:iam::{ACCT}:role/lab-delete", tag_role_arn=f"arn:aws:iam::{ACCT}:role/lab-tag")
    result, _ = _check(FakeIam(_template_roles(prefix="lab-")), account=acc)
    assert result.ok, result.findings


def test_policy_document_as_url_encoded_string_is_read_too():
    roles = _template_roles()
    for role in roles.values():
        role["AssumeRolePolicyDocument"] = quote(json.dumps(role["AssumeRolePolicyDocument"]))
    result, _ = _check(FakeIam(roles))
    assert result.ok, result.findings


def test_extra_deny_statement_only_narrows_and_passes():
    roles = _template_roles()
    _statements(roles, "delete").append({"Effect": "Deny", "Principal": "*", "Action": "sts:AssumeRole",
                                         "Condition": {"Bool": {"aws:SecureTransport": "false"}}})
    result, _ = _check(FakeIam(roles))
    assert result.ok, result.findings


# ---- 맡기 실패 ----

def test_assume_failure_is_reported_and_iam_is_not_called():
    iam = FakeIam(_template_roles())
    result, sessions = _check(iam, sts=FakeSts(error="AccessDenied"))
    assert not result.ok
    assert _codes(result) == {("assume_failed", "read")}
    assert result.checked_roles == ()
    assert iam.calls == [] and sessions == []
    assert "AccessDenied" in result.findings[0].detail
    assert EXT not in result.findings[0].detail


@pytest.mark.parametrize("kwargs", [
    {"broker_principal_arn": f"arn:aws:iam::{BROKER_ACCT}:root"},
    {"broker_principal_arn": "*"},
    {"broker_principal_arn": None},
    {"session_name": "me@example.com"},
    {"region": "seoul"},
    {"sts": None},
])
def test_bad_inputs_raise_before_any_call(kwargs):
    sts, iam = FakeSts(), FakeIam(_template_roles())
    args = dict(sts=sts, broker_principal_arn=BROKER, session_name="cpc-connect-check", region="ap-northeast-2",
                iam_factory=lambda s: iam)
    args.update(kwargs)
    with pytest.raises(OrgAwsError):
        check_connection(_account(), **args)
    assert sts.calls == [] and iam.calls == []


# ---- 역할 조회 ----

def test_missing_role_is_reported_and_others_still_checked():
    roles = _template_roles()
    del roles["cpc-tag"]
    result, _ = _check(FakeIam(roles))
    assert not result.ok
    assert _codes(result) == {("role_missing", "tag")}
    assert result.checked_roles == ("read", "delete")


@pytest.mark.parametrize("error, code", [
    (ClientError({"Error": {"Code": "AccessDenied", "Message": ACCT}}, "GetRole"), "read_denied"),
    (ClientError({"Error": {"Code": "Throttling", "Message": ACCT}}, "GetRole"), "iam_error"),
    (EndpointConnectionError(endpoint_url="https://iam.amazonaws.com"), "iam_error"),
])
def test_iam_errors_become_findings(error, code):
    result, _ = _check(FakeIam(_template_roles(), errors={"cpc-delete": error}))
    assert not result.ok
    assert _codes(result) == {(code, "delete")}
    assert all(ACCT not in f.detail for f in result.findings)


def test_unexpected_response_shape_is_a_finding():
    class OddIam(FakeIam):
        def get_role(self, *, RoleName):
            self.calls.append(RoleName)
            return {"Role": "not-a-dict"} if RoleName == "cpc-read" else super().get_role(RoleName=RoleName)

    result, _ = _check(OddIam(_template_roles()))
    assert _codes(result) == {("role_shape_unexpected", "read")}
    assert not result.ok


def test_role_arn_must_match_the_stored_link():
    roles = _template_roles()
    roles["cpc-delete"]["Arn"] = f"arn:aws:iam::{ACCT}:role/team/cpc-delete"
    result, _ = _check(FakeIam(roles))
    assert _codes(result) == {("role_arn_mismatch", "delete")}


@pytest.mark.parametrize("tags, code", [
    ([], "version_tag_missing"),
    (None, "version_tag_missing"),
    ([{"Key": "cpc-template-version", "Value": "org-setup-v00"}], "version_mismatch"),
    ([{"Key": "other-template-version", "Value": "org-setup-v01"}], "version_tag_missing"),
])
def test_template_version_tag_is_checked_on_each_role(tags, code):
    roles = _template_roles()
    if tags is None:
        del roles["cpc-read"]["Tags"]          # 태그가 없는 역할은 GetRole 응답에 `Tags` 키 자체가 없다
    else:
        roles["cpc-read"]["Tags"] = tags
    result, _ = _check(FakeIam(roles))
    assert _codes(result) == {(code, "read")}


# ---- 신뢰 정책 ----

@pytest.mark.parametrize("principal", [
    {"AWS": "*"},
    "*",
    {"AWS": f"arn:aws:iam::{ACCT}:root"},
    {"AWS": [BROKER, f"arn:aws:iam::{OTHER}:root"]},
    {"Service": "ec2.amazonaws.com"},
    {"AWS": BROKER, "Service": "ec2.amazonaws.com"},
])
def test_trust_must_name_only_the_broker(principal):
    roles = _template_roles()
    _statements(roles, "read")[0]["Principal"] = principal
    result, _ = _check(FakeIam(roles))
    assert ("trust_extra_principal", "read") in _codes(result)
    assert not result.ok


def test_single_element_principal_list_is_the_same_broker():
    roles = _template_roles()
    _statements(roles, "read")[0]["Principal"] = {"AWS": [BROKER]}
    result, _ = _check(FakeIam(roles))
    assert result.ok, result.findings


def test_not_principal_or_not_action_allow_is_rejected():
    roles = _template_roles()
    st = _statements(roles, "tag")[0]
    st["NotAction"] = st.pop("Action")
    result, _ = _check(FakeIam(roles))
    assert ("trust_extra_action", "tag") in _codes(result)


@pytest.mark.parametrize("condition", [
    None,
    {},
    {"StringLike": {"sts:ExternalId": "*"}},
    {"StringEquals": {"aws:SourceAccount": ACCT}},
])
def test_assume_without_external_id_condition_is_rejected(condition):
    roles = _template_roles()
    st = _statements(roles, "delete")[0]
    if condition is None:
        st.pop("Condition")
    else:
        st["Condition"] = condition
    result, _ = _check(FakeIam(roles))
    assert ("trust_no_external_id", "delete") in _codes(result)


def test_external_id_condition_with_another_value_is_rejected():
    roles = _template_roles()
    _statements(roles, "tag")[0]["Condition"]["StringEquals"]["sts:ExternalId"] = "Zz9_other-external.id00"
    result, _ = _check(FakeIam(roles))
    assert ("trust_external_id_mismatch", "tag") in _codes(result)
    assert all(EXT not in f.detail and "Zz9_other" not in f.detail for f in result.findings)


def test_second_statement_opening_assume_without_condition_is_caught():
    roles = _template_roles()
    _statements(roles, "read").append({"Effect": "Allow", "Principal": {"AWS": BROKER}, "Action": "sts:AssumeRole"})
    result, _ = _check(FakeIam(roles))
    assert ("trust_no_external_id", "read") in _codes(result)


def test_condition_key_case_does_not_hide_the_external_id():
    roles = _template_roles()
    _statements(roles, "read")[0]["Condition"] = {"StringEquals": {"STS:externalid": EXT}}
    result, _ = _check(FakeIam(roles))
    assert result.ok, result.findings


@pytest.mark.parametrize("action", ["sts:*", "*", ["sts:AssumeRole", "sts:SetSourceIdentity"], "sts:AssumeRoleWithWebIdentity"])
def test_actions_beyond_assume_and_tag_session_are_rejected(action):
    roles = _template_roles()
    _statements(roles, "read")[0]["Action"] = action
    result, _ = _check(FakeIam(roles))
    assert ("trust_extra_action", "read") in _codes(result)


def test_no_assume_statement_is_reported():
    roles = _template_roles()
    _statements(roles, "delete")[0]["Effect"] = "Deny"
    result, _ = _check(FakeIam(roles))
    assert ("trust_no_assume", "delete") in _codes(result)


def test_read_role_must_not_accept_session_tags():
    roles = _template_roles()
    tag_stmt = copy.deepcopy(_statements(roles, "delete")[1])
    _statements(roles, "read").append(tag_stmt)
    result, _ = _check(FakeIam(roles))
    assert ("trust_tag_session_on_read", "read") in _codes(result)


@pytest.mark.parametrize("purpose", ["delete", "tag"])
def test_write_roles_need_a_tag_session_statement(purpose):
    roles = _template_roles()
    del _statements(roles, purpose)[1]
    result, _ = _check(FakeIam(roles))
    assert ("trust_no_tag_session", purpose) in _codes(result)


@pytest.mark.parametrize("condition", [
    None,
    {"Null": {"aws:TagKeys": "false"}},
    {"Null": {"aws:TagKeys": "false"}, "ForAllValues:StringEquals": {"aws:TagKeys": ["provision-id", "cpc-owner", "env"]}},
    {"Null": {"aws:TagKeys": "false"}, "ForAllValues:StringEquals": {"aws:TagKeys": ["provision-id"]}},
    {"Null": {"aws:TagKeys": "false"}, "ForAllValues:StringLike": {"aws:TagKeys": ["*"]}},
    {"ForAllValues:StringEquals": {"aws:TagKeys": ["provision-id", "cpc-owner"]}},
])
def test_tag_session_keys_must_be_exactly_plan_and_owner(condition):
    roles = _template_roles()
    st = _statements(roles, "tag")[1]
    if condition is None:
        st.pop("Condition")
    else:
        st["Condition"] = condition
    result, _ = _check(FakeIam(roles))
    assert ("trust_tag_keys_mismatch", "tag") in _codes(result)


def test_unreadable_trust_document_is_a_finding():
    roles = _template_roles()
    roles["cpc-tag"]["AssumeRolePolicyDocument"] = "%7Bnot json"
    result, _ = _check(FakeIam(roles))
    assert _codes(result) == {("trust_unreadable", "tag")}


# ---- 결과 ----

def test_ok_requires_all_three_roles_checked_even_without_findings():
    result = org_aws.ConnectionCheck(findings=(), checked_roles=("read", "delete"))
    assert not result.ok
    assert org_aws.ConnectionCheck(findings=(), checked_roles=org_aws.PURPOSES).ok


def test_every_finding_code_is_declared_and_details_hide_secrets():
    roles = _template_roles()
    _statements(roles, "read")[0]["Principal"] = {"AWS": f"arn:aws:iam::{ACCT}:root"}
    _statements(roles, "delete")[0].pop("Condition")
    roles["cpc-tag"]["Tags"] = []
    result, _ = _check(FakeIam(roles))
    assert result.findings
    for f in result.findings:
        assert f.code in org_aws.CHECK_CODES
        assert ACCT not in f.detail and EXT not in f.detail and BROKER_ACCT not in f.detail
    assert ACCT not in repr(result) and EXT not in repr(result)
