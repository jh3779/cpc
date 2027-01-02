"""기관 AWS 계정 연결 점검(`org_aws.check_connection`, D-137 ① 1.1.2, 템플릿 v04) 시험.

지키는 것:
- 점검은 **읽기 역할만** 맡는다(삭제·태그 역할은 맡지 않는다). 맡기에 실패하면 IAM을 부르지 않고 그 사실만 결과로 낸다.
- 세 역할을 조회해 템플릿이 만든 모양인지 대조한다 — 역할 존재·ARN, `<접두어>template-version` 태그, 신뢰 정책(브로커 하나만·
  `sts:AssumeRole`은 External ID 조건이 있어야·삭제·태그 역할의 `sts:TagSession`은 `provision-id`·`<접두어>owner` 두 키만·
  세 역할 모두 브로커의 `sts:SetSourceIdentity`를 조건 없이 허용(v03)).
- 권한 정책(v02부터): 역할마다 인라인 정책은 템플릿의 그 하나뿐이고 본문이 템플릿과 같아야 하며, 관리형 정책은 붙어 있지 않아야 한다.
- **실제 템플릿 JSON으로 만든 역할은 통과한다**(점검 규칙이 템플릿과 어긋나면 이 시험이 깨진다).
- 태그 키 충돌(D-117 ②, 소유자 선택 2026-12-22·12-23): 점검 지역에서 감시 키(`env`·`provision-id`·`expires`·`keep`·`delete-lock`·
  `<접두어>owner`, 대소문자 무시)가 붙었는데 `<접두어>owner`가 없거나 그 값이 서비스가 그 기관에 발급한 owner ID가 아닌 자원이 있으면
  충돌이다(첫 연결은 발급 목록이 비어 감시 키가 붙은 자원이 모두 충돌). 태그 조회를 끝까지 못 하면 미검증이다.
- 배포 부분(v04 선택 항목): 켜져 있으면 배포 역할·서버용 역할·인스턴스 프로파일도 템플릿 그대로여야 하고, 둘 다 없으면 꺼진 것으로 통과한다.
  켜졌는지 끝까지 알아내지 못하면 통과하지 않는다.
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
TEMPLATE = Path(__file__).resolve().parents[3] / "docs/02_technical-design/policies/CFN템플릿-기관설정-v08.json"
ROLE_RESOURCES = {"read": "ReadRole", "delete": "DeleteRole", "tag": "TagRole"}
DEPLOY_ROLE_RESOURCES = {"deploy": "DeployRole", "server": "ServerRole"}       # 배포를 켰을 때만 생기는 역할


def _account(**over) -> OrgCloudAccount:
    fields = dict(org_ref="org_7f3a9c21", account_id=ACCT, tag_prefix=PREFIX, external_id=EXT,
                  read_role_arn=f"arn:aws:iam::{ACCT}:role/{PREFIX}read",
                  delete_role_arn=f"arn:aws:iam::{ACCT}:role/{PREFIX}delete",
                  tag_role_arn=f"arn:aws:iam::{ACCT}:role/{PREFIX}tag",
                  template_version="org-setup-v08")
    fields.update(over)
    return OrgCloudAccount(**fields)


def _resolve(node, params):
    """템플릿의 `Ref`·`Fn::Sub`·`Fn::Join`을 풀어 실제 배포 뒤 IAM이 돌려줄 문서 모양을 만든다(이 템플릿이 쓰는 함수는 이 셋뿐).
    `org_aws`의 풀이와 따로 쓴 것이다 — 둘이 같은 결과를 내야 통과 시험이 통과한다."""
    if isinstance(node, dict):
        if set(node) == {"Ref"}:
            return params[node["Ref"]]
        if set(node) == {"Fn::Sub"}:
            return re.sub(r"\$\{([^}]+)\}", lambda m: params[m[1]], node["Fn::Sub"])
        if set(node) == {"Fn::Join"}:
            sep, parts = node["Fn::Join"]
            return sep.join(_resolve(x, params) for x in parts)
        return {k: _resolve(v, params) for k, v in node.items()}
    if isinstance(node, list):
        return [_resolve(v, params) for v in node]
    return node


def _template_roles(*, prefix=PREFIX, external_id=EXT, broker=BROKER, deploy=False) -> dict[str, dict]:
    template = json.loads(TEMPLATE.read_text(encoding="utf-8"))
    params = {"TagPrefix": prefix, "ExternalId": external_id, "BrokerPrincipalArn": broker, "AWS::AccountId": ACCT}
    roles = {}
    for resource in [*ROLE_RESOURCES.values(), *(DEPLOY_ROLE_RESOURCES.values() if deploy else ())]:
        props = template["Resources"][resource]["Properties"]
        name = _resolve(props["RoleName"], params)
        roles[name] = {
            "Path": "/", "RoleName": name, "RoleId": "AROAFAKE", "Arn": f"arn:aws:iam::{ACCT}:role/{name}",
            "AssumeRolePolicyDocument": _resolve(props["AssumeRolePolicyDocument"], params),
            "MaxSessionDuration": props["MaxSessionDuration"],
            "Tags": _resolve(props.get("Tags", []), params),
        }
        policy = props["Policies"][0]
        doc = _resolve(policy["PolicyDocument"], params)
        INLINE[name] = {policy["PolicyName"]: json.loads(doc) if isinstance(doc, str) else doc}
    return roles


INLINE: dict[str, dict[str, dict]] = {}       # `_template_roles`가 채운다 — 역할 이름 → {인라인 정책 이름: 본문}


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
    def __init__(self, roles: dict[str, dict], *, errors: dict[str, Exception] | None = None,
                 inline: dict[str, dict[str, object]] | None = None, attached: dict[str, list[dict]] | None = None,
                 op_errors: dict[tuple[str, str], Exception] | None = None, page_size: int = 100,
                 profile: dict | None = None):
        self.roles = roles
        self.errors = errors or {}
        self.inline = copy.deepcopy(INLINE) if inline is None else inline
        self.attached = attached or {}
        self.op_errors = op_errors or {}
        self.page_size = page_size
        self.calls: list[str] = []
        self.op_calls: list[tuple[str, str]] = []
        self.profile = profile

    def get_instance_profile(self, *, InstanceProfileName):
        self._op("get_instance_profile", InstanceProfileName)
        if self.profile is None:
            raise ClientError({"Error": {"Code": "NoSuchEntity", "Message": f"profile in {ACCT}"}}, "GetInstanceProfile")
        return copy.deepcopy(self.profile)

    def _op(self, op, role):
        self.op_calls.append((op, role))
        if (op, role) in self.op_errors:
            raise self.op_errors[(op, role)]

    def _page(self, items, key, marker):
        start = int(marker or 0)
        chunk = items[start:start + self.page_size]
        more = start + self.page_size < len(items)
        return {key: chunk, "IsTruncated": more, **({"Marker": str(start + self.page_size)} if more else {})}

    def list_role_policies(self, *, RoleName, Marker=None):
        self._op("list_role_policies", RoleName)
        return self._page(sorted(self.inline.get(RoleName, {})), "PolicyNames", Marker)

    def list_attached_role_policies(self, *, RoleName, Marker=None):
        self._op("list_attached_role_policies", RoleName)
        return self._page(self.attached.get(RoleName, []), "AttachedPolicies", Marker)

    def get_role_policy(self, *, RoleName, PolicyName):
        self._op("get_role_policy", RoleName)
        return {"RoleName": RoleName, "PolicyName": PolicyName, "PolicyDocument": copy.deepcopy(self.inline[RoleName][PolicyName])}

    def get_role(self, *, RoleName):
        self.calls.append(RoleName)
        if RoleName in self.errors:
            raise self.errors[RoleName]
        if RoleName not in self.roles:
            raise ClientError({"Error": {"Code": "NoSuchEntity", "Message": f"role {RoleName} in {ACCT}"}}, "GetRole")
        return {"Role": copy.deepcopy(self.roles[RoleName])}


class FakeTagging:
    """태그 API(`resourcegroupstaggingapi`) 대역. `resources`는 자원마다 태그 사전 하나."""

    def __init__(self, resources: list[dict[str, str]] | None = None, *, page_size: int = 100,
                 error: Exception | None = None, endless: bool = False, keys_override=None, mapping_override=None):
        self.resources = resources or []
        self.page_size = page_size
        self.error = error
        self.endless = endless
        self.keys_override = keys_override
        self.mapping_override = mapping_override
        self.calls: list[tuple[str, object]] = []

    def _page(self, items, key, token):
        if self.endless:
            return {key: items[:1], "PaginationToken": "again"}
        start = int(token or 0)
        chunk = items[start:start + self.page_size]
        more = start + self.page_size < len(items)
        return {key: chunk, "PaginationToken": str(start + self.page_size) if more else ""}

    def get_tag_keys(self, *, PaginationToken=""):
        self.calls.append(("get_tag_keys", PaginationToken))
        if self.error:
            raise self.error
        if self.keys_override is not None:
            return self.keys_override
        return self._page(sorted({k for r in self.resources for k in r}), "TagKeys", PaginationToken)

    def get_resources(self, *, TagFilters, ResourcesPerPage=100, PaginationToken=""):
        self.calls.append(("get_resources", TagFilters[0]["Key"]))
        if self.mapping_override is not None:
            return self.mapping_override
        key = TagFilters[0]["Key"]
        found = [{"ResourceARN": f"arn:aws:ec2:ap-northeast-2:{ACCT}:instance/i-{n:08x}",
                  "Tags": [{"Key": k, "Value": v} for k, v in r.items()]}
                 for n, r in enumerate(self.resources) if key in r]
        return self._page(found, "ResourceTagMappingList", PaginationToken)


ISSUED = frozenset({"student-0001", "student-0002"})


def _check(iam: FakeIam, *, sts=None, account=None, tagging: FakeTagging | None = None, issued=ISSUED):
    sessions = []
    tagging_sessions = []

    def factory(session):
        sessions.append(session)
        return iam

    def tag_factory(session):
        tagging_sessions.append(session)
        return tagging if tagging is not None else FakeTagging()

    result = check_connection(account or _account(), sts=sts or FakeSts(), broker_principal_arn=BROKER,
                              session_name="cpc-connect-check", region="ap-northeast-2", iam_factory=factory,
                              tagging_factory=tag_factory, issued_owner_ids=issued)
    sessions.extend(("tagging", s) for s in tagging_sessions)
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
    assert iam.calls == ["cpc-read", "cpc-delete", "cpc-tag", "cpc-deploy", "cpc-server"]
    assert result.deploy_enabled is False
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
                iam_factory=lambda s: iam, issued_owner_ids=ISSUED)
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
    ([{"Key": "other-template-version", "Value": "org-setup-v08"}], "version_tag_missing"),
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


@pytest.mark.parametrize("action", ["sts:*", "*", ["sts:AssumeRole", "sts:SetContext"], "sts:AssumeRoleWithWebIdentity"])
def test_actions_beyond_the_three_template_actions_are_rejected(action):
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
    result = org_aws.ConnectionCheck(findings=(), checked_roles=("read", "delete"), tags_checked=True, deploy_enabled=False)
    assert not result.ok
    assert org_aws.ConnectionCheck(findings=(), checked_roles=org_aws.PURPOSES, tags_checked=True, deploy_enabled=False).ok


def test_ok_requires_the_tag_key_check_to_finish():
    assert not org_aws.ConnectionCheck(findings=(), checked_roles=org_aws.PURPOSES, deploy_enabled=False).ok
    assert not org_aws.ConnectionCheck(findings=(), checked_roles=org_aws.PURPOSES, tags_checked=False, deploy_enabled=False).ok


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


# ---- 권한 정책(v02) ----

@pytest.mark.parametrize("version", ["org-setup-v01", "org-setup-v02", "org-setup-v03", "org-setup-v04", "org-setup-v05", "org-setup-v06", "org-setup-v07"])
def test_old_template_version_is_no_longer_accepted(version):
    with pytest.raises(OrgAwsError):
        _account(template_version=version)         # v01은 정책 조회 권한이, v02는 소스 신원 허용이, v03은 배포 부분을 점검할 권한이, v04는 보안 그룹의 사용처를 볼 권한이, v05는 CloudTrail 기록과 휴지통 규칙을 볼 권한이 없다


def test_policies_are_read_for_each_role_after_get_role():
    iam = FakeIam(_template_roles())
    result, _ = _check(iam)
    assert result.ok, result.findings
    for name in ("cpc-read", "cpc-delete", "cpc-tag"):
        assert {op for op, role in iam.op_calls if role == name} == {"list_role_policies", "list_attached_role_policies", "get_role_policy"}


def test_paged_policy_lists_are_followed_to_the_end():
    roles = _template_roles()
    inline = copy.deepcopy(INLINE)
    attached = {}
    iam = FakeIam(roles, inline=inline, attached=attached, page_size=1)
    result, _ = _check(iam)
    assert result.ok, result.findings
    inline["cpc-tag"]["zz-extra"] = {"Version": "2012-10-17", "Statement": []}   # 둘째 쪽에만 있는 추가 정책도 놓치지 않는다
    result, _ = _check(FakeIam(roles, inline=inline, page_size=1))
    assert _codes(result) == {("policy_inline_mismatch", "tag")}


def test_extra_inline_policy_is_rejected():
    roles = _template_roles()
    inline = copy.deepcopy(INLINE)
    inline["cpc-delete"]["allow-everything"] = {"Version": "2012-10-17", "Statement": [{"Effect": "Allow", "Action": "*", "Resource": "*"}]}
    result, _ = _check(FakeIam(roles, inline=inline))
    assert _codes(result) == {("policy_inline_mismatch", "delete")}
    assert not result.ok


def test_renamed_inline_policy_is_rejected_without_reading_it():
    roles = _template_roles()
    inline = copy.deepcopy(INLINE)
    inline["cpc-read"] = {"renamed": inline["cpc-read"].pop("org-read-v06")}
    iam = FakeIam(roles, inline=inline)
    result, _ = _check(iam)
    assert _codes(result) == {("policy_inline_mismatch", "read")}
    assert ("get_role_policy", "cpc-read") not in iam.op_calls


def test_attached_managed_policy_is_rejected():
    roles = _template_roles()
    attached = {"cpc-delete": [{"PolicyName": "AdministratorAccess", "PolicyArn": "arn:aws:iam::aws:policy/AdministratorAccess"}]}
    result, _ = _check(FakeIam(roles, attached=attached))
    assert _codes(result) == {("policy_attached", "delete")}
    assert all("AdministratorAccess" not in f.detail or f.code == "policy_attached" for f in result.findings)


@pytest.mark.parametrize("purpose, mutate", [
    ("delete", lambda d: d["Statement"][0]["Condition"]["StringEquals"].pop("aws:ResourceTag/env")),
    ("tag", lambda d: d["Statement"].pop()),
    ("read", lambda d: d["Statement"][0]["Action"].append("ec2:TerminateInstances")),
    ("read", lambda d: d["Statement"].append({"Effect": "Allow", "Action": "iam:PassRole", "Resource": "*"})),
])
def test_changed_policy_document_is_rejected(purpose, mutate):
    roles = _template_roles()
    inline = copy.deepcopy(INLINE)
    name = f"cpc-{purpose}"
    mutate(next(iter(inline[name].values())))
    result, _ = _check(FakeIam(roles, inline=inline))
    assert _codes(result) == {("policy_mismatch", purpose)}


def test_policy_document_as_url_encoded_string_matches():
    roles = _template_roles()
    inline = {role: {n: quote(json.dumps(d)) for n, d in docs.items()} for role, docs in INLINE.items()}
    result, _ = _check(FakeIam(roles, inline=inline))
    assert result.ok, result.findings


@pytest.mark.parametrize("op", ["list_role_policies", "list_attached_role_policies", "get_role_policy"])
def test_denied_policy_read_means_that_role_is_not_checked(op):
    err = ClientError({"Error": {"Code": "AccessDenied", "Message": ACCT}}, op)
    result, _ = _check(FakeIam(_template_roles(), op_errors={(op, "cpc-tag"): err}))
    assert _codes(result) == {("read_denied", "tag")}
    assert result.checked_roles == ("read", "delete") and not result.ok


def test_missing_template_reference_stops_before_any_call(monkeypatch, tmp_path):
    monkeypatch.setitem(org_aws.ORG_TEMPLATE_FILES, "org-setup-v08", tmp_path / "없음.json")
    org_aws._load_template.cache_clear()
    sts, iam = FakeSts(), FakeIam(_template_roles())
    try:
        with pytest.raises(OrgAwsError):
            check_connection(_account(), sts=sts, broker_principal_arn=BROKER, session_name="cpc-connect-check",
                             region="ap-northeast-2", iam_factory=lambda s: iam, issued_owner_ids=ISSUED)
    finally:
        org_aws._load_template.cache_clear()
    assert sts.calls == [] and iam.calls == []


def test_template_files_known_to_the_code_match_the_generator():
    import importlib.util
    spec = importlib.util.spec_from_file_location("gen", Path(__file__).resolve().parents[1] / "scripts/build_cfn_start_template.py")
    gen = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(gen)
    assert org_aws.TEMPLATE_VERSIONS == {gen.ORG_TEMPLATE_VERSION}
    assert org_aws.ORG_TEMPLATE_FILES[gen.ORG_TEMPLATE_VERSION].resolve() == gen.ORG_OUT_FILE.resolve()


# ---- 거부 문장(자동 리뷰 669551dc 선택 개선) ----

@pytest.mark.parametrize("deny", [
    {"Effect": "Deny", "Principal": {"AWS": BROKER}, "Action": "sts:AssumeRole"},
    {"Effect": "Deny", "Principal": "*", "Action": "sts:*"},
    {"Effect": "Deny", "Principal": {"AWS": "*"}, "Action": "sts:TagSession"},
    {"Effect": "Deny", "Principal": "*", "Action": "sts:AssumeRole", "Condition": {"StringEquals": {"aws:PrincipalAccount": BROKER_ACCT}}},
    {"Effect": "Deny", "NotPrincipal": {"AWS": f"arn:aws:iam::{OTHER}:root"}, "Action": "sts:AssumeRole"},
    {"Effect": "Deny", "Principal": "*", "NotAction": "sts:GetCallerIdentity"},
    {"Effect": "Deny", "Principal": {"AWS": f"arn:aws:iam::{BROKER_ACCT}:root"}, "Action": "sts:AssumeRole"},   # 계정 주체는 그 계정의 모든 주체(브로커 포함)
    {"Effect": "Deny", "Principal": {"AWS": [f"arn:aws:iam::{OTHER}:root", BROKER_ACCT]}, "Action": "sts:AssumeRole"},
])
def test_deny_that_can_block_the_broker_is_a_finding(deny):
    roles = _template_roles()
    _statements(roles, "delete").append(deny)
    result, _ = _check(FakeIam(roles))
    assert ("trust_deny_blocks", "delete") in _codes(result)
    assert not result.ok


def test_deny_for_another_principal_or_plain_http_only_does_not_block():
    roles = _template_roles()
    _statements(roles, "tag").append({"Effect": "Deny", "Principal": {"AWS": f"arn:aws:iam::{OTHER}:root"}, "Action": "sts:AssumeRole"})
    _statements(roles, "tag").append({"Effect": "Deny", "Principal": "*", "Action": "sts:AssumeRole",
                                      "Condition": {"Bool": {"aws:SecureTransport": "false"}}})
    _statements(roles, "tag").append({"Effect": "Deny", "Principal": "*", "Action": "sts:AssumeRoleWithSAML"})
    result, _ = _check(FakeIam(roles))
    assert result.ok, result.findings


# ---- 태그 키 충돌(D-117 ②, 소유자 선택 2026-12-22) ----

CPC_RESOURCE = {f"{PREFIX}owner": "student-0001", "provision-id": "plan-abc", "env": "test", "expires": "2030-01-01",
                "keep": "no", "delete-lock": "x", "Name": "web"}


def _tag_codes(result):
    return [(f.code, f.detail) for f in result.findings if f.code.startswith("tag_")]


def test_empty_account_passes_and_marks_tags_checked():
    tagging = FakeTagging()
    result, sessions = _check(FakeIam(_template_roles()), tagging=tagging)
    assert result.ok and result.tags_checked
    assert tagging.calls == [("get_tag_keys", "")]


def test_service_and_student_resources_with_owner_are_not_conflicts():
    tagging = FakeTagging([CPC_RESOURCE, {f"{PREFIX}owner": "student-0002", "Name": "mine"}])
    result, _ = _check(FakeIam(_template_roles()), tagging=tagging)
    assert result.ok, result.findings


@pytest.mark.parametrize("key", ["env", "provision-id", "expires", "keep", "delete-lock"])
def test_watched_key_without_owner_is_a_conflict(key):
    tagging = FakeTagging([{key: "prod", "Name": "theirs"}, {key: "x"}, CPC_RESOURCE])
    result, _ = _check(FakeIam(_template_roles()), tagging=tagging)
    assert not result.ok and result.tags_checked
    conflicts = [f for f in result.findings if f.code == "tag_key_conflict"]
    assert len(conflicts) == 1
    assert f"`{key}`" in conflicts[0].detail and "2개" in conflicts[0].detail
    assert ACCT not in conflicts[0].detail and "arn:" not in conflicts[0].detail


def test_watched_key_case_variants_are_conflicts_too():
    tagging = FakeTagging([{"Env": "prod"}, {"PROVISION-ID": "p"}])
    result, _ = _check(FakeIam(_template_roles()), tagging=tagging)
    keys = sorted(f.detail.split("`")[1] for f in result.findings if f.code == "tag_key_conflict")
    assert keys == ["Env", "PROVISION-ID"]
    assert not result.ok


def test_owner_key_must_match_exactly_to_count_as_ours():
    tagging = FakeTagging([{"env": "prod", f"{PREFIX.upper()}OWNER": "student-0001"}])
    result, _ = _check(FakeIam(_template_roles()), tagging=tagging)
    keys = sorted(f.detail.split("`")[1] for f in result.findings if f.code == "tag_key_conflict")
    assert keys == [f"{PREFIX.upper()}OWNER", "env"]          # 대소문자만 다른 owner 키도 감시 키라 함께 걸린다
    assert {f.code for f in result.findings} == {"tag_key_conflict"}


def test_other_keys_are_not_checked():
    tagging = FakeTagging([{"Name": "x", "team": "a", "environment": "prod", "owner": "kim"}])
    result, _ = _check(FakeIam(_template_roles()), tagging=tagging)
    assert result.ok
    assert [c for c in tagging.calls if c[0] == "get_resources"] == []


def test_paged_tag_responses_are_followed_to_the_end():
    tagging = FakeTagging([{"env": f"e{n}"} for n in range(5)] + [{"zz-key": "v"}], page_size=2)
    result, _ = _check(FakeIam(_template_roles()), tagging=tagging)
    conflicts = [f for f in result.findings if f.code == "tag_key_conflict"]
    assert len(conflicts) == 1 and "5개" in conflicts[0].detail
    assert result.tags_checked


def test_endless_paging_means_the_check_is_incomplete():
    result, _ = _check(FakeIam(_template_roles()), tagging=FakeTagging([{"Name": "x"}], endless=True))
    assert [f.code for f in result.findings] == ["tag_check_incomplete"]
    assert not result.ok and not result.tags_checked


@pytest.mark.parametrize("error", [
    ClientError({"Error": {"Code": "AccessDeniedException", "Message": ACCT}}, "GetTagKeys"),
    ClientError({"Error": {"Code": "ThrottlingException", "Message": ACCT}}, "GetTagKeys"),
    EndpointConnectionError(endpoint_url="https://tagging.ap-northeast-2.amazonaws.com"),
])
def test_tag_api_errors_mean_unverified(error):
    result, _ = _check(FakeIam(_template_roles()), tagging=FakeTagging(error=error))
    assert [f.code for f in result.findings] == ["tag_check_incomplete"]
    assert not result.ok and not result.tags_checked
    assert ACCT not in result.findings[0].detail


@pytest.mark.parametrize("override", [
    {"keys_override": {"TagKeys": "env"}},
    {"keys_override": {"TagKeys": ["env", 3]}},
    {"keys_override": {"Keys": []}},
    {"mapping_override": {"ResourceTagMappingList": [{"ResourceARN": "a"}], "PaginationToken": ""}},
    {"mapping_override": {"ResourceTagMappingList": [{"Tags": [{"Key": "Name", "Value": "x"}]}], "PaginationToken": ""}},
    {"mapping_override": {"ResourceTagMappingList": "x", "PaginationToken": ""}},
    {"mapping_override": {"ResourceTagMappingList": [{"ResourceARN": "a", "Tags": [{"Key": "env", "Value": "p"}, {"Value": "x"}]}],
                          "PaginationToken": ""}},
])
def test_unexpected_tag_response_shape_means_unverified(override):
    tagging = FakeTagging([{"env": "prod"}], **override)
    result, _ = _check(FakeIam(_template_roles()), tagging=tagging)
    assert [f.code for f in result.findings] == ["tag_check_incomplete"]
    assert not result.ok and not result.tags_checked


def test_tag_check_runs_even_when_roles_mismatch():
    roles = _template_roles()
    roles["cpc-tag"]["Tags"] = []
    result, _ = _check(FakeIam(roles), tagging=FakeTagging([{"env": "prod"}]))
    codes = {f.code for f in result.findings}
    assert {"version_tag_missing", "tag_key_conflict"} <= codes


def test_tag_client_uses_the_read_session_in_the_checked_region():
    result, sessions = _check(FakeIam(_template_roles()))
    tag_sessions = [x[1] for x in sessions if isinstance(x, tuple)]
    assert len(tag_sessions) == 1
    assert tag_sessions[0].region == "ap-northeast-2"
    assert tag_sessions[0].role_arn.endswith(":role/cpc-read")


def test_assume_failure_does_not_call_the_tag_api():
    tagging = FakeTagging([{"env": "prod"}])
    result, _ = _check(FakeIam(_template_roles()), sts=FakeSts(error="AccessDenied"), tagging=tagging)
    assert [f.code for f in result.findings] == ["assume_failed"]
    assert tagging.calls == []


# ---- owner 값 대조(자동 리뷰 b37390dd, 소유자 선택 2026-12-23) ----

def test_owner_value_not_issued_by_the_service_is_a_conflict():
    """기관이 연결 전부터 `<접두어>owner`를 자기 뜻(담당자 이름 등)으로 쓰던 자원은 owner 키가 있어도 충돌이다."""
    tagging = FakeTagging([{f"{PREFIX}owner": "kim-team-lead", "env": "prod"}, CPC_RESOURCE])
    result, _ = _check(FakeIam(_template_roles()), tagging=tagging)
    assert not result.ok and result.tags_checked
    conflicts = {f.detail.split("`")[1]: f.detail for f in result.findings if f.code == "tag_key_conflict"}
    assert sorted(conflicts) == ["cpc-owner", "env"]
    assert all("1개" in d for d in conflicts.values())
    assert all("kim-team-lead" not in d for d in conflicts.values())      # 기관이 적은 값은 결과에 싣지 않는다


def test_owner_key_alone_with_a_foreign_value_is_a_conflict():
    tagging = FakeTagging([{f"{PREFIX}owner": "someone-else-01"}])
    result, _ = _check(FakeIam(_template_roles()), tagging=tagging)
    assert [f.detail.split("`")[1] for f in result.findings] == ["cpc-owner"]


def test_first_connection_with_no_issued_ids_flags_every_watched_resource():
    tagging = FakeTagging([CPC_RESOURCE, {"Name": "plain"}])
    result, _ = _check(FakeIam(_template_roles()), tagging=tagging, issued=frozenset())
    keys = sorted(f.detail.split("`")[1] for f in result.findings if f.code == "tag_key_conflict")
    assert keys == ["cpc-owner", "delete-lock", "env", "expires", "keep", "provision-id"]
    assert not result.ok


def test_owner_tag_without_a_value_is_a_conflict():
    tagging = FakeTagging(mapping_override={"ResourceTagMappingList": [
        {"ResourceARN": "a", "Tags": [{"Key": "env", "Value": "test"}, {"Key": f"{PREFIX}owner"}]}], "PaginationToken": ""},
        resources=[{"env": "test"}])
    result, _ = _check(FakeIam(_template_roles()), tagging=tagging)
    assert [f.code for f in result.findings] == ["tag_key_conflict"]


@pytest.mark.parametrize("issued", [
    None, ["student-0001"], ("student-0001",), "student-0001", {"student-0001": 1},
    frozenset({"kim@example.com"}), frozenset({"short"}), frozenset({3}),
])
def test_issued_owner_ids_must_be_a_set_of_service_ids_before_any_call(issued):
    sts, iam = FakeSts(), FakeIam(_template_roles())
    with pytest.raises(OrgAwsError):
        check_connection(_account(), sts=sts, broker_principal_arn=BROKER, session_name="cpc-connect-check",
                         region="ap-northeast-2", iam_factory=lambda s: iam, tagging_factory=lambda s: FakeTagging(),
                         issued_owner_ids=issued)
    assert sts.calls == [] and iam.calls == []


def test_issued_owner_ids_is_required():
    with pytest.raises(TypeError):
        check_connection(_account(), sts=FakeSts(), broker_principal_arn=BROKER, session_name="cpc-connect-check",
                         region="ap-northeast-2")


# ---- 소스 신원(v03) ----
# 인증서로 얻은 브로커 세션에는 소스 신원이 붙어 있어, 역할의 신뢰 정책이 `sts:SetSourceIdentity`를 허용하지 않으면 맡기가 거부된다.
# 점검은 읽기 역할만 맡으므로 삭제·태그 역할에서 빠진 것은 신뢰 정책 대조로만 알 수 있다.

def _source_identity(roles, purpose):
    st = _statements(roles, purpose)[-1]
    assert st["Action"] == "sts:SetSourceIdentity"
    return st


@pytest.mark.parametrize("purpose", ["read", "delete", "tag"])
def test_each_role_must_let_the_broker_set_a_source_identity(purpose):
    roles = _template_roles()
    _source_identity(roles, purpose)
    _statements(roles, purpose).pop()
    result, _ = _check(FakeIam(roles))
    assert _codes(result) == {("trust_no_source_identity", purpose)}
    assert not result.ok
    assert {f.code for f in result.findings} <= org_aws.CHECK_CODES


@pytest.mark.parametrize("condition", [
    {"StringEquals": {"sts:SourceIdentity": "someone-else"}},
    {"StringEquals": {"sts:ExternalId": EXT}},
    {"Bool": {"aws:MultiFactorAuthPresent": "true"}},
])
def test_conditional_source_identity_does_not_count_as_allowed(condition):
    """조건이 붙으면 브로커에게 실제로 열리는지 이 점검으로 알 수 없다 — 템플릿에는 조건이 없으므로 어긋남이다."""
    roles = _template_roles()
    _source_identity(roles, "delete")["Condition"] = condition
    result, _ = _check(FakeIam(roles))
    assert _codes(result) == {("trust_no_source_identity", "delete")}


def test_source_identity_must_be_open_to_the_broker_only():
    roles = _template_roles()
    _source_identity(roles, "tag")["Principal"] = {"AWS": f"arn:aws:iam::{OTHER}:role/someone"}
    result, _ = _check(FakeIam(roles))
    assert _codes(result) == {("trust_extra_principal", "tag"), ("trust_no_source_identity", "tag")}


def test_action_name_case_does_not_hide_the_source_identity_statement():
    roles = _template_roles()
    _source_identity(roles, "read")["Action"] = ["STS:setsourceidentity"]
    result, _ = _check(FakeIam(roles))
    assert result.ok, result.findings


@pytest.mark.parametrize("deny", [
    {"Action": "sts:SetSourceIdentity"},
    {"Action": "sts:Set*"},
    {"NotAction": ["sts:AssumeRole", "sts:TagSession"]},
])
def test_deny_that_hits_only_the_source_identity_is_reported(deny):
    roles = _template_roles()
    _statements(roles, "delete").append({"Effect": "Deny", "Principal": "*", **deny})
    result, _ = _check(FakeIam(roles))
    assert _codes(result) == {("trust_deny_blocks", "delete")}


# ---- 배포 부분(v04 선택 항목) ----

PROFILE = {"InstanceProfile": {"InstanceProfileName": "cpc-server", "Arn": f"arn:aws:iam::{ACCT}:instance-profile/cpc-server",
                               "Roles": [{"RoleName": "cpc-server", "Arn": f"arn:aws:iam::{ACCT}:role/cpc-server"}]}}


def _deploy_iam(roles=None, *, profile=PROFILE, **over) -> FakeIam:
    return FakeIam(_template_roles(deploy=True) if roles is None else roles, profile=profile, **over)


def test_a_connection_with_the_deploy_part_from_the_real_template_passes():
    sts = FakeSts()
    result, _ = _check(_deploy_iam(), sts=sts)
    assert result.ok, result.findings
    assert result.deploy_enabled is True and result.checked_roles == org_aws.PURPOSES
    assert [c["RoleArn"].rsplit("/", 1)[-1] for c in sts.calls] == ["cpc-read"]          # 배포 역할을 맡아 보지 않는다


def test_without_the_deploy_part_the_profile_is_not_looked_up():
    iam = FakeIam(_template_roles())
    result, _ = _check(iam)
    assert result.ok and result.deploy_enabled is False
    assert not [op for op, _ in iam.op_calls if op == "get_instance_profile"]


@pytest.mark.parametrize("missing", ["deploy", "server"])
def test_half_of_the_deploy_part_is_not_a_pass(missing):
    roles = _template_roles(deploy=True)
    del roles[f"cpc-{missing}"]
    result, _ = _check(_deploy_iam(roles))
    assert _codes(result) == {("role_missing", missing)}
    assert not result.ok and result.deploy_enabled is None


@pytest.mark.parametrize("name", ["deploy", "server"])
@pytest.mark.parametrize("error, code", [("AccessDenied", "read_denied"), ("Throttling", "iam_error")])
def test_not_knowing_whether_the_deploy_part_exists_is_not_a_pass(name, error, code):
    """조회 오류를 「꺼짐」으로 읽으면 점검하지 않은 배포 권한이 남는다."""
    failure = {f"cpc-{name}": ClientError({"Error": {"Code": error, "Message": ACCT}}, "GetRole")}
    for roles in (_template_roles(), _template_roles(deploy=True)):
        result, _ = _check(_deploy_iam(roles, errors=failure))
        assert (code, name) in _codes(result) and not result.ok and result.deploy_enabled is None
        assert all(ACCT not in f.detail for f in result.findings)


@pytest.mark.parametrize("name", ["deploy", "server"])
def test_widened_deploy_or_server_policy_is_rejected(name):
    roles = _template_roles(deploy=True)
    wide = {"Effect": "Allow", "Action": "ssm:GetParameter", "Resource": "*"}
    inline = copy.deepcopy(INLINE)
    next(iter(inline[f"cpc-{name}"].values()))["Statement"].append(wide)
    assert _codes(_check(_deploy_iam(roles, inline=inline))[0]) == {("policy_mismatch", name)}
    managed = {f"cpc-{name}": [{"PolicyName": "AmazonSSMManagedInstanceCore", "PolicyArn": "arn:aws:iam::aws:policy/AmazonSSMManagedInstanceCore"}]}
    assert _codes(_check(_deploy_iam(roles, attached=managed))[0]) == {("policy_attached", name)}


@pytest.mark.parametrize("mutate", [
    lambda st: st.append({"Effect": "Allow", "Principal": {"AWS": BROKER}, "Action": "sts:AssumeRole"}),
    lambda st: st.__setitem__(slice(None), copy.deepcopy(_statements(_template_roles(), "delete"))),   # 잠그기 전 모양(다른 역할과 같은 신뢰 정책)
    lambda st: st[0].update(Principal={"AWS": f"arn:aws:iam::{OTHER}:root"}),
    lambda st: st[0].update(Action="sts:TagSession"),
    lambda st: st[0].update(Condition={"Bool": {"aws:SecureTransport": "false"}}),
    lambda st: st[0].update(Effect="Allow"),
])
def test_a_deploy_role_that_anyone_may_assume_is_rejected(mutate):
    """이 버전의 배포 역할은 잠겨 있다 — 거부 문장이 약해졌거나 허용이 붙으면 점검이 통과하지 않는다."""
    roles = _template_roles(deploy=True)
    mutate(_statements(roles, "deploy"))
    result, _ = _check(_deploy_iam(roles))
    assert _codes(result) == {("trust_deploy_open", "deploy")} and not result.ok


@pytest.mark.parametrize("mutate", [
    lambda st: st.append({"Effect": "Allow", "Principal": {"AWS": BROKER}, "Action": "sts:AssumeRole"}),
    lambda st: st[0].update(Principal={"Service": ["ec2.amazonaws.com", "lambda.amazonaws.com"]}),
    lambda st: st[0].update(Principal="*"),
    lambda st: st[0].update(Action="sts:*"),
    lambda st: st[0].update(Condition={"StringEquals": {"aws:SourceAccount": OTHER}}),
    lambda st: st[0].update(Effect="Deny"),
])
def test_only_ec2_may_use_the_server_role(mutate):
    roles = _template_roles(deploy=True)
    mutate(_statements(roles, "server"))
    assert _codes(_check(_deploy_iam(roles))[0]) == {("trust_server_mismatch", "server")}


@pytest.mark.parametrize("profile, code", [
    (None, "profile_missing"),
    ({"InstanceProfile": {**PROFILE["InstanceProfile"], "Roles": []}}, "profile_mismatch"),
    ({"InstanceProfile": {**PROFILE["InstanceProfile"], "Roles": [{"RoleName": "admin", "Arn": f"arn:aws:iam::{ACCT}:role/admin"}]}}, "profile_mismatch"),
    ({"InstanceProfile": {**PROFILE["InstanceProfile"], "Arn": f"arn:aws:iam::{ACCT}:instance-profile/team/cpc-server"}}, "profile_mismatch"),
    ({"InstanceProfile": "odd"}, "profile_mismatch"),
    ({"InstanceProfile": {**PROFILE["InstanceProfile"], "Roles": ["cpc-server"]}}, "profile_mismatch"),
])
def test_the_instance_profile_must_hold_exactly_the_server_role(profile, code):
    result, _ = _check(_deploy_iam(profile=profile))
    assert _codes(result) == {(code, "server")} and result.deploy_enabled is None and not result.ok
    assert all(ACCT not in f.detail and f.code in org_aws.CHECK_CODES for f in result.findings)


def test_profile_lookup_errors_are_findings():
    denied = ClientError({"Error": {"Code": "AccessDenied", "Message": ACCT}}, "GetInstanceProfile")
    for error, code in ((denied, "read_denied"), (EndpointConnectionError(endpoint_url="https://iam.amazonaws.com"), "iam_error")):
        result, _ = _check(_deploy_iam(op_errors={("get_instance_profile", "cpc-server"): error}))
        assert _codes(result) == {(code, "server")} and result.deploy_enabled is None


def test_ok_requires_knowing_whether_the_deploy_part_is_on():
    assert not org_aws.ConnectionCheck(findings=(), checked_roles=org_aws.PURPOSES, tags_checked=True).ok
    assert org_aws.ConnectionCheck(findings=(), checked_roles=org_aws.PURPOSES, tags_checked=True, deploy_enabled=True).ok


def test_the_record_still_holds_three_roles_and_the_deploy_role_cannot_be_assumed_yet():
    """배포 역할을 맡는 경로는 아직 없다 — 점검이 켜짐을 알아내는 것까지가 이 버전의 몫이다."""
    assert org_aws.PURPOSES == ("read", "delete", "tag")
    sts = FakeSts()
    with pytest.raises(OrgAwsError):
        org_aws.assume_org_role(_account(), "deploy", sts=sts, session_name="cpc-deploy", region="ap-northeast-2",
                                plan_id="plan-web-1", owner_ref="student-0001")
    assert sts.calls == []


@pytest.mark.parametrize("error", ["AccessDenied", "AccessDeniedException", "RegionDisabled", "RegionDisabledException"])
def test_a_refusal_by_the_organizations_account_is_a_finding(error):
    result, _ = _check(FakeIam(_template_roles()), sts=FakeSts(error=error))
    assert _codes(result) == {("assume_failed", "read")} and not result.ok


@pytest.mark.parametrize("error", ["ExpiredToken", "ExpiredTokenException", "InvalidClientTokenId", "SignatureDoesNotMatch", "Throttling", "ServiceUnavailable", "SomethingNew",
                                   EndpointConnectionError(endpoint_url="https://sts.amazonaws.com")])
def test_a_failure_of_our_own_identity_is_not_reported_as_the_organizations_fault(error):
    """접근 거부가 아니면 기관의 역할이 틀렸다는 근거가 없다 — 관리자가 멀쩡한 스택을 고치지 않게 점검 결과로 내지 않는다."""
    class Down(FakeSts):
        def assume_role(self, **kwargs):
            raise error
    with pytest.raises(org_aws.ServiceIdentityError) as raised:
        _check(FakeIam(_template_roles()), sts=FakeSts(error=error) if isinstance(error, str) else Down())
    assert not any(secret in str(raised.value) for secret in (ACCT, EXT)) and raised.value.__cause__ is None
