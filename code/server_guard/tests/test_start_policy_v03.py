"""시작용 IAM 정책 v03 + 신뢰 정책 v02 오프라인 검증 — #64 후속(실행별 세션 태그로 종료·삭제 범위 제한). 실제 AWS를 호출하지 않는다.

확인하는 것: ① v03이 v02의 문을 **한 글자도 바꾸지 않고** 거부문 둘만 더했는지(v02 파일은 그대로 둔다) ② 사례표(`START_V03_CASES`)가 로컬 판정기에서 전부 맞는지(다른 실행·세션 태그 없음·자원 태그 없음 포함)
③ 신뢰 정책이 `sts:TagSession`을 `provision-id` 태그만, MFA 조건과 함께 허용하는지 ④ 크기 한도.
한계(정직하게): 로컬 판정기는 AWS 판정이 아니다 — **합격 판정은 소유자 자격의 정책 시뮬레이터**(`l2_start_policy_check`)이고 아직 돌리지 않았다 ⬜. 정책 변수(`${aws:PrincipalTag/…}`)가 비었을 때의 AWS 동작은
명시 거부(`Null`)로 따로 막아 의존하지 않는다."""
from __future__ import annotations

import copy
import json
import re
from pathlib import Path

import pytest

from server_guard.start_policy_cases import CASES, RUN_GUARDED, START_V03_CASES, evaluate

DIR = Path(__file__).resolve().parents[3] / "docs" / "02_technical-design" / "policies"
V02 = json.loads((DIR / "IAM정책-시작용-v02.json").read_text(encoding="utf-8"))
V03 = json.loads((DIR / "IAM정책-시작용-v03.json").read_text(encoding="utf-8"))
TRUST_V01 = json.loads((DIR / "IAM신뢰정책-시작용-v01.json").read_text(encoding="utf-8"))
TRUST_V02 = json.loads((DIR / "IAM신뢰정책-시작용-v02.json").read_text(encoding="utf-8"))


def test_v03_keeps_every_v02_statement_unchanged_and_only_adds_the_run_scope_denies():
    old = {s["Sid"]: s for s in V02["Statement"]}
    new = {s["Sid"]: s for s in V03["Statement"]}
    assert all(new[sid] == st for sid, st in old.items())
    assert set(new) - set(old) == {"DenyOtherRunsResources", "DenyWithoutRunSessionTag", "DenyTaggingWithAnotherRunId"}
    for sid in ("DenyOtherRunsResources", "DenyWithoutRunSessionTag"):
        assert new[sid]["Effect"] == "Deny" and sorted(new[sid]["Action"]) == sorted(RUN_GUARDED)
    tag_guard = new["DenyTaggingWithAnotherRunId"]                 # 자동 리뷰 #78 2차: 세션은 자기 실행 ID로만 태그를 쓴다
    assert tag_guard["Effect"] == "Deny" and sorted(tag_guard["Action"]) == ["ec2:CreateTags", "iam:TagInstanceProfile", "iam:TagRole"]
    assert tag_guard["Condition"] == {"Null": {"aws:RequestTag/provision-id": "false"}, "StringNotEquals": {"aws:RequestTag/provision-id": "${aws:PrincipalTag/provision-id}"}}


@pytest.mark.parametrize("case", START_V03_CASES, ids=[c.id for c in START_V03_CASES])
def test_the_local_evaluator_agrees_with_every_v03_expectation(case):
    assert evaluate(V03, case) == case.expect, f"{case.id} {case.action} {case.resource} — {case.note}"


def test_every_v02_expectation_still_holds_when_the_session_belongs_to_the_resources_run():
    own = {c.id: c for c in START_V03_CASES}
    assert all(c.id in own for c in CASES)
    assert all(evaluate(V03, own[c.id]) == c.expect for c in CASES)


def test_v02_itself_would_allow_the_cross_run_cases_which_is_why_v03_exists():
    cross = [c for c in START_V03_CASES if c.id.startswith("R") and c.id[-1] in "abc"]
    assert len(cross) == 36                                          # 12개 동작(종료·삭제·분리·규칙 변경·역할 태그·정책 연결·프로파일 태그·제거·삭제) × 3종류
    assert all(evaluate(V02, c) == "allow" for c in cross)     # v02는 세 종류 모두(다른 실행·세션 태그 없음·자원 태그 없음) 통과시켰다 — v03은 모두 막는다
    assert all(evaluate(V03, c) == "deny" for c in cross)


