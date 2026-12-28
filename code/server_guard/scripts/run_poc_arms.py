"""#417 PoC 0안·1안을 저장소의 합성 사례(`tests/data/poc/cases`)에 차례로 돌려 결과 JSON을 남긴다.

code/server_guard 안에서 실행한다. 결과 폴더는 새로 만들며, 있는 결과는 덮어쓰지 않는다.
0안(호출 없음):  python scripts/run_poc_arms.py arm0 --commit <SHA> --out <폴더> [--plain]
1안(실제 LLM):   python scripts/run_poc_arms.py arm1 --arm0 <0안 결과 폴더> --out <폴더> --model <모델> --max-calls <승인받은 수> --audit-log <파일>

- 0안은 ① `analyze_stack`과 ④ `detect_build`를 연결한다. `--plain`이면 연결하지 않는다(실행기의 기본값).
- 1안은 0안의 결과 파일에서 시작한다. 규칙 단계를 다시 돌리지 않아 두 방식이 같은 규칙 결과를 본다.
- 1안은 작업별 상한을 승인받은 뒤에만 돌린다(D-032). 상한은 감사 파일에 적힌 요청 수로 세므로, 다시 돌릴 때도 같은 파일을 쓴다.
- 1안은 이 저장소의 합성 사례만 보낸다. 다른 폴더를 받는 인자는 없다.
- 사례마다 새 프로세스로 돌린다(최대 메모리가 프로세스의 최고값이라서). 호출 상한이나 감사 기록 문제로 멈춘 사례가 나오면 다음 사례로 가지 않는다.
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from server_guard.build_rules import detect_build  # noqa: E402
from server_guard.llm_arm import Chat, load_key  # noqa: E402
from server_guard.poc_collect import NOT_COMPARED  # noqa: E402
from server_guard.poc_runner import run_arm0, run_arm1, write_record  # noqa: E402
from server_guard.stack import analyze_stack  # noqa: E402

CASE_ROOT = ROOT / "tests" / "data" / "poc" / "cases"


def run_case(args: argparse.Namespace) -> dict:
    root = CASE_ROOT / args.case
    if args.arm == "arm0":
        tools = {} if args.plain else {"build": detect_build, "inspect_stack": analyze_stack}
        return run_arm0(root, case_id=args.case, commit=args.commit, **tools)
    record0 = json.loads((Path(args.arm0) / f"{args.case}_arm0.json").read_text(encoding="utf-8"))
    chat = Chat(load_key(), args.model, args.max_calls, args.audit_log, max_output_tokens=args.max_output_tokens)
    return run_arm1(record0, root, chat, synthetic_case=True)


def _cases(args: argparse.Namespace) -> list[str]:
    known = sorted(path.name for path in CASE_ROOT.iterdir() if path.is_dir())
    unknown = set(args.cases or ()) - set(known)
    if unknown:
        raise SystemExit(f"없는 사례: {', '.join(sorted(unknown))}")
    return args.cases or known


def _positive(text: str) -> int:
    value = int(text)
    if value < 1:
        raise argparse.ArgumentTypeError("1 이상이어야 한다")
    return value


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    parser = argparse.ArgumentParser(description="#417 PoC 0안·1안을 합성 사례에 돌린다.")
    arms = parser.add_subparsers(dest="arm", required=True)
    rules, once = arms.add_parser("arm0"), arms.add_parser("arm1")
    for arm in (rules, once):
        arm.add_argument("--out", required=True)
        arm.add_argument("--cases", nargs="+", help="기본: 저장소에 있는 사례 전부")
        arm.add_argument("--case", help=argparse.SUPPRESS)                 # 아래에서 띄우는 자식 프로세스용
    rules.add_argument("--commit", required=True, help="규칙과 사례를 고정한 커밋")
    rules.add_argument("--plain", action="store_true", help="새 도구를 연결하지 않는다")
    once.add_argument("--arm0", required=True, help="0안 결과 폴더")
    once.add_argument("--model", required=True)
    once.add_argument("--max-calls", required=True, type=_positive, help="승인받은 전체 요청 수(재시도 포함)")
    once.add_argument("--max-output-tokens", type=_positive, default=4000)
    once.add_argument("--audit-log", required=True, help="요청을 세는 파일. 다시 돌릴 때도 같은 파일을 쓴다")
    args = parser.parse_args(argv)

    if args.case:
        write_record(args.out, run_case(args))
        return 0
    for case in _cases(args):
        done = subprocess.run([sys.executable, str(Path(__file__).resolve()), *argv, "--case", case], check=False)
        if done.returncode:
            print(f"{case}: 실행하지 못해 멈춘다", file=sys.stderr)
            return 1
        record = json.loads((Path(args.out) / f"{case}_{args.arm}.json").read_text(encoding="utf-8"))
        codes = [error["code"] for error in record["errors"]]
        print(f"{case}: {record['run_status']} {codes or ''}".rstrip())
        if set(codes) & set(NOT_COMPARED):
            print("호출 상한이나 감사 기록 문제다. 누적 요청 수를 확인하기 전에는 이어서 돌리지 않는다", file=sys.stderr)
            return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
