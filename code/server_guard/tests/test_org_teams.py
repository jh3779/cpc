"""팀, 팀장 교체, 과정에서 제외, 상한 명령(3.3, 이슈 #603, D-120 ①). SQLite는 늘, MySQL은 `SERVER_GUARD_TEST_MYSQL_URL`이 있으면 돈다."""
from datetime import datetime, timedelta, timezone

import pytest

from server_guard.audit import FileAuditLog
from server_guard.org_audit import AUDIT_FILE
from server_guard import course_caps as caps, course_invites as ci, org_members as om
from server_guard.course_settings import CourseNotFound
from server_guard.member_reach import MemberReach, WAITING
from server_guard.org_audit import ResultUnknown
from server_guard.org_teams import OrgTeams
from test_course_invites import BOSS, KIM, LEE, _at_once, _join, _link, _rows, _run, clock, course  # noqa: F401 — fixture
from test_db import db, empty  # noqa: F401 — fixture
from test_org_members import _break_first, log  # noqa: F401 — fixture

PARK = 13


@pytest.fixture
def teams(course, db, log, clock):  # noqa: F811
    """c1에 김하나(KIM)·이둘(LEE)·박셋(PARK)이 가입했고 팀은 없다. (팀 저장소, 가입 저장소, 링크, {이름: 회원 번호})."""
    course.add_names("org", "c1", ["박셋"], github_id=BOSS)
    _, invite, _ = _link(course)
    for who, name in ((KIM, "김하나"), (LEE, "이둘"), (PARK, "박셋")):
        assert _join(course, invite, who, name) is None
    rows = _rows(db, "members", f"role = '{om.STUDENT}'")
    ids = {row["github_id"]: row["member_id"] for row in rows}
    log.entries.clear()
    log.path.unlink()
    return OrgTeams(db, log, now=clock), course, invite, {"kim": ids[KIM], "lee": ids[LEE], "park": ids[PARK]}


def _make(store, admin, name="1팀", course_id="c1"):
    return store.create("org", course_id, name, admin, github_id=BOSS)["team_id"]


def _refused(status, work):
    with pytest.raises(ci.Refused) as caught:
        work()
    assert getattr(caught.value, "status", None) == status, caught.value
    return str(caught.value)


def _team_row(db, team_id):  # noqa: F811
    return _rows(db, "teams", f"team_id = '{team_id}'")[0]


def _active(db, member):  # noqa: F811
    rows = _rows(db, "enrollments", f"active_member_id = '{member}'")
    return rows[0]["team_id"] if rows else None


def _account(db, account="acc1", course_id=None):  # noqa: F811
    with db.transaction() as tx:
        tx.insert("cloud_accounts", cloud_account_id=account, institution_id="org", course_id=course_id, provider="gcp",
                  account_ref=account, connection_version=1)


# ---- 팀 만들기와 넣기 ----
def test_a_team_is_made_with_its_leader(teams, db, log):  # noqa: F811
    store, _, _, who = teams
    team = _make(store, who["kim"], "  1  팀 ")
    row = _team_row(db, team)
    assert (row["name"], row["course_id"], row["admin_generation"], _active(db, who["kim"])) == ("1 팀", "c1", 1, team)
    assert row["admin_enrollment_id"] == _rows(db, "enrollments")[0]["enrollment_id"]
    assert log.entries[-1]["code"] == "team_created" and "name" not in log.entries[-1]["details"]
    roster = store.roster(team)
    assert (roster.members, roster.admins, roster.approvers) == ({str(KIM)}, {str(KIM)}, frozenset())


@pytest.mark.parametrize("who_key, name, status", [("kim", " ", 422), ("kim", "x" * 51, 422), ("kim", "줄\u200b바꿈", 422),
                                                    ("boss-org", "2팀", 409), ("nobody", "2팀", 409)])
