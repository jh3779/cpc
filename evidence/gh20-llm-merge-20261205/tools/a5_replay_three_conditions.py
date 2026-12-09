import sys,json,pathlib,math
exec(open('noverify.py',encoding='utf-8').read().split("res={}")[0])
def score(keydir):
    exp={p.stem:json.loads(p.read_text(encoding='utf-8')) for p in pathlib.Path(keydir).glob('*.json')}
    arms=['A 코드만','B 코드+AI','C 코드+AI+검증기']
    T={n:dict(c=0,good=0,bad=0,proj={}) for n in arms}
    for r in d['rows']:
        sid,rn=r['sample_id'],r['round_no']; rule=r['rule']; rep=r['replay_status']=='replayed'
        sug=[x for x in recs[(sid,rn)]['response']['suggestions'] if get(rule,x['field'])=='unknown'] if rep else []
        b=copy.deepcopy(rule)
        for x in sug: put(b,x['field'],x['value'])
        for n,p in zip(arms,[rule,b,r['combined'] if rep else rule]):
            t=T[n]
            for f in F:
                ok=str(get(p,f))==str(get(exp[sid],f)); t['c']+=ok
                t['proj'][sid]=t['proj'].get(sid,0)+ok
                if get(rule,f)=='unknown' and get(p,f)!='unknown':
                    t['good' if ok else 'bad']+=1
    def sign(x,y):
        up=sum(T[y]['proj'][s]>T[x]['proj'][s] for s in T[x]['proj']); dn=sum(T[y]['proj'][s]<T[x]['proj'][s] for s in T[x]['proj'])
        n=up+dn; p=min(1,2*sum(math.comb(n,i) for i in range(min(up,dn)+1))/2**n) if n else 1
        print(f'  {x} -> {y}: 개선 {up} 악화 {dn} 동일 {len(T[x]["proj"])-n}, 부호검정 p={p:.3f}')
    for n in arms: print(n,'맞힌 칸',T[n]['c'],'/360 | 빈칸을 맞게 채움',T[n]['good'],'| 틀리게 채움',T[n]['bad'])
    sign(arms[0],arms[1]); sign(arms[1],arms[2]); sign(arms[0],arms[2])
for name,k in (('[11-27 정답]','exp/code/server_guard/tests/data/expected'),('[12-04 수정 정답]','exp93/code/server_guard/tests/data/expected')):
    print(name); score(k)
