"""STEP 08-S: fixed synthetic inputs; only D5/D6/D7 and same-cause boundaries."""
import pytest
from server_guard.analyzer import merge_with_report
from server_guard.analyzer_llm import suggest_profile
from server_guard.analyzer_rules import ProjectProfile, Needs
from test_step08_9a_integration import chain, plan, p, FLASK, TOML, toml_suggestions, write

BASE = 'const express = require("express");\nconst app = express();\n'
PACKAGE = '{"dependencies":{"express":"4.0"},"scripts":{"start":"node api.js"}}'


@pytest.mark.parametrize('suffix', [
    'function f(app) {\n app.listen(5555);\n}\n',
    'if (false)\n app.listen(5555);\n',
    'const f = (app) => {\n app.listen(5555);\n};\n',
    '{\n const app = worker();\n app.listen(5555);\n}\n',
    'app = worker;\n app.listen(5555);\n',
    'app.listen(05555);\n',
])
def test_d5_ambiguous_or_invalid_port(tmp_path, suffix):
    code = BASE + suffix
    anchor = 'app.listen(05555)' if '05555' in suffix else 'app.listen(5555)'
    original, _, report = chain(tmp_path, {'package.json': PACKAGE, 'api.js': code},
                                [p('port', 5555, 'api.js', anchor)])
    assert original.port == report.profile.port == 'unknown'


@pytest.mark.parametrize('code', [BASE+'app.listen(5555);\n',
    '// ordinary comment\n'+BASE+'app.listen(5555)\n',
    'const factory = require(\'express\');\nconst server = factory();\nserver.listen(5555);\n'])
def test_d5_simple_bound_port_still_adopted(tmp_path, code):
    anchor = 'server.listen(5555)' if 'server.listen' in code else 'app.listen(5555)'
    _, _, report = chain(tmp_path, {'package.json': PACKAGE,'api.js':code},
                        [p('port',5555,'api.js',anchor)])
    assert report.profile.port == 5555


@pytest.mark.parametrize('js', [
    'const x = `template`;\nconst mysql = require("mysql2");\n',
    '/* comment */\nconst mysql = require("mysql2");\n',
    'import mysql from "mysql2";\n',
    'const name = "mysql2";\nconst driver = require(name);\n',
    'const mysql = require("mysql2");\nfunction openDb() {}\n',
    'const mysql = require("mysql2");\n',
])
def test_d7_conflicting_or_unparsed_js_blocks_new_db(tmp_path, js):
    original, _, report = chain(tmp_path, {'pyproject.toml':TOML,'main.py':FLASK,'db.js':js},toml_suggestions())
    assert original.needs.db_engine == report.profile.needs.db_engine == 'unknown'
    assert plan(report.profile,'postgres').code == 'db_engine_mismatch'


def test_d7_unsupported_js_is_distinguished(tmp_path):
    _, _, report = chain(tmp_path, {'pyproject.toml':TOML,'main.py':FLASK,'db.js':'const x = `template`;\n'},toml_suggestions())
    assert ('*','unsupported_js_analysis') in report.rejected
    assert ('needs.db_engine','incomplete_input') in report.rejected


def test_d7_supported_unrelated_js_does_not_hold_db(tmp_path):
    _, _, report = chain(tmp_path, {'pyproject.toml':TOML,'main.py':FLASK,'helper.js':'const fs = require("fs");\n'},toml_suggestions())
    assert report.profile.needs.db_engine == 'postgres'
    assert plan(report.profile,'postgres').ok


def test_d7_unsupported_js_never_overwrites_known_rule_engine(tmp_path):
    original, _, report = chain(tmp_path, {'requirements.txt':'flask\npsycopg2\n','app.py':FLASK,'db.js':'import mysql from "mysql2";\n'},
                        [p('needs.db_engine','mysql','db.js','import mysql from "mysql2"')])
    assert original.needs.db_engine == report.profile.needs.db_engine == 'postgres'
    assert report.profile == original


@pytest.mark.parametrize('name', ['README.md','docs/readme.MD'])
def test_d6_only_readme_decode_error_can_accept_db(tmp_path,name):
    _, raw, report = chain(tmp_path, {'pyproject.toml':TOML,'main.py':FLASK,name:b'\xff'},toml_suggestions())
    assert (name,'UnicodeDecodeError') in raw.skipped_files
    assert report.profile.needs.db_engine == 'postgres'
    assert plan(report.profile,'postgres').ok


@pytest.mark.parametrize('extra', [
    {'requirements.txt':b'\xff'},
    {'db.py':b'\xff'},
    {'db.py':'import pymysql\n'},
    {'db.js':'import mysql from "mysql2";\n'},
    {'extra.toml':b'\xff'},
])
def test_d6_readme_does_not_bypass_important_errors(tmp_path, extra):
    # Use an unknown rule profile to isolate the adoption policy when a manifest is unreadable.
    files={'pyproject.toml':TOML,'main.py':FLASK,'README.md':b'\xff',**extra}
    write(tmp_path,files)
    profile=ProjectProfile('sample')
    raw=suggest_profile(tmp_path,profile,lambda _: {'suggestions':toml_suggestions()})
    report=merge_with_report(profile,raw)
    assert report.profile.needs.db_engine == 'unknown'


def test_d6_readme_budget_failure_still_holds(tmp_path,monkeypatch):
    from server_guard import analyzer_llm
    monkeypatch.setattr(analyzer_llm,'MAX_LLM_FILES',2)
    _, raw, report=chain(tmp_path,{'pyproject.toml':TOML,'main.py':FLASK,'README.md':'notes'},toml_suggestions())
    assert ('README.md','llm_input_limit') in raw.skipped_files
    assert report.profile.needs.db_engine == 'unknown'


def test_d6_does_not_relax_kind(tmp_path):
    write(tmp_path,{'main.py':FLASK,'README.md':b'\xff'})
    profile=ProjectProfile('sample')
    raw=suggest_profile(tmp_path,profile,lambda _: {'suggestions':[p('kind','web_app','main.py','Flask(__name__)')]})
    report=merge_with_report(profile,raw)
    assert report.profile.kind == 'unknown'
    assert ('kind','incomplete_input') in report.rejected
