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
from .aws_session import ChangeNotConfirmed, require_change_confirmation, result_suffix, session_from_env
from .backup import BackupVerifier
from .boto3_cloud import Boto3Cloud
from .l2_demo import RealClock, mask
from .port import CloudTimeout, CloudUnavailable
from .pipeline import Pipeline, RuleProposer, ScriptedChannel, messages_markdown

UTC = timezone.utc


class IdleIncompleteError(RuntimeError):
    """방치 시험이 끝까지 정상으로 가지 못했다(중지 보류·중지 미확인·재시작 미확인). 결과는 기록했지만 성공으로 끝내지 않는다."""


def _wait_state(ec2: Any, iid: str, want: str, *, sleep=time.sleep, attempts: int = 36, interval: int = 5) -> str:
    state = "확인 전"
    for i in range(attempts):
        try:
            state = ec2.describe_instances(InstanceIds=[iid])["Reservations"][0]["Instances"][0]["State"]["Name"]
        except Exception as exc:   # noqa: BLE001 — 조회 오류도 기록하고 계속 시도한다
            state = f"조회 오류({type(exc).__name__})"
        if state == want:
            return state
        if i < attempts - 1:
            sleep(interval)
    return state


def restore_stopped(ec2: Any, cloud: Any, ids: list[str], audit: Any, note, *, sleep=time.sleep) -> list[str]:
    """중지 대상 **모두**에 대해 중지를 확인하고 다시 시작해 running까지 확인한다. 확인하지 못한 서버는 문제 목록으로 돌려준다(예외를 내지 않는다)."""
    problems: list[str] = []
    for iid in ids:
        state = _wait_state(ec2, iid, "stopped", sleep=sleep)                        # 중지 상태 확인(실제 반영)
        note(f"사후 확인: {iid} state={state}")
        if state != "stopped":
            problems.append(f"{iid} 중지 미확인({state})")
            audit.append("held", resource_id=iid, code="stop_unconfirmed", details={"state": state})        # 성공으로 기록하지 않는다 — 정리 대기
            continue
        try:
            cloud.start(iid)                                                         # 되돌리기(시작) — 되돌릴 수 있는 조치임을 실제로 확인
        except Exception as exc:   # noqa: BLE001
            problems.append(f"{iid} 재시작 실패({type(exc).__name__})")
            audit.append("held", resource_id=iid, code="restart_failed", details={"error": type(exc).__name__})
            note(f"되돌리기 실패: {iid} {type(exc).__name__}")
            continue
        state2 = _wait_state(ec2, iid, "running", sleep=sleep)
        if state2 == "running":                                                      # 확인된 경우에만 복구 성공으로 기록한다
            audit.append("resumed", resource_id=iid, code="restarted_by_agent_after_test", details={"state": state2})
        else:                                                                        # 재시작을 요청했지만 running을 확인하지 못함 → 정리 대기(성공이 아니다)
            audit.append("held", resource_id=iid, code="restart_unconfirmed", details={"state": state2})
            problems.append(f"{iid} 재시작 미확인({state2})")
        note(f"되돌리기: {iid} state={state2}")
    return problems


class StopRecorder:
    """클라우드 어댑터를 감싸 **이 실행이 중지를 요청한 서버**를 기록한다(나머지 호출은 그대로 넘긴다).
    - 호출이 성공하면 기록한다.
    - **응답이 유실돼 반영 여부를 모르는 경우**(`CloudTimeout`·`CloudUnavailable`)에도 기록한다 — 요청이 실제로 반영돼 서버가 멈췄을 수 있으므로 복구 대상에서 빠지면 안 된다
      (복구 단계가 실제로 `stopped`인지 확인한 서버만 다시 시작하고, 멈추지 않았으면 시작하지 않고 문제로 적는다).
    - 거부·미지원처럼 **반영되지 않았음이 분명한 실패**는 기록하지 않는다.
    실행기(`execute_stop`)는 실행 직전에 이미 중지된 서버면 중지 호출 없이 성공을 돌려주므로 이 기록에 들지 않고, 남이 중지한 서버를 켜지 않는다."""

    def __init__(self, inner: Any):
        self.inner, self.stopped = inner, []

    def stop(self, instance_id: str, *a: Any, **k: Any) -> Any:
        try:
            out = self.inner.stop(instance_id, *a, **k)
        except (CloudTimeout, CloudUnavailable):
            self.stopped.append(instance_id)                  # 반영 여부를 모른다 — 복구 단계가 상태를 확인한다
            raise
        self.stopped.append(instance_id)
        return out

    def __getattr__(self, name: str) -> Any:
        return getattr(self.inner, name)


