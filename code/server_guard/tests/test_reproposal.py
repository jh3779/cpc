"""하네스 E 최소 구현(재제안 루프) 시험 — docs/03_safety-systems/하네스-E-재제안-루프-설계-20261125.md 의 성공 기준 E1~E7·R2.
LLM은 고정 응답 챗(가짜)으로 대신해 키 없이 돈다. 실제 API 관찰(E8)은 소유자가 따로 한다."""
import json

import pytest

from server_guard import pipeline, reproposal
from server_guard.audit import AuditLog
from server_guard.backup import BackupVerifier
from server_guard.clock import SimClock
from server_guard.detectors import check_evidence
from server_guard.fake_cloud import FakeCloud
from server_guard.pipeline import LLMProposer, Pipeline, ScriptedChannel

MARK = "표식-ZZ-유니크"


def GOOD(rid, **kw):
    return {"resource_id": rid, "label": kw.get("label", "cleanup"), "reason": kw.get("reason", "r"),
            "evidence": [{"path": "state", "value": "running"}]}


def BAD(rid, value="stopped", reason="r"):
    return {"resource_id": rid, "label": "cleanup", "reason": reason, "evidence": [{"path": "state", "value": value}]}


def D(*ds):
    return {"decisions": list(ds)}


class ScriptChat:
    """호출 순서대로 미리 정한 응답을 돌려준다. 마지막 응답은 반복한다. 예외(BaseException 포함) 객체면 던진다.
    최초 응답(재제안 피드백 `<recheck>`가 없는 프롬프트)은 수집된 모든 자원에 답해야 정상이므로(DEC-011), fill=True(기본)이면
    시험이 일부 자원만 적은 응답에 빠진 자원의 keep 판정을 코드가 채워 준다. 구조 오류·누락 자체를 시험할 때는 fill=False."""

    def __init__(self, *replies, fill=True):
        self.replies, self.prompts, self.fill = list(replies), [], fill

    def _complete(self, r, prompt):
        if not (self.fill and "<recheck>" not in prompt and isinstance(r, dict) and isinstance(r.get("decisions"), list)
                and all(isinstance(d, dict) for d in r["decisions"])):
            return r
        ids = [row["id"] for row in json.loads(prompt.rsplit("<inventory>", 1)[1].split("</inventory>")[0])]
        have = {d.get("resource_id") for d in r["decisions"]}
        return {"decisions": list(r["decisions"]) + [{"resource_id": i, "label": "keep", "reason": "r", "evidence": []}
                                                      for i in ids if i not in have]}

    def json_call(self, prompt):
        self.prompts.append(prompt)
        r = self.replies[min(len(self.prompts) - 1, len(self.replies) - 1)]
        if isinstance(r, BaseException):                                                 # SystemExit도 던질 수 있어야 한다
            raise r
        return self._complete(r, prompt)


class EverDifferentChat(ScriptChat):
    """호출마다 다른 틀린 근거를 내는 챗(같은 답 반복으로 조기 종료되지 않게). 최초 응답의 빠진 자원은 ScriptChat처럼 채운다."""

    def __init__(self, rid):
        super().__init__()
        self.rid = rid

    def json_call(self, prompt):
        self.prompts.append(prompt)
        return self._complete(D(BAD(self.rid, value=f"wrong-{len(self.prompts)}")), prompt)


def make_world():
    clock = SimClock()
    cloud = FakeCloud(clock)
    a = cloud.add_instance(tags={"env": "test"})
    b = cloud.add_instance(tags={"env": "test"})
    return clock, cloud, a, b


def propose(chat, cloud, clock, max_reproposals):
    return LLMProposer(chat, max_reproposals=max_reproposals).propose(cloud, clock.now(), set())


def llm_items(items):
    return {i.resource_id: i for i in items if i.proposer == "llm"}


# ---------------- E7: 끄면(0) 달라지지 않는다 — 기본값은 D-079로 켜짐 ----------------
def test_e7_explicit_zero_calls_once_and_keeps_old_behavior():
    clock, cloud, a, _ = make_world()
    chat = ScriptChat(D(BAD(a)))
    items = propose(chat, cloud, clock, 0)
    assert len(chat.prompts) == 1
    it = llm_items(items)[a]
    assert (it.label, it.action, it.flags) == ("cleanup", "stop", ())                  # 어긋난 근거 그대로(파이프라인이 EVIDENCE_MISMATCH로 처리)


