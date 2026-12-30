"""교육 과정의 사용액·남은 예산과 승인 요청문의 예산 판정. 기록은 모두 가상이고 클라우드·LLM을 부르지 않는다."""
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal as D

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from server_guard import api, course_budget_api
from server_guard import course_budget as cb
from server_guard import usage_cost as uc
from server_guard.course_budget import KST, CourseBudgets, UnreadableBudget
from server_guard.model import ResourceSpec
from server_guard.usage_event_store import AttachedVolume, changed, created_server, created_snapshot, created_volume, deleted_storage
from test_cost_in_request import SYDNEY_AWS, prepare
from test_cost_in_request import design as design_dict
from test_db import db, empty  # noqa: F401 — pytest가 쓰는 fixture
from test_plan_cost import ACCT, AUDIT, DISK, NOW, READ, REGION, SERVER, SNAP, World, at
from test_web_auth import A, B, browser, design, login, site  # noqa: F401 — fixture

ALICE, BOB = A[0], B[0]
SPECS = [ResourceSpec("instance", params={"instance_type": "t3.micro", "data_volume_gb": 8, "public_ip": True})]
HOURLY = D("0.0132") + D("0.005")                          # 시드니 t3.micro 서버 + 공인 IPv4


class Class(World):
    """과정 c1(12/27~12/31)의 팀 t1에 alice, 과정 없는 팀 t0. 계획 p1은 t1, p2는 팀 없음."""

    def __init__(self, db):  # noqa: F811
        super().__init__(db)
        with db.transaction() as tx:
            tx.insert("courses", course_id="c1", institution_id="org", name="1기", starts_on="2026-12-27", ends_on="2026-12-31", budget_limit_usd=D(100))
            for team, course in (("t1", "c1"), ("t0", None)):
                tx.insert("teams", team_id=team, institution_id="org", course_id=course, admin_generation=0, approver_set_version=0)
            tx.execute("UPDATE plan_owners SET team_id = 't1' WHERE plan_id = 'p1'")
        self.join(ALICE, "t1")

    def join(self, github_id, team, org="org", active=True):
        member = f"m-{github_id}-{org}"
        with self.db.transaction() as tx:
            if not tx.all("SELECT 1 AS x FROM users WHERE github_id = ?", (github_id,)):
                tx.insert("users", github_id=github_id, login=str(github_id), revoke_epoch=0, link_version=0)
            tx.insert("members", member_id=member, institution_id=org, github_id=github_id, membership_version=1)
            tx.insert("enrollments", enrollment_id=f"e-{member}", member_id=member, team_id=team, active_member_id=member if active else None)

    def second(self, org, name, team):
        with self.db.transaction() as tx:
            tx.insert("courses", course_id=name, institution_id=org, starts_on="2026-12-27", ends_on="2026-12-31", budget_limit_usd=D(1))
            tx.insert("teams", team_id=team, institution_id=org, course_id=name, admin_generation=0, approver_set_version=0)

    def set(self, table, **columns):
        with self.db.transaction() as tx:
            tx.execute(f"UPDATE {table} SET " + ", ".join(f"{c} = ?" for c in columns), tuple(columns.values()))

    def running(self, key=SERVER, since=at(9), expires=None, plan="p1"):
        """디스크 없는 서버가 `since`부터 켜져 있다."""
        self.own(key, plan)
        self.save(created_server(key, since, AUDIT, instance_type="t3.micro", public_ip=True, volumes=[]), changed(key, uc.STARTED, since, AUDIT))
        if expires is not None:
            with self.db.transaction() as tx:
                tx.execute("UPDATE resources SET expires_at = ? WHERE resource_id = ?", (expires.isoformat(), key.resource_id))

    def budgets(self, now=NOW, not_recorded=()):
        return CourseBudgets(self.db, lambda account, region: self.began, lambda account, region: self.until.get((account, region)), now=lambda: now, not_recorded=not_recorded)

    def of(self, **kw):
        return self.budgets(**kw).of("c1")

    def line(self, days=1, who=ALICE, specs=SPECS, **kw):
        return self.budgets(**kw).request_line(who, specs, region=REGION, days=days)


