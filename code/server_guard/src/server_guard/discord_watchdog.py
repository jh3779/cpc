"""방치 알림 계획과 봇 임대의 SQLite 모형. 실제 전송·클라우드 호출은 하지 않는다."""
from __future__ import annotations

import re
import secrets
import sqlite3
from collections.abc import Callable
from contextlib import closing
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import TYPE_CHECKING
from zoneinfo import ZoneInfo

from .discord_notifications import rename_legacy_column
from .discord_responses import LinkedAccount

if TYPE_CHECKING:
    from .ops_status import OpsReport

IDLE_FOR = timedelta(days=3)
SNOOZE_FOR = timedelta(days=7)
RENEW_EVERY = timedelta(minutes=1)
LEASE_FOR = timedelta(minutes=3)
_KST = ZoneInfo("Asia/Seoul")
_ID = re.compile(r"[0-9]{15,20}")
_BUTTON = re.compile(r"cpc:idle:[A-Za-z0-9_-]{22}")
_EPOCH_MS = 1420070400000


@dataclass(frozen=True)
class WatchNotice:
    resource: str
    kind: str
    day: date
    idle_days: int | None = None

    @property
    def has_snooze(self) -> bool:
        return self.kind == "idle_candidate"


@dataclass(frozen=True)
class Lease:
    worker: str
    generation: int
    expires: datetime


