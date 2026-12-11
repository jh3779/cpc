import pathlib,json,re,sys
sys.stdout.reconfigure(encoding='utf-8')
sel=json.load(open('selection.json',encoding='utf-8'))
DEP=('package.json','requirements.txt','pyproject.toml','setup.py','pipfile')
CFG=('dockerfile','docker-compose.yml','docker-compose.yaml','compose.yml','compose.yaml','serverless.yml','serverless.yaml','template.yaml','template.yml','procfile','.env.example')
ENT=re.compile(r'^(app|main|index|server|manage|wsgi|asgi|run|handler|lambda_function|lambda_handler|cli)\.(py|js|mjs|ts)$|^index\.html$')
for s in sel:
    root=pathlib.Path('gh20',s['id'])
    fs=[p.relative_to(root).as_posix() for p in root.rglob('*') if p.is_file()]
    fs=[f for f in fs if not any(x in f.split('/') for x in('node_modules','test','tests','.git','vendor'))]
    key=lambda f:(f.count('/'),f)
    pick=lambda c:sorted([f for f in fs if c(f.split('/')[-1].lower())],key=key)
    print(s['id'],'| root:',', '.join(sorted(f for f in fs if '/' not in f))[:300])
    for n,l in (('dep',pick(lambda b:b in DEP)),('cfg',pick(lambda b:b in CFG or 'settings' in b and b.endswith('.py'))),('ent',pick(lambda b:ENT.match(b)))):
        print('   ',n,len(l),l[:7])
