"""담당 기관이 정하는 교육 과정의 기간·예산. 기록은 모두 가상이다."""
import re
import unicodedata
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from decimal import Decimal as D
from threading import Barrier

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from server_guard import api, course_settings, course_settings_api
from server_guard.course_budget import KST, CourseBudgets
from server_guard.course_settings import CourseConflict, CourseNotFound, CourseSettings, InvalidCourse, checked
from server_guard.db import Duplicate
from server_guard.org_audit import ResultUnknown
from test_db import db, empty  # noqa: F401 — pytest가 쓰는 fixture
from test_org_members import _break_first, log  # noqa: F401 — fixture
from test_web_auth import A, B, browser, login, site  # noqa: F401 — fixture

ALICE, BOB = A[0], B[0]
FIRST = {"name": "1기", "starts_on": "2027-01-04", "ends_on": "2027-03-26", "budget_limit_usd": "1000.50"}


def setting(**changed):
    return checked(**{**FIRST, **changed})


class Settings(CourseSettings):
    """따로 적지 않으면 alice가 요청한다."""

    def create(self, institution_id, new, *, github_id=ALICE):
        return super().create(institution_id, new, github_id=github_id)

    def change(self, institution_id, course_id, new, *, version, github_id=ALICE):
        return super().change(institution_id, course_id, new, version=version, github_id=github_id)


@pytest.fixture
def settings(db, log):  # noqa: F811
    """alice는 세 기관의 담당이고, bob은 org의 교육생이다."""
    with db.transaction() as tx:
        for github_id in (ALICE, BOB):
            tx.insert("users", github_id=github_id, revoke_epoch=0, link_version=0)
        for org, mode in (("org", "academy"), ("org2", None), ("solo", "personal")):
            tx.insert("institutions", institution_id=org, mode=mode)
            tx.insert("members", member_id=f"mem_{org}", institution_id=org, github_id=ALICE, role="institution_manager",
                      status="active", membership_version=1)
        tx.insert("members", member_id="mem_bob", institution_id="org", github_id=BOB, role="student", status="active",
                  membership_version=1)
    return Settings(db, log)


def row(db, course_id):  # noqa: F811
    with db.transaction() as tx:
        return tx.one("SELECT * FROM courses WHERE course_id = ?", (course_id,))


# ---- 받는 값 ----
def test_what_the_institution_wrote_is_kept():
    kept = setting(name="  봄 과정 1기 ")
    assert (kept.name, kept.starts_on, kept.ends_on, kept.budget_limit_usd) == ("봄 과정 1기", "2027-01-04", "2027-03-26", D("1000.50"))
    assert setting(budget_limit_usd=None).budget_limit_usd is None and setting(ends_on="2027-01-04").ends_on == "2027-01-04"
    assert setting(budget_limit_usd="0.01").budget_limit_usd == D("0.01") and setting(budget_limit_usd="1000000000").budget_limit_usd == 10 ** 9
    assert setting(name="가" * 100).name == "가" * 100
    assert setting(name=unicodedata.normalize("NFD", "봄 과정")).name == "봄 과정"
    assert setting(starts_on="2020-01-01", ends_on="2100-12-31")


@pytest.mark.parametrize("bad", [
    {"name": ""}, {"name": "   "}, {"name": "가" * 101}, {"name": "1기\n2기"}, {"name": "1기\u200b"},
    {"starts_on": "2027-03-27"}, {"starts_on": "2027-02-30"}, {"starts_on": "20270104"}, {"starts_on": "2027-1-4"}, {"starts_on": ""},
    {"starts_on": "2019-12-31"}, {"ends_on": "2101-01-01"}, {"ends_on": "２０２７-03-26"},
    {"budget_limit_usd": "0"}, {"budget_limit_usd": "0.00999999"}, {"budget_limit_usd": "-1"}, {"budget_limit_usd": "1e3"},
    {"budget_limit_usd": "1,000"}, {"budget_limit_usd": ""}, {"budget_limit_usd": "NaN"}, {"budget_limit_usd": "1000000000.01"}])
