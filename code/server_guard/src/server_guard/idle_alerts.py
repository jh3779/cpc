"""읽어 온 서버 목록에서 지금 보낼 방치 알림과 「쓰고 있는지 확인하지 못함」 알림을 고르고 글을 만든다. 클라우드를 읽지도 바꾸지도 않는다.

방치는 마지막으로 쓴 때(`idle_activity.last_used`, CPU·통신량·접속 기록)가 3일(`discord_watchdog.IDLE_FOR`) 넘게 지난 켜진 서버다. 답이 없으면 7일마다 다시 보내고,
만료일이 지난 서버에는 방치 알림을 보내지 않는다. 활동 기록이 없는 켜진 서버는 만든 지 하루가 지났을 때만 확인하지 못했다고 알린다.
아직 서비스에 연결하지 않았다.
[알려진 한계] 「○일째 확인하지 못함」으로 바꿔 적는 글은 처음 확인하지 못한 때를 적어 둘 칸이 없어 만들지 않았다. 7일마다 같은 글을
보낸다. 「중지」·「삭제」를 누르는 운영 화면과 「14일 뒤 다시 묻기」 버튼은 아직 없다.
"""
from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping, Sequence
from datetime import date, datetime, timedelta

from .alert_text import (SERVER_ICON, CLEANUP_BUTTON, UNKNOWN, REGIONS, CLOUDS, ANY_CLOUD, person_of, person_text, short_day, weekday, plain, ops_link)
from .db import Database
from .discord_delivery_shared import alert_key
from .discord_notifications import DeliveryState, Destination, ExpiryNotice, resource_ref
from .discord_responses_shared import tag_day_of
from .discord_watchdog import IDLE_FOR
from .expiry_alerts import DueAlert, NoAlertChannel
from .expiry_day import KST, expiry_day
from .model import Instance

IDLE, UNKNOWN_ACTIVITY = "idle", "idle_unknown"
AGAIN_AFTER_DAYS = 7
UNKNOWN_AFTER = timedelta(days=1)                    # 막 만든 서버는 활동 기록이 아직 없다. 임시값이다
_OPEN_BUTTON = "운영 화면 열기"


def idle_alerts(database: Database, team_id: str, servers: Sequence[Instance], used: Mapping[str, datetime | None], *, cloud_account_id: str, location: str,
                now: datetime, public_url: str, server_icon: str | None = None) -> tuple[DueAlert, ...]:
    """이 팀의 팀 채널에 지금 보낼 알림. `servers`는 이 계정·위치에서 방금 읽은 서버 목록이고 `used`는 `last_used`의 결과다.

    등록되지 않은 자원과 다른 팀의 자원은 건너뛴다. 팀 채널이 없으면 `NoAlertChannel`을 낸다. 보냈는지 모르는 앞 알림이 있으면
    새로 보내지 않고 채널에서 찾아보는 알림(`look_only`)만 낸다.
    """
    if server_icon is not None and not SERVER_ICON.fullmatch(server_icon):
        raise ValueError("서버 그림은 <:이름:번호> 모양이어야 합니다")
    today = expiry_day(now)
    with database.transaction() as tx:
        team = tx.one("SELECT t.team_channel_id, t.name AS team_name, c.name AS course_name, i.name AS institution_name, i.mode "
                      "FROM teams t JOIN institutions i ON i.institution_id = t.institution_id "
                      "LEFT JOIN courses c ON c.course_id = t.course_id WHERE t.team_id = ?", (team_id,))
        if not team or not team["team_channel_id"]:
            raise NoAlertChannel(())
        destination = Destination(team["team_channel_id"])
        alerts = []
        for server in sorted(servers, key=lambda one: one.id):
            if server.state != "running" or server.tags.get("env") != "test":
                continue
            last = used.get(server.id)
            unread = server.id in used and last is None        # 통신량이나 접속 기록을 읽지 못했다
            if last is not None and now - last >= IDLE_FOR and server.tags.get("keep") != "true":
                kind = IDLE
            elif (server.last_activity_at is None or unread) and now - server.created_at >= UNKNOWN_AFTER:
                kind = UNKNOWN_ACTIVITY
            else:
                continue
            row = tx.one("SELECT r.*, u.link_version, a.provider, a.account_ref FROM resources r "
                         "JOIN plan_owners p ON p.plan_id = r.plan_id JOIN cloud_accounts a ON a.cloud_account_id = r.cloud_account_id "
                         "LEFT JOIN users u ON u.github_id = r.responsible_github_id WHERE p.team_id = ? AND r.cloud_account_id = ? "
                         "AND r.location = ? AND r.resource_type = 'instance' AND r.resource_id = ?",
                         (team_id, cloud_account_id, location, server.id))
            if row is None:
                continue
            expires = tag_day_of(datetime.fromisoformat(row["expires_at"])) if row["expires_at"] else None
            if kind == IDLE and expires is not None and expires < today:
                continue                                 # 만료 알림과 겹친다
            number, seq = row["resource_no"], row["responsibility_seq"]
            unsettled, quiet = _sent_before(tx, team_id, number, kind, now)
            alerts += unsettled
            if quiet:
                continue
            key = alert_key(resource_ref(number), kind, today.isoformat(), seq, destination.key)
            creator = person_of(tx, row["responsible_github_id"])
            text = _text(kind, row, team, server, used.get(server.id), creator, expires, now, server_icon)
            prefix = "idle-" if kind == IDLE else "watch-"
            alerts.append(DueAlert(
                ExpiryNotice(prefix + hashlib.sha256(key.encode()).hexdigest()[:16], resource_ref(number), kind, today, seq, text,
                             ops_link(row, public_url), creator_discord_id=creator.discord[0] if creator.discord else None,
                             also_mention=creator.discord[1:], link_button=CLEANUP_BUTTON if kind == IDLE else _OPEN_BUTTON),
                destination, team_id, number, row["response_gen"], row["link_version"]))
        return tuple(alerts)


