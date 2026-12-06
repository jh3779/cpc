"""서버가 **멈춘 뒤에 뜬 백업**인지 증명한다(D-099 ④, 2026-12-06(일) 소유자 선택: CloudTrail 중지 기록과 스냅샷 태그 **둘 다**).

- 태그: CPC가 스냅샷을 뜨기 **직전에** 서버가 `stopped`이고 마지막 기동 시각을 읽었을 때만 붙인다. 그 뒤에 한 번이라도 켜면 기동 시각이
  달라져 태그가 맞지 않는다.
- 중지 기록: 마지막 기동 뒤의 `StopInstances`가 있어야 하고 백업은 그 시각보다 뒤에 만들어진 것이어야 한다(같은 시각은 증명으로 치지 않는다). 서버 안에서 끈 경우(OS 종료)는
  기록이 없어 보류된다. CloudTrail은 몇 분 늦게 보일 수 있어 그동안도 보류된다(실제 AWS ⬜).
읽지 못하면 「증명됨」이 아니라 보류다.
"""
from __future__ import annotations

from typing import Any, Mapping

from .model import Instance, Snapshot
from .port import CloudError

INSTANCE_TAG = "cpc-source-instance"
STARTED_TAG = "cpc-source-started-at"


def stop_proof_tags(inst: Instance) -> dict[str, str]:
    """멈춘 서버의 볼륨을 지금 스냅샷할 때 붙일 태그. 멈춰 있지 않거나 기동 시각을 모르면 붙일 것이 없다."""
    if inst.state != "stopped" or inst.last_started_at is None:
        return {}
    return {INSTANCE_TAG: inst.id, STARTED_TAG: inst.last_started_at.isoformat()}


def has_stop_tags(snapshot: Snapshot, inst: Instance) -> bool:
    want = stop_proof_tags(inst)
    return bool(want) and all(snapshot.tags.get(k) == v for k, v in want.items())


def backup_after_stop_hold(cloud: Any, inst: Instance, snapshot_ids: Mapping[str, str]) -> str | None:
    """보류 이유 코드(없으면 None). `snapshot_ids`는 볼륨 ID → 게이트가 백업으로 인정하려는 스냅샷 ID."""
    if inst.last_started_at is None:
        return "start_time_unknown"
    try:
        events = cloud.stop_events(inst.id, inst.last_started_at)
    except (CloudError, AttributeError):                          # 조회 실패·지원하지 않는 어댑터 — 「기록 없음」으로도 「있음」으로도 읽지 않는다
        return "collection_failed"
    stops = [e.time for e in events if e.time >= inst.last_started_at]
    if not stops:
        return "stop_record_missing"
    stopped_at = max(stops)
    for volume_id, snapshot_id in snapshot_ids.items():
        try:
            snapshot = next((s for s in cloud.list_snapshots(volume_id) if s.id == snapshot_id), None)
        except CloudError:
            return "collection_failed"
        if snapshot is None or not has_stop_tags(snapshot, inst) or snapshot.created_at <= stopped_at:
            return "backup_not_after_stop"
    return None
