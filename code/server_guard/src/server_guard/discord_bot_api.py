"""주입한 인증기로만 열리는 Discord 봇 창구의 오프라인 시험용 라우터.

기존 웹 앱에는 자동 등록하지 않는다. 실제 자격 발급·회전과 운영 저장소 연결은 별도다.
"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING

from fastapi import APIRouter, Depends, Header, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from .discord_responses import ResponseStore

if TYPE_CHECKING:
    from .discord_watchdog import WatchStore


class _Body(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Press(_Body):
    custom_id: str = Field(max_length=100)
    discord_user_id: str = Field(max_length=20)
    interaction_id: str = Field(max_length=20)


class LeaseRequest(_Body):
    generation: int | None = Field(default=None, ge=1)


class DeliveryReport(_Body):
    report_id: str = Field(min_length=1, max_length=100)
    notice_id: str = Field(min_length=1, max_length=100)
    channel_id: str = Field(max_length=20)
    message_id: str = Field(max_length=20)


@dataclass(frozen=True)
class BotPrincipal:
    worker_id: str
    scopes: frozenset[str]


def bot_router(store: ResponseStore, authenticate: Callable[[str], BotPrincipal | None],
               *, watch: WatchStore | None = None,
               connected: Callable[[str], bool] | None = None) -> APIRouter:
    """인증기는 봇 전용 자격과 범위를 검증해야 한다. 기본 허용 자격은 없다."""
    router = APIRouter(prefix="/bot")

    def require(scope: str):
        def authorize(authorization: str | None = Header(default=None)) -> BotPrincipal:
            if not authorization or not authorization.startswith("Bearer "):
                raise HTTPException(status_code=401, detail="bot_auth_required")
            token = authorization.removeprefix("Bearer ")
            try:
                principal = authenticate(token) if token else None
            except Exception:
                raise HTTPException(status_code=503, detail="bot_auth_unavailable") from None
            if not isinstance(principal, BotPrincipal):
                raise HTTPException(status_code=401, detail="bot_auth_required")
            if scope not in principal.scopes:
                raise HTTPException(status_code=403, detail="bot_scope_required")
            return principal
        return authorize

    @router.post("/presses", dependencies=[Depends(require("presses"))])
    def press(body: Press) -> dict:
        if watch is not None and body.custom_id.startswith("cpc:idle:"):
            status = watch.snooze(body.custom_id, body.discord_user_id, body.interaction_id,
                                  account_of=store.account_of, owner_of=store.current_owner,
                                  is_approver=store.is_approver)
            return {"status": status, "resource_id": None, "generation": None}
        result = store.press(body.custom_id, body.discord_user_id, body.interaction_id)
        return {"status": result.status, "resource_id": result.resource_id, "generation": result.generation}

    @router.post("/deliveries", dependencies=[Depends(require("deliveries"))])
    def delivery(body: DeliveryReport) -> dict:
        try:
            status = store.report_delivery(body.report_id, body.notice_id, body.channel_id, body.message_id)
        except ValueError:
            raise HTTPException(status_code=422, detail="invalid_report") from None
        if status == "conflict":
            raise HTTPException(status_code=409, detail="report_conflict")
        return {"status": status}

    @router.post("/heartbeat")
    def heartbeat(principal: BotPrincipal = Depends(require("heartbeat"))) -> dict:
        store.heartbeat(principal.worker_id)
        return {"status": "recorded"}

    if watch is not None and connected is not None:
        @router.post("/lease")
        def lease(body: LeaseRequest, principal: BotPrincipal = Depends(require("lease"))) -> dict:
            # 연결 판정은 호출 본문의 주장 대신 독립된 검사기에 맡긴다.
            try:
                is_connected = connected(principal.worker_id) is True
            except Exception:
                raise HTTPException(status_code=503, detail="connection_unconfirmed") from None
            current = watch.lease_for(principal.worker_id, body.generation) if body.generation else None
            if body.generation and current is None:
                return {"status": "stale", "generation": None, "expires": None}
            result = watch.tick(principal.worker_id, current, discord_connected=is_connected)
            return {"status": "active" if result else "waiting",
                    "generation": result.generation if result else None,
                    "expires": result.expires.isoformat() if result else None}

    return router
