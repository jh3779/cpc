"""시작용 IAM 정책(`IAM정책-시작용-v02.json`) 오프라인 검증 — S0 B7의 **사전 점검**. 실제 AWS를 호출하지 않는다.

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
from test_provision import moto_world  # noqa: F401  (moto 시험 환경 — 읽기 호출 수집 시험이 쓴다)

DIR = Path(__file__).resolve().parents[3] / "docs" / "02_technical-design" / "policies"
POLICY = json.loads((DIR / "IAM정책-시작용-v02.json").read_text(encoding="utf-8"))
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
            assert all(re.search(r":(role/server-guard/sg-\*-ssm-role\*|instance-profile/server-guard/sg-\*-ssm-profile\*)$", r) for r in res), (st["Sid"], res)   # 접속용 이름 모양 **+ `/server-guard/` 경로만**(`sg-cleanup-test`와 이미 있던 같은 이름 모양 자원이 걸리지 않게, 리뷰 #64 3-1)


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


# 승인된 권한 경계 동작 목록(AmazonSSMManagedInstanceCore 기반 25개). 리뷰 #64(3-3): 접두어·와일드카드 여부만 보면 `ssm:SendCommand` 같은 동작이 끼어도 통과한다 → 정확한 목록과 비교한다.
# 이 목록을 바꾸는 것은 권한 경계를 바꾸는 일이다 — 계정 관리자 검토(실제 경계 정책 새 버전 적용)와 함께 이 목록을 고친다.
APPROVED_BOUNDARY_ACTIONS = frozenset({
    "ssm:DescribeAssociation", "ssm:GetDeployablePatchSnapshotForInstance", "ssm:GetDocument", "ssm:DescribeDocument", "ssm:GetManifest", "ssm:GetParameter",
    "ssm:GetParameters", "ssm:ListAssociations", "ssm:ListInstanceAssociations", "ssm:PutInventory", "ssm:PutComplianceItems", "ssm:PutConfigurePackageResult",
    "ssm:UpdateAssociationStatus", "ssm:UpdateInstanceAssociationStatus", "ssm:UpdateInstanceInformation",
    "ssmmessages:CreateControlChannel", "ssmmessages:CreateDataChannel", "ssmmessages:OpenControlChannel", "ssmmessages:OpenDataChannel",
    "ec2messages:AcknowledgeMessage", "ec2messages:DeleteMessage", "ec2messages:FailMessage", "ec2messages:GetEndpoint", "ec2messages:GetMessages", "ec2messages:SendReply"})


def _boundary_actions(doc) -> list[str]:
    return [a for st in doc["Statement"] if st.get("Effect") == "Allow" for a in (st["Action"] if isinstance(st["Action"], list) else [st["Action"]])]


def test_the_boundary_allows_exactly_the_approved_actions_with_no_extras_no_deny_gaps_and_no_duplicates():
    acts = _boundary_actions(BOUNDARY)
    assert len(acts) == len(set(acts)), "중복 동작"
    assert set(acts) == APPROVED_BOUNDARY_ACTIONS, (sorted(set(acts) - APPROVED_BOUNDARY_ACTIONS), sorted(APPROVED_BOUNDARY_ACTIONS - set(acts)))
    assert [st["Effect"] for st in BOUNDARY["Statement"]] == ["Allow"] and BOUNDARY["Statement"][0].get("Resource") == "*"
    assert "Condition" not in BOUNDARY["Statement"][0] and "NotAction" not in BOUNDARY["Statement"][0]


def test_an_extra_boundary_action_is_detected_by_the_exact_list_even_though_the_prefix_check_passes():
    import copy
    tampered = copy.deepcopy(BOUNDARY)
    tampered["Statement"][0]["Action"].append("ssm:SendCommand")                               # 같은 서비스 접두어라 접두어 검사는 통과한다
    acts = _boundary_actions(tampered)
    assert all(a.split(":")[0] in ("ssm", "ssmmessages", "ec2messages") for a in acts)          # 기존 검사는 못 잡는다
    assert set(acts) != APPROVED_BOUNDARY_ACTIONS                                                # 정확한 목록 비교는 잡는다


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
    assert fnmatch.fnmatchcase(f"arn:aws:iam::123456789012:role/server-guard/{names['role']}", role_pattern), (names["role"], role_pattern)             # 코드가 만든 이름은 정책이 허용한다
    assert fnmatch.fnmatchcase(f"arn:aws:iam::123456789012:instance-profile/server-guard/{names['instance_profile']}", prof_pattern), (names["instance_profile"], prof_pattern)
    for operational in ("sg-cleanup-test", "sg-start-test"):                                                                              # 운영 역할은 이 모양에 걸리지 않는다
        assert not fnmatch.fnmatchcase(f"arn:aws:iam::123456789012:role/{operational}", role_pattern)
    assert not fnmatch.fnmatchcase(f"arn:aws:iam::123456789012:role/{names['role']}", role_pattern)                                         # 같은 이름이라도 경로 밖(이미 있던 자원)이면 걸리지 않는다
    assert not fnmatch.fnmatchcase(f"arn:aws:iam::123456789012:instance-profile/{names['instance_profile']}", prof_pattern)
    from server_guard.boto3_cloud import IAM_PATH
    assert IAM_PATH == "/server-guard/" and f"role{IAM_PATH}" in role_pattern                                                              # 어댑터가 만드는 경로와 정책의 경로가 같다
    assert not names["security_group"].lower().startswith("sg-")                                                                          # 보안 그룹 이름은 AWS 예약 접두어가 아니다


def test_widening_the_role_pattern_back_to_sg_star_is_caught_by_the_operational_role_cases():
    import copy
    from server_guard.start_policy_cases import CASES
    weak = copy.deepcopy(POLICY)
    for st in weak["Statement"]:
        if st["Effect"] == "Allow":
            res = st["Resource"] if isinstance(st["Resource"], list) else [st["Resource"]]
            res = [r.replace("role/server-guard/sg-*-ssm-role*", "role/sg-*").replace("instance-profile/server-guard/sg-*-ssm-profile*", "instance-profile/sg-*") for r in res]
            st["Resource"] = res if isinstance(st["Resource"], list) else res[0]
    weak["Statement"] = [s for s in weak["Statement"] if s["Sid"] != "DenyTouchingOperationalRoles"]
    assert {c.id for c in CASES if evaluate(weak, c) != c.expect} >= {"D40", "D41", "D42", "D45", "D46"}


def test_dropping_the_path_namespace_is_caught_by_the_existing_resource_cases():
    """리뷰 #64 3-1: 정책에서 `/server-guard/` 경로를 빼면(v01 모양으로 돌아가면) 이미 있던 같은 이름 모양의 역할·프로파일이 다시 건드려진다 — 사례표가 잡아야 한다."""
    import copy
    from server_guard.start_policy_cases import CASES
    weak = copy.deepcopy(POLICY)
    for st in weak["Statement"]:
        if st["Effect"] == "Allow":
            res = st["Resource"] if isinstance(st["Resource"], list) else [st["Resource"]]
            res = [r.replace("/server-guard/", "/") for r in res]
            st["Resource"] = res if isinstance(st["Resource"], list) else res[0]
    caught = {c.id for c in CASES if evaluate(weak, c) != c.expect}
    assert caught >= {"D51", "D52", "D53", "D54", "D55", "D56", "D57", "D58"}, caught


