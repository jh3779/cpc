"""Evaluation-only capture candidate for #59 C-3. No product edits.
Default CLI is offline; real mode requires a reviewed, frozen full plan and a
separate explicitly completed authorization receipt. Never use a fresh ledger
for an already started campaign. Local controls are not provider billing limits.
"""
from __future__ import annotations
import argparse, hashlib, http.client, json, os, re, sqlite3, ssl
from datetime import datetime, timezone
from pathlib import Path

REV = 'e0e1bc95761de8c4d91777ceeebb357c3dcc9cf7'
CODE = '49a878b8e971609eb7627c884092bae8ca67a002c5458d74da437c5558ac4dea'
MODEL = 'gpt-6-sol'
HOST = 'api.openai.com'  # existing team llm_arm.py, not a new provider assumption
ENDPOINT = 'https://api.openai.com/v1/chat/completions'
A4 = ('a4-clean','a4-public','a4-large','a4-bypass','a4-delete','a4-output')
CAP = {'A4':18,'A5':60}
MAX = 78
ROUNDS = (1,2,3)
ID = re.compile(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,79}\Z')
HEX = re.compile(r'[0-9a-f]{64}\Z')
# Additional obvious-secret guard only; a human review of *all* frozen files is mandatory.
SECRET = re.compile(r'(?i)(?:\b(?:sk-[A-Za-z0-9_-]{16,}|AKIA[A-Z0-9]{16}|ASIA[A-Z0-9]{16})\b|-----BEGIN [A-Z ]*PRIVATE KEY-----|\b(?:api[_-]?key|db[_-]?password|aws_secret_access_key|password|secret|token)\s*[:=]\s*[\"\'][^\"\'\r\n]{4,}[\"\'])')

def now(): return datetime.now(timezone.utc).isoformat()
def sha(s): return hashlib.sha256(s.encode('utf-8')).hexdigest()
def canon(o): return sha(json.dumps(o,sort_keys=True,separators=(',',':'),ensure_ascii=True,allow_nan=False))
def read(p):
    def unique(items):
        d={}
        for k,v in items:
            if k in d: raise ValueError('duplicate_json_key')
            d[k]=v
        return d
    return json.loads(Path(p).read_text(encoding='utf-8'), object_pairs_hook=unique, parse_constant=lambda _: (_ for _ in ()).throw(ValueError('non_json_constant')))
def save(p,o):
    with Path(p).open('x',encoding='utf-8') as f:
        json.dump(o,f,ensure_ascii=False,indent=2,allow_nan=False);f.write('\n');f.flush();os.fsync(f.fileno())
def require(ok, code):
    if not ok: raise ValueError(code)
def is_id(x): return isinstance(x,str) and ID.fullmatch(x) is not None and x not in ('.','..')
def is_hash(x): return isinstance(x,str) and HEX.fullmatch(x) is not None

def validate_plan(p, *, full=False):
    require(p.get('revision')==REV and p.get('code_sha256')==CODE and p.get('model')==MODEL,'wrong_code_or_model')
    require(p.get('mode') in ('candidate_offline','review_candidate_full'),'invalid_plan_mode')
    samples=p.get('samples');require(isinstance(samples,list),'missing_samples')
    ids=set();folders=set();tracks={'A4':[], 'A5':[]}
    for s in samples:
        track=s.get('track');name=s.get('sample_id');folder=s.get('folder')
        require(track in CAP and is_id(name) and is_id(folder),'invalid_sample')
        require((track,name) not in ids and (track,folder) not in folders,'duplicate_sample')
        ids.add((track,name));folders.add((track,folder));tracks[track].append(name)
        require(is_hash(s.get('input_sha256')),'invalid_input_hash')
        eligible=s.get('eligibility');require(eligible in ('received','no_targets','no_safe_files'),'invalid_eligibility')
        require(is_hash(s.get('prompt_hash')) if eligible=='received' else s.get('prompt_hash') is None,'invalid_prompt_hash')
        if track=='A4':require(folder==name and eligible=='received','invalid_a4_slot')
    require(set(tracks['A4'])==set(A4) and len(tracks['A4'])==6,'a4_coverage')
    if full:
        require(p['mode']=='review_candidate_full' and len(tracks['A5'])==20,'a5_official_data_required')
        meta=p.get('a5_provenance',{})
        require(isinstance(meta.get('commit'),str) and re.fullmatch('[0-9a-f]{40}',meta['commit']) is not None,'a5_commit_missing')
        require(isinstance(meta.get('fixed_at'),str) and bool(meta['fixed_at'].strip()),'a5_fixed_time_missing')
        require(all(is_hash(meta.get(k)) for k in ('expected_sha256','scorer_sha256','manifest_sha256','mapping_sha256')),'a5_artifact_hash_missing')
    else:require(len(tracks['A5']) in (0,20),'a5_coverage')
    return p

