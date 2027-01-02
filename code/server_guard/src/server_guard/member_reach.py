"""허용 목록에 없는 사람이 기관 회원으로 로그인했을 때 쓸 수 있는 경로(이슈 #603).

- 팀장이 있는 팀의 교육생은 모든 기능을 쓴다. 과정에 가입한 교육생은 **지금 과정의 팀**만 센다(앞 과정의 팀은 세지 않는다). 팀이 없거나 팀장이 정해지지 않은 교육생은 자기 가입 상태만 본다.
  비용을 셀 과정이 없어 자원 만들기와 LLM을 부르는 기능을 함께 막는다.
- 담당 기관은 기관 관리 경로만 쓴다. 팀이 없어 비용을 셀 과정이 없는 것은 같다.
- 막을 경로가 아니라 **열어 줄 경로**를 적는다. 새로 생긴 경로는 여기에 적기 전까지 막힌다.
"""
from __future__ import annotations

from .db import Database, Transaction
from .org_members import ACTIVE, MANAGER, STUDENT, current_course

ALL, ORG_ONLY, WAITING = "all", "org_only", "waiting"
_OWN_STATUS = "/api/me/memberships"
_ORG_PATHS = ("/api/org/", "/api/courses/")
_REFUSALS = {ORG_ONLY: "담당 기관 계정으로는 쓸 수 없는 기능이에요.",
             WAITING: "아직 팀이 정해지지 않았어요. 담당 기관이 팀과 팀장을 정하면 시작할 수 있어요."}


class MemberReach:
    def __init__(self, database: Database) -> None:
        self._database = database

    def __call__(self, github_id: int) -> str | None:
        """활성 회원이 아니면 None. 여러 기관의 회원이면 가장 넓은 것을 준다."""
        with self._database.transaction() as tx:
            rows = tx.all("SELECT m.member_id, m.role, t.course_id, t.admin_enrollment_id FROM members m "
                          "LEFT JOIN enrollments e ON e.active_member_id = m.member_id LEFT JOIN teams t ON t.team_id = e.team_id "
                          "WHERE m.github_id = ? AND m.status = ? AND m.role IN (?, ?)", (github_id, ACTIVE, MANAGER, STUDENT))
            if any(_in_a_led_team(tx, row) for row in rows):
                return ALL
        if any(row["role"] == MANAGER for row in rows):
            return ORG_ONLY
        return WAITING if rows else None


def _in_a_led_team(tx: Transaction, row: dict) -> bool:
    if row["role"] != STUDENT or row["admin_enrollment_id"] is None:
        return False
    course = current_course(tx, row["member_id"])
    return course is None or course["course_id"] == row["course_id"]


def refusal(reach: str, path: str) -> str | None:
    """이 범위의 사람이 쓸 수 없는 경로면 화면에 보여 줄 문장을 준다."""
    if reach == ALL or path == _OWN_STATUS or (reach == ORG_ONLY and path.startswith(_ORG_PATHS)):
        return None
    return _REFUSALS[reach]
