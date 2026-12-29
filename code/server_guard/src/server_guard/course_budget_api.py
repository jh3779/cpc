"""교육 과정의 사용액과 남은 예산을 담당 기관에 주는 경로(D-121 ①). 계산은 `course_budget`이 한다. 예산을 정하는 경로는 `course_settings_api`다."""
from __future__ import annotations

import logging
from collections.abc import Callable
from decimal import ROUND_HALF_UP, Decimal

from fastapi import APIRouter, Request
from pydantic import BaseModel

from .course_access import Manages, manager_access
from .course_budget import REASONS, CourseBudget, CourseBudgets
from .plan_cost_api import NOTE, SNAPSHOT_NOTE

_log = logging.getLogger(__name__)


class CourseUnconfirmedOut(BaseModel):
    reason: str
    resources: int | None                          # 이 이유가 있는 자원 수. 자원으로 셀 수 없는 이유면 null
    message: str


class CourseBudgetOut(BaseModel):
    course_id: str
    name: str | None
    starts_at: str
    ends_at: str                                   # 이 시각은 과정에 들지 않는다
    calculated_at: str
    collected_until: str | None
    confirmed: bool                                # 거짓이면 화면은 금액과 함께 「미확정」과 이유를 보여 준다
    limit_usd: str | None                          # null이면 기관이 과정 예산을 정하지 않았다. 아래 rate_percent~projected_over_by_usd도 null이다
    used_usd: str                                  # 클라우드 + CPC 사용료(미확정 호출은 최대 금액)
    cloud_usd: str
    snapshot_usd: str                              # `cloud_usd`에 이미 들어 있다. 원본 디스크 전체 크기로 계산한 최대 추정
    llm_usd: str                                   # 확정된 CPC 사용료
    llm_unconfirmed_count: int
    llm_unconfirmed_max_usd: str
    llm_unconfirmed_counted_usd: str               # 그 가운데 `used_usd`에 넣은 금액. 월 대조로 줄인 호출이 있으면 최대 금액보다 작다
    planned_usd: str                               # 지금 있는 자원이 기한까지 더 쓸 비용. 기한이 되면 지운다고 본다. `used_usd`에 들어 있지 않다
    rate_percent: str | None
    remaining_usd: str | None
    over_by_usd: str | None
    stage: str | None                              # notice · caution · block_new · stop_running. 아직 어느 단계도 아니면 null
    projected_over_by_usd: str | None              # 사용액에 planned_usd를 더했을 때 한도를 넘는 금액
    unconfirmed: list[CourseUnconfirmedOut]
    note: str


def _usd(amount: Decimal | None) -> str | None:
    return None if amount is None else format(amount.quantize(Decimal("0.000001"), ROUND_HALF_UP), "f")


def _out(found: CourseBudget) -> CourseBudgetOut:
    course, cloud, llm, report = found.course, found.cloud, found.llm, found.report
    return CourseBudgetOut(
        course_id=course.course_id, name=course.name, starts_at=course.start.isoformat(), ends_at=course.end.isoformat(),
        calculated_at=found.calculated_at.isoformat(timespec="seconds"),
        collected_until=None if cloud.collected_until is None else cloud.collected_until.isoformat(timespec="seconds"),
        confirmed=not found.unconfirmed, limit_usd=_usd(course.limit),
        used_usd=_usd(cloud.total + llm.confirmed + llm.unconfirmed_counted), cloud_usd=_usd(cloud.total), snapshot_usd=_usd(cloud.snapshot),
        llm_usd=_usd(llm.confirmed),
        llm_unconfirmed_count=llm.unconfirmed_count, llm_unconfirmed_max_usd=_usd(llm.unconfirmed_max),
        llm_unconfirmed_counted_usd=_usd(llm.unconfirmed_counted), planned_usd=_usd(found.planned),
        rate_percent=None if report is None else format(report.rate_percent.quantize(Decimal("0.01"), ROUND_HALF_UP), "f"),
        remaining_usd=None if report is None else _usd(report.remaining), over_by_usd=None if report is None else _usd(report.over_by),
        stage=None if report is None else report.stage, projected_over_by_usd=None if report is None else _usd(report.projected_over_by),
        unconfirmed=[CourseUnconfirmedOut(reason=r, resources=n, message=REASONS[r]) for r, n in found.unconfirmed.items()],
        note=f"{NOTE} {SNAPSHOT_NOTE}" if cloud.snapshot or found.planned_snapshot else NOTE)


def router(budgets: Callable[[], CourseBudgets | None], manages: Callable[[], Manages | None],
           user_id: Callable[[Request], int | None], require_current: Callable[[Request], None]) -> APIRouter:
    """`manages()`가 주는 함수의 약속은 `course_access.Manages`에 있다(`org_registration_api`와 같다)."""
    r = APIRouter()

    @r.get("/api/courses/{course_id}/budget", response_model=CourseBudgetOut)
    def course_budget(course_id: str, request: Request) -> CourseBudgetOut:
        uid, source, is_manager = user_id(request), budgets(), manages()
        with manager_access(uid, source, is_manager, not_ready="이 서버는 아직 과정 예산을 계산하지 않아요.",
                            failed="과정 예산을 읽지 못했어요. 잠시 뒤 다시 시도해 주세요.", log=_log,
                            log_format="과정 예산을 계산하지 못했다: %s") as require_manager:
            require_manager(source.institution_of(course_id))
            found = source.of(course_id)
        require_current(request)
        return _out(found)

    return r
