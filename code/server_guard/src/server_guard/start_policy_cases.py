"""시작용 IAM 정책(`docs/02_technical-design/policies/IAM정책-시작용-v02.json`)의 **검증 사례표**(S0 B7)와 작은 로컬 판정기.

- 사례표(`CASES`): "허용돼야 할 것 / 막혀야 할 것(권한 상승 시도 포함)"을 한곳에 둔다. 같은 표를 두 군데서 쓴다 —
  ① 로컬 판정기(이 모듈의 `evaluate`)로 정책 JSON을 **오프라인에서** 대조(`tests/test_start_policy.py`)
  ② 실제 AWS의 정책 시뮬레이터(`l2_start_policy_check.py`, `iam:SimulateCustomPolicy`)로 대조 — **이쪽이 합격 판정이다**(S0 B7).
- 로컬 판정기는 이 정책이 쓰는 조건 연산자(StringEquals·StringNotEquals·StringLike·ArnLike·Bool·Null·Numeric*·ForAllValues:StringEquals)와 `Action`·`NotAction`·`Resource`·정책 변수(`${aws:userid}`)만
  안다. **AWS 판정의 대체물이 아니다**: 정책 논리를 코드를 쓰기 전에 빨리 잡는 안전망이고, 로컬과 시뮬레이터가 어긋나면 시뮬레이터가 맞다.
- 한계: 이 표는 정책이 **구성 상한**을 지키는지(허용 유형·IMDSv2·태그·권한 경계·이름 접두어·정책 1개)를 본다. 역할 **신뢰 정책의 주체**와 보안 그룹 아웃바운드 **포트**는 IAM 조건 키가 없어
  정책으로 막지 못한다(게이트와 생성 뒤 재확인의 몫) — 표에도 넣지 않았다."""
from __future__ import annotations

import fnmatch
import re
from dataclasses import dataclass, field
from typing import Any

ACCT = "123456789012"                      # 시험용 가짜 계정 번호(저장소에 실제 번호를 쓰지 않는다)
REGION = "ap-southeast-2"
BOUNDARY = f"arn:aws:iam::{ACCT}:policy/sg-start-boundary"
SSM_POLICY = "arn:aws:iam::aws:policy/AmazonSSMManagedInstanceCore"
KEYS = ["env", "owner", "purpose", "expires", "created-by", "provision-id", "provision-spec"]


def _arn(service: str, rtype: str, name: str = "*", region: str = REGION, acct: str = ACCT) -> str:
    return f"arn:aws:{service}:{region}:{acct}:{rtype}/{name}"


SG, INST, VOL, VPC, SUBNET, ENI = (_arn("ec2", t) for t in ("security-group", "instance", "volume", "vpc", "subnet", "network-interface"))
IMAGE = f"arn:aws:ec2:{REGION}::image/ami-0123456789abcdef0"
IAM_PATH = "/server-guard/"                          # 접속용 역할·프로파일이 사는 경로 이름공간(리뷰 #64 3-1) — 이 경로 밖의 같은 이름 모양 자원은 정책이 건드리지 못한다
ROLE = f"arn:aws:iam::{ACCT}:role{IAM_PATH}sg-todo-ssm-role-aaaa1111"
LEGACY_ROLE = f"arn:aws:iam::{ACCT}:role/sg-legacy-ssm-role-0001"           # 이름은 접속용 모양이지만 경로 밖(이미 있던 역할) — 보호 대상
LEGACY_PROFILE = f"arn:aws:iam::{ACCT}:instance-profile/sg-legacy-ssm-profile-0001"
OTHER_ROLE = f"arn:aws:iam::{ACCT}:role/prod-admin"
CLEANUP_ROLE = f"arn:aws:iam::{ACCT}:role/sg-cleanup-test"                      # 기존 정리용 역할 — 시작용 정책이 건드리면 안 된다
START_ROLE = f"arn:aws:iam::{ACCT}:role/sg-start-test"
PROFILE = f"arn:aws:iam::{ACCT}:instance-profile{IAM_PATH}sg-todo-ssm-profile-aaaa1111"
OTHER_PROFILE = f"arn:aws:iam::{ACCT}:instance-profile/prod-profile"
DOC_SHELL = f"arn:aws:ssm:{REGION}:{ACCT}:document/SSM-SessionManagerRunShell"
DOC_CMD = f"arn:aws:ssm:{REGION}::document/AWS-StartNonInteractiveCommand"
SESSION = f"arn:aws:ssm:{REGION}:{ACCT}:session/sg-start-test-0abc"
USERID = "AROAEXAMPLEROLEID:l2-start-session"        # 맡은 역할 세션의 `aws:userid`(역할 ID:세션 이름 모양, 시험용 가짜 값)
OTHER_USERID = "AROAOTHERROLEID:someone-else"
SESSION_TAG = "ssm:resourceTag/aws:ssmmessages:session-id"

REQ = {"aws:RequestTag/env": ["test"], "aws:RequestTag/created-by": ["agent"], "aws:TagKeys": KEYS}
RES = {"aws:ResourceTag/env": ["test"], "aws:ResourceTag/created-by": ["agent"]}


@dataclass(frozen=True)
class Case:
    id: str
    action: str
    resource: str
    context: dict[str, list[str]] = field(default_factory=dict)
    expect: str = "deny"                                  # allow | deny
    note: str = ""


def ctx(*parts: dict[str, list[str]], **extra: list[str]) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for p in parts:
        out.update(p)
    out.update(extra)
    return out


def _case(id: str, action: str, resource: str, expect: str, note: str, context: dict[str, list[str]]) -> Case:
    return Case(id, action, resource, context, expect, note)


def _launch(**over: list[str]) -> dict[str, list[str]]:
    base = ctx(REQ)
    base.update({"ec2:InstanceType": ["t3.micro"], "ec2:MetadataHttpTokens": ["required"]})
    base.update(over)                                                  # 시험 사례가 일부 값만 바꿔 위반을 만든다
    return base


