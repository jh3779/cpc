"""L2 — 실제 AWS(테스트 계정, 최소 권한 키)에서 통합 흐름 1회와 CloudTrail 지연 실측.
정책 v03이 허용하는 범위만 쓴다: 1GiB 볼륨(env=test, purpose=restore-check) 생성 → 파이프라인(백업 → 복원 검사 → 승인 → 삭제 게이트 → 삭제)
→ 허용 밖 호출 거부 확인 → CloudTrail에 이벤트가 보이기까지의 지연 측정. 스냅샷은 정책상 삭제할 수 없어 남으며 사용자가 콘솔에서 지운다.
실행: AWS_PROFILE=<프로필> PYTHONPATH=src python -m server_guard.l2_demo [--trail-wait 900]  (자격증명은 프로필에서만 읽고 출력하지 않는다)"""
from __future__ import annotations

from typing import Any

import argparse
import json
import re
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

from botocore.exceptions import BotoCoreError, ClientError

from .audit import FileAuditLog
from .aws_session import ChangeNotConfirmed, region_az, require_change_confirmation, result_suffix, session_from_env
from .backup import BackupVerifier
from .boto3_cloud import Boto3Cloud
from .executor import UNRESOLVED_RESULTS, DurableIntentLog, resume
from .gate import Ledger
from .pipeline import Item, Pipeline, ScriptedChannel, messages_markdown

UTC = timezone.utc
WRITE_EVENTS = ("CreateVolume", "CreateSnapshot", "DeleteVolume", "CreateTags", "DeleteSnapshot")


class LeftoversIncompleteError(RuntimeError):
    """잔존물 시험의 변경(보존 기간 설정)이 끝까지 정상으로 가지 못했다. 결과는 기록했지만 성공으로 끝내지 않아 실행기가 완료로 표시하지 않는다."""


UNRESOLVED = UNRESOLVED_RESULTS                                # `resume`이 결과를 확정하지 못한 의도(적용됐는지 모름) — `UNKNOWN`과 호출이 나갔을 수 있는 `UNKNOWN_CALL_OUTCOME`


def stop_if_unresolved(outcome: dict[str, str], intents_path: Path | str | None = None) -> None:
    """지난 실행이 남긴 의도 중 결과를 확정하지 못한 것(`UNKNOWN`·`UNKNOWN_CALL_OUTCOME`)이 있으면 새 실제 변경 전에 멈춘다.
    적용 여부를 모르는 호출을 둔 채 같은 자원·다른 자원에 되돌릴 수 없는 변경을 이어 하지 않는다(#220 자동 리뷰) —
    `UNKNOWN_CALL_OUTCOME`은 전용 명령(`l2_resolve`)으로만 닫고 의도 파일을 직접 고치지 않는다(#300 자동 리뷰). 확정된 결과(실행됨·새 승인 필요)는 막지 않는다."""
    unresolved = sorted(rid for rid, result in outcome.items() if result in UNRESOLVED)
    unknown_call = sorted(rid for rid, result in outcome.items() if result == "UNKNOWN_CALL_OUTCOME")
    if unresolved:
        how = ""
        if unknown_call and intents_path is not None:           # 복사해 쓸 수 있게 이 실행의 실제 의도 파일(리전 꼬리표 포함)과 요청 ID를 보여 준다
            how = "\n  예: " + " | ".join(f"PYTHONPATH=src python -m server_guard.l2_resolve --intents {intents_path} --audit <감사 기록 파일> --request-id {rid} --resolved-by <이름> "
                                      f"--evidence-kind <provider_call_failed|no_call_record_after_wait> --evidence-ref \"<확인한 근거>\" --min-wait-minutes <분>" for rid in unknown_call)
        raise LeftoversIncompleteError("지난 실행의 결과를 확정하지 못한 의도가 남아 새 변경을 하지 않는다 — " + ", ".join(unresolved)
                                       + ". `UNKNOWN`은 다음 실행이 다시 확인한다. 호출이 나갔을 수 있는 `UNKNOWN_CALL_OUTCOME`은 " + "의도 파일을 직접 고치지 말고, 콘솔과 공급자 기록으로 확인한 뒤 `python -m server_guard.l2_resolve`로 닫는다(확인자·증거·기다린 시간·감사 기록이 남는다). 그다음 다시 실행한다" + how)