def test_removing_the_retag_denies_is_caught_by_the_other_environment_cases():
    """다른 환경(env=prod) 태그가 이미 붙은 역할의 태그 덮어쓰기·지우기를 막는 Deny를 빼면 사례표가 잡는다(경로 안 자원이라 경로만으로는 막히지 않는 경우)."""
    import copy
    from server_guard.start_policy_cases import CASES
    weak = copy.deepcopy(POLICY)
    weak["Statement"] = [s for s in weak["Statement"] if not s["Sid"].startswith("DenyRetaggingRolesOfOtherEnvironments")]
    caught = {c.id for c in CASES if evaluate(weak, c) != c.expect}
    assert caught >= {"D59", "D60"}, caught                                                   # D61(태그 지우기)은 허용 문장이 없어 어차피 거부 — 사례로만 둔다


def test_the_previous_start_policy_v01_file_is_kept_unchanged_as_the_record_of_what_was_applied():
    import hashlib
    digest = hashlib.sha256((DIR / "IAM정책-시작용-v01.json").read_bytes()).hexdigest()
    assert digest.startswith("26da8175fc1a"), "v01은 이미 적용된 버전의 기록이다 — 고치지 말고 새 버전(v02~)을 만든다"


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
    role = "arn:aws:iam::123456789012:role/server-guard/sg-todo-app-ssm-role"
    ctx = {"aws:RequestTag/env": ["test"], "aws:RequestTag/created-by": ["agent"], "iam:PermissionsBoundary": [forged]}
    case = Case("T1", "iam:CreateRole", role, ctx, "deny", "가짜 경계 ARN")
    assert evaluate(POLICY, case) == "deny"
    old = copy.deepcopy(POLICY)   # 문자열 연산자로 되돌리면 같은 입력이 허용되어 버린다(연산자를 되돌리는 변경을 이 시험이 잡는다)
    cond = next(s for s in old["Statement"] if s["Sid"] == "CreateAccessRoleWithBoundary")["Condition"]
    cond["StringLike"] = cond.pop("ArnLike")
    assert evaluate(old, case) == "allow"


