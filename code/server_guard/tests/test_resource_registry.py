"""자원 등록. SQLite는 늘, MySQL은 `SERVER_GUARD_TEST_MYSQL_URL`이 있으면 돈다."""
import threading
from datetime import datetime, timedelta, timezone

import pytest

from server_guard.resource_registry import register_resource
from test_db import db, empty  # noqa: F401 — pytest가 쓰는 fixture

NOW = datetime(2027, 1, 8, 9, tzinfo=timezone(timedelta(hours=9)))
KEY = dict(cloud_account_id="acc", location="ap-northeast-2", resource_type="function", resource_id="hello")


@pytest.fixture
def seeded(db):  # noqa: F811
    with db.transaction() as tx:
        for github_id in (1, 2):
            tx.insert("users", github_id=github_id, revoke_epoch=0, link_version=0)
        tx.insert("institutions", institution_id="org")
        for account in ("acc", "other"):
            tx.insert("cloud_accounts", cloud_account_id=account, institution_id="org", connection_version=1)
        tx.insert("plan_owners", plan_id="p1", github_id=1, cloud_account_id="acc", is_migrated=0)
        tx.insert("plan_owners", plan_id="p2", github_id=2, cloud_account_id="acc", is_migrated=0)
        tx.insert("plan_owners", plan_id="old", github_id=1, is_migrated=1)
        tx.insert("plan_owners", plan_id="elsewhere", github_id=1, cloud_account_id="other", is_migrated=0)
    return db


def _register(database, **over):
    return register_resource(database, **{**KEY, "now": NOW, **over})


def _rows(database):
    with database.transaction() as tx:
        return tx.all("SELECT * FROM resources ORDER BY resource_no")


def test_a_new_resource_takes_its_owner_from_the_plan(seeded):
    number = _register(seeded, plan_id="p1", expires_at=NOW + timedelta(days=1))
    row, = _rows(seeded)
    assert row["resource_no"] == number
    assert (row["plan_id"], row["responsible_github_id"], row["responsibility_seq"], row["response_gen"]) == ("p1", 1, 1, 0)
    assert row["first_seen_at"] == row["assigned_at"] == "2027-01-08T00:00:00+00:00"
    assert row["expires_at"] == "2027-01-09T00:00:00+00:00"


def test_a_kept_resource_is_told_apart_from_one_with_no_known_expiry(seeded):
    _register(seeded, kept_at=NOW)
    _register(seeded, resource_id="unknown")
    assert [(r["expires_at"], r["kept_at"]) for r in _rows(seeded)] == [(None, "2027-01-08T00:00:00+00:00"), (None, None)]
    with pytest.raises(Exception) as refused:            # 유지와 만료 시각이 함께 있을 수 없다(DDL 조건)
        with seeded.transaction() as tx:
            tx.execute("UPDATE resources SET expires_at = ? WHERE kept_at IS NOT NULL", ("2027-02-01T00:00:00+00:00",))
    assert type(refused.value).__name__ in ("IntegrityError", "OperationalError")


def test_registering_again_returns_the_same_number_and_changes_nothing(seeded):
    number = _register(seeded, plan_id="p1", expires_at=NOW)
    before = _rows(seeded)
    later = NOW + timedelta(days=3)
    assert _register(seeded, now=later) == number
    assert _register(seeded, now=later, plan_id="p1", expires_at=later) == number
    assert _rows(seeded) == before


@pytest.mark.parametrize("other", [
    {"cloud_account_id": "other"}, {"location": "us-east-1"}, {"resource_type": "role"}, {"resource_id": "Hello"},
])
def test_each_of_the_four_parts_tells_resources_apart(seeded, other):
    assert _register(seeded) != _register(seeded, **other)
    assert len(_rows(seeded)) == 2


def test_an_unknown_owner_is_filled_once_and_raises_the_owner_number(seeded):
    number = _register(seeded)                           # 조회가 먼저 찾은 자원: 계획을 모른다
    assert _register(seeded, plan_id="old") == number    # 계정이 비어 있는 이전 계획
    row, = _rows(seeded)
    assert (row["plan_id"], row["responsible_github_id"], row["responsibility_seq"]) == ("old", 1, 2)


def test_an_owner_who_took_over_is_kept(seeded):
    number = _register(seeded)
    with seeded.transaction() as tx:
        tx.execute("UPDATE resources SET responsible_github_id = 2, responsibility_seq = 5 WHERE resource_no = ?", (number,))
    _register(seeded, plan_id="p1")
    row, = _rows(seeded)
    assert (row["plan_id"], row["responsible_github_id"], row["responsibility_seq"]) == ("p1", 2, 5)


@pytest.mark.parametrize("bad", [
    {"plan_id": "none"}, {"plan_id": "elsewhere"}, {"location": ""}, {"resource_id": " hello"}, {"resource_type": None},
    {"now": datetime(2027, 1, 8)}, {"expires_at": datetime(2027, 1, 8)},
    {"kept_at": datetime(2027, 1, 8)}, {"kept_at": NOW, "expires_at": NOW},
])
def test_what_cannot_be_trusted_is_refused_and_leaves_nothing(seeded, bad):
    with pytest.raises(ValueError):
        _register(seeded, **bad)
    assert _rows(seeded) == []


def test_a_resource_of_another_plan_is_not_taken_over(seeded):
    _register(seeded, plan_id="p1")
    before = _rows(seeded)
    with pytest.raises(ValueError):
        _register(seeded, plan_id="p2")
    assert _rows(seeded) == before


def test_an_unknown_account_is_refused(seeded):
    with pytest.raises(Exception) as error:
        _register(seeded, cloud_account_id="none")
    assert type(error.value).__name__ == "IntegrityError"
    assert _rows(seeded) == []


def test_servers_registering_at_once_get_one_number(seeded):
    start, numbers, errors = threading.Barrier(6), [], []

    def run():
        start.wait()
        try:
            numbers.append(_register(seeded, plan_id="p1"))
        except Exception as error:
            errors.append(error)

    threads = [threading.Thread(target=run) for _ in range(6)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert errors == [] and len(numbers) == 6 and len(set(numbers)) == 1
    assert len(_rows(seeded)) == 1
