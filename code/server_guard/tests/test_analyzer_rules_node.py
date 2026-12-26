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


@pytest.mark.parametrize("entry,kind", [("server.js", "web_app"), ("index.js", "unknown")])
def test_a_web_project_that_also_exports_a_handler_is_web_unless_the_handler_file_makes_it_ambiguous(tmp_path, entry, kind):
    """`index.js`는 Node 람다 후보 파일이다 — 웹 신호와 핸들러가 **같은 후보 파일**에 있으면 모호(unknown). `server.js`는 후보 파일이 아니라 핸들러를 보지 않으므로 웹 앱 그대로다."""
    p = analyze_rules(put(tmp_path, {"package.json": pkg(express="^4.0.0"), entry: 'const e=require("express");\nexports.handler = async () => ({});\ne().listen(4000);\n'}))
    assert p.kind == kind


# ---- 보류 세트(조정에 쓰지 않은 샘플)와 ①-C ----
def _holdout():
    return sorted(p for p in (HOLDOUT / "projects").iterdir() if p.is_dir())


def _val(profile, f):
    return profile.needs.db_engine if f == "db_engine" else getattr(profile, f)


def _exp(expected, f):
    return expected["needs"]["db_engine"] if f == "db_engine" else expected[f]


def _holdout_score():
    total = ok = 0
    misses, guesses = [], []
    for d in _holdout():
        exp = json.loads((HOLDOUT / "expected" / f"{d.name}.json").read_text(encoding="utf-8"))
        prof = analyze_rules(d)
        for f in FIELDS:
            total += 1
            if _val(prof, f) == _exp(exp, f):
                ok += 1
            else:
                misses.append((d.name, f))
                if _exp(exp, f) == "unknown":
                    guesses.append((d.name, f))
    return ok, total, misses, guesses


@pytest.mark.xfail(strict=True, reason="D-093 재평가(팀 확정 정답, 2026-12-04): 분석기는 고치지 않았고 보류 세트에서 추측 채움 3건 — 기준(0건) 미달을 그대로 둔다")
def test_every_holdout_sample_matches_its_answer_and_nothing_is_guessed():
    ok, total, _, guesses = _holdout_score()
    assert len(_holdout()) == 7 and (ok, total) == (42, 42) and not guesses


def test_the_holdout_score_under_the_team_confirmed_answers_is_pinned():
    """D-093: 팀 확정 정답(독립 검토 반영)으로 39/42. 어긋나는 칸을 고정해 두어 분석기가 바뀌면(좋아지든 나빠지든) 이 시험이 알린다."""
    ok, total, misses, guesses = _holdout_score()
    assert (ok, total) == (39, 42)
    assert sorted(misses) == [("holdout-serverless-python-yml", "entry"), ("holdout-web-and-handler-export", "entry"),
                              ("holdout-web-and-handler-export", "kind")]
    assert sorted(guesses) == sorted(misses)                    # 세 칸 모두 정답이 unknown인데 값을 채웠다


# ---- 자동 리뷰 대응(#135, 대상 8f46d43): 필수 보완 4건 ----
WEB_FREE_DEPS = json.dumps({"name": "fn", "dependencies": {"aws-sdk": "^2.0.0"}})


def test_review1_a_package_json_node_lambda_without_web_signals_is_a_function(tmp_path):
    """의존성을 적은 `package.json`이 있어도 웹 신호(웹 프레임워크 의존성·`.listen(`·`createServer(`)가 없고 핸들러를 내보내면 함수다."""
    p = analyze_rules(put(tmp_path, {"package.json": WEB_FREE_DEPS, "index.js": "exports.handler = async () => ({ statusCode: 200 });\n"}))
    assert (p.kind, p.runtime, p.entry) == ("function", "node", "index.js")
    assert any(e.field == "kind" and e.path == "index.js" for e in p.evidence)


@pytest.mark.parametrize("deps,code", [
    ({"express": "^4.0.0"}, "exports.handler = async () => ({});\n"),                                        # 웹 프레임워크 의존성 + 핸들러(어댑터로 감싼 Express일 수도, 웹 서버일 수도 있다)
    ({"express": "^4.0.0", "serverless-http": "^3.0.0"}, 'const express = require("express");\nconst serverless = require("serverless-http");\nconst app = express();\nexports.handler = serverless(app);\n'),
    ({"aws-sdk": "^2.0.0"}, "exports.handler = async () => ({});\nrequire('http').createServer(() => {}).listen(8080);\n"),   # 실제 웹 진입 코드 + 핸들러
    ({"aws-sdk": "^2.0.0"}, "const s = require('x');\nexports.handler = async () => ({});\ns.listen(3000);\n"),
])
def test_review1_a_handler_together_with_any_web_signal_is_ambiguous_so_the_kind_stays_unknown(tmp_path, deps, code):
    """핸들러 내보내기와 웹 신호가 **함께** 있으면 함수인지 웹 서버인지 모른다 — 이미 있는 규칙(함수 파일 + 웹 진입점 = 모호 → unknown)과 같이 unknown으로 둔다(자동 리뷰 #135 2차)."""
    p = analyze_rules(put(tmp_path, {"package.json": json.dumps({"name": "x", "dependencies": deps}), "index.js": code}))
    assert (p.kind, p.runtime, p.entry) == ("unknown", "unknown", "unknown")


