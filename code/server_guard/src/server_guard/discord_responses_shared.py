"""만료 응답 저장소의 공용 DB판(봇 설계 5-2절, ERD 9-2~9-6절). `discord_responses.ResponseStore`를 옮기는 중이다.

- 자원은 `resources`에 등록한 번호로 가리킨다(`resource:<resource_no>`). 계정은 GitHub 번호를 적은 글자다.
- 여기까지: 전달 보고, 봇 생존 기록, 담당 조회·변경. 버튼·누름과 무응답 삭제의 근거는 다음 단계다.
- 실행 확정·삭제 시작·예약은 허가 표의 저장소 위에서 따로 만든다. 여기서는 허가 표를 읽기만 한다.
- 아직 실제 누름 경로에 연결하지 않았다(`discord_watchdog`이 옛 저장소를 쓴다).
"""
from __future__ import annotations

import re
from collections.abc import Callable
from datetime import datetime

from .db import Database, Duplicate
from .discord_delivery_shared import timestamp
from .discord_notifications import resource_ref
from .permit import PermitState

_ID = re.compile(r"[0-9]{15,20}")
_RESOURCE = re.compile(r"resource:([1-9][0-9]{0,17})")
_ACCOUNT = re.compile(r"[1-9][0-9]{0,17}")


def resource_number(reference: str) -> int | None:
    """`resource:<번호>`의 번호. 그 모양이 아니면 None."""
    match = _RESOURCE.fullmatch(reference) if isinstance(reference, str) else None
    return int(match[1]) if match else None


class SharedResponseStore:
    def __init__(self, database: Database, *, now: Callable[[], datetime]) -> None:
        self.database = database
        self.now = now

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
