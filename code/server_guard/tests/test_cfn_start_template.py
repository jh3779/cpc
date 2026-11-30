"""시작용 권한 묶음 CloudFormation 템플릿(`CFN템플릿-시작용-v01.json`) 시험.

이 시험이 보장하는 것: 템플릿이 저장소의 정책 JSON·코드가 기대하는 이름과 **어긋나지 않는다**(낡거나 손으로 고친 템플릿을 잡는다).
또 **cfn-lint(오프라인 CloudFormation 규칙 검사)에 오류·경고가 없다** — 속성 이름·값 모양·문자 범위 같은 'AWS가 거부할 모양'을 잡는다(자동 리뷰 #118 지적 3).
이 시험이 보장하지 못하는 것: AWS가 이 템플릿으로 **실제 스택을 만들 수 있는지**(`validate-template`·스택 생성, IAM 권한·이름 충돌 등) — AWS를 호출하지 않으므로 ⬜.
"""
from __future__ import annotations

import copy
import importlib.util
import json
import re
from pathlib import Path

import pytest

from server_guard.aws_session import APPROVED_START_ROLE_NAME
from server_guard.l2_start_policy_check import START_POLICY_NAME

try:                                                    # 필수 의존성(requirements.txt에 고정) — 없으면 아래 시험이 '설치하라'는 문장으로 실패한다(조용히 건너뛰지 않는다)
    from cfnlint.api import lint_all
except ImportError:                                     # pragma: no cover - 환경이 낡았을 때만
    lint_all = None

REPO = Path(__file__).resolve().parents[3]
POLICY_DIR = REPO / "docs" / "02_technical-design" / "policies"
GENERATOR = REPO / "code" / "server_guard" / "scripts" / "build_cfn_start_template.py"
GUIDE = REPO / "docs" / "05_execution" / "guides" / "시작-시험-실행-가이드-20261127.md"
REQUIREMENTS = REPO / "code" / "server_guard" / "requirements.txt"


@pytest.fixture(scope="module")
def gen():
    spec = importlib.util.spec_from_file_location("build_cfn_start_template", GENERATOR)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture(scope="module")
def template(gen):
    return json.loads(gen.OUT_FILE.read_text(encoding="utf-8"))


def _policy(name: str) -> dict:
    return json.loads((POLICY_DIR / name).read_text(encoding="utf-8"))


def _fill_principal(node, replacement: str):
    """Fn::Sub로 된 주체를 저장소 정책의 자리 표시(<ACCT>·sg-tester)로 되돌린다 — 되돌린 결과가 저장소 신뢰 정책과 같아야 한다."""
    if isinstance(node, dict):
        if set(node) == {"Fn::Sub"}:
            return replacement
        return {k: _fill_principal(v, replacement) for k, v in node.items()}
    if isinstance(node, list):
        return [_fill_principal(v, replacement) for v in node]
    return node


def test_the_template_file_is_exactly_what_the_generator_makes_from_the_policy_files(gen):
    # 정책 JSON을 고치고 템플릿을 다시 만들지 않았거나, 템플릿을 손으로 고쳤다면 여기서 실패한다 → `--write`
    assert gen.OUT_FILE.read_text(encoding="utf-8") == gen.render()


def test_the_role_carries_the_repository_inline_policy_verbatim_under_the_name_the_checker_reads(template):
    props = template["Resources"]["StartRole"]["Properties"]
    assert [p["PolicyName"] for p in props["Policies"]] == [START_POLICY_NAME]           # 점검 도구가 이 이름으로 읽는다
    assert props["Policies"][0]["PolicyDocument"] == _policy("IAM정책-시작용-v03.json")
    assert props["RoleName"] == APPROVED_START_ROLE_NAME and props["MaxSessionDuration"] == 3600


def test_the_trust_policy_equals_the_repository_one_once_the_account_placeholder_is_restored(template):
    trust = template["Resources"]["StartRole"]["Properties"]["AssumeRolePolicyDocument"]
    assert _fill_principal(trust, "arn:aws:iam::<ACCT>:user/sg-tester") == _policy("IAM신뢰정책-시작용-v02.json")
    principals = [s["Principal"]["AWS"] for s in trust["Statement"]]
    assert all(p == {"Fn::Sub": "arn:aws:iam::${AWS::AccountId}:user/sg-tester"} for p in principals)   # 계정 번호는 스택이 채우고, 사용자 이름은 승인된 계약대로 고정이다


