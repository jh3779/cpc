"""결과 불명으로 열려 있는 삭제 의도(`UNKNOWN_CALL_OUTCOME`)를 **사람이 확인한 뒤 닫는** 전용 명령(#300 자동 리뷰).

이 명령은 의도 파일을 직접 고치는 대신 `executor.resolve_unknown_dispatch`를 부른다 — 확인자·증거 종류와 참조·호출 뒤 기다린 시간(`--min-wait-minutes`, 소유자가 정하며 기본값이 없다)·
즉시 저장되는 감사 기록(`dispatch_resolved`)이 모두 남는다. 대상이 지금도 그대로 있음을 **읽기 호출**로 다시 확인하며(변경 호출 없음), 사라졌거나 읽지 못하면 닫지 않는다.
증거 종류는 **공급자 호출 기록(CloudTrail 조회, 읽기)으로 검증**한다(A-3b) — 성공한 삭제 호출이 있거나, `provider_call_failed`인데 **호출 때 공급자가 오류 응답으로 돌려준 요청 ID를 의도에 저장해 두지 못했거나**(응답 유실·시간 초과) 공급자의 실패한 호출 기록의 요청 ID가 그것과 다르거나,
`no_call_record_after_wait`인데 기록이 있거나, 기록을 읽지 못하면 닫지 않는다(이유를 출력). **`no_call_record_after_wait`는 중복 삭제 호출이 무해하다고 확인한 자원 종류의 허용 목록
(`executor.DUPLICATE_DELETE_HARMLESS_KINDS`, 지금은 비어 있다)에 있어야만 쓸 수 있다** — 기록이 없다는 것은 호출이 안 나갔다는 증거가 아니다. 그 밖의 증거 참조는 사람이 남기는 설명일 뿐이다.

실행(소유자): SERVER_GUARD_* 설정으로 실제 AWS 세션을 열어 대상을 읽는다(실제 AWS 읽기 — DEC-006, 작업별 승인).
  PYTHONPATH=src python -m server_guard.l2_resolve --intents <의도 파일> --audit results/l2_resolve_audit.jsonl \\
      --request-id <요청 ID> --resolved-by <이름> --evidence-kind provider_call_failed|no_call_record_after_wait --evidence-ref "<무엇을 보고 확인했나>" --min-wait-minutes <분>
`<의도 파일>`은 이 명령을 안내한 L2 실행기의 중단 메시지에 실제 경로(리전 꼬리표 포함 — 승인된 시드니는 `l2_cleanup_intents_ap-southeast-2.json` 꼴)로 나온다.
종료 코드: 0 닫음 · 1 닫지 않음(기다림 부족·대상이 사라졌거나 읽지 못함·해당 의도 없음·증거를 공급자 기록으로 확인하지 못함) · 2 입력 오류."""
from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from .audit import FileAuditLog
from .executor import RESOLVE_EVIDENCE_KINDS, DurableIntentLog, EvidenceNotVerified, resolve_unknown_dispatch


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description="결과 불명의 삭제 의도를 사람이 확인한 뒤 닫는다(의도 파일을 직접 고치지 않는다).")
    ap.add_argument("--intents", required=True, help="삭제 의도 파일(예: results/l2_cleanup_intents.json)")
    ap.add_argument("--audit", required=True, help="즉시 저장되는 감사 기록 파일(`dispatch_resolved`가 남는다)")
    ap.add_argument("--request-id", required=True)
    ap.add_argument("--resolved-by", required=True, help="확인한 사람")
    ap.add_argument("--evidence-kind", required=True, choices=list(RESOLVE_EVIDENCE_KINDS))
    ap.add_argument("--evidence-ref", required=True, help="무엇을 보고 확인했는지(공급자 요청 ID·조회 설명 등 — 사람이 남기는 설명이며 검증 대상이 아니다)")
    ap.add_argument("--min-wait-minutes", required=True, type=int, help="호출 뒤 기다려야 하는 최소 시간(소유자가 정한다, 기본값 없음)")
    return ap


def main(argv: list[str] | None = None, aws: Any | None = None, cloud: Any | None = None, now: datetime | None = None) -> int:
    """`cloud`·`now`는 시험용 주입이다. 없으면 SERVER_GUARD_* 설정으로 실제 AWS 세션을 열고(읽기) 지금 시각을 쓴다."""
    a = build_parser().parse_args(argv)
    if a.min_wait_minutes < 0:
        print("--min-wait-minutes는 0 이상이어야 한다")
        return 2
    if cloud is None:                                            # 실제 AWS(읽기만) — 순환 import와 시험 환경의 boto3 의존을 피하려고 여기서 가져온다
        from .aws_session import session_from_env
        from .boto3_cloud import Boto3Cloud
        aws = aws or session_from_env()
        aws.require_valid()
        cloud = Boto3Cloud(aws.region, session=aws.session)
    intents = DurableIntentLog(a.intents)
    now = now or datetime.now(timezone.utc)
    audit_path = Path(a.audit)
    audit_path.parent.mkdir(parents=True, exist_ok=True)
    audit = FileAuditLog(audit_path, lambda: now)
    try:
        closed = resolve_unknown_dispatch(intents, a.request_id, cloud=cloud, audit=audit, resolved_by=a.resolved_by, evidence_kind=a.evidence_kind,
                                          evidence_ref=a.evidence_ref, now=now, min_wait=timedelta(minutes=a.min_wait_minutes))
    except ValueError as exc:
        print(f"입력 오류: {exc}")
        return 2
    except EvidenceNotVerified as exc:                         # 공급자 호출 기록으로 증거를 확인하지 못했다 — 의도는 열려 있고 같은 명령을 다시 쓸 수 있다
        print(f"닫지 않았다 — 공급자 호출 기록으로 증거를 확인하지 못했다({exc.reason})")
        return 1
    print("닫았다(감사 기록 dispatch_resolved 저장)" if closed else "닫지 않았다 — 기다린 시간이 부족하거나, 대상이 사라졌거나(다음 복구가 실행으로 확정한다) 읽지 못했거나, 해당 의도가 없다")
    return 0 if closed else 1


if __name__ == "__main__":
    raise SystemExit(main())
