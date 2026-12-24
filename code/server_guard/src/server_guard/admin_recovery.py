"""기관 관리자 변경의 조회 사본. 신원은 별도 검증된 복구 기록에서만 찾는다."""
from dataclasses import dataclass, field
from uuid import UUID


# 감사 원장 필드 계약의 예약 값. 사람 ID의 발급 형식은 초대·로그인 서버가 정한다.
_RESERVED_IDS = frozenset({"service", "all", "global", "system", "external", "unmapped"})


@dataclass(frozen=True)
class AdminCopy:
    event_id: UUID
    subject_org_id: UUID
    team_id: UUID
    generation: int
    operation: str
    actor: str
    actor_org_id: UUID | str


@dataclass(frozen=True)
class InternalAdminCopy(AdminCopy):
    actor_id: UUID | str
    role_session_name: str | None


def _actor_fields(event, org):
    actor = event.get("actor")
    source = event.get("actor_org_id")
    principal = event.get("actor_id")
    if actor not in ("human", "agent", "rule", "llm", "policy", "bot"):
        raise ValueError("invalid actor category")
    if actor != "human":
        if principal != "system" or source != "service":
            raise ValueError("invalid system actor")
    elif type(principal) is not UUID and (
        type(principal) is not str or not principal.strip() or principal.strip() in _RESERVED_IDS
    ):
        raise ValueError("invalid human actor")
    if source == "service":
        return actor, "service"
    if type(source) is not UUID:
        raise ValueError("invalid actor organization")
    return actor, org if source == org else "external"


def project_admin_event(event: dict, org: UUID) -> AdminCopy | None:
    # D-129·D-134. 외부 사건의 주체는 종류와 소속 구분만, 내부는 검증된 주 행위자만 남긴다.
    if event.get("subject_org_id") != org or event.get("result") != "completed":
        return None
    if event.get("operation") not in ("admin_replaced", "admin_recovered"):
        return None
    if any(type(event.get(k)) is not UUID for k in ("event_id", "subject_org_id", "team_id")):
        raise ValueError("invalid reference")
    if type(event.get("generation")) is not int or event["generation"] <= 0:
        raise ValueError("invalid generation")
    actor, source = _actor_fields(event, org)
    fields = (event["event_id"], org, event["team_id"], event["generation"], event["operation"], actor, source)
    if source != org:
        return AdminCopy(*fields)
    session = event.get("role_session_name")
    if session is not None and type(session) is not str:
        raise ValueError("invalid role session")
    return InternalAdminCopy(*fields, event["actor_id"], session)


def reconstruct_admin(rows, org, team, *, verified_generation, resolve_member):
    """첫 세대부터 끊김 없는 사본과 별도 원문 대조가 모두 있어야 한다."""
    if type(verified_generation) is not int or verified_generation <= 0:
        raise ValueError("invalid verified generation")
    last = 0
    seen = set()
    for row in rows:
        if (not isinstance(row, AdminCopy) or type(row.generation) is not int
                or any(type(v) is not UUID for v in (row.event_id, row.subject_org_id, row.team_id))
                or row.operation not in ("admin_replaced", "admin_recovered")
                or row.subject_org_id != org or row.team_id != team or row.generation != last + 1
                or row.event_id in seen):
            raise ValueError("incomplete history")
        seen.add(row.event_id)
        last = row.generation
        latest = row
    if not last or last != verified_generation:
        raise ValueError("stale history")
    member = resolve_member(latest)
    if not member:
        raise ValueError("unverified member")
    return member


def index_admin_events(events, org: UUID, team: UUID) -> tuple[AdminCopy, ...]:
    """같은 사건의 재전달만 허용한다. 원본의 순서를 바꾸거나 세대 충돌을 덮어쓰지 않는다."""
    seen: dict[UUID, AdminCopy] = {}
    for event in events:
        row = project_admin_event(event, org)
        if row is None or row.team_id != team:
            continue
        if row.event_id in seen:
            if seen[row.event_id] != row:
                raise ValueError("conflicting event")
            continue
        if row.generation != len(seen) + 1:
            raise ValueError("incomplete history")
        seen[row.event_id] = row
    return tuple(seen.values())


@dataclass(frozen=True)
class AdminHead:
    """복원 대상 밖의 권한 원본에서 읽은 팀별 최신 사건과 소속 세대."""
    org: UUID
    team: UUID
    generation: int
    event_id: UUID
    membership_version: int


@dataclass(frozen=True)
class AdminTarget:
    """검증된 사건의 복구 대상. 원본의 행위자와 구분하며 기관 사본에 저장하지 않는다."""
    head: AdminHead
    member: str = field(repr=False)
    active: bool


def verify_admin_history(events, org, team, *, read_head, source_ref, resolve_targets):
    """권한 원본과 투영 결과의 대조만 한다. 관리자를 지정하거나 권한을 발급하지 않는다.

    source_ref는 검증된 원본의 불변 참조를 반환한다. resolve_targets는 그 원본에서
    확인한 후보만 반환한다. 호출자는 결과 사용 시에도 같은 세대로 조건부 반영한다.
    """
    def head():
        value = read_head(org, team)
        if (type(value) is not AdminHead or value.org != org or value.team != team
                or type(value.event_id) is not UUID or type(value.generation) is not int
                or type(value.membership_version) is not int or value.membership_version <= 0):
            raise ValueError("invalid authority head")
        return value

    expected = head()
    refs = {}
    projected = []
    for event in events:
        if event.get("team_id") != team or event.get("subject_org_id") != org:
            continue
        row = project_admin_event(event, org)
        if row is None:
            continue
        ref = source_ref(event)
        if type(ref) is not str or not ref.strip() or refs.setdefault(row.event_id, ref) != ref:
            raise ValueError("conflicting source")
        projected.append(event)

    rows = index_admin_events(projected, org, team)

    def unique_target(latest):
        if latest.event_id != expected.event_id:
            raise ValueError("stale event")
        candidates = tuple(resolve_targets(expected, refs[latest.event_id]))
        if len(candidates) != 1:
            raise ValueError("ambiguous target")
        target = candidates[0]
        if (type(target) is not AdminTarget or target.head != expected or target.active is not True
                or type(target.head.generation) is not int or type(target.head.membership_version) is not int
                or type(target.member) is not str or not target.member or target.member != target.member.strip()
                or target.member in _RESERVED_IDS):
            raise ValueError("unverified membership")
        return target

    target = reconstruct_admin(rows, org, team, verified_generation=expected.generation, resolve_member=unique_target)
    if head() != expected:
        raise ValueError("authority changed")
    return target
