"""시작용 IAM 정책(`IAM정책-시작용-v01.json`) 오프라인 검증 — S0 B7의 **사전 점검**. 실제 AWS를 호출하지 않는다.

확인하는 것: 사례표(`start_policy_cases.CASES`)의 허용/거부 기대가 로컬 판정기에서 전부 맞는지, 정책 모양이 결정 9의 원칙을 지키는지(와일드카드 허용 없음·IAM 쓰기는 sg-* 이름 한정·권한 경계·정책 1개 고정),
정리용 정책 v03이 **한 글자도 바뀌지 않았는지**(해시), 정책 크기가 역할 인라인 한도 안인지.
한계(정직하게): 로컬 판정기는 AWS 판정이 아니다 — **합격 판정은 정책 시뮬레이터(`l2_start_policy_check`)**이고, 그것은 소유자 승인 뒤 실제 AWS에서만 돈다 ⬜."""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

import pytest

from server_guard.start_policy_cases import CASES, evaluate

DIR = Path(__file__).resolve().parents[3] / "docs" / "design" / "policies"
POLICY = json.loads((DIR / "IAM정책-시작용-v01.json").read_text(encoding="utf-8"))
BOUNDARY = json.loads((DIR / "IAM정책-시작용-경계-v01.json").read_text(encoding="utf-8"))
V03_SHA256 = "fef38dd7be869b8c1ca52f20000fc9a709d5211e63e37a7ccb00c76a67db8f6a"   # 정리용 v03의 해시(2026-11-27(금) 기준 — v03은 바꾸지 않는다, 결정 9). 바뀌면 이 시험이 실패한다


@pytest.mark.parametrize("case", CASES, ids=[c.id for c in CASES])
def test_the_local_evaluator_agrees_with_every_expectation(case):
    assert evaluate(POLICY, case) == case.expect, f"{case.id} {case.action} {case.resource} — {case.note}"


def test_the_case_table_covers_allowed_denied_and_escalation_attempts():
    allow = [c for c in CASES if c.expect == "allow"]
    deny = [c for c in CASES if c.expect == "deny"]
    assert len(allow) >= 20 and len(deny) >= 30
    assert len({c.id for c in CASES}) == len(CASES)                                                  # 번호 중복 없음
    for needle in ("PermissionsBoundary", "AttachRolePolicy", "PassRole", "UpdateAssumeRolePolicy", "CreateUser", "MetadataHttpTokens", "AuthorizeSecurityGroupIngress"):
        assert any(needle in c.action or needle in json.dumps(c.context) for c in CASES), needle     # 결정 9의 권한 상승 방어를 사례가 겨냥한다


def test_no_allow_statement_grants_a_wildcard_action_or_all_resources_for_writes():
    for st in POLICY["Statement"]:
        if st["Effect"] != "Allow":
            continue
        acts = st["Action"] if isinstance(st["Action"], list) else [st["Action"]]
        assert not any(a == "*" or a.endswith(":*") for a in acts), st["Sid"]
        writes = [a for a in acts if not re.match(r"[a-z0-9]+:(Describe|Get|List)", a, re.I)]
        if writes:
            assert st["Resource"] != "*", f"쓰기 허용이 모든 자원에 열려 있다: {st['Sid']}"


def test_every_iam_write_is_limited_to_the_access_resource_name_shapes():
    for st in POLICY["Statement"]:
        if st["Effect"] != "Allow":
            continue
        acts = st["Action"] if isinstance(st["Action"], list) else [st["Action"]]
        if any(a.startswith("iam:") and not re.match(r"iam:(Get|List)", a) for a in acts):
            res = st["Resource"] if isinstance(st["Resource"], list) else [st["Resource"]]
            assert all(re.search(r":(role/sg-\*-ssm-role\*|instance-profile/sg-\*-ssm-profile\*)$", r) for r in res), (st["Sid"], res)   # 접속용 이름 모양만(`sg-cleanup-test`가 걸리지 않게)


