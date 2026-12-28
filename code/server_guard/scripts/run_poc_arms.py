"""#417 PoC 0안·1안을 저장소의 합성 사례(`tests/data/poc/cases`)에 차례로 돌려 결과 JSON을 남긴다.

code/server_guard 안에서 실행한다. 있는 결과는 덮어쓰지 않고, 하나라도 이미 있으면 아무 사례도 돌리지 않는다.
0안(호출 없음):  python scripts/run_poc_arms.py arm0 --out <폴더> [--plain] [--cases 01 02 …]
1안(실제 LLM):   python scripts/run_poc_arms.py arm1 --arm0 <0안 결과 폴더> --out <폴더> --model <모델> --max-calls <승인받은 수> --audit-log <파일>

- 결과의 `commit`은 지금 체크아웃한 커밋이다. 코드나 사례에 커밋하지 않은 변경이 있으면 돌리지 않는다.
- 0안은 ① `analyze_stack`과 ④ `detect_build`를 연결한다. `--plain`이면 연결하지 않는다(실행기의 기본값).
- 1안은 0안의 결과 파일에서 시작한다. 규칙 단계를 다시 돌리지 않으므로, 0안을 돌린 뒤 코드나 사례가 바뀌었으면 거절한다.
- 1안은 작업별 상한을 승인받은 뒤에만 돌린다(D-032). 상한은 감사 파일에 적힌 요청 수로 세므로, 다시 돌릴 때도 같은 파일을 쓴다.
- 1안은 이 저장소의 합성 사례만 보낸다. 다른 폴더를 받는 인자는 없다.
- 사례마다 새 프로세스로 돌린다(최대 메모리가 프로세스의 최고값이라서). 호출 상한이나 감사 기록 문제로 멈춘 사례가 나오면 다음 사례로 가지 않는다.
"""
from __future__ import annotations

import argparse
import fcntl
import json
import multiprocessing
import os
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
MEASURED = ("src", "tests/data/poc/cases")                                # 판정을 바꾸는 것: 규칙과 사례


def _git(*args: str) -> subprocess.CompletedProcess[str]:
    # git 훅 안에서 돌면 GIT_DIR 등이 다른 저장소를 가리킬 수 있다
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    return subprocess.run(["git", "-C", str(ROOT), *args], capture_output=True, text=True, env=env, check=False)


def _commit() -> str:
    """지금 돌리는 규칙과 사례의 커밋. 커밋한 그대로가 아니면 멈춘다."""
    head = _git("rev-parse", "HEAD")
    changed = _git("status", "--porcelain", "--untracked-files=all", "--", *MEASURED, "scripts/run_poc_arms.py")
    if head.returncode or changed.returncode:
        raise SystemExit("git 커밋을 확인하지 못해 돌리지 않는다")
    if changed.stdout.strip():
        raise SystemExit(f"커밋하지 않은 변경이 있어 돌리지 않는다:\n{changed.stdout.rstrip()}")
    return head.stdout.strip()


def _cases(wanted: list[str] | None) -> list[str]:
    known = sorted(path.name for path in CASE_ROOT.iterdir() if path.is_dir() and not path.is_symlink())
    unknown = set(wanted or ()) - set(known)
    if unknown:
        raise SystemExit(f"없는 사례: {', '.join(sorted(unknown))}")
    return list(dict.fromkeys(wanted or known))


def _rule_record(folder: str, case: str, commit: str) -> dict:
    """1안이 이어받을 0안 결과. 다른 사례의 것이거나 그 뒤로 규칙·사례가 바뀌었으면 멈춘다."""
    path = Path(folder) / f"{case}_arm0.json"
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
        found = record["case_id"], record["arm"], str(record["commit"])
    except (OSError, ValueError, LookupError, TypeError) as exc:
        raise SystemExit(f"{path}: 0안 결과를 읽지 못했다({type(exc).__name__})") from None
    if found[:2] != (case, 0):
        raise SystemExit(f"{path}: 사례 {case}의 0안 결과가 아니다")
    if _git("diff", "--quiet", "--end-of-options", found[2], commit, "--", *MEASURED).returncode:
        raise SystemExit(f"{path}: 0안을 돌린 커밋과 지금의 규칙·사례가 다르다. 0안부터 다시 돌린다")
    return record


def run_case(args: argparse.Namespace, case: str, commit: str) -> None:
    root = CASE_ROOT / case
    if args.arm == "arm0":
        tools = {} if args.plain else {"build": detect_build, "inspect_stack": analyze_stack}
        record = run_arm0(root, case_id=case, commit=commit, **tools)
    else:
        rules = _rule_record(args.arm0, case, commit)
        chat = Chat(load_key(), args.model, args.max_calls, args.audit_log, max_output_tokens=args.max_output_tokens)
        record = run_arm1(rules, root, chat, synthetic_case=True)
    write_record(args.out, record)


def _in_new_process(args: argparse.Namespace, case: str, commit: str) -> bool:
    child = multiprocessing.get_context("spawn").Process(target=run_case, args=(args, case, commit))
    child.start()
    child.join()
    return child.exitcode == 0


def _positive(text: str) -> int:
    value = int(text)
    if value < 1:
        raise argparse.ArgumentTypeError("1 이상이어야 한다")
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
    once.add_argument("--arm0", required=True, type=_filled, help="0안 결과 폴더")
    once.add_argument("--model", required=True, type=_filled)
    once.add_argument("--max-calls", required=True, type=_positive, help="승인받은 전체 요청 수(재시도 포함)")
    once.add_argument("--max-output-tokens", type=_positive, default=4000)
    once.add_argument("--audit-log", required=True, type=_filled, help="요청을 세는 파일. 다시 돌릴 때도 같은 파일을 쓴다")
    return parser.parse_args(argv)


def _run_all(args: argparse.Namespace, cases: list[str], commit: str) -> int:
    taken = [str(path) for case in cases if os.path.lexists(path := Path(args.out) / f"{case}_{args.arm}.json")]
    if taken:
        raise SystemExit(f"이미 있는 결과라 돌리지 않는다: {', '.join(taken)}")
    for case in cases:
        if not _in_new_process(args, case, commit):
            print(f"{case}: 실행하지 못해 멈춘다", file=sys.stderr)
            return 1
        record = json.loads((Path(args.out) / f"{case}_{args.arm}.json").read_text(encoding="utf-8"))
        codes = [error["code"] for error in record["errors"]]
        print(f"{case}: {record['run_status']} {codes or ''}".rstrip())
        if set(codes) & set(NOT_COMPARED):
            print("호출 상한이나 감사 기록 문제다. 누적 요청 수를 확인하기 전에는 이어서 돌리지 않는다", file=sys.stderr)
            return 1
    return 0


def main(argv: list[str] | None = None) -> int:
    args = _parse(argv)
    cases, commit = _cases(args.cases), _commit()
    if args.arm == "arm1":                                                # 한 사례라도 준비가 안 됐으면 첫 요청 전에 멈춘다
        load_key()
        for case in cases:
            _rule_record(args.arm0, case, commit)
    Path(args.out).mkdir(parents=True, exist_ok=True)
    folder = os.open(args.out, os.O_RDONLY)
    try:                                                                  # 같은 폴더에 쓰는 실행이 둘이면 한쪽은 호출한 결과를 저장하지 못한다
        fcntl.flock(folder, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return _run_all(args, cases, commit)
    except BlockingIOError:
        raise SystemExit(f"{args.out}: 다른 실행이 쓰고 있다") from None
    finally:
        os.close(folder)


if __name__ == "__main__":
    raise SystemExit(main())
