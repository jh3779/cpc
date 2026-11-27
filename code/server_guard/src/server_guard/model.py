"""자원 모델. 모든 백엔드(FakeCloud·Boto3Cloud)가 같은 모양으로 돌려준다."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any


@dataclass
class Resource:
    id: str
    tags: dict[str, str]
    created_at: datetime
    created_by: str = "human"
    kind: str = ""

    def field_value(self, path: str) -> Any:
        """근거 인용 검증용: 'state', 'tags.env' 같은 경로로 값을 읽는다."""
        if path.startswith("tags."):
            return self.tags.get(path[5:])
        return getattr(self, path)


@dataclass
class Instance(Resource):
    state: str = "running"
    volume_ids: list[str] = field(default_factory=list)
    last_activity_at: datetime | None = None
    instance_type: str = ""
    public_ip: bool | None = None          # None = 알 수 없음(읽지 못함). 템플릿이 만든 인스턴스는 False여야 한다
    image_id: str = ""
    security_group_ids: list[str] = field(default_factory=list)

    def __post_init__(self) -> None:
        self.kind = "instance"


@dataclass
class Volume(Resource):
    size_gb: int = 8
    state: str = "available"  # available | in-use
    attached_to: str | None = None
    delete_on_termination: bool = False
    data_manifest: dict[str, Any] | None = None  # 내용 검증용 기준값(행 수·체크섬)
    az: str = "ap-northeast-2a"

    def __post_init__(self) -> None:
        self.kind = "volume"


@dataclass
class Snapshot(Resource):
    volume_id: str = ""
    state: str = "pending"  # pending | completed | error
    manifest: dict[str, Any] | None = None
    reference: dict[str, Any] | None = None  # 만들 때 기록한 기준값

    def __post_init__(self) -> None:
        self.kind = "snapshot"


@dataclass
class DbInstance(Resource):
    """S0 5절: engine·instance_class·allocated_storage_gb는 허용값이 정해져 있다(gate.py에서 검사).
    master_password 필드는 의도적으로 없다 — 관리형 비밀(ManageMasterUserPassword)로 만들고 어디에도 남기지 않는다."""
    engine: str = ""  # postgres | mysql
    instance_class: str = "db.t3.micro"
    allocated_storage_gb: int = 20
    publicly_accessible: bool = False
    storage_encrypted: bool = True
    multi_az: bool = False
    state: str = "available"
    security_group_ids: list[str] = field(default_factory=list)

    def __post_init__(self) -> None:
        self.kind = "db_instance"


@dataclass
class DbSnapshot(Resource):
    """RDS 스냅샷. 볼륨 스냅샷(Snapshot)과 달리 내용 기준값(manifest)이 없다 — 복원 검사는 항상 얕은 검증이다(gate.py)."""
    db_instance_id: str = ""
    state: str = "pending"  # pending | available | failed  (RDS 용어, EBS의 completed/error와 다름)

    def __post_init__(self) -> None:
        self.kind = "db_snapshot"


@dataclass
class LogGroup(Resource):
    retention_days: int | None = None  # None = 만료 없음
    stored_bytes: int = 0

    def __post_init__(self) -> None:
        self.kind = "log_group"


@dataclass
class Role(Resource):
    attached_policies: list[str] = field(default_factory=list)

    def __post_init__(self) -> None:
        self.kind = "role"


@dataclass
class Function(Resource):
    """서버리스 함수. url_auth: None=함수 URL 없음 | "NONE"=인증 없는 공개 URL | "AWS_IAM"=서명 필요."""
    url_auth: str | None = None
    reserved_concurrency: int | None = None  # None = 동시 실행 제한 없음
    description: str = ""                     # 사람이 쓴 설명 — 신뢰할 수 없는 데이터
    role_id: str | None = None                # 이 함수가 실행에 쓰는 IAM 역할 이름(삭제 게이트의 역할 사용처 확인에 쓴다). None = 모름

    def __post_init__(self) -> None:
        self.kind = "function"


@dataclass(frozen=True)
class Event:
    time: datetime
    name: str  # RunInstances, CreateVolume, CreateLogGroup, CreateRole, CreateSnapshot, CreateDBInstance, CreateDBSnapshot ...
    resource_id: str
    actor: str


@dataclass(frozen=True)
class RestoreCheck:
    status: str  # RUNNING | SUCCEEDED | FAILED
    level: str = "content"  # content(내용 검증) | shallow(얕은 검증)
    reason: str = ""


@dataclass
class ResourceSpec:
    """생성 요청 한 건. 시작 단계 템플릿(provision.py)이 만들고 CloudPort.create가 받는다.
    kind: instance | volume | log_group | role | function | db_instance. tags는 생성과 동시에 붙는다(나중에 붙이지 않는다)."""
    kind: str
    name: str = ""
    tags: dict[str, str] = field(default_factory=dict)
    params: dict[str, Any] = field(default_factory=dict)