def test_review1_package_json_and_index_js_without_a_handler_or_server_call_is_unknown(tmp_path):
    """핸들러도 서버 호출도 없으면 웹 앱이 아니라 unknown이다(D-132 — 이전에는 웹 앱으로 봤다). React Native·Firebase 함수·명령줄 도구도
    `package.json`+`index.js`를 쓰므로 파일 이름만으로는 정하지 않는다. 함수로 바꾸지도 않는다(핸들러 근거가 없다)."""
    p = analyze_rules(put(tmp_path, {"package.json": WEB_FREE_DEPS, "index.js": "console.log('hello');\n"}))
    assert (p.kind, p.runtime, p.entry) == ("unknown", "unknown", "unknown")


def test_review1_package_json_with_a_handler_in_a_non_entry_file_is_a_function(tmp_path):
    p = analyze_rules(put(tmp_path, {"package.json": WEB_FREE_DEPS, "handler.js": "module.exports.handler = async () => ({});\n"}))
    assert (p.kind, p.runtime, p.entry) == ("function", "node", "handler.js")


@pytest.mark.parametrize("code", [
    "/*\n exports.handler = async () => 1;\n*/\nconsole.log(1);\n",                                          # 여러 줄 블록 주석
    "const doc = `\nexports.handler = async () => 1;\n`;\nconsole.log(doc);\n",                              # 여러 줄 템플릿 문자열
    "/* 설명\n * export const handler = async () => 1;\n */\n",                                              # 별표가 붙은 주석 줄
    'const s = "a\\\nexports.handler = 1";\nconsole.log(s);\n',                                             # 줄 이음이 있는 문자열
])
def test_review2_multiline_comments_and_template_strings_are_not_handlers(tmp_path, code):
    p = analyze_rules(put(tmp_path, {"index.js": code}))
    assert (p.kind, p.runtime, p.entry) == ("unknown", "unknown", "unknown")


@pytest.mark.parametrize("code,line", [
    ("/* 설명 */\nexports.handler = async () => 1;\n", "exports.handler = async () => 1;"),                    # 주석 뒤의 진짜 핸들러
    ("/* a */ exports.handler = async () => 1;\n", "/* a */ exports.handler = async () => 1;"),             # 같은 줄에서 주석 뒤 — 근거는 원문 줄 그대로(주석 포함)
    ("const t = `x`;\nexport const handler = async () => 1;\n", "export const handler = async () => 1;"),   # 문자열 뒤의 진짜 핸들러
])
def test_review2_a_real_handler_after_comments_and_strings_is_still_found_with_its_original_line(tmp_path, code, line):
    name = "index.mjs" if code.lstrip().startswith(("export", "const t")) else "index.js"
    p = analyze_rules(put(tmp_path, {name: code}))
    assert (p.kind, p.entry) == ("function", name)
    assert next(e for e in p.evidence if e.field == "kind").value == line                                    # 근거는 원문 그대로


@pytest.mark.parametrize("files", [
    {"package.json": json.dumps({"name": "x", "dependencies": {"pg": "8", "mysql2": "3"}}), "server.js": 'const e=require("express");\ne().listen(3000);\n'},
    {"requirements.txt": "flask\npsycopg2-binary\npymysql\n", "app.py": "from flask import Flask\napp = Flask(__name__)\napp.run(port=5000)\n"},
])
def test_review3_two_sql_engines_are_not_guessed_the_db_is_sql_and_the_engine_stays_unknown(tmp_path, files):
    p = analyze_rules(put(tmp_path, files))
    assert (p.needs.db, p.needs.db_engine) == ("sql", "unknown")
    assert not any(e.field == "needs.db_engine" for e in p.evidence)                                        # 엔진 근거를 남기지 않는다
    assert any(e.field == "needs.db" for e in p.evidence)                                                   # SQL을 쓴다는 근거는 남긴다


