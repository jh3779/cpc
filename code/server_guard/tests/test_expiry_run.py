"""10시에 읽고 만료 알림을 보내는 차례. 가짜 STS·클라우드·Discord만 쓴다.

SQLite는 늘, MySQL은 `SERVER_GUARD_TEST_MYSQL_URL`이 있으면 돈다.
"""
from datetime import timedelta

import pytest

from server_guard.audit import AuditLog
from server_guard.db import timestamp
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
        self.texts = []
        self.delivery = NotificationDelivery(SharedDeliveryStore(database), self, lambda *a: None, lambda d: True, lambda: self.at,
                                             lease=timedelta(minutes=1), confirmation_delay=timedelta(minutes=1),
                                             retry_delay=timedelta(minutes=1))

    def request(self, method, path, *, body=None, query=None):
        if self.code == 200:
            self.posted.append((path.split("/")[2], body["content"].split("\n")[0]))
            self.texts.append(body["content"])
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


A, B = CHANNELS["team-conn-a"], CHANNELS["team-conn-b"]
UNREAD = ("111111111111", "instance")


def _titles(bot, channel):
    return [title.split(" ", 2)[2] for where, title in bot.posted if where == channel]


def _known(bot, **expires):
    """만료일이 DB에만 적히고 아직 알리지 않은 상태를 만든다."""
    clouds = _clouds(**expires)
    state = bot.run(NOW, clouds)
    return clouds, state


def test_the_day_before_an_unread_server_is_told_once_from_the_recorded_date(seeded):
    bot = Bot(seeded)
    clouds, _ = _known(bot, a="2027-01-11", b="2027-01-30")
    assert bot.posted == []
    clouds.denied = {UNREAD}
    state = bot.run(NOW + timedelta(days=1), clouds)                 # 만료 2일 전: 보통 알림처럼 미룬다
    assert bot.posted == []
    state = bot.run(NOW + timedelta(days=2), clouds, state)
    assert _titles(bot, A) == ["CPC에 기록된 만료일이 가까워지고 있습니다"]
    text = bot.texts[0]
    assert "> AWS에서 서버 목록을 읽지 못해, CPC에 기록된 만료일로 미리 알립니다." in text
    assert "**CPC에 기록된 만료일:** 1월 11일(월) · **자동으로 지우지 않습니다**" in text
    assert "서버를 더 쓸지 미리 확인해 주세요." in text and "할 수 있는 일" not in text and "비용" not in text
    state = bot.run(NOW + timedelta(days=2, hours=1), clouds, state)
    clouds.denied = set()                                            # 같은 날 다시 읽히면 보통 알림인 「1일 전」을 보낸다
    state = bot.run(NOW + timedelta(days=2, hours=2), clouds, state)
    assert _titles(bot, A)[1:] == ["만료 1일 전입니다"] and state.read.complete
    bot.run(NOW + timedelta(days=3), clouds, state)
    assert _titles(bot, A)[-1] == "오늘이 만료일입니다" and len(bot.posted) == 3


def test_a_server_already_told_is_not_told_again_from_the_recorded_date(seeded):
    bot, clouds = Bot(seeded), _clouds(a="2027-01-10", b="2027-01-30")
    state = bot.run(NOW, clouds)                                     # 2일 전 알림이 갔다
    clouds.denied = {UNREAD}
    state = bot.run(NOW + timedelta(days=1), clouds, state)
    bot.run(NOW + timedelta(days=2), clouds, state)
    assert _titles(bot, A) == ["만료 2일 전입니다"]


@pytest.mark.parametrize("later, title", [(0, "CPC에 기록된 만료일이 오늘입니다"), (1, "CPC에 기록된 만료일이 지났습니다")])
def test_on_or_after_the_day_the_recorded_notice_drops_the_word_early(seeded, later, title):
    bot = Bot(seeded)
    clouds, _ = _known(bot, a="2027-01-11", b="2027-01-30")
    bot.sts = Sts(refused=("111111111111",))                          # 계정 전체를 읽지 못한다
    state = bot.run(NOW + timedelta(days=3 + later), clouds)
    bot.run(NOW + timedelta(days=3 + later, hours=1), clouds, state)
    assert _titles(bot, A) == [title]
    assert "미리" not in bot.texts[0] and "서버를 더 쓸지 확인해 주세요." in bot.texts[0]


def test_a_recorded_notice_that_failed_yesterday_is_sent_before_ten(seeded):
    bot = Bot(seeded)
    clouds, _ = _known(bot, a="2027-01-11", b="2027-01-30")
    clouds.denied = {UNREAD}
    bot.code = 400
    state = bot.run(NOW + timedelta(days=2), clouds)
    bot.code = 200
    bot.run(NOW + timedelta(days=3, hours=-1), clouds, state)
    assert _titles(bot, A) == ["CPC에 기록된 만료일이 오늘입니다"]


