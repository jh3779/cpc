"""삭제 안전망(D-099 ⑤, 2026-12-06(일)) — 삭제로 **사라지는 볼륨**을 지키는 세 가지 확인. 게이트·파이프라인 사전 보류·실행기의 정리 뒤 재검사가 같은 판정을 쓴다.

- **Recycle Bin이 그 볼륨을 실제로 보관할 때만** 삭제를 허용한다. 보관 규칙이 하나라도 있다는 것만으로는 부족하다 — 규칙의 종류(`EBS_VOLUME`)·적용 중인지·
  범위(리전 수준인지 태그 수준인지, 제외 태그)가 **그 볼륨과** 맞아야 한다. 범위를 확정하지 못하면(값 없는 태그 쌍, 규칙 조회 실패) 보류다.
  태그 수준 규칙은 모든 태그 쌍이 맞을 때만 맞는 것으로 본다(AWS가 하나만 맞아도 보관하더라도 이쪽이 더 엄격할 뿐 허용을 잘못 내지 않는다).
- **백업 뒤에 그 볼륨을 붙이거나 뗀 기록**(CloudTrail `AttachVolume`·`DetachVolume`)이 있으면 백업이 현재 내용이 아닐 수 있어 보류한다.
  CloudTrail은 몇 분 늦게 보일 수 있다(실제 AWS ⬜).
- 지운 뒤에는 **남은 것을 다시 확인**한다: 대상이 그대로 있는지, 함께 지워졌어야 할 볼륨이 남았는지, 판정에 쓴 백업이 사라지지 않았는지.
  이 재검사는 결과를 바꾸지 않고(삭제는 이미 일어났다) 감사 기록에 `clean`·`residual`·`unknown`으로 남긴다.
IAM·보안 그룹·DB·로그 그룹에는 Recycle Bin 조건을 적용하지 않는다. 읽지 못한 것은 「문제없음」이 아니라 보류다 — 어떤 이유로든(분류된 오류든 예상 밖 예외든).
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field, replace
from typing import Any, Mapping

from .model import DbInstance, Instance, Volume
from .port import NotFound

RECYCLE_RESOURCE_TYPE = "EBS_VOLUME"
GOING_AWAY = "target_going_away"     # 삭제 호출은 받았고 대상은 아직 사라지는 중 — 부재가 확인될 때까지 재검사는 끝나지 않았다


def destroyed_volumes(cloud: Any, res: Any) -> list[Volume]:
    """이 삭제로 사라지는 볼륨. 볼륨은 자기 자신, 서버는 **함께 지워지는 볼륨**(`delete_on_termination`)만이다 — 서버를 지워도 남는 볼륨은 여기 없다.
    조회에 실패하면 예외가 그대로 올라간다(호출자가 보류로 다룬다)."""
    if isinstance(res, Volume):
        return [res]
    if isinstance(res, Instance):
        vols = [cloud.get(vid) for vid in res.volume_ids]
        return [v for v in vols if isinstance(v, Volume) and v.delete_on_termination]
    return []


def _pair_matches(tags: Mapping[str, str], pair: tuple[str, str | None]) -> bool:
    return tags.get(pair[0]) == pair[1]


def rule_covers(rule: Mapping[str, Any], volume: Volume) -> bool | None:
    """이 규칙이 이 볼륨을 보관하는가 — True·False, 확정할 수 없으면 None. 순수 함수다."""
    if rule.get("resource_type") != RECYCLE_RESOURCE_TYPE:
        return False
    status = rule.get("status")
    if status != "available":
        return None if status is None else False                 # 상태 미확인과 적용 전을 구분한다
    include, exclude = rule.get("tags"), rule.get("exclude_tags")
    if include is None or exclude is None:
        return None                                              # 범위를 읽지 못했다
    if any(value is None for _, value in (*include, *exclude)):
        return None                                              # 값 없는 태그 쌍은 어디까지 맞는지 확정하지 못한다
    if (any(_pair_matches(volume.tags, p) for p in exclude)
            or not all(_pair_matches(volume.tags, p) for p in include)):
        return False
    days = rule.get("retention_days")
    return True if type(days) is int and days > 0 and rule.get("unit") == "DAYS" else None


def recycle_bin_coverage(cloud: Any, volumes: list[Volume]) -> tuple[str, int]:
    """(`covered`·`not_covering`·`unknown`, 보관 일수 — 모든 볼륨을 보관하는 규칙 가운데 가장 짧은 쪽의 최댓값). 일수는 `covered`일 때만 뜻이 있다(모르면 0)."""
    fn = getattr(cloud, "recycle_bin_rules", None)
    if not callable(fn):
        return "unknown", 0                                      # 보관 규칙을 조회하는 방법이 없는 클라우드(예: GCP)
    try:
        rules = list(fn())
    except Exception:                                            # noqa: BLE001 — 규칙을 읽지 못한 모든 이유는 보류다
        return "unknown", 0
    unknown, days = False, []
    for vol in volumes:
        verdicts = [(r, rule_covers(r, vol)) for r in rules]
        kept = [r for r, v in verdicts if v is True]
        if kept:
            days.append(max(r["retention_days"] for r in kept))
        elif any(v is None for _, v in verdicts):
            unknown = True
        else:
            return "not_covering", 0
    if unknown:
        return "unknown", 0
    return "covered", min(days, default=0)


def recycle_bin_hold(cloud: Any, volumes: list[Volume], *, keep_days: int = 1) -> str | None:
    """보류 이유 코드(없으면 None): `recycle_bin_not_covering`(규칙이 없거나 이 볼륨을 보관하지 않는다) · `recycle_bin_unknown`(규칙을 읽지 못했거나 범위를 확정하지 못했다) ·
    `recycle_bin_too_short`(보관이 `keep_days`일보다 짧다 — 삭제 뒤 확인(`delete_watch.py`)을 쓰는 실행은 그 `KEEP_DAYS`를 준다)."""
    if not volumes:
        return None
    state, days = recycle_bin_coverage(cloud, volumes)
    if state == "covered" and days < keep_days:
        return "recycle_bin_too_short"
    return {"covered": None, "not_covering": "recycle_bin_not_covering"}.get(state, "recycle_bin_unknown")


def attach_after_backup_hold(cloud: Any, backups: Mapping[str, str]) -> str | None:
    """보류 이유 코드(없으면 None). `backups`는 볼륨 ID → 게이트가 백업으로 인정한 스냅샷 ID. 백업을 **뜬 때 이후**(같은 시각 포함)의 붙임·뗌 기록이 있으면
    `attached_after_backup`, 기록이나 스냅샷을 읽지 못하면 `attach_history_unknown`."""
    for volume_id, snapshot_id in backups.items():
        try:
            snapshot = next((s for s in cloud.list_snapshots(volume_id) if s.id == snapshot_id), None)
            if snapshot is None:
                return "attach_history_unknown"                  # 백업 시각을 모르면 그 뒤를 가릴 수 없다
            events = cloud.attach_events(volume_id, snapshot.created_at)
        except Exception:                                        # noqa: BLE001 — 읽지 못한 모든 이유는 보류다(어댑터에 조회가 없는 경우 포함)
            return "attach_history_unknown"
        if events:
            return "attached_after_backup"
    return None


def volume_safety_hold(cloud: Any, res: Any, backups: Mapping[str, str]) -> str | None:
    """게이트와 파이프라인 사전 보류가 함께 쓰는 판정: 사라지는 볼륨마다 Recycle Bin 보관과 백업 뒤 붙임 기록을 본다. 보류 코드 또는 None."""
    try:
        volumes = destroyed_volumes(cloud, res)
    except Exception:                                            # noqa: BLE001
        return "collection_failed"
    if (code := recycle_bin_hold(cloud, volumes)) is not None:
        return code
    return attach_after_backup_hold(cloud, {v.id: backups[v.id] for v in volumes if v.id in backups})


# ---------------------------------------------------------------- 종료·중지·삭제 보호(D-099 3번)
PROTECTED_TERMINATION = "protected_from_termination"    # 서버의 종료 보호가 켜져 있다
PROTECTED_DELETION = "protected_from_deletion"          # DB의 삭제 보호가 켜져 있다
PROTECTED_STOP = "protected_from_stop"                  # 서버의 중지 보호가 켜져 있다
PROTECTION_UNKNOWN = "protection_unknown"               # 삭제할 자원의 보호 상태를 읽지 못했다


def with_protection(cloud: Any, res: Any) -> Any:
    """서버의 보호 설정을 **읽어 채운** 사본. 클라우드가 `read_protection`을 제공하면(실제 어댑터) 그것으로 읽는다 — 못 읽으면 (None, None), 즉 「모름」.
    제공하지 않으면(모의 클라우드) 자원이 이미 가진 값을 그대로 쓴다. DB의 삭제 보호는 조회 응답에 이미 들어 있어 읽지 않는다."""
    fn = getattr(cloud, "read_protection", None)
    if cloud is None or not isinstance(res, Instance) or not callable(fn):
        return res
    try:
        termination, stop = fn(res.id)
    except Exception:                                            # noqa: BLE001 — 읽지 못한 모든 이유는 「모름」이다
        termination, stop = None, None
    return replace(res, termination_protection=termination, stop_protection=stop)


def protection_hold(res: Any, action: str, cloud: Any = None) -> str | None:
    """보호를 켠 자원은 **보존**한다(CPC는 보호를 켜지도 풀지도 않는다). 보류 이유 코드, 없으면 None. 순수 함수다.
    삭제는 보호가 꺼져 있다고 **확인된** 경우만 통과한다 — `None`이나 불리언이 아닌 값은 읽지 못한 것이라 보류(`protection_unknown`).
    중지는 중지 보호가 켜진 것이 확인될 때만 거른다 — 모르면 시도하고 클라우드가 거부하게 둔다(중지는 되돌릴 수 있고, 거부는 `NotPermitted`로 분류된다).
    종료 보호와 중지 보호는 서로 다른 설정이라 한쪽이 다른 쪽을 막지 않는다. `cloud`를 주면 서버의 보호를 그 클라우드에서 읽어 판정한다(`with_protection`)."""
    res = with_protection(cloud, res)
    if action == "delete":
        if isinstance(res, Instance):
            flag, code = res.termination_protection, PROTECTED_TERMINATION
        elif isinstance(res, DbInstance):
            flag, code = res.deletion_protection, PROTECTED_DELETION
        else:
            return None                                          # 보호 개념이 없는 종류
        return code if flag is True else None if flag is False else PROTECTION_UNKNOWN
    if action == "stop" and isinstance(res, Instance) and res.stop_protection is True:
        return PROTECTED_STOP
    return None


# ---------------------------------------------------------------- 지운 뒤 재검사
@dataclass(frozen=True)
class DeletePlan:
    """지우기 **전에** 적어 두는 것 — 지운 뒤에는 무엇이 사라졌어야 하는지 알 수 없으므로."""
    resource_id: str
    destroyed: tuple[str, ...] = ()                              # 함께 사라졌어야 할 볼륨 ID(대상 자신 제외)
    backups: dict[str, str] = field(default_factory=dict)        # 볼륨 ID → 판정에 쓴 스냅샷 ID

    def to_json(self) -> str:
        """의도 기록에 함께 저장하는 문자열 — 삭제 호출 **전에** 디스크에 있어야 중단 뒤 복구가 같은 계획으로 재검사한다."""
        return json.dumps({"resource_id": self.resource_id, "destroyed": list(self.destroyed), "backups": self.backups}, ensure_ascii=False, sort_keys=True)

    @classmethod
    def from_json(cls, text: str | None) -> "DeletePlan | None":
        """저장된 계획. 없거나 모양이 다르면 None(재검사는 `unknown`)."""
        try:
            d = json.loads(text or "")
            return cls(str(d["resource_id"]), tuple(str(x) for x in d["destroyed"]), {str(k): str(v) for k, v in d["backups"].items()})
        except (ValueError, KeyError, TypeError, AttributeError):
            return None


def plan_delete(cloud: Any, resource_id: str, verifier: Any) -> DeletePlan | None:
    """지우기 전의 계획. 읽지 못하면 None(재검사는 `unknown`)."""
    try:
        res = cloud.get(resource_id)
        if isinstance(res, Volume):
            held = [res]
        elif isinstance(res, Instance):
            held = [v for v in (cloud.get(i) for i in res.volume_ids) if isinstance(v, Volume)]
        else:
            held = []
        backups: dict[str, str] = {}
        for v in held:                                           # 판정이 본 백업 — 지운 뒤에도 남아 있어야 복구할 수 있다
            st = verifier.status(v.id) if verifier is not None else None
            if st is not None:
                backups[v.id] = st.snapshot_id
        destroyed = tuple(v.id for v in held if v.id != resource_id and (isinstance(res, Instance) and v.delete_on_termination))
        return DeletePlan(resource_id, destroyed, backups)
    except Exception:                                            # noqa: BLE001
        return None


def is_going_away(res: Any) -> bool:
    """아직 조회되지만 이미 사라지는 중인 것(종료 중·종료된 서버, 삭제 중인 볼륨·DB). 삭제 호출은 받았고 부재가 아직 확인되지 않았다."""
    return getattr(res, "state", "") in ("shutting-down", "terminated", "deleting") or getattr(res, "status", "") == "deleting"


def recheck_after_delete(cloud: Any, plan: DeletePlan | None) -> tuple[str, list[str]]:
    """(`clean`·`residual`·`unknown`, 남은 것 목록). 목록의 항목: `target_remains:<id>` · `target_going_away:<id>`(그것만 있으면 `unknown`) · `volume_remains:<id>` · `backup_missing:<snapshot id>`, 확인하다 중간에 읽지 못했으면 끝에 `check_incomplete`."""
    if plan is None:
        return "unknown", []
    findings: list[str] = []
    try:
        try:
            target = cloud.get(plan.resource_id)
            findings.append(f"{'target_going_away' if is_going_away(target) else 'target_remains'}:{plan.resource_id}")
        except NotFound:
            pass
        for vid in plan.destroyed:
            try:
                cloud.get(vid)
                findings.append(f"volume_remains:{vid}")
            except NotFound:
                pass
        for vid, sid in plan.backups.items():
            if not any(s.id == sid for s in cloud.list_snapshots(vid)):
                findings.append(f"backup_missing:{sid}")
    except Exception:                                            # noqa: BLE001 — 다시 읽지 못한 것은 「남은 것 없음」이 아니다
        # 이미 확인한 남은 것은 지우지 않는다 — 뒤 조회 하나가 실패했다고 확인된 잔존이 단순 조회 실패와 같은 등급이 되면 안 된다
        return ("residual", [*findings, "check_incomplete"]) if findings else ("unknown", findings)
    return ("clean" if not findings else "unknown" if findings == [f"{GOING_AWAY}:{plan.resource_id}"] else "residual"), findings


def is_pending_check(code: str, findings: list[str]) -> bool:
    """이 재검사가 아직 끝나지 않았는가 — 삭제 호출은 받았지만 대상이 사라지는 중이라(`target_going_away`) 부재를 확인할 때까지 의도를 닫지 않는다.
    읽지 못해 `unknown`이 된 경우도 다음 시작에서 다시 본다."""
    return code == "unknown" or any(f.startswith(f"{GOING_AWAY}:") for f in findings)
