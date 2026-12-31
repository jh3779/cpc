"""계획의 누적 예상 비용을 돌려주는 경로(D-121 ②). 계산은 `plan_cost`가 한다."""
from __future__ import annotations

import logging
from collections.abc import Callable
from decimal import ROUND_HALF_UP, Decimal

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from .plan_cost import REASONS, PlanCost, PlanCosts

_log = logging.getLogger(__name__)
NOTE = "사용 기록에 공개 단가를 곱한 예상 비용이에요. 실제 청구 금액과 다를 수 있어요. 계획에 연결되지 않은 자원의 비용은 들어 있지 않아요."
SNAPSHOT_NOTE = "스냅샷은 원본 디스크 전체 크기로 계산한 최대 추정이에요."


class UnconfirmedOut(BaseModel):
    reason: str
    resources: int                                 # 이 이유가 있는 자원 수. 한 자원이 여러 이유에 셀 수 있다
    message: str


class PlanCostOut(BaseModel):
    plan_id: str
    calculated_at: str
    collected_until: str | None                    # 사용 기록을 빠짐없이 읽은 시각. 아직 다 읽지 못했으면 null
    confirmed: bool                                # 거짓이면 화면은 금액과 함께 「미확정」과 이유를 보여 준다
    total_usd: str
    server_usd: str
    public_ipv4_usd: str
    storage_usd: str
    recycle_bin_usd: str                           # `storage_usd`에 이미 들어 있다. 지운 뒤 휴지통에 있던 동안의 금액
    snapshot_usd: str                              # `storage_usd`에 이미 들어 있다. 원본 디스크 전체 크기로 계산한 최대 추정
    resources: int
    unconfirmed: list[UnconfirmedOut]
    note: str


def _usd(amount: Decimal) -> str:
    return format(amount.quantize(Decimal("0.000001"), ROUND_HALF_UP), "f")


def _out(plan_id: str, cost: PlanCost) -> PlanCostOut:
    return PlanCostOut(
        plan_id=plan_id, calculated_at=cost.calculated_at.isoformat(timespec="seconds"),
        collected_until=None if cost.collected_until is None else cost.collected_until.isoformat(timespec="seconds"),
        confirmed=not cost.unconfirmed, total_usd=_usd(cost.total), server_usd=_usd(cost.server), public_ipv4_usd=_usd(cost.public_ipv4),
        storage_usd=_usd(cost.storage), recycle_bin_usd=_usd(cost.recycle_bin), snapshot_usd=_usd(cost.snapshot), resources=cost.resources,
        unconfirmed=[UnconfirmedOut(reason=r, resources=n, message=REASONS[r]) for r, n in cost.unconfirmed.items()],
        note=f"{NOTE} {SNAPSHOT_NOTE}" if cost.snapshot else NOTE)


def router(costs: Callable[[], PlanCosts | None], own: Callable[[Request, str], None]) -> APIRouter:
    r = APIRouter()

    @r.get("/api/ops/{plan_id}/cost", response_model=PlanCostOut)
    def plan_cost(plan_id: str, request: Request) -> PlanCostOut:
        own(request, plan_id)
        source = costs()
        if source is None:
            raise HTTPException(409, "이 서버는 아직 실제 사용 비용을 계산하지 않아요.")
        try:
            return _out(plan_id, source.of(plan_id))
        except Exception as error:                 # DB 드라이버마다 예외가 다르다. 원문에는 접속 정보가 있을 수 있어 종류만 남긴다
            _log.error("계획 비용을 계산하지 못했다: %s", type(error).__name__)
            raise HTTPException(503, "사용 기록을 읽지 못했어요. 잠시 뒤 다시 시도해 주세요.") from None

    return r
