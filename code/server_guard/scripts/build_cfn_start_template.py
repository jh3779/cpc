"""시작용 권한 묶음 CloudFormation 템플릿 생성기 — 저장소의 정책 JSON 3개에서 템플릿 한 장을 만든다.

사용자가 자기 계정 콘솔에서 이 템플릿으로 스택을 만들면 가이드 2-1·2-2·2-3(경계 정책·시작용 역할·테스터 권한)이 한 번에 끝난다.
**이 도구도 에이전트도 사용자의 관리자 자격을 받지 않는다** — 스택 생성은 사용자가 콘솔에서 직접 승인한다(CAPABILITY_NAMED_IAM 체크).

정책 본문을 템플릿에 손으로 복사하지 않는 이유: 정책(v03 등)이 바뀔 때 템플릿이 조용히 낡는 것을 막는다.
`--check`가 템플릿 파일과 정책 JSON의 불일치를 잡고(시험 `test_cfn_start_template.py`도 같은 검사를 한다), `--write`가 다시 만든다.

실행(저장소 루트 어디서나):
    python3 code/server_guard/scripts/build_cfn_start_template.py --write   # 정책 JSON이 바뀐 뒤 템플릿을 다시 만든다
    python3 code/server_guard/scripts/build_cfn_start_template.py --check   # 파일이 최신인지 확인(다르면 종료 코드 1)

**기관 설정 템플릿(D-117 ②)**: 같은 도구가 `--target org`로 기관 설정용 템플릿(`CFN템플릿-기관설정-v08.json` — v01~v07은 기록으로 남겨 두고 생성기는 v08만 만든다)도 만든다 — 읽기·삭제·태그 역할 3개와 학생 권한 정책 1개, 선택 항목(기본 꺼짐)으로 배포 역할과 서버용 역할.
`--target`을 쓰지 않으면 지금까지처럼 시작용 템플릿만 만든다(동작·출력 그대로). 기관 설정용 정책 본문도 `policies/`의 정책 JSON이 단일 원본이다.
정책 JSON 안의 `${TagPrefix}`·`${ExternalId}`·`${BrokerPrincipalArn}`·`${AWS::AccountId}`만 템플릿 매개변수로 바뀌고, `${aws:...}`는 IAM 정책 변수라 그대로 둔다.
    python3 code/server_guard/scripts/build_cfn_start_template.py --target org --write

안 하는 것: AWS 호출(`validate-template` 포함). 템플릿을 AWS가 받아들이는지는 이 도구로 알 수 없다 ⬜.
"""
from __future__ import annotations

import argparse
import json
import re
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
BROKER_PRINCIPAL_PLACEHOLDER = "arn:aws:iam::<서비스 브로커 계정 번호>:role/<브로커 역할 이름>"    # 자리표시 문구 — 실제 계정 번호를 쓰지 않는다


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


# ---------- 기관 설정 템플릿 (D-117 ②, 정책 본문은 policies/의 JSON이 단일 원본) ----------
ORG_OUT_FILE = POLICY_DIR / "CFN템플릿-기관설정-v08.json"
ORG_TEMPLATE_VERSION = "org-setup-v08"      # 출력 TemplateVersion과 역할 태그의 값 — 템플릿 내용이 바뀌면 새 파일(-v09)로 올린다. v02: 연결 점검용 정책 조회 권한(읽기 역할, 12-22 소유자 지시), v03: 브로커의 소스 신원 허용(세 역할 신뢰 정책, 12-26 소유자 승인), v04: 배포 역할·서버용 역할을 선택 항목으로 추가(12-27 소유자 결정), v05: 보안 그룹의 사용처를 보는 읽기 권한 하나(12-27 소유자 결정), v06: CloudTrail 기록과 휴지통 규칙을 보는 읽기 권한 셋(12-28 소유자 결정), v07: 삭제 역할의 스냅샷 삭제를 막고 백업 잠금을 지킨다(D-149), 읽기 역할에 휴지통 목록 조회 둘(K-84), v08: 학생이 백업 태그(`cleanup-request-id`)를 쓰지 못한다
ORG_DOC = "docs/02_technical-design/기관-설정-템플릿-초안-20261219.md"
ORG_POLICY_FILES = {                         # 자원 → (정책 JSON, 종류). 신뢰 정책은 읽기 역할과 세션 태그를 쓰는 역할(삭제·태그)이 다르다
    "ReadRole": ("IAM정책-기관설정-읽기-v06.json", "IAM신뢰정책-기관설정-읽기-v02.json"),
    "DeleteRole": ("IAM정책-기관설정-삭제-v02.json", "IAM신뢰정책-기관설정-세션태그-v02.json"),
    "TagRole": ("IAM정책-기관설정-태그-v01.json", "IAM신뢰정책-기관설정-세션태그-v02.json"),
}
ORG_DEPLOY_FILES = {                         # 선택 항목(EnableDeploy=true일 때만 만든다). 서버용 역할은 브로커가 아니라 EC2가 맡는다
    "DeployRole": ("IAM정책-기관설정-배포-v01.json", "IAM신뢰정책-기관설정-배포잠금-v01.json"),   # 배포 코드가 준비될 때까지 아무도 맡지 못한다
    "ServerRole": ("IAM정책-기관설정-서버-v01.json", "IAM신뢰정책-기관설정-서버-v01.json"),
}
ORG_DEPLOY_CONDITION = "DeployEnabled"
ORG_STUDENT_FILE = "IAM정책-기관설정-학생-v03.json"
ORG_PARAMS = ("TagPrefix", "ExternalId", "BrokerPrincipalArn")
_ORG_PLACEHOLDER = re.compile(r"\$\{(TagPrefix|ExternalId|BrokerPrincipalArn|AWS::AccountId)\}")
_ANY_DOLLAR_BRACE = re.compile(r"\$\{(?!aws:)[^}]*\}")           # 알려진 자리표시와 IAM 변수(${aws:...})가 아닌 `${...}`


