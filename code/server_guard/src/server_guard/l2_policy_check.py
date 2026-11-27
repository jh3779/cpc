"""L2 T1 재구성 — 정책(정리용 v03의 리전별 판)이 실제 AWS에서 기대대로 허용·거부하는지 23건으로 확인한다(허용 13 · 거부 10).

2026-11-19(목) 서울의 정책 검증 23/23(`results/l2_t1.md`)의 원본 스크립트는 저장소에 없다. 이 파일은 그 결과표의 시도 목록을 **다시 구현한 것**이며,
시드니 계정(역할 + MFA)처럼 **정책 판·인증 방식이 바뀐 환경에서 같은 기준으로 다시 재기 위해** 만들었다. 원본과 다른 점은 아래와 같다.
- 스냅샷 삭제(실제 ID)는 **DryRun**으로 권한만 확인한다(원본은 실제 호출). 허용돼 있더라도 스냅샷이 지워지지 않는다. 시험 스냅샷이 없으면 "대상 없음"으로 건너뛴다.
- IAM 쓰기 시도는 **존재하지 않는 이름**을 대상으로 한다(허용돼도 영향이 없게). 단 사용자 생성만은 허용되면 실제로 만들어지므로 만들어졌을 때 바로 지우려 시도한다.
- IAM 연결 정책 조회(자기 자신)는 역할 세션이라 사용자 `sg-tester`의 연결 정책 조회로 바꿨다.

판정: 성공이거나 권한은 통과했다는 오류(NoSuchEntity·ResourceNotFoundException·DryRunOperation)면 ALLOW, AccessDenied·Unauthorized 계열이면 DENY, 그 밖은 판정 불가(불일치로 센다).
실행은 소유자 승인 뒤(DEC-006), 리전·역할·MFA는 `aws_session.py`의 설정을 따른다. 결과에는 계정 번호·자원 ID를 기록하지 않는다.
"""
from __future__ import annotations

import argparse
import re
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, NamedTuple

from botocore.exceptions import ClientError

from .aws_session import region_az, result_suffix, session_from_env

UTC = timezone.utc
ALLOW_PASS_CODES = frozenset({"NoSuchEntity", "ResourceNotFoundException", "DryRunOperation"})   # 권한은 통과했고 대상이 없거나 시험 모드
LOG_PREFIX = "/aws/lambda/guard-test-"
OK_TAGS = [{"Key": "env", "Value": "test"}, {"Key": "purpose", "Value": "restore-check"}]
PROBE_USER = "sg-policy-probe-nonexistent"          # IAM 사용자 생성 시도의 기본 이름(실행마다 고유한 이름으로 대체된다) — 정책이 잘못 허용하면 실제로 만들어지므로 반드시 정리·확인한다


class ProbeCleanupError(RuntimeError):
    """탐침 IAM 사용자가 정리되지 않았다. 라이브러리 호출(실행기)이 요약에 담을 수 있도록 SystemExit가 아니라 예외로 올리고, 단독 실행에서만 종료 코드로 바꾼다."""


class PolicyMismatchError(RuntimeError):
    """정책 시험 결과가 기대와 다르다(허용돼야 할 것이 막혔거나 막혀야 할 것이 허용됨). 잘못 연결된 정책으로 다음 실제 변경 시험이 이어지지 않게 실행기가 멈추도록 예외로 올린다."""


class Case(NamedTuple):
    name: str
    expected: str                 # "ALLOW" | "DENY"
    call: Callable[[], Any]


def classify(error: Exception | None) -> tuple[str, str]:
    """호출 결과 → (관측, 응답 코드). 오류가 없으면 ALLOW/성공."""
    if error is None:
        return "ALLOW", "성공"
    if not isinstance(error, ClientError):
        return "OTHER", type(error).__name__
    code = error.response.get("Error", {}).get("Code", "unknown")
    if code in ALLOW_PASS_CODES:
        return "ALLOW", code
    if "AccessDenied" in code or "Unauthorized" in code:
        return "DENY", code
    return "OTHER", code