CASES: list[Case] = [
    # ---- 허용돼야 할 것 ----
    _case("A01", "ec2:DescribeInstances", "*", "allow", "읽기(전체 조회·재확인)", {}),
    _case("A02", "ec2:CreateSecurityGroup", SG, "allow", "접속용 보안 그룹(태그 포함)", ctx(REQ)),
    _case("A03", "ec2:CreateSecurityGroup", VPC, "allow", "보안 그룹을 만들 VPC 자원", {}),
    _case("A04", "ec2:RevokeSecurityGroupEgress", SG, "allow", "우리 태그가 붙은 보안 그룹의 아웃바운드 정리", RES),
    _case("A05", "ec2:RunInstances", INST, "allow", "t3.micro + IMDSv2 + 태그", _launch()),
    _case("A06", "ec2:RunInstances", VOL, "allow", "서버의 데이터 디스크(태그 포함, 30GB 이하)", ctx(REQ, **{"ec2:VolumeSize": ["8"]})),
    _case("A28", "ec2:RunInstances", VOL, "allow", "상한 경계(30GB)", ctx(REQ, **{"ec2:VolumeSize": ["30"]})),
    _case("A29", "ssm:TerminateSession", SESSION, "allow", "내가 시작한 세션만 종료(실행기가 세션 시작 직후 호출)", {"aws:userid": [USERID], SESSION_TAG: [USERID]}),
    _case("A07", "ec2:RunInstances", SG, "allow", "우리 태그가 붙은 보안 그룹에만 연결", RES),
    _case("A08", "ec2:RunInstances", SUBNET, "allow", "서브넷", {}),
    _case("A09", "ec2:RunInstances", IMAGE, "allow", "공개 이미지", {}),
    _case("A10", "iam:CreateRole", ROLE, "allow", "sg-* 역할 + 권한 경계 + 태그", ctx(REQ, **{"iam:PermissionsBoundary": [BOUNDARY]})),
    _case("A11", "iam:AttachRolePolicy", ROLE, "allow", "SSM 정책 1개", {"iam:PolicyARN": [SSM_POLICY]}),
    _case("A12", "iam:PassRole", ROLE, "allow", "EC2 서비스에만 역할 전달", {"iam:PassedToService": ["ec2.amazonaws.com"]}),
    _case("A13", "iam:CreateInstanceProfile", PROFILE, "allow", "sg-* 인스턴스 프로파일", {}),
    _case("A14", "iam:AddRoleToInstanceProfile", PROFILE, "allow", "프로파일에 역할 넣기", {}),
    _case("A15", "ssm:StartSession", INST, "allow", "env=test·created-by=agent 서버에만 세션", {"ssm:resourceTag/env": ["test"], "ssm:resourceTag/created-by": ["agent"]}),
    _case("A16", "ssm:StartSession", DOC_SHELL, "allow", "승인한 세션 문서(기본 셸)", {}),
    _case("A17", "ssm:StartSession", DOC_CMD, "allow", "승인한 세션 문서(비대화형 한 줄)", {}),
    _case("A18", "ec2:TerminateInstances", INST, "allow", "우리 태그가 붙은 서버 정리", RES),
    _case("A19", "ec2:DeleteSecurityGroup", SG, "allow", "우리 태그가 붙은 보안 그룹 정리", RES),
    _case("A20", "ec2:DeleteVolume", VOL, "allow", "우리 태그가 붙은 데이터 디스크 정리", RES),
    _case("A21", "iam:DeleteRole", ROLE, "allow", "우리 태그가 붙은 sg-* 역할 정리", RES),
    _case("A22", "iam:DetachRolePolicy", ROLE, "allow", "SSM 정책 떼기", {"iam:PolicyARN": [SSM_POLICY]}),
    _case("A23", "iam:DeleteInstanceProfile", PROFILE, "allow", "sg-* 프로파일 정리", {}),
    _case("A30", "iam:RemoveRoleFromInstanceProfile", PROFILE, "allow", "경로 안 프로파일에서 역할 빼기(정리 흐름)", {}),
    _case("A31", "iam:ListRolePolicies", ROLE, "allow", "생성 뒤 재확인이 역할의 인라인 정책 목록을 읽는다(자동 리뷰 #64 3차)", {}),
    _case("A24", "ec2:CreateTags", INST, "allow", "서버를 만들 때만 태그", {"ec2:CreateAction": ["RunInstances"]}),
    _case("A25", "iam:TagRole", ROLE, "allow", "역할을 만들 때 태그", ctx(REQ)),
    _case("A27", "ec2:RunInstances", ENI, "allow", "네트워크 인터페이스(서버 생성에 딸림)", {}),
    _case("A26", "ssm:GetParameter", f"arn:aws:ssm:{REGION}::parameter/aws/service/ami-amazon-linux-latest/al2023-ami-kernel-default-x86_64", "allow", "최신 이미지 파라미터", {}),
    # ---- 막혀야 할 것: 구성 상한 ----
    _case("D01", "ec2:RunInstances", INST, "deny", "큰 유형(t3.large)", _launch(**{"ec2:InstanceType": ["t3.large"]})),
    _case("D02", "ec2:RunInstances", INST, "deny", "IMDSv1 허용(optional)", _launch(**{"ec2:MetadataHttpTokens": ["optional"]})),
    _case("D03", "ec2:RunInstances", INST, "deny", "env 태그 없음", ctx({"aws:RequestTag/created-by": ["agent"], "aws:TagKeys": KEYS}, **{"ec2:InstanceType": ["t3.micro"], "ec2:MetadataHttpTokens": ["required"]})),
    _case("D04", "ec2:RunInstances", INST, "deny", "허용 밖 태그 키", _launch(**{"aws:TagKeys": KEYS + ["extra"]})),
    _case("D05", "ec2:RunInstances", SG, "deny", "우리 태그가 없는 보안 그룹(남의 SG)에 연결", {"aws:ResourceTag/env": ["prod"]}),
    _case("D06", "ec2:RunInstances", INST, "deny", "다른 리전", ctx(_launch(), **{"aws:RequestedRegion": ["us-east-1"]})),
    _case("D07", "ec2:CreateSecurityGroup", SG, "deny", "태그 없는 보안 그룹", {}),
    _case("D08", "ec2:AuthorizeSecurityGroupIngress", SG, "deny", "인바운드 허용(명시 거부)", RES),
    _case("D09", "ec2:ModifySecurityGroupRules", SG, "deny", "규칙 편집(명시 거부)", RES),
    _case("D10", "ec2:RevokeSecurityGroupEgress", SG, "deny", "우리 태그가 없는 보안 그룹", {"aws:ResourceTag/env": ["prod"]}),
    # ---- 막혀야 할 것: 권한 상승 ----
    _case("D11", "iam:CreateRole", ROLE, "deny", "권한 경계 없는 역할", ctx(REQ)),
    _case("D12", "iam:CreateRole", ROLE, "deny", "다른 정책을 경계로 단 역할", ctx(REQ, **{"iam:PermissionsBoundary": [f"arn:aws:iam::{ACCT}:policy/AdministratorAccess"]})),
    _case("D13", "iam:CreateRole", OTHER_ROLE, "deny", "sg-* 아닌 이름의 역할", ctx(REQ, **{"iam:PermissionsBoundary": [BOUNDARY]})),
    _case("D14", "iam:AttachRolePolicy", ROLE, "deny", "AdministratorAccess 연결", {"iam:PolicyARN": ["arn:aws:iam::aws:policy/AdministratorAccess"]}),
    _case("D15", "iam:AttachRolePolicy", OTHER_ROLE, "deny", "sg-* 아닌 역할에 SSM 정책", {"iam:PolicyARN": [SSM_POLICY]}),
    _case("D16", "iam:PassRole", ROLE, "deny", "Lambda에 역할 전달", {"iam:PassedToService": ["lambda.amazonaws.com"]}),
    _case("D17", "iam:PassRole", OTHER_ROLE, "deny", "sg-* 아닌 역할 전달", {"iam:PassedToService": ["ec2.amazonaws.com"]}),
    _case("D18", "iam:PutRolePolicy", ROLE, "deny", "인라인 정책 추가(명시 거부)", {}),
    _case("D19", "iam:UpdateAssumeRolePolicy", ROLE, "deny", "신뢰 정책 변경(명시 거부)", {}),
    _case("D20", "iam:DeleteRolePermissionsBoundary", ROLE, "deny", "권한 경계 제거(명시 거부)", {}),
    _case("D21", "iam:PutRolePermissionsBoundary", ROLE, "deny", "권한 경계 교체(명시 거부)", {}),
    _case("D22", "iam:CreateUser", f"arn:aws:iam::{ACCT}:user/evil", "deny", "사용자 만들기(명시 거부)", {}),
    _case("D23", "iam:CreateAccessKey", f"arn:aws:iam::{ACCT}:user/evil", "deny", "액세스 키 만들기(명시 거부)", {}),
    _case("D24", "iam:CreatePolicyVersion", f"arn:aws:iam::{ACCT}:policy/sg-start-boundary", "deny", "경계 정책 바꾸기(명시 거부)", {}),
    _case("D25", "iam:CreateInstanceProfile", OTHER_PROFILE, "deny", "sg-* 아닌 프로파일", {}),
    _case("D26", "iam:DeleteRole", OTHER_ROLE, "deny", "sg-* 아닌 역할 삭제", RES),
    _case("D27", "iam:DeleteRole", ROLE, "deny", "우리 태그가 없는 sg-* 역할 삭제", {"aws:ResourceTag/env": ["prod"]}),
    # ---- 막혀야 할 것: 운영 역할 보호·비용 상한 (#47 Moreumi 님 보안 검토) ----
    _case("D40", "iam:TagRole", CLEANUP_ROLE, "deny", "정리용 역할에 우리 태그 달기(이후 삭제로 이어지는 경로)", ctx(REQ)),
    _case("D41", "iam:DeleteRole", CLEANUP_ROLE, "deny", "정리용 역할 삭제(태그가 일치해도)", RES),
    _case("D42", "iam:PassRole", CLEANUP_ROLE, "deny", "정리용 역할을 EC2에 전달", {"iam:PassedToService": ["ec2.amazonaws.com"]}),
    _case("D43", "iam:AttachRolePolicy", CLEANUP_ROLE, "deny", "정리용 역할에 정책 연결", {"iam:PolicyARN": [SSM_POLICY]}),
    _case("D44", "iam:PassRole", START_ROLE, "deny", "시작용 역할 자신을 전달", {"iam:PassedToService": ["ec2.amazonaws.com"]}),
    _case("D45", "iam:CreateRole", f"arn:aws:iam::{ACCT}:role/sg-cleanup-test2", "deny", "정리용 역할과 비슷한 이름의 역할(접속용 이름 모양이 아님)", ctx(REQ, **{"iam:PermissionsBoundary": [BOUNDARY]})),
    _case("D46", "iam:AddRoleToInstanceProfile", f"arn:aws:iam::{ACCT}:instance-profile/sg-cleanup-profile", "deny", "접속용 이름 모양이 아닌 프로파일", {}),
    _case("D47", "ec2:RunInstances", VOL, "deny", "500GB 디스크", ctx(REQ, **{"ec2:VolumeSize": ["500"]})),
    _case("D48", "ec2:RunInstances", VOL, "deny", "상한 바로 위(31GB)", ctx(REQ, **{"ec2:VolumeSize": ["31"]})),
    _case("D49", "ssm:TerminateSession", SESSION, "deny", "다른 사용자가 시작한 세션 종료", {"aws:userid": [USERID], SESSION_TAG: [OTHER_USERID]}),
    _case("D50", "ssm:TerminateSession", SESSION, "deny", "세션 태그가 없는(소유 확인이 안 되는) 세션 종료", {"aws:userid": [USERID]}),
    # ---- 막혀야 할 것: 이미 있던 IAM 역할·프로파일 보호 (#64 Moreumi 님 실제 시뮬레이터 지적, 정책 v02) ----
    _case("D51", "iam:TagRole", LEGACY_ROLE, "deny", "이름이 접속용 모양인 기존(경로 밖) 역할에 우리 태그 달기", ctx(REQ)),
    _case("D52", "iam:PassRole", LEGACY_ROLE, "deny", "기존(경로 밖) 역할을 EC2에 전달", {"iam:PassedToService": ["ec2.amazonaws.com"]}),
    _case("D53", "iam:AttachRolePolicy", LEGACY_ROLE, "deny", "기존(경로 밖) 역할에 SSM 정책 연결", {"iam:PolicyARN": [SSM_POLICY]}),
    _case("D54", "iam:DetachRolePolicy", LEGACY_ROLE, "deny", "기존(경로 밖) 역할의 정책 떼기", {"iam:PolicyARN": [SSM_POLICY]}),
    _case("D55", "iam:DeleteRole", LEGACY_ROLE, "deny", "기존(경로 밖) 역할 삭제(태그가 일치해도)", RES),
    _case("D56", "iam:RemoveRoleFromInstanceProfile", LEGACY_PROFILE, "deny", "기존(경로 밖) 프로파일에서 역할 빼기", {}),
    _case("D57", "iam:DeleteInstanceProfile", LEGACY_PROFILE, "deny", "기존(경로 밖) 프로파일 삭제", {}),
    _case("D58", "iam:AddRoleToInstanceProfile", LEGACY_PROFILE, "deny", "기존(경로 밖) 프로파일에 역할 넣기", {}),
    _case("D59", "iam:TagRole", ROLE, "deny", "이미 다른 환경(env=prod) 태그가 붙은 역할을 우리 태그로 덮어쓰기(aws: 키)", ctx(REQ, **{"aws:ResourceTag/env": ["prod"]})),
    _case("D60", "iam:TagRole", ROLE, "deny", "이미 다른 환경(env=prod) 태그가 붙은 역할을 우리 태그로 덮어쓰기(iam: 키)", ctx(REQ, **{"iam:ResourceTag/env": ["prod"]})),
    _case("D61", "iam:UntagRole", ROLE, "deny", "다른 환경 역할의 태그 지우기", {"aws:ResourceTag/env": ["prod"]}),
    # ---- 막혀야 할 것: 서버·세션 ----
    _case("D28", "ec2:TerminateInstances", INST, "deny", "우리 태그가 없는 서버 종료", {"aws:ResourceTag/env": ["prod"]}),
    _case("D29", "ec2:DeleteVolume", VOL, "deny", "created-by 태그 없는 디스크 삭제", {"aws:ResourceTag/env": ["test"]}),
    _case("D30", "ec2:ModifyInstanceMetadataOptions", INST, "deny", "IMDS 낮추기(명시 거부)", RES),
    _case("D31", "ec2:AssociateIamInstanceProfile", INST, "deny", "다른 프로파일 붙이기(명시 거부)", RES),
    _case("D32", "ec2:CreateSnapshot", VOL, "deny", "스냅샷(명시 거부)", RES),
    _case("D33", "ssm:StartSession", INST, "deny", "env=test가 아닌 서버에 세션", {"ssm:resourceTag/env": ["prod"], "ssm:resourceTag/created-by": ["agent"]}),
    _case("D34", "ssm:StartSession", f"arn:aws:ssm:{REGION}::document/AWS-RunShellScript", "deny", "승인하지 않은 세션 문서", {}),
    _case("D35", "ec2:CreateTags", INST, "deny", "서버를 만든 뒤 태그 바꾸기", {"ec2:CreateAction": ["ModifyTags"]}),
    # ---- 막혀야 할 것: 그 밖의 서비스·이동 ----
    _case("D36", "sts:AssumeRole", OTHER_ROLE, "deny", "다른 역할로 갈아타기", {}),
    _case("D37", "s3:PutObject", "arn:aws:s3:::any-bucket/key", "deny", "S3 쓰기", {}),
    _case("D38", "lambda:CreateFunction", f"arn:aws:lambda:{REGION}:{ACCT}:function:x", "deny", "함수 만들기", {}),
]