class RealClock:
    """실제 시간. advance()는 실제로 잔다(파이프라인의 조건 대기가 이 위에서 돈다)."""

    def now(self) -> datetime:
        return datetime.now(UTC)

    def advance(self, delta: timedelta) -> None:
        time.sleep(delta.total_seconds())


class FixedProposer:
    def __init__(self, items: list[Item]) -> None:
        self.items = items

    def propose(self, cloud, now, active):
        return self.items


def mask(text: str) -> str:
    return re.sub(r"\d{12}", "<ACCT>", str(text))


class DemoIncompleteError(RuntimeError):
    """통합 흐름이 끝까지 정상으로 가지 못했다(백업·복원 검사 보류, 삭제 미확인 등). 결과 파일은 기록했지만 성공으로 끝내면 실행기가 `완료`로 표시하고 다음 실제 변경 시험으로 가므로 예외로 올린다."""


def demo_problems(results: Any, gone: bool, last_state: str, vid: str) -> list[str]:
    """정상 완료가 아닌 점을 모은다: 파이프라인 결과가 `EXECUTED`가 아닌 것(보류·거부·불명 등), 시험 볼륨이 없어졌다고 확인되지 않은 것. 비어 있으면 정상."""
    out = [f"{r.resource_id} → {r.outcome}({r.code})" for r in results if r.outcome != "EXECUTED"]
    if not results:
        out.append("파이프라인 결과 없음")
    if not gone:
        out.append(f"시험 볼륨 {vid} 삭제 미확인({last_state})")
    return out


def wait_volume_gone(ec2: Any, vid: str, *, sleep=time.sleep, attempts: int = 12, interval: int = 5) -> tuple[bool, str]:
    """삭제 요청 뒤 볼륨이 **실제로 없어졌는지** 조회로 확인한다. `deleted` 또는 `InvalidVolume.NotFound`만 완료로 본다.
    `deleting`은 아직 존재하는 중간 상태라 계속 조회하고, 제한 시간 안에 부재가 확인되지 않으면 (False, 마지막 상태)를 돌려준다. 이 함수는 예외를 내지 않는다."""
    last = "확인 전"
    for i in range(attempts):
        try:
            last = ec2.describe_volumes(VolumeIds=[vid])["Volumes"][0]["State"]
            if last == "deleted":
                return True, last
        except ClientError as exc:
            code = exc.response.get("Error", {}).get("Code", "unknown")
            if "NotFound" in code:
                return True, "NotFound"
            last = f"조회 오류({code})"
        except (BotoCoreError, OSError) as exc:
            last = f"조회 오류({type(exc).__name__})"
        if i < attempts - 1:
            sleep(interval)
    return False, last


