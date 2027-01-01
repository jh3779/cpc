"""공용 DB에 적힌 만료일로 지금 보낼 만료 알림을 고르고 글을 만든다. 알림 대기 표 없이 부를 때마다 계산하고, DB만 읽는다.

봇이 한 시간마다 팀별로 묻는 것의 답이다. 밤이나 새벽에도 내준다. 만료일은 `expiry_sweep`이 적는다.
같은 알림을 한 번만 보내는 일은 전달 기록(`bot_deliveries`)의 알림 키가 맡는다. 아직 서비스와 봇 창구에 연결하지 않았다.
보내는 때는 만료 2일 전, 당일, 1·2·3일 뒤, 그 뒤 7일마다다. 만료 당일에 알리지 못했으면 며칠이 지났든 늦게라도 한 번 보낸다. 사람에게
알리는 용도이고, 늦은 알림만 있는 만료일은 무응답 자동 삭제를 보류한다(모듈 지도 설계안 5단계 ⑩). 2일 전에 알리지 못했으면 1일 전에
보낸다. 만료 뒤 알림을 놓쳤으면 보낼 수 있게 되는 대로, 놓친 것 가운데 마지막 하나만 보낸다. 글의 날 수는 늘 보내는 날 기준이다.
보냈는지 모르는 알림은 채널에서 먼저 찾는다. 날짜나 받는 곳이 바뀌어 다시 보내지 않을 것도 찾아서 결과를 적는다(`look_only`).
서버·디스크·스냅샷만 알린다. DB·DB 스냅샷·IAM 역할은 글을 정하지 않아 뺐고, 매일 보내는 연결을 켜기 전에 정해야 한다.
[알려진 한계] 계획이나 팀을 모르는 자원은 보낼 채널이 없어 알림이 나가지 않는다(`Sweep.without_team`으로만 알 수 있다). 버튼이 여는
`/ops` 화면이 아직 없다. 화면이 열리기 전에는 보내는 연결을 켜지 않는다.
"""
from __future__ import annotations

import hashlib
import json
import logging
import re
from collections.abc import Collection
from dataclasses import dataclass, replace
from datetime import date, datetime
from urllib.parse import urlencode

from .db import Database
from .discord_delivery_shared import alert_key
from .discord_channel import MAX_CONTENT
from .discord_notifications import DeliveryRecord, DeliveryState, Destination, ExpiryNotice, NotificationDelivery, resource_ref
from .discord_responses_shared import SharedResponseStore, tag_day_of
from .expiry_day import KST, expiry_day
from .permit import PermitState

_LINK_PLAN = re.compile(r"[A-Za-z0-9_-][A-Za-z0-9._-]{0,99}")     # 운영 화면이 받는 계획 ID(`api._OPS_PLAN_ID`)
_ICON = re.compile(r"<a?:[A-Za-z0-9_]{2,32}:[0-9]{15,20}>")       # Discord에 등록한 그림을 글에 넣는 모양
_BUTTON = "대시보드에서 정리하기"
_WATCH_BUTTON = "운영 화면 열기"
_log = logging.getLogger(__name__)
# 못 읽었다고 알릴 때의 종류 이름. 적는 차례이기도 하다
_UNREAD_NAMES = {"instance": "서버", "volume": "디스크", "snapshot": "스냅샷", "log_group": "로그 그룹", "role": "IAM 역할",
                 "function": "Lambda 함수", "db_instance": "DB"}
_WITH_FINAL = ("스냅샷", "로그 그룹", "IAM 역할")      # 「이」가 붙는 이름
_UNKNOWN = "확인하지 못함"
RECORDED_KIND = "expiry_record"      # AWS를 읽지 못해 DB의 만료일로 보내는 알림. 무응답 삭제의 근거가 아니다(근거는 `expiry_day`뿐)
_NAME_MAX = 60
_REGIONS = {"ap-northeast-2": "서울", "ap-southeast-2": "시드니", "asia-northeast3": "서울"}       # 없으면 리전 코드를 그대로 적는다


@dataclass(frozen=True)
class _Cloud:
    """클라우드마다 다른 이름. 처음에 연결한 클라우드(`cloud_accounts.provider`)로 고른다."""
    where: str
    account: str
    tags: tuple[str, str]                 # 자원에 붙이는 표시의 이름에 「이/가」, 「은/는」을 붙인 말
    prefix: dict[str, str]                # 자원 이름 앞에 붙는 말


