import json,subprocess,tarfile,io,pathlib,sys
sys.stdout.reconfigure(encoding='utf-8')
sel=json.load(open('selection.json',encoding='utf-8'))
root=pathlib.Path('gh20'); root.mkdir(exist_ok=False)
for i,s in enumerate(sel,1):
    s['id']=f"{i:02d}-{s['category']}-{s['tier']}"
    r=subprocess.run(['gh','api',f"repos/{s['repo']}/tarball/{s['sha']}"],capture_output=True,check=True)
    dest=root/s['id']; dest.mkdir()
    n=skip=0
    with tarfile.open(fileobj=io.BytesIO(r.stdout),mode='r:gz') as t:
        for m in t.getmembers():
            parts=pathlib.PurePosixPath(m.name).parts[1:]
            if not parts or not m.isfile() or any(p in('..','.') or ':' in p or chr(92) in p for p in parts): 
                skip+=bool(parts) and not m.isdir(); continue
            p=dest.joinpath(*parts)
            try: p.parent.mkdir(parents=True,exist_ok=True); p.write_bytes(t.extractfile(m).read()); n+=1
            except OSError: skip+=1
    s['files']=n; s['skipped_on_extract']=skip
    print(s['id'],s['repo'],'files',n,'skip',skip)
json.dump(sel,open('selection.json','w',encoding='utf-8'),ensure_ascii=False,indent=1)
