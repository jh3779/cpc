"""담당 기관이 팀과 제외를 다루는 경로(3.3, 이슈 #603). 규칙과 저장은 `org_teams`가 한다."""
from __future__ import annotations

from collections.abc import Callable
from typing import Any

from fastapi import APIRouter, Request
from pydantic import Field

from .course_access import Manages
from .course_invites_api import Body, manager_gate
from .org_teams import OrgTeams

_ID = 191


class TeamIn(Body):
    name: str = Field(max_length=200)
    course_id: str = Field(max_length=_ID)
    admin_member_id: str = Field(max_length=_ID)


class MemberIn(Body):
    member_id: str = Field(max_length=_ID)
    from_team_id: str | None = Field(default=None, max_length=_ID)   # 다른 팀에서 옮길 때 지금 팀


class AdminIn(Body):
    new_admin_member_id: str = Field(max_length=_ID)
    admin_generation: int
    remove_previous: bool = False
    reuse_name: bool = False


class RemoveIn(Body):
    reuse_name: bool = False                                          # 제외한 사람이 쓰던 이름을 다시 쓸 수 있게 한다


class ReadmitIn(Body):
    reopen_name: bool = True                                          # 쓰던 이름의 막힘도 푼다


def router(store: Callable[[], OrgTeams | None], manages: Callable[[], Manages | None],
           user_id: Callable[[Request], int | None], require_current: Callable[[Request], None]) -> APIRouter:
    r = APIRouter(prefix="/api/org/{org}")
    allowed = manager_gate(store, manages, user_id, require_current)

    @r.post("/teams")
    def create(org: str, body: TeamIn, request: Request) -> dict[str, Any]:
        with allowed(request, org) as (source, uid):
            return source.create(org, body.course_id, body.name, body.admin_member_id, github_id=uid)

    @r.post("/teams/{team_id}/members")
    def add(org: str, team_id: str, body: MemberIn, request: Request) -> dict[str, Any]:
        with allowed(request, org) as (source, uid):
            return source.add(org, team_id, body.member_id, from_team_id=body.from_team_id, github_id=uid)

    @r.post("/teams/{team_id}/admin")
    def change_admin(org: str, team_id: str, body: AdminIn, request: Request) -> dict[str, Any]:
        with allowed(request, org) as (source, uid):
            return source.change_admin(org, team_id, body.new_admin_member_id, body.admin_generation,
                                       remove_previous=body.remove_previous, reuse_name=body.reuse_name, github_id=uid)

    @r.post("/courses/{course_id}/students/{member_id}/remove")
    def remove_student(org: str, course_id: str, member_id: str, body: RemoveIn, request: Request) -> dict[str, Any]:
        with allowed(request, org) as (source, uid):
            return source.remove_student(org, course_id, member_id, reuse_name=body.reuse_name, github_id=uid)

    @r.post("/courses/{course_id}/students/{member_id}/readmit")
    def readmit(org: str, course_id: str, member_id: str, body: ReadmitIn, request: Request) -> dict[str, Any]:
        with allowed(request, org) as (source, uid):
            return source.readmit(org, course_id, member_id, reopen_name=body.reopen_name, github_id=uid)

    @r.post("/courses/{course_id}/roster/{roster_entry_id}/reopen")
    def reopen_name(org: str, course_id: str, roster_entry_id: str, body: Body, request: Request) -> dict[str, Any]:
        with allowed(request, org) as (source, uid):
            return source.reopen_name(org, course_id, roster_entry_id, github_id=uid)

    return r
