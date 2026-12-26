"""Discord 만료 응답의 로컬 검증용 저장소.

실제 자원 태그 변경이나 삭제를 실행하지 않는다. 서비스가 소유한 버튼 표와
현재 계정 연결을 대조하고, 실행 확정과 응답을 같은 SQLite 쓰기 잠금에서 판정한다.
운영 저장소와 삭제 게이트의 연결은 별도 작업이다.
"""
from __future__ import annotations

import re
import secrets
import sqlite3
from collections.abc import Callable
from contextlib import closing
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from .discord_notifications import (
    DeliveryRecord, DeliveryState, Destination, ExpiryNotice, NotificationDelivery,
    rename_legacy_column,
)

_ID = re.compile(r"[0-9]{15,20}")
_BUTTON = re.compile(r"cpc:expiry:[A-Za-z0-9_-]{22}")
_EPOCH_MS = 1420070400000


@dataclass(frozen=True)
class LinkedAccount:
    account: str
    version: int


@dataclass(frozen=True)
class ResponseResult:
    status: str
    resource_id: str | None = None
    generation: int | None = None


class ResponseStore:
    """시험용 서비스 저장소. 계정과 승인자 조회는 신뢰할 수 있는 서비스가 주입한다."""

    def __init__(
        self, database: Path, *, account_of: Callable[[str], LinkedAccount | None],
        is_approver: Callable[[str], bool], now: Callable[[], datetime],
        is_team_member: Callable[[str, str], bool] | None = None,
        buttons_enabled: bool = False,
    ) -> None:
        self.database = database
        self.account_of = account_of
        self.is_approver = is_approver
        self.is_team_member = is_team_member
        self.buttons_enabled = buttons_enabled  # D-120: HTTP 수신 전환 전에는 알림에 동작 버튼을 두지 않는다(대시보드 링크만)
        self.now = now
        with closing(self._connect()) as db, db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS response_resources (
                    resource_id TEXT PRIMARY KEY, owner TEXT, creator_seq INTEGER NOT NULL,
                    expires REAL, generation INTEGER NOT NULL DEFAULT 0,
                    phase TEXT NOT NULL DEFAULT 'open', late INTEGER NOT NULL DEFAULT 0
                );
                CREATE TABLE IF NOT EXISTS response_buttons (
                    button TEXT PRIMARY KEY, resource_id TEXT NOT NULL,
                    account TEXT NOT NULL, link_version INTEGER NOT NULL,
                    creator_seq INTEGER NOT NULL, generation INTEGER NOT NULL,
                    action TEXT NOT NULL, days INTEGER, expires REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS response_events (
                    interaction_id TEXT PRIMARY KEY, resource_id TEXT NOT NULL,
                    account TEXT NOT NULL, action TEXT NOT NULL, days INTEGER,
                    status TEXT NOT NULL, at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS expiry_delete_reservations (
                    resource_id TEXT PRIMARY KEY, request_id TEXT NOT NULL, intent_path TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS expiry_approver_stops (
                    resource_id TEXT NOT NULL, creator_seq INTEGER NOT NULL,
                    PRIMARY KEY (resource_id, creator_seq)
                );
                CREATE TABLE IF NOT EXISTS bot_delivery_reports (
                    report_id TEXT PRIMARY KEY, notice_id TEXT NOT NULL,
                    channel_id TEXT NOT NULL, message_id TEXT NOT NULL, reported_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS bot_liveness (
                    worker_id TEXT PRIMARY KEY, seen_at REAL NOT NULL
                );
            """)
            # A database file made before the rename still has the old column and phase names.
            rename_legacy_column(db, "response_resources", "assignment", "creator_seq")
            rename_legacy_column(db, "response_buttons", "assignment", "creator_seq")
            rename_legacy_column(db, "expiry_approver_stops", "assignment", "creator_seq")
            rename_legacy_column(db, "notification_delivery", "assignment_number", "creator_seq")
            db.execute("UPDATE response_resources SET phase='hold_creator_change' WHERE phase='hold_assignment'")

    def _connect(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.database, timeout=5)
        db.row_factory = sqlite3.Row
        return db

    def add_resource(self, resource_id: str, owner: str | None, creator_seq: int,
                     expires: datetime | None) -> None:
        """시험에서 서비스의 자원 원장을 준비한다."""
        if not resource_id or creator_seq < 1:
            raise ValueError("invalid resource")
        with closing(self._connect()) as db, db:
            db.execute("INSERT INTO response_resources(resource_id,owner,creator_seq,expires) VALUES (?,?,?,?)",
                       (resource_id, owner, creator_seq, expires.timestamp() if expires else None))

    def issue_button(self, resource_id: str, account: str, link_version: int,
                     action: str, *, days: int | None = None, expires: datetime) -> str:
        """서비스가 발급한 값만 버튼에 넣는다. 동작과 일수는 요청 본문에서 받지 않는다.

        전환(HTTP 수신) 전에는 `buttons_enabled=False`라 발급하지 않는다(D-120, 2026-12-21 A안).
        """
        if not self.buttons_enabled:
            raise ValueError("buttons are not enabled before the HTTP-receive transition")
        if action not in ("extend", "keep", "stop"):
            raise ValueError("unsupported action")
        if action == "extend" and (type(days) is not int or not 1 <= days <= 30):
            raise ValueError("days must be 1..30")
        if action in ("keep", "stop") and days is not None:
            raise ValueError(f"{action} has no days")
        if not account or link_version < 1 or expires <= self.now():
            raise ValueError("invalid button")
        button = "cpc:expiry:" + secrets.token_urlsafe(16)
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT * FROM response_resources WHERE resource_id=?", (resource_id,)).fetchone()
            if row is None:
                raise ValueError("unknown resource")
            db.execute("INSERT INTO response_buttons VALUES (?,?,?,?,?,?,?,?,?)",
                       (button, resource_id, account, link_version, row["creator_seq"],
                        row["generation"], action, days, expires.timestamp()))
        return button

    def press(self, button: str, discord_id: str, interaction_id: str) -> ResponseResult:
        if not isinstance(button, str) or not _BUTTON.fullmatch(button):
            return ResponseResult("unknown_button")
        if not isinstance(discord_id, str) or not _ID.fullmatch(discord_id):
            return ResponseResult("unlinked")
        if not isinstance(interaction_id, str) or not _ID.fullmatch(interaction_id):
            return ResponseResult("stale")
        stamp = int(interaction_id)
        if stamp >= 1 << 64:
            return ResponseResult("stale")
        now = self.now()
        age_ms = int(now.timestamp() * 1000) - (_EPOCH_MS + (stamp >> 22))
        if not 0 <= age_ms < 3000:
            return ResponseResult("stale")
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            b = db.execute("SELECT * FROM response_buttons WHERE button=?", (button,)).fetchone()
            if b is None:
                return ResponseResult("unknown_button")
            if now.timestamp() >= b["expires"]:
                return ResponseResult("expired")
            try:
                linked = self.account_of(discord_id)
                allowed = linked is not None and linked.account == b["account"] and linked.version == b["link_version"]
            except Exception:
                return ResponseResult("identity_unavailable")
            if not allowed:
                return ResponseResult("unlinked")
            r = db.execute("SELECT * FROM response_resources WHERE resource_id=?", (b["resource_id"],)).fetchone()
            if r is None or r["creator_seq"] != b["creator_seq"]:
                return ResponseResult("creator_changed")
            stop_counts_as_response = False
            if b["action"] == "stop":
                try:
                    if self.is_team_member is None or self.is_team_member(b["resource_id"], b["account"]) is not True:
                        return ResponseResult("not_allowed")
                    stop_counts_as_response = self.is_approver(b["account"]) is True
                except Exception:
                    return ResponseResult("identity_unavailable")
            elif b["action"] in ("extend", "keep"):
                try:
                    if self.is_approver(b["account"]) is not True:
                        return ResponseResult("not_allowed")
                except Exception:
                    return ResponseResult("identity_unavailable")
            else:
                return ResponseResult("not_allowed")
            rid = b["resource_id"]
            prior = db.execute("SELECT * FROM response_events WHERE interaction_id=?", (interaction_id,)).fetchone()
            if prior is not None:
                if prior["resource_id"] != rid or prior["account"] != b["account"] or prior["action"] != b["action"] or prior["days"] != b["days"]:
                    return ResponseResult("interaction_conflict", rid)
                return ResponseResult("duplicate", rid, r["generation"])
            if r["phase"] == "deleting":
                return ResponseResult("already_deleting", rid)
            if b["action"] == "stop" and not stop_counts_as_response:
                if r["phase"] not in ("open", "confirmed"):
                    return ResponseResult("response_changed", rid, r["generation"])
                db.execute("INSERT INTO response_events VALUES (?,?,?,?,?,?,?)",
                           (interaction_id, rid, b["account"], "stop", None, "applied", now.timestamp()))
                return ResponseResult("applied", rid, r["generation"])
            if r["phase"] == "confirmed":
                db.execute("UPDATE response_resources SET late=1 WHERE resource_id=?", (rid,))
                db.execute("INSERT INTO response_events VALUES (?,?,?,?,?,?,?)",
                           (interaction_id, rid, b["account"], b["action"], b["days"], "late", now.timestamp()))
                return ResponseResult("late", rid, r["generation"])
            if r["phase"] != "open" or r["generation"] != b["generation"]:
                # 응답이 겹친 경우의 최종 정책은 미결정이다. 자동 적용하지 않는다.
                return ResponseResult("response_changed", rid, r["generation"])
            if b["action"] == "stop":
                db.execute("INSERT OR IGNORE INTO expiry_approver_stops VALUES (?,?)",
                           (rid, r["creator_seq"]))
                db.execute("INSERT INTO response_events VALUES (?,?,?,?,?,?,?)",
                           (interaction_id, rid, b["account"], "stop", None, "applied", now.timestamp()))
                return ResponseResult("applied", rid, r["generation"])
            if b["action"] == "extend":
                base = max(now.timestamp(), r["expires"] if r["expires"] is not None else now.timestamp())
                expires = base + timedelta(days=b["days"]).total_seconds()
            else:
                expires = None
            db.execute("UPDATE response_resources SET expires=?, generation=generation+1 WHERE resource_id=?",
                       (expires, rid))
            db.execute("INSERT INTO response_events VALUES (?,?,?,?,?,?,?)",
                       (interaction_id, rid, b["account"], b["action"], b["days"], "applied", now.timestamp()))
            return ResponseResult("applied", rid, r["generation"] + 1)

    def confirm_execution(self, resource_id: str, creator_seq: int, generation: int) -> bool:
        """삭제 게이트 연결 시험용 조건부 표시. 클라우드 실행 권한을 발급하지 않는다."""
        with closing(self._connect()) as db, db:
            return db.execute("""UPDATE response_resources SET phase='confirmed'
                WHERE resource_id=? AND creator_seq=? AND generation=? AND phase='open'""",
                (resource_id, creator_seq, generation)).rowcount == 1

    @staticmethod
    def _expiry_delivery(
        db: sqlite3.Connection, resource_id: str, creator_seq: int, generation: int,
        approver_channel: Destination, now: datetime,
    ) -> tuple[sqlite3.Row, date, datetime] | None:
        resource = db.execute("""SELECT expires FROM response_resources
            WHERE resource_id=? AND creator_seq=? AND generation=? AND phase='open'""",
            (resource_id, creator_seq, generation)).fetchone()
        if resource is None or resource["expires"] is None:
            return None
        if db.execute("SELECT 1 FROM expiry_approver_stops WHERE resource_id=? AND creator_seq=?",
                      (resource_id, creator_seq)).fetchone():
            return None
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='notification_delivery'").fetchone():
            return None
        expired_at = datetime.fromtimestamp(resource["expires"], timezone.utc)
        expiry_day = expired_at.astimezone(now.tzinfo).date()
        evidence = db.execute("""SELECT sent_at, kind, day, notice_id FROM notification_delivery
            WHERE resource_id=? AND creator_seq=? AND destination=?
              AND state=? AND message_id IS NOT NULL AND message_id != ''
              AND sent_at <= ?
              AND ((kind='expiry_due' AND day=?) OR (kind='expiry_due_reissued' AND day>=?))
            ORDER BY sent_at DESC, day DESC, kind DESC LIMIT 1""",
            (resource_id, creator_seq, approver_channel.key, DeliveryState.DELIVERED,
             now.timestamp(), expiry_day.isoformat(), expiry_day.isoformat())).fetchone()
        if evidence is None:
            return None
        sent_at = datetime.fromtimestamp(evidence["sent_at"], timezone.utc)
        deadline = max(expired_at + timedelta(hours=72), sent_at + timedelta(hours=48))
        return evidence, expiry_day, deadline

    def confirm_expiry_deletion(
        self, resource_id: str, creator_seq: int, generation: int, *, approver_channel: Destination,
    ) -> bool:
        """Confirm an unattended expiry against the shared local delivery ledger."""
        return self._check_expiry_deletion(resource_id, creator_seq, generation, approver_channel, "confirmed")

    def expiry_deletion_ready(
        self, resource_id: str, creator_seq: int, generation: int, *, approver_channel: Destination,
    ) -> bool:
        return self._check_expiry_deletion(resource_id, creator_seq, generation, approver_channel, None)

    def reserve_expiry_deletion(
        self, resource_id: str, creator_seq: int, generation: int, *, approver_channel: Destination,
        request_id: str, intent_path: str,
    ) -> bool:
        """Recheck and bind the deletion reservation to its durable intent."""
        return self._check_expiry_deletion(
            resource_id, creator_seq, generation, approver_channel, "deleting", (request_id, intent_path),
        )

    def expiry_deletion_reservation(self, resource_id: str) -> tuple[str, str] | None:
        with closing(self._connect()) as db:
            row = db.execute(
                "SELECT request_id, intent_path FROM expiry_delete_reservations WHERE resource_id=?", (resource_id,),
            ).fetchone()
            return (row["request_id"], row["intent_path"]) if row is not None else None

    def release_expiry_deletion(self, resource_id: str, request_id: str, intent_path: str) -> bool:
        """Release the matching reservation after its unflagged intent has been closed."""
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            removed = db.execute(
                "DELETE FROM expiry_delete_reservations WHERE resource_id=? AND request_id=? AND intent_path=?",
                (resource_id, request_id, intent_path),
            )
            if removed.rowcount != 1:
                return False
            return db.execute(
                "UPDATE response_resources SET phase='open' WHERE resource_id=? AND phase='deleting'",
                (resource_id,),
            ).rowcount == 1

    def _check_expiry_deletion(
        self, resource_id: str, creator_seq: int, generation: int,
        approver_channel: Destination, next_phase: str | None, reservation: tuple[str, str] | None = None,
    ) -> bool:
        if approver_channel.is_dm:
            return False
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE" if next_phase is not None else "BEGIN")
            now = self.now()
            delivery = self._expiry_delivery(db, resource_id, creator_seq, generation, approver_channel, now)
            if delivery is None or now < delivery[2]:
                return False
            if next_phase is None:
                return True
            if reservation is not None:
                db.execute("INSERT INTO expiry_delete_reservations VALUES (?,?,?)", (resource_id, *reservation))
            return db.execute("UPDATE response_resources SET phase=? WHERE resource_id=?",
                              (next_phase, resource_id)).rowcount == 1

    def deliver_team_reminder(
        self, due_notice: ExpiryNotice, generation: int, *, approver_channel: Destination,
        team_channel: Destination, delivery: NotificationDelivery, schedule_review: bool = False,
    ) -> DeliveryRecord | None:
        """Poll after the due notice and reuse the same team delivery key on restart."""
        if (approver_channel.is_dm or team_channel.is_dm or approver_channel.key == team_channel.key
                or delivery.store.database.resolve() != self.database.resolve()):
            raise ValueError("a shared ledger and two distinct channels are required")
        with closing(self._connect()) as db, db:
            db.execute("BEGIN")
            now = self.now()
            current = self._expiry_delivery(
                db, due_notice.resource_id, due_notice.creator_seq, generation, approver_channel, now,
            )
            if current is None:
                return None
            evidence, expiry_day, deadline = current
            if (evidence["kind"], evidence["day"], evidence["notice_id"]) != (
                due_notice.kind, due_notice.day.isoformat(), due_notice.notice_id,
            ) or now.timestamp() < evidence["sent_at"] + timedelta(hours=24).total_seconds():
                return None

        reminder = ExpiryNotice(
            notice_id=f"{due_notice.notice_id}-team-reminder",
            resource_id=due_notice.resource_id,
            kind="expiry_team_reminder",
            day=expiry_day,
            creator_seq=due_notice.creator_seq,
            text=f"{due_notice.text}\n자동 삭제 마감: {deadline.astimezone(now.tzinfo).isoformat(timespec='seconds')}",
            dashboard_url=due_notice.dashboard_url,
            creator_discord_id=due_notice.creator_discord_id,  # 팀 채널 재알림도 만든 사람을 부른다(D-120 ③)
        )
        # A missing history entry may be a delayed read after a successful POST.
        return delivery.deliver(
            reminder, team_channel, retry_on_history_miss=False,
            review_deadline=deadline if schedule_review else None,
        )

    def mark_deleting(self, resource_id: str) -> bool:
        """늦은 응답이 먼저 기록됐으면 삭제 시작 표시를 거부한다."""
        with closing(self._connect()) as db, db:
            return db.execute("""UPDATE response_resources SET phase='deleting'
                WHERE resource_id=? AND phase='confirmed' AND late=0""", (resource_id,)).rowcount == 1

    def change_owner(self, resource_id: str, owner: str | None, creator_seq: int) -> bool:
        """만든 사람 변경은 번호를 올린다. 확정 뒤에는 삭제를 보류하고 삭제 시작 뒤에는 거절한다."""
        with closing(self._connect()) as db, db:
            return db.execute("""UPDATE response_resources SET owner=?, creator_seq=creator_seq+1,
                phase=CASE WHEN phase='confirmed' THEN 'hold_creator_change' ELSE phase END
                WHERE resource_id=? AND creator_seq=? AND phase IN ('open','confirmed')""",
                (owner, resource_id, creator_seq)).rowcount == 1


    def current_owner(self, resource_id: str) -> tuple[str, int] | None:
        """응답 시점의 만든 사람 계정과 만든 사람 번호를 조회한다."""
        with closing(self._connect()) as db:
            row = db.execute("SELECT owner,creator_seq FROM response_resources WHERE resource_id=?",
                             (resource_id,)).fetchone()
            return (row["owner"], row["creator_seq"]) if row and row["owner"] is not None else None

    def report_delivery(self, report_id: str, notice_id: str, channel_id: str, message_id: str) -> str:
        """봇의 보고를 보관한다. 이 기록 자체는 전달 증거가 아니다."""
        if not report_id or not notice_id or not _ID.fullmatch(channel_id) or not _ID.fullmatch(message_id):
            raise ValueError("invalid report")
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            old = db.execute("SELECT * FROM bot_delivery_reports WHERE report_id=?", (report_id,)).fetchone()
            if old:
                if (old["notice_id"], old["channel_id"], old["message_id"]) != (notice_id, channel_id, message_id):
                    return "conflict"
                return "duplicate"
            db.execute("INSERT INTO bot_delivery_reports VALUES (?,?,?,?,?)",
                       (report_id, notice_id, channel_id, message_id, self.now().timestamp()))
            return "unverified"

    def heartbeat(self, worker_id: str) -> None:
        if not worker_id or len(worker_id) > 80:
            raise ValueError("invalid worker")
        with closing(self._connect()) as db, db:
            db.execute("""INSERT INTO bot_liveness VALUES (?,?)
                ON CONFLICT(worker_id) DO UPDATE SET seen_at=excluded.seen_at""",
                (worker_id, self.now().timestamp()))