_CLOUDS = {"aws": _Cloud("AWS", "계정", ("태그가", "태그는"), {"instance": "EC2 ", "volume": "EBS ", "snapshot": "EBS "}),
           "gcp": _Cloud("GCP", "프로젝트", ("라벨이", "라벨은"), {"instance": "Compute Engine ", "volume": "Compute Engine "})}
_ANY_CLOUD = _Cloud("클라우드", "계정", ("태그가", "태그는"), {})


@dataclass(frozen=True)
class _Kind:
    name: str
    object: str                           # 조사까지 붙인 이름. 「스냅샷」만 조사가 다르다
    if_kept: str
    choices: str
    cost: str
    finished: str                         # 만료일이 지난 글에서, 다 썼을 때 할 일
    rights: str


_KINDS = {
    "instance": _Kind("서버", "서버를", "서버라면", "연장 / 중지 / 삭제",
                      "서버가 남아 있는 동안 비용이 듭니다. 중지해 둬도 디스크 비용은 계속 듭니다.", "중지나 삭제를 요청해 주세요.",
                      "연장은 승인자만, 중지와 삭제 요청은 팀원 누구나 할 수 있습니다."),
    "volume": _Kind("디스크", "디스크를", "디스크라면", "연장 / 삭제", "디스크가 남아 있는 동안 비용이 듭니다.",
                    "삭제를 요청해 주세요.", "연장은 승인자만, 삭제 요청은 팀원 누구나 할 수 있습니다."),
    "snapshot": _Kind("스냅샷", "스냅샷을", "스냅샷이라면", "연장", "스냅샷이 남아 있는 동안 비용이 듭니다.", "",
                      "연장은 승인자만 할 수 있습니다."),
}


@dataclass(frozen=True)
class DueAlert:
    """지금 보낼 알림 하나와, 전달 기록에 함께 적을 값.

    `look_only`면 새로 보낼 알림이 아니다. 보냈는지 모르는 앞 알림을 채널에서 찾아 결과만 적는다. 글은 비어 있다.
    """
    notice: ExpiryNotice
    destination: Destination
    team_id: str
    resource_no: int
    response_gen: int
    link_version: int | None
    look_only: bool = False

    def deliver(self, delivery: NotificationDelivery) -> DeliveryRecord:
        return delivery.deliver(self.notice, self.destination, team_id=self.team_id, resource_no=self.resource_no,
                                response_gen=self.response_gen, link_version=self.link_version, look_only=self.look_only)


class NoAlertChannel(LookupError):
    """등록되지 않은 팀이거나 알림을 보낼 채널이 없다. `unsettled`는 그래도 앞서 보낸 채널에서 결과를 찾아볼 알림(`look_only`)이다."""

    def __init__(self, unsettled: tuple[DueAlert, ...]) -> None:
        super().__init__("등록되지 않은 팀이거나 알림을 보낼 채널이 없습니다")
        self.unsettled = unsettled


@dataclass(frozen=True)
class _Person:
    text: str                             # 멘션이나 GitHub 계정 이름
    discord: tuple[str, ...] = ()
    known: bool = True                    # 기록이 있는가


