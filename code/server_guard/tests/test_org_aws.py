"""기관 AWS 계정 연결의 자격 층(`org_aws`, D-137·D-117 ①·D-118 ④) 시험.

지키는 것:
- 연결 기록은 기관 설정 템플릿(v07)이 만드는 모양(`<접두어>read|delete|tag` 역할 셋, 같은 계정, External ID 형식)만 받는다.
- 역할 맡기는 **주입받은 STS 클라이언트로만** 한다(주변 자격·기본 프로파일로 넘어가지 않는다). 어긋난 입력은 STS를 부르기 **전에** 막는다.
- 읽기 역할에는 세션 태그를 붙이지 않고, 삭제·태그 역할에는 `provision-id`와 `<접두어>owner` 둘을 반드시 붙인다(템플릿 신뢰 정책·삭제 Deny와 같은 모양).
- 맡은 결과의 계정·역할 이름이 요청과 다르면 임시 자격을 쓰지 않는다.
- 한 기관의 요청은 그 기관에 연결된 계정으로만 풀린다. 한 AWS 계정은 한 기관에만 연결된다.
- 메시지·`repr`에 계정 번호·External ID를 싣지 않는다.
"""
from __future__ import annotations

import re
from datetime import datetime, timezone

import pytest
from botocore.exceptions import ClientError

from server_guard import org_aws
from server_guard.org_aws import (
    CloudAccountConflict,
    InMemoryCloudAccountStore,
    OrgAwsError,
    OrgCloudAccount,
    assume_org_role,
    new_external_id,
)

ACCT = "111122223333"
OTHER = "444455556666"
EXT = "Ab3_dEf-ghIjk.LmNoPqRs"           # 22자, 템플릿 AllowedPattern 안
TEMPLATE_PATTERN = re.compile(r"^[A-Za-z0-9+=,.@:/_-]{16,128}$")   # CFN템플릿-기관설정-v07.json의 ExternalId AllowedPattern


def _account(**over) -> OrgCloudAccount:
    fields = dict(
        org_ref="org_7f3a9c21",
        account_id=ACCT,
        tag_prefix="cpc-",
        external_id=EXT,
        read_role_arn=f"arn:aws:iam::{ACCT}:role/cpc-read",
        delete_role_arn=f"arn:aws:iam::{ACCT}:role/cpc-delete",
        tag_role_arn=f"arn:aws:iam::{ACCT}:role/cpc-tag",
        template_version="org-setup-v07",
    )
    fields.update(over)
    return OrgCloudAccount(**fields)


class FakeSts:
    def __init__(self, *, assumed_arn: str | None = None, error: str | None = None):
        self.calls: list[dict] = []
        self._assumed_arn = assumed_arn
        self._error = error

    def assume_role(self, **kwargs):
        self.calls.append(kwargs)
        if self._error:
            raise ClientError({"Error": {"Code": self._error, "Message": f"arn:aws:iam::{ACCT}:role/x {EXT}"}}, "AssumeRole")
        role_name = kwargs["RoleArn"].rsplit("/", 1)[-1]
        arn = self._assumed_arn if self._assumed_arn is not None else f"arn:aws:sts::{ACCT}:assumed-role/{role_name}/{kwargs['RoleSessionName']}"
        return {
            "Credentials": {"AccessKeyId": "ASIAFAKE", "SecretAccessKey": "secret-fake", "SessionToken": "token-fake",
                            "Expiration": datetime(2030, 1, 1, tzinfo=timezone.utc)},
            "AssumedRoleUser": {"Arn": arn},
        }


# ---- 연결 기록 모양 ----

def test_valid_account_builds_and_picks_role_by_purpose():
    acc = _account()
    assert acc.role_arn("read").endswith(":role/cpc-read")
    assert acc.role_arn("delete").endswith(":role/cpc-delete")
    assert acc.role_arn("tag").endswith(":role/cpc-tag")
    with pytest.raises(OrgAwsError):
        acc.role_arn("admin")