def _ref(name: str) -> dict[str, str]:
    return {"Ref": name}


def _org_value(text: str) -> Any:
    """값 문자열의 자리표시를 템플릿 함수로 바꾼다 — 자리표시만이면 `Ref`, 섞여 있으면 `Fn::Sub`, 없으면 그대로."""
    found = _ORG_PLACEHOLDER.findall(text)
    if not found:
        return text
    if _ORG_PLACEHOLDER.fullmatch(text):
        return _ref(found[0])
    return {"Fn::Sub": text}


def _org_object(node: Any) -> Any:
    if isinstance(node, dict):
        return {k: _org_object(v) for k, v in node.items()}
    if isinstance(node, list):
        return [_org_object(v) for v in node]
    if isinstance(node, str):
        return _org_value(node)
    return node


def _org_join(doc: dict[str, Any]) -> dict[str, Any]:
    """정책 전체를 `Fn::Join`으로 만든 JSON 문자열로 바꾼다.

    조건 **키**(`aws:ResourceTag/${TagPrefix}owner`)에는 템플릿 함수를 쓸 수 없고, `${aws:PrincipalTag/${TagPrefix}owner}`처럼 IAM 변수 안에 매개변수가 끼면
    `Fn::Sub`의 이스케이프(`${!`)가 어디까지가 글자인지 모호하다. 그래서 자리표시 앞뒤를 잘라 `Ref`와 이어 붙인다(이스케이프가 필요 없다)."""
    text = json.dumps(doc, ensure_ascii=False, separators=(",", ":"))
    parts: list[Any] = []
    pos = 0
    for m in _ORG_PLACEHOLDER.finditer(text):
        if m.start() > pos:
            parts.append(text[pos:m.start()])
        parts.append(_ref(m.group(1)))
        pos = m.end()
    if pos < len(text):
        parts.append(text[pos:])
    return {"Fn::Join": ["", parts]}


def _org_document(name: str) -> Any:
    """정책 JSON을 읽어 템플릿 값으로 바꾼다. 모르는 `${...}`·`<ACCT>`가 있으면 추측하지 않고 멈춘다."""
    doc = _load(name)
    flat = json.dumps(doc, ensure_ascii=False)
    stripped = _ORG_PLACEHOLDER.sub("", flat)
    if _ANY_DOLLAR_BRACE.search(stripped) or "<ACCT>" in flat:
        raise ValueError(f"{name}: 알려지지 않은 자리표시가 있다 — 허용: {', '.join(ORG_PARAMS)}, AWS::AccountId, IAM 변수(${{aws:...}})")
    needs_join = any(_ORG_PLACEHOLDER.search(k) for k in _keys(doc)) or any(
        "${aws:" in v and _ORG_PLACEHOLDER.search(v) for v in _walk_values(doc))
    return _org_join(doc) if needs_join else _org_object(doc)


def _keys(node: Any):
    if isinstance(node, dict):
        for k, v in node.items():
            yield k
            yield from _keys(v)
    elif isinstance(node, list):
        for v in node:
            yield from _keys(v)


