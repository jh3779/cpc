"""L2 실행기 — **MFA 코드를 한 번만 입력**하고 실제 AWS 시험 여러 개를 한 세션으로 이어서 실행한다.

왜: 시험 역할은 MFA를 요구하고 임시 자격은 최대 1시간이다. 스크립트마다 따로 실행하면 그때마다 코드를 입력해야 한다. 이 실행기는 세션을 한 번 만들어
순서대로 각 시험에 넘긴다(각 시험 스크립트는 단독으로도 그대로 실행된다).

안전 규칙(DEC-006)
- **승인**: `--approve`(또는 `SERVER_GUARD_ALLOW_REAL_AWS=1`)가 없으면 MFA 코드를 묻기 전에 중단한다.
- **역할·MFA 설정 필수**: `SERVER_GUARD_ROLE_ARN`·`SERVER_GUARD_MFA_SERIAL`이 비어 있으면(설정 파일을 불러오지 않은 경우 등) **세션을 만들기 전에** 중단한다. 기본 AWS 자격으로는 실행하지 않는다.
- **실제 변경이 있는 시험(demo·leftovers·idle) 앞에서는 매번 확인**을 묻는다(y를 입력해야 진행). 읽기·DryRun 시험(survey·policy)은 묻지 않는다.
- 시험은 항상 **읽기 → DryRun → 변경** 순서로 실행하고, 하나가 실패하면 **그 뒤는 실행하지 않는다**.
- 각 시험 시작 전에 임시 자격의 남은 시간을 확인한다(5분 미만이면 중단). 키·MFA 코드는 기록하거나 출력하지 않는다.

사용: `PYTHONPATH=src python -m server_guard.l2_run_all --approve [--steps survey,policy,demo] [--encrypted]`
"""
from __future__ import annotations

import argparse
import time
from dataclasses import dataclass
from datetime import timedelta
from typing import Any, Callable, Mapping, Sequence

from .aws_session import SessionConfigError, config_from_env, create_session

STEPS = ("survey", "policy", "demo", "leftovers", "idle")       # 실행 순서(읽기 → DryRun → 변경)
DEFAULT_STEPS = ("survey", "policy", "demo")
CHANGES = {                                                     # 실제 변경이 있는 시험과 확인 문구
    "demo": "시험 볼륨 1개를 만들고 백업·복원 검사·삭제까지 실행합니다(실제 변경, 스냅샷 1개가 남음).",
    "leftovers": "남은 로그 그룹·역할의 탐지와, 보존 기간이 없는(무기한) 로그 그룹의 7일 설정까지 실행합니다(실제 변경, 7일보다 오래된 기록은 삭제되며 이미 보존 기간이 있는 그룹은 건드리지 않음. 변경 범위는 IAM이 `/aws/lambda/guard-test-*` 그룹으로만 제한하며, 다른 사람이 같은 계정에서 로그 그룹을 동시에 바꾸고 있을 때는 y를 하지 마세요(AWS는 조건부 쓰기를 지원하지 않아 다시 읽은 직후 바뀌면 덮어쓸 수 있음)). 계정에 7일 이상 분리된 env=test 볼륨이 있으면 그 볼륨의 백업·삭제 시도도 포함됩니다(삭제는 IAM이 시험 임시 볼륨 외에는 거부).",
    "idle": "서버를 켜고 중지·시작을 시험합니다(실제 변경, 크레딧 소모).",
}
# 시험이 끝까지 가려면 임시 자격이 **최장 소요 시간 이상** 남아 있어야 한다(중간에 만료되면 정리 호출도 실패한다). 기본 5분, 오래 걸릴 수 있는 시험은 더 길게.
DEMO_BASE = timedelta(minutes=25)                               # 백업 완료 대기 최대 10분 + 복원 검사 대기 최대 10분(파이프라인이 각각 기다린다) + 정리·기록 여유 5분
STEP_MARGIN = {"demo": DEMO_BASE + timedelta(seconds=900), "leftovers": timedelta(minutes=10), "idle": timedelta(minutes=20)}   # demo 기본은 CloudTrail 대기 기본값(900초)까지 합쳐 40분


def step_margin(name: str, opts: argparse.Namespace | None = None) -> timedelta:
    if name == "demo" and opts is not None:                       # CloudTrail 대기(--trail-wait)만큼 더해, 늘리면 그만큼 더 남아 있어야 한다
        return DEMO_BASE + timedelta(seconds=max(0, int(getattr(opts, "trail_wait", 900))))
    if name == "idle" and opts is not None:                       # 방치 판정 대기(--idle-minutes) + 여유
        return timedelta(minutes=getattr(opts, "idle_minutes", 5) + 15)
    return STEP_MARGIN.get(name, timedelta(minutes=5))