def test_the_boundary_policy_equals_the_repository_one_and_keeps_the_fixed_name(template):
    props = template["Resources"]["StartBoundaryPolicy"]["Properties"]
    assert props["PolicyDocument"] == _policy("IAM정책-시작용-경계-v01.json")
    assert props["ManagedPolicyName"] == "sg-start-boundary"
    from server_guard.start_policy_cases import BOUNDARY
    assert BOUNDARY.endswith(":policy/" + props["ManagedPolicyName"])                         # 정책 v03이 허용하는 경계 이름과 같다


def test_the_tester_gets_only_assume_read_and_simulate_no_writes(template):
    doc = template["Resources"]["TesterPermissions"]["Properties"]["PolicyDocument"]
    actions = sorted(a for s in doc["Statement"] for a in ([s["Action"]] if isinstance(s["Action"], str) else s["Action"]))
    assert actions == ["iam:GetRolePolicy", "iam:ListAttachedRolePolicies", "iam:ListRolePolicies", "iam:SimulateCustomPolicy", "sts:AssumeRole"]
    assert all(s["Effect"] == "Allow" for s in doc["Statement"])
    wildcard = [s["Action"] for s in doc["Statement"] if s["Resource"] == "*"]
    assert wildcard == ["iam:SimulateCustomPolicy"]                                           # 자원 수준 제한이 불가능한 동작만 *


def test_the_tester_permissions_cover_every_iam_call_the_policy_checker_makes(template):
    src = (REPO / "code/server_guard/src/server_guard/l2_start_policy_check.py").read_text(encoding="utf-8")
    called = {"iam:" + "".join(w.capitalize() for w in m.split("_")) for m in re.findall(r"iam\.(get_role_policy|list_role_policies|list_attached_role_policies)\(", src)}
    granted = {a for s in template["Resources"]["TesterPermissions"]["Properties"]["PolicyDocument"]["Statement"]
               for a in ([s["Action"]] if isinstance(s["Action"], str) else s["Action"])}
    assert called and called <= granted, (called, granted)                                    # 점검이 부르는 읽기 호출이 권한에서 빠지면 6단계 점검이 '읽지 못함'으로 멈춘다


def test_the_template_fits_cloudformation_and_iam_limits(template, gen):
    body = gen.OUT_FILE.read_text(encoding="utf-8")
    assert len(body.encode("utf-8")) <= 51_200                                               # 콘솔 직접 업로드 한도
    assert len(template["Description"].encode("utf-8")) <= 1_024
    inline = template["Resources"]["StartRole"]["Properties"]["Policies"][0]["PolicyDocument"]
    assert len(json.dumps(inline, separators=(",", ":"))) <= 10_240                          # 역할 인라인 정책 합계 한도(가이드 2-2)


def test_the_template_holds_no_account_number_or_placeholder_and_asks_for_no_secret(template, gen):
    body = gen.OUT_FILE.read_text(encoding="utf-8")
    assert "<ACCT>" not in body and not re.search(r"(?<!\d)\d{12}(?!\d)", body)               # 계정 번호는 스택이 채운다(AWS::AccountId)
    assert "Parameters" not in template                                                       # 입력을 받지 않는다 — 사용자 이름을 바꿔 승인 범위를 넓히는 길이 없다(자동 리뷰 #118 지적 1)
    assert set(template["Resources"]) == {"StartBoundaryPolicy", "StartRole", "TesterPermissions"}
    assert {r["Type"] for r in template["Resources"].values()} == {"AWS::IAM::ManagedPolicy", "AWS::IAM::Role"}   # IAM 외 자원(과금 대상)이 없다


def test_no_resource_can_silently_overwrite_an_existing_iam_policy(template):
    # 자동 리뷰 #118(8bcf690) 필수 보완: 사용자에게 직접 붙이는 인라인 정책(AWS::IAM::Policy)은 PutUserPolicy로 만들어지며, 같은 이름이 이미 있으면 **덮어쓴다**
    # (AWS API 문서: 만들거나 덮어쓴다). 스택을 지우면 그 이름의 정책이 사라져 사용자가 원래 권한을 잃을 수 있다.
    # 그래서 이 스택은 이름이 겹치면 생성이 실패하는 자원(관리형 정책·역할)만 쓴다.
    types = {rid: r["Type"] for rid, r in template["Resources"].items()}
    assert types == {"StartBoundaryPolicy": "AWS::IAM::ManagedPolicy", "StartRole": "AWS::IAM::Role", "TesterPermissions": "AWS::IAM::ManagedPolicy"}, types
    assert not {t for t in types.values() if t in {"AWS::IAM::Policy", "AWS::IAM::UserPolicy", "AWS::IAM::GroupPolicy"}}
    name_key = {"StartBoundaryPolicy": "ManagedPolicyName", "StartRole": "RoleName", "TesterPermissions": "ManagedPolicyName"}
    assert all(template["Resources"][rid]["Properties"].get(key) for rid, key in name_key.items())       # 충돌이 '실패'가 되는 지점은 고정 이름이다
    assert template["Resources"]["TesterPermissions"]["Properties"]["ManagedPolicyName"] == "sg-start-tester"


