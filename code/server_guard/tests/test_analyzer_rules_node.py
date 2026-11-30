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


# ---- ③ serverless.yml 런타임 ----
@pytest.mark.parametrize("runtime,expected", [("nodejs20.x", "node"), ("nodejs18.x", "node"), ("python3.12", "python"), ("python3.9", "python")])
def test_the_serverless_runtime_line_decides_the_runtime(tmp_path, runtime, expected):
    p = analyze_rules(put(tmp_path, {"serverless.yml": f"service: s\nprovider:\n  name: aws\n  runtime: {runtime}\nfunctions:\n  f:\n    handler: app.handler\n"}))
    assert (p.kind, p.runtime, p.entry) == ("function", expected, "serverless.yml")
    assert any(e.field == "runtime" and e.path == "serverless.yml" and runtime in e.value for e in p.evidence)


@pytest.mark.parametrize("body", [
    "service: s\nprovider:\n  name: aws\n  runtime: provided.al2\n",                                  # 모르는 런타임
    "service: s\nprovider:\n  name: aws\n  runtime: nodejs20.x\nfunctions:\n  f:\n    runtime: python3.12\n",   # 서로 다른 런타임이 섞임
    "service: s\nprovider:\n  name: aws\n",                                                           # runtime 줄이 없음
    "service: s\n# runtime: nodejs20.x\nprovider:\n  name: aws\n",                                      # 주석 속 runtime
])
def test_an_unknown_mixed_missing_or_commented_serverless_runtime_stays_unknown(tmp_path, body):
    p = analyze_rules(put(tmp_path, {"serverless.yml": body}))
    assert p.kind == "function" and p.runtime == "unknown"                                             # 함수는 맞지만 런타임은 추측하지 않는다


def test_a_python_handler_file_still_decides_python_without_reading_serverless_yaml(tmp_path):
    p = analyze_rules(put(tmp_path, {"handler.py": "def handler(event, context):\n    return {}\n", "serverless.yml": "provider:\n  runtime: nodejs20.x\n"}))
    assert (p.kind, p.runtime, p.entry) == ("function", "python", "handler.py")                         # 기존 우선순위(.py 먼저)


# ---- ② Node 람다 ----
HANDLERS = [("index.js", "exports.handler = async (e) => ({ statusCode: 200 });\n"),
            ("index.js", "module.exports.handler = async () => ({ statusCode: 200 });\n"),
            ("index.mjs", "export const handler = async (e) => ({ statusCode: 200 });\n"),
            ("handler.js", "export async function handler(event) {\n  return { statusCode: 200 };\n}\n"),
            ("handler.mjs", "export function handler(event) { return {}; }\n")]


@pytest.mark.parametrize("name,code", HANDLERS)
def test_a_node_handler_export_without_web_signals_is_a_node_function(tmp_path, name, code):
    p = analyze_rules(put(tmp_path, {name: code}))
    assert (p.kind, p.runtime, p.entry) == ("function", "node", name)
    assert p.needs.db == "none"                                                                        # 함수는 DB를 쓰지 않는다고 본다(기존 함수 규칙과 같다)
    assert any(e.field == "kind" and e.path == name and "handler" in e.value for e in p.evidence)


@pytest.mark.parametrize("code", [
    '// exports.handler = async () => ({});\nconsole.log("x");\n',                                    # 주석 속 핸들러
    'const note = "exports.handler is documented elsewhere";\nconsole.log(note);\n',                   # 문자열 속 핸들러
    "exports.handlerFoo = () => 1;\n",                                                                # 이름이 비슷한 것
    'console.log("hello world");\n',                                                                  # 핸들러 없음
])
def test_things_that_only_look_like_a_handler_are_not_a_function(tmp_path, code):
    p = analyze_rules(put(tmp_path, {"index.js": code}))
    assert (p.kind, p.runtime, p.entry) == ("unknown", "unknown", "unknown")                           # 추측하지 않는다


@pytest.mark.parametrize("entry", ["server.js", "index.js"])
def test_a_web_project_that_also_exports_a_handler_stays_a_web_app(tmp_path, entry):
    """`index.js`는 Node 람다 후보 파일이기도 하다 — 웹 신호(package.json + 웹 진입점)가 있으면 그 파일의 핸들러 내보내기가 있어도 함수로 바꾸지 않는다.
    (`server.js`는 후보 파일이 아니라 이 분기를 지나지 않는다 — 보류 세트의 같은 대조군이 약한 이유. `index.js`로 보강했다.)"""
    p = analyze_rules(put(tmp_path, {"package.json": pkg(express="^4.0.0"), entry: 'const e=require("express");\nexports.handler = async () => ({});\ne().listen(4000);\n'}))
    assert (p.kind, p.entry, p.port) == ("web_app", entry, 4000)                                       # 웹 신호가 있으면 함수로 바꾸지 않는다


def test_an_existing_function_signal_is_not_overridden_by_a_node_handler_file(tmp_path):
    p = analyze_rules(put(tmp_path, {"lambda_function.py": "def lambda_handler(event, context):\n    return {}\n", "index.js": "exports.handler = async () => ({});\n"}))
    assert (p.kind, p.runtime, p.entry) == ("function", "python", "lambda_function.py")                 # 기존 우선순위 그대로


# ---- 보류 세트(조정에 쓰지 않은 샘플)와 ①-C ----
def _holdout():
    return sorted(p for p in (HOLDOUT / "projects").iterdir() if p.is_dir())


def _val(profile, f):
    return profile.needs.db_engine if f == "db_engine" else getattr(profile, f)


def _exp(expected, f):
    return expected["needs"]["db_engine"] if f == "db_engine" else expected[f]


def test_every_holdout_sample_matches_its_pre_fixed_answer_and_nothing_is_guessed():
    total = ok = guesses = 0
    for d in _holdout():
        exp = json.loads((HOLDOUT / "expected" / f"{d.name}.json").read_text(encoding="utf-8"))
        prof = analyze_rules(d)
        for f in FIELDS:
            total += 1
            ok += _val(prof, f) == _exp(exp, f)
            guesses += _exp(exp, f) == "unknown" and _val(prof, f) != "unknown"
    assert len(_holdout()) == 7 and (ok, total) == (42, 42) and guesses == 0
