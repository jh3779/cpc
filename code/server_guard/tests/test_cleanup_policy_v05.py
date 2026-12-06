"""정리용 IAM 정책 v05(`IAM정책-v05.json`, 서버 삭제 초안, D-099 3-B) 오프라인 검증 — 실제 AWS를 호출하지 않는다.

v05는 v04 위에서 **달라지는 것만** 담는다: ① 명시 거부 한 문장에서 `ec2:TerminateInstances`를 빼고 `env=test` 서버만 지우게 조건부로 연다(범위 밖은 명시 거부)
② 보호 설정·규칙 범위·보안 그룹 읽기 ③ 멈춘 서버의 백업 증명 태그 키를 스냅샷 생성에 허용. 서버가 **멈춰 있는지**는 IAM 조건 키가 없어(공식 참조 표에서 찾지 못함 ⚠️)
정책이 아니라 삭제 게이트가 강제한다. 보호를 켜고 푸는 `ModifyInstanceAttribute`·단독 볼륨 삭제·스냅샷 삭제는 그대로 막힌다.

확인하는 것: ① v04의 나머지 문장이 한 글자도 바뀌지 않았는지 ② 열린 권한이 정확히 이 목록뿐인지 ③ 사례표(`V05_CASES`)와 v03·v04의 기존 기대가 로컬 판정기로 모두 맞는지(서버 종료 한 사례만 의도적으로 뒤집힘)
④ 명시 거부가 **다른 정책이 허용해도** 범위 밖 종료를 막는지 ⑤ 정책이 코드가 실제로 부르는 읽기·붙이는 태그 키와 맞는지 ⑥ 크기 ⑦ 시드니 판으로 리전 코드를 바꿔도 같은지.
한계(정직하게): 로컬 판정기는 AWS 판정이 아니다 — **합격 판정은 소유자 자격의 정책 시뮬레이터**이고 아직 돌리지 않았다 ⬜. 정책은 아직 계정에 적용하지 않았다 ⬜(적용·고정 해시는 소유자 몫)."""
from __future__ import annotations

import copy
import hashlib
import json
import re
from pathlib import Path

import pytest

from dataclasses import replace

from server_guard.start_policy_cases import V03_CASES, V03_REGION, V04_CASES, V05_CASES, evaluate

DIR = Path(__file__).resolve().parents[3] / "docs" / "02_technical-design" / "policies"
V04 = json.loads((DIR / "IAM정책-v04.json").read_text(encoding="utf-8"))
V05 = json.loads((DIR / "IAM정책-v05.json").read_text(encoding="utf-8"))
DENY_SID = "DenyDestructiveAndIdentityChanges"
ADDED_SIDS = ["ReadProtectionRuleScopeAndSecurityGroups", "TerminateOnlyEnvTestInstances", "DenyTerminateOutsideEnvTest", "DenyTerminateOutsideHomeRegion",
              "CreateSnapshotObjectWithStopProofTags"]
ADDED_ACTIONS = {"ec2:DescribeInstanceAttribute", "ec2:DescribeSecurityGroups", "rbin:GetRule", "ec2:TerminateInstances"}


def by_sid(policy, sid):
    return next(s for s in policy["Statement"] if s["Sid"] == sid)


def allowed_actions(policy):
    out = set()
    for s in policy["Statement"]:
        if s["Effect"] == "Allow":
            acts = s["Action"]
            out.update([acts] if isinstance(acts, str) else acts)
    return out


# ---------------------------------------------------------------- v04 대비 바뀐 것
def test_v05_changes_only_the_one_deny_statement_and_adds_the_new_ones_after_the_rest():
    n = len(V04["Statement"])
    changed = [a["Sid"] for a, b in zip(V04["Statement"], V05["Statement"][:n]) if a != b]
    assert changed == [DENY_SID]                                                       # v04의 나머지 27개 문장은 한 글자도 바뀌지 않았다
    assert [s["Sid"] for s in V05["Statement"][n:]] == ADDED_SIDS
    assert len({s["Sid"] for s in V05["Statement"]}) == len(V05["Statement"])


def test_the_only_change_to_the_deny_statement_is_dropping_terminate_instances():
    old, new = by_sid(V04, DENY_SID), by_sid(V05, DENY_SID)
    assert [a for a in old["Action"] if a != "ec2:TerminateInstances"] == new["Action"]
    assert {k: v for k, v in old.items() if k != "Action"} == {k: v for k, v in new.items() if k != "Action"}
    assert "ec2:ModifyInstanceAttribute" in new["Action"]                              # 보호를 켜지도 풀지도 않는다
    assert {"ec2:RunInstances", "ec2:DeleteSnapshot", "ec2:DeleteTags", "logs:DeleteLogGroup"} <= set(new["Action"])


def test_the_newly_allowed_actions_are_exactly_the_reviewed_list():
    assert allowed_actions(V05) - allowed_actions(V04) == ADDED_ACTIONS
    assert allowed_actions(V04) - allowed_actions(V05) == set()                        # 허용을 빼지 않았다


