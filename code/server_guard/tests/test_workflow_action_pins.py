"""GitHub Actions의 외부 액션을 태그가 아닌 **커밋 해시**로 고정했는지 검사한다(D-070 보안-5) — 네트워크 없이 워크플로 파일만 읽는다.

태그(`@v7`)는 액션 저장소 쪽에서 다른 커밋으로 옮길 수 있어, 기본 브랜치에 쓰기 권한(`contents: write`)이 있는 릴리스 워크플로까지 바뀐 코드를 받게 된다.
40자리 커밋 해시는 바뀌지 않는다. 사람이 읽을 수 있게 해시 뒤에 같은 줄 주석으로 정식 버전(`# v7.0.1`)을 남긴다.
Actions는 지금 사용량 문제로 꺼져 있어(이슈 #73) 위험은 잠재 상태이고, 복구하거나 공개로 전환할 때 의미가 생긴다.

`uses` 값은 **YAML을 구조로 읽어** 찾는다(자동 리뷰 #193 지적). 줄 정규식은 `"uses": x@v7`·`uses : x@v7`·`- {uses: x@v7}`처럼 같은 키를 다르게 적은 표기를 놓친다.
PyYAML은 `cfn-lint`(고정 의존성)가 요구해 시험 환경에 항상 있다. 해시 뒤 버전 주석은 구조에 남지 않으므로 원문 줄에서 따로 확인한다.
"""
from __future__ import annotations

import re
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[3]
WORKFLOWS = sorted((ROOT / ".github" / "workflows").glob("*.y*ml"))
PINNED = re.compile(r"^[\w.-]+/[\w./-]+(?:/[\w./-]+)*@[0-9a-f]{40}$")            # owner/repo[/path]@<40자리 해시>
DOCKER_PINNED = re.compile(r"^docker://\S+@sha256:[0-9a-f]{64}$")
VERSION_COMMENT = re.compile(r"^\s+#\s*v\d+(\.\d+){1,2}\s*$")


def _walk(node):
    if isinstance(node, dict):
        for key, value in node.items():
            if key == "uses" and isinstance(value, str):
                yield value
            yield from _walk(value)
    elif isinstance(node, list):
        for item in node:
            yield from _walk(item)


def uses_refs(text: str) -> list[str]:
    """워크플로 YAML 원문에서 모든 `uses` 값을 구조로 찾는다(표기 변형과 무관하게)."""
    return list(_walk(yaml.safe_load(text)))


def is_acceptable(ref: str) -> bool:
    return ref.startswith("./") or bool(PINNED.match(ref)) or bool(DOCKER_PINNED.match(ref))


def _all():
    return [(wf.name, ref) for wf in WORKFLOWS for ref in uses_refs(wf.read_text(encoding="utf-8"))]


def test_the_repository_has_workflows_to_check():
    assert WORKFLOWS and _all(), "워크플로나 uses 값을 못 찾았다 — 이 시험이 아무것도 검사하지 못한다"


def test_every_external_action_is_pinned_to_a_full_commit_sha():
    loose = [f"{name} {ref}" for name, ref in _all() if not is_acceptable(ref)]
    assert not loose, "태그·브랜치로 쓰는 액션이 있다(40자리 커밋 해시로 고정할 것): " + ", ".join(loose)


def test_every_pinned_action_keeps_its_release_version_in_a_same_line_comment():
    bare = []
    for wf in WORKFLOWS:
        text = wf.read_text(encoding="utf-8")
        for ref in uses_refs(text):
            if not PINNED.match(ref):
                continue
            for line in (l for l in text.splitlines() if ref in l):
                rest = line.split(ref, 1)[1]
                if not VERSION_COMMENT.match(rest):
                    bare.append(f"{wf.name} {ref}")
    assert not bare, "해시 뒤에 `# vX.Y.Z` 주석이 없다(사람이 어떤 버전인지 알 수 없다): " + ", ".join(bare)


# ---- 검사기 자체 시험: 같은 키를 다르게 적은 표기를 입력으로 준다(옛 줄 정규식은 아래 변형을 모두 놓쳤다) ----
VARIANTS = {
    "평범한 표기": "jobs:\n  a:\n    steps:\n      - uses: actions/checkout@v7\n",
    "따옴표 키": 'jobs:\n  a:\n    steps:\n      - "uses": actions/checkout@v7\n',
    "콜론 앞 공백": "jobs:\n  a:\n    steps:\n      - uses : actions/checkout@v7\n",
    "인라인 매핑": "jobs:\n  a:\n    steps:\n      - {uses: actions/checkout@v7}\n",
    "재사용 워크플로(잡 수준)": "jobs:\n  a:\n    uses: org/repo/.github/workflows/w.yml@v1\n",
}


def test_the_collector_finds_a_uses_value_however_the_key_is_written():
    missed = [name for name, src in VARIANTS.items() if not uses_refs(src)]
    assert not missed, f"수집기가 못 찾는 표기: {missed}"


def test_an_unpinned_action_is_refused_in_every_notation():
    accepted = {name: uses_refs(src) for name, src in VARIANTS.items()
                if any(is_acceptable(r) for r in uses_refs(src))}
    assert not accepted, accepted


def test_pinned_local_and_digest_pinned_docker_references_are_accepted():
    sha = "3d3c42e5aac5ba805825da76410c181273ba90b1"
    ok = [f"actions/checkout@{sha}", f"org/repo/.github/workflows/w.yml@{sha}", "./.github/actions/local",
          "docker://alpine@sha256:" + "a" * 64]
    bad = ["actions/checkout@v7", "actions/checkout@main", f"actions/checkout@{sha[:39]}", "docker://alpine:3.19",
           f"actions/checkout@{sha.upper()}"]
    assert all(is_acceptable(r) for r in ok), [r for r in ok if not is_acceptable(r)]
    assert not any(is_acceptable(r) for r in bad), [r for r in bad if is_acceptable(r)]