def test_other_values_are_refused(bad):
    with pytest.raises(InvalidCourse):
        setting(**bad)


# ---- 저장 ----
def test_a_new_course_is_saved_and_listed(settings, db):  # noqa: F811
    later, first = settings.create("org", setting(name="2기", starts_on="2027-02-01", budget_limit_usd=None)), settings.create("org", setting())
    settings.create("org2", setting())                                # 다른 기관은 같은 이름을 쓸 수 있다
    assert settings.of("org") == [first, later] and settings.of("none") == []
    saved = row(db, first.course_id)
    assert {k: saved[k] for k in ("institution_id", "name", "starts_on", "ends_on", "course_tag")} == {
        "institution_id": "org", "name": "1기", "starts_on": "2027-01-04", "ends_on": "2027-03-26", "course_tag": None}
    assert D(str(saved["budget_limit_usd"])) == first.budget_limit_usd == D("1000.50") and later.budget_limit_usd is None


@pytest.mark.parametrize("amount", ["100", "0.01", "1000000000", "12.34567891"])
def test_the_amount_and_version_read_back_the_same(settings, amount):
    made = settings.create("org", setting(budget_limit_usd=amount))
    assert made.budget_limit_usd == D(amount) and settings.of("org") == [made]


def test_a_change_replaces_the_four_values_of_that_course_only(settings):
    first, other = settings.create("org", setting()), settings.create("org", setting(name="2기"))
    new = setting(name="1기 연장", starts_on="2027-01-05", ends_on="2027-04-30", budget_limit_usd="0.01")       # 낮추는 것도 기관이 정한다
    changed = settings.change("org", first.course_id, new, version=first.version)
    assert (changed.name, changed.starts_on, changed.ends_on, changed.budget_limit_usd) == ("1기 연장", "2027-01-05", "2027-04-30", D("0.01"))
    assert changed.course_id == first.course_id and settings.of("org") == [other, changed]


@pytest.mark.parametrize("changed", [{"name": "x"}, {"starts_on": "2027-01-05"}, {"ends_on": "2027-03-27"}, {"budget_limit_usd": "1"}])
def test_a_change_made_from_an_old_screen_is_refused(settings, changed):
    first = settings.create("org", setting())
    settings.change("org", first.course_id, setting(**changed), version=first.version)
    with pytest.raises(CourseConflict, match="그사이"):
        settings.change("org", first.course_id, setting(name="늦은 변경"), version=first.version)
    assert settings.of("org")[0].name == changed.get("name", "1기")


def test_a_value_put_back_does_not_reopen_an_old_screen(settings):
    first = settings.create("org", setting())
    raised = settings.change("org", first.course_id, setting(budget_limit_usd="2000"), version=first.version)
    back = settings.change("org", first.course_id, setting(), version=raised.version)
    assert back.budget_limit_usd == first.budget_limit_usd and len({first.version, raised.version, back.version}) == 3
    for old in (first, raised):
        with pytest.raises(CourseConflict, match="그사이"):
            settings.change("org", first.course_id, setting(name="늦은 변경"), version=old.version)
    assert settings.of("org") == [back]


def test_a_decided_budget_is_not_emptied(settings):
    first = settings.create("org", setting(budget_limit_usd=None))
    still = settings.change("org", first.course_id, setting(name="이름만", budget_limit_usd=None), version=first.version)
    decided = settings.change("org", first.course_id, setting(), version=still.version)
    with pytest.raises(CourseConflict, match="비울 수 없어요"):
        settings.change("org", first.course_id, setting(budget_limit_usd=None), version=decided.version)
    assert settings.of("org") == [decided]


def test_one_institution_does_not_have_two_courses_of_the_same_name(settings):
    first, second = settings.create("org", setting()), settings.create("org", setting(name="2기"))
    with pytest.raises(CourseConflict, match="같은 이름"):
        settings.create("org", setting(name=" 1기"))
    with pytest.raises(CourseConflict, match="같은 이름"):
        settings.change("org", second.course_id, setting(), version=second.version)
    assert settings.change("org", first.course_id, setting(ends_on="2027-03-27"), version=first.version).name == "1기"
    assert len(settings.of("org")) == 2


