"""만료 알림을 서버가 만든다. 알림 대기 표 없이 부를 때마다 공용 DB에서 계산한다.

- `record_expiry`: 자원을 만들거나 태그를 읽었을 때 만료일을 바로 `resources`에 적는다.
- `sweep_account`: 하루 한 번 클라우드를 읽어 CPC 밖에서 만들거나 바꾼 자원을 찾는다.
- `due_alerts`: 봇이 한 시간마다 팀별로 묻는 것의 답. DB만 읽는다.

같은 알림을 한 번만 보내는 일은 전달 기록(`bot_deliveries`)의 알림 키가 맡는다. 아직 서비스와 봇 창구에 연결하지 않았다.
[알려진 한계] 봇이나 서버가 하루 내내 꺼져 있으면 그날의 알림은 다음 날 만들지 않는다. 계획이나 팀을 모르는 자원은 보낼 채널이
없어 알림이 나가지 않는다(`Sweep.without_team`으로만 알 수 있다).
"""
from __future__ import annotations

import hashlib
import re
from collections.abc import Collection, Mapping
from dataclasses import dataclass, field
from datetime import date, datetime
from enum import StrEnum
from typing import Any
from urllib.parse import urlencode

from .db import Database
from .discord_delivery_shared import alert_key, timestamp
from .discord_notifications import DeliveryRecord, DeliveryState, Destination, ExpiryNotice, NotificationDelivery, resource_ref
from .discord_responses_shared import SharedResponseStore, end_of_day, tag_day_of
from .expiry_day import KST, expiry_day
from .permit import PermitState
from .port import CloudError
from .resource_registry import register_resource

SEND_FROM_HOUR = 10                       # 한국 시간. 이 시각 전에는 알림을 내주지 않는다(봇 설계 4-2절)
# 함수와 DB는 기본 전체 조회에 없어 종류를 적어 읽는다. 하나를 못 읽어도 나머지는 본다
SWEEP_KINDS = ("instance", "volume", "snapshot", "log_group", "role", "function", "db_instance", "db_snapshot")
_GLOBAL_KINDS = frozenset({"role"})       # 리전이 없는 자원
_ALERTS = {2: "expiry_2d", 0: "expiry_day", -1: "grace_1", -2: "grace_2", -3: "grace_3"}
_KIND_KO = {"instance": "서버", "volume": "디스크", "snapshot": "스냅샷", "log_group": "로그 그룹", "role": "IAM 역할",
            "function": "함수", "db_instance": "DB", "db_snapshot": "DB 스냅샷"}
_LINK_PLAN = re.compile(r"[A-Za-z0-9_-][A-Za-z0-9._-]{0,99}")     # 운영 화면이 받는 계획 ID(`api._OPS_PLAN_ID`)


class ExpiryRecord(StrEnum):
    SAME = "same"                         # DB에 적힌 값과 태그가 같다(방금 적은 것 포함)
    DIFFERENT = "different"               # DB에 다른 값이 있다. 덮어쓰지 않는다


def _read_tags(tags: Mapping[str, str]) -> tuple[date | None, bool] | None:
    """(만료일, 유지 여부). 알림 대상이 아니거나 날짜를 읽을 수 없으면 None. 대상 기준은 `provision_expiry.find_expired`와 같다."""
    if tags.get("env") != "test":
        return None
    if tags.get("keep") == "true":
        return None, True
    try:
        return date.fromisoformat(tags.get("expires") or ""), False
    except ValueError:
        return None