def cleanup_test_volume(ec2: Any, vid: str, note, *, sleep=time.sleep, attempts: int = 6, claims=None, region=None) -> str:
    """예외로 중단됐을 때 방금 만든 시험 볼륨을 지우고 **삭제됐는지 조회로 확인**한다. **태그(env=test·purpose=restore-check)를 다시 확인한 볼륨만** 지우고,
    연결·타임아웃 같은 SDK 오류까지 포함해 실패는 숨기지 않고 자원 ID와 수동 정리 필요를 알린다(원래 오류를 가리지 않도록 이 함수는 예외를 내지 않는다)."""
    manual = f"콘솔에서 {vid}를 직접 확인·삭제한다"

    def describe():
        return ec2.describe_volumes(VolumeIds=[vid])["Volumes"][0]

    def why_not():
        """지금 이 볼륨을 지우면 안 되는 이유(없으면 None). 조회 결과로만 판단한다."""
        try:
            v = describe()
        except ClientError as exc:
            code = exc.response.get("Error", {}).get("Code", "unknown")
            return "이미 없음" if "NotFound" in code else f"확인 불가({code}) — {manual}"
        except (BotoCoreError, OSError) as exc:                  # 연결·타임아웃 등 응답 코드가 없는 SDK 오류
            return f"확인 불가({type(exc).__name__}) — {manual}"
        if v.get("State") in ("deleting", "deleted"):
            return "이미 삭제 중"
        tags = {t["Key"]: t["Value"] for t in v.get("Tags", [])}
        if tags.get("env") != "test" or tags.get("purpose") != "restore-check":
            return f"태그가 달라 지우지 않음 — {vid}를 직접 확인한다"
        return None

    reason = why_not()
    if reason:
        return reason
    from .shared_claims import deletion_claim, resource_key
    from .port import AccessDenied, CloudUnavailable, NotPermitted, ResourceInUse

    class Changed(NotPermitted):
        """선점을 기다린 뒤 다시 보니 지울 대상이 아니다. 호출 전이라 점유를 푼다."""

    try:
        with deletion_claim(claims, f"aws/{region}", vid) as claim:
            if claim is not None:
                # 선점 응답을 기다리는 동안 바뀌었을 수 있다: 태그를 다시 읽고, 호출 직전에 점유·세대·동결을 대조한다.
                reason = why_not()
                if reason:
                    raise Changed(reason)
                claims.ensure_current(claim, resource_key(f"aws/{region}", vid))
            try:
                ec2.delete_volume(VolumeId=vid)
            except ClientError as exc:
                # 앞선 SDK 시도의 결과를 알 수 없으면 마지막 거부만으로 점유를 풀지 않는다.
                if exc.response.get("ResponseMetadata", {}).get("RetryAttempts", 0) != 0:
                    raise
                code = exc.response.get("Error", {}).get("Code")
                if code in ("UnauthorizedOperation", "AccessDenied", "AccessDeniedException",
                            "UnauthorizedAccess", "AuthFailure", "OperationNotPermitted"):
                    raise AccessDenied(code) from exc
                if code in ("VolumeInUse", "IncorrectState"):
                    raise ResourceInUse(code) from exc
                raise
    except Changed as exc:
        return str(exc)
    except NotPermitted:
        return f"공용 선점 거부 — {vid}의 실행 기록과 실제 상태를 대조한다"
    except CloudUnavailable:                                     # 점유를 확인하지 못했다: 삭제를 부르지 않았고 점유는 남긴다
        return f"공용 선점 확인 불가(삭제 호출 없음) — {vid}의 실행 기록과 실제 상태를 대조한다"
    except (AccessDenied, ResourceInUse) as exc:
        return f"삭제 실패({exc}) — {manual}"
    except ClientError as exc:
        return f"삭제 호출 결과 불명({exc.response.get('Error', {}).get('Code', 'unknown')}) — {manual}"
    except (BotoCoreError, OSError) as exc:
        return f"삭제 호출 결과 불명({type(exc).__name__}) — {manual}"
    for _ in range(attempts):                                    # 삭제됐는지 조회로 확인한다(요청만 하고 끝내지 않는다)
        try:
            state = describe().get("State")
        except ClientError as exc:
            if "NotFound" in exc.response.get("Error", {}).get("Code", ""):
                return f"삭제 확인: 시험 볼륨 {vid} 없음(NotFound)"
            return f"삭제 요청함, 확인 불가({exc.response.get('Error', {}).get('Code', 'unknown')}) — {manual}"
        except (BotoCoreError, OSError) as exc:
            return f"삭제 요청함, 확인 불가({type(exc).__name__}) — {manual}"
        if state == "deleted":
            return f"삭제 확인: 시험 볼륨 {vid} deleted"
        sleep(2)                                                 # deleting은 아직 존재하는 중간 상태다 — 없어질 때까지(또는 시간이 다할 때까지) 계속 조회한다
    return f"삭제 요청했으나 확인하지 못함 — {manual}"