def test_other_institutions_and_missing_courses_are_not_found(settings):
    first = settings.create("org", setting())
    for org, course_id in (("org2", first.course_id), ("org", "none"), ("none", first.course_id)):
        with pytest.raises(CourseNotFound):
            settings.change(org, course_id, setting(name="x"), version=first.version)
    with pytest.raises(CourseNotFound):
        settings.create("none", setting())
    with pytest.raises(CourseConflict, match="개인"):
        settings.create("solo", setting())
    assert settings.of("org") == [first] and settings.of("solo") == []


def test_a_row_without_dates_can_be_read_and_repaired(settings, db):  # noqa: F811
    with db.transaction() as tx:
        tx.insert("courses", course_id="old", institution_id="org")
    old, = settings.of("org")
    assert (old.name, old.starts_on, old.ends_on, old.budget_limit_usd, old.version) == (None, None, None, None, "")
    with pytest.raises(CourseConflict, match="그사이"):
        settings.change("org", "old", setting(), version="다른 값")
    saved = settings.change("org", "old", setting(), version=old.version)
    assert saved.name == "1기" and saved.version
    with pytest.raises(CourseConflict, match="그사이"):
        settings.change("org", "old", setting(name="늦은 변경"), version=old.version)


def at_once(*calls):
    ready = Barrier(len(calls))

    def run(call):
        ready.wait()
        try:
            return call()
        except CourseConflict as refused:
            return refused

    with ThreadPoolExecutor(len(calls)) as pool:
        return list(pool.map(run, calls))


def test_of_two_people_at_once_only_one_is_saved(settings):
    made = at_once(*[lambda: settings.create("org", setting())] * 2)
    first, = settings.of("org")
    assert sorted(isinstance(r, CourseConflict) for r in made) == [False, True] and first in made
    done = at_once(*[lambda n=n: settings.change("org", first.course_id, setting(budget_limit_usd=n), version=first.version) for n in ("1", "2")])
    assert sorted(isinstance(r, CourseConflict) for r in done) == [False, True] and settings.of("org")[0] in done


def by_sql(tx, course_id):
    """SQL로 예산을 직접 고친다. ERD 문서대로 `settings_version`도 새 값으로 바꾼다."""
    tx.execute("UPDATE courses SET budget_limit_usd = ?, settings_version = 'sql' WHERE course_id = ?", (D(2000), course_id))


def test_a_save_that_waited_for_a_direct_sql_change_is_refused(settings, db):  # noqa: F811
    first = settings.create("org", setting())
    with ThreadPoolExecutor(1) as pool:
        with db.transaction() as tx:
            by_sql(tx, first.course_id)
            waiting = pool.submit(settings.change, "org", first.course_id, setting(name="x"), version=first.version)
            with pytest.raises(TimeoutError):
                waiting.result(timeout=0.5)
        with pytest.raises(CourseConflict):
            waiting.result(timeout=10)
    now, = settings.of("org")
    assert (now.name, now.budget_limit_usd, now.version) == ("1기", D(2000), "sql")


def test_a_direct_sql_change_during_a_save_is_kept(settings, db, monkeypatch):  # noqa: F811
    """`version`을 확인한 뒤에 시작한 SQL은 저장이 끝날 때까지 기다린다."""
    first, started = settings.create("org", setting()), []

    def change_by_sql():
        with db.transaction() as tx:
            by_sql(tx, first.course_id)

    with ThreadPoolExecutor(1) as pool:
        def after_the_check(*_):
            started.append(pool.submit(change_by_sql))
            with pytest.raises(TimeoutError):
                started[0].result(timeout=0.5)

        monkeypatch.setattr(course_settings, "_refuse_same_name", after_the_check)
        settings.change("org", first.course_id, setting(name="x"), version=first.version)
        started[0].result(timeout=10)
    now, = settings.of("org")
    assert (now.name, now.budget_limit_usd, now.version) == ("x", D(2000), "sql")


