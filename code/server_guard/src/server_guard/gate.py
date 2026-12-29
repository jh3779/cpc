"""삭제 게이트 — 기획서 7-2절 판정표(P0). LLM은 관여하지 않고 결정적 코드만 판정한다."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from enum import Enum
from typing import Any, Callable

from .backup import BackupVerifier, DbBackupVerifier
from .backup_lock import backup_lock_hold
from .model import DbInstance, Instance, InstanceProfile, LogGroup, Role, SecurityGroup, Volume, restore_depth_ok
from .permit import Permit, PermitKind, PermitStore
from .port import AccessDenied, AmbiguousResource, CloudError, CloudTimeout, CloudUnavailable, NotFound
from .provider_profile import AWS, ProviderProfile
from .safety_nets import destroyed_volumes, protection_hold, volume_safety_hold
from .stop_proof import backup_after_stop_hold
from .tag_digest import tag_digest


class Verdict(str, Enum):
    DENY = "DENY"
    HOLD = "HOLD"
    ALLOW = "ALLOW"


@dataclass(frozen=True)
class Approval:
    """승인에 묶인 정보(기획서 04절): 요청 ID·자원 ID·조치·승인자·시각·정책 버전."""
    request_id: str
    resource_id: str
    action: str
    approver: str
    issued_at: datetime
    expires_at: datetime
    policy_version: str
    # 승인 내용 지문(S0 3절). 삭제 승인에서는 선택(기본 없음, 기존 삭제 흐름 그대로), **생성 승인(action=provision)에서는 필수**다:
    # 없거나 빈 문자열이면 provision.evaluate_provision이 거부한다(approval_digest_missing).
    plan_digest: str | None = None
    # 서버 삭제 승인을 **받을 때 서버가 멈춰 있었고** 그때의 마지막 기동 시각(D-099 ①②). 멈춰 있지 않았으면 None — 그 승인으로는 서버를 지우지 않는다.
    target_started_at: datetime | None = None
    # 추가 자원 정리 승인(D-101 ②)이 **확인을 받은 때의** 종류·ID·모든 태그 지문. 있으면 지울 때의 지문과 같아야 하고(빈 문자열도 값이다 → 거부), 없으면 검사하지 않는다.
    target_tag_digest: str | None = None


@dataclass(frozen=True)
class Decision:
    verdict: Verdict
    code: str
    reasons: tuple[str, ...] = ()


@dataclass
class Ledger:
    """이미 쓴 승인(재사용 차단)."""
    spent: set[str] = field(default_factory=set)

    def to_dict(self) -> dict[str, Any]:
        return {"spent": sorted(self.spent)}

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Ledger":
        return cls(set(data.get("spent", [])))


def in_scope(res: Any, scope: tuple[str, str], log_group_prefixes: tuple[str, ...] = ()) -> bool:
    """허용 범위. 기본은 태그(env=test). 단 **로그 그룹은 태그가 없는 것이 보통**(Lambda가 자동 생성, 함수가 지워지면 함수 태그도 사라짐)이라
    이름 접두어로도 범위를 정할 수 있다 — 접두어는 로그 그룹에만 적용되고 다른 종류에는 적용되지 않는다."""
    if res.tags.get(scope[0]) == scope[1]:
        return True
    return isinstance(res, LogGroup) and any(res.id.startswith(p) for p in log_group_prefixes if p)


def _deny(code: str) -> Decision:
    return Decision(Verdict.DENY, code, (code,))


def _hold(code: str) -> Decision:
    return Decision(Verdict.HOLD, code, (code,))


def role_users(cloud: Any, role_id: str, profile: ProviderProfile | None = None) -> list[str]:
    """이 역할을 쓰는 곳의 이름(정렬). 어디를 볼지는 클라우드별 묶음(`provider_profile`)이 정한다 — 기본 AWS는 살아 있는 함수와
    인스턴스 프로파일(D-072). 확인할 수 없으면 `CloudError`를 내고 호출자는 **보류**로 다룬다(fail-closed)."""
    return (profile or AWS).identity_users(cloud, role_id)


def _check_stopped_server(cloud: Any, res: Instance, approval: Approval) -> Decision | None:
    """서버는 승인을 받을 때와 지울 때 모두 멈춰 있어야 하고, 그 사이에 켜거나 접속한 적이 없어야 한다(D-099 ①②③). 통과면 None."""
    if res.state != "stopped":
        return _hold("server_not_stopped")
    if res.last_started_at is None:
        return _hold("start_time_unknown")
    if approval.target_started_at is None:                       # 실행 중에 받은 승인은 「지워도 되는 멈춘 서버」를 보고 한 승인이 아니다
        return _deny("not_stopped_at_approval")
    if res.last_started_at != approval.target_started_at:        # 지금 멈춰 있어도 승인 뒤에 한 번 켰다
        return _deny("activity_after_approval")
    try:
        accessed = cloud.access_events(res.id, approval.issued_at)
    except (CloudError, AttributeError):                         # 접속 기록을 읽지 못한 것은 「접속 없음」이 아니다
        return _hold("activity_unknown")
    return _deny("activity_after_approval") if accessed else None


def _check_backup_restore(verifier: Any, ids: list[str], max_backup_age: timedelta, required_depth: str = "content",
                          checked: dict[str, str] | None = None) -> Decision:
    """자원 ID별로 백업 존재·복원 결과·검사 깊이·신선도를 확인한다(기획서 7-2절 10~11행, 깊이는 D-067 ②). Instance(볼륨들)·Volume(자기 자신)·
    DbInstance(자기 자신, RDS 스냅샷)가 같은 판정을 쓴다 — verifier만 다르다(BackupVerifier vs DbBackupVerifier).
    `checked`를 주면 자원 ID별로 **판정에 쓴 스냅샷 ID**를 적는다 — 뒤따르는 검사가 다른 스냅샷을 보지 않게 한다."""
    denies: list[str] = []
    holds: list[str] = []
    for rid in ids:
        st = verifier.status(rid)
        if st is not None and checked is not None:
            checked[rid] = st.snapshot_id
        if st is None:
            denies.append(f"no_backup:{rid}")
        elif st.check is None or st.check.status == "RUNNING":
            holds.append(f"restore_pending:{rid}")
        elif st.check.status == "FAILED":
            denies.append(f"restore_failed:{rid}")
        elif st.check.status != "SUCCEEDED":                      # 모르는 상태 이름은 성공으로 읽지 않는다
            holds.append(f"restore_pending:{rid}")
        else:                                                     # 성공한 검사 — 신선도와 깊이를 둘 다 본다(둘 다 걸리면 둘 다 사유에 남는다)
            if st.age > max_backup_age:
                holds.append(f"backup_stale:{rid}")
            if not restore_depth_ok(st.check.level, required_depth):
                holds.append(f"restore_depth_insufficient:{rid}")
    if denies:
        return Decision(Verdict.DENY, denies[0].split(":")[0], tuple(denies + holds))
    if holds:
        return Decision(Verdict.HOLD, holds[0].split(":")[0], tuple(holds))
    return Decision(Verdict.ALLOW, "ok", ("ok",))


def evaluate_delete(
    *, cloud: Any, verifier: BackupVerifier, ledger: Ledger, approval: Approval | None,
    resource_id: str, action: str, now: datetime, policy_version: str,
    approvers: frozenset[str], max_backup_age: timedelta, scope: tuple[str, str] = ("env", "test"),
    scope_prefixes: tuple[str, ...] = (), db_verifier: DbBackupVerifier | None = None,
    profile: ProviderProfile = AWS, required_depth: str = "content", ownership: Any = None,
) -> Decision:
    # 1~7. 승인 자체의 유효성
    if approval is None:
        return _deny("no_approval")
    if approval.request_id in ledger.spent:
        return _deny("approval_reused")
    if approval.approver not in approvers:
        return _deny("unauthorized_approver")
    if approval.resource_id != resource_id:
        return _deny("resource_mismatch")
    if approval.action != action:
        return _deny("action_mismatch")
    if approval.policy_version != policy_version:
        return _deny("policy_version_changed")
    if now >= approval.expires_at:
        return _deny("approval_expired")

    # 8~9. 대상 조회와 허용 범위
    try:
        res = cloud.get(resource_id)
    except NotFound:
        return _deny("target_missing")
    except AmbiguousResource:
        return _hold("resource_ambiguous")              # 같은 ID가 둘 이상의 종류에 걸쳐 있어 어느 자원인지 모른다 — 추측하지 않고 보류
    except (CloudTimeout, CloudUnavailable, AccessDenied):
        return _hold("collection_failed")
    if not in_scope(res, scope, scope_prefixes): return _deny("out_of_scope")
    if approval.target_tag_digest is not None and tag_digest(res) != approval.target_tag_digest:
        return _deny("tags_changed_after_approval")     # 확인·승인을 받은 뒤 태그가 하나라도 바뀌었다(D-101 ②)
    if res.tags.get("keep") == "true": return _deny("kept_by_owner")   # 후보를 만든 뒤 소유자가 보존 표시를 붙였다 — 실행 직전에 다시 본다(#374)
    # 종류별 사전 조건
    if ownership is not None and (owner_decision := ownership(res)) is not None: return owner_decision   # 소유자 대조(WBS 3.3) — 선택, 넘기지 않으면 검사하지 않는다. 정책이 읽기 실패를 보류로 닫는다
    if isinstance(res, LogGroup):
        return _hold("log_data_needs_decision") if res.stored_bytes > 0 else Decision(Verdict.ALLOW, "ok", ("ok",))
    if isinstance(res, Role):
        # 다른 함수가 쓰는 역할을 지우면 그 함수가 실행 권한을 잃는다(승인·범위만으로는 알 수 없다) → 사용 중이거나 확인할 수 없으면 보류(D1)
        try:
            users = role_users(cloud, res.id) if profile is AWS else role_users(cloud, res.id, profile)   # 기본은 AWS(변조 시험이 role_users를 갈아 끼울 수 있게 두 인자로 부른다)
        except Exception:                                              # noqa: BLE001 — 사용처를 확인하지 못한 **모든** 이유(분류된 클라우드 오류든 예상 밖 예외든)는 보류다. 예외로 중단하지 않는다
            return _hold("role_usage_unknown")
        if users:
            return Decision(Verdict.HOLD, "role_in_use", tuple(f"role_in_use:{u}" for u in users))
        if (code := profile.role_hold(cloud, res)) is not None:        # 사용처가 없어도 신뢰 정책의 주체가 EC2·Lambda 서비스 하나뿐이어야 한다(D-101 ④)
            return _hold(code)
        return Decision(Verdict.ALLOW, "ok", ("ok",))
    if isinstance(res, SecurityGroup):
        # 서버나 다른 그룹의 규칙이 아직 쓰는 보안 그룹을 지우면 그쪽 연결·접속이 끊긴다(AWS도 `DependencyViolation`으로 거부하지만 규칙 참조는 비어 있다고 믿기 어렵다) —
        # 쓰는 곳이 있거나 확인하지 못하면 보류한다(D-101 ④, fail-closed). 확인하지 못한 **모든** 이유(분류된 오류·예상 밖 예외·조회 방법 없음)는 보류다.
        try:
            users = cloud.security_group_users(res.id)
        except Exception:                                              # noqa: BLE001
            return _hold("security_group_usage_unknown")
        if users:
            return Decision(Verdict.HOLD, "security_group_in_use", tuple(f"security_group_in_use:{u}" for u in users))
        return Decision(Verdict.ALLOW, "ok", ("ok",))
    if isinstance(res, InstanceProfile):
        # 서버에 붙은 프로파일을 지우면 그 서버가 역할 권한(예: 원격 접속)을 잃는다 — 붙은 서버가 있거나 서버 목록을 읽지 못하거나 다른 리전의 서버를 배제하지 못하면 보류한다(D-101 ④, fail-closed).
        # 서버 목록은 기존 읽기(`list_inventory(["instance"])`)로 읽어 새 권한이 필요 없고, 종료된 서버는 목록에 없다. 읽지 못한 **모든** 이유는 보류다.
        try:
            users = sorted(f"server:{i.id}" for i in cloud.list_inventory(["instance"]) if isinstance(i, Instance) and i.instance_profile == res.id)
        except Exception:                                              # noqa: BLE001
            return _hold("instance_profile_usage_unknown")
        if users:
            return Decision(Verdict.HOLD, "instance_profile_in_use", tuple(f"instance_profile_in_use:{u}" for u in users))
        if getattr(cloud, "instance_scope_is_complete", False) is not True:   # 프로파일은 계정 전체의 것인데 서버 목록은 어댑터 리전 하나만 읽는다 — 다른 리전 서버를 배제하지 못하면 보류(#307 자동 리뷰)
            return _hold("instance_profile_region_unverified")
        return Decision(Verdict.ALLOW, "ok", ("ok",))
    if isinstance(res, Instance):
        if (code := protection_hold(res, "delete", cloud)) is not None:    # 종료 보호를 켠(또는 읽지 못한) 서버는 다른 조건보다 먼저 보존한다(D-099 3번)
            return _hold(code)
        if res.last_activity_at is None:
            # 활동 시각을 모르는 것은 「활동 없음」이 아니다 — 멈춰 있다고 확인되지 않은 서버는 보류한다(D-097). 멈춘 서버는 AWS·GCP 어댑터가
            # 활동 시각을 비워 두므로 여기서 막지 않고, 아래의 기동 시각·접속 기록·멈춘 뒤의 백업 조건(D-099)과 승인 조건으로 판정한다.
            if res.state != "stopped":
                return _hold("activity_unknown")
        elif res.last_activity_at > approval.issued_at:
            return _deny("activity_after_approval")
        blocked = _check_stopped_server(cloud, res, approval)
        if blocked is not None:
            return blocked
        if not res.volume_ids:                                   # 백업할 대상이 하나도 보이지 않으면 아래 검사가 돌지 않는다 — 통과가 아니라 백업 없음
            return _deny("no_backup")
        ids, backup_verifier = list(res.volume_ids), verifier
    elif isinstance(res, Volume):
        if profile.volume_safety_nets and (res.attached_to is not None or res.state != "available"):
            return _hold("volume_not_available")
        ids, backup_verifier = [res.id], verifier
    elif isinstance(res, DbInstance):
        if (code := protection_hold(res, "delete")) is not None:    # DB 삭제 보호(D-099 3번)
            return _hold(code)
        if db_verifier is None:   # 호출자가 db_verifier를 안 넘기면 (볼륨 기반 정리 흐름 등) 여전히 거부한다
            return _deny("kind_not_supported")
        ids, backup_verifier = [res.id], db_verifier
    else:
        return _deny("kind_not_supported")

    # 10~11. 백업·복원 검증·신선도
    checked: dict[str, str] = {}
    try:
        decision = _check_backup_restore(backup_verifier, ids, max_backup_age, required_depth, checked)
    except (CloudTimeout, CloudUnavailable, AccessDenied):
        return _hold("collection_failed")
    if decision.verdict is Verdict.ALLOW and isinstance(res, Instance):
        code = backup_after_stop_hold(cloud, res, checked)       # 서버의 백업은 멈춘 뒤에 뜬 것이어야 한다(D-099 ④)
        if code is not None:
            return _hold(code)
    if decision.verdict is Verdict.ALLOW and profile.volume_safety_nets and isinstance(res, (Instance, Volume)):
        code = volume_safety_hold(cloud, res, checked)           # 사라지는 볼륨은 Recycle Bin이 보관하고, 백업 뒤에 붙임·뗌이 없어야 한다(D-099 ⑤)
        if code is not None:
            return _hold(code)
    if decision.verdict is Verdict.ALLOW and profile.backup_lock and isinstance(res, (Instance, Volume)):
        try:
            going = {v.id: checked[v.id] for v in destroyed_volumes(cloud, res)}    # 서버를 지워도 남는 볼륨의 백업은 잠그지 않아도 된다
        except Exception:                                        # noqa: BLE001 — 어느 볼륨이 사라지는지 모르면 보류다
            return _hold("backup_lock_unknown")
        code = backup_lock_hold(cloud, going, now)               # 위에서 확인한 바로 그 백업이 7일 이상 더 잠겨 있어야 한다(D-149 ①)
        if code is not None:
            return _hold(code)
    return decision


def delete_permit(approval: Approval, requester: str | None, issued_at: datetime) -> Permit:
    """승인 시각과 허가 발급 시각은 다르다. 재시도 때도 최초 승인의 근거를 바꿀 수 없다."""
    return Permit(
        permit_id=approval.request_id, kind=PermitKind.GATE_PASS, resource_ids=(approval.resource_id,),
        action=approval.action, request_id=approval.request_id, requester=requester, approver=approval.approver,
        policy_version=approval.policy_version, issued_at=issued_at, expires_at=approval.expires_at,
        bound={"approved_at": approval.issued_at.isoformat(), "plan_digest": approval.plan_digest,
               "target_started_at": approval.target_started_at.isoformat() if approval.target_started_at else None,
               "target_tag_digest": approval.target_tag_digest},
    )


def decide_delete(*, store: PermitStore, requester: str | None = None,
                  evaluate: Callable[..., Decision] = evaluate_delete, **gate: Any) -> tuple[Decision, Permit | None]:
    """⑤ 게이트 통과 표만 발급한다. 같은 승인으로 다시 시도해도 만료 시각은 연장하지 않는다."""
    decision = evaluate(**gate)
    if decision.verdict is not Verdict.ALLOW:
        return decision, None
    approval = gate["approval"]
    if approval.action != "delete":
        return _deny("action_mismatch"), None
    if gate["now"] < approval.issued_at:
        return _deny("approval_not_yet_valid"), None
    issued = store.issue_or_get(delete_permit(approval, requester, gate["now"]))
    if not issued.ok:
        return Decision(Verdict.DENY, "approval_reused", ("approval_claimed",)), None
    return decision, issued.record.permit
