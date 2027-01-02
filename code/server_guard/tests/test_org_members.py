"""기관 회원의 읽기·첫 담당자 등록(3.1·3.3, 이슈 #603). SQLite는 늘, SERVER_GUARD_TEST_MYSQL_URL이 있으면 MySQL도 돈다."""
import json
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

import pytest

from server_guard import org_members as om
from server_guard.audit import FileAuditLog
from test_db import db, empty  # noqa: F401

NOW = "2026-12-29T00:00:00+00:00"


@pytest.fixture
def log(tmp_path):
    return FileAuditLog(tmp_path / om.AUDIT_FILE, lambda: datetime.now(timezone.utc))


@pytest.fixture
def store(db, log):  # noqa: F811
    return om.SharedMembers(db, log)


def _count(db, table):  # noqa: F811
    with db.transaction() as tx:
        return tx.one(f"SELECT COUNT(*) AS n FROM {table}")["n"]


def _member(db, member_id, github_id, role, *, org="org", status="active"):  # noqa: F811
    with db.transaction() as tx:
        if tx.one("SELECT institution_id FROM institutions WHERE institution_id = ?", (org,)) is None:
            tx.insert("institutions", institution_id=org, name=f"{org} 학원", member_cap=30)
        if tx.one("SELECT github_id FROM users WHERE github_id = ?", (github_id,)) is None:
            tx.insert("users", github_id=github_id, revoke_epoch=0, link_version=0)
        tx.insert("members", member_id=member_id, institution_id=org, github_id=github_id, role=role, status=status,
                  membership_version=1)


def _team(db, team_id, member_id, *, leader=False, team_role=None, org="org"):  # noqa: F811
    with db.transaction() as tx:
        if tx.one("SELECT team_id FROM teams WHERE team_id = ?", (team_id,)) is None:
            tx.insert("teams", team_id=team_id, institution_id=org, name=f"{team_id} 팀", admin_generation=1, approver_set_version=1)
        tx.insert("enrollments", enrollment_id="e-" + member_id, member_id=member_id, team_id=team_id,
                  active_member_id=member_id, team_role=team_role)
        if leader:
            tx.execute("UPDATE teams SET admin_enrollment_id = ? WHERE team_id = ?", ("e-" + member_id, team_id))


def test_manages_is_true_only_for_the_active_manager_of_that_institution(db, store):  # noqa: F811
    _member(db, "boss", 1, om.MANAGER)
    _member(db, "other", 2, om.MANAGER, org="other")
    _member(db, "gone", 3, om.MANAGER, status="inactive")
    _member(db, "leader", 4, om.STUDENT)
    _team(db, "t1", "leader", leader=True)
    _member(db, "student", 5, om.STUDENT)
    _member(db, "legacy", 6, "admin")                      # 옛 org_access의 admin은 팀장이지 담당 기관이 아니다
    assert store.manages(1, "org") is True
    for github_id in (2, 3, 4, 5, 6, 99):
        assert store.manages(github_id, "org") is False
    assert store.manages(1, "other") is False and store.manages(1, "org ") is False and store.manages(1, "none") is False


def test_manages_raises_when_the_database_cannot_be_read(empty, log):  # noqa: F811
    with pytest.raises(Exception):
        om.SharedMembers(empty, log).manages(1, "org")       # 표가 없는 DB


def test_memberships_show_each_institution_role_and_team(db, store):  # noqa: F811
    _member(db, "lead", 1, om.STUDENT)
    _team(db, "t1", "lead", leader=True, team_role="approver")
    _member(db, "boss", 1, om.MANAGER, org="other")
    _member(db, "lone", 2, om.STUDENT)
    _member(db, "gone", 3, om.STUDENT, status="inactive")
    _member(db, "legacy", 4, "member")
    assert store.memberships(1) == [
        {"institution_id": "org", "institution_name": "org 학원", "member_id": "lead", "role": om.STUDENT, "course": None,
         "team": {"team_id": "t1", "name": "t1 팀", "course_id": None, "is_admin": True, "is_approver": True}},
        {"institution_id": "other", "institution_name": "other 학원", "member_id": "boss", "role": om.MANAGER,
         "course": None, "team": None}]
    assert store.memberships(2)[0]["team"] is None
    assert store.memberships(3) == [] and store.memberships(4) == [] and store.memberships(99) == []