def test_terminating_a_session_is_allowed_only_for_the_callers_own_session():
    """자동 리뷰 #64: 실행기는 세션 시작 직후 `ssm:TerminateSession`을 반드시 부르는데 사례표에 없었다. 허용 1건·거부 2건을 넣었다."""
    by_id = {c.id: c for c in CASES}
    assert by_id["A29"].expect == "allow" and by_id["D49"].expect == "deny" and by_id["D50"].expect == "deny"
    assert all(c.action == "ssm:TerminateSession" for c in (by_id["A29"], by_id["D49"], by_id["D50"]))


def test_dropping_the_session_owner_condition_is_caught_by_the_termination_cases():
    import copy
    weak = copy.deepcopy(POLICY)
    st = next(s for s in weak["Statement"] if s["Sid"] == "TerminateOnlyOwnSessions")
    st.pop("Condition")                                                              # 소유 조건이 빠지면 남의 세션도 끊을 수 있다
    assert {c.id for c in CASES if evaluate(weak, c) != c.expect} >= {"D49", "D50"}


# ---------- 자동 리뷰 #64: 시뮬레이터는 저장소 JSON을 계산할 뿐이라, 역할에 실제로 붙은 정책과의 동일성을 따로 본다 ----------
class _FakeIam:
    def __init__(self, doc=None, error=None, names=None, list_error=None, managed=None, managed_error=None, managed_pages=None):
        self.doc, self.error, self.calls = doc, error, []
        self.names, self.list_error = (["sg-start-v03"] if names is None else names), list_error
        self.managed, self.managed_error, self.managed_pages = (managed or []), managed_error, managed_pages

    def list_attached_role_policies(self, RoleName, Marker=None):
        if self.managed_error:
            from botocore.exceptions import ClientError
            raise ClientError({"Error": {"Code": self.managed_error, "Message": "x"}}, "ListAttachedRolePolicies")
        if self.managed_pages is not None:                                              # 쪽 나눔 흉내: [(정책들, 다음 쪽 표시 또는 None, 잘렸나)]
            items, marker, truncated = self.managed_pages[0 if Marker is None else int(Marker)]
            return {"AttachedPolicies": [{"PolicyName": n, "PolicyArn": f"arn:aws:iam::aws:policy/{n}"} for n in items], "IsTruncated": truncated, **({"Marker": marker} if marker else {})}
        return {"AttachedPolicies": [{"PolicyName": n, "PolicyArn": f"arn:aws:iam::aws:policy/{n}"} for n in self.managed], "IsTruncated": False}

    def list_role_policies(self, RoleName, Marker=None):
        if self.list_error:
            from botocore.exceptions import ClientError
            raise ClientError({"Error": {"Code": self.list_error, "Message": "x"}}, "ListRolePolicies")
        return {"PolicyNames": list(self.names), "IsTruncated": False}

    def get_role_policy(self, RoleName, PolicyName):
        self.calls.append((RoleName, PolicyName))
        if self.error:
            from botocore.exceptions import ClientError
            raise ClientError({"Error": {"Code": self.error, "Message": "x"}}, "GetRolePolicy")
        return {"RoleName": RoleName, "PolicyName": PolicyName, "PolicyDocument": self.doc}


def test_an_attached_policy_identical_to_the_repository_file_passes():
    from server_guard.l2_start_policy_check import check_attachment
    iam = _FakeIam(doc=json.loads(json.dumps(POLICY)))
    a = check_attachment(POLICY, iam=iam)
    assert a.ok and a.status == "same" and a.detail == [] and iam.calls == [("sg-start-test", "sg-start-v03")]   # 승인한 역할·정책 이름만 읽는다


def test_another_inline_policy_attached_next_to_the_approved_one_is_not_a_pass():
    """리뷰 #64 재검토 권고: 본문이 같아도 다른 인라인 정책(예: 옛 v01)이 함께 붙어 있으면 허용이 합쳐진다 — 같은 정책 하나만 있어야 같다."""
    from server_guard.l2_start_policy_check import check_attachment
    a = check_attachment(POLICY, iam=_FakeIam(doc=json.loads(json.dumps(POLICY)), names=["sg-start-v03", "sg-start-testPolicy"]))
    assert not a.ok and a.status == "different" and any("sg-start-testPolicy" in d for d in a.detail), a
    only_old = check_attachment(POLICY, iam=_FakeIam(doc=json.loads(json.dumps(POLICY)), names=["sg-start-testPolicy"]))
    assert not only_old.ok