def test_a_team_that_cannot_be_made_saves_nothing(teams, db, who_key, name, status):  # noqa: F811
    store, _, _, who = teams
    _refused(status, lambda: _make(store, who.get(who_key, who_key), name))
    assert _rows(db, "teams") == [] and _rows(db, "enrollments") == []


def test_only_someone_taking_the_course_is_put_in_its_team(teams, db):  # noqa: F811
    store, _, _, who = teams
    team = _make(store, who["kim"])
    assert store.add("org", team, who["lee"], github_id=BOSS) == {"team_id": team, "member_id": who["lee"]}
    assert store.add("org", team, who["lee"], github_id=BOSS) and len(_rows(db, "enrollments")) == 2     # 다시 넣어도 그대로
    _refused(409, lambda: _make(store, who["lee"], "2팀"))
    _refused(404, lambda: store.add("org", "team_none", who["park"], github_id=BOSS))
    _refused(404, lambda: store.add("org", team + " ", who["park"], github_id=BOSS))
    other = _make(store, who["park"], "2팀")
    _refused(409, lambda: store.add("org", other, who["lee"], github_id=BOSS))        # 옮길 때는 지금 팀을 밝힌다
    assert len(_rows(db, "teams")) == 2 and _active(db, who["lee"]) == team
    with pytest.raises(CourseNotFound):
        store.create("other", "c1", "x", who["park"], github_id=BOSS)
    with pytest.raises(CourseNotFound):
        store.add("org", team, who["park"], github_id=KIM)


def test_a_student_is_moved_when_the_current_team_is_named(teams, db, log):  # noqa: F811
    store, _, _, who = teams
    one, two = _make(store, who["kim"]), _make(store, who["park"], "2팀")
    store.add("org", one, who["lee"], github_id=BOSS)
    _run(db, "UPDATE enrollments SET team_role = ? WHERE active_member_id = ?", om.APPROVER, who["lee"])
    _refused(409, lambda: store.add("org", two, who["lee"], from_team_id="team_other", github_id=BOSS))
    store.add("org", two, who["lee"], from_team_id=one, github_id=BOSS)
    assert _active(db, who["lee"]) == two and log.entries[-1]["details"]["from_team_id"] == one
    left = [row for row in _rows(db, "enrollments", f"member_id = '{who['lee']}'") if row["active_member_id"] is None]
    assert len(left) == 1 and left[0]["left_at"] is not None and left[0]["team_id"] == one     # 옛 소속은 남는다
    assert _team_row(db, one)["approver_set_version"] == 1 and str(LEE) not in store.roster(one).members
    _refused(409, lambda: store.add("org", two, who["kim"], from_team_id=one, github_id=BOSS))   # 팀장은 옮기지 못한다
    assert _active(db, who["kim"]) == one


def test_the_team_left_over_from_an_earlier_course_is_emptied(teams, db):  # noqa: F811
    store, course_store, _, who = teams
    old = _make(store, who["kim"])
    store.add("org", old, who["lee"], github_id=BOSS)
    _run(db, "UPDATE courses SET ends_on = '2027-01-03' WHERE course_id = 'c1'")                # 앞 과정이 끝났다
    _, invite, _ = _link(course_store, "c2")
    assert _join(course_store, invite, LEE, "이둘") is None and _join(course_store, invite, KIM, "김하나") is None
    new = _make(store, who["lee"], "새 팀", "c2")
    assert _active(db, who["lee"]) == new
    store.add("org", new, who["kim"], github_id=BOSS)                                           # 앞 과정의 팀장도 새 과정에서는 팀원
    assert _active(db, who["kim"]) == new and store.roster(old).members == frozenset()


