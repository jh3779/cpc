"""공개본 기록(run/ledger_export.json)으로 정답지 v1·v2를 같은 방식으로 채점한다(새 호출 없음).
실행: python -I tools/score_versions.py <evidence/gh20-llm-merge-20261205 폴더>
v1 해시는 run/plan_frozen.json(CRLF 기준), v2 해시는 answers/ai_answers_v2_changes.md(LF 기준)와 대조한다."""
import sys,json,csv,math,collections,pathlib,hashlib,io,re
sys.stdout.reconfigure(encoding='utf-8')
D=pathlib.Path(sys.argv[1])
F=['kind','runtime','framework','entry','port','needs.db_engine']
def load(name):
    b=(D/'answers'/name).read_bytes().replace(b'\r\n',b'\n')
    return b,{r['id']:{f:r[f].strip() for f in F} for r in csv.DictReader(io.StringIO(b.decode('utf-8-sig')))}
plan=json.load(open(D/'run/plan_frozen.json',encoding='utf-8'))
b1,g1=load('ai_answers.csv'); assert hashlib.sha256(b1.replace(b'\n',b'\r\n')).hexdigest()==plan['answer_key']['sha256'],'v1 해시 불일치'
b2,g2=load('ai_answers_v2.csv'); want=re.search(r'SHA-256 `([0-9a-f]{64})`',(D/'answers/ai_answers_v2_changes.md').read_text(encoding='utf-8')).group(1)
assert hashlib.sha256(b2).hexdigest()==want,'v2 해시 불일치'
recs=[r for r in json.load(open(D/'run/ledger_export.json',encoding='utf-8')) if r['status']=='received']
assert len(recs)==60 and len({(r['id'],r['round']) for r in recs})==60
ARMS=['A 코드만','B 코드+AI','C 코드+AI+검증기']
def score(gold,label):
    T={a:dict(c=0,good=0,bad=0,proj=collections.Counter(),rounds=collections.Counter()) for a in ARMS}
    for r in recs:
        rule={f:str(r['rule'][f]) for f in F}; b=dict(rule)
        for p in r['shape_valid']:
            if p['field'] in F and rule[p['field']]=='unknown': b[p['field']]=str(p['value'])
        c={f:str(r['combined'][f]) for f in F}
        for a,p in zip(ARMS,[rule,b,c]):
            for f in F:
                ok=p[f]==gold[r['id']][f]; t=T[a]; t['c']+=ok; t['proj'][r['id']]+=ok; t['rounds'][r['round']]+=ok
                if rule[f]=='unknown' and p[f]!='unknown': t['good' if ok else 'bad']+=1
    print(f'[{label}]')
    for a in ARMS:
        t=T[a]; print(f"  {a:16} 회차 {[t['rounds'][n] for n in (1,2,3)]} 합계 {t['c']}/360 ({t['c']/3.6:.2f}%) | 맞게 채움 {t['good']} | 틀리게 채움 {t['bad']}")
    for x,y in ((0,1),(1,2),(0,2)):
        X,Y=T[ARMS[x]]['proj'],T[ARMS[y]]['proj']
        up=sum(Y[s]>X[s] for s in gold); dn=sum(Y[s]<X[s] for s in gold); n=up+dn
        p=min(1,2*sum(math.comb(n,i) for i in range(min(up,dn)+1))/2**n) if n else 1.0
        print(f"  {ARMS[x]} → {ARMS[y]}: 개선 {up} · 악화 {dn} · 동일 {20-n} · p={p:.3f}")
score(g1,'v1 (호출 전 고정, 주 결론)')
score(g2,'v2 (사후 수정, 민감도 분석)')