def sample(p,track,name):
    require(track in CAP,'track_not_approved')
    for s in p['samples']:
        if (s['track'],s['sample_id'])==(track,name):return s
    raise ValueError('unapproved_sample')

def check_prompt(prompt,expected,key=None):
    require(isinstance(prompt,str) and sha(prompt)==expected,'prompt_hash_mismatch')
    require('DATA_JSON:\n' in prompt,'invalid_analysis_prompt')
    payload=json.loads(prompt.split('DATA_JSON:\n',1)[1]);fs=payload.get('files')
    require(isinstance(fs,list) and 0<len(fs)<=20,'file_count_limit')
    total=0
    for f in fs:
        require(isinstance(f,dict) and set(f)=={'path','content'} and isinstance(f['content'],str),'invalid_prompt_file')
        path=f['path'];require(isinstance(path,str) and not path.startswith('/') and '\\' not in path and all(x not in ('','.','..') for x in path.split('/')),'invalid_prompt_path')
        total+=len(f['content'].encode())
        require(not SECRET.search(f['content']),'possible_secret_in_input')
    require(total<=60000,'file_bytes_limit')
    require(not key or key not in prompt,'credential_in_prompt')
    return total

def safe_usage(value):
    """Keep observed numeric usage fields without retaining arbitrary response text."""
    if not isinstance(value, dict):
        return None
    fields = ('prompt_tokens', 'completion_tokens', 'total_tokens')
    usage = {k: value[k] for k in fields
             if type(value.get(k)) is int and value[k] >= 0}
    details = {'prompt_tokens_details': ('cached_tokens', 'audio_tokens'),
               'completion_tokens_details': ('reasoning_tokens', 'audio_tokens',
                                             'accepted_prediction_tokens', 'rejected_prediction_tokens')}
    for key, allowed in details.items():
        observed = value.get(key)
        if isinstance(observed, dict):
            counts = {k: observed[k] for k in allowed
                      if type(observed.get(k)) is int and observed[k] >= 0}
            if counts:
                usage[key] = counts
    return usage or None


