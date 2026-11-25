"""혼합 구조의 날짜 계산(코드)과 확대 판정 세계의 정답 구성을 키 없이 시험한다."""
from collections import Counter
from datetime import date

from server_guard.interpreters import MON, RuleInterpreter, score
from server_guard.llm_arm2 import (ALL_GOLD, HELD_OUT, build_big_world, judge_metrics, resolve_date, rule_labels_big)

WED, FRI = date(2026, 11, 25), date(2026, 11, 27)


def A(t, wd=None, week=None):
    return {"type": t, "weekday": wd, "week": week}


def test_resolve_date_weekday_arithmetic_matches_held_out_gold_for_mon_wed_fri():
    cases = [(A("weekday", "수"), MON, date(2026, 11, 25)), (A("weekday", "금"), MON, date(2026, 11, 27)),
             (A("weekday", "월", "next"), MON, date(2026, 11, 30)), (A("weekday", "수", "next"), MON, date(2026, 12, 2)),
             (A("weekday", "수"), WED, WED),                                   # 오늘이 그 요일이면 오늘
             (A("weekday", "화"), WED, date(2026, 12, 1)), (A("weekday", "월", "next"), WED, date(2026, 11, 30)),
             (A("weekday", "월"), FRI, date(2026, 11, 30)), (A("weekday", "금", "next"), FRI, date(2026, 12, 4)),
             (A("today"), MON, MON), (A("tomorrow"), MON, date(2026, 11, 24)),
             (A("day_after_tomorrow"), MON, date(2026, 11, 25)), (A("month_end"), MON, date(2026, 11, 30))]
    for anchor, today, want in cases:
        assert resolve_date(anchor, today) == want, (anchor, today)


def test_resolve_date_refuses_to_guess_on_bad_or_missing_anchor():
    for bad in (None, {}, A("none"), A("weekday", "x"), A("weekday", None), "금요일", A("unknown")):
        assert resolve_date(bad, MON) is None


def test_every_held_out_gold_date_is_reproducible_by_resolve_date_from_a_plausible_anchor():
    dated = [(t, d, r) for t, d, r in HELD_OUT if r.keep_until]
    assert len(dated) >= 14                                                    # 날짜가 있는 정답이 충분히 많다
    # 정답 날짜가 모두 '요일/오늘/내일/모레/월말' 표현으로 코드가 만들 수 있는 날짜인지(정답 자체의 일관성)
    for _, today, r in dated:
        reachable = {resolve_date(A("weekday", n, w), today) for n in "월화수목금토일" for w in (None, "next")} | {
            resolve_date(A(k), today) for k in ("today", "tomorrow", "day_after_tomorrow", "month_end")}
        assert r.keep_until in reachable


def test_held_out_set_is_disjoint_from_the_set_prompts_were_tuned_on():
    assert not ({t for t, _, _ in HELD_OUT} & {t for t, _, _ in ALL_GOLD}) and len(HELD_OUT) == 24


def test_big_world_is_deterministic_and_rule_failures_are_exactly_the_note_driven_strata():
    c1, f1, g1, s1, a1 = build_big_world(1)
    c2, f2, g2, s2, a2 = build_big_world(1)
    assert g1 == g2 and s1 == s2 and a1 == a2 and len(g1) == 55
    assert Counter(g1.values()) == {"keep": 33, "cleanup": 19, "ask_owner": 3}
    m = judge_metrics(rule_labels_big(f1, c1.now(), a1), g1, s1)
    wrong = {k for k, v in m["per_stratum"].items() if v.split("/")[0] != v.split("/")[1]}
    assert wrong == {"inst_note_keep", "log_note_keep", "vol_note_keep"}        # 규칙이 못 읽는 메모 3구간뿐
    assert m["false_cleanup"] == 8 and m["missed_cleanup"] == 0


def test_rule_baseline_on_held_out_is_21_of_24():
    assert score(RuleInterpreter(), HELD_OUT)["exact"] == 21
