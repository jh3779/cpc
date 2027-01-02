"""교육 과정의 이름 명단과 초대 링크, 교육생의 가입(3.1, D-154, 이슈 #603). 경로는 `course_invites_api`다.

- 링크 하나를 여러 교육생이 함께 쓴다. GitHub 로그인이 끝난 뒤 적은 이름이 그 과정의 명단과 맞을 때만 가입시킨다.
  명단의 이름 하나로는 한 명만 참여한다. 이 링크로는 교육생만 된다.
- 이름을 `WRONG_NAMES`번 틀린 GitHub 계정은 담당 기관이 풀 때까지 그 과정에 가입하지 못한다. 명단에 없는 이름, 이미 쓰인 이름, 막힌 이름을
  모두 똑같이 세고 똑같이 답한다(명단에 있는 이름을 알아내지 못하게). 틀리게 적은 이름은 저장하지 않는다.
- 가입할 수 있는 인원은 정원(`student_cap`)과 과정의 상한(`member_cap`) 가운데 작은 수다. 팀을 기다리는 사람도 센다.
- 바꾸는 일은 모두 기관 행을 먼저 잠근 한 트랜잭션에서 하고 감사 기록을 남긴다(`org_audit`). 기록에는 이름과 계정 이름을 넣지 않는다.
  다만 이름을 틀린 횟수는 기록 없이 세고, 막을 때만 기록한다.
- 링크의 비밀값은 만든 직후 한 번만 주고 해시만 둔다. 날짜는 한국 시간이고 마지막 날도 든다.
- 저장이 끊겨 다시 읽을 때는 이번 요청이 저장한 것이 확실할 때만 성공으로 남긴다. 확실한 것은 이번 요청이 새 번호로 만든 행이 있을 때뿐이다.
  이름 빼기, 막힘 풀기, 차단, 링크 취소는 다른 요청도 똑같이 바꿀 수 있어, 바뀌어 있으면 「결과를 알 수 없음」이다.
- 과정이 끝나면 그 과정의 가입 시도 기록을 지운다(서버를 켤 때, 명단이나 링크를 열 때).

팀과 과정에서 제외하기는 `org_teams`가 한다. 명단의 이름을 언제 지울지는 정하지 않았다.
부르는 쪽의 책임: `students`·`invites`로 읽기 전에 요청한 사람이 그 기관의 담당인지 확인한다.
"""
from __future__ import annotations

import hashlib
import logging
import secrets
import unicodedata
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from typing import Any

from .audit import FileAuditLog
from .course_budget import KST
from .course_settings import CourseNotFound
from .db import ENV_DB, Database, Transaction, timestamp
from .org_audit import AUDIT_FILE, OrgAudit
from .org_members import ACTIVE, ENV_STATE_DIR, MANAGER, STUDENT, save_user
from .web_history import ENV_WEB_DB

_log = logging.getLogger(__name__)
MAX_NAME, MAX_NAMES, MAX_SEATS, WRONG_NAMES = 100, 500, 1000, 5
OPEN, FULL, CANCELLED, EXPIRED = "open", "full", "cancelled", "expired"
STOP_AT_90 = "stop_at_90"
# 동의받은 문구를 나중에 확인할 수 있게, 문구를 바꿀 때는 새 판을 더하고 앞의 것은 지우지 않는다. 마지막 것이 지금 쓰는 판이다.
CONSENT_TEXTS = {
    "2027-01": "교육 과정의 클라우드 예상 비용과 CPC 사용료를 더한 금액이 과정 예산의 90%에 이르면, 켜져 있는 내 서버를 CPC가 중지할 수 있어요. "
               "담당 기관이 자동 중지를 켠 경우에만 적용돼요. 서버와 데이터는 지우지 않아요. "
               "동의하지 않아도 가입할 수 있고, 그때는 내 서버를 자동으로 중지하지 않아요.",
}
CONSENT_VERSION = list(CONSENT_TEXTS)[-1]
_UNKNOWN = "저장됐는지 확인하지 못했어요. 화면을 다시 불러와 확인해 주세요."


