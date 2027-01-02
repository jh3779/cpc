"""담당 기관이 팀을 만들고 교육생을 팀에 넣고 옮기며, 팀장을 바꾸고, 과정에서 제외·다시 허용한다(3.3, 이슈 #603, D-120 ①, D-154).

- 모든 변경은 기관 행을 먼저 잠근 한 트랜잭션에서 하고 감사 기록을 함께 남긴다. 팀·소속·참여를 바꾸는 쪽이 모두 같은 행에서 기다리므로,
  트랜잭션 안에서 읽은 자격은 확정할 때까지 바뀌지 않는다.
- 팀은 팀장과 함께 만든다. 팀장이 없는 팀은 만들지 않는다. 팀장은 새 팀장을 정하는 저장에서만 팀에서 빠진다.
- 소속(`enrollments`)은 지우지 않는다. 나가면 `left_at`을 적고 `active_member_id`를 비운다.
- 팀장이 바뀌면 옛 팀장의 클라우드 권한 회수 작업(`access_revocations`)을 같은 저장에 적는다. 실제 회수를 부르는 코드는 아직 없다.

아직 하지 않는 것: 혼자인 팀의 팀장을 빼는 절차(K-69), 옮긴 사람이 옛 팀에 남긴 자원을 넘기는 것, 승인자 지정.
"""
from __future__ import annotations

import logging
import secrets
from collections.abc import Callable
from datetime import datetime, timezone
from typing import Any

from .approval_roles import Roster
from .audit import FileAuditLog
from .course_invites import Refused, acting_manager, course_of, lock_institution
from .db import Database, Transaction, timestamp
from .org_audit import OrgAudit
from .org_members import ACTIVE, APPROVER, MANAGER, STUDENT, current_course

MAX_TEAM_NAME = 50
REVOKING, REVOKE_CANCELLED = "revoking", "cancelled"      # `access_revocations.state`. 완료는 회수를 부르는 코드가 적는다
_UNKNOWN = "저장됐는지 확인하지 못했어요. 명단을 새로 고쳐 확인해 주세요."
_NOT_IN_COURSE = "이 과정에 참여 중인 교육생만 팀에 넣을 수 있어요."
_log = logging.getLogger(__name__)


