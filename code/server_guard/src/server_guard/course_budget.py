"""교육 과정 하나의 사용액·남은 예산과, 승인 요청문에 붙일 예산 판정(D-121 ②~④, D-140). 클라우드·LLM을 부르지 않고 **아무 조치도 하지 않는다.**

- 과정 예산은 `courses.budget_limit_usd`에서만 읽는다. 요청에 적힌 금액은 쓰지 않는다. 값은 담당 기관이 정한다(`course_settings`).
- 과정의 비용은 그 과정의 팀이 만든 계획의 자원(`plan_owners.team_id`)과 그 팀의 LLM 호출 가운데 **과정 기간 안**의 것이다.
  기간 밖의 비용과 소속 없는 계획의 비용은 과정에서 빼지 않는다(D-121 ③).
- 기간은 `starts_on` 0시부터 `ends_on`이 끝날 때까지이고 한국 시간으로 본다(시간대는 결정에 없어 임시로 정했다).
- 서버가 아직 기록하지 않는 것(`not_recorded`)이 있으면 0원으로 넘기지 않고 「미확정」으로 둔다. 기록하는 코드를 연결할 때 하나씩 뺀다.
- 80% 만들기 막기와 90% 중지는 여기서 하지 않는다.

부르는 쪽의 책임: `of`를 요청한 사람이 그 기관의 담당인지 확인한다.
"""
from __future__ import annotations

import logging
import math
from collections.abc import Callable, Collection, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from typing import Any

from .cost_compare import EXCEEDED, REACHED, UNCONFIRMED, WITHIN, Thresholds, UsageReport, check_budget, usage_report
from .db import Database, Transaction, money
from .model import ResourceSpec
from .plan_cost import REASONS as COST_REASONS
from .plan_cost import RESOURCE_COLUMNS, PlanCost, PlanCosts, ReadAt, snapshot_part
from .pricing import estimate

_log = logging.getLogger(__name__)
KST = timezone(timedelta(hours=9))
RESERVED, LLM_UNCONFIRMED, CONFIRMED, CANCELLED = "예약", "미확정", "확정", "취소"      # `llm_usage_records.state`(D-144 ⑥)
RESOURCES_NOT_LINKED, LLM_NOT_RECORDED = "resources_not_linked", "llm_not_recorded"
NOT_YET = frozenset({RESOURCES_NOT_LINKED, LLM_NOT_RECORDED})
REASONS = {
    **COST_REASONS,
    RESOURCES_NOT_LINKED: "만든 자원을 계획에 연결하는 기능이 아직 없어 빠진 비용이 있을 수 있어요.",
    LLM_NOT_RECORDED: "CPC 사용료를 아직 기록하지 않아 금액에서 빠졌어요.",
}
_VERDICTS = {
    WITHIN: "이 계획을 더해도 한도 이내",
    REACHED: "이 계획을 더하면 한도에 도달",
    EXCEEDED: "이 계획을 더하면 한도 초과",
    UNCONFIRMED: "확인하지 못함(지금까지 쓴 금액이나 이 계획의 비용을 모두 확인하지 못함)",
}


class UnreadableBudget(Exception):
    """저장된 과정·기관 설정이나 LLM 기록이 약속한 모양이 아니다. 그 값만 빼고 계산하지 않는다."""


@dataclass(frozen=True)
class Course:
    course_id: str
    name: str | None
    limit: Decimal | None                                 # None이면 기관이 아직 정하지 않았다
    start: datetime
    end: datetime                                         # 이 시각은 기간에 들지 않는다
    thresholds: Thresholds


@dataclass(frozen=True)
class LlmCost:
    """CPC 사용료(LLM 호출 원가). 「예약」과 「미확정」은 호출 전에 잡은 최대 금액으로 센다."""
    confirmed: Decimal
    unconfirmed_max: Decimal
    unconfirmed_counted: Decimal                          # 예산에 넣는 금액. 월 대조로 줄인 호출은 줄인 금액이다(D-140)
    unconfirmed_count: int