LABELS = {"survey": "읽기 점검(l2_survey)", "policy": "정책 23건(l2_policy_check)", "demo": "통합 흐름(l2_demo)",
          "leftovers": "잔존물(l2_leftovers)", "idle": "방치 신호(l2_idle)"}


class StepError(ValueError):
    """시험 이름이 틀렸다."""


def parse_steps(text: str | None) -> tuple[str, ...]:
    """`survey,policy,demo` → 순서가 정리된 튜플. 비어 있으면 기본(survey,policy,demo). 모르는 이름은 거부한다."""
    if not text:
        return DEFAULT_STEPS
    names = [n.strip() for n in text.split(",") if n.strip()]
    bad = [n for n in names if n not in STEPS]
    if bad or not names:
        raise StepError(f"모르는 시험: {bad or text!r} (가능: {', '.join(STEPS)})")
    return tuple(s for s in STEPS if s in names)                 # 입력 순서와 무관하게 안전한 순서로


def with_policy_first(steps: Sequence[str]) -> tuple[tuple[str, ...], bool]:
    """변경 시험(통합 흐름·잔존물·방치)이 들어 있는데 정책 검사(`policy`)가 없으면 **정책 검사를 자동으로 더한다**(DEC-006 ⑥).
    잘못 연결된 정책을 모른 채 실제 변경으로 가지 않게 하려는 것이다. 순서는 항상 `STEPS` 순서(읽기 → 정책 → 변경)이고, 정책 검사에서 불일치가 나오면 이후 시험은 시작하지 않는다.
    (더했는지 여부)를 함께 돌려줘 안내 문구에 쓴다."""
    if "policy" in steps or not any(s in CHANGES for s in steps):
        return tuple(steps), False
    return tuple(s for s in STEPS if s in set(steps) | {"policy"}), True


def step_funcs() -> dict[str, Callable[[Any, argparse.Namespace], None]]:
    """시험 이름 → 실행 함수. 각 함수는 (세션, 옵션)을 받아 해당 스크립트의 main을 같은 세션으로 부른다."""
    from . import l2_demo, l2_idle, l2_leftovers, l2_policy_check, l2_survey
    return {
        "survey": lambda aws, a: l2_survey.main([], aws=aws),
        "policy": lambda aws, a: l2_policy_check.main([], aws=aws),
        "demo": lambda aws, a: l2_demo.main((["--encrypted"] if a.encrypted else []) + ["--trail-wait", str(a.trail_wait)], aws=aws),
        "leftovers": lambda aws, a: l2_leftovers.main([], aws=aws),
        "idle": lambda aws, a: l2_idle.main(["--idle-minutes", str(a.idle_minutes)], aws=aws),
    }


def _ask(message: str) -> bool:
    return input(f"{message} 계속할까요? (y/N): ").strip().lower() in ("y", "yes")


@dataclass
class StepResult:
    name: str
    status: str            # 완료 | 실패 | 건너뜀(확인 거부) | 실행 안 함
    seconds: float = 0.0
    detail: str = ""


def run_steps(steps: Sequence[str], aws: Any, opts: argparse.Namespace, *, funcs: Mapping[str, Callable] | None = None,
              confirm: Callable[[str], bool] = _ask, clock: Callable[[], float] = time.monotonic) -> list[StepResult]:
    """주어진 순서로 시험을 실행한다. 확인이 거부되거나 하나가 실패하면 나머지는 '실행 안 함'으로 남긴다."""
    funcs = funcs if funcs is not None else step_funcs()
    out: list[StepResult] = []
    stop = False
    for name in steps:
        if stop:
            out.append(StepResult(name, "실행 안 함"))
            continue
        try:
            aws.require_valid(margin=step_margin(name, opts))     # 이 시험의 최장 소요 시간만큼 임시 자격이 남지 않았으면 시작하지 않는다
        except Exception as exc:   # noqa: BLE001 — SessionExpired 포함, 이유만 남기고 중단
            out.append(StepResult(name, "실패", 0.0, f"{type(exc).__name__}: {exc}"))
            stop = True
            continue
        if name in CHANGES and not confirm(f"[{LABELS[name]}] {CHANGES[name]}"):
            out.append(StepResult(name, "건너뜀(확인 거부)"))
            stop = True
            continue
        try:
            aws.require_valid(margin=step_margin(name, opts))     # 확인을 기다리는 동안 시간이 흘렀을 수 있다 — 실행 직전에 다시 검사한다
        except Exception as exc:   # noqa: BLE001
            out.append(StepResult(name, "실패", 0.0, f"{type(exc).__name__}: {exc}"))
            stop = True
            continue
        t0 = clock()
        try:
            funcs[name](aws, opts)
        except (Exception, SystemExit) as exc:   # noqa: BLE001 — 어떤 오류든(시험 스크립트가 SystemExit로 끝나도) 기록하고 이후 시험은 멈춘다. 요약은 항상 출력된다
            out.append(StepResult(name, "실패", clock() - t0, f"{type(exc).__name__}: {str(exc)[:160]}"))
            stop = True
            continue
        out.append(StepResult(name, "완료", clock() - t0))
    return out


