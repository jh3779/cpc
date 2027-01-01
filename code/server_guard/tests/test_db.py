"""공용 접근 층. 기본은 SQLite, SERVER_GUARD_TEST_MYSQL_URL(전용 시험 MySQL의 관리 계정)이 있으면 MySQL도 돈다."""
import os
import threading
import uuid
from decimal import Decimal
from urllib.parse import urlsplit

import pytest

from server_guard.db import Database, DatabaseConfigError, Duplicate, connector, money

MYSQL = os.environ.get("SERVER_GUARD_TEST_MYSQL_URL", "")
NOW = "2026-12-26T00:00:00+00:00"


@pytest.fixture(params=["sqlite", "mysql"])
def empty(request, tmp_path):
    if request.param == "sqlite":
        yield Database(f"sqlite:///{tmp_path / 'cpc.db'}")
        return
    if not MYSQL:
        pytest.skip("SERVER_GUARD_TEST_MYSQL_URL이 없다")
    import pymysql
    parts = urlsplit(MYSQL)
    name = "t_" + uuid.uuid4().hex
    admin = pymysql.connect(host=parts.hostname, port=parts.port or 3306, user=parts.username,
                            password=parts.password or "", autocommit=True)
    with admin.cursor() as cur:
        cur.execute(f"CREATE DATABASE {name} CHARACTER SET utf8mb4")
    try:
        yield Database(f"mysql://{parts.netloc}/{name}?ssl=disabled")
    finally:
        with admin.cursor() as cur:
            cur.execute(f"DROP DATABASE {name}")
        admin.close()


@pytest.fixture
def db(empty):
    empty.initialize_schema()
    return empty


def _user(tx, github_id=1, **extra):
    tx.insert("users", github_id=github_id, revoke_epoch=0, link_version=0, **extra)


def _two_requests(tx):
    """같은 자원을 가리킬 삭제 요청 두 건을 만들고 자원 번호를 돌려준다."""
    _user(tx)
    tx.insert("cloud_accounts", cloud_account_id="acc", institution_id=_institution(tx), connection_version=1)
    tx.insert("plan_owners", plan_id="plan", is_migrated=0)
    number = tx.insert("resources", cloud_account_id="acc", location="r1", resource_type="vm",
                       resource_id="i-1", response_gen=0)
    for request_id in ("q1", "q2"):
        tx.insert("cleanup_requests", request_id=request_id, plan_id="plan", requester_github_id=1,
                  policy_version="1", state="active", version=1, requested_at=NOW)
    return number


def _institution(tx):
    tx.insert("institutions", institution_id="org")
    return "org"


def _claim(tx, request_id, number):
    tx.insert("cleanup_request_resources", request_id=request_id, resource_no=number, active_resource_no=number)


def test_schema_has_every_table_and_refuses_a_used_database(db):
    with db.transaction() as tx:
        if db.mysql:
            rows = tx.all("SELECT table_name FROM information_schema.tables "
                          "WHERE table_schema = DATABASE() AND table_type = 'BASE TABLE'")
        else:
            rows = tx.all("SELECT name FROM sqlite_master WHERE type = 'table' AND name != 'sqlite_sequence'")
    assert len(rows) == 45
    with pytest.raises(RuntimeError):
        db.initialize_schema()


def test_an_unread_kind_has_one_row_per_account_and_place(db):
    row = dict(cloud_account_id="cloud", location="ap-northeast-2", resource_kind="instance", unread_since=NOW)
    with db.transaction() as tx:
        _institution(tx)
        tx.insert("cloud_accounts", cloud_account_id="cloud", institution_id="org", connection_version=1)
        tx.insert("unread_kinds", **row)
        tx.insert("unread_kinds", **{**row, "location": "global"})
    with pytest.raises(Duplicate):
        with db.transaction() as tx:
            tx.insert("unread_kinds", **row)
    with pytest.raises(Exception) as missing:
        with db.transaction() as tx:
            tx.insert("unread_kinds", **{**row, "cloud_account_id": "no-such-account"})
    assert type(missing.value).__name__ == "IntegrityError"


def test_one_discord_press_is_written_once_but_dashboard_answers_are_not_limited(db):
    answer = dict(github_id=1, choice="keep", applied=1, responded_at=NOW)
    with db.transaction() as tx:
        _user(tx)
        tx.insert("responses", channel="discord", interaction_id="1318800000000000001", **answer)
        for _ in range(2):                               # 대시보드 응답에는 누름 ID가 없다
            tx.insert("responses", channel="dashboard", **answer)
    with pytest.raises(Duplicate):
        with db.transaction() as tx:
            tx.insert("responses", channel="discord", interaction_id="1318800000000000001", **answer)