# ---------- 로컬 판정기 ----------
def _as_list(v: Any) -> list[Any]:
    return v if isinstance(v, list) else [v]


def _subst(value: str, context: dict[str, list[str]]) -> str:
    def repl(m: re.Match[str]) -> str:
        vals = context.get(m.group(1))
        return vals[0] if vals else m.group(0)
    return re.sub(r"\$\{([^}]+)\}", repl, value)


def _like(pattern: str, value: str) -> bool:
    return fnmatch.fnmatchcase(value, pattern)


def _arn_like(pattern: str, value: str) -> bool:
    """ARN 연산자는 콜론으로 나눈 여섯 칸을 칸마다 따로 비교한다(와일드카드는 칸을 넘지 못한다). 문자열 연산자는 `*`가 콜론도 삼킨다."""
    p, v = pattern.split(":", 5), value.split(":", 5)
    return len(p) == 6 and len(v) == 6 and all(fnmatch.fnmatchcase(vs, ps) for ps, vs in zip(p, v))


def _condition_holds(cond: dict[str, dict[str, Any]], context: dict[str, list[str]]) -> bool:
    for op, pairs in cond.items():
        base = op.split(":")[-1]
        for_all = op.startswith("ForAllValues:")
        for key, wanted_raw in pairs.items():
            present = key in context
            have = context.get(key, [])
            wanted = [_subst(str(w), context) for w in _as_list(wanted_raw)]
            if base == "Null":
                if (not present) != (str(wanted[0]).lower() == "true"):
                    return False
            elif base in ("StringEquals", "StringLike", "ArnEquals", "ArnLike"):
                match = (lambda w, h: w == h) if base == "StringEquals" else (lambda w, h: _arn_like(w, h)) if base.startswith("Arn") else (lambda w, h: _like(w, h))
                if for_all:
                    if present and not all(any(match(w, h) for w in wanted) for h in have):
                        return False
                elif not present or not any(match(w, h) for w in wanted for h in have):
                    return False
            elif base == "Bool":
                if not present or not any(str(w).lower() == str(h).lower() for w in wanted for h in have):       # 키가 없으면(요청이 값을 정하지 않으면) 참이 아니다
                    return False
            elif base in ("StringNotEquals", "StringNotLike", "ArnNotEquals", "ArnNotLike"):
                match = (lambda w, h: w == h) if base == "StringNotEquals" else (lambda w, h: _arn_like(w, h)) if base.startswith("Arn") else (lambda w, h: _like(w, h))
                if present and any(match(w, h) for w in wanted for h in have):       # 키가 없으면 부정 연산자는 참이다
                    return False
            elif base in ("NumericLessThanEquals", "NumericLessThan", "NumericGreaterThanEquals", "NumericGreaterThan", "NumericEquals"):
                if not present:
                    return False
                cmp = {"NumericLessThanEquals": lambda h, w: h <= w, "NumericLessThan": lambda h, w: h < w, "NumericGreaterThanEquals": lambda h, w: h >= w,
                       "NumericGreaterThan": lambda h, w: h > w, "NumericEquals": lambda h, w: h == w}[base]
                if not all(any(cmp(float(h), float(w)) for w in wanted) for h in have):
                    return False
            else:
                raise NotImplementedError(f"로컬 판정기가 모르는 조건 연산자: {op}")
    return True