def summary(results: Sequence[StepResult]) -> str:
    lines = ["", "== 실행 요약 ==", f"{'시험':<28}{'상태':<16}{'시간':>8}  비고"]
    for r in results:
        lines.append(f"{LABELS[r.name]:<28}{r.status:<16}{r.seconds:>7.0f}s  {r.detail}")
    return "\n".join(lines)


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description="MFA 코드를 한 번만 입력하고 L2 시험을 이어서 실행한다(승인 필요).")
    ap.add_argument("--steps", default=None, help=f"실행할 시험(쉼표 구분, 기본 {','.join(DEFAULT_STEPS)}). 가능: {', '.join(STEPS)}")
    ap.add_argument("--approve", action="store_true", help="실제 AWS 호출 승인 표시(소유자의 명시 승인 뒤에만, DEC-006). 환경 변수 SERVER_GUARD_ALLOW_REAL_AWS=1도 같은 뜻")
    ap.add_argument("--encrypted", action="store_true", help="demo의 시험 볼륨을 암호화해서 만든다")
    ap.add_argument("--trail-wait", type=int, default=900, help="demo의 CloudTrail 지연 측정 최대 대기 초(기본 900)")
    ap.add_argument("--idle-minutes", type=int, default=5, help="idle의 방치 판정 분(기본 5)")
    ap.add_argument("--list", action="store_true", help="실행 계획만 보여 주고 끝낸다(AWS 호출·MFA 입력 없음)")
    return ap


def main(argv: list[str] | None = None, *, token_provider: Callable[[], str] | None = None, sts: Any | None = None,
         confirm: Callable[[str], bool] = _ask, funcs: Mapping[str, Callable] | None = None) -> int:
    a = build_parser().parse_args(argv)
    try:
        steps = parse_steps(a.steps)
    except StepError as exc:
        print(f"오류: {exc}")
        return 2
    steps, policy_added = with_policy_first(steps)
    config = config_from_env()
    print(f"계획: {' → '.join(LABELS[s] for s in steps)}  (리전 {config.region}, 역할 맡기 {'예' if config.role_arn else '아니오'})")
    missing = [name for name, value in (("SERVER_GUARD_ROLE_ARN", config.role_arn), ("SERVER_GUARD_MFA_SERIAL", config.mfa_serial),
                                              ("SERVER_GUARD_ACCOUNT_ID", config.expected_account)) if not value]
    if missing and not a.list:                                   # 설정 파일을 불러오지 않아 역할·MFA가 비면 기본 AWS 자격으로 실행되지 않게 세션 생성 전에 멈춘다(자동 리뷰 지적)
        print(f"중단: {', '.join(missing)} 설정이 없습니다 — 시험 계정의 MFA 역할과 승인 계정 번호로만 실행합니다. `source l2_env.sh` 했는지 확인하세요.")
        return 2
    if policy_added:
        print("안내: 변경 시험을 골랐으므로 정책 검사(23건, 읽기·DryRun·거부 시도)를 앞에 자동으로 더했습니다(DEC-006 ⑥). 정책이 기대와 다르면 이후 시험은 시작하지 않습니다.")
    changing = [s for s in steps if s in CHANGES]
    print("실제 변경이 있는 시험: " + (", ".join(LABELS[s] for s in changing) + " — 각각 실행 전에 확인을 묻습니다." if changing else "없음 (읽기·DryRun만 실행)"))
    if a.list:
        return 0
    try:
        aws = create_session(config, token_provider=token_provider, sts=sts, allow_real_calls=True if a.approve else None)
    except Exception as exc:   # noqa: BLE001 — RealCallNotApproved·SessionConfigError는 메시지에 키·코드가 없다
        print(f"중단: {type(exc).__name__}: {exc}")
        return 3 if not isinstance(exc, SessionConfigError) else 2
    results = run_steps(steps, aws, a, funcs=funcs, confirm=confirm)
    print(summary(results))
    return 0 if all(r.status == "완료" for r in results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