def _sent_before(tx, team_id: str, number: int, kind: str, now: datetime) -> tuple[list[DueAlert], bool]:
    """(채널에서 찾아볼 알림, 새 알림을 참아야 하는가). 7일 안에 전달했거나, 결과를 모르거나, 다시 보낼 때가 아니면 참는다."""
    found, quiet = [], False
    for row in tx.all("SELECT * FROM bot_deliveries WHERE resource_no = ? AND kind = ? ORDER BY alert_id", (number, kind)):
        waiting = datetime.fromisoformat(row["available_at"]) > now
        if row["state"] == DeliveryState.DELIVERED or row["escalated_at"]:
            done = datetime.fromisoformat(row["sent_at"] or row["escalated_at"])
            quiet = quiet or (expiry_day(now) - expiry_day(done)).days < AGAIN_AFTER_DAYS
        elif row["state"] == DeliveryState.FAILED:
            quiet = quiet or waiting
        else:
            quiet = True
            if not waiting:
                resource, _, day, seq, _ = json.loads(row["alert_key"])
                found.append(DueAlert(
                    ExpiryNotice(row["alert_id"].split("\n")[0], resource, kind, date.fromisoformat(day), seq, "", ""),
                    Destination(row["channel_id"]), team_id, number, row["response_gen"], row["link_version"], look_only=True))
    return found, quiet


def _text(kind: str, row, team, server: Instance, used: datetime | None, creator, expires: date | None, now: datetime, icon: str | None) -> str:
    cloud = CLOUDS.get(row["provider"], ANY_CLOUD)
    personal = team["mode"] == "personal"
    names = [team["team_name"]] if personal else [team["institution_name"], " ".join(n for n in (team["course_name"], team["team_name"]) if n)]
    scope = " · ".join(shown for name in names if name and (shown := plain(name))) or UNKNOWN
    account = f"{cloud.where} {'' if personal else '실습 '}{cloud.account}" + (f"(끝 {row['account_ref'][-4:]})" if row["account_ref"] else "")
    shown_name = plain(server.tags.get("Name", "")).replace("\\", "").replace("`", "")
    expiry = f"{short_day(expires)}({weekday(expires)})" if expires else UNKNOWN
    head = [f"**사용 범위:** {scope}", f"**클라우드:** {account} · {REGIONS.get(row['location'], row['location'])} 리전",
            f"{icon + ' ' if icon else ''}**대상:** {cloud.prefix.get('instance', '')}서버 `{row['resource_id']}`",
            *([f"**표시 이름:** `{shown_name}`"] if shown_name else [])]
    if kind == IDLE:
        last = expiry_day(used)
        days = (now - used).days
        return "\n".join([
            f"### 💤 {days}일째 쓰지 않은 서버가 있습니다", *head,
            f"**마지막으로 쓴 날:** {short_day(last)}({weekday(last)}) · **만료일:** {expiry}",
            f"**만든 사람:** {person_text(creator)} · **할 수 있는 일:** 중지 / 삭제", "",
            "서버가 계속 켜져 비용이 듭니다. 지금 쓰지 않으면 중지하고, 다 썼으면 삭제를 요청해 주세요.",
            "답이 없어도 중지하거나 지우지 않습니다.", "중지와 삭제 요청은 팀원 누구나 할 수 있습니다."])
    checked = now.astimezone(KST)
    half = "오전" if checked.hour < 12 else "오후"
    clock = f"{half} {(checked.hour - 1) % 12 + 1}시" + (f" {checked.minute}분" if checked.minute else "")
    return "\n".join([
        "### ❓ 서버를 쓰고 있는지 확인하지 못했습니다", *head,
        "**이유:** " + ("CPU 사용 기록이 없거나 읽을 권한이 없음" if server.last_activity_at is None
                      else "CPU·통신량·접속 기록 가운데 읽지 못한 것이 있음"),
        f"**확인한 때:** {short_day(checked.date())}({weekday(checked.date())}) {clock} · **만료일:** {expiry}",
        f"**만든 사람:** {person_text(creator)}", "",
        "이 서버를 지금 쓰고 있는지 확인해 주세요. 쓰지 않으면 운영 화면에서 중지할 수 있습니다.",
        "기록을 읽을 때까지 「오래 쓰지 않은 서버」 알림은 오지 않습니다. 만료 알림은 그대로 옵니다.",
        "이 문제 때문에 CPC가 서버를 중지하거나 지우지는 않습니다."])


__all__ = ["IDLE", "UNKNOWN_ACTIVITY", "idle_alerts"]