class Refused(Exception):
    """받을 수 없는 요청이다. 저장한 것은 없다. 문장을 화면에 그대로 보여 준다."""

    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status


@dataclass(frozen=True)
class OpenInvite:
    """지금 가입할 수 있는 링크."""
    invite_id: str
    institution_id: str
    institution_name: str | None
    course_name: str | None
    starts_on: str
    ends_on: str
    expires_on: str


class CourseInvites:
    """바꾸는 일에는 `audit`이 있어야 한다. `github_id`는 요청한 사람의 GitHub 숫자 ID다."""

    def __init__(self, database: Database, audit: FileAuditLog | None = None, *, now: Callable[[], datetime] | None = None) -> None:
        self._database, self._audit = database, OrgAudit(database, audit)
        self._now = now or (lambda: datetime.now(timezone.utc))

    # ---- 명단 ----
    def students(self, institution_id: str, course_id: str) -> dict[str, Any]:
        with self._database.transaction() as tx:
            course = course_of(tx, institution_id, course_id)
            self._forget(tx)
            people = {row["roster_entry_id"]: row for row in tx.all(
                "SELECT s.roster_entry_id, s.member_id, s.joined_at, u.login FROM course_memberships s "
                "JOIN members m ON m.member_id = s.member_id JOIN users u ON u.github_id = m.github_id "
                "WHERE s.course_id = ? AND s.is_active = 1", (course_id,))}
            placed = {row["member_id"]: row["team_id"] for row in tx.all(
                "SELECT e.member_id, e.team_id FROM enrollments e JOIN teams t ON t.team_id = e.team_id "
                "WHERE t.course_id = ? AND e.active_member_id IS NOT NULL", (course_id,))}
            teams = tx.all("SELECT t.team_id, t.name, e.member_id AS admin_member_id, t.admin_generation FROM teams t "
                           "LEFT JOIN enrollments e ON e.enrollment_id = t.admin_enrollment_id "
                           "WHERE t.institution_id = ? AND t.course_id = ? ORDER BY t.name, t.team_id", (institution_id, course_id))
            removed = tx.all("SELECT s.member_id, u.login, r.name, s.left_at FROM course_memberships s "
                             "JOIN members m ON m.member_id = s.member_id JOIN users u ON u.github_id = m.github_id "
                             "JOIN course_roster r ON r.roster_entry_id = s.roster_entry_id "
                             "WHERE s.course_id = ? AND s.left_at IS NOT NULL AND s.readmitted_at IS NULL "
                             "ORDER BY s.left_at, s.member_id", (course_id,))
            agreed = {row["member_id"] for row in tx.all(
                "SELECT member_id FROM consents WHERE course_id = ? AND kind = ? AND withdrawn_at IS NULL", (course_id, STOP_AT_90))}
            names = tx.all("SELECT roster_entry_id, name, closed_at FROM course_roster WHERE course_id = ? AND name IS NOT NULL "
                           "ORDER BY name_key", (course_id,))
            blocked = tx.all("SELECT course_join_attempt_id, login, blocked_at FROM course_join_attempts "
                             "WHERE course_id = ? AND blocked_at IS NOT NULL ORDER BY blocked_at", (course_id,))
            return {"member_cap": course["member_cap"], "student_cap": course["student_cap"], "seats": _seats(course),
                    "joined": _joined(tx, course_id), "blocked": blocked, "teams": teams, "removed": removed,
                    "roster": [_roster_line(row, people.get(row["roster_entry_id"]), agreed, placed) for row in names]}

    def add_names(self, institution_id: str, course_id: str, names: Sequence[str], *, github_id: int) -> dict[str, Any]:
        """이미 있는 이름은 그대로 두고 알려 준다. 거부하면 하나도 저장하지 않는다."""
        wanted = _checked_names(names)
        new = {key: {"roster_entry_id": "ros_" + secrets.token_hex(12), "name": name} for key, name in wanted.items()}

        def insert(tx: Transaction, course: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any] | None]:
            known = {row["name_key"] for row in tx.all("SELECT name_key FROM course_roster WHERE course_id = ?", (course_id,))}
            for key, entry in new.items():
                if key not in known:
                    tx.insert("course_roster", **entry, course_id=course_id, name_key=key, created_at=timestamp(self._now()))
            added = [entry for key, entry in new.items() if key not in known]
            return ({"added": added, "already": [wanted[key] for key in new if key in known]},
                    {"roster_entry_ids": [entry["roster_entry_id"] for entry in added]} if added else None)

        def saved(result: dict[str, Any]) -> bool | None:
            ids = [entry["roster_entry_id"] for entry in result["added"]]   # 하나라도 남아 있으면 저장된 것이다. 그사이 일부를 뺐을 수 있다
            marks = ", ".join("?" * len(ids))
            return True if self._exists(institution_id, f"course_roster WHERE roster_entry_id IN ({marks})", *ids) else None
        return self._change("roster_added", institution_id, course_id, github_id, insert, saved)

    def remove_name(self, institution_id: str, course_id: str, roster_entry_id: str, *, github_id: int) -> None:
        """잘못 적은 이름을 뺀다. 전에 가입했던 기록이 가리키는 이름은 행을 두고 이름만 지운다."""
        def remove(tx: Transaction, course: dict[str, Any]) -> tuple[None, dict[str, Any]]:
            if tx.one("SELECT roster_entry_id FROM course_roster WHERE roster_entry_id = ? AND course_id = ? AND name IS NOT NULL",
                      (roster_entry_id, course_id)) is None:
                raise Refused(404, "명단에서 그 이름을 찾을 수 없어요.")
            used = tx.all("SELECT is_active FROM course_memberships WHERE roster_entry_id = ?", (roster_entry_id,))
            if any(row["is_active"] for row in used):
                raise Refused(409, "이미 가입한 교육생이에요. 과정에서 먼저 제외해 주세요.")
            tx.execute("UPDATE course_roster SET name = NULL, name_key = NULL WHERE roster_entry_id = ?" if used else
                       "DELETE FROM course_roster WHERE roster_entry_id = ?", (roster_entry_id,))
            return None, {"roster_entry_id": roster_entry_id}

        def saved(_: None) -> bool | None:                                   # 이름이 남아 있으면 저장되지 않았다. 없으면 누가 뺐는지 모른다
            kept = self._exists(institution_id, "course_roster WHERE name IS NOT NULL AND roster_entry_id = ?", roster_entry_id)
            return False if kept else None
        self._change("roster_removed", institution_id, course_id, github_id, remove, saved)

    def unblock(self, institution_id: str, course_id: str, attempt_id: str, *, github_id: int) -> None:
        """이름을 여러 번 틀려 막힌 계정을 푼다. 처음부터 다시 센다."""
        def forget(tx: Transaction, course: dict[str, Any]) -> tuple[None, dict[str, Any]]:
            if not tx.execute("DELETE FROM course_join_attempts WHERE course_join_attempt_id = ? AND course_id = ? "
                              "AND blocked_at IS NOT NULL", (attempt_id, course_id)):
                raise Refused(404, "막힌 기록을 찾을 수 없어요.")
            return None, {"course_join_attempt_id": attempt_id}

        def saved(_: None) -> bool | None:                                   # 기록이 남아 있으면 저장되지 않았다. 없으면 누가 풀었는지 모른다
            kept = self._exists(institution_id, "course_join_attempts WHERE course_join_attempt_id = ?", attempt_id)
            return False if kept else None
        self._change("join_unblocked", institution_id, course_id, github_id, forget, saved)

    # ---- 링크 ----
    def create(self, institution_id: str, course_id: str, *, student_cap: int, expires_on: str,
               github_id: int) -> tuple[dict[str, Any], str]:
        """과정의 정원을 정하고 링크를 만든다. (링크, 비밀값)이고 비밀값은 다시 볼 수 없다."""
        if not 1 <= student_cap <= MAX_SEATS:
            raise Refused(422, f"정원은 1명에서 {MAX_SEATS}명 사이로 적어 주세요.")
        token, invite_id = secrets.token_urlsafe(32), "inv_" + secrets.token_hex(12)

        def insert(tx: Transaction, course: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
            last = _day(expires_on)
            if course["ends_on"] is None:
                raise Refused(409, "과정이 끝나는 날을 먼저 정해 주세요.")
            if last is None or not self._today() <= last <= date.fromisoformat(course["ends_on"]):
                raise Refused(422, "링크의 마지막 날은 오늘부터 과정이 끝나는 날 사이로 정해 주세요.")
            if not tx.all("SELECT roster_entry_id FROM course_roster WHERE course_id = ? AND name IS NOT NULL LIMIT 1", (course_id,)):
                raise Refused(409, "교육생 이름을 먼저 등록해 주세요.")
            tx.execute("UPDATE courses SET student_cap = ? WHERE course_id = ?", (student_cap, course_id))
            tx.insert("invites", invite_id=invite_id, institution_id=institution_id, course_id=course_id, grant_role=STUDENT,
                      token_hash=_hash(token), created_by=course["actor_id"], expires_at=timestamp(_end_of(last)))
            made = self._line(_invite(tx, "invite_id", invite_id), _joined(tx, course_id))
            return made, {"invite_id": invite_id, "expires_on": expires_on, "student_cap_before": course["student_cap"],
                          "student_cap_after": student_cap}

        def saved(_: dict[str, Any]) -> bool:
            return self._exists(institution_id, "invites WHERE invite_id = ?", invite_id)
        return self._change("invite_created", institution_id, course_id, github_id, insert, saved), token

    def invites(self, institution_id: str, course_id: str) -> dict[str, Any]:
        with self._database.transaction() as tx:
            course, joined = course_of(tx, institution_id, course_id), _joined(tx, course_id)
            rows = tx.all(_INVITE + "WHERE i.course_id = ? ORDER BY i.expires_at DESC, i.invite_id", (course_id,))
            return {"seats": _seats(course), "joined": joined, "invites": [self._line(row, joined) for row in rows]}

    def cancel(self, institution_id: str, course_id: str, invite_id: str, *, github_id: int) -> dict[str, Any]:
        """이미 가입한 사람은 그대로 남는다. 이미 취소한 링크를 다시 취소해도 된다."""
        def close(tx: Transaction, course: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any] | None]:
            row = _invite(tx, "invite_id", invite_id)
            if row is None or row["course_id"] != course_id:
                raise Refused(404, "그 초대를 찾을 수 없어요.")
            joined = _joined(tx, course_id)
            if row["cancelled_at"] is not None:
                return self._line(row, joined), None
            if self._line(row, joined)["state"] == EXPIRED:
                raise Refused(409, "이미 기한이 지난 초대예요.")
            tx.execute("UPDATE invites SET cancelled_at = ? WHERE invite_id = ?", (timestamp(self._now()), invite_id))
            return self._line(_invite(tx, "invite_id", invite_id), joined), {"invite_id": invite_id}

        def saved(_: dict[str, Any]) -> bool | None:
            return self._not_saved(institution_id, "invites", "cancelled_at", "invite_id", invite_id)
        return self._change("invite_cancelled", institution_id, course_id, github_id, close, saved)

    # ---- 가입 ----
    def check(self, token: str) -> OpenInvite:
        """로그인하기 전에 링크를 확인한다. 가입시키지 않고, 명단에 대해서는 아무것도 알려 주지 않는다."""
        with self._database.transaction() as tx:
            self._forget(tx)
            row = _invite(tx, "token_hash", _hash(token))
            if row is None:
                raise Refused(404, "초대 링크를 찾을 수 없어요. 링크 전체를 다시 복사해 열어 주세요.")
            line = self._line(row, _joined(tx, row["course_id"]))
        refusals = {CANCELLED: "담당 기관이 취소한 초대예요. 담당 기관에 새 링크를 요청해 주세요.",
                    EXPIRED: "기한이 지난 초대예요. 담당 기관에 새 링크를 요청해 주세요.",
                    FULL: "인원이 다 차서 가입할 수 없어요. 이미 가입했다면 첫 화면에서 로그인해 주세요."}
        if line["state"] in refusals:
            raise Refused(409, refusals[line["state"]])
        return OpenInvite(row["invite_id"], row["institution_id"], row["institution_name"], row["course_name"], row["starts_on"],
                          row["ends_on"], line["expires_on"])

    def join(self, invite: OpenInvite, github_id: int, login: str, *, name: str, stop_at_90: bool, text_version: str) -> str | None:
        """GitHub 로그인이 끝난 사람을 가입시킨다. 못 했으면 화면에 보낼 이유 코드를 준다."""
        membership_id = "cm_" + secrets.token_hex(12)
        blocked_id = None                                                    # 이번에 막은 시도 기록

        def work(tx: Transaction, _number: str) -> tuple[str | None, dict[str, Any] | None]:
            nonlocal blocked_id
            lock_institution(tx, invite.institution_id)
            row = _invite(tx, "invite_id", invite.invite_id)                # 로그인하는 사이 바뀌었을 수 있어 잠근 뒤 다시 읽는다
            if row is None:
                return "failed", None
            course_id, now = row["course_id"], self._now()
            seen = {"institution_id": invite.institution_id, "course_id": course_id, "invite_id": invite.invite_id}
            member = tx.one("SELECT member_id, role, status FROM members WHERE institution_id = ? AND github_id = ?",
                            (invite.institution_id, github_id))
            attempt = tx.one("SELECT course_join_attempt_id, failed_count, blocked_at FROM course_join_attempts "
                             "WHERE course_id = ? AND github_id = ?", (course_id, github_id))
            if reason := self._why_not(tx, row, member, attempt):
                return reason, None
            entry = tx.one("SELECT roster_entry_id, closed_at FROM course_roster WHERE course_id = ? AND name_key = ?",
                           (course_id, _key(name)))
            if entry is None or entry["closed_at"] is not None or tx.all(
                    "SELECT course_membership_id FROM course_memberships WHERE roster_entry_id = ? AND is_active = 1",
                    (entry["roster_entry_id"],)):
                blocked_id, blocked = _count_wrong_name(tx, course_id, github_id, login, attempt, timestamp(now))
                return (("invite_blocked", {**seen, "result": "blocked", "course_join_attempt_id": blocked_id})
                        if blocked else ("invite_name", None))
            member_id = _save_student(tx, invite.institution_id, github_id, login, member, timestamp(now))
            tx.insert("course_memberships", course_membership_id=membership_id, course_id=course_id, member_id=member_id,
                      roster_entry_id=entry["roster_entry_id"], invite_id=invite.invite_id, joined_at=timestamp(now), is_active=1)
            _save_consent(tx, member_id, course_id, stop_at_90, text_version, timestamp(now))
            if attempt is not None:
                tx.execute("DELETE FROM course_join_attempts WHERE course_join_attempt_id = ?", (attempt["course_join_attempt_id"],))
            return None, {**seen, "actor_id": member_id, "result": "joined", "course_membership_id": membership_id,
                          "roster_entry_id": entry["roster_entry_id"]}

        def saved(reason: str | None) -> bool | None:
            if reason is None:
                return self._exists(invite.institution_id, "course_memberships WHERE course_membership_id = ?", membership_id)
            return self._not_saved(invite.institution_id, "course_join_attempts", "blocked_at", "course_join_attempt_id",
                                   blocked_id)
        return self._audit.change("student_join", work, saved, unknown=_UNKNOWN)

    def _why_not(self, tx: Transaction, invite: dict[str, Any], member: dict[str, Any] | None,
                 attempt: dict[str, Any] | None) -> str | None:
        """이름을 보기 전에 가입을 막는 이유. 이미 참여 중인 사람에게는 링크의 상태보다 그 사실을 먼저 알린다."""
        course_id = invite["course_id"]
        records = [] if member is None else tx.all(
            "SELECT s.course_id, s.is_active, s.readmitted_at, c.ends_on FROM course_memberships s "
            "JOIN courses c ON c.course_id = s.course_id WHERE s.member_id = ?", (member["member_id"],))
        here = [record for record in records if record["course_id"] == course_id]
        if member is not None and (member["role"], member["status"]) == (MANAGER, ACTIVE):     # 담당 기관과 팀원을 겸하지 않는다(D-124 ②)
            return "invite_manager"
        if any(record["is_active"] for record in here):
            return "invite_member"
        if any(record["readmitted_at"] is None for record in here):
            return "invite_removed"
        state = self._line(invite, _joined(tx, course_id))["state"]
        if state in (CANCELLED, EXPIRED):
            return f"invite_{state}"
        if attempt is not None and attempt["blocked_at"] is not None:
            return "invite_blocked"
        today = self._today().isoformat()
        if any(record["is_active"] and (record["ends_on"] is None or record["ends_on"] >= today) for record in records):
            return "invite_other_course"
        return "invite_full" if state == FULL else None

    # ---- 함께 쓰는 것 ----
    def forget_ended(self) -> None:
        with self._database.transaction() as tx:
            self._forget(tx)

    def _forget(self, tx: Transaction) -> None:
        """끝난 과정의 가입 시도를 지운다. 표 전체를 잠그지 않도록 잠금 없이 찾고 하나씩 지운다."""
        for row in tx.all("SELECT a.course_join_attempt_id FROM course_join_attempts a JOIN courses c ON c.course_id = a.course_id "
                          "WHERE c.ends_on < ?", (self._today().isoformat(),)):
            tx.execute("DELETE FROM course_join_attempts WHERE course_join_attempt_id = ?", (row["course_join_attempt_id"],))

    def _today(self) -> date:
        return self._now().astimezone(KST).date()

    def _line(self, invite: dict[str, Any], joined: int) -> dict[str, Any]:
        """화면에 줄 링크 하나. 과정이 끝나는 날을 앞당기면 링크도 그날 끝난다."""
        ends = datetime.fromisoformat(invite["expires_at"])
        if invite["ends_on"] is not None:
            ends = min(ends, _end_of(date.fromisoformat(invite["ends_on"])))
        state = (CANCELLED if invite["cancelled_at"] is not None else EXPIRED if ends <= self._now() else
                 FULL if joined >= _seats(invite) else OPEN)
        return {"invite_id": invite["invite_id"], "state": state, "cancelled_at": invite["cancelled_at"],
                "expires_on": (ends.astimezone(KST) - timedelta(days=1)).date().isoformat()}

    def _change(self, code: str, institution_id: str, course_id: str, github_id: int, fn: Callable[..., Any],
                saved: Callable[[Any], bool | None]) -> Any:
        """담당 기관이 바꾸는 일. `fn(tx, 과정)`은 (돌려줄 값, 기록할 내용)을 준다."""
        def work(tx: Transaction, _number: str) -> tuple[Any, dict[str, Any] | None]:
            lock_institution(tx, institution_id)
            who = acting_manager(tx, institution_id, github_id)
            result, details = fn(tx, {**course_of(tx, institution_id, course_id), **who})
            return result, None if details is None else {**who, "course_id": course_id, **details}
        return self._audit.change(code, work, saved, unknown=_UNKNOWN)

    def _not_saved(self, institution_id: str, table: str, column: str, key: str, value: str) -> bool | None:
        """`column`이 비어 있으면 저장되지 않은 것이다(False). 값이 있거나 행이 없으면 다른 요청이 적었을 수 있어 알 수 없다(None).
        시각이 같아도 이번 요청의 것이라고 볼 수 없다."""
        with self._database.transaction() as tx:
            lock_institution(tx, institution_id)
            row = tx.one(f"SELECT {column} AS at FROM {table} WHERE {key} = ?", (value,))
        return False if row is not None and row["at"] is None else None

    def _exists(self, institution_id: str, where: str, *values: str) -> bool:
        with self._database.transaction() as tx:
            lock_institution(tx, institution_id)                            # 끊긴 연결의 저장이 아직 끝나지 않았으면 여기서 기다린다
            return bool(tx.all(f"SELECT 1 AS found FROM {where}", values))