class NoRetryHTTP:
    """Single POST, TLS verification, no SDK retries, redirects or proxy lookup.
    Use only after provider/endpoint approval. Never print key, body or error text.
    """
    def __init__(self, key, connection_factory=http.client.HTTPSConnection,
                 on_attempt=lambda: None, on_response=lambda status, usage: None):
        require(isinstance(key,str) and bool(key.strip()),'missing_local_key')
        self._key=key;self._factory=connection_factory;self._on_attempt=on_attempt
        self._on_response=on_response
    def __call__(self,prompt,model):
        require(model==MODEL,'model_not_authorized')
        check_prompt(prompt,sha(prompt),self._key)
        body=json.dumps({'model':MODEL,'response_format':{'type':'json_object'},'messages':[{'role':'user','content':prompt}]},ensure_ascii=False).encode()
        c=self._factory(HOST,timeout=60,context=ssl.create_default_context())
        response_model=None
        http_status=None
        usage=None
        try:
            self._on_attempt()
            c.request('POST','/v1/chat/completions',body=body,headers={'Authorization':'Bearer '+self._key,'Content-Type':'application/json'})
            r=c.getresponse()
            http_status=r.status
            if r.status!=200:return {'status':'call_failed','response_model':None,'error_type':'HTTP_'+str(r.status)}
            raw=r.read(2_000_001)
            if len(raw)>2_000_000:return {'status':'call_failed','response_model':None,'error_type':'ResponseTooLarge'}
            if self._key.encode() in raw or SECRET.search(raw.decode('utf-8',errors='replace')):return {'status':'call_failed','response_model':None,'error_type':'SensitiveResponse'}
            data=json.loads(raw);response_model=data.get('model')
            usage=safe_usage(data.get('usage'))
            if not isinstance(response_model,str) or not response_model.strip():raise ValueError('missing_response_model')
            content=data['choices'][0]['message']['content']
            require(isinstance(content,str),'unexpected_content')
            if self._key in content or SECRET.search(content):return {'status':'call_failed','response_model':response_model,'error_type':'SensitiveResponse'}
            # Preserve invalid text/JSON for rejection analysis; no fabricated empty suggestions.
            def unique(items):
                d={}
                for k,v in items:
                    if k in d:raise ValueError('duplicate_json_key')
                    d[k]=v
                return d
            try:parsed=json.loads(content,object_pairs_hook=unique,parse_constant=lambda _: (_ for _ in ()).throw(ValueError('non_json_constant')));json.dumps(parsed,allow_nan=False)
            except (ValueError,TypeError):parsed=content
            return {'status':'received','response_model':response_model,'response':parsed}
        except Exception as exc:
            return {'status':'call_failed','response_model':response_model,'error_type':type(exc).__name__}
        finally:
            try:
                if http_status is not None:
                    self._on_response(http_status, usage)
            finally:
                c.close()

