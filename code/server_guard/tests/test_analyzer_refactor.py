"""Regression tests for STEP 08-R; all inputs synthetic, no external calls."""
import pytest
from server_guard.analyzer_rules import ProjectProfile, Needs
from server_guard.analyzer_llm import suggest_profile
from server_guard.analyzer import merge_with_report


def assess(root, files, field, value, path, anchor, profile=None):
    for name, content in files.items():
        target = root / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content if isinstance(content, bytes) else content.encode())
    profile = profile or ProjectProfile('sample')
    result = suggest_profile(root, profile, lambda _: {'suggestions': [
        {'field': field, 'value': value, 'evidence': {'path': path, 'value': anchor}}
    ]})
    return merge_with_report(profile, result)


@pytest.mark.parametrize('code,anchor', [
    ('import flask\nclass Worker:\n    def run(self, port): pass\nWorker().run(port=5555)\n', 'Worker().run(port=5555)'),
    ('from flask import Flask\napp=Flask(__name__)\nworker.run(port=5555)\n', 'worker.run(port=5555)'),
    ('from flask import Flask\napp=Flask(__name__)\napp=Worker()\napp.run(port=5555)\n', 'app.run(port=5555)'),
    ('from flask import Flask\napp=Flask(__name__)\ndef f(app):\n    app.run(port=5555)\n', 'app.run(port=5555)'),
])
def test_unrelated_python_port(tmp_path, code, anchor):
    report = assess(tmp_path, {'main.py':code}, 'port', 5555, 'main.py', anchor)
    assert report.profile.port == 'unknown'


@pytest.mark.parametrize('code', [
    'const express = require("express");\nconst app = express();\nworker.listen(5555);\n',
    'const express = require("express");\nconst app = express();\napp = worker;\napp.listen(5555);\n',
])
def test_unrelated_js_port(tmp_path, code):
    anchor = code.splitlines()[-1].rstrip(';')
    assert assess(tmp_path, {'main.js':code}, 'port', 5555, 'main.js', anchor).profile.port == 'unknown'


@pytest.mark.parametrize('content', [b'\xff', b'\x00', b'[project\n', b'x'*20001])
def test_unreadable_manifest_holds_db_engine(tmp_path, content):
    report = assess(tmp_path, {'requirements.txt':'psycopg2\n','pyproject.toml':content},
                    'needs.db_engine','postgres','requirements.txt','psycopg2',
                    ProjectProfile('sample', needs=Needs('sql')))
    assert report.profile.needs.db_engine == 'unknown'
    assert ('needs.db_engine','incomplete_input') in report.rejected


def test_docker_expose_is_not_listening_port(tmp_path):
    assert assess(tmp_path, {'Dockerfile':'FROM python:3.12\nEXPOSE 5555\n'},
                  'port',5555,'Dockerfile','EXPOSE 5555').profile.port == 'unknown'


@pytest.mark.parametrize('code', [
    'from flask import Flask\napp=Flask(__name__)\napp.run(port=5555)\n',
    'import flask as fl\napp=fl.Flask(__name__)\napp.run(port=5555)\n',
    'from flask import Flask as Factory\napp=Factory(__name__)\nif __name__ == "__main__":\n    app.run(port=5555)\n',
])
def test_bound_flask_port_positive(tmp_path, code):
    assert assess(tmp_path, {'main.py':code}, 'port',5555,'main.py','app.run(port=5555)').profile.port == 5555


def test_bound_express_port_positive(tmp_path):
    code='const express = require("express");\nconst app = express();\napp.listen(5555);\n'
    assert assess(tmp_path, {'main.js':code}, 'port',5555,'main.js','app.listen(5555)').profile.port == 5555


@pytest.mark.parametrize('files', [
    {'package.json':'{"dependencies":{"mysql2":"1"},"dependencies":{}}'},
    {'pyproject.toml':'[project]\ndynamic=["dependencies"]\n'},
    {'requirements.txt':'psycopg2\n-r extra.txt\n'},
    {'broken.py':'import pymysql\nif :\n'},
])
def test_incomplete_parse_or_declaration(tmp_path, files):
    files['db.py'] = 'import psycopg2\n'
    report = assess(tmp_path, files, 'needs.db_engine','postgres','db.py','import psycopg2',
                    ProjectProfile('sample', needs=Needs('sql')))
    assert report.profile.needs.db_engine == 'unknown'
    assert ('needs.db_engine','incomplete_input') in report.rejected


def test_unreadable_manifest_preserves_known_rule_values(tmp_path):
    profile = ProjectProfile('sample', needs=Needs('sql','postgres'))
    report = assess(tmp_path, {'pyproject.toml':b'\xff','main.py':'import flask\n'},
                    'framework','flask','main.py','import flask',profile)
    assert report.profile.needs == profile.needs
    assert report.profile.framework == 'flask'
    assert profile.framework == 'unknown'
