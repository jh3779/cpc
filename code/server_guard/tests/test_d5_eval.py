"""Offline verification; fixtures are not model-performance evidence."""
from dataclasses import replace
from datetime import date, datetime
import json
import pytest
from server_guard.d5_cases import ALL_CASES, OLD15, OLD24, NEW16, TRACK_B, DATASET_VERSION, BASE_COMMIT
from server_guard.d5_eval import (M,X,E,U, ReplaySource, RuleSource, evaluate, compare, coverage,
                                  validate_cases, counts, main, valid_reply, fingerprint)
from server_guard.interpreters import Reply, llm_prompt, RuleInterpreter, score, _preserve_ok
from server_guard.llm_arm2 import hybrid_prompt


def test_frozen_dataset():
    validate_cases(ALL_CASES)
    assert [len(x) for x in (OLD15,OLD24,NEW16,TRACK_B)] == [15,24,16,6]
    assert coverage(NEW16)['positive_slots']=={'keep_until':7,'condition':2,'preserve':5}
    assert coverage(NEW16)['intent']=={'keep_until':5,'stop_after_event':2,'stop_now':4,'keep':2,'unclear':3}
    assert coverage(NEW16)['unique_texts']==15
    assert NEW16[6].text==NEW16[7].text and NEW16[6].today!=NEW16[7].today
    assert NEW16[6].expected.keep_until==date(2027,1,1) and NEW16[7].expected.keep_until==date(2028,2,29)
    assert [c.case_id for c in NEW16 if 'support_range' in c.tags]==['A01','A09']
    assert all(c.expected is None for c in TRACK_B)
    assert NEW16[11].expected.preserve==NEW16[12].expected.preserve==('업로드',)
    assert fingerprint(NEW16)!=fingerprint(NEW16[:-1])

@pytest.mark.parametrize('pred,status,dup',[(('로그','업로드'),M,False),(('업로드','로그'),M,False),(('로그',),X,False),
    (('로그','업로드','DB'),X,False),(('오류로그','업로드'),X,False),(('로그','업로드 파일'),M,False),
    (('로그','로그','업로드'),M,True),(('로그업로드',),X,False),((),X,False),(('로그','업로드 '),X,False),
    (('로그','업로드','업로드 파일'),M,True),(('로그','업로드는'),X,False)])
def test_preserve(pred,status,dup):
    f,d=compare(Reply('stop_now',preserve=('로그','업로드')),Reply('stop_now',preserve=pred))
    assert f['preserve']==status and bool(d['duplicate_preserve'])==dup

@pytest.mark.parametrize('r',[Reply('made_up'),Reply('keep','2026-11-23'),Reply('keep',datetime(2026,11,23)),
                             Reply('keep',condition=4),Reply('keep',preserve=('로그',1)),Reply('keep',preserve=['로그']),None])
def test_reply_validation(r):
    assert not valid_reply(r)

class Source:
    mode='fixture'
    def __init__(self, values):self.values=values;self.calls=[]
    def get(self,c):
        self.calls.append(c.case_id);v=self.values[c.case_id]
        if isinstance(v,BaseException):raise v
        return v,None,{'mode':'fixture'}


def test_same_reply_scored_once_and_empty_not_in_positive():
    vals={c.case_id:replace(c.expected,preserve=()) for c in NEW16}
    s=Source(vals);r=evaluate(NEW16,s)
    assert s.calls==[c.case_id for c in NEW16]
    assert r['legacy']['score']['preserve']==11
    assert r['lex_local']['slot_positive']['preserve'][M]==0
    assert r['lex_local']['slot_positive']['preserve']['planned']==5
    assert r['lex_local']['slot_empty']['preserve'][M]==11
    assert r['lex_local']['by_expected_intent']['unclear']['slot_positive']['preserve']['matched_per_planned'] is None


