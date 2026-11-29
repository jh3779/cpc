"""STEP 08-10-1C: additive diagnostic capture, not causal scoring."""
from dataclasses import dataclass, field
from types import SimpleNamespace
import json

import pytest
import replay_eval
from profile_replay import ProfileRecorder, prompt_hash


@dataclass
class Needs:
    db: str = 'unknown'
    db_engine: str = 'unknown'
    storage: str = 'unknown'


@dataclass
class Profile:
    kind: str = 'web_app'
    runtime: str = 'python'
    framework: str = 'unknown'
    entry: str = 'main.py'
    port: str = 'unknown'
    needs: Needs = field(default_factory=Needs)


@dataclass
class Accepted:
    field: str
    value: str


def setup_double(monkeypatch, *, status='received', targets=('framework', 'needs.db_engine'),
                 skips=(), files=(), fill=False, attempted=True):
    """Exercise replay/report boundaries with explicit controlled product outputs."""
    rule = Profile()
    combined = Profile(framework='flask' if fill else 'unknown')
    proposal = SimpleNamespace(status=status, target_fields=targets, files=files,
                               skipped_files=skips, prompt_hash=prompt_hash('fixture') if attempted else None)
    merge = SimpleNamespace(profile=combined, status='merged' if fill else status,
                            accepted=(Accepted('framework', 'flask'),) if fill else (),
                            rejected=(('needs.db_engine', 'incomplete_input'),) if fill else ())
    monkeypatch.setattr(replay_eval, 'analyze_rules', lambda root: rule)
    def suggest(root, profile, inject):
        if attempted:
            try:
                inject('fixture')
            except (ValueError, RuntimeError):
                pass
        return proposal
    monkeypatch.setattr(replay_eval, 'suggest_profile', suggest)
    monkeypatch.setattr(replay_eval, 'merge_with_report', lambda rule, proposal: merge)
    rec = ProfileRecorder(lambda _: {'suggestions': []}, model='stub', model_version='fixture-v1',
                          sample_id='case', round_no=1, synthetic_approved=True)
    rec('fixture')
    return rec.records[0]


def test_replay_preserves_raw_diagnostics_and_partial_fill(tmp_path, monkeypatch):
    rec = setup_double(monkeypatch, fill=True,
        skips=(('a.py', 'llm_input_limit'), ('b.py', 'llm_byte_limit'), ('c.py', 'llm_input_limit')),
        files=(SimpleNamespace(path='main.py', content='SYNTHETIC_CONTENT_MUST_NOT_BE_COPIED'),))
    row = replay_eval.replay_one(tmp_path, rec, sample_id='case', round_no=1)
    assert row['replay_status'] == 'replayed'
    assert row['target_fields'] == ['framework', 'needs.db_engine']
    assert row['skipped_files'] == [dict(path='a.py', reason='llm_input_limit'),
        dict(path='b.py', reason='llm_byte_limit'), dict(path='c.py', reason='llm_input_limit')]
    assert row['transmitted_files'] == ['main.py']
    assert row['remaining_unknown_fields'] == ['needs.db_engine']
    assert row['unknown_filled'] == ['framework'] and row['known_changed'] == []
    assert row['rejected'] == (('needs.db_engine', 'incomplete_input'),)
    assert 'SYNTHETIC_CONTENT_MUST_NOT_BE_COPIED' not in json.dumps(row)
    assert 'input_limit_hold_rate' not in row


@pytest.mark.parametrize('status,targets', [('no_targets', ()), ('no_safe_files', ('framework',))])
def test_no_call_keeps_distinct_status_and_targets(tmp_path, monkeypatch, status, targets):
    setup_double(monkeypatch, status=status, targets=targets, attempted=False)
    row = replay_eval.replay_one(tmp_path, None, sample_id='case', round_no=1)
    assert row['replay_status'] == 'no_call:' + status
    assert row['logical_calls'] == 0
    assert row['target_fields'] == list(targets)
    assert row['remaining_unknown_fields'] == list(targets)
    assert row['skipped_files'] == row['transmitted_files'] == []


def test_missing_record_not_promoted_by_diagnostics(tmp_path, monkeypatch):
    setup_double(monkeypatch, status='call_failed', skips=(('.', 'file_scan_limit'),))
    row = replay_eval.replay_one(tmp_path, None, sample_id='case', round_no=1)
    assert row['replay_status'] == 'invalid_record'
    assert row['proposal_status'] == 'call_failed'
    assert row['skipped_files'] == [{'path': '.', 'reason': 'file_scan_limit'}]
    assert row['remaining_unknown_fields'] == ['framework', 'needs.db_engine']
    assert row['unknown_filled'] == []