def due_alerts(database: Database, team_id: str, *, now: datetime, public_url: str, leave_out: Collection[int] = frozenset(),
               keep_tagged: Collection[int] = frozenset(), approver_channel_found: bool = True,
               server_icon: str | None = None, unreadable: Collection[int] = frozenset()) -> tuple[DueAlert, ...]:
    """이 팀에 지금 보낼 만료 알림. 이미 전달했거나 다른 실행기가 보내는 중인 것은 뺀다.

    `leave_out`과 `keep_tagged`는 마지막 `sweep_account`의 결과다(`Sweep.leave_out`, `Sweep.keep_tagged`). 태그는 DB에 없어 넘겨받는다. 읽지 못한
    자원도 `leave_out`에 있어, 다시 읽힐 때까지 알리지 않는다. 승인자 채널이 등록되지 않았거나, 부르는 쪽이 Discord에서 찾지 못해
    `approver_channel_found=False`로 부르면 팀 채널로 대신 보낸다(D-146 ⑨). 승인자 채널이 있는지는 부를 때마다 다시 보고, 새로 생겼으면
    같은 알림을 한 번 다시 보낸다. 팀 채널도 없으면 조용히 넘기지 않고 `NoAlertChannel`을 낸다. `server_icon`은 Discord에
    등록한 서버 그림이고 없으면 글만 보낸다. `unreadable`은 AWS를 읽지 못해 지금 태그를 모르는 자원이다(`DailyRead.unreadable`).
    만료 하루 전부터, 이번 만료일로 만료 알림이 간 적 없으면 DB의 만료일로 알린다(`RECORDED_KIND`, 만료일마다 한 번).
    """
    if server_icon is not None and not _ICON.fullmatch(server_icon):
        raise ValueError("서버 그림은 <:이름:번호> 모양이어야 합니다")
    today = expiry_day(now)
    with database.transaction() as tx:
        team = tx.one("SELECT t.approver_channel_id, t.team_channel_id, t.admin_enrollment_id, t.name AS team_name, c.name AS course_name, "
                      "i.name AS institution_name, i.mode FROM teams t JOIN institutions i ON i.institution_id = t.institution_id "
                      "LEFT JOIN courses c ON c.course_id = t.course_id WHERE t.team_id = ?", (team_id,))
        channel = team and team["approver_channel_id"] if approver_channel_found else None
        instead = not channel
        channel = channel or (team and team["team_channel_id"])
        if not channel:
            raise NoAlertChannel(tuple(_unsettled(tx, team_id, (), now)))
        destination = Destination(channel, stand_in=instead)
        approvers, admins = _approvers_and_admin(tx, team_id, team["admin_enrollment_id"]) if instead else ([], [])
        rows = tx.all("SELECT r.*, u.link_version, a.provider, a.account_ref FROM resources r JOIN plan_owners p ON p.plan_id = r.plan_id "
                      "JOIN cloud_accounts a ON a.cloud_account_id = r.cloud_account_id "
                      "LEFT JOIN users u ON u.github_id = r.responsible_github_id "
                      "WHERE p.team_id = ? AND r.expires_at IS NOT NULL ORDER BY r.expires_at, r.resource_no", (team_id,))
        alerts, keys = [], set()
        for row in rows:
            number = row["resource_no"]
            day = tag_day_of(datetime.fromisoformat(row["expires_at"]))
            left = (day - today).days
            recorded = number in unreadable
            if row["resource_type"] not in _KINDS or left > (1 if recorded else 2) or (number in leave_out and not recorded):
                continue
            if recorded and _told(tx, number, day):
                continue
            if SharedResponseStore._holding_permit(tx, number)[1] in (PermitState.CONFIRMED, PermitState.DELETING):
                continue                                 # 지우는 중이다
            if _posted_as_other_role_today(tx, number, destination, now):
                continue                                 # 같은 채널에 하루 두 번 보내지 않는다(D-146 ⑨). 다음 날 보낸다
            seq = row["responsibility_seq"]
            if left < 0 and _answered(tx, number, seq):
                continue
            kind = RECORDED_KIND if recorded else _kind_for(left)
            if left < 0 and not recorded:                # 당일 알림이 끝난 자원만 다음 알림으로 넘어간다
                _, progress, finished_on = _progress(tx, number, "expiry_day", day, seq, destination, now)
                if progress != "finished":
                    kind = "expiry_day"
                elif finished_on is not None and (finished_on - day).days >= _grace_days(-left):
                    continue                             # 당일 알림이 늦게 나갔다. 그날까지의 만료 뒤 알림은 따로 보내지 않는다
            key, progress, _ = _progress(tx, number, kind, day, seq, destination, now)
            if progress is not None:
                continue
            creator = _person(tx, row["responsible_github_id"])
            why = [] if recorded else _why_now(tx, number, kind, day, seq, destination, creator, late=left < 0 and kind == "expiry_day")
            alert_id = "expiry-" + hashlib.sha256(key.encode()).hexdigest()[:16]      # 알림 ID를 키로 만들어, 다시 계산해도 같은 ID다
            named = len(approvers)
            while True:
                notes = [f"> 승인자 채널을 찾을 수 없어 팀 채널로 보냅니다.\n> **승인자:** {_people(approvers[:named], len(approvers) - named)}"
                         f" · **관리자:** {_people(admins)}"] if instead else []
                notes += why
                if recorded:
                    text = _recorded_text(row, team, day, left, creator, notes, instead=instead, icon=server_icon)
                else:
                    text = _text(row, team, day, left, creator, notes, keep=number in keep_tagged, instead=instead, icon=server_icon)
                # 글이 Discord 한도를 넘으면 알림이 아예 가지 않는다. 넘을 때만 승인자를 뒤에서부터 「외 N명」으로 줄인다
                if not named or len(f"{text}\n-# 알림 ID: {alert_id}") <= MAX_CONTENT:
                    break
                named -= 1
            keys.add(key)
            others = [person for one in (creator, *approvers[:named], *admins) for person in one.discord]     # 적지 않은 사람은 멘션하지 않는다
            alerts.append(DueAlert(
                ExpiryNotice(alert_id, resource_ref(number), kind, day, seq, text,
                             _link(row, public_url), creator_discord_id=creator.discord[0] if creator.discord else None,
                             also_mention=tuple(dict.fromkeys(others)), link_button=_BUTTON),
                destination, team_id, number, row["response_gen"], row["link_version"]))
        return (*_unsettled(tx, team_id, keys, now), *alerts)


