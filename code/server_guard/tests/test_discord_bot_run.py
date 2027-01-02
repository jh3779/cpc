"""봇 실행 프로그램: 가짜 Discord와 가짜 창구만 쓴다."""
from __future__ import annotations

import threading

import pytest

from server_guard import discord_bot_run as run
from server_guard.discord_channel import TransportError

GUILD, BOT, ROLE = "100000000000000001", "200000000000000002", "300000000000000003"
TEAM, APPROVER = "400000000000000004", "500000000000000005"
ALL = run.VIEW_CHANNEL | run.SEND_MESSAGES | run.READ_HISTORY
CHANNELS = {"팀 채널": TEAM, "승인자 채널": APPROVER}


class Discord:
    def __init__(self, everyone=0, role=ALL, overwrites=()):
        self.everyone, self.role, self.overwrites, self.asked = everyone, role, list(overwrites), []

    def request(self, method, path, *, body=None, query=None):
        assert method == "GET"                       # 확인은 읽기만 한다
        self.asked.append(path)
        if path == "/users/@me":
            return 200, {"id": BOT}
        if path.startswith("/channels/"):
            return 200, {"guild_id": GUILD, "permission_overwrites": self.overwrites}
        if path.endswith("/roles"):
            return 200, [{"id": GUILD, "permissions": str(self.everyone)}, {"id": ROLE, "permissions": str(self.role)}]
        return 200, {"roles": [ROLE]}


def test_the_channels_pass_with_the_three_permissions():
    run.check_channels(Discord(), CHANNELS)


def overwrite(target, allow=0, deny=0):
    return {"id": target, "allow": str(allow), "deny": str(deny)}


@pytest.mark.parametrize("overwrites", [
    [overwrite(GUILD, deny=run.VIEW_CHANNEL)],                                     # 비공개 채널에 봇을 넣지 않음
    [overwrite(ROLE, deny=run.SEND_MESSAGES)],
    [overwrite(BOT, deny=run.READ_HISTORY)],
])
def test_a_missing_permission_stops_the_start(overwrites):
    with pytest.raises(run.CheckFailed):
        run.check_channels(Discord(overwrites=overwrites), CHANNELS)


def test_a_private_channel_that_allows_the_bot_passes():
    discord = Discord(overwrites=[overwrite(GUILD, deny=run.VIEW_CHANNEL), overwrite(BOT, allow=run.VIEW_CHANNEL)])
    run.check_channels(discord, CHANNELS)


def test_a_refused_read_does_not_leak_the_channel_id():
    class Refused(Discord):
        def request(self, method, path, *, body=None, query=None):
            if path.startswith("/channels/"):
                return 403, None
            return super().request(method, path, body=body, query=query)

    with pytest.raises(run.CheckFailed) as error:
        run.check_channels(Refused(), CHANNELS)
    assert TEAM not in str(error.value) and "403" in str(error.value)


def test_it_keeps_reporting_after_a_failure_and_stops_when_asked():
    stop, answers = threading.Event(), [TransportError("down"), (401, None), (200, {"status": "recorded"})]
    calls = []

    class Service:
        def request(self, method, path, *, body=None, query=None):
            calls.append((method, path))
            answer = answers.pop(0)
            if not answers:
                stop.set()
            if isinstance(answer, Exception):
                raise answer
            return answer

    run.run(Service(), stop, interval=0)
    assert calls == [("POST", "/bot/heartbeat")] * 3


def test_the_service_request_carries_the_origin_and_the_bot_credential(monkeypatch):
    monkeypatch.setenv(run.ENV_API_TOKEN, "secret-value")
    url, headers, data = run.ServiceTransport(run.ENV_API_TOKEN, "https://cpc.example.com/api").build(
        "POST", "/bot/heartbeat", body={})
    assert url == "https://cpc.example.com/api/bot/heartbeat" and headers["Origin"] == "https://cpc.example.com"
    assert headers["Authorization"] == "Bearer secret-value" and data == b"{}"


def test_missing_settings_end_without_any_call(caplog):
    assert run.main({}) == 2
    assert run.ENV_DISCORD_TOKEN in caplog.text


BASE = {run.ENV_DISCORD_TOKEN: "x", run.ENV_TEAM_CHANNEL: TEAM, run.ENV_APPROVER_CHANNEL: APPROVER}


@pytest.mark.parametrize("name", [run.ENV_API_TOKEN, run.ENV_SERVICE_URL])
def test_only_one_of_the_web_settings_is_a_mistake(name, caplog):
    assert run.main({**BASE, name: "https://cpc.example.com/api"}) == 2


def test_without_web_settings_it_only_checks_and_waits(monkeypatch):
    stop, checked = threading.Event(), []
    stop.set()
    monkeypatch.setattr(run, "check_channels", lambda discord, channels: checked.append(channels))
    monkeypatch.setattr(run.signal, "signal", lambda *_: None)
    monkeypatch.setattr(run.threading, "Event", lambda: stop)
    monkeypatch.setattr(run, "beat", lambda service: pytest.fail("보고하면 안 된다"))
    assert run.main(BASE) == 0 and checked == [CHANNELS]