# ---------------------------------------------------------------- 사례표
@pytest.mark.parametrize("case", V05_CASES, ids=[c.id for c in V05_CASES])
def test_the_local_evaluator_agrees_with_every_v05_expectation(case):
    assert evaluate(V05, case) == case.expect, f"{case.id} {case.action} {case.resource} — {case.note}"


def test_the_case_table_has_unique_ids_and_covers_allowed_and_denied():
    assert len({c.id for c in V05_CASES}) == len(V05_CASES)
    assert len([c for c in V05_CASES if c.expect == "allow"]) >= 7 and len([c for c in V05_CASES if c.expect == "deny"]) >= 9


@pytest.mark.parametrize("case", [c for c in [*V03_CASES, *V04_CASES] if c.action != "ec2:TerminateInstances"], ids=lambda c: c.id)
def test_v05_still_meets_every_earlier_expectation_except_terminating_a_server(case):
    assert evaluate(V05, case) == case.expect, f"{case.id} {case.action} — {case.note}"


def home_region(case):
    """종료 사례는 요청 리전을 서울로 명시해 평가한다 — 판정기의 기본 요청 리전은 시드니라 명시하지 않으면 리전 거부가 먼저 걸려 태그 조건을 가린다."""
    return replace(case, context={**case.context, "aws:RequestedRegion": [V03_REGION]}) if case.action == "ec2:TerminateInstances" else case


def test_the_one_intentional_reversal_is_terminating_an_env_test_server():
    flipped = [c for c in map(home_region, [*V03_CASES, *V04_CASES]) if evaluate(V05, c) != c.expect]
    assert [(c.id, c.action, c.expect, evaluate(V05, c)) for c in flipped] == [("V30", "ec2:TerminateInstances", "deny", "allow")]


# ---------------------------------------------------------------- 서버 종료의 범위
def test_terminate_is_allowed_only_for_env_test_servers_in_the_region_and_never_with_a_wildcard():
    st = by_sid(V05, "TerminateOnlyEnvTestInstances")
    assert st["Effect"] == "Allow" and st["Action"] == "ec2:TerminateInstances"
    assert st["Resource"] == "arn:aws:ec2:ap-northeast-2:*:instance/*"
    assert st["Condition"] == {"StringEquals": {"aws:ResourceTag/env": "test"}}
    for s in V05["Statement"]:
        acts = s["Action"] if isinstance(s["Action"], list) else [s["Action"]]
        if s["Effect"] == "Allow" and "ec2:TerminateInstances" in acts:
            assert s["Sid"] == "TerminateOnlyEnvTestInstances"                          # 종료를 허용하는 문장은 이것 하나뿐이다


def test_the_explicit_deny_still_blocks_out_of_scope_terminates_even_if_another_policy_allows_them():
    """역할에 다른 정책이 종료를 넓게 허용해도(예: 실수로 붙은 정책) 범위 밖 종료는 명시 거부가 막는다 — 이 문장을 빼면 사례가 뒤집힌다."""
    wide = copy.deepcopy(V05)
    wide["Statement"].append({"Sid": "OopsAnotherPolicy", "Effect": "Allow", "Action": "ec2:TerminateInstances", "Resource": "*"})
    cases = {c.id: c for c in V05_CASES if c.id in ("Y10", "Y11", "Y12")}
    assert {i: evaluate(wide, c) for i, c in cases.items()} == {"Y10": "deny", "Y11": "deny", "Y12": "deny"}      # 태그 밖(운영·무태그)과 리전 밖(#297 자동 리뷰) 모두
    no_tag_deny = copy.deepcopy(wide)
    no_tag_deny["Statement"] = [s for s in no_tag_deny["Statement"] if s["Sid"] != "DenyTerminateOutsideEnvTest"]
    assert {i: evaluate(no_tag_deny, c) for i, c in cases.items()} == {"Y10": "allow", "Y11": "allow", "Y12": "deny"}   # 태그 거부는 태그 사례만 지킨다
    no_region_deny = copy.deepcopy(wide)
    no_region_deny["Statement"] = [s for s in no_region_deny["Statement"] if s["Sid"] != "DenyTerminateOutsideHomeRegion"]
    assert {i: evaluate(no_region_deny, c) for i, c in cases.items()} == {"Y10": "deny", "Y11": "deny", "Y12": "allow"}  # 리전 거부는 리전 사례만 지킨다


def test_the_region_deny_is_a_separate_statement_pinned_to_the_same_region_as_the_terminate_allow():
    """태그 조건과 한 문장에 합치면 두 조건이 **모두** 어긋날 때만 거부된다 — 그래서 별도 문장이다. 허용문의 리전과 어긋나지 않게 같은 값을 쓴다."""
    deny, allow = by_sid(V05, "DenyTerminateOutsideHomeRegion"), by_sid(V05, "TerminateOnlyEnvTestInstances")
    assert deny["Effect"] == "Deny" and deny["Action"] == "ec2:TerminateInstances" and deny["Resource"] == "*"
    assert deny["Condition"] == {"StringNotEquals": {"aws:RequestedRegion": V03_REGION}}
    assert f":{V03_REGION}:" in allow["Resource"]
    assert "Condition" in by_sid(V05, "DenyTerminateOutsideEnvTest") and "aws:RequestedRegion" not in json.dumps(by_sid(V05, "DenyTerminateOutsideEnvTest"))


