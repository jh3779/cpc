"""L2 T3·T4 — 실제 AWS에서 '함수를 지운 뒤 남은 로그 그룹·실행 역할'을 에이전트가 찾아 근거를 검증하고, 승인 흐름과 게이트를 거치게 한 뒤
(1) 삭제는 정책이 막는지(방어 2겹), (2) 보존 기간 설정은 승인 후 실제로 실행되는지 시험한다.
사용자가 콘솔에서 만든 자원(`/aws/lambda/guard-test-fn` 로그 그룹, 태그 env=test·created-for=guard-test-fn 역할, 삭제된 함수)이 전제다.
실행: AWS_PROFILE=<프로필> PYTHONPATH=src python -m server_guard.l2_leftovers"""
from __future__ import annotations

from typing import Any

import json
import re
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from botocore.exceptions import BotoCoreError, ClientError

from .audit import AuditLog
from .aws_session import ChangeNotConfirmed, require_change_confirmation, result_suffix, session_from_env
from .backup import BackupVerifier
from .boto3_cloud import Boto3Cloud
from .l2_demo import FixedProposer, RealClock, mask
from .pipeline import ApprovalRequest, Pipeline, RuleProposer, ScriptedChannel, messages_markdown
from .detectors import Finding, verify_evidence

UTC = timezone.utc
PREFIX = "/aws/lambda/guard-test-"


class LeftoversIncompleteError(RuntimeError):
    """잔존물 시험의 변경(보존 기간 설정)이 끝까지 정상으로 가지 못했다. 결과는 기록했지만 성공으로 끝내지 않아 실행기가 완료로 표시하지 않는다."""


RETENTION_DAYS = 7


def _retention_of(logs: Any, name: str) -> int | None:
    """로그 그룹의 현재 보존 기간(일). 이름이 **정확히 같은** 그룹만 본다(접두어 조회는 비슷한 이름의 다른 그룹도 돌려준다). 없거나 무기한이면 None."""
    groups = logs.describe_log_groups(logGroupNamePrefix=name).get("logGroups", [])
    match = next((g for g in groups if g.get("logGroupName") == name), None)
    return None if match is None else match.get("retentionInDays")


SAFETY_MARGIN = timedelta(days=1)       # 7일 경계에 하루 여유: 검사와 쓰기 사이에 시간이 흘러도 정책이 적용되는 순간 지워질 기록이 없게 한다(자동 리뷰: 정확히 7일 된 기록은 곧 삭제 대상이 된다)
MAX_STREAM_PAGES = 5                    # 스트림 목록은 한 쪽에 50개 — 250개를 넘으면 다 확인하지 않고 변경하지 않는다(끝없이 읽지 않는다)


def _holds_only_recent_data(logs: Any, name: str, now: datetime) -> tuple[bool, str]:
    """이 그룹에 **6일(7일에서 하루 여유)보다 오래된 기록이 없는지** 스트림의 첫 기록 시각(`firstEventTimestamp`)으로 확인한다. 스트림이 없거나 모두 7일 이내면 True. 첫 기록 시각이 없는 스트림이 하나라도 있으면 False.
    7일로 줄여도 **그 시점에 지워질 기록이 없다** — 다른 주체가 같은 순간에 값을 정하는 경합이 나도 기존 기록은 사라지지 않는다(자동 리뷰: 재조회와 쓰기 사이의 틈).
    저장 용량(`storedBytes`)은 갱신이 늦어 '비었다'는 근거로 쓰지 않는다. 시각을 알 수 없거나 너무 많으면 안전하지 않은 것으로 본다."""
    if now.tzinfo is None:
        now = now.replace(tzinfo=UTC)
    cutoff_ms = int((now - (timedelta(days=RETENTION_DAYS) - SAFETY_MARGIN)).timestamp() * 1000)          # 6일 이내의 기록만 안전
    token: str | None = None
    for _ in range(MAX_STREAM_PAGES):
        kw: dict[str, Any] = {"logGroupName": name}
        if token:
            kw["nextToken"] = token
        resp = logs.describe_log_streams(**kw)
        for st in resp.get("logStreams", []):
            ts = st.get("firstEventTimestamp")                      # 스트림 생성 시각으로 대체하지 않는다 — 생성 시각은 그 안에 든 기록의 시각이 아니다(자동 리뷰)
            if ts is None:
                return False, "first_event_time_unknown"
            if ts < cutoff_ms:
                return False, "older_than_6_days"
        token = resp.get("nextToken")
        if not token:
            return True, "recent_or_empty"
    return False, "too_many_streams"


