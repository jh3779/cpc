"""만료 응답 저장소의 공용 DB판(봇 설계 5-2절, ERD 9-2~9-6절). `discord_responses.ResponseStore`를 옮기는 중이다.

- 자원은 `resources`에 등록한 번호로 가리킨다(`resource:<resource_no>`). 계정은 GitHub 번호를 적은 글자다.
- 여기까지: 전달 보고, 봇 생존 기록, 담당 조회·변경, 버튼 발급과 누름, 무응답 삭제의 근거와 팀 채널 재알림.
  실행 확정·삭제 시작·예약·복구는 삭제 실행을 옮길 때 한다.
- 무응답의 근거는 승인자 채널에 전달된 만료 당일 알림(`expiry_day`)이다. 그 알림의 `day`는 보낸 날이 아니라
  자원의 만료일이다(담당이 바뀌어 다시 보낸 안내도 같다). 보낼 때 담당의 `users.link_version`을 함께 적어야 하고,
  담당의 Discord 연결이 바뀌어 버전이 달라졌거나 확인을 마친 연결이 없으면 근거로 쓰지 않는다(4절·6-1절).
- 버튼은 알림에 묶는다(`bot_buttons.alert_id`). 누를 수 있는지는 누를 때 확인한다(5-2절) — 그 자원의 팀원이어야 하고,
  연장·유지는 승인자만이다. 선택은 `extend:<1~30>`·`keep`·`stop`으로 적는다.
- 실행 확정·삭제 시작·예약은 허가 표의 저장소 위에서 따로 만든다. 여기서는 허가 표를 읽기만 한다.
- 아직 실제 누름 경로에 연결하지 않았다(`discord_watchdog`이 옛 저장소를 쓴다).
"""
from __future__ import annotations

import json
import re
import secrets
from collections.abc import Callable
from datetime import date, datetime, time, timedelta, timezone
from typing import NamedTuple

from .db import Database, Duplicate
from .discord_delivery_shared import timestamp
from .discord_notifications import (
    DeliveryRecord, DeliveryState, Destination, ExpiryNotice, NotificationDelivery, resource_ref,
)
from .discord_responses import LinkedAccount, ResponseResult
from .permit import PermitKind, PermitState

_ID = re.compile(r"[0-9]{15,20}")
_RESOURCE = re.compile(r"resource:([1-9][0-9]{0,17})")
_ACCOUNT = re.compile(r"[1-9][0-9]{0,17}")
_BUTTON = re.compile(r"cpc:expiry:[A-Za-z0-9_-]{22}")
_CHOICE = re.compile(r"keep|stop|extend:(?:[1-9]|[12][0-9]|30)")
_EPOCH_MS = 1420070400000
_KST = timezone(timedelta(hours=9))


def resource_number(reference: str) -> int | None:
    """`resource:<번호>`의 번호. 그 모양이 아니면 None."""
    match = _RESOURCE.fullmatch(reference) if isinstance(reference, str) else None
    return int(match[1]) if match else None


def _approval_of(targets: str | None, number: int) -> str | None:
    """승인 회차의 대상(`decisions.targets`)에 이 자원이 있으면 "approved", 없으면 None, 알 수 없으면 "unknown".

    요청 자원의 일부만 승인할 수 있다. `[{"resource_no": 1, ...}]`로 읽고, 비었거나 한 항목이라도 읽을 수 없으면
    없다고 단정하지 않는다.
    """
    try:
        items = json.loads(targets)
    except (TypeError, ValueError):
        return "unknown"
    numbers = [item.get("resource_no") if isinstance(item, dict) else None for item in items] \
        if isinstance(items, list) else []
    numbers = [value if type(value) is int else None for value in numbers]
    if number in numbers:
        return "approved"
    return "unknown" if not numbers or None in numbers else None