def _walk_values(node: Any):
    if isinstance(node, dict):
        for v in node.values():
            yield from _walk_values(v)
    elif isinstance(node, list):
        for v in node:
            yield from _walk_values(v)
    elif isinstance(node, str):
        yield node


def _file_version(policy_file: str) -> str:
    """정책 파일 이름 끝의 버전(`...-v02.json` → `v02`) — 인라인 정책 이름이 정책 본문의 버전을 따라가게 한다(연결 점검이 이름으로 대조)."""
    m = re.search(r"-(v[0-9]{2})\.json$", policy_file)
    if not m:
        raise ValueError(f"{policy_file}: 파일 이름이 -vNN.json으로 끝나지 않는다")
    return m[1]


def _org_role(name: str, files: tuple[str, str], *, description: str, why: str, trust_note: str) -> dict[str, Any]:
    """역할 하나 — 이름은 `<접두어><name>`, 인라인 정책은 정책 JSON 하나뿐이다."""
    policy_file, trust_file = files
    return {
        "Type": "AWS::IAM::Role",
        "Metadata": {CONTEXT: {"why": why, "must": [
            f"정책 본문 = 저장소 정책 JSON({policy_file}·{trust_file}) — 이 파일을 직접 고치지 말고 정책 JSON을 고친 뒤 `--target org --write`",
            trust_note,
            "다른 인라인·관리형 정책을 붙이지 말 것 — 권한 설명서(후속 PR)의 표와 어긋난다",
        ]}},
        "Properties": {
            "RoleName": {"Fn::Sub": "${TagPrefix}" + name},
            "Description": description,                                              # IAM은 라틴 문자만 받는다(E3031)
            "MaxSessionDuration": 3600,                                              # 역할 연쇄 세션은 1시간이 상한이다 — 연쇄 상한은 시험으로 정한다 ⬜(D-118 ②)
            "AssumeRolePolicyDocument": _org_document(trust_file),
            "Policies": [{"PolicyName": f"org-{name}-{_file_version(policy_file)}", "PolicyDocument": _org_document(policy_file)}],
            "Tags": [{"Key": {"Fn::Sub": "${TagPrefix}template-version"}, "Value": ORG_TEMPLATE_VERSION}],
        },
    }


_BROKER_TRUST_NOTE = "신뢰 정책은 서비스 브로커 주체 + External ID 조건(대리인 혼동 방지). 학생별 권한 구분이 아니다(D-118 ④)"


def _org_deploy_resources() -> dict[str, Any]:
    """배포 부분(선택 항목) — 배포 역할, 서버가 쓰는 역할, 그 인스턴스 프로파일. 서비스가 배포마다 IAM 자원을 만들지 않게 미리 만들어 둔다."""
    resources = {
        "DeployRole": _org_role("deploy", ORG_DEPLOY_FILES["DeployRole"], description="CPC deploy role (small tagged servers only, optional)",
                                why="소형 서버와 그 보안 그룹만 만드는 역할(선택 항목) — 계획·owner 태그를 붙인 것만 만들고, 지우기·서버 안 명령 실행·인바운드 열기·IAM 자원 만들기는 못 한다",
                                trust_note="이 버전에서는 아무도 맡지 못한다 — 배포 코드가 준비되면 새 템플릿 버전이 연다"),
        "ServerRole": _org_role("server", ORG_DEPLOY_FILES["ServerRole"], description="CPC server role for EC2 (register with Systems Manager only, optional)",
                                why="배포한 서버가 쓰는 공용 역할(선택 항목) — Systems Manager 등록에 필요한 동작 다섯뿐이라 서버 안 앱이 기관의 다른 자원을 읽지 못한다",
                                trust_note="EC2만 맡는다 — 브로커·사람은 맡지 못한다"),
        "ServerInstanceProfile": {
            "Type": "AWS::IAM::InstanceProfile",
            "Metadata": {CONTEXT: {"why": "서버용 역할을 EC2에 붙이는 통로(선택 항목)", "must": ["역할은 서버용 역할 하나뿐이다 — 연결 점검이 대조한다"]}},
            "Properties": {"InstanceProfileName": {"Fn::Sub": "${TagPrefix}server"}, "Roles": [_ref("ServerRole")]},
        },
    }
    return {rid: {"Condition": ORG_DEPLOY_CONDITION, **resource} for rid, resource in resources.items()}


