"""담당 기관이 교육 과정의 이름·기간·예산을 보고 정하는 경로(D-121 ③). 규칙과 저장은 `course_settings`가 한다.

고치는 것도 POST다 — 앱의 Origin 검사가 POST에만 있다(`api.py`). 담당이 아닌 기관, 없는 기관, 다른 기관의 과정은 모두 같은 404다.
"""
from __future__ import annotations

import logging
from collections.abc import Callable
from contextlib import contextmanager

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field

from .course_access import Manages, NotMine, manager_access
from .course_settings import CourseConflict, CourseNotFound, CourseSettings, InvalidCourse, SavedCourse, checked
from .org_audit import ResultUnknown

_log = logging.getLogger(__name__)


class CourseIn(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    name: str = Field(max_length=400)
    starts_on: str = Field(max_length=10)          # 2026-12-28. 한국 시간의 날짜로 센다(`course_budget`)
    ends_on: str = Field(max_length=10)            # 이 날도 과정에 든다
    budget_limit_usd: str | None = Field(max_length=20)       # 달러 문자열. null은 「아직 정하지 않음」이고, 정한 뒤에는 null로 되돌리지 못한다


class CourseChangeIn(CourseIn):
    version: str = Field(max_length=64)            # 고치기 전에 읽은 값


class CourseOut(BaseModel):
    course_id: str
    name: str | None
    starts_on: str | None
    ends_on: str | None
    budget_limit_usd: str | None
    version: str


class CoursesOut(BaseModel):
    courses: list[CourseOut]


def _out(saved: SavedCourse) -> CourseOut:
    limit = saved.budget_limit_usd
    return CourseOut(course_id=saved.course_id, name=saved.name, starts_on=saved.starts_on, ends_on=saved.ends_on,
                     budget_limit_usd=None if limit is None else format(limit, "f"), version=saved.version)


def router(settings: Callable[[], CourseSettings | None], manages: Callable[[], Manages | None],
           user_id: Callable[[Request], int | None], require_current: Callable[[Request], None]) -> APIRouter:
    """`manages()`가 주는 함수의 약속은 `course_access.Manages`에 있다."""
    r = APIRouter(prefix="/api/org/{org}/courses")

    @contextmanager
    def allowed(request: Request, org: str):
        """그 기관의 담당에게만 저장소와 그 사람의 GitHub 숫자 ID를 주고, 저장소가 거절한 이유를 HTTP 응답으로 바꾼다."""
        uid, source, is_manager = user_id(request), settings(), manages()
        with manager_access(uid, source, is_manager, not_ready="이 서버는 아직 교육 과정을 저장하지 않아요.",
                            failed="교육 과정을 읽거나 저장하지 못했어요. 잠시 뒤 다시 시도해 주세요.", log=_log,
                            log_format="교육 과정을 읽거나 저장하지 못했다: %s") as require_manager:
            try:
                require_manager(org)
                require_current(request)
                yield source, uid
            except CourseNotFound:
                raise NotMine from None
            except InvalidCourse as error:
                raise HTTPException(422, str(error)) from None
            except CourseConflict as error:
                raise HTTPException(409, str(error)) from None
            except ResultUnknown as error:
                _log.error("교육 과정이 저장됐는지 확인하지 못했다: %s", type(error.__cause__).__name__)
                raise HTTPException(503, str(error)) from None

    @r.get("", response_model=CoursesOut)
    def courses(org: str, request: Request) -> CoursesOut:
        with allowed(request, org) as (source, _):
            return CoursesOut(courses=[_out(saved) for saved in source.of(org)])

    @r.post("", response_model=CourseOut)
    def create(org: str, body: CourseIn, request: Request) -> CourseOut:
        with allowed(request, org) as (source, uid):
            return _out(source.create(org, checked(**body.model_dump()), github_id=uid))

    @r.post("/{course_id}", response_model=CourseOut)
    def change(org: str, course_id: str, body: CourseChangeIn, request: Request) -> CourseOut:
        with allowed(request, org) as (source, uid):
            return _out(source.change(org, course_id, checked(**body.model_dump(exclude={"version"})), version=body.version,
                                      github_id=uid))

    return r
