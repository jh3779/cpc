"""Discord 알림 전달 기록을 공용 DB의 `bot_deliveries`에 둔다. `DeliveryStore`와 같은 동작이라 `NotificationDelivery`가 그대로 쓴다.

알림 ID(`alert_id`)는 표 전체에서 하나다. 지금 SQLite 저장소와 달리 채널이 달라도 같은 ID를 다시 쓰지 못한다.
팀·자원 번호, 연결 버전, 응답 세대는 알림 내용만으로 알 수 없어 보내는 쪽이 넘길 때만 적는다. 만료 응답 코드(`discord_responses`)는 아직 옛 SQLite 표를 직접 읽으므로
서비스에는 연결하지 않았다.
"""
import json
from datetime import datetime, timedelta
from uuid import uuid4

from .db import Database, Duplicate, timestamp
from .discord_notifications import (
    REVIEW_OFFSETS, Claim, DeliveryRecord, DeliveryState, Destination, ExpiryNotice, told_link_version,
)


def alert_key(resource_id, kind, day, creator_seq, destination_key):
    """한 알림은 한 행(봇 설계 6-1절의 알림 키). 이전 코드와 보내는 코드가 같은 규칙을 써야 다시 보내지 않는다."""
    return json.dumps([resource_id, kind, day, creator_seq, destination_key], ensure_ascii=True, separators=(",", ":"))


def first_link_alert_key(github_id, link_version, kind, team_id, team_channel_id):
    """첫 연결 팀 경고의 알림 키(봇 설계 6-1절: CPC 계정·연결 정보 버전·종류·팀 ID·팀 채널 ID).

    두 팀이 같은 채널을 써도 팀마다 한 행이다(D-145). 첫 값이 숫자라 일반 알림 키(첫 값이 글자)와 겹치지 않는다.
    """
    return json.dumps([github_id, link_version, kind, team_id, team_channel_id], ensure_ascii=True, separators=(",", ":"))


def channel_alert_id(notice_id: str, channel_id: str) -> str:
    """이전한 기록 가운데 채널만 다른 같은 알림 ID를 담는 값. 알림 ID는 한 줄이라 줄바꿈이 겹치지 않는다."""
    return f"{notice_id}\n{channel_id}"