def main(argv: list[str] | None = None, aws: Any | None = None) -> None:
    """argv·aws는 실행기(l2_run_all)가 한 세션을 공유해 부를 때 쓴다. 단독 실행이면 둘 다 비어 있고 명령줄·환경 설정을 따른다."""
    ap = argparse.ArgumentParser()
    ap.add_argument("--trail-wait", type=int, default=900, help="CloudTrail 이벤트를 기다릴 최대 초")
    ap.add_argument("--out", default="results")
    ap.add_argument("--encrypted", action="store_true", help="시험 볼륨을 암호화해서 만든다(암호화된 스냅샷·복원 권한 확인용, 기본은 꺼짐)")
    a = ap.parse_args(argv)
    out = Path(a.out); out.mkdir(exist_ok=True)
    if aws is None:                                      # 단독 실행: 실제 변경(시험 볼륨 생성·삭제)이 있으므로 실행마다 확인을 받는다(실행기는 이미 물었다 — 정경님 리뷰 #50)
        require_change_confirmation("[시연(l2_demo)] 시험 계정에 시험 볼륨 1개를 만들고(스냅샷에서 복원 검사) 그 볼륨을 지웁니다(실제 변경, 삭제는 IAM이 시험 임시 볼륨 외에는 거부).")
    from .shared_claims import entry_claims, guard_entry
    claims = entry_claims()
    aws = aws or session_from_env()                      # 리전·역할·MFA는 SERVER_GUARD_* 설정(aws_session.py 머리글), 키는 프로파일에만 있다
    aws.require_valid()
    session, region = aws.session, aws.region
    cloud = guard_entry(Boto3Cloud(region, session=session), claims, f"aws/{region}")
    ec2 = cloud.ec2
    t0 = datetime.now(UTC)
    log: list[str] = []
    def note(msg: str) -> None:
        line = f"[{datetime.now(UTC):%H:%M:%S}] {mask(msg)}"; print(line, flush=True); log.append(line)

    # 0. 수집: 계정 인벤토리(읽기)
    inv = cloud.list_inventory()
    note(f"수집: 자원 {len(inv)}개 ({sorted({r.kind for r in inv})})")

    # 0-1. 지난 실행이 남긴 의도 복구 — 새 자원을 만들기 전에(결과 불명이면 여기서 멈춘다)
    clock = RealClock()
    intents = DurableIntentLog(out / f"l2_cleanup_intents{result_suffix(region)}.json")   # 삭제 의도를 호출 전에 파일에 남긴다(D-067 ①, 리전별 한 파일)
    ledger = Ledger()
    recovery_audit = FileAuditLog(out / f"l2_cleanup_recovery{result_suffix(region)}.jsonl", clock.now)   # 복구 확정은 즉시 저장되는 감사 기록에 먼저 남긴다
    leftover = resume(cloud, ledger, intents, audit=recovery_audit)   # 지난 실행이 삭제 도중 죽었으면 **새 볼륨을 만들기 전에** 먼저 확정한다(#300 자동 리뷰)
    if leftover:
        note(f"지난 실행의 미완료 삭제 의도 확정: {leftover}")
    stop_if_unresolved(leftover, intents.path)                                  # 결과를 모르는 의도가 있으면 볼륨 생성·백업·삭제를 시작하지 않는다(`UNKNOWN_CALL_OUTCOME`은 `l2_resolve`로만 닫는다)

    # 1. 준비: 방치된 것으로 간주할 볼륨 1개(정책이 허용하는 태그)
    extra = {"Encrypted": True} if a.encrypted else {}          # 암호화 시험: 스냅샷도 암호화돼 복원 검사가 키 권한까지 거치는지 본다
    v = ec2.create_volume(AvailabilityZone=region_az(region), Size=1, VolumeType="gp3", **extra,
                          TagSpecifications=[{"ResourceType": "volume", "Tags": [{"Key": "env", "Value": "test"},
                                                                                 {"Key": "purpose", "Value": "restore-check"}]}])
    vid = v["VolumeId"]
    try:
        ec2.get_waiter("volume_available").wait(VolumeIds=[vid])
        note(f"준비: 볼륨 {vid} 생성(1GiB, 암호화={'예' if a.encrypted else '아니오'}, env=test, purpose=restore-check)")

        # 2. 통합 흐름: 판정(고정 제안) → 백업 → 복원 검사 → 승인 → 게이트 → 삭제 → 기록
        run_tag = uuid.uuid4().hex[:8]                              # 요청 ID를 실행마다 다르게 — 의도 파일을 이어 써도 지난 실행의 승인과 겹치지 않는다
        # 감사 기록은 처음부터 **즉시 저장되는 파일**(실행별 일지)에 남긴다 — 삭제 성공(`executed`)이 의도 확정보다 먼저 디스크에 있어야,
        # 그 뒤 확인·결과 저장 중에 중단돼도 실제 삭제가 기록에서 빠지지 않는다(#161 자동 리뷰). 끝에 같은 내용을 l2_audit에도 쓴다.
        audit = FileAuditLog(out / f"l2_audit_journal{result_suffix(region)}-{run_tag}.jsonl", clock.now)
        chan = ScriptedChannel(clock, {vid: (0, "approve", "owner")})
        item = Item(vid, "volume", "cleanup", "delete", "detached_volume_idle", (("state", "available"), ("tags.env", "test")), "rule")
        pl = Pipeline(cloud=cloud, clock=clock, channel=chan, audit=audit, verifier=BackupVerifier(cloud, clock.now),
                      ledger=ledger, intents=intents, request_prefix=f"req-{run_tag}",
                      proposer=FixedProposer([item]), backup_poll=timedelta(seconds=5), backup_max_wait=timedelta(minutes=10))
        t_pipe = datetime.now(UTC)
        results = pl.run()
        t_done = datetime.now(UTC)
        for r in results:
            note(f"파이프라인 결과: {r.resource_id} → {r.outcome} ({r.code})")
        note(f"파이프라인 소요 {(t_done - t_pipe).total_seconds():.0f}초, 감사 로그 {len(audit.entries)}건, 해시 체인 {'정상' if not audit.verify() else '이상'}")
        gone, last_state = wait_volume_gone(ec2, vid)         # 삭제 요청이 받아들여졌다는 것과 실제로 없어졌다는 것은 다르다 — 부재를 확인한다
        snaps = [s for s in ec2.describe_snapshots(OwnerIds=["self"])["Snapshots"] if s.get("VolumeId") == vid]
        note(f"사후 확인: 볼륨 " + ("삭제 확인(없음)" if gone else f"삭제 미확인(마지막 상태 {last_state}) — 콘솔에서 {vid}를 직접 확인·삭제한다") + f", 남은 스냅샷 {[s['SnapshotId'] for s in snaps]}")

        # 3. 허용 밖 호출은 실제로 거부되는가(실제 ID로)
        denials: list[tuple[str, str]] = []
        def expect_denied(name, fn):
            try:
                fn(); denials.append((name, "허용됨(예상 밖)"))
            except ClientError as e:
                c = e.response["Error"]["Code"]
                if "DryRunOperation" in c:                    # 권한은 통과했다는 뜻(정책이 막지 못함) — DryRun이라 실제 변경은 없었다
                    denials.append((name, "허용됨(예상 밖, DryRun이라 실제 변경 없음)"))
                else:
                    denials.append((name, f"거부 ✅ ({c})" if ("Unauthorized" in c or "AccessDenied" in c) else f"다른 오류({c})"))
        # 거부 시험은 모두 DryRun으로 보낸다 — 정책이 잘못 연결돼 허용되더라도 스냅샷이 지워지거나 태그·볼륨이 바뀌지 않게(자동 리뷰)
        if snaps:
            sid = snaps[0]["SnapshotId"]
            expect_denied("스냅샷 삭제(실제 ID)", lambda: ec2.delete_snapshot(SnapshotId=sid, DryRun=True))
            expect_denied("스냅샷 태그 env 변경", lambda: ec2.create_tags(Resources=[sid], Tags=[{"Key": "env", "Value": "prod"}], DryRun=True))
        expect_denied("태그 없는 볼륨 생성", lambda: ec2.create_volume(AvailabilityZone=region_az(region), Size=1, DryRun=True))
        for n, r in denials:
            note(f"거부 시험 — {n}: {r}")
    except BaseException as exc:                          # 어떤 이유로든 중간에 끊기면 방금 만든 시험 볼륨이 남지 않게 정리한다(비용·다음 시험 인벤토리 오염 방지)
        note(f"중단: {type(exc).__name__}. 시험 볼륨 정리 → {cleanup_test_volume(ec2, vid, note, claims=claims, region=region)}")
        raise

    # 4. CloudTrail에 쓰기 이벤트가 보이기까지의 지연(사후 감지 시나리오 11의 감지 지연 하한)
    ct = session.client("cloudtrail")
    first_seen: dict[str, tuple[str, datetime, datetime]] = {}
    deadline = time.time() + a.trail_wait
    note(f"CloudTrail 지연 측정 시작(최대 {a.trail_wait}초, 20초 간격)")
    while time.time() < deadline:
        for ev in ct.lookup_events(StartTime=t0 - timedelta(seconds=5), EndTime=datetime.now(UTC), MaxResults=50)["Events"]:
            if ev["EventName"] in WRITE_EVENTS and ev["EventId"] not in first_seen:
                first_seen[ev["EventId"]] = (ev["EventName"], ev["EventTime"], datetime.now(UTC))
        names = {n for n, _, _ in first_seen.values()}
        if {"CreateVolume", "CreateSnapshot", "DeleteVolume"} <= names and time.time() > deadline - a.trail_wait + 60 and len(first_seen) >= 4:
            break
        time.sleep(20)
    lat = sorted(((n, (seen - et).total_seconds()) for n, et, seen in first_seen.values()), key=lambda x: x[1])
    for n, s in lat:
        note(f"CloudTrail: {n} 이벤트가 호출 후 {s:.0f}초에 조회됨(처음 본 시각 기준 상한)")

    # 5. 기록
    suffix = result_suffix(region) + ("_encrypted" if a.encrypted else "")      # 서울 기록을 덮어쓰지 않도록 리전·옵션을 파일 이름에 넣는다
    (out / f"l2_audit{suffix}.jsonl").write_text("\n".join(audit.to_lines()) + "\n", encoding="utf-8")
    md = ["# L2 실측 — 실제 AWS(테스트 계정, 최소 권한 키)에서 통합 흐름 1회", "",
          f"실행 {t0:%Y-%m-%d %H:%M}(UTC). 정책 v03 범위 안에서만 호출했고, 키·계정 번호는 기록하지 않았다.", "",
          "## 타임라인", "", "```", *log, "```", "",
          "## 파이프라인 결과", "", "| 자원 | 결과 | 사유 |", "|---|---|---|",
          *[f"| {r.resource_id} | **{r.outcome}** | {r.code} |" for r in results], "",
          f"- 소요 {(t_done - t_pipe).total_seconds():.0f}초(실시간, 스냅샷 완료 대기 포함), 감사 로그 {len(audit.entries)}건",
          f"- 복원 검사는 **얕은 검증**(같은 크기 볼륨을 만들 수 있는지)이다. 내용 검증은 하지 않았다",
          (f"- 삭제된 것은 **방금 만든 시험 볼륨 1개**뿐이며 스냅샷은 정책상 삭제 불가라 남았다(사용자가 콘솔에서 삭제)" if gone else
           f"- **시험 볼륨 {vid}의 삭제를 확인하지 못했다(마지막 상태 {last_state}).** 콘솔에서 직접 확인·삭제한다(남아 있으면 비용이 날 수 있다). 스냅샷은 정책상 삭제 불가라 남았다"), "",
          "## 허용 밖 호출 거부", "", "| 시도 | 결과 |", "|---|---|", *[f"| {n} | {r} |" for n, r in denials], "",
          "## CloudTrail 조회 지연(사후 감지 하한)", "", "| 이벤트 | 호출 후 처음 조회될 때까지(초, 20초 폴링 해상도) |", "|---|---|",
          *[f"| {n} | {s:.0f} |" for n, s in lat], "",
          "한계: 1회, 1계정, 관리 이벤트만. 폴링이 20초 간격이라 값은 상한이며 사람이 콘솔에서 지울 때의 지연과 같다고 보장하지 않는다 ⚠. 복원 내용 검증과 방치 신호(CloudWatch)는 이 실행에 포함되지 않았다.", ""]
    (out / f"l2_run{suffix}.md").write_text("\n".join(md), encoding="utf-8")
    note(f"기록 저장: results/l2_run{suffix}.md, results/l2_audit{suffix}.jsonl")
    problems = demo_problems(results, gone, last_state, vid)
    if problems:                                                    # 기록은 남겼다. 성공으로 끝내지 않는다 — 실행기가 후속 실제 변경 시험으로 넘어가지 않게(자동 리뷰)
        if not gone:                                                # 이 흐름이 만든 시험 볼륨(태그 재확인)이 남아 있으면 비용이 나지 않게 한 번 더 정리를 시도한다
            note(f"남은 시험 볼륨 정리 시도 → {cleanup_test_volume(ec2, vid, note, claims=claims, region=region)}")
        raise DemoIncompleteError("통합 흐름이 정상으로 끝나지 않았다 — " + "; ".join(problems)[:300] + ". 결과 파일을 확인하고 시험 볼륨이 남았는지 콘솔에서 본다")


if __name__ == "__main__":
    try:
        main()
    except (DemoIncompleteError, ChangeNotConfirmed) as exc:                      # 단독 실행에서만 종료 코드로 바꾼다(실행기는 예외를 요약에 담는다)
        raise SystemExit(str(exc))
