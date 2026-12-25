"""읽기 전용 계정 점검 — "해야 할 이유"의 1차 근거를 **우리 팀 계정에서 직접** 채운다(타당성 조사 01의 제안).
외부 통계에는 '비운영 방치 자원'을 직접 잰 조사가 없다. 이 스크립트는 한 계정에서 다음 개수만 센다(자원 ID는 기본으로 기록하지 않는다):
 - 보존 기간이 없는 로그 그룹(만료 없음) 수와 저장 바이트
 - 어디에도 연결되지 않은 볼륨 수와 가장 오래된 생성 후 일수
 - 태그가 없는 인스턴스 수, 실행 중인 인스턴스 수
 - 삭제 취소 기능(EBS Recycle Bin)의 볼륨 규칙 유무(없으면 삭제는 영구 삭제)
읽기 전용 호출(describe·list)만 쓴다. 쓰기 호출은 하지 않는다. 자격증명은 프로필에서만 읽고 출력하지 않는다.
실행: AWS_PROFILE=<읽기 전용 프로필> PYTHONPATH=src python -m server_guard.l2_survey [--ids] [--out results/l2_survey.md]
n=1 계정의 관찰이며 일반화하지 않는다. 기록에는 계정 번호를 싣지 않는다."""
from __future__ import annotations

import argparse
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

from .safety_nets import rule_covers

UTC = timezone.utc


def _coverage(volume, rules) -> str:
    """규칙 목록만으로 복구를 약속하지 않는다. 삭제 게이트와 같은 태그 판정을 쓴다."""
    if rules is None:
        return "unknown"
    unknown = False
    for rule in rules:
        match = rule_covers(rule, volume)
        if match is False:
            continue
        days = rule.get("retention_days")
        if match is True and type(days) is int and days > 0 and rule.get("unit") == "DAYS":
            return "covered"
        unknown = True
    return "unknown" if unknown else "excluded"


def summarize(resources: Iterable[Any], now: datetime, rbin_rules: list[dict] | None, with_ids: bool = False) -> dict[str, Any]:
    """순수 함수 — 자원 목록과 Recycle Bin 규칙만 받아 개수를 센다(모의 환경으로 시험 가능)."""
    resources = list(resources)
    inst = [r for r in resources if r.kind == "instance"]
    vols = [r for r in resources if r.kind == "volume"]
    logs = [r for r in resources if r.kind == "log_group"]
    snaps = [r for r in resources if r.kind == "snapshot"]
    detached = [v for v in vols if v.attached_to is None and v.state == "available"]
    attached = sum(v.state == "in-use" and isinstance(v.attached_to, str) and bool(v.attached_to.strip()) for v in vols)
    coverage = [_coverage(v, rbin_rules) for v in detached]
    no_retention = [g for g in logs if g.retention_days is None]
    out: dict[str, Any] = {
        "instances_total": len(inst),
        "instances_running": sum(1 for i in inst if i.state == "running"),
        "instances_no_tags": sum(1 for i in inst if not i.tags),
        "volumes_total": len(vols),
        "volumes_attachment_unknown": len(vols) - len(detached) - attached,
        "detached_coverage": {key: coverage.count(key) for key in ("covered", "excluded", "unknown")},
        "volumes_detached": len(detached),
        "volumes_detached_oldest_days": max(((now - v.created_at).days for v in detached), default=None),
        "snapshots_total": len(snaps),
        "snapshots_env_test": sum(1 for x in snaps if x.tags.get("env") == "test"),
        "log_groups_total": len(logs),
        "log_groups_no_retention": len(no_retention),
        "log_groups_no_retention_bytes": sum(g.stored_bytes for g in no_retention),
        "recycle_bin": ("unknown" if rbin_rules is None else
                        ("volume_rule" if any(r.get("resource_type") == "EBS_VOLUME" for r in rbin_rules) else "no_volume_rule")),
    }
    if with_ids:
        out["ids"] = {"volumes_detached": sorted(v.id for v in detached), "log_groups_no_retention": sorted(g.id for g in no_retention)}
    return out