def lock_institution(tx: Transaction, institution_id: str) -> None:
    """회원·과정을 바꾸는 쪽이 모두 기관 행을 먼저 잠근다."""
    if tx.one("SELECT institution_id FROM institutions WHERE institution_id = ?" + tx.for_update, (institution_id,)) is None:
        raise CourseNotFound("institution")


def acting_manager(tx: Transaction, institution_id: str, github_id: int) -> dict[str, str]:
    """지금 그 기관의 담당이면 감사 기록에 적을 사람을 준다. 기관 행을 잠근 뒤에 부른다."""
    row = tx.one("SELECT member_id, institution_id, role, status FROM members WHERE institution_id = ? AND github_id = ?",
                 (institution_id, github_id))
    # MySQL은 끝의 빈칸을 무시하고 찾으므로 기관 번호를 다시 대조한다
    if row is None or (row["institution_id"], row["role"], row["status"]) != (institution_id, MANAGER, ACTIVE):
        raise CourseNotFound("manager")
    return {"actor_id": row["member_id"], "actor_role": row["role"], "institution_id": institution_id}


# 초대에 적힌 기관과 과정의 기관이 다르면 없는 초대로 본다. DB는 이것을 막지 못한다(D-154 ⑤).
_INVITE = ("SELECT i.invite_id, i.institution_id, i.course_id, i.expires_at, i.cancelled_at, o.name AS institution_name, "
           "c.name AS course_name, c.starts_on, c.ends_on, c.member_cap, c.student_cap FROM invites i "
           "JOIN courses c ON c.course_id = i.course_id AND c.institution_id = i.institution_id "
           "JOIN institutions o ON o.institution_id = i.institution_id ")


