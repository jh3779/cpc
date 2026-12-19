"""자연어 실험의 생성 한도와 계량·생성 예약을 JSONL에 보존한다."""
from __future__ import annotations

import json
import os
from collections.abc import Awaitable, Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from fractions import Fraction
from hashlib import sha256
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Literal, TypeVar
from uuid import uuid4

from .natural_language import load_strict_json

try:
    import fcntl
except ImportError:
    fcntl = None

_FINAL_PATH = Path("~/cpc-experiment/nl-final-121.jsonl")
_GENERATION_LIMITS = {340: 121, 342: 272}
_COUNT_LIMITS = {340: 121, 342: 272}
_PER_INSTRUCTION_LIMIT = 136
_ADJUSTMENT_COST_CAP = Fraction(1, 10)
CallKind = Literal["count", "generate"]
_Response = TypeVar("_Response")


class ExperimentCallDenied(Exception):
    """실험 원장 상태 때문에 현재 호출을 진행할 수 없다."""


class ExperimentExecutionFailed(Exception):
    """과금이나 응답을 확정할 수 없어 예약을 유지해야 하는 실행 실패."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason
        self.call_id: str | None = None


def _fingerprint(value: object) -> str:
    canonical = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return sha256(canonical.encode("utf-8")).hexdigest()


def _final_round(context: dict, kind: str) -> tuple:
    return context["evaluation_id"], context.get("input_id"), context.get("repetition"), kind


def _valid_start(entry: dict) -> bool:
    files = entry.get("files")
    return (
        isinstance(entry.get("evaluation_id"), str) and bool(entry["evaluation_id"])
        and isinstance(entry.get("commit"), str) and bool(entry["commit"])
        and isinstance(files, dict) and bool(files)
        and all(isinstance(value, str) and len(value) == 64 for value in files.values())
    )


class ExperimentCallLedger:
    """실험별 파일에서 예약 하나를 허용하고, 완료될 때까지 추가 전송을 차단한다."""

    def __init__(self, issue: int, *, path: str | Path | None = None) -> None:
        if type(issue) is not int or issue not in _GENERATION_LIMITS:
            raise ExperimentCallDenied("unknown_experiment")
        final_path = _FINAL_PATH.expanduser().resolve()
        if issue == 340 and path is None:
            self._path = final_path
        elif issue == 342 and path is not None:
            self._path = Path(path).expanduser().resolve()
            if self._path in (final_path, final_path.with_name(final_path.name + ".lock")):
                raise ExperimentCallDenied("invalid_config")
        else:
            raise ExperimentCallDenied("invalid_config")
        self._issue = issue

    def initialize(self) -> None:
        """처음 한 번 원장을 만든다. 기존 기록은 덮어쓰지 않는다."""
        try:
            self._path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        except OSError:
            raise ExperimentCallDenied("ledger_unavailable") from None
        with self._locked(initialize=True):
            if self._path.exists():
                raise ExperimentCallDenied("ledger_unavailable")
            self._write(b"", {"version": 2, "issue": self._issue}, sync_directory=True)

    def start_evaluation(self, evaluation_id: str, files: dict[str, str], commit: str) -> None:
        """#340의 고정한 파일 해시를 평가 ID마다 한 번만 남긴다. 기존 시작 행은 고치지 않는다."""
        entry = {
            "event": "evaluation_start", "issue": self._issue, "evaluation_id": evaluation_id,
            "files": files, "commit": commit, "utc": datetime.now(UTC).isoformat(),
        }
        if self._issue != 340 or not _valid_start(entry):
            raise ExperimentCallDenied("invalid_config")
        with self._locked():
            contents, _, _, pending, *_ = self._read()
            if pending is not None:
                raise ExperimentCallDenied("pending_call")
            if evaluation_id in self._evaluations:
                raise ExperimentCallDenied("evaluation_exists")
            self._write(contents, entry, sync_directory=True)

    def history(self) -> tuple[dict[str, dict], dict[str, int], int, bool]:
        """평가 ID별 시작 행, 평가 ID별 예약 수, 전체 생성 예약 수, 미확정 여부. 쓰지 않는다."""
        with self._locked():
            _, generations, _, pending, *_ = self._read()
        return self._evaluations, self._reservations, generations, pending is not None

    async def call(
        self, kind: CallKind, send: Callable[[], Awaitable[_Response]], *,
        payload: dict,
        maximum_cost_usd: Fraction | None = None,
        context: dict | None = None,
        completed: Callable[[_Response, str], dict] | None = None,
        elapsed_ms: Callable[[], int | None] | None = None,
    ) -> _Response:
        if kind not in ("count", "generate") or (
            maximum_cost_usd is not None and (kind != "generate" or maximum_cost_usd <= 0)
        ):
            raise ExperimentCallDenied("invalid_config")
        call_id = uuid4().hex
        with self._locked():
            (contents, generations, counts, pending, reserved_cost, rounds,
             instruction_generations, instruction_counts, generation_hashes) = self._read()
            instruction_hash = sha256(payload["instructions"].encode("utf-8")).hexdigest()
            if self._issue == 342:
                round_context = context or {}
                strict = round_context.get("strict")
                input_id = round_context.get("input_id")
                repetition = round_context.get("repetition")
                if (type(strict) is not bool or not isinstance(input_id, str) or not input_id
                        or type(repetition) is not int or repetition < 1):
                    raise ExperimentCallDenied("missing_round_context")
                round_key = (instruction_hash, strict, input_id, repetition, kind)
                if round_key in rounds:
                    raise ExperimentCallDenied("duplicate_round")
            if self._issue == 340 and "evaluation_id" in (context or {}):
                if context["evaluation_id"] not in self._evaluations:
                    raise ExperimentCallDenied("evaluation_not_started")
                if _final_round(context, kind) in rounds:
                    raise ExperimentCallDenied("duplicate_round")
            if pending is not None:
                raise ExperimentCallDenied("pending_call")
            if self._issue == 342 and instruction_hash not in generation_hashes and len(generation_hashes) >= 2:
                raise ExperimentCallDenied("instruction_hash_limit")
            if kind == "generate" and generations >= _GENERATION_LIMITS[self._issue]:
                raise ExperimentCallDenied("call_limit")
            count_limit = _COUNT_LIMITS.get(self._issue)
            if kind == "count" and count_limit is not None and counts >= count_limit:
                raise ExperimentCallDenied("call_limit")
            if self._issue == 342:
                per_hash = instruction_generations if kind == "generate" else instruction_counts
                if per_hash.get(instruction_hash, 0) >= _PER_INSTRUCTION_LIMIT:
                    raise ExperimentCallDenied("instruction_call_limit")
            if self._issue == 342 and maximum_cost_usd is not None:
                if reserved_cost is None:
                    raise ExperimentCallDenied("unpriced_history")
                if reserved_cost + maximum_cost_usd > _ADJUSTMENT_COST_CAP:
                    raise ExperimentCallDenied("cost_limit")
            reservation = {
                "event": "reserved", "call_id": call_id, "issue": self._issue, "kind": kind,
                "utc": datetime.now(UTC).isoformat(), "request_model": payload["model"],
                "instructions_sha256": instruction_hash,
                "input_sha256": _fingerprint(payload["input"]),
                "request_sha256": _fingerprint(payload),
                "request_settings_sha256": _fingerprint({
                    name: value for name, value in payload.items() if name not in ("input", "instructions")
                }),
                "maximum_cost_usd": str(maximum_cost_usd) if maximum_cost_usd is not None else None,
                "context": context or {},
            }
            self._write(contents, reservation, sync_directory=True)

        def timed(details: dict) -> dict:
            value = elapsed_ms() if elapsed_ms is not None else None
            return details if value is None else details | {"elapsed_ms": value}

        try:
            response = await send()
            details = completed(response, call_id) if completed is not None else {}
        except ExperimentExecutionFailed as exc:
            self._finish(reservation, "execution_failed", timed({"response_status": exc.reason}))
            exc.call_id = call_id
            raise
        self._finish(reservation, "completed", timed(details))
        return response

    def _finish(self, reservation: dict, event: str, details: dict) -> None:
        with self._locked():
            contents, _, _, pending, _, _, _, _, _ = self._read()
            if pending != reservation:
                raise ExperimentCallDenied("ledger_unavailable")
            self._write(contents, {
                "event": event, "call_id": reservation["call_id"],
                "issue": self._issue, "kind": reservation["kind"], "details": details,
            })

    @contextmanager
    def _locked(self, *, initialize: bool = False) -> Iterator[None]:
        if fcntl is None:
            raise ExperimentCallDenied("ledger_unavailable")
        lock_path = self._path.with_name(self._path.name + ".lock")
        try:
            # JSONL 파일을 교체해도 모든 프로세스가 같은 잠금 파일을 사용한다.
            with lock_path.open("ab" if initialize else "rb") as lock:
                fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
                yield
        except (OSError, ValueError, RecursionError):
            raise ExperimentCallDenied("ledger_unavailable") from None

    def _read(self) -> tuple[bytes, int, int, dict | None, Fraction | None, set, dict, dict, set]:
        contents = self._path.read_bytes()
        header, *events, trailing = contents.split(b"\n")
        if trailing or load_strict_json(header) != {"version": 2, "issue": self._issue}:
            raise ValueError("Invalid ledger header or truncated record")

        seen = set()
        generations = 0
        counts = 0
        reserved_cost: Fraction | None = Fraction(0)
        pending = None
        failure_recorded = False
        rounds: set[tuple] = set()
        instruction_generations: dict[str, int] = {}
        instruction_counts: dict[str, int] = {}
        generation_hashes: set[str] = set()
        self._evaluations: dict[str, dict] = {}
        self._reservations: dict[str, int] = {}
        for line in events:
            entry = load_strict_json(line)
            if not isinstance(entry, dict) or entry.get("issue") != self._issue:
                raise ValueError("Invalid ledger record")
            if pending is not None:
                if (
                    failure_recorded or entry.get("call_id") != pending["call_id"]
                    or entry.get("kind") != pending["kind"] or not isinstance(entry.get("details"), dict)
                ):
                    raise ValueError("Result does not match reservation")
                if entry.get("event") == "completed":
                    pending = None
                elif entry.get("event") == "execution_failed":
                    failure_recorded = True
                else:
                    raise ValueError("Invalid ledger result")
                continue
            if self._issue == 340 and entry.get("event") == "evaluation_start":
                if not _valid_start(entry) or entry["evaluation_id"] in self._evaluations:
                    raise ValueError("Invalid evaluation start")
                self._evaluations[entry["evaluation_id"]] = entry
                continue
            call_id = entry.get("call_id")
            if (
                entry.get("event") != "reserved" or entry.get("kind") not in ("count", "generate")
                or not isinstance(call_id, str) or not call_id or call_id in seen
                or not {"utc", "request_model", "instructions_sha256", "input_sha256",
                        "request_sha256", "maximum_cost_usd", "context"} <= entry.keys()
            ):
                raise ValueError("Invalid reservation")
            seen.add(call_id)
            if self._issue == 342:
                context = entry.get("context")
                instruction_hash = entry.get("instructions_sha256")
                if not isinstance(context, dict) or not {
                    "strict", "input_id", "repetition"
                } <= context.keys():
                    raise ValueError("Missing tuning round context in history")
                strict, input_id, repetition = context["strict"], context["input_id"], context["repetition"]
                if (type(strict) is not bool or not isinstance(input_id, str) or not input_id
                        or type(repetition) is not int or repetition < 1
                        or not isinstance(instruction_hash, str) or len(instruction_hash) != 64):
                    raise ValueError("Invalid tuning round context")
                round_key = (instruction_hash, strict, input_id, repetition, entry["kind"])
                if round_key in rounds:
                    raise ValueError("Duplicate tuning round reservation")
                rounds.add(round_key)
                per_hash = instruction_generations if entry["kind"] == "generate" else instruction_counts
                per_hash[instruction_hash] = per_hash.get(instruction_hash, 0) + 1
                if entry["kind"] == "generate":
                    generation_hashes.add(instruction_hash)
            if self._issue == 340 and isinstance(entry["context"], dict) and "evaluation_id" in entry["context"]:
                context = entry["context"]
                if context["evaluation_id"] not in self._evaluations:
                    raise ValueError("Reservation without evaluation start")
                round_key = _final_round(context, entry["kind"])
                if round_key in rounds:
                    raise ValueError("Duplicate evaluation round reservation")
                rounds.add(round_key)
                evaluation = context["evaluation_id"]
                self._reservations[evaluation] = self._reservations.get(evaluation, 0) + 1
            pending = entry
            cost = entry["maximum_cost_usd"]
            if entry["kind"] == "generate":
                generations += 1
                if cost is None:
                    reserved_cost = None
                elif isinstance(cost, str):
                    try:
                        amount = Fraction(cost)
                    except ZeroDivisionError:
                        raise ValueError("Invalid reserved cost") from None
                    if amount <= 0 or str(amount) != cost:
                        raise ValueError("Invalid reserved cost")
                    if reserved_cost is not None:
                        reserved_cost += amount
                else:
                    raise ValueError("Invalid reserved cost")
            else:
                counts += 1
                if cost is not None:
                    raise ValueError("Unexpected count cost")
        return (contents, generations, counts, pending, reserved_cost, rounds,
                instruction_generations, instruction_counts, generation_hashes)

    def _write(self, contents: bytes, entry: dict, *, sync_directory: bool = False) -> None:
        line = (json.dumps(entry, separators=(",", ":")) + "\n").encode("utf-8")
        # 같은 디렉터리에서 전체 JSONL을 준비하고, 동기화된 파일만 공개한다.
        temporary = NamedTemporaryFile(dir=self._path.parent, delete=False)
        staged = Path(temporary.name)
        try:
            with temporary:
                temporary.write(contents)
                temporary.write(line)
                temporary.flush()
                os.fsync(temporary.fileno())
            os.replace(staged, self._path)
        except (OSError, ValueError):
            staged.unlink(missing_ok=True)
            raise
        if sync_directory:
            # 전송 전에 예약 파일의 이름까지 디스크에 기록한다. 완료 교체가
            # 시스템 중단으로 유실되면 디스크에 남은 예약이 후속 전송을 차단한다.
            fd = os.open(self._path.parent, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
