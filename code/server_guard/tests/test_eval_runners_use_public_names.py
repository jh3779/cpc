"""평가 실행기(`evaluation/*.py`)가 팀 모듈의 **비공개 이름**(`_`로 시작)을 가져다 쓰지 않는지 검사한다.

`llm_call.py`가 `llm_arm._prior_calls`를 직접 가져다 쓰면 `llm_arm`이 내부 구현을 바꿀 때 실행기가 조용히 깨진다.
같은 규칙을 가진 공개 이름 `llm_arm.prior_calls`(#183)가 이미 있으므로 그것을 쓴다. 구조 불변 시험(`test_architecture_invariants`)은 패키지 안만 보므로 이 폴더는 따로 본다.
"""
from __future__ import annotations

import ast
from pathlib import Path

EVAL = Path(__file__).resolve().parents[1] / "evaluation"


def _private_imports():
    found = []
    for py in sorted(EVAL.glob("*.py")):
        for node in ast.walk(ast.parse(py.read_text(encoding="utf-8"))):
            if isinstance(node, ast.ImportFrom) and (node.module or "").startswith("server_guard"):
                found += [f"{py.name}:{node.lineno} {node.module}.{a.name}" for a in node.names if a.name.startswith("_")]
    return found


def test_there_are_evaluation_runners_to_check():
    assert any(EVAL.glob("*.py")), "evaluation/ 아래 실행기를 못 찾았다 — 이 시험이 아무것도 검사하지 못한다"


def test_evaluation_runners_import_only_public_names_from_the_package():
    assert _private_imports() == []


def test_the_public_prior_calls_counts_exactly_like_the_private_one(tmp_path):
    from server_guard import llm_arm
    log = tmp_path / "audit.jsonl"
    log.write_text('{"status": "ok"}\n{"status": "error", "billed": false}\nnot json\n', encoding="utf-8")
    assert llm_arm.prior_calls(str(log)) == llm_arm._prior_calls(str(log))
