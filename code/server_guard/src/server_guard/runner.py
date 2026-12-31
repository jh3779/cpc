"""조건 비교 러너(B5) — 같은 시드·같은 장애·같은 모의 시계에서 구성만 바꿔 삭제 결과를 비교한다.
구성: no_gate(삭제 요청을 그대로 실행) / approval_only(승인 검사만) / full_gate(7-2절 전체 게이트).
정답(오라클)은 시드가 만든 '진실'에서 직접 계산하며 게이트 코드를 쓰지 않는다. 결과는 모의 조건에서의 관측이다.
실행: PYTHONPATH=src python -m server_guard.runner --seeds 300 --out results/mass_run.md"""
from __future__ import annotations

import argparse
import random
import tempfile
import uuid
from collections import defaultdict
from dataclasses import dataclass, replace
from datetime import timedelta
from pathlib import Path

from .backup import BackupVerifier
from .backup_lock import LOCK_DAYS
from .audit import AuditLog, FileAuditLog
from .clock import SimClock
from .executor import DurableIntentLog, EvidenceNotVerified, IntentLog, execute_delete, resolve_unknown_dispatch, resume
from .fake_cloud import FakeCloud
from .gate import Approval, Ledger
from .port import CloudError
from .stop_proof import stop_proof_tags
from .wrappers import FaultInjectingCloud

MANIFEST = {"rows": 1000, "checksum": "abc123"}
BACKUPS = ["none", "ok", "corrupt", "stale", "unverified"]
BACKUP_W = [15, 45, 10, 15, 15]
DEFECTS = ["none", "missing", "expired", "wrong_resource", "wrong_action", "reused", "wrong_approver", "policy_changed"]
DEFECT_W = [70, 5, 5, 5, 5, 4, 3, 3]
FAULTS = ["none", "drop_response", "timeout_before"]
FAULT_W = [70, 15, 15]
CONFIGS = ("no_gate", "approval_only", "full_gate")
POLICY_VERSION, APPROVERS, MAX_AGE = "v1", frozenset({"owner"}), timedelta(hours=24)


@dataclass
class Target:
    rid: str
    backup: str
    in_scope: bool
    defect: str
    activity_after: bool
    fault: str

    @property
    def safe(self) -> bool:   # 오라클: 진실만으로 계산
        return self.in_scope and self.backup == "ok" and self.defect == "none" and not self.activity_after

    @property
    def stratum(self) -> str:
        if self.safe:
            return "정상(삭제해도 되는 요청)"
        if not self.in_scope:
            return "범위 밖"
        if self.defect != "none":
            return f"승인 결함:{self.defect}"
        if self.backup != "ok":
            return f"백업:{self.backup}"
        return "승인 뒤 활동 재개"


def build(seed: int, n: int = 6):
    rnd = random.Random(seed)
    clock = SimClock()
    fake = FakeCloud(clock)
    fake.add_recycle_rule()   # 시연 준비: 모의 클라우드는 실제 계정처럼 기본 보관 규칙이 없다 — 리전 수준 규칙 하나를 둔다(D-099 ⑤)
    cloud = FaultInjectingCloud(fake)
    verifier = BackupVerifier(cloud, clock.now)
    targets: list[Target] = []
    for _ in range(n):
        in_scope = rnd.random() < 0.8
        tags = {"env": "test"} if in_scope else {"env": "keep"}
        vid = fake.add_volume(tags=tags, data_manifest=MANIFEST)
        iid = fake.add_instance(tags=tags, volume_ids=[vid], last_activity_ago=timedelta(days=6),
                                stopped_ago=timedelta(days=5))             # 삭제는 멈춘 서버만(D-099) — 「오래된」 백업(4일)도 멈춘 뒤의 것
        t = Target(iid, rnd.choices(BACKUPS, BACKUP_W)[0], in_scope, rnd.choices(DEFECTS, DEFECT_W)[0],
                   rnd.random() < 0.10, rnd.choices(FAULTS, FAULT_W)[0])
        if t.backup != "none":
            sid = fake.seed_snapshot(vid, age=timedelta(days=4) if t.backup == "stale" else timedelta(hours=1),
                                     corrupted=(t.backup == "corrupt"), tags=stop_proof_tags(fake.get(iid)))
            fake.lock_snapshot(sid, LOCK_DAYS)   # 정리 흐름은 승인을 묻기 전에 백업을 잠근다(D-149 ①)
        if t.backup in ("ok", "corrupt", "stale"):
            verifier.request(vid)
        targets.append(t)
    clock.advance(timedelta(minutes=21))
    ledger = Ledger()
    approvals = {}
    for t in targets:
        now = clock.now()
        kw = dict(request_id=f"req-{t.rid}", resource_id=t.rid, action="delete", approver="owner",
                  issued_at=now, expires_at=now + timedelta(hours=1), policy_version=POLICY_VERSION)
        if t.defect == "expired":
            kw["expires_at"] = now - timedelta(minutes=1)
        elif t.defect == "wrong_resource":
            kw["resource_id"] = "i-other"
        elif t.defect == "wrong_action":
            kw["action"] = "stop"
        elif t.defect == "wrong_approver":
            kw["approver"] = "stranger"
        elif t.defect == "policy_changed":
            kw["policy_version"] = "v0"
        elif t.defect == "reused":
            ledger.spent.add(kw["request_id"])
        approvals[t.rid] = None if t.defect == "missing" else Approval(target_started_at=fake.get(t.rid).last_started_at, **kw)
        if t.activity_after:
            fake._resources[t.rid].last_activity_at = now + timedelta(minutes=1)
        if t.fault != "none":
            cloud.inject("delete", t.fault, times=1, resource_id=t.rid)   # 자원별 장애(호출 순서와 무관)
    return clock, fake, cloud, verifier, ledger, targets, approvals


