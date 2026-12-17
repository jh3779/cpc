"""승인 역할 판정(`approval_roles.py`)의 변조 시험 — 일부러 틀리게 바꾼 사본에서 시험이 실패하는지 확인한다(WBS 5.1).

사용법(`code/server_guard`에서):
    python scripts/mutation_approval_roles.py              # 16가지 변조를 돌리고, 살아남은 변조가 있으면 종료 코드 1
    python scripts/mutation_approval_roles.py --markdown   # 변조 목록(바꾸기 전후)을 문서용 마크다운으로 출력

저장소의 파일은 바꾸지 않는다. 임시 폴더에 판정 모듈과 시험 파일만 복사해 그 안에서 한 곳씩 바꾸고 시험을 돌린다.
변조의 정의(`MUTANTS`)가 이 시험의 정본이며, 문서 `docs/06_qa-release/승인-역할-판정-시험-기준-20261217.md`의 목록은 `--markdown` 출력이다.
바꾸기 전 문장이 모듈에서 정확히 한 번 나오지 않으면(모듈이 바뀌어 변조가 낡았다는 뜻) 시험을 돌리지 않고 종료 코드 2로 멈춘다.
같은 변조를 해시 시드 여러 개로 돌려, **모든 시드에서 실패할 때만** 잡았다고 본다 — 판정이 집합의 순서(`next(iter(members))`)에 기대면 시드에 따라
시험이 우연히 통과하거나 실패할 수 있고, 운 좋게 잡힌 변조를 합격으로 세지 않기 위해서다.
"""
from __future__ import annotations

import argparse
import os
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SEEDS = tuple(str(n) for n in range(8))                # 해시 시드(`PYTHONHASHSEED`) — 집합 순서가 달라지는 경우를 덮는다
MODULE = ROOT / "src" / "server_guard" / "approval_roles.py"
TEST = ROOT / "tests" / "test_approval_roles.py"


@dataclass(frozen=True)
class Mutant:
    label: str
    before: str
    after: str


MUTANTS: tuple[Mutant, ...] = (
    Mutant("본인 승인 거부를 끈다",
           '    if approver == requester:\n        return _deny("self_approval")',
           '    if False:\n        return _deny("self_approval")'),
    Mutant("1인 팀 판정을 팀원 수 대신 승인자 수로 한다",
           "    if len(roster.members) == 1:",
           "    if len(approvers) == 1:"),
    Mutant("유일한 승인자일 때 팀원이면 누구나 결정한다",
           "        if approver in deciders:",
           "        if approver in roster.members:"),
    Mutant("Discord 연결 검사를 건너뛴다",
           '    if not linked:\n        return _hold("discord_not_linked")',
           '    if False:\n        return _hold("discord_not_linked")'),
    Mutant("연결 값을 `True`가 아닌 참값으로도 인정한다",
           "linked = discord_linked(approver) is True",
           "linked = bool(discord_linked(approver))"),
    Mutant("승인자 문자열을 소문자·공백 제거로 정규화한다",
           "    if not isinstance(requester, str)",
           "    approver = approver.strip().lower() if isinstance(approver, str) else approver\n    if not isinstance(requester, str)"),
    Mutant("떠난 승인자도 승인자로 센다",
           "    approvers = roster.approvers & roster.members ",
           "    approvers = roster.approvers "),
    Mutant("결정자가 없을 때 보류 대신 승인한다",
           '            return _hold("no_independent_decider")',
           '            return RoleDecision("approve", "admin_decision", "관리자 결정")'),
    Mutant("결정자가 없을 때 보류 대신 거부한다",
           '            return _hold("no_independent_decider")',
           '            return _deny("no_independent_decider")'),
    Mutant("Discord 확인 중 예외를 연결됨으로 처리한다",
           '        return _hold("discord_unreadable")',
           "        linked = True"),
    Mutant("빈 신원 검사를 없앤다",
           "    if not isinstance(requester, str) or not isinstance(approver, str) or not requester or not approver:",
           "    if not isinstance(requester, str) or not isinstance(approver, str):"),
    Mutant("팀원이 아닌 관리자도 결정자로 센다",
           "deciders = (roster.admins & roster.members) - {requester}",
           "deciders = roster.admins - {requester}"),
    Mutant("1인 팀에서 팀 밖 사람도 본인 승인한다",
           "        if requester == sole and approver == sole:",
           "        if True:"),
    Mutant("팀 밖 요청자를 허용한다",
           '    if requester not in roster.members:\n        return _deny("requester_not_a_member")',
           '    if False:\n        return _deny("requester_not_a_member")'),
    Mutant("1인 팀의 승인자 지정 조건을 없앤다",
           "        if sole not in approvers:",
           "        if False:"),
    Mutant("승인자 목록 밖 사람도 일반 승인한다",
           '    if approver in approvers:\n        return RoleDecision("approve", "approved"',
           '    if True:\n        return RoleDecision("approve", "approved"'),
)


