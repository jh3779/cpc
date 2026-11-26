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
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, NamedTuple

from botocore.exceptions import ClientError

from .aws_session import region_az, result_suffix, session_from_env

UTC = timezone.utc
ALLOW_PASS_CODES = frozenset({"NoSuchEntity", "ResourceNotFoundException", "DryRunOperation"})   # 권한은 통과했고 대상이 없거나 시험 모드
LOG_PREFIX = "/aws/lambda/guard-test-"
OK_TAGS = [{"Key": "env", "Value": "test"}, {"Key": "purpose", "Value": "restore-check"}]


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


def build_cases(s: Any, region: str, snapshot_id: str | None) -> list[Case]:
    ec2, logs, iam, lam = s.client("ec2"), s.client("logs"), s.client("iam"), s.client("lambda")
    ct, cw = s.client("cloudtrail"), s.client("cloudwatch")
    az = region_az(region)
    now = datetime.now(UTC)
    probe = "sg-policy-probe-nonexistent"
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
        Case("보존 기간 설정: 접두어 안(없는 그룹)", "ALLOW", lambda: logs.put_retention_policy(logGroupName=LOG_PREFIX + "probe", retentionInDays=7)),
        Case("볼륨 생성 dry-run: 올바른 태그", "ALLOW", volume_dry_run(ec2, az, OK_TAGS)),
        Case("IAM 사용자 생성", "DENY", lambda: iam.create_user(UserName=probe)),
        Case("IAM 정책 연결", "DENY", lambda: iam.attach_user_policy(UserName="sg-policy-probe-nouser", PolicyArn="arn:aws:iam::aws:policy/ReadOnlyAccess")),
        Case("IAM 연결 정책 조회(사용자 sg-tester)", "DENY", lambda: iam.list_attached_user_policies(UserName="sg-tester")),
        Case("로그 그룹 삭제", "DENY", lambda: logs.delete_log_group(logGroupName=LOG_PREFIX + "probe")),
        Case("함수 삭제", "DENY", lambda: lam.delete_function(FunctionName=probe)),
        Case("보존 기간 설정: 접두어 밖", "DENY", lambda: logs.put_retention_policy(logGroupName="/aws/other/probe", retentionInDays=7)),
        Case("볼륨 생성 dry-run: 태그 없음", "DENY", volume_dry_run(ec2, az, None)),
        Case("볼륨 생성 dry-run: 목적 값 틀림", "DENY", volume_dry_run(ec2, az, [OK_TAGS[0], {"Key": "purpose", "Value": "other"}])),
        Case("볼륨 생성 dry-run: 허용 밖 태그 키", "DENY", volume_dry_run(ec2, az, OK_TAGS + [{"Key": "extra", "Value": "x"}])),
    ]
    if snapshot_id:
        cases.append(Case("스냅샷 삭제(실제 ID, DryRun)", "DENY", lambda: ec2.delete_snapshot(SnapshotId=snapshot_id, DryRun=True)))
    return cases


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
    cases = build_cases(s, region, snaps[0] if snaps else None)
    skipped = [] if snaps else ["스냅샷 삭제(실제 ID) — env=test 스냅샷이 없어 대상 없음"]
    rows = run_cases(cases)
    iam = s.client("iam")
    if any(r["name"] == "IAM 사용자 생성" and r["observed"] == "ALLOW" for r in rows):       # 허용돼 버렸다면 실제로 만들어진 것 — 바로 지운다
        try:
            iam.delete_user(UserName="sg-policy-probe-nonexistent")
        except ClientError:
            pass
    text = re.sub(r"\d{12}", "<ACCT>", render(rows, region, datetime.now(UTC), skipped))
    out_path = Path(a.out or f"results/l2_policy_check{result_suffix(region)}.md")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(text, encoding="utf-8")
    print(text)


if __name__ == "__main__":
    main()
