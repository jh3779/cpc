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


TEMP_MARK = "check-of-"      # 검사 역할이 잠깐 만드는 자원의 `provision-id` 값은 이것으로 시작한다(`aws_temps.temp_mark`)


def backups_of(cloud: Any, volume_id: str) -> list[Any]:
    """볼륨의 스냅샷에서 마지막 대조가 잠깐 만드는 것(`source_compare`)을 뺀다. 곧 지워질 스냅샷을 백업으로 고르면 확인한 백업이 바뀐 것처럼 보인다.
    학생이 쓸 수 없는 `provision-id`로만 알아본다. `purpose`로 알아보면 학생이 자기 백업에 그 태그를 붙여 최신 백업을 숨길 수 있다."""
    return [s for s in cloud.list_snapshots(volume_id) if not s.tags.get("provision-id", "").startswith(TEMP_MARK)]


class BackupVerifier:
    def __init__(self, cloud: Any, now: Callable[[], datetime]) -> None:
        self.cloud, self.now = cloud, now
        self._tasks: dict[str, str] = {}  # snapshot_id -> task_id

    def _newest_completed(self, volume_id: str):
        snaps = [s for s in backups_of(self.cloud, volume_id) if s.state == "completed"]
        return max(snaps, key=lambda s: s.created_at) if snaps else None

    def _pick(self, volume_id: str, snapshot_id: str | None):
        """검사할 스냅샷: `snapshot_id`를 주면 그 완료 스냅샷만(없거나 완료 전이면 None), 주지 않으면 가장 최근 완료 스냅샷."""
        if snapshot_id is None:
            return self._newest_completed(volume_id)
        return next((s for s in backups_of(self.cloud, volume_id) if s.id == snapshot_id and s.state == "completed"), None)

    def request(self, volume_id: str, request_id: str | None = None, snapshot_id: str | None = None) -> str | None:
        """`request_id`(선택): 어댑터가 복원 검사 임시 볼륨에 요청 태그를 달 수 있으면(`supports_restore_request_tag`) 그 값을 넘긴다.
        `snapshot_id`(선택): 호출 전 기록에 적은 바로 그 스냅샷만 검사한다 — 기록과 호출 사이에 더 새 스냅샷이 생겨도 다시 고르지 않는다(D-123 ④).
        둘 다 주지 않으면 지금까지와 같이 부른다."""
        snap = self._pick(volume_id, snapshot_id)
        if snap is None:
            return None
        if snap.id not in self._tasks:
            if request_id is not None and getattr(self.cloud, "supports_restore_request_tag", False):
                self._tasks[snap.id] = self.cloud.start_restore_check(snap.id, request_id=request_id)
            else:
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
