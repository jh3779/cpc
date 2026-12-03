"""시작용 권한 묶음 CloudFormation 템플릿 생성기 — 저장소의 정책 JSON 3개에서 템플릿 한 장을 만든다.

사용자가 자기 계정 콘솔에서 이 템플릿으로 스택을 만들면 가이드 2-1·2-2·2-3(경계 정책·시작용 역할·테스터 권한)이 한 번에 끝난다.
**이 도구도 에이전트도 사용자의 관리자 자격을 받지 않는다** — 스택 생성은 사용자가 콘솔에서 직접 승인한다(CAPABILITY_NAMED_IAM 체크).

정책 본문을 템플릿에 손으로 복사하지 않는 이유: 정책(v03 등)이 바뀔 때 템플릿이 조용히 낡는 것을 막는다.
`--check`가 템플릿 파일과 정책 JSON의 불일치를 잡고(시험 `test_cfn_start_template.py`도 같은 검사를 한다), `--write`가 다시 만든다.

실행(저장소 루트 어디서나):
    python3 code/server_guard/scripts/build_cfn_start_template.py --write   # 정책 JSON이 바뀐 뒤 템플릿을 다시 만든다
    python3 code/server_guard/scripts/build_cfn_start_template.py --check   # 파일이 최신인지 확인(다르면 종료 코드 1)

안 하는 것: AWS 호출(`validate-template` 포함). 템플릿을 AWS가 받아들이는지는 이 도구로 알 수 없다 ⬜.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[3]
POLICY_DIR = REPO / "docs" / "02_technical-design" / "policies"
TRUST_FILE = "IAM신뢰정책-시작용-v02.json"
INLINE_FILE = "IAM정책-시작용-v03.json"
BOUNDARY_FILE = "IAM정책-시작용-경계-v01.json"
OUT_FILE = POLICY_DIR / "CFN템플릿-시작용-v01.json"
GUIDE = "docs/05_execution/guides/시작-시험-실행-가이드-20261127.md"

ROLE_NAME = "sg-start-test"                 # aws_session.APPROVED_START_ROLE_NAME과 같아야 한다(시험이 대조)
BOUNDARY_NAME = "sg-start-boundary"         # 정책 v03이 이 이름의 경계만 허용한다
INLINE_POLICY_NAME = "sg-start-v03"         # l2_start_policy_check.START_POLICY_NAME과 같아야 한다(시험이 대조)
TESTER_USER = "sg-tester"                   # 승인된 계약: 신뢰 정책 원본·가이드(MFA·프로파일)가 이 이름으로 고정이다 — **입력(매개변수)으로 받지 않는다**(자동 리뷰 #118 지적 1)
PRINCIPAL_PLACEHOLDER = f"arn:aws:iam::<ACCT>:user/{TESTER_USER}"
PRINCIPAL_SUB = f"arn:aws:iam::${{AWS::AccountId}}:user/{TESTER_USER}"
CONTEXT = "com.aws.cloudformation.Context"


def _load(name: str) -> dict[str, Any]:
    return json.loads((POLICY_DIR / name).read_text(encoding="utf-8"))


def _substitute_principal(node: Any) -> Any:
    """신뢰 정책의 `<ACCT>` 자리 표시 주체를 템플릿 변수로 바꾼다. 그 밖의 `<ACCT>`가 남으면 멈춘다(모르는 자리를 추측해 채우지 않는다)."""
    if isinstance(node, dict):
        return {k: _substitute_principal(v) for k, v in node.items()}
    if isinstance(node, list):
        return [_substitute_principal(v) for v in node]
    if node == PRINCIPAL_PLACEHOLDER:
        return {"Fn::Sub": PRINCIPAL_SUB}
    return node


def build() -> dict[str, Any]:
    trust = _substitute_principal(_load(TRUST_FILE))
    if "<ACCT>" in json.dumps(trust, ensure_ascii=False):
        raise ValueError("신뢰 정책에 처리하지 못한 <ACCT> 자리 표시가 남아 있다 — 생성기를 먼저 고친다")
    inline, boundary = _load(INLINE_FILE), _load(BOUNDARY_FILE)
    if "<ACCT>" in json.dumps(inline, ensure_ascii=False) or "<ACCT>" in json.dumps(boundary, ensure_ascii=False):
        raise ValueError("권한·경계 정책에 <ACCT> 자리 표시가 있다 — 템플릿이 계정 번호를 채우는 방식을 먼저 정한다")
    role_arn = {"Fn::GetAtt": ["StartRole", "Arn"]}
    return {
        "AWSTemplateFormatVersion": "2010-09-09",
        "Description": "server-guard 시작용 권한 묶음 — 경계 정책·시작용 역할(MFA 필수)·테스터 사용자 권한. 정책 본문은 저장소 정책 JSON과 같다.",
        "Metadata": {CONTEXT: {
            "arch": "경계 정책 1 + 시작용 역할 1(인라인 정책) + 테스터 사용자 권한 1. 도구는 이 역할을 MFA로 맡아 접속용 자원만 만든다",
            "must": [
                "정책 본문 = 저장소 정책 JSON(생성기가 복사) — 이 파일을 직접 고치지 말고 정책 JSON을 고친 뒤 --write",
                "고정 이름(sg-start-test·sg-start-boundary·sg-start-v03)은 정책·코드가 참조 — 바꾸지 말 것(계정당 스택 1개)",
                "테스터 사용자 sg-tester는 승인된 계약으로 고정(입력으로 받지 않는다) — 스택 생성 전에 이미 있어야 함(신뢰 정책이 사용자 ARN을 검사), MFA 장치 등록은 사람이 한다",
                "IAM 자원의 Description은 라틴 문자만(한글이면 스택 생성이 실패한다) — cfn-lint 시험이 잡는다",
            ],
            "ref": [GUIDE, f"docs/02_technical-design/policies/{TRUST_FILE}", f"docs/02_technical-design/policies/{INLINE_FILE}",
                    f"docs/02_technical-design/policies/{BOUNDARY_FILE}", "code/server_guard/scripts/build_cfn_start_template.py"],
        }},
        "Resources": {
            "StartBoundaryPolicy": {
                "Type": "AWS::IAM::ManagedPolicy",
                "Metadata": {CONTEXT: {
                    "why": "접속용 역할(도구가 만드는 EC2용 역할)이 가질 수 있는 최대 권한 — SSM 코어만",
                    "must": ["AmazonSSMManagedInstanceCore 현재 내용과 대조 ⬜(저장소 사본, 가이드 2-1)", "이름 sg-start-boundary 고정(정책 v03이 이 경계만 허용)"],
                }},
                "Properties": {
                    "ManagedPolicyName": BOUNDARY_NAME,
                    "Description": "server-guard start access-role permissions boundary (SSM core only)",       # IAM은 라틴 문자만 받는다(한글이면 스택 생성 실패, cfn-lint E3031)
                    "PolicyDocument": boundary,
                },
            },
            "StartRole": {
                "Type": "AWS::IAM::Role",
                "Metadata": {CONTEXT: {
                    "why": "도구가 MFA로 맡는 시작용 역할 — 접속용 자원(서버·보안 그룹·역할·프로파일)을 자기 실행 ID 태그로만 만들고 지운다",
                    "must": [
                        "신뢰 = 테스터 사용자 + MFA 1시간 이내 + 세션 태그 provision-id만",
                        "인라인 정책 이름 sg-start-v03 고정(점검 도구가 이 이름으로 읽는다)",
                        "다른 인라인·관리형 정책을 붙이지 말 것(점검이 '다름'으로 판정해 6단계가 닫힌다)",
                    ],
                }},
                "Properties": {
                    "RoleName": ROLE_NAME,
                    "Description": "server-guard start role (MFA required)",                               # IAM은 라틴 문자만 받는다(한글이면 스택 생성 실패, cfn-lint E3031)
                    "MaxSessionDuration": 3600,
                    "AssumeRolePolicyDocument": trust,
                    "Policies": [{"PolicyName": INLINE_POLICY_NAME, "PolicyDocument": inline}],
                },
            },
            "TesterPermissions": {
                "Type": "AWS::IAM::ManagedPolicy",
                "Metadata": {CONTEXT: {
                    "why": "테스터 사용자가 역할을 맡고 점검 CLI(정책 동일성·시뮬레이터)를 돌리는 데 필요한 권한(가이드 2-3). 사용자에게 직접 붙이는 인라인 정책(AWS::IAM::Policy)이 아니라 관리형 정책으로 만든다 — 인라인은 같은 이름이 있으면 덮어쓰고 스택 삭제 때 지워진다(자동 리뷰 #118)",
                    "must": ["쓰기 권한을 넣지 말 것(읽기·시뮬레이션·역할 맡기뿐)", "iam:SimulateCustomPolicy만 Resource * — 자원 수준 제한이 불가능한 동작",
                             "AWS::IAM::Policy(인라인)로 되돌리지 말 것 — 기존 사용자 정책을 조용히 덮어쓸 수 있다(시험이 잡는다)"],
                }},
                "Properties": {
                    "ManagedPolicyName": "sg-start-tester",
                    "Description": "server-guard start tester permissions (assume role, read applied policy, simulate)",       # IAM은 라틴 문자만 받는다(cfn-lint E3031)
                    "Users": [TESTER_USER],
                    "PolicyDocument": {"Version": "2012-10-17", "Statement": [
                        {"Sid": "AssumeStartRole", "Effect": "Allow", "Action": "sts:AssumeRole", "Resource": role_arn},
                        {"Sid": "SimulateForPolicyCheck", "Effect": "Allow", "Action": "iam:SimulateCustomPolicy", "Resource": "*"},
                        {"Sid": "ReadAppliedStartPolicy", "Effect": "Allow",
                         "Action": ["iam:GetRolePolicy", "iam:ListRolePolicies", "iam:ListAttachedRolePolicies"], "Resource": role_arn},
                    ]},
                },
            },
        },
        "Outputs": {
            "StartRoleArn": {"Description": "로컬 설정 SERVER_GUARD_START_ROLE_ARN 값(가이드 3절)", "Value": role_arn},
            "StartBoundaryArn": {"Description": "로컬 설정 SERVER_GUARD_START_BOUNDARY_ARN 값(가이드 3절)", "Value": {"Ref": "StartBoundaryPolicy"}},
        },
    }


def render() -> str:
    return json.dumps(build(), ensure_ascii=False, indent=2) + "\n"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="시작용 권한 묶음 CloudFormation 템플릿 생성기(AWS를 호출하지 않는다)")
    mode = ap.add_mutually_exclusive_group(required=True)
    mode.add_argument("--write", action="store_true", help="템플릿 파일을 다시 만든다")
    mode.add_argument("--check", action="store_true", help="템플릿 파일이 정책 JSON과 같은지 확인한다(다르면 종료 코드 1)")
    args = ap.parse_args(argv)
    text = render()
    if args.write:
        OUT_FILE.write_text(text, encoding="utf-8")
        print(f"썼다: {OUT_FILE.relative_to(REPO)} ({len(text.encode('utf-8'))} bytes)")
        return 0
    current = OUT_FILE.read_text(encoding="utf-8") if OUT_FILE.exists() else None
    if current != text:
        print("템플릿이 정책 JSON과 다르다 — `--write`로 다시 만든다", file=sys.stderr)
        return 1
    print("최신이다")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
