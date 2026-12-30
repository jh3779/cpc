"""과정 명단과 과정 가입 기록 표가 스스로 막는 것(D-154). SQLite는 늘, MySQL은 `SERVER_GUARD_TEST_MYSQL_URL`이 있으면 돈다."""
import pytest

from server_guard.db import Duplicate
from test_db import db, empty  # noqa: F401 — pytest가 쓰는 fixture

NOW, LATER = "2027-01-04T00:00:00+00:00", "2027-01-05T00:00:00+00:00"


@pytest.fixture
def course(db):  # noqa: F811
    with db.transaction() as tx:
        tx.insert("institutions", institution_id="org")
        for number in (1, 2, 3):
            tx.insert("users", github_id=number, revoke_epoch=0, link_version=0)
            tx.insert("members", member_id=f"m{number}", institution_id="org", github_id=number, membership_version=1)
        for name in ("c1", "c2"):
            tx.insert("courses", course_id=name, institution_id="org", student_cap=20)
            tx.insert("invites", invite_id=f"link-{name}", institution_id="org", course_id=name, token_hash=name, created_by="m3", expires_at=LATER)
            tx.insert("course_roster", roster_entry_id=f"{name}-kim", course_id=name, name="김 하나", name_key="김하나", created_at=NOW)
        tx.insert("course_roster", roster_entry_id="c1-lee", course_id="c1", name="이둘", name_key="이둘", created_at=NOW)
    return db


def _join(database, key, member, *, course="c1", entry="c1-kim", **values):
    with database.transaction() as tx:
        tx.insert("course_memberships", **{**dict(course_membership_id=key, course_id=course, member_id=member, roster_entry_id=entry,
                                                 invite_id=f"link-{course}", joined_at=NOW, is_active=1), **values})


def _change(database, statement, *params):
    with database.transaction() as tx:
        assert tx.execute(statement, params) == 1


def _refused(work):
    """고유 제약이 아닌 조건(외래 키, CHECK, 필수)이 막는다."""
    with pytest.raises(Exception) as refused:
        work()
    assert type(refused.value).__name__ in ("IntegrityError", "OperationalError")


def test_a_name_is_registered_once_in_a_course_and_can_be_erased(course):
    entry = dict(course_id="c1", name="김하나", name_key="김하나", created_at=NOW)
    with pytest.raises(Duplicate), course.transaction() as tx:
        tx.insert("course_roster", roster_entry_id="again", **entry)
    _join(course, "a", "m1")
    _refused(lambda: _change(course, "UPDATE course_roster SET name = NULL WHERE roster_entry_id = ?", "c1-kim"))    # 비교용 이름도 이름이다
    for erased in ("c1-kim", "c1-lee"):                               # 지운 이름이 여럿이어도 된다
        _change(course, "UPDATE course_roster SET name = NULL, name_key = NULL WHERE roster_entry_id = ?", erased)
    with course.transaction() as tx:
        assert tx.one("SELECT roster_entry_id FROM course_memberships")["roster_entry_id"] == "c1-kim"
        tx.insert("course_roster", roster_entry_id="again", **entry)


def test_one_name_is_used_by_one_person_at_a_time(course):
    _join(course, "a", "m1")
    with pytest.raises(Duplicate):
        _join(course, "b", "m2")
    _change(course, "UPDATE course_memberships SET left_at = ?, is_active = NULL WHERE course_membership_id = ?", LATER, "a")
    _join(course, "b", "m2")


def test_a_member_has_one_active_record_in_a_course_and_keeps_the_old_ones(course):
    _join(course, "a", "m1")
    with pytest.raises(Duplicate):
        _join(course, "b", "m1", entry="c1-lee")
    for key in ("b", "c"):                                            # 두 번 나갔다 들어와도 앞의 기록이 남는다
        _change(course, "UPDATE course_memberships SET left_at = ?, readmitted_at = ?, is_active = NULL WHERE is_active = 1", LATER, LATER)
        _join(course, key, "m1")
    with course.transaction() as tx:
        assert len(tx.all("SELECT * FROM course_memberships WHERE member_id = 'm1'")) == 3
    _join(course, "d", "m1", course="c2", entry="c2-kim")             # 다른 과정과의 겹침은 날짜를 보는 코드가 막는다


