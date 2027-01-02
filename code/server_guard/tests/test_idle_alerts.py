"""방치 알림 고르기. SQLite는 늘, MySQL은 `SERVER_GUARD_TEST_MYSQL_URL`이 있으면 돈다."""
from datetime import timedelta

import pytest

from server_guard.discord_notifications import DeliveryState
from server_guard.expiry_alerts import NoAlertChannel
from server_guard.idle_activity import last_used
from server_guard.idle_alerts import IDLE, UNKNOWN_ACTIVITY, idle_alerts
from server_guard.model import Event, Instance
from test_db import db, empty  # noqa: F401 — pytest가 쓰는 fixture
from test_expiry_alerts import DISCORD, NOW, TEAM_CHANNEL, URL, _finish, _record, _tags, seeded  # noqa: F401


@pytest.fixture
def team(seeded):  # noqa: F811
    with seeded.transaction() as tx:
        tx.execute("UPDATE teams SET team_channel_id = ? WHERE team_id = ?", (TEAM_CHANNEL, "t1"))
    return seeded


def _server(idle_days=4, *, server_id="i-1", state="running", age_days=30, **tags):
    return Instance(id=server_id, tags={"env": "test", "Name": "실습-웹-01", **tags}, created_at=NOW - timedelta(days=age_days),
                    state=state, last_activity_at=None if idle_days is None else NOW - timedelta(days=idle_days))


def _due(database, *servers, now=NOW, team="t1"):
    used = {s.id: s.last_activity_at for s in servers if s.last_activity_at is not None}
    return idle_alerts(database, team, servers, used, cloud_account_id="acc", location="ap-northeast-2", now=now, public_url=URL)


def test_the_idle_message_reads_as_decided(team):
    _record(team, _tags("2027-01-25"))
    alert, = _due(team, _server())
    assert (alert.notice.kind, alert.destination.channel_id, alert.notice.creator_discord_id) == (IDLE, TEAM_CHANNEL, DISCORD)
    assert alert.notice.link_button == "운영 화면에서 정리하기"
    assert alert.notice.text == "\n".join([
        "### 💤 4일째 쓰지 않은 서버가 있습니다",
        "**사용 범위:** 교육기관 A · 3기 2팀",
        "**클라우드:** AWS 실습 계정(끝 1234) · 서울 리전",
        "**대상:** EC2 서버 `i-1`",
        "**표시 이름:** `실습-웹-01`",
        "**마지막으로 쓴 날:** 1월 4일(월) · **만료일:** 1월 25일(월)",
        f"**만든 사람:** <@{DISCORD}> · **할 수 있는 일:** 중지 / 삭제",
        "",
        "서버가 계속 켜져 비용이 듭니다. 지금 쓰지 않으면 중지하고, 다 썼으면 삭제를 요청해 주세요.",
        "답이 없어도 중지하거나 지우지 않습니다.",
        "중지와 삭제 요청은 팀원 누구나 할 수 있습니다."])


@pytest.mark.parametrize("server", [
    _server(2), _server(state="stopped"), _server(keep="true"), _server(env="prod"), _server(None, age_days=0),
    _server(server_id="i-unregistered"),
])
def test_servers_that_are_not_alerted(team, server):
    _record(team, _tags("2027-01-25"))
    assert _due(team, server) == ()


def test_three_days_is_enough(team):
    _record(team, _tags("2027-01-25"))
    assert [a.notice.kind for a in _due(team, _server(3))] == [IDLE]


def test_an_expired_server_gets_no_idle_message(team):
    _record(team, _tags("2027-01-07"))
    assert _due(team, _server()) == ()


def test_another_team_does_not_get_it(team):
    _record(team, _tags("2027-01-25"))
    with team.transaction() as tx:
        tx.execute("UPDATE teams SET team_channel_id = ? WHERE team_id = ?", ("323456789012345678", "t2"))
    assert _due(team, _server(), team="t2") == ()


def test_no_team_channel_is_not_silent(seeded):  # noqa: F811
    _record(seeded, _tags("2027-01-25"))
    with pytest.raises(NoAlertChannel):
        _due(seeded, _server())


def test_a_server_without_activity_records_is_reported_as_unchecked(team):
    _record(team, _tags("2027-01-25"))
    alert, = _due(team, _server(None))
    assert (alert.notice.kind, alert.notice.link_button) == (UNKNOWN_ACTIVITY, "운영 화면 열기")
    assert "**확인한 때:** 1월 8일(금) 오전 11시 · **만료일:** 1월 25일(월)" in alert.notice.text


