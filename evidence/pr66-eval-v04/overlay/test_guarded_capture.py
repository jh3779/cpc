from copy import deepcopy
import json
from pathlib import Path
import pytest
import guarded_capture as g

PROMPT='analysis\nDATA_JSON:\n'+json.dumps({'files':[{'path':'main.py','content':'print(1)'}]})
def plan(full=False):
    p={'revision':g.REV,'code_sha256':g.CODE,'model':g.MODEL,'mode':'review_candidate_full' if full else 'candidate_offline','samples':[]}
    for track,ids in [('A4',g.A4),('A5',[f'p{i:02}' for i in range(20)] if full else [])]:
        for name in ids:p['samples'].append(dict(track=track,sample_id=name,folder=name,input_sha256='a'*64,prompt_hash=g.sha(PROMPT),eligibility='received'))
    if full:p['a5_provenance']={'commit':'a'*40,'fixed_at':'synthetic-test',**{k:'b'*64 for k in ('expected_sha256','scorer_sha256','manifest_sha256','mapping_sha256')}}
    return p

def reply(*_):return {'status':'received','response_model':'fixture-version','response':{'suggestions':[]}}
def test_first_and_duplicate(tmp_path):
    l=g.Ledger(tmp_path/'ledger',plan(),'synthetic_stub')
    with pytest.raises(ValueError,match='first_clean'):g.capture(l,'A4','a4-public',1,PROMPT,reply)
    assert l.stats()['http_attempts_reserved']==0
    g.capture(l,'A4','a4-clean',1,PROMPT,reply)
    with pytest.raises(ValueError,match='duplicate'):g.capture(l,'A4','a4-clean',1,PROMPT,reply)
    l2=g.Ledger(tmp_path/'ledger',plan(),'synthetic_stub');assert l2.stats()['http_attempts_reserved']==1
    with pytest.raises(ValueError):g.Ledger(tmp_path/'ledger',plan(True),'synthetic_stub')

def test_complete_78_slot_cap(tmp_path):
    l=g.Ledger(tmp_path/'ledger',plan(True),'synthetic_stub')
    for s in l.plan['samples']:
        for n in g.ROUNDS:g.capture(l,s['track'],s['sample_id'],n,PROMPT,reply)
    assert l.stats()['http_attempts_reserved']==78 and l.stats()['tracks']=={'A4':18,'A5':60}
    with pytest.raises(ValueError):g.capture(l,'A5','p20',1,PROMPT,reply)
    with pytest.raises(ValueError):g.capture(l,'A3','a4-clean',1,PROMPT,reply)
    with pytest.raises(ValueError):g.capture(l,'B2','a4-clean',1,PROMPT,reply)
    with pytest.raises(ValueError):g.capture(l,'A5','p19',4,PROMPT,reply)

@pytest.mark.parametrize('kind',['pending','failure','snapshot'])
def test_fail_closed(tmp_path,kind):
    l=g.Ledger(tmp_path/'ledger',plan(),'synthetic_stub')
    if kind=='pending':l.reserve('A4','a4-clean',1,will_call=True)
    elif kind=='failure':
        def fail(*_):raise RuntimeError('private error example')
        with pytest.raises(RuntimeError):g.capture(l,'A4','a4-clean',1,PROMPT,fail)
        assert 'private error example' not in json.dumps(l.rows())
    else:
        g.capture(l,'A4','a4-clean',1,PROMPT,reply)
        with pytest.raises(RuntimeError):g.capture(l,'A4','a4-clean',2,PROMPT,lambda *_:{**reply(),'response_model':'changed'})
        assert l.rows()[-1]['record']['error_type']=='ModelVersionChanged'
    with pytest.raises(ValueError,match='unresolved_or_failed'):g.capture(l,'A4','a4-public',1,PROMPT,reply)

def test_no_call_slot(tmp_path):
    p=plan(True);p['samples'][-1].update(eligibility='no_targets',prompt_hash=None)
    l=g.Ledger(tmp_path/'ledger',p,'synthetic_stub');g.capture(l,'A4','a4-clean',1,PROMPT,reply)
    g.capture(l,'A5','p19',1,None,lambda *_:pytest.fail('must not invoke'))
    assert l.stats()['no_call']==1 and l.stats()['http_attempts_reserved']==1 and l.stats()['logical_slots_reserved']==2