def render(s: dict[str, Any], when: datetime) -> str:
    def pct(a: int, b: int) -> str:
        return f"{a}/{b}" + (f" ({100 * a / b:.0f}%)" if b else "")
    rb = {"volume_rule": "볼륨 규칙 있음", "no_volume_rule": "**볼륨 규칙 없음(삭제하면 영구 삭제)**",
          "unknown": "규칙 목록 조회 불가"}[s["recycle_bin"]]
    days = s["volumes_detached_oldest_days"]
    oldest = f", 가장 오래된 것 생성 후 {days}일" if days is not None else ""        # 연결 안 된 볼륨이 없으면 값이 없다("None일"로 찍지 않는다)
    disclosure = "요청에 따라 아래에 자원 ID를 기록했다." if "ids" in s else "자원 ID·계정 번호는 기록하지 않았다."
    lines = [f"# 읽기 전용 계정 점검 — {when:%Y-%m-%d %H:%M}(UTC)", "",
             f"한 계정(n=1)의 관찰이다. 일반화하지 않는다. 읽기 전용 호출만 썼다. {disclosure}", "",
             "| 항목 | 값 |", "|---|---|",
             f"| 보존 기간 없는(만료 없음) 로그 그룹 | {pct(s['log_groups_no_retention'], s['log_groups_total'])}, 저장 {s['log_groups_no_retention_bytes']:,} 바이트 |",
             f"| 어디에도 연결되지 않은 볼륨 | {pct(s['volumes_detached'], s['volumes_total'])}{oldest} |",
             f"| 스냅샷(이 계정 소유, 시험이 남긴 것 확인용) | {s['snapshots_total']}개 (env=test {s['snapshots_env_test']}개) |",
             f"| 태그 없는 인스턴스 | {pct(s['instances_no_tags'], s['instances_total'])} |",
             f"| 실행 중인 인스턴스 | {pct(s['instances_running'], s['instances_total'])} |",
             f"| EBS Recycle Bin | {rb} |", ""]
    if s.get("volumes_attachment_unknown"):
        lines.insert(-1, f"| 연결 상태 미확인 볼륨 | {s['volumes_attachment_unknown']}개 (미연결 집계에서 제외) |")
    scope = s.get("detached_coverage")
    if scope is not None:
        lines.insert(-1, f"| 미연결 볼륨의 휴지통 규칙 | 적용 확인 {scope['covered']}개 · 미적용 {scope['excluded']}개 · 미확인 {scope['unknown']}개 |")
    if "ids" in s:
        lines += ["## 자원 ID(요청 시에만 기록)", "", f"- 연결 안 된 볼륨: {', '.join(s['ids']['volumes_detached']) or '-'}",
                  f"- 보존 없는 로그 그룹: {', '.join(s['ids']['log_groups_no_retention']) or '-'}", ""]
    lines += ["해석 한계: '연결 안 됨'과 '보존 없음'은 정리 대상이라는 뜻이 아니다(조사 03 지적: 미연결 ≠ 삭제해도 안전). 이 개수는 **문제의 존재 증거 1건**이지 빈도 통계가 아니다.", ""]
    return "\n".join(lines)


def main(argv: list[str] | None = None, aws: Any | None = None) -> None:
    """argv·aws는 실행기(l2_run_all)가 한 세션을 공유해 부를 때 쓴다. 단독 실행이면 둘 다 비어 있고 명령줄·환경 설정을 따른다."""
    from .aws_session import result_suffix, session_from_env
    from .boto3_cloud import Boto3Cloud
    ap = argparse.ArgumentParser()
    ap.add_argument("--ids", action="store_true", help="자원 ID도 기록한다(기본은 개수만)")
    ap.add_argument("--out", default=None, help="기본: results/l2_survey.md(서울) 또는 results/l2_survey_<리전>.md")
    a = ap.parse_args(argv)
    aws = aws or session_from_env()                      # 리전·역할·MFA는 SERVER_GUARD_* 설정(aws_session.py 머리글)
    aws.require_valid()
    cloud = Boto3Cloud(aws.region, session=aws.session)
    now = datetime.now(UTC)
    inv = cloud.list_inventory(["instance", "volume", "log_group", "snapshot"])
    try:
        rules: list[dict] | None = cloud.recycle_bin_rules()
    except Exception:
        rules = None
    md = re.sub(r"\d{12}", "<ACCT>", render(summarize(inv, now, rules, a.ids), now))
    out_path = Path(a.out or f"results/l2_survey{result_suffix(aws.region)}.md")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(md, encoding="utf-8")
    print(md)


if __name__ == "__main__":
    main()