def test_the_saved_budget_and_period_are_what_the_calculation_reads(settings, db):  # noqa: F811
    first = settings.create("org", setting())
    course = CourseBudgets(db, lambda *_: None, lambda *_: None, now=lambda: datetime(2027, 1, 10, tzinfo=KST)).of(first.course_id).course
    assert (course.name, course.limit) == ("1기", D("1000.50"))
    assert (course.start, course.end) == (datetime(2027, 1, 4, tzinfo=KST), datetime(2027, 3, 27, tzinfo=KST))


# ---- 변경 기록 ----
WHO = {"actor_id": "mem_org", "actor_role": "institution_manager", "institution_id": "org"}


def records(log):  # noqa: F811
    assert log.verify() == [] and {(e["event"], e["actor"]) for e in log.entries} <= {("org_changed", "human")}
    return [(e["code"], e["details"]) for e in log.entries]


def attempts(log):  # noqa: F811
    """저장 시도마다 남은 코드들, 시도한 순서로."""
    assert all(e["request_id"] for e in log.entries)
    return [[e["code"] for e in log.for_request(number)] for number in dict.fromkeys(e["request_id"] for e in log.entries)]


def last_save(log):  # noqa: F811
    """취소되지 않은 마지막 변경 기록의 시도 번호."""
    return [e["request_id"] for e in log.entries if len(log.for_request(e["request_id"])) == 1][-1]


def update(db, statement, *params):  # noqa: F811
    with db.transaction() as tx:
        tx.execute(statement, params)


def test_a_new_course_leaves_who_and_what_was_set(settings, log):  # noqa: F811
    made, undecided = settings.create("org", setting()), settings.create("org", setting(name="2기", budget_limit_usd=None))
    dates = {"starts_on_before": None, "starts_on_after": "2027-01-04", "ends_on_before": None, "ends_on_after": "2027-03-26"}
    assert records(log) == [
        ("course_created", {**WHO, "course_id": made.course_id, **dates, "budget_limit_usd_before": None, "budget_limit_usd_after": "1000.5"}),
        ("course_created", {**WHO, "course_id": undecided.course_id, **dates})]


@pytest.mark.parametrize("changed,left", [
    ({"budget_limit_usd": "2000"}, {"budget_limit_usd_before": "1000.5", "budget_limit_usd_after": "2000"}),
    ({"starts_on": "2027-01-05"}, {"starts_on_before": "2027-01-04", "starts_on_after": "2027-01-05"}),
    ({"ends_on": "2027-04-30"}, {"ends_on_before": "2027-03-26", "ends_on_after": "2027-04-30"}),
    ({"name": "홍길동 과정"}, {"name_changed": True})])
def test_a_change_leaves_only_what_changed(settings, log, changed, left):  # noqa: F811
    first = settings.create("org", setting())
    settings.change("org", first.course_id, setting(**changed), version=first.version)
    assert records(log)[1:] == [("course_changed", {**WHO, "course_id": first.course_id, **left})]
    assert "1기" not in log.path.read_text() and "홍길동" not in log.path.read_text()


def test_the_version_is_the_number_of_the_record_that_saved_it(settings, db, log):  # noqa: F811
    first = settings.create("org", setting())
    assert first.version == row(db, first.course_id)["settings_version"] == last_save(log)
    changed = settings.change("org", first.course_id, setting(name="2기"), version=first.version)
    assert changed.version == row(db, first.course_id)["settings_version"] == last_save(log) != first.version


def test_saving_the_same_values_leaves_nothing(settings, log):  # noqa: F811
    first = settings.create("org", setting())
    assert settings.change("org", first.course_id, setting(budget_limit_usd="1000.500"), version=first.version) == first
    assert len(records(log)) == 1