def test_role_creation_requires_the_permissions_boundary_and_only_the_ssm_policy_can_be_attached():
    by_sid = {s["Sid"]: s for s in POLICY["Statement"]}
    assert by_sid["CreateAccessRoleWithBoundary"]["Condition"]["ArnLike"]["iam:PermissionsBoundary"].endswith(":policy/sg-start-boundary")
    assert by_sid["AttachOrDetachOnlyTheSsmPolicy"]["Condition"]["StringEquals"]["iam:PolicyARN"] == "arn:aws:iam::aws:policy/AmazonSSMManagedInstanceCore"
    assert by_sid["PassOnlySgRolesToEc2"]["Condition"]["StringEquals"]["iam:PassedToService"] == "ec2.amazonaws.com"


def test_the_policy_fits_the_inline_role_policy_limit_but_not_the_managed_policy_limit():
    size = len("".join(json.dumps(POLICY).split()))
    assert size <= 10240, size                       # 역할 인라인 정책 한도(공백 제외)
    assert size > 6144, size                         # 관리형 정책 한도를 넘으므로 **인라인으로 붙인다**(가이드에 적는다). 줄여서 이 아래로 내려가면 이 시험을 고친다


def test_the_boundary_has_only_ssm_core_style_actions_and_no_iam_or_data_access():
    acts = [a for st in BOUNDARY["Statement"] for a in (st["Action"] if isinstance(st["Action"], list) else [st["Action"]])]
    assert acts and all(a.split(":")[0] in ("ssm", "ssmmessages", "ec2messages") for a in acts)
    assert not any(a.endswith(":*") or a == "*" for a in acts)


def test_the_cleanup_policy_v03_is_unchanged():
    digest = hashlib.sha256((DIR / "IAM정책-v03.json").read_bytes()).hexdigest()
    assert digest == V03_SHA256, "정리용 정책 v03이 바뀌었다 — 시작용 정책은 v03을 바꾸지 않고 따로 둔다(S0 결정 9)"


# ---- 시뮬레이터 대조 실행기(`l2_start_policy_check`) — 실제 AWS 없이 가짜 시뮬레이터로 ----
def _fake_simulator(policy, flip: set[str] | None = None):
    flip = flip or set()

    def simulate(case):
        got = evaluate(policy, case)
        if case.id in flip:
            got = "allow" if got == "deny" else "deny"
        return "allowed" if got == "allow" else "implicitDeny"
    return simulate


def test_the_simulator_runner_reports_a_full_match_as_a_pass():
    from server_guard.l2_start_policy_check import report_markdown, run_cases
    from datetime import datetime, timezone
    outcomes = run_cases(_fake_simulator(POLICY))
    assert all(o.ok for o in outcomes) and len(outcomes) == len(CASES)
    assert "합격 ✅" in report_markdown(outcomes, started=datetime.now(timezone.utc))


def test_one_mismatch_makes_the_whole_run_not_a_pass():
    from server_guard.l2_start_policy_check import report_markdown, run_cases
    from datetime import datetime, timezone
    outcomes = run_cases(_fake_simulator(POLICY, flip={"D02"}))
    assert [o.case.id for o in outcomes if not o.ok] == ["D02"]
    assert "합격 아님 ❌" in report_markdown(outcomes, started=datetime.now(timezone.utc))


def test_an_api_error_is_a_mismatch_not_a_silent_pass():
    from botocore.exceptions import ClientError
    from server_guard.l2_start_policy_check import run_cases
    def boom(case):
        raise ClientError({"Error": {"Code": "AccessDenied", "Message": "x"}}, "SimulateCustomPolicy")
    outcomes = run_cases(boom, CASES[:3])
    assert [o.ok for o in outcomes] == [False] * 3 and outcomes[0].decision == "error:AccessDenied"


def test_the_context_entries_carry_the_region_and_list_typed_tag_keys():
    from server_guard.l2_start_policy_check import to_context_entries
    entries = {e["ContextKeyName"]: e for e in to_context_entries({"aws:TagKeys": ["env"], "ec2:InstanceType": ["t3.micro"]})}
    assert entries["aws:RequestedRegion"]["ContextKeyValues"] == ["ap-southeast-2"]
    assert entries["aws:TagKeys"]["ContextKeyType"] == "stringList" and entries["ec2:InstanceType"]["ContextKeyType"] == "string"


