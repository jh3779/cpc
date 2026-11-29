"""Synthetic connection tests. No API or project execution; no AWS creation."""
from copy import deepcopy
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path

import pytest

from server_guard.analyzer_rules import analyze_rules
from server_guard.analyzer_llm import suggest_profile
from server_guard.analyzer import merge_with_report, merge_profile
from server_guard.designer import design_to_plan
from server_guard.provision import plan_digest

NOW = datetime(2026, 11, 28, tzinfo=timezone.utc)
FLASK = 'from flask import Flask\napp = Flask(__name__)\napp.run(port=5000)\n'
TOML = '[project]\ndependencies=["flask", "psycopg2-binary"]\n'


def write(root, files):
    for name, content in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content if isinstance(content, bytes) else content.encode('utf-8'))


def p(field, value, path, anchor):
    return {'field': field, 'value': value, 'evidence': {'path': path, 'value': anchor}}


def chain(root, files, suggestions=()):
    write(root, files)
    original = analyze_rules(root)
    saved = deepcopy(original)
    raw = suggest_profile(root, original, lambda _: {'suggestions': list(suggestions)})
    report = merge_with_report(original, raw)
    assert original == saved
    assert merge_profile(original, raw) == report.profile
    return original, raw, report


def plan(profile, engine=None, project=None):
    name = project if project is not None else profile.project
    resources = [{'kind': 'instance', 'params': {}}]
    if engine is not None:
        resources.append({'kind': 'db_instance', 'params': {'engine': engine}})
    design = {'project': name, 'ttl_days': 3, 'resources': resources}
    return design_to_plan(profile, design, now=NOW, owner='synthetic-owner', purpose='integration', run_id='case0001')


def toml_suggestions():
    return [p('framework', 'flask', 'main.py', 'from flask import Flask'),
            p('needs.db', 'sql', 'pyproject.toml', '"psycopg2-binary"'),
            p('needs.db_engine', 'postgres', 'pyproject.toml', '"psycopg2-binary"')]


def test_rule_first_flask_postgres(tmp_path):
    original, _, report = chain(tmp_path, {'requirements.txt':'flask\npsycopg2-binary\n', 'app.py':FLASK},
                                [p('needs.db_engine','mysql','requirements.txt','psycopg2-binary')])
    assert report.profile == original
    assert report.profile.needs.db_engine == 'postgres'
    assert plan(report.profile, 'postgres').ok
    assert plan(report.profile, 'mysql').code == 'db_engine_mismatch'


def test_toml_llm_fill_reaches_designer(tmp_path):
    original, _, report = chain(tmp_path, {'pyproject.toml':TOML, 'main.py':FLASK}, toml_suggestions())
    assert original.needs.db_engine == 'unknown'
    assert report.profile.needs.db_engine == 'postgres'
    assert report.profile.framework == 'flask'
    assert plan(original, 'postgres').code == 'db_engine_mismatch'
    assert plan(report.profile, 'postgres').ok
    assert plan(report.profile, 'mysql').code == 'db_engine_mismatch'


def test_invalid_evidence_cannot_enable_db(tmp_path):
    _, _, report = chain(tmp_path, {'pyproject.toml':TOML, 'main.py':FLASK},
                         [p('needs.db','sql','pyproject.toml','"psycopg2-binary"'),
                          p('needs.db_engine','postgres','missing.py','import psycopg2')])
    assert report.profile.needs.db_engine == 'unknown'
    assert plan(report.profile, 'postgres').code == 'db_engine_mismatch'


def test_llm_error_falls_back(tmp_path):
    write(tmp_path, {'pyproject.toml':TOML, 'main.py':FLASK})
    original = analyze_rules(tmp_path)
    def fail(_): raise OSError('synthetic error')
    raw = suggest_profile(tmp_path, original, fail)
    report = merge_with_report(original, raw)
    assert report.status == 'call_failed' and report.profile == original
    assert plan(report.profile, 'postgres').code == 'db_engine_mismatch'


def test_project_mismatch(tmp_path):
    _, _, report = chain(tmp_path, {'pyproject.toml':TOML,'main.py':FLASK}, toml_suggestions())
    assert plan(report.profile, 'postgres', project='another-project').code == 'project_mismatch'


def test_digest_binds_merged_profile(tmp_path):
    original, _, report = chain(tmp_path, {'pyproject.toml':TOML,'main.py':FLASK}, toml_suggestions())
    out = plan(report.profile, 'postgres')
    assert out.ok
    before = plan_digest(out.plan, profile=report.profile, design=out.design)
    assert before == plan_digest(out.plan, profile=asdict(report.profile), design=out.design)
    assert before != plan_digest(out.plan, profile=original, design=out.design)
    changed = deepcopy(report.profile)
    changed.port = 8080
    assert before != plan_digest(out.plan, profile=changed, design=out.design)


def test_ambiguous_unknown_engine_rejected(tmp_path):
    _, _, report = chain(tmp_path, {'pyproject.toml':'[project]\ndependencies=["flask", "psycopg2", "pymysql"]\n','main.py':FLASK},
                         [p('needs.db','sql','pyproject.toml','"psycopg2"'), p('needs.db_engine','postgres','pyproject.toml','"psycopg2"')])
    assert report.profile.needs.db_engine == 'unknown'
    assert plan(report.profile,'postgres').code == 'db_engine_mismatch'


def test_files_change_between_proposal_and_merge(tmp_path):
    write(tmp_path, {'pyproject.toml':TOML,'main.py':FLASK})
    original = analyze_rules(tmp_path)
    raw = suggest_profile(tmp_path, original, lambda _: {'suggestions':toml_suggestions()})
    (tmp_path/'pyproject.toml').write_text('[project]\ndependencies=["pymysql"]\n')
    report = merge_with_report(original,raw)
    assert report.status == 'held' and report.profile == original
    assert plan(report.profile,'postgres').code == 'db_engine_mismatch'


def test_static_site_rule_preserved(tmp_path):
    original, _, report = chain(tmp_path, {'index.html':'<html></html>'})
    assert original.kind == report.profile.kind == 'static_site'


def test_secret_rule_and_llm_do_not_open_named_secret(tmp_path, monkeypatch):
    import os
    write(tmp_path, {'requirements.txt':'flask\n', 'app.py':FLASK, '.env':'SYNTHETIC_DO_NOT_SEND'})
    orig_open = Path.open
    orig_os_open = os.open
    def path_open(path,*args,**kwargs):
        assert path.name != '.env'
        return orig_open(path,*args,**kwargs)
    def os_open(path,*args,**kwargs):
        assert Path(path).name != '.env'
        return orig_os_open(path,*args,**kwargs)
    monkeypatch.setattr(Path,'open',path_open)
    monkeypatch.setattr(os,'open',os_open)
    original=analyze_rules(tmp_path)
    assert any(e.field=='secret_file' and e.path=='.env' for e in original.evidence)
    def llm(prompt):
        assert 'SYNTHETIC_DO_NOT_SEND' not in prompt and '"path": ".env"' not in prompt
        return {'suggestions':[]}
    raw=suggest_profile(tmp_path,original,llm)
    assert merge_profile(original,raw)==original