def run_retention(groups: list[Any], logs: Any, chan: Any, audit: Any, clock: Any) -> tuple[list[str], list[str]]:
    """보존 기간이 **없는**(무기한) 로그 그룹 중 **7일보다 오래된 기록이 없는 그룹에만** 7일을 설정한다. 이미 보존 기간이 있는 그룹, 오래된 기록이 있는 그룹은 **그대로 둔다**(줄이면 그 기록이 삭제된다).
    (기록 줄, 문제 목록)을 돌려준다 — 설정 실패·확인값이 7이 아닌 것은 문제로 모은다. 이 함수는 예외를 내지 않는다."""
    lines: list[str] = []
    problems: list[str] = []
    for n, r in enumerate(groups, 1):
        if r.retention_days is not None:
            lines.append(f"{r.id}: 보존 기간 {r.retention_days}일이 이미 있어 변경하지 않음(줄이면 오래된 기록이 삭제된다)")
            continue
        req = ApprovalRequest(f"req-ret-{n}", r.id, "set_retention_7d", "log_group_without_retention", (("retention_days", None),),
                              True, "해당 없음", clock.now(), clock.now() + timedelta(hours=3), False)
        audit.append("owner_asked", request_id=req.request_id, resource_id=r.id, code="set_retention_7d")
        chan.script[r.id] = (0, "approve", "owner"); chan.ask(req)
        ans = chan.answer(req.request_id)
        audit.append("approval_issued", request_id=req.request_id, resource_id=r.id, actor=ans[1], code="set_retention_7d")
        try:
            now_days = _retention_of(logs, r.id)                        # 변경 **직전에** 현재 값을 다시 읽는다 — 수집 뒤 다른 주체가 보존 기간을 정했다면 7일로 줄이지 않는다
            if now_days is not None:
                audit.append("held", request_id=req.request_id, resource_id=r.id, code="retention_already_set", details={"retention_days": now_days})
                lines.append(f"{r.id}: 변경 직전 보존 기간 {now_days}일이 이미 설정돼 있어 변경하지 않음(줄이면 오래된 기록이 삭제된다)")
                continue
            # 보호선(자동 리뷰 대응): 위 재조회와 아래 쓰기 사이에 다른 주체가 값을 정하는 경합은 AWS에 조건부 쓰기가 없어 막을 수 없다. 대신 **쓰기 직전에 7일보다 오래된 기록이 없는 그룹만** 바꿔서
            # 경합이 나도 지워질 기록이 없게 한다(남는 영향: 다른 주체가 정한 값이 7일로 바뀔 수 있다). 쓰기는 IAM이 `/aws/lambda/guard-test-*`로만 허용한다(DEC-006 ⑤).
            try:
                recent, why = _holds_only_recent_data(logs, r.id, clock.now())
            except ClientError as e:
                c = e.response["Error"]["Code"]
                audit.append("denied", request_id=req.request_id, resource_id=r.id, code=f"retention_guard_{c}")
                lines.append(f"{r.id}: 기록 확인 실패({c}) — 오래된 기록이 있는지 알 수 없어 변경하지 않음")
                problems.append(f"{r.id} 기록 확인 실패({c})")
                continue
            except (BotoCoreError, OSError) as e:
                audit.append("held", request_id=req.request_id, resource_id=r.id, code="retention_guard_unknown", details={"error": type(e).__name__})
                lines.append(f"{r.id}: 기록 확인 결과 불명({type(e).__name__}) — 변경하지 않음")
                problems.append(f"{r.id} 기록 확인 결과 불명({type(e).__name__})")
                continue
            if not recent:
                audit.append("held", request_id=req.request_id, resource_id=r.id, code="retention_older_data_protected", details={"reason": why})
                lines.append(f"{r.id}: 7일보다 오래된 기록이 있을 수 있어({why}) 변경하지 않음 — 줄이면 그 기록이 삭제된다. 직접 정하거나 이 그룹은 제외하세요")
                continue
            logs.put_retention_policy(logGroupName=r.id, retentionInDays=RETENTION_DAYS)
            after = _retention_of(logs, r.id)
        except ClientError as e:
            c = e.response["Error"]["Code"]
            audit.append("denied", request_id=req.request_id, resource_id=r.id, code=c)
            lines.append(f"{r.id}: 보존 기간 설정 실패({c})")
            problems.append(f"{r.id} 보존 기간 설정 실패({c})")
            continue
        except (BotoCoreError, OSError) as e:
            audit.append("held", request_id=req.request_id, resource_id=r.id, code="retention_unknown", details={"error": type(e).__name__})
            lines.append(f"{r.id}: 보존 기간 설정 결과 불명({type(e).__name__})")
            problems.append(f"{r.id} 보존 기간 설정 결과 불명({type(e).__name__})")
            continue
        if after == RETENTION_DAYS:
            audit.append("executed", request_id=req.request_id, resource_id=r.id, code="retention_7d", details={"after": after})
            lines.append(f"{r.id}: 보존 기간 설정 실행 → 확인값 {after}일")
        else:
            audit.append("held", request_id=req.request_id, resource_id=r.id, code="retention_unconfirmed", details={"after": after})
            lines.append(f"{r.id}: 보존 기간 설정 후 확인값이 {after}일(기대 {RETENTION_DAYS}일) — 확인하지 못함")
            problems.append(f"{r.id} 보존 기간 확인값 {after}")
    return lines, problems


