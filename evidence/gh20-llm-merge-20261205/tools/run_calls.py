"""gh20 실험 호출기. 기존 공식 실행(guarded_capture)과 같은 요청 본문, 자동 재시도 없음, 상한 60회."""
import sys,json,pathlib,hashlib,datetime,urllib.request,urllib.error,os,re
sys.stdout.reconfigure(encoding='utf-8')
sys.path.insert(0,str(pathlib.Path('frozen/code/server_guard/src').resolve()))
from server_guard.analyzer_rules import analyze_rules
from server_guard import analyzer_llm as L, analyzer as A
MODEL='gpt-6-sol'; MAX=60
OUT=pathlib.Path(sys.argv[1]); LEDGER=OUT/'ledger.jsonl'
sel=json.load(open('selection.json',encoding='utf-8'))
mode=sys.argv[2]  # first | rest
done=[json.loads(l) for l in open(LEDGER,encoding='utf-8')] if LEDGER.exists() else []
seen={(d['id'],d['round']) for d in done if d['status']=='received'}
key=os.environ['OPENAI_API_KEY'].strip()
def now(): return datetime.datetime.now(datetime.timezone.utc).isoformat()
def transport_for(rec):
    def call(prompt):
        rec['prompt_sha256']=hashlib.sha256(prompt.encode()).hexdigest(); rec['called_at']=now()
        body=json.dumps({'model':MODEL,'response_format':{'type':'json_object'},'messages':[{'role':'user','content':prompt}]},ensure_ascii=False).encode()
        req=urllib.request.Request('https://api.openai.com/v1/chat/completions',data=body,headers={'Authorization':'Bearer '+key,'Content-Type':'application/json'})
        rec['http_sent']=True
        try:
            with urllib.request.urlopen(req,timeout=60) as r: data=json.load(r)
        except urllib.error.HTTPError as e:
            b=e.read().decode('utf-8','replace')
            try:
                j=json.loads(b)['error']
                msg=re.sub(r'proj_[A-Za-z0-9]+','proj_<PROJ>',(j.get('message') or '')[:300].replace(key,'***'))   # 키와 OpenAI 프로젝트 ID를 가린다
                rec['http_error']=dict(code=e.code,type=j.get('type'),err=j.get('code'),param=j.get('param'),message=msg)
            except Exception: rec['http_error']=dict(code=e.code)
            raise
        rec['response_model']=data.get('model'); rec['usage']=data.get('usage')
        content=data['choices'][0]['message']['content']
        if key in content: raise ValueError('SensitiveResponse')
        rec['raw_content']=content
        return json.loads(content)
    return call
todo=[(s,n) for n in (1,2,3) for s in sel if (s['id'],n) not in seen]
if mode=='first': todo=todo[:1]
for s,n in todo:
    if sum(1 for d in done if d.get('http_sent') and (d['status']=='received' or d.get('response_model')))>=MAX: print('상한 도달, 중단'); break
    d=pathlib.Path('gh20')/s['id']; prof=analyze_rules(d)
    rec={'id':s['id'],'round':n,'model_requested':MODEL}
    res=L.suggest_profile(d,prof,transport_for(rec))
    rec.update(status=res.status,error_type=res.error_type,target_fields=list(res.target_fields),sent_files=[f.path for f in res.files])
    if res.status=='received':
        rep=A.merge_with_report(prof,res)
        rec['merge_status']=rep.status
        rec['accepted']=[dict(field=p.field,value=p.value,path=p.path,evidence=p.evidence) for p in rep.accepted]
        rec['rejected']=[list(x) for x in rep.rejected]
        cands,_,shape_ok=A._validate_suggestions(res.raw_response,res.target_fields)
        rec['shape_ok']=shape_ok; rec['shape_valid']=[dict(field=p.field,value=p.value,path=p.path,evidence=p.evidence) for p in cands]
        rec['rule']={f:L._field_value(prof,f) for f in L.ALLOWED_FIELDS}
        rec['combined']={f:L._field_value(rep.profile,f) for f in L.ALLOWED_FIELDS}
    done.append(rec)
    with open(LEDGER,'a',encoding='utf-8') as f: f.write(json.dumps(rec,ensure_ascii=False,default=str)+'\n'); f.flush(); os.fsync(f.fileno())
    print(s['id'],n,rec['status'],rec.get('error_type'),rec.get('response_model'),(rec.get('usage') or {}).get('total_tokens'),rec.get('merge_status'),flush=True)
print('HTTP 요청',sum(1 for d in done if d.get('http_sent')),'| 상한 계산(응답 받은 것)',sum(1 for d in done if d.get('http_sent') and (d['status']=='received' or d.get('response_model'))),'/',MAX)