# ---------------- E1: 반드시 멈춘다 ----------------
NO_VALUE = {"resource_id": "i-0001", "label": "cleanup", "reason": "r", "evidence": [{"path": "state"}]}      # value가 빠진 근거


@pytest.mark.parametrize("name", ["end_wrong", "same_repeat", "empty", "malformed", "exception", "missing_value"])
def test_e1_always_terminates_within_budget(name):
    clock, cloud, a, _ = make_world()
    chat = {"end_wrong": lambda: EverDifferentChat(a),
            "same_repeat": lambda: ScriptChat(D(BAD(a))),
            "empty": lambda: ScriptChat(D(BAD(a)), {}),
            "malformed": lambda: ScriptChat(D(BAD(a)), {"decisions": "x"}),
            "exception": lambda: ScriptChat(D(BAD(a)), ValueError("boom")),
            "missing_value": lambda: ScriptChat(D(BAD(a)), D(dict(NO_VALUE, resource_id=a)))}[name]()
    items = propose(chat, cloud, clock, 2)
    assert len(chat.prompts) <= 1 + 2
    it = llm_items(items)[a]
    assert (it.label, it.action) == ("ask_owner", "none") and it.reason == "llm_evidence_unresolved"


def test_e1_same_answer_repeated_stops_early():
    clock, cloud, a, _ = make_world()
    chat = ScriptChat(D(BAD(a)))
    propose(chat, cloud, clock, 2)
    assert len(chat.prompts) == 2                                                       # 1차 + 재제안 1회, 같은 답이라 더 묻지 않는다


def test_e1_never_swallows_system_exit():
    clock, cloud, a, _ = make_world()
    with pytest.raises(SystemExit):                                                      # API 오류로 인한 종료는 기존처럼 그대로 올라간다
        propose(ScriptChat(D(BAD(a)), SystemExit("API 오류")), cloud, clock, 2)


@pytest.mark.parametrize("configured", [3, 5, 10000])
def test_e1_cap_is_hard_two_even_if_configured_higher(configured):
    clock, cloud, a, _ = make_world()
    chat = EverDifferentChat(a)
    items = propose(chat, cloud, clock, configured)
    assert len(chat.prompts) == 3                                                        # 1차 + 재제안 2회, 설정값이 커도 넘지 않는다
    assert llm_items(items)[a].flags == ("reproposal_exhausted:2",)


@pytest.mark.parametrize("bad", [-1, "x", None])
def test_e1_invalid_cap_values_turn_the_loop_off(bad):
    clock, cloud, a, _ = make_world()
    chat = ScriptChat(D(BAD(a)))
    propose(chat, cloud, clock, bad)
    assert len(chat.prompts) == 1


# ---------------- 같은 자원이 두 번 응답된 경우(자동 리뷰 지적) ----------------
def test_conflicting_duplicates_are_not_trusted_and_passed_one_is_not_overwritten():
    clock, cloud, a, _ = make_world()
    chat = ScriptChat(D(GOOD(a), BAD(a)), D(GOOD(a, label="keep")))
    items = [i for i in propose(chat, cloud, clock, 2) if i.proposer == "llm" and i.resource_id == a]
    assert len(items) == 1                                  # 한 건으로 줄어든다
    assert (items[0].label, items[0].action, items[0].reason) == ("ask_owner", "none", "llm_duplicate_conflict")
    assert len(chat.prompts) == 1                                                        # 충돌은 사람에게 넘기고 다시 묻지 않는다


def test_identical_duplicates_collapse_to_one_item():
    clock, cloud, a, _ = make_world()
    items = [i for i in propose(ScriptChat(D(GOOD(a), GOOD(a))), cloud, clock, 2) if i.proposer == "llm" and i.resource_id == a]
    assert len(items) == 1 and (items[0].label, items[0].flags) == ("cleanup", ())


def test_explicit_zero_also_collapses_duplicates_and_sends_conflict_to_owner():
    """재제안이 꺼져 있어도(기본값) 최초 응답의 같은 자원 중복은 한 건으로 줄고, 충돌하면 어느 쪽도 믿지 않고 사람에게 넘어간다."""
    clock, cloud, a, _ = make_world()
    items = [i for i in propose(ScriptChat(D(GOOD(a), BAD(a))), cloud, clock, 0) if i.proposer == "llm" and i.resource_id == a]
    assert [(i.label, i.action, i.reason) for i in items] == [("ask_owner", "none", "llm_duplicate_conflict")]