def main(argv: list[str] | None = None, aws: Any | None = None) -> None:
    """argv·aws는 실행기(l2_run_all)가 한 세션을 공유해 부를 때 쓴다. 단독 실행이면 둘 다 비어 있고 명령줄·환경 설정을 따른다."""
    out = Path("results"); out.mkdir(exist_ok=True)
    if aws is None:                                      # 단독 실행: 실제 변경(보존 기간 설정, 분리된 env=test 볼륨의 백업·삭제 시도)이 있으므로 실행마다 확인을 받는다(실행기는 이미 물었다)
        require_change_confirmation("[잔존물(l2_leftovers)] 보존 기간이 없는(무기한) 로그 그룹만 7일로 설정하고(7일보다 오래된 기록은 삭제되며, 이미 보존 기간이 있는 그룹은 건드리지 않음. 그중 6일(7일에서 하루 여유)보다 오래된 기록이 있는 그룹은 건드리지 않고, 쓰기는 IAM이 `/aws/lambda/guard-test-*` 그룹으로만 허용), 7일 이상 분리된 env=test 볼륨이 있으면 백업·삭제 시도까지 합니다(실제 변경, 삭제는 IAM이 시험 임시 볼륨 외에는 거부).")
    aws = aws or session_from_env()                      # 리전·역할·MFA는 SERVER_GUARD_* 설정(aws_session.py 머리글), 키는 프로파일에만 있다
    aws.require_valid()
    session, region = aws.session, aws.region
    cloud = Boto3Cloud(region, session=session)
    lam, logs = session.client("lambda"), cloud.logs
    clock = RealClock()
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
    audit = AuditLog(clock.now)
    script = {i.resource_id: (0, "approve", "owner") for i in items}
    chan = ScriptedChannel(clock, script)
    pl = Pipeline(cloud=cloud, clock=clock, channel=chan, audit=audit, verifier=BackupVerifier(cloud, clock.now),
                  proposer=FixedProposer([i for i in items if i.action == "delete"]), active_functions=active, log_group_scope_prefixes=(PREFIX,),
                  backup_poll=timedelta(seconds=5), backup_max_wait=timedelta(minutes=2))
    results = pl.run()
    for r in results:
        note(f"파이프라인: {r.resource_id} → {r.outcome} ({r.code})")

    # 4. T4: 보존 기간 설정 — 승인 후 실행(삭제가 아니라 되돌릴 수 있는 조치)
    retention_log, problems = run_retention(lg_before, logs, chan, audit, clock)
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
