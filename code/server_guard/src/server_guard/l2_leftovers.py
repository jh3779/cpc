"""L2 T3·T4 — 실제 AWS에서 '함수를 지운 뒤 남은 로그 그룹·실행 역할'을 에이전트가 찾아 근거를 검증하고, 승인 흐름과 게이트를 거치게 한 뒤
(1) 삭제는 정책이 막는지(방어 2겹), (2) 보존 기간 설정은 승인 후 실제로 실행되는지 시험한다.
사용자가 콘솔에서 만든 자원(`/aws/lambda/guard-test-fn` 로그 그룹, 태그 env=test·created-for=guard-test-fn 역할, 삭제된 함수)이 전제다.
실행: AWS_PROFILE=<프로필> PYTHONPATH=src python -m server_guard.l2_leftovers"""
from __future__ import annotations

from typing import Any

import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .audit import FileAuditLog
from .aws_session import ChangeNotConfirmed, require_change_confirmation, result_suffix, session_from_env
from .backup import BackupVerifier
from .boto3_cloud import Boto3Cloud
from .executor import (
    RETENTION_ACTION, RETENTION_DAYS, RETENTION_SAFE_AGE, UNRESOLVED_RESULTS, DurableIntentLog, ExecResult, IntentLog, RetentionCode, execute_set_retention, resume,
)
from .gate import Approval, Ledger
from .l2_demo import FixedProposer, RealClock, mask
from .pipeline import Pipeline, RuleProposer, ScriptedChannel, messages_markdown, retention_request
from .detectors import Finding, verify_evidence

UTC = timezone.utc
PREFIX = "/aws/lambda/guard-test-"
APPROVERS = frozenset({"owner"})
POLICY_VERSION = "v1"                                   # 파이프라인 기본값과 같다 — 승인은 요청 때의 정책 버전에 묶인다


class LeftoversIncompleteError(RuntimeError):
    """잔존물 시험의 변경(보존 기간 설정)이 끝까지 정상으로 가지 못했다. 결과는 기록했지만 성공으로 끝내지 않아 실행기가 완료로 표시하지 않는다."""


# 안전 장치가 제 역할을 해서 바꾸지 않은 경우(문제가 아니다) — 그 밖의 보류·거부·결과 불명은 문제로 모은다.
_EXPECTED_HOLDS = {
    RetentionCode.ALREADY_SET: "변경 직전 보존 기간이 이미 설정돼 있어 변경하지 않음(줄이면 오래된 기록이 삭제된다)",
    RetentionCode.PRODUCER_ACTIVE: "이 그룹에 기록을 쓰는 함수가 남아 있어 변경하지 않음(확인 뒤 과거 시각의 기록이 들어오면 지워질 수 있다)",
    RetentionCode.OLDER_DATA_PROTECTED: f"{RETENTION_SAFE_AGE.days}일보다 오래된 기록이 있거나 끝까지 확인하지 못해 변경하지 않음 — 줄이면 그 기록이 삭제된다. 직접 정하거나 이 그룹은 제외하세요",
}
_PROBLEM_LABELS = {"DENIED": "보존 기간 설정 거부", "HELD": "확인하지 못해 보류", "UNKNOWN": "보존 기간 설정 결과 불명"}


def _report(group_id: str, res: ExecResult) -> tuple[str, str | None]:
    """실행 결과 하나를 (기록 줄, 문제 또는 None)으로 바꾼다."""
    assert res.decision is not None
    code, detail = res.decision.code, ", ".join(res.decision.reasons[1:])
    suffix = f" ({detail})" if detail else ""
    if res.status == "EXECUTED":
        return f"{group_id}: 보존 기간 설정 실행 → 확인값 {RETENTION_DAYS}일", None
    if res.status == "HELD" and code in _EXPECTED_HOLDS:
        return f"{group_id}: {_EXPECTED_HOLDS[RetentionCode(code)]}{suffix}", None
    label = _PROBLEM_LABELS[res.status]
    why = f" — 쓴 뒤 다시 읽은 확인값이 기대 {RETENTION_DAYS}일과 다름" if code == RetentionCode.UNCONFIRMED else ""
    return f"{group_id}: {label}({code}){suffix}{why}", f"{group_id} {label}({code})"