@dataclass(frozen=True)
class WatchAlert:
    """못 읽은 종류를 팀 채널에 알리는 글 하나."""
    notice: ExpiryNotice
    destination: Destination
    team_id: str


def due_watches(database: Database, connections: Collection[str], *, now: datetime, checked: datetime,
                public_url: str) -> tuple[WatchAlert, ...]:
    """`connections` 가운데 못 읽은 종류가 있는 계정의 알림. 그 계정에 계획이 있는 팀의 팀 채널로 보내고 멘션은 없다.

    처음 못 읽은 때가 같은 종류는 글 하나에 모은다. 처음 한 번, 그 뒤 7일마다다. 보냈는지는 알림 키로 전달 기록이 가린다.
    """
    today = expiry_day(now)
    alerts = []
    with database.transaction() as tx:
        for connection in sorted(connections):
            groups: dict[str, list[str]] = {}
            for row in tx.all("SELECT resource_kind, unread_since FROM unread_kinds WHERE cloud_account_id = ?", (connection,)):
                if row["resource_kind"] in _UNREAD_NAMES:
                    groups.setdefault(row["unread_since"], []).append(row["resource_kind"])
            if not groups:
                continue
            teams = tx.all("SELECT DISTINCT t.team_id, t.team_channel_id, t.name AS team_name, c.name AS course_name, "
                           "i.name AS institution_name, i.mode, a.provider, a.account_ref, a.region AS location "
                           "FROM plan_owners p JOIN teams t ON t.team_id = p.team_id "
                           "JOIN institutions i ON i.institution_id = t.institution_id LEFT JOIN courses c ON c.course_id = t.course_id "
                           "JOIN cloud_accounts a ON a.cloud_account_id = p.cloud_account_id "
                           "WHERE p.cloud_account_id = ? ORDER BY t.team_id", (connection,))
            for since, kinds in sorted(groups.items()):
                first = datetime.fromisoformat(since)
                days = (today - expiry_day(first)).days
                if days < 0:
                    continue
                names = [_UNREAD_NAMES[kind] for kind in _UNREAD_NAMES if kind in kinds]
                for team in teams:
                    if not team["team_channel_id"]:
                        _log.warning("팀 채널이 없어 못 읽은 종류를 알리지 못한 팀이 있다")
                        continue
                    destination = Destination(team["team_channel_id"])
                    # 같은 계정의 같은 때에 시작한 묶음을 팀마다 7일 구간에 한 번 알린다(팀 채널을 함께 써도 팀별로). 일부가 읽혀도 다시 알리지 않는다
                    resource, kind, day = f"account:{connection}:{since}:{team['team_id']}", f"unread_{days // 7}", expiry_day(first)
                    key = alert_key(resource, kind, day.isoformat(), 0, destination.key)
                    text = _watch_text(team, names, "instance" in kinds, first, checked, days)
                    alerts.append(WatchAlert(
                        ExpiryNotice("watch-" + hashlib.sha256(key.encode()).hexdigest()[:16], resource, kind, day, 0, text,
                                     public_url.rstrip("/") + "/ops", link_button=_WATCH_BUTTON),
                        destination, team["team_id"]))
    return tuple(alerts)