def tag_day_of(expires_at: datetime) -> date:
    """만료 시각이 가리키는 `expires` 태그의 날짜. 태그는 한국 시간으로 그날 끝까지 유효하다(봇 설계 4절)."""
    return (expires_at - timedelta(microseconds=1)).astimezone(_KST).date()


def end_of_day(day: date) -> datetime:
    """`expires` 태그의 날짜가 끝나는 시각(다음 날 0시 KST)."""
    return datetime.combine(day + timedelta(days=1), time(), _KST)


def unattended_deadline(expired_at: datetime, sent_at: datetime) -> datetime:
    """무응답 삭제의 마감(D-120 ④). 만료 + 72시간과 당일 알림 전달 + 48시간 가운데 늦은 쪽."""
    return max(expired_at + timedelta(hours=72), sent_at + timedelta(hours=48))


class UnattendedBasis(NamedTuple):
    """응답이 없으면 지울 수 있게 되는 근거. `alert_id`는 허가에 적을 만료 알림이다."""

    alert_id: str
    expiry_day: date
    sent_at: datetime
    deadline: datetime


class SharedResponseStore:
    def __init__(
        self, database: Database, *, now: Callable[[], datetime],
        account_of: Callable[[str], LinkedAccount | None] = lambda _: None,
        is_approver: Callable[[str], bool] = lambda _: False,
        is_team_member: Callable[[str, str], bool] | None = None,
        buttons_enabled: bool = False,
    ) -> None:
        self.database = database
        self.now = now
        self.account_of = account_of
        self.is_approver = is_approver
        self.is_team_member = is_team_member
        self.buttons_enabled = buttons_enabled  # D-120: HTTP 수신 전환 전에는 알림에 동작 버튼을 두지 않는다

    def issue_button(self, alert_id: str, choice: str, *, expires: datetime) -> str:
        """서비스가 발급한 값만 버튼에 넣는다. 자원·담당 번호·응답 세대는 알림 행에서 읽는다."""
        if not self.buttons_enabled:
            raise ValueError("buttons are not enabled before the HTTP-receive transition")
        if not isinstance(choice, str) or not _CHOICE.fullmatch(choice):
            raise ValueError("choice는 keep, stop, extend:<1~30> 가운데 하나입니다")
        if expires.tzinfo is None or expires <= self.now():
            raise ValueError("invalid button")
        token = "cpc:expiry:" + secrets.token_urlsafe(16)
        with self.database.transaction() as tx:
            alert = tx.one("SELECT resource_no, creator_seq, response_gen FROM bot_deliveries WHERE alert_id = ?",
                           (alert_id,))
            if alert is None or None in (alert["resource_no"], alert["creator_seq"], alert["response_gen"]):
                raise ValueError("버튼을 둘 수 있는 자원 알림이 아닙니다")
            tx.insert("bot_buttons", token=token, alert_id=alert_id, choice=choice, expires_at=timestamp(expires))
        return token

    def press(self, button: str, discord_id: str, interaction_id: str) -> ResponseResult:
        if not isinstance(button, str) or not _BUTTON.fullmatch(button):
            return ResponseResult("unknown_button")
        if not isinstance(discord_id, str) or not _ID.fullmatch(discord_id):
            return ResponseResult("unlinked")
        if not isinstance(interaction_id, str) or not _ID.fullmatch(interaction_id) or int(interaction_id) >= 1 << 64:
            return ResponseResult("stale")
        now = self.now()
        age_ms = int(now.timestamp() * 1000) - (_EPOCH_MS + (int(interaction_id) >> 22))
        if not -1000 <= age_ms < 3000:          # 5-2절 2단계: 3초가 지났거나 1초 넘게 앞선 누름은 버린다
            return ResponseResult("stale")
        with self.database.transaction() as tx:
            found = tx.one("SELECT * FROM bot_buttons WHERE token = ?", (button,))
            if found is None or found["alert_id"] is None or not _CHOICE.fullmatch(found["choice"] or ""):
                return ResponseResult("unknown_button")
            alert = tx.one("SELECT * FROM bot_deliveries WHERE alert_id = ?", (found["alert_id"],))
        if now >= datetime.fromisoformat(found["expires_at"]):
            return ResponseResult("expired")
        if alert is None or None in (alert["resource_no"], alert["creator_seq"], alert["response_gen"]):
            return ResponseResult("response_changed")    # 옮긴 기록처럼 견줄 값이 없으면 받지 않는다
        number, choice = alert["resource_no"], found["choice"]
        reference = resource_ref(number)
        # 계정·권한 조회는 트랜잭션 밖에서 한다. 그쪽이 같은 DB를 쓰면 SQLite의 쓰기 잠금에 걸린다
        try:
            linked = self.account_of(discord_id)
            if linked is None or not _ACCOUNT.fullmatch(linked.account):
                return ResponseResult("unlinked")
            # DM 알림은 받은 사람의 그 연결만. 채널 알림에도 받는 사람이 적힐 수 있어 알림 키의 받는 곳으로 가른다
            if json.loads(alert["alert_key"])[-1].startswith("dm:") and (
                    alert["discord_user_id"] != discord_id or alert["link_version"] != linked.version):
                return ResponseResult("unlinked")
            account = linked.account
            if self.is_team_member is None or self.is_team_member(reference, account) is not True:
                return ResponseResult("not_allowed")
            approver = self.is_approver(account) is True
        except Exception:
            return ResponseResult("identity_unavailable")
        if choice != "stop" and not approver:
            return ResponseResult("not_allowed")
        return self._apply(alert, button, discord_id, interaction_id, int(account), choice, approver, now)

    def _apply(self, alert, button, discord_id, interaction_id, github_id, choice, approver, now) -> ResponseResult:
        number = alert["resource_no"]
        reference = resource_ref(number)
        counts = choice != "stop" or approver            # 승인자가 아닌 팀원의 중지는 삭제 판정에 들지 않는다
        with self.database.transaction() as tx:
            row = tx.one("SELECT * FROM resources WHERE resource_no = ?" + tx.for_update, (number,))
            if row is None or row["responsibility_seq"] != alert["creator_seq"]:
                return ResponseResult("creator_changed")
            if tx.one("SELECT github_id FROM users WHERE github_id = ?", (github_id,)) is None:
                return ResponseResult("unlinked")
            generation = row["response_gen"]
            prior = tx.one("SELECT resource_no, github_id, choice FROM responses WHERE interaction_id = ?",
                           (interaction_id,))
            if prior is not None:
                same = (prior["resource_no"], prior["github_id"], prior["choice"]) == (number, github_id, choice)
                return (ResponseResult("duplicate", reference, generation) if same
                        else ResponseResult("interaction_conflict", reference))
            permit_id, state = self._holding_permit(tx, number)
            if state in (PermitState.DELETING, PermitState.UNKNOWN):
                return ResponseResult("already_deleting", reference)

            def record(*, applied: bool, blocks: bool = False, permit: str | None = None) -> None:
                tx.insert("responses", interaction_id=interaction_id, channel="discord", alert_id=alert["alert_id"],
                          token=button, discord_user_id=discord_id, choice=choice, applied=int(applied),
                          responded_at=timestamp(now), resource_no=number, github_id=github_id, permit_id=permit,
                          blocks_auto_delete=int(blocks), responsibility_seq=row["responsibility_seq"])

            if not counts:
                record(applied=True)
                return ResponseResult("applied", reference, generation)
            if state == PermitState.CONFIRMED:           # 삭제 직전 확인이 이 늦은 응답을 보고 멈춘다
                record(applied=False, permit=permit_id)
                return ResponseResult("late", reference, generation)
            if choice == "stop":                         # 자동 삭제를 막기만 하므로 앞선 연장·유지 뒤에 눌러도 받는다
                record(applied=True, blocks=True)
                return ResponseResult("applied", reference, generation)
            if generation != alert["response_gen"]:      # 연장·유지끼리 겹친 경우의 정책은 미결정이다. 자동 적용하지 않는다
                return ResponseResult("response_changed", reference, generation)
            approval = self._delete_approval(tx, number, now)
            if approval is not None:
                return ResponseResult("delete_approved" if approval == "approved" else "approval_unknown",
                                      reference, generation)
            expires = None
            if choice != "keep":
                day = now.astimezone(_KST).date()
                if row["expires_at"]:
                    day = max(day, tag_day_of(datetime.fromisoformat(row["expires_at"])))
                expires = timestamp(end_of_day(day + timedelta(days=int(choice.partition(":")[2]))))
            # 유지면 유지 시각을, 연장이면 만료 시각을 적는다. 둘 다 비면 만료 시각을 모르는 자원이 된다(ERD 9-3절)
            tx.execute("UPDATE resources SET expires_at = ?, kept_at = ?, response_gen = ? WHERE resource_no = ?",
                       (expires, timestamp(now) if choice == "keep" else None, generation + 1, number))
            record(applied=True)
            return ResponseResult("applied", reference, generation + 1)

    def unattended_basis(
        self, resource_id: str, creator_seq: int, generation: int, *, approver_channel: Destination,
    ) -> UnattendedBasis | None:
        """무응답 삭제의 근거. 근거가 없거나 응답·승인이 있으면 None이다. 마감이 지났는지는 `deletion_ready`가 본다."""
        number = resource_number(resource_id)
        if number is None or approver_channel.is_dm:
            return None
        with self.database.transaction() as tx:
            return self._basis(tx, number, creator_seq, generation, approver_channel, self.now())

    def deletion_ready(
        self, resource_id: str, creator_seq: int, generation: int, *, approver_channel: Destination,
    ) -> bool:
        basis = self.unattended_basis(resource_id, creator_seq, generation, approver_channel=approver_channel)
        return basis is not None and self.now() >= basis.deadline

    def _basis(self, tx, number: int, creator_seq: int, generation: int, approver_channel: Destination,
               now: datetime) -> UnattendedBasis | None:
        """한 트랜잭션 안에서 근거를 읽는다. 자원 행을 잠그므로 누름·담당 변경과 차례로 처리된다."""
        unanswered = self._unanswered(tx, number, creator_seq, generation, approver_channel, now)
        return None if unanswered is None or unanswered[1] else unanswered[0]

    def _unanswered(self, tx, number: int, creator_seq: int, generation: int, approver_channel: Destination,
                    now: datetime) -> tuple[UnattendedBasis, str | None] | None:
        """승인자 채널에 전달됐고 아직 응답이 없는 당일 알림과, 자동 삭제를 보류하는 이유(보류가 아니면 None).

        팀 채널 재알림은 보류여도 보낸다(D-120 ③). 자동 삭제는 보류가 아닐 때만 한다. 태그 날짜 안에 담당자를
        멘션해 전달한 당일 알림이 하나도 없으면 보류한다(모듈 지도 설계안 5단계 ⑩, 봇 설계 4절).
        담당이 바뀌어 그 뒤에 다시 보낸 안내는 앞 담당에게 제때 전달됐으면 근거가 되고, 마감은 새 안내의 전달 시각으로 센다(⑪).
        """
        row = tx.one("SELECT * FROM resources WHERE resource_no = ?" + tx.for_update, (number,))
        if (row is None or row["responsibility_seq"] != creator_seq or row["response_gen"] != generation
                or row["expires_at"] is None):
            return None
        if tx.all("SELECT response_id FROM responses WHERE resource_no = ? AND responsibility_seq = ? "
                  "AND blocks_auto_delete = 1", (number, creator_seq)):
            return None
        approval = self._delete_approval(tx, number, now)
        if approval == "approved":                    # 사람이 승인한 삭제는 무응답이 아니다
            return None
        expired_at = datetime.fromisoformat(row["expires_at"])
        day = tag_day_of(expired_at)
        # 응답 세대가 빈 기록(옮긴 기록)은 아래 조건에서 빠진다
        evidence = tx.all(
            "SELECT alert_id, alert_key, sent_at, message_id, link_version, creator_seq FROM bot_deliveries "
            "WHERE resource_no = ? AND response_gen = ? AND kind = 'expiry_day' AND expires_on = ? "
            "AND channel_id = ? AND state = ?",
            (number, generation, day.isoformat(), approver_channel.channel_id, DeliveryState.DELIVERED))
        delivered = [(found, datetime.fromisoformat(found["sent_at"])) for found in evidence
                     if found["message_id"] and found["sent_at"]
                     and json.loads(found["alert_key"])[-1] == approver_channel.key]
        delivered = [(found, sent_at) for found, sent_at in delivered if sent_at <= now]
        # 연결 버전은 담당자를 멘션한 알림에만 있다
        on_time = any(found["link_version"] is not None and sent_at < end_of_day(day) for found, sent_at in delivered)
        restores = tx.all("SELECT resumed_at FROM db_restores")
        waiting = any(r["resumed_at"] is None for r in restores)
        resumed = max((datetime.fromisoformat(r["resumed_at"]) for r in restores if r["resumed_at"]), default=None)
        for found, sent_at in delivered:
            if found["creator_seq"] != creator_seq:
                continue
            held = None
            if waiting:                          # 복원한 DB에는 백업 뒤의 연장·응답·연결 변경이 없다(D-123 ⑨)
                held = "DB를 복원한 뒤 재개를 확인하지 않았습니다."
            elif resumed is not None and sent_at <= resumed:
                held = "DB 복원 뒤 재개를 확인하기 전에 보낸 알림입니다."
            elif not on_time:
                held = "만료일 안에 담당자에게 전달한 당일 알림이 없습니다."
            elif approval is not None or not self._owner_was_told(tx, row["responsible_github_id"], found["link_version"]):
                held = "담당자나 Discord 연결, 승인 상태를 확인하지 못했습니다."
            return UnattendedBasis(found["alert_id"], day, sent_at, unattended_deadline(expired_at, sent_at)), held
        return None

    @staticmethod
    def _owner_was_told(tx, github_id: int | None, link_version: int | None) -> bool:
        """담당이 있고, 확인을 마친 Discord 연결이 알림을 보낸 때와 같은가(봇 설계 4절·6-1절)."""
        if github_id is None or link_version is None:
            return False
        owner = tx.one("SELECT link_version FROM users WHERE github_id = ?", (github_id,))
        return owner["link_version"] == link_version and bool(tx.all(
            "SELECT discord_user_id FROM account_links WHERE github_id = ? AND verified_at IS NOT NULL", (github_id,)))

    def deliver_team_reminder(
        self, due_notice: ExpiryNotice, generation: int, *, summary: str, approver_channel: Destination,
        team_channel: Destination, delivery: NotificationDelivery, schedule_review: bool = False,
    ) -> DeliveryRecord | None:
        """당일 알림이 전달되고 24시간 동안 응답이 없으면 팀 채널에도 알린다. 다시 불러도 알림 키가 같다.

        글은 자원 설명(`summary`)과 지금 상태로 새로 만든다. 당일 알림의 글에는 그때의 삭제 예정 시각이 있어 옮기지 않는다.
        자동 삭제가 보류된 자원이면 마감 대신 보류라고 적는다.
        """
        if (approver_channel.is_dm or team_channel.is_dm or approver_channel.key == team_channel.key
                or getattr(delivery.store, "database", None) is not self.database):
            raise ValueError("a shared ledger and two distinct channels are required")
        number = resource_number(due_notice.resource_id)
        if number is None:
            return None
        now = self.now()
        with self.database.transaction() as tx:
            unanswered = self._unanswered(tx, number, due_notice.creator_seq, generation, approver_channel, now)
            # 당일 알림이 부른 계정이 지금도 담당의 확인된 연결일 때만 다시 부른다
            linked = tx.one("SELECT l.discord_user_id FROM account_links l JOIN resources r "
                            "ON r.responsible_github_id = l.github_id WHERE r.resource_no = ? "
                            "AND l.discord_user_id = ? AND l.verified_at IS NOT NULL",
                            (number, due_notice.creator_discord_id))
        if unanswered is None:
            return None
        basis, held = unanswered
        if basis.alert_id != due_notice.notice_id or now < basis.sent_at + timedelta(hours=24):
            return None
        plan = (f"자동 삭제 보류: {held}" if held
                else f"자동 삭제 마감: {basis.deadline.astimezone(_KST).isoformat(timespec='seconds')}")
        reminder = ExpiryNotice(
            notice_id=f"{due_notice.notice_id}-team-reminder",
            resource_id=due_notice.resource_id,
            kind="expiry_team_reminder",
            day=basis.expiry_day,
            creator_seq=due_notice.creator_seq,
            text=f"{summary}\n만료 안내에 24시간 동안 승인자의 응답이 없습니다.\n{plan}",
            dashboard_url=due_notice.dashboard_url,
            creator_discord_id=linked and linked["discord_user_id"],     # 팀 채널 재알림도 만든 사람을 부른다(D-120 ③)
        )
        # 전송에 성공했는데 기록 조회가 늦을 수 있어, 못 찾아도 다시 보내지 않는다
        return delivery.deliver(
            reminder, team_channel, retry_on_history_miss=False,
            review_deadline=basis.deadline if schedule_review else None,
            resource_no=number, response_gen=generation,
        )

    @staticmethod
    def _delete_approval(tx, number: int, now: datetime) -> str | None:
        """사람이 이 자원의 삭제를 승인했으면 "approved", 아니면 None, 승인 기록을 읽을 수 없으면 "unknown".

        진행 중인 삭제 요청의 마지막 회차가 이 자원을 승인했거나, 실행 확정 전의 살아 있는 게이트 통과 허가가 있으면
        승인이다. 만료 무응답 허가는 사람의 승인이 아니라서 세지 않는다.
        """
        request = tx.one(
            "SELECT d.decision, d.targets FROM cleanup_request_resources rr "
            "JOIN cleanup_requests r ON r.request_id = rr.request_id "
            "JOIN decisions d ON d.request_id = r.request_id "
            "WHERE rr.active_resource_no = ? AND r.state <> 'closed' "
            "AND d.round = (SELECT MAX(round) FROM decisions WHERE request_id = r.request_id)", (number,))
        requested = None
        if request is not None and request["decision"] == "approve":
            requested = _approval_of(request["targets"], number)
        if requested == "approved":
            return requested
        issued = tx.all("SELECT p.expires_at FROM permit_resources pr JOIN permits p ON p.permit_id = pr.permit_id "
                        "WHERE pr.resource_no = ? AND p.state = ? AND p.action = 'delete' AND p.kind = ?",
                        (number, PermitState.ISSUED, PermitKind.GATE_PASS))
        if any(p["expires_at"] is None or datetime.fromisoformat(p["expires_at"]) > now for p in issued):
            return "approved"
        return requested

    def report_delivery(self, report_id: str, notice_id: str, channel_id: str, message_id: str) -> str:
        """봇의 보고를 보관한다. 이 기록 자체는 전달 증거가 아니다."""
        if not report_id or not notice_id or not _ID.fullmatch(channel_id) or not _ID.fullmatch(message_id):
            raise ValueError("invalid report")
        try:
            with self.database.transaction() as tx:
                tx.insert("bot_delivery_reports", report_id=report_id, notice_id=notice_id, channel_id=channel_id,
                          message_id=message_id, reported_at=timestamp(self.now()))
            return "unverified"
        except Duplicate:
            pass
        with self.database.transaction() as tx:
            old = tx.one("SELECT * FROM bot_delivery_reports WHERE report_id = ?", (report_id,))
        same = (old["notice_id"], old["channel_id"], old["message_id"]) == (notice_id, channel_id, message_id)
        return "duplicate" if same else "conflict"

    def heartbeat(self, worker_id: str) -> None:
        if not worker_id or len(worker_id) > 80:
            raise ValueError("invalid worker")
        seen = timestamp(self.now())
        try:
            with self.database.transaction() as tx:
                tx.insert("bot_heartbeat", bot_id=worker_id, last_seen_at=seen)
        except Duplicate:
            with self.database.transaction() as tx:
                tx.execute("UPDATE bot_heartbeat SET last_seen_at = ? WHERE bot_id = ?", (seen, worker_id))

    def current_owner(self, resource_id: str) -> tuple[str, int] | None:
        """응답 시점의 담당 계정과 담당 번호. 담당이 없거나 모르는 자원이면 None."""
        number = resource_number(resource_id)
        if number is None:
            return None
        with self.database.transaction() as tx:
            row = tx.one("SELECT responsible_github_id, responsibility_seq FROM resources WHERE resource_no = ?",
                         (number,))
        if row is None or row["responsible_github_id"] is None:
            return None
        return str(row["responsible_github_id"]), row["responsibility_seq"]

    def change_owner(self, resource_id: str, owner: str | None, creator_seq: int) -> bool:
        """담당을 바꾸면 번호를 올린다. 번호가 다르거나 삭제가 시작됐으면 거절한다.

        실행 확정 뒤에도 바꿀 수 있다. 삭제 시작 직전의 확인이 담당 번호가 다른 것을 보고 지우지 않는다(ERD 9-4절).
        """
        number = resource_number(resource_id)
        if owner is not None and not (isinstance(owner, str) and _ACCOUNT.fullmatch(owner)):
            raise ValueError("담당 계정은 GitHub 번호여야 합니다")
        if number is None:
            return False
        with self.database.transaction() as tx:
            row = tx.one("SELECT responsibility_seq FROM resources WHERE resource_no = ?" + tx.for_update, (number,))
            if row is None or row["responsibility_seq"] != creator_seq:
                return False
            if self._holding_permit(tx, number)[1] in (PermitState.DELETING, PermitState.UNKNOWN):
                return False
            if owner is not None and tx.one("SELECT github_id FROM users WHERE github_id = ?", (int(owner),)) is None:
                raise ValueError("등록되지 않은 사용자입니다")
            tx.execute("UPDATE resources SET responsible_github_id = ?, responsibility_seq = ?, assigned_at = ? "
                       "WHERE resource_no = ?",
                       (None if owner is None else int(owner), creator_seq + 1,
                        None if owner is None else timestamp(self.now()), number))
            return True

    @staticmethod
    def _holding_permit(tx, number: int) -> tuple[str | None, str | None]:
        """자원을 쥐고 있는 허가의 (ID, 상태). 없으면 (None, None). 자원 하나에 많아야 하나다.

        사람이 승인한 삭제는 시작한 뒤에도 상태가 「실행 확정」이고 `intent_log`로만 알 수 있다(ERD 9-4절).
        """
        row = tx.one("SELECT p.permit_id, p.state, p.intent_log FROM permit_resources pr JOIN permits p ON p.permit_id = pr.permit_id "
                     "WHERE pr.active_resource_no = ?", (number,))
        if row is None:
            return None, None
        started = row["state"] == PermitState.CONFIRMED and row["intent_log"] is not None
        return row["permit_id"], PermitState.DELETING if started else row["state"]


__all__ = ["SharedResponseStore", "end_of_day", "resource_number", "resource_ref", "tag_day_of",
           "unattended_deadline"]
