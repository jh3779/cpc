"""만료 응답 저장소의 공용 DB판(봇 설계 5-2절, ERD 9-2~9-6절). `discord_responses.ResponseStore`를 옮기는 중이다.

- 자원은 `resources`에 등록한 번호로 가리킨다(`resource:<resource_no>`). 계정은 GitHub 번호를 적은 글자다.
- 여기까지: 전달 보고, 봇 생존 기록, 담당 조회·변경, 버튼 발급과 누름. 무응답 삭제의 근거는 다음 단계다.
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
from datetime import datetime, timedelta

from .db import Database, Duplicate
from .discord_delivery_shared import timestamp
from .discord_notifications import resource_ref
from .discord_responses import LinkedAccount, ResponseResult
from .permit import PermitState

_ID = re.compile(r"[0-9]{15,20}")
_RESOURCE = re.compile(r"resource:([1-9][0-9]{0,17})")
_ACCOUNT = re.compile(r"[1-9][0-9]{0,17}")
_BUTTON = re.compile(r"cpc:expiry:[A-Za-z0-9_-]{22}")
_CHOICE = re.compile(r"keep|stop|extend:(?:[1-9]|[12][0-9]|30)")
_EPOCH_MS = 1420070400000


def resource_number(reference: str) -> int | None:
    """`resource:<번호>`의 번호. 그 모양이 아니면 None."""
    match = _RESOURCE.fullmatch(reference) if isinstance(reference, str) else None
    return int(match[1]) if match else None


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
            if generation != alert["response_gen"]:      # 응답이 겹친 경우의 정책은 미결정이다. 자동 적용하지 않는다
                return ResponseResult("response_changed", reference, generation)
            if choice == "stop":
                record(applied=True, blocks=True)
                return ResponseResult("applied", reference, generation)
            if self._delete_approved(tx, number, now):
                return ResponseResult("delete_approved", reference, generation)
            expires = None
            if choice != "keep":
                current = datetime.fromisoformat(row["expires_at"]) if row["expires_at"] else now
                expires = timestamp(max(now, current) + timedelta(days=int(choice.partition(":")[2])))
            tx.execute("UPDATE resources SET expires_at = ?, response_gen = ? WHERE resource_no = ?",
                       (expires, generation + 1, number))
            record(applied=True)
            return ResponseResult("applied", reference, generation + 1)

    @staticmethod
    def _delete_approved(tx, number: int, now: datetime) -> bool:
        """사람이 이 자원의 삭제를 승인했는가. 승인했으면 연장·유지를 받지 않는다.

        진행 중인 삭제 요청의 마지막 회차가 승인이거나, 실행 확정 전의 살아 있는 삭제 허가가 있으면 참이다.
        """
        request = tx.one(
            "SELECT d.decision FROM cleanup_request_resources rr "
            "JOIN cleanup_requests r ON r.request_id = rr.request_id "
            "JOIN decisions d ON d.request_id = r.request_id "
            "WHERE rr.active_resource_no = ? AND r.action = 'delete' AND r.state <> 'closed' "
            "AND d.round = (SELECT MAX(round) FROM decisions WHERE request_id = r.request_id)", (number,))
        if request is not None and request["decision"] == "approve":
            return True
        issued = tx.all("SELECT p.expires_at FROM permit_resources pr JOIN permits p ON p.permit_id = pr.permit_id "
                        "WHERE pr.resource_no = ? AND p.state = ? AND p.action = 'delete'",
                        (number, PermitState.ISSUED))
        return any(p["expires_at"] is None or datetime.fromisoformat(p["expires_at"]) > now for p in issued)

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
        """자원을 쥐고 있는 허가의 (ID, 상태). 없으면 (None, None). 자원 하나에 많아야 하나다."""
        row = tx.one("SELECT p.permit_id, p.state FROM permit_resources pr JOIN permits p ON p.permit_id = pr.permit_id "
                     "WHERE pr.active_resource_no = ?", (number,))
        return (row["permit_id"], row["state"]) if row else (None, None)


__all__ = ["SharedResponseStore", "resource_number", "resource_ref"]
