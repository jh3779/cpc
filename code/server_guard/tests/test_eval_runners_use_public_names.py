"""평가 실행기(`evaluation/*.py`)가 팀 모듈의 **비공개 이름**(`_`로 시작)을 가져다 쓰지 않는지 검사한다.

`llm_call.py`가 `llm_arm._prior_calls`를 직접 가져다 쓰면 `llm_arm`이 내부 구현을 바꿀 때 실행기가 조용히 깨진다.
같은 규칙을 가진 공개 이름 `llm_arm.prior_calls`(#183)가 이미 있으므로 그것을 쓴다. 구조 불변 시험(`test_architecture_invariants`)은 패키지 안만 보므로 이 폴더는 따로 본다.

잡는 형태(모두 같은 파손을 만든다 — 자동 리뷰 #194 지적으로 넓힘):
- `from server_guard.llm_arm import _x`                         이름을 직접 가져옴
- `from server_guard import llm_arm` 뒤 `llm_arm._x(...)`        모듈을 가져온 뒤 속성 접근(`as` 별칭 포함)
- `import server_guard.llm_arm as la` 뒤 `la._x(...)`            별칭 속성 접근
- `import server_guard.llm_arm` 뒤 `server_guard.llm_arm._x(...)` 점 이름 전체 접근
`__name__` 같은 던더 이름과 `server_guard`가 아닌 객체의 속성(`self._x`·`os._exit`)은 대상이 아니다.
"""
from __future__ import annotations

import ast
from pathlib import Path

EVAL = Path(__file__).resolve().parents[1] / "evaluation"
PACKAGE = "server_guard"


def _is_private(name: str) -> bool:
    return name.startswith("_") and not (name.startswith("__") and name.endswith("__"))


def _dotted(node: ast.AST) -> str | None:
    """`a.b.c` 모양의 이름·속성 사슬을 점으로 이은 문자열로 바꾼다(그 밖의 식이면 None)."""
    parts: list[str] = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if isinstance(node, ast.Name):
        parts.append(node.id)
        return ".".join(reversed(parts))
    return None


def private_uses(source: str, filename: str = "<source>") -> list[str]:
    tree = ast.parse(source)
    aliases: set[str] = set()                      # 패키지(또는 그 모듈)를 가리키는 지역 이름
    found: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and (node.module or "").split(".")[0] == PACKAGE:
            for a in node.names:
                if _is_private(a.name):
                    found.append(f"{filename}:{node.lineno} {node.module}.{a.name}")
                else:
                    aliases.add(a.asname or a.name)            # `from server_guard import llm_arm [as la]`는 모듈일 수 있다
        elif isinstance(node, ast.Import):
            for a in node.names:
                if a.name.split(".")[0] == PACKAGE:
                    aliases.add(a.asname or a.name)             # `import server_guard.llm_arm`은 점 이름 전체를 쓴다
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) and _is_private(node.attr):
            base = _dotted(node.value)
            if base and (base in aliases or base.split(".")[0] == PACKAGE and base.split(".")[0] in aliases):
                found.append(f"{filename}:{node.lineno} {base}.{node.attr}")
    return sorted(set(found))


def _private_imports():
    return [u for py in sorted(EVAL.glob("*.py")) for u in private_uses(py.read_text(encoding="utf-8"), py.name)]


def test_there_are_evaluation_runners_to_check():
    assert any(EVAL.glob("*.py")), "evaluation/ 아래 실행기를 못 찾았다 — 이 시험이 아무것도 검사하지 못한다"


def test_evaluation_runners_import_only_public_names_from_the_package():
    assert _private_imports() == []


# ---- 수집기 자체 시험: 우회 형태를 입력으로 준다(수집기가 비어 있어도 통과하는 시험이 되지 않게) ----
CAUGHT = {
    "직접 가져오기": "from server_guard.llm_arm import _prior_calls\n",
    "모듈 가져온 뒤 속성": "from server_guard import llm_arm\nx = llm_arm._prior_calls('a')\n",
    "as 별칭 속성": "from server_guard import llm_arm as la\nx = la._prior_calls('a')\n",
    "import as 별칭 속성": "import server_guard.llm_arm as la\nx = la._prior_calls('a')\n",
    "점 이름 전체": "import server_guard.llm_arm\nx = server_guard.llm_arm._prior_calls('a')\n",
}
NOT_CAUGHT = {
    "공개 이름": "from server_guard.llm_arm import prior_calls\nx = prior_calls('a')\n",
    "던더 이름": "from server_guard import llm_arm\nx = llm_arm.__name__\n",
    "패키지 밖 객체의 비공개 속성": "import os\nclass A:\n    def f(self):\n        return self._x, os._exit\n",
    "패키지 밖 모듈 가져오기": "from other_pkg import _hidden\n",
}


def test_the_collector_catches_every_way_of_reaching_a_private_name():
    missed = [name for name, src in CAUGHT.items() if not private_uses(src)]
    assert not missed, f"수집기가 못 잡는 형태: {missed}"


def test_the_collector_leaves_public_dunder_and_foreign_names_alone():
    wrongly = {name: private_uses(src) for name, src in NOT_CAUGHT.items() if private_uses(src)}
    assert not wrongly, wrongly


def test_the_public_prior_calls_counts_exactly_like_the_private_one(tmp_path):
    from server_guard import llm_arm
    log = tmp_path / "audit.jsonl"
    log.write_text('{"status": "ok"}\n{"status": "error", "billed": false}\nnot json\n', encoding="utf-8")
    assert llm_arm.prior_calls(str(log)) == llm_arm._prior_calls(str(log))