# ---- 팀장 교체 ----
def test_the_leader_changes_to_a_member_of_the_team(teams, db, log):  # noqa: F811
    store, _, _, who = teams
    _account(db, "acc1")
    _account(db, "acc2", "c1")
    _account(db, "acc3", "c2")
    team = _make(store, who["kim"])
    _refused(409, lambda: store.change_admin("org", team, who["lee"], 1, github_id=BOSS))        # 팀원이 아니다
    store.add("org", team, who["lee"], github_id=BOSS)
    _refused(409, lambda: store.change_admin("org", team, who["kim"], 1, github_id=BOSS))        # 이미 팀장
    _refused(409, lambda: store.change_admin("org", team, who["lee"], 7, github_id=BOSS))        # 그사이 바뀜
    made = store.change_admin("org", team, who["lee"], 1, github_id=BOSS)
    assert made == {"team_id": team, "admin_member_id": who["lee"], "admin_generation": 2, "previous_admin_member_id": who["kim"],
                    "previous_removed": False}
    assert store.roster(team).admins == {str(LEE)} and str(KIM) in store.roster(team).members
    revoked = _rows(db, "access_revocations")
    assert sorted(row["cloud_account_id"] for row in revoked) == ["acc1", "acc2"]                 # 다른 과정의 계정은 뺀다
    assert {(row["github_id"], row["state"], row["attempts"]) for row in revoked} == {(KIM, "revoking", 0)}
    assert sorted(log.entries[-1]["details"]["revocation_ids"]) == sorted(row["revocation_id"] for row in revoked)
    store.change_admin("org", team, who["kim"], 2, github_id=BOSS)                                # 부르기 전이면 취소하고 되돌린다
    assert [row["state"] for row in _rows(db, "access_revocations", f"github_id = {KIM}")] == ["cancelled"] * 2


def test_a_leader_whose_access_is_being_revoked_is_not_named_again(teams, db):  # noqa: F811
    store, _, _, who = teams
    _account(db)
    team = _make(store, who["kim"])
    store.add("org", team, who["lee"], github_id=BOSS)
    store.change_admin("org", team, who["lee"], 1, github_id=BOSS)
    _run(db, "UPDATE access_revocations SET attempts = 1")
    _refused(409, lambda: store.change_admin("org", team, who["kim"], 2, github_id=BOSS))
    assert _team_row(db, team)["admin_generation"] == 2


def test_the_old_leader_is_removed_together_with_the_change(teams, db):  # noqa: F811
    store, _, _, who = teams
    team = _make(store, who["kim"])
    store.add("org", team, who["lee"], github_id=BOSS)
    made = store.change_admin("org", team, who["lee"], 1, remove_previous=True, github_id=BOSS)
    assert made["previous_removed"] is True and _active(db, who["kim"]) is None and store.roster(team).members == {str(LEE)}
    assert _rows(db, "course_memberships", f"member_id = '{who['kim']}'")[0]["left_at"] is not None


def test_when_the_removal_fails_the_leader_does_not_change(teams, db):  # noqa: F811
    store, _, _, who = teams
    team = _make(store, who["kim"])
    store.add("org", team, who["lee"], github_id=BOSS)
    _run(db, "UPDATE course_memberships SET left_at = '2027-01-04', is_active = NULL WHERE member_id = ?", who["kim"])
    _refused(404, lambda: store.change_admin("org", team, who["lee"], 1, remove_previous=True, github_id=BOSS))
    assert store.roster(team).admins == {str(KIM)} and _team_row(db, team)["admin_generation"] == 1


def test_of_two_changes_sent_together_one_wins(teams, db):  # noqa: F811
    store, _, _, who = teams
    team = _make(store, who["kim"])
    store.add("org", team, who["lee"], github_id=BOSS)
    store.add("org", team, who["park"], github_id=BOSS)
    results = _at_once(2, lambda n: store.change_admin("org", team, who[["lee", "park"][n]], 1, github_id=BOSS))
    assert sum(isinstance(result, dict) for result in results) == 1 and _team_row(db, team)["admin_generation"] == 2
    assert len(store.roster(team).admins) == 1


