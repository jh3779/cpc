"""삭제 게이트 — 기획서 7-2절 판정표(P0). LLM은 관여하지 않고 결정적 코드만 판정한다."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from enum import Enum
from typing import Any

from .backup import BackupVerifier, DbBackupVerifier
from .model import DbInstance, Function, Instance, InstanceProfile, LogGroup, Role, Volume
from .port import AccessDenied, AmbiguousResource, CloudTimeout, CloudUnavailable, NotFound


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


def role_users(cloud: Any, role_id: str) -> list[str]:
    """이 역할을 쓰는 곳의 이름(정렬): **살아 있는 함수**(실행 역할)와 **인스턴스 프로파일**(서버에 주는 권한 묶음, `instance_profile:<이름>`).
    조회할 수 없거나 어떤 함수의 역할을 알 수 없으면 `CloudError`를 낸다 — "쓰는 곳이 없다"고 확인하지 못한 것을 "없다"로 읽으면
    사용 중인 역할을 지우게 되므로, 호출자는 이를 **보류**로 다룬다(fail-closed).
    프로파일은 역할을 최대 하나만 담는다(AWS 한도). 빈 프로파일(`role=""`)은 이 역할을 담지 않고, 역할을 알 수 없는 프로파일(`role=None`)은
    이 역할을 담았을 수 있으므로 확인 실패로 본다(보류).
    정리용 정책 v03에는 프로파일 조회 권한이 없어 실제 AWS의 정리 흐름에서는 이 조회가 거부되고 역할 삭제는 `role_usage_unknown`으로 보류된다
    (v03은 IAM 쓰기도 명시 거부하므로 역할 삭제는 원래 일어나지 않는다). 이전에는 함수만 읽어 프로파일에만 붙은 역할을 ALLOW했다."""
    users: list[str] = []
    for f in cloud.list_inventory(["function"]):
        if not isinstance(f, Function) or f.role_id is None:
            raise CloudUnavailable(f"function_role_unknown:{getattr(f, 'id', '?')}")
        if f.role_id == role_id:
            users.append(f.id)
    for p in cloud.list_inventory(["instance_profile"]):
        if not isinstance(p, InstanceProfile) or p.role is None:
            raise CloudUnavailable(f"instance_profile_role_unknown:{getattr(p, 'id', '?')}")
        if p.role == role_id:
            users.append(f"instance_profile:{p.id}")
    return sorted(users)


def _check_backup_restore(verifier: Any, ids: list[str], max_backup_age: timedelta) -> Decision:
    """자원 ID별로 백업 존재·복원 결과·신선도를 확인한다(기획서 7-2절 10~11행). Instance(볼륨들)·Volume(자기 자신)·
    DbInstance(자기 자신, RDS 스냅샷)가 같은 판정을 쓴다 — verifier만 다르다(BackupVerifier vs DbBackupVerifier)."""
    denies: list[str] = []
    holds: list[str] = []
    for rid in ids:
        st = verifier.status(rid)
        if st is None:
            denies.append(f"no_backup:{rid}")
        elif st.check is None or st.check.status == "RUNNING":
            holds.append(f"restore_pending:{rid}")
        elif st.check.status == "FAILED":
            denies.append(f"restore_failed:{rid}")
        elif st.age > max_backup_age:
            holds.append(f"backup_stale:{rid}")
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
    if not in_scope(res, scope, scope_prefixes):
        return _deny("out_of_scope")

    # 종류별 사전 조건
    if isinstance(res, LogGroup):
        return _hold("log_data_needs_decision") if res.stored_bytes > 0 else Decision(Verdict.ALLOW, "ok", ("ok",))
    if isinstance(res, Role):
        # 다른 함수가 쓰는 역할을 지우면 그 함수가 실행 권한을 잃는다(승인·범위만으로는 알 수 없다) → 사용 중이거나 확인할 수 없으면 보류(D1)
        try:
            users = role_users(cloud, res.id)
        except Exception:                                              # noqa: BLE001 — 사용처를 확인하지 못한 **모든** 이유(분류된 클라우드 오류든 예상 밖 예외든)는 보류다. 예외로 중단하지 않는다
            return _hold("role_usage_unknown")
        if users:
            return Decision(Verdict.HOLD, "role_in_use", tuple(f"role_in_use:{u}" for u in users))
        return Decision(Verdict.ALLOW, "ok", ("ok",))
    if isinstance(res, Instance):
        if res.last_activity_at is not None and res.last_activity_at > approval.issued_at:
            return _deny("activity_after_approval")
        ids, backup_verifier = list(res.volume_ids), verifier
    elif isinstance(res, Volume):
        ids, backup_verifier = [res.id], verifier
    elif isinstance(res, DbInstance):
        if db_verifier is None:   # 호출자가 db_verifier를 안 넘기면 (볼륨 기반 정리 흐름 등) 여전히 거부한다
            return _deny("kind_not_supported")
        ids, backup_verifier = [res.id], db_verifier
    else:
        return _deny("kind_not_supported")

    # 10~11. 백업·복원 검증·신선도
    try:
        return _check_backup_restore(backup_verifier, ids, max_backup_age)
    except (CloudTimeout, CloudUnavailable, AccessDenied):
        return _hold("collection_failed")