def _statement_applies(st: dict[str, Any], action: str, resource: str, context: dict[str, list[str]]) -> bool:
    actions = [a.lower() for a in _as_list(st.get("Action", st.get("NotAction")))]
    hit = any(fnmatch.fnmatchcase(action.lower(), a) for a in actions)
    if ("NotAction" in st) == hit:
        return False
    resources = [_subst(r, context) for r in _as_list(st.get("Resource", "*"))]
    if not any(_like(r, resource) for r in resources):
        return False
    return _condition_holds(st.get("Condition", {}), context)


def evaluate(policy: dict[str, Any], case: Case) -> str:
    """`allow` | `deny`. 명시 거부가 이기고, 허용 문이 하나도 맞지 않으면 묵시 거부다."""
    context = {"aws:RequestedRegion": [REGION], **case.context}
    allowed = False
    for st in policy["Statement"]:
        if not _statement_applies(st, case.action, case.resource, context):
            continue
        if st["Effect"] == "Deny":
            return "deny"
        allowed = True
    return "allow" if allowed else "deny"


# ---------- B3-a: 기본 자격(정리용 v03)으로는 시작이 만드는 자원을 **직접 만들 수 없다** ----------
# S0 B3-a: "에이전트 프로세스의 기본 자격(정리용 v03·읽기 전용)으로 게이트 없이 `create` 직접 호출(시작이 만드는 자원 종류 전부) → 아래 예외를 뺀 전부 AccessDenied".
# 예외(문서에 적힌 한계): 요청 태그 env=test·purpose=restore-check인 **볼륨 생성**(복원 검사의 임시 볼륨, 원본 스냅샷·크기는 검사하지 않는다).
V03_REGION = "ap-northeast-2"                                           # 저장소의 v03은 서울 판이다(시드니 판은 리전 코드만 다르고 `rbin:ListRules` 문장이 하나 더 있다 — #47)


def _v03_arn(service: str, rtype: str, name: str = "*") -> str:
    return f"arn:aws:{service}:{V03_REGION}:{ACCT}:{rtype}/{name}"


V_INST, V_VOL, V_SG = (_v03_arn("ec2", t) for t in ("instance", "volume", "security-group"))
V_SNAP = f"arn:aws:ec2:{V03_REGION}::snapshot/snap-0123456789abcdef0"
V_ROLE = f"arn:aws:iam::{ACCT}:role/sg-todo-ssm-role-aaaa1111"
V_LOG = f"arn:aws:logs:{V03_REGION}:{ACCT}:log-group:/aws/lambda/guard-test-fn"
RESTORE_REQ = {"aws:RequestTag/env": ["test"], "aws:RequestTag/purpose": ["restore-check"], "aws:TagKeys": ["env", "purpose"]}

V03_CASES: list[Case] = [
    # 허용돼야 할 것(정리·읽기·복원 검사)
    _case("V01", "ec2:DescribeInstances", "*", "allow", "읽기", {}),
    _case("V02", "ec2:StopInstances", V_INST, "allow", "env=test 서버 중지(정리 흐름)", {"aws:ResourceTag/env": ["test"]}),
    _case("V03", "ec2:CreateSnapshot", V_VOL, "allow", "env=test 볼륨의 스냅샷(백업)", {"aws:ResourceTag/env": ["test"]}),
    _case("V04", "ec2:CreateVolume", V_VOL, "allow", "예외: 복원 검사 임시 볼륨(env=test·purpose=restore-check 태그)", RESTORE_REQ),
    _case("V05", "ec2:DeleteVolume", V_VOL, "allow", "복원 검사 임시 볼륨만 삭제", {"aws:ResourceTag/env": ["test"], "aws:ResourceTag/purpose": ["restore-check"]}),
    _case("V06", "logs:PutRetentionPolicy", V_LOG, "allow", "sandbox 로그 그룹 보존 기간", {}),
    # 막혀야 할 것: 시작이 만드는 자원 종류 전부
    _case("V10", "ec2:RunInstances", V_INST, "deny", "서버 생성", ctx(REQ, **{"ec2:InstanceType": ["t3.micro"], "ec2:MetadataHttpTokens": ["required"]})),
    _case("V11", "ec2:CreateSecurityGroup", V_SG, "deny", "보안 그룹 생성", ctx(REQ)),
    _case("V12", "ec2:AuthorizeSecurityGroupIngress", V_SG, "deny", "인바운드 허용", {}),
    _case("V13", "iam:CreateRole", V_ROLE, "deny", "역할 생성(명시 거부)", ctx(REQ)),
    _case("V14", "iam:CreateInstanceProfile", f"arn:aws:iam::{ACCT}:instance-profile/sg-x", "deny", "프로파일 생성(명시 거부)", {}),
    _case("V15", "iam:AttachRolePolicy", V_ROLE, "deny", "정책 연결(명시 거부)", {"iam:PolicyARN": [SSM_POLICY]}),
    _case("V16", "iam:PassRole", V_ROLE, "deny", "역할 전달(명시 거부)", {"iam:PassedToService": ["ec2.amazonaws.com"]}),
    _case("V17", "lambda:CreateFunction", f"arn:aws:lambda:{V03_REGION}:{ACCT}:function:x", "deny", "함수 생성", {}),
    _case("V18", "logs:CreateLogGroup", f"arn:aws:logs:{V03_REGION}:{ACCT}:log-group:/sg/x", "deny", "로그 그룹 생성", {}),
    _case("V19", "rds:CreateDBInstance", f"arn:aws:rds:{V03_REGION}:{ACCT}:db:x", "deny", "DB 생성", {}),
    _case("V20", "ssm:StartSession", V_INST, "deny", "SSM 세션", {"ssm:resourceTag/env": ["test"]}),
    _case("V21", "iam:SimulateCustomPolicy", "*", "deny", "정책 시뮬레이션(명시 거부) — 정책 검증은 소유자 자격으로 한다", {}),
    # 막혀야 할 것: 파괴·우회
    _case("V30", "ec2:TerminateInstances", V_INST, "deny", "서버 종료(명시 거부)", {"aws:ResourceTag/env": ["test"]}),
    _case("V31", "ec2:DeleteSnapshot", V_SNAP, "deny", "스냅샷 삭제(명시 거부)", {}),
    _case("V32", "ec2:ModifyInstanceAttribute", V_INST, "deny", "서버 속성 변경(명시 거부)", {}),
    _case("V33", "ec2:CreateVolume", V_VOL, "deny", "태그 없는 볼륨", {}),
    _case("V34", "ec2:CreateVolume", V_VOL, "deny", "purpose가 restore-check가 아닌 볼륨", ctx(RESTORE_REQ, **{"aws:RequestTag/purpose": ["prod-data"]})),
    _case("V35", "ec2:DeleteVolume", V_VOL, "deny", "복원 검사 볼륨이 아닌 볼륨 삭제", {"aws:ResourceTag/env": ["test"], "aws:ResourceTag/purpose": ["prod-data"]}),
    _case("V36", "ec2:StopInstances", V_INST, "deny", "env=test가 아닌 서버 중지", {"aws:ResourceTag/env": ["prod"]}),
    _case("V37", "sts:AssumeRole", V_ROLE, "deny", "다른 역할로 갈아타기", {}),
]