# ---- 과정에서 제외 ----
def test_a_removed_student_loses_the_team_and_the_name(teams, db, log):  # noqa: F811
    store, course_store, invite, who = teams
    team = _make(store, who["kim"])
    store.add("org", team, who["lee"], github_id=BOSS)
    reach = MemberReach(db)
    assert store.remove_student("org", "c1", who["lee"], github_id=BOSS) == {"member_id": who["lee"], "removed": True}
    assert log.entries[-1]["details"]["name_reusable"] is False
    assert _active(db, who["lee"]) is None and reach(LEE) == WAITING and _join(course_store, invite, LEE, "이둘") == "invite_removed"
    seen = course_store.students("org", "c1")
    assert [(line["name"], line["state"]) for line in seen["roster"] if line["name"] == "이둘"] == [("이둘", "closed")]
    assert [(line["member_id"], line["name"]) for line in seen["removed"]] == [(who["lee"], "이둘")]
    assert [(t["team_id"], t["admin_member_id"], t["admin_generation"]) for t in seen["teams"]] == [(team, who["kim"], 1)]
    assert [line["team_id"] for line in seen["roster"] if line["member_id"] == who["kim"]] == [team]
    assert _join(course_store, invite, 99, "이둘") == "invite_name"                              # 다른 계정도 그 이름은 못 쓴다
    _refused(404, lambda: store.remove_student("org", "c1", who["lee"], github_id=BOSS))
    assert store.readmit("org", "c1", who["lee"], github_id=BOSS) == {"member_id": who["lee"], "readmitted": True}
    _refused(404, lambda: store.readmit("org", "c1", who["lee"], github_id=BOSS))
    assert course_store.students("org", "c1")["removed"] == []
    assert _join(course_store, invite, LEE, "이둘") is None                                      # 이름도 다시 열린다


def test_the_name_may_be_left_for_someone_else(teams):
    store, course_store, invite, who = teams
    store.remove_student("org", "c1", who["lee"], reuse_name=True, github_id=BOSS)
    assert _join(course_store, invite, 99, "이둘") is None


@pytest.mark.parametrize("others, words", [(True, "새 팀장"), (False, "혼자")])
def test_a_leader_is_not_removed_alone(teams, db, others, words):  # noqa: F811
    store, _, _, who = teams
    team = _make(store, who["kim"])
    if others:
        store.add("org", team, who["lee"], github_id=BOSS)
    assert words in _refused(409, lambda: store.remove_student("org", "c1", who["kim"], github_id=BOSS))
    assert _active(db, who["kim"]) == team and _rows(db, "course_memberships", f"member_id = '{who['kim']}'")[0]["is_active"] == 1


# ---- 저장이 끊겼을 때 ----
def _prepared(teams, work):
    store, _, _, who = teams
    if work == "create":
        return lambda: _make(store, who["kim"])
    if work in ("remove", "readmit"):
        remove = lambda: store.remove_student("org", "c1", who["lee"], github_id=BOSS)  # noqa: E731
        if work == "remove":
            return remove
        remove()
        return lambda: store.readmit("org", "c1", who["lee"], github_id=BOSS)
    if work == "reopen":
        store.remove_student("org", "c1", who["lee"], github_id=BOSS)
        entry = _rows(db=store._database, table="course_roster", where="name = '이둘'")[0]["roster_entry_id"]
        return lambda: store.reopen_name("org", "c1", entry, github_id=BOSS)
    team = _make(store, who["kim"])
    if work == "add":
        return lambda: store.add("org", team, who["lee"], github_id=BOSS)
    store.add("org", team, who["lee"], github_id=BOSS)
    return lambda: store.change_admin("org", team, who["lee"], 1, github_id=BOSS)