def test_batch_preserves_diagnostics_and_invalid_rows(tmp_path, monkeypatch):
    """Real batch/report path with controlled analyzer and fingerprint outputs."""
    import batch_eval
    rec = setup_double(monkeypatch, fill=True, skips=(("extra.py", "llm_input_limit"),),
                       files=(SimpleNamespace(path="main.py", content="SYNTHETIC_CONTENT"),))
    digest = 'a' * 64
    monkeypatch.setattr(batch_eval, 'code_digest', lambda: digest)
    monkeypatch.setattr(batch_eval, 'input_digest', lambda path: digest)
    (tmp_path / 'case').mkdir()
    plan = dict(schema_version=1, code_sha256=digest, code_revision_label='controlled-contract',
                reviewed_synthetic=True, model='stub', model_version='fixture-v1', record_origin='synthetic_stub',
                samples=[dict(sample_id='case', folder='case', input_sha256=digest)])
    records = [dict(rec, schema_version=1, round_no=n, input_sha256=digest, code_sha256=digest,
                    record_origin='synthetic_stub', model_version_source='synthetic_fixture') for n in (1, 2, 3)]
    report = json.loads(json.dumps(batch_eval.run_batch(tmp_path, plan, records)))
    assert report['coverage_complete'] and report['usable_slots'] == 3
    assert report['official_score'] is None
    assert all(row['skipped_files'] == [{'path': 'extra.py', 'reason': 'llm_input_limit'}]
               and row['remaining_unknown_fields'] == ['needs.db_engine'] for row in report['rows'])
    records[0]['model_version'] = 'mismatch'
    failed = batch_eval.run_batch(tmp_path, plan, records)
    assert not failed['coverage_complete'] and failed['usable_slots'] == 2
    assert failed['rows'][0]['replay_status'] == 'invalid_record_or_input'
    assert 'target_fields' not in failed['rows'][0]  # absent != empty/zero
    assert 'input_limit_hold_rate' not in failed


def test_batch_persists_real_analyzer_limit(tmp_path):
    """Requires actual frozen analyzer modules; use only synthetic inputs."""
    from batch_eval import run_batch
    from freeze_plan import freeze
    from server_guard.analyzer_rules import analyze_rules
    from server_guard.analyzer_llm import suggest_profile

    root = tmp_path / 'web'
    root.mkdir()
    (root / 'main.py').write_text('import flask\n', encoding='utf-8')
    for n in range(25):
        (root / f'extra_{n:02}.py').write_text('# SYNTHETIC_FILE_CONTENT\n', encoding='utf-8')
    plan = freeze(tmp_path, [{'sample_id': 'web', 'folder': 'web'}], code_revision_label='synthetic-diagnostic-test',
                  model='stub', model_version='fixture-v1', record_origin='synthetic_stub')
    records = []
    for n in (1, 2, 3):
        rec = ProfileRecorder(lambda _: {'suggestions': []}, model='stub', model_version='fixture-v1',
                              sample_id='web', round_no=n, synthetic_approved=True)
        result = suggest_profile(root, analyze_rules(root), rec)
        assert len(rec.records) == 1
        assert any(reason == 'llm_input_limit' for _, reason in result.skipped_files)
        records.append(dict(rec.records[0], schema_version=1, input_sha256=plan['samples'][0]['input_sha256'],
                            code_sha256=plan['code_sha256'], record_origin='synthetic_stub',
                            model_version_source='synthetic_fixture'))
    report = run_batch(tmp_path, plan, records)
    persisted = json.loads(json.dumps(report))
    assert persisted['coverage_complete'] and persisted['usable_slots'] == 3
    assert persisted['official_score'] is None
    for row in persisted['rows']:
        assert row['replay_status'] == 'replayed'
        assert any(x['reason'] == 'llm_input_limit' for x in row['skipped_files'])
        assert len(row['transmitted_files']) == 20
        assert row['target_fields'] and row['remaining_unknown_fields'] == row['target_fields']
        assert row['accepted'] == [] and row['unknown_filled'] == []
        assert 'SYNTHETIC_FILE_CONTENT' not in json.dumps(row['transmitted_files'])
    # Limit + remaining unknown alone must not produce a causal hold rate.
    assert 'input_limit_hold_rate' not in persisted
