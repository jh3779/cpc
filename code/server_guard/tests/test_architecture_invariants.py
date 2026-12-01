"""구조 불변 시험 — 모듈 사이의 **의존 방향**과 **공개 이름 규칙**을 코드(AST)로 단언한다. 실제 AWS·네트워크를 쓰지 않는다.

이 시험이 지키는 것(2026-12-01(화) 구조 감사, D-064 후보):
1. 모듈 사이에 import 순환이 없다(함수 안의 늦은 import도 센다).
2. **안전 핵심**(게이트·파이프라인·모의 환경 등)이 **실험·UI·실제 AWS 스크립트**를 import하지 않는다 — 안쪽이 바깥쪽을 알면 바깥을 고칠 때 안전 핵심이 흔들린다.
3. 다른 모듈의 **비공개(`_`) 이름**을 가져다 쓰지 않는다(예외는 아래 `ALLOWED_PRIVATE_IMPORTS`에 이유와 함께 적는다) — 이름을 바꾸면 조용히 깨진다.
4. README 구성표가 현재의 모든 모듈을 언급한다(문서 드리프트 방지).

이 시험이 보장하지 못하는 것: 로직의 정확성, 실제 AWS 동작. 의존 "방향"만 본다."""
from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest

PKG = Path(__file__).resolve().parents[1] / "src" / "server_guard"
README = Path(__file__).resolve().parents[1] / "README.md"
MODULES = sorted(p.stem for p in PKG.glob("*.py") if p.stem != "__init__")

# 안전 핵심: 승인·게이트·백업·실행·모의 환경·감사. 이 모듈들은 아래 "바깥" 모듈을 알면 안 된다.
CORE = {"model", "port", "clock", "audit", "backup", "gate", "detectors", "executor", "proposals", "reproposal",
        "fake_cloud", "wrappers", "pipeline", "interpreters", "manifest"}
# 바깥: 측정 하네스·실험(LLM 구성·A2A·MCP·LangGraph·조건 비교)·UI·Discord·실제 AWS 스크립트
OUTSIDE = {"llm_arm", "llm_arm2", "runner", "separation", "mcp_server", "graph", "discord_channel", "dashboard",
           "webapp", "cleanup_demo", "ops_status", "demo", "l2_demo", "l2_run_all", "l2_idle", "l2_leftovers",
           "l2_policy_check", "l2_survey", "l2_start_check", "l2_start_policy_check", "start_policy_cases"} \
          | {m for m in MODULES if m.startswith("a2a_")}

# 다른 모듈의 비공개 이름을 쓰는 예외. 값이 보호된 공유 표라서 이름을 바꾸지 않는다(변경하면 ①-B 검증기·고정된 평가 코드에 번진다).
ALLOWED_PRIVATE_IMPORTS = {
    ("analyzer", "analyzer_rules", "_DB_ENGINE_MARKERS"),
    ("analyzer", "analyzer_rules", "_NOSQL_MARKERS"),
}


# 한 모듈을 **크기 때문에 나눈** 형제 모듈은 서로의 비공개 이름을 공유해도 된다(같은 모듈의 부분이다). 가족 밖으로 새는 것만 막는다.
SPLIT_FAMILIES = (
    {"provision", "provision_recognition", "provision_plan", "provision_intent"},
    {"boto3_cloud", "boto3_common", "boto3_compute", "boto3_logs", "boto3_access", "boto3_db"},
    {"webapp", "webapp_flow", "webapp_render"},
)


def _same_family(a: str, b: str) -> bool:
    return any(a in f and b in f for f in SPLIT_FAMILIES)


def _imports() -> list[tuple[str, str, str, int]]:
    """(가져오는 모듈, 가져다 쓰는 모듈, 이름, 줄) — 패키지 안의 상대 import만. 함수 안의 import도 포함."""
    out = []
    for stem in MODULES:
        for node in ast.walk(ast.parse((PKG / f"{stem}.py").read_text(encoding="utf-8"))):
            if isinstance(node, ast.ImportFrom) and node.level == 1:
                if node.module:
                    top = node.module.split(".")[0]
                    if top in MODULES:
                        out.extend((stem, top, a.name, node.lineno) for a in node.names)
                else:
                    out.extend((stem, a.name, "*", node.lineno) for a in node.names if a.name in MODULES)
    return out


def test_there_are_no_import_cycles_between_modules():
    graph: dict[str, set[str]] = {m: set() for m in MODULES}
    for src, dst, _, _ in _imports():
        if src != dst:
            graph[src].add(dst)
    seen, stack, cycles = set(), [], []

    def visit(node: str) -> None:
        if node in stack:
            cycles.append(" → ".join(stack[stack.index(node):] + [node]))
            return
        if node in seen:
            return
        seen.add(node)
        stack.append(node)
        for nxt in sorted(graph[node]):
            visit(nxt)
        stack.pop()

    for m in MODULES:
        visit(m)
    assert not cycles, cycles


def test_the_safety_core_never_imports_experiments_ui_or_real_aws_scripts():
    bad = sorted({f"{s} → {d} (줄 {ln})" for s, d, _, ln in _imports() if s in CORE and d in OUTSIDE})
    assert not bad, "안전 핵심이 바깥 모듈을 import한다: " + "; ".join(bad)


def test_core_and_outside_lists_name_real_modules_only():
    assert (CORE | OUTSIDE) <= set(MODULES), sorted((CORE | OUTSIDE) - set(MODULES))     # 모듈 이름이 바뀌면 이 목록도 함께 고친다
    assert set().union(*SPLIT_FAMILIES) <= set(MODULES), sorted(set().union(*SPLIT_FAMILIES) - set(MODULES))
    assert not (CORE & OUTSIDE)


def test_no_module_uses_another_modules_private_names_except_the_documented_ones():
    used = {(s, d, n) for s, d, n, _ in _imports()
            if n.startswith("_") and not n.startswith("__") and s != d and not _same_family(s, d)}
    assert used - ALLOWED_PRIVATE_IMPORTS == set(), sorted(used - ALLOWED_PRIVATE_IMPORTS)
    assert ALLOWED_PRIVATE_IMPORTS <= used, "예외 목록에 더 이상 쓰이지 않는 항목이 있다 — 지운다"


def test_the_readme_component_table_mentions_every_module():
    text = README.read_text(encoding="utf-8")
    table = text.split("## 구성", 1)[1].split("## 실행", 1)[0]
    cited = set(re.findall(r"`([a-z0-9_]+)\.py`", table))
    assert not (set(MODULES) - cited), sorted(set(MODULES) - cited)
    assert not (cited - set(MODULES) - {"test"}), sorted(cited - set(MODULES))             # 표에만 있고 실제로 없는 모듈도 막는다


@pytest.mark.parametrize("name", ["llm_prompts", "a2a_common"])
def test_shared_helper_modules_do_not_depend_on_their_users(name):
    """공유 헬퍼 모듈은 자기를 쓰는 모듈을 import하지 않는다(순환의 씨앗을 막는다)."""
    assert (PKG / f"{name}.py").exists()
    users = {s for s, d, _, _ in _imports() if d == name}
    deps = {d for s, d, _, _ in _imports() if s == name}
    assert not (deps & users), sorted(deps & users)