def record_expiry(
    database: Database, *, cloud_account_id: str, location: str, resource_type: str, resource_id: str,
    tags: Mapping[str, str], now: datetime,
) -> tuple[int, ExpiryRecord] | None:
    """태그의 만료일을 적고 (자원 번호, 결과)를 돌려준다. 대상이 아닌 태그면 None.

    이미 적힌 만료·유지 시각과 다르면 덮어쓰지 않는다. CPC에서 연장한 값을 옛 태그로 되돌리지 않기 위해서다.
    """
    found = _read_tags(tags)
    if found is None:
        return None
    day, keep = found
    expires_at = None if keep else end_of_day(day)
    plan_id = tags.get("provision-id")
    if plan_id is not None:                              # 태그는 바꿀 수 있어, 서비스가 아는 그 계정의 계획일 때만 쓴다
        with database.transaction() as tx:
            plan = tx.one("SELECT cloud_account_id FROM plan_owners WHERE plan_id = ?", (plan_id,))
        if plan is None or plan["cloud_account_id"] not in (None, cloud_account_id):
            plan_id = None
    number = register_resource(
        database, cloud_account_id=cloud_account_id, location=location, resource_type=resource_type,
        resource_id=resource_id, now=now, plan_id=plan_id, expires_at=expires_at, kept_at=now if keep else None)
    with database.transaction() as tx:
        # 응답을 받은 적 없고 만료를 모르는 행만 채운다
        tx.execute("UPDATE resources SET expires_at = ?, kept_at = ? WHERE resource_no = ? "
                   "AND expires_at IS NULL AND kept_at IS NULL AND response_gen = 0",
                   (None if keep else timestamp(expires_at), timestamp(now) if keep else None, number))
        row = tx.one("SELECT expires_at, kept_at FROM resources WHERE resource_no = ?", (number,))
    same = row["kept_at"] is not None if keep else (
        row["expires_at"] is not None and datetime.fromisoformat(row["expires_at"]) == expires_at)
    return number, ExpiryRecord.SAME if same else ExpiryRecord.DIFFERENT


@dataclass(frozen=True)
class Sweep:
    """하루 한 번 읽은 결과. 못 읽은 것을 「없음」으로 치지 않는다."""
    unchecked: tuple[str, ...] = ()       # 읽지 못한 종류
    different: tuple[int, ...] = ()       # 태그와 DB의 만료일이 다른 자원
    gone: frozenset[int] = field(default_factory=frozenset)     # 만료일이 있는데 클라우드에 없는 자원. `due_alerts`에 넘긴다
    failed: tuple[str, ...] = ()          # 등록하지 못한 자원(`종류:ID`)
    without_team: tuple[int, ...] = ()    # 팀을 몰라 알림을 보낼 수 없는 자원


def sweep_account(database: Database, cloud: Any, *, cloud_account_id: str, location: str, now: datetime) -> Sweep:
    """계정 하나의 한 위치를 읽어 만료일을 적는다. 클라우드는 읽기만 한다."""
    unchecked, different, failed, seen = [], [], [], set()
    for kind in SWEEP_KINDS:
        try:
            resources = cloud.list_inventory([kind])
        except CloudError:
            unchecked.append(kind)
            continue
        where = "global" if kind in _GLOBAL_KINDS else location
        for resource in resources:
            seen.add((where, kind, resource.id))
            try:
                recorded = record_expiry(database, cloud_account_id=cloud_account_id, location=where,
                                         resource_type=kind, resource_id=resource.id, tags=resource.tags, now=now)
            except ValueError:                           # 한 자원의 잘못된 값이 나머지를 막지 않게 한다
                failed.append(f"{kind}:{resource.id}")
                continue
            if recorded is not None and recorded[1] is ExpiryRecord.DIFFERENT:
                different.append(recorded[0])
    with database.transaction() as tx:
        rows = tx.all("SELECT r.resource_no, r.location, r.resource_type, r.resource_id, p.team_id FROM resources r "
                      "LEFT JOIN plan_owners p ON p.plan_id = r.plan_id "
                      "WHERE r.cloud_account_id = ? AND r.location IN (?, 'global') AND r.expires_at IS NOT NULL "
                      "ORDER BY r.resource_no", (cloud_account_id, location))
    checked = [r for r in rows if r["resource_type"] in SWEEP_KINDS and r["resource_type"] not in unchecked]
    gone = frozenset(r["resource_no"] for r in checked
                     if (r["location"], r["resource_type"], r["resource_id"]) not in seen)
    return Sweep(tuple(unchecked), tuple(different), gone, tuple(failed),
                 tuple(r["resource_no"] for r in rows if r["team_id"] is None and r["resource_no"] not in gone))


@dataclass(frozen=True)
class DueAlert:
    """지금 보낼 알림 하나와, 전달 기록에 함께 적을 값."""
    notice: ExpiryNotice
    destination: Destination
    team_id: str
    resource_no: int
    response_gen: int
    link_version: int | None

    def deliver(self, delivery: NotificationDelivery) -> DeliveryRecord:
        return delivery.deliver(self.notice, self.destination, team_id=self.team_id, resource_no=self.resource_no,
                                response_gen=self.response_gen, link_version=self.link_version)