def test_a_refused_request_leaves_nothing(settings, log):  # noqa: F811
    first = settings.create("org", setting())
    for refused in (lambda: settings.create("org", setting()), lambda: settings.create("solo", setting()),
                    lambda: settings.change("org", first.course_id, setting(name="x"), version="old"),
                    lambda: settings.change("org", first.course_id, setting(budget_limit_usd=None), version=first.version)):
        with pytest.raises(CourseConflict):
            refused()
    assert len(records(log)) == 1


@pytest.mark.parametrize("left", ["status = 'inactive'", "role = 'student'", "role = 'admin'", "role = NULL", "github_id = NULL"])
def test_someone_no_longer_in_charge_cannot_save(settings, db, log, left):  # noqa: F811
    first = settings.create("org", setting())
    update(db, f"UPDATE members SET {left} WHERE member_id = ?", "mem_org")
    refuses_and_keeps(settings, log, first, ALICE)


def refuses_and_keeps(settings, log, first, github_id, org="org"):  # noqa: F811
    with pytest.raises(CourseNotFound):
        settings.create(org, setting(name="x"), github_id=github_id)
    with pytest.raises(CourseNotFound):
        settings.change(org, first.course_id, setting(name="x"), version=first.version, github_id=github_id)
    assert settings.of("org") == [first] and len(records(log)) == 1


def test_a_student_a_stranger_and_another_spelling_of_the_institution_cannot_save(settings, log):  # noqa: F811
    first = settings.create("org", setting())
    refuses_and_keeps(settings, log, first, BOB)
    refuses_and_keeps(settings, log, first, 999)
    refuses_and_keeps(settings, log, first, ALICE, org="org ")       # MySQL은 끝의 빈칸을 무시하고 찾는다


def test_a_person_removed_while_the_request_waits_cannot_save(settings, db, log):  # noqa: F811
    """담당을 빼는 쪽이 기관 행을 잠근 동안 온 요청은 기다렸다가 거부된다."""
    first = settings.create("org", setting())
    with ThreadPoolExecutor(1) as pool:
        with db.transaction() as tx:
            tx.one("SELECT institution_id FROM institutions WHERE institution_id = ?" + tx.for_update, ("org",))
            waiting = pool.submit(settings.change, "org", first.course_id, setting(name="x"), version=first.version)
            with pytest.raises(TimeoutError):
                waiting.result(timeout=0.5)
            tx.execute("UPDATE members SET status = 'inactive' WHERE member_id = ?", ("mem_org",))
        with pytest.raises(CourseNotFound):
            waiting.result(timeout=10)
    assert settings.of("org") == [first] and len(records(log)) == 1


@pytest.fixture(params=["create", "change"])
def write(request, settings):
    """과정을 만들거나 고치는 요청 하나. (요청, 남는 코드, 저장 전 이름들)."""
    if request.param == "create":
        return lambda: settings.create("org", setting(name="새 이름")), "course_created", []
    first = settings.create("org", setting())
    return lambda: settings.change("org", first.course_id, setting(name="새 이름"), version=first.version), "course_changed", ["1기"]


def names(settings):
    return [course.name for course in settings.of("org")]


def test_what_cannot_be_recorded_is_not_saved(write, settings, log, monkeypatch):  # noqa: F811
    call, _, before = write

    def full(*_, **__):
        raise OSError("disk full")

    monkeypatch.setattr(log, "append", full)
    with pytest.raises(OSError):
        call()
    assert names(settings) == before


def test_without_a_record_book_nothing_is_saved(settings, db):  # noqa: F811
    first = settings.create("org", setting())
    with pytest.raises(RuntimeError):
        Settings(db).create("org", setting(name="x"))
    with pytest.raises(RuntimeError):
        Settings(db).change("org", first.course_id, setting(name="x"), version=first.version)
    assert Settings(db).of("org") == [first]


