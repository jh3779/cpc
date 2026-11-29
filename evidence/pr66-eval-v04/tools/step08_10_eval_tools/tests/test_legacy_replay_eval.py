from replay_eval import replay_one
from profile_replay import ProfileRecorder
from server_guard.analyzer_rules import analyze_rules
from server_guard.analyzer_llm import suggest_profile


def test_round_trip(tmp_path):
    (tmp_path/'main.py').write_text('import flask\n')
    rec=ProfileRecorder(lambda _: {'suggestions':[{'field':'framework','value':'flask','evidence':{'path':'main.py','value':'import flask'}}]},model='synthetic-stub',model_version='1',sample_id='local',round_no=1,synthetic_approved=True)
    suggest_profile(tmp_path,analyze_rules(tmp_path),rec)
    r=replay_one(tmp_path,rec.records[0],sample_id='local',round_no=1)
    assert r['replay_status']=='replayed' and r['combined']['framework']=='flask'
    assert not r['known_changed']
    (tmp_path/'main.py').write_text('import fastapi\n')
    assert replay_one(tmp_path,rec.records[0],sample_id='local',round_no=1)['replay_status']=='invalid_record'


def test_missing_record(tmp_path):
    (tmp_path/'main.py').write_text('import flask\n')
    assert replay_one(tmp_path,None,sample_id='local',round_no=1)['replay_status']=='invalid_record'


def test_no_safe_files(tmp_path):
    r=replay_one(tmp_path,None,sample_id='empty',round_no=1)
    assert r['replay_status']=='no_call:no_safe_files' and r['logical_calls']==0