def _watch_text(team, names: list[str], server: bool, first: datetime, checked: datetime, days: int) -> str:
    listed, particle = "·".join(names), "이" if names[-1] in _WITH_FINAL else "가"
    title = f"### ❓ {listed} 목록을 " + (f"{days}일째 " if days >= 7 else "") + "확인하지 못했습니다"
    when = (f"**처음 확인하지 못한 때:** {_short(expiry_day(first))}({_weekday(expiry_day(first))}) · "
            f"**마지막으로 확인한 때:** {_moment(checked)}") if days >= 7 else f"**확인한 때:** {_moment(first)}"
    lines = [title, *_scope(team), f"**확인하지 못한 것:** {listed} 전체", f"**이유:** {_CLOUDS['aws'].where}에서 목록을 읽지 못함", when, "",
             f"{listed}{particle} 없다는 뜻이 아닙니다. 다시 읽을 때까지 "
             + (f"{listed}의 " if len(names) == 1 else "") + "만료 알림이 오지 않을 수 있습니다."]
    if server:
        lines.append("만료 2일 전 알림을 받지 못한 서버는, CPC에 기록된 만료일 하루 전에 대신 한 번 알립니다.")
    lines += ["운영 화면에서 이유를 보고, AWS 연결과 읽기 권한을 확인해 주세요.",
              "이 문제 때문에 CPC가 자원을 중지하거나 지우지는 않습니다."]
    return "\n".join(lines)


def _moment(at: datetime) -> str:
    local = at.astimezone(KST)
    clock = f"{'오전' if local.hour < 12 else '오후'} {local.hour % 12 or 12}시" + (f" {local.minute}분" if local.minute else "")
    return f"{_short(local.date())}({_weekday(local.date())}) {clock}"


def _scope(team) -> list[str]:
    """사용 범위·클라우드 두 줄."""
    cloud = _CLOUDS.get(team["provider"], _ANY_CLOUD)
    personal = team["mode"] == "personal"
    names = [team["team_name"]] if personal else [team["institution_name"], " ".join(n for n in (team["course_name"], team["team_name"]) if n)]
    scope = " · ".join(shown for name in names if name and (shown := _plain(name))) or _UNKNOWN
    account = f"{cloud.where} {'' if personal else '실습 '}{cloud.account}" + (f"(끝 {team['account_ref'][-4:]})" if team["account_ref"] else "")
    return [f"**사용 범위:** {scope}", f"**클라우드:** {account} · {_REGIONS.get(team['location'], team['location'])} 리전"]


def _kind_for(left: int) -> str:
    """오늘까지 보냈어야 할 마지막 알림의 종류. 이미 보냈는지는 `_progress`가 본다."""
    return "expiry_2d" if left > 0 else "expiry_day" if left == 0 else f"grace_{_grace_days(-left)}"


def _grace_days(passed: int) -> int:
    """만료 뒤 `passed`일까지 오는 마지막 알림 날. 1·2·3일 뒤와 그 뒤 7일마다(10, 17, 24…)다."""
    return passed if passed <= 3 else passed - (passed - 3) % 7


def _unsettled(tx, team_id: str, keys: Collection[str], now: datetime) -> list[DueAlert]:
    """보냈는지 모르는 채로 남은 만료 알림 가운데 `keys`로 다시 다루지 않는 것. 자원을 연장했거나 지웠어도 앞 전송의 결과는 적는다."""
    found = []
    for row in tx.all("SELECT * FROM bot_deliveries WHERE team_id = ? AND state IN (?, ?) AND escalated_at IS NULL ORDER BY alert_id",
                      (team_id, DeliveryState.SENDING, DeliveryState.NEEDS_CHECK)):
        if (not row["kind"].startswith(("expiry_2d", "expiry_day", "grace_", RECORDED_KIND)) or row["resource_no"] is None
                or row["alert_key"] in keys or datetime.fromisoformat(row["available_at"]) > now):
            continue
        resource, kind, day, seq, place = json.loads(row["alert_key"])
        if resource != resource_ref(row["resource_no"]) or not place.startswith(("channel:", "team:")):
            continue                                     # 이전한 옛 기록
        found.append(DueAlert(
            ExpiryNotice(row["alert_id"].split("\n")[0], resource, kind, date.fromisoformat(day), seq, "", ""),
            Destination(row["channel_id"], stand_in=place.startswith("team:")), team_id, row["resource_no"], row["response_gen"],
            row["link_version"], look_only=True))
    return found


