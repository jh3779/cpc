"""구성 비교와 예산 판정 계산(D-121 ②·④, D-140). 파일·네트워크·클라우드·LLM을 쓰지 않고, **아무 조치도 하지 않는다.**

- `compare`: 같은 리전·일수로 낸 견적 둘 이상의 소계와 첫 견적 대비 차이.
- `check_budget`: 기존 예상액에 고른 견적 하나를 더해 한도 이내·도달·초과·미확정을 낸다.
- `usage_report`: 클라우드 비용과 LLM 원가를 더해 사용률·잔액·기간 말 예상액과 D-121 ④의 단계를 낸다.

80% 만들기 막기와 90% 중지는 여기서 하지 않는다. `actions_held`가 참이면 부르는 쪽도 그 두 조치를 하면 안 된다.
금액은 `Decimal`이다. 한도 판정과 단계는 비용에서 기준 금액을 뺀 **차이**를 100만분의 1달러(소수 6자리)로 한 번 반올림해
정한다(D-121 ② 판정 단위). 0.0000005달러보다 작은 차이는 같은 금액이다(K-94). 월 단가를 시간으로 나눈 값의 끝자리 오차도 여기서 없어진다.
이미 기관·과정별로 나눈 금액을 받는다. 호출의 귀속과 중복 합산 방지는 이 계산의 일이 아니다.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal

from .pricing import Estimate

MAX_USD = Decimal(1_000_000_000)
_JUDGE_UNIT = Decimal("0.000001")   # 판정 단위(D-121 ②, K-94)
MIN_LIMIT_USD = Decimal("0.01")     # 예산 하한. 판정 단위보다 작은 예산은 안 써도 도달이 된다(D-121 ②)
MIN_ESTIMATES, MAX_ESTIMATES = 2, 4
WITHIN, REACHED, EXCEEDED, UNCONFIRMED = "within", "reached", "exceeded", "unconfirmed"
NOTICE, CAUTION, BLOCK_NEW, STOP_RUNNING = "notice", "caution", "block_new", "stop_running"
_USD_TEXT = re.compile(r"[0-9]{1,10}(\.[0-9]{1,8})?")     # 음수·지수·NaN·Infinity·밑줄·공백·전각 숫자를 받지 않는다


@dataclass(frozen=True)
class Comparison:
    subtotal: Decimal
    difference: Decimal                # 첫 견적 대비. 음수면 첫 견적보다 싸다
    difference_confirmed: bool         # 첫 견적과 이 견적이 모두 완전할 때만 참


@dataclass(frozen=True)
class BudgetCheck:
    status: str                        # WITHIN · REACHED · EXCEEDED · UNCONFIRMED
    total: Decimal | None              # 기존 + 견적 소계. 견적이 완전하지 않으면 확정 총액이 아니다
    remaining: Decimal | None          # WITHIN·REACHED일 때만
    over_by: Decimal | None            # EXCEEDED일 때만
    over_by_is_minimum: bool = False   # 참이면 실제 초과액은 이 값 이상일 수 있다


@dataclass(frozen=True)
class Thresholds:
    """D-121 ④의 비율(%). 기관이 바꿀 수 있는 설정값이고, 기본값이 결정의 값이다."""

    notice: int = 50
    caution: int = 70
    block_new: int = 80
    stop_running: int = 90

    def __post_init__(self) -> None:
        values = (self.notice, self.caution, self.block_new, self.stop_running)
        if any(type(v) is not int for v in values):
            raise ValueError("단계 비율은 정수여야 합니다")
        if not (0 < values[0] < values[1] < values[2] < values[3] <= 100):
            raise ValueError("단계 비율은 0보다 크고 100 이하이며 뒤 단계가 더 커야 합니다")


@dataclass(frozen=True)
class UsageReport:
    used: Decimal | None               # 클라우드 + LLM. 클라우드 계산이 실패하면 None
    used_confirmed: bool               # 클라우드 비용을 확인했을 때만 참(LLM 「미확정」은 최대 금액으로 넣으므로 막지 않는다)
    rate_percent: Decimal | None
    remaining: Decimal | None
    over_by: Decimal | None
    stage: str | None                  # NOTICE · CAUTION · BLOCK_NEW · STOP_RUNNING, 아직 어느 단계도 아니면 None
    actions_held: bool                 # 참이면 80% 막기와 90% 중지를 하지 않는다
    llm_unconfirmed_count: int
    llm_unconfirmed_max: Decimal
    projected: Decimal | None          # 기간 말 예상액 = 사용액 + 남은 예정 비용 + 새 견적
    projected_over_by: Decimal | None
    planned_included: bool             # 남은 예정 비용을 받았는가. 앞으로의 LLM 사용은 넣지 않는다
    projected_confirmed: bool


def parse_usd(value: object) -> Decimal:
    """바깥에서 받은 금액 문자열을 읽는다. 0 이상 `MAX_USD` 이하의 평범한 십진수만 받는다."""
    if not isinstance(value, str) or not _USD_TEXT.fullmatch(value):
        raise ValueError("금액은 0 이상의 숫자 문자열이어야 합니다")
    amount = Decimal(value)
    if amount > MAX_USD:
        raise ValueError("금액이 너무 큽니다")
    return amount


def _amount(value: object, label: str) -> Decimal:
    if not isinstance(value, Decimal) or not value.is_finite() or value < 0:
        raise ValueError(f"{label}: 0 이상의 유한한 Decimal이어야 합니다")
    return value


def _limit(value: object) -> Decimal:
    if _amount(value, "limit") < MIN_LIMIT_USD:
        raise ValueError(f"limit: {MIN_LIMIT_USD}달러 이상이어야 합니다")
    return value  # type: ignore[return-value]


def _rounded(amount: Decimal) -> Decimal:
    return amount.quantize(_JUDGE_UNIT, ROUND_HALF_UP)


def compare(estimates: Sequence[Estimate]) -> tuple[Comparison, ...]:
    """견적들을 첫 견적과 견준다. 리전이나 일수가 다르면 같은 기간 비교가 아니므로 거절한다."""
    if not MIN_ESTIMATES <= len(estimates) <= MAX_ESTIMATES:
        raise ValueError(f"견적은 {MIN_ESTIMATES}~{MAX_ESTIMATES}개여야 합니다")
    first = estimates[0]
    if any((e.region, e.days) != (first.region, first.days) for e in estimates):
        raise ValueError("리전과 운영 일수가 같은 견적끼리만 비교합니다")
    return tuple(Comparison(e.subtotal, e.subtotal - first.subtotal, first.complete and e.complete) for e in estimates)


def check_budget(limit: Decimal, existing: Decimal | None, candidate: Estimate) -> BudgetCheck:
    """`existing`은 기존 지출과 남은 예정 비용(LLM 포함)이다. 모르면 None이고 판정은 미확정이다.

    초과는 확실할 때만 말한다. 계산하지 못한 항목은 금액을 더하기만 하지만, 확인 전 단가는 실제가 더 낮을 수 있고
    견적에서 그 항목만 가려낼 수 없어 확인 전 단가가 하나라도 있으면 견적 금액 전체를 확실한 금액에서 뺀다.
    """
    _limit(limit)
    if existing is None:
        return BudgetCheck(UNCONFIRMED, None, None, None)
    spent = _amount(existing, "existing") + candidate.subtotal
    total = _rounded(spent)
    over = _rounded((existing if candidate.unverified else spent) - limit)
    if over > 0:
        return BudgetCheck(EXCEEDED, total, None, over, over_by_is_minimum=not candidate.complete)
    if not candidate.complete:
        return BudgetCheck(UNCONFIRMED, total, None, None)
    gap = _rounded(spent - limit)
    return BudgetCheck(WITHIN if gap < 0 else REACHED, total, max(-gap, Decimal(0)), None)


def _stage(used: Decimal, limit: Decimal, thresholds: Thresholds) -> str | None:
    """기준에 도달하면 그 단계다(정확히 50%면 50% 단계). 기준 금액과의 차이를 판정 단위로 반올림해 견준다."""
    for percent, name in ((thresholds.stop_running, STOP_RUNNING), (thresholds.block_new, BLOCK_NEW),
                          (thresholds.caution, CAUTION), (thresholds.notice, NOTICE)):
        if _rounded(used - limit * percent / 100) >= 0:
            return name
    return None


def usage_report(limit: Decimal, *, cloud: Decimal | None, cloud_confirmed: bool, llm_confirmed: Decimal,
                 llm_unconfirmed_max: Decimal = Decimal(0), llm_unconfirmed_count: int = 0,
                 llm_unconfirmed_counted: Decimal | None = None,
                 planned_remaining: Decimal | None = None, new_plan: Estimate | None = None,
                 thresholds: Thresholds | None = None) -> UsageReport:
    """한 교육 과정의 사용 현황.

    `cloud`는 아는 클라우드 금액의 소계이고 계산 자체가 실패하면 None이다. 구간이나 단가를 다 확인하지 못했으면
    `cloud_confirmed=False`로 준다 — 그때 단계는 아는 금액으로 내되 80%·90% 조치는 보류한다(D-121 ②).
    LLM의 「미확정」 호출은 호출 전에 잡은 최대 금액을 더하며 보류 사유가 아니다(D-121 ②).
    월 대조로 줄였으면 `llm_unconfirmed_counted`에 예산에 넣을 금액(줄이지 않은 호출은 최대 금액, 줄인 호출은
    줄인 금액의 합)을 준다. `llm_unconfirmed_max`는 원래 최대 금액 그대로 돌려준다(D-121 ②, D-140).
    """
    _limit(limit)
    _amount(llm_confirmed, "llm_confirmed")
    _amount(llm_unconfirmed_max, "llm_unconfirmed_max")
    if type(llm_unconfirmed_count) is not int or llm_unconfirmed_count < 0:
        raise ValueError("llm_unconfirmed_count: 0 이상의 정수여야 합니다")
    if llm_unconfirmed_count == 0 and llm_unconfirmed_max > 0:
        raise ValueError("미확정 호출이 없는데 미확정 금액이 있습니다")
    counted = llm_unconfirmed_max
    if llm_unconfirmed_counted is not None:
        counted = _amount(llm_unconfirmed_counted, "llm_unconfirmed_counted")
        if counted > llm_unconfirmed_max:
            raise ValueError("대조는 줄이기만 하므로 예산에 넣는 금액이 최대 금액보다 클 수 없습니다")
    if cloud is not None:
        _amount(cloud, "cloud")
    if planned_remaining is not None:
        _amount(planned_remaining, "planned_remaining")
    planned_included = planned_remaining is not None
    if cloud is None:
        return UsageReport(None, False, None, None, None, None, True, llm_unconfirmed_count, llm_unconfirmed_max,
                           None, None, planned_included, False)
    confirmed = cloud_confirmed is True
    spent = cloud + llm_confirmed + counted
    ahead = (planned_remaining if planned_remaining is not None else 0) + (new_plan.subtotal if new_plan else 0)
    used, projected, gap = _rounded(spent), _rounded(spent + ahead), _rounded(spent - limit)
    return UsageReport(
        used=used, used_confirmed=confirmed, rate_percent=used * 100 / limit,
        remaining=max(-gap, Decimal(0)), over_by=max(gap, Decimal(0)),
        stage=_stage(spent, limit, thresholds or Thresholds()), actions_held=not confirmed,
        llm_unconfirmed_count=llm_unconfirmed_count, llm_unconfirmed_max=llm_unconfirmed_max,
        projected=projected, projected_over_by=max(_rounded(spent + ahead - limit), Decimal(0)),
        planned_included=planned_included,
        projected_confirmed=confirmed and planned_included and (new_plan is None or new_plan.complete),
    )