TEAM_A, TEAM_B = "323456789012345678", "423456789012345678"


def _team_channels(database):
    _set(database, "UPDATE teams SET team_channel_id = ? WHERE team_id = ?", TEAM_A, "team-conn-a")
    _set(database, "UPDATE teams SET team_channel_id = ? WHERE team_id = ?", TEAM_B, "team-conn-b")


def _watches(bot, channel=TEAM_A):
    return [text for (where, _), text in zip(bot.posted, bot.texts) if where == channel]


def _unread(database):
    with database.transaction() as tx:
        return [(row["cloud_account_id"], row["resource_kind"], row["unread_since"])
                for row in tx.all("SELECT * FROM unread_kinds ORDER BY cloud_account_id, resource_kind")]


def test_an_unread_kind_is_told_to_the_team_channel_once_and_again_every_seven_days(seeded):
    _team_channels(seeded)
    bot, clouds = Bot(seeded), _clouds(a="2027-03-01", b="2027-03-01")
    clouds.denied = {UNREAD}
    state = bot.run(NOW, clouds)
    first, = _watches(bot)
    assert _watches(bot, TEAM_B) == [] and len(bot.posted) == 1
    assert first.startswith("### ❓ 서버 목록을 확인하지 못했습니다\n**사용 범위:** 교육기관 A · 2팀\n")
    assert "\n**확인한 때:** 1월 8일(금) 오전 10시\n" in first
    assert "서버가 없다는 뜻이 아닙니다. 다시 읽을 때까지 서버의 만료 알림이" in first and "대신 한 번 알립니다." in first
    for hours in (1, 2, 24, 24 * 6):
        state = bot.run(NOW + timedelta(hours=hours), clouds, state)
    assert len(_watches(bot)) == 1
    state = bot.run(NOW + timedelta(days=7), clouds, state)
    again = _watches(bot)[1]
    assert again.startswith("### ❓ 서버 목록을 7일째 확인하지 못했습니다\n")
    assert "**처음 확인하지 못한 때:** 1월 8일(금) · **마지막으로 확인한 때:** 1월 15일(금) 오전 10시" in again
    clouds.denied = set()                                              # 읽히면 지우고 멈춘다
    state = bot.run(NOW + timedelta(days=14), clouds, state)
    assert _unread(seeded) == [] and len(_watches(bot)) == 2


def test_teams_sharing_a_team_channel_are_each_told(seeded):
    _team_channels(seeded)
    _set(seeded, "UPDATE teams SET team_channel_id = ? WHERE team_id = ?", TEAM_A, "team-conn-b")
    _set(seeded, "UPDATE plan_owners SET cloud_account_id = ? WHERE team_id = ?", "conn-a", "team-conn-b")
    bot, clouds = Bot(seeded), _clouds(a="2027-03-01", b="2027-03-01")
    clouds.denied = {UNREAD}
    bot.run(NOW, clouds)
    assert len(_watches(bot)) == 2


def test_kinds_that_failed_together_share_one_message(seeded):
    _team_channels(seeded)
    bot = Bot(seeded)
    bot.sts = Sts(refused=("111111111111",))
    bot.run(NOW, _clouds(b="2027-03-01"))
    text, = _watches(bot)
    assert text.startswith("### ❓ 서버·디스크·스냅샷·로그 그룹·IAM 역할·Lambda 함수·DB 목록을 확인하지 못했습니다\n")
    assert "DB가 없다는 뜻이 아닙니다. 다시 읽을 때까지 만료 알림이" in text
    assert len(_unread(seeded)) == 7


def test_the_first_time_is_kept_and_a_failed_send_is_sent_again(seeded):
    _team_channels(seeded)
    bot, clouds = Bot(seeded), _clouds(a="2027-03-01", b="2027-03-01")
    clouds.denied = {("111111111111", "volume")}
    bot.code = 400
    state = bot.run(NOW, clouds)
    bot.code = 200
    state = bot.run(NOW + timedelta(days=1, hours=-1), clouds, state)    # 10시 전에도 어제 못 보낸 것은 보낸다
    text, = _watches(bot)
    assert "디스크가 없다는 뜻이" in text and "대신 한 번" not in text
    bot.run(NOW + timedelta(days=1), clouds, state)
    assert len(_watches(bot)) == 1 and _unread(seeded) == [("conn-a", "volume", timestamp(NOW))]