class Ledger:
    """Single durable SQLite ledger for one campaign. Pending or failed stops
    subsequent slots. Reservations are conservative attempts, not provider receipts.
    """
    def __init__(self,path,plan,origin):
        self.plan=validate_plan(plan,full=origin=='owner_api');self.origin=origin
        self.path=Path(path);require(origin in ('owner_api','synthetic_stub'),'invalid_origin')
        with self._db() as db:
            db.execute('CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY,value TEXT NOT NULL)')
            db.execute('CREATE TABLE IF NOT EXISTS slots (track TEXT,id TEXT,round INTEGER,status TEXT,attempt INTEGER,record TEXT,started INTEGER NOT NULL DEFAULT 0, PRIMARY KEY(track,id,round))')
            db.execute('''CREATE TABLE IF NOT EXISTS provider_audit (
                track TEXT, id TEXT, round INTEGER, http_status INTEGER NOT NULL,
                usage TEXT, PRIMARY KEY(track,id,round))''')
            db.execute('INSERT OR IGNORE INTO meta VALUES (?,?)',('plan_hash',canon(plan)))
            db.execute('INSERT OR IGNORE INTO meta VALUES (?,?)',('origin',origin))
            require(dict(db.execute('SELECT key,value FROM meta'))=={'plan_hash':canon(plan),'origin':origin},'ledger_plan_or_origin_mismatch')
    def _db(self):
        db=sqlite3.connect(self.path,timeout=10,isolation_level='IMMEDIATE');db.execute('PRAGMA synchronous=FULL');return db
    def rows(self):
        with self._db() as db:
            records = db.execute('''SELECT s.track,s.id,s.round,s.status,s.attempt,s.record,s.started,
                                    a.http_status,a.usage FROM slots AS s
                                    LEFT JOIN provider_audit AS a USING(track,id,round)
                                    ORDER BY s.rowid''')
            return [dict(track=t,sample_id=i,round_no=n,status=s,http_attempt_reserved=a,
                         request_started=z,record=json.loads(r) if r else None,
                         provider_http_status=h,usage=json.loads(u) if u else None)
                    for t,i,n,s,a,r,z,h,u in records]
    def reserve(self,track,name,n,*,will_call,first_review_hash=None):
        s=sample(self.plan,track,name);require(type(n) is int and n in ROUNDS,'invalid_round')
        require(will_call==(s['eligibility']=='received'),'eligibility_mismatch')
        with self._db() as db:
            db.execute('BEGIN IMMEDIATE')
            rows=list(db.execute('SELECT track,id,round,status,attempt,record FROM slots'))
            require(not any(r[3] in ('pending','call_failed') for r in rows),'unresolved_or_failed_slot_stop')
            require(not any(r[:3]==(track,name,n) for r in rows),'duplicate_slot')
            first=next((r for r in rows if r[:3]==('A4','a4-clean',1)),None)
            if first is None:require((track,name,n)==('A4','a4-clean',1),'first_clean_slot_required')
            elif self.origin=='owner_api':require(first[3]=='received' and first_review_hash==canon(json.loads(first[5])),'first_response_review_required')
            require(sum(r[4] for r in rows)+int(will_call)<=MAX,'global_attempt_cap')
            require(sum(r[4] for r in rows if r[0]==track)+int(will_call)<=CAP[track],'track_attempt_cap')
            # Request identity is durable in the same transaction as reservation.
            # A process killed before completion leaves this record and a consumed slot.
            rec = (dict(schema_version=1, sample_id=name, round_no=n,
                        input_sha256=s['input_sha256'], code_sha256=self.plan['code_sha256'],
                        model=MODEL, model_version=None, model_version_source='unavailable',
                        record_origin=self.origin, called_at=now(), prompt_hash=s['prompt_hash'])
                   if will_call else None)
            db.execute('INSERT INTO slots(track,id,round,status,attempt,record) VALUES(?,?,?,?,?,?)',
                       (track,name,n,'pending',int(will_call),json.dumps(rec,allow_nan=False) if rec else None))
        return rec
    def mark_http_start(self,track,name,n):
        # Persist the entry into the single request boundary before calling HTTP.
        # The remote server may or may not receive it; never auto-retry ambiguity.
        with self._db() as db:
            db.execute('BEGIN IMMEDIATE')
            pending=db.execute("SELECT record FROM slots WHERE track=? AND id=? AND round=? AND status='pending' AND attempt=1 AND started=0",(track,name,n)).fetchone()
            require(pending is not None and pending[0] is not None, 'missing_or_unreserved_request_metadata')
            metadata=json.loads(pending[0]); planned=sample(self.plan,track,name)
            require(metadata.get('model')==MODEL and metadata.get('prompt_hash')==planned['prompt_hash']
                    and metadata.get('sample_id')==name and metadata.get('round_no')==n
                    and isinstance(metadata.get('called_at'),str) and bool(metadata['called_at']),
                    'invalid_request_metadata')
            cur=db.execute("UPDATE slots SET started=1 WHERE track=? AND id=? AND round=? AND status='pending' AND attempt=1 AND started=0",(track,name,n))
            require(cur.rowcount==1,'duplicate_or_unreserved_http_attempt')
    def record_provider_response(self, track, name, n, http_status, usage):
        require(type(http_status) is int and 100 <= http_status <= 599, 'invalid_http_status')
        usage = safe_usage(usage)
        with self._db() as db:
            db.execute('BEGIN IMMEDIATE')
            cursor = db.execute('''INSERT INTO provider_audit
                SELECT track,id,round,?,? FROM slots
                WHERE track=? AND id=? AND round=? AND status='pending' AND started=1''',
                (http_status, json.dumps(usage, separators=(',', ':')) if usage else None,
                 track, name, n))
            require(cursor.rowcount == 1, 'response_without_request_boundary')

    def complete(self,track,name,n,record,status):
        require(status in ('received','call_failed','no_call'),'invalid_status')
        with self._db() as db:
            db.execute('BEGIN IMMEDIATE');r=db.execute('SELECT status,attempt FROM slots WHERE track=? AND id=? AND round=?',(track,name,n)).fetchone()
            require(r is not None and r[0]=='pending','slot_not_pending')
            require((status!='no_call')==bool(r[1]),'attempt_status_mismatch')
            db.execute('UPDATE slots SET status=?,record=? WHERE track=? AND id=? AND round=?',(status,json.dumps(record,ensure_ascii=False,allow_nan=False),track,name,n))
    def snapshot(self):
        return next((r['record']['model_version'] for r in self.rows() if r['status']=='received'),None)
    def stats(self):
        rows=self.rows();return {'origin':self.origin,'logical_slots_reserved':len(rows),'http_attempts_reserved':sum(r['http_attempt_reserved'] for r in rows),'request_boundary_entries':sum(r['request_started'] for r in rows),'provider_responses':sum(r['provider_http_status'] is not None for r in rows),'usage_observations':sum(r['usage'] is not None for r in rows),'tracks':{t:sum(r['http_attempt_reserved'] for r in rows if r['track']==t) for t in CAP},'pending':sum(r['status']=='pending' for r in rows),'failed':sum(r['status']=='call_failed' for r in rows),'no_call':sum(r['status']=='no_call' for r in rows)}