class OrgTeams:
    """바꾸는 일에는 `audit`이 있어야 한다. `github_id`는 요청한 사람의 GitHub 숫자 ID다."""

    def __init__(self, database: Database, audit: FileAuditLog | None = None, *, now: Callable[[], datetime] | None = None) -> None:
        self._database, self._audit = database, OrgAudit(database, audit)
        self._now = now or (lambda: datetime.now(timezone.utc))

    # ---- 읽기 ----
    def roster(self, team_id: str) -> Roster:
        """승인 판정에 넘길 팀 명단. 값은 GitHub 숫자 ID의 문자열이다. 없는 팀이면 빈 명단이다."""
        with self._database.transaction() as tx:
            team = tx.one("SELECT team_id, admin_enrollment_id FROM teams WHERE team_id = ?", (team_id,))
            if team is None or team["team_id"] != team_id:
                return Roster(frozenset())
            rows = tx.all("SELECT e.enrollment_id, e.team_role, m.github_id FROM enrollments e "
                          "JOIN members m ON m.member_id = e.member_id WHERE e.team_id = ? AND e.active_member_id IS NOT NULL "
                          "AND m.status = ?", (team_id, ACTIVE))
        return Roster(frozenset(str(row["github_id"]) for row in rows),
                      frozenset(str(row["github_id"]) for row in rows if row["team_role"] == APPROVER),
                      frozenset(str(row["github_id"]) for row in rows if row["enrollment_id"] == team["admin_enrollment_id"]))

    # ---- 팀 ----
    def create(self, institution_id: str, course_id: str, name: str, admin_member_id: str, *, github_id: int) -> dict[str, Any]:
        """팀을 만들면서 팀장을 정한다."""
        team_id, enrollment_id = "team_" + secrets.token_hex(12), "enr_" + secrets.token_hex(12)
        name = " ".join(name.split())
        if not name or len(name) > MAX_TEAM_NAME or not name.isprintable():
            raise Refused(422, "팀 이름을 적어 주세요." if not name else f"팀 이름은 {MAX_TEAM_NAME}자까지예요.")

        def work(tx: Transaction, who: dict[str, str]) -> tuple[dict[str, Any], dict[str, Any]]:
            course_of(tx, institution_id, course_id)
            _student(tx, institution_id, course_id, admin_member_id)
            tx.insert("teams", team_id=team_id, institution_id=institution_id, course_id=course_id, name=name, admin_generation=1,
                      approver_set_version=0)
            current = self._current_enrollment(tx, admin_member_id, course_id)
            if current is not None:
                raise Refused(409, "이미 다른 팀에 있는 사람이에요.")
            self._enroll(tx, enrollment_id, admin_member_id, team_id)
            tx.execute("UPDATE teams SET admin_enrollment_id = ? WHERE team_id = ?", (enrollment_id, team_id))
            made = {"team_id": team_id, "name": name, "course_id": course_id, "admin_member_id": admin_member_id,
                    "admin_generation": 1}
            return made, {"course_id": course_id, "team_id": team_id, "member_id": admin_member_id}

        def saved(_: dict[str, Any]) -> bool:                 # 팀 번호는 이번에 만든 것이고 팀은 지우지 않는다
            return self._exists(institution_id, "teams WHERE team_id = ?", team_id)
        return self._change("team_created", institution_id, github_id, work, saved)

    def add(self, institution_id: str, team_id: str, member_id: str, *, from_team_id: str | None = None,
            github_id: int) -> dict[str, Any]:
        """팀에 넣는다. 같은 과정의 다른 팀에 있는 사람은 `from_team_id`로 지금 팀을 밝혀야 옮긴다."""
        enrollment_id = "enr_" + secrets.token_hex(12)

        def work(tx: Transaction, who: dict[str, str]) -> tuple[dict[str, Any], dict[str, Any] | None]:
            team = _team(tx, institution_id, team_id)
            _student(tx, institution_id, team["course_id"], member_id)
            answer = {"team_id": team_id, "member_id": member_id}
            current = self._current_enrollment(tx, member_id, team["course_id"])
            if current is not None and current["team_id"] == team_id:
                return answer, None
            if from_team_id is not None and (current is None or current["team_id"] != from_team_id):
                raise Refused(409, "그사이 팀이 바뀌었어요. 다시 불러온 뒤 확인해 주세요.")
            if current is not None:
                if from_team_id is None:
                    raise Refused(409, "이미 다른 팀에 있는 사람이에요.")
                if current["admin_enrollment_id"] == current["enrollment_id"]:
                    raise Refused(409, "팀장은 바로 옮길 수 없어요. 새 팀장을 먼저 등록해 주세요.")
                self._leave(tx, current)
            self._enroll(tx, enrollment_id, member_id, team_id)
            return answer, {"course_id": team["course_id"], "team_id": team_id, "member_id": member_id,
                            **({} if current is None else {"from_team_id": current["team_id"]})}

        def saved(_: dict[str, Any]) -> bool:
            return self._exists(institution_id, "enrollments WHERE enrollment_id = ?", enrollment_id)
        return self._change("team_member_added", institution_id, github_id, work, saved)

    def change_admin(self, institution_id: str, team_id: str, new_admin_member_id: str, admin_generation: int, *,
                     remove_previous: bool = False, reuse_name: bool = False, github_id: int) -> dict[str, Any]:
        """팀장을 바꾼다. `remove_previous`면 옛 팀장을 과정에서도 제외하고, 둘은 함께 저장되거나 함께 실패한다(D-120 ①)."""
        def work(tx: Transaction, who: dict[str, str]) -> tuple[dict[str, Any], dict[str, Any]]:
            team = _team(tx, institution_id, team_id)
            if team["admin_generation"] != admin_generation:
                raise Refused(409, "그사이 팀장이 바뀌었어요. 다시 불러온 뒤 확인해 주세요.")
            new = _enrollment_of(tx, new_admin_member_id)
            if new is None or new["team_id"] != team_id or new["member_id"] != new_admin_member_id:
                raise Refused(409, "이 팀의 팀원만 팀장이 될 수 있어요. 먼저 팀에 넣어 주세요.")
            _in_course(tx, institution_id, team["course_id"], new_admin_member_id)
            if new["enrollment_id"] == team["admin_enrollment_id"]:
                raise Refused(409, "이미 이 팀의 팀장이에요.")
            self._keep_access(tx, team_id, new_admin_member_id)
            previous = tx.one("SELECT enrollment_id, member_id, team_id, team_role, active_member_id FROM enrollments "
                              "WHERE enrollment_id = ?", (team["admin_enrollment_id"],))
            tx.execute("UPDATE teams SET admin_enrollment_id = ?, admin_generation = admin_generation + 1 WHERE team_id = ?",
                       (new["enrollment_id"], team_id))
            previous_id = None if previous is None else previous["member_id"]
            revoked = [] if previous_id is None else self._revoke(tx, institution_id, team, previous_id)
            details = {"course_id": team["course_id"], "team_id": team_id, "member_id": new_admin_member_id,
                       "previous_member_id": previous_id, "admin_generation": admin_generation + 1,
                       "revocation_ids": revoked, "previous_removed": False}
            if remove_previous and previous_id is not None:
                self._exclude(tx, team["course_id"], previous_id, reuse_name)
                details["previous_removed"] = True
            return ({"team_id": team_id, "admin_member_id": new_admin_member_id, "admin_generation": admin_generation + 1,
                     "previous_admin_member_id": previous_id, "previous_removed": details["previous_removed"]}, details)

        def saved(_: dict[str, Any]) -> bool | None:          # 번호가 그대로면 저장되지 않았다. 바뀌었으면 누가 바꿨는지 모른다
            kept = self._exists(institution_id, "teams WHERE team_id = ? AND admin_generation = ?", team_id, admin_generation)
            return False if kept else None
        return self._change("team_admin_changed", institution_id, github_id, work, saved)

    # ---- 과정에서 제외 ----
    def remove_student(self, institution_id: str, course_id: str, member_id: str, *, reuse_name: bool = False,
                       github_id: int) -> dict[str, Any]:
        """과정에서 제외한다. CPC 계정과 다른 과정은 그대로다. `reuse_name`이 아니면 그 이름도 막는다."""
        membership_id = ""

        def work(tx: Transaction, who: dict[str, str]) -> tuple[dict[str, Any], dict[str, Any]]:
            course_of(tx, institution_id, course_id)
            enrollment = _enrollment_of(tx, member_id)
            if enrollment is not None and enrollment["course_id"] == course_id and \
                    enrollment["admin_enrollment_id"] == enrollment["enrollment_id"]:
                if _others(tx, enrollment):
                    raise Refused(409, "팀장은 바로 제외할 수 없어요. 새 팀장을 등록하면서 함께 제외해 주세요.")
                raise Refused(409, "팀에 혼자 있는 팀장은 아직 제외할 수 없어요.")
            nonlocal membership_id
            membership_id = self._exclude(tx, course_id, member_id, reuse_name)
            return ({"member_id": member_id, "removed": True},
                    {"course_id": course_id, "member_id": member_id, "course_membership_id": membership_id,
                     "name_reusable": reuse_name})

        def saved(_: dict[str, Any]) -> bool | None:          # 내가 닫으려던 행이 아직 참여 중이면 저장되지 않았다
            kept = self._exists(institution_id, "course_memberships WHERE course_membership_id = ? AND is_active = 1", membership_id)
            return False if kept else None
        return self._change("student_removed", institution_id, github_id, work, saved)

    def readmit(self, institution_id: str, course_id: str, member_id: str, *, reopen_name: bool = True,
                github_id: int) -> dict[str, Any]:
        """제외한 교육생이 초대 링크로 다시 가입할 수 있게 한다. 바로 가입되지는 않는다.

        `reopen_name`이면 이 사람을 제외하며 건 이름의 막힘도 푼다(D-154 ①). 그 뒤 다른 사람을 제외하며 건 막힘은 두고,
        그런 것은 `reopen_name`(이름 막힘 풀기)으로 담당 기관이 따로 푼다.
        """
        closed: list[str] = []

        def work(tx: Transaction, who: dict[str, str]) -> tuple[dict[str, Any], dict[str, Any]]:
            course_of(tx, institution_id, course_id)
            rows = tx.all("SELECT course_membership_id, roster_entry_id, left_at FROM course_memberships WHERE course_id = ? "
                          "AND member_id = ? AND left_at IS NOT NULL AND readmitted_at IS NULL", (course_id, member_id))
            closed[:] = [row["course_membership_id"] for row in rows]
            if not closed:
                raise Refused(404, "제외된 교육생이 아니에요.")
            for membership_id in closed:
                tx.execute("UPDATE course_memberships SET readmitted_at = ? WHERE course_membership_id = ?",
                           (timestamp(self._now()), membership_id))
            if reopen_name:
                for row in rows:                   # 제외할 때 두 칸에 같은 시각을 적는다. 같아야 이 제외가 건 막힘이다
                    tx.execute("UPDATE course_roster SET closed_at = NULL WHERE roster_entry_id = ? AND closed_at = ?",
                               (row["roster_entry_id"], row["left_at"]))
            return {"member_id": member_id, "readmitted": True}, {"course_id": course_id, "member_id": member_id,
                                                                      "name_reopened": reopen_name}

        def saved(_: dict[str, Any]) -> bool | None:
            kept = self._exists(institution_id, "course_memberships WHERE course_membership_id = ? AND readmitted_at IS NULL",
                                closed[0])
            return False if kept else None
        return self._change("student_readmitted", institution_id, github_id, work, saved)

    def reopen_name(self, institution_id: str, course_id: str, roster_entry_id: str, *, github_id: int) -> dict[str, Any]:
        """제외하며 막은 명단의 이름을 푼다(D-154 ①). 제외한 계정은 다시 허용하기 전까지 계속 막힌다."""
        def work(tx: Transaction, who: dict[str, str]) -> tuple[dict[str, Any], dict[str, Any]]:
            course_of(tx, institution_id, course_id)
            if not tx.execute("UPDATE course_roster SET closed_at = NULL WHERE roster_entry_id = ? AND course_id = ? "
                              "AND name IS NOT NULL AND closed_at IS NOT NULL", (roster_entry_id, course_id)):
                raise Refused(404, "막힌 이름이 아니에요.")
            return ({"roster_entry_id": roster_entry_id, "reopened": True},
                    {"course_id": course_id, "roster_entry_id": roster_entry_id})

        def saved(_: dict[str, Any]) -> None:               # 풀린 이름은 다른 제외가 다시 막을 수 있어 지금 값으로는 가릴 수 없다
            return None
        return self._change("roster_name_reopened", institution_id, github_id, work, saved)

    # ---- 함께 쓰는 것 ----
    def _enroll(self, tx: Transaction, enrollment_id: str, member_id: str, team_id: str) -> None:
        tx.insert("enrollments", enrollment_id=enrollment_id, member_id=member_id, team_id=team_id,
                  enrolled_at=timestamp(self._now()), active_member_id=member_id)

    def _leave(self, tx: Transaction, enrollment: dict[str, Any]) -> None:
        tx.execute("UPDATE enrollments SET left_at = ?, active_member_id = NULL WHERE enrollment_id = ?",
                   (timestamp(self._now()), enrollment["enrollment_id"]))
        if enrollment["team_role"] == APPROVER:
            tx.execute("UPDATE teams SET approver_set_version = approver_set_version + 1 WHERE team_id = ?", (enrollment["team_id"],))

    def _current_enrollment(self, tx: Transaction, member_id: str, course_id: str) -> dict[str, Any] | None:
        """지금 이 과정에서 속한 팀. 앞 과정의 팀에 남은 소속은 여기서 비운다. 그 팀에 남은 사람이 있는 팀장은 비우지 않는다."""
        current = _enrollment_of(tx, member_id)
        if current is None or current["course_id"] == course_id:
            return current
        if current["admin_enrollment_id"] == current["enrollment_id"] and _others(tx, current):
            raise Refused(409, "앞 과정의 팀에서 팀장이에요. 그 팀의 새 팀장을 먼저 등록해 주세요.")
        self._leave(tx, current)
        return None

    def _exclude(self, tx: Transaction, course_id: str, member_id: str, reuse_name: bool) -> str:
        membership = tx.one("SELECT course_membership_id, member_id, roster_entry_id FROM course_memberships "
                            "WHERE course_id = ? AND member_id = ? AND is_active = 1", (course_id, member_id))
        if membership is None or membership["member_id"] != member_id:
            raise Refused(404, "이 과정에 참여 중인 교육생이 아니에요.")
        now = timestamp(self._now())
        tx.execute("UPDATE course_memberships SET left_at = ?, is_active = NULL WHERE course_membership_id = ?",
                   (now, membership["course_membership_id"]))
        if not reuse_name:
            tx.execute("UPDATE course_roster SET closed_at = ? WHERE roster_entry_id = ?", (now, membership["roster_entry_id"]))
        enrollment = _enrollment_of(tx, member_id)
        if enrollment is not None and enrollment["course_id"] == course_id:
            self._leave(tx, enrollment)
        return membership["course_membership_id"]

    def _revoke(self, tx: Transaction, institution_id: str, team: dict[str, Any], member_id: str) -> list[str]:
        """옛 팀장의 권한을 회수할 작업을 이 과정이 쓰는 계정마다 한 행 적는다."""
        person = tx.one("SELECT github_id FROM members WHERE member_id = ?", (member_id,))
        accounts = tx.all("SELECT cloud_account_id FROM cloud_accounts WHERE institution_id = ? AND account_ref IS NOT NULL "
                          "AND disconnected_at IS NULL AND (course_id IS NULL OR course_id = ?) ORDER BY cloud_account_id",
                          (institution_id, team["course_id"]))
        made = []
        for account in accounts:
            made.append("rev_" + secrets.token_hex(12))
            tx.insert("access_revocations", revocation_id=made[-1], team_id=team["team_id"], github_id=person["github_id"],
                      cloud_account_id=account["cloud_account_id"], state=REVOKING, attempts=0, created_at=timestamp(self._now()))
        return made

    def _keep_access(self, tx: Transaction, team_id: str, member_id: str) -> None:
        """회수를 기다리는 사람을 다시 팀장으로 정할 때(ERD 9절). 아직 부르지 않은 회수는 취소하고, 부른 적이 있으면 거부한다."""
        person = tx.one("SELECT github_id FROM members WHERE member_id = ?", (member_id,))
        waiting = tx.all("SELECT attempts FROM access_revocations WHERE team_id = ? AND github_id = ? AND state = ?" + tx.for_update,
                         (team_id, person["github_id"], REVOKING))
        if any(row["attempts"] for row in waiting):
            raise Refused(409, "이 사람의 이전 권한을 회수하는 중이에요. 회수가 끝난 것을 확인한 뒤 다시 시도해 주세요.")
        tx.execute("UPDATE access_revocations SET state = ? WHERE team_id = ? AND github_id = ? AND state = ?",
                   (REVOKE_CANCELLED, team_id, person["github_id"], REVOKING))

    def _change(self, code: str, institution_id: str, github_id: int, fn: Callable[..., Any],
                saved: Callable[[Any], bool | None]) -> Any:
        def work(tx: Transaction, _number: str) -> tuple[Any, dict[str, Any] | None]:
            lock_institution(tx, institution_id)
            who = acting_manager(tx, institution_id, github_id)
            result, details = fn(tx, who)
            return result, None if details is None else {**who, **details}
        return self._audit.change(code, work, saved, unknown=_UNKNOWN)

    def _exists(self, institution_id: str, where: str, *values: Any) -> bool:
        with self._database.transaction() as tx:
            lock_institution(tx, institution_id)                            # 끊긴 연결의 저장이 아직 끝나지 않았으면 여기서 기다린다
            return bool(tx.all(f"SELECT 1 AS found FROM {where}", values))


