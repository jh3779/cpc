"""#340 최종 평가의 점검, 원장 초기화, 시작 행 기록, 실행 명령."""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import subprocess
import sys
import time
from collections.abc import Callable, Mapping, Sequence
from decimal import Decimal
from pathlib import Path

import httpx

from . import natural_language_experiment_ledger as ledgers
from .natural_language_final_eval import (
    FINAL_RESULTS_DIR, frozen_files, load_final_inputs, run_final_evaluation, settings_match,
)
from .natural_language_tuning import TUNING_BUDGET


class _Denied(Exception):
    """CLI에서 정한 고정 문구만 담는다."""


class _Parser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        # argparse의 원래 오류는 인자 값을 출력할 수 있다.
        raise _Denied("인자가 올바르지 않습니다. --help를 확인하세요.")


def _git(*args: str) -> str:
    return subprocess.check_output(
        ("git", "-C", str(Path(__file__).resolve().parent), *args),
        text=True, stderr=subprocess.DEVNULL, timeout=5,
    )


def _git_probe(inputs: Path) -> tuple[str, bool]:
    """(HEAD, 깨끗함). 입력 파일이 그 커밋에 들어 있지 않으면 실패한다."""
    _git("ls-files", "--error-unmatch", str(inputs.resolve()))
    return _git("rev-parse", "HEAD").strip(), not _git("status", "--porcelain", "--untracked-files=all")


def main(
    argv: Sequence[str], env: Mapping[str, str], *,
    transport: httpx.MockTransport | None = None,
    git_probe: Callable[[Path], tuple[str, bool]] | None = None,
    clock: Callable[[], float] = time.monotonic,
) -> int:
    parser = _Parser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("init-ledger")
    for name in ("preflight", "start", "run"):
        command = commands.add_parser(name)
        command.add_argument("--inputs", type=Path, required=True)
        command.add_argument("--evaluation-id", required=True)
        if name == "run":
            command.add_argument("--confirm", required=True)
            count_cost = command.add_mutually_exclusive_group(required=True)
            count_cost.add_argument("--count-free-confirmed", help="계량 무료를 확인한 메모")
            count_cost.add_argument("--count-cost-waiver", help="계량 비용을 확인하지 못한 채 실행하는 승인 근거")

    try:
        args = parser.parse_args(argv)
        if args.command == "init-ledger":
            ledgers.ExperimentCallLedger(340).initialize()
            print("원장 초기화 완료")
            return 0
        try:
            version, _ = load_final_inputs(args.inputs.read_bytes())
            files = frozen_files(args.inputs)
        except (OSError, ValueError):
            raise _Denied("입력·정답 파일 검증에 실패했습니다.") from None
        if not settings_match():
            raise _Denied("지시문 또는 스키마가 확정한 값과 다릅니다.")
        try:
            sha, clean = (git_probe or _git_probe)(args.inputs)
            if not re.fullmatch(r"[0-9a-f]{40}", sha) or clean is not True:
                raise ValueError
        except (OSError, subprocess.SubprocessError, ValueError, TypeError):
            raise _Denied("커밋된 입력 파일과 깨끗한 작업 트리가 필요합니다.") from None
        token = f"{sha[:8]}-{files['inputs'][:8]}"
        ledger = ledgers.ExperimentCallLedger(340)

        if args.command == "preflight":
            evaluations, reservations, generations, pending = ledger.history()
            started = evaluations.get(args.evaluation_id)
            maximum = 121 * TUNING_BUDGET.maximum_cost_usd()
            print(f"코드 SHA: {sha}")
            print(f"입력 버전: {version}")
            for name, value in files.items():
                print(f"{name}: {value}")
            start_matches = started is not None and started["files"] == files and started["commit"] == sha
            print("시작 행: " + ("일치" if start_matches else "없음" if started is None else "불일치"))
            print(f"이 평가 ID의 예약: {reservations.get(args.evaluation_id, 0)}")
            print(f"생성 예약 누계: {generations}/121")
            print("미확정 예약: " + ("있음" if pending else "없음"))
            print(f"생성 121회 최대 비용: ${Decimal(maximum.numerator) / Decimal(maximum.denominator):f}")
            print("계량은 비용을 예약하지 않습니다.")
            print(f"실행 확인 토큰: {token}")
            return 0
        if args.command == "start":
            ledger.start_evaluation(args.evaluation_id, files, sha)
            print("시작 행 기록 완료")
            return 0

        key = env.get("OPENAI_API_KEY", "")
        if not key.strip():
            raise _Denied("OPENAI_API_KEY가 없습니다.")
        if args.confirm != token:
            raise _Denied("실행 확인 토큰이 일치하지 않습니다.")
        if args.count_cost_waiver is None:
            cost_status, evidence = "confirmed_free", args.count_free_confirmed.strip()
        else:
            cost_status, evidence = "waived_unknown", args.count_cost_waiver.strip()
        if not evidence:
            raise _Denied("계량 비용 확인 메모 또는 승인 근거가 비어 있습니다.")
        if any(key in value for value in (evidence, args.evaluation_id, str(args.inputs))):
            raise _Denied("실행 인자에 키가 포함돼 있습니다.")
        result = asyncio.run(run_final_evaluation(
            api_key=key, code_sha=sha, evaluation_id=args.evaluation_id, inputs_path=args.inputs,
            results_dir=FINAL_RESULTS_DIR.expanduser(), transport=transport, clock=clock,
            run_context={"code_sha": sha, "count_cost_status": cost_status, "count_cost_evidence": evidence},
        ))
    except _Denied as exc:
        print(f"실행 거부: {exc}")
        return 1
    except ledgers.ExperimentCallDenied as exc:
        print(f"실행 거부: {exc}")
        return 1
    except (OSError, ValueError, RecursionError):
        print("실행 중단: 로컬 파일 상태를 확인하세요.")
        return 2

    print(json.dumps(result.summary))
    print(f"계량 비용 상태: {cost_status}")
    print(f"중단 사유: {result.stopped_reason or '없음'}")
    print(f"결과 파일: {result.result_path}")
    return 0 if result.stopped_reason is None else 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:], os.environ))