def test_unexpected_empty_slot_and_independent_intent():
    c=NEW16[0];got=Reply('stop_now',c.expected.keep_until,None,('DB',))
    r=evaluate([c],Source({c.case_id:got}));x=r['rows'][0]
    assert x['intentMatchResult']==X and x['per_field_result']['keep_until']==M
    assert x['status']==X and 'unexpected_stop_now' in x['failure_types']
    assert r['lex_local']['slot_empty']['preserve'][X]==1


def test_error_not_evaluated_and_interrupt():
    cs=NEW16[:4];src=Source({cs[0].case_id:RuntimeError('private detail'),cs[1].case_id:cs[1].expected,cs[2].case_id:KeyboardInterrupt(),cs[3].case_id:cs[3].expected})
    r=evaluate(cs,src);assert [x['status'] for x in r['rows']]==[E,M,U,U]
    assert r['rows'][0]['error_code']=='RuntimeError' and 'private detail' not in json.dumps(r)
    assert r['legacy']['valid_replies']==1 and not r['legacy']['complete'] and len(src.calls)==3
    assert r['lex_local']['overall']['matched_per_planned']==.25
    assert r['lex_local']['overall']['matched_per_evaluated']==.5
    assert not r['lex_local']['overall']['complete']


def test_invalid_reply_and_systemexit_do_not_abort():
    cs=NEW16[:3];r=evaluate(cs,Source({cs[0].case_id:Reply('unknown'),cs[1].case_id:SystemExit('private'),cs[2].case_id:cs[2].expected}))
    assert [x['status'] for x in r['rows']]==[E,E,M]
    assert r['rows'][0]['per_field_result']['intent']==E


def rec(c,mode='direct',raw=None,explicit=True):
    prompt=llm_prompt(c.text,c.today,version=2) if mode=='direct' else hybrid_prompt(c.text,c.today)
    if raw is None:
        raw={'intent':c.expected.intent,'keep_until':c.expected.keep_until.isoformat() if c.expected.keep_until else None,'condition':c.expected.condition,'preserve':list(c.expected.preserve)}
    r={'model':'fixture','run':0,'prompt':prompt,'output':raw}
    if explicit:r.update(case_id=c.case_id,today=c.today.isoformat(),dataset_version=DATASET_VERSION,source_commit=BASE_COMMIT)
    return r


def replay(rs,mode='direct'):
    return ReplaySource(rs,mode=mode,model='fixture',run=0)


def test_missing_is_not_unclear_and_duplicate_conflict():
    c=NEW16[4];r=evaluate([c],replay([]));assert r['rows'][0]['status']==U and r['legacy']['score'] is None
    rr=rec(c);r=evaluate([c],replay([rr,rr]));assert r['rows'][0]['error_code']=='record_conflict'
    r=evaluate([c],replay([rr]));assert r['rows'][0]['status']==M


def test_hybrid_same_prompt_different_date_and_no_metadata():
    a,b=NEW16[6:8];raw={'intent':'keep_until','anchor':{'type':'tomorrow','weekday':None,'week':None},'condition':None,'preserve':[]}
    ra,rb=rec(a,'hybrid',raw),rec(b,'hybrid',raw)
    assert ra['prompt']==rb['prompt']
    r=evaluate([a,b],replay([ra,rb],'hybrid'))
    assert [x['actual_reply']['keep_until'] for x in r['rows']]==['2027-01-01','2028-02-29']
    assert r['lex_local']['overall'][M]==2
    r=evaluate([a,b],replay([rec(a,'hybrid',raw,False)],'hybrid'))
    assert r['lex_local']['overall'][U]==2


def test_direct_wrong_date_metadata_missing_and_wrong_run():
    a,b=NEW16[6:8];r=rec(a);r['today']=b.today.isoformat()
    assert evaluate([a],replay([r]))['rows'][0]['status']==U
    r=rec(a);r['run']=1
    assert evaluate([a],replay([r]))['rows'][0]['status']==U