class SharedDeliveryStore:
    def __init__(self, database: Database) -> None:
        self.database = database

    @staticmethod
    def _key(notice: ExpiryNotice, destination: Destination) -> str:
        return alert_key(notice.resource_id, notice.kind, notice.day.isoformat(), notice.creator_seq, destination.key)

    @staticmethod
    def _record(row) -> DeliveryRecord:
        sent_at = row["sent_at"]
        return DeliveryRecord(
            row["alert_id"].split("\n")[0], row["channel_id"], DeliveryState(row["state"]), row["message_id"], row["response_code"],
            datetime.fromisoformat(sent_at) if sent_at else None,
        )

    @staticmethod
    def _row(tx, column, value, *, lock=False):
        return tx.one(f"SELECT * FROM bot_deliveries WHERE {column} = ?" + (tx.for_update if lock else ""), (value,))

    def claim(
        self, notice: ExpiryNotice, destination: Destination, now: datetime,
        lease: timedelta, confirmation_delay: timedelta, *, review_deadline: datetime | None = None,
        team_id: str | None = None, resource_no: int | None = None,
        link_version: int | None = None, response_gen: int | None = None,
    ) -> Claim:
        """team_id·resource_no·link_version·response_gen은 새 행을 만들 때만 적는다. 이미 있는 행은 바꾸지 않는다.

        연결 버전은 새 메시지를 보내기 직전에 `start_send`가 그 전송의 값으로 다시 적는다. 무응답 삭제는 이 값으로
        담당자에게 알렸는지 본다.
        """
        link_version = told_link_version(notice, destination, link_version)
        key, token = self._key(notice, destination), uuid4().hex
        # 만료 알림은 앞선 실행기의 임대와 확인 대기가 지난 뒤에만 다시 잡는다
        available_at = timestamp(now + lease + confirmation_delay)
        # 새 행은 읽지 않고 바로 넣는다 — MySQL에서 없는 행을 잠그고 넣으면 두 실행기가 교착한다
        try:
            with self.database.transaction() as tx:
                tx.insert(
                    "bot_deliveries", alert_id=notice.notice_id, alert_key=key, kind=notice.kind,
                    team_id=team_id, resource_no=resource_no, link_version=link_version, response_gen=response_gen,
                    expires_on=notice.day.isoformat(), creator_seq=notice.creator_seq,
                    channel_id=destination.channel_id, discord_user_id=destination.recipient_id,
                    state=DeliveryState.SENDING, claim_owner=token, claimed_at=timestamp(now),
                    first_claimed_at=timestamp(now), available_at=available_at,
                )
                return Claim(self._record(self._row(tx, "alert_key", key)), token)
        except Duplicate:
            pass
        with self.database.transaction() as tx:
            row = self._row(tx, "alert_key", key, lock=True)
            if row is None:
                raise ValueError("알림 ID를 다른 알림에 다시 사용할 수 없습니다")
            if row["state"] == DeliveryState.DELIVERED or row["escalated_at"]:
                return Claim(self._record(row), None)
            if row["state"] == DeliveryState.NEEDS_CHECK and review_deadline is not None and now >= review_deadline:
                tx.execute("UPDATE bot_deliveries SET check_started_at = COALESCE(check_started_at, ?), "
                           "escalated_at = ? WHERE alert_key = ?", (timestamp(now), timestamp(now), key))
                return Claim(self._record(row), None)
            if datetime.fromisoformat(row["available_at"]) > now:
                return Claim(self._record(row), None)
            search_from, claimed_at = None, timestamp(now)
            if row["state"] in (DeliveryState.SENDING, DeliveryState.NEEDS_CHECK):       # 먼저 채널에서 찾는다. 다시 보내면 `start_send`가 적는다
                search_from, claimed_at = datetime.fromisoformat(row["first_claimed_at"]), row["claimed_at"] or row["first_claimed_at"]
            tx.execute("UPDATE bot_deliveries SET state = ?, claim_owner = ?, claimed_at = ?, "
                       "first_claimed_at = COALESCE(first_claimed_at, ?), available_at = ? WHERE alert_key = ?",
                       (DeliveryState.SENDING, token, claimed_at, timestamp(now), available_at, key))
            return Claim(self._record(self._row(tx, "alert_key", key)), token, search_from)

    def start_send(self, token: str, now: datetime, lease: timedelta, confirmation_delay: timedelta, *,
                   link_version: int | None = None) -> bool:
        """새 메시지를 보내기 직전에 부른다. 이번 전송의 연결 버전을 적고, 담당자를 멘션하지 않으면(None) 비운다.

        앞선 메시지를 채널 기록에서 찾아 복구할 때는 부르지 않으므로 그 메시지를 보낼 때 적은 값이 남는다.
        """
        with self.database.transaction() as tx:
            found = self._row(tx, "claim_owner", token)    # 색인이 없는 칸은 잠그지 않고 기본 키로 다시 잠근다
            row = found and self._row(tx, "alert_id", found["alert_id"], lock=True)
            if (not row or row["claim_owner"] != token or row["state"] != DeliveryState.SENDING
                    or datetime.fromisoformat(row["available_at"]) <= now + confirmation_delay):
                return False
            tx.execute("UPDATE bot_deliveries SET claimed_at = ?, available_at = ?, link_version = ? WHERE alert_id = ?",
                       (timestamp(now), timestamp(now + lease + confirmation_delay), link_version, row["alert_id"]))
            return True

    def finish(
        self, notice: ExpiryNotice, destination: Destination, token: str,
        state: DeliveryState, available_at: datetime, *,
        message_id: str | None = None, response_code: int | None = None, sent_at: datetime | None = None,
        review_now: datetime | None = None, review_deadline: datetime | None = None,
    ) -> DeliveryRecord:
        key = self._key(notice, destination)
        with self.database.transaction() as tx:
            row = self._row(tx, "alert_key", key, lock=True)
            if row["claim_owner"] == token and row["state"] == DeliveryState.SENDING:
                if state == DeliveryState.NEEDS_CHECK and review_now is not None and review_deadline is not None:
                    available_at = self._schedule_review(tx, row, review_now, review_deadline)
                tx.execute(
                    "UPDATE bot_deliveries SET state = ?, claim_owner = NULL, available_at = ?, message_id = ?, "
                    "response_code = ?, sent_at = ? WHERE alert_key = ?",
                    (state, timestamp(available_at), message_id, response_code,
                     timestamp(sent_at) if sent_at is not None else None, key))
                row = self._row(tx, "alert_key", key)
            return self._record(row)

    @staticmethod
    def _schedule_review(tx, row, now: datetime, deadline: datetime) -> datetime:
        started = datetime.fromisoformat(row["check_started_at"]) if row["check_started_at"] else now
        next_check = next((started + offset for offset in REVIEW_OFFSETS if started + offset > now), None)
        escalate = next_check is None or now >= deadline
        tx.execute("UPDATE bot_deliveries SET check_started_at = ?, escalated_at = ? WHERE alert_id = ?",
                   (timestamp(started), timestamp(now) if escalate else row["escalated_at"], row["alert_id"]))
        return now if escalate else min(next_check, deadline)

    def operator_review_at(self, channel_id: str, notice_id: str) -> datetime | None:
        with self.database.transaction() as tx:
            row = tx.one("SELECT * FROM bot_deliveries WHERE alert_id IN (?, ?) AND channel_id = ?",
                         (notice_id, channel_alert_id(notice_id, channel_id), channel_id))
            if row is None or not row["escalated_at"]:
                return None
            return datetime.fromisoformat(row["escalated_at"])

    def get(self, notice: ExpiryNotice, destination: Destination) -> DeliveryRecord | None:
        with self.database.transaction() as tx:
            row = self._row(tx, "alert_key", self._key(notice, destination))
            return self._record(row) if row is not None else None
