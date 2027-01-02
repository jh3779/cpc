"""SQLite delivery records for expiry notices, with an injected Discord transport."""
from __future__ import annotations

import sqlite3
from collections.abc import Callable
from contextlib import closing
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from enum import StrEnum
from pathlib import Path
from typing import Protocol
from uuid import uuid4

from .discord_channel import MAX_CONTENT, SNOWFLAKE, Transport, TransportError


def resource_ref(resource_no: int) -> str:
    """공용 DB에 등록한 자원의 알림에서 `ExpiryNotice.resource_id`에 적는 값(ERD 9-6절). 알림 키와 알림 ID에 함께 쓴다."""
    return f"resource:{resource_no}"


class DeliveryState(StrEnum):
    SENDING = "sending"
    DELIVERED = "delivered"
    FAILED = "failed"
    NEEDS_CHECK = "needs_check"


@dataclass(frozen=True)
class ExpiryNotice:
    notice_id: str
    resource_id: str
    kind: str
    day: date
    creator_seq: int
    text: str
    dashboard_url: str
    # 서버가 기록한 만든 사람의 Discord 숫자 ID(D-120 ③). 없으면 멘션 없이 올린다(설계 6-2절).
    creator_discord_id: str | None = None
    # 글(`text`) 안에 적은 다른 멘션: 만든 사람의 다른 계정, 승인자, 관리자
    also_mention: tuple[str, ...] = ()
    # 운영 화면 링크 버튼의 이름. 있으면 `text`가 완성된 글이라 멘션과 주소를 덧붙이지 않는다
    link_button: str | None = None

    def __post_init__(self) -> None:
        if self.creator_discord_id is not None and not SNOWFLAKE.fullmatch(self.creator_discord_id):
            raise ValueError("만든 사람 ID는 Discord 숫자 ID여야 합니다")
        if not all(SNOWFLAKE.fullmatch(person) for person in self.also_mention):
            raise ValueError("멘션할 사람 ID는 Discord 숫자 ID여야 합니다")

    @property
    def allowed_mentions(self) -> dict:
        # parse: []는 그대로 두고 적어 둔 사람만 연다. 본문 속 @everyone 등은 호출되지 않는다.
        people = list(dict.fromkeys(person for person in (self.creator_discord_id, *self.also_mention) if person))
        return {"parse": [], "users": people} if people else {"parse": []}

    @property
    def components(self) -> list[dict]:
        """운영 화면으로 가는 링크 버튼. 누름이 서버로 오지 않아 서명 검사 없이 쓸 수 있다."""
        if self.link_button is None:
            return []
        return [{"type": 1, "components": [{"type": 2, "style": 5, "label": self.link_button, "url": self.dashboard_url}]}]

    def render(self, notice_id: str) -> str:
        mention = f"<@{self.creator_discord_id}> " if self.creator_discord_id else ""
        content = (f"{self.text}\n-# 알림 ID: {notice_id}" if self.link_button is not None
                   else f"{mention}{self.text}\n운영 화면: {self.dashboard_url}\n알림 ID: {notice_id}")
        if len(content) > MAX_CONTENT:
            raise ValueError("Discord 알림이 메시지 길이 한도를 넘었습니다")
        return content


@dataclass(frozen=True)
class Destination:
    channel_id: str
    recipient_id: str | None = None
    is_dm: bool = False
    # 승인자 채널이 없어 팀 채널로 대신 보낸다. 알림 키가 달라, 이 채널이 나중에 승인자 채널이 되어도 승인자 채널에 전달한 기록으로 세지 않는다
    stand_in: bool = False

    def __post_init__(self) -> None:
        if not SNOWFLAKE.fullmatch(self.channel_id):
            raise ValueError("채널 ID는 Discord 숫자 ID여야 합니다")
        if self.recipient_id is not None and not SNOWFLAKE.fullmatch(self.recipient_id):
            raise ValueError("수신자 ID는 Discord 숫자 ID여야 합니다")
        if self.is_dm and self.recipient_id is None:
            raise ValueError("DM의 수신자 ID가 필요합니다")
        if self.is_dm and self.stand_in:
            raise ValueError("DM은 승인자 채널을 대신할 수 없습니다")

    @property
    def key(self) -> str:
        return f"dm:{self.recipient_id}" if self.is_dm else f"{'team' if self.stand_in else 'channel'}:{self.channel_id}"