@pytest.fixture
def course(db):  # noqa: F811
    return Class(db)


# ---- 과정의 비용 ----
def test_a_course_older_than_the_records_is_unconfirmed_only_where_they_are_missing(course):
    """과정은 100일 전에 시작했고 기록은 90일 전부터 읽었다. 저장된 기록이 있는 자원은 그대로 확정이고, 기록 없이 등록만 된 자원은 미확정이다."""
    course.set("courses", starts_on="2026-09-18")
    old = course.began - timedelta(days=5)
    course.running(since=old)
    found = course.of()
    assert found.unconfirmed == {} and found.cloud.total == HOURLY * ((NOW - old) // timedelta(hours=1))
    course.own(SNAP)
    assert course.of().unconfirmed == {uc.NO_EVENTS: 1, "bad_size": 1}


def test_a_course_that_ended_before_the_records_begin_is_unconfirmed(course):
    course.set("courses", starts_on="2026-09-01", ends_on="2026-09-10")
    course.running(since=datetime(2026, 9, 5, tzinfo=timezone.utc))
    assert uc.NOT_COLLECTED in course.of().unconfirmed


def test_the_course_adds_its_teams_cloud_cost(course):
    course.own(SERVER)
    course.life()
    found = course.of()
    assert found.cloud.total == course.cost("p1").total > 0 and found.unconfirmed == {}
    assert found.report.used == round(found.cloud.total, 6) and found.report.remaining == 100 - found.report.used
    assert (found.report.stage, found.report.actions_held, found.planned) == (None, False, 0)


def test_plans_without_a_team_or_of_another_course_are_left_out(course):
    course.running(plan="p2")
    assert course.of().cloud.total == 0
    course.set("plan_owners", team_id="t0")
    assert course.of().cloud.total == 0


def test_another_courses_plans_are_left_out(course):
    course.second("org", "c2", "t2")
    course.set("plan_owners", team_id="t2")
    course.running()
    assert (course.of().cloud.total, course.of().planned) == (0, 0)
    assert course.budgets().of("c2").cloud.total == HOURLY * 6


@pytest.mark.parametrize("wrong", ["cloud_accounts", "teams"])
def test_what_belongs_to_another_institution_is_left_out(course, wrong):
    """팀이나 클라우드 계정이 과정과 다른 기관의 것으로 잘못 연결돼 있으면 그 비용을 과정에 넣지 않는다."""
    course.running()
    assert course.of().cloud.total == HOURLY * 6
    with course.db.transaction() as tx:
        tx.insert("institutions", institution_id="org2")
    course.set(wrong, institution_id="org2")
    assert (course.of().cloud.total, course.of().planned) == (0, 0)


def test_a_disk_registered_to_a_plan_outside_the_course_is_left_out(course):
    """함께 생긴 디스크라도 과정 밖의 계획에 등록돼 있으면, 지금까지와 앞으로의 비용 어디에도 넣지 않는다. 과정 안의 다른 계획이면 한 번만 센다."""
    disk = replace(SERVER, kind=uc.VOLUME, resource_id="vol-1")
    course.own(SERVER)
    course.save(created_server(SERVER, at(9), AUDIT, instance_type="t3.micro", public_ip=True, volumes=[AttachedVolume("vol-1", True)]),
                changed(SERVER, uc.STARTED, at(9), AUDIT), created_volume(disk, at(9), AUDIT, size_gb=8, volume_type="gp3"))
    alone = course.of()
    assert alone.cloud.storage > 0 and alone.cloud.resources == 2
    course.own(disk, "p2")
    found = course.of()
    assert (found.cloud.total, found.cloud.resources, found.planned) == (HOURLY * 6, 1, HOURLY * 96)
    course.set("plan_owners", team_id="t1")
    again = course.of()
    assert (again.cloud, again.planned) == (alone.cloud, alone.planned)


def test_only_what_was_used_inside_the_course_counts(course):
    course.set("courses", starts_on="2026-12-28", ends_on="2026-12-28")
    course.running(since=at(9))                                       # 12/28 0시(한국)는 12/27 15시(UTC)다
    assert course.of(now=at(14)).cloud.total == 0
    hour_in = at(16)
    course.until[ACCT, REGION] = hour_in
    assert course.of(now=hour_in).cloud.total == HOURLY
    long_after = at(15) + timedelta(days=9)
    course.until[ACCT, REGION] = long_after
    found = course.of(now=long_after)
    assert (found.cloud.total, found.planned, found.unconfirmed) == (HOURLY * 24, 0, {})


def test_a_resource_that_ended_before_the_course_says_nothing(course):
    course.set("courses", starts_on="2026-12-28")
    course.own(SERVER)
    course.save(created_server(SERVER, at(1), AUDIT, instance_type=None, public_ip=None, volumes=[]), changed(SERVER, uc.STARTED, at(1), AUDIT),
                changed(SERVER, uc.DELETED, at(2), AUDIT))
    course.until[ACCT, REGION] = at(16)
    assert (course.of(now=at(16)).cloud.total, course.of(now=at(16)).unconfirmed) == (0, {})


def test_the_first_and_last_day_are_korean_days(course):
    found = course.of().course
    assert (found.start, found.end) == (datetime(2026, 12, 27, tzinfo=KST), datetime(2027, 1, 1, tzinfo=KST))


# ---- 앞으로 더 쓸 비용 ----
def test_what_runs_now_is_expected_to_run_until_its_date(course):
    course.running(expires=NOW + timedelta(hours=10))
    assert course.of().planned == HOURLY * 10


def test_a_disk_that_may_have_outlived_its_server_keeps_using_the_budget(course):
    """서버와 함께 지워졌는지 기록끼리 다른 디스크. 남아 있다고 보고 과정이 끝날 때까지의 비용도 넣으며 「미확정」이다."""
    course.own(SERVER)
    course.save(*(created_server(SERVER, at(9), AUDIT, instance_type="t3.micro", public_ip=True, volumes=[AttachedVolume("vol-1", gone)]) for gone in (True, False)),
                changed(SERVER, uc.STARTED, at(9), AUDIT), changed(SERVER, uc.DELETED, at(12), AUDIT),
                created_volume(replace(SERVER, kind=uc.VOLUME, resource_id="vol-1"), at(9), uc.RESOURCE_READ, size_gb=8, volume_type="gp3"))
    found, hourly = course.of(), D("0.096") * 8 / 730
    assert (round(found.cloud.storage, 9), round(found.planned, 9)) == (round(hourly * 6, 9), round(hourly * 96, 9))
    assert found.unconfirmed == {uc.DISK_END_UNKNOWN: 1}


@pytest.mark.parametrize("expires", [None, NOW - timedelta(hours=1), datetime(2027, 3, 1, tzinfo=timezone.utc)])
def test_without_a_date_ahead_it_is_expected_to_run_until_the_course_ends(course, expires):
    course.running(expires=expires)
    assert course.of().planned == HOURLY * 96                         # 12/27 15시(UTC)부터 12/31이 끝날 때까지


def test_before_the_course_starts_only_its_own_days_are_expected(course):
    course.set("courses", starts_on="2026-12-30", ends_on="2026-12-30")
    course.running()
    assert (course.of().cloud.total, course.of().planned) == (0, HOURLY * 24)


@pytest.mark.parametrize("expires,hours", [(NOW - timedelta(hours=1), 24), (NOW, 24), (NOW + timedelta(hours=10), 0), (datetime(2026, 12, 30, tzinfo=KST), 0),
                                           (datetime(2026, 12, 30, 1, tzinfo=KST), 1), (datetime(2026, 12, 31, 1, tzinfo=KST), 24)])
def test_a_date_before_the_course_starts_is_not_expected_in_it(course, expires, hours):
    """과정이 시작하기 전에 지울 자원은 과정에서 쓸 것이 없다. 날짜가 이미 지났는데 남아 있는 자원은 계속 있다고 본다."""
    course.set("courses", starts_on="2026-12-30", ends_on="2026-12-30")
    course.running(expires=expires)
    assert course.of().planned == HOURLY * hours


def test_the_shortest_charge_is_counted_once(course):
    """켠 지 20초 된 서버가 40초 뒤에 끝난다. 최소 요금 60초를 지금까지와 앞으로에 한 번씩 넣지 않는다."""
    course.running(since=NOW - timedelta(seconds=20), expires=NOW + timedelta(seconds=40))
    course.until[ACCT, REGION] = NOW
    found = course.of()
    assert (found.cloud.server, found.planned) == (D("0.0132") / 60, D("0.005") * 40 / 3600)
    assert course.of(now=NOW + timedelta(seconds=30)).planned == D("0.005") * 10 / 3600


@pytest.mark.parametrize("stopped,seconds", [(100, 100), (45, 45), (None, 21600)])
@pytest.mark.parametrize("early", [60, 3600])
def test_a_server_already_past_the_shortest_charge_adds_only_its_time_in_the_course(course, early, stopped, seconds):
    """과정이 시작하기 전부터 켜져 있던 서버. 끈 기록이 있든 없든 과정에서 켜져 있던 시간만 센다."""
    begins = at(15)                                                   # 12/28 0시(한국)
    course.set("courses", starts_on="2026-12-28")
    course.running(since=begins - timedelta(seconds=early))
    if stopped is not None:
        course.save(changed(SERVER, uc.STOPPED, begins + timedelta(seconds=stopped), AUDIT))
    now = course.until[ACCT, REGION] = begins + timedelta(hours=6)
    assert round(course.of(now=now).cloud.server, 12) == round(D("0.0132") * seconds / 3600, 12)


@pytest.mark.parametrize("stopped,seconds", [(100, 60), (30, 0)])
def test_the_shortest_charge_before_the_course_is_not_taken_again(course, stopped, seconds):
    """과정이 시작하기 20초 전에 켰다가 시작한 뒤에 껐다. 과정 전에 이미 낸 최소 60초를 뺀 만큼만 센다."""
    begins = at(15)
    course.set("courses", starts_on="2026-12-28")
    course.running(since=begins - timedelta(seconds=20))
    course.save(changed(SERVER, uc.STOPPED, begins + timedelta(seconds=stopped), AUDIT))
    now = course.until[ACCT, REGION] = begins + timedelta(hours=6)
    assert round(course.of(now=now).cloud.server, 12) == round(D("0.0132") * seconds / 3600, 12)


@pytest.mark.parametrize("early,late,seconds", [(100.5, 100.5, 100), (100.5, 100.2, 100), (100.2, 100.9, 101), (0.5, 99.5, 40)])
def test_part_of_a_second_is_rounded_up_once_across_the_start_of_the_course(course, early, late, seconds):
    """1초 미만은 켜져 있던 전체 시간에서 한 번만 올린다. 과정 전과 과정 안에서 따로 올리면 서버마다 1초가 더해진다."""
    begins = at(15)
    course.set("courses", starts_on="2026-12-28")
    course.running(since=begins - timedelta(seconds=early))
    course.save(changed(SERVER, uc.STOPPED, begins + timedelta(seconds=late), AUDIT))
    now = course.until[ACCT, REGION] = begins + timedelta(hours=6)
    assert round(course.of(now=now).cloud.server, 12) == round(D("0.0132") * seconds / 3600, 12)


def test_the_time_until_now_and_after_it_add_up_to_the_whole(course):
    """지금까지와 앞으로의 비용을 더하면 한 번에 센 비용과 같다. 서버와 공인 IPv4 모두 그렇다."""
    course.running(since=NOW - timedelta(seconds=100.5), expires=NOW + timedelta(seconds=100.5))
    course.until[ACCT, REGION] = NOW
    found = course.of()
    assert round(found.cloud.server + found.cloud.public_ipv4 + found.planned, 12) == round(HOURLY * 201 / 3600, 12)


def test_what_is_still_to_come_can_go_over_the_budget(course):
    course.set("courses", budget_limit_usd=D(1))
    course.running()
    report = course.of().report
    assert report.over_by == 0 and report.projected_over_by == round(HOURLY * 102 - 1, 6) > 0


def test_a_stopped_server_only_keeps_paying_for_its_disk(course):
    course.own(SERVER)
    disk = replace(SERVER, kind=uc.VOLUME, resource_id="vol-1")
    course.save(created_server(SERVER, at(9), AUDIT, instance_type="t3.micro", public_ip=True, volumes=[AttachedVolume("vol-1", True)]),
                changed(SERVER, uc.STARTED, at(9), AUDIT), changed(SERVER, uc.STOPPED, at(10), AUDIT),
                created_volume(disk, at(9), AUDIT, size_gb=8, volume_type="gp3"))
    assert round(course.of().planned, 9) == round(D("0.096") * 8 / 730 * 96, 9)


@pytest.mark.parametrize("starts_on", ["2026-12-27", "2026-12-30"])
@pytest.mark.parametrize("volume_type, reason", [("gp2", "no_price"), (None, "disk_type_unknown")])
def test_a_disk_without_a_price_for_its_type_leaves_the_budget_unconfirmed(course, starts_on, volume_type, reason):
    """과정이 시작하기 전이어도, 앞으로 쓸 비용에서 빠진 디스크가 있다고 알린다."""
    course.set("courses", starts_on=starts_on)
    disk = replace(SERVER, kind=uc.VOLUME, resource_id="vol-1")
    course.own(disk)
    course.save(created_volume(disk, at(9), AUDIT, size_gb=8, volume_type=volume_type))
    found = course.of()
    assert (found.cloud.total, found.planned, found.unconfirmed) == (0, 0, {reason: 1}) and found.report.actions_held


# ---- CPC 사용료 ----
def test_calls_to_the_llm_are_not_a_part_of_the_budget(course, site, monkeypatch):  # noqa: F811
    """CPC 사용료는 아직 금액에 없다. 팀의 LLM 호출이 기록돼 있어도 사용액·단계·요청문이 그대로이고 응답에 호출 금액이 나오지 않는다."""
    course.running()
    course.set("courses", budget_limit_usd=D(10))
    before, line = course.of(), course.line()
    with course.db.transaction() as tx:
        for name, state, cost in (("a", "확정", D(500)), ("b", "미확정", None)):
            tx.insert("llm_usage_records", llm_usage_id=name, request_id=name, team_id="t1", state=state, called_at=NOW.isoformat(),
                      cost_usd=cost, reserved_cost_usd=D(500))
    assert (course.of(), course.line()) == (before, line) and line == f"과정 예산: {cb._VERDICTS[cb.WITHIN]}"
    assert not [name for name in course_budget_api.CourseBudgetOut.model_fields if "llm" in name]


# ---- 과정과 기관의 설정 ----
def test_the_institution_can_move_the_steps(course):
    course.running()
    course.set("courses", budget_limit_usd=round(HOURLY * 6 / D("0.45"), 8))       # 지금까지 예산의 45%를 썼다
    assert course.of().report.stage is None
    course.set("institutions", notice_pct=40)
    assert course.of().report.stage == "notice"
    course.set("institutions", notice_pct=10, warn_pct=20, block_pct=30, stop_pct=44)
    assert course.of().report.stage == "stop_running"


@pytest.mark.parametrize("table,columns", [("courses", {"starts_on": None}), ("courses", {"ends_on": "언젠가"}), ("courses", {"ends_on": "2026-12-26"}),
                                           ("institutions", {"notice_pct": 95})])
def test_settings_that_cannot_be_read_are_not_replaced_by_defaults(course, table, columns):
    course.set(table, **columns)
    with pytest.raises(UnreadableBudget):
        course.of()


def test_without_a_budget_there_is_an_amount_but_no_judgement(course):
    course.set("courses", budget_limit_usd=None)
    course.running()
    assert course.of().report is None and course.of().cloud.total == HOURLY * 6


# ---- 아직 기록하지 않는 것 ----
def test_a_server_says_what_it_does_not_record_yet(course):
    found = CourseBudgets(course.db, lambda *_: course.began, lambda *_: NOW, now=lambda: NOW).of("c1")
    assert found.unconfirmed == {cb.RESOURCES_NOT_LINKED: None, cb.CPC_FEE_NOT_RECORDED: None} and found.report.actions_held
    with pytest.raises(ValueError):
        course.budgets(not_recorded=("typo",))


def test_every_reason_has_words_for_the_screen():
    assert cb.NOT_YET <= cb.REASONS.keys() and cb.REASONS.keys() > cb.COST_REASONS.keys()


# ---- 승인 요청문 ----
def one_day():
    return cb.estimate(SPECS, region=REGION, days=1).subtotal


@pytest.mark.parametrize("extra,expected", [(D("0.01"), cb.WITHIN), (D(0), cb.REACHED), (D("-0.01"), cb.EXCEEDED)])
def test_the_request_says_whether_this_plan_still_fits(course, extra, expected):
    course.running(expires=NOW + timedelta(hours=10))
    used = HOURLY * 6 + HOURLY * 10
    course.set("courses", budget_limit_usd=round(used + one_day(), 8) + extra)
    assert course.line() == f"과정 예산: {cb._VERDICTS[expected]}"


def test_days_after_the_course_do_not_count_against_it(course):
    last_day = datetime(2026, 12, 31, 12, tzinfo=KST)
    course.set("courses", budget_limit_usd=round(one_day() * 2, 8))                    # 12시간이 남았다
    assert course.line(days=30, now=last_day) == f"과정 예산: {cb._VERDICTS[cb.WITHIN]}"
    assert course.line(days=30) == f"과정 예산: {cb._VERDICTS[cb.EXCEEDED]}"


@pytest.mark.parametrize("extra,expected", [(D("0.00001"), cb.WITHIN), (D("-0.00001"), cb.EXCEEDED)])
def test_the_last_hour_of_a_course_is_not_counted_as_a_day(course, extra, expected):
    hour = cb.estimate(SPECS, region=REGION, days=1).subtotal / 24
    course.set("courses", budget_limit_usd=round(hour, 8) + extra)
    assert course.line(now=datetime(2026, 12, 31, 23, tzinfo=KST)) == f"과정 예산: {cb._VERDICTS[expected]}"


def test_an_unconfirmed_course_is_never_said_to_fit_or_exceed(course):
    course.running()
    course.set("courses", budget_limit_usd=D("0.01"))                 # 확정이면 초과다
    assert course.line() == f"과정 예산: {cb._VERDICTS[cb.EXCEEDED]}"
    missing = (cb.CPC_FEE_NOT_RECORDED,)
    assert course.line(not_recorded=missing) == course.line(specs=[ResourceSpec("db_instance", params={})], not_recorded=missing) \
        == f"과정 예산: {cb._VERDICTS[cb.UNCONFIRMED]}"


def test_other_answers_for_the_request(course):
    assert course.line(who=BOB) is None
    course.join(BOB, "t0")
    assert course.line(who=BOB) is None                               # 과정에 속하지 않은 팀
    assert "과정 기간이 아님" in course.line(now=at(14) - timedelta(days=1)) and "과정 기간이 아님" in course.line(now=datetime(2027, 1, 1, tzinfo=KST))
    course.set("courses", budget_limit_usd=None)
    assert course.line() == "과정 예산: 정해지지 않음"


def test_a_past_enrollment_is_not_used(course):
    course.join(BOB, "t1", active=False)
    assert course.line(who=BOB) is None


@pytest.mark.parametrize("table", ["teams", "courses", "members"])
def test_a_team_of_another_institution_is_not_the_persons_course(course, table):
    with course.db.transaction() as tx:
        tx.insert("institutions", institution_id="org2")
    course.set(table, institution_id="org2")
    assert course.line() is None


def test_a_person_in_two_courses_is_not_guessed(course):
    with course.db.transaction() as tx:
        tx.insert("institutions", institution_id="org2")
    course.second("org2", "c2", "t2")
    course.join(ALICE, "t2", org="org2")
    assert "여러 개" in course.line()


def test_a_failure_to_read_does_not_stop_the_request(course, caplog):
    course.set("courses", ends_on="secret-id")
    assert course.line() == "과정 예산: 확인하지 못함(예산 기록을 읽지 못함)"
    assert "UnreadableBudget" in caplog.text and "secret-id" not in caplog.text


def test_the_line_follows_the_cost_and_changes_neither_digest_nor_plan():
    seen = []

    def budget(specs, region, days):
        seen.append(([s.kind for s in specs], region, days))
        return "과정 예산: 시험"

    plain, with_line = prepare(design_dict(ttl_days=7), region=SYDNEY_AWS), prepare(design_dict(ttl_days=7), region=SYDNEY_AWS, budget=budget)
    assert with_line.request_text == plain.request_text.replace("실제 청구와 다를 수 있음)", "실제 청구와 다를 수 있음) · 과정 예산: 시험")
    assert (with_line.digest, with_line.plan) == (plain.digest, plain.plan) and seen == [([s.kind for s in plain.plan.specs], SYDNEY_AWS, 7)]
    assert prepare(design_dict(ttl_days=7), region=SYDNEY_AWS, budget=lambda *_: None).request_text == plain.request_text
    assert prepare(design_dict(ttl_days=7), budget=budget).request_text == prepare(design_dict(ttl_days=7)).request_text       # 비용을 모르면 판정도 없다


def test_the_web_request_uses_the_budget_of_the_person_who_asks(course, site, monkeypatch):  # noqa: F811
    gh, _ = site
    a, b = browser(), browser()
    login(a, gh, A)
    login(b, gh, B)
    assert "과정 예산" not in design(a)["request_text"]                # 아직 연결하지 않은 서버
    monkeypatch.setattr(api, "COURSE_BUDGETS", course.budgets())
    assert "· 과정 예산: 확인하지 못함(지금까지" in design(a)["request_text"] and "과정 예산" not in design(b)["request_text"]


# ---- 경로 ----
PATH = "/api/courses/c1/budget"


def test_only_the_institution_in_charge_sees_the_budget(course, site, monkeypatch):  # noqa: F811
    gh, _ = site
    a, b, stranger = browser(), browser(), browser()
    login(a, gh, A)
    login(b, gh, B)
    monkeypatch.setattr(api, "COURSE_BUDGETS", course.budgets())
    assert stranger.get(PATH).status_code == 401 and a.get(PATH).status_code == 409           # 담당을 확인할 수 없는 서버는 보여 주지 않는다
    monkeypatch.setattr(api, "MANAGES_ORG", lambda user, org: (user, org) == (ALICE, "org"))
    assert a.get(PATH).status_code == 200
    missing = a.get("/api/courses/none/budget")
    assert b.get(PATH).status_code == missing.status_code == 404 and b.get(PATH).json() == missing.json()
    monkeypatch.setattr(api, "MANAGES_ORG", lambda user, org: "yes")
    assert a.get(PATH).status_code == 404
    monkeypatch.setattr(api, "COURSE_BUDGETS", None)
    assert a.get(PATH).status_code == 409


def test_a_course_that_does_not_exist_is_never_asked_about(course, site, monkeypatch):  # noqa: F811
    gh, _ = site
    a, asked = browser(), []
    login(a, gh, A)
    monkeypatch.setattr(api, "COURSE_BUDGETS", course.budgets())
    monkeypatch.setattr(api, "MANAGES_ORG", lambda user, org: asked.append(org) or True)
    assert a.get("/api/courses/none/budget").status_code == 404 and asked == []


@pytest.mark.parametrize("user,revoked,status", [(None, False, 401), (ALICE, True, 403), (ALICE, False, 200)])
def test_without_a_current_login_nothing_is_shown(course, user, revoked, status):
    def require_current(_):
        if revoked:
            raise HTTPException(403)

    app = FastAPI()
    app.include_router(course_budget_api.router(course.budgets, lambda: lambda *_: True, lambda _: user, require_current))
    assert TestClient(app).get(PATH).status_code == status


def test_the_answer_says_what_was_used_and_what_is_missing(course, site, monkeypatch):  # noqa: F811
    gh, _ = site
    a = browser()
    login(a, gh, A)
    course.running(expires=NOW + timedelta(hours=10))
    course.set("courses", budget_limit_usd=D("0.2"))
    monkeypatch.setattr(api, "COURSE_BUDGETS", course.budgets(not_recorded=cb.NOT_YET))
    monkeypatch.setattr(api, "MANAGES_ORG", lambda *_: True)
    assert a.get(PATH).json() == {
        "course_id": "c1", "name": "1기", "starts_at": "2026-12-27T00:00:00+09:00", "ends_at": "2027-01-01T00:00:00+09:00",
        "calculated_at": "2026-12-27T15:00:00+00:00", "collected_until": "2026-12-27T14:40:00+00:00", "confirmed": False,
        "limit_usd": "0.200000", "used_usd": "0.109200", "cloud_usd": "0.109200", "snapshot_usd": "0.000000", "planned_usd": "0.182000", "rate_percent": "54.60",
        "remaining_usd": "0.090800", "over_by_usd": "0.000000", "stage": "notice", "projected_over_by_usd": "0.091200",
        "unconfirmed": [{"reason": r, "resources": None, "message": cb.REASONS[r]} for r in ("cpc_fee_not_recorded", "resources_not_linked")],
        "note": course_budget_api.NOTE}
    course.set("courses", budget_limit_usd=None)
    body = a.get(PATH).json()
    assert [k for k, v in body.items() if v is None] == ["limit_usd", "rate_percent", "remaining_usd", "over_by_usd", "stage", "projected_over_by_usd"]


def test_snapshots_are_said_to_be_the_most_they_can_be(course):
    course.running()
    plain = course_budget_api._out(course.of())
    assert (plain.snapshot_usd, plain.note) == ("0.000000", course_budget_api.NOTE)
    course.own(SNAP)
    course.save(created_snapshot(SNAP, at(9), READ, size_gb=8))
    now, before = course_budget_api._out(course.of()), course_budget_api._out(course.of(now=at(9) - timedelta(days=1)))
    assert (now.snapshot_usd, now.confirmed) == ("0.003616", True)
    assert D(now.cloud_usd) == D(plain.cloud_usd) + D(now.snapshot_usd)
    course.own(DISK)
    course.save(created_volume(DISK, at(9), READ, size_gb=8, volume_type="gp3"))
    assert course_budget_api._out(course.of()).snapshot_usd == now.snapshot_usd
    course.save(deleted_storage(SNAP, at(15), READ, kept_until=at(15)))
    gone = course.of()                                             # 지운 스냅샷은 이미 쓴 금액에만 들어 있다
    assert (gone.planned_snapshot, gone.cloud.snapshot > 0) == (0, True)
    for body in (now, before, course_budget_api._out(gone)):       # 과정이 시작되기 전에는 앞으로 쓸 비용에만 들어 있다
        assert body.note.endswith("스냅샷은 원본 디스크 전체 크기로 계산한 최대 추정이에요.")


def test_a_failure_to_read_is_not_an_amount(course, site, monkeypatch, caplog):  # noqa: F811
    gh, _ = site
    a = browser()
    login(a, gh, A)
    course.set("courses", ends_on="secret-id")
    monkeypatch.setattr(api, "COURSE_BUDGETS", course.budgets())
    monkeypatch.setattr(api, "MANAGES_ORG", lambda *_: True)
    answer = a.get(PATH)
    assert answer.status_code == 503 and "secret-id" not in answer.text + caplog.text
