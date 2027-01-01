"""10시에 읽고 만료 알림을 보내는 차례. 가짜 STS·클라우드·Discord만 쓴다.

SQLite는 늘, MySQL은 `SERVER_GUARD_TEST_MYSQL_URL`이 있으면 돈다.
"""
from datetime import timedelta

import pytest

from server_guard.audit import AuditLog
from server_guard.discord_delivery_shared import SharedDeliveryStore
from server_guard.discord_notifications import NotificationDelivery
from server_guard.expiry_run import run_expiry
from test_db import db, empty  # noqa: F401 — pytest가 쓰는 fixture
from test_expiry_daily_read import NOW, Clouds, Sts, _server, _set

CHANNELS = {"team-conn-a": "123456789012345678", "team-conn-b": "223456789012345678"}


@pytest.fixture
def seeded(db):  # noqa: F811
    from test_expiry_daily_read import ACCOUNTS
    from server_guard.org_aws import TEMPLATE_VERSIONS
    with db.transaction() as tx:
        tx.insert("users", github_id=1, revoke_epoch=0, link_version=0)
        for connection, (org, account) in ACCOUNTS.items():
            tx.insert("institutions", institution_id=org, tag_prefix="cpc-", name="교육기관 A", mode="academy")
            tx.insert("cloud_accounts", cloud_account_id=connection, institution_id=org, provider="aws", connection_version=3,
                      account_ref=account, external_id=f"external-id-of-{connection}", template_version=max(TEMPLATE_VERSIONS),
                      region="ap-northeast-2", checked_at=NOW.isoformat(), check_result="passed",
                      **{f"{p}_role_ref": f"arn:aws:iam::{account}:role/cpc-{p}" for p in ("read", "delete", "tag")})
            tx.insert("teams", team_id=f"team-{connection}", institution_id=org, admin_generation=0, approver_set_version=0,
                      approver_channel_id=CHANNELS[f"team-{connection}"], name="2팀")
            tx.insert("plan_owners", plan_id=f"plan-{connection}", github_id=1, team_id=f"team-{connection}",
                      cloud_account_id=connection, is_migrated=0)
    return db


class Bot:
    """부른 시각을 `at`에 두고, 올라간 글의 채널을 `posted`에 모은다. `code`가 400이면 거절한다."""
    post_timeout = timedelta(seconds=1)

    def __init__(self, database):
        self.database, self.at, self.code, self.posted, self.sts = database, NOW, 200, [], Sts()
        self.delivery = NotificationDelivery(SharedDeliveryStore(database), self, lambda *a: None, lambda d: True, lambda: self.at,
                                             lease=timedelta(minutes=1), confirmation_delay=timedelta(minutes=1),
                                             retry_delay=timedelta(minutes=1))

    def request(self, method, path, *, body=None, query=None):
        if self.code == 200:
            self.posted.append((path.split("/")[2], body["content"].split("\n")[0]))
        return self.code, {"id": str(523456789012345678 + len(self.posted))}

    def run(self, at, clouds, state=None):
        self.at = at
        return run_expiry(self.database, sts=self.sts, audit=AuditLog(lambda: at), delivery=self.delivery, now=lambda: at,
                          public_url="https://cpc.example.com", state=state, cloud_factory=clouds)


def _clouds(**expires):
    return Clouds({"111111111111": [_server("conn-a", "i-a", expires=expires.get("a", "2027-01-08"))],
                   "222222222222": [_server("conn-b", "i-b", expires=expires.get("b", "2027-01-08"))]})


def test_nothing_is_read_or_sent_before_ten(seeded):
    bot = Bot(seeded)
    assert bot.run(NOW - timedelta(minutes=1), _clouds()) is None
    assert bot.sts.calls == [] and bot.posted == []


def test_it_reads_once_a_day_after_ten_and_sends_once(seeded):
    bot, clouds = Bot(seeded), _clouds()
    state = bot.run(NOW, clouds)
    assert sorted(channel for channel, _ in bot.posted) == sorted(CHANNELS.values())
    bot.run(NOW + timedelta(hours=3), clouds, state)
    assert len(bot.posted) == 2 and len(bot.sts.calls) == 2


def test_an_account_that_was_not_read_is_read_again_after_an_hour(seeded):
    bot, clouds = Bot(seeded), _clouds()
    clouds.denied = {("222222222222", "instance")}
    state = bot.run(NOW, clouds)
    assert [channel for channel, _ in bot.posted] == [CHANNELS["team-conn-a"]]
    clouds.denied = set()
    state = bot.run(NOW + timedelta(minutes=59), clouds, state)
    assert len(bot.sts.calls) == 2 and len(bot.posted) == 1
    state = bot.run(NOW + timedelta(hours=1), clouds, state)
    assert len(bot.sts.calls) == 3 and len(bot.posted) == 2 and state.read.complete


def test_what_was_checked_yesterday_is_sent_before_ten_but_new_alerts_wait(seeded):
    bot, clouds = Bot(seeded), _clouds(b="2027-01-11")          # b는 9일에 처음 「2일 전」이 된다
    bot.code = 400
    state = bot.run(NOW, clouds)
    bot.code = 200
    morning = NOW + timedelta(days=1, hours=-1)
    state = bot.run(morning, clouds, state)
    assert [channel for channel, _ in bot.posted] == [CHANNELS["team-conn-a"]] and len(bot.sts.calls) == 2
    bot.run(morning + timedelta(hours=1), clouds, state)
    assert CHANNELS["team-conn-b"] in [channel for channel, _ in bot.posted]


def test_one_team_without_a_channel_does_not_stop_the_other(seeded):
    _set(seeded, "UPDATE teams SET approver_channel_id = NULL WHERE team_id = ?", "team-conn-a")
    bot = Bot(seeded)
    bot.run(NOW, _clouds())
    assert [channel for channel, _ in bot.posted] == [CHANNELS["team-conn-b"]]
