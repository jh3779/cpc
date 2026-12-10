import json,subprocess,time,sys,urllib.parse,base64
sys.stdout.reconfigure(encoding='utf-8')
def gh(path):
    r=subprocess.run(['gh','api',path],capture_output=True)
    if r.returncode: return None
    return json.loads(r.stdout.decode('utf-8'))
def read(repo,f,ref):
    j=gh(f'repos/{repo}/contents/{f}?ref={ref}')
    return base64.b64decode(j['content']).decode('utf-8','ignore').lower() if j and 'content' in j else ''
has=lambda n,*x:any(i in n for i in x)
# (유형, 검색어, 루트 확인 조건)
CATS=[
 ('flask-app','flask app language:Python', lambda n,rd: has(n,'requirements.txt','pyproject.toml') and 'flask' in rd('requirements.txt')+rd('pyproject.toml') and has(n,'app.py','main.py','run.py','wsgi.py')),
 ('django-app','django project language:Python', lambda n,rd: 'manage.py' in n and has(n,'requirements.txt','pyproject.toml')),
 ('fastapi-app','fastapi app language:Python', lambda n,rd: has(n,'requirements.txt','pyproject.toml') and 'fastapi' in rd('requirements.txt')+rd('pyproject.toml')),
 ('express-app','express api language:JavaScript', lambda n,rd: 'package.json' in n and '"express"' in rd('package.json')),
 ('node-other','node cli tool language:JavaScript', lambda n,rd: 'package.json' in n and '"express"' not in rd('package.json')),
 ('python-lambda','aws lambda function language:Python', lambda n,rd: has(n,'lambda_function.py','handler.py','lambda_handler.py')),
 ('node-lambda','aws lambda function language:JavaScript', lambda n,rd: has(n,'index.js','index.mjs','handler.js') and 'lambda' in rd('readme.md')),
 ('serverless','serverless framework aws', lambda n,rd: has(n,'serverless.yml','serverless.yaml')),
 ('static-site','static website html css', lambda n,rd: 'index.html' in n and not has(n,'package.json','requirements.txt')),
 ('python-lib','python library utility language:Python', lambda n,rd: has(n,'setup.py','pyproject.toml') and not has(n,'app.py','manage.py','lambda_function.py')),
]
out=[];used=set()
for cat,q,ok in CATS:
    for tier,sq,extra in (('top-star','', '&sort=stars&order=desc'),('zero-star',' stars:0','&sort=updated&order=desc')):
        query=f'{q}{sq} license:mit fork:false archived:false size:1..5000'
        j=gh('search/repositories?q='+urllib.parse.quote(query)+extra+'&per_page=30'); time.sleep(2.5)
        pick=None;checked=0
        for it in (j or {}).get('items',[]):
            name=it['full_name']
            if name in used: continue
            checked+=1
            ref=it['default_branch']
            root=gh(f'repos/{name}/contents?ref={ref}')
            if not isinstance(root,list): continue
            names={x['name'].lower():x['name'] for x in root}
            rd=lambda f: read(name,names[f],ref) if f in names else ''
            if ok(set(names),rd):
                sha=gh(f'repos/{name}/commits/{ref}')['sha']
                pick=dict(category=cat,tier=tier,repo=name,sha=sha,stars=it['stargazers_count'],size_kb=it['size'],license='MIT',query=query,rank_checked=checked,root=sorted(names.values()));break
        used.add(pick['repo'] if pick else None)
        out.append(pick or dict(category=cat,tier=tier,repo=None,query=query))
        print(cat,tier,pick and (pick['repo'],pick['stars'],pick['size_kb'],'검토',checked),flush=True)
json.dump(out,open('../selection.json','w',encoding='utf-8'),ensure_ascii=False,indent=1)