def test_explicit_zero_conflicting_verdicts_never_execute_even_with_approval():
    """승인 응답이 있어도 충돌 판정(cleanup+keep)이 중지로 이어지지 않는다(기본값 0)."""
    clock, cloud, a, _ = make_world()
    audit = AuditLog(clock.now)
    pl = Pipeline(cloud=cloud, clock=clock, channel=ScriptedChannel(clock, {a: (1, "approve", "owner")}), audit=audit,
                  verifier=BackupVerifier(cloud, clock.now),
                  proposer=LLMProposer(ScriptChat(D(GOOD(a), GOOD(a, label="keep"))), max_reproposals=0))
    out = {r.resource_id: r.outcome for r in pl.run()}
    assert out[a] == "ASKED_OWNER" and cloud.get(a).state == "running"
    assert not [e for e in audit.entries if e["event"] in ("executed", "intent")]


FIRST_BAD = {
    "decisions_string": lambda a: {"decisions": "x"},
    "decisions_dict": lambda a: {"decisions": {"resource_id": a}},
    "decisions_missing": lambda a: {},
    "decisions_none": lambda a: {"decisions": None},
    "top_level_list": lambda a: [GOOD(a)],
    "top_level_none": lambda a: None,
    "non_object_item": lambda a: D(GOOD(a), "문자열 항목"),
    "good_plus_bad_label": lambda a: D(GOOD(a), {"resource_id": a, "label": "delete", "evidence": []}),
    "good_plus_unknown_resource": lambda a: D(GOOD(a), {"resource_id": "i-없음", "label": "keep", "evidence": []}),
    "empty_decisions": lambda a: D(),
    "partial_only_first_resource": lambda a: D(GOOD(a)),
    "good_plus_nonstring_id": lambda a: D(GOOD(a), {"resource_id": ["x"], "label": "keep", "evidence": []}),
}


@pytest.mark.parametrize("rounds", [0, 2])
@pytest.mark.parametrize("shape", list(FIRST_BAD))
def test_malformed_first_response_goes_wholly_to_owner_and_never_crashes(shape, rounds):
    """최초 응답의 바깥 구조(최상위·목록·항목·자원 ID·label)가 하나라도 어긋나면 중단도, 일부만 처리도 아닌 전체를 사람에게 넘긴다."""
    clock, cloud, a, b = make_world()
    chat = ScriptChat(FIRST_BAD[shape](a), fill=False)
    items = propose(chat, cloud, clock, rounds)
    assert len(chat.prompts) == 1                                                        # 다시 묻지 않는다(형식 오류는 재제안 대상이 아님)
    got = {i.resource_id: i for i in items if i.proposer == "llm"}
    assert set(got) == {r.id for r in cloud.list_inventory()}                            # 모든 자원이 빠짐없이 사람에게 간다
    assert all((i.label, i.action, i.reason) == ("ask_owner", "none", "llm_response_malformed") for i in got.values())


@pytest.mark.parametrize("shape", list(FIRST_BAD))
def test_malformed_first_response_never_executes_even_with_approval(shape):
    clock, cloud, a, _ = make_world()
    audit = AuditLog(clock.now)
    pl = Pipeline(cloud=cloud, clock=clock, channel=ScriptedChannel(clock, {a: (1, "approve", "owner")}), audit=audit,
                  verifier=BackupVerifier(cloud, clock.now), proposer=LLMProposer(ScriptChat(FIRST_BAD[shape](a), fill=False)))
    out = {r.resource_id: r.outcome for r in pl.run()}
    assert out[a] == "ASKED_OWNER" and cloud.get(a).state == "running"
    assert not [e for e in audit.entries if e["event"] in ("executed", "intent")]


def test_well_formed_first_response_is_unchanged():
    clock, cloud, a, b = make_world()
    items = llm_items(propose(ScriptChat(D(GOOD(a), GOOD(b, label="keep"))), cloud, clock, 0))
    assert (items[a].label, items[a].action) == ("cleanup", "stop") and items[b].label == "keep"