def test_the_runner_refuses_without_the_start_approval(monkeypatch):
    from server_guard.aws_session import RealCallNotApproved
    from server_guard.l2_start_policy_check import main
    monkeypatch.delenv("SERVER_GUARD_ALLOW_START_AWS", raising=False)
    with pytest.raises(RealCallNotApproved):
        main([])


# ---- B3-a: 기본 자격(정리용 v03)으로는 시작 자원을 직접 만들 수 없다 ----
V03 = json.loads((DIR / "IAM정책-v03.json").read_text(encoding="utf-8"))


@pytest.mark.parametrize("case", __import__("server_guard.start_policy_cases", fromlist=["V03_CASES"]).V03_CASES, ids=lambda c: c.id)
def test_the_cleanup_policy_v03_agrees_with_every_direct_creation_expectation(case):
    assert evaluate(V03, case) == case.expect, f"{case.id} {case.action} — {case.note}"


def test_the_only_creation_allowed_by_v03_is_the_restore_check_volume():
    from server_guard.start_policy_cases import V03_CASES
    creates = [c for c in V03_CASES if c.expect == "allow" and re.search(r":(Create|Run)", c.action) and not c.action.startswith("ec2:CreateSnapshot")]
    assert [c.id for c in creates] == ["V04"]                                                         # 문서에 적힌 유일한 예외(복원 검사 임시 볼륨)


def test_weakening_v03_is_caught_by_the_cases():
    import copy
    from server_guard.start_policy_cases import V03_CASES
    weak = copy.deepcopy(V03)
    weak["Statement"] = [s for s in weak["Statement"] if s["Sid"] != "DenyIamWrites"]
    weak["Statement"].append({"Sid": "Oops", "Effect": "Allow", "Action": ["iam:CreateRole", "iam:PassRole"], "Resource": "*"})
    assert {c.id for c in V03_CASES if evaluate(weak, c) != c.expect} >= {"V13", "V16"}


def test_retargeting_v03_to_sydney_keeps_every_expectation():
    from server_guard.l2_start_policy_check import retarget
    from server_guard.start_policy_cases import V03_CASES, V03_REGION
    text, cases = retarget((DIR / "IAM정책-v03.json").read_text(encoding="utf-8"), list(V03_CASES), V03_REGION, "ap-southeast-2")
    assert "ap-northeast-2" not in text and all("ap-northeast-2" not in c.resource for c in cases)
    sydney = json.loads(text)
    assert all(evaluate(sydney, c) == c.expect for c in cases)


# ---- #47 Moreumi 님 보안 검토 반영: 정책의 이름 모양과 **코드가 실제로 만드는 이름**이 서로 맞는다 ----
def test_the_names_the_code_creates_match_the_policy_resource_patterns_and_never_touch_operational_roles():
    import fnmatch
    from datetime import datetime, timezone
    from server_guard.l2_start_check import build_deployment
    plan = build_deployment(datetime.now(timezone.utc), run_id="aaaa1111").deployment.plan
    names = {s.kind: s.name for s in plan.specs if s.name}
    role_pattern = next(s["Resource"] for s in POLICY["Statement"] if s["Sid"] == "CreateAccessRoleWithBoundary")
    prof_pattern = next(s["Resource"][0] if isinstance(s["Resource"], list) else s["Resource"] for s in POLICY["Statement"] if s["Sid"] == "ManageSgInstanceProfiles")
    role_pattern = role_pattern[0] if isinstance(role_pattern, list) else role_pattern
    assert fnmatch.fnmatchcase(f"arn:aws:iam::123456789012:role/{names['role']}", role_pattern), (names["role"], role_pattern)             # 코드가 만든 이름은 정책이 허용한다
    assert fnmatch.fnmatchcase(f"arn:aws:iam::123456789012:instance-profile/{names['instance_profile']}", prof_pattern), (names["instance_profile"], prof_pattern)
    for operational in ("sg-cleanup-test", "sg-start-test"):                                                                              # 운영 역할은 이 모양에 걸리지 않는다
        assert not fnmatch.fnmatchcase(f"arn:aws:iam::123456789012:role/{operational}", role_pattern)
    assert not names["security_group"].lower().startswith("sg-")                                                                          # 보안 그룹 이름은 AWS 예약 접두어가 아니다