def test_register_creates_the_institution_and_its_first_manager_with_a_record(db, store, log):  # noqa: F811
    org, member = store.register_manager(7, "boss", name="  가상 교육원 ")
    assert org.startswith("inst_") and member.startswith("mem_") and store.manages(7, org)
    with db.transaction() as tx:
        row = tx.one("SELECT name, mode, member_cap, tag_prefix FROM institutions")
    assert row == {"name": "가상 교육원", "mode": "academy", "member_cap": 30, "tag_prefix": None}
    assert [(e["event"], e["code"]) for e in log.entries] == [("org_changed", "manager_registered")]
    assert log.entries[0]["details"] == {"actor_id": "service", "institution_id": org, "member_id": member,
                                         "institution_created": True}
    assert log.verify() == []


def test_register_is_refused_when_the_institution_already_has_a_manager(db, store, log):  # noqa: F811
    org, _ = store.register_manager(7, "boss", name="가상 교육원")
    with pytest.raises(om.Refused):
        store.register_manager(8, "second", institution_id=org)
    with pytest.raises(om.Refused):                        # 같은 이름을 다시 만들지 않는다
        store.register_manager(8, "second", name="가상 교육원")
    assert _count(db, "members") == 1 and _count(db, "institutions") == 1 and len(log.entries) == 1


@pytest.mark.parametrize("target", [dict(institution_id="none"), dict(name="   "), dict(), dict(name="a", institution_id="org"),
                                    dict(name="x" * 192)])
def test_register_refuses_a_wrong_target(db, store, target):  # noqa: F811
    with pytest.raises(om.Refused):
        store.register_manager(7, "boss", **target)
    assert _count(db, "members") == 0 and _count(db, "institutions") == 0


def test_register_keeps_a_student_from_also_being_the_manager(db, store):  # noqa: F811
    _member(db, "student", 5, om.STUDENT)
    with pytest.raises(om.Refused):
        store.register_manager(5, "kid", institution_id="org")
    assert not store.manages(5, "org")


def test_register_refuses_a_personal_mode_institution(db, store):  # noqa: F811
    with db.transaction() as tx:
        tx.insert("institutions", institution_id="solo", mode="personal")
    with pytest.raises(om.Refused):
        store.register_manager(7, "boss", institution_id="solo")


def test_register_reactivates_a_removed_member(db, store, log):  # noqa: F811
    _member(db, "old", 5, om.STUDENT, status="inactive")
    assert store.register_manager(5, "back", institution_id="org") == ("org", "old")
    assert log.entries[0]["details"]["institution_created"] is False
    with db.transaction() as tx:
        row = tx.one("SELECT role, status, membership_version FROM members")
    assert row == {"role": om.MANAGER, "status": "active", "membership_version": 2}


def test_register_refuses_someone_who_is_still_recorded_as_a_team_admin(db, store, log):  # noqa: F811
    _member(db, "old", 5, om.STUDENT, status="inactive")
    _team(db, "t1", "old", leader=True)
    with pytest.raises(om.Refused, match="팀장"):
        store.register_manager(5, "back", institution_id="org")
    with db.transaction() as tx:
        row = tx.one("SELECT m.role, m.status, e.active_member_id FROM members m JOIN enrollments e ON e.member_id = m.member_id")
    assert row == {"role": om.STUDENT, "status": "inactive", "active_member_id": "old"} and log.entries == []


