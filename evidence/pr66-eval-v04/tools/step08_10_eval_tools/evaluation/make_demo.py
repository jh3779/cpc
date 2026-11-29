"""Create two tiny synthetic fixtures and three STUB records; no actual API/gold."""
import argparse
import json
from pathlib import Path
from freeze_plan import freeze
from profile_replay import ProfileRecorder
from record_contract import input_digest, code_digest
from server_guard.analyzer_rules import analyze_rules
from server_guard.analyzer_llm import suggest_profile


def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('output',type=Path);a=p.parse_args()
    base=a.output;base.mkdir(parents=True,exist_ok=False)
    projects=base/'projects';projects.mkdir();web=projects/'web';web.mkdir();(projects/'empty').mkdir()
    (web/'main.py').write_text('import flask\n',encoding='utf-8')
    plan=freeze(projects,[dict(sample_id='web',folder='web'),dict(sample_id='empty',folder='empty')],
                code_revision_label='demo-limited-or-local',model='synthetic-stub',model_version='fixture-v1',record_origin='synthetic_stub')
    records=[]
    for n in (1,2,3):
        rec=ProfileRecorder(lambda _: {'suggestions':[{'field':'framework','value':'flask','evidence':{'path':'main.py','value':'import flask'}}]},
            model=plan['model'],model_version=plan['model_version'],sample_id='web',round_no=n,synthetic_approved=True)
        suggest_profile(web,analyze_rules(web),rec)
        if len(rec.records)!=1 or input_digest(web)!=plan['samples'][0]['input_sha256'] or code_digest()!=plan['code_sha256']:
            raise RuntimeError('demo_input_or_code_changed')
        records.append(dict(rec.records[0],schema_version=1,record_origin='synthetic_stub',model_version_source='synthetic_fixture',
                            code_sha256=plan['code_sha256'],input_sha256=plan['samples'][0]['input_sha256']))
    for name,obj in [('plan.json',plan),('records.json',records)]:
        with (base/name).open('x',encoding='utf-8') as f:json.dump(obj,f,ensure_ascii=False,indent=2,allow_nan=False)

if __name__=='__main__':main()
