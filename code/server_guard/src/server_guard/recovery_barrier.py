"""복구 중 실행을 차단하는 선행 조건. 외부 원장의 검증·내구성은 호출자가 제공한다."""
from collections.abc import Iterable
from dataclasses import dataclass
from threading import Lock


@dataclass(frozen=True)
class Record:
    sequence: int
    request_id: str
    state: str
    resource_ids: tuple[str, ...] = ()


class RecoveryBarrier:
    """저장소 이전 전의 선점을 막는다. 새 프로세스는 항상 닫힌 상태에서 시작한다."""

    def __init__(self):
        self._lock = Lock()
        self._active: dict[str, tuple[str, ...]] = {}
        self._busy: set[str] = set()
        self._generation = 0
        self._can_reconcile = False
        self._ready = False

    def freeze(self, generation: int) -> int:
        with self._lock:
            self._ready = False
            self._can_reconcile = False
            if type(generation) is not int or generation <= self._generation:
                raise ValueError("fresh external generation required")
            self._generation = generation
            self._can_reconcile = True
            return self._generation

    def reconcile(self, generation: int, records: Iterable[Record], *, verified_tail: int,
                  identities_restored: bool, notifications_restored: bool) -> bool:
        with self._lock:
            if not self._can_reconcile or type(generation) is not int or generation != self._generation:
                return False
            if (generation <= 0 or identities_restored is not True or notifications_restored is not True
                    or type(verified_tail) is not int or verified_tail < 0):
                return False
            pending = {}
            busy = set()
            closed = set()
            position = 0
            for event in records:
                rid = event.request_id
                if (type(rid) is not str or not rid.strip() or type(event.sequence) is not int
                        or event.sequence != position + 1 or type(event.resource_ids) is not tuple
                        or not all(type(key) is str and key.strip() for key in event.resource_ids)):
                    return False
                if len(set(event.resource_ids)) != len(event.resource_ids):
                    return False
                position += 1
                if event.state == "approved" and rid not in closed and rid not in pending:
                    if not event.resource_ids:
                        return False
                    pending[rid] = event.resource_ids
                elif event.state in {"started", "completed", "cancelled", "extended", "unknown", "link_changed", "admin_changed"}:
                    targets = pending.pop(rid, ())
                    if event.state in {"started", "unknown"}:
                        if not targets and not event.resource_ids:
                            return False
                        busy.update(targets)
                        busy.update(event.resource_ids)
                    closed.add(rid)
                else:
                    return False
            if position != verified_tail:
                return False
            self._busy = busy
            self._active = pending
            self._can_reconcile = False
            self._ready = True
            return True

    def claim(self, generation: int, request_id: str, persist) -> bool:
        """영속 조건부 선점이 성공해야 한다. 불명인 경우에도 다시 내주지 않는다."""
        with self._lock:
            if (not self._ready or type(generation) is not int or generation != self._generation
                    or request_id not in self._active or self._busy.intersection(self._active[request_id])):
                return False
            targets = self._active.pop(request_id)
            self._busy.update(targets)
            try:
                result = persist(generation, request_id, targets)
                if type(result) is not bool:
                    self._ready = False
                return result is True
            except Exception:
                self._ready = False
                return False


def cutover_notifications(source, target, *, verify_history) -> bool:
    """서로 잠금을 공유하지 않는 알림 저장소의 단방향 전환 계약.

    freeze는 기존 선점을 막는 영속 변경이다. 반환 뒤 원본을 다시 열지 않는다.
    임대가 모두 종료되면 불변인 최종 행을 읽고 검증한다. 대상은 빈 비활성
    저장소에 복사와 활성화를 한 트랜잭션으로 적용해야 한다.
    """
    if source.freeze() is not True:
        return False
    rows = source.drained_snapshot()
    if rows is None or verify_history(rows) is not True:
        return False
    return target.install_and_enable(rows) is True
