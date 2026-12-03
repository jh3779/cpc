"""도구 비교 시험용 권한 묶음 CloudFormation 템플릿 생성기(D-081 초안) — 정책 JSON 2개에서 템플릿 한 장을 만든다.

소유자가 자기 계정 콘솔에서 이 템플릿으로 스택을 만들면 ① 비교용 역할 `sg-compare-test`(MFA 필수, 인라인 정책 `sg-compare-v01`)
② AWS Backup이 맡을 서비스 역할 `sg-compare-backup`(AWS 관리형 정책 2개) ③ 테스터 사용자 `sg-tester`가 비교용 역할을 맡을 권한이 한 번에 생긴다.
**이 도구도 에이전트도 소유자의 관리자 자격을 받지 않는다** — 스택 생성은 소유자가 콘솔에서 직접 승인한다(CAPABILITY_NAMED_IAM).

정책 본문을 템플릿에 손으로 복사하지 않는다(정책이 바뀔 때 템플릿이 조용히 낡는 것을 막는다): `--check`가 불일치를 잡고(시험 `test_compare_policy.py`도 같은 검사),
`--write`가 다시 만든다. 정책의 `<ACCT>`는 템플릿 변수 `${AWS::AccountId}`로 바뀐다(계정 번호는 저장소에 적지 않는다).

안 하는 것: AWS 호출(`validate-template` 포함). AWS가 이 템플릿·정책을 받아들이는지는 이 도구로 알 수 없다 ⬜ — 적용 전에 IAM 정책 시뮬레이터로 확인한다(가이드).
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[3]
POLICY_DIR = REPO / "docs" / "02_technical-design" / "policies"
TRUST_FILE = "IAM신뢰정책-비교시험-v01.json"
POLICY_FILE = "IAM정책-비교시험-v01.json"
OUT_FILE = POLICY_DIR / "CFN템플릿-비교시험-v01.json"
OUT_FILE_TEAM = POLICY_DIR / "CFN템플릿-비교시험-팀-v01.json"      # 팀(공유) 계정용: 남의 것을 지울 수 있는 권한을 뺀·좁힌 판
EXPLORER_INDEX_ACTIONS = ("resource-explorer-2:CreateIndex", "resource-explorer-2:DeleteIndex")
GUIDE = "docs/06_qa-release/도구-비교-시험-계획-20261203.md"

ROLE_NAME = "sg-compare-test"                # aws_session.APPROVED_COMPARE_ROLE_NAME과 같아야 한다(시험이 대조)
BACKUP_ROLE_NAME = "sg-compare-backup"       # 정책의 iam:PassRole이 이 이름 하나만 허용한다(시험이 대조)
INLINE_POLICY_NAME = "sg-compare-v01"
TESTER_USER = "sg-tester"                    # 승인된 계약: 입력으로 받지 않는다
CONTEXT = "com.aws.cloudformation.Context"
PLACEHOLDER = "<ACCT>"
ACCT_VAR = "${AWS::AccountId}"
BACKUP_MANAGED = ["arn:aws:iam::aws:policy/service-role/AWSBackupServiceRolePolicyForBackup",
                  "arn:aws:iam::aws:policy/service-role/AWSBackupServiceRolePolicyForRestores"]


def _load(name: str) -> dict[str, Any]:
    return json.loads((POLICY_DIR / name).read_text(encoding="utf-8"))


def substitute_account(node: Any) -> Any:
    """문자열 안의 `<ACCT>`를 템플릿 변수로 바꾼다(그 문자열은 `Fn::Sub`로 감싼다)."""
    if isinstance(node, dict):
        return {k: substitute_account(v) for k, v in node.items()}
    if isinstance(node, list):
        return [substitute_account(v) for v in node]
    if isinstance(node, str) and PLACEHOLDER in node:
        return {"Fn::Sub": node.replace(PLACEHOLDER, ACCT_VAR)}
    return node


def narrow_for_shared_account(policy: dict[str, Any]) -> dict[str, Any]:
    """팀(공유) 계정용으로 **빼거나 좁히기만** 한다: ① Resource Explorer 인덱스 만들기·지우기와 그 서비스 연결 역할을 뺀다(하네스도 팀 계정에서는 인덱스를 만들지 않는다)
    ② 보기는 이름 `sgcmp-`만 ③ AWS Backup 복구 지점 삭제는 태그 `purpose=tool-compare`가 있는 것만(태그가 복구 지점에 옮겨지지 않으면 삭제가 거부되어 남은 자원으로 보고된다 ⬜)."""
    out: list[dict[str, Any]] = []
    for stmt in policy["Statement"]:
        st = json.loads(json.dumps(stmt))
        sid = st["Sid"]
        if sid == "ResourceExplorerMayCreateItsOwnServiceLinkedRole":
            continue
        if sid == "ReadOnlyInRegion":                              # 검색은 보기 ARN 단위다 — 남의 보기를 검색하지 못하게 아래 `sgcmp-` 보기 문장으로 옮긴다
            st["Action"] = [a for a in st["Action"] if a != "resource-explorer-2:Search"]
        if sid == "ResourceExplorerIndexAndViewOfThisComparison":
            st["Sid"] = "ResourceExplorerViewsOfThisComparisonOnly"
            st["Action"] = [a for a in st["Action"] if a not in EXPLORER_INDEX_ACTIONS] + ["resource-explorer-2:Search"]
            st["Resource"] = ["arn:aws:resource-explorer-2:ap-southeast-2:<ACCT>:view/sgcmp-*/*"]
        if sid == "BackupAndRestoreJobsAndRecoveryPoints":
            st["Action"] = [a for a in st["Action"] if a != "backup:DeleteRecoveryPoint"]
            out.append(st)
            out.append({"Sid": "DeleteOnlyRecoveryPointsTaggedForThisComparison", "Effect": "Allow", "Action": "backup:DeleteRecoveryPoint",
                        "Resource": ["arn:aws:backup:ap-southeast-2:<ACCT>:recovery-point:*", "arn:aws:ec2:ap-southeast-2::snapshot/*"],
                        "Condition": {"StringEquals": {"aws:ResourceTag/purpose": "tool-compare", "aws:RequestedRegion": "ap-southeast-2"}}})
            continue
        out.append(st)
    return {**policy, "Statement": out}


def build(variant: str = "personal") -> dict[str, Any]:
    source = _load(POLICY_FILE)
    if variant == "team":
        source = narrow_for_shared_account(source)
    trust, policy = substitute_account(_load(TRUST_FILE)), substitute_account(source)
    for doc in (trust, policy):
        if PLACEHOLDER in json.dumps(doc, ensure_ascii=False):
            raise ValueError("처리하지 못한 <ACCT> 자리 표시가 남아 있다")
    compare_arn = {"Fn::GetAtt": ["CompareRole", "Arn"]}
    template = {
        "AWSTemplateFormatVersion": "2010-09-09",
        "Description": "server-guard tool comparison permissions - compare role (MFA required), AWS Backup service role, tester permission. Policy bodies equal the repository policy JSON.",
        "Metadata": {CONTEXT: {
            "arch": "비교용 역할 1(인라인 정책) + AWS Backup 서비스 역할 1 + 테스터 사용자 권한 1. 도구는 비교용 역할을 MFA로 맡아 이름 접두어 sgcmp·태그 purpose=tool-compare 자원만 만들고 지운다",
            "must": [
                "정책 본문 = 저장소 정책 JSON(생성기가 복사) — 이 파일을 직접 고치지 말고 정책 JSON을 고친 뒤 --write",
                "고정 이름(sg-compare-test·sg-compare-backup·sg-compare-v01)은 코드·정책이 참조 — 바꾸지 말 것(계정당 스택 1개)",
                "테스터 사용자 sg-tester는 승인된 계약으로 고정 — 스택 생성 전에 이미 있어야 함, MFA 장치 등록은 사람이 한다",
                "IAM 자원의 Description은 라틴 문자만(한글이면 스택 생성이 실패한다) — cfn-lint 시험이 잡는다",
                "이 스택은 소유자가 비교 시험 범위를 결정 기록(D-081)으로 승인한 뒤에만 만든다. 시험이 끝나면 스택을 지운다(권한을 남기지 않는다)",
            ],
            "ref": [GUIDE, f"docs/02_technical-design/policies/{TRUST_FILE}", f"docs/02_technical-design/policies/{POLICY_FILE}",
                    "code/server_guard/scripts/build_cfn_compare_template.py"],
        }},
        "Resources": {
            "CompareRole": {
                "Type": "AWS::IAM::Role",
                "Metadata": {CONTEXT: {"why": "도구가 MFA로 맡는 비교용 역할", "must": ["신뢰 = 테스터 사용자 + MFA 1시간 이내", "인라인 정책 이름 sg-compare-v01 고정", "다른 정책을 붙이지 말 것"]}},
                "Properties": {
                    "RoleName": ROLE_NAME,
                    "Description": "server-guard tool comparison role (MFA required)",
                    "MaxSessionDuration": 3600,
                    "AssumeRolePolicyDocument": trust,
                    "Policies": [{"PolicyName": INLINE_POLICY_NAME, "PolicyDocument": policy}],
                },
            },
            "BackupServiceRole": {
                "Type": "AWS::IAM::Role",
                "Metadata": {CONTEXT: {"why": "AWS Backup이 백업·복원 작업에 쓰는 서비스 역할 — 비교용 역할은 이 역할 하나만 서비스에 넘길 수 있다(iam:PassRole)"}},
                "Properties": {
                    "RoleName": BACKUP_ROLE_NAME,
                    "Description": "server-guard tool comparison AWS Backup service role",
                    "AssumeRolePolicyDocument": {"Version": "2012-10-17", "Statement": [
                        {"Effect": "Allow", "Principal": {"Service": "backup.amazonaws.com"}, "Action": "sts:AssumeRole"}]},
                    "ManagedPolicyArns": BACKUP_MANAGED,
                },
            },
            "TesterMayAssumeCompareRole": {
                "Type": "AWS::IAM::ManagedPolicy",
                "Metadata": {CONTEXT: {"why": "테스터 사용자가 비교용 역할을 맡는 권한 — 관리형 정책(인라인은 같은 이름이 있으면 덮어쓴다)", "must": ["역할 맡기 외의 권한을 넣지 말 것"]}},
                "Properties": {
                    "ManagedPolicyName": "sg-compare-tester",
                    "Description": "server-guard tool comparison tester permission (assume compare role only)",
                    "Users": [TESTER_USER],
                    "PolicyDocument": {"Version": "2012-10-17", "Statement": [
                        {"Sid": "AssumeCompareRole", "Effect": "Allow", "Action": "sts:AssumeRole", "Resource": compare_arn}]},
                },
            },
        },
        "Outputs": {
            "CompareRoleArn": {"Description": "SERVER_GUARD_COMPARE_ROLE_ARN에 넣는 값", "Value": compare_arn},
            "BackupRoleArn": {"Description": "SERVER_GUARD_COMPARE_BACKUP_ROLE_ARN에 넣는 값", "Value": {"Fn::GetAtt": ["BackupServiceRole", "Arn"]}},
        },
    }


    if variant == "team":
        template["Metadata"][CONTEXT]["must"] = [m for m in template["Metadata"][CONTEXT]["must"] if "D-081" not in m] + [
            "팀(공유) 계정 전용 - D-086의 관리자 승인과 실행 상한이 승인 파일에 기록된 뒤에만 만든다. 시험이 끝나면 스택을 지운다"]
        template["Description"] = "server-guard tool comparison permissions for a shared account - narrowed (no Resource Explorer index changes, tagged recovery point deletes only)."
    return template


def render(variant: str = "personal") -> str:
    return json.dumps(build(variant), ensure_ascii=False, indent=2) + "\n"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--write", action="store_true")
    g.add_argument("--check", action="store_true")
    args = ap.parse_args(argv)
    targets = ((OUT_FILE, render()), (OUT_FILE_TEAM, render("team")))
    if args.write:
        for path, text in targets:
            path.write_text(text, encoding="utf-8")
            print(f"썼다: {path.relative_to(REPO)}")
        return 0
    if any(not path.exists() or path.read_text(encoding="utf-8") != text for path, text in targets):
        print("템플릿이 정책 JSON과 다르다 — --write로 다시 만든다")
        return 1
    print("템플릿이 최신이다")
    return 0


if __name__ == "__main__":
    sys.exit(main())
