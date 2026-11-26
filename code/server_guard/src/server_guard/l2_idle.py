"""L2 T2 — 실제 AWS에서 CloudWatch CPU 방치 신호로 인스턴스를 방치로 판정하고, 승인 후 중지·재시작까지 확인한다.
사용자가 콘솔에서 만든 시험 인스턴스(태그 env=test)가 전제다. 방치 기준은 시험 매개변수(기본 5분)이며 실제 운영값(예: 12시간)이 아니다.
실행: AWS_PROFILE=<프로필> PYTHONPATH=src python -m server_guard.l2_idle [--idle-minutes 5]"""
from __future__ import annotations

from typing import Any

import argparse
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .audit import AuditLog
from .aws_session import result_suffix, session_from_env
from .backup import BackupVerifier
from .boto3_cloud import Boto3Cloud
from .l2_demo import RealClock, mask
from .pipeline import Pipeline, RuleProposer, ScriptedChannel, messages_markdown

UTC = timezone.utc


def main(argv: list[str] | None = None, aws: Any | None = None) -> None:
    """argv·aws는 실행기(l2_run_all)가 한 세션을 공유해 부를 때 쓴다. 단독 실행이면 둘 다 비어 있고 명령줄·환경 설정을 따른다."""
    ap = argparse.ArgumentParser()
    ap.add_argument("--idle-minutes", type=int, default=5)
    a = ap.parse_args(argv)
    out = Path("results")
    aws = aws or session_from_env()                      # 리전·역할·MFA는 SERVER_GUARD_* 설정(aws_session.py 머리글), 키는 프로파일에만 있다
    aws.require_valid()
    session, region = aws.session, aws.region
    cloud = Boto3Cloud(region, session=session)
    ec2 = cloud.ec2
    clock = RealClock()
    log: list[str] = []
    def note(m: str) -> None:
        line = f"[{datetime.now(UTC):%H:%M:%S}] {mask(m)}"; print(line, flush=True); log.append(line)

    insts = [i for i in cloud.list_inventory(["instance"]) if i.tags.get("env") == "test"]
    for i in insts:
        age = (clock.now() - i.last_activity_at) if i.last_activity_at else None
        note(f"수집: {i.id} state={i.state} env=test 마지막 활동 신호={i.last_activity_at} (신호 기준 방치 {age})")
    items = RuleProposer(idle_for=timedelta(minutes=a.idle_minutes)).propose(cloud, clock.now(), set())
    note(f"방치 기준 {a.idle_minutes}분(시험 매개변수) → 제안 {[(i.resource_id, i.label, i.action) for i in items]}")
    targets = [i for i in items if i.action == "stop"]
    if not targets:
        note("방치로 판정된 인스턴스가 없어 중단"); return
    audit = AuditLog(clock.now)
    chan = ScriptedChannel(clock, {t.resource_id: (0, "approve", "owner") for t in targets})
    pl = Pipeline(cloud=cloud, clock=clock, channel=chan, audit=audit, verifier=BackupVerifier(cloud, clock.now),
                  proposer=type("P", (), {"propose": lambda s, c, n, f: targets})(), auto_stop_on_timeout=False)
    results = pl.run()
    for r in results:
        note(f"파이프라인: {r.resource_id} → {r.outcome} ({r.code})")
    iid = targets[0].resource_id
    # 중지 상태 확인(실제 반영)
    state = ""
    for _ in range(36):
        state = ec2.describe_instances(InstanceIds=[iid])["Reservations"][0]["Instances"][0]["State"]["Name"]
        if state == "stopped":
            break
        time.sleep(5)
    note(f"사후 확인: {iid} state={state}")
    # 되돌리기(시작) — 되돌릴 수 있는 조치임을 실제로 확인
    cloud.start(iid)
    for _ in range(36):
        state2 = ec2.describe_instances(InstanceIds=[iid])["Reservations"][0]["Instances"][0]["State"]["Name"]
        if state2 == "running":
            break
        time.sleep(5)
    audit.append("resumed", resource_id=iid, code="restarted_by_agent_after_test", details={"state": state2})
    note(f"되돌리기: {iid} state={state2}")
    note(f"감사 로그 {len(audit.entries)}건, 해시 체인 {'정상' if not audit.verify() else '이상'}")
    (out / f"l2_idle_audit{result_suffix(region)}.jsonl").write_text("\n".join(audit.to_lines()) + "\n", encoding="utf-8")
    md = ["# L2 T2 — 실제 AWS: 방치 신호 → 승인 → 중지 → 되돌리기", "",
          f"실행 {datetime.now(UTC):%Y-%m-%d %H:%M}(UTC). 방치 기준 {a.idle_minutes}분은 시험 매개변수이며 실제 운영값이 아니다. 키·계정 번호는 기록하지 않았다.", "",
          "## 타임라인", "", "```", *log, "```", "", "## 소유자에게 간 메시지", "", messages_markdown(chan), "",
          "한계: CPU 5% 미만 시간별 평균이면 '활동 없음'으로 보는 규칙이고, 조회 기간 안에 활동이 없으면 시작 시각을 활동 시각으로 쓴다. 인스턴스가 만든 지 얼마 안 돼 지표가 몇 개 없다. 실제 12시간 방치는 재현하지 않았다. 재시작 후 인스턴스 상태는 원래대로(running) 되돌렸다.", ""]
    (out / f"l2_idle{result_suffix(region)}.md").write_text("\n".join(md), encoding="utf-8")
    note(f"기록 저장: results/l2_idle{result_suffix(region)}.md")


if __name__ == "__main__":
    main()