@pytest.mark.parametrize("code", ["AccessDenied", "Throttling"])
def test_when_the_inline_policy_list_cannot_be_read_the_attachment_is_unverified_and_not_a_pass(code):
    from server_guard.l2_start_policy_check import check_attachment
    a = check_attachment(POLICY, iam=_FakeIam(doc=json.loads(json.dumps(POLICY)), list_error=code))
    assert a.status == "unreadable" and not a.ok and "iam:ListRolePolicies" in a.detail[0] and code in a.detail[0]


def test_key_order_whitespace_and_one_item_lists_do_not_make_policies_differ_but_content_does():
    from server_guard.l2_start_policy_check import compare_policies
    a = {"Version": "2012-10-17", "Statement": [{"Sid": "S", "Effect": "Allow", "Action": ["ec2:Describe*"], "Resource": "*"}]}
    b = {"Statement": [{"Resource": ["*"], "Action": "ec2:Describe*", "Sid": "S", "Effect": "Allow"}], "Version": "2012-10-17"}
    assert compare_policies(a, b, "file").ok
    c = {"Version": "2012-10-17", "Statement": [{"Sid": "S", "Effect": "Allow", "Action": ["ec2:*"], "Resource": "*"}]}
    assert not compare_policies(a, c, "file").ok


def test_an_older_or_weakened_attached_policy_is_reported_by_statement_name_and_is_not_a_pass():
    """운영 역할 보호 Deny가 빠진 옛 판이 붙어 있어도 저장소 JSON만 계산하는 시뮬레이터는 합격을 낸다 — 동일성 비교가 이를 잡아야 한다."""
    import copy
    from datetime import datetime, timezone
    from server_guard.l2_start_policy_check import check_attachment, report_markdown, run_cases
    old = copy.deepcopy(POLICY)
    old["Statement"] = [s for s in old["Statement"] if s["Sid"] != "DenyTouchingOperationalRoles"]
    a = check_attachment(POLICY, iam=_FakeIam(doc=old))
    assert not a.ok and a.status == "different" and "저장소에만 있는 문: DenyTouchingOperationalRoles" in a.detail
    outcomes = run_cases(_fake_simulator(POLICY))                                    # 사례는 전부 맞아도
    text = report_markdown(outcomes, started=datetime.now(timezone.utc), attachment=a)
    assert "합격 아님 ❌" in text and "다름 ❌" in text and "DenyTouchingOperationalRoles" in text


@pytest.mark.parametrize("code", ["AccessDenied", "NoSuchEntity", "Throttling"])
def test_when_the_attached_policy_cannot_be_read_it_is_unverified_and_not_a_pass(code):
    from datetime import datetime, timezone
    from server_guard.l2_start_policy_check import check_attachment, report_markdown, run_cases
    a = check_attachment(POLICY, iam=_FakeIam(error=code))
    assert a.status == "unreadable" and not a.ok and code in a.detail[0] and "--attached-policy-file" in a.detail[0]
    text = report_markdown(run_cases(_fake_simulator(POLICY)), started=datetime.now(timezone.utc), attachment=a)
    assert "합격 아님 ❌" in text and "확인하지 못함" in text


def _admin_lists(tmp_path, inline=("sg-start-v03",), managed=()):
    """계정 관리자가 `aws iam list-role-policies`·`list-attached-role-policies`로 받은 결과 파일 두 개."""
    a, b = tmp_path / "inline.json", tmp_path / "managed.json"
    a.write_text(json.dumps({"PolicyNames": list(inline)}), encoding="utf-8")
    b.write_text(json.dumps({"AttachedPolicies": [{"PolicyName": n, "PolicyArn": f"arn:aws:iam::aws:policy/{n}"} for n in managed]}), encoding="utf-8")
    return str(a), str(b)


