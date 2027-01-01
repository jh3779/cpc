"""운영 변경 알림 API. `api.py`는 이 라우터를 연결하기만 한다(권한 확인 함수를 받아 쓴다)."""
from __future__ import annotations

import os
from pathlib import Path
from typing import Callable, Literal

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field

from .ops_connect import ConnectError
from .ops_watch import Conflict, NotFound, OpsWatchStore
from .web_history import ENV_WEB_DB, shared_database


def store_from_env() -> OpsWatchStore | None:
    """`web_history`와 같은 곳에 저장한다: 공용 DB나 `SERVER_GUARD_WEB_DB` 파일. 둘 다 없으면 저장하지 않는다."""
    database = shared_database(os.environ)
    if database is not None:
        return OpsWatchStore(database=database)
    raw = os.environ.get(ENV_WEB_DB, "").strip()
    return OpsWatchStore(Path(raw)) if raw else None


class _Body(BaseModel):
    model_config = ConfigDict(extra="forbid")
    plan_id: str = Field(min_length=1, max_length=200)


class ConfirmIn(_Body):
    watch_id: str = Field(min_length=1, max_length=64)      # 다시 등록한 감시 대상에 예전 화면의 확인이 닿지 않게
    seen_sha: str = Field(pattern=r"^[0-9a-f]{40}$")
    seen_revision: int = Field(ge=0)


class RespondIn(_Body):
    notice_id: str = Field(min_length=1, max_length=64)
    action: Literal["adopt", "hold", "modify"]
    reason: str = Field(default="", max_length=500)


def router(get_store: Callable[[], OpsWatchStore | None], own: Callable[[Request, str], None],
           actor: Callable[[Request], str], check: Callable[[Request, OpsWatchStore, str], dict], analysis: Callable[[], str]) -> APIRouter:
    r = APIRouter(prefix="/api/ops/changes")

    def opened(request: Request, plan_id: str) -> OpsWatchStore:
        own(request, plan_id)                                  # 남의 계획은 저장 여부와 상관없이 먼저 거절한다
        store = get_store()
        if store is None:
            raise HTTPException(409, "저장소가 설정되지 않아 변경 알림을 쓸 수 없어요.")
        return store

    def shown(store: OpsWatchStore, plan_id: str) -> dict:
        return {**store.view(plan_id), "analysis": analysis()}     # `mock`이면 화면이 모의 분석임을 밝힌다

    def watch_id(store: OpsWatchStore, plan_id: str) -> str:
        watch = store.view(plan_id)["watch"]
        if watch is None:
            raise HTTPException(404, "이 계획에 연결한 저장소가 없어요.")
        return watch["watch_id"]

    def apply(change: Callable[[], None]) -> None:
        try:
            change()
        except NotFound:
            raise HTTPException(404, "알림을 찾지 못했어요.") from None
        except Conflict:
            raise HTTPException(409, "그사이 내용이 바뀌었어요. 다시 확인해 주세요.") from None
        except ValueError:
            raise HTTPException(422, "수정 요청에는 이유를 적어 주세요.") from None

    @r.get("")
    def changes(request: Request, plan_id: str) -> dict:
        return shown(opened(request, plan_id), plan_id)

    @r.post("/check")
    def check_now(body: _Body, request: Request) -> dict:
        """「새 커밋 확인」: 저장소의 지금 커밋을 한 번 보고, 코드가 바뀌었으면 분석해 알림까지 반영한다."""
        store = opened(request, body.plan_id)
        try:
            found = check(request, store, body.plan_id)
        except ConnectError as exc:
            raise HTTPException(exc.status, exc.message) from None
        return {**shown(store, body.plan_id), "check": found}

    @r.post("/confirm")
    def confirm(body: ConfirmIn, request: Request) -> dict:
        store = opened(request, body.plan_id)
        watch = watch_id(store, body.plan_id)
        if body.watch_id != watch:
            raise HTTPException(409, "그사이 내용이 바뀌었어요. 다시 확인해 주세요.")
        apply(lambda: store.acknowledge(watch, body.seen_sha, body.seen_revision))
        return shown(store, body.plan_id)

    @r.post("/respond")
    def respond(body: RespondIn, request: Request) -> dict:
        store = opened(request, body.plan_id)
        watch = watch_id(store, body.plan_id)
        apply(lambda: store.respond(watch, body.notice_id, body.action, body.reason, actor(request)))
        return shown(store, body.plan_id)

    return r
