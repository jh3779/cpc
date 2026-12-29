"""`scripts/seed_shared_demo.py`. SQLite는 늘, MySQL은 `SERVER_GUARD_TEST_MYSQL_URL`이 있으면 돈다."""
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from server_guard.discord_responses_shared import end_of_day
from server_guard.expiry_day import KST
from server_guard.org_connection_store import SharedConnectionStore
from server_guard.plan_cost import PlanCosts
from server_guard.plan_owner_store import SharedPlanOwners
from server_guard.usage_cost import NOT_COLLECTED, WEAK_SOURCE
from test_db import db, empty  # noqa: F401 — pytest가 쓰는 fixture

NOW = datetime(2027, 1, 8, 14, tzinfo=KST)
CHANNEL, TEAM_CHANNEL, PERSON = "123456789012345678", "223456789012345678", "423456789012345678"
ADMIN = (8, "leader", "523456789012345678")
WITH_ADMIN = {"admin": ADMIN, "discord_user": PERSON, "team_channel": TEAM_CHANNEL}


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
    assert [i["mode"] for i in _all(empty, "SELECT mode FROM institutions")] == ["academy"]      # ERD의 값은 academy 또는 personal이다
    assert SharedPlanOwners(empty).owns(7, demo.SHOP) and not SharedPlanOwners(empty).owns(8, demo.SHOP)


def test_the_resources_cover_each_expiry_case(demo, empty):  # noqa: F811
    found = demo.seed(empty, github_id=7, login="someone", now=NOW).registered
    rows = _all(empty, "SELECT * FROM resources")
    days = sorted((datetime.fromisoformat(r["expires_at"]) - end_of_day(NOW.date())).days for r in rows if r["expires_at"])
    assert days == [-1, 0, 2, 5, 10, 20, 20, 20, 20, 20] and sum(r["kept_at"] is not None for r in rows) == 1
    assert {r["resource_type"]: r["plan_id"] for r in rows if not (r["expires_at"] or r["kept_at"])} == {
        "volume": demo.SHOP, "snapshot": demo.SHOP}
    assert len(found.without_expiry) == 2 and len(found.without_plan) == 1
    assert found.without_plan[0][1] not in {r["resource_id"] for r in rows}


def _cost(demo, database, plan, now):
    """사용 기록을 읽은 기간은 예시 계정과 위치에만 준다. 시연용 서버도 이렇게 넘긴다."""
    def read(at):
        return lambda account, region: at if (account, region) == (demo.ACCOUNT, demo.REGION) else None
    return PlanCosts(database, read(NOW - timedelta(days=90)), read(now), now=lambda: now).of(plan)


def test_each_cost_plan_shows_its_own_case(demo, empty):  # noqa: F811
    demo.seed(empty, github_id=7, login="someone", now=NOW)
    parts, growing = ("server", "public_ipv4", "storage", "snapshot"), {}
    for plan in demo.COSTS:
        cost, later = (_cost(demo, empty, plan, NOW + timedelta(hours=h)) for h in (0, 1))
        growing[plan] = {part for part in parts if getattr(later, part) > getattr(cost, part)}
        assert cost.unconfirmed == ({WEAK_SOURCE: 1} if plan == demo.UNCONFIRMED else {})
        assert cost.recycle_bin == 0 and (cost.snapshot > 0) == (plan == demo.BACKUP)
    assert growing == {demo.RUNNING: {"server", "public_ipv4", "storage"}, demo.OFF: {"storage"}, demo.UNCONFIRMED: {"storage"},
                       demo.BACKUP: {"storage", "snapshot"}}


def test_without_the_time_the_records_were_read_every_cost_plan_is_unconfirmed(demo, empty):  # noqa: F811
    demo.seed(empty, github_id=7, login="someone", now=NOW)
    costs = PlanCosts(empty, lambda account, region: None, lambda account, region: None, now=lambda: NOW)
    assert all(NOT_COLLECTED in costs.of(plan).unconfirmed for plan in demo.COSTS)


def test_both_people_have_finished_the_wait_after_linking(demo, empty):  # noqa: F811
    demo.seed(empty, github_id=7, login="someone", now=NOW, **WITH_ADMIN)
    rows = _all(empty, "SELECT e.*, u.github_id, u.link_version, u.first_link_version, l.discord_user_id, l.verified_at, t.admin_enrollment_id "
                       "FROM enrollments e JOIN members m ON m.member_id = e.member_id JOIN users u ON u.github_id = m.github_id "
                       "JOIN account_links l ON l.github_id = u.github_id JOIN teams t ON t.team_id = e.team_id ORDER BY u.github_id")
    assert [(r["github_id"], r["discord_user_id"], r["team_role"], r["admin_enrollment_id"] == r["enrollment_id"]) for r in rows] == [
        (7, PERSON, "approver", False), (8, ADMIN[2], None, True)]
    for r in rows:
        assert r["link_notice_version"] == r["first_link_version"] == r["link_version"] == 1
        assert all(NOW - datetime.fromisoformat(r[name]) > timedelta(hours=24) for name in ("verified_at", "link_notice_confirmed_at"))


