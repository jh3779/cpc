"""복원 검사 호출 예산 원장(D-067 ②·D-100) — 유료 호출(EBS direct API의 `ListSnapshotBlocks`·`GetSnapshotBlock`)마다 **영속 예약을 먼저 남기고(`fsync`) 그 뒤에만** 호출한다.

- **검사 1회**는 `check_id = <원본 자원 ID>:<스냅샷 ID>`로 식별한다 — 재시작해도, 같은 스냅샷을 나중에 다시 검사해도 같은 ID라 상한이 이어진다.
- **N = 검사 1회당 64회**, **M = 하루(UTC 날짜)·계정·리전당 1,000회**(소유자 결정, D-067 ②). 재시도도 센다(시도마다 예약).
- 결과 기록(`done`/`failed`)이 없는 예약(호출 도중 종료)도 **사용한 것으로 센다**. 상한을 넘기는 예약은 기록하지 않고 `RestoreCheckBudget`을 올린다.
- 예약을 저장하지 못하면(`OSError`) 예외가 그대로 나가 **호출하지 않는다**. 원장 파일을 읽지 못하면 0으로 다시 시작하지 않고 막는다(`ledger_unreadable`).

이 모듈은 클라우드를 부르지 않는다 — 실제 호출은 호출하는 쪽이 `reserve` 뒤에 한다(`block_integrity.py`). 파일 잠금은 `executor.DurableIntentLog`와 같은 방식(`flock`)이다.
"""
from __future__ import annotations

import contextlib
import json
import os
import re
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterator

try:                                                       # POSIX 전용 — 없는 환경에서는 프로세스 안 잠금만 쓴다(여러 프로세스 보장은 POSIX 한정)
    import fcntl
except ImportError:                                        # pragma: no cover
    fcntl = None  # type: ignore[assignment]

CALLS_PER_CHECK = 64
CALLS_PER_DAY = 1000
APIS = ("ListSnapshotBlocks", "GetSnapshotBlock")
_DAY = re.compile(r"^\d{4}-\d{2}-\d{2}$")


class RestoreCheckBudget(Exception):
    """상한에 닿았거나 원장을 믿을 수 없어 더 호출하지 않는다. `scope`: `check`(검사 1회 상한) · `day`(하루·계정·리전 상한) · `ledger_unreadable`."""

    def __init__(self, scope: str) -> None:
        super().__init__(scope)
        self.scope = scope


@dataclass(frozen=True)
class Reservation:
    seq: int
    check_id: str
    api: str


def _validate(check_id: str, api: str, day: str, account: str, region: str) -> None:
    if api not in APIS:
        raise ValueError(f"api must be one of {APIS}")
    if not (check_id and account and region and _DAY.match(day or "")):
        raise ValueError("check_id, account, region and an ISO UTC day are required")


def _count(records: list[dict[str, Any]], check_id: str) -> int:
    return sum(1 for r in records if r["check_id"] == check_id)                # reserved·done·failed 모두 센다


class _Base:
    """원장 공통 논리. 하위 클래스는 `_transaction`(전체 기록을 읽고 바꿔 저장하는 잠긴 구간)만 구현한다."""

    def _transaction(self) -> contextlib.AbstractContextManager[list[dict[str, Any]]]:    # pragma: no cover
        raise NotImplementedError

    def reserve(self, *, check_id: str, api: str, day: str, account: str, region: str) -> Reservation:
        _validate(check_id, api, day, account, region)
        with self._transaction() as records:
            if _count(records, check_id) >= CALLS_PER_CHECK:
                raise RestoreCheckBudget("check")
            # 하루 합계는 모든 검사의 예약을 센다
            if sum(1 for r in records if (r["day"], r["account"], r["region"]) == (day, account, region)) >= CALLS_PER_DAY:
                raise RestoreCheckBudget("day")
            seq = (records[-1]["seq"] + 1) if records else 1
            records.append({"seq": seq, "check_id": check_id, "api": api, "day": day, "account": account, "region": region, "state": "reserved"})
            return Reservation(seq, check_id, api)

    def finish(self, reservation: Reservation, *, ok: bool) -> None:
        """결과 기록. 이미 닫힌 예약에는 아무것도 바꾸지 않는다. 저장하지 못해도 예약은 `reserved`로 남아 같은 수로 세어진다(호출 결과를 가리지 않도록 예외를 올리지 않는다)."""
        try:
            with self._transaction() as records:
                for r in records:
                    if r["seq"] == reservation.seq and r["state"] == "reserved":
                        r["state"] = "done" if ok else "failed"
        except (OSError, RestoreCheckBudget):
            return

    def used_for_check(self, check_id: str) -> int:
        with self._transaction() as records:
            return _count(records, check_id)

    def records(self) -> list[dict[str, Any]]:
        with self._transaction() as records:
            return [dict(r) for r in records]


class InMemoryBudgetLedger(_Base):
    """시험·모의용. 프로세스가 끝나면 사라진다 — 실제 검사에는 쓰지 않는다."""

    def __init__(self) -> None:
        self._records: list[dict[str, Any]] = []
        self._lock = threading.Lock()

    @contextlib.contextmanager
    def _transaction(self) -> Iterator[list[dict[str, Any]]]:
        with self._lock:
            yield self._records


class FileBudgetLedger(_Base):
    """파일 원장. 바꿀 때마다 잠금(`<경로>.lock`, `flock`) 안에서 최신 내용을 다시 읽고, `fsync` 뒤 `os.replace`로 바꾼다 — 쓰다 죽어도 반쯤 쓰인 파일이 남지 않는다."""
    _thread_lock = threading.Lock()

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)

    @contextlib.contextmanager
    def _transaction(self) -> Iterator[list[dict[str, Any]]]:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._thread_lock:
            with open(f"{self.path}.lock", "a+") as lock:
                if fcntl is not None:
                    fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
                try:
                    records = self._load()
                    before = json.dumps(records, sort_keys=True)
                    yield records
                    if json.dumps(records, sort_keys=True) != before:                  # 바뀐 것이 있을 때만 쓴다(거부된 예약·읽기는 파일을 건드리지 않는다)
                        self._save(records)
                finally:
                    if fcntl is not None:
                        fcntl.flock(lock.fileno(), fcntl.LOCK_UN)

    def _load(self) -> list[dict[str, Any]]:
        if not self.path.exists():
            return []
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise RestoreCheckBudget("ledger_unreadable") from exc
        if not isinstance(data, list) or not all(isinstance(r, dict) and {"seq", "check_id", "day", "account", "region", "state"} <= r.keys() for r in data):
            raise RestoreCheckBudget("ledger_unreadable")
        return data

    def _save(self, records: list[dict[str, Any]]) -> None:
        tmp = self.path.with_name(self.path.name + ".tmp")
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(records, fh, ensure_ascii=False)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, self.path)
