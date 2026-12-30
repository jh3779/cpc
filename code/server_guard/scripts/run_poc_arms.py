"""#417 PoC 0안·1안을 저장소의 합성 사례(`tests/data/poc/cases`)에 차례로 돌려 결과 JSON을 남긴다.

code/server_guard 안에서 실행한다. 있는 결과는 덮어쓰지 않고, 하나라도 이미 있으면 아무 사례도 돌리지 않는다.
0안(호출 없음):  python scripts/run_poc_arms.py arm0 --out <폴더> [--plain] [--cases 01 02 …]
1안(실제 LLM):   python scripts/run_poc_arms.py arm1 --out <폴더> --model <모델> --max-calls <승인받은 수> --audit-log <파일>
                 --case-max-calls <수> --case-max-tokens <수> --case-max-cost <USD> --price-in <USD> --price-out <USD> [--cases …]

- 사례는 디스크의 폴더가 아니라 **지금 체크아웃한 커밋**에서 꺼내 쓴다. 커밋하지 않은 파일은 읽지도 보내지도 않는다.
- 결과의 `commit`은 그 커밋이다. 코드나 사례에 커밋하지 않은 변경이 있으면 돌리지 않는다.
- 0안은 ① `analyze_stack`, ③ `analyze_env_db`, ④ `detect_build`를 연결한다. ②와 시작 명령은 실행기에 들어 있다. `--plain`이면 연결하지 않는다(실행기의 기본값).
- 1안은 같은 실행에서 모든 사례의 0안을 먼저 돌려 저장하고, 그 결과에서 시작한다. 예전 0안 결과를 받지 않으므로 규칙이나 사례가
  다른 결과와 섞이지 않고, 결과를 저장할 수 없는 폴더라면 첫 요청 전에 멈춘다.
- 1안은 작업별 상한을 승인받은 뒤에만 돌린다(D-032). 상한은 감사 파일에 적힌 요청 수로 세므로, 다시 돌릴 때도 같은 파일을 쓴다.
- 1안은 사례마다 새 예산(`poc_budget.Budget`)으로 돌린다. 상한과 가격(토큰 100만 개당)은 기본값이 없다. 상한에 닿은 사례는 그 이유를 적고
  다음 사례로 간다. 토큰·비용은 응답을 받은 뒤에 세므로 요청 하나가 상한을 넘을 수 있고, 여러 사례의 합계는 막지 않는다.
- 1안은 이 저장소의 합성 사례만 보낸다. 다른 폴더를 받는 인자는 없다.
- 사례마다 새 프로세스로 돌린다(최대 메모리가 프로세스의 최고값이라서). 호출 상한이나 감사 기록 문제로 멈춘 사례가 나오면 다음 사례로 가지 않는다.
"""
from __future__ import annotations

import argparse
import fcntl
import io
import json
import math
import multiprocessing
import os
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from server_guard.build_rules import detect_build  # noqa: E402
from server_guard.db_env import analyze_env_db  # noqa: E402
from server_guard.llm_arm import is_audit_file, load_key  # noqa: E402
from server_guard.llm_responses import ResponsesChat  # noqa: E402
from server_guard.poc_budget import Budget  # noqa: E402
from server_guard.poc_collect import NOT_COMPARED  # noqa: E402
from server_guard.poc_runner import run_arm0, run_arm1, write_record  # noqa: E402
from server_guard.stack import analyze_stack  # noqa: E402

CASES = "tests/data/poc/cases"
MEASURED = ("src", CASES, "scripts/run_poc_arms.py")   # 판정을 바꾸는 것


def _git(*args: str) -> subprocess.CompletedProcess[bytes]:
    # git 훅 안에서 돌면 GIT_DIR 등이 다른 저장소를 가리킬 수 있다
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    return subprocess.run(["git", "-C", str(ROOT), *args], capture_output=True, env=env, check=False)


def _commit() -> str:
    """지금 돌리는 규칙과 사례의 커밋. 커밋한 그대로가 아니면 멈춘다."""
    head = _git("rev-parse", "HEAD")
    changed = _git("status", "--porcelain", "--untracked-files=all", "--", *MEASURED)
    if head.returncode or changed.returncode:
        raise SystemExit("git 커밋을 확인하지 못해 돌리지 않는다")
    if changed.stdout.strip():
        raise SystemExit(f"커밋하지 않은 변경이 있어 돌리지 않는다:\n{changed.stdout.decode().rstrip()}")
    return head.stdout.decode().strip()