@pytest.mark.parametrize("over", [
    {"account_id": "12345678901"},                                          # 11자리
    {"account_id": "abcdefghijkl"},
    {"tag_prefix": "CPC-"},                                                 # 템플릿: ^[a-z][a-z0-9-]{1,4}-$
    {"tag_prefix": "c-"},
    {"tag_prefix": "cpcabc-"},
    {"tag_prefix": "cpc"},
    {"external_id": "short"},                                               # 16자 미만
    {"external_id": "x" * 129},
    {"external_id": "has space in it!!"},
    {"read_role_arn": f"arn:aws:iam::{OTHER}:role/cpc-read"},               # 다른 계정의 역할
    {"read_role_arn": f"arn:aws:iam::{ACCT}:role/cpc-delete"},              # 자리가 바뀐 역할
    {"delete_role_arn": f"arn:aws:iam::{ACCT}:role/other-delete"},          # 접두어가 다른 역할
    {"tag_role_arn": f"arn:aws:iam::{ACCT}:role/path/cpc-tag"},             # 템플릿은 경로 없이 만든다
    {"template_version": "org-setup-v99"},
    {"org_ref": ""},
    {"org_ref": "someone@example.com"},
])
def test_account_rejects_shapes_the_template_does_not_make(over):
    with pytest.raises(OrgAwsError):
        _account(**over)


def test_account_repr_and_errors_hide_account_number_and_external_id():
    acc = _account()
    text = repr(acc)
    assert ACCT not in text and EXT not in text
    with pytest.raises(OrgAwsError) as exc:
        _account(read_role_arn=f"arn:aws:iam::{OTHER}:role/cpc-read")
    assert ACCT not in str(exc.value) and OTHER not in str(exc.value)


def test_new_external_id_fits_template_and_is_not_repeated():
    ids = {new_external_id() for _ in range(50)}
    assert len(ids) == 50
    assert all(TEMPLATE_PATTERN.fullmatch(i) for i in ids)
    assert all(len(i) >= 32 for i in ids)


# ---- 역할 맡기 ----

def test_read_role_uses_external_id_without_tags_or_mfa():
    sts = FakeSts()
    session = assume_org_role(_account(), "read", sts=sts, session_name="cpc-read-req_01", region="ap-northeast-2")
    (call,) = sts.calls
    assert call["RoleArn"] == f"arn:aws:iam::{ACCT}:role/cpc-read"
    assert call["ExternalId"] == EXT
    assert call["RoleSessionName"] == "cpc-read-req_01"
    assert call["DurationSeconds"] == 3600
    assert "Tags" not in call and "SerialNumber" not in call and "TokenCode" not in call
    assert session.role_arn == call["RoleArn"] and session.region == "ap-northeast-2"
    assert "secret-fake" not in repr(session) and "token-fake" not in repr(session)


@pytest.mark.parametrize("purpose", ["delete", "tag"])
def test_write_roles_carry_exactly_plan_and_owner_session_tags(purpose):
    sts = FakeSts()
    assume_org_role(_account(), purpose, sts=sts, session_name="cpc-req_01", region="ap-northeast-2",
                    plan_id="plan-a1b2", owner_ref="stu_9d8e7f6a")
    (call,) = sts.calls
    assert sorted((t["Key"], t["Value"]) for t in call["Tags"]) == [("cpc-owner", "stu_9d8e7f6a"), ("provision-id", "plan-a1b2")]
    assert call["ExternalId"] == EXT


def test_tag_key_follows_the_org_prefix():
    sts = FakeSts()
    acc = _account(tag_prefix="ab-", read_role_arn=f"arn:aws:iam::{ACCT}:role/ab-read",
                   delete_role_arn=f"arn:aws:iam::{ACCT}:role/ab-delete", tag_role_arn=f"arn:aws:iam::{ACCT}:role/ab-tag")
    assume_org_role(acc, "delete", sts=sts, session_name="cpc-req_01", region="ap-northeast-2", plan_id="plan-a1b2", owner_ref="stu_9d8e7f6a")
    assert {t["Key"] for t in sts.calls[0]["Tags"]} == {"provision-id", "ab-owner"}


