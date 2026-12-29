"""#417 PoC의 1~3안이 함께 쓰는 LLM 예산 객체. 프로젝트 하나(사례 하나 × 방식 하나)마다 새로 만든다.

    budget = Budget(max_calls, max_tokens, max_cost_usd, price_in, price_out)
    role = budget.for_role("db_env")   # 3안만. 1·2안은 budget을 그대로 쓴다
    role.reserve()                     # 요청 직전. 상한이면 BudgetExceeded, 아니면 호출 1회 차감
    role.record(usage)                 # 성공·실패 직후. llm_arm의 usage dict 그대로, 없으면 None
    budget.summary()

`price_in`·`price_out`은 토큰 100만 개당 USD다.

세는 규칙
- 호출은 재시도를 포함해 요청 1번마다 1회다. 요청이 실패해도 돌려주지 않는다.
- 3안은 네 역할이 상한을 똑같이 나눠 갖는다. 호출 수와 토큰은 나머지를 버리고, 비용은 그대로 4등분한다. 남은 몫은 다른 역할로 넘기지 않는다.
  그래서 호출 상한이나 토큰 상한이 4보다 작으면 3안의 역할은 한 번도 호출할 수 없다.
- 역할의 몫과 전체 상한 중 어느 쪽에 닿아도 다음 요청을 멈춘다.
- 전체 `stop_reason`은 한 역할의 몫 때문에 채워질 수 있다. 어느 역할인지는 `by_role`을 본다.

확정하지 않는 것
- 토큰·비용 상한은 강제 상한이 아니라 다음 요청을 멈추는 기준이다. 마지막 요청은 상한을 넘을 수 있다.
- usage를 받지 못한 요청은 토큰·비용에 더하지 않고 `unmeasured_calls`로만 센다. 그래서 합계는 실제보다 작을 수 있다.
"""
from __future__ import annotations

import math
import threading
from dataclasses import dataclass
from typing import Any

ROLES = ("language", "entrypoint", "db_env", "build_run")
_PER_TOKENS = 1_000_000


class BudgetExceeded(Exception):
    """상한에 닿아 다음 요청을 보내지 않는다. `reason`은 "calls" | "tokens" | "cost"."""

    def __init__(self, reason: str) -> None:
        super().__init__(f"예산 상한에 닿았습니다: {reason}")
        self.reason = reason


@dataclass
class _Usage:
    calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: float = 0.0
    unmeasured_calls: int = 0
    stop_reason: str | None = None

    def reached(self, max_calls: int, max_tokens: int, max_cost_usd: float) -> str | None:
        if self.calls >= max_calls:
            return "calls"
        if self.input_tokens + self.output_tokens >= max_tokens:
            return "tokens"
        if self.cost_usd >= max_cost_usd:
            return "cost"
        return None

    def as_dict(self) -> dict[str, Any]:
        return {"calls": self.calls, "input_tokens": self.input_tokens, "output_tokens": self.output_tokens,
                "cost_usd": self.cost_usd, "unmeasured_calls": self.unmeasured_calls, "stop_reason": self.stop_reason}


def _is_count(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _is_amount(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) and value >= 0


class Budget:
    def __init__(self, max_calls: int, max_tokens: int, max_cost_usd: float, price_in: float, price_out: float) -> None:
        for name, value in (("max_calls", max_calls), ("max_tokens", max_tokens)):
            if not _is_count(value) or value == 0:
                raise ValueError(f"{name}는 1 이상의 정수여야 합니다")
        if not _is_amount(max_cost_usd) or max_cost_usd == 0:
            raise ValueError("max_cost_usd는 0보다 큰 수여야 합니다")
        for name, value in (("price_in", price_in), ("price_out", price_out)):
            if not _is_amount(value):
                raise ValueError(f"{name}은 0 이상의 수여야 합니다")
        self.max_calls, self.max_tokens, self.max_cost_usd = max_calls, max_tokens, float(max_cost_usd)
        self.price_in, self.price_out = float(price_in), float(price_out)
        self._total = _Usage()
        self._roles: dict[str, _Role] = {}
        self._lock = threading.Lock()

    def for_role(self, name: str) -> "_Role":
        """역할의 몫. 같은 이름으로 다시 부르면 같은 객체라 몫이 처음부터 다시 시작하지 않는다."""
        if name not in ROLES:
            raise ValueError(f"알 수 없는 역할입니다: {name}")
        with self._lock:
            return self._roles.setdefault(name, _Role(self))

    def reserve(self) -> None:
        self._reserve(None)

    def record(self, usage: dict[str, Any] | None) -> None:
        self._record(None, usage)

    def summary(self) -> dict[str, Any]:
        with self._lock:
            return {**self._total.as_dict(), "by_role": {n: r._usage.as_dict() for n, r in self._roles.items()}}

    def _reserve(self, role: "_Role | None") -> None:
        with self._lock:
            reason = None
            if role is not None:
                n = len(ROLES)
                reason = role._usage.reached(self.max_calls // n, self.max_tokens // n, self.max_cost_usd / n)
            reason = reason or self._total.reached(self.max_calls, self.max_tokens, self.max_cost_usd)
            if reason:
                for usage in self._targets(role):
                    usage.stop_reason = usage.stop_reason or reason
                raise BudgetExceeded(reason)
            for usage in self._targets(role):
                usage.calls += 1

    def _record(self, role: "_Role | None", raw: dict[str, Any] | None) -> None:
        tokens_in = raw.get("prompt_tokens") if isinstance(raw, dict) else None
        tokens_out = raw.get("completion_tokens") if isinstance(raw, dict) else None
        with self._lock:
            for usage in self._targets(role):
                if not (_is_count(tokens_in) and _is_count(tokens_out)):
                    usage.unmeasured_calls += 1
                    continue
                usage.input_tokens += tokens_in
                usage.output_tokens += tokens_out
                usage.cost_usd += (tokens_in * self.price_in + tokens_out * self.price_out) / _PER_TOKENS

    def _targets(self, role: "_Role | None") -> list[_Usage]:
        return [self._total] if role is None else [self._total, role._usage]


class _Role:
    """3안의 역할 하나. `Chat`에는 Budget 대신 이 객체를 넘긴다."""

    def __init__(self, budget: Budget) -> None:
        self._budget = budget
        self._usage = _Usage()

    def reserve(self) -> None:
        self._budget._reserve(self)

    def record(self, usage: dict[str, Any] | None) -> None:
        self._budget._record(self, usage)