@pytest.mark.parametrize("name", ["가\n나", "가\x1b[2J", "가\u202e나", "가\u2028나"])
def test_register_refuses_a_name_with_control_characters(db, store, name):  # noqa: F811
    with pytest.raises(om.Refused):
        store.register_manager(7, "boss", name=name)
    assert _count(db, "institutions") == 0


def test_two_registrations_at_once_leave_one_manager(db, store):  # noqa: F811
    with db.transaction() as tx:
        tx.insert("institutions", institution_id="org", member_cap=30)

    def run(github_id):
        try:
            store.register_manager(github_id, f"u{github_id}", institution_id="org")
            return True
        except om.Refused:
            return False

    with ThreadPoolExecutor(4) as pool:
        assert sorted(pool.map(run, range(10, 14))) == [False, False, False, True]
    assert _count(db, "members") == 1


def test_registration_locks_the_institution_row_before_looking_for_a_manager(db, store, monkeypatch):  # noqa: F811
    from contextlib import contextmanager
    with db.transaction() as tx:
        tx.insert("institutions", institution_id="org", member_cap=30)
    real, seen = db.transaction, []

    @contextmanager
    def watched():
        with real() as tx:
            one, every = tx.one, tx.all
            tx.one = lambda sql, params=(): seen.append(sql) or one(sql, params)
            tx.all = lambda sql, params=(): seen.append(sql) or every(sql, params)
            yield tx

    monkeypatch.setattr(db, "transaction", watched)
    store.register_manager(7, "boss", institution_id="org")
    lock = "FOR UPDATE" if db.mysql else ""
    first_member_read = next(i for i, sql in enumerate(seen) if "FROM members" in sql)
    assert any("FROM institutions" in sql and sql.endswith(lock) for sql in seen[:first_member_read])


def test_two_creations_of_one_name_at_once_leave_one_institution(db, store):  # noqa: F811
    def run(github_id):
        try:
            store.register_manager(github_id, f"u{github_id}", name="가상 교육원")
            return True
        except om.Refused:
            return False

    with ThreadPoolExecutor(2) as pool:
        assert sorted(pool.map(run, (10, 11))) == [False, True]
    assert _count(db, "institutions") == 1 and _count(db, "members") == 1


def test_nothing_is_saved_when_the_record_cannot_be_written(db, log, monkeypatch):  # noqa: F811
    def broken(*args, **kwargs):
        raise OSError("disk full")
    monkeypatch.setattr(log, "append", broken)
    with pytest.raises(OSError):
        om.SharedMembers(db, log).register_manager(7, "boss", name="가상 교육원")
    assert _count(db, "institutions") == 0 and _count(db, "members") == 0 and _count(db, "users") == 0


def test_a_full_disk_leaves_no_record_of_a_change_that_was_not_saved(db, log, monkeypatch):  # noqa: F811
    real, calls = log.append, []

    def one_line_fits(*args, **kwargs):
        calls.append(kwargs["code"])
        if len(calls) > 1:
            raise OSError("disk full")
        return real(*args, **kwargs)

    monkeypatch.setattr(log, "append", one_line_fits)
    org, _ = om.SharedMembers(db, log).register_manager(7, "boss", name="가상 교육원")
    with pytest.raises(OSError):
        om.SharedMembers(db, log).register_manager(8, "next", name="다른 교육원")
    assert [e["details"]["institution_id"] for e in log.entries] == [org]
    assert _count(db, "institutions") == 1 and _count(db, "members") == 1


def _break_first(db, monkeypatch, *, after_commit, then_down=False, error=RuntimeError):  # noqa: F811
    """첫 트랜잭션을 확정 직전이나 직후에 깨뜨린다. `then_down`이면 그 뒤로 DB에 연결하지 못한다."""
    from contextlib import contextmanager
    real, calls = db.transaction, []

    @contextmanager
    def broken():
        calls.append(1)
        if len(calls) > 1 and then_down:
            raise ConnectionError("down")
        with real() as tx:
            yield tx
            if len(calls) == 1 and not after_commit:
                raise error("commit failed")
        if len(calls) == 1:
            raise error("connection lost")

    monkeypatch.setattr(db, "transaction", broken)
    return lambda: monkeypatch.setattr(db, "transaction", real)


