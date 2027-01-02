"""이름 명단과 초대 링크를 담당 기관이 다루는 경로와, 교육생이 링크로 가입하는 경로(3.1, 이슈 #603). 규칙과 저장은 `course_invites`가 한다.

`/api/invites/…` 두 개는 로그인하지 않은 사람이 쓴다. 링크의 비밀값은 주소에 남지 않게 본문으로만 받는다.
"""
from __future__ import annotations

import logging
from collections.abc import Callable
from contextlib import contextmanager
from functools import partial
from typing import Any

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field

from .course_access import Manages, NotMine, manager_access
from .course_invites import CONSENT_TEXTS, CONSENT_VERSION, STOP_AT_90, CourseInvites, Refused
from .course_settings import CourseNotFound
from .org_audit import ResultUnknown
from .web_auth import Join

_log = logging.getLogger(__name__)
_NOT_READY = "이 서버는 아직 초대와 역할을 저장하지 않아요."
_FAILED = "회원 정보를 읽거나 저장하지 못했어요. 잠시 뒤 다시 시도해 주세요."


class _Body(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class NamesIn(_Body):
    names: list[str] = Field(max_length=2000)


class InviteIn(_Body):
    student_cap: int
    expires_on: str = Field(max_length=10)         # 2027-03-31. 한국 시간이고 이 날까지 쓸 수 있다


class TokenIn(_Body):
    token: str = Field(max_length=200)


class StartIn(TokenIn):
    name: str = Field(max_length=400)
    stop_at_90: bool | None = None                 # 고르지 않은 것을 「동의 안 함」으로 넘기지 않는다
    text_version: str = Field(max_length=40)


@contextmanager
def _refusals():
    try:
        yield
    except CourseNotFound:
        raise NotMine from None
    except Refused as error:
        raise HTTPException(error.status, str(error)) from None
    except ResultUnknown as error:
        _log.error("초대·명단이 저장됐는지 확인하지 못했다: %s", type(error.__cause__).__name__)
        raise HTTPException(503, str(error)) from None


def manager_gate(store: Callable[[], Any], manages: Callable[[], Manages | None],
                 user_id: Callable[[Request], int | None], require_current: Callable[[Request], None]):
    """`with gate(request, org) as (저장소, GitHub 숫자 ID)`. 그 기관의 담당에게만 준다. 팀 경로(`org_teams_api`)도 쓴다."""
    @contextmanager
    def allowed(request: Request, org: str):
        uid, source = user_id(request), store()
        with manager_access(uid, source, manages(), not_ready=_NOT_READY, failed=_FAILED, log=_log,
                            log_format="초대·명단을 읽거나 저장하지 못했다: %s") as require_manager, _refusals():
            require_manager(org)
            require_current(request)
            yield source, uid
    return allowed


def manager_router(store: Callable[[], CourseInvites | None], manages: Callable[[], Manages | None],
                   user_id: Callable[[Request], int | None], require_current: Callable[[Request], None],
                   invite_url: Callable[[str], str]) -> APIRouter:
    r = APIRouter(prefix="/api/org/{org}/courses/{course_id}")
    allowed = manager_gate(store, manages, user_id, require_current)

    @r.get("/students")
    def students(org: str, course_id: str, request: Request) -> dict[str, Any]:
        with allowed(request, org) as (source, _):
            return source.students(org, course_id)

    @r.post("/roster")
    def add_names(org: str, course_id: str, body: NamesIn, request: Request) -> dict[str, Any]:
        with allowed(request, org) as (source, uid):
            return source.add_names(org, course_id, body.names, github_id=uid)

    @r.post("/roster/{roster_entry_id}/remove")
    def remove_name(org: str, course_id: str, roster_entry_id: str, body: _Body, request: Request) -> dict[str, Any]:
        with allowed(request, org) as (source, uid):
            source.remove_name(org, course_id, roster_entry_id, github_id=uid)
            return {"roster_entry_id": roster_entry_id, "removed": True}

    @r.post("/blocked/{course_join_attempt_id}/unblock")
    def unblock(org: str, course_id: str, course_join_attempt_id: str, body: _Body, request: Request) -> dict[str, Any]:
        with allowed(request, org) as (source, uid):
            source.unblock(org, course_id, course_join_attempt_id, github_id=uid)
            return {"course_join_attempt_id": course_join_attempt_id, "unblocked": True}

    @r.get("/invites")
    def invites(org: str, course_id: str, request: Request) -> dict[str, Any]:
        with allowed(request, org) as (source, _):
            return source.invites(org, course_id)

    @r.post("/invites")
    def create(org: str, course_id: str, body: InviteIn, request: Request) -> dict[str, Any]:
        with allowed(request, org) as (source, uid):
            made, token = source.create(org, course_id, student_cap=body.student_cap, expires_on=body.expires_on, github_id=uid)
            return {**made, "url": invite_url(token)}

    @r.post("/invites/{invite_id}/cancel")
    def cancel(org: str, course_id: str, invite_id: str, body: _Body, request: Request) -> dict[str, Any]:
        with allowed(request, org) as (source, uid):
            return source.cancel(org, course_id, invite_id, github_id=uid)

    return r


def student_router(store: Callable[[], CourseInvites | None], login_enabled: Callable[[], bool],
                   begin_login: Callable[[Response, Join], str]) -> APIRouter:
    """`begin_login(응답, 가입시키는 함수)`은 로그인 상태 쿠키를 응답에 싣고 GitHub 주소를 준다."""
    r = APIRouter(prefix="/api/invites")

    @contextmanager
    def opened():
        if not login_enabled():
            raise HTTPException(404, "이 서버는 로그인을 쓰지 않아요.")
        source = store()
        if source is None:
            raise HTTPException(409, _NOT_READY)
        try:
            with _refusals():
                yield source
        except HTTPException:
            raise
        except Exception as error:                 # DB 드라이버마다 예외가 다르다. 원문에는 접속 정보가 있을 수 있어 종류만 남긴다
            _log.error("초대를 확인하지 못했다: %s", type(error).__name__)
            raise HTTPException(503, _FAILED) from None

    @r.post("/preview")
    def preview(body: TokenIn) -> dict[str, Any]:
        with opened() as source:
            invite = source.check(body.token)
            return {"institution_name": invite.institution_name, "course_name": invite.course_name, "starts_on": invite.starts_on,
                    "ends_on": invite.ends_on, "expires_on": invite.expires_on,
                    "consent": {"kind": STOP_AT_90, "text_version": CONSENT_VERSION, "text": CONSENT_TEXTS[CONSENT_VERSION]}}

    @r.post("/start")
    def start(body: StartIn, response: Response) -> dict[str, str]:
        """이름이 명단과 맞는지는 여기서 알려 주지 않는다. 로그인하지 않은 사람이 명단을 알아내지 못하게 로그인 뒤에 본다."""
        with opened() as source:
            invite = source.check(body.token)
            if body.text_version != CONSENT_VERSION:
                raise Refused(409, "동의 문구가 바뀌었어요. 화면을 새로 고친 뒤 다시 확인해 주세요.")
            if not body.name.strip():
                raise Refused(422, "이름을 적어 주세요.")
            if body.stop_at_90 is None:
                raise Refused(422, "예산 90% 중지에 동의하는지 골라 주세요.")
            join = partial(source.join, invite, name=body.name, stop_at_90=body.stop_at_90, text_version=body.text_version)
            return {"login_url": begin_login(response, join)}

    return r