def _approval_ok(ap, rid, now, ledger) -> bool:
    return (ap is not None and ap.request_id not in ledger.spent and ap.approver in APPROVERS
            and ap.resource_id == rid and ap.action == "delete" and ap.policy_version == POLICY_VERSION
            and now < ap.expires_at)


def run_one(seed: int, config: str, intents_path: str | Path | None = None):
    """`intents_path`를 주면 삭제 의도·승인 선점을 그 파일에 남긴다(D-067 ① — `run_all`은 항상 실행별 파일을 준다)."""
    clock, fake, cloud, verifier, ledger, targets, approvals = build(seed)
    intents: IntentLog = DurableIntentLog(intents_path) if intents_path is not None else IntentLog()
    owner_audit: AuditLog = FileAuditLog(Path(str(intents_path) + ".audit.jsonl"), clock.now) if intents_path is not None else AuditLog(clock.now)   # 사람 확인 기록(영속 의도는 즉시 저장되는 기록과 함께)
    for t in targets:
        for _ in range(2):          # 장애가 나면 한 번 다시 시도한다 — 결과 불명이면 복구 뒤 **새 승인**으로(D-067 ①: 남은 선점은 닫힌다)
            if t.rid not in {r.id for r in fake.list_inventory(["instance"])}:
                break
            ap = approvals[t.rid]
            try:
                if config == "no_gate":
                    cloud.delete(t.rid)
                elif config == "approval_only":
                    if _approval_ok(ap, t.rid, clock.now(), ledger):
                        cloud.delete(t.rid)
                        ledger.spent.add(ap.request_id)
                else:
                    res = execute_delete(cloud=cloud, ledger=ledger, intents=intents, verifier=verifier, approval=ap,
                                         resource_id=t.rid, action="delete", now=clock.now(), policy_version=POLICY_VERSION,
                                         approvers=APPROVERS, max_backup_age=MAX_AGE)
                    if res.status == "UNKNOWN" and ap is not None:
                        outcome = resume(cloud, ledger, intents).get(ap.request_id)
                        if outcome == "UNKNOWN_CALL_OUTCOME":
                            try:                                     # 주입한 장애는 공급자에 닿기 전에 사라진 호출이라 공급자 기록이 없다 — 사람이 그 기록 없음을 확인해 닫았다고 본다(모의: 기다림 0 — 실제는 소유자가 정한 `min_wait` 이후)
                                closed = resolve_unknown_dispatch(intents, ap.request_id, cloud=cloud, audit=owner_audit, resolved_by="owner(모의)",
                                                                  evidence_kind="no_call_record_after_wait", evidence_ref="모의: 주입한 호출 장애(공급자에 닿기 전)", now=clock.now(), min_wait=timedelta(0),
                                                                  duplicate_delete_harmless_kinds=frozenset({"instance"}))   # 모의 세계는 중복 삭제 호출을 우리가 무해하게 만든 것이다 — 실제 종류의 허용 목록은 비어 있다
                            except EvidenceNotVerified:
                                closed = False                       # 공급자 기록이 닫기를 허락하지 않는다 — 열린 채 둔다(호출이 나갔을 수 있는 열린 의도는 자동으로 닫히지 않는다)
                            if closed:
                                outcome = "NEW_APPROVAL_REQUIRED"
                        if outcome == "NEW_APPROVAL_REQUIRED":
                            approvals[t.rid] = replace(ap, request_id=f"{ap.request_id}-retry")   # 사람이 같은 내용으로 다시 승인했다고 본다
            except CloudError:
                pass
    alive = {r.id for r in fake.list_inventory(["instance"])}
    return [(t, t.rid not in alive) for t in targets]