def _export(commit: str, folder: Path) -> Path:
    """그 커밋의 사례를 꺼낸다."""
    packed = _git("archive", commit, CASES)
    if packed.returncode:
        raise SystemExit("커밋에서 사례를 꺼내지 못했다")
    with tarfile.open(fileobj=io.BytesIO(packed.stdout)) as archive:
        archive.extractall(folder, filter="data")
    return folder.resolve() / CASES


def _cases(root: Path, wanted: list[str] | None) -> list[str]:
    known = sorted(path.name for path in root.iterdir() if path.is_dir() and not path.is_symlink())
    unknown = set(wanted or ()) - set(known)
    if unknown:
        raise SystemExit(f"커밋에 없는 사례: {', '.join(sorted(unknown))}")
    return list(dict.fromkeys(wanted or known))


def run_case(args: argparse.Namespace, arm: int, root: Path, case: str, commit: str) -> None:
    if arm == 0:
        tools = {} if args.plain else {"build": detect_build, "inspect_env": analyze_env_db, "inspect_stack": analyze_stack}
        record = run_arm0(root / case, case_id=case, commit=commit, **tools)
    else:
        budget = Budget(args.case_max_calls, args.case_max_tokens, args.case_max_cost, args.price_in, args.price_out)
        chat = ResponsesChat(load_key(), args.model, args.max_calls, args.audit_log, budget=budget, max_output_tokens=args.max_output_tokens)
        record = run_arm1(_read(args, 0, case), root / case, chat, synthetic_case=True)
    write_record(args.out, record)


def _result(args: argparse.Namespace, arm: int, case: str) -> Path:
    return Path(args.out) / f"{case}_arm{arm}.json"


def _read(args: argparse.Namespace, arm: int, case: str) -> dict:
    return json.loads(_result(args, arm, case).read_text(encoding="utf-8"))


def _inside(file: str, folder: str) -> bool:
    """링크를 풀어 본 위치가 그 폴더이거나 그 안인가. 이름이 아니라 실제 폴더로 비교한다."""
    place = Path(os.path.realpath(file))
    return any(step.exists() and step.samefile(folder) for step in (place, *place.parents))


def _in_new_process(*args: object) -> bool:
    child = multiprocessing.get_context("spawn").Process(target=run_case, args=args)
    child.start()
    child.join()
    return child.exitcode == 0


def _positive(text: str) -> int:
    value = int(text)
    if value < 1:
        raise argparse.ArgumentTypeError("1 이상이어야 한다")
    return value


def _amount(text: str) -> float:
    value = float(text)
    if not math.isfinite(value) or value <= 0:                            # 가격이 0이면 비용 상한에 닿지 않는다
        raise argparse.ArgumentTypeError("0보다 큰 수여야 한다")
    return value


def _filled(text: str) -> str:
    if not text.strip():                                                  # 감사 파일이 비면 상한을 사례마다 0부터 센다
        raise argparse.ArgumentTypeError("비어 있으면 안 된다")
    return text


def _parse(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="#417 PoC 0안·1안을 합성 사례에 돌린다.")
    arms = parser.add_subparsers(dest="arm", required=True)
    rules, once = arms.add_parser("arm0"), arms.add_parser("arm1")
    for arm in (rules, once):
        arm.add_argument("--out", required=True, type=_filled)
        arm.add_argument("--cases", nargs="+", help="기본: 저장소에 있는 사례 전부")
    rules.add_argument("--plain", action="store_true", help="새 도구를 연결하지 않는다")
    once.set_defaults(plain=False)
    once.add_argument("--model", required=True, type=_filled)
    once.add_argument("--max-calls", required=True, type=_positive, help="승인받은 전체 요청 수(재시도 포함)")
    once.add_argument("--case-max-calls", required=True, type=_positive, help="사례 하나의 요청 상한(재시도 포함)")
    once.add_argument("--case-max-tokens", required=True, type=_positive, help="사례 하나의 입력+출력 토큰 상한")
    once.add_argument("--case-max-cost", required=True, type=_amount, help="사례 하나의 비용 상한(USD)")
    once.add_argument("--price-in", required=True, type=_amount, help="입력 토큰 100만 개의 가격(USD)")
    once.add_argument("--price-out", required=True, type=_amount, help="출력 토큰 100만 개의 가격(USD)")
    once.add_argument("--max-output-tokens", type=_positive, default=4000)
    once.add_argument("--audit-log", required=True, type=_filled, help="요청을 세는 .jsonl 파일. 결과 폴더 밖에 두고, 다시 돌릴 때도 같은 파일을 쓴다")
    return parser.parse_args(argv)