def _invite(tx: Transaction, column: str, value: str) -> dict[str, Any] | None:
    return tx.one(_INVITE + f"WHERE i.{column} = ?", (value,))


def course_of(tx: Transaction, institution_id: str, course_id: str) -> dict[str, Any]:
    row = tx.one("SELECT course_id, ends_on, member_cap, student_cap FROM courses WHERE institution_id = ? AND course_id = ?",
                 (institution_id, course_id))
    if row is None or row["course_id"] != course_id:                         # MySQL은 끝의 빈칸을 무시하고 찾는다
        raise CourseNotFound("course")
    return row


def _seats(course: dict[str, Any]) -> int:
    cap = course["student_cap"]
    return course["member_cap"] if cap is None else min(cap, course["member_cap"])


def _joined(tx: Transaction, course_id: str) -> int:
    return tx.all("SELECT COUNT(*) AS n FROM course_memberships WHERE course_id = ? AND is_active = 1", (course_id,))[0]["n"]


def _roster_line(row: dict[str, Any], person: dict[str, Any] | None, agreed: set[str],
                 placed: dict[str, str]) -> dict[str, Any]:
    state = "joined" if person else "closed" if row["closed_at"] is not None else "waiting"
    person = person or {"member_id": None, "login": None, "joined_at": None}
    return {"roster_entry_id": row["roster_entry_id"], "name": row["name"], "state": state, "member_id": person["member_id"],
            "login": person["login"], "joined_at": person["joined_at"],
            "team_id": placed.get(person["member_id"]),
            "stop_at_90": person["member_id"] in agreed if person["member_id"] else None}