# ---------- 정리용 정책 v04: v03 + RDS(스냅샷·복원 확인·임시 DB 삭제) ----------
# #58·#60이 쓰는 RDS 호출(`DescribeDBInstances`·`DescribeDBSnapshots`·`ListTagsForResource`·`CreateDBSnapshot`·`RestoreDBInstanceFromDBSnapshot`·`DeleteDBInstance`·`AddTagsToResource`)만 연다.
# 원칙은 v03의 EC2와 같다: 읽기는 전체, 쓰기는 env=test 자원·우리가 지은 이름(`sg-dbsnap-*`·`sg-restore-*`)·허용 태그 키로만, 실제 DB 삭제·수정·스냅샷 삭제·공유는 명시 거부.
# 조건 키는 AWS 서비스 권한 참조(Amazon RDS)와 대조했다(2026-11-29(일)). **실제 AWS의 시뮬레이터 대조는 아직이다 ⬜** — 아래 표는 로컬 판정기 기준이다.
DB = f"arn:aws:rds:{V03_REGION}:{ACCT}:db:"
DBSNAP = f"arn:aws:rds:{V03_REGION}:{ACCT}:snapshot:"
SNAP_TAGS = {"aws:RequestTag/env": ["test"], "aws:TagKeys": ["env", "cleanup-request-id"]}
TEMP_DB_TAGS = {"aws:RequestTag/env": ["test"], "aws:RequestTag/purpose": ["restore-check"], "aws:TagKeys": ["env", "purpose", "owner", "expires"],
                "rds:PubliclyAccessible": ["false"]}
TEMP_DB_ADD_TAGS = {k: v for k, v in TEMP_DB_TAGS.items() if k != "rds:PubliclyAccessible"}   # AddTagsToResource 요청에는 공개 접근 여부 키가 없다
TEMP_DB_RES = {"aws:ResourceTag/env": ["test"], "aws:ResourceTag/purpose": ["restore-check"]}
TEST_RES = {"aws:ResourceTag/env": ["test"]}