@pytest.mark.parametrize("kwargs", [
    {"purpose": "read", "plan_id": "plan-a1b2"},                            # 읽기 역할은 태그를 받지 않는다(신뢰 정책에 TagSession 없음)
    {"purpose": "read", "owner_ref": "stu_9d8e7f6a"},
    {"purpose": "delete"},                                                  # 삭제·태그는 둘 다 필요(삭제 Deny의 Null 조건)
    {"purpose": "delete", "plan_id": "plan-a1b2"},
    {"purpose": "tag", "owner_ref": "stu_9d8e7f6a"},
    {"purpose": "delete", "plan_id": "a1b2", "owner_ref": "stu_9d8e7f6a"},  # 계획 ID 모양 아님
    {"purpose": "delete", "plan_id": "plan-a1b2", "owner_ref": "kim@example.com"},   # 사람 이메일은 owner 값이 아니다
    {"purpose": "delete", "plan_id": "plan-a1b2", "owner_ref": "service"},  # 감사 원장 예약 값과 겹치는 짧은 값
    {"purpose": "admin"},
    {"purpose": "read", "session_name": "kim@example.com"},                 # 세션 이름에 이메일을 넣지 않는다
    {"purpose": "read", "session_name": "x"},
    {"purpose": "read", "session_name": "a" * 65},
    {"purpose": "read", "region": "Seoul"},
    {"purpose": "read", "duration_seconds": 7200},                          # 역할 연쇄 상한 1시간
    {"purpose": "read", "duration_seconds": 600},
])
def test_bad_requests_stop_before_calling_sts(kwargs):
    sts = FakeSts()
    args = {"session_name": "cpc-req_01", "region": "ap-northeast-2"}
    args.update(kwargs)
    purpose = args.pop("purpose")
    with pytest.raises(OrgAwsError):
        assume_org_role(_account(), purpose, sts=sts, **args)
    assert sts.calls == []


def test_no_sts_client_means_no_call():
    with pytest.raises(OrgAwsError):
        assume_org_role(_account(), "read", sts=None, session_name="cpc-req_01", region="ap-northeast-2")


@pytest.mark.parametrize("assumed_arn", [
    f"arn:aws:sts::{OTHER}:assumed-role/cpc-read/cpc-req_01",               # 다른 계정
    f"arn:aws:sts::{ACCT}:assumed-role/cpc-delete/cpc-req_01",              # 다른 역할
    "",
    "not-an-arn",
])
def test_assumed_identity_must_match_requested_account_and_role(assumed_arn):
    with pytest.raises(OrgAwsError) as exc:
        assume_org_role(_account(), "read", sts=FakeSts(assumed_arn=assumed_arn), session_name="cpc-req_01", region="ap-northeast-2")
    assert ACCT not in str(exc.value) and OTHER not in str(exc.value)


def test_sts_error_reports_code_only():
    with pytest.raises(OrgAwsError) as exc:
        assume_org_role(_account(), "read", sts=FakeSts(error="AccessDenied"), session_name="cpc-req_01", region="ap-northeast-2")
    msg = str(exc.value)
    assert "AccessDenied" in msg and ACCT not in msg and EXT not in msg


# ---- 연결 저장과 기관 격리 ----

def test_store_resolves_only_within_the_same_org():
    store = InMemoryCloudAccountStore()
    acc = _account()
    store.put(acc)
    assert store.resolve("org_7f3a9c21", ACCT) == acc
    with pytest.raises(OrgAwsError):
        store.resolve("org_00000000", ACCT)                                 # 다른 기관은 남의 연결을 쓸 수 없다
    with pytest.raises(OrgAwsError):
        store.resolve("org_7f3a9c21", OTHER)                                # 연결하지 않은 계정
    assert store.list_for_org("org_7f3a9c21") == [acc]
    assert store.list_for_org("org_00000000") == []


def test_one_aws_account_links_to_one_org_only():
    store = InMemoryCloudAccountStore()
    store.put(_account())
    with pytest.raises(CloudAccountConflict):
        store.put(_account(org_ref="org_00000000"))
    assert store.resolve("org_7f3a9c21", ACCT).org_ref == "org_7f3a9c21"   # 실패한 넣기는 기존 연결을 바꾸지 않는다


def _other_account(**over) -> OrgCloudAccount:
    fields = dict(
        account_id=OTHER,
        read_role_arn=f"arn:aws:iam::{OTHER}:role/cpc-read",
        delete_role_arn=f"arn:aws:iam::{OTHER}:role/cpc-delete",
        tag_role_arn=f"arn:aws:iam::{OTHER}:role/cpc-tag",
    )
    fields.update(over)
    return _account(**fields)


@pytest.mark.parametrize("org_ref", ["org_7f3a9c21", "org_00000000"])   # 같은 기관의 둘째 계정도, 다른 기관도
def test_one_external_id_never_serves_two_connections(org_ref):
    store = InMemoryCloudAccountStore()
    store.put(_account())
    with pytest.raises(CloudAccountConflict) as exc:
        store.put(_other_account(org_ref=org_ref))                          # External ID가 첫 연결과 같다
    assert EXT not in str(exc.value) and ACCT not in str(exc.value)
    with pytest.raises(OrgAwsError):
        store.resolve(org_ref, OTHER)                                       # 거부한 연결은 남지 않는다
    store.put(_other_account(org_ref=org_ref, external_id=new_external_id()))   # 새로 발급하면 받는다
    store.put(_account())                                                   # 자기 연결을 다시 넣는 것은 그대로 된다