def test_the_generator_refuses_an_unexpected_placeholder_instead_of_guessing(gen, monkeypatch):
    original = gen._load

    def with_extra_placeholder(name):
        doc = original(name)
        if name == gen.TRUST_FILE:
            doc["Statement"][0]["Principal"]["AWS"] = "arn:aws:iam::<ACCT>:user/someone-else"
        return doc

    monkeypatch.setattr(gen, "_load", with_extra_placeholder)
    with pytest.raises(ValueError, match="<ACCT>"):
        gen.build()


def test_the_tester_user_name_is_the_approved_contract_everywhere(template):
    # 승인된 사용자 이름은 저장소 신뢰 정책 원본이 정한다 — 템플릿의 권한 대상·가이드의 MFA·프로파일 값이 그 이름과 같아야 한다(자동 리뷰 #118 지적 1)
    trust_text = (POLICY_DIR / "IAM신뢰정책-시작용-v02.json").read_text(encoding="utf-8")
    names = set(re.findall(r":user/([A-Za-z0-9+=,.@_-]+)", trust_text))
    assert names == {"sg-tester"}, names
    (name,) = names
    assert template["Resources"]["TesterPermissions"]["Properties"]["Users"] == [name]
    guide = GUIDE.read_text(encoding="utf-8")
    assert f"mfa/{name}" in guide and f"SERVER_GUARD_AWS_PROFILE={name}" in guide


def test_iam_descriptions_use_only_characters_iam_accepts(template):
    # IAM은 설명에 라틴 문자만 받는다 — 한글을 넣으면 스택 생성이 실패한다(cfn-lint E3031이 잡은 실제 오류). 템플릿 맨 위 Description·Metadata는 해당 없다
    bad = [rid for rid, res in template["Resources"].items()
           if (d := res["Properties"].get("Description")) is not None and not re.fullmatch(r"[\t\n\r -~¡-ÿ]*", d)]
    assert bad == [], bad


def _need_cfn_lint() -> None:
    assert lint_all is not None, "cfn-lint가 없다 — `cd code/server_guard && pip install -r requirements.txt`를 다시 실행한다(requirements.txt에 고정돼 있다)"


def _lint_problems(body: str) -> list:
    # I3042(승인된 정책 원문의 'arn:aws:' 표기에 대한 정보성 안내)는 정책 원본을 고치지 않는 한 사라지지 않아 제외한다 — 오류(E)·경고(W)만 본다
    return [m for m in lint_all(body) if not m.rule.id.startswith("I")]


def test_cfn_lint_finds_no_errors_or_warnings_in_the_template(gen):
    _need_cfn_lint()
    found = [(m.rule.id, m.linenumber, m.message[:90]) for m in _lint_problems(gen.OUT_FILE.read_text(encoding="utf-8"))]
    assert found == [], found


def test_cfn_lint_really_flags_what_aws_would_refuse(template):
    # 위 시험이 '아무것도 못 잡는 시험'이 아님을 보인다 — 한글 설명(E3031)과 모르는 속성(E3002)을 넣으면 잡힌다
    _need_cfn_lint()
    bad = copy.deepcopy(template)
    bad["Resources"]["StartRole"]["Properties"]["Description"] = "시작용 역할"
    bad["Resources"]["StartRole"]["Properties"]["Bogus"] = 1
    ids = {m.rule.id for m in _lint_problems(json.dumps(bad))}
    assert {"E3031", "E3002"} <= ids, ids


def test_cfn_lint_version_is_pinned_in_requirements():
    lines = [line for line in REQUIREMENTS.read_text(encoding="utf-8").splitlines() if line.startswith("cfn-lint")]
    assert len(lines) == 1 and re.match(r"cfn-lint==\d+\.\d+\.\d+\b", lines[0]), lines        # 버전이 움직이면 같은 템플릿이 어느 날 갑자기 실패할 수 있다
