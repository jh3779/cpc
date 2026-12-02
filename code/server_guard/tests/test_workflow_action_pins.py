"""GitHub Actions의 외부 액션을 태그가 아닌 **커밋 해시**로 고정했는지 검사한다(D-070 보안-5) — 네트워크 없이 워크플로 파일만 읽는다.

태그(`@v7`)는 액션 저장소 쪽에서 다른 커밋으로 옮길 수 있어, 기본 브랜치에 쓰기 권한(`contents: write`)이 있는 릴리스 워크플로까지 바뀐 코드를 받게 된다.
40자리 커밋 해시는 바뀌지 않는다. 사람이 읽을 수 있게 해시 뒤에 같은 줄 주석으로 정식 버전(`# v7.0.1`)을 남긴다.
Actions는 지금 사용량 문제로 꺼져 있어(이슈 #73) 위험은 잠재 상태이고, 복구하거나 공개로 전환할 때 의미가 생긴다.
"""
from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
WORKFLOWS = sorted((ROOT / ".github" / "workflows").glob("*.y*ml"))
USES = re.compile(r"^\s*-?\s*uses:\s*(?P<ref>\S+)(?P<rest>.*)$")
PINNED = re.compile(r"^[\w.-]+/[\w./-]+@[0-9a-f]{40}$")
VERSION_COMMENT = re.compile(r"^\s+#\s*v\d+(\.\d+){1,2}\s*$")


def _uses():
    out = []
    for wf in WORKFLOWS:
        for no, line in enumerate(wf.read_text(encoding="utf-8").splitlines(), 1):
            m = USES.match(line)
            if m:
                out.append((wf.name, no, m.group("ref"), m.group("rest")))
    return out


def test_the_repository_has_workflows_to_check():
    assert WORKFLOWS and _uses(), "워크플로나 uses 줄을 못 찾았다 — 이 시험이 아무것도 검사하지 못한다"


def test_every_external_action_is_pinned_to_a_full_commit_sha():
    loose = [f"{name}:{no} {ref}" for name, no, ref, _ in _uses()
             if not ref.startswith("./") and not PINNED.match(ref)]
    assert not loose, "태그·브랜치로 쓰는 액션이 있다(40자리 커밋 해시로 고정할 것): " + ", ".join(loose)


def test_every_pinned_action_keeps_its_release_version_in_a_same_line_comment():
    bare = [f"{name}:{no} {ref}" for name, no, ref, rest in _uses()
            if PINNED.match(ref) and not VERSION_COMMENT.match(rest)]
    assert not bare, "해시 뒤에 `# vX.Y.Z` 주석이 없다(사람이 어떤 버전인지 알 수 없다): " + ", ".join(bare)