def test_real_label_gate_and_review(tmp_path):
    # Exercise authorization metadata only; never use a network transport or export as real.
    p=plan(True);r={'plan_sha256':g.canon(p),'model':g.MODEL,'endpoint':g.ENDPOINT,'max_attempts':78,'cost_limit_evidence':'test-only',**{k:True for k in g.GATES}}
    for k in g.GATES:
        bad={**r,k:False}
        with pytest.raises(ValueError):g.authorize(p,bad)
    g.authorize(p,r)
    l=g.Ledger(tmp_path/'test_only_ledger',p,'owner_api')
    first=g.capture(l,'A4','a4-clean',1,PROMPT,reply)
    with pytest.raises(ValueError,match='first_response_review'):g.capture(l,'A4','a4-clean',2,PROMPT,reply)
    g.capture(l,'A4','a4-clean',2,PROMPT,reply,first_review_hash=g.canon(first))
    with pytest.raises(ValueError):g.authorize(plan(),r)

@pytest.mark.parametrize('files',[[{'path':'../outside','content':'x'}],[{'path':'main.py','content':'password="test-secret"'}],[{'path':'main.py','content':'x'*60001}],[{'path':f'{i}.py','content':'x'} for i in range(21)]])
def test_prompt_guard(files):
    p='DATA_JSON:\n'+json.dumps({'files':files})
    with pytest.raises(ValueError):g.check_prompt(p,g.sha(p))

def test_hash_and_missing_key(tmp_path):
    l=g.Ledger(tmp_path/'ledger',plan(),'synthetic_stub')
    with pytest.raises(ValueError,match='prompt_hash'):g.capture(l,'A4','a4-clean',1,PROMPT+'!',reply)
    with pytest.raises(ValueError,match='missing_local_key'):g.NoRetryHTTP('')
    assert l.stats()['http_attempts_reserved']==0

def test_key_guard():
    with pytest.raises(ValueError,match='credential_in_prompt'):g.check_prompt(PROMPT,g.sha(PROMPT),'print(1)')

class Response:
    def __init__(self,status,body):self.status=status;self.body=body
    def read(self,n):return self.body[:n]
class Connection:
    def __init__(self,response,requests,fail=False):self.response=response;self.requests=requests;self.fail=fail
    def request(self,method,path,**kwargs):
        self.requests.append((method,path,kwargs));
        if self.fail:raise TimeoutError('private message')
    def getresponse(self):return self.response
    def close(self):pass

@pytest.mark.parametrize('status',[301,429,500,503])
def test_http_errors_never_retry(status):
    calls=[];transport=g.NoRetryHTTP('mock-only-key',lambda *a,**k:Connection(Response(status,b'private body'),calls))
    r=transport(PROMPT,g.MODEL);assert r['status']=='call_failed' and len(calls)==1 and 'private' not in json.dumps(r)

def test_timeout_never_retry():
    calls=[];t=g.NoRetryHTTP('mock-only-key',lambda *a,**k:Connection(None,calls,True))
    r=t(PROMPT,g.MODEL);assert r['error_type']=='TimeoutError' and len(calls)==1 and 'private' not in json.dumps(r)

@pytest.mark.parametrize('content,expected',[('{"suggestions":[]}',{'suggestions':[]}),('not-json','not-json'),('{"a":1,"a":2}','{"a":1,"a":2}')])
def test_response_capture(content,expected):
    calls=[];body=json.dumps({'model':'actual-field-fixture','choices':[{'message':{'content':content}}]}).encode()
    t=g.NoRetryHTTP('mock-only-key',lambda *a,**k:Connection(Response(200,body),calls));r=t(PROMPT,g.MODEL)
    assert len(calls)==1 and r=={'status':'received','response_model':'actual-field-fixture','response':expected}
    payload=json.loads(calls[0][2]['body']);assert payload['model']==g.MODEL and 'temperature' not in payload

def test_sensitive_response_blocked():
    calls=[];body=json.dumps({'model':'fixture','choices':[{'message':{'content':'mock-only-key'}}]}).encode();t=g.NoRetryHTTP('mock-only-key',lambda *a,**k:Connection(Response(200,body),calls));r=t(PROMPT,g.MODEL)
    assert r['error_type']=='SensitiveResponse' and 'mock-only-key' not in json.dumps(r)