def test_an_admin_exported_get_role_policy_result_can_be_compared_and_is_labeled_a_snapshot(tmp_path):
    from datetime import datetime, timezone
    from urllib.parse import quote
    from server_guard.l2_start_policy_check import check_attachment, report_markdown, run_cases
    cli = tmp_path / "cli.json"
    cli.write_text(json.dumps({"RoleName": "sg-start-test", "PolicyName": "sg-start-v03", "PolicyDocument": POLICY}), encoding="utf-8")
    encoded = tmp_path / "enc.json"
    encoded.write_text(json.dumps({"RoleName": "sg-start-test", "PolicyName": "sg-start-v03", "PolicyDocument": quote(json.dumps(POLICY))}), encoding="utf-8")   # URL 인코딩된 문서
    inline_f, managed_f = _admin_lists(tmp_path)
    for f in (cli, encoded):
        a = check_attachment(POLICY, file=str(f), inline_file=inline_f, managed_file=managed_f)
        assert a.ok and a.source == "file", f.name
    text = report_markdown(run_cases(_fake_simulator(POLICY)), started=datetime.now(timezone.utc), attachment=check_attachment(POLICY, file=str(cli), inline_file=inline_f, managed_file=managed_f))
    assert "스냅샷" in text and "확인하지 못했다 ⬜" in text                              # 직접 읽은 것이 아니라 관리자 제공 스냅샷임을 결과에 남긴다


def test_a_policy_document_alone_a_wrong_role_or_policy_name_or_the_repository_file_itself_is_refused(tmp_path):
    """자동 리뷰 #64(2차): 정책 본문만 받으면 저장소 파일을 다시 넘겨도 합격한다 — 역할·정책 이름이 있는 CLI 결과만 받고 저장소 파일 자체는 거부한다."""
    from server_guard.l2_start_policy_check import check_attachment
    bare = tmp_path / "bare.json"
    bare.write_text(json.dumps(POLICY), encoding="utf-8")
    wrong_role = tmp_path / "wrong_role.json"
    wrong_role.write_text(json.dumps({"RoleName": "sg-cleanup-test", "PolicyName": "sg-start-v03", "PolicyDocument": POLICY}), encoding="utf-8")
    wrong_name = tmp_path / "wrong_name.json"
    wrong_name.write_text(json.dumps({"RoleName": "sg-start-test", "PolicyName": "other", "PolicyDocument": POLICY}), encoding="utf-8")
    for f in (bare, wrong_role, wrong_name):
        a = check_attachment(POLICY, file=str(f))
        assert a.status == "unreadable" and not a.ok, f.name
    assert "정책 문서만" in check_attachment(POLICY, file=str(bare)).detail[0]
    repo_copy = tmp_path / "IAM정책-시작용-v02.json"
    repo_copy.write_text(json.dumps({"RoleName": "sg-start-test", "PolicyName": "sg-start-v03", "PolicyDocument": POLICY}), encoding="utf-8")
    same = check_attachment(POLICY, file=str(repo_copy), local_path=repo_copy)       # 비교할 파일이 저장소 정책 파일 자체
    assert same.status == "unreadable" and "자기 자신" in same.detail[0]
    broken = tmp_path / "broken.json"
    broken.write_text("{not json", encoding="utf-8")
    assert check_attachment(POLICY, file=str(broken)).status == "unreadable"
    assert check_attachment(POLICY, file=str(tmp_path / "missing.json")).status == "unreadable"


def test_a_cli_result_whose_document_differs_from_the_repository_file_is_not_a_pass(tmp_path):
    import copy
    from server_guard.l2_start_policy_check import check_attachment
    old = copy.deepcopy(POLICY)
    old["Statement"] = [s for s in old["Statement"] if s["Sid"] != "DenyTouchingOperationalRoles"]
    f = tmp_path / "old.json"
    f.write_text(json.dumps({"RoleName": "sg-start-test", "PolicyName": "sg-start-v03", "PolicyDocument": old}), encoding="utf-8")
    a = check_attachment(POLICY, file=str(f))
    assert a.status == "different" and not a.ok and "저장소에만 있는 문: DenyTouchingOperationalRoles" in a.detail


def test_the_report_without_an_attachment_check_keeps_the_old_pass_wording_for_the_v03_set():
    from datetime import datetime, timezone
    from server_guard.l2_start_policy_check import report_markdown, run_cases
    assert "합격 ✅" in report_markdown(run_cases(_fake_simulator(POLICY)), started=datetime.now(timezone.utc))



