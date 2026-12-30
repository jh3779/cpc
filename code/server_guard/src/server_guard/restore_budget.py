"""복원 검사 호출 예산 원장(D-067 ②·D-100) — 유료 호출(EBS direct API의 `ListSnapshotBlocks`·`GetSnapshotBlock`)마다 **영속 예약을 먼저 남기고(`fsync`) 그 뒤에만** 호출한다.

- **검사 1회**는 `check_id = <원본 자원 ID>:<스냅샷 ID>`로 식별한다 — 재시작해도, 같은 스냅샷을 나중에 다시 검사해도 같은 ID라 상한이 이어진다.
- **N = 검사 1회당 64회**, **M = 하루(UTC 날짜)·계정·리전당 1,000회**(소유자 결정, D-067 ②). 재시도도 센다(시도마다 예약).
- 결과 기록(`done`/`failed`)이 없는 예약(호출 도중 종료)도 **사용한 것으로 센다**. 상한을 넘기는 예약은 기록하지 않고 `RestoreCheckBudget`을 올린다.
- 예약을 저장하지 못하면(`OSError`) 예외가 그대로 나가 **호출하지 않는다**. 원장 파일을 읽지 못하면 0으로 다시 시작하지 않고 막는다(`ledger_unreadable`).
- 상한 때문에 거부된 사건은 호출 수에 들지 않는 `refused` 기록으로 한 번(검사·범위·날짜별) 남긴다 — 재시작 뒤에도 「상한 때문에 멈춤」을 알 수 있다.
- 파일 원장은 `os.replace` 뒤 **부모 디렉터리도 `fsync`**하고(처음 만드는 디렉터리 체인 포함), 잠금(`fcntl`)이 없는 환경에서는 시작을 거부한다(여러 프로세스가 같은 상한을 함께 통과하는 것을 막는다 — `DurableIntentLog`와 같다).

이 모듈은 클라우드를 부르지 않는다 — 실제 호출은 호출하는 쪽이 `reserve` 뒤에 한다(`block_integrity.py`). 파일 잠금은 `executor.DurableIntentLog`와 같은 방식(`flock`)이다.
"""
from __future__ import annotations

import contextlib
import json
import os
import re
import threading
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterator

try:                                                       # POSIX 전용 — 없는 환경에서는 `FileBudgetLedger`가 시작을 거부한다(실패-폐쇄)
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
    rid: str = ""                                           # 예약마다 새로 만드는 식별자 — 원장을 되돌려 번호가 다시 쓰여도 이전 호출의 결과 기록이 새 예약을 닫지 못한다


def _validate(check_id: str, api: str, day: str, account: str, region: str, apis: tuple[str, ...] = APIS) -> None:
    if api not in apis:
        raise ValueError(f"api must be one of {apis}")
    if not (check_id and account and region and _DAY.match(day or "")):
        raise ValueError("check_id, account, region and an ISO UTC day are required")


