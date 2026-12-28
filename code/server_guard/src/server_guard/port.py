"""CloudPort — 에이전트가 클라우드와 대화하는 유일한 통로. 백엔드만 L0/L1/L2로 바뀐다."""
from __future__ import annotations

from datetime import datetime
from typing import Any, Callable, Iterable, Protocol

from .model import DbSnapshot, Event, OldestLogEvent, ResourceSpec, RestoreCheck, Resource, Snapshot, SnapshotLock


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


class NotPermitted(CloudError):
    """서비스가 호출을 **거부해 아무 일도 없었다**(종료·중지·삭제 보호를 켠 자원 등). 권한 거부(`AccessDenied`)와 달리 자원 쪽 설정 때문이다."""


class PartiallyCreated(CloudError):
    """첫 생성은 성공했는데 뒤 설정이 실패했고 **되돌리기도 실패해** 자원이 남았을 수 있다. `resource_id`: 이미 만들어진 자원의 ID, `cause`: 뒤 설정의 오류 코드.
    '만들어지지 않았다'가 아니다 — 호출하는 쪽은 이 ID를 잃지 않고 복구가 필요한 상태로 기록한다(리뷰 #64 3-4)."""

    def __init__(self, resource_id: str, cause: str = "") -> None:
        super().__init__(f"{resource_id}:{cause}")
        self.resource_id, self.cause = resource_id, cause


class AlreadyExists(CloudError):
    """같은 이름의 자원이 이미 있다(이름이 ID인 로그 그룹·역할·함수)."""


class AmbiguousResource(CloudError):
    """같은 ID가 둘 이상의 종류에 걸쳐 있어 어느 자원을 가리키는지 알 수 없다(예: IAM 역할과 RDS 식별자가 같은 문자열).
    게이트가 확인한 자원과 실제로 조치되는 자원이 어긋나는 것을 막기 위해, 추측하지 않고 실패한다(fail-closed)."""


# DB 종류. 어댑터가 종류를 안 좁힌 전체 조회에서 이 종류를 빼는 것이 정상이다(`boto3_cloud._ON_REQUEST_ONLY`, #114) — RDS 읽기 권한이 없는 자격에서도 기본 조회가 깨지지 않게.
# DB가 필요한 호출부는 이 종류를 **명시해서** 읽는다(생성 상한·생성 직전 ID 집합·만료 탐지·`get()`의 마지막 대안). FakeCloud는 종류 미지정에도 DB를 돌려주므로 ID로 합쳐 중복을 거른다.
DB_KINDS: tuple[str, ...] = ("db_instance", "db_snapshot")


class ClaimingDeletePort:
    """공용 선점으로 호출이 지연되는 어댑터. 선점 후 공급자 위임 직전에 전달받은 검사를 실행한다.

    `recheck()`는 대상·백업을 다시 읽는 검사다(시간이 걸린다). 어댑터는 그 뒤에 자기 점유·세대·동결을 대조하고,
    마지막으로 `recheck(final=True)`를 부른다 — 대상·백업을 다시 읽지 않고 승인 만료를 시계로 본다. 공용 선점으로 감쌌으면
    그 전에 선점 DB와 원장 파일을 읽어 점유·동결을 다시 본다. 이 뒤에 남는 대기는 공급자 호출뿐이다. 어댑터가 `final=True`
    앞에서 끝낸 자기 확인은 이 조회를 기다리는 동안 바뀔 수 있다."""

    def delete(self, resource_id: str, kind: str | None = None, *, recheck: Callable[..., None] | None = None) -> None:
        raise NotImplementedError


class CloudPort(Protocol):
    def list_inventory(self, kinds: Iterable[str] | None = None) -> list[Resource]: ...
    def get(self, resource_id: str, kind: str | None = None) -> Resource: ...
    def lookup_events(
        self, since: datetime, until: datetime | None = None, names: Iterable[str] | None = None
    ) -> list[Event]: ...
    def stop_events(self, resource_id: str, since: datetime) -> list[Event]: ...   # 서버의 중지 기록(D-099)
    def attach_events(self, volume_id: str, since: datetime) -> list[Event]: ...   # 볼륨을 붙이거나 뗀 기록(D-099 안전망)
    def delete_calls(self, resource_id: str, kind: str | None, since: datetime) -> list[Event]: ...   # 이 자원의 삭제 호출 기록 — **성공(`error_code` 없음)과 실패 모두**(결과 불명 해제의 증거 검증, A-3b). 읽지 못하면 예외(「기록 없음」이 아니다)
    def recycle_bin_rules(self) -> list[dict[str, Any]]: ...   # Recycle Bin 보관 규칙과 그 범위(D-099 안전망)
    def stop(self, resource_id: str) -> None: ...
    def start(self, resource_id: str) -> None: ...
    def set_tag(self, resource_id: str, key: str, value: str) -> None: ...
    def create_snapshot(self, volume_id: str, tags: dict[str, str] | None = None) -> str: ...
    def list_snapshots(self, volume_id: str | None = None) -> list[Snapshot]: ...
    def lock_snapshot(self, snapshot_id: str, days: int) -> None: ...   # 지금부터 `days`일 동안 지울 수 없게 한다(D-149 ①). 푸는 메서드는 두지 않는다
    def snapshot_lock(self, snapshot_id: str) -> SnapshotLock | None: ...   # None = 잠기지 않았다고 확인함. 읽지 못하면 예외
    def start_restore_check(self, snapshot_id: str) -> str: ...
    def restore_check_status(self, task_id: str) -> RestoreCheck: ...
    def create_db_snapshot(self, db_instance_id: str, tags: dict[str, str] | None = None) -> str: ...
    def list_db_snapshots(self, db_instance_id: str | None = None) -> list[DbSnapshot]: ...
    def start_db_restore_check(self, snapshot_id: str) -> str: ...
    def db_restore_check_status(self, task_id: str) -> RestoreCheck: ...
    def delete(self, resource_id: str, kind: str | None = None) -> None: ...
    def create(self, spec: ResourceSpec) -> str: ...
    # 로그 그룹 보존 기간(되돌릴 수 없는 설정 — 그보다 오래된 기록이 지워진다). 실행은 `executor.execute_set_retention`만 한다.
    def oldest_log_event(self, group: str) -> OldestLogEvent: ...
    def set_log_retention(self, group: str, days: int) -> None: ...


METHODS = (
    "list_inventory", "get", "lookup_events", "stop", "start", "set_tag",
    "create_snapshot", "list_snapshots", "start_restore_check", "restore_check_status",
    "create_db_snapshot", "list_db_snapshots", "start_db_restore_check", "db_restore_check_status",
    "delete", "create", "oldest_log_event", "set_log_retention", "lock_snapshot", "snapshot_lock",
)