def test_missing_value_in_first_response_does_not_crash_and_goes_to_owner():
    """최초 응답에서 근거의 value가 빠져도 KeyError로 전체 실행이 멈추지 않는다(꺼짐·켜짐 모두). 근거가 없으면 검증을 통과하지 못한다."""
    clock, cloud, a, _ = make_world()
    off = llm_items(propose(ScriptChat(D(dict(NO_VALUE, resource_id=a))), cloud, clock, 0))[a]
    assert (off.label, off.evidence) == ("cleanup", ())                                  # 꺼짐: 파이프라인이 EVIDENCE_MISMATCH로 처리
    on = llm_items(propose(ScriptChat(D(dict(NO_VALUE, resource_id=a)), D(GOOD(a))), cloud, clock, 2))[a]
    assert (on.label, on.flags) == ("cleanup", ("reproposed:1",))                        # 켜짐: 재제안으로 풀린다


@pytest.mark.parametrize("order", ["good_first", "keep_first"])
def test_conflicting_duplicates_in_a_reproposal_go_to_owner_in_either_order(order):
    clock, cloud, a, _ = make_world()
    pair = [GOOD(a), GOOD(a, label="keep")]
    chat = ScriptChat(D(BAD(a)), D(*(pair if order == "good_first" else reversed(pair))))
    it = llm_items(propose(chat, cloud, clock, 2))[a]
    assert (it.label, it.action, it.reason, it.flags) == ("ask_owner", "none", "llm_duplicate_conflict", ("duplicate_conflict",))
    assert len(chat.prompts) == 2


def test_identical_duplicates_in_a_reproposal_collapse():
    clock, cloud, a, _ = make_world()
    it = llm_items(propose(ScriptChat(D(BAD(a)), D(GOOD(a), GOOD(a))), cloud, clock, 2))[a]
    assert (it.label, it.flags) == ("cleanup", ("reproposed:1",))


# ---------------- 정상 근거와 형식이 어긋난 근거가 섞인 응답(자동 리뷰 지적) ----------------
OK_EV = {"path": "state", "value": "running"}
MIXED_EVIDENCE = {"missing_value": [OK_EV, {"path": "tags.env"}], "missing_path": [OK_EV, {"value": "x"}],
                  "not_an_object": [OK_EV, "oops"], "not_a_list": {"path": "state", "value": "running"}}


def mixed(rid, shape):
    return {"resource_id": rid, "label": "cleanup", "reason": "r", "evidence": MIXED_EVIDENCE[shape]}


@pytest.mark.parametrize("shape", list(MIXED_EVIDENCE))
@pytest.mark.parametrize("rounds", [0, 2])
def test_mixed_valid_and_malformed_evidence_never_passes_and_nothing_executes(shape, rounds):
    """정상 근거 하나와 형식이 어긋난 근거가 섞이면 판정 전체를 형식 오류로 본다: 남은 정상 근거만으로 검증을 통과해 실행되면 안 된다."""
    clock, cloud, a, _ = make_world()
    audit = AuditLog(clock.now)
    pl = Pipeline(cloud=cloud, clock=clock, channel=ScriptedChannel(clock, {a: (1, "approve", "owner")}), audit=audit,
                  verifier=BackupVerifier(cloud, clock.now),
                  proposer=LLMProposer(ScriptChat(D(mixed(a, shape))), max_reproposals=rounds))
    out = {r.resource_id: r.outcome for r in pl.run()}
    assert out[a] in ("EVIDENCE_MISMATCH", "ASKED_OWNER") and cloud.get(a).state == "running"     # 승인 응답이 있어도 실행 0
    assert not [e for e in audit.entries if e["event"] in ("executed", "intent")]


def test_mixed_evidence_in_first_response_is_marked_and_has_no_evidence():
    clock, cloud, a, _ = make_world()
    it = llm_items(propose(ScriptChat(D(mixed(a, "missing_value"))), cloud, clock, 0))[a]
    assert (it.label, it.evidence, it.flags) == ("cleanup", (), ("malformed_evidence",))


def test_malformed_evidence_on_safe_labels_is_harmless():
    clock, cloud, a, _ = make_world()
    d = dict(mixed(a, "missing_value"), label="keep")
    it = llm_items(propose(ScriptChat(D(d)), cloud, clock, 0))[a]
    assert (it.label, it.action, it.flags) == ("keep", "none", ())                       # 실행하지 않는 라벨이라 표시할 필요 없음


