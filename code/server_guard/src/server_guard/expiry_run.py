"""만료일을 읽고 만료 알림을 보내는 한 차례. 부르는 쪽이 몇 분마다 `run_expiry`를 부르고, 돌려받은 `RunState`를 다음에 넘긴다.

- 그날 AWS는 오전 10시(KST) 뒤 첫 차례에 읽고 바로 보낸다. 10시 뒤에는 시간 제한이 없다.
- 읽지 못한 것이 있으면 한 시간마다 그 계정만 다시 읽는다. 만료 하루 전부터는 DB의 만료일로 한 번 알린다(`due_alerts`의 `unreadable`).
- 10시 전에는 새로 읽지 않는다. 전날 읽어 확인했지만 보내지 못한 알림만 기다리지 않고 보낸다.
- 한 팀이나 알림 한 건이 실패해도 나머지는 계속 보낸다.

기본은 꺼져 있다. 부르는 코드가 없다. `RunState`는 메모리에만 있어, 다시 시작하면 다음 10시까지 새로 알리지 않는다(10시 뒤면 바로 읽는다).
"""
from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from typing import Any

from .audit import AuditLog
from .db import Database
from .discord_notifications import NotificationDelivery, TransportError
from .expiry_alerts import DueAlert, NoAlertChannel, WatchAlert, due_alerts, due_watches
from .expiry_daily_read import DailyRead, default_cloud, read_accounts
from .expiry_day import KST, expiry_day
from .org_aws import AwsSession

READ_HOUR = 10
REREAD_AFTER = timedelta(hours=1)

_log = logging.getLogger(__name__)


@dataclass(frozen=True)
class RunState:
    day: date               # 읽은 날(KST)
    read: DailyRead
    read_at: datetime


def run_expiry(database: Database, *, sts: Any, audit: AuditLog, delivery: NotificationDelivery, now: Callable[[], datetime],
               public_url: str, state: RunState | None = None, channel_found: Callable[[str], bool] = lambda channel: True,
               server_icon: str | None = None, cloud_factory: Callable[[AwsSession], Any] = default_cloud) -> RunState | None:
    at = now()
    today = expiry_day(at)
    carried_from = None
    if at.astimezone(KST).hour >= READ_HOUR:
        fresh = state is None or state.day != today
        if fresh or (not state.read.complete and at - state.read_at >= REREAD_AFTER):
            read = read_accounts(database, sts=sts, audit=audit, now=now, previous=None if fresh else state.read,
                                 cloud_factory=cloud_factory)
            state = RunState(today, read, now())
    elif state is None or state.day != today - timedelta(days=1):
        return state
    else:
        carried_from = datetime.combine(state.day, time(23, 59), KST)

    for team_id, approver_channel in _teams(database):
        try:
            found = approver_channel is None or _found(channel_found, approver_channel)

            def select(moment: datetime) -> tuple[DueAlert, ...]:
                try:
                    return due_alerts(database, team_id, now=moment, public_url=public_url, leave_out=state.read.leave_out,
                                      keep_tagged=state.read.keep_tagged, approver_channel_found=found, server_icon=server_icon,
                                      unreadable=state.read.unreadable)
                except NoAlertChannel as error:
                    _log.warning("알림을 보낼 채널이 없는 팀이 있다")
                    return error.unsettled

            alerts = select(at)
            if carried_from is not None:
                # 어제도 보낼 대상이던 알림만 남긴다. 날짜가 바뀌어 새로 생긴 알림은 10시에 읽은 뒤에 보낸다
                carried = {(alert.resource_no, alert.notice.kind) for alert in select(carried_from)}
                alerts = tuple(alert for alert in alerts if alert.look_only or (alert.resource_no, alert.notice.kind) in carried)
        except Exception as error:
            _log.warning("팀의 만료 알림을 고르지 못했다: %s", type(error).__name__)
            continue
        for alert in alerts:
            _send(delivery, alert)
    try:                    # 10시 전에는 어제까지 알렸어야 할 것만 다시 보낸다
        watches = due_watches(database, (*state.read.accounts, *state.read.failed), now=carried_from or at, checked=state.read_at,
                              public_url=public_url)
    except Exception as error:
        _log.warning("못 읽은 종류의 알림을 고르지 못했다: %s", type(error).__name__)
        return state
    for watch in watches:
        _send_watch(delivery, watch)
    return state


def _send_watch(delivery: NotificationDelivery, watch: WatchAlert) -> None:
    try:
        delivery.deliver(watch.notice, watch.destination, team_id=watch.team_id)
    except Exception as error:
        _log.warning("못 읽은 종류의 알림 한 건을 보내지 못했다: %s", type(error).__name__)


def _teams(database: Database) -> list[tuple[str, str | None]]:
    with database.transaction() as tx:
        return [(row["team_id"], row["approver_channel_id"])
                for row in tx.all("SELECT team_id, approver_channel_id FROM teams ORDER BY team_id")]


def _found(channel_found: Callable[[str], bool], channel: str) -> bool:
    try:
        return channel_found(channel)
    except TransportError:          # 확인하지 못한 것은 없는 것이 아니다. 팀 채널로 옮겨 보내지 않는다
        return True


def _send(delivery: NotificationDelivery, alert: DueAlert) -> None:
    try:
        delivery.deliver(alert.notice, alert.destination, look_only=alert.look_only, team_id=alert.team_id,
                         resource_no=alert.resource_no, link_version=alert.link_version, response_gen=alert.response_gen)
    except Exception as error:
        _log.warning("만료 알림 한 건을 보내지 못했다: %s", type(error).__name__)


__all__ = ["READ_HOUR", "REREAD_AFTER", "RunState", "run_expiry"]