def _progress(tx, number: int, kind: str, day: date, seq: int, destination: Destination,
              now: datetime) -> tuple[str, str | None, date | None]:
    """(알림 키, 진행 상태, 끝난 날짜). 전달했거나 운영자 확인으로 넘겼으면 "finished", 보내는 중이거나 다시 보낼 때가 아니면 "waiting", 보내도 되면 None.

    같은 채널을 다른 역할로 쓰며 보낸 기록도 본다. 승인자 채널로 쓰며 알렸으면 팀 채널로서 다시 보내지 않는다. 팀 채널로서 대신 알렸으면
    승인자 채널로서 다시 보낸다.
    """
    key = alert_key(resource_ref(number), kind, day.isoformat(), seq, destination.key)
    other_role = replace(destination, stand_in=not destination.stand_in).key
    waiting, done = False, []
    for sent in tx.all("SELECT alert_key, state, escalated_at, available_at, sent_at FROM bot_deliveries WHERE alert_key = ? "
                       "OR (resource_no = ? AND kind = ? AND expires_on = ? AND creator_seq = ?)", (key, number, kind, day.isoformat(), seq)):
        mine = sent["alert_key"] == key
        if not mine and _place(sent) != other_role:
            continue
        if sent["state"] == DeliveryState.DELIVERED or sent["escalated_at"]:
            if mine or destination.stand_in:
                done.append(sent["sent_at"] or sent["escalated_at"])
        elif mine:
            waiting = waiting or datetime.fromisoformat(sent["available_at"]) > now
        else:                                            # 보냈는지 모르면 채널에서 찾아 결과를 적을 때까지 기다린다
            waiting = waiting or sent["state"] != DeliveryState.FAILED
    if done:                                             # 읽는 순서는 DB마다 다르다. 가장 늦게 끝난 날을 쓴다
        return key, "finished", max((expiry_day(datetime.fromisoformat(at)) for at in done if at), default=None)
    return key, "waiting" if waiting else None, None


def _posted_as_other_role_today(tx, number: int, destination: Destination, now: datetime) -> bool:
    """같은 채널이 다른 역할(승인자 채널·대신하는 팀 채널)로서 오늘 이 자원의 만료 알림을 받았는가. 종류는 가리지 않고, 보냈는지 모르는 것은
    마지막으로 보내려 한 날로 센다. 채널에서 찾아 결과를 적기 전에는 올라갔을 수 있으므로 받은 것으로 본다."""
    other = replace(destination, stand_in=not destination.stand_in).key
    return any(_place(sent) == other and sent["state"] != DeliveryState.FAILED
               and expiry_day(datetime.fromisoformat(sent["sent_at"] or sent["claimed_at"])) == expiry_day(now)
               for sent in tx.all("SELECT alert_key, state, sent_at, claimed_at FROM bot_deliveries WHERE resource_no = ?", (number,)))


def _told(tx, number: int, day: date) -> bool:
    """이번 만료일로 만료 알림이 갔는가. DB의 만료일로 보낸 것도 센다. 전송에 실패했거나 결과를 모르는 것은 같은 알림 키로 이어서 다룬다."""
    return any(sent["state"] == DeliveryState.DELIVERED or sent["escalated_at"] or
               (sent["kind"] != RECORDED_KIND and sent["state"] != DeliveryState.FAILED)
               for sent in tx.all("SELECT kind, state, escalated_at FROM bot_deliveries WHERE resource_no = ? AND expires_on = ?",
                                  (number, day.isoformat()))
               if sent["kind"].startswith(("expiry_2d", "expiry_day", "grace_", RECORDED_KIND)))


def _place(sent) -> str:
    """알림 키의 마지막 값인 받는 곳(`Destination.key`)."""
    return str(json.loads(sent["alert_key"])[-1])


def _answered(tx, number: int, seq: int) -> bool:
    """만료일이 지난 뒤의 알림을 멈출 답이 있는가. 승인자의 중지이거나 끝나지 않은 삭제 요청이다. 연장은 만료일이 바뀌어 여기까지 오지 않는다."""
    return bool(tx.all("SELECT response_id FROM responses WHERE resource_no = ? AND responsibility_seq = ? AND blocks_auto_delete = 1", (number, seq))
                or tx.all("SELECT r.request_id FROM cleanup_request_resources rr JOIN cleanup_requests r ON r.request_id = rr.request_id "
                          "WHERE rr.active_resource_no = ? AND r.state <> 'closed'", (number,)))