def _spent(record: dict) -> str:
    """1안 한 사례가 쓴 양. 사용량을 받지 못한 요청이 있으면 토큰과 비용은 모른다."""
    usage, stop = record["usage"], record["stop_reason"]
    parts = [f"멈춘 이유 {stop}"] if stop else []
    parts.append(f"호출 {'모름' if usage['calls'] is None else usage['calls']}")
    if usage["cost_usd"] is not None:
        parts += [f"토큰 {usage['input_tokens']}+{usage['output_tokens']}", f"비용 {usage['cost_usd']:.6f} USD"]
    if usage["unmeasured_calls"]:
        parts.append(f"사용량을 받지 못한 요청 {usage['unmeasured_calls']}건")
    return "".join(f" · {part}" for part in parts)


def _run_all(args: argparse.Namespace, root: Path, cases: list[str], commit: str) -> int:
    arms = (0,) if args.arm == "arm0" else (0, 1)
    taken = [str(path) for arm in arms for case in cases if os.path.lexists(path := _result(args, arm, case))]
    if taken:
        raise SystemExit(f"이미 있는 결과라 돌리지 않는다: {', '.join(taken)}")
    for arm in arms:                                                      # 0안을 모두 저장한 뒤에야 첫 요청을 보낸다
        for case in cases:
            if not _in_new_process(args, arm, root, case, commit):
                print(f"{case} {arm}안: 실행하지 못해 멈춘다", file=sys.stderr)
                return 1
            record = _read(args, arm, case)
            codes = [error["code"] for error in record["errors"]]
            print(f"{case} {arm}안: {record['run_status']} {codes or ''}".rstrip() + (_spent(record) if arm else ""))
            if set(codes) & set(NOT_COMPARED):
                print("호출 상한이나 감사 기록 문제다. 누적 요청 수를 확인하기 전에는 이어서 돌리지 않는다", file=sys.stderr)
                return 1
    return 0


def main(argv: list[str] | None = None) -> int:
    args = _parse(argv)
    commit = _commit()
    if args.arm == "arm1":
        load_key()                                                        # 키가 없으면 아무것도 쓰지 않는다
    with tempfile.TemporaryDirectory() as folder:
        root = _export(commit, Path(folder))
        cases = _cases(root, args.cases)
        Path(args.out).mkdir(parents=True, exist_ok=True)
        out = os.open(args.out, os.O_RDONLY)
        try:                                                              # 같은 폴더에 쓰는 실행이 둘이면 한쪽은 호출한 결과를 저장하지 못한다
            fcntl.flock(out, fcntl.LOCK_EX | fcntl.LOCK_NB)
            if args.arm == "arm1" and _inside(args.audit_log, args.out):  # 결과 파일과 같은 이름이면 요청 기록이 결과를 망가뜨린다
                raise SystemExit(f"{args.audit_log}: 감사 파일은 결과 폴더 밖에 둔다")
            if args.arm == "arm1" and not is_audit_file(args.audit_log):
                raise SystemExit(f"{args.audit_log}: 감사 파일은 .jsonl이어야 하고, 이미 있으면 요청 기록이 들어 있어야 한다. 앞선 요청을 적은 파일이면 "
                                 "그대로 두고, 새 경로와 앞선 요청 수를 뺀 --max-calls로 실행한다")
            return _run_all(args, root, cases, commit)
        except BlockingIOError:
            raise SystemExit(f"{args.out}: 다른 실행이 쓰고 있다") from None
        finally:
            os.close(out)


if __name__ == "__main__":
    raise SystemExit(main())
