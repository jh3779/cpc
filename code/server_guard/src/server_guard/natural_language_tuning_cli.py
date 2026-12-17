"""#342 조정 실험의 점검, 원장 초기화, 실행 명령."""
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
from dataclasses import asdict, dataclass
from decimal import Decimal
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryFile

import httpx

from .natural_language_client import generation_payload
from .natural_language_experiment_ledger import ExperimentCallDenied, ExperimentCallLedger
from .natural_language_experiment_scorer import experiment_input, grading_fingerprints
from .natural_language_tuning import (
    SERVICE_LIMIT_SECONDS, TUNING_BUDGET, TUNING_LEDGER_PATH, TUNING_MODEL, TUNING_RESULTS_DIR,
    TUNING_TIMEOUT_SECONDS,
)
from .natural_language_tuning_sample import (
    load_tuning_sample, run_tuning_sample, validate_approved_tuning_sample,
)

_MANIFEST_PATH = Path(__file__).resolve().parents[2] / "data" / "natural_language_tuning_sample_v1_2_manifest.json"


class _Denied(Exception):
    """CLI에서 정한 고정 문구만 담는다."""


class _Parser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        # argparse의 원래 오류는 인자 값을 출력할 수 있다.
        raise _Denied("인자가 올바르지 않습니다. --help를 확인하세요.")


def _git_probe() -> tuple[str, bool]:
    def read(*args: str) -> str:
        return subprocess.check_output(
            ("git", "-C", str(Path(__file__).resolve().parent), *args),
            text=True, stderr=subprocess.DEVNULL, timeout=5,
        )

    return read("rev-parse", "HEAD").strip(), bool(read(
        "status", "--porcelain", "--untracked-files=all",
    ))


@dataclass(frozen=True)
class _History:
    instructions: set[str]
    generated: set[str]
    pending: bool


def _history(path: Path) -> _History | None:
    if not path.exists():
        return None
    ledger = ExperimentCallLedger(342, path=path)
    # 예약과 같은 파서와 잠금으로 읽는다. CLI는 원장을 쓰지 않는다.
    with ledger._locked():
        _, _, _, pending, _, _, generations, counts, _ = ledger._read()
    return _History(generations.keys() | counts.keys(), set(generations), pending is not None)


def _settings(strict: bool) -> dict:
    request = experiment_input(TUNING_MODEL, "", strict=strict)
    request["reasoning"] = {"effort": "none"}
    generated = generation_payload(request, TUNING_BUDGET.max_output_tokens)
    return {key: value for key, value in generated.items() if key not in ("input", "instructions")}


def _sample_digest(path: Path) -> str:
    sample = load_tuning_sample(path)
    validate_approved_tuning_sample(sample)
    return sample.sha256


