"""서버 전체 자연어 호출 예산. 네트워크 요청 전에 최대 비용을 영속 예약한다."""
from __future__ import annotations

import json
import os
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from fractions import Fraction
from functools import partial
from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import Lock
from typing import BinaryIO, Literal, TypedDict

try:
    import fcntl
except ImportError:  # POSIX 파일 잠금을 지원하지 않으면 예약을 거절한다.
    fcntl = None

DAILY_BUDGET_USD = Fraction(1, 10)
_TOKENS_PER_RATE = 1_000_000

DenialReason = Literal["invalid_config", "invalid_request", "duplicate", "daily_limit", "daily_blocked", "ledger_unavailable"]


class _Dispatched(TypedDict):
    cost: str
    dispatched: Literal[True]


class _Usage(TypedDict):
    model: str
    input_tokens: int
    output_tokens: int
    calculated_cost_usd: str
    pricing_version: str


class _UsageDispatched(_Dispatched):
    usage: _Usage


_LedgerEntry = str | _Dispatched | _UsageDispatched
_Ledger = dict[str, dict[str, _LedgerEntry]]


class BudgetDenied(Exception):
    """예약이 승인되지 않았으므로 해당 요청을 보내면 안 된다."""

    def __init__(self, reason: DenialReason) -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True)
class ModelBudget:
    max_input_tokens: int
    max_output_tokens: int
    input_usd_per_million: Decimal
    output_usd_per_million: Decimal
    pricing_version: str = "unversioned"

    def maximum_cost_usd(self) -> Fraction:
        caps = (self.max_input_tokens, self.max_output_tokens)
        rates = (self.input_usd_per_million, self.output_usd_per_million)
        if any(type(cap) is not int or cap <= 0 for cap in caps) or any(
            not isinstance(rate, Decimal) or not rate.is_finite() or rate <= 0 for rate in rates
        ) or not isinstance(self.pricing_version, str) or not self.pricing_version.strip():
            raise BudgetDenied("invalid_config")

        return self.cost_usd(self.max_input_tokens, self.max_output_tokens)

    def cost_usd(self, input_tokens: int, output_tokens: int) -> Fraction:
        """검증된 입력·출력 토큰 수를 모델 단가로 환산한다."""
        return (
            input_tokens * Fraction(self.input_usd_per_million)
            + output_tokens * Fraction(self.output_usd_per_million)
        ) / _TOKENS_PER_RATE


@dataclass(frozen=True)
class Reservation:
    request_id: str
    utc_day: date
    maximum_cost_usd: Fraction
    model: str
    policy: ModelBudget