@dataclass(frozen=True)
class CourseBudget:
    course: Course
    calculated_at: datetime
    cloud: PlanCost
    llm: LlmCost
    planned: Decimal                                      # 지금 있는 자원이 기한까지 더 쓸 비용
    planned_snapshot: Decimal                             # `planned`에 들어 있는 스냅샷 금액(최대 추정)
    unconfirmed: dict[str, int | None]                    # 이유 → 자원 수(자원으로 셀 수 없으면 None). 비어 있으면 확정이다
    report: UsageReport | None                            # 과정 예산이 없으면 None


class CourseBudgets:
    def __init__(self, database: Database, collected_from: ReadAt, collected_until: ReadAt, *, now: Callable[[], datetime],
                 not_recorded: Collection[str] = NOT_YET) -> None:
        if not set(not_recorded) <= NOT_YET:
            raise ValueError("not_recorded")
        self._database, self._costs, self._now = database, PlanCosts(database, collected_from, collected_until, now=now), now
        self._not_recorded = tuple(sorted(not_recorded))

    def institution_of(self, course_id: str) -> str | None:
        with self._database.transaction() as tx:
            row = tx.one("SELECT institution_id FROM courses WHERE course_id = ?", (course_id,))
        return None if row is None else row["institution_id"]

    def of(self, course_id: str) -> CourseBudget:
        now = self._now()
        with self._database.transaction() as tx:
            course = _course(tx, course_id)
            rows = tx.all(f"SELECT {RESOURCE_COLUMNS} FROM resources r JOIN cloud_accounts c ON c.cloud_account_id = r.cloud_account_id "
                          "JOIN plan_owners p ON p.plan_id = r.plan_id JOIN teams t ON t.team_id = p.team_id WHERE t.course_id = ?", (course_id,))
            llm = _llm(tx, course)
        cloud = self._costs.measure(rows, as_of=min(now, course.end), since=course.start)
        ahead = self._costs.ahead(rows, since=max(now, course.start), end=course.end)
        planned = sum((c.total for c in ahead), Decimal(0))
        unconfirmed = {**cloud.unconfirmed, **dict.fromkeys(self._not_recorded)}
        report = None if course.limit is None else usage_report(
            course.limit, cloud=cloud.total, cloud_confirmed=not unconfirmed, llm_confirmed=llm.confirmed,
            llm_unconfirmed_max=llm.unconfirmed_max, llm_unconfirmed_count=llm.unconfirmed_count,
            llm_unconfirmed_counted=llm.unconfirmed_counted, planned_remaining=planned, thresholds=course.thresholds)
        return CourseBudget(course, now, cloud, llm, planned, snapshot_part(ahead), unconfirmed, report)

    def request_line(self, github_id: int, specs: Sequence[ResourceSpec], *, region: str, days: int) -> str | None:
        """승인 요청문에 붙일 한 구절. 과정에 속하지 않은 사람이면 None이다. 읽지 못해도 요청을 막지 않는다.

        요청하는 교육생에게도 보이므로 과정의 한도·사용액·초과액은 적지 않는다. 그 금액은 담당 기관이 보는 값이다(D-121 ①).
        """
        try:
            verdict = self._verdict(github_id, specs, region, days)
        except Exception as error:                        # DB 드라이버마다 예외가 다르다. 원문에는 접속 정보가 있을 수 있어 종류만 남긴다
            _log.error("과정 예산을 판정하지 못했다: %s", type(error).__name__)
            verdict = "확인하지 못함(예산 기록을 읽지 못함)"
        return None if verdict is None else f"과정 예산: {verdict}"

    def _verdict(self, github_id: int, specs: Sequence[ResourceSpec], region: str, days: int) -> str | None:
        with self._database.transaction() as tx:
            courses = [r["course_id"] for r in tx.all(
                "SELECT DISTINCT t.course_id FROM members m JOIN enrollments e ON e.active_member_id = m.member_id "
                "JOIN teams t ON t.team_id = e.team_id WHERE m.github_id = ? AND t.course_id IS NOT NULL", (github_id,))]
        if not courses:
            return None
        if len(courses) > 1:                              # 기관이 다르면 한 사람이 과정 둘에 있을 수 있다. 어느 과정의 비용인지 고르지 않는다
            return "확인하지 못함(속한 과정이 여러 개)"
        found = self.of(courses[0])
        course, now = found.course, found.calculated_at
        if not course.start <= now < course.end:
            return "판정하지 않음(과정 기간이 아님)"
        if course.limit is None:
            return "정해지지 않음"
        left = math.ceil((course.end - now) / timedelta(days=1))       # 과정이 끝난 뒤의 비용은 과정에서 빼지 않는다. 하루가 안 되면 하루로 센다
        used = found.cloud.total + found.llm.confirmed + found.llm.unconfirmed_counted + found.planned
        candidate = estimate(specs, region=region, days=min(days, left))
        return _VERDICTS[check_budget(course.limit, None if found.unconfirmed else used, candidate).status]