def test_review3_a_single_engine_is_still_recognised(tmp_path):
    p = analyze_rules(put(tmp_path, {"package.json": json.dumps({"name": "x", "dependencies": {"express": "4", "pg": "8"}}), "server.js": 'const e=require("express");\ne().listen(3000);\n'}))
    assert (p.needs.db, p.needs.db_engine) == ("sql", "postgres")


@pytest.mark.parametrize("body", [
    "service: s\ncustom:\n  runtime: python3.12\n",                                                         # custom 아래의 무관한 키
    "service: s\nruntime: python3.12\n",                                                                    # 최상위 runtime
    "service: s\nfunctions:\n  f:\n    environment:\n      runtime: python3.12\n",                          # 함수 환경 변수 이름이 runtime
    "service: s\nplugins:\n  - x\ncustom:\n  runtime:\n    runtime: nodejs20.x\n",
])
def test_review4_runtime_keys_outside_provider_and_function_settings_are_ignored(tmp_path, body):
    p = analyze_rules(put(tmp_path, {"serverless.yml": body}))
    assert p.kind == "function" and p.runtime == "unknown" and not any(e.field == "runtime" for e in p.evidence)


def test_review4_an_unrelated_runtime_key_does_not_count_as_a_mixed_runtime(tmp_path):
    body = "service: s\nprovider:\n  name: aws\n  runtime: nodejs20.x\ncustom:\n  runtime: python3.12\n"
    p = analyze_rules(put(tmp_path, {"serverless.yml": body}))
    assert (p.kind, p.runtime) == ("function", "node")                                                      # custom의 값은 무시, provider 값만


@pytest.mark.parametrize("body,expected", [
    ("service: s\nprovider:\n    name: aws\n    runtime: python3.12\n", "python"),                         # 4칸 들여쓰기
    ('service: s\nprovider:\n  name: aws\n  runtime: "nodejs20.x"\n', "node"),                              # 따옴표
    ("service: s\nfunctions:\n  hello:\n    handler: app.handler\n    runtime: python3.11\n", "python"),   # 함수별 런타임
    ("service: s\nprovider:\n  runtime: nodejs20.x # 기본\n", "node"),                                      # 줄 끝 주석
    ("service: s\nprovider: # AWS 설정\n  name: aws\n  runtime: nodejs20.x\n", "node"),                    # 값 없는 부모 키 뒤의 주석
    ("service: s\nfunctions: # 함수 목록\n  hello: # 첫 함수\n    runtime: python3.12\n", "python"),
])
def test_review4_provider_and_function_runtimes_are_still_read(tmp_path, body, expected):
    p = analyze_rules(put(tmp_path, {"serverless.yml": body}))
    assert (p.kind, p.runtime) == ("function", expected)


@pytest.mark.parametrize("indicator", ["|", ">", "|-", ">-", "|+", ">2"])
def test_review5_a_fake_provider_inside_a_yaml_block_string_is_not_read(tmp_path, indicator):
    body = f"service: s\ndescription: {indicator}\n  provider:\n    runtime: python3.12\n"
    p = analyze_rules(put(tmp_path, {"serverless.yml": body}))
    assert p.kind == "function" and p.runtime == "unknown" and not any(e.field == "runtime" for e in p.evidence)


def test_review5_the_real_provider_after_a_block_string_is_still_read_and_blank_lines_inside_the_block_do_not_end_it(tmp_path):
    body = "service: s\ndescription: |\n  메모\n\n  provider:\n    runtime: python3.12\n  끝\nprovider:\n  name: aws\n  runtime: nodejs20.x\n"      # 빈 줄 **뒤에** 가짜 provider가 온다
    p = analyze_rules(put(tmp_path, {"serverless.yml": body}))
    assert (p.kind, p.runtime) == ("function", "node")                                                       # 블록 안의 값은 무시, 블록 뒤의 진짜 provider만


def test_review5_a_block_string_nested_in_a_function_does_not_hide_the_functions_own_runtime(tmp_path):
    body = "service: s\nfunctions:\n  hello:\n    description: |\n      runtime: python3.9\n    runtime: nodejs18.x\n"
    p = analyze_rules(put(tmp_path, {"serverless.yml": body}))
    assert (p.kind, p.runtime) == ("function", "node")


# ---- 자동 리뷰 대응(#135, 대상 7a289f0, 3차): 필수 보완 2건 ----
HANDLER_FILES = ["index.js", "index.mjs", "handler.js", "handler.mjs"]          # 함수 후보 파일 네 개 모두 같은 규칙을 따라야 한다


def _handler_code(name: str) -> str:
    return "export const handler = async () => ({});\n" if name.endswith(".mjs") else "exports.handler = async () => ({});\n"