def test_a_record_of_a_change_that_was_not_committed_is_cancelled(db, log, monkeypatch):  # noqa: F811
    restore = _break_first(db, monkeypatch, after_commit=False)
    with pytest.raises(RuntimeError, match="commit failed"):
        om.SharedMembers(db, log).register_manager(7, "boss", name="가상 교육원")
    restore()
    assert [e["code"] for e in log.entries] == ["manager_registered", "cancelled"]
    assert log.entries[1]["details"] == {**log.entries[0]["details"], "of_code": "manager_registered"}
    assert _count(db, "institutions") == 0


def test_a_connection_lost_right_after_the_commit_is_a_success(db, log, monkeypatch):  # noqa: F811
    restore = _break_first(db, monkeypatch, after_commit=True)
    org, member = om.SharedMembers(db, log).register_manager(7, "boss", name="가상 교육원")
    restore()
    assert om.SharedMembers(db).manages(7, org)
    assert [(e["code"], e["details"]["member_id"]) for e in log.entries] == [("manager_registered", member)]


def test_an_interrupt_after_the_commit_still_stops_the_command_without_a_false_cancel(db, log, monkeypatch):  # noqa: F811
    restore = _break_first(db, monkeypatch, after_commit=True, error=KeyboardInterrupt)
    with pytest.raises(KeyboardInterrupt):
        om.SharedMembers(db, log).register_manager(7, "boss", name="가상 교육원")
    restore()
    assert _count(db, "members") == 1 and [e["code"] for e in log.entries] == ["manager_registered"]


@pytest.mark.parametrize("after_commit", [True, False])
def test_the_result_is_unknown_when_the_database_cannot_be_read_again(db, log, monkeypatch, after_commit):  # noqa: F811
    restore = _break_first(db, monkeypatch, after_commit=after_commit, then_down=True)
    with pytest.raises(om.ResultUnknown):
        om.SharedMembers(db, log).register_manager(7, "boss", name="가상 교육원")
    restore()
    assert _count(db, "members") == after_commit
    assert [e["code"] for e in log.entries] == ["manager_registered", "result_unknown"]


def test_a_deadlock_at_commit_is_cancelled_and_tried_again(db, log, monkeypatch):  # noqa: F811
    restore = _break_first(db, monkeypatch, after_commit=False, error=lambda text: RuntimeError(1213, text))
    org, member = om.SharedMembers(db, log).register_manager(7, "boss", name="가상 교육원")
    restore()
    assert om.SharedMembers(db).manages(7, org) and [e["code"] for e in log.entries] == [
        "manager_registered", "cancelled", "manager_registered"]
    assert log.entries[2]["details"]["member_id"] == member and log.verify() == []


def test_a_read_only_store_cannot_change_anything(db):  # noqa: F811
    with pytest.raises(RuntimeError):
        om.SharedMembers(db).register_manager(7, "boss", name="가상 교육원")


# ---- 서버 명령 ----
def _run(args, url, state, *, answer="y", login="boss"):
    asked = []

    def ask(text):
        asked.append(text)
        return answer

    def lookup(github_id):
        if login is None:
            raise om.Refused("GitHub에서 그 번호의 계정을 찾지 못했어요.")
        return login

    env = {"SERVER_GUARD_DB": url, "SERVER_GUARD_WEB_STATE_DIR": state}
    code = om.main(["register", *args], env, lookup=lookup, ask=ask)
    return code, asked


@pytest.fixture
def url(tmp_path):
    from server_guard.db import Database
    address = f"sqlite:///{tmp_path / 'cli.db'}"
    Database(address).initialize_schema()
    return address