@pytest.mark.parametrize("table, row, missing", [
    ("permits", dict(permit_id="p", kind="gate_pass", state="issued", action="delete", policy_version="v", issued_at=NOW,
                     expires_at=NOW, bound="{}", retry_mark=0), ("state", "action", "expires_at", "bound")),
    ("sessions", dict(token_hash="h", github_id=1, issued_at=NOW, expires_at=NOW), ("github_id", "expires_at")),
])
def test_a_permit_or_session_cannot_be_saved_without_what_decides_it(db, table, row, missing):
    with db.transaction() as tx:
        _user(tx)
    for column in missing:
        with pytest.raises(Exception) as refused:
            with db.transaction() as tx:
                tx.insert(table, **{**row, column: None})
        assert type(refused.value).__name__ in ("IntegrityError", "OperationalError")
    with db.transaction() as tx:
        tx.insert(table, **row)


def test_commit_and_rollback(db):
    with db.transaction() as tx:
        _user(tx)
    with pytest.raises(KeyError):
        with db.transaction() as tx:
            _user(tx, 2)
            raise KeyError("stop")
    with db.transaction() as tx:
        assert tx.all("SELECT github_id FROM users") == [{"github_id": 1}]
        assert tx.one("SELECT github_id FROM users WHERE github_id = ?" + tx.for_update, (2,)) is None
        assert tx.execute("UPDATE users SET login = ? WHERE github_id = ?", ("a", 1)) == 1


def test_duplicate_is_told_apart_from_other_violations(db):
    with db.transaction() as tx:
        number = _two_requests(tx)
        _claim(tx, "q1", number)
    with pytest.raises(Duplicate):                       # 고유 제약: 진행 중 요청은 자원마다 하나
        with db.transaction() as tx:
            _claim(tx, "q2", number)
    with pytest.raises(Duplicate):                       # 기본 키
        with db.transaction() as tx:
            _user(tx)
    with pytest.raises(Exception) as missing:            # 없는 요청을 가리킴(외래 키)은 중복이 아니다
        with db.transaction() as tx:
            tx.insert("cleanup_request_resources", request_id="none", resource_no=number)
    assert type(missing.value).__name__ == "IntegrityError"


def test_only_one_of_two_concurrent_claims_wins(db):
    with db.transaction() as tx:
        number = _two_requests(tx)
    start, results = threading.Barrier(2), []

    def claim(request_id):
        start.wait()
        try:
            with db.transaction() as tx:
                _claim(tx, request_id, number)
            results.append("won")
        except Duplicate:
            results.append("lost")

    workers = [threading.Thread(target=claim, args=(r,)) for r in ("q1", "q2")]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join(30)
    assert sorted(results) == ["lost", "won"]


def test_money_keeps_eight_decimals(db):
    amount = Decimal("0.00000123")
    with db.transaction() as tx:
        tx.insert("courses", course_id="c", institution_id=_institution(tx), budget_limit_usd=amount)
    with db.transaction() as tx:
        assert money(tx.one("SELECT budget_limit_usd AS v FROM courses")["v"]) == amount
    assert money(None) is None


def test_mysql_rejects_a_value_that_does_not_fit(db):
    if not db.mysql:
        pytest.skip("SQLite는 글자 길이를 검사하지 않는다")
    with pytest.raises(Exception, match="too long"):
        with db.transaction() as tx:
            tx.insert("plan_owners", plan_id="p" * 256, is_migrated=0)


def test_mysql_needs_an_explicit_transport_choice():
    pytest.importorskip("pymysql")
    for url in ("mysql://u:p@127.0.0.1:1/d", "mysql://u:p@db.internal:1/d", "mysql://u:p@db.internal:1/d?ssl=disabled"):
        with pytest.raises(DatabaseConfigError):
            connector(url, 1)
    assert connector("mysql://u:p@localhost:1/d?ssl=disabled", 1)[1] == "mysql"


@pytest.mark.parametrize("query", ["ssl=off", "ssl_ca=/nonexistent", "ssl=disabled&charset=latin1"])
def test_unknown_mysql_options_refuse(query):
    pytest.importorskip("pymysql")
    with pytest.raises(DatabaseConfigError):
        connector(f"mysql://u:p@127.0.0.1:1/d?{query}", 1)


@pytest.mark.parametrize("address", ["u:secret@[db.internal/d", "u:secret@db.internal:33o6/d", "u:secret@db.internal:99999/d",
                                     "u:secret@db.internal\uff1a3306/d", "u@db.internal:secret/d"])
# 닫지 않은 괄호, 숫자가 아닌 포트, 큰 포트, 전각 콜론, 포트 자리에 적은 암호
def test_an_unreadable_address_is_refused_without_showing_it(address):
    with pytest.raises(DatabaseConfigError) as refused:
        connector("mysql://" + address, 1)
    assert "secret" not in str(refused.value) and "db.internal" not in str(refused.value)
    assert refused.value.__suppress_context__            # 원래 오류가 기록에 이어서 찍히지 않는다