@pytest.mark.parametrize("work", ["create", "add", "admin", "remove", "readmit", "reopen"])
@pytest.mark.parametrize("after_commit", [False, True])
def test_every_change_is_read_back(teams, db, log, monkeypatch, work, after_commit):  # noqa: F811
    change = _prepared(teams, work)
    restore = _break_first(db, monkeypatch, after_commit=after_commit)
    # 새로 만든 행이 있어야 성공이다. 값을 고치는 일은 고치기 전 값이 남아 있으면 취소, 아니면 알 수 없다
    if not after_commit and work != "reopen":
        with pytest.raises(RuntimeError, match="commit failed"):
            change()
    elif work in ("create", "add"):
        change()
    else:
        with pytest.raises(ResultUnknown):
            change()
    restore()
    expected = ("result_unknown" if work == "reopen" else "cancelled") if not after_commit else \
        None if work in ("create", "add") else "result_unknown"
    last = log.entries[-1]["code"]
    assert last == expected if expected else last not in ("cancelled", "result_unknown")


# ---- 상한을 올리는 서버 명령 ----
@pytest.fixture
def command(db, log, monkeypatch):  # noqa: F811
    monkeypatch.setattr(caps, "Database", lambda url: db)
    env = {"SERVER_GUARD_DB": "unused", "SERVER_GUARD_WEB_STATE_DIR": str(log.path.parent)}

    def run(*argv, answer="y"):
        asked = []
        return caps.main(list(argv), env, ask=lambda text: asked.append(text) or answer), asked
    return run


def test_the_member_cap_is_raised_in_tens_and_lowers_larger_seats(teams, db, command):  # noqa: F811
    argv = ("members", "--institution", "org", "--course", "c1", "--cap")
    code, asked = command(*argv, "40")
    assert code == 0 and "30명에서 40명으로" in asked[0] and _rows(db, "courses", "course_id = 'c1'")[0]["member_cap"] == 40
    _run(db, "UPDATE courses SET student_cap = 40 WHERE course_id = 'c1'")
    assert command(*argv, "30")[0] == 0
    row = _rows(db, "courses", "course_id = 'c1'")[0]
    assert (row["member_cap"], row["student_cap"]) == (30, 30)
    for bad in ("20", "35"):
        assert command(*argv, bad)[0] == 1
    assert command(*argv, "50", answer="n")[0] == 1
    assert _rows(db, "courses", "course_id = 'c1'")[0]["member_cap"] == 30


def test_the_course_cap_is_changed_by_the_command(teams, db, command):  # noqa: F811
    assert command("courses", "--institution", "org", "--cap", "3")[0] == 0
    assert _rows(db, "institutions", "institution_id = 'org'")[0]["course_cap"] == 3
    for argv in (("--institution", "org", "--cap", "0"), ("--institution", "none", "--cap", "2")):
        assert command("courses", *argv)[0] == 1


@pytest.mark.parametrize("target", ["members", "courses"])
@pytest.mark.parametrize("after_commit", [False, True])
def test_a_cap_change_that_lost_the_connection_is_not_claimed(teams, db, log, monkeypatch, command, target, after_commit):  # noqa: F811
    argv = ("members", "--institution", "org", "--course", "c1", "--cap", "40") if target == "members" else \
        ("courses", "--institution", "org", "--cap", "2")
    real = caps.OrgAudit.change

    def lost(self, *args, **kwargs):                  # 확인받으려고 읽은 뒤, 바꾸는 트랜잭션만 깨뜨린다
        monkeypatch.setattr(caps.OrgAudit, "change", real)
        restore = _break_first(db, monkeypatch, after_commit=after_commit)
        try:
            return real(self, *args, **kwargs)
        finally:
            restore()
    monkeypatch.setattr(caps.OrgAudit, "change", lost)
    assert command(*argv)[0] == 1
    written = FileAuditLog(log.path.parent / AUDIT_FILE, lambda: datetime.now(timezone.utc)).entries      # 명령이 쓴 파일
    assert written[-1]["code"] == "result_unknown"                                    # 값은 되돌아갈 수 있어 가릴 수 없다