def build_org() -> dict[str, Any]:
    """기관 설정 템플릿 — 읽기·삭제·태그 역할 3개 + 학생 권한 정책 1개, 선택하면 배포 부분. 입력은 External ID·태그 접두어·브로커 주체와 배포 켜기다."""
    descriptions = {"ReadRole": "CPC read-only role for the service broker", "DeleteRole": "CPC delete role (assumed only after approval)",
                    "TagRole": "CPC tag role (extend, keep and lock keys only)"}
    why = {
        "ReadRole": "서비스가 자원 목록·태그를 읽고 연결을 점검하는 역할 — 읽기만, 태그 쓰기는 명시적 Deny",
        "DeleteRole": "승인 뒤에만 맡는 삭제 역할 — 자원 env=test·계획 태그 일치·owner 태그 일치를 모두 만족할 때만 삭제(D-117 ①), owner 태그 변경·삭제는 Deny",
        "TagRole": "연장·유지·삭제 잠금 태그(expires·keep·delete-lock)만 쓰는 서비스용 역할 — owner·env·계획 태그는 쓰지 못한다(D-117 ①)",
    }
    names = {"ReadRole": "read", "DeleteRole": "delete", "TagRole": "tag"}
    resources: dict[str, Any] = {}
    for rid, (policy_file, trust_file) in ORG_POLICY_FILES.items():
        resources[rid] = _org_role(names[rid], (policy_file, trust_file), description=descriptions[rid], why=why[rid], trust_note=_BROKER_TRUST_NOTE)
    resources["StudentPolicy"] = {
        "Type": "AWS::IAM::ManagedPolicy",
        "Metadata": {CONTEXT: {
            "why": "학생 권한 정책(가드레일) — 생성 때 소유 태그 필수, 태그는 자기 자원만 변경, 소유 태그 삭제 금지(D-117 ②). 기관이 학생 사용자·그룹에 직접 붙인다",
            "must": ["이 템플릿은 누구에게도 붙이지 않는다 — 붙이는 것은 기관 관리자의 몫", "학생 IAM 주체에는 `<접두어>owner` 태그(서비스가 발급한 학생 ID)가 있어야 한다 — 없으면 생성·태그 쓰기가 Deny다",
                     "허용 정책이 아니라 가드레일이다 — 자원을 만드는 권한 자체는 기관이 따로 준다"],
        }},
        "Properties": {
            "ManagedPolicyName": {"Fn::Sub": "${TagPrefix}student"},
            "Description": "CPC student guardrail (owner tag required at creation, own resources only)",
            "PolicyDocument": _org_document(ORG_STUDENT_FILE),
        },
    }
    resources.update(_org_deploy_resources())
    policy_files = {f for files in (ORG_POLICY_FILES, ORG_DEPLOY_FILES) for pair in files.values() for f in pair} | {ORG_STUDENT_FILE}
    return {
        "AWSTemplateFormatVersion": "2010-09-09",
        "Description": f"CPC 기관 설정 템플릿({ORG_TEMPLATE_VERSION}) — 읽기·삭제·태그 역할과 학생 권한 정책, 선택하면 배포 역할. 정책 본문은 저장소 정책 JSON과 같다.",
        "Metadata": {CONTEXT: {
            "arch": "역할 3개(읽기·삭제·태그, 서비스 브로커 주체가 External ID로 맡음) + 학생 권한 정책 1개 + 선택 항목(EnableDeploy, 기본 꺼짐): 배포 역할·서버용 역할·인스턴스 프로파일. 기관 관리자가 자기 콘솔에서 직접 승인한다(CAPABILITY_NAMED_IAM)",
            "must": ["정책 본문 = 저장소 정책 JSON(생성기가 복사) — 정책 JSON을 고친 뒤 --target org --write",
                     "계정당 스택 1개(역할·정책 이름이 접두어로 고정) — 같은 계정에 서비스 인스턴스를 하나만 연결한다(D-117 ④)",
                     "이 템플릿은 AWS가 받아들이는지 확인하지 않았다 — 실제 배포 전 승인된 시험이 필요하다"],
            "ref": [ORG_DOC] + [f"docs/02_technical-design/policies/{f}" for f in sorted(policy_files)]
                   + ["code/server_guard/scripts/build_cfn_start_template.py"],
        }},
        "Parameters": {
            "ExternalId": {"Type": "String", "MinLength": 16, "MaxLength": 128, "AllowedPattern": "^[A-Za-z0-9+=,.@:/_-]{16,128}$",
                           "Description": "기관마다 서비스가 발급한 추측할 수 없는 값(대리인 혼동 방지). 서비스 화면의 값을 그대로 붙여 넣는다.",
                           "ConstraintDescription": "16~128자, 영문·숫자와 + = , . @ : / _ - 만"},
            "TagPrefix": {"Type": "String", "Default": "cpc-", "AllowedPattern": "^[a-z][a-z0-9-]{1,4}-$",   # 3~6자 — 학생 정책에 여러 번 들어가 8자부터 고객 관리형 정책 한도(6,144자)를 넘는다(7자는 6,126자, 문장을 더할 여유로 남긴다)
                          "Description": "태그 키 접두어(기관 등록 때 정해 이후 바꾸지 않는다). 필수 태그는 `<접두어>owner` 하나다.",
                          "ConstraintDescription": "소문자로 시작, 소문자·숫자·하이픈, 하이픈으로 끝남(3~6자)"},
            "BrokerPrincipalArn": {"Type": "String", "AllowedPattern": "^arn:aws:iam::[0-9]{12}:role/([A-Za-z0-9+=,.@_-]{1,64}/)*[A-Za-z0-9+=,.@_-]{1,64}$",   # 역할 ARN만 — `:root`는 그 계정 전체를 신뢰한다(자동 리뷰 #397)
                                   "Description": f"서비스 브로커 주체 ARN — 서비스 화면이 알려 주는 값. 모양: {BROKER_PRINCIPAL_PLACEHOLDER}",
                                   "ConstraintDescription": "arn:aws:iam::<12자리 계정 번호>:role/<역할 이름>(경로 가능) 모양의 역할 ARN만 — 계정 root는 받지 않는다"},
            "EnableDeploy": {"Type": "String", "Default": "false", "AllowedValues": ["false", "true"],
                             "Description": "소형 서버 배포용 역할을 미리 만들려면 true. 이 버전의 배포 역할은 잠겨 있다(새 버전이 연다). false면 만들지 않는다."},
        },
        "Conditions": {ORG_DEPLOY_CONDITION: {"Fn::Equals": [_ref("EnableDeploy"), "true"]}},
        "Resources": resources,
        "Outputs": {
            "ReadRoleArn": {"Description": "서비스에 등록할 읽기 역할 ARN(cloud_accounts.read_role_ref)", "Value": {"Fn::GetAtt": ["ReadRole", "Arn"]}},
            "DeleteRoleArn": {"Description": "서비스에 등록할 삭제 역할 ARN(cloud_accounts.delete_role_ref)", "Value": {"Fn::GetAtt": ["DeleteRole", "Arn"]}},
            "TagRoleArn": {"Description": "서비스에 등록할 태그 역할 ARN(cloud_accounts.tag_role_ref)", "Value": {"Fn::GetAtt": ["TagRole", "Arn"]}},
            "DeployRoleArn": {"Condition": ORG_DEPLOY_CONDITION, "Description": "배포 역할 ARN(배포를 켰을 때만) — 이름이 정해져 있어 서비스에 따로 등록하지 않는다",
                              "Value": {"Fn::GetAtt": ["DeployRole", "Arn"]}},
            "TemplateVersion": {"Description": "이 템플릿의 버전(cloud_accounts.template_version)", "Value": ORG_TEMPLATE_VERSION},
        },
    }


