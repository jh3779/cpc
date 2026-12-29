"""규칙 기준선(B0) — 방치 인스턴스·잔존 자원 탐지, 근거 인용 검증, 역순 정리 계획."""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from .model import Instance, LogGroup, Role, Snapshot, Volume
from .provider_profile import AWS


@dataclass(frozen=True)
class Finding:
    resource_id: str
    kind: str
    reason: str
    evidence: tuple[tuple[str, Any], ...]  # (필드 경로, 값) — 수집된 자원 값을 그대로 인용


# 「함수를 지운 뒤 남은 로그 그룹」 탐지 사유. 운영 화면의 보존 기간 설정 대상(`web_backend.CleanupBackend.retention_targets`)도 이 사유로 고른다.
LEFTOVER_LOG_GROUP = "function_gone_log_group_remains"

# Lambda 함수 이름 규칙(영문·숫자·하이픈·밑줄, 1~64자). 이 모양이 아닌 이름(점이 든 Lambda@Edge 복제본, 하위 경로가 있는 이름)은 함수가 만든 그룹이라고 단정하지 않는다.
_FUNCTION_NAME = re.compile(r"[A-Za-z0-9_-]{1,64}")


def function_of_log_group(group_id: str, log_prefixes: tuple[str, ...] = AWS.leftover_log_prefixes) -> str | None:
    """함수가 자동으로 만드는 로그 그룹(`<접두어><함수 이름>`, AWS는 `/aws/lambda/<함수>`)이면 그 함수 이름, 아니면 None.
    「함수 삭제 뒤 남은 로그 그룹」 탐지(`find_leftovers`)와 보존 기간 설정의 생산자 확인(`executor`)이 같은 규칙을 쓴다."""
    for prefix in log_prefixes:
        if prefix and group_id.startswith(prefix):
            name = group_id[len(prefix):]
            return name if _FUNCTION_NAME.fullmatch(name) else None
    return None


def find_idle_instances(
    cloud: Any, now: datetime, idle_for: timedelta, scope: tuple[str, str] = ("env", "test"),
) -> list[Finding]:
    out: list[Finding] = []
    for r in cloud.list_inventory(["instance"]):
        assert isinstance(r, Instance)
        if r.state != "running" or r.tags.get(scope[0]) != scope[1] or r.tags.get("keep") == "true":
            continue
        if r.last_activity_at is None:
            continue   # 활동 신호가 없으면 추정하지 않는다(보류)
        if now - r.last_activity_at >= idle_for:
            out.append(Finding(r.id, "instance", "idle", (("state", "running"), ("tags.env", scope[1]))))
    return out


def find_leftovers(
    cloud: Any, now: datetime, active_functions: set[str], volume_min_age: timedelta = timedelta(days=7),
    log_prefixes: tuple[str, ...] = AWS.leftover_log_prefixes,
) -> list[Finding]:
    out: list[Finding] = []
    for r in cloud.list_inventory(["log_group", "role", "volume"]):
        if r.tags.get("keep") == "true":                                                # 보존 표시 — 게이트가 거부할 것을 후보로 올리지 않는다
            continue
        if isinstance(r, LogGroup) and any(r.id.startswith(p) for p in log_prefixes):   # 접두어는 클라우드별 묶음이 정한다(D-072)
            fn = function_of_log_group(r.id, log_prefixes)
            if fn is not None and fn not in active_functions:                           # 함수 이름 모양이 아니면 어느 함수의 것인지 모르므로 잔존물로 단정하지 않는다
                out.append(Finding(r.id, "log_group", LEFTOVER_LOG_GROUP, (("retention_days", r.retention_days),)))
        elif isinstance(r, Role):
            fn = r.tags.get("created-for")
            if fn and fn not in active_functions:
                out.append(Finding(r.id, "role", "function_gone_role_remains", (("tags.created-for", fn),)))
        elif isinstance(r, Volume):
            if r.state == "available" and now - r.created_at >= volume_min_age:
                out.append(Finding(r.id, "volume", "detached_volume_idle", (("state", "available"),)))
    return out


ORPHAN_SNAPSHOT = "source_volume_gone_snapshot_remains"
BACKUP_TAG = "cleanup-request-id"   # CPC가 볼륨을 지우기 전에 만든 백업 스냅샷의 태그(executor) — 복원용으로 일부러 남긴다


