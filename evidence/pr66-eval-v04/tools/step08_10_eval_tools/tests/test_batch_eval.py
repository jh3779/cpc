from copy import deepcopy
from pathlib import Path
import json
import pytest
from batch_eval import run_batch, validate_plan, _read_json
from record_contract import input_digest, code_digest
from profile_replay import ProfileRecorder
from server_guard.analyzer_rules import analyze_rules
from server_guard.analyzer_llm import suggest_profile


@pytest.fixture
def fixture(tmp_path):
    p=tmp_path/'web';p.mkdir();(p/'main.py').write_text('import flask\n')
    empty=tmp_path/'empty';empty.mkdir()
    code=code_digest(); digest=input_digest(p)
    plan=dict(schema_version=1,code_sha256=code,code_revision_label='limited_fixture',
        reviewed_synthetic=True,model='stub',model_version='fixture-v1',record_origin='synthetic_stub',
        samples=[dict(sample_id='web',folder='web',input_sha256=digest),
                 dict(sample_id='empty',folder='empty',input_sha256=input_digest(empty))])
    records=[]
    for n in (1,2,3):
        rec=ProfileRecorder(lambda _: {'suggestions':[{'field':'framework','value':'flask','evidence':{'path':'main.py','value':'import flask'}}]},model='stub',model_version='fixture-v1',sample_id='web',round_no=n,synthetic_approved=True)
        suggest_profile(p,analyze_rules(p),rec)
        records.append(dict(rec.records[0],schema_version=1,input_sha256=digest,code_sha256=code,record_origin='synthetic_stub',model_version_source='synthetic_fixture'))
    return tmp_path,plan,records


def row(report,n=1):
    return next(r for r in report['rows'] if r['sample_id']=='web' and r['round_no']==n)


def test_all_rounds_and_no_call(fixture):
    result=run_batch(*fixture)
    assert result['coverage_complete'] and result['expected_slots']==result['usable_slots']==6
    assert result['status_counts']=={'replayed':3,'no_call:no_safe_files':3}
    assert result['official_score'] is None
    assert all(x['expected']==x['usable']==2 for x in result['rounds'])
    assert row(result)['combined']['framework']=='flask' and not row(result)['known_changed']
    assert row(result)['raw_response']['suggestions']


def test_missing_required_record(fixture):
    root,p,r=fixture;r.pop(0)
    result=run_batch(root,p,r)
    assert not result['coverage_complete'] and row(result)['reason']=='missing_required_record'


def test_duplicate_record(fixture):
    root,p,r=fixture;r.append(deepcopy(r[0]));result=run_batch(root,p,r)
    assert not result['coverage_complete'] and row(result)['reason']=='duplicate_record'


def test_unexpected_record(fixture):
    root,p,r=fixture;r.append(dict(r[0],sample_id='unknown'))
    result=run_batch(root,p,r)
    assert not result['coverage_complete'] and result['record_issues'][0]['reason']=='unexpected_record_identity'


@pytest.mark.parametrize('field,value,reason',[
    ('round_no',True,'invalid_record_identity'),('model_version','other','model_version_mismatch'),
    ('called_at','2026-11-28T10:00:00','invalid_called_at'),('prompt_hash','0'*64,'prompt_hash_mismatch'),
    ('prompt_hash','bad','invalid_prompt_hash'),('input_sha256','0'*64,'input_sha256_mismatch'),
    ('code_sha256','0'*64,'code_sha256_mismatch'),('model_version_source','response_model','model_version_mismatch'),
    ('status','ok','invalid_record_status'),('schema_version',True,'invalid_record_schema'),
    ('record_origin','owner_api','model_or_origin_mismatch')])
def test_invalid_metadata(fixture,field,value,reason):
    root,p,r=fixture;r[0][field]=value;result=run_batch(root,p,r)
    assert not result['coverage_complete']
    if field=='round_no': assert result['record_issues'][0]['reason']==reason
    else: assert row(result)['reason']==reason


def test_failed_response_unknown_snapshot(fixture):
    root,p,r=fixture;r[0].pop('response');r[0].update(status='call_failed',error_type='TimeoutError',model_version=None,model_version_source='unavailable')
    result=run_batch(root,p,r)
    assert not result['coverage_complete'] and row(result)['reason']=='recorded_call_failed'
    assert row(result)['record_error_type']=='TimeoutError'


def test_invalid_response_not_successful_analysis(fixture):
    root,p,r=fixture;r[0]['response']={'unexpected':1}
    result=run_batch(root,p,r)
    assert row(result)['replay_status']=='replayed'
    assert not row(result)['accepted'] and row(result)['merge_status']!='merged'
    assert result['official_score'] is None


def test_extra_unsent_file_changes_input(fixture):
    root,p,r=fixture;(root/'web'/'other.bin').write_bytes(b'synthetic')
    result=run_batch(root,p,r)
    assert not result['coverage_complete'] and row(result)['reason']=='input_fingerprint_mismatch'


def test_no_call_with_record(fixture):
    root,p,r=fixture;r.append(dict(r[0],sample_id='empty',input_sha256=p['samples'][1]['input_sha256']))
    result=run_batch(root,p,r)
    assert not result['coverage_complete'] and next(x for x in result['rows'] if x['sample_id']=='empty')['reason']=='unexpected_record_for_no_call'


def test_code_change(fixture):
    root,p,r=fixture;p['code_sha256']='0'*64
    with pytest.raises(ValueError,match='code_fingerprint_mismatch'):run_batch(root,p,r)


def test_bad_plan(fixture):
    root,p,r=fixture;p['samples'].append(p['samples'][0])
    with pytest.raises(ValueError,match='duplicate_sample_or_folder'):validate_plan(p)


def test_path_traversal(fixture):
    root,p,r=fixture;p['samples'][0]['folder']='../web'
    with pytest.raises(ValueError,match='invalid_sample'):validate_plan(p)


def test_no_secret_path_read(fixture):
    root,p,r=fixture;(root/'web'/'.env').write_text('synthetic-placeholder')
    result=run_batch(root,p,r)
    assert not result['coverage_complete'] and row(result)['reason']=='forbidden_input_path'


def test_link_rejected(fixture):
    root,p,r=fixture;(root/'web'/'other.txt').symlink_to(root/'web'/'main.py')
    result=run_batch(root,p,r)
    assert row(result)['reason']=='linked_path'


def test_json_duplicate_keys(tmp_path):
    p=tmp_path/'duplicate.json';p.write_text('{"a":1,"a":2}')
    with pytest.raises(ValueError,match='duplicate_json_key'):_read_json(p)


def test_freeze_matches_fingerprints(fixture):
    from freeze_plan import freeze
    root,plan,records=fixture
    new=freeze(root,[dict(sample_id=s['sample_id'],folder=s['folder']) for s in plan['samples']],
        code_revision_label=plan['code_revision_label'],model=plan['model'],model_version=plan['model_version'],record_origin=plan['record_origin'])
    assert new==plan
    report=run_batch(root,new,records)
    assert len(report['plan_sha256'])==len(report['records_sha256'])==64