def told_link_version(notice: ExpiryNotice, destination: Destination, link_version: int | None) -> int | None:
    """전달 기록에 남길 연결 버전. 채널 알림은 담당자를 멘션할 때만 남긴다. DM은 받는 사람이 정해져 있어 그대로 남긴다."""
    return link_version if destination.is_dm or notice.creator_discord_id is not None else None


@dataclass(frozen=True)
class DeliveryRecord:
    notice_id: str
    channel_id: str
    state: DeliveryState
    message_id: str | None
    response_code: int | None
    sent_at: datetime | None


@dataclass(frozen=True)
class Claim:
    record: DeliveryRecord
    token: str | None
    search_from: datetime | None = None


class NotificationTransport(Transport, Protocol):
    @property
    def post_timeout(self) -> timedelta:
        """Maximum elapsed time for a POST to return or raise TransportError.

        The transport must enforce this bound across the entire request, including
        connection setup and reading the response. A socket idle timeout alone
        does not satisfy this contract.
        """


class HistoryLookup(Protocol):
    def __call__(self, channel_id: str, notice_id: str, since: datetime) -> tuple[str, datetime] | None:
        """Return a matching bot message and its time, or None after a complete, authorized search.

        Raise TransportError for missing permissions, partial results or any other uncertainty.
        """


REVIEW_OFFSETS = tuple(timedelta(minutes=minutes) for minutes in (5, 15, 30))


def rename_legacy_column(db: sqlite3.Connection, table: str, old: str, new: str) -> None:
    """Rename a column that a database file made before the rename still has under its old name.

    Does nothing when the table does not exist yet, already has the new name, or never had the old one.
    The names are code constants, never user input; anything else is refused.

    Two workers may open the same old file at once, so the check and the rename run under one write lock
    (BEGIN IMMEDIATE): the second worker waits, then sees the new name and does nothing. A lazy transaction
    the caller already holds would not hold that lock, so the call is refused inside any transaction.
    """
    if not (table.isidentifier() and old.isidentifier() and new.isidentifier()):
        raise ValueError("table and column names must be plain identifiers")
    if db.in_transaction:
        raise RuntimeError("rename_legacy_column must be called outside a transaction")
    db.execute("BEGIN IMMEDIATE")
    try:
        columns = {row[1] for row in db.execute(f"PRAGMA table_info({table})")}
        if old in columns and new not in columns:
            db.execute(f"ALTER TABLE {table} RENAME COLUMN {old} TO {new}")
    except BaseException:
        db.rollback()
        raise
    db.commit()