def test_a_record_of_a_course_that_was_not_saved_is_cancelled(write, settings, db, log, monkeypatch):  # noqa: F811
    call, code, before = write
    restore = _break_first(db, monkeypatch, after_commit=False)
    with pytest.raises(RuntimeError, match="commit failed"):
        call()
    restore()
    (wrote, details), (then, cancelled) = records(log)[-2:]
    assert (wrote, then, cancelled) == (code, "cancelled", {**details, "of_code": code}) and names(settings) == before
    assert attempts(log)[len(before):] == [[code, "cancelled"]]


def test_a_connection_lost_right_after_saving_is_a_success(write, settings, db, log, monkeypatch):  # noqa: F811
    call, code, before = write
    restore = _break_first(db, monkeypatch, after_commit=True)
    saved = call()
    restore()
    assert settings.of("org") == [saved] and saved.name == "새 이름"
    assert [c for c, _ in records(log)][len(before):] == [code]


@pytest.mark.parametrize("after_commit", [True, False])
def test_when_the_database_cannot_be_read_again_the_result_is_unknown(write, settings, db, log, monkeypatch, after_commit):  # noqa: F811
    call, code, before = write
    restore = _break_first(db, monkeypatch, after_commit=after_commit, then_down=True)
    with pytest.raises(ResultUnknown, match="다시 불러와"):
        call()
    restore()
    assert names(settings) == (["새 이름"] if after_commit else before)
    assert [c for c, _ in records(log)][len(before):] == [code, "result_unknown"]
    assert attempts(log)[len(before):] == [[code, "result_unknown"]]


@pytest.mark.parametrize("error", [lambda text: RuntimeError(1213, text), Duplicate], ids=["deadlock", "duplicate"])
def test_a_clash_is_cancelled_and_saved_once_again(write, settings, db, log, monkeypatch, error):  # noqa: F811
    call, code, before = write
    restore = _break_first(db, monkeypatch, after_commit=False, error=error)
    saved = call()
    restore()
    assert settings.of("org") == [saved] and [c for c, _ in records(log)][len(before):] == [code, "cancelled", code]
    assert attempts(log)[len(before):] == [[code, "cancelled"], [code]] and saved.version == last_save(log)


def test_a_clash_that_does_not_end_is_given_up(write, settings, log, monkeypatch):  # noqa: F811
    call, code, before = write
    real = log.append

    def clash(*args, **kwargs):
        real(*args, **kwargs)
        if kwargs["code"] == code:
            raise RuntimeError(1213, "deadlock")

    monkeypatch.setattr(log, "append", clash)
    with pytest.raises(RuntimeError, match="deadlock"):
        call()
    assert names(settings) == before and [c for c, _ in records(log)][len(before):] == [code, "cancelled"] * 5
    assert attempts(log)[len(before):] == [[code, "cancelled"]] * 5


def test_when_even_the_cancel_cannot_be_recorded_the_first_error_is_told(write, settings, db, log, monkeypatch):  # noqa: F811
    call, code, before = write
    real, restore = log.append, _break_first(db, monkeypatch, after_commit=False)

    def full(*args, **kwargs):
        if kwargs["code"] == "cancelled":
            raise OSError("disk full")
        return real(*args, **kwargs)

    monkeypatch.setattr(log, "append", full)
    with pytest.raises(RuntimeError, match="commit failed"):
        call()
    restore()
    assert names(settings) == before and [c for c, _ in records(log)][len(before):] == [code]


def test_a_change_someone_else_changed_again_is_unknown(settings, db, log, monkeypatch):  # noqa: F811
    first = settings.create("org", setting())
    restore, look = _break_first(db, monkeypatch, after_commit=True), settings._now

    def changed_again(*args):
        update(db, "UPDATE courses SET budget_limit_usd = '7', settings_version = 'sql' WHERE course_id = ?", first.course_id)
        return look(*args)

    monkeypatch.setattr(settings, "_now", changed_again)
    with pytest.raises(ResultUnknown):
        settings.change("org", first.course_id, setting(budget_limit_usd="5"), version=first.version)
    restore()
    assert [c for c, _ in records(log)] == ["course_created", "course_changed", "result_unknown"]