def test_a_member_of_another_team_is_not_made_leader(teams, db):  # noqa: F811
    store, _, _, who = teams
    one, two = _make(store, who["kim"]), _make(store, who["park"], "2팀")
    store.add("org", two, who["lee"], github_id=BOSS)
    _refused(409, lambda: store.change_admin("org", one, who["lee"], 1, github_id=BOSS))
    assert store.roster(one).admins == {str(KIM)}


@pytest.mark.parametrize("state", ["another course", "not active"])
def test_a_member_who_is_not_an_active_student_of_the_course_is_refused(teams, db, state):  # noqa: F811
    store, course_store, _, who = teams
    team = _make(store, who["kim"])
    if state == "another course":                                        # 앞 과정이 끝나고 c2에 들어갔다
        _run(db, "UPDATE courses SET ends_on = '2027-01-03' WHERE course_id = 'c1'")
        _, invite, _ = _link(course_store, "c2")
        assert _join(course_store, invite, LEE, "이둘") is None
    else:
        _run(db, "UPDATE members SET status = 'removed' WHERE member_id = ?", who["lee"])
    _refused(409, lambda: store.add("org", team, who["lee"], github_id=BOSS))
    assert _active(db, who["lee"]) is None


def test_the_leader_of_an_earlier_team_with_members_left_is_not_taken_out_of_it(teams, db):  # noqa: F811
    store, course_store, _, who = teams
    old = _make(store, who["kim"])
    store.add("org", old, who["lee"], github_id=BOSS)
    _run(db, "UPDATE courses SET ends_on = '2027-01-03' WHERE course_id = 'c1'")
    _, invite, _ = _link(course_store, "c2")
    assert _join(course_store, invite, KIM, "김하나") is None
    assert "앞 과정" in _refused(409, lambda: _make(store, who["kim"], "새 팀", "c2"))
    assert _active(db, who["kim"]) == old and store.roster(old).admins == {str(KIM)}
    store.change_admin("org", old, who["lee"], 1, github_id=BOSS)
    assert _make(store, who["kim"], "새 팀", "c2") and store.roster(old).admins == {str(LEE)}


@pytest.mark.parametrize("reopen, answer", [(True, None), (False, "invite_name")])
def test_the_manager_chooses_whether_readmitting_reopens_the_name(teams, db, log, reopen, answer):  # noqa: F811
    """앞서 이름을 이어 쓰게 하고 제외한 계정이 있어도, 고른 대로 풀린다. 그 계정은 계속 막힌다."""
    store, course_store, invite, who = teams
    store.remove_student("org", "c1", who["lee"], reuse_name=True, github_id=BOSS)
    assert _join(course_store, invite, 99, "이둘") is None
    second = _rows(db, "members", "github_id = 99")[0]["member_id"]
    store.remove_student("org", "c1", second, github_id=BOSS)
    store.readmit("org", "c1", second, reopen_name=reopen, github_id=BOSS)
    assert log.entries[-1]["details"]["name_reopened"] is reopen
    assert _join(course_store, invite, LEE, "이둘") == "invite_removed"
    assert _join(course_store, invite, 99, "이둘") == answer


def test_an_earlier_team_is_handed_over_after_both_have_joined_the_next_course(teams, db):  # noqa: F811
    store, course_store, _, who = teams
    _account(db)
    old = _make(store, who["kim"])
    store.add("org", old, who["lee"], github_id=BOSS)
    _run(db, "UPDATE courses SET ends_on = '2027-01-03' WHERE course_id = 'c1'")
    _, invite, _ = _link(course_store, "c2")
    assert _join(course_store, invite, KIM, "김하나") is None and _join(course_store, invite, LEE, "이둘") is None
    _refused(409, lambda: _make(store, who["kim"], "새 팀", "c2"))
    store.change_admin("org", old, who["lee"], 1, github_id=BOSS)
    new = _make(store, who["kim"], "새 팀", "c2")
    assert _active(db, who["kim"]) == new and store.roster(old).admins == {str(LEE)}
    assert [(row["github_id"], row["state"]) for row in _rows(db, "access_revocations")] == [(KIM, "revoking")]