def render_org() -> str:
    """한 칸 들여쓰기 — 두 칸이면 명령으로 스택을 만들 때의 한도(51,200바이트)를 넘는다."""
    return json.dumps(build_org(), ensure_ascii=False, indent=1) + "\n"


def render() -> str:
    return json.dumps(build(), ensure_ascii=False, indent=2) + "\n"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="시작용 권한 묶음·기관 설정 CloudFormation 템플릿 생성기(AWS를 호출하지 않는다)")
    ap.add_argument("--target", choices=("start", "org"), default="start", help="start=시작용 템플릿(기본, 지금까지의 동작), org=기관 설정 템플릿(D-117 ②)")
    mode = ap.add_mutually_exclusive_group(required=True)
    mode.add_argument("--write", action="store_true", help="템플릿 파일을 다시 만든다")
    mode.add_argument("--check", action="store_true", help="템플릿 파일이 정책 JSON과 같은지 확인한다(다르면 종료 코드 1)")
    args = ap.parse_args(argv)
    out_file, text = (ORG_OUT_FILE, render_org()) if args.target == "org" else (OUT_FILE, render())
    if args.write:
        out_file.write_text(text, encoding="utf-8")
        print(f"썼다: {out_file.relative_to(REPO)} ({len(text.encode('utf-8'))} bytes)")
        return 0
    current = out_file.read_text(encoding="utf-8") if out_file.exists() else None
    if current != text:
        print("템플릿이 정책 JSON과 다르다 — `--write`로 다시 만든다", file=sys.stderr)
        return 1
    print("최신이다")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
