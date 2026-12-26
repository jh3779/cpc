"""주입한 인증기로만 열리는 Discord 봇 창구의 오프라인 시험용 라우터.

기존 웹 앱에는 자동 등록하지 않는다. 실제 자격 발급·회전과 운영 저장소 연결은 별도다.
"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Annotated, Literal

from fastapi import APIRouter, Depends, Header, HTTPException
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator

from .discord_responses import ResponseStore

if TYPE_CHECKING:
    from .discord_account_link import LinkStore
    from .discord_watchdog import WatchStore
    from .ops_watch import OpsWatchStore

# 연결 DM 확인 버튼 값의 접두어. `/bot/presses`는 이 접두어가 붙은 값만 받는다(설계 7절, D1).
LINK_BUTTON_PREFIX = "cpc:link:"
# 확인 시각 보고 한 번에 받는 대상 수. 넘으면 요청 전체를 거절하므로 봇이 나눠 보낸다(감시 대상의 전체 수는 제한하지 않는다).
MAX_CHECKS = 500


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


class HeadReport(_Body):
    """봇이 본 새 커밋(`head_sha`) 또는 조회 오류(`error`) 중 정확히 하나."""
    watch_id: str = Field(min_length=1, max_length=64)
    head_sha: str | None = Field(default=None, pattern=r"^[0-9a-f]{40}$")
    error: Literal["not_found"] | None = None
    observed_at: AwareDatetime

    @model_validator(mode="after")
    def _exactly_one(self) -> "HeadReport":
        if (self.head_sha is None) == (self.error is None):
            raise ValueError("send exactly one of head_sha and error")
        return self


class CheckReport(_Body):
    watch_ids: list[Annotated[str, Field(min_length=1, max_length=64)]] = Field(max_length=MAX_CHECKS)
    checked_at: AwareDatetime


@dataclass(frozen=True)
class BotPrincipal:
    worker_id: str
    scopes: frozenset[str]


def bot_router(store: ResponseStore, authenticate: Callable[[str], BotPrincipal | None],
               *, watch: WatchStore | None = None,
               connected: Callable[[str], bool] | None = None,
               links: LinkStore | None = None,
               ops: OpsWatchStore | None = None, ops_url: str | None = None) -> APIRouter:
    """인증기는 봇 전용 자격과 범위를 검증해야 한다. 기본 허용 자격은 없다.

    `/presses`는 연결 DM 확인(`cpc:link:` 버튼)만 받는다. 만료·방치 알림 응답은 봇 키로 적용하지 않고,
    Discord 서명을 검증하는 서비스 진입점(`discord_interactions`)에서만 적용한다(설계 7절)."""
    if ops is not None and not ops_url:
        raise ValueError("ops_url is required with ops")          # 알림 링크의 `?notice=` 앞부분(운영 화면 주소)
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

    @router.post("/deliveries")
    def delivery(body: DeliveryReport, principal: BotPrincipal = Depends(require("deliveries"))) -> dict:
        # 운영 알림인지는 서버가 `ops_notices`에서 찾아 정한다. 운영 알림이면 `ops_notices` 범위도 요구한다.
        is_ops = ops is not None and ops.has_notice(body.notice_id)
        if is_ops and "ops_notices" not in principal.scopes:
            raise HTTPException(status_code=403, detail="bot_scope_required")
        try:
            status = store.report_delivery(body.report_id, body.notice_id, body.channel_id, body.message_id)
        except ValueError:
            raise HTTPException(status_code=422, detail="invalid_report") from None
        if status == "conflict":
            raise HTTPException(status_code=409, detail="report_conflict")
        if is_ops:                                                   # 같은 보고가 다시 와도 한 번만 기록된다
            ops.mark_delivered(body.notice_id)
        return {"status": status}

    if ops is not None:
        @router.get("/repo-watches", dependencies=[Depends(require("repo_watch"))])
        def repo_watches() -> dict:
            return {"watches": ops.public_active()}

        @router.post("/repo-heads", dependencies=[Depends(require("repo_watch"))])
        def repo_heads(body: HeadReport) -> dict:
            return {"status": ops.report_head(body.watch_id, body.head_sha, body.observed_at)}

        @router.post("/repo-checks", dependencies=[Depends(require("repo_watch"))])
        def repo_checks(body: CheckReport) -> dict:
            ops.record_checks(body.watch_ids, body.checked_at)
            return {"status": "recorded"}

        @router.get("/ops-notices", dependencies=[Depends(require("ops_notices"))])
        def ops_notices() -> dict:
            joiner = "&" if "?" in ops_url else "?"
            send, look_up = ops.bot_notices()
            return {"notices": [{**n, "url": f"{ops_url}{joiner}notice={n['notice_id']}"} for n in send],
                    "replaced": look_up}                            # 채널에 이미 있으면 보고만 하고, 없으면 보내지 않는다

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
