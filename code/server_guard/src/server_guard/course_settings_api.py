"""담당 기관이 교육 과정의 이름·기간·예산을 보고 정하는 경로(D-121 ③). 규칙과 저장은 `course_settings`가 한다.

고치는 것도 POST다 — 앱의 Origin 검사가 POST에만 있다(`api.py`). 담당이 아닌 기관, 없는 기관, 다른 기관의 과정은 모두 같은 404다.
"""
from __future__ import annotations

import logging
from collections.abc import Callable
from contextlib import contextmanager

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field

from .course_settings import CourseConflict, CourseNotFound, CourseSettings, InvalidCourse, SavedCourse, checked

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


def router(settings: Callable[[], CourseSettings | None], manages: Callable[[], Callable[[int, str], bool] | None],
           user_id: Callable[[Request], int | None], require_current: Callable[[Request], None]) -> APIRouter:
    """`manages`의 약속은 `course_budget_api.router`와 같다."""
    r = APIRouter(prefix="/api/org/{org}/courses")

    @contextmanager
    def allowed(request: Request, org: str):
        """그 기관의 담당에게만 저장소를 주고, 저장소의 예외를 HTTP 응답으로 바꾼다."""
        uid, source, is_manager = user_id(request), settings(), manages()
        if uid is None:
            raise HTTPException(401, "로그인이 필요해요.")
        if source is None or is_manager is None:
            raise HTTPException(409, "이 서버는 아직 교육 과정을 저장하지 않아요.")
        try:
            if is_manager(uid, org) is not True:
                raise CourseNotFound("institution")
            require_current(request)
            yield source
        except HTTPException:
            raise
        except CourseNotFound:
            raise HTTPException(404, "담당하는 기관의 과정이 아니에요.") from None
        except InvalidCourse as error:
            raise HTTPException(422, str(error)) from None
        except CourseConflict as error:
            raise HTTPException(409, str(error)) from None
        except Exception as error:                 # DB 드라이버마다 예외가 다르다. 원문에는 접속 정보가 있을 수 있어 종류만 남긴다
            _log.error("교육 과정을 읽거나 저장하지 못했다: %s", type(error).__name__)
            raise HTTPException(503, "교육 과정을 읽거나 저장하지 못했어요. 잠시 뒤 다시 시도해 주세요.") from None

    @r.get("", response_model=CoursesOut)
    def courses(org: str, request: Request) -> CoursesOut:
        with allowed(request, org) as source:
            return CoursesOut(courses=[_out(saved) for saved in source.of(org)])

    @r.post("", response_model=CourseOut)
    def create(org: str, body: CourseIn, request: Request) -> CourseOut:
        with allowed(request, org) as source:
            return _out(source.create(org, checked(**body.model_dump())))

    @r.post("/{course_id}", response_model=CourseOut)
    def change(org: str, course_id: str, body: CourseChangeIn, request: Request) -> CourseOut:
        with allowed(request, org) as source:
            return _out(source.change(org, course_id, checked(**body.model_dump(exclude={"version"})), version=body.version))

    return r
