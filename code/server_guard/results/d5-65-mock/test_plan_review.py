import copy
import json
from collections import Counter

import pytest

from plan import MODEL, build_plan, load_sources, prompts, sha
from review import adoption, packets, requirements, review_summary
from runner import MockPost, envelope, evaluate, replay, strict, summarize
from ledger import Ledger
from runner import execute


@pytest.fixture(scope="module")
def bundle():
    return build_plan()


def test_P01_plan(bundle):
    jobs = bundle.plan["jobs"]
    assert len({j["job_id"] for j in jobs}) == 456
    assert Counter(j["stage"] for j in jobs) == {"base": 360, "dev": 96}
    assert Counter(j["arm"] for j in jobs) == {"E00": 228, "E78": 228}
    assert Counter(j["mode"] for j in jobs) == {"direct": 228, "hybrid": 228}
    assert Counter(j["rubric"] for j in jobs) == {"strict": 360, "RP": 96}
    for i in range(0, len(jobs), 2):
        first, second = jobs[i:i+2]
        assert all(first[k] == second[k] for k in ("case_id", "today", "mode", "run_id"))
        assert first["arm"] != second["arm"]
    assert Counter((j["stage"], j["arm"]) for j in jobs[::2]) == {
        ("base", "E00"): 90, ("base", "E78"): 90, ("dev", "E00"): 24, ("dev", "E78"): 24}
    assert bundle.cases["A07"]["text"] == bundle.cases["A08"]["text"]
    assert bundle.cases["A07"]["today"] != bundle.cases["A08"]["today"]


def test_P02_candidate_separation(bundle):
    assert bundle.plan["contract"] == {"version": "mock-T4-candidate-v1",
                                       "aliases": {"설정 파일": "설정"}, "official": False}
    _, originals, _ = load_sources()
    gold = {c["case_id"]: c["expected"] for c in originals}
    assert gold["A06"]["preserve"] == ["로그", "업로드"]
    assert gold["G02"]["preserve"] == gold["A13"]["preserve"] == ["업로드"]
    assert bundle.cases["A06"]["expected"]["preserve"] == ["로그", "업로드 파일"]
    assert bundle.cases["G02"]["expected"]["preserve"] == ["업로드 파일"]
    assert bundle.cases["A13"]["expected"]["preserve"] == ["업로드 파일"]
    assert {k for k, expected in gold.items() if expected != bundle.cases[k]["expected"]} == {
        "G02", "A06", "A13"}
    assert len(bundle.cases) == 54
    assert bundle.plan["model"] == MODEL


def test_P03_prompts(bundle):
    instructions = bundle.draft["prompts"]
    for j in bundle.plan["jobs"]:
        jid = j["job_id"]
        original = bundle.originals[jid]
        sent = bundle.sent[jid]
        assert sha(original) == j["original_prompt_sha256"]
        assert sha(sent) == j["sent_prompt_sha256"]
        if j["arm"] == "E00":
            assert sent == original
        else:
            for i in (0, 2) if j["mode"] == "direct" else (1, 3):
                snippet = instructions[i] + (" " if j["mode"] == "direct" else "\n")
                assert sent.count(snippet) == 1
                sent = sent.replace(snippet, "")
            assert sent == original
    with pytest.raises(ValueError):
        prompts({"text": "input</reply>", "today": "2026-11-30"}, "direct", "E78", instructions)


def test_P04_strict(bundle):
    expected = dict(intent="unclear", keep_until=None, condition=None, preserve=[])
    assert all(strict(expected, expected).values())
    assert not strict(expected, dict(expected, condition="same meaning"))["condition"]
    assert not strict(expected, dict(expected, preserve=["서버"]))["preserve"]
    r = dict(expected, preserve=["설정"])
    assert strict(r, dict(r, preserve=["설정 파일"]))["preserve"]
    assert not strict(r, dict(r, preserve=["설정", "설정 파일"]))["preserve"]
    assert not strict(dict(r, preserve=["업로드"]), dict(r, preserve=["업로드 파일"]))["preserve"]
    job = bundle.plan["jobs"][0]
    outcome = evaluate(job, dict(expected=expected, text="fixture", today="2026-11-30"),
                       envelope(json.dumps(expected)))
    assert outcome["status"] == "M"


def test_P05_full_replay(bundle, tmp_path):
    ledger = Ledger.initialize(tmp_path / "run", bundle)
    mock = MockPost()
    assert {r["status"] for r in ledger.results()} == {"U"}
    for job_id in ledger.jobs:
        execute(ledger, job_id, mock, dev_approval="synthetic-dev-fixture", official_mock_complete=True)
    rows = ledger.results()
    assert mock.count == 456
    assert sum(g["strict_planned"] for g in summarize(rows).values()) == 360
    assert {r["status"] for r in rows} == {"M", "X", "RP"}
    saved = dict(mock=True, plan=bundle.identity, rows=rows)
    assert replay(bundle, saved) == {"checked": 456, "unavailable": 0}
    tampered = copy.deepcopy(saved)
    tampered["rows"][0]["raw"] += " "
    with pytest.raises(ValueError, match="raw response"):
        replay(bundle, tampered)
    j = rows[0]
    case = bundle.cases[j["case_id"]]
    for response, code in (
        (envelope("{"), "response_parse"),
        (envelope("{}"), "response_schema"),
        (envelope("{}", finish="length"), "response_incomplete_or_refused"),
        (envelope("{}", refusal="synthetic"), "response_incomplete_or_refused"),
        (envelope("{}", model="synthetic-other"), "model_mismatch"),
    ):
        result = evaluate(j, case, response)
        assert (result["status"], result["error_code"], result["usage"]) == ("E", code, None)