def test_the_case_table_covers_every_guarded_action_in_all_four_situations():
    for action in RUN_GUARDED:
        ids = [c for c in START_V03_CASES if c.action == action and c.id.startswith("R")]
        assert sorted(c.id[-1] for c in ids) == ["a", "b", "c", "d"], action
    assert len({c.id for c in START_V03_CASES}) == len(START_V03_CASES)


def test_weakening_v03_is_caught_by_the_cases():
    no_mismatch = copy.deepcopy(V03)
    no_mismatch["Statement"] = [s for s in no_mismatch["Statement"] if s["Sid"] != "DenyOtherRunsResources"]
    assert {c.id for c in START_V03_CASES if evaluate(no_mismatch, c) != c.expect} >= {"R01a", "R02a", "R06a"}
    # 세션 태그가 없을 때의 명시 거부(`Null`)는 로컬 판정기로는 따로 떼어 볼 수 없다 — 판정기는 비어 있는 정책 변수를 '값이 다름'으로 다뤄 위 거부문만으로도 막힌다.
    # 실제 AWS가 빈 변수를 어떻게 다루는지(조건이 거짓이 되어 거부가 비는지)는 시뮬레이터로만 알 수 있어(⬜) 이 문을 **구조로 고정**한다.
    null_deny = next(s for s in V03["Statement"] if s["Sid"] == "DenyWithoutRunSessionTag")
    assert null_deny["Condition"] == {"Null": {"aws:PrincipalTag/provision-id": "true"}} and null_deny["Resource"] == "*"


def test_the_trust_policy_v02_keeps_v01_and_adds_tag_session_for_the_run_id_tag_only_with_mfa():
    assert TRUST_V02["Statement"][0] == TRUST_V01["Statement"][0]
    tag = TRUST_V02["Statement"][1]
    assert tag["Effect"] == "Allow" and tag["Action"] == "sts:TagSession" and tag["Principal"] == TRUST_V01["Statement"][0]["Principal"]
    cond = tag["Condition"]
    assert cond["Bool"] == {"aws:MultiFactorAuthPresent": "true"} and cond["NumericLessThan"] == {"aws:MultiFactorAuthAge": "3600"}
    assert cond["StringLike"] == {"aws:RequestTag/provision-id": "plan-start-check-*"}
    assert cond["ForAllValues:StringEquals"] == {"aws:TagKeys": ["provision-id"]} and cond["Null"] == {"aws:TagKeys": "false"}


def test_the_size_is_within_the_role_inline_limit():
    size = len(re.sub(r"\s", "", json.dumps(V03)))
    assert size <= 10240 and size > 6144, size            # 역할 인라인 한도 안, 관리형 한도(6144)는 넘으므로 인라인으로 붙인다(v02와 같다)


def test_retagging_another_runs_role_with_my_run_id_is_refused_which_v02_allowed():
    """자동 리뷰 #78 2차: A 세션이 B 역할을 A 값으로 다시 태그하면 태그가 같아져 정책 분리·삭제가 열렸다. 이제 다시 태그 자체가 거부된다."""
    byid = {c.id: c for c in START_V03_CASES}
    for cid in ("T01", "T02", "T04", "T05", "T08"):
        assert evaluate(V02, byid[cid]) == "allow" and evaluate(V03, byid[cid]) == "deny", cid
    for cid in ("T03", "T06"):
        assert evaluate(V03, byid[cid]) == "allow", cid                      # 자기 실행 ID로 태그하는 정상 경로는 그대로 된다
    assert evaluate(V03, byid["T07"]) == "deny"


def test_removing_the_new_run_scope_denies_is_caught_by_the_retag_cases():
    import copy
    weak = copy.deepcopy(V03)
    weak["Statement"] = [s for s in weak["Statement"] if s["Sid"] != "DenyTaggingWithAnotherRunId"]
    assert {c.id for c in START_V03_CASES if evaluate(weak, c) != c.expect} >= {"T02", "T04", "T05"}
    weak3 = copy.deepcopy(V03)
    for s in weak3["Statement"]:
        if s["Sid"] == "DenyOtherRunsResources":
            s["Action"] = [a for a in s["Action"] if a != "iam:TagInstanceProfile"]
    assert "T08" in {c.id for c in START_V03_CASES if evaluate(weak3, c) != c.expect}
    weak2 = copy.deepcopy(V03)
    for s in weak2["Statement"]:
        if s["Sid"] == "DenyOtherRunsResources":
            s["Action"] = [a for a in s["Action"] if a != "iam:TagRole"]
    assert "T01" in {c.id for c in START_V03_CASES if evaluate(weak2, c) != c.expect}
