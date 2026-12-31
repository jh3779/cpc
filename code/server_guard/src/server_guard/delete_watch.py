"""삭제한 볼륨을 6일째까지 다시 확인하고, 바뀌었을 수 있으면 휴지통에서 되살린다(D-149 ⑥, 설계 5-2). **아직 삭제 경로에 연결하지 않았다.**

붙임 기록은 늦게 보인다. 마지막 대조와 삭제 사이에 누가 볼륨을 붙여 고쳤어도 지울 때는 모를 수 있어서, 지운 뒤에 다시 읽는다.
되살리기는 아무것도 지우지 않으므로 사람의 답을 기다리지 않는다.

`DeleteWatchLog.reserve`를 삭제 **전에** 부르고, `review_deletions`를 삭제 직후 한 번, 그 뒤 1시간마다 부른다. 상태는 모두 파일에 있어 재시작해도 이어진다."""
from __future__ import annotations

import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Literal, Protocol

from .port import CloudUnavailable, NotPermitted
from .restore_budget import DurableRecords, RestoreCheckBudget

KEEP_DAYS = 7                                            # 휴지통이 이만큼은 보관해야 지운다 🟡
_DAY = timedelta(days=1)
_LAST = 6 * _DAY                                         # 휴지통에서 빠지기 전에 끝낸다
_CHECKS = (timedelta(hours=1), *(n * _DAY for n in range(1, 7)))

ATTACHED, NO_HISTORY, NO_DELETE_RECORD = "attached_before_delete", "history_unavailable", "delete_not_recorded"


@dataclass(frozen=True)
class Place:
    """볼륨이 지금 있는 곳. `moving`은 지우는 중이거나 확정할 수 없는 상태다."""
    where: Literal["live", "moving", "bin", "gone"]
    leaves_bin_at: datetime | None = None


class DeleteWatchPort(Protocol):
    def place(self, volume_id: str) -> Place: ...
    def attach_events(self, volume_id: str, since: datetime) -> list[Any]: ...
    def delete_calls(self, resource_id: str, kind: str | None, since: datetime) -> list[Any]: ...
    def restore(self, volume_id: str) -> None: ...


class DeleteWatchLog(DurableRecords):
    REQUIRED_KEYS = frozenset({"id", "volume_id", "since", "at", "approver", "other_admin", "read_at", "restore_reason", "alerts", "closed"})

    def reserve(self, volume_id: str, *, compared_at: datetime, now: datetime, approver: str, admins: set[str]) -> str:
        """삭제 전에 부른다. 저장하지 못하거나, 알릴 다른 관리자가 없거나, 같은 볼륨을 되살리는 중이면 예외가 나가고, 그러면 지우지 않는다."""
        others = sorted(a for a in admins if a and a != approver)
        if not approver or not others:
            raise NotPermitted("second_admin_missing")
        watch_id = uuid.uuid4().hex
        with self._rows() as rows:
            for row in rows:
                if row["volume_id"] == volume_id and row["closed"] is None:
                    if row["restore_reason"]:
                        raise NotPermitted("restore_pending")
                    row["closed"] = "not_deleted"            # 같은 볼륨을 다시 지우려 한다 = 앞의 삭제는 일어나지 않았다
            rows.append({"id": watch_id, "volume_id": volume_id, "since": compared_at.isoformat(), "at": now.isoformat(), "approver": approver,
                         "other_admin": others[0], "read_at": None, "restore_reason": None, "alerts": {}, "closed": None})
        return watch_id

    def update(self, watch_id: str, **changes: Any) -> None:
        with self._rows() as rows:
            next(r for r in rows if r["id"] == watch_id).update(changes)

    def not_deleted(self, watch_id: str) -> None:
        """삭제 요청이 확실히 거절됐을 때만 부른다. 결과를 모르면 부르지 않는다."""
        self.update(watch_id, closed="not_deleted")

    def give_up(self, watch_id: str, *, admin: str, reason: str) -> None:
        """관리자가 되살리지 않기로 했다. 이유를 남겨야 닫힌다."""
        with self._rows() as rows:
            row = next(r for r in rows if r["id"] == watch_id)
            if admin not in (row["approver"], row["other_admin"]) or not reason.strip():
                raise NotPermitted("give_up")
            row.update(closed="given_up", closed_by=admin, closed_reason=reason.strip())

    def open(self) -> list[dict[str, Any]]:
        with self._rows() as rows:
            return [dict(r) for r in rows if r["closed"] is None]

    @contextmanager
    def _rows(self) -> Iterator[list[dict[str, Any]]]:
        try:
            with self._transaction() as rows:
                yield rows
        except (OSError, RestoreCheckBudget) as exc:
            raise CloudUnavailable("delete_watch_unavailable") from exc


Notify = Callable[[str, str, str, "datetime | None"], None]       # (관리자, 코드, 볼륨 ID, 휴지통에서 빠지는 시각). 보내지 못하면 예외