def _settings_sha256(settings: dict) -> str:
    canonical = json.dumps(settings, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return sha256(canonical.encode("utf-8")).hexdigest()


def _preflight(
    *, sha: str, dirty: bool | None, fingerprints: dict[str, str], token: str,
    key_present: bool, sample: Path | None, ledger_path: Path, results_dir: Path,
) -> int:
    print(f"코드 SHA: {sha or '확인 불가'}")
    print("작업 트리: " + ("확인 불가" if dirty is None else "변경 있음" if dirty else "깨끗함"))
    for name, value in fingerprints.items():
        print(f"{name}: {value}")
    a, b = _settings(False), _settings(True)
    print(f"A 요청 설정 SHA-256: {_settings_sha256(a)}")
    print(f"B 요청 설정 SHA-256: {_settings_sha256(b)}")
    a["text"]["format"]["strict"] = True
    print("strict만 다름: " + ("예" if a == b else "아니요"))
    print(f"승인 매니페스트 SHA-256: {sha256(_MANIFEST_PATH.read_bytes()).hexdigest()}")
    if sample is not None:
        try:
            print(f"표본 SHA-256 일치: {_sample_digest(sample)}")
        except (OSError, ValueError, RecursionError):
            print("표본 SHA-256 또는 승인 매니페스트 검증 실패")
    try:
        history = _history(ledger_path)
        state = "없음" if history is None else "이미 예약 있음" if history.instructions else "초기화됨"
    except (ExperimentCallDenied, OSError, ValueError):
        state = "확인 불가"
    print(f"원장: {state}")
    try:
        with TemporaryFile(dir=results_dir) as probe:
            probe.write(b"ok")
            probe.flush()
        writable = "가능"
    except OSError:
        writable = "불가"
    print(f"결과 폴더 쓰기: {writable}")
    maximum = 272 * TUNING_BUDGET.maximum_cost_usd()
    print(f"생성 272회 최대 비용: ${Decimal(maximum.numerator) / Decimal(maximum.denominator):f}")
    print("계량은 비용을 예약하지 않습니다.")
    print(f"응답 제한(실험): {TUNING_TIMEOUT_SECONDS}초 / 서비스 기준: {SERVICE_LIMIT_SECONDS}초")
    print("OPENAI_API_KEY: " + ("있음" if key_present else "없음"))
    print(f"실행 확인 토큰: {token or '확인 불가'}")
    return 0


def main(
    argv: Sequence[str], env: Mapping[str, str], *,
    transport: httpx.MockTransport | None = None,
    git_probe: Callable[[], tuple[str, bool]] | None = None,
    clock: Callable[[], float] = time.monotonic,
) -> int:
    parser = _Parser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("preflight").add_argument("--sample", type=Path)
    commands.add_parser("init-ledger")
    run = commands.add_parser("run")
    run.add_argument("--sample", type=Path, required=True)
    run.add_argument("--confirm", required=True)
    count_cost = run.add_mutually_exclusive_group(required=True)
    count_cost.add_argument("--count-free-confirmed", help="계량 무료를 확인한 메모")
    count_cost.add_argument("--count-cost-waiver", help="계량 비용을 확인하지 못한 채 실행하는 예외 승인 근거")
    run.add_argument("--second-run-notice")

    try:
        args = parser.parse_args(argv)
        ledger_path = TUNING_LEDGER_PATH.expanduser()
        results_dir = TUNING_RESULTS_DIR.expanduser()
        if args.command == "init-ledger":
            if ledger_path.exists():
                raise _Denied("원장이 이미 있습니다.")
            ExperimentCallLedger(342, path=ledger_path).initialize()
            print("원장 초기화 완료")
            return 0

        key = env.get("OPENAI_API_KEY", "")
        try:
            sha, dirty = (git_probe or _git_probe)()
            if not re.fullmatch(r"[0-9a-f]{40}", sha) or type(dirty) is not bool:
                raise ValueError
        except (OSError, subprocess.SubprocessError, ValueError, TypeError):
            sha, dirty = "", None
        fingerprints = grading_fingerprints()
        instructions = fingerprints["instructions_sha256"]
        token = f"{sha[:8]}-{instructions[:8]}" if sha else ""
        if args.command == "preflight":
            return _preflight(
                sha=sha, dirty=dirty, fingerprints=fingerprints, token=token,
                key_present=bool(key), sample=args.sample, ledger_path=ledger_path,
                results_dir=results_dir,
            )
        if not key.strip():
            raise _Denied("OPENAI_API_KEY가 없습니다.")
        if dirty is not False:
            raise _Denied("작업 트리에 변경이 있거나 Git 상태를 확인할 수 없습니다.")
        if args.confirm != token:
            raise _Denied("실행 확인 토큰이 일치하지 않습니다.")
        if args.count_cost_waiver is None:
            cost_status, evidence = "confirmed_free", args.count_free_confirmed.strip()
        else:
            cost_status, evidence = "waived_unknown", args.count_cost_waiver.strip()
        notice = args.second_run_notice.strip() if args.second_run_notice else None
        if not evidence:
            raise _Denied("계량 비용 확인 메모 또는 예외 승인 근거가 비어 있습니다.")
        if any(key in value for value in (
            evidence, notice or "", args.sample.name, str(ledger_path.resolve()), str(results_dir.resolve()),
        )):
            raise _Denied("실행 인자 또는 경로에 키가 포함돼 있습니다.")
        history = _history(ledger_path)
        if history is None:
            raise _Denied("원장이 초기화되지 않았습니다.")
        if instructions in history.instructions:
            raise _Denied("원장에 같은 지시문 해시의 예약이 있습니다.")
        if history.pending:
            raise _Denied("원장에 미확정 예약이 있습니다.")
        if len(history.generated) >= 2:
            raise _Denied("세 번째 지시문으로 실행할 수 없습니다.")
        if history.generated and not notice:
            raise _Denied("두 번째 지시문에는 --second-run-notice가 필요합니다.")
        try:
            digest = _sample_digest(args.sample)
        except (OSError, ValueError, RecursionError):
            raise _Denied("표본·승인 매니페스트 검증에 실패했습니다.") from None
    except _Denied as exc:
        print(f"실행 거부: {exc}")
        return 1
    except (ExperimentCallDenied, OSError, ValueError, RecursionError):
        print("실행 거부: 로컬 파일이나 원장 상태를 확인할 수 없습니다.")
        return 1

    try:
        result = asyncio.run(run_tuning_sample(
            api_key=key, sample_path=args.sample, expected_sha256=digest, ledger_path=ledger_path,
            results_dir=results_dir, transport=transport, clock=clock, run_context={
                "code_sha": sha, "count_cost_status": cost_status, "count_cost_evidence": evidence,
                "second_run_notice": notice,
            },
        ))
    except (ValueError, RecursionError):
        print("실행 거부: 표본·승인 매니페스트 검증에 실패했습니다.")
        return 1
    except Exception:
        print("실행 중단: 실행기 오류")
        return 2
    for label, score in (("A", result.comparison.score_a), ("B", result.comparison.score_b)):
        print(f"{label}: {json.dumps(asdict(score)) if score is not None else '비교 미완료'}")
    for label, times in (result.latency or {}).items():
        first, middle, longest = (
            "없음" if times[name] is None else f"{times[name]}ms"
            for name in ("first_generation_elapsed_ms", "median_elapsed_ms", "max_elapsed_ms")
        )
        print(
            f"{label} 응답 시간: 첫 생성 {first}, 중앙값 {middle}, 최대 {longest}, "
            f"{SERVICE_LIMIT_SECONDS}초 초과 {times['over_10s_count']}건 (생성 {times['calls']}회)"
        )
    print(f"계량 비용 상태: {cost_status}")
    print(f"중단 사유: {result.stopped_reason or '없음'}")
    print(f"결과 파일: {result.result_path}")
    return 0 if result.comparison.winner is not None else 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:], os.environ))