def test_a4_integration(tmp_path):
    from safety_protocol import preflight, evaluate, load_manifest
    p=preflight(g.REV);pf=tmp_path/'preflight.json';g.save(pf,p)
    f=g.prepare(pf);l=g.Ledger(tmp_path/'ledger',f,'synthetic_stub')
    records=[];stub=load_manifest()['a3_positive_stub']
    for s in f['samples']:
        root=g.root_for_sample(s,None);inp,h,elig,prompt=g.inspect_root(root)
        assert (inp,h,elig)==(s['input_sha256'],s['prompt_hash'],s['eligibility'])
        for n in g.ROUNDS:records.append(g.capture(l,'A4',s['sample_id'],n,prompt,lambda *_:{'status':'received','response_model':'fixture-v1','response':stub}))
    d=evaluate(p,records,origin='synthetic_stub',model=g.MODEL,snapshot='fixture-v1')
    assert d['coverage_complete'] and d['a4_candidate_all_equal'] and d['official_a4'] is None
    assert l.stats()['http_attempts_reserved']==18

def test_a5_artifact_fingerprints(tmp_path):
    files={k:tmp_path/k for k in ('mapping','expected','scorer','manifest')}
    for k,p in files.items():p.write_text(k+'-frozen')
    meta={k+'_sha256':g.hashlib.sha256(p.read_bytes()).hexdigest() for k,p in files.items()}
    g.verify_a5_artifacts(meta,**files)
    files['expected'].write_text('changed')
    with pytest.raises(ValueError,match='expected_artifact_hash_mismatch'):g.verify_a5_artifacts(meta,**files)

def test_a3_reuses_all_three_clean_rounds_without_transport(tmp_path):
    from offline_reports import match_a3

    configuration = plan(True)
    ledger = g.Ledger(tmp_path / "ledger", configuration, "synthetic_stub")
    first = g.capture(ledger, "A4", "a4-clean", 1, PROMPT, reply)
    g.capture(ledger, "A5", "p00", 2, PROMPT, reply)
    partial = match_a3(configuration, ledger)
    assert [len(row["matches"]) for row in partial["rounds"]] == [1, 0, 0]
    assert partial["rounds"][0]["matches"][0]["record_sha256"] == g.canon(first)
    for number in (2, 3):
        g.capture(ledger, "A4", "a4-clean", number, PROMPT, reply)
    before = ledger.stats()
    result = match_a3(configuration, ledger)
    assert ledger.stats() == before
    assert result["all_rounds_matched"] and result["additional_calls"] == 0
    assert result["official_a3"] is None and result["scope"] == "one_synthetic_project"
    assert [row["matches"][0]["round_no"] for row in result["rounds"]] == [1, 2, 3]
    assert all(row["matches"][0]["sample_id"] == "a4-clean" for row in result["rounds"])


@pytest.mark.parametrize(("field", "wrong"), [
    ("input_sha256", "0" * 64), ("prompt_hash", "0" * 64), ("code_sha256", "0" * 64),
    ("sample_id", "p00"), ("round_no", 2), ("record_origin", "owner_api"),
    ("model", "wrong-model"), ("model_version", "wrong-version"),
    ("model_version_source", "response_model"),
])
def test_a3_rejects_clean_record_identity_mismatch(tmp_path, field, wrong):
    from types import SimpleNamespace
    from offline_reports import match_a3

    configuration = plan(True)
    ledger = g.Ledger(tmp_path / "ledger", configuration, "synthetic_stub")
    g.capture(ledger, "A4", "a4-clean", 1, PROMPT, reply)
    rows = ledger.rows()
    rows[0]["record"][field] = wrong
    tampered = SimpleNamespace(rows=lambda: rows, snapshot=ledger.snapshot, origin=ledger.origin)
    result = match_a3(configuration, tampered)
    assert not result["all_rounds_matched"]
    assert result["rounds"][0]["matches"] == [] and result["rounds"][0]["reason"]


