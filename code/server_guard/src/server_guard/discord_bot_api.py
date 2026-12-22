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
    from .discord_account_link import LinkStore
    from .discord_watchdog import WatchStore

# 연결 DM 확인 버튼 값의 접두어. `/bot/presses`는 이 접두어가 붙은 값만 받는다(설계 7절, D1).
LINK_BUTTON_PREFIX = "cpc:link:"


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
               connected: Callable[[str], bool] | None = None,
               links: LinkStore | None = None) -> APIRouter:
    """인증기는 봇 전용 자격과 범위를 검증해야 한다. 기본 허용 자격은 없다.

    `/presses`는 연결 DM 확인(`cpc:link:` 버튼)만 받는다. 만료·방치 알림 응답은 봇 키로 적용하지 않고,
    Discord 서명을 검증하는 서비스 진입점(`discord_interactions`)에서만 적용한다(설계 7절)."""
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
        if not body.custom_id.startswith(LINK_BUTTON_PREFIX):   # 만료·방치·그 밖의 값은 이 창구로 받지 않는다
            raise HTTPException(status_code=403, detail="press_kind_not_allowed")
        if links is None:
            raise HTTPException(status_code=503, detail="link_confirmation_unavailable")
        status = links.confirm_dm(body.custom_id.removeprefix(LINK_BUTTON_PREFIX),
                                  body.discord_user_id, body.interaction_id)
        return {"status": status}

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
