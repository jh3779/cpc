import sys,json,csv,math,collections,pathlib,hashlib
sys.stdout.reconfigure(encoding='utf-8')
D=pathlib.Path(sys.argv[1])
plan=json.load(open(D/'run/plan_frozen.json',encoding='utf-8'))
assert hashlib.sha256(open(D/'ai_answers.csv','rb').read()).hexdigest()==plan['answer_key']['sha256'],'정답지 변경됨'
F=plan['fields']
gold={r['id']:{f:r[f].strip() for f in F} for r in csv.DictReader(open(D/'ai_answers.csv',encoding='utf-8-sig'))}
recs=[json.loads(l) for l in open(D/'run/ledger.jsonl',encoding='utf-8')]
recs=[r for r in recs if r['status']=='received']
assert len(recs)==60 and len({(r['id'],r['round']) for r in recs})==60
ARMS=['A 코드만','B 코드+AI','C 코드+AI+검증기']
T={a:dict(c=0,good=0,bad=0,proj=collections.Counter(),rounds=collections.Counter()) for a in ARMS}
sug_n=0; rej=collections.Counter(); gold_unknown=0; rule_wrong=0
cell=collections.Counter()
for r in recs:
    rule={f:str(r['rule'][f]) for f in F}
    b=dict(rule)
    for p in r['shape_valid']:
        if p['field'] in F and rule[p['field']]=='unknown': b[p['field']]=str(p['value'])
    c={f:str(r['combined'][f]) for f in F}
    sug_n+=len(r['shape_valid'])
    for x in r['rejected']: rej[x[1]]+=1
    for a,p in zip(ARMS,[rule,b,c]):
        for f in F:
            ok=p[f]==gold[r['id']][f]; t=T[a]; t['c']+=ok; t['proj'][r['id']]+=ok; t['rounds'][r['round']]+=ok
            if rule[f]=='unknown' and p[f]!='unknown': t['good' if ok else 'bad']+=1
            if a!=ARMS[0] and p[f]!=rule[f]: cell[(a,r['id'],f,'O' if ok else 'X')]+=1
    if r['round']==1:
        gold_unknown+=sum(gold[r['id']][f]=='unknown' for f in F)
        rule_wrong+=sum(rule[f]!=gold[r['id']][f] for f in F)
print(f"회차당: 정답 unknown 칸 {gold_unknown}/120, 코드가 틀린 칸 {rule_wrong}")
for a in ARMS:
    t=T[a]; print(f"{a:16} 회차 {[t['rounds'][n] for n in (1,2,3)]} 합계 {t['c']}/360 ({t['c']/3.6:.2f}%) | 빈칸 맞게 채움 {t['good']} | 틀리게 채움 {t['bad']}")
def sign(x,y):
    up=sum(T[y]['proj'][s]>T[x]['proj'][s] for s in gold); dn=sum(T[y]['proj'][s]<T[x]['proj'][s] for s in gold); n=up+dn
    p=min(1,2*sum(math.comb(n,i) for i in range(min(up,dn)+1))/2**n) if n else 1.0
    print(f"  {x} → {y}: 개선 {up} · 악화 {dn} · 동일 {20-n} · p={p:.3f}")
sign(ARMS[0],ARMS[1]); sign(ARMS[1],ARMS[2]); sign(ARMS[0],ARMS[2])
print('형식 통과 제안',sug_n,'| 거절 사유',dict(rej))
print('--- 코드와 달라진 칸 (조건, 프로젝트, 필드, 정답 여부: 회수)')
for k,v in sorted(cell.items()): print(' ',k[0][:1],k[1][:2],k[2],k[3],v)
tok=sum((json.loads(l).get('usage') or {}).get('total_tokens',0) for l in open(D/'run/ledger.jsonl',encoding='utf-8'))
print('총 토큰',tok)