class WatchStore:
    """공유 SQLite 모형. 임대와 알림 응답은 별도 표에서 판정한다."""

    def __init__(self, database: str, *, now: Callable[[], datetime], buttons_enabled: bool = False) -> None:
        self.database, self.now = database, now
        self.buttons_enabled = buttons_enabled  # D-120: HTTP 수신 전환 전에는 방치 알림에도 동작 버튼을 두지 않는다
        with closing(self._connect()) as db, db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS watch_lease (
                    singleton INTEGER PRIMARY KEY CHECK(singleton=1),
                    worker TEXT NOT NULL, generation INTEGER NOT NULL, expires REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS watch_heartbeat (
                    worker TEXT PRIMARY KEY, seen REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS idle_snooze (
                    resource TEXT PRIMARY KEY, until_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS idle_button (
                    button TEXT PRIMARY KEY, resource TEXT NOT NULL, account TEXT NOT NULL,
                    creator_seq INTEGER NOT NULL, link_version INTEGER NOT NULL,
                    expires REAL NOT NULL, used INTEGER NOT NULL DEFAULT 0
                );
            """)
            rename_legacy_column(db, "idle_button", "assignment", "creator_seq")

    def _connect(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.database, timeout=5)
        db.row_factory = sqlite3.Row
        return db

    def snoozed(self, resource: str) -> bool:
        with closing(self._connect()) as db:
            row = db.execute("SELECT until_at FROM idle_snooze WHERE resource=?", (resource,)).fetchone()
            return bool(row and self.now().timestamp() < row[0])

    def issue_snooze(self, resource: str, account: str, creator_seq: int,
                     link_version: int, expires: datetime) -> str:
        if not self.buttons_enabled:
            raise ValueError("buttons are not enabled before the HTTP-receive transition")
        if not resource or not account or creator_seq < 1 or link_version < 1 or expires <= self.now():
            raise ValueError("invalid idle button")
        button = "cpc:idle:" + secrets.token_urlsafe(16)
        with closing(self._connect()) as db, db:
            db.execute("INSERT INTO idle_button(button,resource,account,creator_seq,link_version,expires) VALUES (?,?,?,?,?,?)",
                       (button, resource, account, creator_seq, link_version, expires.timestamp()))
        return button

    def snooze(self, button: str, discord_id: str, interaction_id: str, *,
               account_of: Callable[[str], LinkedAccount | None],
               owner_of: Callable[[str], tuple[str, int] | None],
               is_approver: Callable[[str], bool]) -> str:
        if not _BUTTON.fullmatch(button) or not _ID.fullmatch(discord_id) or not _ID.fullmatch(interaction_id):
            return "invalid"
        stamp = int(interaction_id)
        now = self.now()
        if stamp >= 1 << 64 or not 0 <= int(now.timestamp() * 1000) - (_EPOCH_MS + (stamp >> 22)) < 3000:
            return "stale"
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            b = db.execute("SELECT * FROM idle_button WHERE button=?", (button,)).fetchone()
            if not b or now.timestamp() >= b["expires"]:
                return "expired"
            try:
                link, owner = account_of(discord_id), owner_of(b["resource"])
                if not link or link.account != b["account"] or link.version != b["link_version"]:
                    return "unlinked"
                if owner != (b["account"], b["creator_seq"]):
                    return "creator_changed"
                if is_approver(b["account"]) is not True:   # 7일 재질문은 승인자만(설계 4절); 조회가 실패하면 거부한다
                    return "not_approver"
            except Exception:
                return "verification_unavailable"
            if b["used"]:
                return "duplicate"
            previous = db.execute("SELECT until_at FROM idle_snooze WHERE resource=?", (b["resource"],)).fetchone()
            if previous and previous[0] > now.timestamp():
                return "already_snoozed"
            db.execute("UPDATE idle_button SET used=1 WHERE button=?", (button,))
            db.execute("""INSERT INTO idle_snooze VALUES (?,?) ON CONFLICT(resource)
                DO UPDATE SET until_at=excluded.until_at""", (b["resource"], (now + SNOOZE_FOR).timestamp()))
            return "snoozed"

    def heartbeat(self, worker: str) -> None:
        self._worker(worker)
        with closing(self._connect()) as db, db:
            db.execute("""INSERT INTO watch_heartbeat VALUES (?,?) ON CONFLICT(worker)
                DO UPDATE SET seen=excluded.seen""", (worker, self.now().timestamp()))

    @staticmethod
    def _worker(worker: str) -> None:
        if not isinstance(worker, str) or not worker or len(worker) > 80:
            raise ValueError("invalid worker")


    def lease_for(self, worker: str, generation: int) -> Lease | None:
        """봇이 제시한 세대의 실제 만료 시각은 저장소에서 읽는다."""
        with closing(self._connect()) as db:
            row = db.execute("SELECT * FROM watch_lease WHERE singleton=1 AND worker=? AND generation=?",
                             (worker, generation)).fetchone()
            return Lease(worker, generation, datetime.fromtimestamp(row["expires"], self.now().tzinfo)) if row else None

    def tick(self, worker: str, lease: Lease | None, *, discord_connected: bool) -> Lease | None:
        """호출 측이 주기적으로 실행한다. 연결된 실행기만 갱신하거나 인수한다."""
        self._worker(worker)
        if lease is not None and lease.worker != worker:
            raise ValueError("lease belongs to another worker")
        if discord_connected is not True:
            return None
        self.heartbeat(worker)
        if lease is not None and self.active(lease):
            if self.now() < lease.expires - LEASE_FOR + RENEW_EVERY:
                return lease
            renewed = self.renew(lease, discord_connected=True)
            if renewed is not None:
                return renewed
        return self.acquire(worker, discord_connected=True)
    def acquire(self, worker: str, *, discord_connected: bool) -> Lease | None:
        self._worker(worker)
        if discord_connected is not True:
            return None
        now = self.now()
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT * FROM watch_lease WHERE singleton=1").fetchone()
            if row and row["expires"] > now.timestamp():
                return None
            generation = row["generation"] + 1 if row else 1
            expires = now + LEASE_FOR
            db.execute("""INSERT INTO watch_lease VALUES (1,?,?,?) ON CONFLICT(singleton)
                DO UPDATE SET worker=excluded.worker,generation=excluded.generation,expires=excluded.expires""",
                       (worker, generation, expires.timestamp()))
            return Lease(worker, generation, expires)

    def renew(self, lease: Lease, *, discord_connected: bool) -> Lease | None:
        if discord_connected is not True:
            return None
        now = self.now()
        expires = now + LEASE_FOR
        with closing(self._connect()) as db, db:
            changed = db.execute("""UPDATE watch_lease SET expires=? WHERE singleton=1
                AND worker=? AND generation=? AND expires>?""",
                (expires.timestamp(), lease.worker, lease.generation, now.timestamp())).rowcount
            return Lease(lease.worker, lease.generation, expires) if changed == 1 else None

    def active(self, lease: Lease) -> bool:
        with closing(self._connect()) as db:
            return db.execute("""SELECT 1 FROM watch_lease WHERE singleton=1 AND worker=?
                AND generation=? AND expires>?""", (lease.worker, lease.generation, self.now().timestamp())).fetchone() is not None


def collect_watch_status(cloud, now: datetime, *, idle_for: timedelta = IDLE_FOR) -> OpsReport:
    from .ops_status import collect_ops_status
    if idle_for <= timedelta(0):
        raise ValueError("idle threshold must be positive")
    return collect_ops_status(cloud, now, idle_for=idle_for)


def plan_watch_notices(report: OpsReport, store: WatchStore, *, idle_for: timedelta = IDLE_FOR) -> tuple[WatchNotice, ...]:
    """운영 현황의 판정을 알림으로 옮긴다. 확인 불가에는 응답 버튼을 붙이지 않는다."""
    from .ops_status import AttentionCode
    if idle_for <= timedelta(0) or report.idle_for != idle_for:
        raise ValueError("invalid idle threshold")
    day = report.taken_at.astimezone(_KST).date()
    items = {(i.kind, i.id): i for i in report.items}
    notices: dict[tuple[str, str], WatchNotice] = {}
    for entry in report.attention:
        resource = f"kind:{entry.kind}" if entry.whole_kind else f"{entry.kind}:{entry.target}"
        for reason in entry.reasons:
            if reason.code == AttentionCode.UNCHECKED:
                notices[(resource, "unchecked")] = WatchNotice(resource, "unchecked", day)
            elif reason.code == AttentionCode.IDLE_CANDIDATE and not entry.whole_kind:
                item = items.get((entry.kind, entry.target))
                if (item and item.kind == "instance" and item.state == "running"
                        and item.last_activity_at is not None and item.idle_hours is not None
                        and item.idle_hours * 3600 >= report.idle_for.total_seconds()
                        and not store.snoozed(resource)):
                    notices[(resource, "idle_candidate")] = WatchNotice(
                        resource, "idle_candidate", day, item.idle_hours // 24)
    return tuple(notices[k] for k in sorted(notices))


def deliver_watch_notice(store: WatchStore, lease: Lease, notice: WatchNotice, delivery,
                         destination, *, creator_seq: int, dashboard_url: str,
                         creator_discord_id: str | None = None):
    """활성 임대를 확인하고 기존 전송 원장에 맡긴다. 실제 전송기는 호출 측이 주입한다.

    creator_discord_id는 `LinkStore.creator_discord_id(만든 사람 계정)`이 돌려준 값만 넘긴다.
    None이면 멘션 없이 올린다(D-120 ③, Discord 봇 설계 4-4절). 값이 바뀌어도 알림 키(자원·종류·날·담당 번호·채널)는
    그대로라 이미 올린 알림을 다시 올리지는 않는다.

    방치·확인 못 함 알림은 팀 채널로만 보낸다(설계 6-2절). DM 목적지는 거부한다.
    """
    import hashlib
    import json
    from .discord_notifications import ExpiryNotice

    if notice.kind not in ("idle_candidate", "unchecked") or creator_seq < 1:
        raise ValueError("invalid watch notice")
    if destination.is_dm:
        raise ValueError("watch notice requires a team channel")
    if not store.active(lease) or (notice.has_snooze and store.snoozed(notice.resource)):
        return None
    key = json.dumps([notice.resource, notice.kind, notice.day.isoformat(), creator_seq, destination.key],
                     ensure_ascii=True, separators=(",", ":"))
    notice_id = "watch-" + hashlib.sha256(key.encode()).hexdigest()
    text = (f"마지막 활동 뒤 {notice.idle_days}일째 사용하지 않은 서버가 있습니다."
            if notice.has_snooze else "확인하지 못한 자원이 있습니다. 운영 화면에서 이유를 확인해 주세요.")
    message = ExpiryNotice(notice_id, notice.resource, notice.kind, notice.day, creator_seq, text, dashboard_url,
                           creator_discord_id=creator_discord_id)
    return delivery.deliver(message, destination)


def prepare_snooze_button(store: WatchStore, notice: WatchNotice, *, expires: datetime,
                          owner_of: Callable[[str], tuple[str, int] | None],
                          version_of: Callable[[str], int | None],
                          is_approver: Callable[[str], bool]) -> str | None:
    """현재 만든 사람·연결 버전을 확인하고, 그 사람이 승인자일 때만 방치 알림에 버튼을 발급한다."""
    if not store.buttons_enabled or not notice.has_snooze or store.snoozed(notice.resource):
        return None
    try:
        owner = owner_of(notice.resource)
        version = version_of(owner[0]) if owner else None
    except Exception:
        return None
    if not owner or version is None:
        return None
    try:
        if is_approver(owner[0]) is not True:
            return None
    except Exception:
        return None
    return store.issue_snooze(notice.resource, owner[0], owner[1], version, expires)