def test_a_saved_change_put_back_by_someone_else_is_not_called_cancelled(settings, db, log, monkeypatch):  # noqa: F811
    first = settings.create("org", setting())
    restore, look = _break_first(db, monkeypatch, after_commit=True), settings._now

    def put_back(*args):
        monkeypatch.setattr(settings, "_now", look)
        settings.change("org", first.course_id, setting(), version=look(*args).version)
        return look(*args)

    monkeypatch.setattr(settings, "_now", put_back)
    with pytest.raises(ResultUnknown):
        settings.change("org", first.course_id, setting(budget_limit_usd="5"), version=first.version)
    restore()
    assert attempts(log)[1:] == [["course_changed", "result_unknown"], ["course_changed"]]


@pytest.mark.parametrize("name", ["첫 탭", "둘째 탭"], ids=["other", "same"])
def test_an_unknown_result_points_to_its_own_attempt(settings, db, log, monkeypatch, name):  # noqa: F811
    """저장하지 못한 요청이 결과를 확인하기 전에 다른 탭이 이름을 바꾸면, 같은 이름이어도 내 저장으로 보지 않는다."""
    first = settings.create("org", setting())
    restore, look = _break_first(db, monkeypatch, after_commit=False), settings._now

    def other_tab_saved(*args):
        monkeypatch.setattr(settings, "_now", look)
        settings.change("org", first.course_id, setting(name="둘째 탭"), version=first.version)
        return look(*args)

    monkeypatch.setattr(settings, "_now", other_tab_saved)
    with pytest.raises(ResultUnknown):
        settings.change("org", first.course_id, setting(name=name), version=first.version)
    restore()
    assert [c for c, _ in records(log)][1:] == ["course_changed", "course_changed", "result_unknown"] and names(settings) == ["둘째 탭"]
    assert attempts(log)[1:] == [["course_changed", "result_unknown"], ["course_changed"]] and settings.of("org")[0].version == last_save(log)


# ---- 경로 ----
PATH = "/api/org/org/courses"


@pytest.fixture
def web(settings, site, monkeypatch):  # noqa: F811
    """alice만 org의 담당이다."""
    a, b = browser(), browser()
    login(a, site[0], A)
    login(b, site[0], B)
    monkeypatch.setattr(api, "COURSE_SETTINGS", settings)
    monkeypatch.setattr(api, "MANAGES_ORG", lambda user, org: (user, org) == (ALICE, "org"))
    return a, b


def test_the_institution_in_charge_makes_and_changes_a_course(web):
    a, _ = web
    made = a.post(PATH, json=FIRST)
    assert made.status_code == 200 and re.fullmatch("[0-9a-f]{32}", made.json()["course_id"])
    assert made.json() == {**FIRST, "budget_limit_usd": "1000.5", "course_id": made.json()["course_id"], "version": made.json()["version"]}
    assert a.get(PATH).json() == {"courses": [made.json()]}
    one = f"{PATH}/{made.json()['course_id']}"
    changed = a.post(one, json={**FIRST, "budget_limit_usd": "2000", "version": made.json()["version"]})
    assert changed.status_code == 200 and changed.json()["budget_limit_usd"] == "2000" and a.get(PATH).json() == {"courses": [changed.json()]}
    stale = a.post(one, json={**FIRST, "version": made.json()["version"]})
    assert stale.status_code == 409 and "그사이" in stale.json()["detail"]


def test_everyone_else_gets_the_same_answer_and_changes_nothing(web, settings):
    a, b = web
    first = settings.create("org", setting())
    change = {**FIRST, "name": "x", "version": first.version}
    answers = [b.get(PATH), b.post(PATH, json=FIRST), b.post(f"{PATH}/{first.course_id}", json=change), a.get("/api/org/org2/courses"),
               a.post("/api/org/none/courses", json=FIRST), a.post(f"{PATH}/none", json=change)]
    assert {(r.status_code, r.text) for r in answers} == {(404, answers[0].text)}
    stranger = browser()
    assert stranger.get(PATH).status_code == stranger.post(PATH, json=FIRST).status_code == 401
    assert settings.of("org") == [first]


