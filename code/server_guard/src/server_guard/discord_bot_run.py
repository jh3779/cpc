"""늘 켜 두는 봇의 실행 프로그램. 지금은 시작할 때 봇 계정과 채널 권한을 확인하고 1분마다 「살아 있음」을 보고한다.

웹 서버 주소와 봇 자격을 둘 다 비우면 보고하지 않고 확인만 한다(웹 서버에 공용 DB가 없어 봇 창구가 붙지 않을 때). 하나만 있으면 시작하지 않는다.

알림은 보내지 않는다. DB와 클라우드에는 닿지 않고 웹 서버의 봇 창구만 부른다.

    PYTHONPATH=src python -m server_guard.discord_bot_run
"""
from __future__ import annotations

import logging
import os
import signal
import sys
import threading
import urllib.parse
from collections.abc import Mapping
from typing import Any

from .discord_channel import Transport, TransportError, UrllibTransport
from .discord_repo_watch import BearerTransport

ENV_DISCORD_TOKEN = "CPC_DISCORD_BOT_TOKEN"
ENV_API_TOKEN = "CPC_BOT_API_TOKEN"
ENV_SERVICE_URL = "CPC_BOT_SERVICE_URL"          # https://<도메인>/api
ENV_TEAM_CHANNEL = "CPC_BOT_TEAM_CHANNEL"
ENV_APPROVER_CHANNEL = "CPC_BOT_APPROVER_CHANNEL"
REQUIRED = (ENV_DISCORD_TOKEN, ENV_TEAM_CHANNEL, ENV_APPROVER_CHANNEL)
SERVICE = (ENV_API_TOKEN, ENV_SERVICE_URL)              # 둘 다 있거나 둘 다 없어야 한다
HEARTBEAT_SECONDS = 60

ADMINISTRATOR, VIEW_CHANNEL, SEND_MESSAGES, READ_HISTORY = 1 << 3, 1 << 10, 1 << 11, 1 << 16
NEEDED = {"채널 보기": VIEW_CHANNEL, "메시지 보내기": SEND_MESSAGES, "메시지 기록 보기": READ_HISTORY}

_log = logging.getLogger("cpc-bot")


class ServiceTransport(BearerTransport):
    """웹 서버는 POST에 같은 출처의 Origin을 요구한다."""

    def build(self, method: str, path: str, body: Any = None,
              query: Mapping[str, Any] | None = None) -> tuple[str, dict[str, str], bytes | None]:
        url, headers, data = super().build(method, path, body, query)
        parts = urllib.parse.urlsplit(self.base_url)
        headers["Origin"] = f"{parts.scheme}://{parts.netloc}"
        return url, headers, data


class CheckFailed(Exception):
    """시작할 때 확인에 실패했다. 문구에 토큰이나 채널 ID를 싣지 않는다."""


def _get(discord: Transport, path: str, what: str) -> Any:
    status, body = discord.request("GET", path)
    if status != 200 or body is None:
        raise CheckFailed(f"{what}을(를) 읽지 못했습니다(HTTP {status})")
    return body


def permissions(channel: Mapping[str, Any], roles: list[Mapping[str, Any]], member_roles: list[str], user_id: str) -> int:
    """Discord의 채널 권한 계산: 역할 권한을 합친 뒤 @everyone, 역할, 본인 순서로 채널 설정을 덮는다."""
    guild_id = channel["guild_id"]
    base = 0
    for role in roles:
        if role["id"] == guild_id or role["id"] in member_roles:
            base |= int(role["permissions"])
    if base & ADMINISTRATOR:
        return ~0
    overwrites = {item["id"]: (int(item["allow"]), int(item["deny"])) for item in channel.get("permission_overwrites", [])}
    for ids in ((guild_id,), tuple(member_roles), (user_id,)):
        allow = deny = 0
        for key in ids:
            allowed, denied = overwrites.get(key, (0, 0))
            allow, deny = allow | allowed, deny | denied
        base = (base & ~deny) | allow
    return base


def check_channels(discord: Transport, channels: Mapping[str, str]) -> None:
    """`channels`는 이름 → 채널 ID. 하나라도 권한이 모자라면 `CheckFailed`."""
    user_id = _get(discord, "/users/@me", "봇 계정")["id"]
    for name, channel_id in channels.items():
        channel = _get(discord, f"/channels/{channel_id}", name)
        guild = channel["guild_id"]
        roles = _get(discord, f"/guilds/{guild}/roles", "서버 역할")
        member = _get(discord, f"/guilds/{guild}/members/{user_id}", "봇의 서버 가입 정보")
        granted = permissions(channel, roles, member.get("roles", []), user_id)
        missing = [label for label, bit in NEEDED.items() if not granted & bit]
        if missing:
            raise CheckFailed(f"{name}에 권한이 없습니다: {', '.join(missing)}")


def beat(service: Transport) -> bool:
    try:
        status, _ = service.request("POST", "/bot/heartbeat", body={})
    except TransportError as error:
        _log.warning("살아 있음을 보고하지 못했습니다: %s", error)
        return False
    if status != 200:
        _log.warning("살아 있음 보고가 거절됐습니다(HTTP %s)", status)
        return False
    return True


def run(service: Transport, stop: threading.Event, *, interval: float = HEARTBEAT_SECONDS) -> None:
    """멈추라고 할 때까지 보고한다. 보고에 실패해도 계속한다."""
    was = None
    while not stop.is_set():
        ok = beat(service)
        if ok and was is not True:
            _log.info("웹 서버에 살아 있음을 보고합니다")
        was = ok
        stop.wait(interval)


def main(env: Mapping[str, str] = os.environ) -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    missing = [name for name in REQUIRED if not env.get(name, "").strip()]
    unset = [name for name in SERVICE if not env.get(name, "").strip()]
    if len(unset) == 1:
        missing += unset
    if missing:
        _log.error("설정이 없습니다: %s", ", ".join(missing))
        return 2
    try:
        service = None if unset else ServiceTransport(ENV_API_TOKEN, env[ENV_SERVICE_URL].strip())
        check_channels(UrllibTransport(ENV_DISCORD_TOKEN),
                       {"팀 채널": env[ENV_TEAM_CHANNEL].strip(), "승인자 채널": env[ENV_APPROVER_CHANNEL].strip()})
    except (CheckFailed, TransportError, ValueError) as error:
        _log.error("시작하지 못했습니다: %s", error)
        return 1
    _log.info("봇 계정과 채널 권한을 확인했습니다")
    stop = threading.Event()
    for number in (signal.SIGTERM, signal.SIGINT):
        signal.signal(number, lambda *_: stop.set())
    if service is None:
        _log.info("웹 서버 설정이 없어 「살아 있음」을 보고하지 않습니다")
        stop.wait()
    else:
        run(service, stop)
    _log.info("멈춥니다")
    return 0


if __name__ == "__main__":
    sys.exit(main())