def _calls(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [r for r in records if r["state"] != "refused"]                    # 거부 기록은 호출이 아니다


def _count(records: list[dict[str, Any]], check_id: str) -> int:
    return sum(1 for r in _calls(records) if r["check_id"] == check_id)       # reserved·done·failed 모두 센다


class _Base:
    """원장 공통 논리. 하위 클래스는 `_transaction`(전체 기록을 읽고 바꿔 저장하는 잠긴 구간)만 구현한다.
    상한과 허용 API는 클래스 속성이다(기본은 블록 검사 값) — `content` 검증기(`content_check.py`)가 임시 자원 호출용 값으로 바꿔 쓴다."""
    PER_CHECK = CALLS_PER_CHECK
    PER_DAY = CALLS_PER_DAY
    ALLOWED_APIS: tuple[str, ...] = APIS

    def _transaction(self) -> contextlib.AbstractContextManager[list[dict[str, Any]]]:    # pragma: no cover
        raise NotImplementedError

    def _limits(self, api: str) -> tuple[int, int, tuple[str, ...]]:
        """(검사 하나의 상한, 하루 상한, 함께 세는 API). 기본은 한 원장의 모든 호출을 함께 센다."""
        return self.PER_CHECK, self.PER_DAY, self.ALLOWED_APIS

    def reserve(self, *, check_id: str, api: str, day: str, account: str, region: str) -> Reservation:
        _validate(check_id, api, day, account, region, self.ALLOWED_APIS)
        per_check, per_day, counted = self._limits(api)
        refused: str | None = None
        reservation: Reservation | None = None
        try:
            with self._transaction() as records:
                same = [r for r in records if r.get("api") is None or r["api"] in counted]          # `api` 칸이 없는 손상된 행도 센다(막는 쪽)
                if _count(same, check_id) >= per_check:
                    refused = "check"
                # 하루 합계는 모든 검사의 예약을 센다
                elif sum(1 for r in _calls(same) if (r["day"], r["account"], r["region"]) == (day, account, region)) >= per_day:
                    refused = "day"
                seq = (records[-1]["seq"] + 1) if records else 1
                row = {"seq": seq, "check_id": check_id, "api": api, "day": day, "account": account, "region": region}
                if refused is None:
                    rid = uuid.uuid4().hex
                    records.append({**row, "rid": rid, "state": "reserved"})
                    reservation = Reservation(seq, check_id, api, rid)
                elif not any(r["state"] == "refused" and (r.get("scope"), r["check_id"], r["day"], r["account"], r["region"]) == (refused, check_id, day, account, region)
                             for r in records):                           # 같은 거부는 한 번만 남긴다
                    records.append({**row, "state": "refused", "scope": refused})
        except OSError:
            if refused is not None:                                       # 거부 기록을 저장하지 못해도 호출은 막는다
                raise RestoreCheckBudget(refused) from None
            raise
        if refused is not None:
            raise RestoreCheckBudget(refused)
        assert reservation is not None
        return reservation

    def finish(self, reservation: Reservation, *, ok: bool) -> bool:
        """결과 기록. 기록했으면 `True`, 저장하지 못했거나 그 예약 행(번호·검사·API 일치)이 원장에 없으면 `False` — 호출자는 `False`에서 검사를 이어 성공으로 끝내지 않는다. 저장하지 못해도 예약은 `reserved`로 남아 같은 수로 세어진다.
        이미 닫힌 예약에는 아무것도 바꾸지 않는다."""
        held = False
        try:
            with self._transaction() as records:
                for r in records:
                    if r.get("rid") == reservation.rid and r["seq"] == reservation.seq and r["check_id"] == reservation.check_id \
                            and r.get("api") == reservation.api and r["state"] != "refused":
                        held = True                                           # 식별자·번호·검사·API가 모두 같은 예약 행이 있어야 「기록했다」(식별자가 이미 유일하므로 나머지는 겹친 확인이다 — 행이 손상됐을 때를 위한 것)
                        if r["state"] == "reserved":
                            r["state"] = "done" if ok else "failed"
        except (OSError, RestoreCheckBudget):
            return False
        return held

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


class DurableRecords:
    """파일에 저장하는 기록 목록. 바꿀 때마다 잠금(`<경로>.lock`, `flock`) 안에서 최신 내용을 다시 읽고, `fsync` 뒤 `os.replace`로 바꾼다 — 쓰다 죽어도 반쯤 쓰인 파일이 남지 않는다."""
    _thread_lock = threading.Lock()
    REQUIRED_KEYS = frozenset({"seq", "check_id", "day", "account", "region", "state"})

    def __init__(self, path: str | Path) -> None:
        if fcntl is None:
            raise RuntimeError(f"파일 잠금(fcntl)을 지원하지 않는 환경에서는 {type(self).__name__}를 쓸 수 없다 — 여러 프로세스가 같은 상한을 함께 통과할 수 있다")
        self.path = Path(path)

    @contextlib.contextmanager
    def _transaction(self) -> Iterator[list[dict[str, Any]]]:
        created: list[Path] = []                                               # 이번에 처음 만드는 디렉터리(바깥쪽 것이 마지막)
        d = self.path.parent
        while not d.exists() and d != d.parent:
            created.append(d)
            d = d.parent
        self.path.parent.mkdir(parents=True, exist_ok=True)
        for new_dir in created:
            self._sync_dir(new_dir.parent)                                    # 새 디렉터리 항목이 호스트 장애 뒤에도 남도록
        with self._thread_lock:
            with open(f"{self.path}.lock", "a+") as lock:
                fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
                try:
                    records = self._load()
                    before = json.dumps(records, sort_keys=True)
                    yield records
                    if json.dumps(records, sort_keys=True) != before:                  # 바뀐 것이 있을 때만 쓴다(거부된 예약·읽기는 파일을 건드리지 않는다)
                        self._save(records)
                finally:
                    fcntl.flock(lock.fileno(), fcntl.LOCK_UN)

    def _load(self) -> list[dict[str, Any]]:
        if not self.path.exists():
            return []
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise RestoreCheckBudget("ledger_unreadable") from exc
        if not isinstance(data, list) or not all(isinstance(r, dict) and self.REQUIRED_KEYS <= r.keys() for r in data):
            raise RestoreCheckBudget("ledger_unreadable")
        return data

    def _save(self, records: list[dict[str, Any]]) -> None:
        tmp = self.path.with_name(self.path.name + ".tmp")
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(records, fh, ensure_ascii=False)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, self.path)
        self._sync_dir(self.path.parent)                                      # 바꾼 디렉터리 항목도 디스크에 — 끝나기 전에는 호출하지 않는다

    @staticmethod
    def _sync_dir(directory: Path) -> None:
        fd = os.open(directory, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


class FileBudgetLedger(DurableRecords, _Base):
    """파일 원장."""
