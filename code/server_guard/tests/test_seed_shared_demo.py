"""`scripts/seed_shared_demo.py`. SQLite는 늘, MySQL은 `SERVER_GUARD_TEST_MYSQL_URL`이 있으면 돈다."""
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from server_guard.discord_responses_shared import end_of_day
from server_guard.expiry_day import KST
from server_guard.org_connection_store import SharedConnectionStore
from server_guard.plan_cost import PlanCosts
from server_guard.plan_owner_store import SharedPlanOwners
from server_guard.usage_cost import WEAK_SOURCE
from test_db import db, empty  # noqa: F401 — pytest가 쓰는 fixture

NOW = datetime(2027, 1, 8, 14, tzinfo=KST)
CHANNEL, PERSON = "123456789012345678", "423456789012345678"


@pytest.fixture
def demo(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parent.parent / "scripts"))
    import seed_shared_demo
    return seed_shared_demo


def _all(database, statement):
    with database.transaction() as tx:
        return tx.all(statement)


def test_the_plans_have_an_owner_a_team_and_an_account(demo, empty):  # noqa: F811
    demo.seed(empty, github_id=7, login="someone", now=NOW)
    owners = _all(empty, "SELECT * FROM plan_owners")
    assert {(o["plan_id"], o["github_id"], o["team_id"], o["cloud_account_id"]) for o in owners} == {
        (plan, 7, demo.TEAM, demo.ACCOUNT) for plan in (demo.SHOP, *demo.COSTS)}
    assert SharedPlanOwners(empty).owns(7, demo.SHOP) and not SharedPlanOwners(empty).owns(8, demo.SHOP)


def test_the_resources_cover_each_expiry_case(demo, empty):  # noqa: F811
    found = demo.seed(empty, github_id=7, login="someone", now=NOW).registered
    rows = _all(empty, "SELECT * FROM resources")
    days = sorted((datetime.fromisoformat(r["expires_at"]) - end_of_day(NOW.date())).days for r in rows if r["expires_at"])
    assert days == [-1, 0, 2, 20, 20, 20, 20, 20] and sum(r["kept_at"] is not None for r in rows) == 1
    assert {r["resource_type"]: r["plan_id"] for r in rows if not (r["expires_at"] or r["kept_at"])} == {
        "volume": demo.SHOP, "snapshot": demo.SHOP}
    assert len(found.without_expiry) == 2 and len(found.without_plan) == 1
    assert found.without_plan[0][1] not in {r["resource_id"] for r in rows}


def _cost(database, plan, now):
    return PlanCosts(database, lambda account, region: now - timedelta(days=90), lambda account, region: now, now=lambda: now).of(plan)


def test_each_cost_plan_shows_its_own_case(demo, empty):  # noqa: F811
    demo.seed(empty, github_id=7, login="someone", now=NOW)
    parts, growing = ("server", "public_ipv4", "storage", "snapshot"), {}
    for plan in demo.COSTS:
        cost, later = (_cost(empty, plan, NOW + timedelta(hours=h)) for h in (0, 1))
        growing[plan] = {part for part in parts if getattr(later, part) > getattr(cost, part)}
        assert cost.unconfirmed == ({WEAK_SOURCE: 1} if plan == demo.UNCONFIRMED else {})
        assert cost.recycle_bin == 0 and (cost.snapshot > 0) == (plan == demo.BACKUP)
    assert growing == {demo.RUNNING: {"server", "public_ipv4", "storage"}, demo.OFF: {"storage"}, demo.UNCONFIRMED: {"storage"},
                       demo.BACKUP: {"storage", "snapshot"}}


def test_the_demo_account_cannot_be_used_to_call_aws(demo, empty):  # noqa: F811
    demo.seed(empty, github_id=7, login="someone", now=NOW)
    connections = SharedConnectionStore(empty)
    assert connections.get(demo.ORG, demo.ACCOUNT).state == "pending"
    with pytest.raises(PermissionError):
        connections.binding(demo.MEMBER, demo.ORG, None, demo.SHOP)


def test_a_database_with_tables_is_left_alone(demo, db, capsys, monkeypatch):  # noqa: F811
    monkeypatch.setattr(demo, "Database", lambda url: db)
    assert demo.main(["--github-id", "7", "--login", "someone"], {demo.ENV_DB: "sqlite:////unused"}) == 1
    assert "아무것도 바꾸지 않았다" in capsys.readouterr().err
    assert _all(db, "SELECT * FROM institutions") == []


def test_the_command_ignores_the_service_database(demo, tmp_path, capsys):
    url = f"sqlite:///{tmp_path / 'service.db'}"
    assert demo.main(["--github-id", "7", "--login", "someone"], {"SERVER_GUARD_DB": url}) == 2
    assert not (tmp_path / "service.db").exists() and demo.ENV_DB in capsys.readouterr().err


def test_the_command_uses_the_given_time_and_discord_ids(demo, empty, capsys, monkeypatch):  # noqa: F811
    monkeypatch.setattr(demo, "Database", lambda url: empty)
    day = NOW.date() + timedelta(days=30)
    assert demo.main(["--github-id", "7", "--login", "someone", "--at", f"{day}T15:30", "--approver-channel", CHANNEL,
                      "--discord-user", PERSON], {demo.ENV_DB: "sqlite:////unused"}) == 0
    assert f"{day} 15:30" in capsys.readouterr().out
    assert [t["approver_channel_id"] for t in _all(empty, "SELECT * FROM teams")] == [CHANNEL]
    assert [(link["discord_user_id"], link["github_id"]) for link in _all(empty, "SELECT * FROM account_links")] == [(PERSON, 7)]
    assert end_of_day(day) in {datetime.fromisoformat(r["expires_at"]) for r in _all(empty, "SELECT * FROM resources") if r["expires_at"]}


def test_a_wrong_discord_id_stops_before_the_tables_are_made(demo, empty):  # noqa: F811
    with pytest.raises(ValueError):
        demo.seed(empty, github_id=7, login="someone", now=NOW, approver_channel="general")
    empty.initialize_schema()                             # 아직 빈 DB다