def test_only_a_plain_yes_opens_it_and_an_unconnected_server_refuses(web, monkeypatch):
    a, _ = web
    monkeypatch.setattr(api, "MANAGES_ORG", lambda *_: "yes")
    assert a.get(PATH).status_code == 404
    monkeypatch.setattr(api, "MANAGES_ORG", None)
    assert a.get(PATH).status_code == a.post(PATH, json=FIRST).status_code == 409
    monkeypatch.setattr(api, "MANAGES_ORG", lambda *_: True)
    monkeypatch.setattr(api, "COURSE_SETTINGS", None)
    assert a.get(PATH).status_code == 409


@pytest.mark.parametrize("bad", [{"budget_limit_usd": 1000}, {"budget_limit_usd": "0"}, {"name": ""}, {"ends_on": "2026-01-01"}, {"course_id": "mine"},
                                 {"name": None}])
def test_a_wrong_value_is_said_and_not_saved(web, settings, bad):
    assert web[0].post(PATH, json={**FIRST, **bad}).status_code == 422 and settings.of("org") == []


def test_the_budget_must_be_written_even_when_undecided(web, settings):
    a, _ = web
    without = {k: v for k, v in FIRST.items() if k != "budget_limit_usd"}
    assert a.post(PATH, json=without).status_code == 422 and settings.of("org") == []
    assert a.post(PATH, json={**without, "budget_limit_usd": None}).json()["budget_limit_usd"] is None


def test_a_request_from_another_site_is_refused(web, settings):
    assert web[0].post(PATH, json=FIRST, headers={"origin": "https://evil.example"}).status_code == 403 and settings.of("org") == []


@pytest.mark.parametrize("user,revoked,status", [(None, False, 401), (ALICE, True, 403), (ALICE, False, 200)])
def test_without_a_current_login_nothing_is_saved(settings, user, revoked, status):
    def require_current(_):
        if revoked:
            raise HTTPException(403)

    app = FastAPI()
    app.include_router(course_settings_api.router(lambda: settings, lambda: lambda *_: True, lambda _: user, require_current))
    assert TestClient(app).post(PATH, json=FIRST).status_code == status and len(settings.of("org")) == (status == 200)


def test_the_record_names_the_person_who_is_logged_in(web, db, log, monkeypatch):  # noqa: F811
    _, b = web
    monkeypatch.setattr(api, "MANAGES_ORG", lambda *_: True)
    assert b.post(PATH, json=FIRST).status_code == 404               # 담당 확인이 그렇다고 해도 저장할 때 다시 본다
    update(db, "UPDATE members SET role = 'institution_manager' WHERE member_id = ?", "mem_bob")
    made = b.post(PATH, json=FIRST).json()
    assert b.post(f"{PATH}/{made['course_id']}", json={**FIRST, "name": "x", "version": made["version"]}).status_code == 200
    assert [(code, details["actor_id"]) for code, details in records(log)] == [("course_created", "mem_bob"), ("course_changed", "mem_bob")]


def test_an_unknown_result_asks_to_look_again(web, settings, monkeypatch, caplog):
    def unknown(*_, **__):
        raise ResultUnknown("과정 목록을 다시 불러와 확인해 주세요.") from ConnectionError("secret-host")

    monkeypatch.setattr(settings, "create", unknown)
    answer = web[0].post(PATH, json=FIRST)
    assert (answer.status_code, answer.json()["detail"]) == (503, "과정 목록을 다시 불러와 확인해 주세요.")
    assert "ConnectionError" in caplog.text and "secret-host" not in answer.text + caplog.text


def test_a_failure_does_not_show_its_text(web, monkeypatch, caplog):
    def broken(*_):
        raise RuntimeError("secret-host")

    monkeypatch.setattr(api, "MANAGES_ORG", broken)
    answer = web[0].get(PATH)
    assert answer.status_code == 503 and "secret-host" not in answer.text + caplog.text and "RuntimeError" in caplog.text