def due_alerts(database: Database, team_id: str, *, now: datetime, public_url: str,
               gone: Collection[int] = frozenset()) -> tuple[DueAlert, ...]:
    """이 팀에 지금 보낼 만료 알림. 이미 전달했거나 다른 실행기가 보내는 중인 것은 뺀다.

    `gone`은 마지막 `sweep_account`가 클라우드에서 찾지 못한 자원이다. 승인자 채널이 없는 팀이면 조용히 넘기지 않고 LookupError를 낸다.
    """
    today = expiry_day(now)
    with database.transaction() as tx:
        team = tx.one("SELECT approver_channel_id FROM teams WHERE team_id = ?", (team_id,))
        if team is None or not team["approver_channel_id"]:
            raise LookupError("등록되지 않은 팀이거나 승인자 채널이 없습니다")
        if now.astimezone(KST).hour < SEND_FROM_HOUR:
            return ()
        destination = Destination(team["approver_channel_id"])
        rows = tx.all("SELECT r.*, u.link_version FROM resources r JOIN plan_owners p ON p.plan_id = r.plan_id "
                      "LEFT JOIN users u ON u.github_id = r.responsible_github_id "
                      "WHERE p.team_id = ? AND r.expires_at IS NOT NULL ORDER BY r.expires_at, r.resource_no", (team_id,))
        alerts = []
        for row in rows:
            number = row["resource_no"]
            day = tag_day_of(datetime.fromisoformat(row["expires_at"]))
            kind = _ALERTS.get((day - today).days)
            if kind is None or number in gone:
                continue
            if SharedResponseStore._holding_permit(tx, number)[1] in (PermitState.CONFIRMED, PermitState.DELETING):
                continue                                 # 지우는 중이다
            seq = row["responsibility_seq"]
            key = alert_key(resource_ref(number), kind, day.isoformat(), seq, destination.key)
            sent = tx.one("SELECT state, escalated_at, available_at FROM bot_deliveries WHERE alert_key = ?", (key,))
            if sent is not None and (sent["state"] == DeliveryState.DELIVERED or sent["escalated_at"]
                                     or datetime.fromisoformat(sent["available_at"]) > now):
                continue
            text, url = _message(row, kind, day, public_url)
            alerts.append(DueAlert(
                # 알림 ID를 키로 만들어, 다시 계산해도 같은 알림이 같은 ID를 갖는다
                ExpiryNotice("expiry-" + hashlib.sha256(key.encode()).hexdigest(), resource_ref(number), kind, day, seq,
                             text, url, creator_discord_id=_mention(tx, row["responsible_github_id"])),
                destination, team_id, number, row["response_gen"], row["link_version"]))
        return tuple(alerts)


def _mention(tx, github_id: int | None) -> str | None:
    """부를 사람이 하나로 정해질 때만 그 Discord ID. 아니면 멘션 없이 올린다(D-120 ③)."""
    if github_id is None:
        return None
    links = tx.all("SELECT discord_user_id FROM account_links WHERE github_id = ? AND verified_at IS NOT NULL", (github_id,))
    return links[0]["discord_user_id"] if len(links) == 1 else None


def _message(row, kind: str, day: date, public_url: str) -> tuple[str, str]:
    name = f"{_KIND_KO.get(row['resource_type'], row['resource_type'])} {row['resource_id']}"
    if kind == "expiry_2d":
        lines = [f"만료 2일 전입니다: {name}", f"{day.isoformat()}까지 쓸 수 있습니다(한국 시간)."]
    else:
        head = ("오늘이 만료일입니다" if kind == "expiry_day"
                else f"만료일이 {kind.removeprefix('grace_')}일 지났습니다")
        cost = ("서버가 계속 켜져 비용이 듭니다." if row["resource_type"] == "instance"
                else "남아 있는 동안 비용이 들 수 있습니다.")
        # 무응답 자동 삭제를 켜기 전이라 삭제 예정 시각 대신 적는다(봇 설계 4-1절)
        lines = [f"{head}: {name}", f"만료일은 {day.isoformat()}입니다(한국 시간).", f"자동으로 지우지 않습니다. {cost}",
                 "CPC는 백업을 남기지 않아, 지우면 되살릴 수 없습니다."]
    base = public_url.rstrip("/") + "/ops"
    if _LINK_PLAN.fullmatch(row["plan_id"]):
        return "\n".join(lines), base + "?" + urlencode({"plan": row["plan_id"], "resource": row["resource_id"]})
    return "\n".join([*lines, "계획 기록이 없어 자원 화면으로 바로 갈 수 없습니다."]), base


__all__ = ["DueAlert", "ExpiryRecord", "Sweep", "due_alerts", "record_expiry", "sweep_account"]