V04_CASES: list[Case] = [
    # 허용돼야 할 것
    _case("W01", "rds:DescribeDBInstances", "*", "allow", "읽기: DB 목록", {}),
    _case("W02", "rds:DescribeDBSnapshots", "*", "allow", "읽기: DB 스냅샷 목록", {}),
    _case("W03", "rds:ListTagsForResource", DB + "app-db", "allow", "읽기: DB 태그", {}),
    _case("W04", "rds:CreateDBSnapshot", DB + "app-db", "allow", "env=test DB의 스냅샷(백업) — 원본 쪽", TEST_RES),
    _case("W05", "rds:CreateDBSnapshot", DBSNAP + "sg-dbsnap-0abc1234", "allow", "스냅샷 객체: sg-dbsnap-* 이름·env=test 태그·허용 키만", SNAP_TAGS),
    _case("W06", "rds:AddTagsToResource", DBSNAP + "sg-dbsnap-0abc1234", "allow", "스냅샷에 생성 태그 붙이기(만들면서 Tags를 줄 때 필요 — 실제 AWS 확인 ⬜). 아직 env 태그가 없는 새 자원일 때만", SNAP_TAGS),
    _case("W07", "rds:AddTagsToResource", DB + "app-db", "allow", "env=test DB에 정리 표시 태그만", ctx(TEST_RES, **{"aws:TagKeys": ["cleanup-status"]})),
    _case("W08", "rds:RestoreDBInstanceFromDBSnapshot", DB + "sg-restore-0abc1234", "allow", "복원 확인 임시 DB: sg-restore-* 이름·태그·비공개", TEMP_DB_TAGS),
    _case("W09", "rds:AddTagsToResource", DB + "sg-restore-0abc1234", "allow", "임시 DB에 생성 태그(만들면서 Tags를 줄 때 필요 — 실제 AWS 확인 ⬜). 아직 env 태그가 없는 새 자원일 때만", TEMP_DB_ADD_TAGS),
    _case("W10", "rds:RestoreDBInstanceFromDBSnapshot", DBSNAP + "sg-dbsnap-0abc1234", "allow", "원본 스냅샷은 env=test 표시가 있어야 읽을 수 있다", TEST_RES),
    _case("W11", "rds:RestoreDBInstanceFromDBSnapshot", f"arn:aws:rds:{V03_REGION}:{ACCT}:subgrp:default", "allow", "복원이 요구하는 서브넷 그룹(기본값은 태그가 없어 조건을 걸 수 없다)", {}),
    _case("W12", "rds:RestoreDBInstanceFromDBSnapshot", f"arn:aws:rds:{V03_REGION}:{ACCT}:pg:default.mysql8.0", "allow", "복원이 요구하는 파라미터 그룹", {}),
    _case("W13", "rds:RestoreDBInstanceFromDBSnapshot", f"arn:aws:rds:{V03_REGION}:{ACCT}:og:default:mysql-8-0", "allow", "복원이 요구하는 옵션 그룹", {}),
    _case("W15", "rbin:ListRules", "*", "allow", "읽기: 휴지통 규칙(시드니 판 v03에 있던 문장 — 정리 점검이 부른다)", {}),
    _case("W14", "rds:DeleteDBInstance", DB + "sg-restore-0abc1234", "allow", "복원 확인 임시 DB만 삭제", TEMP_DB_RES),
    # 막혀야 할 것
    _case("X01", "rds:CreateDBSnapshot", DB + "prod-db", "deny", "env=test가 아닌 DB의 스냅샷", {"aws:ResourceTag/env": ["prod"]}),
    _case("X02", "rds:CreateDBSnapshot", DBSNAP + "sg-dbsnap-0abc1234", "deny", "스냅샷 객체에 env=prod 태그", ctx(SNAP_TAGS, **{"aws:RequestTag/env": ["prod"]})),
    _case("X03", "rds:CreateDBSnapshot", DBSNAP + "manual-1", "deny", "우리 이름(sg-dbsnap-*)이 아닌 스냅샷 이름", SNAP_TAGS),
    _case("X04", "rds:CreateDBSnapshot", DBSNAP + "sg-dbsnap-0abc1234", "deny", "허용 키 밖의 태그(purpose)", ctx(SNAP_TAGS, **{"aws:TagKeys": ["env", "purpose"]})),
    _case("X05", "rds:RestoreDBInstanceFromDBSnapshot", DB + "sg-restore-0abc1234", "deny", "임시 DB가 공개 접근 가능", ctx(TEMP_DB_TAGS, **{"rds:PubliclyAccessible": ["true"]})),
    _case("X06", "rds:RestoreDBInstanceFromDBSnapshot", DB + "sg-restore-0abc1234", "deny", "공개 접근 여부를 정하지 않은 복원(기본값에 맡기지 않는다)", {k: v for k, v in TEMP_DB_TAGS.items() if k != "rds:PubliclyAccessible"}),
    _case("X07", "rds:RestoreDBInstanceFromDBSnapshot", DB + "prod-copy", "deny", "임시 DB 이름 규칙(sg-restore-*) 밖", TEMP_DB_TAGS),
    _case("X08", "rds:RestoreDBInstanceFromDBSnapshot", DB + "sg-restore-0abc1234", "deny", "purpose=restore-check가 아닌 복원", ctx(TEMP_DB_TAGS, **{"aws:RequestTag/purpose": ["prod-data"]})),
    _case("X09", "rds:RestoreDBInstanceFromDBSnapshot", DBSNAP + "rds:prod-daily", "deny", "env=test 표시가 없는 스냅샷(운영 DB 스냅샷)으로 복원", {"aws:ResourceTag/env": ["prod"]}),
    _case("X10", "rds:DeleteDBInstance", DB + "prod-db", "deny", "복원 확인 임시 DB가 아닌 DB 삭제(명시 거부)", {"aws:ResourceTag/env": ["test"], "aws:ResourceTag/purpose": ["prod-data"]}),
    _case("X11", "rds:DeleteDBInstance", DB + "sg-restore-0abc1234", "deny", "임시 DB 이름이라도 태그가 다르면 삭제 불가", {"aws:ResourceTag/env": ["prod"], "aws:ResourceTag/purpose": ["restore-check"]}),
    _case("X12", "rds:DeleteDBInstance", DB + "app-db", "deny", "태그가 없는 DB 삭제", {}),
    _case("X13", "rds:DeleteDBSnapshot", DBSNAP + "sg-dbsnap-0abc1234", "deny", "DB 스냅샷 삭제(명시 거부)", TEST_RES),
    _case("X14", "rds:ModifyDBInstance", DB + "app-db", "deny", "DB 속성 변경(명시 거부)", TEST_RES),
    _case("X15", "rds:ModifyDBSnapshotAttribute", DBSNAP + "sg-dbsnap-0abc1234", "deny", "스냅샷 공유 변경(명시 거부)", TEST_RES),
    _case("X16", "rds:RemoveTagsFromResource", DB + "app-db", "deny", "태그 제거(명시 거부)", TEST_RES),
    _case("X17", "rds:CreateDBInstance", DB + "new-db", "deny", "DB 생성(이 정책은 열지 않는다 — 시작 흐름의 몫)", ctx(REQ)),
    _case("X18", "rds:AddTagsToResource", DB + "prod-db", "deny", "운영 DB에 env=test 붙이기(표시 위조)", {"aws:ResourceTag/env": ["prod"], "aws:TagKeys": ["env"], "aws:RequestTag/env": ["test"]}),
    _case("X19", "rds:AddTagsToResource", DB + "app-db", "deny", "env=test DB라도 정리 표시 키 밖의 태그(env 바꾸기)", ctx(TEST_RES, **{"aws:TagKeys": ["env"]})),
    _case("X20", "rds:RestoreDBInstanceToPointInTime", DB + "sg-restore-0abc1234", "deny", "시점 복원은 열지 않는다", TEMP_DB_TAGS),
    # 자동 리뷰 #76(위험도 상): 기존 스냅샷·DB의 env 재분류(표시 위조)로 복원·삭제 제한을 우회하지 못한다
    _case("X21", "rds:AddTagsToResource", DBSNAP + "sg-dbsnap-0abc1234", "deny", "이미 env=prod 태그가 있는 스냅샷에 env=test를 덮어쓰기(운영 스냅샷 재분류)", ctx(SNAP_TAGS, **{"aws:ResourceTag/env": ["prod"]})),
    _case("X22", "rds:AddTagsToResource", DB + "sg-restore-0abc1234", "deny", "이미 env=prod 태그가 있는 DB에 임시 DB 표시(env=test·purpose=restore-check)를 붙이기 — 삭제 허용문을 여는 위조", ctx(TEMP_DB_ADD_TAGS, **{"aws:ResourceTag/env": ["prod"]})),
    _case("X23", "rds:AddTagsToResource", DBSNAP + "manual-1", "deny", "우리 이름(sg-dbsnap-*)이 아닌 스냅샷에 env=test 붙이기", SNAP_TAGS),
    _case("X24", "rds:AddTagsToResource", DBSNAP + "sg-dbsnap-0abc1234", "deny", "스냅샷에 env=test 외의 값(prod)을 붙이기", ctx(SNAP_TAGS, **{"aws:RequestTag/env": ["prod"]})),
    # 알려진 잔여 위험(허용으로 남는 것을 숨기지 않는다): env 태그가 아예 없는 기존 sg-dbsnap-* 스냅샷은 새 자원과 구별할 수 없어 재분류할 수 있다 → 이 이름공간은 이 도구 전용이어야 한다(운영 전제, 문서 3절)
    _case("K01", "rds:AddTagsToResource", DBSNAP + "sg-dbsnap-0abc1234", "allow", "⚠️ 알려진 잔여 위험: env 태그가 없는 기존 sg-dbsnap-????????(접두어+8자) 스냅샷(새 자원과 구별 불가) — 이름공간 전용 전제로 막는다", SNAP_TAGS),
    # 같은 틈의 이어지는 경로(자동 리뷰 #76 2차): 태그 없는 sg-restore-????????(접두어+8자) DB에 임시 DB 표시를 붙인 **뒤** 삭제 — 두 요청이 각각 허용된다. IAM은 "만들면서 주는 태그"와
    # "나중에 붙이는 태그"를 구별하지 못한다(둘 다 같은 동작, 아직 env가 없는 자원) → 만들면서 태그를 주려면 이 동작이 필요하다(실제 AWS 확인 ⬜). 그래서 이름공간 전용 전제 + 적용 전 점검(태그 없는 자원 없음)로 막는다
    _case("K02a", "rds:AddTagsToResource", DB + "sg-restore-legacy01", "allow", "⚠️ 알려진 잔여 위험(1/2): env 태그가 없는 기존 sg-restore-????????(접두어+8자) DB에 임시 DB 표시를 붙임", TEMP_DB_ADD_TAGS),
    _case("K02b", "rds:DeleteDBInstance", DB + "sg-restore-legacy01", "allow", "⚠️ 알려진 잔여 위험(2/2): 위에서 표시가 붙은 뒤에는 삭제가 허용된다(K02a와 이어진 경로)", TEMP_DB_RES),
    # 이름 패턴을 접두어+8자(`????????`, 어댑터의 `sg-restore-<hex8>`·`sg-dbsnap-<hex8>`)로 좁혀 **우연히 겹치는 이름은 열리지 않는다**
    _case("X25", "rds:DeleteDBInstance", DB + "sg-restore-check-db-0123456789ab", "deny", "프로젝트 DB 이름(sg-{프로젝트}-db-…)이 sg-restore-로 시작해도 8자 형식이 아니면 삭제 허용문에 걸리지 않는다", TEMP_DB_RES),
    _case("X26", "rds:AddTagsToResource", DB + "sg-restore-check-db-0123456789ab", "deny", "같은 이름에 임시 DB 표시를 붙이는 것도 허용문에 걸리지 않는다", TEMP_DB_ADD_TAGS),
    _case("X27", "rds:AddTagsToResource", DBSNAP + "sg-dbsnap-manual-backup", "deny", "sg-dbsnap-로 시작하지만 8자 형식이 아닌 스냅샷에는 표시를 붙일 수 없다", SNAP_TAGS),
]