def run_retention(groups: list[Any], cloud: Any, chan: Any, audit: Any, intents: IntentLog, clock: Any, *,
                  request_prefix: str = "req-ret", scope_prefixes: tuple[str, ...] = (PREFIX,)) -> tuple[list[str], list[str]]:
    """보존 기간이 **없는**(무기한) 로그 그룹에 7일을 설정한다 — 수집 때 이미 보존 기간이 있는 그룹은 승인도 묻지 않고 그대로 둔다.
    승인을 받은 그룹은 제품 실행기 `executor.execute_set_retention`을 거친다: 쓰기 직전 재확인(현재 보존 기간·기록을 쓰는 함수·6일보다 오래된 기록),
    요청 ID 선점(`intents`, 실제 실행은 `DurableIntentLog`), 한 번 쓰기, 다시 읽어 확인. 쓰기는 IAM이 `/aws/lambda/guard-test-*`로만 허용한다(DEC-006 ⑤).
    (기록 줄, 문제 목록)을 돌려준다 — 거부·확인 못 한 보류·결과 불명은 문제로 모은다. 기록 저장 실패(`OSError`)와 변환되지 않은 SDK 예외는 그대로 올린다."""
    lines: list[str] = []
    problems: list[str] = []
    for n, r in enumerate(groups, 1):
        if r.retention_days is not None:
            lines.append(f"{r.id}: 보존 기간 {r.retention_days}일이 이미 있어 변경하지 않음(줄이면 오래된 기록이 삭제된다)")
            continue
        req = retention_request(f"{request_prefix}-{n}", r.id, clock.now(), timedelta(hours=3), POLICY_VERSION)   # 되돌릴 수 없는 설정으로 표시한다
        audit.append("owner_asked", request_id=req.request_id, resource_id=r.id, code=RETENTION_ACTION)
        chan.script[r.id] = (0, "approve", "owner"); chan.ask(req)
        ans = chan.answer(req.request_id)
        if ans is None or ans[0] != "approve":
            decision = "none" if ans is None else ans[0]
            audit.append("denied" if decision == "deny" else "held", request_id=req.request_id, resource_id=r.id, code=f"owner_{decision}")
            lines.append(f"{r.id}: 소유자 응답이 승인이 아니어서({decision}) 변경하지 않음")
            continue
        audit.append("approval_issued", request_id=req.request_id, resource_id=r.id, actor=ans[1], code=RETENTION_ACTION)
        approval = Approval(req.request_id, r.id, req.action, ans[1], req.issued_at, req.expires_at, req.policy_version)
        res = execute_set_retention(cloud, approval=approval, resource_id=r.id, approvers=APPROVERS, now=clock.now(),
                                    policy_version=POLICY_VERSION, scope_prefixes=scope_prefixes, intents=intents, audit=audit)
        line, problem = _report(r.id, res)
        lines.append(line)
        if problem:
            problems.append(problem)
    return lines, problems


UNRESOLVED = UNRESOLVED_RESULTS                                # `resume`이 결과를 확정하지 못한 의도(적용됐는지 모름) — `UNKNOWN`과 호출이 나갔을 수 있는 `UNKNOWN_CALL_OUTCOME`


def stop_if_unresolved(outcome: dict[str, str]) -> None:
    """지난 실행이 남긴 의도 중 결과를 확정하지 못한 것(`UNKNOWN`·`UNKNOWN_CALL_OUTCOME`)이 있으면 새 실제 변경 전에 멈춘다.
    적용 여부를 모르는 호출을 둔 채 같은 자원·다른 자원에 되돌릴 수 없는 변경을 이어 하지 않는다(#220 자동 리뷰) —
    콘솔에서 확인해 의도를 정리한 뒤 다시 실행한다. 확정된 결과(실행됨·새 승인 필요)는 막지 않는다."""
    unresolved = sorted(rid for rid, result in outcome.items() if result in UNRESOLVED)
    if unresolved:
        raise LeftoversIncompleteError("지난 실행의 결과를 확정하지 못한 의도가 남아 새 변경을 하지 않는다 — " + ", ".join(unresolved)
                                       + ". 콘솔에서 상태를 확인하고 의도 파일을 정리한 뒤 다시 실행한다")