def _key(name: str) -> str:
    """비교용 이름. 맥에서 적은 한글은 자모가 풀려 있어 NFC로 맞추고, 띄어쓰기를 모두 뺀다."""
    return "".join(unicodedata.normalize("NFC", name).split())


def _checked_names(names: Sequence[str]) -> dict[str, str]:
    found: dict[str, str] = {}
    for name in (" ".join(unicodedata.normalize("NFC", raw).split()) for raw in names):
        key = _key(name)
        if not key:
            continue
        if len(name) > MAX_NAME or not name.isprintable():
            raise Refused(422, f"이름은 {MAX_NAME}자 안에서 적고, 한 줄에 한 명씩 적어 주세요.")
        if key in found:
            raise Refused(422, f"「{name}」가 두 번 있어요. 「{name}A」, 「{name}B」처럼 구별해 적고, 교육생에게도 그 이름을 알려 주세요.")
        found[key] = name
    if not found:
        raise Refused(422, "교육생 이름을 한 줄에 한 명씩 적어 주세요.")
    if len(found) > MAX_NAMES:
        raise Refused(422, f"이름은 한 번에 {MAX_NAMES}명까지 등록할 수 있어요.")
    return found


def _count_wrong_name(tx: Transaction, course_id: str, github_id: int, login: str, attempt: dict[str, Any] | None,
                      now: str) -> tuple[str, bool]:
    count = 1 if attempt is None else attempt["failed_count"] + 1
    values = {"login": login, "failed_count": count, "last_failed_at": now, "blocked_at": now if count >= WRONG_NAMES else None}
    if attempt is None:
        attempt_id = "try_" + secrets.token_hex(12)
        tx.insert("course_join_attempts", course_join_attempt_id=attempt_id, course_id=course_id, github_id=github_id, **values)
    else:
        attempt_id = attempt["course_join_attempt_id"]
        tx.execute("UPDATE course_join_attempts SET login = ?, failed_count = ?, last_failed_at = ?, blocked_at = ? "
                   "WHERE course_join_attempt_id = ?", (*values.values(), attempt_id))
    return attempt_id, count >= WRONG_NAMES