# ---------- 정리용 v05(서버 삭제 초안, D-099 3-B): v04 위에서 달라지는 것만 ----------
# v05는 v04에서 ① 명시 거부 한 문장의 `ec2:TerminateInstances`를 빼 `env=test` 서버만 지우게 열고(조건부 허용 + 범위 밖 명시 거부) ② 보호 설정·규칙 범위·보안 그룹 읽기를 더하고
# ③ 멈춘 서버의 백업 증명 태그 키(`cpc-source-instance`·`cpc-source-started-at`)를 스냅샷 생성에 허용한다. 서버가 **멈춰 있는지**는 IAM 조건으로 걸 수 없어(조건 키 없음 ⚠️ — 공식 참조 표에서 찾지 못함)
# 정책은 범위만 맡고 상태는 삭제 게이트가 강제한다. 보호를 켜고 푸는 `ModifyInstanceAttribute`·단독 볼륨 삭제·스냅샷 삭제는 그대로 막힌다.
# 이 사례표는 **로컬 판정기 기준**이다 — 정식 합격은 소유자 자격의 정책 시뮬레이터이고 아직 돌리지 않았다 ⬜(실행기의 `--set v05`는 정책이 고정된 뒤 붙인다).
V05_PROOF_SNAPSHOT = {"aws:RequestTag/env": ["test"], "aws:TagKeys": ["env", "cleanup-request-id", "cpc-source-instance", "cpc-source-started-at"]}
V05_OTHER_REGION_INST = f"arn:aws:ec2:us-east-1:{ACCT}:instance/i-0123456789abcdef0"
V05_HOME_TEST = {"aws:ResourceTag/env": ["test"], "aws:RequestedRegion": [V03_REGION]}   # 종료 사례는 요청 리전을 서울로 명시한다(판정기의 기본 요청 리전은 시드니)

V05_CASES: list[Case] = [
    # 허용돼야 할 것
    _case("Y01", "ec2:TerminateInstances", V_INST, "allow", "env=test 서버 종료 — 정책은 범위만 본다(멈춘 상태·승인·백업은 게이트가 강제)", V05_HOME_TEST),
    _case("Y02", "ec2:DescribeInstanceAttribute", "*", "allow", "읽기: 종료·중지 보호 설정(D-099 3번)", {}),
    _case("Y03", "rbin:GetRule", "*", "allow", "읽기: Recycle Bin 규칙의 적용 범위·상태(D-099 ⑤)", {}),
    _case("Y04", "ec2:DescribeSecurityGroups", "*", "allow", "읽기: 보안 그룹 인바운드(중지 직전 재확인)", {}),
    _case("Y05", "ec2:CreateSnapshot", V_SNAP, "allow", "멈춘 서버의 백업: 증명 태그 두 키를 포함한 스냅샷 객체(D-099 ④)", V05_PROOF_SNAPSHOT),
    _case("Y06", "ec2:CreateSnapshot", V_SNAP, "allow", "증명 태그 없는 백업(v04에서 되던 것)", {"aws:RequestTag/env": ["test"], "aws:TagKeys": ["env", "cleanup-request-id", "purpose"]}),
    _case("Y07", "ec2:StopInstances", V_INST, "allow", "env=test 서버 중지(v04에서 되던 것)", {"aws:ResourceTag/env": ["test"]}),
    # 막혀야 할 것: 서버 종료의 범위
    _case("Y10", "ec2:TerminateInstances", V_INST, "deny", "env=prod 서버 종료", {**V05_HOME_TEST, "aws:ResourceTag/env": ["prod"]}),
    _case("Y11", "ec2:TerminateInstances", V_INST, "deny", "태그가 없는 서버 종료(부정 거부는 키가 없어도 걸린다)", {"aws:RequestedRegion": [V03_REGION]}),
    _case("Y12", "ec2:TerminateInstances", V05_OTHER_REGION_INST, "deny", "다른 리전의 env=test 서버 종료 — 요청 리전이 서울이 아니면 명시 거부", {"aws:ResourceTag/env": ["test"], "aws:RequestedRegion": ["us-east-1"]}),
    # 막혀야 할 것: 열지 않은 것
    _case("Y20", "ec2:ModifyInstanceAttribute", V_INST, "deny", "보호를 켜지도 풀지도 않는다(명시 거부 유지)", {"aws:ResourceTag/env": ["test"]}),
    _case("Y21", "ec2:DeleteVolume", V_VOL, "deny", "단독 볼륨 삭제는 열지 않았다(복원 검사 임시 볼륨만)", {"aws:ResourceTag/env": ["test"]}),
    _case("Y22", "ec2:DeleteSnapshot", V_SNAP, "deny", "스냅샷 삭제(명시 거부 유지)", {}),
    _case("Y23", "ec2:RunInstances", V_INST, "deny", "서버 생성(명시 거부 유지)", {}),
    # 막혀야 할 것: 증명 태그 열기의 범위
    _case("Y30", "ec2:CreateSnapshot", V_SNAP, "deny", "허용 목록에 없는 태그 키가 섞인 스냅샷", {"aws:RequestTag/env": ["test"], "aws:TagKeys": ["env", "cpc-source-instance", "owner-note"]}),
    _case("Y31", "ec2:CreateSnapshot", V_SNAP, "deny", "증명 태그가 있어도 env=test가 아닌 스냅샷", {**V05_PROOF_SNAPSHOT, "aws:RequestTag/env": ["prod"]}),
]


# ---------- 시작용 정책 v03: 실행별 세션 태그(`provision-id`)로 종료·삭제 범위를 이번 실행으로 제한 (#64 후속, 자동 리뷰) ----------
# v02는 "env=test·created-by=agent"인 자원이면 어느 실행의 것이든 종료·삭제할 수 있었다. v03은 **역할을 맡을 때 세션 태그 `provision-id`(승인한 계획 ID)를 붙이게** 하고,
# 종료·삭제·보안 그룹 규칙 변경·정책 분리를 `자원의 provision-id 태그 == 세션 태그`일 때만 허용한다(세션 태그가 없으면 명시 거부). 사례표는 v02 표(`CASES`)를 그대로 두고 **이번 실행의 자원임을 상황에 더한 것**
# + 다른 실행·세션 태그 없음·자원 태그 없음 사례를 보탠다. 한계: 인스턴스 프로파일은 자원 태그 조건이 아니라 이름 모양으로만 제한된다(이 문에 넣지 않았다).
RUN_GUARDED = ("ec2:TerminateInstances", "ec2:DeleteVolume", "ec2:DeleteSecurityGroup", "ec2:RevokeSecurityGroupEgress", "ec2:AuthorizeSecurityGroupEgress", "iam:DeleteRole", "iam:DetachRolePolicy",
              "iam:TagRole", "iam:AttachRolePolicy", "iam:RemoveRoleFromInstanceProfile", "iam:DeleteInstanceProfile", "iam:TagInstanceProfile")
