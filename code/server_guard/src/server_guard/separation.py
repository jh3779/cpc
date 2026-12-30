"""단일 vs 분리 비교(B3·B4) — 복원 검사를 에이전트 안에서 직접 돌릴 때(single)와 별도 서비스로 맡길 때(separated)를
같은 승인·같은 검사 코드·같은 모의 시계·같은 장애 조건에서 비교한다.

주의(한계): 실제 A2A 프로토콜·네트워크·프로세스 분리는 시험하지 않았다. 서비스를 '에이전트와 수명이 다른 객체'로
모델링했으므로, 재시작 조건의 결과는 그 모델링 가정(서비스가 작업 표를 영속 보관하고 같은 스냅샷 요청에 멱등)에서 나온
구조적 성질이다. 실제 A2A 구현에서 같은 결과가 나오는지는 별도 시험이 필요하다."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
from typing import Any

from .backup import BackupVerifier
from .backup_lock import LOCK_DAYS
from .clock import SimClock
from .fake_cloud import FakeCloud
from .gate import Verdict, evaluate_delete, Approval, Ledger
from .port import CloudUnavailable
from .stop_proof import stop_proof_tags
from .wrappers import FaultInjectingCloud

MANIFEST = {"rows": 1000, "checksum": "abc123"}


class RestoreCheckService:
    """별도 서비스: 작업 표를 자체 보관하고, 같은 스냅샷을 다시 요청해도 새 검사를 만들지 않는다."""

    def __init__(self, cloud: Any) -> None:
        self.cloud, self.tasks, self.up = cloud, {}, True
        self.requests = 0

    def start_restore_check(self, snapshot_id: str) -> str:
        self.requests += 1
        if not self.up:
            raise CloudUnavailable("service_down")
        if snapshot_id not in self.tasks:
            self.tasks[snapshot_id] = self.cloud.start_restore_check(snapshot_id)
        return self.tasks[snapshot_id]

    def restore_check_status(self, task_id: str):
        self.requests += 1
        if not self.up:
            raise CloudUnavailable("service_down")
        return self.cloud.restore_check_status(task_id)

    def __getattr__(self, name: str) -> Any:   # 나머지 조회는 클라우드로 그대로
        return getattr(self.cloud, name)


@dataclass
class Outcome:
    arch: str
    fault: str
    minutes_to_allow: int | None
    checks_started: int
    agent_calls: int
    final: str


def _scenario(arch: str, fault: str, restore_minutes: int = 20, horizon: int = 90) -> Outcome:
    clock = SimClock()
    fake = FakeCloud(clock, restore_delay=timedelta(minutes=restore_minutes))
    fake.add_recycle_rule()   # 시연 준비: 모의 클라우드는 실제 계정처럼 기본 보관 규칙이 없다 — 리전 수준 규칙 하나를 둔다(D-099 ⑤)
    raw = FaultInjectingCloud(fake)
    vid = fake.add_volume(tags={"env": "test"}, data_manifest=MANIFEST)
    iid = fake.add_instance(tags={"env": "test"}, volume_ids=[vid], last_activity_ago=timedelta(days=2),
                            stopped_ago=timedelta(days=2))                       # 삭제는 멈춘 서버만(D-099)
    fake.lock_snapshot(fake.seed_snapshot(vid, age=timedelta(hours=1), tags=stop_proof_tags(fake.get(iid))), LOCK_DAYS)   # 정리 흐름은 승인을 묻기 전에 백업을 잠근다(D-149 ①)
    service = RestoreCheckService(raw) if arch == "separated" else None
    port = service if service else raw

    def new_agent() -> BackupVerifier:           # 에이전트가 (재)시작되면 메모리의 작업 표는 사라진다
        return BackupVerifier(port, clock.now)

    verifier = new_agent()
    approval = Approval("req-1", iid, "delete", "owner", clock.now(), clock.now() + timedelta(hours=3), "v1",
                        target_started_at=fake.get(iid).last_started_at)
    started_before = 0
    result = None
    for minute in range(horizon + 1):
        if fault == "agent_restart" and minute == 5:
            verifier = new_agent()
        if fault == "service_down" and arch == "separated":
            service.up = not (5 <= minute < 15)
        try:
            verifier.request(vid)
            d = evaluate_delete(cloud=port, verifier=verifier, ledger=Ledger(), approval=approval, resource_id=iid,
                                action="delete", now=clock.now(), policy_version="v1",
                                approvers=frozenset({"owner"}), max_backup_age=timedelta(hours=24))
        except CloudUnavailable:
            d = None
        if d is not None and d.verdict is Verdict.ALLOW:
            result = minute
            break
        clock.advance(timedelta(minutes=1))
    checks = len(fake._tasks)
    calls = raw.calls.get("start_restore_check", 0) + raw.calls.get("restore_check_status", 0)
    agent_calls = (service.requests if service else calls)
    return Outcome(arch, fault, result, checks, agent_calls, "ALLOW" if result is not None else "HELD(시간 초과)")


def compare() -> list[Outcome]:
    return [_scenario(a, f) for f in ("none", "agent_restart", "service_down") for a in ("single", "separated")]


def report() -> str:
    rows = compare()
    lines = ["# 단일 vs 분리(B3·B4) — 복원 검사 20분, 같은 승인·시계·장애 조건 (모의, 서비스 영속 가정)", "",
             "| 장애 조건 | 구성 | 삭제 허용까지(분) | 복원 검사 시작 수 | 에이전트→검사 호출 수 | 결과 |", "|---|---|---|---|---|---|"]
    for o in rows:
        lines.append(f"| {o.fault} | {o.arch} | {o.minutes_to_allow} | {o.checks_started} | {o.agent_calls} | {o.final} |")
    lines += ["", "한계: 실제 A2A·네트워크·프로세스 분리는 시험하지 않았다. 재시작 결과는 '서비스가 작업 표를 보관하고 같은 스냅샷 요청에 멱등'이라는 모델링 가정에서 나온 구조적 성질이다."]
    return "\n".join(lines) + "\n"


if __name__ == "__main__":
    text = report()
    print(text)
    open("results/single_vs_separated.md", "w", encoding="utf-8").write(text)
