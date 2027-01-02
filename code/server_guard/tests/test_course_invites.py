"""과정의 이름 명단, 초대 링크, 교육생의 가입(3.1, 이슈 #603). SQLite는 늘, MySQL은 `SERVER_GUARD_TEST_MYSQL_URL`이 있으면 돈다."""
import json
import threading
import unicodedata
from datetime import datetime, timedelta, timezone

import pytest

from server_guard import course_invites as ci, org_members as om
from server_guard.course_settings import CourseNotFound
from server_guard.org_audit import ResultUnknown
from test_db import db, empty  # noqa: F401 — pytest가 쓰는 fixture
from test_org_members import _break_first, log  # noqa: F401 — fixture

BOSS, KIM, LEE = 1, 11, 12
LAST = "2027-03-31"


def _at_once(count, work):
    """`work(0..count-1)`을 한꺼번에 시작한다. test_login_store에서 가져오면 FastAPI가 없을 때 이 파일까지 건너뛴다."""
    gate, results = threading.Barrier(count), []

    def run(number):
        gate.wait()
        try:
            results.append(work(number))
        except Exception as error:
            results.append(type(error))
    threads = [threading.Thread(target=run, args=(number,)) for number in range(count)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    return results


class Clock:
    now = datetime(2027, 1, 4, 3, tzinfo=timezone.utc)

    def __call__(self):
        return self.now


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def course(db, log, clock):  # noqa: F811
    """org에 과정 c1·c2, other에 과정 far가 있고 담당은 모두 BOSS다. c1의 명단에는 「김하나」와 「이둘」이 있다."""
    with db.transaction() as tx:
        tx.insert("users", github_id=BOSS, login="boss", revoke_epoch=0, link_version=0)
        for org, courses in (("org", ("c1", "c2")), ("other", ("far",))):
            tx.insert("institutions", institution_id=org, name="가상 교육원", mode=om.ACADEMY)
            tx.insert("members", member_id=f"boss-{org}", institution_id=org, github_id=BOSS, role=om.MANAGER, status="active",
                      membership_version=1)
            for name in courses:
                tx.insert("courses", course_id=name, institution_id=org, name=f"{name} 과정", starts_on="2027-01-04", ends_on=LAST)
    store = ci.CourseInvites(db, log, now=clock)
    store.add_names("org", "c1", ["김하나", "이둘"], github_id=BOSS)
    log.entries.clear()
    log.path.unlink()
    return store


def _rows(db, table, where="1 = 1"):  # noqa: F811
    with db.transaction() as tx:
        return tx.all(f"SELECT * FROM {table} WHERE {where}")


def _run(db, statement, *params):  # noqa: F811
    with db.transaction() as tx:
        assert tx.execute(statement, params)


def _link(store, course="c1", *, org="org", cap=20, last=LAST):
    if not store.students(org, course)["roster"]:
        store.add_names(org, course, ["김하나", "이둘"], github_id=BOSS)
    made, token = store.create(org, course, student_cap=cap, expires_on=last, github_id=BOSS)
    return made["invite_id"], store.check(token), token


def _join(store, invite, who=KIM, name="김하나", agree=True):
    return store.join(invite, who, f"user{who}", name=name, stop_at_90=agree, text_version=ci.CONSENT_VERSION)


def _names(store, course="c1"):
    return {line["name"]: line for line in store.students("org", course)["roster"]}


def _refused(status, work):
    with pytest.raises(ci.Refused) as refused:
        work()
    assert refused.value.status == status
    return str(refused.value)


def _leave(db, member, *, readmitted=False):  # noqa: F811
    """과정에서 제외하기(PR 3)가 남길 기록."""
    _run(db, "UPDATE course_memberships SET is_active = NULL, left_at = ?, readmitted_at = ? WHERE member_id = ? AND is_active = 1",
         "2027-01-05T00:00:00+00:00", "2027-01-06T00:00:00+00:00" if readmitted else None, member)


# ---- 명단 ----
def test_names_are_added_once_whatever_the_spacing_or_the_unicode_form(course, db, log):  # noqa: F811
    result = course.add_names("org", "c1", [" 김 하나 ", "", unicodedata.normalize("NFD", "이둘"), "박\u00a0 셋"], github_id=BOSS)
    assert [entry["name"] for entry in result["added"]] == ["박 셋"] and result["already"] == ["김 하나", "이둘"]
    assert {row["name_key"] for row in _rows(db, "course_roster")} == {"김하나", "이둘", "박셋"}
    added, = log.entries
    assert (added["code"], added["details"]) == ("roster_added", {
        "actor_id": "boss-org", "actor_role": om.MANAGER, "institution_id": "org", "course_id": "c1",
        "roster_entry_ids": [result["added"][0]["roster_entry_id"]]})
    assert course.add_names("org", "c1", ["박셋"], github_id=BOSS) == {"added": [], "already": ["박셋"]} and len(log.entries) == 1
    assert course.add_names("org", "c2", ["김하나"], github_id=BOSS)["already"] == []


@pytest.mark.parametrize("names,text", [
    ([], "한 줄에 한 명씩"), (["  ", ""], "한 줄에 한 명씩"), (["박셋", "박 셋"], "「박 셋」가 두 번 있어요. 「박 셋A」"),
    (["박셋", "가" * 101], "100자"), (["박셋", "박\u202e셋"], "100자"), ([f"이름{n}" for n in range(501)], "500명"),
])
def test_a_list_that_cannot_be_saved_is_refused_as_a_whole(course, db, names, text):  # noqa: F811
    assert text in _refused(422, lambda: course.add_names("org", "c1", names, github_id=BOSS))
    assert len(_rows(db, "course_roster")) == 2


def test_a_name_is_removed_unless_someone_joined_with_it(course, db, log):  # noqa: F811
    lines = _names(course)
    assert _join(course, _link(course)[1]) is None
    assert "먼저 제외" in _refused(409, lambda: course.remove_name("org", "c1", lines["김하나"]["roster_entry_id"], github_id=BOSS))
    course.remove_name("org", "c1", lines["이둘"]["roster_entry_id"], github_id=BOSS)
    _refused(404, lambda: course.remove_name("org", "c1", lines["이둘"]["roster_entry_id"], github_id=BOSS))
    _refused(404, lambda: course.remove_name("org", "c2", lines["김하나"]["roster_entry_id"], github_id=BOSS))
    _leave(db, _rows(db, "course_memberships")[0]["member_id"])
    course.remove_name("org", "c1", lines["김하나"]["roster_entry_id"], github_id=BOSS)    # 가입 기록이 가리켜 행은 남는다
    assert [(row["name"], row["name_key"]) for row in _rows(db, "course_roster")] == [(None, None)]
    assert _names(course) == {} and [e["code"] for e in log.entries][-2:] == ["roster_removed"] * 2


# ---- 링크 ----
def test_a_link_sets_the_seats_of_the_course_and_keeps_only_a_hash(course, db, log):  # noqa: F811
    made, token = course.create("org", "c1", student_cap=20, expires_on="2027-02-01", github_id=BOSS)
    assert made == {"invite_id": made["invite_id"], "state": "open", "cancelled_at": None, "expires_on": "2027-02-01"}
    row, = _rows(db, "invites")
    assert (row["grant_role"], row["created_by"], row["expires_at"]) == (om.STUDENT, "boss-org", "2027-02-01T15:00:00+00:00")
    assert token not in json.dumps([row, log.entries]) and len(token) >= 40
    assert log.entries[0]["details"]["student_cap_before"] is None and log.entries[0]["details"]["student_cap_after"] == 20
    assert course.invites("org", "c1") == {"seats": 20, "joined": 0, "invites": [made]}
    opened = course.check(token)
    assert (opened.course_name, opened.institution_name, opened.expires_on) == ("c1 과정", "가상 교육원", "2027-02-01")


@pytest.mark.parametrize("cap,last,status", [
    (0, LAST, 422), (1001, LAST, 422), (20, "2027-01-03", 422), (20, "2027-04-01", 422), (20, "20270301", 422), (20, "2027-W05-1", 422),
    (20, "내일", 422)])
def test_a_link_with_impossible_seats_or_last_day_is_refused(course, db, cap, last, status):  # noqa: F811
    _refused(status, lambda: course.create("org", "c1", student_cap=cap, expires_on=last, github_id=BOSS))
    assert _rows(db, "invites") == [] and _rows(db, "courses", "course_id = 'c1'")[0]["student_cap"] is None


def test_a_link_needs_names_and_a_course_that_has_an_end(course, db):  # noqa: F811
    assert "이름을 먼저" in _refused(409, lambda: course.create("org", "c2", student_cap=20, expires_on=LAST, github_id=BOSS))
    _run(db, "UPDATE courses SET ends_on = NULL WHERE course_id = 'c1'")
    assert "끝나는 날" in _refused(409, lambda: course.create("org", "c1", student_cap=20, expires_on=LAST, github_id=BOSS))


def test_only_a_manager_of_that_institution_changes_its_courses(course, db, log):  # noqa: F811
    invite_id, invite, _ = _link(course)
    _join(course, invite)
    entry, before = _names(course)["이둘"]["roster_entry_id"], len(log.entries)
    for org, name, who in (("org", "c1", KIM), ("org", "c1", 99), ("other", "c1", BOSS), ("org", "none", BOSS), ("none", "c1", BOSS)):
        for work in (lambda: course.add_names(org, name, ["박셋"], github_id=who),
                     lambda: course.remove_name(org, name, entry, github_id=who),
                     lambda: course.unblock(org, name, "x", github_id=who),
                     lambda: course.create(org, name, student_cap=1, expires_on=LAST, github_id=who),
                     lambda: course.cancel(org, name, invite_id, github_id=who)):
            with pytest.raises(CourseNotFound):
                work()
    assert len(log.entries) == before


def test_the_state_of_a_link(course, db, clock):  # noqa: F811
    first, invite, token = _link(course, cap=1)
    second, _, _ = _link(course, cap=1, last="2027-01-10")

    def states():
        return {line["invite_id"]: line["state"] for line in course.invites("org", "c1")["invites"]}
    assert states() == {first: "open", second: "open"}
    _join(course, invite)
    assert states() == {first: "full", second: "full"}                # 인원은 링크마다가 아니라 과정으로 센다
    assert "다 차서" in _refused(409, lambda: course.check(token))
    _leave(db, _rows(db, "course_memberships")[0]["member_id"])
    assert states() == {first: "open", second: "open"}
    clock.now = datetime(2027, 1, 10, 14, 59, tzinfo=timezone.utc)     # 한국 시간으로 1월 10일 23시 59분
    assert states()[second] == "open"
    clock.now += timedelta(minutes=1)
    assert states() == {first: "open", second: "expired"}
    assert "지난 초대" in _refused(409, lambda: course.cancel("org", "c1", second, github_id=BOSS))
    cancelled = course.cancel("org", "c1", first, github_id=BOSS)
    assert cancelled["state"] == "cancelled" and course.cancel("org", "c1", first, github_id=BOSS) == cancelled
    assert "취소한" in _refused(409, lambda: course.check(token))
    _refused(404, lambda: course.cancel("org", "c2", first, github_id=BOSS))
    _refused(404, lambda: course.check(token[:-1]))


def test_a_link_ends_with_the_course_when_the_course_is_shortened(course, db, clock):  # noqa: F811
    _, _, token = _link(course)
    _run(db, "UPDATE courses SET ends_on = '2027-01-08' WHERE course_id = 'c1'")
    assert course.check(token).expires_on == "2027-01-08"
    clock.now = datetime(2027, 1, 8, 15, tzinfo=timezone.utc)
    assert "기한이 지난" in _refused(409, lambda: course.check(token))


# ---- 가입 ----
def test_joining_makes_a_student_without_a_team(course, db, log):  # noqa: F811
    _, invite, _ = _link(course)
    assert _join(course, invite, name=unicodedata.normalize("NFD", "김 하나")) is None
    member, = _rows(db, "members", f"github_id = {KIM}")
    assert (member["role"], member["status"], member["institution_id"]) == (om.STUDENT, "active", "org")
    record, = _rows(db, "course_memberships")
    assert (record["member_id"], record["invite_id"], record["is_active"]) == (member["member_id"], invite.invite_id, 1)
    consent, = _rows(db, "consents")
    assert (consent["course_id"], consent["kind"], consent["text_version"]) == ("c1", "stop_at_90", ci.CONSENT_VERSION)
    assert _rows(db, "enrollments") == []
    line = _names(course)["김하나"]
    assert (line["state"], line["login"], line["member_id"], line["stop_at_90"]) == ("joined", f"user{KIM}", member["member_id"], True)
    assert _names(course)["이둘"]["state"] == "waiting" and _names(course)["이둘"]["stop_at_90"] is None
    joined = log.entries[-1]
    assert (joined["code"], joined["details"]["result"], joined["details"]["actor_id"]) == ("student_join", "joined", member["member_id"])
    saved = json.dumps(log.entries, ensure_ascii=False)
    assert "김" not in saved and f"user{KIM}" not in saved
    assert om.SharedMembers(db).memberships(KIM) == [{
        "institution_id": "org", "institution_name": "가상 교육원", "member_id": member["member_id"], "role": om.STUDENT,
        "course": {"course_id": "c1", "name": "c1 과정"}, "team": None}]


def test_a_student_who_does_not_agree_still_joins(course, db):  # noqa: F811
    assert _join(course, _link(course)[1], agree=False) is None
    assert _rows(db, "consents") == [] and _names(course)["김하나"]["stop_at_90"] is False


@pytest.mark.parametrize("wrong", ["unknown", "taken", "closed", "empty"])
def test_every_unusable_name_is_counted_and_answered_alike_until_a_manager_unblocks(course, db, log, wrong):  # noqa: F811
    _, invite, _ = _link(course)
    name = {"unknown": "최없음", "empty": " "}.get(wrong, "이둘")
    if wrong == "taken":
        _join(course, invite, LEE, "이둘")
    elif wrong == "closed":
        _run(db, "UPDATE course_roster SET closed_at = '2027-01-04T00:00:00+00:00' WHERE name = '이둘'")
        assert _names(course)["이둘"]["state"] == "closed"
    answers = [_join(course, invite, name=name) for _ in range(5)]
    assert answers == ["invite_name"] * 4 + ["invite_blocked"] and _join(course, invite) == "invite_blocked"      # 맞는 이름도 거절한다
    assert _rows(db, "users", f"github_id = {KIM}") == []
    attempt, = _rows(db, "course_join_attempts")
    assert (attempt["github_id"], attempt["login"], attempt["failed_count"]) == (KIM, f"user{KIM}", 5)
    blocked, = course.students("org", "c1")["blocked"]
    assert blocked == {"course_join_attempt_id": attempt["course_join_attempt_id"], "login": f"user{KIM}", "blocked_at": attempt["blocked_at"]}
    details = log.entries[-1]["details"]
    assert details["result"] == "blocked" and details["course_join_attempt_id"] == attempt["course_join_attempt_id"]
    _refused(404, lambda: course.unblock("org", "c2", attempt["course_join_attempt_id"], github_id=BOSS))
    course.unblock("org", "c1", attempt["course_join_attempt_id"], github_id=BOSS)
    _refused(404, lambda: course.unblock("org", "c1", attempt["course_join_attempt_id"], github_id=BOSS))
    assert log.entries[-1]["code"] == "join_unblocked" and f"user{KIM}" not in json.dumps(log.entries)
    assert _join(course, invite, name="최없음") == "invite_name" and _join(course, invite) is None
    assert _rows(db, "course_join_attempts") == []                    # 가입하면 틀린 기록을 지운다


def test_wrong_names_are_counted_for_each_person_and_course(course):
    _, first, _ = _link(course)
    _, second, _ = _link(course, "c2")
    for _ in range(5):
        _join(course, first, name="최없음")
    assert _join(course, first) == "invite_blocked"
    assert _join(course, second) is None and _join(course, first, LEE) is None


def test_a_manager_does_not_become_a_student(course, db):  # noqa: F811
    assert _join(course, _link(course)[1], BOSS) == "invite_manager"
    assert _join(course, _link(course, "far", org="other")[1], KIM) is None
    assert _rows(db, "course_join_attempts") == []


def test_a_removed_student_needs_to_be_readmitted(course, db):  # noqa: F811
    _, invite, _ = _link(course)
    _join(course, invite)
    assert _join(course, invite, name="이둘") == "invite_member"
    member = _rows(db, "course_memberships")[0]["member_id"]
    _leave(db, member)
    _, another, _ = _link(course)
    assert _join(course, invite) == _join(course, another, name="이둘") == "invite_removed"
    _run(db, "UPDATE course_memberships SET readmitted_at = '2027-01-06T00:00:00+00:00'")
    assert _join(course, invite, agree=False) is None                  # 이번에 고른 것이 앞의 동의를 대신한다
    assert [row["is_active"] for row in _rows(db, "course_memberships", "1 = 1 ORDER BY left_at IS NULL")] == [None, 1]
    assert _names(course)["김하나"]["stop_at_90"] is False and len(_rows(db, "members", f"github_id = {KIM}")) == 1


def test_a_student_takes_one_course_at_a_time_in_an_institution(course, db, clock):  # noqa: F811
    _join(course, _link(course)[1])
    _run(db, "UPDATE courses SET ends_on = '2027-06-30' WHERE course_id = 'c2'")
    _, second, _ = _link(course, "c2", last="2027-06-30")
    assert _join(course, second) == "invite_other_course"
    assert _join(course, _link(course, "far", org="other")[1]) is None                # 다른 기관은 함께 들을 수 있다
    clock.now = datetime(2027, 3, 31, 15, tzinfo=timezone.utc)                        # 앞 과정이 끝난 다음 날
    assert _join(course, second) is None
    mine = {m["institution_id"]: m["course"]["course_id"] for m in om.SharedMembers(db).memberships(KIM)}
    assert mine == {"org": "c2", "other": "far"}


def test_a_link_that_changed_while_signing_in_is_refused(course, db, clock):  # noqa: F811
    cancelled, first, _ = _link(course)
    _, second, _ = _link(course, last="2027-01-05")
    course.cancel("org", "c1", cancelled, github_id=BOSS)
    assert _join(course, first) == "invite_cancelled"
    clock.now += timedelta(days=2)
    assert _join(course, second) == "invite_expired"
    _, third, _ = _link(course, cap=1)
    _join(course, third, LEE, "이둘")
    assert _join(course, third) == "invite_full" and _join(course, third, name="최없음") == "invite_full"
    assert _rows(db, "course_join_attempts") == []


def test_a_link_whose_institution_is_not_that_of_its_course_is_refused(course, db, log):  # noqa: F811
    invite_id, invite, token = _link(course)
    _run(db, "UPDATE invites SET institution_id = 'other', created_by = 'boss-other' WHERE invite_id = ?", invite_id)    # DB는 받는다
    before = len(log.entries)
    _refused(404, lambda: course.check(token))
    for institution in ("org", "other"):                               # 확인한 뒤 로그인하는 사이 어긋났어도 가입시키지 않는다
        assert _join(course, ci.OpenInvite(**{**vars(invite), "institution_id": institution})) == "failed"
    assert course.invites("org", "c1")["invites"] == []
    _refused(404, lambda: course.cancel("org", "c1", invite_id, github_id=BOSS))
    assert _rows(db, "members", f"github_id = {KIM}") == _rows(db, "course_memberships") == [] and len(log.entries) == before


def test_the_smaller_of_the_two_limits_decides(course, db):  # noqa: F811
    _, invite, _ = _link(course, cap=40)
    assert (lambda s: (s["member_cap"], s["student_cap"], s["seats"], s["joined"]))(course.students("org", "c1")) == (30, 40, 30, 0)
    names = [f"학생{n}" for n in range(31)]
    course.add_names("org", "c1", names, github_id=BOSS)
    answers = [_join(course, invite, 100 + n, name) for n, name in enumerate(names)]
    assert answers == [None] * 30 + ["invite_full"]
    _run(db, "UPDATE courses SET member_cap = 40 WHERE course_id = 'c1'")
    assert _join(course, invite, 130, names[30]) is None


def test_people_who_join_together_do_not_exceed_the_seats_or_share_a_name(course, db):  # noqa: F811
    names = [f"학생{n}" for n in range(8)]
    course.add_names("org", "c1", names, github_id=BOSS)
    _, invite, _ = _link(course, cap=3)
    answers = _at_once(8, lambda n: _join(course, invite, 100 + n, names[n]))
    assert sorted(map(str, answers)) == ["None"] * 3 + ["invite_full"] * 5 and len(_rows(db, "course_memberships", "is_active = 1")) == 3
    _run(db, "UPDATE courses SET student_cap = 20 WHERE course_id = 'c1'")
    answers = _at_once(6, lambda n: _join(course, invite, 200 + n, "김하나"))
    assert sorted(map(str, answers)) == ["None"] + ["invite_name"] * 5


def test_wrong_names_sent_together_are_all_counted(course, db):  # noqa: F811
    _, invite, _ = _link(course)
    answers = _at_once(8, lambda n: _join(course, invite, name="최없음"))
    assert sorted(answers) == ["invite_blocked"] * 4 + ["invite_name"] * 4
    assert _rows(db, "course_join_attempts")[0]["failed_count"] == 5


def test_attempts_are_forgotten_the_day_after_the_course(course, db, clock):  # noqa: F811
    _, invite, _ = _link(course)
    _, second, token = _link(course, "c2")
    _run(db, "UPDATE courses SET ends_on = '2027-06-30' WHERE course_id = 'c2'")
    _join(course, invite, name="최없음")
    _join(course, second, name="최없음")
    clock.now = datetime(2027, 3, 31, 14, 59, tzinfo=timezone.utc)
    course.forget_ended()
    assert len(_rows(db, "course_join_attempts")) == 2
    clock.now += timedelta(minutes=1)
    course.students("org", "c2")
    assert [row["course_id"] for row in _rows(db, "course_join_attempts")] == ["c2"]


# ---- 저장이 끊겼을 때 ----
def test_a_join_whose_connection_was_lost_after_the_commit_is_a_success(course, db, log, monkeypatch):  # noqa: F811
    _, invite, _ = _link(course)
    restore = _break_first(db, monkeypatch, after_commit=True)
    assert _join(course, invite) is None
    restore()
    assert log.entries[-1]["details"]["result"] == "joined" and len(_rows(db, "course_memberships")) == 1


def test_a_join_that_was_not_committed_is_cancelled(course, db, log, monkeypatch):  # noqa: F811
    _, invite, _ = _link(course)
    restore = _break_first(db, monkeypatch, after_commit=False)
    with pytest.raises(RuntimeError, match="commit failed"):
        _join(course, invite)
    restore()
    assert log.entries[-1]["code"] == "cancelled" and _rows(db, "course_memberships") == [] and _rows(db, "users", f"github_id = {KIM}") == []


@pytest.mark.parametrize("work", ["add", "remove", "create", "cancel", "unblock", "block"])
def test_every_change_is_read_back_when_the_connection_is_lost(course, db, log, monkeypatch, work):  # noqa: F811
    invite_id, invite, _ = _link(course)
    entry = _names(course)["이둘"]["roster_entry_id"]
    for _ in range(4 if work == "block" else 5):
        _join(course, invite, name="최없음")
    attempt = _rows(db, "course_join_attempts")[0]["course_join_attempt_id"]
    changes = {"add": lambda: course.add_names("org", "c1", ["박셋"], github_id=BOSS),
               "remove": lambda: course.remove_name("org", "c1", entry, github_id=BOSS),
               "create": lambda: course.create("org", "c1", student_cap=9, expires_on=LAST, github_id=BOSS),
               "cancel": lambda: course.cancel("org", "c1", invite_id, github_id=BOSS),
               "unblock": lambda: course.unblock("org", "c1", attempt, github_id=BOSS),
               "block": lambda: _join(course, invite, name="최없음")}
    for after_commit in (False, True):
        restore = _break_first(db, monkeypatch, after_commit=after_commit)
        # 확실한 때만 성공이나 취소로 남긴다. 새로 만든 행이 있어야 성공이고, 고치기 전 값이 남아 있어야 취소다
        if after_commit:
            expected = None if work in ("add", "create") else "result_unknown"
        else:
            expected = "result_unknown" if work == "add" else "cancelled"
        if expected == "result_unknown":
            with pytest.raises(ResultUnknown):
                changes[work]()
        elif expected == "cancelled":
            with pytest.raises(RuntimeError, match="commit failed"):
                changes[work]()
        else:
            changes[work]()
        restore()
        last = log.entries[-1]["code"]
        assert last == expected if expected else last not in ("cancelled", "result_unknown")


def test_a_block_released_before_it_is_read_back_is_not_recorded_as_cancelled(course, db, log, monkeypatch):  # noqa: F811
    _, invite, _ = _link(course)
    for _ in range(4):
        _join(course, invite, name="최없음")
    real = course._audit._settle

    def released_first(*args):
        _run(db, "DELETE FROM course_join_attempts WHERE blocked_at IS NOT NULL")    # 담당 기관이 먼저 풀었다
        return real(*args)
    monkeypatch.setattr(course._audit, "_settle", released_first)
    restore = _break_first(db, monkeypatch, after_commit=True)
    with pytest.raises(ResultUnknown):
        _join(course, invite, name="최없음")
    restore()
    assert log.entries[-1]["code"] == "result_unknown"


@pytest.mark.parametrize("work", ["add", "remove", "unblock", "block", "cancel"])
def test_the_same_change_by_another_request_is_not_taken_as_mine(course, db, log, monkeypatch, work):  # noqa: F811
    invite_id, invite, _ = _link(course)
    entry = _names(course)["이둘"]["roster_entry_id"]
    for _ in range(4 if work == "block" else 5):
        _join(course, invite, name="최없음")
    attempt = _rows(db, "course_join_attempts")[0]["course_join_attempt_id"]
    change = {"add": lambda: course.add_names("org", "c1", ["박셋"], github_id=BOSS),
              "remove": lambda: course.remove_name("org", "c1", entry, github_id=BOSS),
              "unblock": lambda: course.unblock("org", "c1", attempt, github_id=BOSS),
              "block": lambda: _join(course, invite, name="최없음"),
              "cancel": lambda: course.cancel("org", "c1", invite_id, github_id=BOSS)}[work]
    real = course._audit._settle

    def another_request_first(*args):                  # 내 저장이 되돌려진 뒤, 다시 읽기 전에 같은 시각에 같은 일이 저장됐다
        monkeypatch.setattr(course._audit, "_settle", real)
        change()
        return real(*args)
    monkeypatch.setattr(course._audit, "_settle", another_request_first)
    restore = _break_first(db, monkeypatch, after_commit=False)
    with pytest.raises(ResultUnknown):
        change()
    restore()
    assert log.entries[-1]["code"] == "result_unknown"


@pytest.mark.parametrize("gone", ["first", "all"])
def test_names_removed_before_they_are_read_back(course, db, log, monkeypatch, gone):  # noqa: F811
    real = course._audit._settle

    def removed_first(*args):                          # 저장은 됐고, 다시 읽기 전에 담당 기관이 이름을 뺐다
        monkeypatch.setattr(course._audit, "_settle", real)
        names = _names(course)
        for name in ["박셋", "최넷"][:1 if gone == "first" else 2]:
            course.remove_name("org", "c1", names[name]["roster_entry_id"], github_id=BOSS)
        return real(*args)
    monkeypatch.setattr(course._audit, "_settle", removed_first)
    restore = _break_first(db, monkeypatch, after_commit=True)
    if gone == "first":                                # 하나라도 남아 있으면 등록은 저장된 것이다
        assert len(course.add_names("org", "c1", ["박셋", "최넷"], github_id=BOSS)["added"]) == 2
    else:
        with pytest.raises(ResultUnknown):
            course.add_names("org", "c1", ["박셋", "최넷"], github_id=BOSS)
    restore()
    codes = [entry["code"] for entry in log.entries]
    assert "cancelled" not in codes
    assert ("result_unknown" in codes) is (gone == "all")


def test_an_unreadable_database_leaves_the_result_unknown(course, db, log, monkeypatch):  # noqa: F811
    restore = _break_first(db, monkeypatch, after_commit=True, then_down=True)
    with pytest.raises(ResultUnknown, match="다시 불러와"):
        course.add_names("org", "c1", ["박셋"], github_id=BOSS)
    restore()
    assert log.entries[-1]["code"] == "result_unknown"