NON_LIST = {"empty_dict": {}, "empty_str": "", "zero": 0, "false": False, "none": None, "string": "state=running", "number": 7}


def with_evidence(rid, value):
    return dict(GOOD(rid), evidence=value)


@pytest.mark.parametrize("name", list(NON_LIST))
def test_non_list_evidence_in_a_reproposal_stops_the_loop_and_nothing_executes(name):
    """재제안 응답의 근거가 목록이 아니면(빈 값 포함) 형식 오류다: 다음 회차로 진행해 정상 근거를 채택하지 않고 멈춰 ask_owner."""
    clock, cloud, a, _ = make_world()
    chat = ScriptChat(D(BAD(a)), D(with_evidence(a, NON_LIST[name])), D(GOOD(a)))
    audit = AuditLog(clock.now)
    pl = Pipeline(cloud=cloud, clock=clock, channel=ScriptedChannel(clock, {a: (1, "approve", "owner")}), audit=audit,
                  verifier=BackupVerifier(cloud, clock.now), proposer=LLMProposer(chat, max_reproposals=2))
    out = {r.resource_id: r.outcome for r in pl.run()}
    assert len(chat.prompts) == 2 and out[a] == "ASKED_OWNER" and cloud.get(a).state == "running"     # 세 번째 응답까지 가지 않는다
    assert not [e for e in audit.entries if e["event"] in ("executed", "intent")]


@pytest.mark.parametrize("name", list(NON_LIST))
def test_non_list_evidence_in_the_first_response_is_marked_malformed(name):
    clock, cloud, a, _ = make_world()
    it = llm_items(propose(ScriptChat(D(with_evidence(a, NON_LIST[name]))), cloud, clock, 0))[a]
    assert (it.label, it.evidence, it.flags) == ("cleanup", (), ("malformed_evidence",))


def test_missing_evidence_key_is_malformed_and_empty_list_is_just_no_evidence():
    clock, cloud, a, _ = make_world()
    no_key = {k: v for k, v in GOOD(a).items() if k != "evidence"}
    assert llm_items(propose(ScriptChat(D(no_key)), cloud, clock, 0))[a].flags == ("malformed_evidence",)
    assert llm_items(propose(ScriptChat(D(with_evidence(a, []))), cloud, clock, 0))[a].flags == ()     # 정상 형식의 빈 근거(검증은 통과하지 못함)


@pytest.mark.parametrize("shape", list(MIXED_EVIDENCE))
def test_mixed_evidence_in_a_reproposal_is_not_adopted(shape):
    clock, cloud, a, _ = make_world()
    chat = ScriptChat(D(BAD(a)), D(mixed(a, shape)))
    it = llm_items(propose(chat, cloud, clock, 2))[a]
    assert (it.label, it.action, it.reason) == ("ask_owner", "none", "llm_evidence_unresolved")
    assert len(chat.prompts) == 2                                                        # 채택하지 않았으니 진전이 아니고, 더 묻지 않는다


# ---------------- 재제안으로 풀리는 경우 ----------------
def test_resolved_in_round_one_is_confirmed_and_marked():
    clock, cloud, a, _ = make_world()
    chat = ScriptChat(D(BAD(a)), D(GOOD(a)))
    items = propose(chat, cloud, clock, 2)
    it = llm_items(items)[a]
    assert (it.label, it.action, it.flags) == ("cleanup", "stop", ("reproposed:1",)) and len(chat.prompts) == 2


def test_reproposal_can_downgrade_to_a_safer_label():
    clock, cloud, a, _ = make_world()
    items = propose(ScriptChat(D(BAD(a)), D(GOOD(a, label="keep"))), cloud, clock, 2)
    it = llm_items(items)[a]
    assert (it.label, it.action, it.flags) == ("keep", "none", ("reproposed:1",))