def test_raw_default_and_conversion_errors():
    c=NEW16[4];r=evaluate([c],replay([rec(c,raw={'keep_until':'bad'})]))
    row=r['rows'][0];assert row['status']==M and 'invalid_date' in row['raw_diagnostics']['issues'] and 'missing_intent' in row['raw_diagnostics']['issues']
    r=evaluate([c],replay([rec(c,raw={'intent':'unclear','keep_until':42,'condition':None,'preserve':[]})]));assert r['rows'][0]['status']==E
    r=evaluate([c],replay([rec(c,raw={'intent':'invalid','keep_until':None,'condition':None,'preserve':[]})]));assert r['rows'][0]['status']==E


def test_legacy_initial_requires_exact_prompt_sequence():
    rs=[rec(c,explicit=False) for c in OLD15]
    s=ReplaySource(rs+rs[-3:],mode='direct',model='fixture',run=0,legacy_initial=True)
    assert evaluate(OLD15,s)['legacy']['score']['exact']==15
    with pytest.raises(ValueError):ReplaySource(rs[::-1],mode='direct',model='fixture',run=0,legacy_initial=True)


def test_track_b_has_no_score():
    r=evaluate(TRACK_B,RuleSource());assert not r['scored'] and 'lex_local' not in r and 'legacy' not in r
    assert r['review_status_counts']=={'ReviewPending':6}
    assert all(x['review_note']=='manual_review_required' and x['expected_reply'] is None for x in r['rows'])


def test_rule_regression_and_approved_scoring():
    for cs,old,new in [(OLD15,13,11),(OLD24,21,20),(NEW16,9,8)]:
        r=evaluate(cs,RuleSource())
        assert r['legacy']['score']==score(RuleInterpreter(),[(c.text,c.today,c.expected) for c in cs])
        assert r['legacy']['score']['exact']==old and r['lex_local']['overall'][M]==new
        assert r['lex_local']['overall'][E]==r['lex_local']['overall'][U]==0


def test_duplicate_input_and_zero_denominator():
    with pytest.raises(ValueError):validate_cases([NEW16[0],NEW16[0]])
    with pytest.raises(ValueError):validate_cases([NEW16[0],replace(NEW16[0],case_id='other')])
    assert counts([])['matched_per_planned'] is None


def test_cli_no_overwrite_no_live(tmp_path):
    out=tmp_path/'test.json';main(['--dataset','new16','--out',str(out)])
    assert out.exists() and out.with_suffix('.csv').exists()
    with pytest.raises(SystemExit):main(['--dataset','new16','--out',str(out)])
    with pytest.raises(SystemExit):main(['--mode','live','--out',str(tmp_path/'live.json')])


def test_frozen_manifest_rejects_changed_gold():
    from server_guard.d5_cases import DATASETS
    from server_guard.d5_eval import validate_frozen_datasets
    validate_frozen_datasets()
    altered=dict(DATASETS)
    altered['new16']=(replace(NEW16[0],expected=Reply('keep')),)+NEW16[1:]
    with pytest.raises(ValueError,match='Frozen dataset changed'): validate_frozen_datasets(altered)


def test_interrupt_stops_later_datasets_too():
    from server_guard.d5_eval import evaluate_many
    source=Source({OLD15[0].case_id:KeyboardInterrupt()})
    reports=evaluate_many(('old15','new16','trackB'),source)
    assert source.calls==['G01']
    assert reports['new16']['lex_local']['overall'][U]==16
    assert reports['trackB']['review_status_counts']=={U:6}


def test_export_redacts_likely_secret_without_changing_score():
    c=NEW16[0]
    s=Source({c.case_id:Reply(c.expected.intent,c.expected.keep_until,None,('sk-example12345678',))})
    r=evaluate([c],s)
    assert r['rows'][0]['status']==X and r['rows'][0]['output_redacted']
    assert 'sk-example12345678' not in json.dumps(r)