def test_widening_the_role_pattern_back_to_sg_star_is_caught_by_the_operational_role_cases():
    import copy
    from server_guard.start_policy_cases import CASES
    weak = copy.deepcopy(POLICY)
    for st in weak["Statement"]:
        if st["Effect"] == "Allow":
            res = st["Resource"] if isinstance(st["Resource"], list) else [st["Resource"]]
            res = [r.replace("role/sg-*-ssm-role*", "role/sg-*").replace("instance-profile/sg-*-ssm-profile*", "instance-profile/sg-*") for r in res]
            st["Resource"] = res if isinstance(st["Resource"], list) else res[0]
    weak["Statement"] = [s for s in weak["Statement"] if s["Sid"] != "DenyTouchingOperationalRoles"]
    assert {c.id for c in CASES if evaluate(weak, c) != c.expect} >= {"D40", "D41", "D42", "D45", "D46"}


def test_the_volume_size_cap_matches_the_designer_limit():
    from server_guard.designer import MAX_DISK_GB
    cond = next(s for s in POLICY["Statement"] if s["Sid"] == "RunInstancesDataVolumeWithTags")["Condition"]
    assert cond["NumericLessThanEquals"]["ec2:VolumeSize"] == str(MAX_DISK_GB)                                                            # 코드 게이트의 디스크 상한과 같은 값


def test_arn_valued_condition_keys_use_arn_operators_not_string_like_operators():
    """AWS Access Analyzer 정책 검사 STRING_LIKE_OPERATOR_WITH_ARN_CONDITION_KEYS(보안 경고, Moreumi 님이 콘솔에서 발견, #47):
    ARN 값을 비교하는 조건 키에 StringLike를 쓰면 `*`가 콜론 칸을 넘어 의도보다 넓게 맞는다. ArnLike를 쓴다."""
    arn_keys = {"iam:PermissionsBoundary", "iam:PolicyARN"}
    bad = [(st["Sid"], op, key) for st in POLICY["Statement"] for op, pairs in (st.get("Condition") or {}).items()
           if op.split(":")[-1] in ("StringLike", "StringNotLike") for key in pairs if key in arn_keys]
    assert bad == []


def test_arn_like_compares_the_six_arn_segments_separately_so_a_wildcard_cannot_cross_a_colon():
    from server_guard.start_policy_cases import _arn_like, _like
    pattern = "arn:aws:iam::*:policy/sg-start-boundary"
    real = "arn:aws:iam::123456789012:policy/sg-start-boundary"
    forged = "arn:aws:iam::123456789012:evil:policy/sg-start-boundary"   # 계정 칸에 콜론이 낀 값(실제 AWS가 만들 값은 아니다 — 연산자 의미 차이만 보인다)
    assert _arn_like(pattern, real) and _like(pattern, real)
    assert _like(pattern, forged) is True       # 문자열 연산자는 `*`가 콜론을 삼켜 맞는다
    assert _arn_like(pattern, forged) is False  # ARN 연산자는 칸 수·칸 내용이 다르면 맞지 않는다
    assert not _arn_like(pattern, "arn:aws:iam::123456789012:policy/AdministratorAccess")
    assert not _arn_like(pattern, "not-an-arn")


def test_the_evaluator_denies_a_forged_boundary_arn_with_the_arn_operator_but_not_with_the_string_operator():
    import copy
    from server_guard.start_policy_cases import Case
    forged = "arn:aws:iam::123456789012:evil:policy/sg-start-boundary"
    role = "arn:aws:iam::123456789012:role/sg-todo-app-ssm-role"
    ctx = {"aws:RequestTag/env": ["test"], "aws:RequestTag/created-by": ["agent"], "iam:PermissionsBoundary": [forged]}
    case = Case("T1", "iam:CreateRole", role, ctx, "deny", "가짜 경계 ARN")
    assert evaluate(POLICY, case) == "deny"
    old = copy.deepcopy(POLICY)   # 문자열 연산자로 되돌리면 같은 입력이 허용되어 버린다(연산자를 되돌리는 변경을 이 시험이 잡는다)
    cond = next(s for s in old["Statement"] if s["Sid"] == "CreateAccessRoleWithBoundary")["Condition"]
    cond["StringLike"] = cond.pop("ArnLike")
    assert evaluate(old, case) == "allow"