@pytest.mark.parametrize("name", HANDLER_FILES)
@pytest.mark.parametrize("extra", [
    "require('http').createServer(() => {}).listen(8080);\n",                                                # 같은 파일에서 서버를 연다
    "const s = require('x');\ns.listen(3000);\n",
])
def test_review6_a_handler_file_that_also_opens_a_server_is_ambiguous_whatever_its_name(tmp_path, name, extra):
    """`handler.js`·`handler.mjs`는 웹 진입 파일 목록에 없어 웹 신호 검사가 아예 돌지 않았다 — 핸들러 파일 자체의 `.listen(`·`createServer(`도 웹 신호다(자동 리뷰 #135 3차)."""
    p = analyze_rules(put(tmp_path, {"package.json": WEB_FREE_DEPS, name: _handler_code(name) + extra}))
    assert (p.kind, p.runtime, p.entry) == ("unknown", "unknown", "unknown")


@pytest.mark.parametrize("name", HANDLER_FILES)
def test_review6_a_web_framework_dependency_with_a_handler_in_any_candidate_file_stays_unknown(tmp_path, name):
    p = analyze_rules(put(tmp_path, {"package.json": json.dumps({"name": "x", "dependencies": {"express": "^4.0.0"}}), name: _handler_code(name)}))
    assert (p.kind, p.runtime, p.entry) == ("unknown", "unknown", "unknown")


@pytest.mark.parametrize("name", HANDLER_FILES)
def test_review6_a_handler_file_without_any_web_signal_is_still_a_function(tmp_path, name):
    p = analyze_rules(put(tmp_path, {"package.json": WEB_FREE_DEPS, name: _handler_code(name)}))
    assert (p.kind, p.runtime, p.entry) == ("function", "node", name)


@pytest.mark.parametrize("name", HANDLER_FILES)
@pytest.mark.parametrize("noise", [
    "// server.listen(3000);\n",                                                                            # 주석 속 문구는 웹 신호가 아니다
    "const note = 'app.listen(3000)';\n",                                                                    # 문자열 속 문구도 아니다
    "/* require('http').createServer() */\n",
])
def test_review6_web_words_in_comments_or_strings_of_the_handler_file_are_not_web_signals(tmp_path, name, noise):
    p = analyze_rules(put(tmp_path, {"package.json": WEB_FREE_DEPS, name: _handler_code(name) + noise}))
    assert (p.kind, p.runtime, p.entry) == ("function", "node", name)


def test_review6_a_server_in_the_entry_file_with_a_handler_in_another_file_is_ambiguous_even_without_package_json(tmp_path):
    p = analyze_rules(put(tmp_path, {"server.js": "require('http').createServer(() => {}).listen(3000);\n", "handler.js": "exports.handler = async () => ({});\n"}))
    assert (p.kind, p.runtime, p.entry) == ("unknown", "unknown", "unknown")


@pytest.mark.parametrize("marker", ["&doc |", "!!str |", "&doc !!str >-", "!!str &doc |", "!<tag:yaml.org,2002:str> |", "&doc >2", "&doc |+ # 설명"])
def test_review7_an_anchored_or_tagged_yaml_block_string_is_skipped_like_a_plain_one(tmp_path, marker):
    """블록 표시(`|`·`>`) 앞에 앵커(`&이름`)·태그(`!!str`)가 붙어도 블록 문자열이다 — 그 안의 가짜 `provider:`를 구조로 읽지 않는다(자동 리뷰 #135 3차)."""
    body = f"service: s\ndescription: {marker}\n  provider:\n    runtime: python3.12\n"
    p = analyze_rules(put(tmp_path, {"serverless.yml": body}))
    assert p.kind == "function" and p.runtime == "unknown" and not any(e.field == "runtime" for e in p.evidence)


def test_review7_the_real_provider_after_an_anchored_block_string_is_still_read(tmp_path):
    body = "service: s\ndescription: &doc |\n  provider:\n    runtime: python3.12\nprovider:\n  name: aws\n  runtime: nodejs20.x\n"
    p = analyze_rules(put(tmp_path, {"serverless.yml": body}))
    assert (p.kind, p.runtime) == ("function", "node")


def test_review7_an_anchor_on_a_plain_value_does_not_start_a_block(tmp_path):
    body = "service: s\nprovider:\n  name: &n aws\n  runtime: nodejs20.x\n"                                # 앵커가 붙은 평범한 값 뒤의 진짜 설정은 읽는다
    p = analyze_rules(put(tmp_path, {"serverless.yml": body}))
    assert (p.kind, p.runtime) == ("function", "node")
