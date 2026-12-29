"""자원 모델. 모든 백엔드(FakeCloud·Boto3Cloud)가 같은 모양으로 돌려준다."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Literal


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
    # 마지막으로 **켜진** 시각(AWS `LaunchTime` — 중지했다가 다시 켜면 바뀐다). None = 알 수 없음. 삭제 게이트가 「승인 뒤에 켠 적 없음」을 본다(D-099).
    last_started_at: datetime | None = None
    # 활동 신호가 **빈틈없이 덮는 구간**(시작, 끝). None = 알 수 없음. 중지 직전 재확인(`executor.stop_denial`)이 「승인 뒤 활동 없음」을
    # 확정할 수 있는지 본다 — 신호가 승인 요청 시각부터 지금 가까이까지 덮지 못하면 활동이 없다고 보지 않는다(#162 자동 리뷰 2차).
    activity_observed: tuple[datetime, datetime] | None = None
    # 사람이 이 서버를 쓰는 **모든 경로를 신호로 볼 수 있는가**. True = 키 페어가 없고 보안 그룹에 인바운드 규칙이 하나도 없어
    # 접속이 Session Manager·EC2 Instance Connect·직렬 콘솔(CloudTrail에 남는 경로)뿐이다. False = 키 페어 SSH·앱 트래픽처럼 기록되지 않는
    # 경로가 있다. None = 알 수 없음(보안 그룹을 읽지 못함). CPU는 「안 썼다」를 증명하지 못하므로 True일 때만 중지 직전에 「활동 없음」을
    # 확정한다(#162 자동 리뷰 3차).
    activity_observable: bool | None = None
    key_name: str | None = None            # 붙은 키 페어 이름(없으면 None)
    instance_type: str = ""
    public_ip: bool | None = None          # None = 알 수 없음(읽지 못함). 템플릿이 만든 인스턴스는 False여야 한다
    image_id: str = ""
    security_group_ids: list[str] = field(default_factory=list)
    imds: str | None = None                # IMDSv2 강제 여부: "required"(강제) / "optional"(IMDSv1 허용) / None = 알 수 없음(읽지 못함). 생성 뒤 재확인이 읽는다
    instance_profile: str | None = None    # 붙은 인스턴스 프로파일 **이름**(없으면 None). 생성 뒤 재확인이 계획의 `instance_profile`과 비교한다
    # 종료·중지 보호(D-099 3번). None = 알 수 없음(읽지 못함·읽지 않음) — 삭제 게이트는 모르면 보류한다. 어댑터와 모의 클라우드는 값을 **명시**한다.
    termination_protection: bool | None = None
    stop_protection: bool | None = None
    security_group_names: list[str] | None = None   # 붙은 보안 그룹 **이름**(정렬). None = 알 수 없음(읽지 못함)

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


@dataclass(frozen=True)
class SnapshotLock:
    """스냅샷 잠금. 잠긴 동안은 IAM 권한과 상관없이 지울 수 없다. `state`는 공급자의 값 그대로다(AWS: governance·compliance·compliance-cooloff·expired)."""
    state: str
    expires_at: datetime | None = None      # None = 알 수 없음(아직 만드는 중인 스냅샷은 만료 시각이 없을 수 있다)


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
    deletion_protection: bool | None = None       # DB 삭제 보호. None = 알 수 없음(D-099 3번)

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


# 로그 그룹의 기록을 끝까지 확인하지 못한 이유(`OldestLogEvent.incomplete`).
FIRST_EVENT_TIME_UNKNOWN = "first_event_time_unknown"   # 첫 기록 시각이 없는 스트림이 있다(기록이 없는 스트림 포함 — 비었다는 증거가 아니다)
TOO_MANY_STREAMS = "too_many_streams"                   # 읽기 상한을 넘었다(끝없이 읽지 않는다)
LogScanGap = Literal["", "first_event_time_unknown", "too_many_streams"]


@dataclass(frozen=True)
class OldestLogEvent:
    """로그 그룹에 든 가장 오래된 기록의 시각 — 스트림마다의 첫 기록 시각(`firstEventTimestamp`) 중 가장 이른 값.
    보존 기간 설정이 「지워질 기록이 없다」를 확인할 때 쓴다(`executor.retention_data_risk`).
    `at`: 읽은 스트림 중 가장 이른 첫 기록 시각(읽은 스트림이 없으면 None). `incomplete`가 비어 있으면 모든 스트림을 읽었다는 뜻이고,
    비어 있지 않으면 끝까지 확인하지 못했다 — 실제로 가장 오래된 기록은 `at`보다 **이르거나 같고**, 얼마나 이른지는 모른다."""
    at: datetime | None = None
    incomplete: LogScanGap = ""


@dataclass
class Role(Resource):
    attached_policies: list[str] = field(default_factory=list)
    trust_service: str | None = None                      # 신뢰 정책의 서비스(예: ec2.amazonaws.com). None = 알 수 없음(읽지 못함·여러 주체)
    managed_policy_arns: list[str] | None = None          # 붙은 관리형 정책 ARN(정렬, **모든 페이지**). None = 알 수 없음(읽지 못함·목록이 잘렸는데 다음 쪽 표시가 없음)
    inline_policies: list[str] | None = None              # 붙은 인라인 정책 이름(정렬, 모든 페이지). None = 알 수 없음. 접속용 역할은 비어 있어야 한다
    permissions_boundary: str | None = None               # 실제로 붙은 권한 경계 정책 ARN(없으면 None)
    trust_policy_clean: bool | None = None                # 신뢰 정책이 **정확히** `Allow` + `sts:AssumeRole` + 단일 `Service` 주체 하나뿐이고 조건·다른 주체·다른 동작이 없다. None = 읽지 못함

    def __post_init__(self) -> None:
        self.kind = "role"


@dataclass
class SecurityGroup(Resource):
    """접속용 보안 그룹(S0 3절): 인바운드 0개, 아웃바운드는 지정한 포트(443)만. 생성 뒤 재확인이 이 속성 이름으로 읽는다(S0 9절 어댑터 속성 계약)."""
    ingress: list[Any] | None = None                      # 인바운드 규칙 목록(비어 있어야 한다). None = 알 수 없음
    egress_ports: list[int] | None = None                 # 아웃바운드가 허용하는 tcp 포트(정렬). 전체 허용(-1)이면 [-1]. None = 알 수 없음
    vpc_id: str = ""

    def __post_init__(self) -> None:
        self.kind = "security_group"


@dataclass
class InstanceProfile(Resource):
    role: str | None = None                               # 프로파일에 들어 있는 역할 이름(최대 하나). "" = 빈 프로파일, None = 알 수 없음(게이트는 보류)

    def __post_init__(self) -> None:
        self.kind = "instance_profile"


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
    error_code: str | None = None   # 공급자가 호출을 거부·실패시킨 기록이면 그 오류 코드, 성공한 호출이면 None(`CloudPort.delete_calls`만 채운다)
    request_id: str | None = None   # 공급자 기록의 요청 ID(CloudTrail `requestID`) — 호출 때 받아 둔 요청 ID와 대조해 이 호출의 기록인지 가린다(`delete_calls`만 채운다)


# 볼륨을 서버에 붙이거나 떼는 CloudTrail 기록(D-099 안전망) — 백업 뒤에 내용이 바뀌었을 수 있다는 신호.
ATTACH_EVENTS: tuple[str, ...] = ("AttachVolume", "DetachVolume")

# 사람이 서버에 **접속했다**는 직접 신호(CloudTrail 관리 이벤트, 이벤트 이름 → 대상 인스턴스 ID가 담긴 요청 필드).
# 키 페어로 바로 들어오는 SSH는 AWS가 기록하지 않는다 — 그래서 `Instance.activity_observable`이 따로 있다.
ACCESS_EVENTS: dict[str, str] = {"StartSession": "target", "SendSSHPublicKey": "instanceId",
                                 "SendSerialConsoleSSHPublicKey": "instanceId"}


# 복원 검사의 깊이(낮은 것부터, D-067 ②). shallow = 복원이 만들어지는지·상태만 · block_integrity = 스냅샷 블록이 손상 없이 읽힘
# (원본과 같다는 뜻이 아니다 — 실제 어댑터 구현 ⬜) · filesystem_readable = 스냅샷을 격리 복원해 파일 시스템으로 읽을 수 있고 목록을 계산함
# (**기준 목록이 없으니 원본과 같다는 뜻이 아니다** — 소유자 결정 ①, 복원-검사-2단계-설계 3-1의 B) · content = 백업 때 원본에서 저장한 기준 목록과 복원 결과가 같음.
RESTORE_LEVELS: tuple[str, ...] = ("shallow", "block_integrity", "filesystem_readable", "content")


def restore_depth_ok(level: str, required: str) -> bool:
    """검사 깊이 `level`이 요구 깊이 `required` 이상인가. 등급표에 없는 이름은 어느 쪽이든 「충족하지 않음」이다."""
    if level not in RESTORE_LEVELS or required not in RESTORE_LEVELS:
        return False
    return RESTORE_LEVELS.index(level) >= RESTORE_LEVELS.index(required)


@dataclass(frozen=True)
class RestoreCheck:
    status: str  # RUNNING | SUCCEEDED | FAILED
    level: str = "shallow"  # RESTORE_LEVELS 중 하나. 밝히지 않으면 가장 얕은 것으로 읽는다
    reason: str = ""


@dataclass
class ResourceSpec:
    """생성 요청 한 건. 시작 단계 템플릿(provision.py)이 만들고 CloudPort.create가 받는다.
    kind: instance | volume | log_group | role | function | db_instance. tags는 생성과 동시에 붙는다(나중에 붙이지 않는다)."""
    kind: str
    name: str = ""
    tags: dict[str, str] = field(default_factory=dict)
    params: dict[str, Any] = field(default_factory=dict)