def _team(tx: Transaction, institution_id: str, team_id: str) -> dict[str, Any]:
    row = tx.one("SELECT team_id, institution_id, course_id, admin_enrollment_id, admin_generation FROM teams WHERE team_id = ?",
                 (team_id,))
    # MySQL은 끝의 빈칸을 무시하고 찾으므로 번호를 다시 대조한다
    if row is None or (row["team_id"], row["institution_id"]) != (team_id, institution_id) or row["course_id"] is None:
        raise Refused(404, "그 팀을 찾을 수 없어요.")
    return row


def _in_course(tx: Transaction, institution_id: str, course_id: str, member_id: str) -> None:
    """이 기관의 활성 교육생이고 이 과정에 참여한 기록이 있어야 한다. 앞 과정 팀의 새 팀장은 이것으로 본다.

    다음 과정에 가입한 사람도 제외되지 않았으면 앞 과정의 팀을 이어받을 수 있다(그러지 않으면 옛 팀장이 빠질 수 없다).
    """
    row = tx.one("SELECT member_id, institution_id, role, status FROM members WHERE member_id = ?", (member_id,))
    found = (member_id, institution_id, STUDENT, ACTIVE)
    if row is None or (row["member_id"], row["institution_id"], row["role"], row["status"]) != found or not tx.all(
            "SELECT course_membership_id FROM course_memberships WHERE course_id = ? AND member_id = ? AND is_active = 1",
            (course_id, member_id)):
        raise Refused(409, _NOT_IN_COURSE)


def _student(tx: Transaction, institution_id: str, course_id: str, member_id: str) -> None:
    """팀에 넣는 사람은 `_in_course`에 더해, 지금 참여 중인 과정이 이 과정이어야 한다."""
    _in_course(tx, institution_id, course_id, member_id)
    course = current_course(tx, member_id)
    if course is None or course["course_id"] != course_id:
        raise Refused(409, _NOT_IN_COURSE)


def _others(tx: Transaction, enrollment: dict[str, Any]) -> bool:
    """그 팀에 이 사람 말고 남은 팀원이 있는가."""
    return bool(tx.all("SELECT enrollment_id FROM enrollments WHERE team_id = ? AND active_member_id IS NOT NULL "
                       "AND enrollment_id <> ?", (enrollment["team_id"], enrollment["enrollment_id"])))


def _enrollment_of(tx: Transaction, member_id: str) -> dict[str, Any] | None:
    return tx.one("SELECT e.enrollment_id, e.member_id, e.team_id, e.team_role, t.course_id, t.admin_enrollment_id "
                  "FROM enrollments e JOIN teams t ON t.team_id = e.team_id WHERE e.active_member_id = ?", (member_id,))