class NaturalLanguageBudget:
    """UTC 날짜별 예약과 차단을 유지한다. 호출 결과와 관계없이 예약액을 환급하지 않는다."""

    _unwritten_blocks: set[tuple[Path, date]] = set()
    _block_lock = Lock()

    def __init__(
        self,
        path: str | Path | None,
        models: Mapping[str, ModelBudget] | None,
        *,
        now: Callable[[], datetime] = partial(datetime.now, UTC),
    ) -> None:
        self._path = Path(path) if isinstance(path, (str, Path)) and str(path).strip() else None
        self._models = models
        self._now = now

    def reserve(self, *, request_id: str, model: str) -> Reservation:
        """같은 요청 ID는 두 번째 전송을 승인하지 않는다."""
        if self._path is None or not isinstance(self._models, Mapping) or not isinstance(model, str) or not model.strip():
            raise BudgetDenied("invalid_config")
        policy = self._models.get(model)
        if not isinstance(policy, ModelBudget):
            raise BudgetDenied("invalid_config")
        cost = policy.maximum_cost_usd()
        if not isinstance(request_id, str) or not request_id.strip():
            raise BudgetDenied("invalid_request")
        path = self._ledger_path()
        with _locked_ledger(path) as (lock, initialized, blocked):
            day = self._utc_day()
            self._check_day(path, day, blocked)
            ledger = _read_ledger(path, initialized=initialized)
            if any(request_id in entries for entries in ledger.values()):
                raise BudgetDenied("duplicate")
            today = ledger.setdefault(day.isoformat(), {})
            if sum(Fraction(_stored_cost(entry)) for entry in today.values()) + cost > DAILY_BUDGET_USD:
                raise BudgetDenied("daily_limit")

            today[request_id] = str(cost)
            _write_ledger(path, ledger)
            if not initialized:
                # 초기화된 원장 파일이 유실되면 새 예산으로 시작하지 않는다.
                _append_lock_marker(lock, b"1")

        return Reservation(request_id, day, cost, model, policy)

    def confirm_dispatch(self, reservation: Reservation) -> None:
        """차단 여부를 재확인하고 예약에 일회용 전송 승인을 기록한다."""
        with self._dispatch_entry(reservation) as (path, ledger, entries):
            if isinstance(entries[reservation.request_id], dict):
                raise BudgetDenied("duplicate")
            entries[reservation.request_id] = {"cost": str(reservation.maximum_cost_usd), "dispatched": True}
            _write_ledger(path, ledger)

    def record_usage(
        self, reservation: Reservation, *, input_tokens: int, output_tokens: int, calculated_cost_usd: Fraction,
    ) -> None:
        """검증된 응답의 집계값만 원장에 더한다. 입력·응답 원문은 받지 않는다."""
        if (
            type(input_tokens) is not int or not 0 < input_tokens <= reservation.policy.max_input_tokens
            or type(output_tokens) is not int or not 0 <= output_tokens <= reservation.policy.max_output_tokens
            or not isinstance(calculated_cost_usd, Fraction)
            or calculated_cost_usd <= 0 or calculated_cost_usd > reservation.maximum_cost_usd
            or calculated_cost_usd != reservation.policy.cost_usd(input_tokens, output_tokens)
        ):
            raise BudgetDenied("invalid_request")
        usage: _Usage = {
            "model": reservation.model,
            "input_tokens": input_tokens,
            "output_tokens": output_tokens,
            "calculated_cost_usd": str(calculated_cost_usd),
            "pricing_version": reservation.policy.pricing_version,
        }
        # 응답이 UTC 자정을 넘겨도 예약한 날짜의 사용량을 기록한다.
        # 전송 전 검사는 _dispatch_entry에서 현재 날짜를 계속 확인한다.
        path = self._ledger_path()
        with _locked_ledger(path) as (_, initialized, _):
            ledger = _require_reservation(path, initialized, reservation)
            entries = ledger[reservation.utc_day.isoformat()]
            entry = entries[reservation.request_id]
            if not isinstance(entry, dict) or entry.get("dispatched") is not True or "usage" in entry:
                raise BudgetDenied("duplicate")
            entries[reservation.request_id] = {
                "cost": str(reservation.maximum_cost_usd), "dispatched": True, "usage": usage,
            }
            _write_ledger(path, ledger)

    def check_dispatch(self, reservation: Reservation) -> None:
        """계량 뒤 생성 직전에 같은 예약의 날짜와 차단 상태를 재확인한다."""
        with self._dispatch_entry(reservation) as (_, _, entries):
            if not isinstance(entries[reservation.request_id], dict):
                raise BudgetDenied("ledger_unavailable")

    @contextmanager
    def _dispatch_entry(
        self, reservation: Reservation,
    ) -> Iterator[tuple[Path, _Ledger, dict[str, _LedgerEntry]]]:
        path = self._ledger_path()
        with _locked_ledger(path) as (_, initialized, blocked):
            day = self._utc_day()
            if day != reservation.utc_day:
                raise BudgetDenied("invalid_request")
            self._check_day(path, day, blocked)
            ledger = _require_reservation(path, initialized, reservation)
            yield path, ledger, ledger[day.isoformat()]

    def block_day(self, reservation: Reservation) -> None:
        """검증 불가 응답의 예약일을 차단한다. 예약액은 그대로 둔다."""
        path = self._ledger_path()
        day = reservation.utc_day
        key = (path, day)
        # 디스크 저장이 실패해도 같은 프로세스에서는 새 예약과 전송을 막는다.
        with self._block_lock:
            self._unwritten_blocks.add(key)

        with _locked_ledger(path) as (lock, initialized, blocked):
            ledger = _require_reservation(path, initialized, reservation)
            if not isinstance(ledger[day.isoformat()][reservation.request_id], dict):
                raise BudgetDenied("ledger_unavailable")
            if day not in blocked:
                # 교체하지 않는 잠금 파일에 날짜를 추가해 다른 프로세스와 재시작에도 보인다.
                _append_lock_marker(lock, b"\n" + day.isoformat().encode("ascii"))
            else:
                # 이전 쓰기가 보였어도 동기화가 실패했을 수 있다.
                os.fsync(lock.fileno())
            with self._block_lock:
                self._unwritten_blocks.discard(key)

    def _ledger_path(self) -> Path:
        if self._path is None:
            raise BudgetDenied("invalid_config")
        try:
            return self._path.resolve()
        except (OSError, ValueError, RuntimeError) as exc:
            raise BudgetDenied("ledger_unavailable") from exc

    def _utc_day(self) -> date:
        now = self._now()
        if not isinstance(now, datetime) or now.utcoffset() is None:
            raise BudgetDenied("invalid_config")
        return now.astimezone(UTC).date()

    def _check_day(self, path: Path, day: date, blocked: set[date]) -> None:
        with self._block_lock:
            if (path, day) in self._unwritten_blocks:
                raise BudgetDenied("ledger_unavailable")
        if day in blocked:
            raise BudgetDenied("daily_blocked")