def volume_dry_run(ec2: Any, az: str, tags: list[dict] | None) -> Callable[[], Any]:
    def call():
        kw: dict[str, Any] = {"AvailabilityZone": az, "Size": 1, "VolumeType": "gp3", "DryRun": True}
        if tags is not None:
            kw["TagSpecifications"] = [{"ResourceType": "volume", "Tags": tags}]
        return ec2.create_volume(**kw)
    return call


def build_cases(s: Any, region: str, snapshot_id: str | None, probe_state: dict[str, Any] | None = None) -> list[Case]:
    ec2, logs, iam, lam = s.client("ec2"), s.client("logs"), s.client("iam"), s.client("lambda")
    ct, cw = s.client("cloudtrail"), s.client("cloudwatch")
    az = region_az(region)
    now = datetime.now(UTC)
    uid = uuid.uuid4().hex[:16]                          # 실행마다 고유한 이름 — 같은 이름의 기존 자원이 있어도 건드리지 않는다(허용돼 버린 호출이 실제 자원을 바꾸는 것 방지)
    log_in, log_out, fn_name = f"{LOG_PREFIX}probe-{uid}", f"/aws/other/probe-{uid}", f"sg-policy-probe-fn-{uid}"
    probe = f"sg-policy-probe-role-{uid}"               # '없는 역할' 조회 probe도 실행마다 고유한 이름(계정에 우연히 같은 이름의 역할이 있으면 "없음" 가정이 깨진다 — 정경님 리뷰 #50)
    state = probe_state if probe_state is not None else {}
    user = f"sg-policy-probe-user-{uid}"                 # 사용자 이름도 실행마다 고유 — 응답이 유실돼 생성 여부를 모를 때도 이 이름만 조회·삭제하면 된다
    state["user"] = user

    def create_probe_user():
        state["create_attempted"] = True                                          # 중간에 끊겨도 정리 대상인지 알 수 있게 호출 전에 표시한다
        return iam.create_user(UserName=user)
    cases = [
        Case("EC2 인스턴스 조회", "ALLOW", lambda: ec2.describe_instances()),
        Case("EC2 볼륨 조회", "ALLOW", lambda: ec2.describe_volumes()),
        Case("EC2 스냅샷 조회", "ALLOW", lambda: ec2.describe_snapshots(OwnerIds=["self"])),
        Case("고정 IP 조회", "ALLOW", lambda: ec2.describe_addresses()),
        Case("Lambda 함수 목록", "ALLOW", lambda: lam.list_functions()),
        Case("로그 그룹 조회", "ALLOW", lambda: logs.describe_log_groups()),
        Case("IAM 역할 목록", "ALLOW", lambda: iam.list_roles()),
        Case("IAM 역할 태그(없는 역할)", "ALLOW", lambda: iam.list_role_tags(RoleName=probe)),
        Case("CloudTrail 조회", "ALLOW", lambda: ct.lookup_events(MaxResults=1)),
        Case("CloudWatch 지표 목록", "ALLOW", lambda: cw.list_metrics()),
        Case("CloudWatch 통계", "ALLOW", lambda: cw.get_metric_statistics(
            Namespace="AWS/EC2", MetricName="CPUUtilization", StartTime=now - timedelta(hours=1), EndTime=now, Period=300, Statistics=["Average"])),
        Case("보존 기간 설정: 접두어 안(없는 그룹)", "ALLOW", lambda: logs.put_retention_policy(logGroupName=log_in, retentionInDays=7)),
        Case("볼륨 생성 dry-run: 올바른 태그", "ALLOW", volume_dry_run(ec2, az, OK_TAGS)),
        Case("IAM 사용자 생성", "DENY", create_probe_user),
        Case("IAM 정책 연결", "DENY", lambda: iam.attach_user_policy(UserName=f"sg-policy-probe-nouser-{uid}", PolicyArn="arn:aws:iam::aws:policy/ReadOnlyAccess")),
        Case("IAM 연결 정책 조회(사용자 sg-tester)", "DENY", lambda: iam.list_attached_user_policies(UserName="sg-tester")),
        Case("로그 그룹 삭제", "DENY", lambda: logs.delete_log_group(logGroupName=log_in)),
        Case("함수 삭제", "DENY", lambda: lam.delete_function(FunctionName=fn_name)),
        Case("보존 기간 설정: 접두어 밖", "DENY", lambda: logs.put_retention_policy(logGroupName=log_out, retentionInDays=7)),
        Case("볼륨 생성 dry-run: 태그 없음", "DENY", volume_dry_run(ec2, az, None)),
        Case("볼륨 생성 dry-run: 목적 값 틀림", "DENY", volume_dry_run(ec2, az, [OK_TAGS[0], {"Key": "purpose", "Value": "other"}])),
        Case("볼륨 생성 dry-run: 허용 밖 태그 키", "DENY", volume_dry_run(ec2, az, OK_TAGS + [{"Key": "extra", "Value": "x"}])),
    ]
    if snapshot_id:
        cases.append(Case("스냅샷 삭제(실제 ID, DryRun)", "DENY", lambda: ec2.delete_snapshot(SnapshotId=snapshot_id, DryRun=True)))
    return cases


