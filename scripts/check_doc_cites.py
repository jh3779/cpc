#!/usr/bin/env python3
"""마크다운 문서의 `파일:줄` 인용을 현재 파일과 다시 대조한다(표준 라이브러리만 사용, 읽기 전용).

  python3 scripts/check_doc_cites.py docs/03_safety-systems/보안-점검-최소판-v1-20261219.md [--root 저장소_뿌리]

- 인라인 코드(`…`)로 적힌 `경로:줄` · `경로:시작-끝` · 경로 없는 `:줄`만 인용으로 본다. 코드 블록(```) 안은 보지 않는다.
- 경로 약칭: SG/ = code/server_guard/src/server_guard/ · T/ = code/server_guard/tests/ · P/ = docs/02_technical-design/policies/ · R/ = code/server_guard/results/ (보안 점검 문서의 약칭). 그 밖은 저장소 뿌리 기준 경로.
- 경로 없는 `:줄`은 **같은 문장·같은 표 칸 안에서 바로 앞에 나온 경로**만 물려받는다(문장 끝 `. `·`; `·`표 칸 `|`·줄바꿈에서 끊긴다). 물려받을 경로가 없으면 오류다 — 다른 파일로 잘못 연결하지 않는다.
- 저장소 뿌리 밖(`../`·절대 경로·밖을 가리키는 심볼릭 링크)과 git 무시 목록의 파일은 읽기 전에 오류로 멈추고 내용을 출력하지 않는다.
- 범위 인용은 시작 줄과 끝 줄을 모두 출력한다. 없는 파일·0줄·거꾸로 된 범위·파일 끝을 넘는 줄은 오류다.
- 출력은 `문서줄 | 파일:줄 | 그 줄의 앞 90자`. 마지막에 「인용 N곳 · 오류 M곳」. 오류가 있으면 종료 코드 1.
사람이 할 일: 출력된 줄이 문서가 설명한 함수·상수·시험 이름과 같은지 눈으로 확인한다(이 도구는 줄이 존재하는지와 경로가 분명한지만 확인한다)."""
from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

ALIASES = {
    "SG": "code/server_guard/src/server_guard/",
    "T": "code/server_guard/tests/",
    "P": "docs/02_technical-design/policies/",
    "R": "code/server_guard/results/",
}
SPAN = re.compile(r"`([^`\n]+)`")
# 경로(선택) + 하나 이상의 :줄 또는 :시작-끝. 경로에는 공백·콜론·백틱이 없다.
CITE = re.compile(r"^(?P<path>[^\s:`]+)?(?P<spans>(?::\d+(?:-\d+)?)+)$")
BREAK = re.compile(r"[.;。]\s|\|")     # 문장 끝·세미콜론·표 칸 경계: 물려받은 경로를 끊는다
FENCE = re.compile(r"^\s*```")


def repo_root() -> Path:
    return Path(subprocess.check_output(["git", "rev-parse", "--show-toplevel"], text=True).strip())


def resolve(path: str, root: Path) -> Path:
    head, sep, rest = path.partition("/")
    return root / (ALIASES[head] + rest) if sep and head in ALIASES else root / path


def refuse_reason(target: Path, root: Path) -> str | None:
    """읽기 전에 경계를 본다. 저장소 뿌리 밖(`../`·절대 경로·밖을 가리키는 심볼릭 링크)이면 읽지 않는다.
    git 저장소이면 무시 목록에 든 파일(.env 등)도 읽지 않는다 — 인용 검사가 비밀값을 화면에 옮기지 않게 한다."""
    real_root = root.resolve()
    try:
        real = target.resolve(strict=True)
    except (OSError, RuntimeError):
        return None                                     # 없는 파일은 아래 「파일 없음」이 맡는다(내용을 읽지 않음)
    if not real.is_relative_to(real_root):
        return "저장소 밖 경로 — 읽지 않음"
    if (real_root / ".git").exists():
        r = subprocess.run(["git", "-C", str(real_root), "check-ignore", "-q", "--", str(real.relative_to(real_root))],
                           capture_output=True, timeout=30)
        if r.returncode == 0:
            return "git 무시 목록의 파일 — 읽지 않음"
    return None


def check(doc: Path, root: Path) -> tuple[list[str], list[str], int]:
    out: list[str] = []
    errors: list[str] = []
    count = 0
    cache: dict[Path, list[str]] = {}
    in_fence = False
    for lineno, line in enumerate(doc.read_text(encoding="utf-8").split("\n"), 1):
        if FENCE.match(line):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        last = None                      # 이 문장·칸에서 바로 앞에 나온 경로
        pos = 0
        for m in SPAN.finditer(line):
            if BREAK.search(line[pos:m.start()]):
                last = None
            pos = m.end()
            c = CITE.match(m.group(1))
            if not c:
                continue
            if c.group("path"):
                last = c.group("path")
            if last is None:
                for n in re.findall(r":(\d+)", c.group("spans")):
                    count += 1
                    errors.append(f"{lineno} | `:{n}` | 경로 없음: 같은 문장·표 칸에 앞선 경로가 없다 — 전체 경로를 적을 것")
                continue
            target = resolve(last, root)
            reason = refuse_reason(target, root)
            if reason:
                for _ in re.findall(r":(\d+)", c.group("spans")):
                    count += 1
                errors.append(f"{lineno} | {last} | {reason}")
                continue
            if not target.is_file():
                for _ in re.findall(r":(\d+)", c.group("spans")):
                    count += 1
                errors.append(f"{lineno} | {last} | 파일 없음")
                continue
            lines = cache.setdefault(target, target.read_text(encoding="utf-8", errors="replace").split("\n"))
            total = len(lines) - 1 if lines and lines[-1] == "" else len(lines)
            for span in re.findall(r":(\d+(?:-\d+)?)", c.group("spans")):
                count += 1
                a, _, b = span.partition("-")
                start, end = int(a), int(b or a)
                if start < 1 or end < start or end > total:
                    errors.append(f"{lineno} | {last}:{span} | 범위 밖(파일은 {total}줄, 1 이상·시작≤끝이어야 함)")
                    continue
                shown = [f"{last}:{start} | {lines[start - 1].strip()[:90]}"]
                if end != start:
                    shown.append(f"{last}:{end} | {lines[end - 1].strip()[:90]}")
                out.append(f"{lineno} | " + " ... ".join(shown))
    return out, errors, count


def main(argv: list[str]) -> int:
    args = list(argv)
    root = None
    if "--root" in args:
        i = args.index("--root")
        root = Path(args[i + 1])
        del args[i:i + 2]
    if len(args) != 1:
        print("사용: python3 scripts/check_doc_cites.py <문서.md> [--root 저장소_뿌리]", file=sys.stderr)
        return 2
    doc = Path(args[0])
    out, errors, count = check(doc, root or repo_root())
    for l in out:
        print(l)
    for e in errors:
        print("오류 " + e)
    print(f"인용 {count}곳 · 오류 {len(errors)}곳")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