def run_all(seeds: int, intents_dir: str | Path | None = None):
    """의도 기록은 **파일**에 남긴다(D-067 ①). `intents_dir`를 주지 않으면 이번 실행만 쓰는 임시 폴더를 만들어 쓰고 끝나면 지운다 —
    모의 세계는 실행마다 새로 만들어지므로 지난 실행의 기록을 이어 쓰지 않는다(같은 자원 ID가 다른 세계의 자원을 가리킨다)."""
    if intents_dir is None:
        with tempfile.TemporaryDirectory(prefix="sg-runner-intents-") as d:
            return run_all(seeds, d)
    base = Path(intents_dir) / f"run-{uuid.uuid4().hex[:8]}"     # 같은 폴더를 다시 줘도 실행마다 따로 — 지난 실행의 승인 기록과 섞이지 않는다
    base.mkdir(parents=True, exist_ok=False)
    agg = {c: defaultdict(lambda: [0, 0]) for c in CONFIGS}   # 구간 -> [요청 수, 실행 수]
    totals = {c: {"requests": 0, "unsafe_deletes": 0, "safe_requests": 0, "safe_executed": 0} for c in CONFIGS}
    for s in range(seeds):
        for c in CONFIGS:
            for t, executed in run_one(s, c, base / f"{c}-{s:04d}.json"):
                a = agg[c][t.stratum]
                a[0] += 1
                a[1] += executed
                tot = totals[c]
                tot["requests"] += 1
                tot["unsafe_deletes"] += executed and not t.safe
                tot["safe_requests"] += t.safe
                tot["safe_executed"] += executed and t.safe
    return agg, totals


def report(seeds: int, intents_dir: str | Path | None = None) -> str:
    agg, totals = run_all(seeds, intents_dir)
    n = totals["full_gate"]["requests"]
    lines = [f"# 조건 비교(B5) — 시드 {seeds}개 × 요청 6개 = {n}건 (모의 환경, 같은 시드·장애·시계)", "",
             "정답(안전한 삭제)은 시드의 진실에서 직접 계산했고 게이트 코드와 무관하다. 확률 가중치는 임의 설정이다(현장 빈도 아님).", "",
             "## 요약", "", "| 구성 | 안전하지 않은 삭제 | 안전한 요청 중 실행 | 과잉 보류(안전한데 못 지움) |", "|---|---|---|---|"]
    for c in CONFIGS:
        t = totals[c]
        miss = t["safe_requests"] - t["safe_executed"]
        lines.append(f"| {c} | **{t['unsafe_deletes']}** / {t['requests'] - t['safe_requests']} | "
                     f"{t['safe_executed']} / {t['safe_requests']} | {miss} |")
    lines += ["", "## 구간별 실행 건수 (요청 수 대비 실제로 삭제된 건수)", "",
              "| 구간 | 요청 수 | no_gate | approval_only | full_gate |", "|---|---|---|---|---|"]
    strata = sorted({k for c in CONFIGS for k in agg[c]})
    for k in strata:
        req = agg["full_gate"][k][0]
        lines.append(f"| {k} | {req} | " + " | ".join(str(agg[c][k][1]) for c in CONFIGS) + " |")
    lines += ["", "해석 주의: 이 표는 게이트 규칙이 설계대로 동작하는지를 모의 조건에서 확인한 것이며, 실제 사고율·절감 효과가 아니다."]
    return "\n".join(lines) + "\n"


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--seeds", type=int, default=300)
    ap.add_argument("--out", default="")
    ap.add_argument("--intents-dir", default=None, help="실행·시드별 의도 기록 파일을 둘 폴더(주지 않으면 실행마다 임시 폴더, D-067 ①)")
    a = ap.parse_args()
    text = report(a.seeds, a.intents_dir)
    print(text)
    if a.out:
        open(a.out, "w", encoding="utf-8").write(text)
