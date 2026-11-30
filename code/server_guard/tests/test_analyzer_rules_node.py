"""①-A 규칙 분석기의 Node·serverless 개선 시험 — ① Node DB 드라이버(`pg`·`pg-promise`) ② Node 람다(`exports.handler` 계열) ③ `serverless.yml`의 `runtime:`.

원칙은 그대로다: **결정적 규칙만, 모르면 unknown, 추측 금지**. 그래서 이 시험은 "새로 맞히는 것"만큼 **"새로 틀리게 채우지 않는 것"**(주석 속 핸들러·비슷한 이름·Python 파일의 `pg`·모호한 런타임)을 본다.
전후 성적은 `scripts/report_rule_improvement.py`(①-C 20개 + 보류 7개)로 재현한다."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from server_guard.analyzer_rules import analyze_rules

HOLDOUT = Path(__file__).parent / "data" / "holdout"
FIELDS = ("kind", "runtime", "framework", "entry", "port", "db_engine")


def put(root: Path, files: dict[str, str]) -> Path:
    for name, content in files.items():
        p = root / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
    return root


def pkg(**deps: str) -> str:
    return json.dumps({"name": "x", "dependencies": deps})


# ---- ① Node DB 드라이버 ----
@pytest.mark.parametrize("driver", ["pg", "pg-promise"])
def test_node_postgres_drivers_in_package_json_are_recognised_with_evidence(tmp_path, driver):
    p = analyze_rules(put(tmp_path, {"package.json": pkg(express="^4.0.0", **{driver: "^8.0.0"}), "server.js": 'const e=require("express");\ne().listen(3000);\n'}))
    assert (p.needs.db, p.needs.db_engine) == ("sql", "postgres")
    ev = {e.field: e for e in p.evidence}
    assert ev["needs.db_engine"].path == "package.json" and driver in ev["needs.db_engine"].value      # 근거는 package.json의 실제 줄


def test_a_python_requirements_line_called_pg_is_not_a_postgres_driver(tmp_path):
    """`pg`는 Node 표에만 있다 — requirements.txt의 `pg`를 Postgres로 추측하지 않는다(①-B 검증기가 공유하는 표도 바꾸지 않았다)."""
    p = analyze_rules(put(tmp_path, {"requirements.txt": "flask\npg\n", "app.py": "from flask import Flask\napp = Flask(__name__)\napp.run(port=5000)\n"}))
    assert p.needs.db_engine == "unknown"


def test_a_package_that_only_looks_like_pg_is_not_matched(tmp_path):
    p = analyze_rules(put(tmp_path, {"package.json": pkg(express="^4.0.0", pgp="1.0.0", **{"pg-boss-lookalike": "1"}), "server.js": 'const e=require("express");\ne().listen(3000);\n'}))
    assert p.needs.db_engine == "unknown"                                                              # 이름이 정확히 같을 때만


def test_the_shared_marker_table_used_by_the_llm_verifier_is_unchanged():
    from server_guard.analyzer_rules import _DB_ENGINE_MARKERS
    assert "pg" not in _DB_ENGINE_MARKERS["postgres"] and "pg-promise" not in _DB_ENGINE_MARKERS["postgres"]   # ①-B가 공유하는 표는 그대로