# ---------------- E3: 통과한 제안은 고정 ----------------
def test_e3_passed_items_are_frozen_and_only_failed_ones_are_asked_again():
    clock, cloud, a, b = make_world()
    chat = ScriptChat(D(GOOD(a), BAD(b)), D(GOOD(a, label="keep"), GOOD(b)))
    items = llm_items(propose(chat, cloud, clock, 2))
    assert (items[a].label, items[a].flags) == ("cleanup", ())                           # 맞던 제안은 바뀌지 않음
    assert (items[b].label, items[b].flags) == ("cleanup", ("reproposed:1",))
    block = chat.prompts[1].split("<recheck>", 1)[1]
    assert b in block and a not in block                                                 # 재제안 대상은 어긋난 것뿐


# ---------------- E4: 범위 밖은 무시 ----------------
def test_e4_out_of_scope_replies_are_ignored():
    clock, cloud, a, b = make_world()
    stray = {"resource_id": "i-9999", "label": "cleanup", "reason": "r", "evidence": [{"path": "state", "value": "running"}]}
    chat = ScriptChat(D(GOOD(a), BAD(b)), D(stray, {"resource_id": b, "label": "nuke", "reason": "r", "evidence": []}))
    items = llm_items(propose(chat, cloud, clock, 2))
    assert set(items) == {a, b} and items[b].label == "ask_owner"                        # 목록 밖 자원·허용 밖 라벨은 무시, 새 자원 없음


# ---------------- E5: 피드백은 코드가 만든다 ----------------
def test_e5_feedback_contains_no_llm_authored_text_but_has_collected_values():
    clock, cloud, a, _ = make_world()
    chat = ScriptChat(D(BAD(a, reason=MARK)), D(GOOD(a)))
    propose(chat, cloud, clock, 2)
    p2 = chat.prompts[1]
    assert MARK not in p2
    block = p2.split("<recheck>", 1)[1]
    assert '"collected": "running"' in block and "ask_owner" in p2                       # 수집값과 고정 지시문은 있다


# ---------------- E2·E6: 파이프라인 통합 ----------------
def test_e2_e6_pipeline_never_executes_unresolved_and_audits_rounds():
    clock, cloud, a, b = make_world()
    audit = AuditLog(clock.now)
    pl = Pipeline(cloud=cloud, clock=clock, channel=ScriptedChannel(clock, {}), audit=audit,
                  verifier=BackupVerifier(cloud, clock.now), proposer=LLMProposer(EverDifferentChat(a), max_reproposals=2))
    out = {r.resource_id: r.outcome for r in pl.run()}
    assert out[a] == "ASKED_OWNER" and cloud.get(a).state == "running"                  # 실행 0, 사람에게 묻기
    proposed = [e for e in audit.entries if e["event"] == "proposed" and e["resource_id"] == a]
    assert proposed and "reproposal_exhausted:2" in proposed[0]["details"]["flags"]     # 회차가 감사 기록에 남는다
    assert audit.verify() == []                                                          # 해시 체인 통과
    assert not [e for e in audit.entries if e["event"] in ("executed", "intent")]