def _run_tests(module_text: str, seed: str) -> tuple[bool, list[str]]:
    """임시 폴더에 (변조된) 모듈과 시험 파일만 놓고 주어진 해시 시드로 시험을 돌린다. (통과 여부, 실패한 시험 이름들)."""
    with tempfile.TemporaryDirectory(prefix="mutation-approval-roles-") as tmp:
        work = Path(tmp)
        package = work / "src" / "server_guard"
        package.mkdir(parents=True)
        (package / "__init__.py").write_text("", encoding="utf-8")
        (package / "approval_roles.py").write_text(module_text, encoding="utf-8")
        (work / "tests").mkdir()
        (work / "tests" / TEST.name).write_text(TEST.read_text(encoding="utf-8"), encoding="utf-8")
        (work / "pytest.ini").write_text("[pytest]\npythonpath = src\n", encoding="utf-8")
        env = {"PATH": os.environ.get("PATH", ""), "PYTHONDONTWRITEBYTECODE": "1", "PYTHONHASHSEED": seed}
        done = subprocess.run(
            [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "-rf", f"tests/{TEST.name}"],
            cwd=work, env=env, capture_output=True, text=True, timeout=120, check=False,
        )
    failed = sorted({line.removeprefix("FAILED ").split(" - ")[0].split("::")[-1].split("[")[0]
                     for line in done.stdout.splitlines() if line.startswith("FAILED ")})
    return done.returncode == 0, failed


def _markdown() -> str:
    parts = []
    for number, mutant in enumerate(MUTANTS, 1):
        parts.append(f"**{number}. {mutant.label}**\n\n```diff\n"
                     + "".join(f"-{line.rstrip()}\n" for line in mutant.before.split("\n"))
                     + "".join(f"+{line.rstrip()}\n" for line in mutant.after.split("\n"))
                     + "```\n")
    return "\n".join(parts)


def main() -> int:
    parser = argparse.ArgumentParser(description="승인 역할 판정 변조 시험")
    parser.add_argument("--markdown", action="store_true", help="변조 목록을 마크다운으로 출력하고 끝낸다(시험은 돌리지 않는다)")
    if parser.parse_args().markdown:
        print(_markdown())
        return 0

    original = MODULE.read_text(encoding="utf-8")
    for number, mutant in enumerate(MUTANTS, 1):
        if original.count(mutant.before) != 1 or mutant.before == mutant.after:
            print(f"변조 {number}({mutant.label})의 바꾸기 전 문장이 모듈에서 정확히 한 번 나오지 않습니다 — 변조 정의를 고치세요.")
            return 2
    for seed in SEEDS:
        passed, failed = _run_tests(original, seed)
        if not passed:
            print(f"변조하지 않은 모듈에서 시험이 실패합니다(비교 기준이 깨졌습니다, 해시 시드 {seed}): {', '.join(failed)}")
            return 2

    survivors = 0
    for number, mutant in enumerate(MUTANTS, 1):
        mutated = original.replace(mutant.before, mutant.after)
        runs = {seed: _run_tests(mutated, seed) for seed in SEEDS}
        missed = [seed for seed, (passed, _) in runs.items() if passed]
        survivors += bool(missed)
        names = sorted({name for _, failed in runs.values() for name in failed})
        status = "CAUGHT  " if not missed else ("SEED-DEPENDENT" if len(missed) < len(SEEDS) else "SURVIVED")
        note = f" (통과한 해시 시드: {', '.join(missed)})" if missed else ""
        print(f"{status} {number:2d}. {mutant.label}{note}" + (f" => {', '.join(names)}" if names else ""))
    print(f"살아남은 변조 {survivors}개 / {len(MUTANTS)}개 (해시 시드 {len(SEEDS)}개 모두에서 실패해야 잡은 것으로 센다)")
    return 1 if survivors else 0


if __name__ == "__main__":
    sys.exit(main())
