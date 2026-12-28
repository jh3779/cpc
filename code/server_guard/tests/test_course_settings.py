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

from server_guard import api, course_settings_api
from server_guard.course_budget import KST, CourseBudgets
from server_guard.course_settings import CourseConflict, CourseNotFound, CourseSettings, InvalidCourse, checked
from test_db import db, empty  # noqa: F401 — pytest가 쓰는 fixture
from test_web_auth import A, B, browser, login, site  # noqa: F401 — fixture

ALICE = A[0]
FIRST = {"name": "1기", "starts_on": "2027-01-04", "ends_on": "2027-03-26", "budget_limit_usd": "1000.50"}


def setting(**changed):
    return checked(**{**FIRST, **changed})


@pytest.fixture
def settings(db):  # noqa: F811
    with db.transaction() as tx:
        for org, mode in (("org", "academy"), ("org2", None), ("solo", "personal")):
            tx.insert("institutions", institution_id=org, mode=mode)
    return CourseSettings(db)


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
    assert (old.name, old.starts_on, old.ends_on, old.budget_limit_usd) == (None, None, None, None)
    assert settings.change("org", "old", setting(), version=old.version).name == "1기"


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


def test_the_saved_budget_and_period_are_what_the_calculation_reads(settings, db):  # noqa: F811
    first = settings.create("org", setting())
    course = CourseBudgets(db, lambda *_: None, lambda *_: None, now=lambda: datetime(2027, 1, 10, tzinfo=KST)).of(first.course_id).course
    assert (course.name, course.limit) == ("1기", D("1000.50"))
    assert (course.start, course.end) == (datetime(2027, 1, 4, tzinfo=KST), datetime(2027, 3, 27, tzinfo=KST))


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


def test_a_failure_does_not_show_its_text(web, monkeypatch, caplog):
    def broken(*_):
        raise RuntimeError("secret-host")

    monkeypatch.setattr(api, "MANAGES_ORG", broken)
    answer = web[0].get(PATH)
    assert answer.status_code == 503 and "secret-host" not in answer.text + caplog.text and "RuntimeError" in caplog.text