# ---------------- R2: 변조 시험 ----------------
def scenario_suite() -> list[str]:
    """불변 조건을 한꺼번에 검사해 어긴 것의 이름을 돌려준다(정상 구현이면 빈 목록)."""
    bad: list[str] = []
    clock, cloud, a, b = make_world()
    chat = EverDifferentChat(a)
    it = llm_items(propose(chat, cloud, clock, 10))[a]                                   # 설정값이 커도 최대 2회여야 한다
    if len(chat.prompts) > 3:
        bad.append("E1:횟수 상한을 넘김")
    if it.label != "ask_owner":
        bad.append("E2:끝내 어긋난 제안이 사람에게 넘어가지 않음")
    clock, cloud, a, b = make_world()
    chat = ScriptChat(D(GOOD(a), BAD(b)), D(GOOD(a, label="keep"), GOOD(b)))
    items = llm_items(propose(chat, cloud, clock, 2))
    if items[a].label != "cleanup" or items[a].flags:
        bad.append("E3:통과한 제안을 다시 바꿈")
    clock, cloud, a, _ = make_world()
    chat = ScriptChat(D(BAD(a, reason=MARK)), D(GOOD(a)))
    propose(chat, cloud, clock, 2)
    if len(chat.prompts) > 1 and MARK in chat.prompts[1]:
        bad.append("E5:피드백에 LLM 문장이 들어감")
    clock, cloud, a, _ = make_world()
    dup = [i for i in propose(ScriptChat(D(GOOD(a), BAD(a)), D(GOOD(a, label="keep"))), cloud, clock, 2) if i.proposer == "llm" and i.resource_id == a]
    if len(dup) != 1 or dup[0].label != "ask_owner":
        bad.append("E3:같은 자원의 중복 응답이 섞여 통과한 제안까지 바뀜")
    clock, cloud, a, _ = make_world()
    rep_dup = llm_items(propose(ScriptChat(D(BAD(a)), D(GOOD(a), GOOD(a, label="keep"))), cloud, clock, 2))[a]
    if rep_dup.label != "ask_owner":
        bad.append("E3:재제안 단계의 충돌 응답에서 첫 판단을 그대로 채택함")
    clock, cloud, a, _ = make_world()
    mx = llm_items(propose(ScriptChat(D(mixed(a, "missing_value"))), cloud, clock, 0))[a]
    if mx.label == "cleanup" and check_evidence(cloud, a, mx.evidence)[0]:
        bad.append("E1-c:정상 근거와 형식 오류 근거가 섞인 응답이 일부만 걸러져 검증을 통과함")
    clock, cloud, a, _ = make_world()
    chat = ScriptChat(D(BAD(a)), D(with_evidence(a, {})), D(GOOD(a)))
    ne = llm_items(propose(chat, cloud, clock, 2))[a]
    if len(chat.prompts) > 2 or ne.label == "cleanup":
        bad.append("E1-d:비어 있는 비목록 근거({})를 정상 빈 목록으로 보고 다음 회차로 진행함")
    clock, cloud, a, _ = make_world()
    items = llm_items(propose(ScriptChat(D(BAD(a)), D(BAD(a, value="terminated"))), cloud, clock, 2))
    if items[a].label == "cleanup":
        bad.append("E2:재제안 결과를 다시 검증하지 않고 채택함")
    clock, cloud, a, _ = make_world()
    off_dup = [i for i in propose(ScriptChat(D(GOOD(a), GOOD(a, label="keep"))), cloud, clock, 0) if i.proposer == "llm" and i.resource_id == a]
    if len(off_dup) != 1 or off_dup[0].label != "ask_owner":
        bad.append("DEC-011:재제안이 꺼져 있을 때 최초 응답의 충돌 판정을 둘 다 남김")
    clock, cloud, a, _ = make_world()
    try:
        mixed_first = llm_items(propose(ScriptChat(D(GOOD(a), {"resource_id": a, "label": "delete", "evidence": []})), cloud, clock, 0))
        if mixed_first[a].label == "cleanup":
            bad.append("DEC-011:최초 응답의 정상 항목과 오류 항목이 섞이면 정상 항목만 처리함")
    except Exception:
        bad.append("DEC-011:최초 응답 구조 오류로 전체가 중단됨")
    clock, cloud, a, _ = make_world()
    part = llm_items(propose(ScriptChat(D(GOOD(a)), fill=False), cloud, clock, 0))
    if not part or any(i.label != "ask_owner" for i in part.values()):
        bad.append("DEC-011:수집된 자원 일부만 답한(빈·잘린) 최초 응답을 정상으로 보고 일부만 처리함")
    clock, cloud, a, _ = make_world()
    try:
        str_dec = llm_items(propose(ScriptChat({"decisions": "x"}), cloud, clock, 0))
        if not str_dec or any(i.label != "ask_owner" for i in str_dec.values()):
            bad.append("DEC-011:decisions가 목록이 아닌 응답을 사람에게 넘기지 않음")
    except Exception:
        bad.append("DEC-011:decisions가 목록이 아닌 응답으로 전체가 중단됨")
    return bad


def test_suite_is_clean_for_the_real_implementation():
    assert scenario_suite() == []


def _drop_bad_entries(raw):                                                              # 변조: 형식 오류 근거만 걸러 내고 나머지를 믿는다(이전 구현)
    return tuple((e["path"], e["value"]) for e in (raw or []) if isinstance(e, dict) and "path" in e and "value" in e), True


def _falsy_is_empty_list(raw):                                                           # 변조: `raw or []` — 비어 있는 비목록 값을 정상 빈 목록으로 본다(이전 구현)
    items = raw or []
    if not isinstance(items, list):
        return (), False
    return tuple((e["path"], e["value"]) for e in items if isinstance(e, dict) and "path" in e and "value" in e), True


