"""정리(모의) 시연 — 모의 환경(`FakeCloud`)에 작은 세계를 만들고 **실제 정리 파이프라인(`Pipeline`)을 그대로 돌려** 그 결과를 구조로 돌려준다.

웹 화면(`webapp.render_cleanup`)은 이 결과만 읽어 보여 준다. 화면의 문장은 글자를 미리 박아 둔 것이 아니라 파이프라인이 낸 판정·감사 기록에서 나온다.

**이 모듈이 하지 않는 것**: 실제 AWS 호출(모의 환경만 씀), LLM 호출(규칙 제안자만 씀), 실제 승인(시연용 가짜 응답기가 모두 승인한다 — 실제 승인은 승인 채널에서만 한다).
**이 모듈이 보여 주는 정리 규칙**: 방치 서버는 **삭제하지 않고 중지**(되돌릴 수 있음, 백업 없음) · 서버에 안 붙은 방치 볼륨은 **스냅샷 → 복원 검사 → 승인 → 게이트 → 삭제** ·
데이터가 있는 로그 그룹은 게이트가 사람 결정으로 보류 · 서버에 붙은 볼륨은 후보가 아니다 · 복원 검사가 실패하면 승인을 묻지 않고 거부.
(Figma 시안의 "서버 삭제"와 다르다 — 규칙 제안자는 방치 서버를 중지로만 제안한다. 서버 삭제 규칙은 이 PR의 범위 밖이다.)"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any

from .audit import AuditLog
from .backup import BackupVerifier
from .clock import SimClock
from .demo import MANIFEST
from .fake_cloud import FakeCloud
from .pipeline import Pipeline, ScriptedChannel
from .wrappers import FaultInjectingCloud, Policy, PolicyEnforcedCloud

L_SERVER = "서버(3일째 활동 없음)"
L_ATTACHED_VOLUME = "서버에 붙은 원본 볼륨"
L_FREE_VOLUME = "서버에 안 붙은 방치 볼륨"
L_LOG_GROUP = "데이터가 있는 로그 그룹"


@dataclass(frozen=True)
class DemoItem:
    label: str
    resource_id: str
    kind: str
    action: str          # 파이프라인이 제안한 조치(stop | delete)
    outcome: str         # 파이프라인 결과(EXECUTED | HELD | DENIED …)
    code: str            # 게이트·파이프라인의 사유 코드
    reason: str          # 제안 이유 코드(예: idle, detached_volume_idle)
    backup_note: str     # 백업·복원 검사 결과(삭제 제안일 때만, 없으면 빈 문자열)


@dataclass
class CleanupDemo:
    items: list[DemoItem] = field(default_factory=list)
    events: list[dict[str, Any]] = field(default_factory=list)       # 감사 기록(시간 순)
    remaining: dict[str, str] = field(default_factory=dict)          # 끝난 뒤에도 남아 있는 자원 {라벨: 종류}
    server_state: str = ""
    snapshots: int = 0
    corrupt_backup: bool = False


def run_cleanup_demo(*, corrupt_backup: bool = False) -> CleanupDemo:
    """corrupt_backup=True면 방치 볼륨의 최신 스냅샷을 깨진 것으로 심어, 복원 검사가 실패하는 세계를 돌린다."""
    clock = SimClock()
    fake = FakeCloud(clock)
    fake.add_recycle_rule()   # 시연 준비: 모의 클라우드는 실제 계정처럼 기본 보관 규칙이 없다 — 리전 수준 규칙 하나를 둔다(D-099 ⑤)
    cloud = FaultInjectingCloud(PolicyEnforcedCloud(fake, Policy.sandbox()))
    d = timedelta
    attached = fake.add_volume(tags={"env": "test"}, age=d(days=12), data_manifest=MANIFEST)
    free = fake.add_volume(tags={"env": "test"}, age=d(days=15), data_manifest=MANIFEST)
    server = fake.add_instance(tags={"env": "test"}, volume_ids=[attached], last_activity_ago=d(days=3))
    group = fake.add_log_group("/aws/lambda/flask-team-test", stored_bytes=4096, tags={"env": "test"})   # 이 함수는 이미 없다 → 남은 로그 그룹
    if corrupt_backup:
        fake.seed_snapshot(free, age=d(hours=2), corrupted=True)
    labels = {server: L_SERVER, attached: L_ATTACHED_VOLUME, free: L_FREE_VOLUME, group: L_LOG_GROUP}
    script = {rid: (10, "approve", "owner") for rid in labels}                                  # 시연용 가짜 응답기: 묻는 것은 모두 승인
    audit = AuditLog(clock.now)
    pipeline = Pipeline(cloud=cloud, clock=clock, channel=ScriptedChannel(clock, script), audit=audit,
                        verifier=BackupVerifier(cloud, clock.now), active_functions=set(), auto_stop_on_timeout=True)
    results = pipeline.run()
    events = [dict(e) for e in audit.entries]

    def detail_of(rid: str, code: str) -> dict[str, Any]:
        return next((e.get("details") or {} for e in events if e.get("resource_id") == rid and e.get("code") == code), {})

    items = []
    for r in results:
        proposed = next((e for e in events if e["event"] == "proposed" and e.get("resource_id") == r.resource_id
                         and str(e.get("code", "")).startswith("cleanup:")), {})
        items.append(DemoItem(label=labels.get(r.resource_id, r.resource_id), resource_id=r.resource_id, kind=r.kind, action=r.action,
                              outcome=r.outcome, code=r.code, reason=str((proposed.get("details") or {}).get("reason", "")),
                              backup_note=str(detail_of(r.resource_id, "backup_prepared").get("status", ""))))
    inventory = {r.id: r.kind for r in fake.list_inventory()}
    return CleanupDemo(items=items, events=events,
                       remaining={labels[i]: k for i, k in inventory.items() if i in labels},
                       server_state=str(getattr(fake.get(server), "state", "")),
                       snapshots=sum(1 for k in inventory.values() if k == "snapshot"),
                       corrupt_backup=corrupt_backup)
