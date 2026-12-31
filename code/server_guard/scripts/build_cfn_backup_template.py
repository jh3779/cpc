"""기관 백업 템플릿 생성기(선택 스택, D-149·백업 설계 5-5) — 백업 역할, 검사 역할, 검사용 임시 서버를 둘 닫힌 네트워크.

기관 설정 템플릿과 따로 둔다. 이 스택이 없는 기관에서는 디스크 삭제가 지금처럼 보류된다.
정책 본문의 원본은 `policies/IAM정책-기관백업-*.json`, 신뢰 정책의 원본은 `IAM신뢰정책-기관백업-v01.json`이다. 입력값은 기관 설정 템플릿과 같은 것을 쓴다.

    python3 code/server_guard/scripts/build_cfn_backup_template.py --write   # 정책 JSON을 고친 뒤
    python3 code/server_guard/scripts/build_cfn_backup_template.py --check   # 파일이 최신이 아니면 종료 코드 1

AWS를 부르지 않는다. AWS가 이 템플릿을 받아들이는지는 확인하지 않았다 ⬜."""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
import build_cfn_start_template as org  # noqa: E402

VERSION = "org-backup-v01"
OUT_FILE = org.POLICY_DIR / "CFN템플릿-기관백업-v01.json"
DESIGN = "docs/02_technical-design/백업-잠금-삭제상한-복원검사-설계-20261228.md"
TRUST = "IAM신뢰정책-기관백업-v01.json"
POLICIES = {"BackupRole": "IAM정책-기관백업-백업-v01.json", "CheckRole": "IAM정책-기관백업-검사-v01.json"}
_PLACEHOLDER = re.compile(r"\$\{(TagPrefix|AWS::AccountId|CheckerSubnet|CheckerSecurityGroup)\}")
_UNKNOWN = re.compile(r"\$\{(?!aws:)[^}]*\}")


def _policy(name: str) -> dict[str, Any]:
    """정책 JSON을 `Fn::Join`으로 바꾼다. 조건 키와 IAM 변수 안에도 입력값이 들어가 `Fn::Sub`로는 쓸 수 없다."""
    text = json.dumps(json.loads((org.POLICY_DIR / name).read_text(encoding="utf-8")), ensure_ascii=False, separators=(",", ":"))
    if _UNKNOWN.search(_PLACEHOLDER.sub("", text)):
        raise ValueError(f"{name}: 알려지지 않은 자리표시가 있다")
    parts = _PLACEHOLDER.split(text)                            # 홀수 번째가 자리표시 이름이다
    return {"Fn::Join": ["", [{"Ref": p} if i % 2 else p for i, p in enumerate(parts) if p]]}


def _role(rid: str, name: str, description: str, why: str) -> dict[str, Any]:
    return {
        "Type": "AWS::IAM::Role",
        "Metadata": {org.CONTEXT: {"why": why, "must": [f"정책 본문 = {POLICIES[rid]} — 정책 JSON을 고친 뒤 생성기로 다시 만든다", "다른 정책을 붙이지 말 것"]}},
        "Properties": {
            "RoleName": {"Fn::Sub": "${TagPrefix}" + name}, "Description": description, "MaxSessionDuration": 3600,
            "AssumeRolePolicyDocument": org._org_document(TRUST),
            "Policies": [{"PolicyName": f"org-{name}-v01", "PolicyDocument": _policy(POLICIES[rid])}],
            "Tags": _tags(),
        },
    }


def _tags(name: str | None = None) -> list[dict[str, Any]]:
    named = [{"Key": "Name", "Value": {"Fn::Sub": "${TagPrefix}" + name}}] if name else []
    return named + [{"Key": {"Fn::Sub": "${TagPrefix}template-version"}, "Value": VERSION}]