@pytest.mark.parametrize("values", [
    {"entry": "c2-kim"},                                              # 다른 과정의 명단
    {"is_active": None}, {"left_at": LATER}, {"is_active": 0}, {"is_active": 0, "left_at": LATER},
    {"readmitted_at": LATER}, {"invite_id": "none"}, {"invite_id": "link-c2"}, {"invite_id": None}, {"joined_at": None},
])
def test_a_record_that_contradicts_itself_is_refused(course, values):
    _refused(lambda: _join(course, "a", "m1", **values))


def test_the_new_columns(course):
    consent = dict(consent_id="x", member_id="m1", kind="stop_at_90", text_version="1", agreed_at=NOW)

    def insert(table, **values):
        with course.transaction() as tx:
            tx.insert(table, **values)
    _refused(lambda: insert("consents", **consent))                   # 어느 과정의 동의인지 모르면 적지 않는다
    insert("consents", **consent, course_id="c1")
    insert("courses", course_id="c3", institution_id="org")
    for cap in (dict(student_cap=0), dict(member_cap=29), dict(member_cap=None), dict(settings_version=None)):
        _refused(lambda cap=cap: insert("courses", course_id="c4", institution_id="org", **cap))
    insert("courses", course_id="c5", institution_id="org", student_cap=35)    # 정원이 상한보다 커도 적을 수 있다
    with course.transaction() as tx:
        assert tx.one("SELECT member_cap, student_cap, settings_version FROM courses WHERE course_id = 'c5'") == {
            "member_cap": 30, "student_cap": 35, "settings_version": 1}
    _refused(lambda: insert("institutions", institution_id="zero", course_cap=0))
    with course.transaction() as tx:
        assert tx.one("SELECT course_cap FROM institutions")["course_cap"] == 1
    _change(course, "UPDATE course_roster SET closed_at = ? WHERE roster_entry_id = ?", LATER, "c1-kim")
    _refused(lambda: insert("cloud_accounts", cloud_account_id="acc", institution_id="org", course_id="none", connection_version=1))
    insert("cloud_accounts", cloud_account_id="acc", institution_id="org", course_id="c1", connection_version=1)
    _change(course, "UPDATE invites SET cancelled_at = ? WHERE invite_id = ?", LATER, "link-c1")


def test_the_time_a_member_left_a_team_may_be_unknown(course):
    with course.transaction() as tx:
        tx.insert("teams", team_id="t1", institution_id="org", course_id="c1", admin_generation=0, approver_set_version=0)
        tx.insert("enrollments", enrollment_id="old", member_id="m1", team_id="t1")    # 시각을 모르는 옛 기록
        tx.insert("enrollments", enrollment_id="e1", member_id="m1", team_id="t1", active_member_id="m1")
    _change(course, "UPDATE enrollments SET left_at = ?, active_member_id = NULL WHERE enrollment_id = ?", LATER, "e1")
    with course.transaction() as tx:
        assert {r["enrollment_id"]: r["left_at"] for r in tx.all("SELECT enrollment_id, left_at FROM enrollments")} == {"old": None, "e1": LATER}


def test_failed_joins_are_kept_for_someone_who_is_not_a_user(course):
    def add(key, **values):
        with course.transaction() as tx:
            tx.insert("course_join_attempts", **{**dict(course_join_attempt_id=key, course_id="c1", github_id=999, login="stranger",
                                                       failed_count=1, last_failed_at=NOW), **values})
    add("a")
    with course.transaction() as tx:
        assert tx.one("SELECT github_id FROM users WHERE github_id = 999") is None
    with pytest.raises(Duplicate):
        add("b")
    add("b", course_id="c2")                                          # 다른 과정의 시도는 따로 센다
    _refused(lambda: add("c", github_id=998, failed_count=-1))
    _refused(lambda: add("c", github_id=998, course_id="none"))
    _refused(lambda: add("c", github_id=None))
    _change(course, "UPDATE course_join_attempts SET failed_count = 5, blocked_at = ? WHERE course_join_attempt_id = ?", LATER, "a")