class DeliveryStore:
    """An on-disk database shared by delivery workers."""

    def __init__(self, database: Path) -> None:
        self.database = database
        with closing(self._connect()) as db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS notification_delivery (
                    resource_id TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    day TEXT NOT NULL,
                    creator_seq INTEGER NOT NULL,
                    destination TEXT NOT NULL,
                    notice_id TEXT NOT NULL,
                    channel_id TEXT NOT NULL,
                    state TEXT NOT NULL,
                    token TEXT,
                    search_from REAL,
                    available_at REAL NOT NULL,
                    message_id TEXT,
                    response_code INTEGER,
                    sent_at REAL,
                    PRIMARY KEY (resource_id, kind, day, creator_seq, destination)
                )
            """)
            rename_legacy_column(db, "notification_delivery", "assignment_number", "creator_seq")

            db.execute("""
                CREATE TABLE IF NOT EXISTS notification_review (
                    channel_id TEXT NOT NULL, notice_id TEXT NOT NULL,
                    started_at REAL NOT NULL, operator_at REAL,
                    PRIMARY KEY (channel_id, notice_id)
                )
            """)

            db.execute("""
                CREATE UNIQUE INDEX IF NOT EXISTS notification_claim
                ON notification_delivery(token) WHERE token IS NOT NULL
            """)
            db.execute("""
                CREATE UNIQUE INDEX IF NOT EXISTS notification_channel_notice
                ON notification_delivery(channel_id, notice_id)
            """)

    def _connect(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.database, timeout=5)
        db.row_factory = sqlite3.Row
        return db

    @staticmethod
    def _record(row: sqlite3.Row) -> DeliveryRecord:
        sent_at = row["sent_at"]
        return DeliveryRecord(
            row["notice_id"], row["channel_id"], DeliveryState(row["state"]),
            row["message_id"], row["response_code"],
            datetime.fromtimestamp(sent_at, timezone.utc) if sent_at is not None else None,
        )

    @staticmethod
    def _key(notice: ExpiryNotice, destination: Destination) -> tuple[str, str, str, int, str]:
        return notice.resource_id, notice.kind, notice.day.isoformat(), notice.creator_seq, destination.key

    def claim(
        self, notice: ExpiryNotice, destination: Destination, now: datetime,
        lease: timedelta, confirmation_delay: timedelta, *, review_deadline: datetime | None = None,
    ) -> Claim:
        key = self._key(notice, destination)
        condition = "resource_id=? AND kind=? AND day=? AND creator_seq=? AND destination=?"
        token = uuid4().hex
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(f"SELECT * FROM notification_delivery WHERE {condition}", key).fetchone()
            if row is not None:
                if row["state"] == DeliveryState.DELIVERED:
                    return Claim(self._record(row), None)
                review_key = (row["channel_id"], row["notice_id"])
                if db.execute("""SELECT 1 FROM notification_review
                    WHERE channel_id=? AND notice_id=? AND operator_at IS NOT NULL""", review_key).fetchone():
                    return Claim(self._record(row), None)
                if (row["state"] == DeliveryState.NEEDS_CHECK
                        and review_deadline is not None and now >= review_deadline):
                    db.execute("""INSERT INTO notification_review VALUES (?,?,?,?)
                        ON CONFLICT(channel_id, notice_id) DO UPDATE SET operator_at=excluded.operator_at
                        WHERE operator_at IS NULL""", (*review_key, now.timestamp(), now.timestamp()))
                    return Claim(self._record(row), None)
                if row["available_at"] > now.timestamp():
                    return Claim(self._record(row), None)

            search_from = None
            if row is not None and row["state"] in (DeliveryState.SENDING, DeliveryState.NEEDS_CHECK):
                search_from = datetime.fromtimestamp(row["search_from"], timezone.utc)

            # Expiry allows recovery only after the previous worker's lease and a settling period.
            available_at = (now + lease + confirmation_delay).timestamp()
            if row is None:
                inserted = db.execute("""
                    INSERT INTO notification_delivery
                        (resource_id, kind, day, creator_seq, destination, notice_id,
                         channel_id, state, token, search_from, available_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(channel_id, notice_id) DO NOTHING
                """, (*key, notice.notice_id, destination.channel_id,
                      DeliveryState.SENDING, token, now.timestamp(), available_at))
                if inserted.rowcount == 0:
                    raise ValueError("같은 채널에서 알림 ID를 다른 알림에 사용할 수 없습니다")
            else:
                db.execute(f"""
                    UPDATE notification_delivery
                    SET state=?, token=?, search_from=?, available_at=?
                    WHERE {condition}
                """, (DeliveryState.SENDING, token, (search_from or now).timestamp(), available_at, *key))
            row = db.execute(f"SELECT * FROM notification_delivery WHERE {condition}", key).fetchone()
            return Claim(self._record(row), token, search_from)

    def start_send(
        self, token: str, now: datetime, lease: timedelta, confirmation_delay: timedelta,
    ) -> bool:
        # Give the bounded POST its own full lease after any history or permission checks.
        with closing(self._connect()) as db, db:
            result = db.execute("""
                UPDATE notification_delivery SET available_at=?
                WHERE token=? AND state=? AND available_at>?
            """, (
                (now + lease + confirmation_delay).timestamp(),
                token, DeliveryState.SENDING, (now + confirmation_delay).timestamp(),
            ))
            return result.rowcount == 1

    def finish(
        self, notice: ExpiryNotice, destination: Destination, token: str,
        state: DeliveryState, available_at: datetime, *,
        message_id: str | None = None, response_code: int | None = None, sent_at: datetime | None = None,
        review_now: datetime | None = None, review_deadline: datetime | None = None,
    ) -> DeliveryRecord:
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            if state == DeliveryState.NEEDS_CHECK and review_now is not None and review_deadline is not None:
                active = db.execute("""SELECT channel_id, notice_id FROM notification_delivery
                    WHERE token=? AND state=?""", (token, DeliveryState.SENDING)).fetchone()
                if active is not None:
                    available_at = self._schedule_review(db, active, review_now, review_deadline)
            db.execute("""
                UPDATE notification_delivery
                SET state=?, token=NULL, available_at=?, message_id=?, response_code=?, sent_at=?
                WHERE token=? AND state=?
            """, (
                state, available_at.timestamp(), message_id, response_code,
                sent_at.timestamp() if sent_at is not None else None, token, DeliveryState.SENDING,
            ))
            row = db.execute("""
                SELECT * FROM notification_delivery
                WHERE resource_id=? AND kind=? AND day=? AND creator_seq=? AND destination=?
            """, self._key(notice, destination)).fetchone()
            return self._record(row)

    @staticmethod
    def _schedule_review(
        db: sqlite3.Connection, delivery: sqlite3.Row, now: datetime, deadline: datetime,
    ) -> datetime:
        key = (delivery["channel_id"], delivery["notice_id"])
        db.execute("INSERT OR IGNORE INTO notification_review VALUES (?,?,?,NULL)", (*key, now.timestamp()))
        review = db.execute("""SELECT started_at FROM notification_review
            WHERE channel_id=? AND notice_id=?""", key).fetchone()
        started = datetime.fromtimestamp(review["started_at"], timezone.utc)
        next_check = next((started + offset for offset in REVIEW_OFFSETS if started + offset > now), None)
        if next_check is None or now >= deadline:
            db.execute("""UPDATE notification_review SET operator_at=?
                WHERE channel_id=? AND notice_id=? AND operator_at IS NULL""", (now.timestamp(), *key))
            return now
        return min(next_check, deadline)

    def operator_review_at(self, channel_id: str, notice_id: str) -> datetime | None:
        with closing(self._connect()) as db:
            row = db.execute("""SELECT operator_at FROM notification_review
                WHERE channel_id=? AND notice_id=?""", (channel_id, notice_id)).fetchone()
            if row is None or row["operator_at"] is None:
                return None
            return datetime.fromtimestamp(row["operator_at"], timezone.utc)

    def get(self, notice: ExpiryNotice, destination: Destination) -> DeliveryRecord | None:
        with closing(self._connect()) as db:
            row = db.execute("""
                SELECT * FROM notification_delivery
                WHERE resource_id=? AND kind=? AND day=? AND creator_seq=? AND destination=?
            """, self._key(notice, destination)).fetchone()
            return self._record(row) if row is not None else None


class NotificationDelivery:
    """Send one pre-routed notice. The caller supplies a bounded transport and history lookup."""

    def __init__(
        self, store: DeliveryStore, transport: NotificationTransport, lookup: HistoryLookup,
        can_view: Callable[[Destination], bool], now: Callable[[], datetime],
        *, lease: timedelta, confirmation_delay: timedelta, retry_delay: timedelta,
    ) -> None:
        post_timeout = getattr(transport, "post_timeout", None)
        if not isinstance(post_timeout, timedelta) or not timedelta(0) < post_timeout < lease:
            raise ValueError("전송 전체 제한 시간은 양수이고 전송 선점 임대보다 짧아야 합니다")
        if min(confirmation_delay, retry_delay) <= timedelta(0):
            raise ValueError("확인 대기와 재시도 간격은 양수여야 합니다")
        self.store = store
        self.transport = transport
        self.lookup = lookup
        self.can_view = can_view
        self.now = now
        self.lease = lease
        self.confirmation_delay = confirmation_delay
        self.retry_delay = retry_delay

    def deliver(
        self, notice: ExpiryNotice, destination: Destination, *, retry_on_history_miss: bool = True, look_only: bool = False,
        review_deadline: datetime | None = None, team_id: str | None = None, resource_no: int | None = None,
        link_version: int | None = None, response_gen: int | None = None,
    ) -> DeliveryRecord:
        """team_id·resource_no·link_version·response_gen은 공용 DB 저장소만 받는다. 넘긴 것만 저장소에 전달한다.

        `look_only`는 보냈는지 모르는 앞 전송을 채널에서 찾기만 한다. 없으면 「전달 안 됨」으로 적고, 어느 경우에도 보내지 않는다.
        """
        if resource_no is not None and notice.resource_id != resource_ref(resource_no):
            raise ValueError("등록한 자원의 알림은 resource_id가 resource:<resource_no>여야 합니다")
        shared = {key: value for key, value in (("team_id", team_id), ("resource_no", resource_no),
                                                ("link_version", link_version), ("response_gen", response_gen))
                  if value is not None}
        if not notice.notice_id.strip() or notice.notice_id.splitlines() != [notice.notice_id]:
            raise ValueError("알림 ID는 비어 있지 않은 한 줄이어야 합니다")
        notice.render(notice.notice_id)
        claim = self.store.claim(
            notice, destination, self.now(), self.lease, self.confirmation_delay, review_deadline=review_deadline,
            **shared,
        )
        token = claim.token
        if token is None:
            return claim.record

        if claim.search_from is not None:
            try:
                found = self.lookup(claim.record.channel_id, claim.record.notice_id, claim.search_from)
            except TransportError:
                return self._finish(notice, destination, token, DeliveryState.NEEDS_CHECK, review_deadline=review_deadline)
            if found is not None:
                message_id, sent_at = found
                if not SNOWFLAKE.fullmatch(message_id):
                    return self._finish(notice, destination, token, DeliveryState.NEEDS_CHECK, review_deadline=review_deadline)
                return self.store.finish(
                    notice, destination, token, DeliveryState.DELIVERED,
                    self.now(), message_id=message_id, sent_at=sent_at,
                )

            if look_only:
                return self._finish(notice, destination, token, DeliveryState.FAILED)
            if not retry_on_history_miss or review_deadline is not None:
                return self._finish(notice, destination, token, DeliveryState.NEEDS_CHECK, review_deadline=review_deadline)

        if look_only:                                    # 그사이 다른 실행기가 「전달 안 됨」으로 끝냈다
            return self._finish(notice, destination, token, DeliveryState.FAILED)
        # A stored DM key points to the original channel for the lifetime of the record.
        if claim.record.channel_id != destination.channel_id:
            return self._finish(notice, destination, token, DeliveryState.FAILED)
        try:
            can_send = destination.is_dm or self.can_view(destination)
        except TransportError:
            can_send = False
        if not can_send:
            return self._finish(notice, destination, token, DeliveryState.FAILED)

        try:
            content = notice.render(claim.record.notice_id)
        except ValueError:
            return self._finish(notice, destination, token, DeliveryState.FAILED)
        sent_version = told_link_version(notice, destination, link_version)
        if not self.store.start_send(token, self.now(), self.lease, self.confirmation_delay,
                                     **({} if sent_version is None else {"link_version": sent_version})):
            return self.store.get(notice, destination) or claim.record

        try:
            code, body = self.transport.request(
                "POST", f"/channels/{destination.channel_id}/messages",
                body={"content": content, "allowed_mentions": notice.allowed_mentions,
                      **({"components": notice.components} if notice.components else {})},
            )
        except TransportError:
            return self._finish(notice, destination, token, DeliveryState.NEEDS_CHECK, review_deadline=review_deadline)

        message_id = body.get("id") if isinstance(body, dict) else None
        if code in (200, 201) and isinstance(message_id, str) and SNOWFLAKE.fullmatch(message_id):
            now = self.now()
            return self.store.finish(
                notice, destination, token, DeliveryState.DELIVERED, now,
                message_id=message_id, response_code=code, sent_at=now,
            )
        if 400 <= code < 500:
            return self._finish(notice, destination, token, DeliveryState.FAILED, code)
        return self._finish(notice, destination, token, DeliveryState.NEEDS_CHECK, code, review_deadline=review_deadline)

    def _finish(
        self, notice: ExpiryNotice, destination: Destination, token: str,
        state: DeliveryState, code: int | None = None, *, review_deadline: datetime | None = None,
    ) -> DeliveryRecord:
        delay = self.confirmation_delay if state == DeliveryState.NEEDS_CHECK else self.retry_delay
        now = self.now()
        return self.store.finish(
            notice, destination, token, state, now + delay, response_code=code,
            review_now=now, review_deadline=review_deadline,
        )