def test_every_iam_and_ec2_read_the_adapter_actually_makes_is_allowed_by_the_start_policy(moto_world):
    """자동 리뷰 #64 3차: 재확인이 `iam:ListRolePolicies`를 부르는데 시작용 정책에 없어, 실제 AWS에서는 역할을 만든 직후 멈춘다(moto는 권한을 검사하지 않아 못 잡는다).
    어댑터가 접속용 자원을 만들고·읽고·재확인하고·정리하면서 **실제로 부르는** IAM·EC2 읽기 동작(Get/List/Describe)을 모두 모아 정책과 대조한다."""
    from server_guard.model import ResourceSpec
    from server_guard.provision import SSM_POLICY_ARN, _post_check
    from server_guard.start_policy_cases import Case
    from test_boto3_access_resources import PROFILE as P_NAME, ROLE as R_NAME, SG as S_NAME, IamWithManagedPolicies, spec
    cloud = moto_world
    seen: set[str] = set()

    def record(model, **kw):
        seen.add(f"{model.service_model.endpoint_prefix}:{model.name}")
    cloud.iam.meta.events.register("before-call.iam", record)
    cloud.ec2.meta.events.register("before-call.ec2", record)
    cloud.iam = IamWithManagedPolicies(cloud.iam)
    specs = [spec("security_group", S_NAME, ingress=[], egress_ports=[443]),
             spec("role", R_NAME, trust_service="ec2.amazonaws.com", managed_policy_arns=[SSM_POLICY_ARN]),
             spec("instance_profile", P_NAME, role=R_NAME)]
    ids = [cloud.create(s) for s in specs]
    for s, rid in zip(specs, ids):
        cloud.get(rid)
        _post_check(cloud, s, rid)
    cloud.list_inventory(["security_group", "instance_profile", "role", "instance", "volume"])
    reads = sorted(a for a in seen if a.split(":")[0] in ("iam", "ec2") and a.split(":")[1].startswith(("Get", "List", "Describe")))
    assert "iam:ListRolePolicies" in reads, reads                                       # 시험이 실제로 그 호출을 잡았다(빈 검사 방지)
    denied = [a for a in reads if evaluate(POLICY, Case("R", a, "*", {}, "allow", "")) != "allow"]
    assert denied == [], f"정책이 허용하지 않는 읽기 호출: {denied}"


def test_the_replacement_guide_removes_the_old_policy_before_attaching_the_new_one_because_both_cannot_fit():
    """리뷰 #64 재검토 2-2: 인라인 정책 한도는 역할에 붙은 정책 **합계**에 적용된다. 옛 v01과 새 v02를 합치면 한도를 넘으므로, 가이드는 먼저 떼고 붙여야 한다."""
    size = lambda p: len("".join(json.dumps(json.loads((DIR / p).read_text(encoding="utf-8"))).split()))
    v02, v03 = size("IAM정책-시작용-v02.json"), size("IAM정책-시작용-v03.json")
    assert v02 <= 10240 and v03 <= 10240 and v02 + v03 > 10240, (v02, v03)             # 둘 다 따로는 들어가지만 함께는 못 들어간다
    guide = (DIR.parents[1] / "05_execution" / "guides" / "시작-시험-실행-가이드-20261127.md").read_text(encoding="utf-8")
    section = guide[guide.index("**2-2-1."):guide.index("**2-3.")]
    assert section.index("delete-role-policy") < section.index("put-role-policy --role-name $ROLE --policy-name sg-start-v03")   # 떼고 → 붙인다
    assert "sg-start-testPolicy" in section and "백업" in section and "list-role-policies" in section and "복구" in section
    assert "sg-start-v01" not in guide.split("**2-2-1.")[1].split("**2-3.")[0].replace("`sg-start-v01`이 아니다", "")             # 실제 이름이 아닌 옛 가정 이름을 명령에 쓰지 않는다


# ---------- 자동 리뷰 #64(5차): 역할에 붙은 **관리형 정책**도 허용을 합친다 — 인라인 정책만 보면 추가 관리형 정책이 있어도 합격한다 ----
def _same_doc():
    return json.loads(json.dumps(POLICY))


def test_an_extra_managed_policy_next_to_the_approved_inline_policy_is_not_a_pass():
    from server_guard.l2_start_policy_check import check_attachment
    a = check_attachment(POLICY, iam=_FakeIam(doc=_same_doc(), managed=["AmazonRDSFullAccess"]))
    assert not a.ok and a.status == "different" and any("AmazonRDSFullAccess" in d and "관리형" in d for d in a.detail), a


def test_managed_policies_on_a_later_page_are_not_missed():
    from server_guard.l2_start_policy_check import check_attachment
    a = check_attachment(POLICY, iam=_FakeIam(doc=_same_doc(), managed_pages=[([], "1", True), (["AdministratorAccess"], None, False)]))
    assert not a.ok and any("AdministratorAccess" in d for d in a.detail), a