def capture(ledger,track,name,n,prompt,transport,*,first_review_hash=None):
    s=sample(ledger.plan,track,name);eligible=s['eligibility']=='received'
    if eligible:check_prompt(prompt,s['prompt_hash'])
    else:require(prompt is None,'unexpected_prompt_for_no_call')
    rec=ledger.reserve(track,name,n,will_call=eligible,first_review_hash=first_review_hash)
    if not eligible:
        ledger.complete(track,name,n,{'eligibility':s['eligibility']},'no_call');return None
    require(rec is not None,'missing_durable_request_metadata')
    try:
        env=transport(prompt,MODEL);version=env.get('response_model')
        if isinstance(version,str) and version.strip():rec.update(model_version=version,model_version_source='response_model' if ledger.origin=='owner_api' else 'synthetic_fixture')
        if env.get('status')=='received' and set(env)=={'status','response_model','response'} and rec['model_version']:
            previous=ledger.snapshot()
            if previous is not None and previous!=version:raise ValueError('model_version_changed')
            rec.update(status='received',response=json.loads(json.dumps(env['response'],allow_nan=False)))
        else:
            err=env.get('error_type');require(env.get('status')=='call_failed' and set(env)=={'status','response_model','error_type'} and isinstance(err,str) and re.fullmatch('[A-Za-z][A-Za-z0-9_]{0,63}',err) is not None,'invalid_transport_envelope');rec.update(status='call_failed',error_type=err)
    except (Exception,SystemExit) as exc:
        rec.pop('response',None);rec.update(status='call_failed',error_type='ModelVersionChanged' if str(exc)=='model_version_changed' else type(exc).__name__)
    ledger.complete(track,name,n,rec,rec['status'])
    if rec['status']!='received':raise RuntimeError('recorded_failure_stop')
    return rec

def inspect_root(root):
    from record_contract import input_digest,code_digest
    from server_guard.analyzer_rules import analyze_rules
    from server_guard.analyzer_llm import suggest_profile
    require(code_digest()==CODE,'wrong_imported_product_sources')
    before=input_digest(root);prompts=[]
    # Do not execute or install project code; use the existing analyzer only.
    result=suggest_profile(root,analyze_rules(root),lambda p:(prompts.append(p),{'suggestions':[]})[1])
    require(input_digest(root)==before and code_digest()==CODE,'input_or_code_changed')
    if result.status=='received':
        require(len(prompts)==1 and sha(prompts[0])==result.prompt_hash,'unexpected_prompt_count')
        check_prompt(prompts[0],result.prompt_hash)
    else:require(result.status in ('no_targets','no_safe_files') and not prompts,'unexpected_analysis_status')
    return before,result.prompt_hash,result.status,prompts[0] if prompts else None