def _save_student(tx: Transaction, institution_id: str, github_id: int, login: str, member: dict[str, Any] | None, now: str) -> str:
    save_user(tx, github_id, login)
    if member is None:
        member_id = "mem_" + secrets.token_hex(12)
        tx.insert("members", member_id=member_id, institution_id=institution_id, github_id=github_id, role=STUDENT, status=ACTIVE,
                  joined_at=now, membership_version=1)
        return member_id
    if (member["role"], member["status"]) != (STUDENT, ACTIVE):
        tx.execute("UPDATE members SET role = ?, status = ?, joined_at = ?, membership_version = membership_version + 1 "
                   "WHERE member_id = ?", (STUDENT, ACTIVE, now, member["member_id"]))
    return member["member_id"]


def _save_consent(tx: Transaction, member_id: str, course_id: str, agreed: bool, text_version: str, now: str) -> None:
    """이번에 고른 것이 앞서 이 과정에 들어왔을 때 고른 것을 대신한다."""
    tx.execute("UPDATE consents SET withdrawn_at = ? WHERE member_id = ? AND course_id = ? AND kind = ? AND withdrawn_at IS NULL",
               (now, member_id, course_id, STOP_AT_90))
    if agreed:
        tx.insert("consents", consent_id="con_" + secrets.token_hex(12), member_id=member_id, course_id=course_id, kind=STOP_AT_90,
                  text_version=text_version, agreed_at=now)