def _person(tx, github_id: int | None) -> _Person:
    """확인을 마친 Discord 계정을 모두 멘션한다. 한 사람이 여러 계정을 연결할 수 있다."""
    if github_id is None:
        return _Person(_UNKNOWN, known=False)
    found = tx.all("SELECT discord_user_id FROM account_links WHERE github_id = ? AND verified_at IS NOT NULL "
                   "ORDER BY verified_at, discord_user_id", (github_id,))
    linked = tuple(row["discord_user_id"] for row in found)
    if linked:
        return _Person(" ".join(f"<@{discord}>" for discord in linked), linked)
    user = tx.one("SELECT login FROM users WHERE github_id = ?", (github_id,))
    return _Person(f"GitHub 계정 `{user['login'].replace('`', '')}`" if user and user["login"] else _UNKNOWN)


def _shown(person: _Person) -> str:
    return person.text if person.discord or not person.known else f"{person.text}(Discord 연결 안 됨)"


def _people(people: list[_Person], more: int = 0) -> str:
    named = ", ".join(_shown(person) for person in people)
    if more:
        return f"{named} 외 {more}명" if named else f"{more}명"
    return named or _UNKNOWN


def _approvers_and_admin(tx, team_id: str, admin_enrollment_id: str | None) -> tuple[list[_Person], list[_Person]]:
    rows = tx.all("SELECT e.enrollment_id, e.team_role, m.github_id FROM enrollments e JOIN members m ON m.member_id = e.member_id "
                  "WHERE e.team_id = ? AND e.active_member_id IS NOT NULL AND m.status = 'active' ORDER BY e.enrollment_id", (team_id,))
    return ([_person(tx, row["github_id"]) for row in rows if row["team_role"] == "approver"],
            [_person(tx, row["github_id"]) for row in rows if row["enrollment_id"] == admin_enrollment_id])


def _why_now(tx, number: int, kind: str, day: date, seq: int, destination: Destination, creator: _Person, *, late: bool) -> list[str]:
    """제목 아래에 적을, 늦었거나 다시 보내는 이유. 같은 만료일의 같은 알림을 마지막으로 전달한 기록과 견준다."""
    sent = tx.all("SELECT creator_seq, alert_key FROM bot_deliveries WHERE resource_no = ? AND kind = ? AND expires_on = ? AND state = ? "
                  "ORDER BY sent_at DESC", (number, kind, day.isoformat(), DeliveryState.DELIVERED))
    if not sent:
        return [f"> 만료일({_short(day)})에 알리지 못해 지금 알립니다."] if late else []
    notes = []
    if sent[0]["creator_seq"] != seq:
        if not creator.known:
            notes.append("> 만든 사람 기록이 지워져 다시 알립니다.")
        else:
            notes.append("> 만든 사람 기록이 " + ("" if creator.text == _UNKNOWN else f"{creator.text} 님으로 ") + "바뀌어 다시 알립니다.")
    if not destination.stand_in and _place(sent[0]) != destination.key:
        notes.append("> 이 채널이 새 승인자 채널로 등록되어 다시 알립니다.")
    return notes


def _text(row, team, day: date, left: int, creator: _Person, notes: list[str], *, keep: bool, instead: bool, icon: str | None) -> str:
    cloud, kind = _CLOUDS.get(row["provider"], _ANY_CLOUD), _KINDS[row["resource_type"]]
    title = f"### 📅 만료 {left}일 전입니다" if left > 0 else "### ⏰ 오늘이 만료일입니다" if left == 0 else f"### ⚠️ 만료일이 {-left}일 지났습니다"
    if keep:
        notes = [*notes, f"> **확인해 주세요:** 이 {kind.name}에는 만료 없이 유지한다는 `keep=true` {cloud.tags[0]} 있습니다.\n"
                         f"> CPC는 만료일 없는 {kind.object} 지원하지 않아, 만료일에 맞춰 알립니다. `keep` {cloud.tags[1]} "
                         f"{cloud.where}에서 지워 주세요.\n"
                         f"> 오래 쓸 {kind.if_kept} 30일씩 연장하는 건 어떠신가요? 만료 2일 전에 CPC Discord 봇이 알려 드리니, "
                         "연장할 날짜를 따로 챙기지 않으셔도 됩니다."]
    lines = [title, *notes, *_where(row, team, icon),
             f"**만료일:** {_short(day)}({_weekday(day)}) · **자동으로 지우지 않습니다**",
             f"**만든 사람:** {_shown(creator)} · **할 수 있는 일:** {kind.choices}", ""]
    if row["resource_type"] == "snapshot":
        lines += [f"{kind.cost} {kind.rights}", f"CPC는 스냅샷 삭제를 지원하지 않습니다. 다 썼으면 {cloud.where}에서 직접 삭제해 주세요."]
    elif left > 0:
        lines += [f"{_short(day)}({_weekday(day)})까지 쓸 수 있습니다. 더 쓰려면 그 전에 연장해 주세요.", kind.rights]
    else:
        lines += [kind.cost + (f" 더 쓰려면 연장하고, 다 썼으면 {kind.finished}" if left < 0 else ""), kind.rights]
    return "\n".join([*lines, *_footer(creator, instead)])