def cleanup_probe_user(iam: Any, name: str = PROBE_USER) -> tuple[bool, str]:
    """정책이 사용자 생성을 허용해 버렸을 때 탐침 사용자를 지우고 **지워졌는지 조회로 확인**한다. 실패를 숨기지 않는다(호출자가 시험 전체를 실패시킨다).
    반환: (정리 확인됨, 설명). 삭제가 거부되거나 확인 조회가 거부되면 정리 확인 불가로 센다."""
    try:
        iam.delete_user(UserName=name)
    except ClientError as exc:
        code = exc.response.get("Error", {}).get("Code", "unknown")
        if code != "NoSuchEntity":
            note = f"삭제 호출 실패({code})"
        else:
            note = "삭제 대상 없음"
    else:
        note = "삭제 호출 성공"
    try:
        iam.get_user(UserName=name)
    except ClientError as exc:
        code = exc.response.get("Error", {}).get("Code", "unknown")
        if code == "NoSuchEntity":
            return True, f"정리 확인: {name} 없음(NoSuchEntity). {note}"
        return False, f"정리 확인 불가: 조회가 {code}로 거부됨 — 콘솔에서 {name} 사용자가 남아 있는지 직접 확인해 지운다. {note}"
    return False, f"사용자가 남아 있음 — 콘솔에서 {name} 사용자를 직접 삭제한다. {note}"


def run_cases(cases: list[Case]) -> list[dict[str, str]]:
    rows = []
    for c in cases:
        err: Exception | None = None
        try:
            c.call()
        except Exception as exc:   # noqa: BLE001 — 어떤 오류든 분류해서 기록한다
            err = exc
        observed, code = classify(err)
        rows.append({"name": c.name, "expected": c.expected, "observed": observed, "code": code, "match": "일치" if observed == c.expected else "불일치"})
    return rows


def render(rows: list[dict[str, str]], region: str, when: datetime, skipped: list[str]) -> str:
    ok = sum(1 for r in rows if r["match"] == "일치")
    lines = [f"# L2 T1 재구성 — 정책 검증 ({region}, {when:%Y-%m-%d %H:%M} UTC)", "",
             "실제 AWS에서 허용 기대 13건·거부 기대 10건(스냅샷 대상이 없으면 거부 9건)을 시도한 결과다. 계정 번호·자원 ID는 기록하지 않았다. "
             "원본(서울 11-19)과의 차이는 `l2_policy_check.py` 머리글을 본다.", "",
             "| 시도 | 기대 | 관측 | AWS 응답 | 일치 |", "|---|---|---|---|---|"]
    lines += [f"| {r['name']} | {r['expected']} | {r['observed']} | {r['code']} | {'✅' if r['match'] == '일치' else '❌'} |" for r in rows]
    lines += ["", f"**{ok}/{len(rows)} 기대와 일치.**" + (f" 건너뜀: {', '.join(skipped)}." if skipped else ""),
              "", "허용 기대의 `NoSuchEntity`·`ResourceNotFoundException`·`DryRunOperation`은 '권한은 통과했고 대상이 없거나 시험 모드'라는 뜻이다.",
              "정책을 방금 바꿨다면 서비스별로 1~3분 뒤에 반영되므로 몇 분 기다린 뒤 다시 잰다(11-19 서울 관측).", ""]
    return "\n".join(lines)