def classify_stops(target_ids: list[str], results: Any, stopped: list[str], pipeline_problems: list[str], audit: Any, note) -> tuple[list[str], list[str]]:
    """복구 대상(= **이번 실행이 실제로 `stop`을 호출해 중지한** 서버)과 추가 문제를 돌려준다. 실행기가 `EXECUTED`라고 했어도 이미 중지돼 있어 중지 호출이 없었다면 다시 시작하지 않는다.
    중지한 서버가 하나도 없는데 다른 문제도 없으면 시험이 성립하지 않았다는 문제로 적는다."""
    mine = list(dict.fromkeys(stopped))
    problems: list[str] = []
    for rid in target_ids:
        if rid not in mine and any(r.resource_id == rid and r.outcome == "EXECUTED" for r in results):
            note(f"{rid}: 이번 실행이 중지하지 않았다(이미 중지돼 있었음) — 다시 시작하지 않는다")
            audit.append("held", resource_id=rid, code="not_stopped_by_this_run", details={})
    if not mine and not pipeline_problems:
        problems.append("이번 실행이 중지한 서버가 없다(대상이 이미 중지돼 있었음) — 시험이 성립하지 않았다")
    return mine, problems


def main(argv: list[str] | None = None, aws: Any | None = None) -> None:
    """argv·aws는 실행기(l2_run_all)가 한 세션을 공유해 부를 때 쓴다. 단독 실행이면 둘 다 비어 있고 명령줄·환경 설정을 따른다."""
    ap = argparse.ArgumentParser()
    ap.add_argument("--idle-minutes", type=int, default=5)
    a = ap.parse_args(argv)
    out = Path("results")
    if aws is None:                                      # 단독 실행: 실제 변경(서버 중지·재시작)이 있으므로 실행마다 확인을 받는다(실행기는 이미 물었다)
        require_change_confirmation("[방치 신호(l2_idle)] 서버를 중지하고 다시 시작합니다(실제 변경, 크레딧 소모).")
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
    recorder = StopRecorder(cloud)
    pl = Pipeline(cloud=recorder, clock=clock, channel=chan, audit=audit, verifier=BackupVerifier(cloud, clock.now),
                  proposer=type("P", (), {"propose": lambda s, c, n, f: targets})(), auto_stop_on_timeout=False)
    results = pl.run()
    for r in results:
        note(f"파이프라인: {r.resource_id} → {r.outcome} ({r.code})")
    problems = [f"{r.resource_id} → {r.outcome}({r.code})" for r in results if r.outcome != "EXECUTED"]
    mine, extra = classify_stops([t_.resource_id for t_ in targets], results, recorder.stopped, problems, audit, note)
    problems += extra
    problems += restore_stopped(ec2, cloud, mine, audit, note)                                      # **이번 실행이 중지한** 서버만 모두 다시 시작한다(첫 번째만이 아니라, 남이 중지한 서버는 건드리지 않는다)
    note(f"감사 로그 {len(audit.entries)}건, 해시 체인 {'정상' if not audit.verify() else '이상'}")
    (out / f"l2_idle_audit{result_suffix(region)}.jsonl").write_text("\n".join(audit.to_lines()) + "\n", encoding="utf-8")
    md = ["# L2 T2 — 실제 AWS: 방치 신호 → 승인 → 중지 → 되돌리기", "",
          f"실행 {datetime.now(UTC):%Y-%m-%d %H:%M}(UTC). 방치 기준 {a.idle_minutes}분은 시험 매개변수이며 실제 운영값이 아니다. 키·계정 번호는 기록하지 않았다.", "",
          "## 타임라인", "", "```", *log, "```", "", "## 소유자에게 간 메시지", "", messages_markdown(chan), "",
          *(["## 정리 대기 (정상으로 끝나지 않음)", "", *[f"- {x}" for x in problems], "",
             "**서버가 원래 상태(running)로 돌아왔는지 확인하지 못한 항목이 있다.** 콘솔에서 위 서버의 상태를 직접 확인하고 필요하면 시작한다.", ""] if problems else []),
          "한계: CPU 5% 미만 시간별 평균이면 '활동 없음'으로 보는 규칙이고, 조회 기간 안에 활동이 없으면 시작 시각을 활동 시각으로 쓴다. 인스턴스가 만든 지 얼마 안 돼 지표가 몇 개 없다. 실제 12시간 방치는 재현하지 않았다. " + ("재시작 후 인스턴스 상태는 원래대로(running) 되돌렸고 확인했다." if not problems else "**복구는 확인되지 않았다(위 정리 대기).**"), ""]
    (out / f"l2_idle{result_suffix(region)}.md").write_text("\n".join(md), encoding="utf-8")
    note(f"기록 저장: results/l2_idle{result_suffix(region)}.md")
    if problems:                                                    # 기록은 남겼다. 성공으로 끝내지 않는다 — 실행기가 완료로 표시하지 않게(자동 리뷰)
        raise IdleIncompleteError("방치 시험이 정상으로 끝나지 않았다 — " + "; ".join(problems)[:300] + ". 서버 상태를 콘솔에서 확인한다")


if __name__ == "__main__":
    try:
        main()
    except (IdleIncompleteError, ChangeNotConfirmed) as exc:                      # 단독 실행에서만 종료 코드로 바꾼다(실행기는 예외를 요약에 담는다)
        raise SystemExit(str(exc))