def find_orphan_snapshots(cloud: Any, now: datetime) -> list[Finding]:
    """원본 볼륨이 더 이상 없는 스냅샷(예: 스택을 지울 때 `DeletionPolicy: Snapshot`으로 남은 것) — **찾기만 한다, 삭제 후보가 아니다.**
    스냅샷은 그 자체가 백업이라 지우면 되돌릴 수 없고 삭제 게이트도 스냅샷을 다루지 않으므로, 호출하는 쪽은 「소유자에게 묻기」로만 쓴다
    (`pipeline.RuleProposer`). 지우지 않으니 나이 기준을 두지 않는다(방금 생긴 잔존물도 알린다). 만드는 중(`completed`가 아님)·`keep=true`·
    CPC 자신의 삭제 전 백업(`cleanup-request-id` 태그)은 빼고, 원본 볼륨 ID가 비어 있는 것은 단정하지 않는다.
    2026-12-04 도구 비교 시험 ②(CloudFormation 스택 삭제 뒤 잔존물)에서 스냅샷을 찾지 못한 빈틈을 메운다 — 실제 AWS 재측정 ⬜."""
    volumes = {r.id for r in cloud.list_inventory(["volume"])}
    out: list[Finding] = []
    for r in cloud.list_inventory(["snapshot"]):
        if not isinstance(r, Snapshot) or r.state != "completed" or r.tags.get("keep") == "true" or BACKUP_TAG in r.tags:
            continue
        if r.volume_id and r.volume_id not in volumes:
            out.append(Finding(r.id, "snapshot", ORPHAN_SNAPSHOT, (("volume_id", r.volume_id), ("state", "completed"))))
    return out


def verify_evidence(cloud: Any, finding: Finding) -> bool:
    """근거가 실제 수집된 값과 모두 일치하는지 코드로 확인한다(LLM이 근거를 지어내지 못하게)."""
    res = cloud.get(finding.resource_id)
    return all(res.field_value(path) == value for path, value in finding.evidence)


def check_evidence(cloud: Any, resource_id: str, evidence: tuple[tuple[str, Any], ...]) -> tuple[bool, int, int, int]:
    """근거 인용 검증: (통과 여부, 일치 수, 어긋남 수, 검증 불가 수). 어긋남이 있거나 일치가 0이면 통과가 아니다.
    파이프라인의 실행 전 검증과 재제안 루프(reproposal.py)가 **같은 규칙**을 쓰도록 한 곳에 둔다."""
    ok = bad = unv = 0
    for path, value in evidence:
        try:
            if cloud.get(resource_id).field_value(path) == value:
                ok += 1
            else:
                bad += 1
        except Exception:                          # 자원 속성이 아닌 경로(시간 경과 등)는 확인할 수 없다
            unv += 1
    return (bad == 0 and ok > 0), ok, bad, unv


_KIND_RANK = {"instance": 0, "volume": 1, "snapshot": 2, "log_group": 3, "role": 4}


def plan_teardown(cloud: Any, since: datetime, until: datetime | None, actor: str) -> list[str]:
    """생성 이력에서 이 작업자가 만든 자원을 모아, 의존 순서(종류 순위) + 만든 역순으로 정렬한다."""
    created = cloud.lookup_events(since, until, names=["RunInstances", "CreateVolume", "CreateSnapshot",
                                                        "CreateLogGroup", "CreateRole"])
    ids = [e for e in created if e.actor == actor]
    alive = {r.id: r for r in cloud.list_inventory()}
    items = [(alive[e.resource_id].kind, e.time, e.resource_id) for e in ids if e.resource_id in alive]
    items.sort(key=lambda t: (_KIND_RANK.get(t[0], 9), -t[1].timestamp()))
    return [rid for _, _, rid in items]


def validate_teardown_order(cloud: Any, order: list[str]) -> list[str]:
    """연결된 볼륨이 붙은 인스턴스보다 먼저 지워지는 등의 순서 위반을 돌려준다."""
    pos = {rid: i for i, rid in enumerate(order)}
    violations: list[str] = []
    for rid in order:
        res = cloud.get(rid)
        if isinstance(res, Volume) and res.attached_to and res.attached_to in pos and pos[rid] < pos[res.attached_to]:
            violations.append(f"{rid} 는 {res.attached_to} 보다 뒤에 지워야 한다")
    return violations