def _day(value: str) -> date | None:
    try:
        day = date.fromisoformat(value)
    except ValueError:
        return None
    return day if day.isoformat() == value else None                         # `fromisoformat`은 20270331 같은 모양도 받는다


def _end_of(day: date) -> datetime:
    """한국 시간으로 그날이 끝나는 때. 이 시각부터는 지난 것이다."""
    return datetime.combine(day + timedelta(days=1), time(), KST)


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def shared_audit(env) -> tuple[Database, FileAuditLog] | None:
    """공용 DB와 감사 기록 폴더가 모두 있어야 한다. 감사 기록이 깨졌으면 서버를 시작하지 않는다.

    폴더는 기관 연결 등록(`org_registration_server`)과 같다: `SERVER_GUARD_WEB_STATE_DIR`, 없으면 로그인 DB(`SERVER_GUARD_WEB_DB`)의 폴더.
    """
    url, state, web_db = (env.get(name, "").strip() for name in (ENV_DB, ENV_STATE_DIR, ENV_WEB_DB))
    if not url or not (state or web_db):
        return None
    folder = Path(state).expanduser() if state else Path(web_db).expanduser().parent
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    return Database(url), FileAuditLog(folder / AUDIT_FILE, lambda: datetime.now(timezone.utc))


def from_env(env) -> CourseInvites | None:
    """`shared_audit`이 없으면 None."""
    parts = shared_audit(env)
    if parts is None:
        return None
    invites = CourseInvites(*parts)
    try:
        invites.forget_ended()
    except Exception as error:                     # 지우기는 다음에 명단이나 링크를 열 때 다시 한다. 드라이버 문구에는 접속 정보가 있을 수 있다
        _log.warning("끝난 과정의 가입 시도 기록을 지우지 못했다: %s", type(error).__name__)
    return invites