def test_someone_removed_from_the_course_does_not_take_over_its_team(teams, db):  # noqa: F811
    store, _, _, who = teams
    team = _make(store, who["kim"])
    store.add("org", team, who["lee"], github_id=BOSS)
    _run(db, "UPDATE course_memberships SET left_at = '2027-01-04', is_active = NULL WHERE member_id = ?", who["lee"])
    _refused(409, lambda: store.change_admin("org", team, who["lee"], 1, github_id=BOSS))
    assert store.roster(team).admins == {str(KIM)}


def test_readmitting_one_account_leaves_the_lock_made_by_another_removal(teams, db, clock):  # noqa: F811
    store, course_store, invite, who = teams
    store.remove_student("org", "c1", who["lee"], reuse_name=True, github_id=BOSS)
    assert _join(course_store, invite, 99, "이둘") is None
    second = _rows(db, "members", "github_id = 99")[0]["member_id"]
    clock.now += timedelta(minutes=1)                                          # 두 제외의 시각은 실제로 다르다
    store.remove_student("org", "c1", second, github_id=BOSS)
    store.readmit("org", "c1", who["lee"], github_id=BOSS)                     # 기본값은 남이 건 막힘을 풀지 않는다
    assert _join(course_store, invite, LEE, "이둘") == "invite_name"


def test_a_name_kept_closed_can_be_opened_later(teams, db, log):  # noqa: F811
    store, course_store, invite, who = teams
    store.remove_student("org", "c1", who["lee"], github_id=BOSS)
    store.readmit("org", "c1", who["lee"], reopen_name=False, github_id=BOSS)
    entry = _rows(db, "course_roster", "name = '이둘'")[0]["roster_entry_id"]
    assert _join(course_store, invite, LEE, "이둘") == "invite_name"
    assert store.reopen_name("org", "c1", entry, github_id=BOSS) == {"roster_entry_id": entry, "reopened": True}
    assert log.entries[-1]["code"] == "roster_name_reopened" and _rows(db, "course_roster", "name = '이둘'")[0]["closed_at"] is None
    assert _join(course_store, invite, LEE, "이둘") is None
    _refused(404, lambda: store.reopen_name("org", "c1", entry, github_id=BOSS))        # 막힌 이름이 아니다
    _refused(404, lambda: store.reopen_name("org", "c1", "ros_none", github_id=BOSS))
    with pytest.raises(CourseNotFound):
        store.reopen_name("org", "c1", entry, github_id=KIM)


def test_a_name_of_another_institution_is_not_opened(teams, db):  # noqa: F811
    store = teams[0]
    with db.transaction() as tx:
        tx.insert("course_roster", roster_entry_id="ros_far", course_id="far", name="박셋", name_key="박셋",
                  created_at="2027-01-02T00:00:00+00:00", closed_at="2027-01-02T00:00:00+00:00")
    with pytest.raises(CourseNotFound):
        store.reopen_name("org", "far", "ros_far", github_id=BOSS)              # 담당이어도 다른 기관의 과정은 찾지 못한다
    assert _rows(db, "course_roster", "roster_entry_id = 'ros_far'")[0]["closed_at"] is not None


def test_an_opened_name_does_not_let_the_removed_account_back(teams, db):  # noqa: F811
    store, course_store, invite, who = teams
    store.remove_student("org", "c1", who["lee"], github_id=BOSS)
    entry = _rows(db, "course_roster", "name = '이둘'")[0]["roster_entry_id"]
    store.reopen_name("org", "c1", entry, github_id=BOSS)
    assert _join(course_store, invite, LEE, "이둘") == "invite_removed"
