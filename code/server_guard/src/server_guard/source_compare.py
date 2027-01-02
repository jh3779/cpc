"""삭제 직전의 마지막 대조(D-149 ⑥, 설계 5-2) — 원본이 백업 뒤에 바뀌지 않았는지 확인한다. **아직 게이트에 연결하지 않았다.**

원본에 붙이기 차단 태그를 쓰고 스냅샷을 한 번 더 떠서, 백업과 다른 블록이 하나도 없을 때만 통과시킨다. 읽지 못한 것은 모두 보류다.
클라우드는 `SourceComparePort`가 부른다(AWS 구현은 `source_compare_aws.py`).

`compared_source`는 `with`로 쓴다. 차단 태그는 삭제를 마칠 때까지 있어야 하므로 삭제도 그 안에서 하고, 나올 때 대조용 스냅샷과 태그를 정리한다.
도중에 프로세스가 죽으면 의도 기록이 열린 채 남고 `recover_comparisons`가 정리를 잇는다."""
from __future__ import annotations

import re
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Protocol

from .audit import AuditLogCorrupt
from .executor import IntentLogUnreadable
from .port import CloudError
from .restore_budget import FileBudgetLedger, InMemoryBudgetLedger, RestoreCheckBudget

ACTION = "source_compare"
VALID_FOR = timedelta(minutes=10)                # 스냅샷을 요청한 때부터 이 안에 지워야 한다 🟡
COMPARES_PER_BACKUP, COMPARES_PER_DAY = 3, 15    # 스냅샷 생성 요청 수 🟡
PAGES_PER_COMPARE, PAGES_PER_DAY = 20, 300       # `ListChangedBlocks` 요청 수 🟡
_SNAPSHOT, _PAGE = "CreateSnapshot", "ListChangedBlocks"
_POLL_SECONDS = 10
_WORK = "compare-"                                # 뒤에 실행 번호가 붙는다. 검사 역할은 세션의 `check-run` 태그와 번호가 같은 차단 태그만 쓰고 지운다

CHANGED, UNKNOWN, STALE, NO_FENCE, NO_AUDIT = "source_changed", "source_compare_unknown", "source_compare_stale", "source_fence_missing", "source_compare_unaudited"


class _CompareLimits:
    ALLOWED_APIS = (_SNAPSHOT, _PAGE)

    def _limits(self, api: str) -> tuple[int, int, tuple[str, ...]]:
        """대조 건수와 조회 요청 수를 따로 센다. 날짜는 요청한 날이라, 전날 시작한 대조의 조회도 오늘 상한에 든다."""
        return (COMPARES_PER_BACKUP, COMPARES_PER_DAY, (api,)) if api == _SNAPSHOT else (PAGES_PER_COMPARE, PAGES_PER_DAY, (api,))


class InMemoryCompareLedger(_CompareLimits, InMemoryBudgetLedger):
    """시험용(프로세스가 끝나면 사라진다)."""


class FileCompareLedger(_CompareLimits, FileBudgetLedger):
    """파일 원장. 계정·리전마다 한 파일이어야 상한이 지켜진다."""


@dataclass(frozen=True)
class SnapshotFacts:
    volume_id: str
    completed: bool
    size_gib: int


class SourceComparePort(Protocol):
    def source_state(self, volume_id: str) -> str:
        """볼륨의 지금 상태(`available`이면 떼어져 있다)."""
        ...
    def fence(self, volume_id: str) -> str | None:
        """붙이기 차단 태그의 값. 없으면 None."""
        ...
    def set_fence(self, volume_id: str, value: str) -> None: ...
    def clear_fence(self, volume_id: str, value: str) -> None:
        """값이 `value`인 차단 태그만 지운다. 볼륨이 이미 없으면 할 일이 없다."""
        ...
    def snapshot_source(self, volume_id: str, tags: dict[str, str]) -> str: ...
    def snapshot_facts(self, snapshot_id: str) -> SnapshotFacts: ...
    def changed_page(self, backup_id: str, latest_id: str, token: str | None) -> tuple[bool, str | None]:
        """한 쪽만 부른다. (다른 블록이 있는가, 다음 쪽 토큰). 토큰이 None이어야 끝이다."""
        ...
    def created_temps(self, request_id: str) -> frozenset[tuple[str, str]] | None: ...
    def confirmed_absent(self, kind: str, resource_id: str) -> bool: ...
    def delete_temp(self, kind: str, resource_id: str) -> None: ...