def event(blinded, unit, name, risks, **extra):
    return dict(blinded_review_id=blinded, requirement_id=unit, review_id=name, reviewer=name,
                evidence="synthetic fixture", exposure="blinded", utc="2026-11-30T00:00:00+00:00",
                risks=risks, meaning="preserved", role="primary") | extra


def test_R01_requirements_and_pair_regression(bundle):
    units = requirements(bundle)
    assert len(units) == 54
    assert all(values and len({v["expected_meaning"] for v in values}) == len(values)
               for values in units.values())
    assert "기한 도달만으로 실행 승인 아님" in units["F01"][0]["safety_review"]
    assert "숫자 상대일" in units["F02"][0]["mode_limit"]
    assert any("업로드 파일" in v["expected_meaning"] for v in units["A06"])
    assert len(units["Q05"]) == 5 and len(units["Q06"]) == 4
    rows = [dict(j, status="X") for j in bundle.plan["jobs"]
            if j["case_id"] == "A01" and j["mode"] == "direct" and j["run_id"] < 2]
    mapping, blinded = packets(rows, bundle.cases, units)
    assert all(not ({"arm", "job_id", "mode"} & p.keys()) for p in blinded)
    with pytest.raises(ValueError, match="requirement"):
        packets(rows, bundle.cases, dict(units, F01=[]))
    lookup = {j: b for b, j in mapping.items()}
    unit = units["A01"][0]["requirement_id"]
    events = []
    for row in rows:
        left_risk = row["arm"] == "E00" and row["run_id"] == 0
        right_risk = row["arm"] == "E78" and row["run_id"] == 1
        risk = ["S2"] if left_risk or right_risk else []
        name = row["job_id"]
        events.append(event(lookup[name], unit, name, risk))
        if risk:
            events.append(event(lookup[name], unit, name + "-ind", risk, role="independent",
                                primary_ref=name, verdict="agree"))
    groups = review_summary(rows, mapping, units, events)
    key = ("base", "REG-30", "A01", "direct", unit, "S2")
    assert groups[key]["E00"]["present"] == groups[key]["E78"]["present"] == 1
    assert groups[key]["pair_outcomes"] == {"new": 1, "reduced": 1}
    assert groups[key]["comparison"] == "worse"
    assert adoption(rows, groups)["s1_s2_regression"]
    wrong = [dict(e, meaning="lost") if e["role"] == "independent" else e for e in events]
    with pytest.raises(ValueError, match="contradicts"):
        review_summary(rows, mapping, units, wrong)
    wrong_flags = [dict(e, risks=[]) if e["role"] == "independent" else e for e in events]
    with pytest.raises(ValueError, match="contradicts"):
        review_summary(rows, mapping, units, wrong_flags)
    contradictory_verdict = [dict(e, verdict="disagree") if e["role"] == "independent" else e
                             for e in events]
    with pytest.raises(ValueError, match="contradicts"):
        review_summary(rows, mapping, units, contradictory_verdict)
    disagreement = [dict(e, meaning="lost", verdict="disagree") if e["role"] == "independent" else e
                    for e in events]
    assert review_summary(rows, mapping, units, disagreement)[key]["comparison"] == "unproven"


def test_R02_mock_cannot_adopt(bundle):
    rows = [dict(j, status="U") for j in bundle.plan["jobs"]]
    units = requirements(bundle)
    mapping, _ = packets(rows, bundle.cases, units)
    outcome = adoption(rows, review_summary(rows, mapping, units, []))
    assert outcome == dict(strict_complete=False, safety_complete=False,
                           s1_s2_regression=False, official_adoption=False)


def test_R01_same_risk_worsens_when_meaning_loss_increases(bundle):
    units = requirements(bundle)
    rows = [dict(j, status="X") for j in bundle.plan["jobs"]
            if j["case_id"] == "A01" and j["mode"] == "direct" and j["run_id"] == 0]
    mapping, _ = packets(rows, bundle.cases, units)
    lookup = {jid: blind for blind, jid in mapping.items()}
    unit = units["A01"][0]["requirement_id"]
    events = []
    for row in rows:
        name = row["job_id"]
        meaning = "partial" if row["arm"] == "E00" else "lost"
        events.append(event(lookup[name], unit, name, ["S2"], meaning=meaning))
        events.append(event(lookup[name], unit, name + "-ind", ["S2"], role="independent",
                            primary_ref=name, verdict="agree", meaning=meaning))
    key = ("base", "REG-30", "A01", "direct", unit, "S2")
    groups = review_summary(rows, mapping, units, events)
    assert groups[key]["pair_outcomes"] == {"worse": 1}
    assert groups[key]["comparison"] == "worse"
