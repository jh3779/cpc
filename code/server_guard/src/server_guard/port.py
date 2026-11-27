"""CloudPort — 에이전트가 클라우드와 대화하는 유일한 통로. 백엔드만 L0/L1/L2로 바뀐다."""
from __future__ import annotations

from datetime import datetime
from typing import Iterable, Protocol

from .model import DbSnapshot, Event, ResourceSpec, RestoreCheck, Resource, Snapshot


class CloudError(Exception):
    """클라우드 호출 실패의 공통 부모."""


class NotFound(CloudError):
    pass


class AccessDenied(CloudError):
    pass


class ResourceInUse(CloudError):
    pass


class CloudTimeout(CloudError):
    """응답이 유실됐다. 요청이 반영됐는지는 알 수 없다."""


class CloudUnavailable(CloudError):
    """요청이 반영되지 않은 채 실패했다(수집 실패 등)."""


class NotSupported(CloudError):
    pass


class AlreadyExists(CloudError):
    """같은 이름의 자원이 이미 있다(이름이 ID인 로그 그룹·역할·함수)."""


class AmbiguousResource(CloudError):
    """같은 ID가 둘 이상의 종류에 걸쳐 있어 어느 자원을 가리키는지 알 수 없다(예: IAM 역할과 RDS 식별자가 같은 문자열).
    게이트가 확인한 자원과 실제로 조치되는 자원이 어긋나는 것을 막기 위해, 추측하지 않고 실패한다(fail-closed)."""


class CloudPort(Protocol):
    def list_inventory(self, kinds: Iterable[str] | None = None) -> list[Resource]: ...
    def get(self, resource_id: str) -> Resource: ...
    def lookup_events(
        self, since: datetime, until: datetime | None = None, names: Iterable[str] | None = None
    ) -> list[Event]: ...
    def stop(self, resource_id: str) -> None: ...
    def start(self, resource_id: str) -> None: ...
    def set_tag(self, resource_id: str, key: str, value: str) -> None: ...
    def create_snapshot(self, volume_id: str, tags: dict[str, str] | None = None) -> str: ...
    def list_snapshots(self, volume_id: str | None = None) -> list[Snapshot]: ...
    def start_restore_check(self, snapshot_id: str) -> str: ...
    def restore_check_status(self, task_id: str) -> RestoreCheck: ...
    def create_db_snapshot(self, db_instance_id: str, tags: dict[str, str] | None = None) -> str: ...
    def list_db_snapshots(self, db_instance_id: str | None = None) -> list[DbSnapshot]: ...
    def start_db_restore_check(self, snapshot_id: str) -> str: ...
    def db_restore_check_status(self, task_id: str) -> RestoreCheck: ...
    def delete(self, resource_id: str) -> None: ...
    def create(self, spec: ResourceSpec) -> str: ...


METHODS = (
    "list_inventory", "get", "lookup_events", "stop", "start", "set_tag",
    "create_snapshot", "list_snapshots", "start_restore_check", "restore_check_status",
    "create_db_snapshot", "list_db_snapshots", "start_db_restore_check", "db_restore_check_status",
    "delete", "create",
)