def test_it_comes_again_after_seven_days(team):
    _record(team, _tags("2027-01-25"))
    first, = _due(team, _server())
    _finish(team, first, DeliveryState.DELIVERED)
    assert _due(team, _server(), now=NOW + timedelta(days=6)) == ()
    again, = _due(team, _server(), now=NOW + timedelta(days=7))
    assert again.notice.notice_id != first.notice.notice_id


def test_an_unsettled_message_is_looked_up_instead_of_sent_again(team):
    _record(team, _tags("2027-01-25"))
    first, = _due(team, _server())
    _finish(team, first, DeliveryState.NEEDS_CHECK)
    found, = _due(team, _server(), now=NOW + timedelta(days=1))
    assert found.look_only and found.notice.notice_id == first.notice.notice_id


def test_a_failed_message_is_tried_again(team):
    _record(team, _tags("2027-01-25"))
    first, = _due(team, _server())
    _finish(team, first, DeliveryState.FAILED)
    again, = _due(team, _server(), now=NOW + timedelta(minutes=5))
    assert again.notice.notice_id == first.notice.notice_id and not again.look_only


class _Cloud:
    """통신량(날마다 MB)과 접속 기록을 돌려주는 가짜. `days[0]`이 가장 최근 하루다."""

    def __init__(self, days=(0,) * 14, accessed_ago=None, fail=False, empty=None):
        self.days, self.accessed_ago, self.fail, self.empty = days, accessed_ago, fail, empty

    def get_metric_statistics(self, *, MetricName, **_):
        if self.fail:
            raise RuntimeError("AccessDenied")
        if MetricName == self.empty:
            return {"Datapoints": []}
        share = 0.5 * 1024 * 1024                        # 받은 것과 보낸 것에 절반씩
        return {"Datapoints": [{"Timestamp": NOW - timedelta(days=i + 1), "Sum": mb * share} for i, mb in enumerate(self.days)]}

    def access_events(self, resource_id, since):
        return [] if self.accessed_ago is None else [Event(NOW - timedelta(days=self.accessed_ago), "StartSession", resource_id, "minji")]


@pytest.mark.parametrize("days,accessed_ago,used_days_ago", [
    ((0,) * 14, None, 10),                  # 셋 다 조용하면 CPU가 마지막이다
    ((4,) * 14, None, 10),                  # 하루 5MB 미만은 쓴 것이 아니다
    ((0, 40) + (0,) * 12, None, 1),         # 어제의 통신
    ((0,) * 14, 2, 2),                      # 이틀 전 접속
])
def test_the_latest_of_the_three_signals_is_when_it_was_used(days, accessed_ago, used_days_ago):
    cloud = _Cloud(days, accessed_ago)
    assert last_used(cloud, cloud, [_server(10)], NOW) == {"i-1": NOW - timedelta(days=used_days_ago)}


@pytest.mark.parametrize("cloud", [_Cloud(fail=True), _Cloud(days=()), _Cloud(days=(0, 0)),
                                   _Cloud(empty="NetworkIn"), _Cloud(empty="NetworkOut")])
def test_what_cannot_be_read_is_not_called_idle(cloud):
    assert last_used(cloud, cloud, [_server(10)], NOW) == {"i-1": None}


def test_records_missing_on_different_days_are_not_summed():
    class Gappy(_Cloud):
        def get_metric_statistics(self, *, MetricName, **_):
            missing = {"NetworkIn": 1, "NetworkOut": 2}[MetricName]      # 둘 다 세 개지만 같은 날이 아니다
            return {"Datapoints": [{"Timestamp": NOW - timedelta(days=i), "Sum": 0.0} for i in range(4) if i != missing]}

    cloud = Gappy()
    assert last_used(cloud, cloud, [_server(10)], NOW) == {"i-1": None}


def test_a_server_started_less_than_three_days_ago_is_not_read():
    cloud = _Cloud(fail=True)
    assert last_used(cloud, cloud, [_server(10, age_days=2)], NOW) == {"i-1": NOW - timedelta(days=2)}


def test_unread_network_or_access_is_reported_as_unchecked(team):
    _record(team, _tags("2027-01-25"))
    alert, = idle_alerts(team, "t1", [_server(10)], {"i-1": None}, cloud_account_id="acc", location="ap-northeast-2", now=NOW, public_url=URL)
    assert alert.notice.kind == UNKNOWN_ACTIVITY
    assert "**이유:** CPU·통신량·접속 기록 가운데 읽지 못한 것이 있음" in alert.notice.text