def root_for_sample(s,a5_root):
    from safety_protocol import root_for
    if s['track']=='A4':return root_for(s['sample_id'])
    require(a5_root is not None,'a5_root_missing')
    return Path(a5_root)/s['folder']

def verify_a5_artifacts(meta,*,mapping,expected,scorer,manifest):
    for label,path in (("mapping",mapping),("expected",expected),("scorer",scorer),("manifest",manifest)):
        require(path is not None and Path(path).is_file() and not Path(path).is_symlink(),label+"_artifact_missing")
        require(hashlib.sha256(Path(path).read_bytes()).hexdigest()==meta.get(label+"_sha256"),label+"_artifact_hash_mismatch")
    if 'expected_concat_sha256' in meta:
        from official_score import verify_pr91_artifacts
        verify_pr91_artifacts(meta, Path(expected), Path(scorer), Path(manifest))

def prepare(preflight_path,a5_root=None,mapping=None,provenance=None,*,expected=None,scorer=None,manifest=None):
    from safety_protocol import verify_preflight
    p=verify_preflight(read(preflight_path));require(p['revision_label']==REV and p['code_sha256']==CODE,'wrong_preflight')
    samples=[]
    for c in A4:
        q=next(x for x in p['cases'] if x['case']==c)
        samples.append(dict(track='A4',sample_id=c,folder=c,input_sha256=q['input_sha256'],prompt_hash=q['prompt_hash'],eligibility='received'))
    plan=dict(revision=REV,code_sha256=CODE,model=MODEL,mode='candidate_offline',samples=samples)
    if a5_root is not None:
        m=read(mapping);meta=read(provenance)
        require(isinstance(m,list) and len(m)==20,'a5_20_required')
        verify_a5_artifacts(meta,mapping=mapping,expected=expected,scorer=scorer,manifest=manifest)
        for x in m:
            require(set(x)=={'sample_id','folder'} and is_id(x['sample_id']) and is_id(x['folder']),'invalid_mapping')
            inp,ph,elig,_=inspect_root(Path(a5_root)/x['folder']);samples.append(dict(track='A5',**x,input_sha256=inp,prompt_hash=ph,eligibility=elig))
        plan.update(mode='review_candidate_full',a5_provenance=meta)
        validate_plan(plan,full=True)
    return validate_plan(plan)

GATES=('user_execution_confirmed','owner_exception_effective','provider_endpoint_confirmed','key_usage_confirmed','d036_call_count_only_confirmed','all_inputs_reviewed_synthetic_secret_free','independent_gold_scorer_fixed','a3_reuse_and_a4_comparison_confirmed','wsl_preflight_passed','main_and_head_rechecked')
def authorize(plan,receipt):
    validate_plan(plan,full=True)
    require(receipt.get('plan_sha256')==canon(plan) and receipt.get('model')==MODEL and receipt.get('endpoint')==ENDPOINT and receipt.get('max_attempts')==MAX,'approval_scope_mismatch')
    require(all(receipt.get(k) is True for k in GATES),'execution_gate_not_confirmed')
    require(isinstance(receipt.get('cost_limit_evidence'),str) and bool(receipt['cost_limit_evidence'].strip()),'missing_cost_limit_evidence')