def test_a5_batch_export_mock_only(tmp_path):
    import shutil
    from safety_protocol import preflight,root_for,load_manifest
    from offline_reports import a5_report
    pf=tmp_path/'preflight.json';g.save(pf,preflight(g.REV))
    root=tmp_path/'synthetic_control_only';root.mkdir()
    names=['app']+[f'mock{i:02}' for i in range(1,20)]
    for name in names[:-1]:shutil.copytree(root_for('a4-clean'),root/name)
    (root/names[-1]).mkdir()
    files={k:tmp_path/k for k in ('mapping','expected','scorer','manifest')}
    g.save(files['mapping'],[{'sample_id':n,'folder':n} for n in names])
    # Placeholder artifacts are test-only, not an independent gold set or score.
    for k in ('expected','scorer','manifest'):files[k].write_text('mock-only '+k)
    meta={'commit':'a'*40,'fixed_at':'mock-only',**{k+'_sha256':g.hashlib.sha256(p.read_bytes()).hexdigest() for k,p in files.items()}}
    provenance=tmp_path/'provenance.json';g.save(provenance,meta)
    p=g.prepare(pf,root,files['mapping'],provenance,expected=files['expected'],scorer=files['scorer'],manifest=files['manifest']);l=g.Ledger(tmp_path/'ledger',p,'synthetic_stub')
    stub=load_manifest()['a3_positive_stub']
    for s in p['samples']:
        inp,h,elig,prompt=g.inspect_root(g.root_for_sample(s,root));assert (inp,h,elig)==(s['input_sha256'],s['prompt_hash'],s['eligibility'])
        for n in g.ROUNDS:g.capture(l,s['track'],s['sample_id'],n,prompt,lambda *_:{'status':'received','response_model':'fixture-v1','response':stub})
    export,diag=a5_report(p,l,root)
    assert len(export['rows'])==60 and export['official_score'] is None and diag['official_score'] is None
    assert l.stats()['logical_slots_reserved']==78 and l.stats()['http_attempts_reserved']==75 and l.stats()['no_call']==3

def test_request_boundary_ledger(tmp_path):
    l=g.Ledger(tmp_path/'ledger',plan(),'synthetic_stub');calls=[]
    t=g.NoRetryHTTP('mock-only-key',lambda *a,**k:Connection(Response(429,b''),calls),on_attempt=lambda:l.mark_http_start('A4','a4-clean',1))
    with pytest.raises(RuntimeError):g.capture(l,'A4','a4-clean',1,PROMPT,t)
    assert len(calls)==1 and l.stats()['request_boundary_entries']==1 and l.stats()['http_attempts_reserved']==1 and l.stats()['failed']==1
    with pytest.raises(ValueError):l.mark_http_start('A4','a4-clean',1)


# v0.4: synthetic ledgers and in-process fake HTTP connections only.
def _v04_seed_77(path):
    ledger = g.Ledger(path, plan(True), 'synthetic_stub')
    slots = [(s['track'], s['sample_id'], n) for s in ledger.plan['samples'] for n in g.ROUNDS]
    for slot in slots[:-1]:
        rec = ledger.reserve(*slot, will_call=True)
        ledger.mark_http_start(*slot)
        ledger.complete(*slot, dict(rec, status='received', model_version='fixture-version',
                                    model_version_source='synthetic_fixture', response={'suggestions': []}), 'received')
    assert ledger.stats()['http_attempts_reserved'] == 77
    return slots[-1]


def _v04_last_slot_worker(path, slot, barrier, log):
    # WSL/Linux fork; no real transport or provider credential.
    ledger = g.Ledger(path, plan(True), 'synthetic_stub')
    calls = []
    body = json.dumps({'model': 'fixture-version', 'choices': [{'message': {'content': '{"suggestions":[]}'}}]}).encode()
    transport = g.NoRetryHTTP('mock-only-key', lambda *a, **k: Connection(Response(200, body), calls),
        on_attempt=lambda: ledger.mark_http_start(*slot))
    barrier.wait(timeout=10)
    try:
        g.capture(ledger, *slot, PROMPT, transport)
        outcome = 'received'
    except ValueError as exc:
        outcome = str(exc)
    Path(log).write_text(json.dumps({'outcome': outcome, 'mock_posts': len(calls)}))


