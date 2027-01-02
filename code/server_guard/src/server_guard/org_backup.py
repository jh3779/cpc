"""기관의 백업 선택 스택 연결(D-149 ①·④·⑥, 설계 5-5) — 백업·검사 역할의 세션과 스택 점검. **아직 삭제 흐름에 연결하지 않았다.**

스택은 `CFN템플릿-기관백업-v01.json`이 만든다. 이 스택이 없거나 점검을 통과하지 못한 기관은 디스크 삭제를 계속 보류한다.
역할 이름은 기관 설정 스택과 같은 접두어에서 나오므로 따로 저장하지 않는다. 서브넷과 보안 그룹 ID는 스택 출력에서 받는다.

점검은 검사 역할로 한다. 기관 설정 템플릿의 읽기 역할은 자기 템플릿의 역할 정책만 읽을 수 있어서, 검사 역할이 자기 스택의 두 역할을 읽는다.
실제 AWS에서는 실행하지 않았다 ⬜."""
from __future__ import annotations

import json
import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from botocore.exceptions import BotoCoreError, ClientError

from .aws_session import SESSION_TAG_KEY, AwsSession
from .org_aws import (BROKER_ARN, OPAQUE_ID, MAX_SESSION_SECONDS, MIN_SESSION_SECONDS, PLAN_ID_PATTERN, REPO_ROOT, CheckFinding, OrgAwsError, OrgCloudAccount,
                      ServiceIdentityError, cfn_resolve, iam_call_finding, load_template, role_policy_findings, trust_document, assume_named_role)

TEMPLATES = {"org-backup-v01": REPO_ROOT / "docs/02_technical-design/policies/CFN템플릿-기관백업-v01.json"}
_ROLE_RESOURCES = {"backup": "BackupRole", "check": "CheckRole"}
RUN_TAG = "check-run"
RUN_ID = re.compile(r"[0-9a-f]{32}")
CHECK_PLAN, CHECK_OWNER = "plan-connection-check", "connection-check"      # 점검 세션의 태그. 다른 계획의 자원과 임시 자원은 이 세션으로 바꿀 수 없다


@dataclass(frozen=True)
class OrgBackupStack:
    """한 기관 계정에 있는 백업 스택 하나(스택 출력). 모양이 틀리면 만들어지지 않는다."""
    account: OrgCloudAccount
    subnet_id: str
    security_group_id: str
    template_version: str = "org-backup-v01"

    def __post_init__(self) -> None:
        if not isinstance(self.account, OrgCloudAccount):
            raise OrgAwsError("기관 연결 기록이 없다")
        for value, prefix in ((self.subnet_id, "subnet"), (self.security_group_id, "sg")):
            if not isinstance(value, str) or not re.fullmatch(prefix + r"-[0-9a-f]{8,17}", value):
                raise OrgAwsError(f"{prefix} ID 형식이 올바르지 않다")
        if self.template_version not in TEMPLATES:
            raise OrgAwsError("알지 못하는 백업 템플릿 버전이다")

    def role_arn(self, purpose: str) -> str:
        return f"arn:aws:iam::{self.account.account_id}:role/{self.account.tag_prefix}{purpose}"


def assume_backup_role(stack: OrgBackupStack, purpose: str, *, plan_id: str, owner_ref: str, run_id: str | None = None, sts: Any, session_name: str,
                       region: str, duration_seconds: int = MAX_SESSION_SECONDS) -> AwsSession:
    """백업 또는 검사 역할을 한 계획·소유자에 묶어 맡는다. `run_id`는 마지막 대조의 번호로, 차단 태그를 쓰고 지울 때만 필요하다(`source_compare`)."""
    if purpose not in _ROLE_RESOURCES:
        raise OrgAwsError("역할 목적은 backup·check 중 하나다")
    if not isinstance(plan_id, str) or not PLAN_ID_PATTERN.fullmatch(plan_id):
        raise OrgAwsError("계획 ID 모양이 아니다")
    if not isinstance(owner_ref, str) or not OPAQUE_ID.fullmatch(owner_ref):
        raise OrgAwsError("owner 값이 서비스 발급 ID 모양이 아니다")
    tags = {SESSION_TAG_KEY: plan_id, stack.account.owner_tag_key: owner_ref}
    if run_id is not None:
        if purpose != "check" or not isinstance(run_id, str) or not RUN_ID.fullmatch(run_id):
            raise OrgAwsError("실행 번호는 검사 역할에만 붙이고 uuid4().hex 모양이어야 한다")
        tags[RUN_TAG] = run_id
    return assume_named_role(stack.account, purpose, [{"Key": k, "Value": v} for k, v in tags.items()], sts=sts, session_name=session_name,
                             region=region, duration_seconds=duration_seconds)