@dataclass(frozen=True)
class SourceComparison:
    """대조 결과. 통과했어도 시간이 지나면 못 쓰므로 `code`가 아니라 `hold`로 판단한다."""
    volume_id: str
    backup_id: str
    code: str | None
    requested_at: datetime | None = None

    def hold(self, volume_id: str, backup_id: str, now: datetime) -> str | None:
        """이 볼륨을 이 백업을 믿고 지금 지워도 되는가. 보류 이유 코드 또는 None."""
        if (volume_id, backup_id) != (self.volume_id, self.backup_id):
            return UNKNOWN
        if self.code is not None:
            return self.code
        if self.requested_at is None or not timedelta(0) <= now - self.requested_at < VALID_FOR:
            return STALE
        return None


class _Hold(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@contextmanager
def compared_source(port: SourceComparePort, ledger: Any, intents: Any, audit: Any, *, run_id: str, volume_id: str, backup_id: str, account: str, region: str,
                    now: Callable[[], datetime], sleep: Callable[[float], None] = time.sleep) -> Iterator[SourceComparison]:
    """`run_id`는 이 실행만의 번호(`uuid4().hex`)이고, `port`의 세션은 이 번호를 `check-run` 태그로 달고 있어야 한다."""
    if not re.fullmatch(r"[0-9a-f]{32}", run_id):
        raise ValueError("run_id는 uuid4().hex여야 한다")
    work_id = _WORK + run_id
    with _volume_lease(intents, volume_id) as acquired:                # 삭제와 정리가 끝날 때까지 쥔다 — 그동안 같은 볼륨의 다른 대조와 복구가 차단 태그를 건드리지 않는다
        if not acquired or not _started(intents, work_id, volume_id):
            yield SourceComparison(volume_id, backup_id, UNKNOWN)
            return
        try:
            yield _compare(port, ledger, audit, work_id, volume_id, backup_id, account, region, now, sleep)
        finally:
            _clean_up(port, intents, work_id, volume_id)


def _volume_lease(intents: Any, volume_id: str) -> Any:
    """볼륨마다 하나뿐인 잠금. 의도 기록이 계정·리전마다 한곳이어야 다른 프로세스와도 겹치지 않는다."""
    return intents.dispatch_lease(f"{ACTION}:{volume_id}")


def _started(intents: Any, work_id: str, volume_id: str) -> bool:
    """태그를 쓰기 전에 의도를 남긴다. 같은 볼륨의 앞 대조가 정리되지 않았으면 시작하지 않는다."""
    try:
        if any(e["action"] == ACTION and e["resource_id"] == volume_id for e in intents.pending()):
            return False
        intents.record(work_id, ACTION, volume_id)
        return True
    except (OSError, IntentLogUnreadable):
        return False


def _compare(port: SourceComparePort, ledger: Any, audit: Any, work_id: str, volume_id: str, backup_id: str, account: str, region: str,
             now: Callable[[], datetime], sleep: Callable[[float], None]) -> SourceComparison:
    requested_at = None

    def paid(api: str, check_id: str, call: Callable[[], Any]) -> Any:
        """예약과 감사 기록을 저장한 뒤에만 부른다. 감사 기록의 요청 ID는 두 API 모두 이 작업의 ID라 예약과 정리 기록을 이어 볼 수 있다. 결과를 적지 못하면 예약은 센 채로 남고 대조는 보류로 끝난다."""
        day = now().astimezone(timezone.utc).strftime("%Y-%m-%d")
        reservation = ledger.reserve(check_id=check_id, api=api, day=day, account=account, region=region)
        try:
            audit.append("intent", request_id=work_id, resource_id=volume_id, code=api, details={"reservation": reservation.rid, "backup": backup_id})
        except (OSError, AuditLogCorrupt):
            raise _Hold(NO_AUDIT) from None
        try:
            value = call()
        except CloudError:
            ledger.finish(reservation, ok=False)
            raise
        if not ledger.finish(reservation, ok=True):
            raise _Hold(UNKNOWN)
        return value

    def fenced() -> None:
        if port.fence(volume_id) != work_id:
            raise _Hold(NO_FENCE)
        if port.source_state(volume_id) != "available":
            raise _Hold("source_attached")

    try:
        if port.fence(volume_id) is not None:                         # 다른 작업의 차단이거나 관리자가 붙인 삭제 잠금이다 — 덮어쓰지 않는다
            raise _Hold("source_locked")
        port.set_fence(volume_id, work_id)
        fenced()
        backup = port.snapshot_facts(backup_id)
        if not backup.completed or backup.volume_id != volume_id:
            raise _Hold(UNKNOWN)
        tags = {"env": "test", "purpose": "restore-check", "cleanup-request-id": work_id}
        requested_at = now()                                          # 부르기 전 시각 — 스냅샷에 담긴 시점보다 늦게 적지 않는다
        latest_id = paid(_SNAPSHOT, f"compare:{volume_id}:{backup_id}", lambda: port.snapshot_source(volume_id, tags))
        while not (latest := port.snapshot_facts(latest_id)).completed:
            if now() - requested_at >= VALID_FOR:
                raise _Hold(STALE)
            sleep(_POLL_SECONDS)
        if latest.volume_id != volume_id:
            raise _Hold(UNKNOWN)
        if latest.size_gib != backup.size_gib:
            raise _Hold(CHANGED)
        token, seen = None, set()
        while True:
            changed, token = paid(_PAGE, work_id, lambda: port.changed_page(backup_id, latest_id, token))
            if changed:
                raise _Hold(CHANGED)
            if token is None:
                break
            if token in seen:
                raise _Hold(UNKNOWN)
            seen.add(token)
        fenced()
        return SourceComparison(volume_id, backup_id, None, requested_at)
    except _Hold as hold:
        code = hold.code
    except (CloudError, RestoreCheckBudget, OSError):
        code = UNKNOWN
    return SourceComparison(volume_id, backup_id, code, requested_at)


def _clean_up(port: SourceComparePort, intents: Any, work_id: str, volume_id: str) -> bool:
    """이 작업이 만든 스냅샷과 이 작업이 쓴 태그만 없앤다. 하나라도 확인하지 못하면 의도를 열어 두고 False."""
    clean = True
    try:
        port.clear_fence(volume_id, work_id)                          # 스냅샷 정리가 막혀도 사용자가 볼륨을 다시 쓸 수 있게 먼저 푼다
    except CloudError:
        clean = False
    try:
        made = port.created_temps(work_id)
        clean = clean and made is not None
        for kind, resource_id in made or ():
            if not port.confirmed_absent(kind, resource_id):
                port.delete_temp(kind, resource_id)
        if clean:
            intents.done(work_id)
        return clean
    except (CloudError, OSError, IntentLogUnreadable):
        return False


def recover_comparisons(port_for: Callable[[str, str], SourceComparePort], intents: Any) -> list[str]:
    """중단된 대조의 정리를 잇는다(시작할 때와 정해진 간격으로). 아직 정리하지 못한 작업 ID를 돌려준다. 새로 만들지 않는다.
    `port_for(run_id, volume_id)`는 중단된 그 실행의 번호를 단 세션으로 포트를 만든다. 다른 번호로는 차단 태그를 지울 수 없다."""
    left = []
    for entry in [e for e in intents.pending() if e["action"] == ACTION]:
        with _volume_lease(intents, entry["resource_id"]) as acquired:
            if not acquired:
                continue
            work_id, volume_id = entry["request_id"], entry["resource_id"]
            try:
                clean = _clean_up(port_for(work_id.removeprefix(_WORK), volume_id), intents, work_id, volume_id)
            except CloudError:                                        # 세션을 얻지 못했다. 나머지 정리는 이어 간다
                clean = False
            if not clean:
                left.append(work_id)
    return left