def build() -> dict[str, Any]:
    params = org.build_org()["Parameters"]
    return {
        "AWSTemplateFormatVersion": "2010-09-09",
        "Description": f"CPC 기관 백업 템플릿({VERSION}, 선택) — 백업 역할, 검사 역할, 검사용 닫힌 네트워크. 기관 설정 템플릿을 먼저 만든다.",
        "Metadata": {org.CONTEXT: {
            "arch": "역할 2개(서비스 브로커가 External ID와 계획·소유자 세션 태그로 맡음) + 인터넷 연결이 없는 VPC·서브넷·보안 그룹 1개씩. 기관 관리자가 자기 콘솔에서 승인한다(CAPABILITY_NAMED_IAM)",
            "must": ["입력값은 기관 설정 스택과 같아야 한다", "인터넷 게이트웨이·NAT·VPC 엔드포인트를 붙이지 말 것 — 검사 서버는 내용을 믿을 수 없는 디스크를 연다",
                     "AWS가 받아들이는지 확인하지 않았다 — 실제 배포 전 승인된 시험이 필요하다"],
            "ref": [DESIGN, *(f"docs/02_technical-design/policies/{f}" for f in (*POLICIES.values(), TRUST)), "code/server_guard/scripts/build_cfn_backup_template.py"],
        }},
        "Parameters": {k: params[k] for k in ("ExternalId", "TagPrefix", "BrokerPrincipalArn")},
        "Resources": {
            "CheckerVpc": {"Type": "AWS::EC2::VPC", "Metadata": {org.CONTEXT: {
                "why": "검사 서버를 기관의 다른 서버와 떼어 놓는다. 인터넷·DNS로 나갈 길이 없다", "must": ["게이트웨이·피어링·엔드포인트를 붙이지 말 것"]}}, "Properties": {
                "CidrBlock": "10.255.255.0/28", "EnableDnsSupport": False, "EnableDnsHostnames": False, "Tags": _tags("checker")}},
            "CheckerSubnet": {"Type": "AWS::EC2::Subnet", "Metadata": {org.CONTEXT: {"why": "검사 서버를 두는 유일한 서브넷 — 검사 역할은 여기에만 서버를 만들 수 있다"}}, "Properties": {
                "VpcId": {"Ref": "CheckerVpc"}, "CidrBlock": "10.255.255.0/28", "MapPublicIpOnLaunch": False, "Tags": _tags("checker")}},
            "CheckerSecurityGroup": {
                "Type": "AWS::EC2::SecurityGroup",
                "Metadata": {org.CONTEXT: {"why": "나가는 규칙을 비우면 AWS가 「모두 허용」을 남긴다. 자기 자신으로만 가는 규칙 하나로 그 기본 규칙을 없앤다", "must": ["규칙을 더하지 말 것 — 더하면 검사가 시작되지 않는다"]}},
                "Properties": {"GroupDescription": "CPC restore checker (no traffic)", "VpcId": {"Ref": "CheckerVpc"},
                               "SecurityGroupEgress": [{"IpProtocol": "-1", "CidrIp": "127.0.0.1/32"}], "Tags": _tags("checker")}},
            "BackupRole": _role("BackupRole", "backup", "CPC backup role (create and lock snapshots only)", "원본을 지우기 전에 백업을 만들고 잠그는 역할 — 지우기와 잠금 해제는 못 한다(D-149 ①)"),
            "CheckRole": _role("CheckRole", "check", "CPC check role (read a backup copy, compare, bring back)",
                               "백업을 임시 서버에서 읽고, 삭제 직전에 원본과 비교하고, 필요하면 휴지통에서 되살리는 역할 — 원본을 붙이거나 지우지 못한다(D-149 ④·⑥)"),
        },
        "Outputs": {
            "BackupRoleArn": {"Description": "백업 역할 ARN", "Value": {"Fn::GetAtt": ["BackupRole", "Arn"]}},
            "CheckRoleArn": {"Description": "검사 역할 ARN", "Value": {"Fn::GetAtt": ["CheckRole", "Arn"]}},
            "CheckerSubnetId": {"Description": "검사 서버를 둘 서브넷", "Value": {"Ref": "CheckerSubnet"}},
            "CheckerSecurityGroupId": {"Description": "검사 서버의 보안 그룹", "Value": {"Ref": "CheckerSecurityGroup"}},
            "TemplateVersion": {"Description": "이 템플릿의 버전", "Value": VERSION},
        },
    }


def render() -> str:
    return json.dumps(build(), ensure_ascii=False, indent=1) + "\n"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="기관 백업 템플릿 생성기")
    mode = ap.add_mutually_exclusive_group(required=True)
    mode.add_argument("--write", action="store_true")
    mode.add_argument("--check", action="store_true")
    if ap.parse_args(argv).write:
        OUT_FILE.write_text(render(), encoding="utf-8")
        return 0
    same = OUT_FILE.exists() and OUT_FILE.read_text(encoding="utf-8") == render()
    print("최신" if same else "템플릿이 정책 JSON과 다르다 — --write로 다시 만든다")
    return 0 if same else 1


if __name__ == "__main__":
    raise SystemExit(main())