@dataclass(frozen=True)
class BackupStackCheck:
    """`findings`에는 계정 번호·External ID·브로커 ARN을 싣지 않는다."""
    findings: tuple[CheckFinding, ...]
    checked: tuple[str, ...]

    @property
    def ok(self) -> bool:
        return not self.findings and self.checked == ("backup", "check", "network")


def check_backup_stack(stack: OrgBackupStack, *, sts: Any, broker_principal_arn: str, session_name: str, region: str,
                       client: Callable[[AwsSession, str], Any] | None = None) -> BackupStackCheck:
    """두 역할(버전 태그·신뢰 정책·권한 정책)과 검사용 네트워크가 템플릿 그대로인지 본다. 하나라도 어긋나거나 끝까지 읽지 못하면 `ok`가 거짓이다.
    기관 탓이 아닌 실패(서비스 자격·네트워크)는 `ServiceIdentityError`다. 권한 경계와 계정 밖 정책은 보지 않는다."""
    if not isinstance(broker_principal_arn, str) or not BROKER_ARN.fullmatch(broker_principal_arn):
        raise OrgAwsError("브로커 신원은 IAM 역할·사용자 ARN이어야 한다(계정 루트·와일드카드 불가)")
    expected = _expected(stack, broker_principal_arn)
    try:
        session = assume_backup_role(stack, "check", plan_id=CHECK_PLAN, owner_ref=CHECK_OWNER, sts=sts, session_name=session_name, region=region,
                                     duration_seconds=MIN_SESSION_SECONDS)
    except ServiceIdentityError:
        raise
    except OrgAwsError as exc:
        return BackupStackCheck((CheckFinding("assume_failed", "check", str(exc)),), ())
    client = client or (lambda s, name: s.session.client(name))
    findings: list[CheckFinding] = []
    checked: list[str] = []
    iam = client(session, "iam")
    for purpose in _ROLE_RESOURCES:
        found, examined = _role(iam, stack, purpose, expected[purpose])
        findings += found
        checked += [purpose] if examined else []
    found, examined = _network(client(session, "ec2"), stack)
    return BackupStackCheck((*findings, *found), (*checked, *(["network"] if examined else [])))


def _expected(stack: OrgBackupStack, broker: str) -> dict[str, dict[str, Any]]:
    """역할마다 있어야 할 신뢰 정책, 인라인 정책 이름과 본문."""
    account = stack.account
    params = {"TagPrefix": account.tag_prefix, "AWS::AccountId": account.account_id, "ExternalId": account.external_id, "BrokerPrincipalArn": broker,
              "CheckerSubnet": stack.subnet_id, "CheckerSecurityGroup": stack.security_group_id}

    def document(node: Any) -> dict[str, Any]:
        doc = cfn_resolve(node, params)
        return json.loads(doc) if isinstance(doc, str) else doc
    try:
        resources = load_template(TEMPLATES[stack.template_version])["Resources"]
        out = {}
        for purpose, rid in _ROLE_RESOURCES.items():
            props = resources[rid]["Properties"]
            (policy,) = props["Policies"]
            out[purpose] = {"trust": document(props["AssumeRolePolicyDocument"]), "policy": (policy["PolicyName"], document(policy["PolicyDocument"]))}
        return out
    except (OSError, ValueError, KeyError, TypeError):
        raise OrgAwsError("백업 템플릿 원본에서 정책을 만들 수 없다 — 서버의 템플릿 파일을 확인한다") from None


