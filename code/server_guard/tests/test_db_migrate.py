"""기존 SQLite → 공용 DB 이전. D-131 ⑤의 (다)(라)와 D-144 ⑦의 (마)를 포함한다.

원본은 지금 코드가 만드는 표 정의로 만든다. 대상은 `test_db`의 SQLite·MySQL 둘 다다.
"""
import sqlite3
from contextlib import closing

import pytest

from server_guard import org_access, web_auth, web_history
from server_guard.db_migrate import main, migrate
from test_db import NOW, db, empty  # noqa: F401 — pytest가 쓰는 fixture

ALICE = 101


def _sqlite(path, script, rows):
    with closing(sqlite3.connect(path)) as source, source:
        source.executescript(script)
        for table, values in rows:
            source.execute(f"INSERT INTO {table} VALUES ({','.join('?' * len(values))})", values)
    return path


def _web(tmp_path, rows):
    web_history.HistoryStore(tmp_path / "web.db")    # history 표(뒤에 더한 github_id 칸 포함)
    return _sqlite(tmp_path / "web.db", ";".join(web_auth._SCHEMA), rows)


def _org(tmp_path, rows):
    return _sqlite(tmp_path / "org.db", org_access._SCHEMA, rows)


def _org_row(org, active=1):
    return ("orgs", (org, f"account-{org}", f"cpc-{org}-", f"external-{org}", "v1", "ap-northeast-2", 3, active))


def _member(org, active=1):
    return ("members", (org, str(ALICE), "member", 2, active))


def _plan_owner(plan_id="plan-1"):
    return ("plan_owners", (plan_id, ALICE, NOW))


def _owner(db, plan_id="plan-1"):
    with db.transaction() as tx:
        return tx.one("SELECT * FROM plan_owners WHERE plan_id = ?", (plan_id,))


def test_web_rows_are_copied_and_sessions_are_not(db, tmp_path):
    web = _web(tmp_path, [
        ("users", (ALICE, "alice", NOW, NOW)), ("oauth_states", ("hash", NOW)),
        ("sessions", ("token", ALICE, NOW)), ("session_activity", ("token", NOW)), _plan_owner(),
        ("history", (7, NOW, "analyze", "mock", "p", "plan-1", "done", "", ALICE)),
        ("history", (8, NOW, "analyze", "mock", "p", "plan-1", "done", "", 202)),   # users 행이 없는 주인
    ])
    report = migrate(db, web)
    assert report["left_in_source"] == {"sessions": 1, "session_activity": 1}
    assert report["copied"] == {"users": 2, "oauth_states": 1, "plan_owners": 1, "history": 2}
    with db.transaction() as tx:
        assert tx.all("SELECT * FROM sessions") == []
        assert [r["id"] for r in tx.all("SELECT id FROM history ORDER BY id")] == [7, 8]
    owner = _owner(db)
    assert (owner["github_id"], owner["is_migrated"]) == (ALICE, 1)
    assert [owner[k] for k in ("member_id", "team_id", "cloud_account_id")] == [None] * 3


@pytest.mark.parametrize("org_rows", [
    pytest.param([_org_row("a"), _org_row("b"), _member("a"), _member("b")], id="da-two-institutions"),
    pytest.param([_org_row("a"), _org_row("b"), _member("a", 0), _member("b")], id="ra-only-one-active"),
    pytest.param([_org_row("a"), _org_row("b"), _member("b"), ("plans", ("plan-1", "a"))], id="ma-plan-says-other"),
])
def test_member_is_not_guessed(db, tmp_path, org_rows):
    migrate(db, _web(tmp_path, [_plan_owner()]), _org(tmp_path, org_rows))
    owner = _owner(db)
    assert (owner["member_id"], owner["cloud_account_id"], owner["github_id"]) == (None, None, ALICE)


def test_plan_with_a_recorded_institution_is_linked(db, tmp_path):
    org = _org(tmp_path, [_org_row("a"), _org_row("b"), _member("a"), _member("b"),
                          ("plans", ("plan-1", "a")), ("plans", ("plan-9", "b"))])
    report = migrate(db, _web(tmp_path, [_plan_owner()]), org)
    owner = _owner(db)
    with db.transaction() as tx:
        member = tx.one("SELECT * FROM members WHERE member_id = ?", (owner["member_id"],))
        account = tx.one("SELECT * FROM cloud_accounts WHERE cloud_account_id = ?", (owner["cloud_account_id"],))
    assert (member["institution_id"], member["status"], member["membership_version"]) == ("a", "active", 2)
    assert (account["institution_id"], account["connection_version"], account["external_id"]) == ("a", 3, "external-a")
    assert account["disconnected_at"] is None
    assert report["plans_without_owner_row"] == ["plan-9"]