def test_the_command_shows_the_account_and_registers_after_yes(tmp_path, url, capsys):
    from server_guard.db import Database
    code, asked = _run(["--github-id", "7", "--name", "가상 교육원"], url, str(tmp_path))
    assert code == 0 and "@boss" in asked[0] and "7" in asked[0]
    printed = json.loads(capsys.readouterr().out)
    assert om.SharedMembers(Database(url)).manages(7, printed["institution_id"])
    assert (tmp_path / om.AUDIT_FILE).exists()


@pytest.mark.parametrize("answer, login", [("", "boss"), ("n", "boss"), ("y", None)])
def test_the_command_saves_nothing_without_a_confirmed_account(tmp_path, url, answer, login):
    from server_guard.db import Database
    code, _ = _run(["--github-id", "7", "--name", "가상 교육원"], url, str(tmp_path), answer=answer, login=login)
    assert code == 1 and _count(Database(url), "institutions") == 0


@pytest.mark.parametrize("missing", ["url", "state"])
def test_the_command_needs_both_settings(tmp_path, url, missing):
    code, asked = _run(["--github-id", "7", "--name", "a"], "" if missing == "url" else url,
                       "" if missing == "state" else str(tmp_path))
    assert code == 2 and not asked


def test_the_command_shows_the_name_of_an_existing_institution(tmp_path, url):
    from server_guard.db import Database
    with Database(url).transaction() as tx:
        tx.insert("institutions", institution_id="org", name="가상 교육원", member_cap=30)
        tx.insert("institutions", institution_id="old", member_cap=30)
    code, asked = _run(["--github-id", "7", "--institution", "org"], url, str(tmp_path), answer="n")
    assert code == 1 and "「가상 교육원」" in asked[0] and "org" in asked[0]
    _, asked = _run(["--github-id", "7", "--institution", "old"], url, str(tmp_path), answer="n")
    assert "이름 없음" in asked[0]
    code, asked = _run(["--github-id", "7", "--institution", "none"], url, str(tmp_path))
    assert code == 1 and not asked


def test_the_github_lookup_reads_the_login_of_that_number(monkeypatch):
    import io
    seen = []

    def urlopen(request, timeout):
        seen.append(request.full_url)
        return io.BytesIO(json.dumps({"id": 7, "login": "boss"}).encode())

    monkeypatch.setattr(om.urllib.request, "urlopen", urlopen)
    assert om.github_login(7) == "boss" and seen == ["https://api.github.com/user/7"]
    with pytest.raises(om.Refused):
        om.github_login(8)                                  # 답의 번호가 다르다


def test_the_command_says_when_it_could_not_confirm_the_result(tmp_path, url, monkeypatch, capsys):
    def unknown(*args, **kwargs):
        raise om.ResultUnknown("저장됐는지 확인하지 못했어요.")

    monkeypatch.setattr(om.SharedMembers, "register_manager", unknown)
    code, _ = _run(["--github-id", "7", "--name", "가상 교육원"], url, str(tmp_path))
    assert code == 1 and "확인하지 못했어요" in capsys.readouterr().err


def test_registering_a_returned_member_is_not_claimed_when_the_connection_is_lost(db, log, monkeypatch):  # noqa: F811
    """나간 회원의 행을 다시 쓰므로, 지금 담당자라도 다른 명령이 등록했을 수 있다(#616 리뷰)."""
    members = om.SharedMembers(db, log)
    org, member = members.register_manager(7, "boss", name="가상 교육원")
    with db.transaction() as tx:
        tx.execute("UPDATE members SET status = 'removed' WHERE member_id = ?", (member,))
    restore = _break_first(db, monkeypatch, after_commit=True)
    with pytest.raises(om.ResultUnknown):
        members.register_manager(7, "boss", institution_id=org)
    restore()
    assert log.entries[-1]["code"] == "result_unknown"
