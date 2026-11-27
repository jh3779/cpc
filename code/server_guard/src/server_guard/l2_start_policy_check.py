"""시작용 IAM 정책 검증(S0 B7) — **실제 AWS의 정책 시뮬레이터**로 사례표(`start_policy_cases.CASES`)를 대조한다. 합격 판정은 이쪽이다(로컬 판정기는 사전 점검).

- 읽기 전용이다: `iam:SimulateCustomPolicy`는 정책 JSON을 계산만 하고 **자원을 만들거나 바꾸지 않는다**. 그래도 실제 AWS 호출이므로 소유자 승인 표시가 필요하다
  (`SERVER_GUARD_ALLOW_START_AWS=1` 또는 `--approve`).
- **소유자 자격으로 실행한다**: 시작용 역할·정리용 역할은 `iam:Simulate*`가 거부돼 있다(정리용 v03 `DenyIamWrites`, 시작용 `DenyIdentityEscalation`). 소유자의 IAM 사용자 프로파일
  (`SERVER_GUARD_AWS_PROFILE`)에 `iam:SimulateCustomPolicy` 권한이 있어야 한다. 역할 맡기·MFA를 쓰지 않는다.
- 승인한 시험 계정(`SERVER_GUARD_ACCOUNT_ID`)과 호출자 계정이 같을 때만 실행한다(번호는 출력하지 않는다).
- 기대와 어긋난 사례가 하나라도 있으면 합격이 아니다 — 정책을 고치고 다시 돌린다(기준을 낮추지 않는다).

실행: PYTHONPATH=src python -m server_guard.l2_start_policy_check [--approve] [--policy 경로]"""
from __future__ import annotations

import argparse
import json
import os
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

import boto3
from botocore.exceptions import BotoCoreError, ClientError

from .aws_session import ENV_ACCOUNT, ENV_ALLOW_START, ENV_PROFILE, RealCallNotApproved, SessionConfigError, resolve_region
from .l2_demo import mask
from .start_policy_cases import CASES, REGION, Case

DEFAULT_POLICY = Path("docs/design/policies/IAM정책-시작용-v01.json")
LIST_KEYS = frozenset({"aws:TagKeys"})            # 목록 형식으로 넘기는 문맥 키


@dataclass(frozen=True)
class Outcome:
    case: Case
    decision: str                                # AWS가 돌려준 값(allowed·explicitDeny·implicitDeny) 또는 오류 설명
    ok: bool


def to_context_entries(context: dict[str, list[str]]) -> list[dict[str, Any]]:
    ctx = {"aws:RequestedRegion": [REGION], **context}
    return [{"ContextKeyName": k, "ContextKeyValues": list(v), "ContextKeyType": "stringList" if k in LIST_KEYS else "string"} for k, v in ctx.items()]


def run_cases(simulate: Callable[[Case], str], cases: list[Case] = CASES) -> list[Outcome]:
    """`simulate(case)`는 `allowed | explicitDeny | implicitDeny` 중 하나를 돌려준다. 허용은 `allow`, 나머지는 `deny`로 보고 기대와 비교한다."""
    out: list[Outcome] = []
    for c in cases:
        try:
            dec = simulate(c)
        except (ClientError, BotoCoreError) as exc:
            code = exc.response.get("Error", {}).get("Code", "") if isinstance(exc, ClientError) else type(exc).__name__
            out.append(Outcome(c, f"error:{code}", False))
            continue
        got = "allow" if dec == "allowed" else "deny"
        out.append(Outcome(c, dec, got == c.expect))
    return out


def make_simulator(iam: Any, policy: dict[str, Any]) -> Callable[[Case], str]:
    doc = json.dumps(policy)

    def simulate(case: Case) -> str:
        resp = iam.simulate_custom_policy(PolicyInputList=[doc], ActionNames=[case.action], ResourceArns=[case.resource],
                                          ContextEntries=to_context_entries(case.context))
        return resp["EvaluationResults"][0]["EvalDecision"]

    return simulate


def report_markdown(outcomes: list[Outcome], *, started: datetime) -> str:
    bad = [o for o in outcomes if not o.ok]
    rows = [f"| {o.case.id} | `{o.case.action}` | {o.case.expect} | {o.decision} | {'✅' if o.ok else '❌'} | {o.case.note} |" for o in outcomes]
    return "\n".join([
        "# 시작용 IAM 정책 검증 — 정책 시뮬레이터 (S0 B7)", "",
        f"실행 {started:%Y-%m-%d %H:%M}(UTC). 읽기 전용 계산이고 자원을 만들거나 바꾸지 않았다. 계정 번호는 기록하지 않았다.", "",
        f"**결과: {len(outcomes) - len(bad)}/{len(outcomes)} 일치 — {'합격 ✅' if not bad else '합격 아님 ❌'}**", "",
        "| 번호 | 동작 | 기대 | AWS 판정 | 일치 | 설명 |", "|---|---|---|---|---|---|", *rows, "",
        "한계: 보안 그룹 아웃바운드 포트(443)와 역할 신뢰 정책의 주체는 IAM 조건 키가 없어 이 표가 다루지 않는다(게이트·생성 뒤 재확인의 몫).", ""])


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="시작용 IAM 정책을 정책 시뮬레이터로 검증(읽기 전용, 소유자 승인 뒤에만)")
    ap.add_argument("--approve", action="store_true", help=f"{ENV_ALLOW_START}=1과 같은 승인 표시")
    ap.add_argument("--policy", default=str(DEFAULT_POLICY))
    args = ap.parse_args(argv)
    if not (args.approve or os.environ.get(ENV_ALLOW_START) == "1"):
        raise RealCallNotApproved(f"실제 AWS(읽기 전용 정책 계산) 호출이다 — 소유자의 명시 승인 뒤 {ENV_ALLOW_START}=1(또는 --approve)로 실행한다")
    account = os.environ.get(ENV_ACCOUNT)
    if not account or not account.isdigit() or len(account) != 12:
        raise SessionConfigError(f"{ENV_ACCOUNT}(승인한 시험 계정 번호 12자리)가 필요하다")
    region = resolve_region()
    policy = json.loads(Path(args.policy).read_text(encoding="utf-8"))
    session = boto3.Session(profile_name=os.environ.get(ENV_PROFILE) or None, region_name=region)
    if session.client("sts").get_caller_identity()["Account"] != account:
        raise SessionConfigError("호출자 계정이 승인한 시험 계정과 다르다 — 프로파일 설정을 확인한다")
    started = datetime.now(timezone.utc)
    outcomes = run_cases(make_simulator(session.client("iam"), policy))
    out = Path("results")
    out.mkdir(exist_ok=True)
    (out / "l2_start_policy.md").write_text(report_markdown(outcomes, started=started), encoding="utf-8")
    bad = [o for o in outcomes if not o.ok]
    print(mask(f"{len(outcomes) - len(bad)}/{len(outcomes)} 일치 → results/l2_start_policy.md"))
    for o in bad:
        print(mask(f"  어긋남 {o.case.id} {o.case.action}: 기대 {o.case.expect}, AWS {o.decision} — {o.case.note}"))
    return 0 if not bad else 1


if __name__ == "__main__":
    raise SystemExit(main())