def test_disconnected_account_stays_disconnected(db, tmp_path):
    org = _org(tmp_path, [_org_row("a", active=0), _member("a"), ("plans", ("plan-1", "a"))])
    report = migrate(db, _web(tmp_path, [_plan_owner()]), org)
    assert report["disconnected_orgs"] == ["a"]
    with db.transaction() as tx:
        account = tx.one("SELECT * FROM cloud_accounts")
    assert account["disconnected_at"] is not None and account["connection_version"] == 3
    owner = _owner(db)
    assert owner["cloud_account_id"] == account["cloud_account_id"]


def test_failure_leaves_nothing_and_second_run_is_refused(db, tmp_path):
    broken = _org(tmp_path, [_org_row("a"), ("members", ("a", "not-a-number", "member", 1, 1))])
    web = _web(tmp_path, [("users", (ALICE, "alice", NOW, NOW))])
    with pytest.raises(ValueError):
        migrate(db, web, broken)
    with db.transaction() as tx:
        assert tx.all("SELECT * FROM users") == [] and tx.all("SELECT * FROM institutions") == []
    migrate(db, web)
    with pytest.raises(RuntimeError):
        migrate(db, web)


def test_command_creates_the_tables_and_leaves_the_source_unchanged(tmp_path, capsys):
    web = _web(tmp_path, [_plan_owner()])
    before = web.read_bytes()
    assert main(["--web", str(web)], {"SERVER_GUARD_DB": f"sqlite:///{tmp_path / 'new.db'}"}) == 0
    assert '"plan_owners": 1' in capsys.readouterr().out
    assert web.read_bytes() == before


@pytest.mark.parametrize("role", ["web", "org"])
def test_an_unrelated_file_is_refused_before_the_target_is_touched(tmp_path, capsys, role):
    wrong = _sqlite(tmp_path / "wrong.db", "CREATE TABLE other(x)", [])
    args = ["--web", str(wrong)] if role == "web" else ["--web", str(_web(tmp_path, [])), "--org", str(wrong)]
    target = tmp_path / "new.db"
    assert main(args, {"SERVER_GUARD_DB": f"sqlite:///{target}"}) == 1
    assert f"--{role} file wrong.db has no table" in capsys.readouterr().err
    assert not target.exists()


def test_a_server_without_login_has_only_history(db, tmp_path):
    web_history.HistoryStore(tmp_path / "web.db")
    assert migrate(db, tmp_path / "web.db")["copied"] == {}


def test_a_database_error_does_not_print_the_values(tmp_path, capsys, monkeypatch):
    def fail(*args, **kwargs):
        raise ValueError("Duplicate entry 'secret-external-id' for key 'cloud_accounts.uq_cloud_accounts_external_id'")

    monkeypatch.setattr("server_guard.db_migrate.migrate", fail)
    assert main(["--web", str(_web(tmp_path, []))], {"SERVER_GUARD_DB": f"sqlite:///{tmp_path / 'new.db'}"}) == 1
    err = capsys.readouterr().err
    assert "secret-external-id" not in err and "cloud_accounts.uq_cloud_accounts_external_id" in err


@pytest.mark.parametrize("external_id", [None, ""])
def test_an_aws_connection_needs_an_external_id(db, external_id):
    with db.transaction() as tx:
        tx.insert("institutions", institution_id="i1")
    with pytest.raises(Exception, match="(?i)constraint|check"):
        with db.transaction() as tx:
            tx.insert("cloud_accounts", cloud_account_id="c1", institution_id="i1", provider="aws", account_ref="1",
                      external_id=external_id, connection_version=1)


def test_an_empty_table_with_the_same_name_is_refused(tmp_path, capsys):
    wrong = _sqlite(tmp_path / "wrong.db", "CREATE TABLE history(x)", [])
    target = tmp_path / "new.db"
    assert main(["--web", str(wrong)], {"SERVER_GUARD_DB": f"sqlite:///{target}"}) == 1
    assert "has no column in history" in capsys.readouterr().err
    assert not target.exists()
