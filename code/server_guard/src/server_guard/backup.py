"""백업 검증기 — 가장 최근 완료된 스냅샷을 골라 복원 검사를 요청·조회한다."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Callable

from .model import RestoreCheck


@dataclass(frozen=True)
class BackupStatus:
    snapshot_id: str
    age: timedelta
    check: RestoreCheck | None  # None = 검사를 아직 요청하지 않음


class BackupVerifier:
    def __init__(self, cloud: Any, now: Callable[[], datetime]) -> None:
        self.cloud, self.now = cloud, now
        self._tasks: dict[str, str] = {}  # snapshot_id -> task_id

    def _newest_completed(self, volume_id: str):
        snaps = [s for s in self.cloud.list_snapshots(volume_id) if s.state == "completed"]
        return max(snaps, key=lambda s: s.created_at) if snaps else None

    def request(self, volume_id: str) -> str | None:
        snap = self._newest_completed(volume_id)
        if snap is None:
            return None
        if snap.id not in self._tasks:
            self._tasks[snap.id] = self.cloud.start_restore_check(snap.id)
        return snap.id

    def status(self, volume_id: str) -> BackupStatus | None:
        snap = self._newest_completed(volume_id)
        if snap is None:
            return None
        task = self._tasks.get(snap.id)
        check = None if task is None else self.cloud.restore_check_status(task)
        return BackupStatus(snap.id, self.now() - snap.created_at, check)


class DbBackupVerifier:
    """RDS 스냅샷용 — BackupVerifier와 같은 판정 로직이지만 RDS 상태 이름("available")과 전용 CloudPort 메서드를 쓴다."""
    def __init__(self, cloud: Any, now: Callable[[], datetime]) -> None:
        self.cloud, self.now = cloud, now
        self._tasks: dict[str, str] = {}  # snapshot_id -> task_id

    def _newest_available(self, db_instance_id: str):
        snaps = [s for s in self.cloud.list_db_snapshots(db_instance_id) if s.state == "available"]
        return max(snaps, key=lambda s: s.created_at) if snaps else None

    def request(self, db_instance_id: str) -> str | None:
        snap = self._newest_available(db_instance_id)
        if snap is None:
            return None
        if snap.id not in self._tasks:
            self._tasks[snap.id] = self.cloud.start_db_restore_check(snap.id)
        return snap.id

    def status(self, db_instance_id: str) -> BackupStatus | None:
        snap = self._newest_available(db_instance_id)
        if snap is None:
            return None
        task = self._tasks.get(snap.id)
        check = None if task is None else self.cloud.db_restore_check_status(task)
        return BackupStatus(snap.id, self.now() - snap.created_at, check)