def _role(iam: Any, stack: OrgBackupStack, purpose: str, expected: dict[str, Any]) -> tuple[list[CheckFinding], bool]:
    account = stack.account
    name = f"{account.tag_prefix}{purpose}"
    try:
        role = iam.get_role(RoleName=name)["Role"]
        arn, trust = role["Arn"], trust_document(role["AssumeRolePolicyDocument"])
        versions = [t["Value"] for t in role.get("Tags") or [] if t["Key"] == f"{account.tag_prefix}template-version"]
    except (ClientError, BotoCoreError) as exc:
        if isinstance(exc, ClientError) and exc.response.get("Error", {}).get("Code") == "NoSuchEntity":
            return [CheckFinding("role_missing", purpose, "이 역할이 계정에 없다 — 백업 스택을 확인한다")], False
        return [iam_call_finding(exc, purpose, "역할을 조회")], False
    except (KeyError, TypeError, AttributeError):
        return [CheckFinding("role_shape_unexpected", purpose, "역할 조회 응답이 알던 모양이 아니다")], False
    findings = []
    if arn != stack.role_arn(purpose):
        findings.append(CheckFinding("role_arn_mismatch", purpose, "조회한 역할이 연결한 계정의 역할이 아니다"))
    if versions != [stack.template_version]:
        findings.append(CheckFinding("version_mismatch" if versions else "version_tag_missing", purpose, "백업 템플릿 버전 태그가 연결 기록과 다르다"))
    if trust != expected["trust"]["Statement"]:
        findings.append(CheckFinding("trust_mismatch", purpose, "신뢰 정책이 템플릿과 다르다 — 스택을 템플릿 그대로 다시 만든다"))
    found, examined = role_policy_findings(iam, name, purpose, expected["policy"])
    return findings + found, examined


def _network(ec2: Any, stack: OrgBackupStack) -> tuple[list[CheckFinding], bool]:
    """서브넷과 보안 그룹이 같은 VPC에 있고 닫혀 있는가. AWS의 기본 DNS로 가는 질의는 보안 그룹이 막지 못하므로 VPC의 DNS도 꺼져 있어야 한다.
    임시 서버를 만들기 직전에도 포트가 보안 그룹을 다시 본다."""
    from .restore_port_aws import closed_group                          # 포트는 복원 검사를 쓸 때만 필요하다
    try:
        (subnet,) = ec2.describe_subnets(SubnetIds=[stack.subnet_id])["Subnets"]
        (group,) = ec2.describe_security_groups(GroupIds=[stack.security_group_id])["SecurityGroups"]
        dns = [ec2.describe_vpc_attribute(VpcId=subnet["VpcId"], Attribute=name)[answer]["Value"]
               for name, answer in (("enableDnsSupport", "EnableDnsSupport"), ("enableDnsHostnames", "EnableDnsHostnames"))]
        problems = [text for bad, text in (
            (subnet["VpcId"] != group["VpcId"], "서브넷과 보안 그룹이 다른 VPC에 있다"),
            (subnet["MapPublicIpOnLaunch"] is not False, "서브넷이 공인 IP를 자동으로 붙인다"),
            (dns != [False, False], "검사용 VPC의 DNS가 켜져 있다"),
            (not closed_group(group), "검사 서버의 보안 그룹이 열려 있다")) if bad]
    except ClientError as exc:
        code = str(exc.response.get("Error", {}).get("Code", "unknown"))
        return [CheckFinding("network_missing" if code.endswith(".NotFound") else "network_unreadable", None, f"검사용 네트워크를 조회하지 못했다: {code}")], False
    except (BotoCoreError, KeyError, TypeError, ValueError) as exc:
        return [CheckFinding("network_unreadable", None, f"검사용 네트워크를 조회하지 못했다: {type(exc).__name__}")], False
    return [CheckFinding("network_open", None, text) for text in problems], True
