"""구조 불변 시험 — 모듈 사이의 **의존 방향**과 **공개 이름 규칙**을 코드(AST)로 단언한다. 실제 AWS·네트워크를 쓰지 않는다.

이 시험이 지키는 것(2026-12-01(화) 구조 감사):
1. 모듈 사이에 import 순환이 없다(함수 안의 늦은 import도 센다).
2. **안전 핵심**(게이트·파이프라인·생성 게이트(`provision`)·모의 환경 등)이 **실험·UI·실제 AWS 어댑터·세션·스크립트**를 import하지 않는다(상대·절대 import 모두 센다) — 안쪽이 바깥쪽을 알면 바깥을 고칠 때 안전 핵심이 흔들린다.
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
CORE = {"permit", "model", "port", "clock", "audit", "backup", "gate", "tag_digest", "detectors", "executor", "proposals", "reproposal",
        "fake_cloud", "wrappers", "pipeline", "interpreters", "manifest", "provider_profile",
        "provision", "provision_recognition", "provision_plan", "provision_intent", "provision_audit_gap", "provision_expiry"}          # 생성 게이트도 안전 핵심(코드 협업 가이드)
# 바깥: 측정 하네스·실험(LLM 구성·A2A·MCP·LangGraph·조건 비교)·UI·Discord·실제 AWS 스크립트
OUTSIDE_PREFIXES = ("a2a_", "webapp", "boto3_", "l2_", "llm_arm", "llm_responses", "gcp_", "ncp_")
OUTSIDE = {"llm_arm", "llm_arm2", "runner", "separation", "mcp_server", "graph", "discord_channel", "dashboard",
           "webapp", "cleanup_demo", "ops_status", "demo", "l2_demo", "l2_run_all", "l2_idle", "l2_leftovers",
           "l2_policy_check", "l2_survey", "l2_start_check", "l2_start_policy_check", "start_policy_cases",
           "aws_session", "webapp_flow", "webapp_render",                                      # 실제 AWS 세션·UI 형제
           "boto3_cloud", "boto3_common", "boto3_compute", "boto3_logs", "boto3_access", "boto3_db"} \
          | {m for m in MODULES if m.startswith(OUTSIDE_PREFIXES)}    # 접두어로 자동 포함: 새 형제 모듈(예: webapp_x)을 만들어도 목록에서 빠지지 않는다. 실제 AWS 어댑터(boto3_*)는 핵심이 아니라 바깥이다 — 핵심은 `CloudPort`로만 클라우드와 대화한다

# 다른 모듈의 비공개 이름을 쓰는 예외. 값이 보호된 공유 표라서 이름을 바꾸지 않는다(변경하면 ①-B 검증기·고정된 평가 코드에 번진다).
ALLOWED_PRIVATE_IMPORTS = {
    ("analyzer", "analyzer_rules", "_DB_ENGINE_MARKERS"),
    ("analyzer", "analyzer_rules", "_NOSQL_MARKERS"),
    # 범위 예산의 영수증 되살리기는 서비스 원장을 **그 원장의 잠금·검증 읽기 그대로** 읽어야 한다(같은 요청 ID 중복 등
    # 그 원장이 손상으로 보는 파일을 따로 만든 읽기로 통과시키지 않는다). 읽기만 빌리고 쓰기 함수는 가져오지 않는다.
    ("budget_wiring", "natural_language_budget", "_locked_ledger"),
    ("budget_wiring", "natural_language_budget", "_read_ledger"),
    # 공용 DB판 허가 저장소는 파일판과 같은 규칙을 물려받고 `_transact`만 정한다. MemoryPermitStore를 상속하면 재정의가 빠져도
    # 오류 없이 메모리에만 저장된다(jh3779 검토, 2026-12-26).
    ("permit_db", "permit", "_MapStore"),
    # 기관 삭제 시험은 연결 점검과 같은 브로커 확인·결과 파일 방식을 쓴다. 두 벌로 두면 한쪽만 고쳐져 확인이 약해진다.
    ("l2_org_delete", "l2_org_check", "_broker_sts"),
    ("l2_org_delete", "l2_org_check", "_create"),
    ("l2_org_delete", "l2_org_check", "_finish"),
    # 시작 스크립트의 실행 권한은 `start_scripts`가 컨테이너의 경로를 저장소의 파일에 잇는 방법 그대로 봐야 한다. 두 벌로 두면
    # 스크립트를 찾은 자리와 권한을 본 자리가 달라져, 권한이 없는 파일을 확정할 수 있다. 읽기만 빌린다.
    ("script_permission", "start_scripts", "_ImageFiles"),
    ("script_permission", "start_scripts", "_final_instructions"),
    ("script_permission", "start_scripts", "_read_dockerfile"),
    ("script_permission", "start_scripts", "_start_words"),
}


# 한 모듈을 **크기 때문에 나눈** 형제 모듈은 서로의 비공개 이름을 공유해도 된다(같은 모듈의 부분이다). 가족 밖으로 새는 것만 막는다.
SPLIT_FAMILIES = (
    {"provision", "provision_recognition", "provision_plan", "provision_intent", "provision_audit_gap", "provision_expiry"},
    {"boto3_cloud", "boto3_common", "boto3_compute", "boto3_logs", "boto3_access", "boto3_db", "boto3_block_check", "boto3_usage"},
    {"webapp", "webapp_flow", "webapp_render"},
    {"stack", "stack_base", "stack_fields", "stack_runtime", "stack_python", "stack_node", "stack_java", "stack_js", "stack_js_web"},
)


def _same_family(a: str, b: str) -> bool:
    return any(a in f and b in f for f in SPLIT_FAMILIES)


PACKAGE = "server_guard"


def _imports_in(source: str, stem: str) -> list[tuple[str, str, str, int]]:
    """(가져오는 모듈, 가져다 쓰는 모듈, 이름, 줄) — 패키지 안의 형제 모듈 import를 **상대·절대·`import` 문 모두** 모은다. 함수 안의 늦은 import도 포함."""
    out: list[tuple[str, str, str, int]] = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.ImportFrom):
            if node.level == 1:                                                   # from .x import …  /  from . import x
                if node.module:
                    top = node.module.split(".")[0]
                    if top in MODULES:
                        out.extend((stem, top, a.name, node.lineno) for a in node.names)
                else:
                    out.extend((stem, a.name, "*", node.lineno) for a in node.names if a.name in MODULES)
            elif node.level == 0 and node.module:                                  # from server_guard.x import …  /  from server_guard import x
                parts = node.module.split(".")
                if parts[0] == PACKAGE and len(parts) >= 2 and parts[1] in MODULES:
                    out.extend((stem, parts[1], a.name, node.lineno) for a in node.names)
                elif parts == [PACKAGE]:
                    out.extend((stem, a.name, "*", node.lineno) for a in node.names if a.name in MODULES)
        elif isinstance(node, ast.Import):                                        # import server_guard.x [as y]
            for a in node.names:
                parts = a.name.split(".")
                if parts[0] == PACKAGE and len(parts) >= 2 and parts[1] in MODULES:
                    out.append((stem, parts[1], "*", node.lineno))
    return out


def _imports() -> list[tuple[str, str, str, int]]:
    out: list[tuple[str, str, str, int]] = []
    for stem in MODULES:
        out.extend(_imports_in((PKG / f"{stem}.py").read_text(encoding="utf-8"), stem))
    return out


def _core_violations(stem: str, source: str) -> list[str]:
    """안전 핵심 모듈이 바깥 모듈을 import하면 그 목록을 돌려준다(핵심이 아니면 빈 목록)."""
    if stem not in CORE:
        return []
    return sorted({f"{s} → {d} (줄 {ln})" for s, d, _, ln in _imports_in(source, stem) if d in OUTSIDE})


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
    bad = [v for stem in sorted(CORE) for v in _core_violations(stem, (PKG / f"{stem}.py").read_text(encoding="utf-8"))]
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


def test_the_stack_field_module_does_not_know_which_languages_exist():
    """언어를 더할 때 필드 판정을 고치지 않게 한다. 언어마다 다른 것은 `_Language`의 자리로 받는다."""
    source = (PKG / "stack_fields.py").read_text(encoding="utf-8")
    texts = {node.value for node in ast.walk(ast.parse(source)) if isinstance(node, ast.Constant) and isinstance(node.value, str)}
    assert not texts & {"python", "node", "java"}
    assert not {d for _, d, _, _ in _imports_in(source, "stack_fields")} & {"stack_python", "stack_node", "stack_java", "stack_js", "stack_js_web"}


# ---- 불변 시험 자체의 시험(자동 리뷰 #139: 사각지대 방지) ----
@pytest.mark.parametrize("source", [
    "from .boto3_cloud import Boto3Cloud\n",                                 # 상대 import
    "from . import boto3_cloud\n",                                           # 모듈 자체를 상대로
    "from server_guard.boto3_cloud import Boto3Cloud\n",                     # 절대 import(예전에는 수집되지 않았다)
    "from server_guard import boto3_cloud\n",
    "import server_guard.boto3_cloud\n",
    "def late():\n    from .boto3_cloud import Boto3Cloud\n",                # 함수 안의 늦은 import
    "def late():\n    import server_guard.boto3_cloud as b\n",
])
def test_the_collector_sees_every_way_to_import_a_sibling_module(source):
    found = {(s, d) for s, d, _, _ in _imports_in(source, "pipeline")}
    assert found == {("pipeline", "boto3_cloud")}, source


def test_the_collector_ignores_third_party_and_standard_library_imports():
    assert _imports_in("import boto3\nimport os.path\nfrom datetime import datetime\nfrom botocore.exceptions import ClientError\n", "pipeline") == []


@pytest.mark.parametrize("core,outside", [
    ("pipeline", "boto3_cloud"), ("pipeline", "boto3_compute"), ("gate", "aws_session"),         # 핵심 → 실제 AWS 어댑터·세션
    ("provision", "webapp_flow"), ("provision", "webapp_render"), ("provision_intent", "webapp"),  # 생성 게이트(provision 계열)도 핵심 → UI
    ("pipeline", "llm_arm"), ("fake_cloud", "a2a_aws"),
])
@pytest.mark.parametrize("style", ["from .{m} import X\n", "from server_guard.{m} import X\n", "import server_guard.{m}\n"])
def test_a_core_module_importing_an_outside_module_is_caught_in_every_import_style(core, outside, style):
    assert _core_violations(core, style.format(m=outside)), (core, outside, style)


def test_an_outside_module_may_import_a_core_module_and_core_may_import_core():
    assert _core_violations("webapp", "from .gate import Ledger\nfrom .provision import evaluate_provision\n") == []
    assert _core_violations("pipeline", "from .gate import Approval\nfrom .audit import AuditLog\n") == []


def test_provision_family_and_boto3_family_are_classified():
    assert {"provision", "provision_recognition", "provision_plan", "provision_intent", "provision_audit_gap", "provision_expiry"} <= CORE        # 생성 게이트는 안전 핵심(코드 협업 가이드)
    assert {"boto3_cloud", "boto3_common", "boto3_compute", "boto3_logs", "boto3_access", "boto3_db", "aws_session",
            "webapp_flow", "webapp_render"} <= OUTSIDE
