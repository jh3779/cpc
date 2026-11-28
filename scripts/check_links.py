#!/usr/bin/env python3
"""마크다운 상대 링크 검사(표준 라이브러리만 사용).
  python3 scripts/check_links.py --all             추적 중인 모든 .md
  python3 scripts/check_links.py a.md b.md         지정한 파일만(lefthook pre-commit)
  python3 scripts/check_links.py --orphans         다른 문서에서 연결되지 않은 docs/ 문서를 경고(실패하지 않음)
  python3 scripts/check_links.py --write-allowlist 현재 깨진 링크를 허용 목록으로 기록(이후 신규 깨짐만 실패)
허용 목록(scripts/link-allowlist.txt): 학습 저장소 문서를 가리키던 알려진 깨진 링크. 줄 형식 `파일|링크대상`.
코드 블록·인라인 코드 안의 링크는 검사하지 않는다. http(s)·mailto·#앵커는 검사하지 않는다."""
from __future__ import annotations

import re
import subprocess
import sys
import urllib.parse
from pathlib import Path

ROOT = Path(subprocess.check_output(["git", "rev-parse", "--show-toplevel"], text=True).strip())
ALLOW = ROOT / "scripts" / "link-allowlist.txt"
LINK = re.compile(r"\[[^\]]*\]\(([^)\s]+)(?:\s+\"[^\"]*\")?\)")
FENCE = re.compile(r"```.*?```", re.S)
INLINE = re.compile(r"`[^`\n]*`")
INLINE_PATH = re.compile(r"`((?:\.{1,2}/)+[^\s`]+\.(?:md|json)|docs/[^\s`]+\.(?:md|json))`")      # 인라인 코드로 적은 **명시적 문서 경로**(`../x.md`·`docs/…/x.md`)만 본다. 폴더 약칭(`validity/`)은 보지 않는다


def tracked_md() -> list[Path]:
    out = subprocess.check_output(["git", "ls-files", "-z", "*.md"], cwd=ROOT).decode()
    return [ROOT / p for p in out.split("\0") if p]


def broken_links(md: Path) -> list[str]:
    text = INLINE.sub("", FENCE.sub("", md.read_text(encoding="utf-8")))
    bad = []
    for m in LINK.finditer(text):
        target = m.group(1)
        if target.startswith(("http://", "https://", "mailto:", "#")):
            continue
        path = urllib.parse.unquote(target.split("#", 1)[0])
        if not path:
            continue
        if not (md.parent / path).resolve().exists():
            bad.append(target)
    return bad


def broken_inline_paths(md: Path) -> list[str]:
    """인라인 코드로 적힌 명시적 문서 경로 중 **존재하지 않는 것**. 링크가 아니라 코드로 적은 경로는 링크 검사가 건너뛰어, 폴더를 옮긴 뒤 옛 경로가 남아도 CI가 못 잡았다."""
    text = FENCE.sub("", md.read_text(encoding="utf-8"))
    bad = []
    for m in INLINE_PATH.finditer(text):
        token = m.group(1).split("#", 1)[0]
        base = ROOT if token.startswith("docs/") else md.parent
        if not (base / token).resolve().exists():
            bad.append(m.group(1))
    return bad


def load_allow() -> set[str]:
    if not ALLOW.exists():
        return set()
    return {l.strip() for l in ALLOW.read_text(encoding="utf-8").splitlines() if l.strip() and not l.startswith("#")}


def main(argv: list[str]) -> int:
    args = [a for a in argv if not a.startswith("--")]
    flags = {a for a in argv if a.startswith("--")}
    if "--orphans" in flags:
        mds = tracked_md()
        linked: set[Path] = set()
        for md in mds:
            for m in LINK.finditer(INLINE.sub("", FENCE.sub("", md.read_text(encoding="utf-8")))):
                t = m.group(1)
                if t.startswith(("http://", "https://", "mailto:", "#")):
                    continue
                linked.add((md.parent / urllib.parse.unquote(t.split("#", 1)[0])).resolve())
        orphans = [m for m in mds if m.relative_to(ROOT).parts[0] == "docs" and m.resolve() not in linked]
        for o in orphans:
            print(f"경고: 어디에서도 연결되지 않은 문서 — {o.relative_to(ROOT)}")
        print(f"연결되지 않은 docs 문서 {len(orphans)}개(경고만, 실패 아님)")
        return 0
    files = tracked_md() if ("--all" in flags or "--write-allowlist" in flags or not args) else [ROOT / a if not Path(a).is_absolute() else Path(a) for a in args]
    allow = load_allow()
    found: list[str] = []
    for md in files:
        if md.suffix != ".md" or not md.exists():
            continue
        for t in broken_links(md) + broken_inline_paths(md):
            found.append(f"{md.relative_to(ROOT).as_posix()}|{t}")
    if "--write-allowlist" in flags:
        ALLOW.write_text("# 알려진 깨진 링크(학습 저장소 문서·코드 경로). 새로 깨진 링크는 실패한다. 파일|링크대상\n" + "\n".join(sorted(set(found))) + "\n", encoding="utf-8")
        print(f"허용 목록 {len(set(found))}개 기록: {ALLOW.relative_to(ROOT)}")
        return 0
    new = [f for f in found if f not in allow]
    for f in new:
        print(f"깨진 링크: {f.replace('|', '  →  ')}")
    if new:
        print(f"깨진 링크 {len(new)}개. 고치거나, 의도한 것이면 scripts/link-allowlist.txt에 추가하세요.")
        return 1
    print(f"링크 검사 통과({len(files)}개 문서, 허용 목록 {len(allow)}개)")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