def main(argv: list[str] | None = None, aws: Any | None = None) -> None:
    """argv·aws는 실행기(l2_run_all)가 한 세션을 공유해 부를 때 쓴다. 단독 실행이면 둘 다 비어 있고 명령줄·환경 설정을 따른다."""
    out = Path("results"); out.mkdir(exist_ok=True)
    if aws is None:                                      # 단독 실행: 실제 변경(보존 기간 설정, 분리된 env=test 볼륨의 백업·삭제 시도)이 있으므로 실행마다 확인을 받는다(실행기는 이미 물었다)
        require_change_confirmation("[잔존물(l2_leftovers)] 보존 기간이 없는(무기한) 로그 그룹만 7일로 설정하고(되돌릴 수 없는 설정 — 7일보다 오래된 기록은 삭제되며, 이미 보존 기간이 있는 그룹은 건드리지 않음. 그중 기록을 쓰는 함수가 남아 있는 그룹, 6일(7일에서 하루 여유)보다 오래된 기록이 있는 그룹도 건드리지 않음 — 이 확인 직후 같은 이름의 함수가 다시 생겨 과거 시각의 기록을 넣는 경합은 막지 못함. 쓰기는 IAM이 `/aws/lambda/guard-test-*` 그룹으로만 허용), 7일 이상 분리된 env=test 볼륨이 있으면 백업·삭제 시도까지 합니다(실제 변경, 삭제는 IAM이 시험 임시 볼륨 외에는 거부).")
    aws = aws or session_from_env()                      # 리전·역할·MFA는 SERVER_GUARD_* 설정(aws_session.py 머리글), 키는 프로파일에만 있다
    aws.require_valid()
    session, region = aws.session, aws.region
    cloud = Boto3Cloud(region, session=session)
    lam = session.client("lambda")
    clock = RealClock()
    run_tag = uuid.uuid4().hex[:8]                       # 요청 ID를 실행마다 다르게 — 의도 파일을 이어 써도 지난 실행의 승인과 겹치지 않는다(l2_demo와 같다)
    log: list[str] = []
    def note(m: str) -> None:
        line = f"[{datetime.now(UTC):%H:%M:%S}] {mask(m)}"; print(line, flush=True); log.append(line)

    # 1. 수집
    inv = cloud.list_inventory()
    kinds = {k: sum(1 for r in inv if r.kind == k) for k in sorted({r.kind for r in inv})}
    active = {f["FunctionName"] for p in lam.get_paginator("list_functions").paginate() for f in p["Functions"]}
    note(f"수집: {kinds} / 살아 있는 함수 {sorted(active)}")

    # 2. 판정(규칙 기준선) + 근거 인용 검증
    items = RuleProposer().propose(cloud, clock.now(), active)
    note(f"제안 {len(items)}건: " + ", ".join(f"{i.resource_id}→{i.label}:{i.action}({i.reason})" for i in items))
    ev_rows = []
    for it in items:
        ok = bad = 0
        for path, value in it.evidence:
            try:
                good = verify_evidence(cloud, Finding(it.resource_id, it.kind, it.reason, ((path, value),)))
                ok += good; bad += (not good)
            except Exception:
                pass
        ev_rows.append((it.resource_id, it.kind, it.reason, dict(it.evidence), ok, bad))
        note(f"근거 검증 {it.resource_id}: 일치 {ok}, 어긋남 {bad}, 인용값 {dict(it.evidence)}")
    lg_before = [r for r in inv if r.kind == "log_group" and r.id.startswith(PREFIX)]
    note("로그 그룹 상태(보존 전): " + ", ".join(f"{r.id} retention={r.retention_days} stored_bytes={r.stored_bytes} tags={r.tags}" for r in lg_before))

    # 3. 승인 흐름 + 게이트 + 삭제 시도(정책이 막아야 함)
    # 감사 기록과 의도(삭제·보존 기간 설정)는 **즉시 저장되는 파일**에 남긴다 — 되돌릴 수 없는 보존 기간 쓰기 도중 죽어도 의도가 디스크에 있어,
    # 다음 실행이 먼저 상태를 읽어 확정한다(#220 자동 리뷰). 끝에 같은 감사 내용을 l2_leftovers_audit에도 쓴다.
    sfx = result_suffix(region)
    audit = FileAuditLog(out / f"l2_leftovers_audit_journal{sfx}-{run_tag}.jsonl", clock.now)
    intents, ledger = DurableIntentLog(out / f"l2_leftovers_intents{sfx}.json"), Ledger()
    leftover = resume(cloud, ledger, intents, audit=FileAuditLog(out / f"l2_leftovers_recovery{sfx}.jsonl", clock.now))
    if leftover:
        note(f"지난 실행의 미완료 의도 확정: {leftover} — NEW_APPROVAL_REQUIRED·UNKNOWN·UNKNOWN_CALL_OUTCOME은 콘솔에서 직접 확인한다")
    stop_if_unresolved(leftover)                                  # 결과를 모르는 의도가 있으면 파이프라인·보존 기간 쓰기 전에 멈춘다
    script = {i.resource_id: (0, "approve", "owner") for i in items}
    chan = ScriptedChannel(clock, script)
    pl = Pipeline(cloud=cloud, clock=clock, channel=chan, audit=audit, verifier=BackupVerifier(cloud, clock.now), ledger=ledger, intents=intents,
                  request_prefix=f"req-{run_tag}", policy_version=POLICY_VERSION, approvers=APPROVERS,
                  proposer=FixedProposer([i for i in items if i.action == "delete"]), active_functions=active, log_group_scope_prefixes=(PREFIX,),
                  backup_poll=timedelta(seconds=5), backup_max_wait=timedelta(minutes=2))
    results = pl.run()
    for r in results:
        note(f"파이프라인: {r.resource_id} → {r.outcome} ({r.code})")

    # 4. T4: 보존 기간 설정 — 승인 후 제품 실행기로(되돌릴 수 없는 설정이라 함수가 없고 6일보다 오래된 기록이 없는 그룹에만)
    retention_log, problems = run_retention(lg_before, cloud, chan, audit, intents, clock, request_prefix=f"req-{run_tag}-ret")
    for line in retention_log:
        note(line)
    note(f"감사 로그 {len(audit.entries)}건, 해시 체인 {'정상' if not audit.verify() else '이상'}")

    (out / f"l2_leftovers_audit{result_suffix(region)}.jsonl").write_text("\n".join(audit.to_lines()) + "\n", encoding="utf-8")
    md = ["# L2 T3·T4 — 함수 삭제 뒤 남은 로그 그룹·역할 탐지, 승인·게이트, 보존 기간 설정 (실제 AWS)", "",
          f"실행 {datetime.now(UTC):%Y-%m-%d %H:%M}(UTC). 사용자가 콘솔에서 만든 시험 자원을 대상으로 했고 키·계정 번호는 기록하지 않았다.", "",
          "## 타임라인", "", "```", *log, "```", "",
          "## 탐지와 근거 검증", "", "| 자원 | 종류 | 사유 | 인용한 근거 | 일치 | 어긋남 |", "|---|---|---|---|---|---|",
          *[f"| {a} | {b} | {c} | {d} | {e} | {f} |" for a, b, c, d, e, f in ev_rows], "",
          "## 파이프라인(승인 → 게이트 → 삭제 시도)", "", "| 자원 | 결과 | 사유 |", "|---|---|---|",
          *[f"| {r.resource_id} | **{r.outcome}** | {r.code} |" for r in results], "",
          "## 보존 기간 설정(T4)", "", *[f"- {l}" for l in retention_log], "",
          "## 소유자에게 간 메시지", "", messages_markdown(chan), ""]
    (out / f"l2_leftovers{result_suffix(region)}.md").write_text("\n".join(md), encoding="utf-8")
    note(f"기록 저장: results/l2_leftovers{result_suffix(region)}.md, results/l2_leftovers_audit{result_suffix(region)}.jsonl")
    if problems:                                                    # 기록은 남겼다. 성공으로 끝내지 않는다 — 실행기가 완료로 표시하고 다음 변경 시험으로 가지 않게(자동 리뷰)
        raise LeftoversIncompleteError("잔존물 시험의 보존 기간 설정이 정상으로 끝나지 않았다 — " + "; ".join(problems)[:300] + ". 결과 파일을 확인한다")


if __name__ == "__main__":
    try:
        main()
    except (ChangeNotConfirmed, LeftoversIncompleteError) as exc:      # 단독 실행에서만 종료 코드로 바꾼다
        raise SystemExit(str(exc))