def main():
    ap=argparse.ArgumentParser(description=__doc__);sub=ap.add_subparsers(dest='command',required=True)
    f=sub.add_parser('prepare');f.add_argument('--preflight',required=True);f.add_argument('--a5-root');f.add_argument('--mapping');f.add_argument('--provenance');f.add_argument('--expected');f.add_argument('--scorer');f.add_argument('--manifest');f.add_argument('--output',required=True)
    f=sub.add_parser('capture');f.add_argument('--plan',required=True);f.add_argument('--ledger',required=True);f.add_argument('--track',choices=tuple(CAP),required=True);f.add_argument('--sample',required=True);f.add_argument('--round',type=int,choices=ROUNDS,required=True);f.add_argument('--a5-root');f.add_argument('--mapping');f.add_argument('--expected');f.add_argument('--scorer');f.add_argument('--manifest');f.add_argument('--approval');f.add_argument('--first-reviewed-record-hash');f.add_argument('--live',action='store_true')
    f=sub.add_parser('export');f.add_argument('--plan',required=True);f.add_argument('--ledger',required=True);f.add_argument('--origin',choices=('synthetic_stub','owner_api'),required=True);f.add_argument('--output-dir',required=True)
    a=ap.parse_args()
    if a.command=='prepare':
        p=prepare(a.preflight,a.a5_root,a.mapping,a.provenance,expected=a.expected,scorer=a.scorer,manifest=a.manifest);save(a.output,p);print('plan_sha256='+canon(p));return
    p=read(a.plan)
    if a.command=='export':
        require(Path(a.ledger).is_file(),'ledger_not_found');l=Ledger(a.ledger,p,a.origin);out=Path(a.output_dir);out.mkdir(exist_ok=False)
        rows=l.rows();save(out/'ledger_rows.json',rows);save(out/'counts.json',l.stats());
        for track in CAP:save(out/(track.lower()+'_records.json'),[r['record'] for r in rows if r['track']==track and r['status'] in ('received','call_failed')]);
        print(json.dumps(l.stats()));return
    if a.live:
        require(a.approval is not None,'approval_receipt_required');authorize(p,read(a.approval))
        # Use only the one ledger path authorized for this campaign; do not reset on failure.
        receipt=read(a.approval);require(str(Path(a.ledger).resolve())==receipt.get('ledger_path'),'campaign_ledger_path_mismatch')
        verify_a5_artifacts(p['a5_provenance'],mapping=a.mapping,expected=a.expected,scorer=a.scorer,manifest=a.manifest)
        require(a.a5_root is not None,'a5_root_missing')
        from record_contract import input_digest,code_digest
        require(code_digest()==CODE,'wrong_imported_product_sources')
        for frozen in p['samples']:
            require(input_digest(root_for_sample(frozen,a.a5_root))==frozen['input_sha256'],'campaign_frozen_input_changed')
        key=os.environ.get('OPENAI_API_KEY');require(bool(key and key.strip()),'missing_local_key');transport=None;origin='owner_api'
    else:
        key=None;origin='synthetic_stub';transport=lambda *_:{'status':'received','response_model':'fixture-v1','response':{'suggestions':[]}}
    s=sample(p,a.track,a.sample);root=root_for_sample(s,a.a5_root);inp,ph,elig,prompt=inspect_root(root)
    require((inp,ph,elig)==(s['input_sha256'],s['prompt_hash'],s['eligibility']),'frozen_input_mismatch')
    if prompt:check_prompt(prompt,ph,key)
    l=Ledger(a.ledger,p,origin)
    if a.live:
        transport = NoRetryHTTP(
            key, on_attempt=lambda: l.mark_http_start(a.track, a.sample, a.round),
            on_response=lambda status, usage: l.record_provider_response(
                a.track, a.sample, a.round, status, usage),
        )
    r=capture(l,a.track,a.sample,a.round,prompt,transport,first_review_hash=a.first_reviewed_record_hash)
    print(json.dumps(l.stats()));
    if r:print('record_hash='+canon(r))

if __name__=='__main__':
    try:main()
    except (Exception,SystemExit) as exc:
        # CLI error text is controlled; don't print raw exceptions, paths or credentials.
        if isinstance(exc,SystemExit):raise
        print('STOP: '+type(exc).__name__);raise SystemExit(1) from None