def _footer(creator: _Person, instead: bool) -> list[str]:
    lines = []
    if creator.known and not creator.discord:
        lines.append("만든 사람이 Discord를 연결하지 않아 멘션하지 못했습니다. 아는 분이 이 알림을 전해 주세요.")
    if instead:
        lines.append("승인자 채널을 다시 등록하면 그 뒤의 알림은 승인자 채널로 갑니다.")
    return lines


def _recorded_text(row, team, day: date, left: int, creator: _Person, notes: list[str], *, instead: bool, icon: str | None) -> str:
    """AWS를 읽지 못해 DB의 만료일로 보내는 글. 지금 태그와 상태를 모르므로 할 수 있는 일과 비용은 적지 않는다."""
    kind = _KINDS[row["resource_type"]]
    early = "미리 " if left > 0 else ""
    title = "가까워지고 있습니다" if left > 0 else "오늘입니다" if left == 0 else "지났습니다"
    cloud = _CLOUDS.get(row["provider"], _ANY_CLOUD)
    lines = [f"### 📅 CPC에 기록된 만료일이 {title}", *notes,
             f"> {cloud.where}에서 {kind.name} 목록을 읽지 못해, CPC에 기록된 만료일로 {early}알립니다.",
             *_where(row, team, icon),
             f"**CPC에 기록된 만료일:** {_short(day)}({_weekday(day)}) · **자동으로 지우지 않습니다**",
             f"**만든 사람:** {_shown(creator)}", "",
             f"{kind.object} 더 쓸지 {early}확인해 주세요.",
             f"이미 지웠거나 {cloud.where}에서 만료일이나 용도를 바꿨다면 넘어가셔도 됩니다."]
    return "\n".join([*lines, *_footer(creator, instead)])


def _where(row, team, icon: str | None) -> list[str]:
    """사용 범위·클라우드·대상 세 줄."""
    cloud, kind = _CLOUDS.get(row["provider"], _ANY_CLOUD), _KINDS[row["resource_type"]]
    of_row = {**{key: team[key] for key in ("mode", "team_name", "institution_name", "course_name")},
              **{key: row[key] for key in ("provider", "account_ref", "location")}}
    return [*_scope(of_row),
            f"{icon + ' ' if icon and row['resource_type'] == 'instance' else ''}**대상:** "
            f"{cloud.prefix.get(row['resource_type'], '')}{kind.name} `{row['resource_id']}`"]


def _short(day: date) -> str:
    return f"{day.month}월 {day.day}일"


def _weekday(day: date) -> str:
    return "월화수목금토일"[day.weekday()]


def _plain(name: str) -> str:
    """사람이 정한 이름이 줄이나 글자 모양을 바꾸지 못하게 한다."""
    name = " ".join(name.split())
    return re.sub(r"([\\*_~`|<>\[\]#@])", r"\\\1", name if len(name) <= _NAME_MAX else name[:_NAME_MAX - 1] + "…")


def _link(row, public_url: str) -> str:
    base = public_url.rstrip("/") + "/ops"
    if not _LINK_PLAN.fullmatch(row["plan_id"]):         # 화면이 받지 않는 계획 ID면 운영 화면의 첫 화면으로 간다
        return base
    return base + "?" + urlencode({"plan": row["plan_id"], "resource": row["resource_id"]})


__all__ = ["DueAlert", "NoAlertChannel", "WatchAlert", "due_alerts", "due_watches"]