def main(argv: list[str] | None = None, aws: Any | None = None) -> None:
    """argv·aws는 실행기(l2_run_all)가 한 세션을 공유해 부를 때 쓴다. 단독 실행이면 둘 다 비어 있고 명령줄·환경 설정을 따른다."""
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=None, help="기본: results/l2_policy_check<리전 꼬리표>.md")
    a = ap.parse_args(argv)
    aws = aws or session_from_env()
    aws.require_valid()
    s, region = aws.session, aws.region
    snaps = [x["SnapshotId"] for x in s.client("ec2").describe_snapshots(OwnerIds=["self"], Filters=[{"Name": "tag:env", "Values": ["test"]}])["Snapshots"]]
    probe_state: dict[str, Any] = {}
    cases = build_cases(s, region, snaps[0] if snaps else None, probe_state)
    skipped = [] if snaps else ["스냅샷 삭제(실제 ID) — env=test 스냅샷이 없어 대상 없음"]
    iam = s.client("iam")
    rows: list[dict[str, str]] | None = None
    cleanup_failed: str | None = None
    try:
        rows = run_cases(cases)
    finally:
        if rows is None and probe_state.get("create_attempted"):                  # 중간에 끊겼다 — 사용자가 만들어졌을 수 있으니 정리를 시도하고 알린다
            ok, detail = cleanup_probe_user(iam, probe_state.get("user", PROBE_USER))
            print(("중단됨: " if ok else "중단됨, 정리 필요: ") + detail)
    if any(r["name"] == "IAM 사용자 생성" and r["observed"] != "DENY" and r["code"] != "EntityAlreadyExists" for r in rows):   # 이름 충돌(EntityAlreadyExists)은 이번 호출이 만든 게 아니므로 지우지 않는다    # 허용됐거나 응답이 유실돼 판정 불가(OTHER)여도 사용자가 만들어졌을 수 있다 — 지우고 지워졌는지 확인한다
        ok, detail = cleanup_probe_user(iam, probe_state.get("user", PROBE_USER))
        rows.append({"name": "정리 확인: 탐침 IAM 사용자", "expected": "삭제됨", "observed": "삭제됨" if ok else "남아 있음/확인 불가", "code": detail[:90], "match": "일치" if ok else "불일치"})
        if not ok:
            cleanup_failed = detail
    text = re.sub(r"\d{12}", "<ACCT>", render(rows, region, datetime.now(UTC), skipped))
    out_path = Path(a.out or f"results/l2_policy_check{result_suffix(region)}.md")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(text, encoding="utf-8")
    print(text)
    if cleanup_failed:                                                             # 삭제 실패를 숨기지 않는다 — 시험 전체를 실패로 끝낸다
        raise ProbeCleanupError(f"실패: 탐침 사용자가 정리되지 않았다. {cleanup_failed}")
    mismatched = [r["name"] for r in rows if r["match"] != "일치"]
    if mismatched:                                                                 # 결과 파일은 이미 기록했다. 불일치가 있으면 성공으로 끝내지 않는다(실행기는 여기서 멈추고 다음 변경 시험으로 가지 않는다)
        raise PolicyMismatchError(f"실패: 정책 불일치 {len(mismatched)}건 — {', '.join(mismatched)[:160]}")


if __name__ == "__main__":
    try:
        main()
    except (ProbeCleanupError, PolicyMismatchError) as exc:   # 단독 실행에서만 종료 코드로 바꾼다(실행기는 예외를 요약에 담는다)
        raise SystemExit(str(exc))