def test_same_org_may_replace_its_own_link():
    store = InMemoryCloudAccountStore()
    store.put(_account())
    newer = _account(external_id="Zz9_newExternalId-0001")
    store.put(newer)
    assert store.resolve("org_7f3a9c21", ACCT) == newer


def test_module_has_no_default_sts_path():
    """주입 없이 boto3 기본 자격 체인으로 STS를 만드는 코드가 없어야 한다(브로커 신원은 D-118 ② 시험 뒤 따로 붙인다)."""
    source = open(org_aws.__file__, encoding="utf-8").read()
    assert "boto3.client(" not in source and 'client("sts")' not in source and "client('sts')" not in source


def test_shape_rules_match_the_org_setup_template():
    """연결 기록의 규칙이 템플릿 v04의 매개변수·출력·역할 이름과 같다 — 템플릿이 바뀌면 여기서 먼저 깨진다."""
    import json
    from pathlib import Path
    template = json.loads((Path(__file__).resolve().parents[3] / "docs" / "02_technical-design" / "policies"
                           / "CFN템플릿-기관설정-v07.json").read_text(encoding="utf-8"))
    params = template["Parameters"]
    assert params["TagPrefix"]["AllowedPattern"] == "^" + org_aws._TAG_PREFIX.pattern + "$"
    assert params["ExternalId"]["AllowedPattern"] == "^" + org_aws._EXTERNAL_ID.pattern + "$"
    assert template["Outputs"]["TemplateVersion"]["Value"] in org_aws.TEMPLATE_VERSIONS
    roles = {r["Properties"]["RoleName"]["Fn::Sub"] for r in template["Resources"].values() if r["Type"] == "AWS::IAM::Role"}
    assert roles == {"${TagPrefix}" + p for p in (*org_aws.PURPOSES, *org_aws._DEPLOY_ROLES)}
    assert {rid for rid, r in template["Resources"].items() if r["Type"] == "AWS::IAM::Role" and "Condition" not in r} \
        == {org_aws._ROLE_RESOURCES[p] for p in org_aws.PURPOSES}
    assert all(r["Properties"].get("Path") in (None, "/") for r in template["Resources"].values() if r["Type"] == "AWS::IAM::Role")
    assert {r["Properties"]["MaxSessionDuration"] for r in template["Resources"].values() if r["Type"] == "AWS::IAM::Role"} == {org_aws.MAX_SESSION_SECONDS}


def test_plan_id_and_region_rules_match_aws_session():
    """계획 ID·리전 규칙을 `aws_session`과 따로 두되(비공개 이름을 가져다 쓰지 않는다) 같은 규칙인지 대조한다."""
    from server_guard import aws_session
    assert org_aws.PLAN_ID_PATTERN.pattern == aws_session._SESSION_TAG_VALUE.pattern
    assert org_aws.REGION_PATTERN.pattern == aws_session._REGION.pattern


def test_response_without_credentials_is_an_org_error():
    class NoCreds(FakeSts):
        def assume_role(self, **kwargs):
            resp = super().assume_role(**kwargs)
            del resp["Credentials"]["SessionToken"]
            return resp
    with pytest.raises(OrgAwsError):
        assume_org_role(_account(), "read", sts=NoCreds(), session_name="cpc-req_01", region="ap-northeast-2")


@pytest.mark.parametrize("expiry", [None, "invalid", datetime(2000, 1, 1, tzinfo=timezone.utc), datetime(2100, 1, 1)])
def test_unusable_expiry_stops_before_session_creation(monkeypatch, expiry):
    class BadExpiry(FakeSts):
        def assume_role(self, **kwargs):
            response = super().assume_role(**kwargs)
            if expiry is None:
                del response["Credentials"]["Expiration"]
            else:
                response["Credentials"]["Expiration"] = expiry
            return response

    def unexpected_session(**kwargs):
        pytest.fail("만료 시각 검증 전 세션 생성")

    monkeypatch.setattr(org_aws.boto3, "Session", unexpected_session)
    with pytest.raises(OrgAwsError):
        assume_org_role(_account(), "read", sts=BadExpiry(), session_name="cpc-check", region="ap-northeast-2")