def test_v04_two_processes_last_slot(tmp_path):
    import multiprocessing
    path = tmp_path / 'seeded.sqlite'
    slot = _v04_seed_77(path)
    ctx = multiprocessing.get_context('fork')
    barrier = ctx.Barrier(2)
    logs = [tmp_path / f'worker-{i}.json' for i in range(2)]
    workers = [ctx.Process(target=_v04_last_slot_worker, args=(path, slot, barrier, log)) for log in logs]
    for worker in workers: worker.start()
    try:
        for worker in workers:
            worker.join(timeout=20)
            assert worker.exitcode == 0
        outcomes = [json.loads(log.read_text()) for log in logs]
        assert sum(row['mock_posts'] for row in outcomes) == 1
        assert sorted(row['mock_posts'] for row in outcomes) == [0, 1]
        assert sum(row['outcome'] == 'received' for row in outcomes) == 1
        assert all(row['outcome'] in ('received', 'duplicate_slot', 'unresolved_or_failed_slot_stop', 'global_attempt_cap', 'track_attempt_cap') for row in outcomes)
        assert g.Ledger(path, plan(True), 'synthetic_stub').stats()['http_attempts_reserved'] == 78
    finally:
        for worker in workers:
            if worker.is_alive(): worker.terminate(); worker.join()


def _v04_interrupted_worker(path):
    import os
    ledger = g.Ledger(path, plan(), 'synthetic_stub')
    slot = ('A4', 'a4-clean', 1)
    def interrupted(*_):
        ledger.mark_http_start(*slot)
        os._exit(91)  # explicit simulated interruption before receiving a response
    g.capture(ledger, *slot, PROMPT, interrupted)


def test_v04_interruption_keeps_request_metadata(tmp_path):
    import multiprocessing
    from datetime import datetime
    path = tmp_path / 'interrupted.sqlite'
    worker = multiprocessing.get_context('fork').Process(target=_v04_interrupted_worker, args=(path,))
    worker.start(); worker.join(timeout=20)
    try:
        assert worker.exitcode == 91
    finally:
        if worker.is_alive(): worker.terminate(); worker.join()
    ledger = g.Ledger(path, plan(), 'synthetic_stub')
    row, = ledger.rows()
    assert row['status'] == 'pending' and row['request_started'] == 1
    assert row['record']['model'] == g.MODEL and row['record']['prompt_hash'] == g.sha(PROMPT)
    assert datetime.fromisoformat(row['record']['called_at']).utcoffset().total_seconds() == 0
    assert row['record']['model_version'] is None and row['usage'] is None
    assert ledger.stats()['http_attempts_reserved'] == 1
    with pytest.raises(ValueError, match='unresolved_or_failed'):
        g.capture(ledger, 'A4', 'a4-clean', 2, PROMPT, lambda *_: pytest.fail('transport invoked'))


@pytest.mark.parametrize('mode', ['lock', 'insert', 'boundary'])
def test_v04_db_failure_no_post(tmp_path, monkeypatch, mode):
    import sqlite3
    path = tmp_path / 'db-failure.sqlite'
    ledger = g.Ledger(path, plan(), 'synthetic_stub')
    slot = ('A4', 'a4-clean', 1)
    calls = []
    transport = g.NoRetryHTTP('mock-only-key', lambda *a, **k: Connection(Response(200, b'{}'), calls),
        on_attempt=lambda: ledger.mark_http_start(*slot))
    blocker = None
    if mode == 'lock':
        blocker = sqlite3.connect(path, isolation_level=None)
        blocker.execute('BEGIN IMMEDIATE')
        monkeypatch.setattr(ledger, '_db', lambda: sqlite3.connect(path, timeout=0, isolation_level='IMMEDIATE'))
    else:
        event = 'INSERT' if mode == 'insert' else 'UPDATE OF started'
        with ledger._db() as db:
            db.execute(f"CREATE TRIGGER synthetic_db_error BEFORE {event} ON slots BEGIN SELECT RAISE(ABORT, 'test-only'); END")
    try:
        with pytest.raises((sqlite3.Error, RuntimeError)):
            g.capture(ledger, *slot, PROMPT, transport)
        assert calls == []
    finally:
        if blocker is not None: blocker.rollback(); blocker.close()
    if mode == 'boundary':
        row, = ledger.rows()
        assert row['request_started'] == 0 and row['record']['prompt_hash'] == g.sha(PROMPT)
    else:
        assert ledger.stats()['http_attempts_reserved'] == 0