def test_a_truncated_managed_policy_list_without_a_next_page_marker_is_unverified():
    from server_guard.l2_start_policy_check import check_attachment
    a = check_attachment(POLICY, iam=_FakeIam(doc=_same_doc(), managed_pages=[([], None, True)]))
    assert a.status == "unreadable" and not a.ok


@pytest.mark.parametrize("code", ["AccessDenied", "Throttling"])
def test_when_the_managed_policy_list_cannot_be_read_the_attachment_is_unverified(code):
    from server_guard.l2_start_policy_check import check_attachment
    a = check_attachment(POLICY, iam=_FakeIam(doc=_same_doc(), managed_error=code))
    assert a.status == "unreadable" and not a.ok and "iam:ListAttachedRolePolicies" in a.detail[0] and code in a.detail[0]


def test_a_clean_role_with_exactly_the_approved_inline_policy_and_no_managed_policy_passes():
    from server_guard.l2_start_policy_check import check_attachment
    assert check_attachment(POLICY, iam=_FakeIam(doc=_same_doc())).ok


def test_the_admin_file_method_needs_all_three_results_and_checks_the_two_lists(tmp_path):
    """관리자 제공 방식도 `get-role-policy`·`list-role-policies`·`list-attached-role-policies` 세 결과가 모두 있어야 성공한다(권고 반영)."""
    from server_guard.l2_start_policy_check import check_attachment
    body = tmp_path / "body.json"
    body.write_text(json.dumps({"RoleName": "sg-start-test", "PolicyName": "sg-start-v03", "PolicyDocument": POLICY}), encoding="utf-8")
    inline_ok, managed_ok = _admin_lists(tmp_path)
    missing = check_attachment(POLICY, file=str(body))                                             # 목록 두 개가 없다
    assert missing.status == "unreadable" and "list-role-policies" in missing.detail[0] and "list-attached-role-policies" in missing.detail[0]
    assert check_attachment(POLICY, file=str(body), inline_file=inline_ok).status == "unreadable"       # 하나만 있어도 부족하다
    assert check_attachment(POLICY, file=str(body), inline_file=inline_ok, managed_file=managed_ok).ok
    inline_bad, managed_bad = _admin_lists(tmp_path / "x" if (tmp_path / "x").mkdir() is None else tmp_path, inline=("sg-start-v03", "sg-start-testPolicy"), managed=("AmazonRDSFullAccess",))
    a = check_attachment(POLICY, file=str(body), inline_file=inline_bad, managed_file=managed_ok)
    assert a.status == "different" and any("sg-start-testPolicy" in d for d in a.detail)
    b = check_attachment(POLICY, file=str(body), inline_file=inline_ok, managed_file=managed_bad)
    assert b.status == "different" and any("AmazonRDSFullAccess" in d for d in b.detail)
    shape = tmp_path / "shape.json"
    shape.write_text(json.dumps({"unexpected": []}), encoding="utf-8")
    assert check_attachment(POLICY, file=str(body), inline_file=str(shape), managed_file=managed_ok).status == "unreadable"


def test_the_admin_file_method_is_not_a_pass_when_the_approved_policy_is_missing_from_the_role_list(tmp_path):
    """자동 리뷰 #64 6차: 관리자가 예전에 받은 정상 `get-role-policy` 파일과, 정책이 지워진 뒤 받은 `PolicyNames=[]` 목록을 함께 주면 '다른 정책 없음'으로만 읽혀 합격했다.
    승인한 정책이 목록에 **정확히 하나** 있어야 한다."""
    from server_guard.l2_start_policy_check import check_attachment
    body = tmp_path / "body.json"
    body.write_text(json.dumps({"RoleName": "sg-start-test", "PolicyName": "sg-start-v03", "PolicyDocument": POLICY}), encoding="utf-8")
    _, managed_ok = _admin_lists(tmp_path)
    for names in ([], ["sg-start-testPolicy"]):                                                    # 승인한 정책이 없다(비었거나 다른 이름뿐)
        sub = tmp_path / f"n{len(names)}"
        sub.mkdir()
        inline_f, _ = _admin_lists(sub, inline=tuple(names))
        a = check_attachment(POLICY, file=str(body), inline_file=inline_f, managed_file=managed_ok)
        assert a.status == "different" and not a.ok and any("sg-start-v03" in d and "없다" in d for d in a.detail), (names, a)
    sub = tmp_path / "dup"
    sub.mkdir()
    inline_f, _ = _admin_lists(sub, inline=("sg-start-v03", "sg-start-v03"))                       # 같은 이름이 두 번 — 정확히 하나가 아니다
    assert not check_attachment(POLICY, file=str(body), inline_file=inline_f, managed_file=managed_ok).ok


