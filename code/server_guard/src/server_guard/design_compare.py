"""설계서 여러 개를 같은 기간의 예상 비용으로 비교한다(D-121 ②). 계획을 기억하거나 기록하지 않으며 클라우드·LLM을 부르지 않는다.

예산 판정은 **요청에 적힌** 한도와 기존 금액으로 한다. 서버가 확인한 값이 아니므로 승인 요청문에는 쓰지 않는다.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from decimal import Decimal
from typing import Any

from .cost_compare import MAX_ESTIMATES, MIN_ESTIMATES, BudgetCheck, Comparison, check_budget, compare
from .designer import design_to_plan
from .pricing import Estimate, estimate_all
from .provision_plan import DEFAULT_TTL_DAYS

BUDGET_NOTE = "요청에 입력한 한도와 기존 금액으로 계산했어요. 서버가 확인한 과정 예산이 아니에요."


class NotJson(ValueError):
    """설계서가 JSON이 아니다. `index`는 몇 번째 설계서인지(0부터)."""

    def __init__(self, index: int) -> None:
        super().__init__(index)
        self.index = index


@dataclass(frozen=True)
class Option:
    design_days: int                   # 설계서의 운영 기간(없으면 기본값). 승인 요청문의 금액은 이 기간으로 계산한다
    estimate: Estimate
    comparison: Comparison
    difference_known: bool             # 거짓이면 과금 항목을 하나도 계산하지 못한 견적이 있어 차이를 말할 수 없다
    budget: BudgetCheck | None


@dataclass(frozen=True)
class CompareResult:
    code: str                          # "ok", "days_differ", 또는 설계서 거부 사유(designer)
    design_index: int | None = None    # 거부된 설계서(0부터)
    days: int | None = None
    options: tuple[Option, ...] = ()


def _priced(result: Estimate) -> bool:
    """과금 항목을 하나라도 계산했거나 과금 대상이 없다(이때 비용은 0이다)."""
    return bool(result.items) or not result.uncosted


def _judge(limit: Decimal | None, existing: Decimal | None, result: Estimate) -> BudgetCheck | None:
    """과금 항목을 하나도 계산하지 못했으면 합계를 비운다. 기존 금액만 담긴 합계가 이 설계의 비용이 0인 것처럼 읽히지 않게 한다."""
    if limit is None:
        return None
    budget = check_budget(limit, existing, result)
    return budget if _priced(result) else replace(budget, total=None)


def compare_designs(profile: dict[str, Any], design_texts: Sequence[str], *, region: str, now: datetime, days: int | None = None,
                    kinds: Sequence[str] | None = None, limit: Decimal | None = None, existing: Decimal | None = None) -> CompareResult:
    """첫 설계서를 기준으로 견준다. `days`를 주지 않으면 설계서들의 운영 기간을 쓰고, 서로 다르면 `days_differ`로 돌려준다.

    `kinds`를 주면 그 밖의 자원이 든 설계서를 거부한다(실제 배포 모드가 만들 수 없는 설계를 비교하지 않는다).
    """
    if not MIN_ESTIMATES <= len(design_texts) <= MAX_ESTIMATES:
        raise ValueError(f"설계서는 {MIN_ESTIMATES}~{MAX_ESTIMATES}개여야 합니다")
    plans, periods = [], []
    for index, text in enumerate(design_texts):
        try:
            design = json.loads(text)
        except (ValueError, RecursionError):
            raise NotJson(index) from None
        result = design_to_plan(profile, design, now=now, owner="owner", purpose="비용 비교")
        if result.plan is None or not result.ok:
            return CompareResult(result.code, index)
        if kinds is not None and any(r["kind"] not in kinds for r in design["resources"]):
            return CompareResult("kind_not_deployable", index)
        plans.append(result.plan)
        periods.append(design.get("ttl_days", DEFAULT_TTL_DAYS))
    if days is None:
        if len(set(periods)) > 1:
            return CompareResult("days_differ")
        days = periods[0]
    estimates = estimate_all([plan.specs for plan in plans], region=region, days=days)
    return CompareResult("ok", None, days, tuple(
        Option(period, est, comparison, _priced(estimates[0]) and _priced(est),
               _judge(limit, existing, est))
        for period, est, comparison in zip(periods, estimates, compare(estimates), strict=True)))