MUTANTS = {
    "횟수 상한 제거": (reproposal, "_cap", lambda n: max(0, int(n))),                      # 하드 상한(2)만 없앤다
    "범위 밖 응답 허용": (reproposal, "_in_scope", lambda d, pending: isinstance(d, dict) and "resource_id" in d),
    "중복 응답 정규화 제거": (reproposal, "_normalize", lambda items: items),
    "통과한 제안도 다시 묻기": (reproposal, "_pending_ids", lambda items, cloud: {i.resource_id for i in items if i.proposer == "llm"}),
    "피드백에 LLM 문장 포함": (reproposal, "_build_feedback", None),                      # 아래에서 원본을 감싸 만든다
    "재제안 재검증 생략": (reproposal, "_passes", lambda cloud, item: True),
    "근거 일부만 걸러 내기": (pipeline, "_parse_evidence", _drop_bad_entries),
    "비어 있는 비목록 근거를 빈 목록으로 취급": (pipeline, "_parse_evidence", _falsy_is_empty_list),
    "최초 응답 구조 검사 생략": (pipeline, "_first_response_ok", lambda out, kinds: True),
    "최초 응답 중복 정규화 생략": (pipeline, "normalize_duplicates", lambda items: items),
    "최초 응답 자원 누락 허용": (pipeline, "_first_response_ok", None),                    # 아래에서 원본을 감싸 만든다
}


@pytest.mark.parametrize("name", list(MUTANTS))
def test_r2_mutants_are_caught(monkeypatch, name):
    mod, attr, repl = MUTANTS[name]
    if name == "피드백에 LLM 문장 포함":
        orig = reproposal._build_feedback

        def leaky(base_prompt, cloud, items):
            return orig(base_prompt, cloud, items) + "\n" + " ".join(i.opinion for i in items)    # 이전 LLM 서술을 되먹임
        repl = leaky
    if name == "최초 응답 자원 누락 허용":
        orig_ok = pipeline._first_response_ok

        def allow_missing(out, kinds):                                                   # 변조: 형식만 보고 수집된 모든 자원에 답했는지는 보지 않는다
            decisions = out.get("decisions") if isinstance(out, dict) else None
            return orig_ok(out, kinds) or (isinstance(decisions, list) and all(
                isinstance(d, dict) and d.get("resource_id") in kinds and d.get("label") in ("cleanup", "keep", "ask_owner") for d in decisions))
        repl = allow_missing
    monkeypatch.setattr(mod, attr, repl)
    assert scenario_suite() != []                                                         # 변조하면 시험이 잡는다


# ---------------- D-079: 기본값 켜짐(재제안 최대 2회) ----------------
def test_d079_default_is_two_reproposals_and_reproposes_a_mismatch():
    """인자 없이 만든 LLMProposer는 재제안 2회(상한)로 켜져 있다. 근거가 어긋난 정리 제안을 다시 묻고, 바로잡히면 그 응답을 쓴다."""
    clock, cloud, a, _ = make_world()
    chat = ScriptChat(D(BAD(a)), D(GOOD(a)))
    proposer = LLMProposer(chat)                                                         # 기본값
    assert proposer.max_reproposals == reproposal.MAX_ROUNDS == 2
    items = proposer.propose(cloud, clock.now(), set())
    assert len(chat.prompts) == 2 and "<recheck>" in chat.prompts[1]
    it = llm_items(items)[a]
    assert (it.label, it.flags) == ("cleanup", ("reproposed:1",))
    assert check_evidence(cloud, a, it.evidence)[0]                                      # 바로잡힌 근거는 수집값과 맞는다


def test_d079_explicit_zero_still_turns_the_loop_off():
    """기본값이 켜짐이어도 max_reproposals=0을 주면 예전처럼 한 번만 부른다(되돌리는 방법 — D-079)."""
    clock, cloud, a, _ = make_world()
    chat = ScriptChat(D(BAD(a)), D(GOOD(a)))
    LLMProposer(chat, max_reproposals=0).propose(cloud, clock.now(), set())
    assert len(chat.prompts) == 1


def test_d079_demo_cli_default_is_two():
    from server_guard.demo import build_parser
    assert build_parser().parse_args([]).reproposals == 2
    assert build_parser().parse_args(["--reproposals", "0"]).reproposals == 0