def test_the_exit_code_fails_when_the_approved_policy_is_missing_even_if_every_case_matches(tmp_path):
    from server_guard.l2_start_policy_check import check_attachment, exit_code
    body = tmp_path / "body.json"
    body.write_text(json.dumps({"RoleName": "sg-start-test", "PolicyName": "sg-start-v03", "PolicyDocument": POLICY}), encoding="utf-8")
    inline_f, managed_f = _admin_lists(tmp_path, inline=())                                       # 정책이 지워진 뒤 받은 빈 목록
    assert exit_code([], check_attachment(POLICY, file=str(body), inline_file=inline_f, managed_file=managed_f)) == 1
    inline_ok, managed_ok = _admin_lists(tmp_path / "ok" if (tmp_path / "ok").mkdir() is None else tmp_path)
    assert exit_code([], check_attachment(POLICY, file=str(body), inline_file=inline_ok, managed_file=managed_ok)) == 0
    assert exit_code(["어긋난 사례"], None) == 1


# ---- #130 자동 리뷰: 전용 프로파일·호출자 확인(정책 시뮬레이터는 호출자 자격을 그대로 쓰므로 관리자 자격이면 권한 없이도 통과한다) ----
def _policy_main_env(monkeypatch, *, profile, identity):
    """실제 AWS 없이 `main`의 앞부분만 돌린다 — 세션 생성·STS 응답을 가짜로 바꾸고, 어디까지 갔는지(`seen`)를 돌려준다."""
    from server_guard import l2_start_policy_check as m
    seen = {"profiles": [], "iam_called": False}

    class _Sts:
        def get_caller_identity(self):
            return identity

    class _Session:
        def __init__(self, profile_name=None, region_name=None):
            seen["profiles"].append(profile_name)

        def client(self, name):
            if name == "sts":
                return _Sts()
            seen["iam_called"] = True
            raise AssertionError("호출자 확인 전에 IAM을 부르면 안 된다")

    monkeypatch.setattr(m.boto3, "Session", _Session)
    monkeypatch.setattr(m, "DEFAULT_POLICY", DIR / "IAM정책-시작용-v03.json")   # 실행 위치와 무관하게 정책 파일을 찾는다
    monkeypatch.setenv("SERVER_GUARD_ALLOW_START_AWS", "1")
    monkeypatch.setenv("SERVER_GUARD_ACCOUNT_ID", "123456789012")
    monkeypatch.setenv("SERVER_GUARD_REGION", "ap-southeast-2")
    if profile is None:
        monkeypatch.delenv("SERVER_GUARD_AWS_PROFILE", raising=False)
    else:
        monkeypatch.setenv("SERVER_GUARD_AWS_PROFILE", profile)
    return m, seen


def test_the_policy_check_refuses_without_a_dedicated_profile_before_creating_any_session(monkeypatch):
    from server_guard.aws_session import SessionConfigError
    for missing in (None, ""):
        m, seen = _policy_main_env(monkeypatch, profile=missing, identity={"Account": "123456789012", "Arn": "arn:aws:iam::123456789012:user/sg-tester"})
        with pytest.raises(SessionConfigError, match="SERVER_GUARD_AWS_PROFILE"):
            m.main(["--approve"])
        assert seen["profiles"] == [] and not seen["iam_called"]        # 세션도 만들지 않았다(AWS 호출 없음)


def test_the_policy_check_refuses_a_caller_that_is_not_the_tester_user_even_in_the_right_account(monkeypatch):
    from server_guard.aws_session import SessionConfigError
    for arn in ("arn:aws:iam::123456789012:user/admin", "arn:aws:iam::123456789012:root", "arn:aws:sts::123456789012:assumed-role/sg-start-test/x"):
        m, seen = _policy_main_env(monkeypatch, profile="sg-tester", identity={"Account": "123456789012", "Arn": arn})
        with pytest.raises(SessionConfigError, match="시험 사용자"):
            m.main(["--approve"])
        assert seen["profiles"] == ["sg-tester"] and not seen["iam_called"]   # 정책 시뮬레이터(IAM)를 부르기 전에 멈췄다


def test_the_policy_check_still_refuses_a_different_account_first(monkeypatch):
    from server_guard.aws_session import SessionConfigError
    m, seen = _policy_main_env(monkeypatch, profile="sg-tester", identity={"Account": "999999999999", "Arn": "arn:aws:iam::999999999999:user/sg-tester"})
    with pytest.raises(SessionConfigError, match="계정"):
        m.main(["--approve"])
    assert not seen["iam_called"]