def _course(tx: Transaction, course_id: str) -> Course:
    row = tx.one("SELECT c.name, c.budget_limit_usd, c.starts_on, c.ends_on, i.notice_pct, i.warn_pct, i.block_pct, i.stop_pct "
                 "FROM courses c JOIN institutions i ON i.institution_id = c.institution_id WHERE c.course_id = ?", (course_id,))
    if row is None:
        raise KeyError("course")
    try:
        start, last = (datetime.combine(date.fromisoformat(row[name]), datetime.min.time(), KST) for name in ("starts_on", "ends_on"))
        set_by_org = {name: row[column] for name, column in
                      (("notice", "notice_pct"), ("caution", "warn_pct"), ("block_new", "block_pct"), ("stop_running", "stop_pct"))}
        thresholds = Thresholds(**{name: value for name, value in set_by_org.items() if value is not None})
        limit = money(row["budget_limit_usd"])
    except (TypeError, ValueError, ArithmeticError):
        raise UnreadableBudget("course") from None
    if last < start:
        raise UnreadableBudget("period")
    return Course(course_id, row["name"], limit, start, last + timedelta(days=1), thresholds)


def _llm(tx: Transaction, course: Course) -> LlmCost:
    confirmed = most = counted = Decimal(0)
    count = 0
    for row in tx.all("SELECT l.state, l.cost_usd, l.reserved_cost_usd, l.adjusted_cost_usd, l.called_at FROM llm_usage_records l "
                      "JOIN teams t ON t.team_id = l.team_id WHERE t.course_id = ?", (course.course_id,)):
        cost, reserved, adjusted = _cost(row, "cost_usd"), _cost(row, "reserved_cost_usd"), _cost(row, "adjusted_cost_usd")
        if not course.start <= _time(row["called_at"]) < course.end:
            continue
        if row["state"] == CONFIRMED and cost is not None:
            confirmed += cost
        elif row["state"] in (RESERVED, LLM_UNCONFIRMED) and reserved is not None and (adjusted is None or adjusted <= reserved):
            count, most, counted = count + 1, most + reserved, counted + (reserved if adjusted is None else adjusted)
        elif row["state"] != CANCELLED:
            raise UnreadableBudget("llm_usage_records")
    return LlmCost(confirmed, most, counted, count)


def _cost(row: dict[str, Any], column: str) -> Decimal | None:
    try:
        value = money(row[column])
    except ArithmeticError:
        raise UnreadableBudget(column) from None
    if value is not None and not (value.is_finite() and value >= 0):
        raise UnreadableBudget(column)
    return value


def _time(value: str) -> datetime:
    try:
        at = datetime.fromisoformat(value)
    except (TypeError, ValueError):
        raise UnreadableBudget("called_at") from None
    if at.utcoffset() is None:
        raise UnreadableBudget("called_at")
    return at
