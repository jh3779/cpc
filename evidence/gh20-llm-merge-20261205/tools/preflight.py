import sys,json,pathlib,re,csv
sys.stdout.reconfigure(encoding='utf-8')
sys.path.insert(0,str(pathlib.Path('frozen/code/server_guard/src').resolve()))
from server_guard.analyzer_rules import analyze_rules
from server_guard import analyzer_llm as L
sel=json.load(open('selection.json',encoding='utf-8'))
F=['kind','runtime','framework','entry','port','needs.db_engine']
SEC=re.compile(r"sk-[A-Za-z0-9_\-]{20,}|AKIA[0-9A-Z]{16}|gh[pousr]_[A-Za-z0-9]{30,}|-----BEGIN [A-Z ]*PRIVATE KEY|(?i:(?:password|secret|api_key|token)\s*[:=]\s*['\"][^'\"\s]{8,}['\"])|(?:postgres(?:ql)?|mysql|mongodb(?:\+srv)?)://[^\s:/'\"]+:[^\s@'\"]+@")
out=[]
for s in sel:
    d=pathlib.Path('gh20')/s['id']
    p=analyze_rules(d)
    rule={f:L._field_value(p,f) for f in F}
    targets=L._select_unknown_fields(p)
    got=[]
    sug=L.suggest_profile(d,p,lambda prompt: got.append(prompt) or {"suggestions":[]})  # 가짜 LLM: 외부 호출 없음
    flagged=[f.path for f in sug.files if SEC.search(f.content)]
    out.append(dict(id=s['id'],rule=rule,unknown_scored=sum(v=='unknown' for v in rule.values()),status=sug.status,sent=[f.path for f in sug.files],bytes=sum(len(f.content.encode()) for f in sug.files),prompt_hash=sug.prompt_hash,secret_pattern_files=flagged))
    o=out[-1]
    print(f"{o['id']:34} 6칸 unknown {o['unknown_scored']} | {o['status']:13} 파일 {len(o['sent']):2} {o['bytes']:6}B | 비밀값 패턴 {flagged}")
    print('    ',rule)
elig=[o for o in out if o['status']=='received']
print('호출 대상',len(elig),'/20, 3회면',3*len(elig),'| 점수 대상 unknown 칸',sum(o['unknown_scored'] for o in elig))
dst=pathlib.Path(sys.argv[1]); dst.mkdir(parents=True,exist_ok=False)
json.dump(sel,open(dst/'selection.json','w',encoding='utf-8'),ensure_ascii=False,indent=1)
json.dump(out,open(dst/'rule_preflight_DO_NOT_OPEN_BEFORE_ANSWERS.json','w',encoding='utf-8'),ensure_ascii=False,indent=1)
with open(dst/'answer_template.csv','w',encoding='utf-8-sig',newline='') as f:
    w=csv.writer(f); w.writerow(['id','repo_url_at_commit']+F+['근거 메모','작성자'])
    for s in sel: w.writerow([s['id'],f"https://github.com/{s['repo']}/tree/{s['sha']}"]+['']*8)
for n in ('collect.py','fetch.py','preflight.py'): (dst/n).write_text(pathlib.Path('tools',n).read_text(encoding='utf-8'),encoding='utf-8')