def test_the_server_the_approver_stopped_is_due_to_be_asked_again(demo, empty):  # noqa: F811
    demo.seed(empty, github_id=7, login="someone", now=NOW)
    (stop,) = _all(empty, "SELECT s.*, r.resource_id, r.ask_again_at, r.expires_at, r.responsibility_seq AS seq FROM responses s "
                          "JOIN resources r ON r.resource_no = s.resource_no")
    assert (stop["choice"], stop["github_id"], stop["blocks_auto_delete"], stop["applied"]) == ("stop", 7, 1, 1)
    assert (stop["resource_id"], stop["responsibility_seq"]) == (demo.STOPPED_SERVER, stop["seq"])
    asked, stopped = (datetime.fromisoformat(stop[name]) for name in ("ask_again_at", "responded_at"))
    assert asked - stopped == timedelta(days=7) and asked < NOW < datetime.fromisoformat(stop["expires_at"])


def test_the_admins_delete_request_waits_for_an_answer(demo, empty):  # noqa: F811
    demo.seed(empty, github_id=7, login="someone", now=NOW, **WITH_ADMIN)
    (request,) = _all(empty, "SELECT q.*, c.active_resource_no, r.resource_no, r.resource_id, r.plan_id AS plan, r.expires_at AS until "
                             "FROM cleanup_requests q JOIN cleanup_request_resources c ON c.request_id = q.request_id "
                             "JOIN resources r ON r.resource_no = c.resource_no")
    assert (request["requester_github_id"], request["state"], request["version"]) == (ADMIN[0], "active", 1)
    assert request["plan_id"] == request["plan"] == demo.SHOP and request["resource_id"] == demo.REQUESTED_SERVER
    assert request["active_resource_no"] == request["resource_no"]
    asked, expires, until = (datetime.fromisoformat(request[name]) for name in ("requested_at", "expires_at", "until"))
    assert (NOW - asked, expires - asked) == (timedelta(minutes=10), timedelta(hours=24)) and until - NOW > timedelta(days=5)
    for table in ("bot_deliveries", "bot_buttons", "decisions"):
        assert _all(empty, f"SELECT * FROM {table}") == []
    assert request["resource_no"] not in {r["resource_no"] for r in _all(empty, "SELECT resource_no FROM responses")}


def test_without_an_admin_there_is_no_delete_request(demo, empty):  # noqa: F811
    demo.seed(empty, github_id=7, login="someone", now=NOW)
    assert _all(empty, "SELECT * FROM cleanup_requests") == []


@pytest.mark.parametrize("admin", [(7, "same", "523456789012345678"), (8, "same-discord", PERSON), (8, "bad", "general")])
def test_an_admin_who_is_the_owner_or_has_a_wrong_id_is_refused(demo, empty, admin):  # noqa: F811
    with pytest.raises(ValueError, match="숫자여야|다른 사람이어야"):
        demo.seed(empty, github_id=7, login="someone", now=NOW, **WITH_ADMIN | {"admin": admin})
    empty.initialize_schema()                             # 아직 빈 DB다


@pytest.mark.parametrize("missing, option", [("discord_user", "--team-channel"), ("team_channel", "--discord-user")])
def test_an_admin_without_an_approver_or_a_team_channel_is_refused(demo, empty, capsys, monkeypatch, missing, option):  # noqa: F811
    with pytest.raises(ValueError, match="승인할 사람"):
        demo.seed(empty, github_id=7, login="someone", now=NOW, **WITH_ADMIN | {missing: None})
    monkeypatch.setattr(demo, "Database", lambda url: empty)
    with pytest.raises(SystemExit):
        demo.main(["--github-id", "7", "--login", "someone", "--admin", *map(str, ADMIN), option, TEAM_CHANNEL],
                  {demo.ENV_DB: "sqlite:////unused"})
    assert "--discord-user와 --team-channel도" in capsys.readouterr().err
    empty.initialize_schema()                             # 아직 빈 DB다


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
                      "--team-channel", TEAM_CHANNEL, "--discord-user", PERSON, "--admin", *map(str, ADMIN)],
                     {demo.ENV_DB: "sqlite:////unused"}) == 0
    assert f"{day} 15:30" in capsys.readouterr().out
    assert [(t["approver_channel_id"], t["team_channel_id"]) for t in _all(empty, "SELECT * FROM teams")] == [(CHANNEL, TEAM_CHANNEL)]
    assert [(link["discord_user_id"], link["github_id"]) for link in _all(empty, "SELECT * FROM account_links ORDER BY github_id")] == [
        (PERSON, 7), (ADMIN[2], 8)]
    assert end_of_day(day) in {datetime.fromisoformat(r["expires_at"]) for r in _all(empty, "SELECT * FROM resources") if r["expires_at"]}


def test_a_wrong_discord_id_stops_before_the_tables_are_made(demo, empty):  # noqa: F811
    with pytest.raises(ValueError):
        demo.seed(empty, github_id=7, login="someone", now=NOW, approver_channel="general")
    empty.initialize_schema()                             # 아직 빈 DB다
