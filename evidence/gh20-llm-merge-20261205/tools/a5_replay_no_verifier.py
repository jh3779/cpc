import sys,json,pathlib,copy,types
sys.stdout.reconfigure(encoding='utf-8')
sys.path.insert(0,'frozen/code/server_guard/src')
from server_guard import analyzer as a
d=json.load(open('a5d.json',encoding='utf-8'))
recs={(r['sample_id'],r['round_no']):r for r in json.load(open('a5r.json',encoding='utf-8'))}
exp={p.stem:json.loads(p.read_text(encoding='utf-8')) for p in pathlib.Path('exp/code/server_guard/tests/data/expected').glob('*.json')}
F=['kind','runtime','framework','entry','port','needs.db_engine']
def get(p,f):
    for k in f.split('.'): p=p[k]
    return p
def put(p,f,v):
    ks=f.split('.')
    for k in ks[:-1]: p=p[k]
    p[ks[-1]]=v
def policy(prof,r,sug):
    # 고정본의 채택 정책(_apply_adoption_policy)만 적용, 근거 검증은 생략
    acc={x['field']:types.SimpleNamespace(value=x['value']) for x in sug}
    fake=types.SimpleNamespace(skipped_files=[tuple(s) for s in r['skipped_files']])
    prox=types.SimpleNamespace(kind=prof['kind'])
    real=a._field_value
    a._field_value=lambda p,f:get(prof,f)
    try: a._apply_adoption_policy(prox,fake,acc,[],incomplete=False)
    finally: a._field_value=real
    return {f:v.value for f,v in acc.items()}
res={}
detail={}
for r in d['rows']:
    sid,rn=r['sample_id'],r['round_no']
    rule=r['rule']
    sug=recs.get((sid,rn),{}).get('response',{}).get('suggestions',[]) if r['replay_status']=='replayed' else []
    sug=[x for x in sug if get(rule,x['field'])=='unknown']
    arms={'1 코드만':rule,'2 코드+LLM+검증기(실제)':r['combined'] if r['replay_status']=='replayed' else rule}
    p=copy.deepcopy(rule)
    for x in sug: put(p,x['field'],x['value'])
    arms['3 코드+LLM(검증기 없음)']=p
    q=copy.deepcopy(rule)
    if sug:
        for f,v in policy(rule,r,sug).items(): put(q,f,v)
    arms['4 코드+LLM(근거검증만 제거,채택정책 유지)']=q
    for name,pr in arms.items():
        c=sum(str(get(pr,f))==str(get(exp[sid],f)) for f in F)
        res.setdefault(name,{}).setdefault(rn,[0,0]); res[name][rn][0]+=c; res[name][rn][1]+=len(F)
        detail.setdefault((name,sid),{})[rn]=c
for n in sorted(res):
    v=res[n]; t=sum(x[0] for x in v.values()); m=sum(x[1] for x in v.values())
    print(n,[f'{v[k][0]}/{v[k][1]}' for k in (1,2,3)],f'합계 {t}/{m} ({t/m:.2%})')
print('--- 코드만과 달라진 프로젝트')
for (n,s),v in sorted(detail.items()):
    base=detail[('1 코드만',s)]
    if v!=base: print(n,s,[f'{base[k]}->{v[k]}' for k in (1,2,3)])
