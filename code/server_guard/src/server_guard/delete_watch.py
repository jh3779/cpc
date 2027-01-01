"""삭제한 볼륨을 6일째까지 다시 확인하고, 바뀌었을 수 있으면 휴지통에서 되살린다(D-149 ⑥, 설계 5-2). **아직 삭제 경로에 연결하지 않았다.**

붙임 기록은 늦게 보인다. 마지막 대조와 삭제 사이에 누가 볼륨을 붙여 고쳤어도 지울 때는 모를 수 있어서, 지운 뒤에 다시 읽는다.
되살리기는 아무것도 지우지 않으므로 사람의 답을 기다리지 않는다.

`DeleteWatchLog.reserve`를 삭제 **전에**, `deleted`를 삭제 요청이 받아들여진 직후에 부른다. `review_deletions`는 그 뒤 한 번, 이어서 1시간마다 부른다. 상태는 모두 파일에 있어 재시작해도 이어진다."""
from __future__ import annotations

import threading
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Literal, Protocol

from .executor import PROVIDER_CLOCK_SKEW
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
    _thread_lock = threading.Lock()                       # 되살리기를 부르는 동안 잠그므로 다른 원장과 나눈다
    REQUIRED_KEYS = frozenset({"id", "volume_id", "since", "at", "approver", "other_admin", "delete_request_id", "read_at", "restore_reason",
                               "restore_requested_at", "alerts", "closed"})

    def reserve(self, volume_id: str, *, compared_at: datetime, now: datetime, approver: str, admins: set[str]) -> str:
        """삭제 전에 부른다. 저장하지 못하거나, 알릴 다른 관리자가 없거나, 같은 볼륨을 되살리는 중이면 예외가 나가고, 그러면 지우지 않는다.

        같은 볼륨의 결과를 모르는 앞 예약은 닫지 않는다. 응답만 잃고 지워졌을 수 있다."""
        others = sorted(a for a in admins if a and a != approver)
        if not approver or not others:
            raise NotPermitted("second_admin_missing")
        watch_id = uuid.uuid4().hex
        with self._rows() as rows:
            for row in rows:
                if row["volume_id"] == volume_id and row["closed"] is None:
                    if row["restore_reason"] or row["delete_request_id"]:        # 지웠던 볼륨이 돌아온 것을 아직 확인하지 않았다
                        raise NotPermitted("restore_pending")
            rows.append({"id": watch_id, "volume_id": volume_id, "since": compared_at.isoformat(), "at": now.isoformat(), "approver": approver,
                         "other_admin": others[0], "delete_request_id": None, "read_at": None, "restore_reason": None, "restore_requested_at": None,
                         "alerts": {}, "closed": None})
        return watch_id

    def update(self, watch_id: str, **changes: Any) -> bool:
        """열린 기록만 바꾼다. 확인하는 사이에 닫혔으면 그대로 두고 False."""
        with self._rows() as rows:
            row = next(r for r in rows if r["id"] == watch_id)
            if row["closed"] is None:
                row.update(changes)
                return True
        return False

    def deleted(self, watch_id: str, request_id: str) -> None:
        """삭제 응답의 AWS 요청 ID를 남긴다. 6일째에 이 ID의 기록이 보여야 우리 삭제로 인정하므로, 남기지 못하면 그때 되살아난다.

        응답이 늦게 와서 이미 「지우지 않음」으로 닫혔으면 다시 연다. 같은 볼륨의 앞 예약 가운데 요청 ID가 없는 것은 닫는다. 이번에 지워졌으니 그때는 지워지지 않았다."""
        with self._rows() as rows:
            row = next(r for r in rows if r["id"] == watch_id)
            if row["closed"] not in (None, "not_deleted"):
                return
            row.update(delete_request_id=request_id, closed=None)
            for other in rows:
                if other["volume_id"] == row["volume_id"] and other["closed"] is None and not other["delete_request_id"] and not other["restore_reason"]:
                    other["closed"] = "not_deleted"

    def restore(self, watch_id: str, reason: str, now: datetime, call: Callable[[], None]) -> None:
        """되살리는 이유를 남기고 `call`을 부른다. 관리자가 먼저 그만두기로 했으면 부르지 않는다. `call`은 예외를 내지 않아야 하고 이 기록을 쓰면 안 된다.

        기록을 잠근 채 부르므로 그만두는 결정은 부르기 전이나 뒤에만 들어온다. 저장하지 못하면 부른 뒤 예외를 내고, 읽지 못하면 그만뒀는지 알 수 없어 부르지 않고 예외를 낸다."""
        with self._rows() as rows:
            row = next(r for r in rows if r["id"] == watch_id)
            if row["closed"] is not None:
                return
            row.update(restore_reason=row["restore_reason"] or reason, restore_requested_at=now.isoformat())
            with suppress(OSError):
                self._save(rows)                          # 부르기 전에 남긴다. 실패하면 나갈 때 한 번 더 저장해 본다
            call()

    def not_deleted(self, watch_id: str) -> None:
        """삭제 요청이 확실히 거절됐을 때만 부른다. 결과를 모르면 부르지 않는다. 정기 확인은 스스로 이렇게 닫지 않는다."""
        self.update(watch_id, closed="not_deleted")

    def give_up(self, watch_id: str, *, admin: str, reason: str) -> bool:
        """관리자가 되살리지 않기로 했다. 이유를 남겨야 닫힌다. True면 이미 보낸 되살리기 요청이 있어 볼륨이 돌아올 수 있으니, 관리자에게 그렇게 알린다."""
        with self._rows() as rows:
            row = next(r for r in rows if r["id"] == watch_id)
            if row["closed"] is not None or admin not in (row["approver"], row["other_admin"]) or not reason.strip():
                raise NotPermitted("give_up")
            row.update(closed="given_up", closed_by=admin, closed_reason=reason.strip())
            return row["restore_requested_at"] is not None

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
        reason, finished = self._row["restore_reason"], False
        if not reason:
            reason, finished = self._read_history()
        if reason:
            self._restore(reason, place)
        elif self._row["closed"] is None:
            self._report_place(place, finished)

    def _report_place(self, place: Place | None, finished: bool) -> None:
        """휴지통에 없거나 모르면 알린다. 마지막 확인은 휴지통에 있을 때, 또는 없다는 것을 알린 뒤에만 닫는다."""
        if place is not None and place.where == "gone":
            if self._alert("not_in_recycle_bin", None, self._row["approver"]) and finished:
                self._save(closed="not_in_recycle_bin")
        elif place is None or (finished and place.where == "moving"):
            self._alert("recycle_bin_unknown", None, self._row["approver"])
        elif finished:
            self._save(closed="unchanged")

    def _place(self) -> Place | None:
        try:
            return self._port.place(self._volume)
        except Exception:                                 # noqa: BLE001 — 읽지 못한 모든 이유는 「모름」이다
            return None

    def _still_here(self) -> None:
        """볼륨이 있다. 지운 적이 있으면 돌아온 것이다. 지운 증거가 6일째에도 없으면 지우지 않았다고 단정하지 않고 관리자에게 맡긴다."""
        back = bool(self._row["restore_reason"] or (self._row["delete_request_id"] and self._age >= _CHECKS[0]))   # 요청 직후에는 아직 보일 수 있다
        if not back:
            if self._age < _LAST:
                return
            try:
                back = any(e.error_code is None for e in self._delete_calls())
            except Exception:                             # noqa: BLE001 — 읽지 못한 것도 증거가 없는 것이다
                back = False
        if not back:
            self._alert("delete_result_unknown", None, self._row["approver"])
        elif self._alert("restored", None, self._row["approver"]):
            self._save(closed="restored")

    def _delete_calls(self) -> list[Any]:
        return self._port.delete_calls(self._volume, "volume", _read_from(self._row["at"]))

    def _read_history(self) -> tuple[str | None, bool]:
        """지금까지의 확인 시각 가운데 아직 읽지 않은 것이 있으면 읽는다. (되살릴 이유의 코드, 마지막 확인까지 문제없이 읽었는가)."""
        due = max((c for c in _CHECKS if c <= self._age), default=None)
        read = self._row["read_at"] and datetime.fromisoformat(self._row["read_at"]) - datetime.fromisoformat(self._row["at"])
        if due is None or (read and read >= due):
            return None, False
        own = self._row["delete_request_id"]
        try:
            attached = self._port.attach_events(self._volume, _read_from(self._row["since"]))
            deleted = due < _LAST or any(own and e.request_id == own and e.error_code is None for e in self._delete_calls())
        except Exception:                                 # noqa: BLE001 — 읽지 못한 모든 이유가 같은 뜻이다
            late = due in (_DAY, _LAST) or (due > _DAY and (not read or read < due - _DAY))
            return (NO_HISTORY if late else None), False
        if attached:
            return ATTACHED, False
        if not deleted:
            return NO_DELETE_RECORD, False
        if due == _LAST:
            return None, True                             # 읽었다고 남기지 않는다. 닫지 못하면 다음에 다시 읽는다
        self._save(read_at=self._now.isoformat())
        return None, False

    def _restore(self, reason: str, place: Place | None) -> None:
        """기록을 저장하지 못해도 되살리기와 두 관리자의 알림까지 마친 뒤에 예외를 낸다."""
        sent: list[bool] = []                             # 비어 있으면 부르지 않았다. 아니면 받아들여졌는지

        def call() -> None:
            try:
                self._port.restore(self._volume)
                sent.append(True)
            except Exception:                             # noqa: BLE001 — 어떤 실패든 알리고 다음에 다시 부른다
                sent.append(False)

        unsaved: CloudUnavailable | None = None
        try:
            self._log.restore(self._row["id"], reason, self._now, call)
        except CloudUnavailable as exc:
            unsaved = exc
        if unsaved is not None:                           # 응답을 잃은 것과 거절을 구별하지 못하므로, 보냈는데 기록이 없으면 「실패」라고 하지 않는다
            code = "restore_not_recorded" if sent else "restore_on_hold"
        elif sent == [False]:
            code = "restore_failed"
        else:
            return
        for admin in (self._row["approver"], self._row["other_admin"]):
            try:
                self._alert(code, place and place.leaves_bin_at, admin)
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
        self._row.update(changes if self._log.update(self._row["id"], **changes) else {"closed": "elsewhere"})


def _read_from(at: str) -> datetime:
    """`at`은 CPC 시계, 기록의 시각은 AWS 시계이고 초 단위다. CPC 시계가 빨라도 그 뒤의 일을 놓치지 않게 앞당겨 읽는다.

    대조 직전의 붙임 기록까지 읽어 필요 없이 되살릴 수 있다. 되살리기는 아무것도 지우지 않으므로 이쪽을 고른다."""
    return (datetime.fromisoformat(at) - PROVIDER_CLOCK_SKEW).replace(microsecond=0)