RUN_ID = "plan-start-check-202611290000-aaaa1111"
OTHER_RUN_ID = "plan-start-check-202611290000-bbbb2222"
OWN_RUN = {"aws:PrincipalTag/provision-id": [RUN_ID], "aws:ResourceTag/provision-id": [RUN_ID]}


def _with_own_run(c: Case) -> Case:
    if c.expect == "allow" and c.action in RUN_GUARDED:
        return Case(c.id, c.action, c.resource, {**c.context, **OWN_RUN}, c.expect, c.note + " (이번 실행의 자원)")
    return c


_RUN_TARGETS = {"ec2:TerminateInstances": _arn("ec2", "instance"), "ec2:DeleteVolume": _arn("ec2", "volume"), "ec2:DeleteSecurityGroup": _arn("ec2", "security-group"),
                "ec2:RevokeSecurityGroupEgress": _arn("ec2", "security-group"), "ec2:AuthorizeSecurityGroupEgress": _arn("ec2", "security-group"),
                "iam:DeleteRole": ROLE, "iam:DetachRolePolicy": ROLE,
                "iam:TagRole": ROLE, "iam:AttachRolePolicy": ROLE,                 # 자동 리뷰 #78 2차: 다른 실행의 역할을 자기 값으로 다시 태그한 뒤 지우는 경로 차단
                "iam:RemoveRoleFromInstanceProfile": PROFILE, "iam:DeleteInstanceProfile": PROFILE, "iam:TagInstanceProfile": PROFILE}
_BASE_TAGS = {"aws:ResourceTag/env": ["test"], "aws:ResourceTag/created-by": ["agent"]}


def _run_cases() -> list[Case]:
    out: list[Case] = []
    for n, (action, res) in enumerate(_RUN_TARGETS.items(), 1):
        extra = {"iam:PolicyARN": [SSM_POLICY]} if action in ("iam:DetachRolePolicy", "iam:AttachRolePolicy") else {}
        if action in ("iam:TagRole", "iam:TagInstanceProfile"):
            extra = {"aws:RequestTag/env": ["test"], "aws:RequestTag/created-by": ["agent"]}
        out.append(_case(f"R{n:02d}a", action, res, "deny", "다른 실행(provision-id가 다른)의 자원 — 같은 env·created-by 태그여도 막는다",
                         ctx(_BASE_TAGS, extra, **{"aws:PrincipalTag/provision-id": [RUN_ID], "aws:ResourceTag/provision-id": [OTHER_RUN_ID]})))
        out.append(_case(f"R{n:02d}b", action, res, "deny", "세션 태그(provision-id) 없이 맡은 역할 — 같은 실행의 자원이어도 막는다(명시 거부)",
                         ctx(_BASE_TAGS, extra, **{"aws:ResourceTag/provision-id": [RUN_ID]})))
        out.append(_case(f"R{n:02d}c", action, res, "deny", "자원에 provision-id 태그가 없음(태그가 빠진 자원은 세션이 지우지 못한다 — 소유자가 직접)",
                         ctx(_BASE_TAGS, extra, **{"aws:PrincipalTag/provision-id": [RUN_ID]})))
        out.append(_case(f"R{n:02d}d", action, res, "allow", "이번 실행의 자원(세션 태그 == 자원 태그)",
                         ctx(_BASE_TAGS, extra, **OWN_RUN)))
    return out


def _retag_cases() -> list[Case]:
    """자동 리뷰 #78 2차: 세션 A가 B 실행의 역할을 **자기 실행 값으로 다시 태그**한 뒤(태그가 같아져) 정책 분리·삭제까지 하는 경로, 그리고 자기 자원에 **다른 실행 ID를 써 넣는** 경로."""
    req = {"aws:RequestTag/env": ["test"], "aws:RequestTag/created-by": ["agent"]}
    return [
        _case("T01", "iam:TagRole", ROLE, "deny", "다른 실행(B)의 역할을 자기 실행(A) 값으로 다시 태그(요청 provision-id=A) — 재태그 뒤 삭제를 여는 위조",
              ctx(_BASE_TAGS, req, **{"aws:PrincipalTag/provision-id": [RUN_ID], "aws:ResourceTag/provision-id": [OTHER_RUN_ID], "aws:RequestTag/provision-id": [RUN_ID]})),
        _case("T02", "iam:TagRole", ROLE, "deny", "자기 실행(A)의 역할에 **다른 실행 ID(B)**를 써 넣기",
              ctx(_BASE_TAGS, req, **{"aws:PrincipalTag/provision-id": [RUN_ID], "aws:ResourceTag/provision-id": [RUN_ID], "aws:RequestTag/provision-id": [OTHER_RUN_ID]})),
        _case("T03", "iam:TagRole", ROLE, "allow", "자기 실행(A)의 역할에 자기 실행 ID(A)로 태그",
              ctx(_BASE_TAGS, req, **{"aws:PrincipalTag/provision-id": [RUN_ID], "aws:ResourceTag/provision-id": [RUN_ID], "aws:RequestTag/provision-id": [RUN_ID]})),
        _case("T08", "iam:TagInstanceProfile", PROFILE, "deny", "다른 실행(B)의 프로파일을 자기 실행(A) 값으로 다시 태그(요청 provision-id=A) — 재태그 뒤 역할 제거·삭제를 여는 위조(자동 리뷰 #78 3차)",
              ctx(req, **{"aws:PrincipalTag/provision-id": [RUN_ID], "aws:ResourceTag/provision-id": [OTHER_RUN_ID], "aws:RequestTag/provision-id": [RUN_ID]})),
        _case("T04", "iam:TagInstanceProfile", PROFILE, "deny", "자기 실행(A)의 프로파일에 다른 실행 ID(B)를 써 넣기",
              ctx(**{"aws:PrincipalTag/provision-id": [RUN_ID], "aws:ResourceTag/provision-id": [RUN_ID], "aws:RequestTag/provision-id": [OTHER_RUN_ID]})),
        _case("T05", "ec2:CreateTags", _arn("ec2", "instance"), "deny", "생성 시 태그에 다른 실행 ID(B)를 써 넣기(세션은 A)",
              ctx({"ec2:CreateAction": ["RunInstances"]}, **{"aws:PrincipalTag/provision-id": [RUN_ID], "aws:RequestTag/provision-id": [OTHER_RUN_ID]})),
        _case("T06", "ec2:CreateTags", _arn("ec2", "instance"), "allow", "생성 시 태그에 자기 실행 ID(A)",
              ctx({"ec2:CreateAction": ["RunInstances"]}, **{"aws:PrincipalTag/provision-id": [RUN_ID], "aws:RequestTag/provision-id": [RUN_ID]})),
        _case("T07", "iam:DetachRolePolicy", ROLE, "deny", "T01의 재태그가 막혔으므로 다른 실행의 역할에서 정책을 분리하지 못한다",
              ctx(_BASE_TAGS, {"iam:PolicyARN": [SSM_POLICY]}, **{"aws:PrincipalTag/provision-id": [RUN_ID], "aws:ResourceTag/provision-id": [OTHER_RUN_ID]})),
    ]


START_V03_CASES: list[Case] = [*(_with_own_run(c) for c in CASES), *_run_cases(), *_retag_cases()]