def test_weakening_v05_is_caught_by_the_cases():
    no_modify_deny = copy.deepcopy(V05)
    for s in no_modify_deny["Statement"]:
        if s["Sid"] == DENY_SID:
            s["Action"] = [a for a in s["Action"] if a != "ec2:ModifyInstanceAttribute"]
    assert {c.id for c in V05_CASES if evaluate(no_modify_deny, c) != c.expect} == set()          # 허용 문이 없으니 묵시 거부로 남는다 — 명시 거부를 빼도 사례는 그대로여야 하고
    plus_allow = copy.deepcopy(no_modify_deny)
    plus_allow["Statement"].append({"Sid": "Oops", "Effect": "Allow", "Action": "ec2:ModifyInstanceAttribute", "Resource": "*"})
    assert {c.id for c in V05_CASES if evaluate(plus_allow, c) != c.expect} == {"Y20"}              # 다른 허용이 섞이면 명시 거부 없이는 뚫린다
    open_keys = copy.deepcopy(V05)
    for s in open_keys["Statement"]:
        if s["Sid"] == "CreateSnapshotObjectWithStopProofTags":
            del s["Condition"]["ForAllValues:StringEquals"]
    assert {c.id for c in V05_CASES if evaluate(open_keys, c) != c.expect} >= {"Y30"}                # 태그 키 제한을 지우면 사례가 잡는다
    open_env = copy.deepcopy(V05)
    for s in open_env["Statement"]:
        if s["Sid"] == "CreateSnapshotObjectWithStopProofTags":
            del s["Condition"]["StringEquals"]
    assert {c.id for c in V05_CASES if evaluate(open_env, c) != c.expect} >= {"Y31"}


# ---------------------------------------------------------------- 코드와의 일치
def test_the_tag_keys_and_reads_in_the_policy_match_what_the_code_uses():
    """코드와 정책이 어긋나면(한쪽만 바뀌면) 실제 AWS에서만 AccessDenied가 난다 — 문자열을 코드에서 직접 읽어 대조한다."""
    import server_guard.boto3_cloud as m
    import server_guard.executor as ex
    import server_guard.stop_proof as sp
    keys = by_sid(V05, "CreateSnapshotObjectWithStopProofTags")["Condition"]["ForAllValues:StringEquals"]["aws:TagKeys"]
    assert {sp.INSTANCE_TAG, sp.STARTED_TAG} <= set(keys)                              # 증명 태그 키는 상수에서 읽는다
    src = Path(ex.__file__).read_text(encoding="utf-8")
    assert '"env": "test", "cleanup-request-id": request_id' in src and {"env", "cleanup-request-id"} <= set(keys)
    adapter = "\n".join(f.read_text(encoding="utf-8") for f in sorted(Path(m.__file__).parent.glob("boto3_*.py")))
    for call, action in (("describe_instance_attribute", "ec2:DescribeInstanceAttribute"), ("describe_security_groups", "ec2:DescribeSecurityGroups"),
                         ("get_rule", "rbin:GetRule"), ("terminate_instances", "ec2:TerminateInstances")):
        assert call in adapter, f"어댑터가 {call}를 더 이상 부르지 않는다 — 정책의 {action}을 다시 본다"
        assert action in allowed_actions(V05)


def test_the_v04_file_itself_is_untouched():
    from server_guard.l2_start_policy_check import V04_SHA256
    assert hashlib.sha256((DIR / "IAM정책-v04.json").read_bytes()).hexdigest() == V04_SHA256       # v05는 새 파일이다 — v04는 적용·검증한 고정본 그대로


# ---------------------------------------------------------------- 크기·리전
def test_the_policy_size_needs_the_role_inline_slot_not_a_managed_policy():
    size = len(re.sub(r"\s", "", json.dumps(V05)))
    assert size <= 10240, size                       # 역할 인라인 정책 한도(공백 제외)
    assert size > 6144, size                         # 관리형 정책 한도를 넘으므로 역할 인라인으로 붙인다(v04와 같다)


def test_retargeting_v05_to_sydney_keeps_every_expectation():
    from server_guard.l2_start_policy_check import retarget
    text, cases = retarget((DIR / "IAM정책-v05.json").read_text(encoding="utf-8"), list(V05_CASES), V03_REGION, "ap-southeast-2")
    assert "ap-northeast-2" not in text and all("ap-northeast-2" not in c.resource for c in cases)
    sydney = json.loads(text)
    assert all(evaluate(sydney, c) == c.expect for c in cases)
