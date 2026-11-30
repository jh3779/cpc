"""시작용 권한 묶음 CloudFormation 템플릿(`CFN템플릿-시작용-v01.json`) 시험.

이 시험이 보장하는 것: 템플릿이 저장소의 정책 JSON·코드가 기대하는 이름과 **어긋나지 않는다**(낡거나 손으로 고친 템플릿을 잡는다).
이 시험이 보장하지 못하는 것: AWS가 이 템플릿을 받아들이는지(`validate-template`·스택 생성) — AWS를 호출하지 않으므로 ⬜.
"""
from __future__ import annotations

import importlib.util
import json
import re
from pathlib import Path

import pytest

from server_guard.aws_session import APPROVED_START_ROLE_NAME
from server_guard.l2_start_policy_check import START_POLICY_NAME

REPO = Path(__file__).resolve().parents[3]
POLICY_DIR = REPO / "docs" / "02_technical-design" / "policies"
GENERATOR = REPO / "code" / "server_guard" / "scripts" / "build_cfn_start_template.py"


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
    assert all(p == {"Fn::Sub": "arn:aws:iam::${AWS::AccountId}:user/${TesterUserName}"} for p in principals)   # 계정 번호를 쓰지 않고 스택이 채운다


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
    assert set(template["Parameters"]) == {"TesterUserName"}                                  # 키·비밀번호·MFA 값을 받는 매개변수가 없다
    assert set(template["Resources"]) == {"StartBoundaryPolicy", "StartRole", "TesterPermissions"}
    assert {r["Type"] for r in template["Resources"].values()} == {"AWS::IAM::ManagedPolicy", "AWS::IAM::Role", "AWS::IAM::Policy"}   # IAM 외 자원(과금 대상)이 없다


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