@contextmanager
def _locked_ledger(path: Path) -> Iterator[tuple[BinaryIO, bool, set[date]]]:
    if fcntl is None:
        raise BudgetDenied("ledger_unavailable")
    try:
        # JSON 원장은 교체되므로 이름이 유지되는 별도 파일을 잠근다.
        with path.with_name(path.name + ".lock").open("a+b") as lock:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
            lock.seek(0)
            marker = lock.read()
            if not marker:
                yield lock, False, set()
                return
            version, *dates = marker.decode("ascii").split("\n")
            blocked = {date.fromisoformat(value) for value in dates}
            if version != "1" or sorted(dates) != sorted(day.isoformat() for day in blocked):
                raise ValueError("Invalid ledger lock marker")
            yield lock, True, blocked
    except (OSError, ValueError, RuntimeError) as exc:
        raise BudgetDenied("ledger_unavailable") from exc


def _append_lock_marker(lock: BinaryIO, marker: bytes) -> None:
    lock.write(marker)
    lock.flush()
    os.fsync(lock.fileno())


def _require_reservation(path: Path, initialized: bool, reservation: Reservation) -> _Ledger:
    ledger = _read_ledger(path, initialized=initialized)
    entries = ledger.get(reservation.utc_day.isoformat(), {})
    if not initialized or reservation.request_id not in entries:
        raise BudgetDenied("ledger_unavailable")
    if _stored_cost(entries[reservation.request_id]) != str(reservation.maximum_cost_usd):
        raise BudgetDenied("ledger_unavailable")
    return ledger


def _stored_cost(entry: object) -> str:
    if isinstance(entry, str):
        return entry
    if (
        isinstance(entry, dict)
        and entry.keys() in ({"cost", "dispatched"}, {"cost", "dispatched", "usage"})
        and entry["dispatched"] is True
    ):
        cost = entry["cost"]
        if isinstance(cost, str):
            if "usage" in entry:
                usage = entry["usage"]
                expected_keys = {"model", "input_tokens", "output_tokens", "calculated_cost_usd", "pricing_version"}
                if not isinstance(usage, dict) or usage.keys() != expected_keys:
                    raise ValueError("Invalid usage record")
                if (
                    not isinstance(usage["model"], str) or not usage["model"].strip()
                    or type(usage["input_tokens"]) is not int or usage["input_tokens"] <= 0
                    or type(usage["output_tokens"]) is not int or usage["output_tokens"] < 0
                    or not isinstance(usage["pricing_version"], str) or not usage["pricing_version"].strip()
                    or not isinstance(usage["calculated_cost_usd"], str)
                ):
                    raise ValueError("Invalid usage record")
                try:
                    calculated = Fraction(usage["calculated_cost_usd"])
                    reserved = Fraction(cost)
                except (ValueError, ZeroDivisionError) as exc:
                    raise ValueError("Invalid usage cost") from exc
                if str(calculated) != usage["calculated_cost_usd"] or calculated <= 0 or calculated > reserved:
                    raise ValueError("Invalid usage cost")
            return cost
    raise ValueError("Invalid reservation entry")


def _unique_keys(pairs: list[tuple[str, object]]) -> dict[str, object]:
    entries: dict[str, object] = {}
    for key, value in pairs:
        if key in entries:
            raise ValueError("Duplicate ledger key")
        entries[key] = value
    return entries


def _read_ledger(path: Path, *, initialized: bool) -> _Ledger:
    try:
        contents = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        if initialized:
            raise
        return {}
    ledger = json.loads(contents, object_pairs_hook=_unique_keys)
    if not isinstance(ledger, dict):
        raise ValueError("Invalid budget ledger")

    for day, entries in ledger.items():
        if date.fromisoformat(day).isoformat() != day or not isinstance(entries, dict):
            raise ValueError("Invalid budget day")
        day_total = Fraction(0)
        for request_id, entry in entries.items():
            if not request_id.strip():
                raise ValueError("Invalid reservation")
            amount = _stored_cost(entry)
            # 새 원장과 같은 표준 표현만 허용한다. 0이나 음수로 사용액이 줄어들지 않는다.
            try:
                cost = Fraction(amount)
            except ZeroDivisionError as exc:
                raise ValueError("Invalid reservation cost") from exc
            if str(cost) != amount or cost <= 0:
                raise ValueError("Invalid reservation cost")
            day_total += cost
        if day_total > DAILY_BUDGET_USD:
            raise ValueError("Invalid daily total")

    return ledger


def _write_ledger(path: Path, ledger: _Ledger) -> None:
    temporary = NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False)
    temp_path = Path(temporary.name)
    try:
        with temporary:
            json.dump(ledger, temporary, ensure_ascii=True)
            temporary.flush()
            os.fsync(temporary.fileno())
        os.replace(temp_path, path)
        directory_fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)
    finally:
        temp_path.unlink(missing_ok=True)