def review_deletions(port: DeleteWatchPort, log: DeleteWatchLog, notify: Notify, now: datetime) -> list[str]:
    """열린 기록을 한 번씩 본다. 아직 열려 있는 볼륨 ID를 돌려준다. 기록을 읽거나 저장하지 못한 볼륨이 있으면 나머지까지 본 뒤 예외를 낸다."""
    failed: Exception | None = None
    for row in log.open():
        try:
            _Review(port, log, notify, now, row).run()
        except Exception as exc:                          # noqa: BLE001 — 값이 깨진 기록 하나가 다른 볼륨의 되살리기를 막지 않는다
            failed = exc
    if failed is not None:
        raise CloudUnavailable("delete_watch_incomplete") from failed
    return [r["volume_id"] for r in log.open()]


class _Review:
    def __init__(self, port: DeleteWatchPort, log: DeleteWatchLog, notify: Notify, now: datetime, row: dict[str, Any]) -> None:
        self._port, self._log, self._notify, self._now, self._row = port, log, notify, now, row
        self._volume = row["volume_id"]
        self._age = now - datetime.fromisoformat(row["at"])

    def run(self) -> None:
        place = self._place()
        if place is not None and place.where == "live":
            self._still_here()
            return
        reason = self._row["restore_reason"] or self._reason_to_restore()
        if reason:
            self._restore(reason, place)
        elif self._row["closed"] is None and place is None:
            self._alert("recycle_bin_unknown", None, self._row["approver"])
        elif self._row["closed"] is None and place.where == "gone":
            self._alert("not_in_recycle_bin", None, self._row["approver"])

    def _place(self) -> Place | None:
        try:
            return self._port.place(self._volume)
        except Exception:                                 # noqa: BLE001 — 읽지 못한 모든 이유는 「모름」이다
            return None

    def _still_here(self) -> None:
        if self._row["restore_reason"]:
            if self._alert("restored", None, self._row["approver"]):
                self._save(closed="restored")
        elif self._age >= _LAST:
            self._save(closed="not_deleted")

    def _reason_to_restore(self) -> str | None:
        """지금까지의 확인 시각 가운데 아직 읽지 않은 것이 있으면 읽는다. 되살릴 이유가 있으면 그 코드."""
        due = max((c for c in _CHECKS if c <= self._age), default=None)
        read = self._row["read_at"] and datetime.fromisoformat(self._row["read_at"]) - datetime.fromisoformat(self._row["at"])
        if due is None or (read and read >= due):
            return None
        try:
            attached = self._port.attach_events(self._volume, _whole_second(self._row["since"]))
            deleted = due < _LAST or any(e.error_code is None for e in self._port.delete_calls(self._volume, "volume", _whole_second(self._row["at"])))
        except Exception:                                 # noqa: BLE001 — 읽지 못한 모든 이유가 같은 뜻이다
            late = due in (_DAY, _LAST) or (due > _DAY and (not read or read < due - _DAY))
            return NO_HISTORY if late else None
        if attached:
            return ATTACHED
        if not deleted:
            return NO_DELETE_RECORD
        self._save(read_at=self._now.isoformat(), closed="unchanged" if due == _LAST else None)
        return None

    def _restore(self, reason: str, place: Place | None) -> None:
        """기록을 저장하지 못해도 되살리기와 두 관리자의 알림까지 마친 뒤에 예외를 낸다."""
        unsaved: CloudUnavailable | None = None
        if not self._row["restore_reason"]:
            try:
                self._save(restore_reason=reason)
            except CloudUnavailable as exc:
                unsaved = exc
        try:
            self._port.restore(self._volume)
        except Exception:                                 # noqa: BLE001 — 어떤 실패든 알리고 다음에 다시 부른다
            for admin in (self._row["approver"], self._row["other_admin"]):
                try:
                    self._alert("restore_failed", place and place.leaves_bin_at, admin)
                except CloudUnavailable as exc:
                    unsaved = exc
        if unsaved is not None:
            raise unsaved

    def _alert(self, code: str, leaves_bin_at: datetime | None, admin: str) -> bool:
        """같은 알림은 하루에 한 번. 보냈거나 오늘 이미 보냈으면 True. 보내지 못한 알림은 다음에 다시 보낸다."""
        key = f"{code}:{admin}"
        sent = self._row["alerts"].get(key)
        if sent and self._now - datetime.fromisoformat(sent) < _DAY:
            return True
        try:
            self._notify(admin, code, self._volume, leaves_bin_at)
        except Exception:                                 # noqa: BLE001
            return False
        self._save(alerts={**self._row["alerts"], key: self._now.isoformat()})
        return True

    def _save(self, **changes: Any) -> None:
        self._row.update(changes)
        self._log.update(self._row["id"], **changes)


def _whole_second(at: str) -> datetime:
    """호출 기록의 시각은 초 단위다. 같은 초에 있었던 일을 놓치지 않게 내린다."""
    return datetime.fromisoformat(at).replace(microsecond=0)
